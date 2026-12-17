"""Publish selected B-roll with an episode and report the actual serialized video segments."""
from __future__ import annotations

import json
from collections import Counter
from copy import deepcopy
from pathlib import Path

from .broll_library import get_broll_shot
from .config import Settings
from .caption_wrap import draft_line_layout
from .draft_ops import build_manifest
from .editing_modules.captions.highlights import COLOR as HIGHLIGHT_COLOR
from .episode_broll import stock_track_name
from .picture_pacing import review_repeated_takes
from .production_styles import SELLER_HIGHLIGHT, SPEAKER_HIGHLIGHT, SPEAKER_SECONDARY
from .storyboard import compile_episode, dialogue_preflight, repeated_take_issue


def place_broll_shots(settings: Settings, spec: dict, placements: list[dict], *, dry_run: bool = True,
                      openfilm_project: bool = False, update_existing: bool = False) -> dict:
    if not placements:
        raise ValueError("至少选择一个库存选段")
    if not isinstance(spec.get("broll", []), list):
        raise ValueError("spec.broll 必须为数组")
    rows = list(spec.get("broll", []))
    for row in placements:
        if row not in rows:
            rows.append(row)
    blocked = []
    for key in dict.fromkeys(r["shot_id"] for r in rows if isinstance(r, dict) and "shot_id" in r):
        shot = get_broll_shot(settings, key)
        if not shot["timeline_ready"]:
            blocked.append({field: shot[field] for field in ("shot_id", "availability", "next_action")})
    if blocked:
        return {"success": False, "status": "not_timeline_ready", "blocked": blocked, "draft_path": None}

    episode = {"style_preset": "seller_reference", **spec, "broll": rows}
    return publish_episode(settings, episode, dry_run=dry_run, openfilm_project=openfilm_project, update_existing=update_existing)


