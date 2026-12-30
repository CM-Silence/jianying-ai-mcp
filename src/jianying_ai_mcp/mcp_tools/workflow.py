from __future__ import annotations

from typing import Annotated, Any

from mcp.server.fastmcp import Context
from pydantic import Field

from ..workflow import WorkflowDetail, WorkflowProfile, WorkflowSection, load_video_workflow
from .common import run_tool
from ..asset_batch import MaterialScope
from ..delivery import deliver_edit
from ..edit_recipe import EditClip, Music, plan_edit
from ..production_styles import StylePreset
from ..series import assemble, assemble_batch, replay
from ..series_production import Delivery, produce
from ..series_recipes import SeriesFacts, SeriesJob
from ..storyboard import episode_input
from ..video_script import execute_script, plan_script


async def plan_video_script(brief: str, spec: dict[str, Any] | None = None, ctx: Context = None, media_root: str | None = None,
                            open_login_if_needed: bool = True, spec_path: str | None = None,
                            rough_cut_only: bool = False) -> dict[str, Any]:
    """自由剪辑专用。只有实拍和题目的口播用 produce_talking_head。通读本期完整带时码台词后写视听脚本。保存带时码表和可执行分镜，并主动搜索剪映库存候选。

    自由剪辑口播先传 rough_cut_only=true 和主讲取段，按 cleanup_candidates 复听长气口、重录口令和犹豫词，
    按 cuts 与 joins 保住完整句尾和换题停顿。删掉无关重复后，用定剪时码确定主讲美颜、配 BGM，最后排补画面。
    粗剪检查只返回原片区间。正常规划时，内联 spec 或本地 JSON 的 spec_path 二选一，均生成 script_table_path。
    转写未完成先存 source/start/end 骨架，省略 text。用 export_media_batch_transcript 的 source_subtitles
    按原片路径写入 caption.transcript_srt_path。示例只借结构和已核对的时码。

    结合上下文在逐字原话 text 中补中文逗号，按原声入点显示。point_editing 会提示列举与排比的编排机会。
    需要在解释中反复对照的卡片可一直留到镜尾，也可用 point_overlay.until 指定本镜退场秒数。

    brief 写受众和本期观点。面向发布的口播对照两种原声开场，第一拍采用选中的原话。spec.publication={title,cover_text,evidence_scene,image_path?}，镜号从 1 开始，image_path 可用已验看的本地静帧绝对路径。正式执行返回 publication.cover_path。spec={name,beats:[...]}。每拍写 intent（画面目的）、text 或原声选段、
    source,start,end。实拍承载主讲。分点可用 point_overlay={style,layout?,palette?,tone?,items:[{at,title,detail?},...]}。
    style 按语义选 steps 流程、checklist 核对、highlight 重点、evidence 证据或 note 提醒。
    一两项用口播字幕。3–4 项才用透明卡，tone 默认 auto 按当前镜头明暗选择。
    layout 默认 auto 避脸，可偏好 stack 竖排、stairs 楼梯形或 grid 双列。palette 可选墨金 ink、雾绿 sage、
    暖麻 linen、海蓝 slate、陶红 clay。每个色系都有 tone="light" 与 "dark"，按实拍色调匹配。
    每张卡按自身在屏时段抽帧并按原声入场。空间不足时尝试同字号紧凑排布，容许脸部边缘少量重叠，字幕文字始终留出空间。
    上下分屏用于实景，默认 feather=0.05 柔化接缝。
    白边人物、上下分屏和方框类构图之间至少隔两个其他分镜。连续同种构图只计一次，composition_review 按成片时段列出构图及冲突镜号。
    rounded_face_box 将场景动画放上方，下方用 layout.background_image 静态底图和圆角人脸框。
    caption.presentation="rise_stack" 让最低一条按原声先滑入，后续字幕从低到高依次进入。
    默认保留完整主讲，不自动抠人。仅明确指定 portrait_focus 才启用。spec.asr_context 沿用本批转写的主题及术语。
    主讲默认使用剪映磨皮 0.20。scene_preset 可选 story_push、pivot_circle、message_window。
    两三条短分点可用原话强调，校对 SRT 的每项仍取原时码。长观点列举可用分点卡并保留普通字幕。
    多字幕竖排可用 slant_stack 逐行右错约半个字。单拍只指定 caption.mode="stack" 时短项默认如此排布。
    单块场景用 layout.kind="scene_window"、rect=[左,上,宽,高] 和 with.media；库存用同构图的 stock.layout。
    上下分屏沿用 stacked。白边人物默认取上半身，按镜头固定机位。portrait_focus={height:0.60,x:0.34,y:1.0}
    让讲者靠左、腰线贴底。height 调人物大小，x 调横向位置，y 调下沿位置。framing="full" 可保留整个抠像。
    栏目指定双页片尾时设 require_summary=true。spec.ending.recap={recipe:"list",data:{title:"全片回顾",items:[本期核心要点]}}，
    写 2–4 条覆盖全片的简短要点。再用 spec.ending={recap,recipe:"end",data:{brand,slogan,cta},voice:"last_talk"} 收束。
    last_talk 只把末镜原声和字幕放在结尾卡。回顾页可随配乐播放，也可指定独立 voice 原片选段。
    ending.data.preset 可用 editorial、checklist、decision、metric、signature，各有 tone="light" 或 "dark"。两页共用配色。
    可直接写 kind="graphic"、role="summary"。配方表的 closer 表示用途，片尾分镜的 role 填 summary。
    默认允许实拍收尾。独立 HTML 文件仅在用户明确点名时交付。
    分屏回全屏默认带短转场。repeated_take_review 标出重复原片区间，重选后再执行。
    先看本期上传视频。合适的场景写 layout={kind:"stacked",main:"bottom",with:{media:{source,start}}}。
    缺合适镜头就写 stock={query:"可见主体和动作",layout:{kind:"stacked",main:"bottom"}} 搜剪映库存。
    先选动作合适的候选。偏长默认裁片，略短的可以放慢。查 timing_fit 和 suggested_speed，可用 stock.speed 明确指定。
    用上传视频分屏时可写 layout.with.media.speed，适合重复的短镜可用 loop=true 补足。成片段长和主讲原声沿用脚本。
    自动分栏按有效宽高比构图，并给主讲人保留较大的栏位。确定要固定构图时再填数字 split。
    仅有 stock.query 的镜头检索场景视频。库存默认做上下分屏，明确指定 layout.kind="full" 方可全屏覆盖。
    常规一镜 5–8 秒。多字幕可承担长句里的标点和停顿。词语、数字和单位保持完整，长句按意群断为两行。
    看 dialogue_cut_review.boundaries 核对每镜首尾原话，cuts 给出片外漏句与源时码，take_changes 可对照上一录次的续句。
    优先把完整观点留在同一次原声里，用画面切换交代新信息。多字幕发布版按原声逐行进入。只有句级时码时，对照 untimed_lines 补独立入点。
    返回 caption_sync_calls 时先补原片转写，caption_sync_review 提示待复听的选段。
    与原话高度一致的脚本可修正源字幕中的局部错字，并沿用源时码。复听后，可用 caption.transcript_srt_path 提供权威校对。
    手填 caption.cues 的 at 为镜内秒数。语义多字幕默认启用，普通句自动单句。连续全屏口播优先共用字幕位置。
    只有用户明确要求关闭多字幕才填写 spec.multi_captions=false，指定单镜时填写 caption.multi_captions=false。
    长句用 caption.mode="stack"，按停顿和完整意群分段。常规对白最多两行，文字过密时随原声换页。
    只有短分点可三项同屏。长句第一行和末行都留在下方字幕区，位置不足逐句显示。
    三项以上独立论点可用 point_overlay，和镜内多字幕分点交替使用。短句强调可填 "words"，按源词时码逐词累加。
    校对 SRT 的 stack 逐项沿用源 cue 入点。核对 group_at 或 word_reveals 与话音。
    多字幕要规划黄字强调。逐拍用 caption.keywords 标出原话中的关键对象、转折或完整数字单位，发布后用 caption_readback[].yellow_terms 核对。
    point_overlay 并列项默认无序号，steps 用于有明确先后顺序的内容，marker="none" 可去掉标记。
    每种分点卡动画在同一成片只用一次。卡片在场时保留普通对白字幕，卡片和字幕分别放在可读区。
    分点优先留在连续的主画面。caption.presentation="staggered" 可做参考稿的错位轻倾，"checklist" 为镜内逐行列表。
    2–3 条短项可按拍选 caption.presentation="fan" 扇形、"stairs" 阶梯或 "zigzag" 左右交错，
    两项对比可用 "contrast"，先总后分的三项可用 "pyramid"。各项按原声淡入，轻转缩放后停在预排位置。
    栏目要求约一分钟口播必须有分屏时设 require_scene_split=true，安排场景上下分屏，上栏场景下栏讲者，连续 5–8 秒。
    本期素材缺镜时，依次查本地剪映索引和剪映网页版。首次或过期需要登录时直接打开一次性授权页，
    告诉用户登录后关闭窗口，再按 authorization.retry_arguments 重新规划。只有明确要求全程无弹窗时才传 false。
    保留口播也可以用短动画。每个 accents 项填 {query:"手绘箭头",at:2,duration:1.5,rect:[.66,.08,.26,.20]}。
    at 为镜内秒数，rect 为从画布左上角起算的 [左,上,宽,高] 比例。确认该区域远离脸和字幕。
    局部动效默认要求实测 Alpha。经预览适合滤色的黑底亮效可指定 accents[].blend="screen"。
    场景候选需与口播匹配，每条库存视频只可用于一处场景分屏。图形或模板背景属于装饰素材。
    优先看 auxiliary_review，口播连续或使用 HTML 图卡时也查合适的动图、贴纸和音效。
    短动效缺本地候选时自动搜剪映官方贴纸。若用户明确限制成片所有素材的来源，设 spec.auxiliary_sources="provided_only"。
    默认核对视频、贴纸、GIF、音效、BGM。library_queries={sticker,gif,sound,music} 可写本期关键词。按 library_review
    主动获取合适素材。GIF 动效在 accents 写 asset_type="gif"，音效和配乐分别填 sound_cues 与 bgm。
    配乐关键词按本期的节奏、乐器或气质写，音效关键词写动作和质感。主动在剪映在线搜索两类素材，
    获取候选后试听，填 bgm.source 和 sound_cues[].source。试编译后回查草稿的配乐和音效轨。
    镜内音效写 sound_cues=[{at:2,name:"tick",volume:.22,purpose:"对勾落位"}]。
    name 来自 list_sound_cues，也可选本地 source 或 list_jianying_audio_assets 返回的 jianying_audio={draft_path,material_id}。
    audio_library={draft_path,bgm_keyword} 指定独立的剪映音频采集草稿，按关键词选 BGM，并换用匹配的提示和转场音效。
    用户指定某镜只用实拍时设 stock=false。返回 script_path 和 stock_review，逐镜核对候选后执行。
    """
    def plan(settings):
        # The inline planner already resolves media_root and saves the caller's portable paths.
        value = episode_input(spec, spec_path, media_root if spec_path is not None else None)
        value = {"require_recap": value.get("require_summary", False), **value}
        result = plan_script(settings, brief, value, media_root, open_login_if_needed=open_login_if_needed,
                             check_library=True, rough_cut_only=rough_cut_only)
        if spec_path and result.get("authorization"):
            args = result["authorization"]["retry_arguments"]
            args.pop("spec")
            args["spec_path"] = spec_path
        return result

    stages = ["检查口播原片选段", "返回气口与删改候选"] if rough_cut_only else ["核对口播粗剪", "返回视听脚本与规划结果"]
    return await run_tool(ctx, stages, plan, threaded=True)


