from __future__ import annotations

import json
import os
import sys

from mcp.server.fastmcp import FastMCP

from . import openfilm_runtime
from .mcp_tools import (
    ai_video, creator, design, desktop, drafts, jianying_audio, media, openfilm, production, repeated_takes, screen, status, workflow,
)


mcp = FastMCP(
    "JianyingAIEditor",
    instructions=(
        "提供视频、图片、带时间码的对白、音乐和音效信息，以及剪辑、渲染与检查工具。"
        "拼接已生成的本地 AI 视频用 produce_ai_video(clips)，按顺序保留原声，默认直切，指定接缝才填 transitions。"
        "软件教程或恐怖游戏录屏先用 inspect_screen_recording，再按画面证据调 produce_screen_video。有讲解保留原声，新增旁白默认剪映解说小帅，用户要求挑选才问音色。"
        "实拍目录加题目的新口播优先用 produce_talking_head(sources, episode_title)，需要成片加 delivery='mp4'。"
        "指定主讲目录或只提供实拍时省略 source_scope，继承已登记的目录许可。整片限自有素材、禁联网才填 provided_only。"
        "用户单次允许剪映库可填 workflow。按 source_report 说明实际选材和降级。"
        "先核对事实时用 analyze_media_batch 传 episode_title，核对 candidate_facts 后用 candidate_form 调 assemble_series_episode。"
        "无候选再手填。批量用 assemble_series_batch。只填事实和源字幕编号。"
        "按小问题给 topic 编号，同题跨素材沿用同号，段内换子主题用 subtopics 标首句。不要现场设计动效、混音、写 HTML、搜库或做开场对照。"
        "用编辑登记了 explains 的画面讲完一组意思。缺成对条件或可靠前景时不自动抠人。按 checks.scene_review.watch 复核动作和声音。"
        "缺事实、权限或关键演示时交复核。MP4 检查与编辑签收分开。以下自由剪辑指引只适用于常规任务。"
        "自由剪辑口播按粗剪、美颜、配 BGM、加素材的顺序工作。先读完带时码的台词，用 plan_video_script(rough_cut_only=true) 检查气口。"
        "复听 cleanup_candidates，剪掉重录、口误、多余等待和无用铺垫，保留换题呼吸。锁定原声选段后设置主讲 beauty，"
        "按对白调配乐音量与压低，再按新时码添加实景、分屏、动效与字幕。已有完整转写直接使用，缺失时用 analyze_media_batch，读取 transcript_path 全文。"
        "新口播先读 opening_candidates 和 retake_markers，复听重录前后两遍，保留完整的好录次。结合受众从原声比较两种开场，自动定一版放在第一拍。用 spec.publication 对齐发布标题、封面文案、首个证据镜头。通读上下文后标出列举、排比和观点解释。自行选需要留屏的分点卡、跟读的多字幕或普通对白，再调用 plan_video_script。"
        "长分镜用 plan_video_script 的 spec_path 传本地 JSON，交付 script_table_path。"
        "要求多字幕时从正式草稿 caption_overlap_review.windows 取区间中点，抽查 MP4 中两条字幕能同时读清。"
        "在逐字原话 text 里补中文逗号可以指定意群。检查 point_editing 的建议，结合相邻段落自行决定。"
        "每镜给出原话、画面目的、来源和构图。分点优先叠在连续实拍。字幕用所选原声的词句时码换算成片帧。"
        "转写未齐时只保存 source/start/end 骨架，省略 text。示例仅借结构和经核对的时间码。"
        "用 export_media_batch_transcript 的 source_subtitles 逐原片绑定 caption.transcript_srt_path。"
        "干跑后逐条处理 warnings 和 caption_sync_review。先说明规则保护的观看顺序，再比较改法，保留原定叙事。"
        "逐镜看 dialogue_cut_review.boundaries 的首尾原话，校对 cuts 中留在片外的字句。"
        "检查 dialogue_cut_review.joins 的前句尾音、后句开口和画面切点。遇到 dialogue_pause_required，"
        "复听建议源区间，自动补回原片气口，随新时码移动 B-roll 和提示音，再规划并导出。"
        "遇到 dialogue_text_review_required 时对照 script_differences 复听原片，先补漏掉的原声，再修订逐字稿。"
        "同一观点换录次时查 take_changes 的上一条原片续句，优先用一条完整原声跨画面切点。"
        "发布版长字幕随源词或独立 cue 逐行进入。缺原声时码先补原片转写，遇到 caption_line_timing_required 按原片补每行入点并重跑。"
        "回读 narrative_order 和各总结页的主轨时段。审片覆盖最后15秒，把各页 review_at_s 传给 review_export.focus_times 并查看实际图片。"
        "仅栏目明确要求分屏时设 require_scene_split=true。上栏优先选用户上传的相关场景，下栏主讲。缺必要镜头可用 stock.query 搜剪映素材库。"
        "先说明拿掉镜头会少看懂什么。只与话题相关、没有新增信息时保留主讲。核对预览，每条库存实景只用于一处分屏。"
        "上下分屏默认用画布高度约 5% 的羽化重叠带。正文维持全屏实拍，point_overlay 可做步骤卡或勾选清单。"
        "字幕与卡片按实际同屏时段互相让位。卡片可擦过人脸边缘，保留面部中心。连续全屏口播尽量共用普通字幕位置。"
        "按栏目决定是否制作入轨的片尾 HTML。用 spec.ending 填本期结论和署名，voice='last_talk' 沿用末镜口播。"
        "用 list_motion_recipes 的 ending_presets 选片尾版式，写到 ending.data.preset，tone 选 light 或 dark。"
        "遇到 summary_required 或 summary_invalid 时补齐片尾再规划。发布后用 summary_review 核对片尾主画面和旁白。"
        "按脚本需要核对 library_review 里的场景视频、贴纸、GIF、音效和 BGM。没有明确用途可以不用。"
        "素材库可用时主动获取合适的候选并在正式稿入轨，具体写清用途、时码和来源。候选不合适时记录实际原因。"
        "素材目录若只限定主讲片源，可按需用辅助素材。"
        "用户若明确限定整条成片的来源，使用 auxiliary_sources='provided_only'。"
        "短动效用单独的素材动效轨，常用 1–2 秒，安排在脸和字幕之外，保持原镜和原声。"
        "短动效用已验证的 Alpha。黑底亮效经预览确认适合后用 blend='screen'，正式草稿回读实际滤色。"
        "用网页素材库或已授权的独立采集稿选 BGM、字幕和转场声。提示音和转场声按用途选不同音效，配乐可听且对白清楚。"
        "先核对 plan_video_script 返回的 stock_review 和候选，只选能补充具体信息、时长足够的素材入轨。"
        "核对候选后决定保留主讲时，可直接填 stock_skip_reasons，例如 {\"2\":\"取景会挡住讲者\"}。"
        "语义多字幕默认启用。先看 caption_wrap_review；needs_phrasing 要回到原话给完整意群补标点或校对原声时码，优先用固定上下两行逐句淡入。"
        "草稿回读 line_layout.native_wrap_risk 标出仍可能出现的原生换行，可按该字幕时段抽帧复核。"
        "短分点按信息关系选静态强调或多字幕，校对 SRT 保留每项原声入点。长观点列举可用持续分点卡，其间保留普通对白字幕。"
        "多字幕同步设计黄字强调。逐拍用 caption.keywords 点明原话的比较对象、结论或关键数字，回读 yellow_terms 核对。"
        "实拍主讲默认剪映磨皮 0.20。白边人物、上下分屏和方框之间至少隔两段其他构图。连续同种构图合并计数。"
        "有新信息才用实景覆盖已有 talk 的画面，保留同期声和字幕。独立无口播素材不计构图间隔，按 composition_review.runs 核对。"
        "仅明确指定 portrait_focus 才做白边人物，按 portrait_temporal_review 的 edge_watch 定位成片，连看转头、抬手及轮廓变化处。"
        "并列分点用无序号卡，步骤有明确顺序才用编号，同种卡片动效每片只用一次。"
        "普通句无需设置 single。仅用户明确禁用多字幕才填 multi_captions=false。黑描边和黑阴影择一。"
        "已有定剪配方可用 plan_video_edit、deliver_video_edit。"
        "要成片时用 execute_video_script(export_mp4=true) 一并取得原生 MP4、可编辑草稿和已配置的封面。"
        "遇到 caption_phrasing_required 按原声时码修订断句。收到 manual_export_required 后直接交接用户。"
        "按各工具的可用状态、草稿回读和实际成片推进。明确遇到剪映兼容问题时再用 probe_jianying_desktop 排查。"
        "回复草稿名、路径、失败原因和剪映手动导出提示，然后结束导出。OpenFilm 用来制作入轨素材或抽帧预览。"
        "卖家口播按三个参考草稿的 seller_reference 风格编排，参考稿只学分镜字体动画。按台词用 search_broll_shots 找剪映库存画面，通常每镜留 5–8 秒，"
        "用 get_broll_shot 获取选段，place_broll_shots 在后台生成全屏或人物分屏的新草稿。"
        "普通口播保留全屏讲者。为需要补镜的场景明确写 stock.query，本地镜头不足时规划工具会查剪映网页。"
        "缺镜或需要贴纸时主动取材。收到 authorization_required 立即打开一次性剪映官方登录页，请用户登录并关窗。"
        "看到 login_window_opened 就提示用户操作，按 retry_arguments 接着搜或取材。有效会话复用后台授权。用户明确要求全程无弹窗时才关闭自动弹窗。"
        "用 get_jianying_web_stock 获取所选素材，填写 use_case 和经预览或试听确认的 description。成功获取后自动入库。"
        "索引命中但本地文件缺失时，沿用命中的 candidate_id 重新获取。试听官方音效和配乐，分别填 sound_cues 与 bgm，再执行脚本。"
        "三稿的设计时码见 get_video_workflow(profile='reference',detail='profile')。需要选原话时用 analyze_media_batch。"
        "用 list_video_editing_modules 找构图、字幕和文字标注模块。"
    ),
)

