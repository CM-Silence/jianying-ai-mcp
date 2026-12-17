"""Storyboard compiler: beats in, frame timeline out.

An episode spec is deliberately editorial, not technical: it names beats, the
line being spoken, the card being shown and how pictures share the frame, and
lets this module work out frame counts, take selection, captions, sound cues
and the draft manifest.

Beat kinds:

* ``talk``    – a range of camera footage with its own audio (the speaker).
* ``media``   – any other picture: B-roll, screen recording, product shot or a
                generated video/image. Muted by default.
* ``graphic`` – a full-screen motion card from the recipe library.

``talk`` and ``media`` beats take an optional ``layout`` that splits the frame:
the beat's own footage fills one panel and ``layout.with`` (a motion card, or
another picture) fills the other. Motion cards are rendered at the exact panel
size, so a vertical card is never cropped into a landscape panel.
"""

from __future__ import annotations

import json
import math
import os
import re
import unicodedata
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from dataclasses import dataclass, field, replace
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any

from .audio_production import create_music_bed
from .asset_batch import is_retake_marker, load_batch_catalog
from .caption_faces import _text_box
from .portrait_focus import portrait_options
from .caption_placement import (CAPTION_PRESENTATIONS, MOTION_CAPTION_PRESENTATIONS, _caption_widths,
                                caption_transform_keyframes, choose_caption_anchor, expressive_caption_slots,
                                fixed_caption_slots, zone_anchor)
from .caption_text import (PUNCTUATION_MODES, CaptionPunctuation, aligned_caption_lines, caption_cues,
                           compact_caption_points, emphasis_ranges, ends_caption_sentence, follows_caption_step,
                           limit_caption_groups, parallel_clauses, semantic_caption_runs, tidy_caption, two_caption_lines,
                           visible_length, wrap_timed_caption)
from .config import Settings
from .caption_wrap import fit_caption_rows, fitted_caption_entities
from .editing_modules.layouts import read_interview_layout
from .editing_modules.layouts.rounded_face_box import ID as ROUNDED_FACE_BOX
from .editing_modules.layouts.scene_window import window_bounds
from .editorial_review import episode_review
from .media_info import parse_media_info
from .media_prepare import editing_clip, extract_audio_range, loop_scene_video, needs_upright_copy
from .motion_library import RECIPES, motion_item_starts, render_motion, scene_html
from .picture_pacing import review_repeated_takes
from .portrait_beauty import speaker_beauty
from .point_overlay import (POINT_CAPTION_TOP, PointOverlaySpaceError, has_point_overlay, read_point_overlay,
                            render_point_overlay, vary_point_overlays)
from .production import CaptionTheme, compile_video_timeline
from .production_graphics import ProductionError, absolute_file, circle_matte, validate_canvas
from .production_styles import SELLER_HIGHLIGHT, ProductionStyle, StylePreset, get_production_style
from .scene_timing import fit_source_duration
from .sound_design import (TRANSITION_SOUNDS, audio_library_plan, automatic_sound, caption_accent_tracks,
                           item_accent_tracks, plan_sound, read_sound_cues, scripted_sound_tracks, synthesize_sfx)
from .video_local_asr import clean_asr_context, configured_model
from .video_observer import _file_identity, _find_subtitle, parse_subtitle_file


BEAT_KINDS = ("talk", "media", "graphic")
SPLIT_LAYOUTS = ("stacked", "interview_box", "scene_window", ROUNDED_FACE_BOX)
BEAT_ROLES = ("summary",)
IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}
MAX_BEATS = 120
MAX_PANEL_GRAPHIC_SECONDS = 30.0
RECAP_RECIPES = frozenset(name for name, recipe in RECIPES.items() if recipe.role == "recap")
TRANSITION_POLICIES = ("auto", "all", "none")
# Caption entrance per presentation mode: a native 剪映 animation and its
# OpenFilm equivalent, so the draft and the preview move the same way.
CAPTION_ENTRANCES = {
    "single": ({"category": "text_intro", "name": "渐显", "duration": 160_000}, "fade"),
    "stack": ({"category": "text_intro", "name": "渐显", "duration": 160_000}, "fade"),
    "blocks": ({"category": "text_intro", "name": "渐显", "duration": 160_000}, "fade"),
    "words": ({"category": "text_intro", "name": "渐显", "duration": 150_000}, "fade"),
}
CAPTION_SIZE = 11.5
CAPTION_CLOCK_LABELS = {
    "source_transcript": "按原片转写时码",
    "manual_unverified": "手填入点，待对照原声",
    "text_estimate": "按文长估时，待对照原声",
    "no_transcript": "缺原声转写",
}
CAPTION_SYNC_ISSUES = {
    "missing_source_transcript": "缺有效原声时码。先转写该片段，再回听校准。",
    "script_text_differs": "与脚本文字有差异。请复听数字、否定和专有名词。若源字幕有误，提供带原片时码的校对 SRT 或 VTT 到 caption.transcript_srt_path。",
    "manual_cues_differ": "与手填字幕或入点有差异，字幕已采用原声转写时码。",
    "cut_crosses_cue": "切点穿过对白。只显示能对齐的保留文字，请回听并核对剪点。",
    "line_timing_needed": "同一条字幕有多行但缺少可核对的逐行入点。请补原片词时码或按实际话音拆成独立的 SRT cue。",
    "low_confidence": "原声转写置信度较低，请回听实际对白。",
    "missing_word_timing": "短句没有可对齐的词级时码，按原声的整句时码显示。",
    "point_timing_needed": "这句包含短分点，但只有整句入点。请回听并把各项真实入点写入校对 SRT，可保留原文并逐项旋转缩放。",
    "source_window_without_cues": "所选区间未读到带时码的对白，请复听确认。",
    "phrasing_review": "长句缺少合适的显示断点。可在该拍的逐字原话 text 中补逗号，再预览断行。",
}


def episode_input(spec, spec_path, media_root):
    if (spec is None) == (spec_path is None):
        raise ValueError("请提供 spec 或 spec_path 其中之一。")
    if spec_path is not None:
        return read_episode_file(absolute_file(spec_path, "分镜 JSON"), media_root)
    return resolve_episode_media(spec, Path(media_root).expanduser()) if media_root is not None else spec


def read_episode_file(file: Path, media_root: str | None = None) -> dict:
    """Resolve only declared media slots, relative to the spec or an explicit footage root."""
    spec = json.loads(file.read_text(encoding="utf-8-sig"))
    return resolve_episode_media(spec, Path(media_root).expanduser() if media_root else file.resolve().parent)


def resolve_episode_media(spec: dict, root: Path) -> dict:
    if not isinstance(spec, dict):
        raise ProductionError("分镜 JSON 须为对象")
    if not root.is_dir() or not root.is_absolute():
        raise ProductionError("media_root 需要存在的绝对目录")
    spec = deepcopy(spec)

    def resolve_slot(slot: Any, key: str = "source") -> None:
        if isinstance(slot, dict) and isinstance(value := slot.get(key), str) and value:
            path = Path(value).expanduser()
            slot[key] = str((root / path).resolve())
    resolve_slot(spec.get("caption_sfx"), "draft_path")
    resolve_slot(spec.get("publication"), "image_path")
    resolve_slot(spec.get("audio_library"), "draft_path")
    if isinstance(spec.get("broll"), list):
        for insert in spec["broll"]:
            resolve_slot(insert)
    bgm = spec.get("bgm")
    resolve_slot(bgm)
    if isinstance(bgm, dict):
        resolve_slot(bgm.get("jianying_audio"), "draft_path")
    if isinstance(ending := spec.get("ending"), dict):
        resolve_slot(ending.get("voice"))
        resolve_slot(ending.get("caption"), "transcript_srt_path")
        if isinstance(recap := ending.get("recap"), dict):
            resolve_slot(recap.get("voice"))
            resolve_slot(recap.get("caption"), "transcript_srt_path")
    for beat in spec.get("beats") or []:
        if isinstance(beat, dict):
            resolve_slot(beat.get("caption_sfx"), "draft_path")
            for cue in beat.get("sound_cues", []) if isinstance(beat.get("sound_cues"), list) else []:
                resolve_slot(cue)
                if isinstance(cue, dict):
                    resolve_slot(cue.get("jianying_audio"), "draft_path")
            resolve_slot(beat)
            resolve_slot(beat.get("voice"))
            resolve_slot(beat.get("caption"), "transcript_srt_path")
            layout = beat.get("layout")
            resolve_slot(layout, "background_image")
            secondary = layout.get("with") if isinstance(layout, dict) else None
            if isinstance(secondary, dict):
                resolve_slot(secondary.get("media"))
    return spec


@dataclass(frozen=True)
class Beat:
    kind: str
    frames: int
    seconds: float
    shot: dict[str, Any]
    label: str
    recipe: str | None = None
    at: float = 0.0
    layout: dict[str, Any] = field(default_factory=dict)
    point_rects: list[list[float]] = field(default_factory=list)
    point_design: dict[str, Any] = field(default_factory=dict)


def _number(value: Any, label: str, *, minimum: float = 0, maximum: float = 3600) -> float:
    if type(value) not in (int, float) or not minimum <= value <= maximum:
        raise ProductionError(f"{label} 需为 {minimum}–{maximum} 之间的数字")
    return float(value)


_CAPTION_SEPARATORS = re.compile(r"[\s，。！？、!?;；:：\"'“”‘’（）()《》—…]+|(?<!\d)[.,]|[.,](?!\d)")


def _normalise(text: str) -> str:
    return _CAPTION_SEPARATORS.sub("", unicodedata.normalize("NFKC", text).casefold())


def _similarity(left: str, right: str) -> float:
    return SequenceMatcher(None, _normalise(left), _normalise(right)).ratio()


def transcript_pool(settings: Settings, batch_id: str | None = None, *, asr_context: str = "") -> list[dict[str, Any]]:
    """Every cached source with its timed transcript, ready for take selection."""
    root = settings.work_root / "video_analyses"
    if batch_id is None:
        reports = sorted(root.glob("*/analysis.json"))
    else:
        reports = [Path(row["analysis_report_path"]) for row in load_batch_catalog(settings, batch_id)["sources"]
                   if row.get("analysis_report_path")]
    best: dict[str, dict[str, Any]] = {}
    ranks = {}
    asr_context = clean_asr_context(asr_context)
    active_model = configured_model()
    for path in reports:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        source = data.get("local_video_path") or data.get("source") or data.get("media_path")
        cues = data.get("transcript") or []
        if not source or not cues:
            continue
        key = str(source)
        if identity := data.get("source_identity"):
            try:
                if identity != _file_identity(Path(key)):
                    continue
            except OSError:
                continue
        duration = (data.get("metadata") or {}).get("duration_ms") or data.get("duration_ms", 0)
        span = data.get("range") or {}
        complete = not span or (span.get("start_ms") == 0 and span.get("end_ms", 0) >= duration - 1)
        evidence = data.get("audio_evidence") or {}
        origin = data.get("transcript_source") or ""
        supplied_subtitles = 2 if origin == "sidecar" else int(origin.startswith("embedded:"))
        context = evidence.get("asr_context") or ""
        rank = (complete, supplied_subtitles, bool(asr_context and context == asr_context),
                bool(active_model and evidence.get("model") == active_model), bool(evidence.get("model")), bool(context),
                span.get("end_ms", duration) - span.get("start_ms", 0),
                any(cue.get("words") for cue in cues), path.stat().st_mtime_ns)
        if key not in ranks or rank > ranks[key]:
            ranks[key] = rank
            best[key] = {"source": key, "cues": cues, "duration_ms": duration}
    return sorted(best.values(), key=lambda item: item["source"])


def select_take(
    settings: Settings,
    line: str,
    *,
    pool: list[dict[str, Any]] | None = None,
    batch_id: str | None = None,
    avoid: set[str] | None = None,
    min_score: float = 0.62,
    padding: float = 0.06,
) -> dict[str, Any]:
    """Find the source segment that says ``line`` most cleanly."""
    if not isinstance(line, str) or not line.strip():
        raise ProductionError("line 不能为空")
    candidates = transcript_pool(settings, batch_id) if pool is None else pool
    if not candidates:
        raise ProductionError("没有可用的转写缓存，请先运行 analyze_media_batch")
    avoid = avoid or set()
    ranked = []
    for item in candidates:
        source = item["source"]
        penalty = 0.08 if source in avoid else 0.0
        for cue in item["cues"]:
            score = _similarity(line, cue.get("text", "")) - penalty
            if score >= min_score:
                end = cue["end_ms"] / 1000 + padding
                if item.get("duration_ms"):
                    end = min(end, item["duration_ms"] / 1000)
                ranked.append({
                    "source": source,
                    "start": max(0.0, cue["start_ms"] / 1000 - padding),
                    "end": end,
                    "text": cue.get("text", ""),
                    "score": round(score, 3),
                })
    if not ranked:
        raise ProductionError(f"没有找到与「{line[:24]}」匹配的口播（阈值 {min_score}）")
    ranked.sort(key=lambda item: (-item["score"], item["end"] - item["start"], item["source"], item["start"]))
    return ranked[0]


def caption_transcripts(settings: Settings, asr_context: str = "") -> dict[str, list[dict[str, Any]]]:
    """Index source-time dialogue once per plan or compilation."""
    if not settings.use_transcript_pool:
        return {}
    return {str(Path(item["source"]).resolve()): item["cues"] for item in transcript_pool(settings, asr_context=asr_context)}


def _line_onsets(text, tokens):
    """Map reviewed line starts to actual word/cue starts; never interpolate time."""
    lines = [_normalise(line) for line in text.splitlines()]
    if len(lines) < 2 or not all(lines) or not tokens:
        return []
    offsets, heard = {}, ""
    for token in tokens:
        word = _normalise(token["text"])
        if word:
            offsets[len(heard)] = token["start_ms"]
            heard += word
    written = "".join(lines)
    matches = SequenceMatcher(None, written, heard, autojunk=False).get_matching_blocks()
    result, boundary = [], 0
    for left in lines[:-1]:
        boundary += len(left)
        # After a copy edit require local context across the boundary and an unambiguous match.
        for a, b, length in matches:
            if not a <= boundary < a + length:
                continue
            if written != heard:
                anchor = written[max(0, boundary-2):min(len(written), boundary+2)]
                if (a > boundary-2 or a+length < min(len(written), boundary+2)
                        or heard.count(anchor) != 1):
                    continue
            if (clock := offsets.get(b + boundary-a)) is not None:
                result.append(clock)
                break
        else:
            return []
    return result


def source_caption_cues(cache: dict, source: str, subtitle_path: str | None = None) -> list[dict[str, Any]]:
    path = Path(source).expanduser().resolve()
    if subtitle_path is not None:
        subtitle = _find_subtitle(path, subtitle_path)
        key = ("subtitle", str(subtitle), str(path))
        if key not in cache:
            if subtitle.suffix.casefold() not in (".srt", ".vtt") or not (
                rows := parse_subtitle_file(subtitle, preserve_line_breaks=True)
            ):
                raise ProductionError("caption.transcript_srt_path 需为包含原片绝对时码的 SRT 或 VTT")
            evidence = subtitle.with_suffix(".srt.json")
            if subtitle.suffix.lower() == ".srt" and evidence.is_file() and subtitle.parent.joinpath("batch.json").is_file():
                batch = json.loads(evidence.read_text(encoding="utf-8"))
                if Path(batch["source"]).resolve() != path:
                    raise ProductionError("批次 SRT 与本镜原片不符，请按 source_subtitles 中的 source 配对。")
                by_span = {(c["start_ms"], c["end_ms"], c["text"]): c for c in batch["cues"]}
                rows = [{**by_span.get((r["start_ms"], r["end_ms"], r["text"]), {}), **r,
                         "_batch_verbatim": (r["start_ms"], r["end_ms"], r["text"]) in by_span} for r in rows]
            elif source_rows := cache.get(str(path)):
                # A reviewed SRT can supply punctuation while the matching local
                # transcript supplies the second line's actual speech onset.
                clocks = {(c["start_ms"], c["end_ms"], _normalise(c["text"])): c["words"]
                          for c in source_rows if c.get("words")}
                for row in rows:
                    words = clocks.get((row["start_ms"], row["end_ms"], _normalise(row["text"])))
                    if words:
                        row["words"] = words
            reference = cache.get(str(path)) or []
            tokens = sorted((w for cue in reference for w in (cue.get("words") or [cue])),
                            key=lambda w: w["start_ms"])
            starts = [w["start_ms"] for w in tokens]
            for row in rows:
                if row.get("words"):
                    continue
                a, b = bisect_left(starts, row["start_ms"]), bisect_left(starts, row["end_ms"])
                row["_source_tokens"] = [w for w in tokens[a:b] if w["end_ms"] <= row["end_ms"]]
            cache[key] = rows
        return cache[key]
    key = str(path)
    if key not in cache:
        subtitle = _find_subtitle(path, None) if path.is_file() else None
        cache[key] = parse_subtitle_file(subtitle, preserve_line_breaks=True) if subtitle else []
    return cache[key]