async def execute_video_script(script_path: str, ctx: Context, selections: dict[str, str] | None = None,
                               media_root: str | None = None, dry_run: bool = False,
                               openfilm_project: bool = False,
                               stock_skip_reasons: dict[str, str] | None = None,
                               library_skip_reason: str | None = None,
                               update_existing: bool = False, export_mp4: bool = False) -> dict[str, Any]:
    """按已保存脚本剪辑并回读新草稿。selections 用场景编号或动效编号（如 "2.1"）映射到所选官方 shot_id。

    按画面和时长选镜，网页候选先用 get_jianying_web_stock 导出，抽帧后用 index_broll_shots 入库。
    有合适且可入轨的镜头就提交 shot_id。仍需保留讲者时填 keep_camera，有候选则同时写
    stock_skip_reasons={"1":"构图会挡住讲者"} 可单独提交，等同该场景选择 keep_camera。authorization_required 时完成一次性登录再重新搜库。
    library_selection_required 时取合适的剪映素材并排进脚本。只有实际核对候选后确认都不适用，才填写 library_skip_reason。
    media_root 可绑定本期片源目录。dry_run=true 只试编译。首版用新片名。用户要求修订原草稿时，可传 update_existing=true，
    先关闭剪映中的目标草稿，修订完成后保留备份并返回 draft_backup_path。
    openfilm_project=true 可生成工程供 look_openfilm 抽帧预览。需要成片时设 export_mp4=true，同次调用返回原生 mp4_path、草稿与发布封面。按 review_export 复查该文件。
    分点卡紧凑排布仍无法避开人脸时回读 point_overlay_fallbacks，工具在原声字幕中突出匹配词，保留语义分组。
    遇到 caption_layout_required 时调对应镜头的同屏字数或构图，保持自动避脸。试编译查 caption_wrap_review，
    正式回读查 caption_wrap_risks。对仍可能被挤断的词，结合上下文指定两行意群并复核第二行原声入点。
    遇到 repeated_take_review_required 时重选重复的原片区间。回读 split_return_transitions 核对分屏回切。
    核对 readback 的素材源时长、成片时长和 speed。太短时重排该段长度或换画面。
    回读 caption_readback 核对实际字幕文字和时间。对 caption_sync_review 指出的片段回听，导出后可用 verify_audio_dialogue。
    片尾总结用 summary_review 核对主画面素材、时段及原声。summary_required 或 summary_invalid 时按回执修正片尾，并重新规划。
    原生导出失败时按草稿名、路径和原因提示用户在剪映手动导出。
    """
    return await run_tool(ctx, ["复核脚本选材", "按脚本编译构图和字幕", "回读剪映轨道"],
                          lambda s: execute_script(s, script_path, selections or {}, media_root, dry_run,
                                                   openfilm_project, stock_skip_reasons, library_skip_reason,
                                                   update_existing=update_existing, export_mp4=export_mp4), threaded=True)


