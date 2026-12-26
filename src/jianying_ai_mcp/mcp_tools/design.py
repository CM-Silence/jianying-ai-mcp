from __future__ import annotations

from typing import Any, Literal

from mcp.server.fastmcp import Context
from typing_extensions import NotRequired, TypedDict

from ..editorial_review import motion_clip_review
from ..broll_placement import place_broll_shots as place_selected
from ..motion_library import list_motion_recipes as list_recipes
from ..motion_library import render_motion
from ..picture_pacing import review_repeated_takes
from ..production_styles import StylePreset
from ..sound_design import list_sfx as list_sounds
from ..storyboard import compile_episode as compile_spec
from ..storyboard import (EndingError, caption_transcripts, check_script_graphics, dialogue_preflight,
                          episode_input as _episode_input, prepare_ending, repeated_take_issue, review_dialogue_cuts)
from ..storyboard import select_take as pick_take
from ..storyboard import transcript_pool as load_pool
from ..video_script import plan_script, review_compiled_materials, review_stock_split
from ..workflow import making_guide
from .common import run_tool


def _rough_cut_issue(settings, spec):
    beats, fps = spec.get("beats") or [], spec.get("fps", 30)
    if repeats := review_repeated_takes(beats, fps):
        return repeated_take_issue(repeats)
    if any(b.get("kind", "talk") == "talk" or b.get("voice") for b in beats):
        dialogue = review_dialogue_cuts(beats, caption_transcripts(settings, spec.get("asr_context", "")), fps, spec)
        return dialogue_preflight(dialogue, [], [], final=True)
    return None


async def list_motion_recipes(ctx: Context, category: Literal["html", "transition", "accent", "design"] = "html") -> dict[str, Any]:
    """默认列出 HTML 配方。编辑可按转场、题签和分镜分类查看口播动作，生产由工具自动选配。"""
    if category != "html":
        from ..scene_director import catalogue
        return await run_tool(ctx, ["读取口播动效"], lambda _settings: {
            "category": category, "items": catalogue(category),
            "usage": "仅供编辑审阅，按角色和风格选配。生产 Agent 只提交事实，勿传给 create_motion_clip。",
        })
    return await run_tool(ctx, ["读取动效配方"], lambda _settings: {
        **list_recipes(), "production_guidance": making_guide("motion"),
    })


async def create_motion_clip(
    recipe: str,
    data: dict[str, Any],
    ctx: Context,
    duration: float = 0,
    fps: int = 30,
    width: int = 1080,
    height: int = 1920,
    style_preset: StylePreset | None = None,
    render: bool = True,
) -> dict[str, Any]:
    """用内置动效配方生成一段可入轨的 MP4。duration 省略时使用配方默认时长。

    配方数据见 list_motion_recipes。render=false 只生成可预览的 HTML 工程，不调用渲染。
    """
    def create(settings):
        result = render_motion(
            settings, recipe, data, duration=duration, fps=fps, width=width, height=height,
            style_preset=style_preset, render=render,
        )
        return {**result, "review_guidance": motion_clip_review(result, data)}

    return await run_tool(ctx, ["校验动效参数", "生成 HTML 场景", "返回动效素材与复查时点"], create, threaded=True)


async def list_sound_cues(ctx: Context) -> dict[str, Any]:
    """列出本地合成的音效及建议使用场景。"""
    return await run_tool(ctx, ["读取音效目录"], lambda _settings: list_sounds())


async def list_episode_takes(ctx: Context, batch_id: str | None = None) -> dict[str, Any]:
    """列出已缓存转写的素材及其对白条数。传 analyze_media_batch 返回的 batch_id 可限定本次项目。"""
    return await run_tool(
        ctx, ["读取转写缓存"],
        lambda settings: {"sources": [
            {"source": item["source"], "duration_ms": item["duration_ms"], "cue_count": len(item["cues"])}
            for item in load_pool(settings, batch_id)
        ]},
        threaded=True,
    )


async def select_episode_take(line: str, ctx: Context, avoid: list[str] | None = None, min_score: float = 0.62,
                              batch_id: str | None = None) -> dict[str, Any]:
    """按台词选出 source 与起止秒。传 batch_id 时只使用该批次的转写。"""
    return await run_tool(
        ctx, ["比对台词与转写"],
        lambda settings: pick_take(settings, line, avoid=set(avoid or ()), min_score=min_score, batch_id=batch_id),
        threaded=True,
    )


class BrollPlacement(TypedDict):
    __pydantic_config__ = {"extra": "forbid"}

    shot_id: str
    at: float
    duration: float
    source_start: NotRequired[float]
    speed: NotRequired[float]
    layout: NotRequired[dict[str, Any]]


