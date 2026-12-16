"""Check the duration of the visible composition, independently of dialogue and caption cues."""
from __future__ import annotations

import math
from dataclasses import dataclass
from pathlib import Path

from .asset_batch import VIDEO_EXTENSIONS
from .editing_modules.layouts.rounded_face_box import ID as ROUNDED_FACE_BOX
from .production_graphics import ProductionError


PORTRAIT_SCENE_LAYOUTS = {"stacked", "scene_window", "interview_box"}
SIMILAR_LAYOUTS = {"stacked", "interview_box", "scene_window", ROUNDED_FACE_BOX}


def composition_kind(shot):
    layout = (shot.get("layout") or {}).get("kind", "full")
    if layout != "full":
        return layout
    if shot.get("_circle_mask") or "circle_mask" in shot or shot.get("scene_preset") == "pivot_circle":
        return "circle"
    if shot.get("_story_push") or shot.get("scene_preset") == "story_push":
        return "push"
    if shot.get("point_overlay") or any(o.get("_point_overlay") for o in shot.get("overlays", [])):
        return "points"
    if shot.get("_graphic") or shot.get("kind") == "graphic":
        return "graphic"
    if "_caption_talk" in shot or "kind" in shot:
        return "talk" if shot.get("_caption_talk", shot.get("kind") == "talk") else "cutaway"
    # A locked recipe has a main camera track without storyboard beat roles.
    return "main"


def check_layout_spacing(shots, inserts, fps, portrait_beats, *, collect_issues=False) -> dict:
    """Count runs of visible compositions, including cutaways starting inside a talk beat."""
    ends, cursor = [], 0
    for shot in shots:
        cursor += shot["frames"]
        ends.append(cursor)
    overlays = sorted((r for r in inserts if (r.get("layout") or {}).get("kind") != "inset"),
                      key=lambda r: r["start_frame"])
    boundaries = sorted({0, *ends, *(t for r in overlays for t in (r["start_frame"], r["end_frame"]) if 0 < t < cursor)})
    base = insert = runs = 0
    speech_edit = any(s.get("_caption_talk", s.get("kind") == "talk") for s in shots)
    last_kind = counted_kind = previous_special = None
    history, violations, ignored = [], [], []
    for start, end in zip(boundaries, boundaries[1:]):
        while ends[base] <= start:
            base += 1
        while insert < len(overlays) and overlays[insert]["end_frame"] <= start:
            insert += 1
        kind = composition_kind(shots[base])
        occurrence = ("beat", base)
        portrait = base + 1 in portrait_beats
        if insert < len(overlays) and overlays[insert]["start_frame"] <= start:
            kind = (overlays[insert].get("layout") or {}).get("kind", "full")
            occurrence = ("insert", insert)
            if kind == "full":
                kind, portrait = "cutaway", False
        special = portrait or kind in SIMILAR_LAYOUTS
        key = occurrence if special else kind
        shot = shots[base]
        # Media on the main track displaces the speaker. A visual insert over a
        # talk beat uses the same source audio and captions as the underlying beat.
        standalone_media = shot.get("kind") == "media" or shot.get("_caption_talk") is False
        # An isolated mic still carries this shot's speech on a synchronized track.
        muted_talk = (shot.get("volume") == 0 and not shot.get("_audible_stem")
                      and shot.get("_caption_talk", shot.get("kind") == "talk"))
        excluded = speech_edit and not special and (standalone_media or muted_talk)
        if (key, excluded) == last_kind:
            history[-1].update(end_s=end / fps, last_scene=base + 1)
            continue
        last_kind = (key, excluded)
        history.append({"kind": "portrait" if portrait else kind, "first_scene": base + 1, "last_scene": base + 1,
                        "start_s": start / fps, "end_s": end / fps})
        if excluded:
            history[-1]["spacing_credit"] = False
            ignored.append(history[-1])
            continue
        if key == counted_kind:
            continue
        counted_kind = key
        if special:
            if previous_special and runs < 2:
                message = (f"第 {previous_special} 镜与第 {base + 1} 镜（{start / fps:.2f}s）构图相似，至少要隔两个其他分镜。"
                           f"中间实有 {runs} 段其他构图，连续同种构图只计一段。")
                if ignored:
                    message += "独立无口播素材不计间隔。把实景作为全屏 broll 覆盖在相关口播及字幕上，或重排分屏。"
                if not collect_issues:
                    raise ProductionError(message)
                violations.append({"previous_scene": previous_special, "scene": base + 1,
                                   "intervening_runs": runs, "message": message,
                                   **({"excluded_runs": ignored} if ignored else {})})
            previous_special, runs = base + 1, 0
            ignored = []
        else:
            runs += 1
    treatments = list(dict.fromkeys(row["kind"] for row in history))
    report = {"runs": history, "kinds": treatments, "violations": violations}
    if len(shots) >= 3 and "talk" in treatments and len(treatments) <= 2:
        report["editorial_note"] = "按观点核对画面变化。可在数据或实物讲解处切入全屏证据，在转折处回到主讲。"
    return report


