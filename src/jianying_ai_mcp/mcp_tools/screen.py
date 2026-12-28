from __future__ import annotations

from typing import Literal

from mcp.server.fastmcp import Context

from ..screen_director import Brief, Genre
from ..screen_production import inspect_recording, produce_screen
from .common import run_tool


async def inspect_screen_recording(source: str, genre: Genre, ctx: Context, workspace: str | None = None,
                                   start: float | None = None, end: float | None = None,
                                   keywords: list[str] | None = None, script_lines: list[str] | None = None) -> dict:
    """先看本机录屏。software 软件教程，horror 恐怖游戏。返回带秒数拼图和原图路径，无需语音转写。
    workspace 传本机工作目录，抽帧和草稿都留在该目录。小字或转折传 start、end 秒复看。
    有定稿时总览传 script_lines（这支片的逐句文案），先看 source_candidates、candidate_sheets 和游戏的 sequence_sheets
    再定时码。regions_path 提供候选框，keywords 可由 Windows 离线查找当前时段的短词。"""
    return await run_tool(ctx, ["本地取样", "列出原片时码与事实字段"],
                          lambda s: inspect_recording(s, source, genre, workspace=workspace, start=start, end=end,
                                                      keywords=keywords, script_lines=script_lines),
                          threaded=True)


async def produce_screen_video(brief: Brief | str, ctx: Context, workspace: str | None = None,
                               delivery: Literal["plan", "draft", "preview", "mp4"] = "plan",
                               voice_path: str | None = None) -> dict:
    """录屏介绍。brief 是事实对象或其本机绝对 JSON 路径，含 source、genre、title、facts、original_audio。
    facts 仅填已核实的原片起止秒、子主题、用途、文案及可展示区域，见 inspect_screen_recording。
    依赖界面原字时在 on_screen 填可逐字核对的短词。label 直接上屏，不写镜头备注。
    默认完整讲述，不按短视频限时。明确要精华才用 brief.edit_intent=highlights，用户有时长要求才填
    brief.duration_range_s=[最短秒数,最长秒数]。用 runtime.chapters 核对各子题、遗漏和留白。
    workspace 指定本机输出目录。源片已有讲解填 brief.use_source_speech=true，免选音色。
    需新配音且未提音色默认剪映解说小帅。用户点名填 brief.voice_name，要求挑选才传 brief.choose_voice=true
    和 brief.membership（free / pro / unknown），展示名字和特点后等用户选。voice_path 是逐句音轨清单或纯朗读草稿 JSON。
    先用 plan 看 evidence_sheets，逐行确认子主题、源区间和焦点。source_candidates 提示更清晰的同图、
    旁白里出现的屏幕文字和暗处亮点，须复核原片后再选。draft 生成新草稿，
    preview 导出画面校样。source-audio-*.wav 是本地录屏原声切片，工具不合成语音。
    mp4 缺音轨或关键证据时停止。不要代签。"""
    return await run_tool(ctx, ["核实录屏与旁白", "按题材装配并回读", "返回复核点"],
                          lambda s: produce_screen(s, brief, delivery=delivery, workspace=workspace,
                                                   voice_path=voice_path), threaded=True)


TOOLS = (inspect_screen_recording, produce_screen_video)
