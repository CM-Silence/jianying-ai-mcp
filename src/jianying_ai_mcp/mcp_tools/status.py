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
from ..screen_speaker import Membership, narrator_status, voice_menu
from ..screen_local_ocr import available as screen_ocr_available
from ..series_recipes import VERSION
from ..speaker_matte import available as presenter_available
from ..video_observer import observer_status
from .common import run_tool


def _capabilities(settings: Settings, *, production_only: bool = False, check_narrator: bool = False,
                  voice_name: str = "", choose_voice: bool = False, membership: Membership = "unknown") -> dict[str, Any]:
    from ..scene_director import BANKS
    from ..screen_director import ROLES, REVISION, inventory
    browser = runtime_home() / "browsers"
    fonts = [font_path(False), font_path(True)]
    observer = observer_status(settings)
    shared = {
        "package_version": __version__,
        "ai_video": {"tool": "produce_ai_video", "required": ["clips"], "mp4": {"delivery": "mp4"},
                     "transitions": "默认直切。按从 1 开始的 after 指定接缝，可用叠化或闪黑。"},
        "screen_video": {"inspect": "inspect_screen_recording", "tool": "produce_screen_video",
                         "recipe_version": REVISION, "genres": {g: dict(inventory(g)) for g in ROLES},
                         "voice": "已有讲解保留原声。新增旁白默认剪映解说小帅，点名填 voice_name，要求挑选才用 choose_voice。"},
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
            "screen_ocr": {"ready": screen_ocr_available()},
            "managed_browser": str(browser) if (browser / "ready").is_file() else None,
            "font_revision": FONT_REVISION if all(path.is_file() for path in fonts) else None,
        },
    }
    if check_narrator or voice_name.strip():
        shared["screen_video"]["narrator_check"] = narrator_status(name=voice_name)
    if choose_voice and not voice_name.strip():
        shared["screen_video"]["voice_menu"] = voice_menu(membership)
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


async def get_jianying_capabilities(ctx: Context, check_narrator: bool = False, voice_name: str = "",
                                    choose_voice: bool = False, membership: Membership = "unknown") -> dict[str, Any]:
    """检测本机剪映、媒体工具和可选 OpenFilm。check_narrator 或 voice_name 只读朗读目录。用户要求挑选才用 choose_voice 和会员等级 membership。"""
    return await run_tool(ctx, ["读取本机配置", "返回可用能力"],
                          lambda s: _capabilities(s, check_narrator=check_narrator,
                                                  voice_name=voice_name, choose_voice=choose_voice, membership=membership),
                          threaded=True)


async def get_production_capabilities(ctx: Context, check_narrator: bool = False, voice_name: str = "",
                                    choose_voice: bool = False, membership: Membership = "unknown") -> dict[str, Any]:
    """检查本机口播、录屏、AI 视频拼接与后台导出能力。check_narrator 或 voice_name 只查本机朗读目录。要求挑选才用 choose_voice 和 membership。"""
    return await run_tool(ctx, ["检查本机配置", "返回视频制作能力"],
                          lambda s: _capabilities(s, production_only=True, check_narrator=check_narrator,
                                                  voice_name=voice_name, choose_voice=choose_voice, membership=membership),
                          threaded=True)


TOOLS = (get_jianying_capabilities,)
