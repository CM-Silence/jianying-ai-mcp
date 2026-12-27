from __future__ import annotations

from typing import Any

from mcp.server.fastmcp import Context

from .. import __version__
from ..capabilities import capability_report
from ..config import Settings
from ..desktop_runtime import headless_export_status
from ..draft_crypto import crypto_status
from ..narration import narration_status
from ..managed_fonts import FONT_REVISION, font_path
from ..openfilm import openfilm_status
from ..openfilm_runtime import runtime_home
from ..series_recipes import VERSION
from ..speaker_matte import available as presenter_available
from ..video_observer import observer_status
from .common import run_tool


def _capabilities(settings: Settings, *, production_only: bool = False) -> dict[str, Any]:
    from ..scene_director import BANKS
    from ..screen_director import ROLES, REVISION, inventory
    browser = runtime_home() / "browsers"
    fonts = [font_path(False), font_path(True)]
    observer = observer_status(settings)
    shared = {
        "package_version": __version__,
        "screen_video": {"inspect": "inspect_screen_recording", "tool": "produce_screen_video",
                         "recipe_version": REVISION, "genres": {g: dict(inventory(g)) for g in ROLES},
                         "voice": "剪映曼波讲故事，未接入时仅导出画面校样"},
        "talking_head": {
            "tool": "produce_talking_head", "recipe_version": VERSION,
            "motion_library": {bank: len(choices) for bank, choices in BANKS.items()},
            "required": ["sources", "episode_title"], "mp4": {"delivery": "mp4"},
            "source_scope": "只提供实拍时省略，继承本机目录许可。按 source_report 核对实际使用与降级。",
        },
        "paths": {
            "draft_root": str(settings.draft_root),
            "work_root": str(settings.work_root),
            "jianying_exe": str(settings.jianying_exe) if settings.jianying_exe else None,
        },
        "installation": {
            "stdio_config": str(runtime_home() / "mcp-stdio.json") if (runtime_home() / "mcp-stdio.json").is_file() else None,
            "production_config": (str(runtime_home() / "mcp-production.json")
                                  if (runtime_home() / "mcp-production.json").is_file() else None),
            "ffmpeg": str(settings.ffmpeg_exe) if settings.ffmpeg_exe else None,
            "ffprobe": str(settings.ffprobe_exe) if settings.ffprobe_exe else None,
            "yt_dlp": str(settings.yt_dlp_exe) if settings.yt_dlp_exe else None,
            "local_asr": observer["transcription"]["local_whisper"],
            "whole_presenter": {"ready": presenter_available()},
            "managed_browser": str(browser) if (browser / "ready").is_file() else None,
            "font_revision": FONT_REVISION if all(path.is_file() for path in fonts) else None,
        },
    }
    if production_only:
        return {**shared, "profile": "production", "headless_export": headless_export_status(settings)}
    return {
        **shared, "capabilities": capability_report(settings),
        "video_observer": observer,
        "narration": narration_status(),
        "encrypted_draft_reader": crypto_status(settings),
        "openfilm": openfilm_status(settings),
        "jianying_desktop": {
            "configured": settings.jianying_tool_exe is not None,
            "executable": str(settings.jianying_tool_exe) if settings.jianying_tool_exe else None,
            "probe_tool": "probe_jianying_desktop",
        },
        "recommended_modes": ["creative", "strict", "reference"],
    }


async def get_jianying_capabilities(ctx: Context) -> dict[str, Any]:
    """检测本机剪映、媒体工具和可选 OpenFilm 运行时。"""
    return await run_tool(ctx, ["读取本机配置", "返回可用能力"], _capabilities, threaded=True)


async def get_production_capabilities(ctx: Context) -> dict[str, Any]:
    """检查本机口播配方、转写、完整人物模型和后台导出能力。"""
    return await run_tool(ctx, ["检查本机配置", "返回口播制作能力"],
                          lambda s: _capabilities(s, production_only=True), threaded=True)


TOOLS = (get_jianying_capabilities,)
