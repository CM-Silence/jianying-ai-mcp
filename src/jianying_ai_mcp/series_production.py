"""Small-client entry point. Reuse the standard batch, assembly, export and review services."""
from __future__ import annotations

import json
from pathlib import Path
from time import perf_counter
from typing import Literal

from .asset_batch import MaterialScope, analyze_media_batch
from .audio_production import verify_audio_dialogue
from .config import Settings
from .desktop_export import export_or_handoff, manual_export
from .export_review import review_export
from .file_io import atomic_text_writer
from .series import assemble
from .series_recipes import SeriesFacts

Delivery = Literal["trial", "draft", "mp4"]


def _handoff(result: dict) -> dict:
    """Keep decisions and recoverable outputs ahead of potentially long transcripts in text clients."""
    first = ("success", "status", "reason", "review_required", "next_action", "next_tool", "mp4_path",
             "draft_path", "review_path", "review_player_path", "review_summary", "review_error", "review_flags",
             "source_report", "listen",
             "music_check", "action_check", "additional_focus_times", "intake_path", "cue_sheet_path", "scene_review")
    return {**{key: result[key] for key in first if key in result}, **result}


def _arguments(path: str, video: str) -> dict:
    args = json.loads(Path(path).read_text(encoding="utf-8-sig"))
    if not isinstance(args, dict) or args.get("media_path") != video:
        raise ValueError("审片参数与本次导出不一致")
    return args


def _check_dialogue(settings: Settings, output: str, exported: dict) -> tuple[list[dict], list[dict]]:
    expected = [_arguments(path, output)["expected"] for path in exported["dialogue_args_paths"]]
    if not expected or not all(expected):
        raise ValueError("缺少本次成片需要逐句核对的对白表")
    dialogue, listen = [], []
    for words in expected:
        batch = verify_audio_dialogue(settings, output, words, transcription="local")
        if [cue["index"] for cue in batch["checks"]] != list(range(len(words))):
            raise ValueError("对白复核结果未覆盖本次逐句计划")
        dialogue.append(batch)
        for cue in batch["checks"]:
            if cue["needs_manual_review"]:
                row = {**words[cue["index"]], "reason": cue["review_reason"]}
                evidence = cue.get("evidence") or {}
                if all(type(m.get(k)) == int for m in (row, evidence) for k in ("start_ms", "end_ms")):
                    # Include both observations. The second ASR may have attached the
                    # first word to the preceding breath. Never move a subtitle on that alone.
                    row["recognized_ms"] = [evidence["start_ms"], evidence["end_ms"]]
                    row["listen_ms"] = [max(0, min(evidence["start_ms"], row["start_ms"])-180),
                                        max(evidence["end_ms"], row["end_ms"])+180]
                if cue["review_reason"] == "homophone_only" and evidence.get("matched_text"):
                    row["alternate_reading"] = evidence["matched_text"]
                listen.append(row)
    return dialogue, listen


_REVIEW_ERRORS = (KeyError, ValueError, TypeError, OSError, RuntimeError, IndexError)


def _review(settings: Settings, exported: dict, *, title="口播成片", scenes=None) -> dict:
    """Preserve picture warnings even when the independent local speech check cannot run."""
    output = exported["output_path"]
    visual = _arguments(exported["review_args_path"], output)
    review = review_export(settings, output, max_frames=visual["max_frames"], focus_times=visual["focus_times"])
    issues = {key: review[key] for key in ("alternating_segments", "green_segments", "black_segments", "warnings")
              if review.get(key)}
    result = {"review_flags": issues, "review_args_path": exported["review_args_path"]}
    for kind in ("music", "action"):
        key = kind + "_check"
        if key in exported:
            result[key] = exported[key]
            if exported[key]["status"] != "present":
                issues[kind] = exported[key]["reason"]
    try:
        dialogue, listen = _check_dialogue(settings, output, exported)
    except _REVIEW_ERRORS as exc:
        dialogue, listen = [], []
        result["review_error"] = str(exc)[:240]
    else:
        result["dialogue_args_paths"] = exported["dialogue_args_paths"]
        if any(batch.get("transcript_status") in {"disabled", "unavailable"} for batch in dialogue):
            issues["dialogue_unavailable"] = True
            result["review_error"] = "本机转写不可用，需复听全部对白。"
    result["review_summary"] = {
        "completed": ["review_export"] + (["verify_audio_dialogue"] if dialogue and "review_error" not in result else []),
        "frames_dir": review.get("review_dir"), "samples": len(review.get("frames", [])),
        "audio": {k: review["audio"][k] for k in ("integrated_lufs", "true_peak_dbtp", "single_active_channel")
                  if k in (review.get("audio") or {})},
        "dialogue_checks": sum(len(batch["checks"]) for batch in dialogue), "relisten": len(listen),
        "notice": "同一文件已完成的检查无需重复调用。按 review_path 中的本机抽帧、listen 和剪点复听，改剪或重导后重新核对。",
    }
    file = Path(exported["review_args_path"]).with_name("review.json")
    try:
        with atomic_text_writer(file) as stream:
            json.dump({"picture": review, "dialogue": dialogue, **result}, stream, ensure_ascii=False, indent=2)
        result["review_path"] = str(file)
    except OSError as exc:
        result["review_error"] = str(exc)[:240]
    # This convenience page is independent of the signed-off media and review data.
    # A missing template or a player failure must never trigger a second export.
    if Path(output).is_file():
        from .series_player import review_sections, write_player
        try:
            sections = review_sections(result, listen, scenes or {}, exported.get("additional_focus_times", ()))
            notice = "自动检查未完成，请查看复核记录并补审。" if result.get("review_error") else ""
            if issues:
                notice += "有待复核的画面或声音，请同时检查 review_flags。"
            result["review_player_path"] = write_player(file.with_name("review.html"), title,
                                                        [("本次成片", output)], sections, notice)
        except _REVIEW_ERRORS as exc:
            result["review_player_notice"] = "审片页未生成，仍可使用本次复核记录。" + str(exc)[:160]
    return {**result, "listen": listen}