def _review_dialogue_joins(beats, boundaries, fps):
    """Estimate the space between retained utterances, including both sides of a picture cut."""
    joins = []
    frame_ms = 1000 / fps
    for left, right in zip(boundaries, boundaries[1:]):
        number = right["scene"]
        if left["scene"] + 1 != number or not left["last_cue"] or not right["first_cue"]:
            continue
        after = beats[number - 1]
        hold = left.get("hold_after_voice_ms", 0)
        tail = max(0, left["source_end_ms"] - left["last_spoken_ms"]) + hold
        lead = max(0, right["first_spoken_ms"] - right["source_start_ms"])
        if left.get("playback_rate"):
            tail = round(tail / left["playback_rate"])
        if right.get("playback_rate"):
            lead = round(lead / right["playback_rate"])
        same_take = Path(left["source"]).resolve() == Path(right["source"]).resolve()
        continuous = (same_take and hold < frame_ms / 2
                      and abs(left["source_end_ms"] - right["source_start_ms"]) <= frame_ms / 2)
        first = right["first_cue"]["text"].strip()
        last = left["last_cue"]["text"].strip()
        pivot = (bool(after.get("chapter") and after["chapter"] != left["chapter"])
                 or bool(re.match(r"第[一二三四五六七八九十\d]+(?:点|步)?[，、,：:\s]|但(?!凡)|不过|接下来|换个话题", first))
                 or first.endswith(("？", "?")) or last.endswith(("？", "?")))
        sentence = pivot or last.endswith(("。", "！", "!", "."))
        minimum, target = (320, 480) if pivot else (220, 350) if sentence else (0, 0)
        original_gap = right["first_spoken_ms"] - left["last_spoken_ms"]
        if (same_take and right["source_start_ms"] > left["source_end_ms"]
                and left["next_cue_start_ms"] == right["first_cue"]["start_ms"]
                and 200 <= original_gap <= 800):
            # Only a breath was trimmed between two consecutive cues of the same take.
            minimum, target = min(240, original_gap), original_gap
        gap = tail + lead
        tight = not continuous and round(gap / frame_ms) < round(minimum / frame_ms)
        join = {"previous_scene": left["scene"], "scene": number, "ending": last, "opening": first,
                "tail_ms": tail, "lead_ms": lead, "gap_ms": gap, "target_ms": target,
                "status": ("continuous_source" if continuous else "needs_pause" if tight else
                           "review" if not sentence and not same_take and gap < 220 else "ok")}
        if tight:
            # These are audition windows. The caller must check actual source duration and sound.
            wanted = target - tail - lead
            tail_room = left["next_cue_start_ms"]
            head_room = max(0, right["source_start_ms"] - right["previous_cue_end_ms"])
            tail_room = wanted if tail_room is None else max(0, tail_room - left["source_end_ms"])
            if same_take and right["source_start_ms"] >= left["source_end_ms"]:
                wanted = min(wanted, right["source_start_ms"] - left["source_end_ms"])
            extra_tail = min(tail_room, wanted, max(round(wanted * .65), wanted - head_room))
            extra_head = min(head_room, wanted - extra_tail)
            join.update(check_previous_until_ms=left["source_end_ms"] + extra_tail,
                        check_next_from_ms=right["source_start_ms"] - extra_head)
        if sentence and not continuous and tail < 2 * frame_ms:
            join["picture_note"] = "画面切点贴近句尾。复看尾音和人物表情，原片有余量时把切点留在收尾之后。"
        joins.append(join)
    return joins


def _speech_spans(cue):
    words = cue.get("words") or cue.get("_source_tokens") or []
    if words and _normalise("".join(w["text"] for w in words)) == _normalise(cue["text"]):
        return words
    return [cue]


def _speech_edge(cue, key):
    return _speech_spans(cue)[0 if key == "start_ms" else -1][key]


def _cleanup_candidates(cues, start, end, repeat_reason):
    """Source-time audition ranges. Subtitle gaps and filler words can be intentional."""
    if not cues:
        return
    cursor = start
    for index, cue in enumerate(cues):
        spans = _speech_spans(cue)
        first = max(start, spans[0]["start_ms"])
        last = min(end, spans[-1]["end_ms"])
        if last <= first:
            continue
        for span in spans:
            a, b = max(start, span["start_ms"]), min(end, span["end_ms"])
            if b <= a:
                continue
            if a - cursor >= 1500:
                yield {"kind": "pause", "start_ms": cursor, "end_ms": a}
            cursor = max(cursor, b)
        text = cue["text"].strip()
        if is_retake_marker(text):
            marker = {"kind": "retake_marker", "start_ms": first, "end_ms": last, "text": text}
            if not repeat_reason and 0 < index < len(cues) - 1:
                before, after = cues[index - 1], cues[index + 1]
                if (len(_normalise(before["text"])) >= 4 and _similarity(before["text"], after["text"]) >= .85):
                    marker["repeated_line"] = before["text"]
            yield marker
        elif re.fullmatch(r"[嗯呃额]+", _normalise(text)):
            yield {"kind": "filler", "start_ms": first, "end_ms": last, "text": text}
    if cursor > start and end - cursor >= 1500:
        yield {"kind": "pause", "start_ms": cursor, "end_ms": end}


def review_dialogue_cuts(beats, transcripts, fps, spec=None, *, include_source_cues=False):
    """Compare each audible edge with the source cues on both sides of the cut."""
    cuts, take_changes, boundaries, cleanup = [], [], [], []
    voices = []
    for beat in beats:
        voice = beat.get("voice") or (beat if beat.get("kind", "talk") == "talk" else {})
        if voice.get("end") is None and voice.get("seconds") is not None:
            voice = {**voice, "end": voice.get("start", 0) + voice["seconds"]}
        voices.append(voice)
    tolerance = 1000 / fps
    previous_cues = []
    chapter = None
    for i, (beat, voice) in enumerate(zip(beats, voices)):
        previous_chapter, chapter = chapter, beat.get("chapter") or chapter
        source = voice.get("source")
        if not source or voice.get("end") is None or voice.get("volume", 1) == 0:
            previous_cues = []
            continue
        subtitle = (beat.get("caption") or {}).get("transcript_srt_path")
        cues = source_caption_cues(transcripts, source, subtitle)
        if subtitle and cues:
            # An excerpt SRT often ends at the editor's cut. The original recording
            # still contains evidence before the first and after the last reviewed cue.
            full = transcripts.get(str(Path(source).resolve())) or []
            cues = [*(c for c in full if c["end_ms"] <= cues[0]["start_ms"]), *cues,
                    *(c for c in full if c["start_ms"] >= cues[-1]["end_ms"])]
        start, end = round(1000 * voice.get("start", 0)), round(1000 * voice["end"])
        inside = [c for c in cues if c["start_ms"] < end - tolerance and c["end_ms"] > start + tolerance]
        cleanup.extend({"scene": i + 1, "source": source, **item}
                       for item in _cleanup_candidates(inside, start, end, beat.get("repeat_reason")))
        script = _normalise(str(voice.get("text") or ""))
        kept = _normalise("".join(c["text"] for c in inside))
        boundaries.append({"scene": i + 1, "source": source, "source_start_ms": start, "source_end_ms": end,
                           "chapter": chapter,
                           "previous_cue_end_ms": max((c["end_ms"] for c in cues if c["start_ms"] < start), default=0),
                           "next_cue_start_ms": min((c["start_ms"] for c in cues if c["end_ms"] > end), default=None),
                           "first_spoken_ms": _speech_edge(inside[0], "start_ms") if inside else None,
                           "last_spoken_ms": _speech_edge(inside[-1], "end_ms") if inside else None,
                           "first_cue": {k: inside[0][k] for k in ("text", "start_ms", "end_ms")} if inside else None,
                           "last_cue": {k: inside[-1][k] for k in ("text", "start_ms", "end_ms")} if inside else None})
        if include_source_cues:
            boundaries[-1]["source_cues"] = [{k: cue[k] for k in ("start_ms", "end_ms", "text")} for cue in inside]
        if "speaker_frames" in beat:
            original = round((voice["end"] - voice.get("start", 0)) * fps)
            boundaries[-1]["playback_rate"] = original / speaker_frames(beat, original)
        if beat.get("kind") == "graphic" and beat.get("voice"):
            frames, _ = graphic_timing(beat, i, spec or {}, fps)
            boundaries[-1]["hold_after_voice_ms"] = max(0, round(frames * 1000 / fps) - (end - start))
        for edge, at, neighbor in (("start", start, i-1), ("end", end, i+1)):
            head = edge == "start"
            other = voices[neighbor] if 0 <= neighbor < len(voices) else {}
            other_edge = other.get("end") if head else other.get("start", 0)
            if (other.get("source") and other.get("volume", 1) != 0 and Path(other["source"]).resolve() == Path(source).resolve()
                    and other_edge is not None and abs(other_edge * 1000 - at) <= tolerance):
                continue  # A picture change within continuous source audio.
            crossing = next((c for c in inside if c["start_ms"] + tolerance < at < c["end_ms"] - tolerance), None)
            outside = ([c for c in cues if 0 <= at - c["end_ms"] <= 2500] if head else
                       [c for c in cues if 0 <= c["start_ms"] - at <= 2500])
            adjacent = (outside[-1] if head else outside[0]) if outside else None
            reason = None
            if crossing:
                cue = crossing
                words = crossing.get("words") or crossing.get("_source_tokens") or []
                if not words:
                    reason = "cut_inside_cue"
                elif any(w["start_ms"] + tolerance < at < w["end_ms"] - tolerance for w in words):
                    reason = "cut_inside_word" if crossing.get("words") else "cut_inside_cue"
                else:
                    omitted = _normalise("".join(w["text"] for w in words if
                                         (w["end_ms"] <= at + tolerance if head else w["start_ms"] >= at - tolerance)))
                    if len(omitted) >= 2 and (script.startswith(omitted) if head else script.endswith(omitted)):
                        reason = "scripted_words_outside"
            if adjacent and not reason:
                cue = adjacent
                phrase = _normalise(cue["text"])
                if len(phrase) >= 3 and ((head and script.startswith(phrase) and not kept.startswith(phrase))
                                         or (not head and script.endswith(phrase) and not kept.endswith(phrase))):
                    reason = "scripted_cue_outside"
                elif (not head and inside and
                      re.search(r"(?:来说|而言|的时候|的原因是|取决于)[，,：:\s]*$", inside[-1]["text"])):
                    reason = "unfinished_clause"
            if reason:
                cuts.append({"scene": i+1, "source": source, "edge": edge, "cut_ms": at, "reason": reason,
                             "cue_text": cue["text"], "cue_start_ms": cue["start_ms"], "cue_end_ms": cue["end_ms"],
                             "suggested_cut_ms": cue["start_ms" if head else "end_ms"]})
        if (i and previous_cues and chapter and chapter == previous_chapter
                and Path(source).resolve() != Path(voices[i-1]["source"]).resolve()):
            prior_end = round(voices[i-1]["end"] * 1000)
            following = [c for c in previous_cues if prior_end - tolerance <= c["start_ms"] <= prior_end + 4000]
            change = {"scene": i+1, "previous_scene": i, "chapter": chapter, "source": source,
                      "previous_source": voices[i-1]["source"]}
            if following:
                change["previous_take_continuation"] = [{k: c[k] for k in ("start_ms", "end_ms", "text")}
                                                        for c in following[:3]]
            take_changes.append(change)
        previous_cues = cues
    joins = _review_dialogue_joins(beats, boundaries, fps)
    return {"cuts": cuts, "take_changes": take_changes, "boundaries": boundaries, "joins": joins,
            "cleanup_candidates": cleanup,
            "needs_pause": any(j["status"] == "needs_pause" for j in joins),
            "needs_recut": bool(cuts)}


def dialogue_preflight(dialogue, sync_rows, untimed_lines, *, final, check_joins=False):
    """Return the same actionable review from a planned script or its fitted timeline."""
    differences, missing = [], []
    for row in sync_rows:
        location = {"scene": row.get("scene", row.get("beat")), "source": row["source"],
                    "source_start": row["source_start"], "source_end": row["source_end"]}
        if difference := row.get("script_difference"):
            differences.append({**location, **difference})
        if "missing_source_transcript" in row["issues"]:
            missing.append(location)
    if dialogue.get("needs_recut"):
        status, action = "dialogue_cut_required", "按相邻的源字幕补齐问句和结论，核对同一观点的录次后重新规划。"
    elif any(c.get("repeated_line") for c in dialogue.get("cleanup_candidates", [])):
        status, action = "dialogue_cleanup_required", "复听 cleanup_candidates 中重录口令前后的两次试说，保留完整录次，更新原片区间再规划。"
    elif final and missing:
        status, action = "caption_source_timing_required", "补这些原片的本地转写，或绑定带源时码的 SRT 后重新规划。"
    elif final and differences:
        status, action = "dialogue_text_review_required", "对照原片与逐字稿，先恢复漏掉的原声，再校对字幕。镜头概述写在 intent。"
    elif (final or check_joins) and dialogue.get("needs_pause"):
        status, action = "dialogue_pause_required", "复听 joins 标出的两句，优先留原片句尾，再保留下句开口前的呼吸。按新源时码移动配画和音效，再重新规划。"
    elif untimed_lines:
        status, action = "caption_line_timing_required", "按原声为每行补独立入点，再核对实际构图下的字幕。"
    else:
        return None
    return {"success": False, "status": status, "draft_path": None, "next_tool": "plan_video_script", "next_action": action,
            "dialogue_cut_review": dialogue, "script_differences": differences, "missing_source_timing": missing,
            "untimed_lines": untimed_lines}


def repeated_take_issue(repeats):
    return {"success": False, "status": "repeated_take_review_required", "draft_path": None,
            "repeated_take_review": repeats, "next_tool": "plan_video_script",
            "next_action": "重选重复镜头的原片区间，复听完整原话。有意重放时在该镜填写 repeat_reason。"}


def _frame_cues(
    pieces: list[tuple[float, float, str]], *, fps: int, highlights: list[str] | None, duck: bool,
) -> list[dict[str, Any]]:
    cues = []
    for start, end, text in pieces:
        first = round(start * fps)
        cue: dict[str, Any] = {"start_frame": first, "end_frame": max(first + 1, round(end * fps)), "text": text}
        terms = [term for term in highlights or [] if term in text]
        if terms:
            cue["highlights"] = terms
        if duck:
            cue["duck_bgm"] = True
        cues.append(cue)
    return cues