async def get_video_workflow(
    ctx: Context, profile: WorkflowProfile = "general", detail: WorkflowDetail = "brief", section: WorkflowSection | None = None,
) -> dict[str, Any]:
    """返回剪辑工作流。分镜制作查 section="edit"，可复用的剪辑与设计提示词查 section="prompts"。"""
    return await run_tool(
        ctx,
        ["读取素材与编辑说明"],
        lambda _settings: load_video_workflow(profile, detail=detail, section=section),
    )


async def plan_video_edit(
    name: str, clips: list[EditClip], ctx: Context, media_root: str | None = None,
    style_preset: StylePreset = "editorial", music: Music | None = None,
    width: int = 1080, height: int = 1920, fps: int = 30,
    broll: list[dict[str, Any]] | None = None,
    min_scene_seconds: float | None = None,
) -> dict[str, Any]:
    """按给定镜头顺序锁定选段、字幕、风格与素材校验值，返回可迁移的 recipe_path。

    最少只需片名与 clips=[{"source":"素材绝对路径"}]。原声音轨默认本地取字幕，
    caption 可填待核对文案，有原片带时码的对白时按实际原声排，空字符串关闭字幕。chapter 仅作编排标记。
    broll 每项用 shot_id 或 source 选镜头，at、duration 为成片秒数。默认全屏覆盖，
    layout={kind:"stacked",main:"bottom"} 表示上方素材、下方原镜，栏高默认按素材调整。两种方式均保留主镜原声。
    min_scene_seconds 设置可见分镜的最短停留，seller_reference 默认为 4 秒。
    """
    def plan(settings):
        if any(clip.panel for clip in clips):
            raise ValueError("正文请用 plan_video_script 的 point_overlay 把透明分点放在全屏实拍上。上下分屏用用户场景或剪映库存。")
        result = plan_edit(settings, name, clips, media_root=media_root, style_preset=style_preset,
                           music=music, width=width, height=height, fps=fps, broll=broll, min_scene_seconds=min_scene_seconds)
        guides = []
        if len(result["cuts"]) > 1:
            guides.append({"tool": "get_video_workflow", "arguments": {"section": "edit"}})
        if result["caption_count"]:
            guides.append({"tool": "list_video_editing_modules", "arguments": {"category": "caption"}})
        if any(cut.get("panel") for cut in result["cuts"]):
            guides.append({"tool": "list_motion_recipes", "arguments": {}})
        if guides:
            result["optional_guide_tools"] = guides
        return result

    return await run_tool(ctx, ["读取素材与字幕", "保存剪辑配方"], plan, threaded=True)


