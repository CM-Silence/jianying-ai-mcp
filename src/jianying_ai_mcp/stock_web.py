"""Use the official web editor with a dedicated, user-authorized Windows Chrome profile."""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from .audio_production import create_music_bed
from .broll_library import downloaded_stock_id, index_downloaded_stock, read_downloaded_stock, search_downloaded_stock
from .config import Settings, default_draft_root
from .file_io import atomic_text_writer
from .media_info import parse_media_info
from .media_prepare import run_ffmpeg
from .openfilm import resolve_openfilm_runtime
from .overlay_media import overlay_compositing


EDITOR = "https://www.jianying.com/editor"
COLLECTIONS = {"keyword", "recommended", "favorites", "downloaded", "indexed"}
AUDIO_TYPES = {"music", "sound"}
OFFICIAL_AUDIO = "official_audio_cdn"


def _home() -> Path:
    if sys.platform != "win32":
        raise ValueError("剪映网页登录工具目前支持 Windows 上的 Chrome。")
    return Path(os.environ["LOCALAPPDATA"]) / "JianyingAIMCP"


def _chrome() -> Path:
    for key in ("ProgramFiles", "ProgramFiles(x86)", "LOCALAPPDATA"):
        if key in os.environ:
            exe = Path(os.environ[key]) / "Google/Chrome/Application/chrome.exe"
            if exe.is_file():
                return exe
    raise ValueError("请先安装 Google Chrome，以便在同一专用配置中登录和后台选材。")


@contextmanager
def _profile_access():
    import msvcrt

    folder = _home()
    folder.mkdir(exist_ok=True, parents=True)
    with (folder / "stock-web.lock").open("a+b") as stream:
        stream.seek(0)
        try:
            msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError:
            yield False
            return
        try:
            yield True
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def _busy() -> dict:
    return {"success": False, "status": "session_busy",
            "next_action": "若登录窗口仍在使用，请完成登录后关闭它。若正在取材，请稍后重试。"}


def _login_worker(receipt: Path) -> None:
    with _profile_access() as acquired:
        browser = None
        if acquired:
            browser = subprocess.Popen([str(_chrome()), f"--user-data-dir={_home() / 'stock-web-profile'}",
                                        "--no-first-run", "--no-default-browser-check", "--disable-background-mode",
                                        "--new-window", EDITOR], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                                       stderr=subprocess.DEVNULL)
            result = {"status": "login_window_opened", "url": EDITOR,
                      "next_action": "请用户在专用窗口完成剪映登录并关闭窗口，然后重试原工具。"}
        else:
            result = _busy()
        with atomic_text_writer(receipt) as stream:
            json.dump(result, stream)
        if browser:
            browser.wait()


