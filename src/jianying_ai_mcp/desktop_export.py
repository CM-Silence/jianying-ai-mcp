from __future__ import annotations

import json
import math
import os
import re
import shutil
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory, gettempdir, mkdtemp
from threading import Lock
from typing import Any, Literal
from uuid import uuid4

from pyJianYingDraft import FontType

from .config import Settings
from .desktop_runtime import (HEADLESS_ENGINE_VERSION, DesktopToolError, _capture, _environment,
                              diagnose_desktop_draft, export_adapter, headless_export_status, probe_desktop, run_jianying_cli)
from .draft_crypto import load_draft_json
from .media_info import parse_media_info
from .production_styles import SPEAKER_DISPLAY, SPEAKER_FONT, STYLES, jianying_font_file


DesktopExportResolution = Literal["720P", "1080P", "2K", "4K", "original"]
_SHORT_EDGES = {"720P": 720, "1080P": 1080, "2K": 1440, "4K": 2160}
_FPS_LABELS = {24: "24", 25: "25", 29.97: "29.97", 30: "30", 50: "50", 59.94: "59.94", 60: "60", 120: "120"}
_FPS_TOLERANCE = 0.012
_EXPORT_LOCK = Lock()


@contextmanager
def _desktop_session_lock():
    if not _EXPORT_LOCK.acquire(blocking=False):
        raise DesktopToolError("已有一个剪映桌面导出任务正在运行。")
    try:
        # Independent MCP clients and the HTTP service share one interactive desktop.
        with (Path(gettempdir()) / "jianying-ai-mcp-export.lock").open("a+b") as gate:
            try:
                if os.name == "nt":
                    import msvcrt
                    gate.seek(0)
                    msvcrt.locking(gate.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(gate, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as exc:
                raise DesktopToolError("另一个 MCP 会话正在使用剪映导出窗口。") from exc
            yield
    finally:
        _EXPORT_LOCK.release()


def _local_draft(settings: Settings, name: str) -> Path:
    if not name.strip() or name in {".", ".."} or re.search(r'[<>:"/\\|?*\x00-\x1f]', name):
        raise DesktopToolError("draft_name 必须是剪映中的完整草稿目录名。")
    root = settings.draft_root.resolve()
    if not root.is_dir():
        raise DesktopToolError(f"剪映草稿目录不存在：{root}")
    path = next((entry for entry in root.iterdir() if entry.name == name), None)
    if path is None or not path.is_dir() or path.is_symlink() or path.resolve() != path:
        raise DesktopToolError(
            f"在剪映草稿目录中找不到名称完全匹配的本地草稿「{name}」。当前目录为 {root}。"
            "请与创建时返回的 draft_path 核对，命令行导出需沿用同一份 --config。"
        )
    return path


def _prepare_output(settings: Settings) -> tuple[str, Path]:
    destination = settings.work_root.resolve() / "desktop-exports"
    if destination.resolve() != destination:
        raise DesktopToolError(f"剪映导出目录不能是文件系统链接：{destination}")
    destination.mkdir(parents=True, exist_ok=True)
    job = Path(mkdtemp(prefix="job-", dir=destination)).resolve()
    title = f"render-{uuid4().hex}"
    return title, job / f"{title}.mp4"


def _verify_video(settings: Settings, output: Path, *, short_edge: int, framerate: float) -> dict[str, Any]:
    try:
        info = parse_media_info(settings, str(output))["media_info"]
    except (OSError, ValueError, KeyError) as exc:
        raise DesktopToolError(f"导出的 MP4 无法通过 ffprobe 检查，文件保留于 {output}。{exc}") from exc

    width, height = info.get("width"), info.get("height")
    duration, fps = info.get("duration"), info.get("frame_rate")
    format_names = (info.get("format") or "").split(",")
    if info.get("has_video") is not True or "mp4" not in format_names or not duration or not math.isfinite(duration) or duration <= 0:
        raise DesktopToolError(f"导出文件不是可验证的有效 MP4 视频，文件保留于 {output}。")
    if not width or not height or min(width, height) != short_edge:
        raise DesktopToolError(f"导出尺寸为 {width}×{height}，预期短边为 {short_edge} 像素。文件保留于 {output}。")
    if fps is None or not math.isclose(fps, framerate, rel_tol=0, abs_tol=_FPS_TOLERANCE):
        raise DesktopToolError(f"导出文件帧率为 {fps} fps，预期 {framerate} fps。文件保留于 {output}。")
    return info


def manual_export(draft: Path, reason: str) -> dict[str, Any]:
    detail = reason.strip().splitlines()[-1] if reason.strip() else "剪映未完成自动导出"
    if "no usable jianying window" in reason.lower() or "no window titled" in reason.lower():
        detail = "未找到可操作的剪映窗口"
    elif "is covered by hwnd=" in reason.lower():
        detail = "剪映的导出按钮被其他窗口遮挡"
    return {"success": False, "status": "manual_export_required", "draft_ready": True,
            "next_action": "manual_export_in_jianying",
            "draft_name": draft.name, "draft_path": str(draft), "error": reason, "reason": detail,
            "user_message": f"需要手动导出（{detail}）。请在剪映首页打开草稿「{draft.name}」，点击右上角「导出」。草稿位置为 {draft}。"}


def export_or_handoff(settings: Settings, draft_name: str, *, series_job_id: str | None = None,
                      headless_only: bool = False, **options) -> dict[str, Any]:
    draft = _local_draft(settings, draft_name)
    if headless_only and not settings.headless_export_home:
        return manual_export(draft, "精简生产服务需要剪映后台引擎，草稿已保留")
    try:
        result = export_desktop_mp4(settings, draft_name, **options)
    except (OSError, RuntimeError, ValueError) as exc:
        return manual_export(draft, str(exc))
    if series_job_id and result.get("success"):
        from .series_review import review_arguments
        try:
            result.update(review_arguments(settings, draft, series_job_id, result["output_path"]))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            result.update(review_required=True, review_notice="未能与本次草稿核对审片计划，请按实际成片手动核对时码。")
    return result


def export_draft_at_canvas(settings: Settings, draft: Path, width: int, height: int, fps: int) -> dict:
    resolution = {720: "720P", 1080: "1080P", 1440: "2K", 2160: "4K"}.get(min(width, height))
    if resolution is None and settings.headless_export_home is None:
        return manual_export(draft, f"剪映自动导出菜单没有所需的 {width}×{height} 尺寸。")
    return export_or_handoff(settings, draft.name, resolution=resolution or "original", framerate=fps)


def _diagnose(settings: Settings, draft: Path) -> dict:
    diagnosis = diagnose_desktop_draft(settings, str(draft))
    if diagnosis.get("ok") is not True:
        detail = "\n".join(str(error)[:300] for error in (diagnosis.get("errors") or [])[:3])
        raise DesktopToolError(f"剪映草稿完整性检查未通过，导出已停止。草稿路径 {draft}\n{detail}".rstrip())
    return diagnosis


def _check_headless_frame_count(settings: Settings, output: Path, info: dict, duration_us: int,
                               fps: float, timeout: int) -> dict:
    frames = duration_us * fps / 1_000_000
    expected = round(frames)
    count = info.get("video_frames")
    if abs(frames - expected) > fps / 1_000_000 or count == expected:
        return info
    # 11.6 sometimes encodes an extra picture starting exactly at the timeline end
    # when the last boundary rounds up to an integer microsecond. Preserve the AAC stream.
    if count != expected + 1 or not settings.ffmpeg_exe:
        raise DesktopToolError(f"后台导出帧数为 {count}，草稿预期 {expected} 帧。文件位于 {output}。")
    env = _environment(settings)
    reordered = _capture(settings.ffprobe_exe, ["-v", "error", "-select_streams", "v:0", "-show_entries",
                         "stream=has_b_frames", "-of", "csv=p=0", str(output)], env, timeout=30)
    if reordered.strip() != "0":
        raise DesktopToolError(f"后台引擎多写了一帧，视频含重排序帧，保留原文件供检查：{output}")
    trimmed = output.with_suffix(".trim.mp4")
    try:
        _capture(settings.ffmpeg_exe, ["-nostdin", "-v", "error", "-n", "-i", str(output), "-map", "0",
                 "-c", "copy", "-bsf:v", f"noise=drop='gte(n,{expected})'", "-movflags", "+faststart", str(trimmed)],
                 env, timeout=timeout)
        checked = _verify_video(settings, trimmed, short_edge=min(info["width"], info["height"]), framerate=fps)
        if checked["video_frames"] != expected or checked["has_audio"] != info["has_audio"]:
            raise DesktopToolError(f"尾帧修正校验失败，已保留原生导出文件：{output}")
        trimmed.replace(output)
    finally:
        trimmed.unlink(missing_ok=True)
    return parse_media_info(settings, str(output))["media_info"]


def _bind_headless_fonts(data: dict[str, Any]) -> bool:
    # The draft SDK writes a resource ID with a drive placeholder. The Windows
    # headless renderer needs a concrete file to render that face.
    names = {style.font for style in STYLES.values()} | {SPEAKER_FONT, SPEAKER_DISPLAY}
    fonts = {meta.resource_id: meta for meta in (FontType[name].value for name in names)}
    resolved: dict[str, Path | None] = {}
    changed = False
    for material in (data.get("materials") or {}).get("texts") or []:
        raw = material.get("content")
        try:
            body = json.loads(raw) if isinstance(raw, str) else None
        except json.JSONDecodeError:
            continue
        if not isinstance(body, dict):
            continue
        updated = False
        for run in body.get("styles") or []:
            font = run.get("font") if isinstance(run, dict) else None
            if not isinstance(font, dict) or font.get("path") not in (None, "", "D:"):
                continue
            resource_id = font.get("id")
            if not isinstance(resource_id, str) or resource_id not in fonts:
                continue
            if resource_id not in resolved:
                resolved[resource_id] = jianying_font_file(fonts[resource_id])
            if path := resolved[resource_id]:
                font["path"] = path.resolve().as_posix()
                updated = True
        if updated:
            material["content"] = json.dumps(body, ensure_ascii=False)
            changed = True
    missing = [fonts[resource_id].name for resource_id, path in resolved.items() if path is None]
    if missing:
        raise DesktopToolError(f"后台导出缺少本机字库：{'、'.join(missing)}。请在剪映字体面板下载对应字体后重试。")
    return changed


def _export_headless(settings: Settings, draft: Path, resolution: DesktopExportResolution,
                     framerate: float, timeout: int) -> dict[str, Any]:
    status = headless_export_status(settings)
    if not status["ready"]:
        raise DesktopToolError(status["reason"])
    home = Path(status["home"])
    if settings.work_root.resolve().is_relative_to(draft):
        raise DesktopToolError("后台导出工作目录须位于源草稿目录之外。")
    _, output = _prepare_output(settings)
    with TemporaryDirectory(dir=output.parent, prefix="snapshot-") as temp:
        snapshot = Path(temp) / draft.name
        shutil.copytree(draft, snapshot)
        content = next((snapshot / n for n in ("draft_content.json", "draft_info.json") if (snapshot / n).is_file()), None)
        if content is None:
            raise DesktopToolError("草稿缺少时间线正文。")
        if any((snapshot / "Timelines").glob("*/draft_content.json")):
            raise DesktopToolError("此草稿包含独立子时间线，后台引擎尚未验证其合成结果。")
        data = load_draft_json(settings, content).content
        version = str(data.get("new_version", ""))
        if not re.fullmatch(r"\d+\.\d+\.\d+", version) or tuple(map(int, version.split("."))) > (189, 0, 0):
            raise DesktopToolError(f"后台引擎 {HEADLESS_ENGINE_VERSION} 尚未验证草稿结构版本 {version!r}。")
        canvas = data.get("canvas_config") or {}
        w, h = canvas.get("width"), canvas.get("height")
        duration = data.get("duration")
        if not all(type(v) is int and v > 0 for v in (w, h, duration)):
            raise DesktopToolError("草稿缺少有效的画布尺寸或时长。")
        diagnosis = _diagnose(settings, snapshot)
        if diagnosis.get("editor_audio_references"):
            raise DesktopToolError("草稿含需要剪映在线解析的音乐，后台导出需要可读取的本地音源。")
        if resolution == "original":
            if w % 2 or h % 2:
                raise DesktopToolError(f"原尺寸 {w}×{h} 需要偶数宽高才能原样编码为 MP4。")
            width, height = w, h
        else:
            edge = _SHORT_EDGES[resolution]
            width, height = (max(2, 2 * round(v * edge / min(w, h) / 2)) for v in (w, h))
        if _bind_headless_fonts(data):
            content.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        args = ["-ex", str(content), "-o", str(output), "--jy-dir", str(home / "engine"),
                "--size", f"{width}x{height}", "--fps", _FPS_LABELS[framerate], "--timeout", str(timeout)]
        _capture(home / "jy-draftc.exe", args, _environment(settings), cwd=output.parent,
                 timeout=timeout, output_tail_only=True)
    if not output.is_file() or output.resolve() != output or output.stat().st_size == 0:
        raise DesktopToolError(f"后台导出没有生成预期的 MP4：{output}")
    info = _verify_video(settings, output, short_edge=min(width, height), framerate=framerate)
    info = _check_headless_frame_count(settings, output, info, duration, framerate, timeout)
    seconds = info.get("video_duration") or info["duration"]
    if (info["width"], info["height"]) != (width, height) or abs(seconds - duration / 1e6) > 1.01 / framerate:
        raise DesktopToolError(f"后台导出画幅或视频时长与草稿不符，请检查 {output}。")
    if any(t.get("type") == "audio" and t.get("segments") for t in data.get("tracks", [])) and not info.get("has_audio"):
        raise DesktopToolError(f"后台导出缺少草稿所需的音轨，请检查 {output}。")
    return {"success": True, "export_backend": "jianying", "adapter": "windows_headless",
            "engine_version": HEADLESS_ENGINE_VERSION, "draft_name": draft.name, "draft_path": str(draft),
            "output_path": str(output), "resolution": resolution, "framerate": framerate, "media_info": info}


def export_desktop_mp4(
    settings: Settings,
    draft_name: str,
    *,
    resolution: DesktopExportResolution = "1080P",
    framerate: float = 30,
    timeout: int = 1800,
    allow_unverified_version: bool = False,
) -> dict[str, Any]:
    """Export a local draft through Jianying Desktop and verify the resulting MP4."""
    if resolution not in _SHORT_EDGES and resolution != "original":
        raise DesktopToolError("resolution 必须是 720P、1080P、2K、4K 或 original。")
    if framerate not in _FPS_LABELS:
        raise DesktopToolError("framerate 必须是 24、25、29.97、30、50、59.94、60 或 120。")
    if type(timeout) is not int or not 1 <= timeout <= 3600:
        raise DesktopToolError("timeout 必须为 1 到 3600 的整数秒。")
    if settings.ffprobe_exe is None or not settings.ffprobe_exe.is_file():
        raise DesktopToolError("桌面导出需要 ffprobe 验证成片。请设置 JIANYING_FFPROBE 或将 ffprobe 加入 PATH。")
    if settings.headless_export_home is not None:
        return _export_headless(settings, _local_draft(settings, draft_name), resolution, framerate, timeout)
    if resolution == "original":
        raise DesktopToolError("原画布尺寸导出需要剪映后台引擎。请检查 probe_jianying_desktop 的 headless_export。")
    with _desktop_session_lock():
        draft = _local_draft(settings, draft_name)
        status = probe_desktop(settings)
        installed_version = status.get("installed_version")
        baseline = status.get("desktop_version_baseline")
        baseline_matched = bool(installed_version and installed_version == baseline)
        ready = status.get("desktop_export_ready") is True
        adapter = status.get("desktop_export_adapter") or export_adapter(status.get("platform"), installed_version)
        use_unverified_version = (
            allow_unverified_version is True
            and status.get("desktop_export_prerequisites_ok") is True
            and isinstance(installed_version, str) and bool(installed_version.strip())
            and isinstance(baseline, str) and bool(baseline.strip())
            and installed_version != baseline
        )
        if not ready and not use_unverified_version:
            reason = status.get("desktop_export_reason") or f"检测到的剪映版本为 {installed_version or '未检测到'}。"
            raise DesktopToolError(f"桌面导出前置检查未通过。{reason}")
        diagnosis = _diagnose(settings, draft)

        title, output = _prepare_output(settings)
        draft_arg = [f"--draft={draft_name}"] if draft_name.startswith("-") else ["--draft", draft_name]
        args = [
            "export", *draft_arg, "--title", title, "--output-dir", str(output.parent),
            "--resolution", resolution, "--format", "MP4", "--framerate", _FPS_LABELS[framerate],
            "--timeout", str(timeout),
        ]
        try:
            if adapter == "windows_uia":
                if framerate not in (24, 25, 30, 50, 60):
                    raise DesktopToolError(f"旧版 UIA 导出支持 24、25、30、50、60 fps，当前为 {framerate:g}")
                interpreter = settings.jianying_tool_exe.with_name("python.exe")
                _capture(interpreter, [str(Path(__file__).with_name("desktop_legacy.py")), draft_name, str(output),
                                       resolution, str(int(framerate)), str(timeout)], _environment(settings), timeout=timeout)
                result = {"exported": True, "output": str(output)}
            else:
                result = run_jianying_cli(settings, args, timeout=timeout)
        except DesktopToolError as exc:
            covered = "is covered by hwnd=" in str(exc).lower()
            detail = f"{exc}\n其他窗口挡住了剪映的导出按钮。" if covered else str(exc)
            raise DesktopToolError(f"剪映桌面导出失败。任务目录 {output.parent}\n{detail}") from exc
        reported = result.get("output")
        if (result.get("exported") is not True or not isinstance(reported, str) or Path(reported) != output
                or output.is_symlink() or output.resolve() != output or not output.is_file() or output.stat().st_size <= 0):
            raise DesktopToolError(f"剪映未返回本次任务预期的 MP4：{output}")
        media_info = _verify_video(settings, output, short_edge=_SHORT_EDGES[resolution], framerate=framerate)
        response = {
            "success": True,
            "draft_name": draft_name,
            "draft_path": str(draft),
            "output_path": str(output),
            "resolution": resolution,
            "framerate": framerate,
            "media_info": media_info,
            "installed_version": installed_version,
            "desktop_version_baseline": baseline,
            "desktop_version_baseline_matched": baseline_matched,
            "export_backend": "jianying", "adapter": adapter or "native_dialog",
        }
        if not ready and use_unverified_version:
            response["version_notice"] = f"本次产物已通过文件校验。所用剪映版本 {installed_version} 超出桌面导出基线 {baseline}。"
        if diagnosis.get("editor_audio_references"):
            response["editor_audio_references"] = diagnosis["editor_audio_references"]
            response["preflight_warnings"] = diagnosis["warnings"]
        return response
