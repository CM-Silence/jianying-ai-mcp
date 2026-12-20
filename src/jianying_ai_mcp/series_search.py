"""Resolve the shot list using the current Jianying catalogue, never a particular show's media."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import sqlite3
import subprocess
import wave

import cv2

from .edit_recipe import _digest
from .file_io import atomic_text_writer
from .jianying_stock import is_stock_scene, stock_scene_keys
from .media_info import parse_media_info
from .series_assembly import FPS
from .scene_continuity import PAIRS
from .series_illustrations import _treatments, _window
from .series_intents import Group, Subject, plan_groups
from .series_media import music_window, scene_range, sound_window
from .series_recipes import ActionSound, Illustration, Music
from .stock_web import get_web_stock, search_web_stock


_MUSIC = Subject(("轻快 纯音乐", "轻松 轻音乐"), ("轻快|轻松|清新|放松|纯音乐|轻音乐",),
                 "吉他|钢琴|纯音乐|轻音乐|放松|清新|干净",
                 "人声|歌词|配音|综艺|童趣|史诗|震撼|紧张|恐怖|广告|儿歌|说唱|鼓点|燃爆")
_PAPER = Subject(("翻纸", "翻书"), ("纸|书页|翻书", "翻|折|滑"), "纸张|翻页", "撕|碎|风声|风翻")
_TAP = Subject(("按钮", "按键"), ("按钮|按键|点按",), "点击|轻|按钮", "人声|警报|错误|连续|报警")
_BLOCK = {"authorization_required", "browser_unavailable", "session_busy", "web_editor_timeout"}
_RETRY = {"web_editor_unavailable", "search_response_unknown", "stock_search_error"}
_ERRORS = (ValueError, OSError, TypeError, KeyError, AttributeError, RuntimeError, EOFError, wave.Error,
           sqlite3.Error, subprocess.SubprocessError, cv2.error)


def _eligible(row: dict, kind: str) -> bool:
    if (not isinstance(row, dict) or row.get("commercial_marked") is not True
            or row.get("stock_provider") not in (None, "jianying")
            or not isinstance(row.get("candidate_id"), str) or not re.fullmatch("[0-9a-f]{32}", row["candidate_id"])
            or not isinstance(row.get("resource_key"), str) or not re.fullmatch("[0-9]{6,30}", row["resource_key"])):
        return False
    if kind == "video":
        return (row.get("acquisition") == "official_download" and isinstance(row.get("business_scope"), list)
                and "剪映" in row["business_scope"])
    return kind in ("music", "sound") and row.get("acquisition") == "official_audio_cdn" and row.get("commercial_scope") == 2


def _rank(row, kind, subject, minimum):
    if not _eligible(row, kind):
        return None
    title = row.get("title")
    if not isinstance(title, str) or not title.strip() or not isinstance(row.get("description") or "", str):
        return None
    text = title + " " + (row.get("description") or "")
    seconds = row.get("display_seconds")
    if (type(seconds) not in (float, int) or not math.isfinite(seconds) or seconds < minimum
            or (kind == "sound" and seconds > 8)
            or any(not re.search(pattern, text) for pattern in subject.required)
            or (subject.avoid and re.search(subject.avoid, text))):
        return None
    if kind == "video" and (not is_stock_scene(row) or len(title.strip()) < 3 or re.search(
            r"卡通|动画|绿幕|绿色屏幕|抠像|模板|字幕|片头|特效|抽象|水印|插图|3D渲染|慢动作回放", text)):
        return None
    # Keep ordering stable across changing search-result order. The resource ID is only a tie-breaker.
    score = len(set(re.findall(subject.prefer, text))) if subject.prefer else 0
    return (-score, -sum(bool(re.search(p, title)) for p in subject.required), -min(9, seconds), row["resource_key"])


def _failure(result):
    code = result.get("status")
    return code if isinstance(code, str) and re.fullmatch("[a-z_]{1,64}", code) else "library_error"


def _verify_file(settings, kind: str, query: str, row: dict, *, local=False):
    """Check the keyword receipt before and after acquisition, including cached downloads."""
    root = settings.work_root.resolve() / "stock_web"
    cid = row["candidate_id"]
    path = root / "downloads" / (cid + (".mp4" if kind == "video" else ".wav"))
    receipt = root / "candidates" / (cid + ".json")
    digest_file = root / "episode_verified" / (cid + ".json")

    def check():
        if any(f.resolve() != f for f in (receipt, path, digest_file)):
            raise ValueError("剪映下载目录或回执重定向")
        doc = json.loads(receipt.read_text(encoding="utf-8-sig"))
        if (not _eligible(doc, kind) or doc.get("asset_type") != kind or doc.get("collection") != "keyword"
                or doc.get("query") != query or any(doc.get(k) != row.get(k)
                    for k in ("candidate_id", "resource_key", "title", "description"))):
            raise ValueError("剪映候选、许可或查询回执变化")

    check()
    identity = {"candidate_id": cid, "resource_key": row["resource_key"], "asset_type": kind,
                "title": row["title"], "query": query}
    if local:
        # A failed search may use only previously verified music from this work root.
        # Never call the downloader (which itself may reconnect) on the offline path.
        digest = _digest(path)
        if kind != "music" or json.loads(digest_file.read_text("utf8")) != {**identity, "sha256": digest}:
            raise ValueError("剪映本机配乐记录变化")
        return path, digest, parse_media_info(settings, str(path))["media_info"]
    result = get_web_stock(settings, cid, open_login_if_needed=False)
    if result.get("status") in _RETRY:
        check()
        result = get_web_stock(settings, cid, open_login_if_needed=False)
    if result.get("status") != "downloaded" or result.get("success") is False:
        raise ValueError(_failure(result))
    check()
    confirmed = (result.get("origin") == "jianying_web_stock_export" and _eligible(result, kind)
                 if kind == "video" else result.get("origin") == "jianying_official_audio"
                 and result.get("retrieval") == "official_audio_cdn" and result.get("commercial_scope") == 2)
    if (not confirmed or not path.is_file() or Path(result["source"]).resolve() != path or result.get("asset_type") != kind
            or result.get("candidate_id") != cid or result.get("resource_key") != row["resource_key"]
            or result.get("title") != row["title"] or result.get("commercial_marked") is not True):
        raise ValueError("剪映下载回执与候选不一致")
    digest = _digest(path)
    if digest_file.exists():
        saved = json.loads(digest_file.read_text("utf8"))
        if saved.get("sha256") != digest or saved.get("resource_key") != row["resource_key"]:
            raise ValueError("剪映素材内容已变化")
    digest_file.parent.mkdir(exist_ok=True)
    with atomic_text_writer(digest_file) as stream:
        json.dump({**identity, "sha256": digest}, stream, ensure_ascii=False)
    return path, digest, result["media_info"]


def _local_music(settings, query):
    root = settings.work_root.resolve() / "stock_web"
    folder = root / "episode_verified"
    if folder.resolve() != folder:
        return
    for file in folder.glob("*.json"):
        if not re.fullmatch("[0-9a-f]{32}", file.stem) or file.resolve() != file:
            continue
        try:
            saved = json.loads(file.read_text("utf8"))
            if saved.get("asset_type") == "music" and saved.get("query") == query:
                record = root / "candidates" / file.name
                if record.resolve() == record:
                    row = json.loads(record.read_text("utf-8-sig"))
                    if row.get("candidate_id") == file.stem:
                        yield row
        except (OSError, ValueError, AttributeError):
            continue


class Library:
    """One bounded search per generic term, no new login prompt or cross-project fallback."""

    def __init__(self, settings, audit):
        self.settings = settings
        self.audit = audit
        self.log = audit["stock"] = {"source": "jianying", "mode": "search", "assets": [],
                                     "status": "review_before_publication"}
        self.listed, self.files, self.used = {}, {}, set()
        self.blocked = None

    def _rows(self, kind, query):
        key = (kind, query)
        if self.blocked:
            raise ValueError(self.blocked)
        if key not in self.listed:
            for _ in range(2):
                result = search_web_stock(self.settings, query, asset_type=kind, limit=20, open_login_if_needed=False)
                if result.get("status") not in _RETRY:
                    break
                self.log.setdefault("retries", []).append({"query": query, "reason": result["status"]})
            self.listed[key] = result
        result = self.listed[key]
        if (result.get("status") != "listed" or result.get("success") is False
                or not isinstance(result.get("candidates"), list)):
            raise ValueError(_failure(result))
        return result["candidates"]

    def _error(self, exc):
        code = str(exc)
        if code in _BLOCK:
            self.blocked = code
        # No URLs, machine paths or service payloads in this summary.
        return code if isinstance(exc, ValueError) and re.fullmatch(r"[\w、，或 ]{1,68}", code) else type(exc).__name__

    def select(self, kind, name, subject, minimum, prepare):
        attempts = []
        log = {"item": name, "type": kind, "attempts": attempts}
        self.log["assets"].append(log)
        for query in subject.queries:
            local = False
            try:
                rows = self._rows(kind, query)
            except _ERRORS as exc:
                reason = self._error(exc)
                attempts.append({"query": query, "reason": reason})
                if kind != "music" or reason not in (_BLOCK | _RETRY) - {"authorization_required"}:
                    continue
                local = True
                rows = list(_local_music(self.settings, query))
                if not rows:
                    continue
            matches = [(key, row) for row in rows if (key := _rank(row, kind, subject, minimum)) is not None]
            if not matches:
                attempts.append({"query": query, "reason": "无同时满足动作、许可和时长的候选"})
                continue
            tries = 0
            for _, row in sorted(matches, key=lambda pair: pair[0]):
                key = row["resource_key"]
                if kind == "video" and self.used & stock_scene_keys(row):
                    continue
                if tries >= 2 or (self.blocked and not local):
                    break
                tries += 1
                try:
                    identity = (kind, query, row["candidate_id"], key, row["title"], row.get("description") or "", local)
                    if identity not in self.files:
                        self.files[identity] = _verify_file(self.settings, kind, query, row, local=local)
                    path, digest, info = self.files[identity]
                    if kind == "video" and ("digest", digest) in self.used:
                        raise ValueError("本期已用同一实景")
                    data = prepare(path, digest, info, row)
                except _ERRORS as exc:
                    attempts.append({"query": query, "key": key, "reason": self._error(exc)})
                    continue
                if kind == "video":
                    self.used.update(stock_scene_keys(row))
                    self.used.add(("digest", digest))
                log.update(status="verified_file", via="cache" if local else "search",
                           resource_key=key, query=query, sha256=digest,
                           title=row["title"][:96])
                return data
        log["status"] = "unavailable"
        log["reason"] = attempts[-1]["reason"] if attempts else "无新的合适素材"
        self.audit["notes"].append(f"剪映库 {name} 未取用，保留原声或主讲。{log['reason']}")
        return None

    def group(self, group: Group):
        selected = []
        for index, shot in enumerate(group.shots):
            def picture(path, _digest, info, row):
                detail = " ".join(row["title"].split())[:90]
                parts = scene_range(path, info, group.purpose)
                action = Illustration(source=str(path), resource_key=row["resource_key"], origin="jianying",
                                      rights="cleared", source_id=shot.source_id, cue=shot.cue,
                                      anchors=[shot.anchor], adds=f"{shot.anchor}。{detail}",
                                      explains=dict(kind=group.purpose, anchor=shot.anchor, detail=detail), **parts)
                aspect = info["display_width"]/info["display_height"]
                if group.purpose == "detail":
                    fits = next(_treatments(action, aspect, [], None, legacy=False), None)
                else:
                    style = PAIRS.get(group.purpose, ("palette",))[index]
                    fits = _window(style, action, aspect)
                if not fits:
                    raise ValueError("本组构图会裁掉实景重点")
                return action
            asset = self.select("video", shot.subject.queries[0], shot.subject,
                                4 if group.purpose == "setting" else 3, picture)
            if not asset:
                if len(group.shots) > 1:
                    self.audit["notes"].append("成组镜头缺一侧，整组保留主讲")
                return []
            selected.append(asset)
        return selected

    def bed(self, span):
        def music(path, _digest, info, row):
            probes = music_window(self.settings, path, info, span)
            self.log["assets"][-1].update(probes)
            return Music(source=str(path), resource_key=row["resource_key"], rights="cleared")
        return self.select("music", "music", _MUSIC, span, music)

    def sound(self, action):
        def sample(path, digest, _info, row):
            return ActionSound(source=str(path), resource_key=row["resource_key"], rights="cleared",
                               sample=sound_window(path, digest, action))
        return self.select("sound", action, _PAPER if action in ("fold", "slide", "paper") else _TAP, .12, sample)


def _contacts(job, clips, pictures, modules):
    kinds = {item.explains.kind for item in pictures if item.explains}
    if "division" in kinds:
        yield "paper"
    if "setting" in kinds:
        yield "fold"
        yield "slide"
    if "palette" in kinds:
        yield "sample"
    if modules.get("numbered_steps"):
        yield "press"
    if len(job.required_terms.get("question", [])) == 3:
        yield "choice"
    if any(c.role == "evidence" and c.text.startswith("先") for c in clips):
        yield "stamp"


def enrich(settings, job, clips, audit, spec):
    """No search for a protected demonstration, an editor's locked choice or a restricted source."""
    modules = audit["modules"]
    policy = audit["source_policy"]
    groups = plan_groups(job, clips)
    audit["library_groups"] = [g.summary() for g in groups]
    # The resolved job intentionally has only per-source rights. Use the checked batch policy.
    if (policy.get("library") != "search" or policy.get("source_scope") != "workflow"
            or modules["picture"] != "camera" or modules.get("card", "none") != "none"
            or job.overrides.illustration_policy != "story"):
        return job
    pictures = not (job.overrides.picture or job.overrides.motion == "still" or job.overrides.captions == "plain"
                    or job.illustration_catalog_path or job.illustrations or job.visuals or spec.get("broll"))
    audio = job.overrides.sound != "voice"
    if not pictures and not audio:
        return job
    library = Library(settings, audit)
    library.log["pictures"] = "search" if pictures else "editor"
    actions, music, bank = job.illustrations, job.music, job.action_sounds
    if pictures:
        actions = [item for group in groups for item in library.group(group)]
        if actions:
            modules["motion"] = "speaker"
            audit["notes"] = [n for n in audit["notes"] if n != "没有可补充事实的镜头，使用主讲原画"]
    if audio:
        span = audit["timeline"][-1]["frames"][1]/FPS
        if not music and span >= 15:
            music = library.bed(span)
            if music:
                spec["bgm"] = {"source": music.source, "volume": .16, "duck_volume": .10, "loop": False}
                modules["sound"] = "ducked"
        if not bank and not job.accent and modules["motion"] == "speaker":
            bank = {k: s for k in _contacts(job, clips, actions, modules) if (s := library.sound(k))}
    return job.model_copy(update={"illustrations": actions, "music": music, "action_sounds": bank})
