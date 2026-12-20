from __future__ import annotations

from typing import Any, Literal

from mcp.server.fastmcp import Context

from ..desktop_export import export_or_handoff
from ..desktop_runtime import diagnose_desktop_draft, probe_desktop
from .common import run_tool


async def probe_jianying_desktop(ctx: Context) -> dict[str, Any]:
    """排查剪映原生导出后端和草稿目录。根据 headless_export.ready 与 desktop_export_ready 判断可用性。"""
    return await run_tool(
        ctx, ["检查剪映原生导出配置", "返回后端可用性"], probe_desktop, threaded=True,
    )


async def diagnose_jianying_draft(draft_path: str, ctx: Context) -> dict[str, Any]:
    """只读诊断本地草稿目录中的时间线、素材路径和引用。用 ok、errors 和 warnings 判断诊断结论。"""
    return await run_tool(
        ctx,
        ["检查本地草稿", "返回诊断结果"],
        lambda settings: diagnose_desktop_draft(settings, draft_path),
        threaded=True,
    )


async def export_jianying_mp4(
    draft_name: str,
    ctx: Context,
    resolution: Literal["720P", "1080P", "2K", "4K", "original"] = "1080P",
    framerate: float = 30,
    timeout: int = 1800,
    allow_unverified_version: bool = False,
    series_job_id: str | None = None,
) -> dict[str, Any]:
    """使用已配置的后台剪映引擎导出并校验 MP4，可选 original 保留草稿画幅。未配置时使用桌面。收到 manual_export_required 时交还草稿名、路径和原因。
    口播建稿返回 export_args 时原样提交。series_job_id 只用本次建稿返回值，用于生成 review_args_path 和 dialogue_args_paths，不自动运行审片或发布。
    """
    return await run_tool(
        ctx,
        ["预检草稿并调用剪映导出", "返回导出结果或手动导出的草稿名"],
        lambda settings: export_or_handoff(
            settings,
            draft_name,
            resolution=resolution,
            framerate=framerate,
            timeout=timeout,
            series_job_id=series_job_id,
            allow_unverified_version=allow_unverified_version,
        ),
        threaded=True,
    )


async def export_episode_mp4(draft_name: str, ctx: Context, series_job_id: str | None = None) -> dict[str, Any]:
    """分步制作才用。原样提交本次建稿的 export_args，按统一规格后台导出。未配置引擎则交还草稿。"""
    return await run_tool(ctx, ["检查本次口播草稿", "返回成片或交接提示"],
                          lambda s: export_or_handoff(s, draft_name, series_job_id=series_job_id, headless_only=True),
                          threaded=True)


TOOLS = (probe_jianying_desktop, diagnose_jianying_draft, export_jianying_mp4)