for group in (workflow, screen, ai_video, status, drafts, jianying_audio, media, repeated_takes, creator, design, production, openfilm, desktop):
    for tool in group.TOOLS:
        mcp.add_tool(tool)


def production_server() -> FastMCP:
    """The same tools, without freeform authoring, stock browsing or project discovery."""
    server = FastMCP("JianyingTalkingHead", instructions=(
        "拼接已生成的本地 AI 视频用 produce_ai_video(clips)，按顺序保留原声，默认直切，指定接缝才填 transitions。"
        "软件或恐怖游戏录屏按 inspect_screen_recording 的观察表填事实，再调 produce_screen_video。已有讲解保留原声。新旁白默认解说小帅，用户点名填 voice_name，要求挑选时才传 choose_voice。"
        "只有本期实拍和题目时调用 produce_talking_head。只传 sources 和 episode_title，委托出片加 delivery='mp4'。"
        "给实拍目录时省略 source_scope，继承此目录的本机许可。整片限制自有素材、禁联网才用 provided_only。"
        "用户另行允许使用剪映库可传 workflow。核对 source_report 和审片提示。"
        "缺候选才从本批原话核对事实，按返回的 intake_path 调 assemble_series_episode。"
        "只用本地转写。交付前说明复核项，不自动发布。"
    ))
    for tool in (workflow.produce_talking_head, media.get_media_batch_context, workflow.assemble_series_episode,
                 media.review_export, *screen.TOOLS, *ai_video.TOOLS):
        server.add_tool(tool)
    server.add_tool(status.get_production_capabilities, name="get_jianying_capabilities")
    server.add_tool(desktop.export_episode_mp4, name="export_jianying_mp4")
    server.add_tool(media.verify_local_dialogue, name="verify_audio_dialogue")
    return server