def open_stock_login() -> dict:
    _home()
    _chrome()
    with tempfile.TemporaryDirectory(prefix="jianying-stock-login-") as tmp:
        receipt = Path(tmp) / "status.json"
        worker = subprocess.Popen([sys.executable, "-m", __name__, str(receipt)], stdin=subprocess.DEVNULL,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
        for _ in range(100):
            if receipt.is_file():
                return json.loads(receipt.read_text(encoding="utf-8"))
            if worker.poll() is not None:
                break
            time.sleep(.1)
        raise ValueError("专用登录窗口启动失败，请检查 Chrome 与本机用户目录权限。")


def _browser(settings: Settings, action: str, payload: dict) -> dict:
    profile = _home() / "stock-web-profile"
    if not profile.is_dir():
        return {"success": False, "status": "authorization_required", "next_tool": "authorize_jianying_web_stock"}
    node, cli = resolve_openfilm_runtime(settings)
    with _profile_access() as acquired:
        if not acquired:
            return _busy()
        # The JS worker closes its browser in finally and has bounded UI and export waits.
        try:
            result = subprocess.run([str(node), str(Path(__file__).with_name("stock_web.mjs")), str(cli),
                                     str(_chrome()), str(profile), action], input=json.dumps(payload),
                                    encoding="utf-8", stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    timeout=240, creationflags=subprocess.CREATE_NO_WINDOW)
        except subprocess.TimeoutExpired:
            return {"success": False, "status": "web_editor_timeout", "stage": action}
    if result.returncode or not result.stdout.strip():
        return {"success": False, "status": "browser_unavailable"}
    return json.loads(result.stdout)


def _desktop_music_cache() -> dict[str, Path]:
    """Read the official desktop download index, without touching draft materials."""
    if sys.platform != "win32":
        return {}
    folder = (default_draft_root().parents[1] / "Cache/music").resolve()
    config = folder / "downLoadcfg"
    try:
        if config.stat().st_size > 4 * 1024 * 1024:
            return {}
        data = json.loads(config.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    rows = data.get("list") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return {}
    tracks = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("cacheType") != 4:
            continue
        key, filename = row.get("resourceId"), row.get("path")
        if not isinstance(key, str) or not re.fullmatch(r"[0-9]{5,30}", key):
            continue
        if not isinstance(filename, str) or not re.fullmatch(r"[0-9a-fA-F]{32}\.mp3", filename):
            continue
        try:
            path = (folder / filename).resolve()
            if path.parent == folder and path.is_file():
                tracks[key] = path
        except (OSError, RuntimeError):
            continue
    return tracks


def _cached_music_candidates(settings: Settings, limit: int) -> dict:
    rows = []
    for key, path in sorted(_desktop_music_cache().items()):
        try:
            info = _web_audio_info(settings, path, {})
        except (ValueError, OSError, RuntimeError):
            continue
        rows.append({"candidate_id": sha256(f"jianying-desktop-music:{key}".encode()).hexdigest()[:32],
                     "resource_key": key, "display_seconds": info["duration"], "preview_audio": str(path),
                     "acquisition": "desktop_cache"})
        if len(rows) == limit:
            break
    return {"status": "listed", "collection": "downloaded", "asset_type": "music", "candidates": rows,
            "next_tool": "get_jianying_web_stock" if rows else None}


def _music_alternative() -> dict:
    return {"tool": "search_jianying_web_stock", "arguments": {"asset_type": "music", "collection": "downloaded"}}


def search_web_stock(settings: Settings, query: str = "", collection: str = "keyword", limit: int = 8,
                     open_login_if_needed: bool = False, asset_type: str = "video") -> dict:
    query = query.strip()
    if collection not in COLLECTIONS or (collection != "indexed" and (collection == "keyword") != bool(query)):
        raise ValueError("keyword 需要搜索词。浏览 recommended、favorites 或 downloaded 时请留空 query。")
    if len(query) > 100 or type(limit) is not int or not 1 <= limit <= 20:
        raise ValueError("搜索词最多 100 字，limit 为 1–20。")
    if asset_type not in {"video", "sticker", "gif", *AUDIO_TYPES}:
        raise ValueError("asset_type 支持视频、贴纸、GIF、音乐和音效。")
    if collection == "indexed":
        return search_downloaded_stock(settings, query, asset_type, limit)
    if collection == "favorites" and asset_type not in {"video", "music"}:
        raise ValueError("收藏入口支持库存视频和音乐。其他类型可用关键词和推荐。")
    if collection == "downloaded" and asset_type != "music":
        raise ValueError("downloaded 仅列出剪映桌面版已下载的 BGM。")
    folder = settings.work_root / "stock_web/candidates"
    folder.mkdir(parents=True, exist_ok=True)
    if collection == "downloaded":
        result = _cached_music_candidates(settings, limit)
    else:
        result = _browser(settings, "search", {"query": query, "collection": collection, "limit": limit,
                                                "preview_folder": str(folder), "asset_type": asset_type})
        if asset_type == "music":
            result["alternative_calls"] = [*result.get("alternative_calls", []), _music_alternative()]
    if result.get("status") == "authorization_required" and open_login_if_needed:
        return {"success": False, **open_stock_login(), "retry_tool": "search_jianying_web_stock",
                "retry_arguments": {"query": query, "collection": collection, "limit": limit, "asset_type": asset_type}}
    for item in result.get("candidates", []):
        with atomic_text_writer(folder / (item["candidate_id"] + ".json")) as stream:
            json.dump({"query": query, "collection": collection, "asset_type": asset_type, **item}, stream, ensure_ascii=False)
    return result


def _export_info(settings: Settings, path: Path, candidate: dict) -> dict:
    info = parse_media_info(settings, str(path))["media_info"]
    if info["type"] != "video" or not info["video_duration"] or not info["width"]:
        raise ValueError("剪映下载未通过实际视频流验证。")
    shown = candidate.get("display_seconds")
    if shown is not None and abs(info["video_duration"] - shown) > 1.5:
        raise ValueError("实际视频时长与所选库存卡片不符。")
    return info


def _animated_picture(path: Path, duration: float) -> bool:
    import cv2

    capture = cv2.VideoCapture(str(path))
    reference = None
    try:
        for step in range(12):
            capture.set(cv2.CAP_PROP_POS_MSEC, duration * 1000 * step / 12)
            ok, frame = capture.read()
            if not ok:
                continue
            sample = cv2.resize(frame, (96, 96), interpolation=cv2.INTER_AREA)
            if reference is None:
                reference = sample
            elif (cv2.absdiff(reference, sample).max(axis=2) > 16).sum() >= 12:
                return True
        return False
    finally:
        capture.release()


def _indexed_receipt(settings: Settings, candidate: dict, receipt: dict, description: str, use_case: str) -> dict:
    try:
        index_id = index_downloaded_stock(settings, candidate, receipt, description, use_case)
    except (OSError, sqlite3.Error) as error:
        return {**receipt, "stock_index": {"status": "index_failed", "error": str(error)}}
    return {**receipt, "stock_index": {"status": "indexed", "candidate_id": index_id}}


def _cloud_retry(candidate: dict) -> dict:
    query = str(candidate.get("title") or candidate.get("query") or candidate.get("resource_key") or "").strip()[:100]
    arguments = {"asset_type": candidate.get("asset_type", "video")}
    arguments.update({"query": query} if query else {"collection": "recommended"})
    return {"cloud_lookup": {"tool": "search_jianying_web_stock", "arguments": arguments,
                             **{key: candidate[key] for key in ("resource_key", "cover_key") if key in candidate}}}


def get_web_stock(settings: Settings, candidate_id: str, *, open_login_if_needed: bool = False,
                  refresh: bool = False, fallback_music_seconds: float | None = None,
                  fallback_music_preset: str = "calm", description: str = "", use_case: str = "") -> dict:
    if not re.fullmatch(r"[0-9a-f]{32}", candidate_id):
        raise ValueError("请提供 search_jianying_web_stock 返回的 candidate_id。")
    if any(not isinstance(value, str) or len(value) > 500 for value in (description, use_case)):
        raise ValueError("description 和 use_case 须为不超过 500 字的文字。")
    description, use_case = description.strip(), use_case.strip()
    requested_id = candidate_id
    root = settings.work_root / "stock_web"
    record = root / "candidates" / (candidate_id + ".json")
    indexed = None
    if record.is_file():
        candidate = json.loads(record.read_text(encoding="utf-8"))
        try:
            indexed = read_downloaded_stock(settings, downloaded_stock_id(candidate))
        except (OSError, sqlite3.Error):
            pass  # The original online candidate can still be downloaded.
    else:
        indexed = read_downloaded_stock(settings, requested_id, allow_cloud_id=True)
        if indexed is None:
            raise ValueError("本工作区没有该候选，请重新查询。")
        candidate = indexed["cloud"]
    candidate_id = candidate["candidate_id"]
    if candidate.get("stock_provider") not in (None, "jianying"):
        return {"success": False, "status": "candidate_changed", "next_tool": "search_jianying_web_stock"}
    asset_type = candidate.get("asset_type", "video")
    animated = asset_type == "gif"
    graphic = asset_type in {"sticker", "gif"}
    audio = asset_type in AUDIO_TYPES
    folder = root / "downloads"
    folder.mkdir(parents=True, exist_ok=True)
    extensions = (".mov", ".webm", ".mp4") if graphic else (".wav",) if audio else (".mp4",)
    options = [folder / (candidate_id + suffix) for suffix in extensions]
    known_file = indexed.get("source") if indexed and not refresh else None
    target = Path(known_file) if known_file else next((path for path in options if path.is_file()), options[0])
    cached_music = asset_type == "music" and candidate.get("collection") == "downloaded"
    official_audio = audio and candidate.get("acquisition") == OFFICIAL_AUDIO
    if target.is_file() and not refresh and (indexed is None or indexed["local_available"]):
        info = _web_audio_info(settings, target, candidate) if audio else _export_info(settings, target, candidate)
    else:
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            pending = Path(tmp) / ("export.mov" if graphic else "export.mp4")
            if cached_music:
                pending = _desktop_music_cache().get(candidate.get("resource_key"))
                if pending is None:
                    return {"success": False, "status": "desktop_cached_music_unavailable",
                            "next_tool": "search_jianying_web_stock",
                            **(_cloud_retry(candidate) if indexed else {})}
                result = {"status": "downloaded"}
            else:
                result = _browser(settings, "export", {**candidate, "target": str(pending)})
            if result.get("status") == "authorization_required" and open_login_if_needed:
                return {"success": False, **open_stock_login(), "retry_tool": "get_jianying_web_stock",
                        "retry_arguments": {"candidate_id": requested_id, "refresh": refresh,
                                            **({"description": description} if description else {}),
                                            **({"use_case": use_case} if use_case else {}),
                                            **({"fallback_music_seconds": fallback_music_seconds,
                                                "fallback_music_preset": fallback_music_preset}
                                               if fallback_music_seconds is not None else {})}}
            if result.get("status") != "downloaded":
                if audio and result.get("status") in {"audio_not_added", "audio_access_unavailable"}:
                    if asset_type == "music" and fallback_music_seconds is not None:
                        bed = create_music_bed(settings, fallback_music_seconds, preset=fallback_music_preset)
                        return {"success": True, "status": "music_fallback", "candidate_id": candidate_id,
                                "source": bed["audio_path"], "asset_type": "music", "origin": "local_synthesized",
                                "timeline_field": "bgm.source", "online_failure": result,
                                "next_action": "试听备用配乐，再将 source 填入 bgm 并复核对白和配乐的音量。"}
                    return {**result, "next_tool": "search_jianying_web_stock",
                            **({"alternative_calls": [_music_alternative()]} if asset_type == "music" else {}),
                            "next_action": "可换一条剪映官方候选，或重新搜索相关素材。"}
                if indexed and result.get("status") in {"candidate_changed", "official_download_unavailable",
                                                        "official_audio_unavailable", "stock_media_unavailable"}:
                    return {**result, **_cloud_retry(candidate)}
                return result
            if audio:
                source = Path(tmp) / "audio.wav"
                try:
                    run_ffmpeg(settings, ["-protocol_whitelist", "file", "-i", str(pending), "-map", "0:a:0", "-vn",
                                          "-c:a", "pcm_s16le", str(source)], timeout=120)
                    info = _web_audio_info(settings, source, candidate)
                except (ValueError, RuntimeError):
                    if not official_audio:
                        raise
                    return {"success": False, "status": "official_audio_validation_failed", "candidate_id": candidate_id,
                            "next_action": "音源未通过解码或剪映目录时长核验，请另选候选。"}
                source.replace(target)
            else:
                info = _export_info(settings, pending, candidate)
                if animated and not _animated_picture(pending, info["video_duration"]):
                    return {"success": False, "status": "no_verified_motion", "candidate_id": candidate_id,
                            "next_action": "单独导出后未检测到画面变化。请换一个动态贴纸或 GIF 候选。"}
                extension = result.get("extension", ".mp4")
                if extension not in extensions:
                    return {"success": False, "status": "unexpected_download_format", "extension": extension}
                target = folder / (candidate_id + extension)
                pending.replace(target)
    if audio:
        receipt = {"status": "downloaded", "candidate_id": candidate_id, "source": str(target), "asset_type": asset_type,
                "title": candidate.get("title"),
                **({"origin": "jianying_desktop_music_cache"} if cached_music else
                   {"origin": "jianying_official_audio", "retrieval": OFFICIAL_AUDIO, "source_url": EDITOR} if official_audio else
                   {"origin": "jianying_web_stock_export", "source_url": EDITOR}),
                **{key: candidate[key] for key in ("resource_key", "author", "commercial_marked", "commercial_scope") if key in candidate},
                "media_info": info, "end_ms": round(info["duration"] * 1000),
                "timeline_field": "bgm.source" if asset_type == "music" else "beats[].sound_cues[].source",
                "next_action": "回听音色与台词的配合，将 source 写入对应的音轨并复核实际音量。"}
        return _indexed_receipt(settings, candidate, receipt, description, use_case)
    compositing = overlay_compositing(settings, target, info) if graphic else None
    receipt = {"status": "downloaded", "candidate_id": candidate_id, "source": str(target),
            "asset_type": asset_type,
            **{key: candidate[key] for key in ("title", "resource_key", "cover_key", "acquisition", "commercial_marked", "business_scope", "provider")
               if key in candidate},
            **({"motion_verified": True} if animated else {}),
            **({"import_format": target.suffix[1:], "compositing": compositing,
                "overlay_ready": compositing == "alpha"} if graphic else {}),
            "origin": "jianying_web_stock_export", "source_url": EDITOR, "media_info": info,
            "end_ms": int(info["video_duration"] * 1000),
            **({"next_tool": "index_broll_shots"} if compositing != "opaque" else {}),
            "next_action": ("黑底亮效经预览确认后可指定 blend=screen。请选择合适的光效，滤色会减弱深色细节。"
                            if compositing == "black_screen_candidate" else
                            "本文件背景不透明。请选择有实际透明度的动效。" if compositing == "opaque" else
                            "查看实际画面。可用 stock_index.candidate_id 作为全段 shot_id，或按实见画面和准确区间另存精剪选段。")}
    return _indexed_receipt(settings, candidate, receipt, description, use_case)


def _web_audio_info(settings: Settings, path: Path, candidate: dict) -> dict:
    info = parse_media_info(settings, str(path))["media_info"]
    duration = info["duration"]
    if info["type"] != "audio" or not duration or not info["has_audio"]:
        raise ValueError("剪映授权导出未通过音频流验证。")
    shown = candidate.get("display_seconds")
    tolerance = 1.05 if candidate.get("acquisition") == OFFICIAL_AUDIO else 1.5
    if shown is not None and abs(duration - shown) > tolerance:
        raise ValueError("实际音频时长与所选库存条目不符。")
    return info


if __name__ == "__main__":
    _login_worker(Path(sys.argv[1]))