def publish_episode(settings: Settings, episode: dict, *, dry_run: bool, openfilm_project: bool = False,
                    update_existing: bool = False) -> dict:
    repeats = review_repeated_takes(episode.get("beats") or [], episode.get("fps", 30))
    if repeats:
        return repeated_take_issue(repeats)
    compiled = compile_episode(settings, episode, include_manifest=True, openfilm_project=openfilm_project)
    if not dry_run and (episode.get("require_timed_lines") or "publication" in episode):
        if issue := dialogue_preflight(compiled["dialogue_cut_review"], compiled["caption_sync_review"],
                                       compiled["untimed_lines"], final="publication" in episode):
            return issue
    safety = compiled.get("caption_safety") or {}
    beats = compiled["episode"]["beats"]
    adjustments = {
        **({"speaker_review": compiled["speaker_review"]} if "speaker_review" in compiled else {}),
        "dialogue_cut_review": compiled.get("dialogue_cut_review"),
        "composition_review": compiled.get("composition_review"),
        "summary_review": compiled["summary_review"],
        "caption_wrap_review": compiled["caption_wrap_review"],
        "narrative_order": compiled["narrative_order"], "warning_review": compiled["warning_review"],
        **{key: compiled[key] for key in ("portrait_review", "portrait_beats", "portrait_skipped",
                                          "portrait_temporal_review") if key in compiled},
        "point_overlay_review": [{"beat": beat["index"], "layout": beat["point_overlay_layout"],
                                  "style": beat["point_overlay_style"], "marker": beat["point_overlay_marker"],
                                  "rects": beat["point_overlay_rects"], "caption_policy": beat["caption_policy"],
                                  **beat["point_overlay_fit"]}
                                 for beat in beats if beat.get("point_overlay_fit")],
        "point_overlay_fallbacks": [{"beat": beat["index"], **beat["point_overlay_fallback"]}
                                    for beat in beats if beat.get("point_overlay_fallback")],
        "point_overlay_alternates": [{"beat": beat["index"], "style": beat["point_overlay_alternate"]}
                                     for beat in beats if beat.get("point_overlay_alternate")],
        "scene_timing_adjustments": [{"beat": beat["index"], **beat["scene_timing"]}
                                     for beat in beats if beat.get("scene_timing")],
    }
    if any(issue["code"] == "no_safe_space" for issue in safety.get("review", [])):
        return {"success": False, "status": "caption_layout_required", "draft_path": None, "caption_safety": safety,
                "caption_sync_review": compiled.get("caption_sync_review", []),
                "timeline_path": compiled["timeline_path"], "warnings": compiled.get("warnings", []), **adjustments}
    published = build_manifest(settings, compiled["manifest"], dry_run=dry_run, update_existing=update_existing)
    planned = compiled.get("broll", [])
    result = {**published, "status": "validated" if dry_run else "placed",
              "timeline_path": compiled["timeline_path"], "warnings": compiled.get("warnings", []),
              "caption_sync_review": compiled.get("caption_sync_review", []),
              "caption_safety": compiled.get("caption_safety"), "openfilm_project_path": compiled.get("openfilm_project_path"),
              **adjustments}
    beauty = result.get("beauty_review") or {}
    if beauty.get("status") == "resource_missing":
        result["warnings"] = [*result["warnings"], "本机缺少剪映原生磨皮资源。" + beauty["next_action"]]
    result.update({key: compiled[key] for key in ("stock_scene_preprocessing", "resolved_split_layouts", "split_return_transitions")
                   if key in compiled})
    if dry_run:
        return {**result, "planned": planned}

    try:
        content = json.loads((Path(published["draft_path"]) / "draft_content.json").read_text(encoding="utf-8"))
        readback = _read_placements(content, compiled) if planned else []
        captions = _caption_readback(content)
        summary = _read_summary(content, compiled["summary_review"])
        if "speaker_review" in result:
            from .speaker_edit import readback as read_speaker
            result["speaker_review"]["readback"] = read_speaker(content, compiled["manifest"])
    except (OSError, ValueError, KeyError, StopIteration) as exc:
        return {**result, "success": False, "status": "readback_mismatch", "error": str(exc)}
    wrap_risks = [{"text": row["text"], "target_range_us": row["target_range_us"], **row["line_layout"]}
                  for row in captions if row.get("line_layout", {}).get("native_wrap_risk")]
    return {**result, "readback": readback, "caption_readback": captions, "caption_wrap_risks": wrap_risks,
            "caption_overlap_review": caption_overlap_review(captions), "summary_review": summary}


def caption_overlap_review(captions):
    """Count simultaneously active native caption segments on half-open timeline ranges."""
    changes = Counter()
    for caption in captions:
        timing = caption["target_range_us"]
        start = timing["start"]
        changes[start] += 1
        changes[start + timing["duration"]] -= 1
    active = peak = 0
    windows = []
    for time, delta in sorted(changes.items()):
        before = active
        active += delta
        peak = max(peak, active)
        if before < 2 <= active:
            windows.append({"start_us": time})
        if active < 2 <= before:
            windows[-1]["end_us"] = time
    return {"peak_segments": peak, "windows": windows,
            "total_overlap_us": sum(w["end_us"] - w["start_us"] for w in windows)}


def _read_summary(content: dict, review: dict) -> dict:
    if not review["cards"]:
        return review
    review = deepcopy(review)
    materials = {item["id"]: Path(item.get("path") or "") for key in ("videos", "audios")
                 for item in content["materials"].get(key, [])}
    main = [segment for track in content["tracks"] if track["type"] == "video" and track["name"] == "主画面"
            for segment in track["segments"]]
    voices = [segment for track in content["tracks"] if track["type"] == "audio" and track["name"].startswith("旁白")
              for segment in track["segments"]]
    for card in review["cards"]:
        span = card["target_range_us"]
        segment = next((item for item in main if item["target_timerange"] == span and
                        materials[item["material_id"]] == Path(card["source"])), None)
        if segment is None:
            raise ValueError(f"第 {card['beat']} 镜片尾动画未在预期时段写入主画面。")
        card["segment_id"] = segment["id"]
        if card["has_voice"]:
            voice = next((item["target_timerange"] for item in voices if item["target_timerange"]["start"] == span["start"]
                          and materials[item["material_id"]] == Path(card["voice_source"])), None)
            if voice is None or not 0 < voice["duration"] <= span["duration"]:
                raise ValueError(f"第 {card['beat']} 镜片尾原声未正确写入旁白轨。")
            card["voice_target_range_us"] = voice
    return {**review, "status": "placed"}