def text_cues(
    text: str, *, offset: float, seconds: float, fps: int, max_chars: int = 14,
    punctuation: CaptionPunctuation = "spaced", highlights: list[str] | None = None, duck: bool = False,
    mode: str = "single",
) -> list[dict[str, Any]]:
    if mode not in ("stack", "blocks"):
        pieces = caption_cues(text, offset, offset + seconds, max_chars=max_chars, punctuation=punctuation)
        return _frame_cues(pieces, fps=fps, highlights=highlights, duck=duck)
    runs = [list(two_caption_lines(run[0], max_chars) or run) if len(run) == 1 else run
            for run in semantic_caption_runs(text, max_chars)]
    total = sum(max(1, visible_length(p)) for run in runs for p in run)
    consumed, rows = 0, []
    for run in runs:
        group = round((offset + seconds * consumed / total) * fps)
        for part in run:
            start = offset + seconds * consumed / total
            consumed += max(1, visible_length(part))
            end = offset + seconds * consumed / total
            if len(run) == 1 or visible_length(part) > max_chars:
                pieces = caption_cues(part, start, end, max_chars=max_chars, punctuation=punctuation)
                rows.extend(_frame_cues(pieces, fps=fps, highlights=highlights, duck=duck))
                continue
            shown = tidy_caption(part, punctuation)
            if shown and round(end * fps) > round(start * fps):
                cue = _frame_cues([(start, end, shown)], fps=fps, highlights=highlights, duck=duck)[0]
                if len(run) > 1:
                    cue["caption_group"] = group
                rows.append(cue)
    return limit_caption_groups(rows, max_chars)


def timed_caption_cues(
    entries: Any, first: int, frames: int, fps: int, mode: str, punctuation: CaptionPunctuation,
    highlights: list[str] | None, duck: bool, *, semantic: bool, max_chars: int,
) -> list[dict[str, Any]]:
    """Map manually marked phrase entrances to frames without re-estimating speech from character counts."""
    if not isinstance(entries, list) or not entries:
        raise ProductionError("caption.cues 需要非空数组，每项提供 at 和 text")
    rows = []
    count = 0
    previous_text = ""
    for entry in entries:
        if not isinstance(entry, dict) or entry.keys() != {"at", "text"} or not isinstance(entry["text"], str):
            raise ProductionError("caption.cues 每项需要 at 秒数和 text 字符串")
        local = round(_number(entry["at"], "caption.cues[].at", maximum=frames / fps) * fps)
        start = first + local
        text = wrap_timed_caption(entry["text"], max_chars, punctuation)
        if not text or local >= frames or (rows and rows[-1]["start_frame"] >= start):
            raise ProductionError("caption.cues 需在拍内按不同帧依次进入，并提供可显示的文字")
        if rows:
            rows[-1]["end_frame"] = start
        row = {"start_frame": start, "end_frame": first + frames, "text": text}
        if duck:
            row["duck_bgm"] = True
        if terms := [term for term in highlights or [] if term in text]:
            row["highlights"] = terms
        if mode in ("stack", "blocks"):
            current = entry["text"].strip()
            related = (follows_caption_step(previous_text, current) or
                       (not semantic and not ends_caption_sentence(previous_text)) or
                       (previous_text.endswith(("，", "、", ",")) and
                        any(len(g) > 1 for g in semantic_caption_runs(previous_text + current, max_chars))))
            if rows and related and count < 3 and "\n" not in text and "\n" not in rows[-1]["text"]:
                row["caption_group"] = rows[-1].setdefault("caption_group", rows[-1]["start_frame"])
                count += 1
            else:
                count = 1
            previous_text = current
        rows.append(row)
    return limit_caption_groups(rows, max_chars)


def _editorial_phrasing(windows, script):
    """Apply a verbatim script's pauses while retaining the source clocks."""
    if not script or _normalise(script) != _normalise("".join(w[0] for w in windows)):
        return windows
    pauses = {len(_normalise(script[:m.start()])): m[0].replace("\n", "，")
              for m in re.finditer(r"[，、；：。！？\n]+|(?<!\d)[,.;:!?]|[,.;:!?](?!\d)", script)}
    length = len(_normalise(script))
    if not any(0 < boundary < length for boundary in pauses):
        return windows
    offset, result = 0, []
    for part, words, start, end in windows:
        join = (result and "\n" not in part and "\n" not in result[-1][0] and offset not in pauses and 0 <= start - result[-1][3] <= .45 and
                not result[-1][0].endswith(tuple("，、；：。！？,.;:!?\n")) and bool(result[-1][1]) == bool(words))
        additions = []
        for index in range(1, len(part)):
            # Existing punctuation belongs to the recording or reviewed transcript.
            if part[index-1].isalnum() and part[index].isalnum():
                boundary = offset + len(_normalise(part[:index]))
                if mark := pauses.get(boundary):
                    additions.append((index, mark))
        offset += len(_normalise(part))
        if offset < length and offset in pauses and part[-1].isalnum():
            additions.append((len(part), pauses[offset]))
        for index, mark in reversed(additions):
            part = part[:index] + mark + part[index:]
        if join:
            previous, previous_words, first, _ = result.pop()
            result.append((previous + part, previous_words + words, first, end))
        else:
            result.append((part, words, start, end))
    return result


def transcript_cues(
    cues: list[dict[str, Any]], *, source_start: float, source_end: float, offset: float, fps: int,
    max_chars: int = 14, punctuation: CaptionPunctuation = "spaced",
    highlights: list[str] | None = None, duck: bool = False, mode: str = "single",
    review: set[str] | None = None, group_source_cues: bool = False, script_phrasing: str = "",
) -> list[dict[str, Any]]:
    """Map retained speech to frames without assigning removed words to a surviving fragment."""
    rows = []
    previous_text, previous_group = "", []
    windows = []
    line_times = {}
    for cue in cues:
        start = max(source_start, cue["start_ms"] / 1000)
        end = min(source_end, cue["end_ms"] / 1000)
        if end <= start:
            continue
        raw = str(cue.get("text", "")).strip()
        if not raw:
            continue
        if review is not None and cue.get("quality") == "review":
            review.add("low_confidence")
        words = cue.get("words") or []
        full = (start - cue["start_ms"] / 1000 <= .5 / fps and cue["end_ms"] / 1000 - end <= .5 / fps)
        inside = []
        if words and _normalise("".join(word["text"] for word in words)) == _normalise(raw):
            inside = [word for word in words if word["start_ms"] / 1000 >= start - .5 / fps
                      and word["end_ms"] / 1000 <= end + .5 / fps]
            if review is not None and len(inside) != len(words):
                review.add("cut_crosses_cue")
            if not inside:
                continue
            raw = raw if len(inside) == len(words) else "".join(word["text"] for word in inside).strip()
            start, end = max(start, inside[0]["start_ms"] / 1000), min(end, inside[-1]["end_ms"] / 1000)
        elif not full:
            if review is not None:
                review.add("cut_crosses_cue")
            continue
        if full and mode in ("stack", "blocks"):
            proposed = raw if "\n" in raw or inside else wrap_timed_caption(raw, max_chars, punctuation)
            if "\n" in proposed:
                times = _line_onsets(proposed, inside or cue.get("_source_tokens", []))
                if times or "\n" in raw:
                    raw = proposed
                    line_times[start] = times
        windows.append((raw, inside, start, end))
    windows = _editorial_phrasing(windows, script_phrasing)
    parallel_slots = {}
    if mode in ("stack", "blocks"):
        for i in range(len(windows) - 2):
            triple = windows[i:i + 3]
            parts = tuple(w[0] for w in triple)
            # Different subjects can share a predicate ("主图要…，副图要…，A+要…").
            # Keep longer items in readable pairs via limit_caption_groups.
            predicates = [re.fullmatch(r"[^，。！？,!?]{1,8}?(需要|必须|应该|要)[^，。！？,!?]{2,8}[，。]?", part.strip())
                          for part in parts]
            same_predicate = all(predicates) and len({m[1] for m in predicates}) == 1
            if (i not in parallel_slots and (compact_caption_points(parts) and parallel_clauses(parts)
                    or same_predicate and all(visible_length(p) <= max_chars for p in parts))
                    and all(0 <= b[2] - a[3] <= .45 for a, b in zip(triple, triple[1:]))):
                parallel_slots.update({i: 0, i + 1: 1, i + 2: 2})
    for i, (raw, inside, start, end) in enumerate(windows):
        if start in line_times and "\n" in raw:
            lines = [tidy_caption(line, punctuation) for line in raw.splitlines()]
            times = [start, *(ms / 1000 for ms in line_times[start]), end]
            frames = [round((offset + t - source_start) * fps) for t in times]
            if len(times) == len(lines) + 1 and all(lines) and all(a < b for a, b in zip(frames, frames[1:])):
                for n, line in enumerate(lines):
                    row, = _frame_cues([(offset + times[n] - source_start, offset + times[n+1] - source_start, line)],
                                       fps=fps, highlights=highlights, duck=duck)
                    row["caption_group"] = frames[0]
                    rows.append(row)
            else:
                if review is not None:
                    review.add("line_timing_needed")
                rows.extend(_frame_cues([(offset + start-source_start, offset + end-source_start, tidy_caption(raw, punctuation))],
                                        fps=fps, highlights=highlights, duck=duck))
            previous_text, previous_group = "", []
            continue
        new = (_word_timed_rows(raw, inside, start, end, source_start, offset, fps=fps, max_chars=max_chars,
                                punctuation=punctuation, highlights=highlights, duck=duck, mode=mode) if inside else [])
        if not new and end > start and (shown := wrap_timed_caption(raw, max_chars, punctuation)):
            if (review is not None and mode in ("stack", "blocks")
                    and any(len(run) >= 3 and compact_caption_points(run) for run in semantic_caption_runs(raw, max_chars))):
                review.add("point_timing_needed")
            new = _frame_cues([(offset + start - source_start, offset + end - source_start, shown)],
                              fps=fps, highlights=highlights, duck=duck)
        if mode == "words":
            for row in new:
                row.setdefault("word_reveals", [])
            if new and review is not None and not any(row["word_reveals"] for row in new):
                review.add("missing_word_timing")
        if mode in ("stack", "blocks") and len(new) == 1 and "\n" not in new[0]["text"] and visible_length(raw) <= max_chars:
            row = new[0]
            if (previous_group and len(previous_group) < 3 and parallel_slots.get(i) != 0
                    and 0 <= row["start_frame"] - previous_group[-1]["end_frame"] <= round(0.45 * fps)
                    and (i in parallel_slots or (group_source_cues and not ends_caption_sentence(previous_text)) or follows_caption_step(previous_text, raw)
                         or (previous_text.endswith(("，", "、", "；", "：", ",", ";", ":"))
                             and any(len(run) > 1 for run in semantic_caption_runs(previous_text + raw, max_chars))))):
                previous_group.append(row)
                for member in previous_group:
                    member["caption_group"] = previous_group[0]["start_frame"]
            else:
                previous_group = [row]
            previous_text = raw
        else:
            previous_text, previous_group = "", []
        rows.extend(new)
    return limit_caption_groups(rows, max_chars)


def _word_timed_rows(text, words, start, end, source_start, offset, *, fps, max_chars, punctuation, highlights, duck, mode):
    # Use the existing language-aware line breaks. The word times, rather than
    # the tentative lengths from text_cues, determine every rendered boundary.
    starts, ends, cursor = {}, {}, 0
    lexical = set()
    for word in words:
        if normalized := _normalise(word["text"]):
            starts[cursor] = word["start_ms"] / 1000
            cursor += len(normalized)
            ends[cursor] = word["end_ms"] / 1000
            if len(normalized) > 1:
                lexical.add(cursor)
    layout = text_cues(text, offset=0, seconds=end - start, fps=fps, max_chars=max_chars,
                       punctuation=punctuation, mode=mode)
    if visible_length(text) > max_chars and "\n" not in text:
        # A clause or phrase break only gets its own reveal if the source has a
        # matching word boundary. Do not carry over the character-count estimate.
        aligned = starts.keys() & ends.keys()
        prefix_positions = {i: len(_normalise(text[:i])) for i in range(1, len(text))}
        aligned_positions = {i for i, length in prefix_positions.items() if length in aligned}
        pauses = {i for i in aligned_positions if starts[prefix_positions[i]] - ends[prefix_positions[i]] >= .20}
        # Chinese ASR often times one Han character at a time. That establishes
        # a clock, but does not establish a lexical or editorial boundary.
        positions = pauses | {i for i in aligned_positions
                              if prefix_positions[i] in lexical or text[i-1] in "，。、；：！？,.;:!? \n"}
        safe_offsets = {prefix_positions[i] for i in positions}
        valid_layout = (all(visible_length(row["text"]) <= max_chars for row in layout)
                        and all(len(_normalise("".join(row["text"] for row in layout[:i]))) in safe_offsets
                                for i in range(1, len(layout))))
        grouped = valid_layout and any(row.get("caption_group") is not None for row in layout)
        lines = (two_caption_lines(text, max_chars, word_boundaries=positions, spoken_pauses=pauses)
                 if mode in ("stack", "blocks") and not grouped else None)
        if lines:
            layout = [{"text": tidy_caption(line, punctuation), "caption_group": 0} for line in lines]
        elif not valid_layout:
            layout = [{"text": tidy_caption(line, punctuation)} for line in
                      aligned_caption_lines(text, max_chars, word_boundaries=positions, spoken_pauses=pauses)]
    if "".join(_normalise(row["text"]) for row in layout) != _normalise(text):
        return []
    cursor, rows, groups = 0, [], {}
    for part in layout:
        stop = cursor + len(_normalise(part["text"]))
        if cursor not in starts or stop not in ends:
            return []  # The proposed line break falls inside a spoken word.
        first, last = offset + max(start, starts[cursor]) - source_start, offset + min(end, ends[stop]) - source_start
        if round(last * fps) <= round(first * fps):
            return []
        row, = _frame_cues([(first, last, part["text"])], fps=fps, highlights=highlights, duck=duck)
        # Source-word clocks survive until the final panel width is known.
        line = part["text"]
        onsets = {}
        for i in range(1, len(line)):
            index = cursor + len(_normalise(line[:i]))
            if index not in starts or index not in ends or not line[i].isalnum():
                continue
            if index not in lexical and not line[i-1].isspace() and line[i-1] not in "，。、；：,;!?。！？":
                continue
            frame = round((offset + starts[index] - source_start) * fps)
            if row["start_frame"] < frame < row["end_frame"]:
                onsets[i] = frame
        if onsets:
            row["_wrap_onsets"] = onsets
        if "caption_group" in part:
            row["caption_group"] = groups.setdefault(part["caption_group"], row["start_frame"])
        if mode == "words":
            # Keep the displayed copy intact for SRT and typo correction. Record only
            # the source-clock change points and how much of the line each reveals.
            line = part["text"]
            prefixes = {len(_normalise(line[:length])): length for length in range(1, len(line) + 1)
                        if not line[length - 1].isspace()}
            offsets = [index for index in starts if cursor <= index < stop]
            reveals = {}
            for index, boundary in zip(offsets, [*offsets[1:], stop]):
                frame = round((offset + max(start, starts[index]) - source_start) * fps)
                length = prefixes.get(boundary - cursor)
                if length is not None and row["start_frame"] <= frame < row["end_frame"]:
                    reveals[frame] = length
            ordered = sorted(reveals.items())
            if (len(ordered) > 1 and ordered[0][0] == row["start_frame"] and ordered[-1][1] == len(line)
                    and all(a[1] < b[1] for a, b in zip(ordered, ordered[1:]))):
                row["word_reveals"] = ordered
        rows.append(row)
        cursor = stop
    return rows