async def deliver_video_edit(
    recipe_path: str, ctx: Context, media_root: str | None = None, replacements: dict[str, str] | None = None,
    reference_review_path: str | None = None,
) -> dict[str, Any]:
    """从配方生成剪映首页可打开的草稿，尝试剪映原生导出，成功后验收 MP4。

    在另一台机器传 media_root，保留素材相对目录；单独搬移的素材可用 replacements={素材ID:绝对路径}。
    复刻时可传上一版的 reference_review_path，核对解码画面、音频和 SRT 是否完全相同。
    若 status=manual_export_required，请直接向用户报告草稿名、路径和失败原因，提示在剪映手动导出，并结束导出。
    """
    return await run_tool(ctx, ["核对配方与素材", "生成草稿并尝试剪映原生导出"], lambda s: deliver_edit(
        s, recipe_path, media_root=media_root, replacements=replacements, reference_review_path=reference_review_path,
    ), threaded=True)


async def produce_talking_head(
    sources: Annotated[list[str], Field(description="本期实拍目录或文件的本机绝对路径，不必另找补镜")],
    episode_title: Annotated[str, Field(description="照录用户原题，不改写或附加剪辑指令")],
    ctx: Context,
    delivery: Annotated[Delivery, Field(description="trial 试编译，draft 新建草稿，mp4 同时导出并复核")] = "draft",
    source_scope: Annotated[MaterialScope | None, Field(
        description="只提供实拍时省略，沿用本机许可。整片限自有或禁联网才填 provided_only，单次允许剪映库可填 workflow"
    )] = None,
) -> dict[str, Any]:
    """只有本期实拍目录和题目时优先调用。直接传 sources 和 episode_title 原题。需要成片加 delivery="mp4"。

    指定实拍目录、以实拍为主、只有实拍可提供时，省略 source_scope，继承本机目录许可。
    明确要求整片仅用自有素材、禁联网时才传 provided_only。用户单次允许用剪映库可传 workflow。
    不自行选分镜、音效或写脚本。本机转写后沿用栏目装配，只有可核对的完整候选才继续，缺候选交回事实表。
    trial 仅试编译，draft 新建可编辑草稿，mp4 另用后台引擎导出并在本机复核。均不覆盖、不发布。
    用户要换一版时再用原参数新建，自动避开同工作区同选段近期用过的兼容动效。试编译不占轮次。原样复刻保留 lock_path。
    看 source_report 的素材范围、library_selections 实际采用和降级原因。按 candidate_facts、listen 和 review_path 复核。
    按 source_report.motion 查看实际动效。music_check 和 action_check 核对成片配乐与动作声。
    review_summary.completed 中已完成的检查不必重跑。附上 review_player_path 本机审片页，按 review_flags 和 listen_ms 复听。
    """
    return await run_tool(ctx, ["本机转写与核对事实", "按目录许可装配并返回本次结果"],
                          lambda s: produce(s, sources, episode_title, delivery=delivery, source_scope=source_scope),
                          threaded=True)


