"""Owner-configured defaults for recurring footage directories, shared across MCP clients."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

from .file_io import atomic_text_writer
from .openfilm_runtime import runtime_home


def _registry() -> Path:
    # Do not discover policy files in footage, the caller's cwd or project history.
    return runtime_home() / "episode-sources.json"


def _local_dir(raw: str, *, exists: bool) -> Path:
    path = Path(raw).expanduser()
    if not path.is_absolute() or str(path).startswith(("//", "\\\\")):
        raise ValueError("请指定本机实拍目录的绝对路径")
    resolved = path.resolve()
    if (resolved == resolved.parent or str(resolved).startswith(("//", "\\\\"))
            or (exists and not resolved.is_dir())):
        raise ValueError("请指定具体的本机实拍目录，不能使用整个磁盘")
    return resolved


def _projects() -> dict[Path, str | None]:
    path = _registry()
    if not path.is_file():
        return {}
    raw = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict) or raw.get("version") != 1 or not isinstance(raw.get("projects"), dict):
        raise ValueError("本机口播素材配置无效，请检查 episode-sources.json")
    result = {}
    for name, snapshot in raw["projects"].items():
        if snapshot is not None and (not isinstance(snapshot, str) or not re.fullmatch("[0-9a-f]{64}", snapshot)):
            raise ValueError("口播素材包编号无效")
        directory = _local_dir(name, exists=False)
        if directory != Path(name) or directory in result:
            raise ValueError("口播目录发生变化或存在重复配置，请重新核对来源")
        result[directory] = snapshot
    return result


def source_policy(paths: list[Path], requested: bool | None) -> dict:
    """Only one owner-approved root can supply a default. No title, model or filename heuristics."""
    projects = _projects()
    roots = sorted(projects, key=lambda p: -len(p.parts))
    matches = {next((p for p in roots if path.is_relative_to(p)), None)
               for path in (entry.resolve() for entry in paths)}
    project = next(iter(matches)) if len(matches) == 1 else None
    enabled = project is not None if requested is None else requested
    # Adding another directory must not silently turn an offline shelf into a
    # network lookup, even when the caller repeats the workflow permission.
    if enabled and len(matches) > 1 and any(projects.get(p) for p in matches if p is not None):
        return {"source_scope": "provided_only", "origin": "request", "library": "disabled",
                "notice": "本批混用了固定素材包目录与其他来源。仅用自有素材，未跨目录取材或在线补齐。"}
    snapshot = projects.get(project) if project and enabled else None
    result = {
        "source_scope": "workflow" if enabled else "provided_only",
        "origin": "request" if requested is not None else "project" if project else "default",
        "library": "pinned" if snapshot else "search" if enabled else "disabled",
    }
    if snapshot:
        result["snapshot"] = snapshot
    if project and not enabled:
        result["notice"] = ("本次 provided_only 已关闭目录预设的剪映分镜素材、配乐和动作声。"
                            "仅在明确限制整片来源时使用。若只指定主讲片源，请省略 source_scope 和 include_jianying 重新进料。")
    elif not enabled and requested is None:
        result["notice"] = "本批未匹配同一已授权目录，仅用自有素材。允许使用剪映库时可显式传 source_scope=workflow。"
    return result


def checked_policy(catalog: dict) -> dict:
    """Do not promote old batches. A revoked grant or changed snapshot requires a new intake."""
    enabled = catalog["local_edit"]["include_jianying"]
    scope = "workflow" if enabled else "provided_only"
    saved = catalog.get("source_policy")
    if saved is None:
        return {"source_scope": scope, "origin": "legacy_batch", "library": "search" if enabled else "disabled"}
    if not isinstance(saved, dict) or saved.get("source_scope") != scope:
        raise ValueError("批次素材范围不一致，请重新进料")
    if enabled:
        paths = [Path(row["media_path"]) for row in catalog["sources"]]
        current = source_policy(paths, True if saved.get("origin") == "request" else None)
        if saved != current:
            raise ValueError("实拍目录的剪映库许可或素材包已变化，请重新进料。未尝试在线取材")
    return saved


def configure(argv: list[str]) -> dict:
    """Local owner command only. No MCP tool can grant new persistent defaults."""
    parser = argparse.ArgumentParser(prog="jianying-ai-mcp episode-sources")
    actions = parser.add_subparsers(dest="action", required=True)
    grant = actions.add_parser("allow", help="允许此目录下的本期口播按需使用剪映库")
    grant.add_argument("directory")
    grant.add_argument("--pin-from", help="仅取此 stock_web 中通过核对的内置素材，后续不再联网补齐")
    actions.add_parser("forget", help="移除此目录默认许可，保留旧草稿依赖").add_argument("directory")
    actions.add_parser("show", help="列出本机已配置的实拍目录")
    args = parser.parse_args(argv)
    projects = _projects()
    if args.action == "allow":
        directory = _local_dir(args.directory, exists=True)
        snapshot = None
        if args.pin_from:
            from .series_stock import pin_library
            snapshot = pin_library(_local_dir(args.pin_from, exists=True))
        projects[directory] = snapshot
    elif args.action == "forget":
        projects.pop(_local_dir(args.directory, exists=False), None)
    path = _registry()
    data = {"version": 1, "projects": {str(p): key for p, key in projects.items()}}
    if args.action != "show":
        path.parent.mkdir(exist_ok=True, parents=True)
        with atomic_text_writer(path) as out:
            json.dump(data, out, ensure_ascii=False, indent=2)
    return {"path": str(path), **data}
