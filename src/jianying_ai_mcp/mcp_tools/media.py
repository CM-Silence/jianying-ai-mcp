from __future__ import annotations

from typing import Any, Literal

from mcp.server.fastmcp import Context

from ..asset_batch import MaterialScope, analyze_media_batch as analyze_batch, get_media_batch_context as batch_context
from ..asset_batch import export_media_batch_transcript as export_transcript
from ..broll_library import (Availability, SourcePool, bind_stock_selection, get_broll_shot as get_shot, index_broll_shots as index_shots,
                             search_broll_shots as search_shots, stock_inventory)
from ..audio_production import master_video_audio as make_audio_master
from ..audio_production import verify_audio_dialogue as verify_dialogue
from ..config import workspace_settings
from ..export_review import review_export as inspect_export
from ..media_info import parse_media_info as probe_media_file
from ..media_prepare import prepare_media_assets as prepare_assets
from ..stock_web import get_web_stock, open_stock_login, search_web_stock
from ..video_observer import analyze_video, get_analysis_context, save_observations
from .common import run_tool


async def parse_media_info(media_path: str, ctx: Context) -> dict[str, Any]:
    """用 ffprobe 查询本地视频、音频或图片的格式、时长、尺寸与流信息。"""
    return await run_tool(
        ctx,
        ["检查本地素材", "读取媒体参数"],
        lambda settings: probe_media_file(settings, media_path),
    )


async def analyze_video_source(
    source: str,
    ctx: Context,
    detail: str = "efficient",
    start: str | float | int | None = None,
    end: str | float | int | None = None,
    max_frames: int | None = None,
    resolution: int = 512,
    subtitle_path: str | None = None,
    transcription: str = "auto",
    transcript_limit: int = 120,
    prefer_subtitles: bool = True,
    asr_context: str = "",
) -> dict[str, Any]:
    """提取带时码的对白和代表帧。detail 可选 transcript/efficient/balanced/dense，start/end 为秒。transcription 可选 auto/local/none/groq/openai。本地转写时在 asr_context 写本期主题，用「」圈出易混的中文术语。根据 asr_term_review 的上下文和原声时码核对同音字。"""
    return await run_tool(
        ctx,
        ["检查视频与依赖", "提取字幕和代表帧", "生成视频观察报告"],
        lambda settings: analyze_video(
            settings,
            source,
            detail=detail,
            start=start,
            end=end,
            max_frames=max_frames,
            resolution=resolution,
            subtitle_path=subtitle_path,
            transcription=transcription,
            transcript_limit=transcript_limit,
            prefer_subtitles=prefer_subtitles,
            asr_context=asr_context,
        ),
        threaded=True,
    )