async def assemble_series_episode(intake_path: str, form: SeriesFacts, ctx: Context,
                                  dry_run: bool = True) -> dict[str, Any]:
    """已有 intake_path 时装配单期口播。只有实拍和题目时优先用 produce_talking_head。分步装配传 analyze_media_batch 返回的 episode.intake_path 或编辑提供的进料路径，核准 candidate_facts 后原样提交 candidate_form。CLI 可用 trial_args_path 和 draft_args_path。无候选时手填 content_type、facts、needs_cta。

    facts 每项用 role、source_id 和源 SRT 的 first、last（从 1 开始，含末条），单条省 last。复听核对异文后可选填 verified_readings 编号。
    topic 是正在回答的具体问题编号。同一小问题跨录次填同一正整数，只取互补原话，不重复整段。
    同一取段内出现新的子主题时，subtopics 填各新子主题首句的源字幕原编号，如 first=5,last=10,subtopics=[8]。
    换文件不另设分镜。先看 topics 的内容顺序，再按 checks.listen 和 speaker_review.splices 复听同题拼接。
    已授权的独立口播按原话自动配剪映素材，无需手写清单。source_report 说明素材范围和实际使用情况。
    已有栏目的编辑可登记 illustrations 或 illustration_catalog_path。示意画面不作证据，生产表单不填素材、权限或动效。
    编辑用 explains 登记能补充的细节、变化、对照或实物色样。分工跟到小结，条件跟到结果。缺成对条件或可靠前景时不自动抠人。
    动作声用已登记的 action_sounds。按 checks.scene_review.watch 的 reason、presenter_s、sounds 和同级的 checks.scene_review.label_sounds 复核。longest_camera_only 只供复看。
    保留主体和条件，原话由工具读取。需要一个 claim，decision 还要 evidence，tutorial 需 step、result，
    case 需 evidence、result，correction 需 myth、evidence，demo 需 operation、result 和已授权操作画面。
    缺项留缺。recheck 只定位可能命中的句子，必须复核原话再补表。checks.listen 列出切点与两侧源时码。
    只生成一种剪序。默认试编译，dry_run=false 创建新草稿，均不导出或覆盖。
    需要 MP4 时使用返回的 export_args 调 export_jianying_mp4。CLI 可直接使用 export_args_path。
    """
    return await run_tool(ctx, ["核对来源与配方", "编译并记录审片时点"],
                          lambda s: assemble(s, intake_path, form, dry_run=dry_run), threaded=True)