async def place_broll_shots(
    placements: list[BrollPlacement], ctx: Context, spec: dict[str, Any] | None = None,
    spec_path: str | None = None, media_root: str | None = None, dry_run: bool = True,
) -> dict[str, Any]:
    """将 get_broll_shot 取得的镜头在后台写入一个新剪映草稿。保留分镜原声与原有包装。

    spec 填 {name,beats,...} 或传 spec_path，两种写法都可配合 media_root 定位相对素材路径。
    placements 每项需 shot_id、成片起点 at、duration（秒），
    可指定原片起点 source_start。默认全屏，layout={kind:"stacked",main:"bottom"} 为上素材下人物，栏高按画面比例自动确定。
    duration 为成片时长。素材偏长默认从 source_start 裁取。场景视频略短时可自动放慢到不低于 0.8 倍；可传 speed 控制播放速度。
    默认 seller_reference 样式。dry_run=true 试编译，false 发布新草稿并从文件回读实际轨道、时码、素材和音量。
    使用新片名，已有草稿不会被覆盖。仅可在剪映预览的候选返回 not_timeline_ready。
    """
    def place(settings):
        value = _episode_input(spec, spec_path, media_root)
        try:
            value = prepare_ending(value)
        except EndingError as exc:
            return exc.response()
        check_script_graphics(value.get("beats") or [])
        if issue := _rough_cut_issue(settings, value):
            return issue
        return place_selected(settings, value, placements, dry_run=dry_run)
    return await run_tool(ctx, ["核对选段与分镜", "编排静音补充画面", "返回草稿校验结果"], place, threaded=True)


