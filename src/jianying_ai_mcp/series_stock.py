"""Optional starter shelf for an explicitly requested local edit. No project text goes to search."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
from tempfile import TemporaryDirectory

from .edit_recipe import _digest
from .openfilm_runtime import runtime_home
from .series_decision import setting_term
from .series_foley import SAMPLES
from .series_recipes import ActionSound, Clip, Illustration, Intake, Music, SoundSample
from .stock_web import get_web_stock, search_web_stock


@dataclass(frozen=True)
class Asset:
    kind: str
    query: str
    key: str
    digest: str
    detail: str = ""
    box: tuple = ()
    start: int = 0
    end: int = 0


# Resource identities, not media or CDN links. A changed search result is never a substitute.
SHELF = {
    "brief": Asset("video", "设计团队", "7322165113501338931",
                   "718f61435323f17fa963a4821a44e54f235479a9164a8344605d8fc2107677ba",
                   "同一张桌上铺开便签、色卡与草案，便于逐项对照", (.17, .39, .81, .87), 850, 7480),
    "drawing": Asset("video", "平板绘图", "7322275217613573427",
                     "7390c97fdbe50f39db332dbcb870d4f691b40c2b971675307ece391e109623cc",
                     "手写笔在数位板上逐笔勾出轮廓", (.34, .25, .75, .81), 650, 8250),
    "studio": Asset("video", "平面设计师", "7322360536799186202",
                    "d3f43a03065868d28a1f79587b0c6303c69e4a831e5a10a5626800d2c840e309",
                    "同一工作室多台显示器前有人同时作业", (.23, .39, .84, .83), 820, 8820),
    "desk": Asset("video", "平面设计师", "7320176247324134707",
                  "5126f3f23a062e98746d3f2fde1138b69ff7d11b4ae976d8149b3fcfae9f8626",
                  "一个工位上从纸笔记录转为键盘处理", (.21, .45, .81, .87), 2940, 10940),
    "palette": Asset("video", "配色方案", "7322155485665168676",
                     "0e817c5ff470ce0d60f2243f5212c2761281fe0164193bd3d025e0c300e58321",
                     "同一册面料小样中暖色和几种深浅的蓝色相邻", (.3, .035, .7, .91), 6500, 11400),
    "music": Asset("music", "轻松 轻音乐", "7592079909348280326",
                   "a2f9e65d9c36b2087104b63af6cf7f5e7e2e3f3470c4730d3f5457c9ad5acae9"),
    "paper": Asset("sound", "翻纸", *SAMPLES["paper"][:2]),
    "fold": Asset("sound", "翻纸", *SAMPLES["fold"][:2]),
    "tap": Asset("sound", "按钮", "7385616435383142463",
                 "3894bdfad32b62fccdbb59510396842566ebbcb259faf49fc04efbb9ebb5f2fc"),
}


def _eligible(row: dict, asset: Asset) -> bool:
    scope = row.get("business_scope") if isinstance(row, dict) else None
    return (isinstance(row, dict) and row.get("resource_key") == asset.key and row.get("commercial_marked") is True
            and isinstance(row.get("candidate_id"), str) and bool(re.fullmatch("[0-9a-f]{32}", row["candidate_id"]))
            and (row.get("acquisition") == "official_download" and isinstance(scope, list) and "剪映" in scope
                 if asset.kind == "video" else
                 row.get("acquisition") == "official_audio_cdn" and row.get("commercial_scope") == 2))


def _pair(root: Path, asset: Asset, candidate: dict, *, download=None) -> tuple[Path, dict]:
    if not _eligible(candidate, asset):
        raise ValueError("剪映来源记录不符")
    cid = candidate["candidate_id"]
    ext = ".mp4" if asset.kind == "video" else ".wav"
    path = root / "downloads" / (cid + ext)
    record = root / "candidates" / (cid + ".json")
    if path.resolve() != path or record.resolve() != record:
        raise ValueError("剪映素材或回执路径不属于本目录")
    receipt = json.loads(record.read_text(encoding="utf8"))
    if (not _eligible(receipt, asset) or receipt["candidate_id"] != cid or receipt.get("collection") != "keyword"
            or receipt.get("asset_type") != asset.kind or receipt.get("query") != asset.query):
        raise ValueError("实际素材类型或搜索回执不符")
    if not path.is_file() and download is not None:
        result = get_web_stock(download, cid, open_login_if_needed=False)
        if (result.get("status") != "downloaded" or result.get("success") is False
                or result.get("resource_key") != asset.key or Path(result["source"]).resolve() != path):
            raise ValueError(result.get("status", "无法获取素材"))
    if not path.is_file() or path.resolve() != path or _digest(path) != asset.digest:
        raise ValueError("文件缺失或与登记的内容指纹不同")
    return path, receipt


def _cached(root: Path, asset: Asset) -> tuple[Path, dict]:
    cache = root / "episode_shelf" / (asset.key + ".json")
    if not cache.is_file() or cache.resolve() != cache:
        raise ValueError("没有本地已核验的剪映素材")
    return _pair(root, asset, json.loads(cache.read_text(encoding="utf8")))


def _shelf_folder(identity: str) -> Path:
    parent = runtime_home() / "episode-shelves"
    # Leave room for stock_web/candidates/<32 hex>.json on Windows.
    # Always verify the full manifest digest, including with a compact path.
    if os.name == "nt" and len(str(parent / identity)) > 195:
        return parent / identity[:24]
    return parent / identity


def pin_library(root: Path) -> str:
    """Import only reviewed library files. No project files, credentials, thumbnails or CDN links."""
    records, media = {}, {}
    for asset in SHELF.values():
        if not (root / "episode_shelf" / (asset.key + ".json")).exists():
            continue
        path, receipt = _cached(root, asset)
        fields = ("candidate_id", "resource_key", "asset_type", "collection", "query", "acquisition",
                  "commercial_marked", "business_scope", "commercial_scope")
        records[asset.key] = {key: receipt[key] for key in fields if key in receipt}
        media[asset.key] = path
    if not records:
        raise ValueError("此素材目录没有通过核对的内置剪映素材")
    manifest = json.dumps(records, ensure_ascii=False, sort_keys=True).encode("utf8")
    identity = sha256(manifest).hexdigest()
    target = _shelf_folder(identity)
    parent = target.parent
    parent.mkdir(parents=True, exist_ok=True)
    if not target.exists():
        with TemporaryDirectory(dir=parent) as temp:
            stage = Path(temp)
            (stage / "manifest.json").write_bytes(manifest)
            stock = stage / "stock_web"
            (stock / "downloads").mkdir(parents=True)
            (stock / "candidates").mkdir()
            for asset in SHELF.values():
                if asset.key not in records:
                    continue
                row, file = records[asset.key], media[asset.key]
                shutil.copyfile(file, stock / "downloads" / file.name)
                (stock / "candidates" / (file.stem + ".json")).write_text(
                    json.dumps(row, ensure_ascii=False, sort_keys=True), encoding="utf8")
                _pair(stock, asset, row)
            stage.rename(target)
    for asset in SHELF.values():
        if asset.key in records:
            _pinned(identity, asset)
    return identity


def _pinned(identity: str, asset: Asset) -> Path:
    if not re.fullmatch("[0-9a-f]{64}", identity):
        raise ValueError("素材包编号无效")
    folder = _shelf_folder(identity)
    index = folder / "manifest.json"
    if index.resolve() != index or not index.is_file() or _digest(index) != identity:
        raise ValueError("本机剪映素材包缺失或清单已变更")
    row = json.loads(index.read_bytes()).get(asset.key)
    if not row:
        raise ValueError("本机剪映素材包未包含此项")
    file, receipt = _pair(folder / "stock_web", asset, row)
    if row != receipt:
        raise ValueError("固化素材的回执已变化")
    return file


def _acquire(settings, asset: Asset, searches: dict) -> Path:
    """Only send fixed shelf searches. No fallback to local project indexes or synthesized music."""
    root = settings.work_root.resolve() / "stock_web"
    cache = root / "episode_shelf" / (asset.key + ".json")
    if cache.is_file():
        candidate = json.loads(cache.read_text(encoding="utf8"))
    else:
        group = asset.kind, asset.query
        if group not in searches:
            searches[group] = search_web_stock(settings, asset.query, limit=20, asset_type=asset.kind,
                                                open_login_if_needed=False)
        result = searches[group]
        # These are the internal service calls. The MCP envelope adds
        # success=True later. A failure still wins over any stale result.
        if result.get("status") != "listed" or result.get("success") is False:
            raise ValueError(result.get("status", "未能查询剪映库"))
        candidate = next((c for c in result.get("candidates", []) if _eligible(c, asset)), None)
        if not candidate:
            raise ValueError("已核对的素材不可用或标记不符")
    path, _ = _pair(root, asset, candidate, download=settings)
    if not cache.is_file():
        from .file_io import atomic_text_writer
        cache.parent.mkdir(exist_ok=True)
        with atomic_text_writer(cache) as stream:
            json.dump(candidate, stream, ensure_ascii=False)
    return path


def _matches(job: Intake, clips: list[Clip]):
    """Bind an action to the selected literal speech. The existing scene planner checks duration and framing."""
    if not any(re.search("美工|平面设计|视觉设计|插画|设计师|设计稿|绘图", c.text) for c in clips):
        return
    for c in clips:
        if c.role == "claim":
            pair = job.required_terms.get("claim", [])
            if (len(pair) == 2 and len(c.cues) == 3 and pair[0] in c.cues[0]["text"] and pair[1] in c.cues[1]["text"]
                    and re.search("标准|规范|方案|方向|需求", pair[0])
                    and re.search("做图|生产|产能|绘图|画图|执行|出图|制作", pair[1])):
                yield "division", c, [("brief", c.first, pair[0]), ("drawing", c.first+1, pair[1])]
        if c.role == "evidence":
            parts = []
            for i in (c.first, *c.subtopics):
                line = c.cues[i-c.first]["text"].strip()
                if term := setting_term(line):
                    parts.append((i, term))
            if len(parts) == 2:
                (a, left), (b, right) = parts
                group = "".join(x["text"] for x in c.cues[a-c.first:b-c.first])
                if (not re.search("不|没|无|未|避免|取消|[?？]", group) and re.search("同时|一起|并行", group)
                        and re.search("多个|几个|多人|多名", group)
                        and re.search("日常|平时|淡季|维护", right) and left != right):
                    yield "setting", c, [("studio", a, left), ("desk", b, right)]
        if c.role in ("condition", "evidence"):
            for i, cue in enumerate(c.cues, c.first):
                mark = re.search("配色|品牌调性|色彩|色卡", cue["text"])
                if (mark and re.search("统一|稳定|一致|色差|选色", cue["text"])
                        and not re.search("不|没|无|未|避免|取消|[?？]", cue["text"])):
                    yield "palette", c, [("palette", i, mark[0])]


def matching_groups(job: Intake, clips: list[Clip]) -> list[dict]:
    """A speech-only check. Listing a possible group does not grant library access."""
    return [{"purpose": kind, "items": [name for name, _, _ in group]} for kind, _, group in _matches(job, clips)]


def enrich(settings, job: Intake, clips: list[Clip], audit: dict, spec: dict) -> Intake:
    """No new sources for a locked/curated job, a protected demo or an explicit override."""
    if (audit["modules"]["picture"] != "camera" or audit["modules"]["motion"] != "speaker"
            or job.overrides.picture or job.illustration_catalog_path or job.illustrations or job.visuals
            or job.overrides.illustration_policy != "story" or job.music or job.accent or job.action_sounds):
        return job
    receipt = audit["stock"] = {"source": "jianying", "assets": [], "status": "review_before_publication"}
    searches, paths = {}, {}
    blocked = False

    def fetch(key):
        nonlocal blocked
        if key in paths:
            return paths[key]
        item = SHELF[key]
        row = {"item": key, "resource_key": item.key}
        receipt["assets"].append(row)
        try:
            if snapshot := audit.get("source_policy", {}).get("snapshot"):
                path = _pinned(snapshot, item)
                row["via"] = "pinned"
            elif blocked:
                # A disabled web session must not hide a valid local music or sound file.
                path, _ = _cached(settings.work_root.resolve() / "stock_web", item)
                row["via"] = "cache"
            else:
                path = _acquire(settings, item, searches)
            row["status"] = "verified_file"
            paths[key] = str(path)
        except (OSError, RuntimeError, sqlite3.Error, TypeError, AttributeError, ValueError, KeyError) as exc:
            row.update(status="unavailable", reason=str(exc)[:110])
            paths[key] = None
            if str(exc) in ("session_busy", "authorization_required", "browser_unavailable", "web_editor_timeout"):
                blocked = True
            audit["notes"].append(f"剪映库 {key} 未取用，保留原声或主讲。{row['reason']}")
        return paths[key]

    actions = []
    for kind, clip, group in _matches(job, clips):
        picked = []
        for key, number, anchor in group:
            path = fetch(key)
            if not path:
                break
            asset = SHELF[key]
            data = dict(origin="jianying", source=path, resource_key=asset.key, rights="cleared",
                        source_id=clip.source.source_id, cue=number, anchors=[anchor],
                        start_ms=asset.start, end_ms=asset.end, subject_box=list(asset.box),
                        adds=f"{anchor}。{asset.detail}", explains=dict(kind=kind, anchor=anchor, detail=asset.detail))
            if kind == "palette":
                data.update(swatch_at_ms=6900, swatches=[[.42, .095], [.48, .29], [.52, .53], [.56, .77]])
            picked.append(Illustration.model_validate(data))
        if len(picked) == len(group):
            actions.extend(picked)
    if actions:
        audit["notes"] = [n for n in audit["notes"] if n != "没有可补充事实的镜头，使用主讲原画"]
    bank, bed = {}, None
    if job.overrides.sound != "voice":
        wanted = {}
        purposes = {item.explains.kind for item in actions}
        if "division" in purposes:
            wanted["paper"] = "paper"
        if "setting" in purposes:
            wanted.update(fold="fold", slide="paper")
        if "palette" in purposes:
            wanted["sample"] = "tap"
        if job.required_terms.get("question") and len(job.required_terms["question"]) == 3:
            wanted["choice"] = "tap"
        if any(c.role == "evidence" and c.text.startswith("先") for c in clips):
            wanted["stamp"] = "tap"
        for action, key in wanted.items():
            if path := fetch(key):
                asset = SHELF[key]
                sample = (SoundSample(sha256=asset.digest, start_ms=0, impact_ms=6, end_ms=330)
                          if key == "tap" else None)
                bank[action] = ActionSound(source=path, rights="cleared", resource_key=asset.key, sample=sample)
        if (audit["timeline"][-1]["frames"][1] >= 450 and (path := fetch("music"))):
            bed = Music(source=path, rights="cleared", resource_key=SHELF["music"].key)
            spec["bgm"] = {"source": path, "volume": .098, "duck_volume": .064, "loop": True}
            audit["modules"]["sound"] = "ducked"
    return job.model_copy(update={"illustrations": actions, "action_sounds": bank, "music": bed})