async def replay_series_episode(lock_path: str, ctx: Context, dry_run: bool = True) -> dict[str, Any]:
    """按 lock_path 校验素材与脚本并复刻，忽略后来的历史与共用清单。dry_run=false 创建独立草稿。
    若返回 scene_replay_review，查看 receipt_path 的分镜差异，复核降级后再签收。
    """
    return await run_tool(ctx, ["复核脚本和素材指纹", "复刻时间线"],
                          lambda s: replay(s, lock_path, dry_run=dry_run), threaded=True)


async def assemble_series_batch(jobs: list[SeriesJob], ctx: Context, dry_run: bool = True) -> dict[str, Any]:
    """按栏目期序提交 intake_path 和 form。逐期沿用 assemble_series_episode，缺事实的期次保留复核记录。

    每段按具体小问题标 topic，同题跨素材沿用同一号。段内转入子题时在 subtopics 填首句的源 SRT 编号。
    逐期查看 topics 和 checks.listen，同题接话复看手势、视线和收音，不因素材切换另开分镜。
    可选画面由工具匹配编辑已登记的素材。按 checks.scene_review.watch 检查物件、动作与字幕，生产表单不选效果。
    默认试编译，批内模拟历史。dry_run=false 按顺序新建可编辑草稿，记录各期机器装配秒数。不会发布。
    """
    return await run_tool(ctx, ["按期序核对素材", "逐期装配并保留复核项"],
                          lambda s: assemble_batch(s, jobs, dry_run=dry_run), threaded=True)


TOOLS = (get_video_workflow, produce_talking_head, assemble_series_episode, assemble_series_batch, replay_series_episode,
         plan_video_script, execute_video_script, plan_video_edit, deliver_video_edit)