def produce(settings: Settings, sources: list[str], episode_title: str, *,
            delivery: Delivery = "draft", source_scope: MaterialScope | None = None) -> dict:
    if delivery not in ("trial", "draft", "mp4"):
        raise ValueError("delivery 只接受 trial、draft 或 mp4")
    started = perf_counter()
    batch = analyze_media_batch(settings, sources, transcription="local", max_preview_frames=0,
                                episode_title=episode_title, source_scope=source_scope)
    ep = batch["episode"]
    response = {"batch_id": batch["batch_id"], "source_counts": batch["source_counts"],
                "transcript_cache_hits": batch["transcript_cache_hits"],
                "intake_s": round(perf_counter()-started, 3), "review_required": True,
                "source_policy": ep["source_policy"], "cue_sheet_path": ep["cue_sheet_path"],
                "intake_path": ep["intake_path"], "omitted_source_ids": ep["omitted_source_ids"]}
    if not batch["success"] or ep.get("status") != "ready" or not ep.get("candidate_form"):
        return _handoff({**response, "success": False, "status": "review_required", "draft_path": None,
                "reason": ep.get("reason", "缺少可核对的整套候选，需人工核对本批事实"),
                "next_tool": ep.get("next_tool"), "next_action": ep.get("next_action") or "核对本期原题与原话。"})
    response.update({k: ep[k] for k in ("candidate_facts", "candidate_form", "candidate_readings",
                                        "trial_args_path", "draft_args_path") if k in ep})
    result = assemble(settings, ep["intake_path"], SeriesFacts.model_validate(ep["candidate_form"]),
                      dry_run=delivery == "trial")
    if not result.get("success"):
        return _handoff({**response, **result})
    response.update({k: result[k] for k in ("success", "status", "recipe", "version", "assembly_s",
                    "source_report", "modules", "notes", "draft_path", "lock_path", "receipt_path", "caption_count",
                    "script_table_path", "timeline_path", "export_args", "export_args_path", "next_action",
                    "review_notice", "rotation_notice", "reason", "alternatives") if k in result})
    checks = result.get("checks", {})
    response.update({key: checks[key] for key in ("scene_review", "decision_windows") if key in checks})
    if checks.get("listen"):
        response["splice_listen"] = checks["listen"]
    if delivery != "mp4":
        return _handoff(response)
    if not settings.headless_export_home or not result.get("export_args"):
        handoff = manual_export(Path(result["draft_path"]), "缺少剪映后台引擎或本次导出参数")
        return _handoff({**response, **handoff})
    exported = export_or_handoff(settings, **result["export_args"])
    if not exported.get("success"):
        return _handoff({**response, **exported})
    if response.get("source_report", {}).get("music") and "music_check" not in exported:
        exported["music_check"] = {"status": "review", "reason": "草稿计划有配乐，但没有拿到本次成片的配乐核对结果"}
    if response.get("source_report", {}).get("action_sounds") and "action_check" not in exported:
        exported["action_check"] = {"status": "review", "reason": "草稿有动作声，未拿到成片核对结果"}
    response.update(status="exported", mp4_path=exported["output_path"],
                    to_mp4_s=round(perf_counter()-started, 3))
    response.update({k: exported[k] for k in ("review_notice", "additional_focus_times") if k in exported})
    try:
        response.update(_review(settings, exported, title=episode_title, scenes=response.get("scene_review")))
    except _REVIEW_ERRORS as exc:
        response.update(status="review_incomplete", review_error=str(exc)[:240],
                        next_action="成片已导出，自动复核未完成。对本次 MP4 调 review_export 并复听原话。")
    else:
        if response["review_flags"].get("alternating_segments"):
            response.update(success=False, status="motion_review_required",
                            next_action="检测到隔帧跳动，暂停播放与交付。检查 review_flags 对应时段。")
        elif any(response["review_flags"].get(k) for k in ("green_segments", "black_segments")):
            response.update(status="picture_review_required",
                            next_action="检查 review_flags 标记的疑似黑场或绿屏。核实画面、对白和配乐后再交付。")
        elif "review_error" in response:
            response.update(status="review_incomplete", next_action="按本次 MP4 复查画面和原话，核对 review_error。")
        elif response["review_flags"].get("music") or response.get("source_report", {}).get("music_notice"):
            response.update(status="music_review_required",
                            next_action="配乐未取到或导出后未确认响度和同步。请核对来源回执、配乐轨和成片听感。")
        elif response["review_flags"].get("action"):
            response.update(status="action_review_required",
                            next_action="动作声未全部确认。按 action_check 和 scene_review 的动作落点复听成片。")
        else:
            response["next_action"] = ("画面和对白已自动检查，同一文件无需再调复核工具。按 source_report 核对来源与降级，"
                                       "用 review_player_path 定位片段，按 scene_review、review_path、listen 审看成片并复听。"
                                       "不得将技术完成当作发布签收。")
    response["total_s"] = round(perf_counter()-started, 3)
    return _handoff(response)
