"""Discover playable video from the editor's shared online material cache or a designated stock folder."""
from __future__ import annotations

import json
import os
import re
from pathlib import Path

from .config import Settings, default_draft_root
from .media_info import MediaProbeError, parse_media_info
from .production_graphics import ProductionError


def is_draft_media(settings: Settings, path: Path) -> bool:
    if path.is_relative_to(settings.draft_root.resolve()):
        return True
    return any(
        parent.name.casefold().startswith("com.lveditor.") and "draft" in parent.name.casefold()
        or (parent / "draft_content.json").is_file() or (parent / "draft_meta_info.json").is_file()
        for parent in (path, *path.parents) if parent.is_dir()
    )


def stock_roots(settings: Settings) -> dict[Path, str]:
    roots = {(settings.work_root / "stock_web/downloads").resolve(): "jianying_web_stock_export"}
    # A moved projects folder can coexist with the default application cache.
    for draft_root in (settings.draft_root, default_draft_root()):
        if draft_root.parent.name.casefold() == "projects":
            cache = draft_root.parent.parent / "Cache" / "onlineMaterial"
            roots[cache.resolve()] = "online_material_cache"
    if settings.jianying_stock_root:
        root = settings.jianying_stock_root.resolve()
        if root.is_absolute() and root != root.parent and not is_draft_media(settings, root):
            roots.setdefault(root, "designated_stock_folder")
        else:
            raise ValueError("JIANYING_STOCK_ROOT 需要指向独立保存剪映素材库下载视频的目录")
    return roots


def stock_origin(roots: dict[Path, str], path: Path) -> str | None:
    return next((origin for root, origin in roots.items() if path.is_relative_to(root)), None)


def web_stock_record(settings: Settings, path: Path) -> dict:
    root = (settings.work_root / "stock_web").resolve()
    if path.parent != root / "downloads" or not re.fullmatch(r"[0-9a-f]{32}", path.stem):
        return {}
    record = root / "candidates" / f"{path.stem}.json"
    return json.loads(record.read_text(encoding="utf-8")) if record.is_file() else {}


def is_stock_scene(entry: dict) -> bool:
    if entry.get("asset_type") in {"sticker", "gif"}:
        return False
    label = " ".join((entry.get("title") or "", entry.get("asset_title") or "", entry.get("description") or ""))
    return not re.search(r"涂鸦背景|卡通背景|动画背景|抽象背景|模板片头|片头模板|彩色图形|动态底板", label)


def stock_scene_keys(entry: dict, path: Path | None = None) -> set[tuple[str, str]]:
    keys = {(field, str(entry[field])) for field in ("asset_id", "resource_key", "cover_key", "shot_id", "candidate_id")
            if entry.get(field)}
    if path is None and entry.get("source"):
        path = Path(entry["source"])
    if path is not None:
        keys.add(("path", str(path.resolve()).casefold()))
    return keys


def register_stock_scene(path: Path, entry: dict, seen: set, label: str) -> None:
    if not is_stock_scene(entry):
        raise ProductionError(f"{label} 是图形或模板背景。场景分屏请选择和台词相关的实景。")
    keys = stock_scene_keys(entry, path)
    if keys & seen:
        raise ProductionError(f"{label} 的库存源已用于另一处分屏。请选择不同实景或保留主讲画面。")
    seen.update(keys)


def _video_candidate(file: Path) -> bool:
    if file.suffix:
        return file.suffix.lower() in {".mp4", ".mov", ".m4v", ".mkv", ".webm", ".avi", ".ts", ".mxf"}
    with file.open("rb") as stream:
        header = stream.read(12)
    return header[4:8] == b"ftyp" or header.startswith(b"\x1aE\xdf\xa3") or header[8:12] == b"AVI "


def list_stock_videos(settings: Settings, *, offset: int = 0, limit: int = 50) -> dict:
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 100:
        raise ValueError("offset 须为非负整数，limit 为 1–100")
    roots = stock_roots(settings)
    videos = []
    editor_candidates = []
    seen = set()
    unreadable = 0
    for root, origin in roots.items():
        if not root.is_dir() or is_draft_media(settings, root):
            continue
        for base, dirs, files in os.walk(root):
            folder = Path(base)
            if is_draft_media(settings, folder):
                dirs.clear()
                continue
            dirs[:] = sorted(d for d in dirs if not (folder / d).is_symlink() and (folder / d).resolve().is_relative_to(root))
            for name in sorted(files):
                path = (folder / name).resolve()
                if not path.is_relative_to(root) or path in seen or is_draft_media(settings, path):
                    continue
                seen.add(path)
                try:
                    if not _video_candidate(path):
                        continue
                    info = parse_media_info(settings, str(path))["media_info"]
                except (OSError, MediaProbeError):
                    unreadable += 1
                    if origin == "online_material_cache" and path.suffix.lower() == ".mp4":
                        editor_candidates.append({"source": str(path), "origin": origin})
                    continue
                if info["type"] == "video" and info["duration_ms"]:
                    videos.append({"source": str(path), "origin": origin, "duration_ms": info["duration_ms"]})
    return {"videos": videos[offset:offset + limit], "total": len(videos), "unreadable": unreadable,
            "needs_editor_preview": editor_candidates[offset:offset + limit], "editor_candidate_count": len(editor_candidates),
            "locations": [{"path": str(p), "origin": origin, "exists": p.is_dir()} for p, origin in roots.items()]}