@dataclass(frozen=True)
class PortraitShot:
    number: int
    first: int
    last: int
    has_scene: bool
    request: bool | dict | None
    eligible: bool


class PortraitPacing:
    """Check the visible scene and spacing using the same frame clock in the script and the timeline."""

    def __init__(self, fps, inserts, *, resolved=False):
        self.fps = fps
        self.windows = []
        for row in inserts or []:
            if not isinstance(row, dict) or not isinstance(layout := row.get("layout", {}), dict):
                continue
            kind = layout.get("kind", "full")
            if kind == "inset":  # Sticker/GIF accents do not change the scene under them.
                continue
            if resolved:
                first, last = row["start_frame"], row["end_frame"]
                video = "scene_size" in row and Path(row["source"]).suffix.lower() != ".gif"
            else:
                at, duration = row.get("at"), row.get("duration")
                if not all(type(n) in (int, float) and math.isfinite(n) for n in (at, duration)):
                    continue
                first, last = round(at * fps), round((at + duration) * fps)
                video = row.get("shot_id") or Path(str(row.get("source", ""))).suffix.lower() in VIDEO_EXTENSIONS
            self.windows.append((first, last, bool(video and kind in PORTRAIT_SCENE_LAYOUTS)))
        self.windows.sort()

    def scene_issue(self, first, last, scene_in_shot):
        covered = first
        for start, end, scene in self.windows:
            if start >= last:
                break
            if end <= first:
                continue
            if not scene or (not scene_in_shot and start > covered):
                return "白边人物需要同镜的清晰场景视频覆盖整拍"
            covered = max(covered, end)
        if not scene_in_shot and covered < last:
            return "白边人物需要同镜的清晰场景视频覆盖整拍"
        return None

    def skip_reason(self, number, first, last, *, scene_in_shot):
        return self.scene_issue(first, last, scene_in_shot)

    def select(self, shots, skip_reason=None):
        if skip_reason is not None and (not isinstance(skip_reason, str) or not skip_reason.strip()):
            raise ProductionError("portrait_skip_reason 需要写明这期画面适合保持原构图的原因")
        selected, skipped = {}, []
        for shot in shots:
            if shot.request is None or shot.request is False:
                continue
            issue = self.skip_reason(shot.number, shot.first, shot.last, scene_in_shot=shot.has_scene)
            if issue:
                skipped.append({"beat": shot.number, "reason": issue})
            else:
                selected[shot.number] = shot.request
        if selected:
            review = {"status": "explicit", "beats": list(selected)}
        elif skip_reason:
            review = {"status": "editorial_skip", "reason": skip_reason.strip()}
        else:
            candidates = self.automatic_candidates(shots)
            if candidates:
                selected = {s.number: True for s in candidates}
                review = {"status": "automatic", "beats": list(selected)}
            else:
                review = {"status": "no_suitable_scene", "reason": "缺少可配清晰场景视频的主讲拍",
                          "guidance": "需要解说实例时，先从实拍或库存安排场景视频。若画面本身已讲清楚，填写 portrait_skip_reason。"}
        return selected, skipped, review

    def automatic_candidates(self, shots):
        return [s for s in shots if s.eligible and s.request is None and not self.scene_issue(s.first, s.last, s.has_scene)]