def _compile_episode_cli(arguments: list[str]) -> dict:
    from pathlib import Path

    from .config import Settings
    from .storyboard import check_script_graphics, compile_episode, prepare_ending, read_episode_file

    spec_path = Path(arguments[0]).expanduser().resolve()
    media_root = arguments[arguments.index("--media-root") + 1] if "--media-root" in arguments else None
    spec = prepare_ending(read_episode_file(spec_path, media_root))
    check_script_graphics(spec.get("beats") or [])
    preview = int(arguments[arguments.index("--preview") + 1]) if "--preview" in arguments else 0
    settings = Settings.from_env()
    return compile_episode(
        settings, spec, preview_frames=preview,
        mixdown="--mixdown" in arguments, openfilm_project="--openfilm" in arguments,
    )


def main() -> None:
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command and hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    if command in {"-h", "--help", "help"}:
        print("jianying-ai-mcp [tools [工具名] | call 工具名 [--args JSON | --args-file 文件] | serve-http [--port 端口]]\n"
              "tools 和 call 可传 --url 连接本地 HTTP 服务。无子命令时启动 MCP stdio。serve-production 提供口播、录屏、AI 视频拼接与复核工具。\n"
              "口播剪辑用 produce 实拍目录 原题 [--delivery trial|draft|mp4]，默认建稿，按目录继承素材许可。\n"
              "本机口播素材许可用 episode-sources {show,allow,forget}，allow 可加 --pin-from。\n"
              "安装与验收命令有 setup [--whole-presenter] [--screen-ocr]、doctor、self-test、openfilm-status、install-openfilm 和 compile-episode。")
        return
    if command == "serve-production":
        production_server().run(transport="stdio")
        return
    if command == "episode-sources":
        from .episode_sources import configure
        try:
            print(json.dumps(configure(sys.argv[2:]), ensure_ascii=False, indent=2))
        except (OSError, ValueError, RuntimeError) as exc:
            raise SystemExit(str(exc)) from exc
        return
    if command in {"tools", "call", "produce", "serve-http"}:
        from .client_cli import run_client, serve_http
        if command == "serve-http":
            serve_http(mcp, sys.argv[2:])
        else:
            run_client(command, sys.argv[2:])
        return
    if command == "setup":
        from .setup_runtime import setup
        print(json.dumps(setup(whole_presenter="--whole-presenter" in sys.argv[2:],
                               screen_ocr="--screen-ocr" in sys.argv[2:]), ensure_ascii=False, indent=2))
        return
    if command == "doctor":
        from .config import Settings, compatibility_notice
        settings = Settings.from_env()
        report = status._capabilities(settings)
        report["historical_compatibility"] = compatibility_notice(settings)
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return
    if command == "self-test":
        import asyncio
        from pathlib import Path
        from .self_test import run
        result = asyncio.run(run(Path(sys.argv[2]) if len(sys.argv) > 2 else None))
        print(json.dumps(result, ensure_ascii=False, indent=2))
        if not result["passed"]:
            raise SystemExit(1)
        return
    if command in {"install-openfilm", "install_openfilm"}:
        print(json.dumps(openfilm_runtime.install_runtime(), ensure_ascii=False, indent=1))
        return
    if command in {"openfilm-status", "openfilm_status"}:
        print(json.dumps(openfilm_runtime.describe_runtime(), ensure_ascii=False, indent=1))
        return
    if command in {"compile-episode", "compile_episode"}:
        if len(sys.argv) < 3:
            raise SystemExit("用法: jianying-ai-mcp compile-episode <spec.json> [--mixdown] [--preview N]")
        print(json.dumps(_compile_episode_cli(sys.argv[2:]), ensure_ascii=False, indent=1))
        return
    transport = os.environ.get("JIANYING_MCP_TRANSPORT", "stdio")
    if transport not in {"stdio", "sse", "streamable-http"}:
        raise ValueError(f"不支持的 JIANYING_MCP_TRANSPORT: {transport}")
    mcp.run(transport=transport)