async def save_video_observations(
    analysis_id: str,
    observations: list[dict[str, Any]],
    ctx: Context,
    edit_candidates: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """保存 Agent 对代表帧的结构化理解，供后续剪辑规划复用。

    observations 每项为 {time_ms, description, tags?, confidence?}；edit_candidates 每项为
    {start_ms, end_ms, reason, confidence?}。只保存模型已经实际读取过的画面结论。
    """
    return await run_tool(
        ctx,
        ["校验画面观察", "保存语义与候选片段"],
        lambda settings: save_observations(settings, analysis_id, observations, edit_candidates),
    )


async def get_video_analysis_context(
    analysis_id: str,
    ctx: Context,
    start_ms: int | None = None,
    end_ms: int | None = None,
    offset: int = 0,
    limit: int = 120,
) -> dict[str, Any]:
    """按时间范围和分页读取已缓存的视频字幕、代表帧及观察路径。

    长视频不要一次加载完整字幕；从 offset=0 开始，根据 next_offset 继续。指定
    start_ms/end_ms 可只取得候选区间，避免重复抽帧和浪费上下文。
    """
    return await run_tool(
        ctx,
        ["读取缓存视频报告", "筛选时间范围与字幕页"],
        lambda settings: get_analysis_context(
            settings,
            analysis_id,
            start_ms=start_ms,
            end_ms=end_ms,
            offset=offset,
            limit=limit,
        ),
    )


async def list_jianying_stock_videos(ctx: Context, offset: int = 0, limit: int = 50) -> dict[str, Any]:
    """查询本机剪映缓存与指定下载目录。total 是本地可解码文件数，indexed_shots 列出该文件已入库的选段及入轨状态。"""
    return await run_tool(ctx, ["核对剪映素材目录", "筛选可剪辑的视频"],
                          lambda s: stock_inventory(s, offset=offset, limit=limit), threaded=True)


async def index_broll_shots(
    ctx: Context, shots: list[dict[str, Any]] | None = None, analysis_id: str | None = None,
    source_pool: SourcePool = "jianying",
) -> dict[str, Any]:
    """把看过画面的剪映库存视频选段存入跨项目素材库。先 list_jianying_stock_videos 取源文件。

    shots 每项需要 source（本地绝对路径）、start_ms、end_ms、description。
    可加 tags、use_case、asset_title、asset_id、source_url、license、attribution。
    对 needs_editor_preview 中已在剪映预览的官方视频，可填 editor_verified_ms（已确认的可用时长）。
    自摄素材需要显式指定 source_pool="personal"。参考草稿只供分析设计。
    也可传 analysis_id，导入 save_video_observations 保存的带区间候选与画面描述。
    """
    return await run_tool(ctx, ["核对源视频与区间", "保存可检索的镜头"],
                          lambda s: index_shots(s, shots, analysis_id=analysis_id, source_pool=source_pool), threaded=True)


async def bind_jianying_stock_selection(ctx: Context, selection: str, shot_ids: list[str]) -> dict[str, Any]:
    """从仅含官方视频的专用采集时间线绑定已入库镜头。保留剪映资源身份，绑定后可跨项目自动入轨。"""
    return await run_tool(ctx, ["核对官方素材来源", "绑定原生镜头记录"],
                          lambda s: bind_stock_selection(s, selection, shot_ids), threaded=True)


async def search_broll_shots(
    query: str, ctx: Context, min_duration_ms: int = 0, limit: int = 10,
    source_pool: SourcePool = "jianying",
    availability: Availability = "any",
) -> dict[str, Any]:
    """按画面描述检索已入库的剪映素材。自有库需显式指定 personal。时长筛选以毫秒计。

    自动入轨用 availability="timeline_ready"，取 shot_id 传给 plan_video_edit 或 compile_episode 的 broll。
    native_draft 保留剪映素材身份，使用剪映预览和导出。local_video 也可用 OpenFilm 渲染。
    editor_only 返回已在剪映核对的库存选段、源时间和出处，用于在官方面板选镜。
    """
    return await run_tool(ctx, ["检索素材描述和标签", "核对可用源区间"],
                          lambda s: search_shots(s, query, min_duration_ms=min_duration_ms, limit=limit,
                                                 source_pool=source_pool, availability=availability),
                          threaded=True)


async def get_broll_shot(shot_id: str, ctx: Context) -> dict[str, Any]:
    """获取指定库存选段，复核源文件、可用时间和素材身份。输入来自 search_broll_shots。

    local_video 返回实际可读文件；native_draft 返回供剪映入轨的原生引用。editor_only 返回
    timeline_ready=false、media=null。此工具读取已索引资源，不能从剪映云端下载新的镜头。
    """
    return await run_tool(ctx, ["复核选定镜头", "返回媒体与源片时间范围"],
                          lambda settings: get_shot(settings, shot_id), threaded=True)


async def review_export(
    media_path: str,
    ctx: Context,
    start: float | None = None,
    end: float | None = None,
    max_frames: int = 12,
    target_loudness: float | None = None,
    focus_times: list[float] | None = None,
    workspace: str | None = None,
) -> dict[str, Any]:
    """逐帧筛查黑绿场和隔帧跳动，另抽检首尾和中间帧。alternating_segments 非空时暂停播放和交付。

    将 summary_review.cards 每页的 review_at_s 传入 focus_times，核对实际片尾。
    独立工作区另行抽检时沿用同一 workspace，抽帧保存在其 work/export_reviews 内。
    """
    return await run_tool(
        ctx,
        ["检查本地成片", "返回隔帧跳动、抽帧、黑绿场和响度"],
        lambda settings: inspect_export(
            workspace_settings(settings, workspace), media_path, start=start, end=end,
            max_frames=max_frames, target_loudness=target_loudness, focus_times=focus_times,
        ),
        threaded=True,
    )


async def master_video_audio(
    media_path: str, ctx: Context, target_loudness: float = -16.0, true_peak: float = -1.5,
    loudness_range: float = 11.0,
) -> dict[str, Any]:
    """两遍 EBU R128 校正本地成片的首条音轨。输出新的 MP4，视频流直接复制，返回复编码后的实测响度和真峰。"""
    return await run_tool(
        ctx,
        ["测量成片源音轨", "输出母版并复测实际响度"],
        lambda settings: make_audio_master(
            settings, media_path, target_loudness=target_loudness, true_peak=true_peak, loudness_range=loudness_range,
        ),
        threaded=True,
    )


async def analyze_media_batch(
    sources: list[str], ctx: Context, recursive: bool = False,
    transcription: Literal["local", "none", "groq", "openai"] = "local",
    max_preview_frames: int = 12, transcript_chars: int = 3500,
    asr_context: str = "",
    episode_title: str | None = None, source_scope: MaterialScope | None = None, include_jianying: bool | None = None,
) -> dict[str, Any]:
    """先核对本期素材时填 episode_title=原题，获取 episode.intake_path。直接委托制作新口播优先用 produce_talking_head。

    本机 local 转写。给实拍目录或以实拍为主时省略 source_scope 和 include_jianying，继承本机目录许可。未登记默认仅用自有素材。
    明确限制整片来源或禁联网才填 provided_only。用户单次允许使用剪映库可填 workflow。按 episode.source_policy 核对。
    仅限本次本地编辑，不涉及发布。纯盘点、用途不清或已有进料时省略 episode_title 和素材范围。
    核对 episode.candidate_facts。原话无误就用 candidate_form 作 form，CLI 直接用 trial_args_path 和 draft_args_path 调 assemble_series_episode。缺候选再手选 facts。只读目录不创建草稿。
    普通盘点返回对白摘录、预览和 transcript_path。该 UTF-8 文本包含整批逐条带原片时码的对白。

    大批量先读对白时传 max_preview_frames=0。opening_candidates 给出两种开场角度的候选原句和源时码，retake_markers 定位重录口令。结合整稿选择完整录次。独立口播自动使用原题辅助本机识别，asr_context 默认省略。若有已核准的术语，仅保留「」圈出的词。普通盘点可传 200 字以内的主题、品牌和行业词。asr_term_review 返回疑词、候选、整句及原片时码。素材、模型和语境相同才复用本地转写。
    transcription_workers 和 transcript_cache_hits 分别显示并发路数和缓存命中数。
    """
    return await run_tool(ctx, ["盘点素材并提取对白", "返回主题线索与预览"], lambda settings: analyze_batch(
        settings, sources, recursive=recursive, transcription=transcription,
        max_preview_frames=max_preview_frames, transcript_chars=transcript_chars, asr_context=asr_context,
        episode_title=episode_title, source_scope=source_scope, include_jianying=include_jianying,
    ), threaded=True)


async def get_media_batch_context(
    batch_id: str, ctx: Context, query: str | None = None, source_id: str | None = None,
    start_ms: int | None = None, end_ms: int | None = None, offset: int = 0, limit: int = 20,
) -> dict[str, Any]:
    """按关键词、素材编号或毫秒时间范围读取批次对白。cue_number 是原片 SRT 序号，从 1 开始。

    未指定筛选条件时分页读取素材目录。同栏目装配填 source_id 和 cue_number，查询过滤不改变编号。
    """
    return await run_tool(ctx, ["读取批次证据"], lambda settings: batch_context(
        settings, batch_id, query=query, source_id=source_id, start_ms=start_ms, end_ms=end_ms, offset=offset, limit=limit,
    ), threaded=True)


async def export_media_batch_transcript(batch_id: str, ctx: Context) -> dict[str, Any]:
    """导出整批对白全文和逐原片 SRT。按 source_subtitles 的 source 配对，将 transcript_srt_path 填到相应镜头的 caption。"""
    return await run_tool(ctx, ["整理整批原片对白"], lambda settings: export_transcript(settings, batch_id), threaded=True)


async def prepare_media_assets(
    sources: list[str], ctx: Context, recursive: bool = False, normalize: bool = True, extract_audio: bool = False,
    width: int | None = None, height: int | None = None, fps: int | None = None,
    fit: Literal["contain", "cover"] = "contain", audio_rate: Literal[16000, 44100, 48000] = 16000,
) -> dict[str, Any]:
    """批量生成剪映易读的本地媒体副本。烘焙视频旋转和画幅，可单独提取 WAV 或设置宽高与帧率。"""
    return await run_tool(ctx, ["处理待剪素材", "返回可编辑副本"], lambda settings: prepare_assets(
        settings, sources, recursive=recursive, normalize=normalize, extract_audio=extract_audio,
        width=width, height=height, fps=fps, fit=fit, audio_rate=audio_rate,
    ), threaded=True)


async def verify_audio_dialogue(
    media_path: str, expected: list[dict[str, Any]], ctx: Context,
    transcription: Literal["local", "groq", "openai"] = "local",
) -> dict[str, Any]:
    """对成片或混音重新转写。expected 各项为 {text,start_ms?,end_ms?}，时间填要核对的字幕窗口。
    有词级时码时，同时检查匹配到的原话是否落在该窗口。近似、同音和有偏移的结果标为待复听。
    """
    return await run_tool(ctx, ["转写实际混音", "核对关键句"], lambda settings: verify_dialogue(
        settings, media_path, expected, transcription=transcription,
    ), threaded=True)


async def verify_local_dialogue(media_path: str, expected: list[dict[str, Any]], ctx: Context) -> dict[str, Any]:
    """用本机转写核对成片原话。expected 各项填 text 及可选的成片 start_ms、end_ms。"""
    return await verify_audio_dialogue(media_path, expected, ctx, transcription="local")


async def authorize_jianying_web_stock(ctx: Context) -> dict[str, Any]:
    """需要授权就主动打开剪映官方专用 Chrome 窗口。请用户登录并关窗，再重试原搜索或下载。复用有效会话。"""
    return await run_tool(ctx, ["打开剪映官方登录页"], lambda _: open_stock_login(), threaded=True)


async def search_jianying_web_stock(ctx: Context, query: str = "",
                                    collection: Literal["keyword", "recommended", "favorites", "downloaded", "indexed"] = "keyword",
                                    limit: int = 8, open_login_if_needed: bool = True,
                                    asset_type: Literal["video", "sticker", "gif", "sound", "music"] = "video") -> dict[str, Any]:
    """后台检索素材。keyword 传 query，读取剪映推荐和收藏时留空 query。返回候选 ID 与可用预览。

    默认在确实需要时打开一次性官方登录页，请用户登录、关窗，再按返回参数重试。仅当用户明确要求全程无弹窗时传 false。
    收到 authorization_required 就处理授权。库存视频关键词优先读取官网实际返回的记录，
    依据标题、预览和 acquisition 核对。official_download 可尝试获取，preview_only 只能查看。
    推荐和收藏只供另行浏览。场景不匹配时保留上传实拍。
    asset_type="sticker" 搜官方贴纸，例如 query="箭头"。留空 query、collection="recommended" 可浏览热门贴纸。
    asset_type="gif" 从同一素材架查动态候选。获取时验证画面运动、格式和背景合成能力。
    asset_type="sound" 查音效，"music" 查 BGM。两类返回素材名称、提供方和时长，供试听和选用。
    关键词结果的 acquisition="official_audio_cdn" 使用该次剪映官网响应的免费素材记录，按候选 ID 获取。
    在线配乐加入失败时，asset_type="music", collection="downloaded" 列出剪映桌面版已经下载的官方 BGM。
    该列表可后台读取。按素材编号、时长和试听结果选择。
    collection="indexed" 按描述、用途或原搜索词查积累的素材。留空 query 浏览最近入库记录。
    local_available=false 时仍可把返回的 candidate_id 交给 get_jianying_web_stock 从剪映重新获取。
    """
    return await run_tool(ctx, ["查询剪映库存"],
                          lambda s: search_web_stock(s, query, collection, limit, open_login_if_needed, asset_type),
                          threaded=True)


async def get_jianying_web_stock(candidate_id: str, ctx: Context, open_login_if_needed: bool = True,
                                 refresh: bool = False, fallback_music_seconds: float | None = None,
                                 fallback_music_preset: Literal["calm", "warm", "pulse"] = "calm",
                                 description: str = "", use_case: str = "") -> dict[str, Any]:
    """获取所选素材。剪映库存视频优先使用官方下载链接，网页版导出可能创建临时云草稿。

    重复调用复用已下载文件，refresh=true 可重新获取旧动效。需要重新登录时默认打开授权窗。
    成功获取后自动积累素材索引。看过画面或试听后可填 description，use_case 记录本期选择它的场景。
    视频、贴纸和 GIF 可从索引取全段，抽帧核对后也可用 index_broll_shots 保存精确选段。音效和 BGM 会取出经过校验的 WAV，
    可直接试听并填到 beats[].sound_cues[].source 或 bgm.source。
    origin="jianying_official_audio" 表示从剪映官网返回的地址直接获取，resource_key 是官方素材编号。
    audio_access_unavailable 的 media_http_statuses 会列出剪映音频服务拒绝的状态码。回执中的 origin 标明实际来源。
    在线配乐已尝试且无法加入时，也可传全片秒数 fallback_music_seconds 和风格，返回本地备用配乐与原失败原因。
    动效的 compositing=alpha 可直接叠加。black_screen_candidate 仅在预览确认是黑底亮效时用 blend="screen"。
    """
    return await run_tool(ctx, ["获取选中的剪映素材", "验证媒体流"],
                          lambda s: get_web_stock(s, candidate_id, open_login_if_needed=open_login_if_needed,
                                                  refresh=refresh, fallback_music_seconds=fallback_music_seconds,
                                                  fallback_music_preset=fallback_music_preset,
                                                  description=description, use_case=use_case), threaded=True)


TOOLS = (
    parse_media_info, analyze_media_batch, get_media_batch_context, export_media_batch_transcript, analyze_video_source, save_video_observations,
    list_jianying_stock_videos, index_broll_shots, bind_jianying_stock_selection, search_broll_shots, get_broll_shot,
    authorize_jianying_web_stock, search_jianying_web_stock, get_jianying_web_stock,
    get_video_analysis_context, prepare_media_assets, review_export, master_video_audio, verify_audio_dialogue,
)