def _black_outline_width(style: dict) -> float:
    widths = []
    for stroke in style.get("strokes", []):
        solid = stroke.get("content", {}).get("solid", {})
        if solid.get("color") == [0, 0, 0] and solid.get("alpha", 1) > 0:
            widths.append(stroke.get("width", 0))
    return round(max(widths, default=0) / 0.002, 3)


def _caption_readback(content: dict) -> list[dict]:
    texts = {m["id"]: m for m in content["materials"].get("texts", []) if m.get("content")}
    canvas = content.get("canvas_config") or {}
    anims = {m["id"]: m.get("animations", []) for m in content["materials"].get("material_animations", [])}
    rows = []
    for t in content["tracks"]:
        if t["type"] != "text" or not t["name"].startswith(("字幕", "原生字幕")):
            continue
        for s in t["segments"]:
            material = texts[s["material_id"]]
            body = json.loads(material["content"])
            styles = body["styles"]
            yellow_terms = []
            accented = []
            for run in styles:
                solid = run.get("fill", {}).get("content", {}).get("solid", {})
                color = tuple(solid.get("color") or ())
                if color in (SELLER_HIGHLIGHT, SPEAKER_HIGHLIGHT, HIGHLIGHT_COLOR, SPEAKER_SECONDARY) and solid.get("alpha", 1) > 0:
                    start, end = run.get("range", (0, len(body["text"])))
                    accented.append(body["text"][start:end])
                    if color != SPEAKER_SECONDARY:
                        yellow_terms.append(body["text"][start:end])
            edge_modes = sorted({"both" if run.get("strokes") and run.get("shadows")
                                 else "outline" if run.get("strokes")
                                 else "shadow" if run.get("shadows") else "none" for run in styles})
            rows.append({"text": body["text"], "target_range_us": s["target_timerange"], "yellow_terms": yellow_terms,
                         "accented_terms": accented,
                         **draft_line_layout(canvas, material, body),
                         "position": s["clip"]["transform"], "rotation": s["clip"].get("rotation", 0),
                         **({"transform_keyframes": {group["property_type"]: [
                             {"time_us": point["time_offset"], "value": point["values"][0]}
                             for point in group["keyframe_list"]]
                             for group in s["common_keyframes"] if group["property_type"] in
                             ("KFTypeScaleX", "KFTypeScaleY", "KFTypeRotation")}} if s.get("common_keyframes") else {}),
                         "sizes": sorted({r["size"] for r in styles}),
                         "min_black_outline_width": min((_black_outline_width(r) for r in styles), default=0),
                         "contrast_effects": edge_modes,
                         "entrances": [a["name"] for ref in s.get("extra_material_refs", []) for a in anims.get(ref, [])
                                       if a.get("type") == "in"]})
    return sorted(rows, key=lambda r: r["target_range_us"]["start"])


