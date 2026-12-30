from __future__ import annotations

from typing import Any, Literal

from mcp.server.fastmcp import Context

from ..ai_video import ClipTransition, produce_ai_video as join_clips
from .common import run_tool


async def produce_ai_video(
    clips: list[str], ctx: Context, name: str | None = None, workspace: str | None = None,
    transitions: list[ClipTransition] | None = None, delivery: Literal["draft", "mp4"] = "draft",
) -> dict[str, Any]:
    """按 clips 的顺序拼接已生成的 AI 视频。传本地视频绝对路径，保留原声和重复片段，画布跟随第一段。
    默认直切。仅在需要的位置传 transitions，例如 [{"after":2,"name":"叠化","duration_s":0.4}]
    表示第二段接第三段，支持叠化、闪黑，时长 0.1–1 秒。默认新建可编辑草稿，name 可省略。
    默认写入已配置的草稿库，workspace 可填本机绝对目录，单独存放本次草稿和导出。
    转场使用独立无声视频轨，可删除。需保留原片和 transition_dir 内的转场素材。
    要成片加 delivery="mp4"。不生成视频，不转写、不配音、不联网取材。"""
    return await run_tool(ctx, ["核对本地视频和接缝", "按顺序拼接并检查交付结果"],
                          lambda settings: join_clips(settings, clips, name=name, workspace=workspace,
                                                      transitions=transitions, delivery=delivery), threaded=True)


TOOLS = (produce_ai_video,)