def _correct_script_typos(rows, text, highlights):
    """Apply local wording corrections while leaving every voice-derived cue boundary intact."""
    positions = []
    for i, row in enumerate(rows):
        original = row["text"]
        normalized = unicodedata.normalize("NFKC", original).casefold()
        if len(normalized) != len(original):
            return []
        separators = {j for m in _CAPTION_SEPARATORS.finditer(normalized) for j in range(m.start(), m.end())}
        positions.extend((char, i, j) for j, char in enumerate(normalized) if j not in separators)
    heard = "".join(char for char, _, _ in positions)
    written = _CAPTION_SEPARATORS.sub("", unicodedata.normalize("NFKC", text))
    if heard == written.casefold() or len(heard) != len(written) or len(heard) < 5:
        return []
    matcher = SequenceMatcher(None, heard, written.casefold(), autojunk=False)
    if matcher.ratio() < .8:
        return []
    # Protect numbers, negation and qualifiers unless a timed, reviewed transcript supplies them.
    protected = set("+-不没无未非莫勿仅只至约超少多更减增")
    changes = []
    corrected = [list(row["text"]) for row in rows]
    for opcode, a, b, c, d in matcher.get_opcodes():
        if opcode == "equal":
            continue
        before, after = heard[a:b], written[c:d]
        if (opcode != "replace" or b - a != d - c or b - a > 3
                or any(char.isdecimal() or char in protected for char in before + after)):
            return []
        for char, (_, i, j) in zip(after, positions[a:b], strict=True):
            corrected[i][j] = char
        changes.append({"from": before, "to": after})
    for row, chars in zip(rows, corrected, strict=True):
        row["text"] = "".join(chars)
        row.pop("highlights", None)
        if terms := [term for term in highlights or [] if term in row["text"]]:
            row["highlights"] = terms
    return changes


def spoken_caption_rows(cues, text, authored, *, source_start, source_end, offset, fps, max_chars, punctuation,
                        highlights, duck, mode, semantic=True, reviewed_transcript=False, group_source_cues=False):
    """Distinguish source-aligned dialogue from an unverified editing note or manual cue."""
    options = dict(fps=fps, max_chars=max_chars, punctuation=punctuation, highlights=highlights, duck=duck, mode=mode)
    text = str(text) if text else ""
    seconds = source_end - source_start
    manual = timed_caption_cues(authored, round(offset * fps), round(seconds * fps), fps, mode, punctuation, highlights,
                                duck, semantic=semantic, max_chars=max_chars) if authored is not None else []
    issues = set()
    if cues:
        rows = transcript_cues(cues, source_start=source_start, source_end=source_end, offset=offset,
                               review=issues, group_source_cues=group_source_cues,
                               script_phrasing=text if not reviewed_transcript or all(c.get("_batch_verbatim") for c in cues) else "",
                               **options)
        corrections = _correct_script_typos(rows, text, highlights) if text and not reviewed_transcript else []
        if any(visible_length(line) > max_chars for row in rows for line in row["text"].splitlines()):
            issues.add("phrasing_review")
        if not rows and not issues:
            issues.add("source_window_without_cues")
        retained = "".join(row["text"] for row in rows)
        if text and _normalise(text) != _normalise(retained):
            issues.add("script_text_differs")
        if manual and [(row["start_frame"], row["end_frame"], _normalise(row["text"])) for row in manual] != [
            (row["start_frame"], row["end_frame"], _normalise(row["text"])) for row in rows
        ]:
            issues.add("manual_cues_differ")
        return rows, {"method": "source_transcript", "issues": sorted(issues),
                      **({"script_difference": {"script": text, "retained": retained}} if "script_text_differs" in issues else {}),
                      **({"script_corrections": corrections} if corrections else {})}
    if manual:
        return manual, {"method": "manual_unverified", "issues": ["missing_source_transcript"]}
    if text:
        return text_cues(text, offset=offset, seconds=seconds, **options), {
            "method": "text_estimate", "issues": ["missing_source_transcript"]}
    return [], {"method": "no_transcript", "issues": ["missing_source_transcript"]}


def graphic_timing(raw: dict[str, Any], index: int, spec: dict[str, Any], fps: int) -> tuple[int, float]:
    recipe = raw.get("recipe")
    if recipe not in RECIPES:
        raise ProductionError(f"beats[{index}] 的 recipe 需为 {', '.join(RECIPES)}")
    data = raw.get("data")
    if not isinstance(data, dict):
        raise ProductionError(f"beats[{index}].data 必须是对象")
    voice = raw.get("voice")
    voice_seconds = 0.
    if voice not in (None, False):
        if not isinstance(voice, dict) or set(voice) - {"source", "start", "end", "text", "volume"} or not voice.get("source"):
            raise ProductionError(f"beats[{index}].voice 需要 source、start、end，可选 text 和 volume")
        start, end = _source_range(voice, f"beats[{index}].voice", image=False)
        voice_seconds = end - start
    authored_seconds = raw.get("seconds")
    seconds = (_number(authored_seconds, f"beats[{index}].seconds", minimum=0.6, maximum=30)
               if authored_seconds is not None else voice_seconds or RECIPES[recipe].default_duration)
    minimum = voice_seconds
    if raw.get("role") == "summary":
        scene_min = spec.get("min_scene_seconds")
        if scene_min is None:
            scene_min = 4. if spec.get("style_preset") == "seller_reference" else 0.
        minimum = max(minimum, _number(scene_min, "min_scene_seconds"), 2.4)
        if recipe in {"list", "steps", "checklist"} and isinstance(data.get("items"), list) and data["items"]:
            minimum = max(minimum, motion_item_starts(recipe, data["items"])[-1] + 1.3)
    seconds = max(seconds, minimum)
    if seconds > 30:
        raise ProductionError(f"beats[{index}] 动效时长最长 30 秒，请拆成多拍")
    frames = max(1, round(seconds * fps), math.ceil(minimum * fps - 1e-8))
    return frames, max(seconds, frames / fps)


def _local_file(value: Any, label: str) -> Path:
    path = Path(str(value or "")).expanduser()
    if not value or not path.is_absolute() or not path.is_file():
        raise ProductionError(f"{label} 需要存在的本地绝对路径")
    return path.resolve()


def _focus(value: Any, label: str) -> list[float]:
    if not isinstance(value, (list, tuple)) or len(value) != 2 or any(
        type(part) not in (int, float) or not 0 <= part <= 1 for part in value
    ):
        raise ProductionError(f"{label} 需为 [x, y]，取值 0–1")
    return [float(value[0]), float(value[1])]


def _source_range(raw: dict[str, Any], label: str, *, image: bool) -> tuple[float, float]:
    """Source window of a beat; images and media beats may give ``seconds`` instead."""
    if image:
        return 0.0, _number(raw.get("seconds"), f"{label}.seconds", minimum=0.3, maximum=120)
    start = _number(raw.get("start", 0), f"{label}.start")
    if raw.get("end") is None and raw.get("seconds") is not None:
        return start, start + _number(raw["seconds"], f"{label}.seconds", minimum=0.3, maximum=600)
    end = _number(raw.get("end", 0), f"{label}.end")
    if end <= start:
        raise ProductionError(f"{label} 的 end 必须大于 start")
    return start, end