def _read_placements(content: dict, compiled: dict) -> list[dict]:
    track_names = {stock_track_name(row) for row in compiled["broll"]}
    expected = {(t["name"], s["start"]): s for t in compiled["manifest"]["tracks"] if t["name"] in track_names
                for s in t["segments"]}
    speaker_segments = next((t["segments"] for t in content["tracks"] if t["name"] == "补充镜头人物"), [])
    segments = {(t["name"], s["target_timerange"]["start"]): s for t in content["tracks"]
                if t["type"] == "video" and t["name"] in track_names for s in t["segments"]}
    materials = {m["id"]: m for m in content["materials"]["videos"]}
    modes = {m["id"]: m.get("name") for collection in content["materials"].values() if isinstance(collection, list)
             for m in collection if isinstance(m, dict) and m.get("type") == "mix_mode"}
    readback = []
    if len(segments) != len(compiled["broll"]):
        raise ValueError("回读的补充镜头数量与分镜不符")
    fps = compiled["manifest"]["draft"]["fps"]
    for row in compiled["broll"]:
        track = stock_track_name(row)
        start = (row["start_frame"] * 1_000_000 // fps if row.get("speaker_scene")
                 else round(row["start_frame"] * 1_000_000 / fps))
        clip = expected[(track, start)]
        end = start + clip["duration"]
        segment = segments.get((track, start))
        if not segment or segment["target_timerange"]["duration"] != end - start or segment["volume"] != 0:
            raise ValueError(f"补充镜头的成片区间或音量与分镜不符，预期起点 {start} 微秒")
        material = materials[segment["material_id"]]
        if Path(material["path"]) != Path(clip["source"]) or segment["source_timerange"]["start"] != clip["source_start"]:
            raise ValueError(f"补充镜头的源媒体或入点与分镜不符，成片起点 {start} 微秒")
        actual_source_duration = segment["source_timerange"]["duration"]
        if abs(actual_source_duration - clip["source_duration"]) > 1000:
            raise ValueError(f"补充镜头的实际源时长与分镜不符，成片起点 {start} 微秒")
        ratio = actual_source_duration / segment["target_timerange"]["duration"]
        speed = segment.get("speed", ratio)
        if abs(speed - ratio) > 1e-6:
            raise ValueError(f"补充镜头的实际倍速与时码不符，成片起点 {start} 微秒")
        if "asset_id" in row and material.get("material_id") != row["asset_id"]:
            raise ValueError(f"原生素材身份与镜头 {row['shot_id']} 不符")
        actual_clip = segment["clip"]
        mix_mode = next((modes[key] for key in segment.get("extra_material_refs", []) if key in modes), None)
        if clip.get("mix_mode") != mix_mode:
            raise ValueError(f"实际混合模式与分镜不符，成片起点 {start} 微秒")
        if "inset_rect" in row:
            placement = clip["clip"]
            for point in ("x", "y"):
                if (abs(actual_clip["transform"][point] - placement[f"transform_{point}"]) > 1e-6
                        or abs(actual_clip["scale"][point] - placement[f"scale_{point}"]) > 1e-6):
                    raise ValueError(f"素材动效实际位置或缩放与分镜不符，成片起点 {start} 微秒")
        speakers = [{"target_range_us": s["target_timerange"], "volume": s["volume"],
                     "transform": s["clip"]["transform"]} for s in speaker_segments
                    if "inset_rect" not in row and start <= s["target_timerange"]["start"] < end]
        readback.append({"shot_id": row.get("shot_id"), "layout": row["layout"], "track": track,
                         **({"speaker_scene": row["speaker_scene"]} if "speaker_scene" in row else {}),
                         "segment_id": segment["id"], "target_range_us": segment["target_timerange"],
                         "selected_source_start_s": row["source_start"], "track_source_range_us": segment["source_timerange"],
                         "selected_source_duration_s": row["source_duration_us"] / 1e6,
                         "speed": speed,
                         "track_media_path": material["path"], "asset_id": row.get("asset_id"),
                         "draft_material_id": segment["material_id"], "speaker_panel_segments": speakers,
                         "volume": segment["volume"], "transform": actual_clip["transform"],
                         **({"resolved_split": row["resolved_split"]} if "resolved_split" in row else {}),
                         **({"preprocessing": row["preprocessing"]} if "preprocessing" in row else {}),
                         **({"compositing": row["compositing"], "mix_mode": mix_mode} if "compositing" in row else {}),
                         **({"scale": actual_clip["scale"]} if "inset_rect" in row else {})})
    return readback