def review_repeated_takes(beats: list[dict], fps: int) -> list[dict]:
    """Compare source ranges, independent of program time, captions, panels and generated proxies."""
    if type(fps) is not int or fps < 1 or not isinstance(beats, list):
        return []
    stills = {".jpg", ".jpeg", ".png", ".webp", ".avif", ".bmp", ".gif", ".tif", ".tiff", ".svg"}
    indexed = {}
    repeats = []
    for index, beat in enumerate(beats, 1):
        if not isinstance(beat, dict):
            continue
        source = beat.get("source")
        if not isinstance(source, str) or not source or beat.get("kind", "talk") not in ("talk", "media"):
            continue
        path = Path(source).expanduser().resolve()
        if path.suffix.casefold() in stills:
            continue
        start = beat.get("start", 0)
        end = beat.get("end")
        if end is None and type(start) in (float, int) and type(beat.get("seconds")) in (float, int):
            end = start + beat["seconds"]
        if any(type(t) not in (float, int) or not math.isfinite(t) for t in (start, end)) or end <= start:
            continue
        first, last = round(start * fps), round(end * fps)
        prior = indexed.setdefault(path, [])
        reason = beat.get("repeat_reason")
        if reason is not None and (not isinstance(reason, str) or not reason.strip()):
            raise ProductionError(f"第 {index} 镜 repeat_reason 需填写有意重放的具体原因")
        for a, b, other in prior:
            overlap = min(b, last) - max(a, first)
            if not reason and overlap >= fps and overlap >= .8 * min(b - a, last - first):
                repeats.append({"scene": index, "previous_scene": other, "source": str(path),
                                "source_start": max(a, first) / fps, "source_end": min(b, last) / fps})
                break
        prior.append((first, last, index))
    return repeats


def check_picture_pacing(shots: list[dict], inserts: list[dict], fps: int, style: str | None,
                         min_scene_seconds: float | None = None, *, enforce_layout_spacing: bool = False,
                         portrait_beats=()) -> dict | None:
    minimum = (4 if style == "seller_reference" else 0) if min_scene_seconds is None else min_scene_seconds
    if type(minimum) not in (int, float) or not math.isfinite(minimum) or minimum < 0:
        raise ProductionError("min_scene_seconds 需要非负有限秒数")
    report = check_layout_spacing(shots, inserts, fps, portrait_beats) if enforce_layout_spacing else None
    if not minimum:
        return report
    # Touching source ranges stay one take when dialogue is split only for captions.
    ends, cameras, compositions = [], [], []
    cursor = 0
    previous_source, expected_source_frame = None, 0
    camera = 0
    for shot in shots:
        source, first = shot.get("_original_take", (shot["source"], shot.get("source_start_frame", 0)))
        if source != previous_source or (not shot.get("_still_image") and abs(first - expected_source_frame) > 1):
            camera += 1
        previous_source, expected_source_frame = source, first + shot.get("source_frames", shot["frames"])
        layout = shot.get("layout") or {}
        cameras.append((camera, shot.get("clip")))
        compositions.append((cameras[-1], layout if layout.get("kind") != "full" else {}))
        cursor += shot["frames"]
        ends.append(cursor)
    boundaries = sorted({0, *ends, *(point for row in inserts for point in (row["start_frame"], row["end_frame"]))})
    base = insert = 0
    scenes = []
    for start, end in zip(boundaries, boundaries[1:]):
        while ends[base] <= start:
            base += 1
        while insert < len(inserts) and inserts[insert]["end_frame"] <= start:
            insert += 1
        visible = compositions[base]
        if insert < len(inserts) and inserts[insert]["start_frame"] <= start:
            row = inserts[insert]
            layout = row["layout"]
            speaker = cameras[base] if layout["kind"] != "full" else None
            speed = row.get("speed", 1)
            offset = round(row["source_start"] * fps - row["start_frame"] * speed)
            visible = (speaker, row["source"], offset, speed, layout)
        if scenes and scenes[-1][2] == visible:
            scenes[-1] = (scenes[-1][0], end, visible)
        else:
            scenes.append((start, end, visible))
    if minimum and len(scenes) > 1:
        short = [f"{a / fps:.2f}–{b / fps:.2f} 秒" for a, b, _ in scenes if (b - a) / fps < minimum]
        if short:
            raise ProductionError(f"分镜停留不足 {minimum:g} 秒（{'、'.join(short)}）。"
                                  "可延续同一构图、合并短暂回切，或重新选取更长的库存镜头。")
    return report
