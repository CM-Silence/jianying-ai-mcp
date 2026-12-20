from __future__ import annotations

from importlib.resources import files
from typing import Literal, get_args


WorkflowProfile = Literal["general", "dialogue", "tutorial", "promo", "reference", "template", "animation"]
WorkflowDetail = Literal["brief", "profile", "full"]
WorkflowSection = Literal["plan", "sources", "edit", "finish", "review", "prompts"]


def making_guide(topic: Literal["storyboard", "captions", "motion"]) -> str:
    return files("jianying_ai_mcp").joinpath("workflow_guides", f"making-{topic}.md").read_text(encoding="utf-8").strip()

_ROUTES = {
    "dialogue": "口播粗剪先处理气口和冗余，再美颜、配 BGM、加素材。可从成片复核关键句。",
    "tutorial": "可局部抽帧查看按钮、代码、步骤和画面结果。",
    "promo": "可组合实拍、图卡、旁白、配乐和自定义动效。",
    "reference": "用 detail=profile 查看三个卖家口播草稿的带时码拆解、字体动画和分镜停留方式。",
    "template": "build_from_reference 和 batch_from_template 支持复用草稿及换料。",
    "animation": "list_motion_recipes 提供可填写的图卡配方，create_motion_clip 生成可直接入轨的素材。",
}

_BRIEF = (
    "实拍口播优先用 produce_talking_head 传 sources 和 episode_title 原题，成片加 delivery='mp4'。指定实拍目录时省略 source_scope，继承本机许可。整片限自有、禁联网才填 provided_only，单次授权剪映库可填 workflow。核对 source_report 和复听项。"
    "分步审核用 analyze_media_batch 核对 episode.candidate_facts，按 candidate_form 编号调 assemble_series_episode。CLI 用 trial_args_path 试编译、draft_args_path 建稿。多期用 assemble_series_batch。缺候选再填原话编号，缺证据交复核。"
    "分步出片用 export_args 调 export_jianying_mp4。CLI 用 export_args_path 导出，用 review_args_path 调 review_export，逐个用 dialogue_args_paths 调 verify_audio_dialogue。"
    "跨录次同题用相同 topic，段内换题用 subtopics 标首句源字幕号。按 checks.listen 复听，按 checks.scene_review 复看。"
    "编辑用 explains 登记新增信息。分工跟到小结，条件跟到结果。缺成对条件或可靠前景时不自动抠人。"
    "已授权的工作流按原话动作搜剪映，编辑可预设 action_sounds。生产表单不选材或动效。"
    "看 library_selections 的 used 和成片 music_check。遇到 music_review_required 保留成片并复听。编号教程核对步骤和结果。以下为自由剪辑。"
    "口播先用 plan_video_script(rough_cut_only=true) 粗剪气口，去掉废话、重录和多余等待，保留换句呼吸。"
    "按定剪选段先美颜，再配 BGM，最后加素材并对齐字幕。列举可选逐项字幕，三四项持续对照可用分点卡。"
    "栏目指定双页收尾时设 require_summary=true，制作入轨的片尾 HTML。用 spec.ending 填结论卡，voice=last_talk 可沿用末镜原声。发布后看 summary_review。分屏回全屏加短转场。"
    "字幕沿用原声时码，能对齐的脚本校对同步落字。先处理 caption_sync_calls，回听 caption_sync_review 标出的镜头。"
    "出现 repeated_take_review 时按原片区间重选镜头。"
    "有助于解释原话时安排相关实景上下分屏。栏目要求一分钟片必须分屏时设 require_scene_split=true。优先使用用户上传素材，缺镜写 stock.query 查剪映库存。"
    "需要登录就打开一次性授权窗口，请用户登录、关窗，然后重试原搜索和下载，选中后执行脚本入轨。"
    "按需要用 library_review 核对场景、贴纸、GIF、音效和 BGM。没有新增信息就保留主讲。整片来源受限时标记 provided_only。"
    "已有定剪选段用 plan_video_edit(name, clips) 返回 recipe_path。"
    "整片用 deliver_video_edit 或 export_jianying_mp4 走剪映原生导出。manual_export_required 时直接告知草稿名、路径和原因，请用户在剪映手动导出。"
    "本地转写时在 asr_context 写本期主题和「易混术语」，对 asr_term_review 结合原句和原声校对。"
    "白边人物、上下分屏和方框之间至少隔两段其他构图。连续同种构图只算一次，见 composition_review.runs。"
    "用 analyze_media_batch 查原话，search_broll_shots 查画面。卖家口播用 seller_reference。动效、全屏补画面和分屏查 section=edit。"
)


def load_video_workflow(
    profile: WorkflowProfile = "general", *, detail: WorkflowDetail = "full", section: WorkflowSection | None = None,
) -> dict[str, str | None]:
    if profile not in get_args(WorkflowProfile):
        raise ValueError(f"未知制作流程方向 {profile!r}。请选择已列出的方向。")

    if detail not in get_args(WorkflowDetail) or (section is not None and section not in get_args(WorkflowSection)):
        raise ValueError("未知工作流 detail 或 section")
    if section is None and (detail == "brief" or (detail == "profile" and profile == "general")):
        return {"profile": profile, "workflow": _BRIEF, "profile_notes": _ROUTES.get(profile)}

    guides = files("jianying_ai_mcp").joinpath("workflow_guides")
    if section == "prompts":
        return {"profile": profile, "workflow": guides.joinpath("prompts.md").read_text(encoding="utf-8"),
                "profile_notes": None}
    if section is not None:
        shared = guides.joinpath("production.md").read_text(encoding="utf-8")
        marker = f"<!-- section: {section} -->"
        if shared.count(marker) != 1:
            raise ValueError(f"工作流指南缺少唯一章节标记 {section}")
        content = shared.partition(marker)[2].partition("<!-- section:")[0].strip()
        result = {"profile": profile, "workflow": content, "profile_notes": None}
        if section == "edit":
            result["production_guidance"] = making_guide("storyboard")
        return result
    if detail == "profile" and profile != "general":
        return {"profile": profile, "workflow": None, "profile_notes": guides.joinpath(f"{profile}.md").read_text(encoding="utf-8")}
    return {
        "profile": profile,
        "workflow": guides.joinpath("production.md").read_text(encoding="utf-8"),
        "profile_notes": (
            guides.joinpath(f"{profile}.md").read_text(encoding="utf-8") if profile != "general" else None
        ),
    }