async def compile_episode(
    spec: dict[str, Any] | None = None,
    ctx: Context = None,
    preview_frames: int = 0,
    mixdown: bool = False,
    include_manifest: bool = False,
    openfilm_project: bool = False,
    spec_path: str | None = None,
    media_root: str | None = None,
    open_login_if_needed: bool = True,
) -> dict[str, Any]:
    """把分镜节拍编译成剪映清单、字幕、音效与配乐。

    卖家口播使用 style_preset="seller_reference"。优先绑定本轮逐原片 SRT 到 beat.caption.transcript_srt_path。
    未转写时只存选段骨架，省略 text。核对 warnings 和结尾三镜 narrative_order。手工标时可用 beat.caption.cues=[{at,text},...]，
    at 为相对本拍开始的秒数。beat.circle_mask={at,duration,center,diameter} 可在转折处短暂聚焦。

    beat 为 {kind:"talk",source,start,end,text?}（口播）、
    {kind:"media",source,start/end 或 seconds}（B-roll、录屏、生成视频，默认静音）或
    {kind:"graphic",recipe,data,seconds}（全屏动效卡），可选 chapter、transition、sfx、role。
    talk/media 可加 layout={kind:"stacked"|"interview_box", main:"bottom"|"top", split?,
    with:{media:{source,start?,focus?,fit?}}} 分屏，上栏放本期提供的场景，下栏保留主讲。上下分屏可设 feather，默认 0.05。
    spec.min_scene_seconds 设置可见分镜最短停留（seller_reference 默认 4 秒）。
    默认保留完整主讲。显式指定 portrait_focus 才抠人。白边人物、上下分屏和方框类构图之间至少隔两段其他构图。连续同种构图只计一次。
    rounded_face_box 需要 layout.background_image 静态底图，上栏用 with.media 或 with.graphic。
    beat.scene_preset 支持 story_push 轻推近、pivot_circle 圆形聚焦、message_window 证据画窗。实拍主讲默认剪映磨皮 0.20。
    短并列项默认自动轻转缩放，校对 SRT 与 caption.presentation 可同时使用，可选 wings、diagonal 或 rise_stack（底部先滑入）。
    单块场景用 layout.kind="scene_window"、rect=[左,上,宽,高] 和 with.media，上下分屏用 stacked。
    spec.broll 可用 {shot_id 或 source,at,duration,source_start?,layout?,speed?} 在成片指定秒数叠加静音镜头，
    保留原声。layout 默认全屏，可用 {kind:"stacked",main:"bottom"} 让人物与素材分屏。
    talk beat 的 chapter 是剪点标记。小节切换由口播或镜头交代，图卡标题用于内容。
    片尾 HTML 概括写 kind="graphic"、role="summary"，随剪映草稿交付。独立 HTML 仅在用户明确要求时交付。
    正文 1–2 项用多字幕，3–4 项可用 point_overlay={style?,marker?,layout?,palette?,tone?,items:[{at,title,detail?},...]}。
    并列要点默认 highlight，无序号。steps 用于有顺序的步骤，checklist 用于核对，evidence 用于证据，note 用于提醒。
    marker="none" 可隐藏标记。同片重复卡型改用多字幕，卡片期间继续显示普通对白字幕。
    配色有 ink、sage、linen、slate、clay，tone 默认按本镜亮暗自动选择。
    layout 默认 auto，可偏好 stack 竖排、stairs 楼梯形或 grid 双列。叠层避开人脸并保持实拍构图。总结段可用
    voice={source,start,end,text?} 播放主讲原声，不必切回实拍。
    字幕默认按语义分组。长句分组最多两行，文字过多就随原声换页。只有短分点可三项同屏。
    只有用户明确要求关闭多字幕才设 multi_captions=false，单镜可在 caption 内设置。
    caption_mode 可指定 stack/blocks/words，旧版 single 按默认语义处理。另有 caption_size、caption_zone（auto/top/upper/lower/bottom）、
    caption_keywords；按拍用 caption={mode,size,zone,y,keywords} 覆盖。重点词自动标黄。
    短项按拍设 caption.mode="stack"，caption.presentation 可选扇形 fan、阶梯 stairs、左右对照 contrast、
    主从三角 pyramid 或左右交错 zigzag，短暂旋转缩放后停在各自预排的位置。
    也可传本地分镜 JSON 的 spec_path。相对素材路径以文件目录或显式 media_root 为准。
    自动字幕落位会按实拍或裁切后的人物栏位避让检测到的脸；caption.avoid 可标明需要额外保留的
    成片区域（归一化矩形数组，每项 [左,上,右,下]）。新视频先用 plan_video_script 编排。
    spec 可设 caption_punctuation（spaced/keep/strip）、caption_max_chars、transitions（auto/all/none）、
    music、source_proxy。

    编译会返回辅助素材核对结果。口播和 HTML 图卡同样可以使用音效、动图或贴纸。
    约一分钟的口播先规划一处场景分屏。先核对用户上传的镜头，缺镜写 stock.query 查剪映素材库。
    需要登录时默认打开专用授权窗口，仅在用户明确要求全程无弹窗时传 open_login_if_needed=false。
    若分镜带 stock.query 或 accents，将先返回可选素材及 script_path，再用 execute_video_script 按选材执行。
    用户明确限定成片只用已有素材时，在 spec 中设 auxiliary_sources="provided_only"。
    """
    def compile_input(settings):
        value = _episode_input(spec, spec_path, media_root)
        value.setdefault("require_timed_lines", True)
        try:
            value = prepare_ending(value)
        except EndingError as exc:
            return exc.response()
        check_script_graphics(value.get("beats") or [])
        if issue := _rough_cut_issue(settings, value):
            return issue
        split = review_stock_split(settings, value)
        if split["status"] == "required" or any(isinstance(beat, dict) and (beat.get("stock") or beat.get("accents"))
                                                for beat in value.get("beats") or []):
            plan = plan_script(settings, value["name"], value, open_login_if_needed=open_login_if_needed, check_library=True)
            if plan.get("success") is False:
                return plan
            if plan.get("authorization") or plan["stock_calls"]:
                return {**plan, "success": False, "status": "authorization_required"}
            if split["status"] == "required":
                return {**plan, "success": False, "status": "stock_split_required"}
            return {**plan, "status": "stock_selection_required"}
        result = compile_spec(settings, value, preview_frames=preview_frames, mixdown=mixdown,
                              include_manifest=include_manifest, openfilm_project=openfilm_project,
                              include_review_guidance=True)
        if issue := dialogue_preflight(result["dialogue_cut_review"], result["caption_sync_review"], result["untimed_lines"],
                                       final=True):
            return issue
        review, sheet = review_compiled_materials(settings, value, result["episode"]["beats"], result["timeline_path"],
                                                 result["dialogue_cut_review"].get("joins", ()))
        if review["motion_suggestion"]:
            review["next_tool"] = "plan_video_script"
        return {**result, "auxiliary_review": review, "script_table_path": sheet}
    return await run_tool(
        ctx,
        ["校验分镜", "渲染动效并排帧", "编译清单、字幕与音效"],
        compile_input,
        threaded=True,
    )


TOOLS = (
    list_motion_recipes, create_motion_clip, list_sound_cues,
    list_episode_takes, select_episode_take, compile_episode, place_broll_shots,
)
