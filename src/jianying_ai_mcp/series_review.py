"""Hand the exact draft's local review arguments to the next two MCP calls."""
from __future__ import annotations

from hashlib import sha256
import json
from pathlib import Path
import re

from .export_review import MAX_REVIEW_FRAMES
from .file_io import atomic_text_writer
from .production_graphics import create_output_folder
from .series_assembly import FPS
from .series_scene_review import landed_sounds


def _save(path: Path, value: dict) -> str:
    with atomic_text_writer(path) as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2)
    return str(path)


def _fingerprint(draft: Path) -> str:
    path = draft / "draft_content.json"
    if path.resolve() != path:
        raise ValueError("草稿内容不在原目录")
    return sha256(path.read_bytes()).hexdigest()


def _dialogue(timeline, captions):
    """Rejoin pages of one source cue, never a whole discussion across several ASR segments."""
    by_shot = {row["scene"]: [] for row in timeline}
    for page in captions:
        text = page["text"].strip()
        span = page["target_range_us"]
        start, end = span["start"], span["start"] + span["duration"]
        mid = (start + end) * FPS / 2_000_000
        shot = next((row["scene"] for row in timeline if row["frames"][0] <= mid < row["frames"][1]), None)
        if shot is None or not text or len(text) > 300:
            raise ValueError("字幕与本次镜头无法对应")
        by_shot[shot].append({"start_ms": round(start / 1000), "text": text, "end_ms": round(end / 1000)})
    result = []
    for row in timeline:
        pages = by_shot[row["scene"]]
        splits = {p["cue"]: len(p["source_ms"]) for p in row.get("page_onsets", [])}
        counts = [1 + splits.get(n, 0) for n in range(row.get("first", 1), row.get("last", 0)+1)]
        if sum(counts) != len(pages):
            result.extend(pages)  # Older drafts may lack split provenance. Keep their native page clocks.
            continue
        pos = 0
        for n in counts:
            part = pages[pos:pos+n]
            pos += n
            text = "".join(p["text"] for p in part)
            if len(text) <= 300:
                result.append(dict(start_ms=part[0]["start_ms"], end_ms=part[-1]["end_ms"], text=text))
            else:
                result.extend(part)
    return result


def _focus(lock, receipt):
    checks = lock["checks"]
    scenes = checks.get("scene_review", {})
    times = [card["review_at_s"] for card in (receipt.get("summary_review") or {}).get("cards", [])
             if "review_at_s" in card]
    for scene in scenes.get("watch", []):
        times.extend(edge["program_s"] for edge in scene.get("edge_watch", {}).values() if "program_s" in edge)
        times.extend(sound["at_s"] for sound in scene.get("sounds", []))
    times.extend(sound["at_s"] for sound in scenes.get("label_sounds", []))
    times.extend(item.get("impact_s", item["start_s"]+.5) for item in scenes.get("motion", []))
    times.extend(c["at"] for c in checks.get("listen", []))
    for row in checks.get("decision_windows", []):
        times.extend([row["start_s"] + .2, row.get("action_cue_s")])
    for scene in scenes.get("watch", []):
        times.extend([(scene["start_s"] + scene["end_s"]) / 2, scene["end_s"] - .12])
    duration = lock["timeline"][-1]["frames"][1] / FPS
    times.extend([duration - 1, duration - 6, duration - 12])
    return list(dict.fromkeys(round(t, 3) for t in times if t is not None and 0 < t < duration - 1 / FPS))


def prepare_export(folder: Path, lock: dict, receipt: dict) -> dict:
    """Called only after successful local assembly and native caption readback."""
    draft = Path(receipt["draft_path"])
    args = {"draft_name": draft.name, "series_job_id": folder.name}
    plan = {**args, "draft_sha256": _fingerprint(draft), "focus": _focus(lock, receipt),
            "dialogue": _dialogue(lock["timeline"], receipt["caption_readback"])}
    if "music_mix" in lock:
        plan["music_mix"] = lock["music_mix"]
    if marks := landed_sounds(receipt.get("speaker_review") or {}):
        plan["actions"] = sorted(marks, key=lambda m: m["start"])
    _save(folder / "review-plan.json", plan)
    return {"export_args": args, "export_args_path": _save(folder / "export.json", args)}


def review_arguments(settings, draft: Path, job: str, output: str) -> dict:
    """Use one named job. Never scan folders or run a transcription on export."""
    if not re.fullmatch(r"job-[a-z0-9_]{8}", job) or not draft.name.endswith("-" + job):
        raise ValueError("审片编号不属于本草稿")
    path = settings.work_root.resolve() / "production" / "series" / job / "review-plan.json"
    if path.resolve() != path:
        raise ValueError("审片计划必须来自本次工作区")
    plan = json.loads(path.read_text(encoding="utf-8"))
    if (plan["draft_name"] != draft.name or plan["series_job_id"] != job
            or plan["draft_sha256"] != _fingerprint(draft)):
        raise ValueError("草稿已修改或不是此审片计划对应的版本")
    dest = create_output_folder(settings, "series_review")
    focus = plan["focus"][:MAX_REVIEW_FRAMES - 2]  # reserve opening and final frames
    frames = _save(dest / "frames.json", dict(media_path=output, focus_times=focus, max_frames=max(12, len(focus)+2)))
    words = plan["dialogue"]
    dialogue = [_save(dest / f"dialogue-{i//24+1}.json",
                      dict(media_path=output, transcription="local", expected=words[i:i+24]))
                for i in range(0, len(words), 24)]
    audio = {}
    if "music_mix" in plan:
        from .series_music import check_export
        audio["music_check"] = check_export(settings, draft, output, plan["music_mix"])
    if plan.get("actions"):
        from .series_music import check_actions
        audio["action_check"] = check_actions(settings, draft, output, plan["actions"])
    return {"review_args_path": frames, "dialogue_args_paths": dialogue, **audio,
            "additional_focus_times": plan["focus"][len(focus):], "review_required": True,
            "next_action": "用 review_args_path 调 review_export，逐个用 dialogue_args_paths 调 verify_audio_dialogue。"
                           "另看 additional_focus_times 的时点。核对实际画面并复听，导出成功仍需编辑签收。"}