def compile_split_layout(
    settings: Settings, raw: Any, label: str, *, seconds: float, frames: int, fps: int, width: int,
    height: int, style_preset: StylePreset | None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Turn an editorial ``layout`` into a timeline split layout with a rendered secondary panel."""
    if not isinstance(raw, dict):
        raise ProductionError(f"{label} 必须是对象")
    extra = set(raw) - {"kind", "main", "split", "with", "background", "background_image", "focus", "feather", "rect"}
    if extra:
        raise ProductionError(f"{label} 不支持 {', '.join(sorted(extra))}")
    kind = raw.get("kind")
    if kind not in SPLIT_LAYOUTS:
        raise ProductionError(f"{label}.kind 需为 full、{'、'.join(SPLIT_LAYOUTS)}")
    timeline: dict[str, Any] = {"kind": kind, "main": raw.get("main", "bottom")}
    if "rect" in raw:
        timeline["rect"] = raw["rect"]
    if raw.get("split") is not None:
        timeline["top_fraction"] = raw["split"]
    if "feather" in raw:
        timeline["feather"] = raw["feather"]
    if raw.get("background") is not None:
        timeline["background"] = raw["background"]
    if "background_image" in raw:
        timeline["background_image"] = str(_local_file(raw["background_image"], f"{label}.background_image"))
    if raw.get("focus") is not None:
        timeline["bottom_focus"] = _focus(raw["focus"], f"{label}.focus")
    # Resolve the panel geometry first so the secondary picture can be made to fit it.
    probe = read_interview_layout({**timeline, "top": {"source": "panel"}}, width, height, label)
    _, _, panel_w, panel_h = probe.secondary_rect

    secondary = raw.get("with")
    if not isinstance(secondary, dict) or len(secondary) != 1 or next(iter(secondary)) not in ("graphic", "media"):
        raise ProductionError(f'{label}.with 需为 {{"graphic": {{recipe, data}}}} 或 {{"media": {{source, start?, focus?, fit?}}}}')
    summary: dict[str, Any] = {"layout": kind, "main": timeline["main"], "panel": [panel_w, panel_h]}
    if kind == ROUNDED_FACE_BOX:
        summary.update(speaker_box=list(probe.bottom),
                       caption_band=[probe.top[3] + probe.feather // 2, probe.bottom[1]])
    if "graphic" in secondary:
        card = secondary["graphic"]
        if not isinstance(card, dict) or card.get("recipe") not in RECIPES or not isinstance(card.get("data"), dict):
            raise ProductionError(f"{label}.with.graphic 需要 recipe（{', '.join(RECIPES)}）和 data")
        if seconds > MAX_PANEL_GRAPHIC_SECONDS:
            raise ProductionError(f"{label} 分屏动效最长 {MAX_PANEL_GRAPHIC_SECONDS:.0f} 秒，请把这段口播拆成多拍")
        rendered = render_motion(
            settings, card["recipe"], card["data"], duration=seconds, fps=fps,
            width=panel_w, height=panel_h, style_preset=style_preset,
        )
        timeline["top"] = {"source": rendered["mp4_path"]}
        summary["with"] = f"graphic:{card['recipe']}"
    else:
        media = secondary["media"]
        if not isinstance(media, dict) or set(media) - {"source", "start", "focus", "fit", "speed", "loop"}:
            raise ProductionError(f"{label}.with.media 需要 source，可指定 start、focus、fit、speed、loop")
        path = _local_file(media.get("source"), f"{label}.with.media.source")
        loop = media.get("loop", False)
        if type(loop) is not bool or (loop and media.get("speed") is not None):
            raise ProductionError(f"{label}.with.media.loop 需要布尔值。开启循环时省略 speed。")
        top: dict[str, Any] = {"source": str(path), "fit": media.get("fit", "cover")}
        if path.suffix.lower() in IMAGE_SUFFIXES:
            if loop:
                raise ProductionError(f"{label}.with.media.loop 仅用于场景视频。")
        else:
            top["source_start_frame"] = round(_number(media.get("start", 0), f"{label}.with.media.start") * fps)
            if loop:
                start = top["source_start_frame"] / fps
                info = parse_media_info(settings, str(path))["media_info"]
                available = (info.get("video_duration") or info["duration"]) - start
                if available < 1 / fps:
                    raise ProductionError(f"{label}.with.media.start 之后没有可循环的完整画面帧。")
                if fit_source_duration(round(frames / fps * 1e6), round(available * 1e6)) is None:
                    top.update(source=str(loop_scene_video(settings, path, start, frames, fps)),
                               source_start_frame=0)
                    summary["scene_timing"] = {"mode": "loop", "source": str(path), "start": start}
        if "speed" in media:
            top["speed"] = media["speed"]
        if media.get("focus") is not None:
            top["focus"] = _focus(media["focus"], f"{label}.with.media.focus")
        timeline["top"] = top
        summary["with"] = "media"
    return timeline, summary



# ---------------------------------------------------------------- captions


def caption_mode_for(caption: dict[str, Any], spec: dict[str, Any]) -> tuple[str, bool]:
    """Keep automatic semantic grouping unless the caller explicitly opts out."""
    switches = (spec.get("multi_captions", True), caption.get("multi_captions", True))
    if any(type(value) is not bool for value in switches):
        raise ProductionError("multi_captions 需要布尔值。明确禁用多字幕时填 false。")
    mode = caption.get("mode", spec.get("caption_mode", "blocks"))
    if not isinstance(mode, str) or mode not in CAPTION_ENTRANCES:
        raise ProductionError(f"caption_mode 支持 {'、'.join(CAPTION_ENTRANCES)}")
    if not all(switches):
        return "single", True
    if mode == "single":
        return spec.get("caption_mode") if spec.get("caption_mode") in ("stack", "blocks") else "blocks", False
    return mode, "mode" in caption or "caption_mode" in spec


def group_reviewed_cues(caption, spec=None):
    return (caption.get("mode", (spec or {}).get("caption_mode")) in ("stack", "blocks")
            or caption.get("presentation") in MOTION_CAPTION_PRESENTATIONS)


def timed_dialogue_lines(spec, beat):
    caption = beat.get("caption") or {}
    return (bool(beat.get("voice") or beat.get("kind", "talk") == "talk") and beat.get("captions", True)
            and spec.get("multi_captions", True) and caption.get("multi_captions", True)
            and spec.get("require_timed_lines", "publication" in spec or group_reviewed_cues(caption, spec)))


def caption_presentation(caption, spec):
    vertical = caption.get("mode", spec.get("caption_mode")) == "stack"
    return caption.get("presentation", "slant_stack" if vertical else "auto")


def _caption_options(raw: dict[str, Any], spec: dict[str, Any], profile: ProductionStyle | None) -> dict[str, Any]:
    """Per-beat caption presentation, falling back to the episode defaults."""
    raw_caption = raw.get("caption")
    if raw_caption is None:
        raw_caption = {}
    if not isinstance(raw_caption, dict):
        raise ProductionError("beat.caption 必须是对象")
    allowed = {"mode", "multi_captions", "size", "zone", "y", "keywords", "cues", "avoid", "presentation", "transcript_srt_path"}
    extra = set(raw_caption) - allowed
    if extra:
        raise ProductionError(f"beat.caption 不支持 {', '.join(sorted(extra))}")
    presentation = caption_presentation(raw_caption, spec)
    if presentation not in CAPTION_PRESENTATIONS:
        raise ProductionError(f"caption.presentation 支持 {'、'.join(CAPTION_PRESENTATIONS)}")
    mode, authored_mode = caption_mode_for(raw_caption, spec)
    reference = profile and profile.reference_dialogue
    default_size = profile.caption_style["size"] if reference else CAPTION_SIZE
    size = raw_caption.get("size", spec.get("caption_size", default_size))
    if type(size) not in (int, float) or not 5 <= size <= 20:
        raise ProductionError("caption.size 需为 5–20")
    zone = raw_caption.get("zone", spec.get("caption_zone", "auto"))
    if zone not in ("auto", "top", "upper", "lower", "bottom"):
        raise ProductionError("caption.zone 支持 auto、top、upper、lower、bottom")
    keywords = raw_caption.get("keywords", spec.get("caption_keywords")) or []
    if not isinstance(keywords, list) or any(not isinstance(term, str) or not term for term in keywords):
        raise ProductionError("caption_keywords 需为文字数组")
    y = raw_caption.get("y")
    layout = raw.get("layout") or {}
    if (reference and y is None and "zone" not in raw_caption and "caption_zone" not in spec
            and raw.get("kind", "talk") == "talk" and layout.get("kind", "full") == "full"):
        y = profile.caption_position
    follow_speaker = raw_caption.get("y") is None and zone == "auto"
    avoid = raw_caption.get("avoid", [])
    if not isinstance(avoid, list) or any(
        not isinstance(box, list) or len(box) != 4 or any(type(v) not in (int, float) for v in box)
        or not (0 <= box[0] < box[2] <= 1 and 0 <= box[1] < box[3] <= 1) for box in avoid
    ):
        raise ProductionError("caption.avoid 应为成片画面归一化的矩形数组，每项为 [左,上,右,下]")
    if avoid and not follow_speaker:
        raise ProductionError("caption.avoid 请搭配自动落位，或去掉手动固定位置")
    if follow_speaker and raw.get("scene_preset") == "message_window":
        window = raw["stock"]["layout"] if isinstance(raw.get("stock"), dict) else raw["layout"]
        avoid = [*avoid, window_bounds(window, "message_window")]
    return {"mode": mode, "authored_mode": authored_mode,
            "size": float(size), "zone": zone, "y": y, "keywords": keywords,
            "follow_speaker": follow_speaker, "avoid": avoid, "presentation": presentation}


def _anchor_for(
    settings: Settings, cache: dict[tuple[str, float, float], Any], options: dict[str, Any],
    raw: dict[str, Any], *, start: float, end: float, source: str | None,
) -> dict[str, Any]:
    zone = options["zone"]
    if options["y"] is not None:
        y = _number(options["y"], "caption.y", minimum=-0.95, maximum=0.95)
        return {"zone": "custom", "transform_y": y}
    if zone != "auto":
        return zone_anchor(zone).as_dict()
    if isinstance(raw.get("layout"), dict) and raw["layout"].get("kind", "full") != "full":
        # The speaker shares the frame with a card; a caption in the card half
        # would cover the card, so stay in the speaker's band.
        return zone_anchor("upper" if raw["layout"].get("main") == "top" else "bottom").as_dict()
    if raw.get("kind") == "graphic" or source is None:
        return zone_anchor("bottom").as_dict()
    if settings.ffprobe_exe is None or settings.ffmpeg_exe is None:
        return zone_anchor("bottom").as_dict()
    window = (source, start, end)
    if window not in cache:
        cache[window] = choose_caption_anchor(settings, source, start, end)
    found = cache[window]
    return (found or zone_anchor("bottom")).as_dict()


def _caption_terms(raw: dict[str, Any], options: dict[str, Any]) -> list[str]:
    """Words to colour: explicit beats keywords, episode keywords, and split-panel points."""
    terms = [*options["keywords"], *(raw.get("highlights") or [])]
    layout = raw.get("layout")
    if isinstance(layout, dict):
        with_panel = layout.get("with")
        graphic = with_panel.get("graphic") if isinstance(with_panel, dict) else None
        data = graphic.get("data") if isinstance(graphic, dict) else None
        if isinstance(data, dict):
            for item in data.get("items") or []:
                if isinstance(item, dict) and isinstance(item.get("title"), str):
                    terms.append(item["title"])
                elif isinstance(item, str):
                    terms.append(item)
            if isinstance(data.get("title"), str):
                terms.append(data["title"])
    return list(dict.fromkeys(term.strip() for term in terms if isinstance(term, str) and term.strip()))


def _group_presentation(texts, requested, width, height, size, base_y, serif):
    if requested == "auto":
        choices = (("wings", "pyramid", "fan", "stairs", "zigzag", "slant_stack") if len(texts) == 3
                   else ("diagonal", "contrast", "fan", "stairs", "slant_stack"))
        shift = sum(map(ord, "".join(texts))) % len(choices)
        choices = choices[shift:] + choices[:shift]
    else:
        choices = ((requested, "stairs") if requested in MOTION_CAPTION_PRESENTATIONS and requested != "rise_stack"
                   else (requested,))
    for name in choices:
        slots = expressive_caption_slots(texts, name, width, height, size, base_y, serif)
        if slots:
            return name, slots
    return "plain", []


def _caption_items(
    entities: list[dict[str, Any]], *, fps: int, anchor: dict[str, Any], width: int, height: int,
    size: float, terms: list[str], total_frames: int, profile: Any, speaker_windows: list[tuple] | None = None,
    use_srt_style: bool = False, adaptive: bool = True, avoid: list | None = None,
    presentation: str = "plain", caption_region: tuple[float, float, float, float] | None = None,
    keep_dialogue_lower: bool = True, point_caption_band: bool = False,
) -> list[dict[str, Any]]:
    items = []
    layouts = {}
    expressive = {}
    for entity in entities:
        requested = presentation
        first = round(entity["start"] * fps)
        last = min(total_frames, round(entity["end"] * fps))
        if last <= first:
            continue
        x, y = 0, anchor["transform_y"]
        rotation = 0
        transform_entrance = False
        mode = entity["anim"]
        dialogue_top = None
        base_y = y
        if (keep_dialogue_lower and not caption_region and mode == "single" and visible_length(entity["text"]) > 7
                and not any(first < b and a < last for a, b, _ in (speaker_windows or []))):
            dialogue_top = .60 * height
            y = base_y = min(y, -.60)
        word_reveal = entity.get("revealed_line")
        if word_reveal:
            em = size * min(width, height) / 144
            full_width, shown_width = _caption_widths((word_reveal, entity["text"]), em, bool(profile and profile.serif))
            x = (shown_width - full_width) / width
        if "siblings" in entity:
            siblings = tuple(entity["siblings"])
            group_first = round(entity["group_start"] * fps)
            in_panel = any(group_first < b and a < last for a, b, _ in (speaker_windows or []))
            dialogue = entity.get("_stack_wrap") or not compact_caption_points(siblings)
            lower = dialogue and keep_dialogue_lower and not in_panel and not caption_region
            if lower:
                dialogue_top = .60 * height
                base_y = min(y, -.60)
            key = (siblings, "stack" if dialogue else mode, base_y)
            if key not in layouts:
                slots = fixed_caption_slots(siblings, key[1], width, height, size, base_y,
                                            bool(profile and profile.serif), bottom_aligned=lower, slanted=requested != "plain")
                if slots and caption_region:
                    boxes = [_text_box({"style": {"size": size}, "text": text,
                                        "clip": {"transform_x": sx, "transform_y": sy}}, width, height)
                             for text, (sx, sy) in zip(key[0], slots)]
                    if max(box[3] for box in boxes) - min(box[1] for box in boxes) > caption_region[3] - caption_region[1]:
                        slots = []
                layouts[key] = slots
            if layouts[key]:
                x, y = layouts[key][entity["slot"]]
                if not dialogue and requested != "plain" and not in_panel and not caption_region:
                    if key not in expressive:
                        expressive[key] = _group_presentation(siblings, requested, width, height, size,
                                                               anchor["transform_y"], bool(profile and profile.serif))
                    name, slots = expressive[key]
                    if slots:
                        x, y, rotation = slots[entity["slot"]]
                        transform_entrance = name in MOTION_CAPTION_PRESENTATIONS
            else:
                mode = "single"
                y = base_y
                last = min(last, round(entity["cue_end"] * fps))
                if last <= first:
                    continue
        native, portable = CAPTION_ENTRANCES[mode]
        duration = round(last / fps * 1_000_000) - round(first / fps * 1_000_000)
        entrance = min(native["duration"], max(1, duration // 2))
        item = {
            "_adaptive_caption": adaptive or dialogue_top is not None,
            "_caption_dialogue_top": dialogue_top,
            "_caption_card_band": point_caption_band,
            "_caption_exclusions": avoid or [],
            "_caption_region": caption_region,
            "_caption_animation_group": entity.get("group_start"),
            "_caption_animation_end": round(entity.get("group_end", entity["end"]) * 1_000_000),
            "_caption_cue_end": round(round(entity.get("cue_end", entity["end"]) * fps) / fps * 1_000_000),
            "_caption_base_y": base_y,
            "text": entity["text"], "start": round(first / fps * 1_000_000), "duration": duration,
            "style": {"size": size, "align": 1, "bold": True, "auto_wrapping": True, "max_line_width": 0.9},
            "clip": {"transform_x": x, "transform_y": y, **({"rotation": rotation} if rotation else {})},
            "animations": [{**native, "duration": entrance}],
            "portable_animation": {"kind": portable, "duration_us": entrance},
        }
        if transform_entrance:
            spoken_span = max(1, round((entity["cue_end"] - entity["start"]) * 1_000_000))
            item["keyframes"] = caption_transform_keyframes(name, rotation, entity["slot"], min(duration, spoken_span))
            item["portable_caption_transform"] = True
        if entity.get("_stack_wrap"):
            item["style"]["auto_wrapping"] = False
        if word_reveal and entity["start"] > entity["group_start"]:
            item.pop("animations")
            item.pop("portable_animation")
        if profile:
            item["font"] = profile.font
            if profile.caption_decoration.get("border"):
                item["border"] = dict(profile.caption_decoration["border"])
            item["portable_serif"] = profile.serif
        if use_srt_style:
            # Preserve the recipe's normal SRT appearance when it needs independently placed text segments.
            item.pop("animations", None)
            item.pop("portable_animation", None)
            item["style"]["max_line_width"] = 0.85
            item["style"].update(profile.caption_style)
            item.update(profile.caption_decoration)
            if profile.caption_entrance:
                item["portable_animation"] = profile.caption_entrance
        if transform_entrance and name == "rise_stack":
            _rise_caption(item, entrance)
        siblings = entity.get("siblings", ()) if not entity.get("_stack_wrap") else ()
        if ranges := emphasis_ranges(entity["text"], terms, siblings=siblings, slot=entity.get("slot", 0),
                                     presentation=presentation):
            item["highlight_ranges"] = [list(span) for span in ranges]
        if profile and profile.reference_dialogue:
            item["style"]["color"] = [1, 1, 1]
            if ranges:
                item["highlight_color"] = list(SELLER_HIGHLIGHT)
            if mode == "single" and not ranges:
                # Ordinary speech cuts on with the voice. Emphasis and cumulative text retain their entrances.
                del item["animations"], item["portable_animation"]
        overlaps = [(max(first, a), min(last, b), rect) for a, b, rect in (speaker_windows or [])
                    if a < last and first < b]
        if not overlaps:
            items.append(item)
            continue
        boundaries = sorted({first, last, *(edge for a, b, _ in overlaps for edge in (a, b))})
        for a, b in zip(boundaries, boundaries[1:]):
            piece = item.copy()
            panel_motion = None
            panel = next((rect for left, right, rect in overlaps if left <= a < right), None)
            if panel is not None:
                left, top, w, h = panel
                px, py = 0.0, -0.60  # Single-line centre at 80% of the speaker panel's height.
                if "siblings" in entity and mode in ("blocks", "stack"):
                    key = (tuple(entity["siblings"]), mode, w, h)
                    if key not in layouts:
                        measure = size * min(width, height) / min(w, h)
                        layouts[key] = fixed_caption_slots(key[0], "stack" if entity.get("_stack_wrap") else mode,
                                                           w, h, measure, py, bool(profile and profile.serif),
                                                           slanted=requested != "plain")
                    if layouts[key]:
                        px, py = layouts[key][entity["slot"]]
                        if not dialogue and requested != "plain" and not caption_region:
                            if key not in expressive:
                                expressive[key] = _group_presentation(key[0], requested, w, h, size * min(width, height) / min(w, h),
                                                                       -.60, bool(profile and profile.serif))
                            name, slots = expressive[key]
                            if slots:
                                px, py, angle = slots[entity["slot"]]
                                panel_motion = name, angle
                    else:
                        # A small panel can accommodate the active phrase on its own.
                        b = min(b, round(entity["cue_end"] * fps))
                        if b <= a:
                            continue
                        piece["_caption_animation_group"] = None
                piece["clip"] = {"transform_x": (2 * left + (1 + px) * w) / width - 1,
                                 "transform_y": 1 - (2 * top + (1 - py) * h) / height}
                piece["style"] = {**item["style"], "max_line_width": item["style"]["max_line_width"] * w / width}
                if panel_motion:
                    name, angle = panel_motion
                    piece["clip"]["rotation"] = angle
                    if name in MOTION_CAPTION_PRESENTATIONS and a == first:
                        span = min(round((b-a)/fps * 1_000_000), item["_caption_cue_end"] - item["start"])
                        piece["keyframes"] = caption_transform_keyframes(name, angle, entity["slot"], max(1, span))
                        piece["portable_caption_transform"] = True
                        if name == "rise_stack":
                            _rise_caption(piece, entrance)
            piece["start"] = round(a / fps * 1_000_000)
            piece["duration"] = round(b / fps * 1_000_000) - piece["start"]
            if a > first:
                piece.pop("animations", None)
                piece.pop("portable_animation", None)
            else:
                if "animations" in piece:
                    piece["animations"] = [{**anim, "duration": min(piece["duration"], anim["duration"])}
                                            for anim in piece["animations"]]
                if "portable_animation" in piece:
                    anim = piece["portable_animation"]
                    piece["portable_animation"] = {**anim, "duration_us": min(piece["duration"], anim["duration_us"])}
            items.append(piece)
    return items


def _rise_caption(item: dict, duration: int) -> None:
    item["animations"] = [{"category": "text_intro", "name": "向上滑动", "duration": duration}]
    item["portable_animation"] = {"kind": "rise", "duration_us": duration}


def _transitions(
    beats: list[Beat], raw_beats: list[dict[str, Any]], policy: str, profile: Any, fps: int,
) -> None:
    """Connect cuts so sections do not jump: a short native transition, doubled in OpenFilm."""
    if policy == "none" or profile is None:
        return
    for index, beat in enumerate(beats[:-1]):
        raw = raw_beats[index]
        explicit = raw.get("transition")
        if explicit is False:
            continue
        following = raw_beats[index + 1]
        if beat.shot.get("layout") and not beats[index + 1].shot.get("layout") and not isinstance(explicit, dict):
            continue  # The split-return layer covers both panels.
        kind_change = beats[index + 1].kind != beat.kind
        section_start = bool(following.get("chapter"))
        if explicit is True or isinstance(explicit, dict) or policy == "all" or kind_change or section_start:
            if isinstance(explicit, dict):
                continue  # a full specification is passed through untouched
            seconds = min(profile.transition_half_seconds * 2, 0.4)
            frames = min(max(2, round(seconds * fps)), beat.frames, beats[index + 1].frames)
            duration = round(frames / fps * 1_000_000)
            beat.shot.setdefault("transition", {"name": profile.transition, "duration": duration})
            portable_frames = min(frames, beat.frames, beats[index + 1].frames)
            if portable_frames >= 2 and "portable_transition" not in beat.shot:
                beat.shot["portable_transition"] = {
                    "kind": profile.portable_transition, "frames": portable_frames - portable_frames % 2,
                    "color": profile.transition_color,
                }


def _rotated_source(settings: Settings, path: Path) -> dict | None:
    """Quarter-turn display rotation; without FFmpeg tools nothing can be baked anyway."""
    if settings.ffprobe_exe is None or settings.ffmpeg_exe is None:
        return None
    info = parse_media_info(settings, str(path))["media_info"]
    return info if needs_upright_copy(info) else None


def _circle_overlay(settings: Settings, raw: Any, frames: int, fps: int, width: int, height: int) -> dict:
    if not isinstance(raw, dict) or raw.keys() - {"at", "duration", "center", "diameter"}:
        raise ProductionError("circle_mask 需要对象，可指定 at、duration、center、diameter")
    seconds = frames / fps
    at = _number(raw.get("at", 0), "circle_mask.at", maximum=seconds)
    duration = _number(raw.get("duration", seconds - at), "circle_mask.duration", maximum=seconds)
    first, last = round(at * fps), round((at + duration) * fps)
    if first >= last or last > frames:
        raise ProductionError("circle_mask 需覆盖本拍内至少一帧")
    center = _focus(raw.get("center", [0.5, 0.35]), "circle_mask.center")
    diameter = _number(raw.get("diameter", 0.72), "circle_mask.diameter", minimum=0.01, maximum=1)
    return {"source": str(circle_matte(settings, width, height, center, diameter)),
            "offset_frame": first, "frames": last - first, "volume": 0}


def speaker_frames(raw: dict, original: int) -> int:
    """A small native speed change for an unadorned source-clock dialogue beat."""
    if "speaker_frames" not in raw:
        return original
    frames = raw["speaker_frames"]
    if (type(frames) is not int or frames <= 0 or not 1 <= original/frames <= 1.101
            or raw.get("kind", "talk") != "talk" or "end" not in raw
            or any(k in raw for k in ("layout","point_overlay","circle_mask","scene_preset","transition","stock"))
            or raw.get("portrait_focus") is not False or (raw.get("caption") or {}).get("cues") is not None):
        raise ProductionError("口播轻微提速需要完整的全屏原声、原片时码字幕和 1–1.10 倍范围")
    return frames


def pace_spoken_rows(rows, first, original, frames, continuity=None):
    """Use one program clock for both the planning table and native captions."""

    def convert(t):
        return first + round((t-first) * frames / original)

    if original != frames:
        for row in rows:
            for key in ("start_frame", "end_frame", "caption_group"):
                if row.get(key) is not None:
                    row[key] = convert(row[key])
            if row.get("word_reveals"):
                row["word_reveals"] = [(convert(at), n) for at, n in row["word_reveals"]]
            if row["end_frame"] <= row["start_frame"]:
                raise ProductionError("轻微提速后原话读时不足，请保留原速")
    if continuity is not None:
        if (not isinstance(continuity, dict) or type(continuity.get("hold")) is not int
                or not 0 <= continuity["hold"] <= 8 or not isinstance(continuity.get("cuts"), list)
                or any(type(cut) is not int or not 0 < cut < frames for cut in continuity["cuts"])):
            raise ProductionError("短停顿续显需要有效的分镜时点和 0–8 帧余量")
        for left, right in zip(rows, rows[1:]):
            end, start = left["end_frame"], right["start_frame"]
            # No early next line, no extra hold across a subtopic or a take.
            if (0 < start - end <= continuity["hold"] and start < first + frames
                    and not any(left["start_frame"] < first + cut <= start for cut in continuity["cuts"])
                    and all(r.get("caption_group") is None and not r.get("word_reveals") for r in (left, right))):
                left["end_frame"] = start
    return rows


def _footage_beat(
    settings: Settings, raw: dict[str, Any], index: int, kind: str, *, fps: int, width: int, height: int,
    style_preset: StylePreset | None, upright: bool,
) -> Beat:
    label = f"beats[{index}]"
    path = _local_file(raw.get("source"), f"{label}.source")
    image = path.suffix.lower() in IMAGE_SUFFIXES
    if image and kind == "talk":
        raise ProductionError(f"{label} 口播需要视频素材；静态图片请用 kind=media")
    start, end = _source_range(raw, label, image=image)
    seconds = end - start
    source_frames = max(1, round(seconds * fps))
    frames = speaker_frames(raw, source_frames)
    layout = raw.get("layout")
    split = isinstance(layout, dict) and layout.get("kind", "full") != "full"
    shot: dict[str, Any] = {"source": str(path), "frames": frames, "_caption_talk": kind == "talk"}
    if raw.get("scene_preset") == "story_push" and frames > 1:
        shot["_story_push"] = True
        shot["clip"] = {"scale_x": 1.04, "scale_y": 1.04}
        shot["keyframes"] = [{"property": axis, "time": at, "value": scale}
                             for at, scale in ((0, 1.04), (round((frames - 1) / fps * 1_000_000), 1.20))
                             for axis in ("scale_x", "scale_y")]
    if raw.get("portrait_focus") is False:
        shot["portrait_focus"] = False
    portrait = portrait_options(raw.get("portrait_focus"))
    if portrait:
        if image:
            raise ProductionError(f"{label}.portrait_focus 需要人物实拍视频")
        shot["portrait_focus"] = portrait
    if raw.get("transition") is False:
        shot["_skip_split_return"] = True
    if not image:
        source_start = start
        if upright and not split and (info := _rotated_source(settings, path)):
            # Draft libraries register rotated phone/camera clips by coded size, so the
            # editor would fit them sideways. Hand it an upright copy of just this range.
            clip = editing_clip(settings, path, start, end, width=width, height=height, fps=fps, source_info=info)
            shot["source"] = clip["path"]
            shot["_original_take"] = (str(path), round(start * fps))
            shot["_caption_proxy_fps"] = fps
            source_start = clip["offset"]
        shot.update(source_start_frame=round(source_start * fps), source_frames=source_frames)
    volume = raw.get("volume", None if kind == "talk" else 0)
    if volume is not None:
        shot["volume"] = float(_number(volume, f"{label}.volume", maximum=2))
    summary: dict[str, Any] = {}
    if split:
        shot["layout"], summary = compile_split_layout(
            settings, layout, f"{label}.layout", seconds=seconds, frames=frames, fps=fps,
            width=width, height=height, style_preset=style_preset,
        )
        if "graphic" in layout["with"]:
            shot["_graphic_panel"] = True
        if timing := summary.get("scene_timing"):
            shot["_scene_original"] = timing["source"]
    elif layout is not None and (not isinstance(layout, dict) or set(layout) - {"kind"}):
        raise ProductionError(f"{label}.layout 全屏时只需 {{\"kind\": \"full\"}}")
    if "circle_mask" in raw:
        shot["_circle_mask"] = True
        mask = raw["circle_mask"]
        if raw.get("scene_preset") == "pivot_circle" and isinstance(mask, dict):
            at = _number(mask.get("at", 0), "circle_mask.at", maximum=frames / fps)
            mask = {"duration": min(1.53, frames / fps - at), **mask}
        shot["overlays"] = [_circle_overlay(settings, mask, frames, fps, width, height)]
    point_rects = []
    point_design = {}
    if "point_overlay" in raw:
        points, point_options = read_point_overlay(raw["point_overlay"], frames, fps)
    else:
        points, point_options = [], {}
    if points:
        if kind != "talk" or split or "circle_mask" in raw:
            raise ProductionError("point_overlay 用在保持全屏的实拍口播镜头")
        try:
            shot["overlays"], point_rects, point_design = render_point_overlay(
                settings, points, shot, width, height, fps, **point_options,
            )
        except PointOverlaySpaceError as error:
            point_design["point_overlay_fallback"] = {
                "reason": str(error), "highlights": [point["title"] for point in points],
            }
        else:
            point_design.update(point_overlay_rects=point_rects, point_overlay_rect=[
                min(box[0] for box in point_rects), min(box[1] for box in point_rects),
                max(box[2] for box in point_rects), max(box[3] for box in point_rects),
            ], caption_policy="ordinary_captions" if raw.get("captions", True) else "captions_disabled")
    return Beat(
        kind=kind, frames=frames, seconds=seconds, shot=shot,
        label=("镜头" if kind == "talk" else "素材") + f" {index}", layout=summary,
        point_rects=point_rects, point_design=point_design,
    )



def _batch_takes(settings: Settings, beats: list, **options) -> dict[int, Beat]:
    """Prepare plain on-camera footage only. Timeline, sound and layout stay sequential."""
    if (os.cpu_count() or 1) < 8:
        return {}
    groups = {}
    for i, raw in enumerate(beats):
        if (not isinstance(raw, dict) or raw.get("kind", "talk") != "talk"
                or any(k in raw for k in ("layout", "point_overlay", "circle_mask"))):
            return {}
        path = _local_file(raw.get("source"), f"beats[{i}].source")
        start, end = _source_range(raw, f"beats[{i}]", image=False)
        groups.setdefault(path, []).append((i, end - start))
    if len(groups) < 2:
        return {}

    def prepare(group):
        # Same-source ranges may share the same proxy cache key. Keep them on one worker.
        return {i: _footage_beat(settings, beats[i], i, "talk", upright=True, **options) for i, _ in group}

    ordered = sorted(groups.values(), key=lambda group: -sum(seconds for _, seconds in group))
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="jy-proxy") as pool:
        return {i: beat for group in pool.map(prepare, ordered) for i, beat in group.items()}


def _dialogue_tracks(settings: Settings, parts: list[dict], fps: int) -> list[dict]:
    """Keep an uninterrupted piece of speech as a single editable sound clip."""
    runs = []
    for part in parts:
        prev = runs[-1] if runs else None
        if (prev and prev["source"] == part["source"] and prev["channel"] == part["channel"]
                and prev["volume"] == part["volume"] and prev["first"] + prev["frames"] == part["first"]
                and not prev.get("source_frames") and not part.get("source_frames")
                and prev["start_frame"] + prev["frames"] == part["start_frame"]):
            prev["frames"] += part["frames"]
            prev["fade_out"] = part["fade_out"]
        else:
            runs.append(part.copy())
    tracks = []
    for run in runs:
        source = Path(run["source"])
        count = run.get("source_frames", run["frames"])
        sound = extract_audio_range(settings, source, run["first"] / fps,
                                    (run["first"] + count) / fps, channel=run["channel"])
        tracks.append({"source": sound["path"], "start_frame": run["start_frame"], "frames": run["frames"],
                       "volume": run["volume"], "source_frames": count, "dialogue_fade_in": run["fade_in"],
                       "dialogue_fade_out": run["fade_out"]})
    return tracks


def _voice_range(
    settings: Settings, raw: Any, label: str, *, channel: str | None = None,
) -> dict[str, Any]:
    """A summary card speaks the original take instead of showing it.

    ``{"source": ..., "start": ..., "end": ..., "text"?: ...}`` yields a WAV of just
    that sentence plus the caption source, so the card can layer points on the voice.
    """
    if not isinstance(raw, dict) or set(raw) - {"source", "start", "end", "text", "volume"}:
        raise ProductionError(f"{label}.voice 需要 source、start、end，可选 text 和 volume")
    source = _local_file(raw.get("source"), f"{label}.voice.source")
    start, end = _source_range(raw, f"{label}.voice", image=False)
    clip = extract_audio_range(settings, source, start, end, channel=channel)
    return {
        "source": str(source), "start": start, "end": end, "seconds": end - start,
        "text": raw.get("text"), "volume": raw.get("volume", 1.0), "audio": clip["path"],
    }


def check_structure(beats: list[Any]) -> None:
    """Enforce the editorial rules that keep cards from restating the speaker.

    Section transitions are title-only chapter cards (enforced by the recipe).
    Recap cards (list, steps, checklist, compare) repeat what was just said, so as
    full-screen beats they are only allowed in the summary section, which starts
    at the first beat marked ``role: "summary"``. Inside a section the same card
    belongs in a split panel next to the speaker (``layout.with.graphic``).
    """
    in_summary = False
    for index, raw in enumerate(beats):
        if not isinstance(raw, dict):
            continue
        role = raw.get("role")
        if role is not None and role not in BEAT_ROLES:
            raise ProductionError(f"beats[{index}].role 仅支持 {'、'.join(BEAT_ROLES)}")
        in_summary = in_summary or role == "summary"
        if raw.get("kind") == "graphic" and raw.get("recipe") in RECAP_RECIPES and not in_summary:
            raise ProductionError(
                f"beats[{index}] 是全屏 {raw['recipe']} 卡，会把刚讲过的内容再复述一遍。"
                "小节里的要点请放进口播分屏随讲随出（talk 的 layout.with.graphic，items[].at 对齐口播）；"
                "全屏要点卡只用于总结段，在总结段第一拍标 role:\"summary\"。"
            )


def _ending_order_error(index):
    return ProductionError(f"第 {index} 镜位于总结卡后。总结段须位于片尾。保留结束实拍和原声可在该镜标 role=summary；"
                           "希望观众看到 end 卡时听到这句收束语，可将该段原声设为 end 卡的 voice 并移除重复实拍；"
                           "若该镜属于正文，可移至总结前。移动镜头会改变叙事顺序，请先核对观众先看到什么、最后听到什么。")


def check_script_graphics(beats: list[Any]) -> None:
    """The authored script allows opaque cards only in the closing summary."""
    in_summary = False
    for index, beat in enumerate(beats, 1):
        if not isinstance(beat, dict):
            raise ProductionError(f"第 {index} 镜需要分镜对象")
        kind = beat.get("kind", "talk")
        summary = beat.get("role") == "summary"
        if portrait_options(beat.get("portrait_focus")) and kind == "graphic":
            raise ProductionError(f"第 {index} 镜的 portrait_focus 用于人物实拍视频")
        if in_summary and kind != "graphic" and not summary:
            raise _ending_order_error(index)
        in_summary = in_summary or summary
        if kind == "graphic" and not in_summary:
            raise ProductionError(f"第 {index} 镜的全屏 HTML 只可用于片尾总结，正文使用实拍或透明分点叠层。")
        layout = beat.get("layout")
        panel = layout.get("with") if isinstance(layout, dict) else None
        if isinstance(panel, dict) and "graphic" in panel and layout.get("kind") != ROUNDED_FACE_BOX:
            raise ProductionError(f"第 {index} 镜请把 HTML 分屏改为全屏实拍上的 point_overlay。上下分屏用于场景素材。")
        if has_point_overlay(beat) and (kind != "talk" or (layout is not None and layout != {"kind": "full"})
                                        or beat.get("stock") or beat.get("accents") or "circle_mask" in beat):
            raise ProductionError(f"第 {index} 镜的 point_overlay 需要全屏实拍和独立留白，请把分屏、素材动效或圈选放到别拍。")


class EndingError(ProductionError):
    def __init__(self, status: str, message: str):
        super().__init__(message)
        self.status = status

    def response(self) -> dict[str, Any]:
        return {"success": False, "status": self.status, "error": str(self), "next_tool": "plan_video_script",
                "next_action": "将全片的核心要点写入 ending.recap，将本期结论和行动号召写入 ending，再重新规划。",
                "ending_example": {"recipe": "end", "data": {"brand": "已确认的署名", "slogan": "本期结论", "cta": "已确认的行动号召"},
                                   "recap": {"recipe": "list", "data": {"title": "全片回顾", "items": ["第一条核心要点", "第二条核心要点"]}},
                                   "voice": "last_talk"}}


def _reference_scene(beat):
    preset = beat.get("scene_preset")
    if preset is None:
        return beat
    if preset not in ("story_push", "pivot_circle", "message_window") or beat.get("kind", "talk") != "talk":
        raise ProductionError("主讲拍的 scene_preset 可选 story_push、pivot_circle、message_window")
    if preset == "message_window":
        # An inset is not permission to replace the presenter with a moving silhouette.
        # Keep it below the face and reserve this area in automatic caption placement.
        cutout = portrait_options(beat.get("portrait_focus"))
        window = {"kind": "scene_window", "rect": [.16, .10, .72, .32] if cutout else [.14, .59, .72, .23]}
        opts = {"portrait_focus": False, **beat}
        if isinstance(stock := beat.get("stock"), dict):
            layout = stock.get("layout") or {}
            if not isinstance(layout, dict) or layout.get("kind", "scene_window") != "scene_window":
                raise ProductionError("message_window 的 stock.layout 需要 scene_window 画窗构图")
            return {**opts, "stock": {**stock, "layout": {**window, **layout}}}
        layout = beat.get("layout") or {}
        if not isinstance(layout, dict) or not isinstance(layout.get("with"), dict) or "media" not in layout["with"]:
            raise ProductionError("message_window 需要 layout.with.media 或 stock.query 作为画窗场景")
        if layout.get("kind", "scene_window") != "scene_window":
            raise ProductionError("message_window 的 layout 需要 scene_window 画窗构图")
        return {**opts, "layout": {**window, **layout}}
    if beat.get("stock") or beat.get("layout") not in (None, {"kind": "full"}):
        raise ProductionError(f"{preset} 用于全屏实拍。需要场景画窗时请用 message_window。")
    if preset == "pivot_circle":
        return {"circle_mask": {}, **beat}
    return beat


def prepare_ending(spec: dict[str, Any]) -> dict[str, Any]:
    """Expand a requested closing card before indexing beats, audio or stock placements."""
    beats = spec.get("beats")
    if type(spec.get("require_timed_lines", False)) is not bool:
        raise ProductionError("require_timed_lines 需要布尔值")
    if not isinstance(beats, list) or not all(isinstance(beat, dict) for beat in beats):
        return spec
    required = spec.get("require_summary", False)
    require_recap = spec.get("require_recap", False)
    if type(required) is not bool or type(require_recap) is not bool:
        raise EndingError("summary_invalid", "require_summary 和 require_recap 需要布尔值。")
    spec = {**spec, "beats": [_reference_scene(beat) for beat in beats]}
    beats = spec["beats"]
    ending = spec.pop("ending", None)
    if ending is not None:
        fields = {"recipe", "data", "seconds", "voice", "caption", "captions", "sfx"}
        if not isinstance(ending, dict) or ending.keys() - (fields | {"recap"}) or not isinstance(ending.get("data"), dict):
            raise EndingError("summary_invalid", "ending 需要 data，可指定 recap、recipe、voice、seconds、caption、captions 和 sfx。")
        tail = []
        card = {"recipe": "end", **{key: ending[key] for key in fields if key in ending}, "kind": "graphic", "role": "summary"}
        if (recap := ending.get("recap")) is not None:
            if (not isinstance(recap, dict) or recap.keys() - fields or not isinstance(recap.get("data"), dict)
                    or recap.get("recipe") == "end" or recap.get("voice") == "last_talk"):
                raise EndingError("summary_invalid", "ending.recap 需要回顾配方和 data。可指定独立的 voice 原片选段。")
            data = recap["data"]
            if card["recipe"] == "end" and ({"preset", "tone"} & card["data"].keys()):
                data = {**data, "ending_palette": {"preset": card["data"].get("preset", "editorial"),
                                                   "tone": card["data"].get("tone", "light")}}
            tail.append({"recipe": "list", **recap, "data": data, "kind": "graphic", "role": "summary"})
        if card.get("voice") == "last_talk":
            if not beats or beats[-1].get("kind", "talk") != "talk" or not beats[-1].get("source"):
                raise EndingError("summary_invalid", "ending.voice=last_talk 需要列表最后一拍为带原片选段的口播。")
            talk = beats[-1]
            start, end = _source_range(talk, "末镜口播", image=False)
            voice = {"source": talk["source"], "start": start, "end": end,
                     **{key: talk[key] for key in ("text", "volume") if key in talk}}
            passthrough = ("caption", "captions", "sfx", "sfx_gain_db", "caption_sfx", "highlights", "sound_cues", "chapter", "intent")
            card = {**{key: talk[key] for key in passthrough if key in talk}, **card, "voice": voice}
            beats.pop()
        beats.extend([*tail, card])
        required = True

    in_summary = False
    for index, raw in enumerate(beats, 1):
        graphic = raw.get("kind") == "graphic"
        role = raw.get("role")
        if role == "closer" and not (graphic and raw.get("recipe") == "end"):
            raise EndingError("summary_invalid", f"第 {index} 镜用了 role=closer。配方 end 的分镜应为 kind=graphic、role=summary。"
                              "若要沿用末镜口播的原声，可用 ending.voice=last_talk。")
        in_summary = in_summary or role in ("summary", "closer")
        if in_summary and not graphic and role != "summary":
            raise _ending_order_error(index)
        if in_summary and graphic:
            if role not in (None, "summary", "closer"):
                raise EndingError("summary_invalid", f"第 {index} 镜片尾图卡的 role 需为 summary。")
            recipe, data = raw.get("recipe"), raw.get("data")
            if raw.get("layout") not in (None, {"kind": "full"}):
                raise EndingError("summary_invalid", f"第 {index} 镜片尾 HTML 需要全屏，移除分屏布局。")
            try:
                scene_html(recipe, data)
            except (ProductionError, TypeError) as exc:
                raise EndingError("summary_invalid", f"第 {index} 镜片尾卡无法制作。{exc}") from exc
            if recipe == "end" and not str(data.get("slogan") or "").strip() and not any(
                beat.get("kind") == "graphic" and beat.get("role") == "summary" and beat.get("recipe") != "end"
                for beat in beats[:index - 1]
            ):
                raise EndingError("summary_invalid", f"第 {index} 镜 end 卡需要用 data.slogan 写出本期结论。")
            beats[index - 1] = {**raw, "role": "summary"}
    cards = ending_review(spec)["cards"]
    if required and not cards:
        raise EndingError("summary_required", "本期需要入轨的片尾总结动画。现有分镜还缺 kind=graphic、role=summary 的片尾卡。")
    if require_recap and (len(cards) < 2 or cards[-1]["recipe"] != "end"
                          or not any(card["recipe"] != "end" for card in cards[:-1])):
        raise EndingError("summary_required", "完整视频的片尾分两页。先用一页简短回顾全片，再用 end 卡收束。请补齐 ending.recap 和 ending.data。")
    spec["require_summary"] = required
    return spec


def ending_review(spec: dict[str, Any]) -> dict[str, Any]:
    cards = [{"beat": index, "recipe": beat["recipe"], "has_voice": bool(beat.get("voice"))}
             for index, beat in enumerate(spec["beats"], 1) if beat.get("kind") == "graphic" and beat.get("role") == "summary"]
    return {"status": "planned" if cards else "omitted", "required": bool(cards or spec.get("require_summary")),
            "requires_recap": spec.get("require_recap", False), "cards": cards}


def check_summary_cover(beat: dict, spec: dict, index: int, start: float, end: float) -> None:
    if beat.get("kind") != "graphic" or beat.get("role") != "summary":
        return
    for row in spec.get("broll") or []:
        if not isinstance(row, dict) or any(type(row.get(key)) not in (int, float) for key in ("at", "duration")):
            continue
        layout = row.get("layout") or {}
        if isinstance(layout, dict) and layout.get("kind", "full") != "inset" and row["at"] < end and start < row["at"] + row["duration"]:
            raise EndingError("summary_invalid", f"第 {index} 镜片尾动画与场景补镜重叠，请把补镜移出片尾时段。")


def estimate_seconds(spec: dict[str, Any]) -> float:
    """Cheap duration estimate from the beat list, without rendering anything."""
    total = 0.0
    for index, raw in enumerate(spec.get("beats") or []):
        if not isinstance(raw, dict):
            continue
        if "speaker_frames" in raw:
            fps = spec.get("fps", 30)
            original = round((raw.get("end", 0) - raw.get("start", 0)) * fps)
            total += speaker_frames(raw, original) / fps
        elif raw.get("kind", "talk") == "graphic":
            recipe = raw.get("recipe")
            if isinstance(recipe, str) and recipe in RECIPES:
                fps = spec.get("fps", 30)
                frames, _ = graphic_timing(raw, index, spec, fps)
                total += frames / fps
        elif raw.get("end") is None and raw.get("seconds") is not None:
            total += float(raw["seconds"])
        else:
            total += max(0.0, float(raw.get("end", 0)) - float(raw.get("start", 0)))
    return total


def _music_bed(settings: Settings, music: Any, seconds: float) -> dict[str, Any] | None:
    if music is None:
        return None
    if not isinstance(music, dict) or set(music) - {"preset", "bpm", "root_note", "volume", "duck_volume"}:
        raise ProductionError("music 可指定 preset、bpm、root_note、volume、duck_volume")
    try:
        bed = create_music_bed(
            settings, max(1.0, seconds), preset=music.get("preset", "calm"),
            bpm=music.get("bpm", 92), root_note=music.get("root_note", 60),
        )
    except ValueError as exc:
        raise ProductionError(f"music: {exc}") from exc
    bgm: dict[str, Any] = {"source": bed["audio_path"], "loop": False}
    for key in ("volume", "duck_volume"):
        if music.get(key) is not None:
            bgm[key] = music[key]
    return bgm


def compile_episode(
    settings: Settings,
    spec: dict[str, Any],
    *,
    preview_frames: int = 0,
    mixdown: bool = False,
    include_manifest: bool = False,
    openfilm_project: bool = False,
    include_review_guidance: bool = False,
) -> dict[str, Any]:
    """Compile an episode spec into a draft manifest, captions and a sound bed."""
    if not isinstance(spec, dict):
        raise ProductionError("spec 必须是对象")
    spec = vary_point_overlays(prepare_ending(spec))
    name = spec.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ProductionError("spec.name 不能为空")
    fps = spec.get("fps", 30)
    width = spec.get("width", 1080)
    height = spec.get("height", 1920)
    validate_canvas(width, height)
    if type(fps) is not int or not 1 <= fps <= 120:
        raise ProductionError("fps 需为 1–120 的整数")
    style_preset: StylePreset | None = spec.get("style_preset")
    profile = get_production_style(style_preset)
    reference = bool(profile and profile.reference_dialogue)
    raw_beats = spec.get("beats")
    if not isinstance(raw_beats, list) or not raw_beats or len(raw_beats) > MAX_BEATS:
        raise ProductionError(f"beats 需要 1–{MAX_BEATS} 个分镜")
    caption_theme: CaptionTheme | None = spec.get("caption_theme")
    punctuation = spec.get("caption_punctuation", "spaced")
    if punctuation not in PUNCTUATION_MODES:
        raise ProductionError(f"caption_punctuation 支持 {'、'.join(PUNCTUATION_MODES)}")
    max_chars = spec.get("caption_max_chars", 14 if height >= width else 20)
    if type(max_chars) is not int or not 6 <= max_chars <= 40:
        raise ProductionError("caption_max_chars 需为 6–40 的整数")
    source_proxy = spec.get("source_proxy", "auto")
    if source_proxy not in ("auto", "off", "batch"):
        raise ProductionError("source_proxy 需为 auto、batch 或 off")
    check_structure(raw_beats)
    transitions_policy = spec.get("transitions", "none" if reference else "auto")
    if transitions_policy not in TRANSITION_POLICIES:
        raise ProductionError(f"transitions 支持 {'、'.join(TRANSITION_POLICIES)}")
    beauty = speaker_beauty(spec)
    library_audio = audio_library_plan(settings, spec)

    beats: list[Beat] = []
    events: list[dict[str, Any]] = []
    item_accents: list[dict[str, Any]] = []
    scripted_audio: list[dict[str, Any]] = []
    action_warnings: list[str] = []
    captions: list[dict[str, Any]] = []
    groups: list[dict[str, Any]] = []
    narration: list[dict[str, Any]] = []
    dialogue_parts = []
    anchors: dict[tuple[str, float, float], Any] = {}
    caption_zones: dict[int, str] = {}
    caption_sync: list[dict[str, Any]] = []
    narrative_order = []
    transcripts = caption_transcripts(settings, spec.get("asr_context", ""))
    small_captions: set[float] = set()
    total_frames = 0
    prepared = (_batch_takes(settings, raw_beats, fps=fps, width=width, height=height, style_preset=style_preset)
                if source_proxy == "batch" else {})
    for index, raw in enumerate(raw_beats):
        if not isinstance(raw, dict):
            raise ProductionError(f"beats[{index}] 必须是对象")
        kind = raw.get("kind", "talk")
        if kind not in BEAT_KINDS:
            raise ProductionError(f"beats[{index}].kind 需为 {'、'.join(BEAT_KINDS)}")
        if kind == "graphic" and "circle_mask" in raw:
            raise ProductionError("circle_mask 用在口播或素材分镜")
        if kind == "graphic" and portrait_options(raw.get("portrait_focus")):
            raise ProductionError(f"beats[{index}].portrait_focus 用于人物实拍视频")
        channel = raw.get("dialogue_channel")
        voice = _voice_range(settings, raw["voice"], f"beats[{index}]", channel=channel) if (
            kind == "graphic" and raw.get("voice") not in (None, False)) else None
        if raw.get("dialogue_stem") is True and kind != "talk":
            raise ProductionError("独立的同期声轨只适用于口播")
        if channel is not None and kind != "talk" and voice is None:
            raise ProductionError("dialogue_channel 只适用于口播或带原声的图卡")
        if kind == "graphic":
            frames, graphic_seconds = graphic_timing(raw, index, spec, fps)
            check_summary_cover(raw, spec, index + 1, total_frames / fps, (total_frames + frames) / fps)
            recipe = raw["recipe"]
            beat = Beat(kind="graphic", frames=frames, seconds=frames / fps, shot={"frames": frames, "volume": 0, "_graphic": True},
                        label=RECIPES[recipe].label, recipe=recipe)
        else:
            beat = prepared.get(index) or _footage_beat(
                settings, raw, index, kind, fps=fps, width=width, height=height,
                style_preset=style_preset, upright=source_proxy != "off",
            )
            if kind == "talk":
                beat.shot["beauty"] = beauty[index + 1]
        beat = replace(beat, at=total_frames / fps, seconds=beat.frames / fps)
        if beat.point_rects and any(isinstance(row, dict) and isinstance(row.get("at"), (int, float))
                                   and isinstance(row.get("duration"), (int, float))
                                   and beat.at < row["at"] + row["duration"] and row["at"] < beat.at + beat.seconds
                                   for row in spec.get("broll") or []):
            raise ProductionError(f"第 {index + 1} 镜有论点叠层，请把补充镜头安排到其他时段。")
        total_frames += beat.frames
        if raw.get("chapter"):
            beat.shot["chapter"] = raw["chapter"]  # Editorial marker for transitions only.
        if isinstance(raw.get("transition"), dict):
            beat.shot["transition"] = raw["transition"]
        beats.append(beat)
        cues = read_sound_cues(raw.get("sound_cues", []), beat.frames, fps)
        if cues:
            from .series_foley import attached_cues
            cues = attached_cues(cues, spec.get("speaker_edit"), index, action_warnings)
            scripted_audio.extend(scripted_sound_tracks(settings, cues, total_frames - beat.frames, beat.frames, fps))
        if raw.get("sfx") is not False:
            events.append({
                "kind": beat.recipe or kind, "at": beat.at,
                "sfx": raw.get("sfx", ""), "gain_db": raw.get("sfx_gain_db", -6.0),
            })
            if reference and raw.get("caption_sfx", spec.get("caption_sfx", True)) is not False:
                card = raw if kind == "graphic" else ((raw.get("layout") or {}).get("with") or {}).get("graphic", {})
                if card:
                    item_accents.extend(item_accent_tracks(settings, card["recipe"], card["data"],
                                                          total_frames - beat.frames, beat.frames, fps,
                                                          catalog=library_audio["caption"]))
        caption_options = _caption_options(raw, spec, profile)
        caption_mode = "single" if beat.point_rects else caption_options["mode"]
        if beat.point_rects:
            caption_options.update(mode="single", presentation="plain", follow_speaker=True)
        group_cues: list[dict[str, Any]] = []
        if voice is not None:
            narration.append({
                "source": voice["audio"], "start_frame": round(beat.at * fps),
                "volume": float(voice["volume"]),
            })
        elif channel is not None or raw.get("dialogue_stem") is True:
            # Keep the camera sound recoverable in the editor. Only the selected
            # microphone plays, at the same source in-point as the picture.
            first = round(float(raw.get("start", 0)) * fps)
            dialogue_parts.append({"source": raw["source"], "first": first, "channel": channel,
                                   "start_frame": total_frames - beat.frames, "frames": beat.frames,
                                   **({"source_frames": beat.shot["source_frames"]} if "speaker_frames" in raw else {}),
                                   "fade_in": raw.get("dialogue_fade_in") is True,
                                   "fade_out": raw.get("dialogue_fade_out") is True,
                                   "volume": beat.shot.get("volume", 1.0)})
            beat.shot["_audible_stem"] = dialogue_parts[-1]["volume"] > 0
            beat.shot["volume"] = 0
        authored = (raw.get("caption") or {}).get("cues")
        if authored is not None and not raw.get("captions", True):
            raise ProductionError("caption.cues 与 captions=false 不能同时使用")
        sync = None
        if (voice is not None or kind == "talk") and raw.get("captions", True):
            source = voice["source"] if voice else str(raw["source"])
            start = voice["start"] if voice else round(float(raw.get("start", 0)) * fps) / fps
            source_frames = beat.shot["source_frames"] if "speaker_frames" in raw else beat.frames
            end = voice["end"] if voice else start + source_frames / fps
            group_cues, sync = spoken_caption_rows(
                source_caption_cues(transcripts, source, (raw.get("caption") or {}).get("transcript_srt_path")),
                voice["text"] if voice else raw.get("text"), authored,
                source_start=start, source_end=end, offset=beat.at, fps=fps, max_chars=max_chars,
                punctuation=punctuation, highlights=raw.get("highlights"), duck=True, mode=caption_mode,
                semantic=not caption_options["authored_mode"],
                reviewed_transcript=bool((raw.get("caption") or {}).get("transcript_srt_path")),
                group_source_cues=group_reviewed_cues(raw.get("caption") or {}, spec),
            )
            pace_spoken_rows(group_cues, total_frames-beat.frames, source_frames, beat.frames,
                             raw.get("speaker_captions"))
            caption_sync.append({"beat": index + 1, "at": beat.at, "duration": beat.seconds if "speaker_frames" in raw else end - start, "source": source,
                                 "source_start": start, "source_end": end, **sync})
        elif authored is not None:
            group_cues = timed_caption_cues(authored, total_frames - beat.frames, beat.frames, fps, caption_mode,
                                            punctuation, raw.get("highlights"), False,
                                            semantic=not caption_options["authored_mode"], max_chars=max_chars)
        elif kind == "media" and raw.get("captions", True) and raw.get("text"):
            group_cues = text_cues(str(raw["text"]), offset=beat.at, seconds=beat.seconds, fps=fps,
                                   max_chars=max_chars, punctuation=punctuation, highlights=raw.get("highlights"), mode=caption_mode)
        if index >= len(raw_beats) - 3:
            data = raw["data"] if kind == "graphic" else {}
            titles = [data.get(key) for key in ("title", "quote", "brand", "slogan", "cta")]
            titles.extend(item.get("title") if isinstance(item, dict) else item for item in data.get("items") or [])
            narrative_order.append({"beat": index + 1, "kind": kind, "recipe": beat.recipe,
                                    "role": raw.get("role"), "start_s": round(beat.at, 3),
                                    "end_s": round(beat.at + beat.frames / fps, 3),
                                    "picture": " / ".join(str(t) for t in titles if t) or beat.label,
                                    "intent": raw.get("intent", ""), "source": raw.get("source") or (raw.get("voice") or {}).get("source"),
                                    "dialogue": "".join(c["text"] for c in group_cues)[:200]})
        band_top = None
        if group_cues:
            group_cues = [cue for cue in group_cues if cue["start_frame"] < total_frames]
            for cue in group_cues:
                cue["end_frame"] = min(cue["end_frame"], total_frames)
        if group_cues:
            options = caption_options
            fallback = beat.point_design.get("point_overlay_fallback")
            if fallback:
                options["follow_speaker"] = True
            grouped = any(c.get("caption_group") is not None for c in group_cues)
            if not options["authored_mode"] and not grouped:
                options["mode"] = "single"
            if fallback:
                fallback["status"] = "grouped_captions" if grouped else "single_caption"
            if width < height and options["size"] < 11:
                small_captions.add(options["size"])
            source_start = voice["start"] if voice else float(raw.get("start", 0))
            anchor = _anchor_for(
                settings, anchors, options, raw, start=source_start, end=source_start + beat.seconds,
                source=voice["source"] if voice else (str(raw.get("source")) if kind != "graphic" else None),
            )
            if beat.point_rects:
                anchor = zone_anchor("bottom").as_dict()
            caption_region = None
            if beat.point_rects:
                caption_region = (.02 * width, POINT_CAPTION_TOP * height, .98 * width, .985 * height)
            elif beat.layout.get("layout") == ROUNDED_FACE_BOX:
                top, bottom = beat.layout["caption_band"]
                caption_region = (.04 * width, top + .01 * height, .96 * width, bottom - .01 * height)
                anchor = {"zone": "lower", "transform_y": 1 - (top + bottom) / height}
            elif kind == "graphic":
                # Reserve at least two dialogue lines plus clearance between the two text areas.
                em = options["size"] * min(width, height) / 144
                band_top = min(.78, .94 - 3.6 * em / height)
                caption_region = (.02 * width, (band_top + .02) * height, .98 * width, .96 * height)
                anchor = {"zone": "bottom", "transform_y": 1 - (caption_region[1] + caption_region[3]) / height}
            caption_zones[index] = anchor["zone"]
            groups.append({
                "beat": index + 1, "cues": group_cues, "options": options, "anchor": anchor,
                "can_stack": caption_mode in ("stack", "blocks"),
                "region": caption_region,
                "point_caption_band": bool(beat.point_rects),
                "keep_dialogue_lower": ((raw.get("caption") or {}).get("zone", spec.get("caption_zone")) not in ("top", "upper")
                                        and not any(box[3] > .60 for box in options["avoid"])
                                        and ((raw.get("caption") or {}).get("y") or 0) <= 0
                                        and beat.layout.get("kind", "full") == "full"),
                "timing": (CAPTION_CLOCK_LABELS[sync["method"]] if sync else
                           "按分镜指定入点" if authored is not None else "按文长估时"),
                "terms": [*_caption_terms(raw, options), *(fallback["highlights"] if fallback else [])],
                "accent_terms": [*options["keywords"], *(raw.get("highlights") or []),
                                 *(cue["text"] for cue in group_cues if options["presentation"] != "plain"
                                   and cue.get("caption_group") is not None and cue["start_frame"] != cue["caption_group"])],
                "accent": raw.get("caption_sfx", spec.get("caption_sfx", True)) if raw.get("sfx") is not False else False,
            })
            captions.extend(group_cues)
        elif fallback := beat.point_design.get("point_overlay_fallback"):
            fallback["status"] = "no_dialogue_captions"
        if kind == "graphic":
            rendered = render_motion(
                settings, beat.recipe, raw["data"], duration=graphic_seconds, fps=fps, width=width, height=height,
                style_preset=style_preset, caption_band_top=band_top,
            )
            beat.shot["source"] = rendered["mp4_path"]

    if dialogue_parts:
        narration.extend(_dialogue_tracks(settings, dialogue_parts, fps))
        narration.sort(key=lambda item: item["start_frame"])
    shots = [beat.shot for beat in beats]
    duration = total_frames / fps
    _transitions(beats, raw_beats, transitions_policy, profile, fps)
    audio = list(scripted_audio)
    for placement in plan_sound(events):
        asset = synthesize_sfx(settings, placement["name"], gain_db=placement["gain_db"])
        start = round(placement["at"] * fps)
        if start >= total_frames or any(abs(cue["start_frame"] - start) <= .15 * fps for cue in scripted_audio):
            continue
        frames = max(1, min(int(asset["seconds"] * fps), total_frames - start))
        audio.append({
            "source": asset["path"],
            "start_frame": start,
            "frames": frames,
            "volume": 1.0,
        })

    transition_starts = [round(beats[i + 1].at * fps) for i, beat in enumerate(beats[:-1])
                         if beat.shot.get("transition") and raw_beats[i].get("sfx", "") in ("", True)
                         and raw_beats[i + 1].get("sfx") is not False]
    for index, at in enumerate(transition_starts):
        if any(abs(cue["start_frame"] - at) <= .15 * fps for cue in audio):
            continue
        media, seconds = automatic_sound(settings, library_audio["transition"], index, TRANSITION_SOUNDS)
        length = min(total_frames - at, int(seconds * fps))
        if length > 0:
            audio.append({**media, "start_frame": at, "frames": length, "volume": .18})

    occupied = [s["start_frame"] for s in audio]
    item_accents = [s for s in item_accents if all(abs(s["start_frame"] - at) > 0.15 * fps for at in occupied)]
    audio.extend(item_accents)
    accents = caption_accent_tracks(settings, [(g["cues"], g["accent_terms"], g["accent"]) for g in groups],
                                  fps, total_frames, [s["start_frame"] for s in audio],
                                  reference_dialogue=reference, catalog=library_audio["caption"])
    audio.extend(accents)
    for cue in captions:
        cue["end_frame"] = max(cue["start_frame"] + 1, min(cue["end_frame"], total_frames))
    captions = [cue for cue in captions if cue["start_frame"] < total_frames]
    caption_items = []
    wrap_review = []
    untimed_lines = []

    def make_caption_items(speaker_windows):
        captions.clear()
        for group in groups:
            windows = speaker_windows if group["options"]["follow_speaker"] and not group["region"] else ()
            rows, reviews = fit_caption_rows(group["cues"], width=width, height=height, size=group["options"]["size"],
                                             serif=bool(profile and profile.serif), windows=windows, multi=group["can_stack"],
                                             terms=group["terms"])
            captions.extend(rows)
            if timed_dialogue_lines(spec, raw_beats[group["beat"] - 1]):
                untimed_lines.extend({"scene": group["beat"], "text": row["text"], "start_frame": row["start_frame"],
                                      "end_frame": row["end_frame"]} for row in rows if "\n" in row["text"])
            wrap_review.extend({"beat": group["beat"], **entry} for entry in reviews)
            entities = fitted_caption_entities(rows, fps, group["options"]["mode"])
            caption_items.extend(_caption_items(
                entities, fps=fps, anchor=group["anchor"], size=group["options"]["size"], width=width, height=height,
                terms=group["terms"], total_frames=total_frames, profile=profile,
                speaker_windows=speaker_windows if group["options"]["follow_speaker"] and not group["region"] else None,
                adaptive=group["options"]["follow_speaker"] or group["region"] is not None,
                avoid=group["options"]["avoid"],
                presentation=group["options"]["presentation"],
                caption_region=group["region"],
                keep_dialogue_lower=group["keep_dialogue_lower"],
                point_caption_band=group["point_caption_band"],
            ))
        return caption_items

    bgm = spec.get("bgm")
    if bgm is None:
        selected = library_audio["selected_bgm"]
        if selected and ((spec.get("audio_library") or {}).get("bgm_keyword", "").strip() or spec.get("music") is None):
            bgm = {"jianying_audio": selected["jianying_audio"]}
        else:
            bgm = _music_bed(settings, spec.get("music"), duration)

    result = compile_video_timeline(
        settings, name, shots, fps=fps, width=width, height=height,
        audio=audio or None, captions=captions or None,
        narration=narration or None, caption_items=make_caption_items if groups else None,
        broll=spec.get("broll"),
        portrait_skip_reason=spec.get("portrait_skip_reason"),
        min_scene_seconds=spec.get("min_scene_seconds"),
        split_return_transition=transitions_policy != "none",
        enforce_layout_spacing=True,
        bgm=bgm, srt_mode=spec.get("srt_mode", "text"),
        caption_style=spec.get("caption_style"), caption_clip=spec.get("caption_clip"),
        preview_frames=preview_frames, mixdown=mixdown, include_manifest=include_manifest,
        openfilm_project=openfilm_project, style_preset=style_preset,
        caption_decoration=spec.get("caption_decoration"),
        portable_caption_animation=spec.get("portable_caption_animation"),
        caption_theme=caption_theme,
        speaker_edit=spec.get("speaker_edit"),
    )
    for index in (result.get("caption_safety") or {}).get("omitted_point_beats", []):
        point_design = beats[index - 1].point_design
        point_design.clear()
        point_design["point_overlay_fallback"] = {"status": "caption_priority",
                                                 "reason": "分点卡和对白字幕在此镜无法同时完整显示。"}
    manifest = {
        "beats": [
            {
                "index": index + 1, "kind": beat.kind, "label": beat.label,
                "recipe": beat.recipe, "start_s": round(beat.at, 3),
                "end_s": round(beat.at + beat.seconds, 3), "frames": beat.frames,
                **({"caption_zone": caption_zones[index]} if index in caption_zones else {}),
                **beat.layout,
                **result.get("resolved_split_layouts", {}).get(index, {}),
                **beat.point_design,
                **({"point_overlay_alternate": raw_beats[index]["_point_caption_alternate"]}
                   if "_point_caption_alternate" in raw_beats[index] else {}),
            }
            for index, beat in enumerate(beats)
        ],
        "duration_s": round(duration, 3),
        **({"broll": result["broll"]} if result.get("broll") else {}),
        "cue_count": len(audio),
        **({"audio_library": library_audio} if spec.get("audio_library") is not None else {}),
        "caption_sfx_frames": [s["start_frame"] for s in accents],
        **({"item_sfx_frames": [s["start_frame"] for s in item_accents]} if reference else {}),
        "caption_count": sum(not cue.get("_speech_only") for cue in captions),
        "split_beats": sum(bool(beat.layout) for beat in beats),
        "caption_items": len(caption_items),
        "voice_cards": len(narration),
    }
    advice: list[str] = [f"第 {row['beat']} 镜字幕（{row['at']:g} 秒）{CAPTION_SYNC_ISSUES[issue]}"
                         for row in caption_sync for issue in row["issues"]]
    advice.extend(action_warnings)
    if small_captions:
        sizes = "、".join(f"{size:g}" for size in sorted(small_captions))
        advice.append(
            f"字幕字号 {sizes} 小于竖屏标准 11.5，手机上会偏小。"
            "建议使用 11.5，并按原声停顿调整字幕。"
        )
    for entry in wrap_review:
        if entry["status"] == "needs_phrasing":
            advice.append(f'第 {entry["beat"]} 镜 {entry["start_frame"]/fps:.2f}s 字幕可能自动换行：'
                          f'「{entry["text"]}」。按完整意群补断点并核对原声入点，优先改为上下两行多字幕。')
    if advice:
        result = {**result, "warnings": [*result.get("warnings", []), *advice]}
    if include_review_guidance:
        result["review_guidance"] = episode_review(beats, raw_beats, groups, fps, project=bool(result.get("openfilm_project_path")))
    repeats = review_repeated_takes(raw_beats, fps)
    summary_review = ending_review(spec)
    if summary_review["cards"]:
        summary_review["status"] = "rendered"
        voice_by_start = {row["start_frame"]: row["source"] for row in narration}
        for card in summary_review["cards"]:
            beat = beats[card["beat"] - 1]
            start_frame = round(beat.at * fps)
            start = round(start_frame * 1_000_000 / fps)
            end = round((start_frame + beat.frames) * 1_000_000 / fps)
            card.update(target_range_us={"start": start, "duration": end - start}, source=beat.shot["source"])
            card["review_at_s"] = (start_frame + beat.frames // 2) / fps
            if card["has_voice"]:
                card["voice_source"] = voice_by_start[start_frame]
    dialogue = review_dialogue_cuts(raw_beats, transcripts, fps, spec)
    warnings = [*(result.get("warnings") or []),
                *(f"第 {r['scene']} 镜的源切点 {r['cut_ms']/1000:g}s 需核对{r['cue_start_ms']/1000:g}–"
                  f"{r['cue_end_ms']/1000:g}s 的「{r['cue_text']}」。" for r in dialogue["cuts"])]
    return {**result, "episode": manifest, "caption_sync_review": caption_sync, "summary_review": summary_review,
            "warnings": warnings, "dialogue_cut_review": dialogue, "untimed_lines": untimed_lines,
            "caption_wrap_review": wrap_review,
            "narrative_order": narrative_order,
            "warning_review": {"status": "needs_review" if warnings else "clear", "pending_count": len(warnings),
                               "items": [{"number": i, "warning": warning} for i, warning in enumerate(warnings, 1)]},
            **({"repeated_take_review": repeats} if repeats else {})}
