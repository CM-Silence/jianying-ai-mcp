"""Render short, timed arguments as transparent layers over a fixed camera shot."""
from __future__ import annotations

import json
import math
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from .caption_faces import FACE_PADDINGS, _screen_faces, _shift_boxes, face_center, video_range_frames
from .media_prepare import run_ffmpeg
from .native_stock import stock_panel
from .openfilm import run_openfilm_worker
from .production_graphics import ProductionError, create_output_folder
from .production_layouts import ALPHA_MOV

_DEFAULT_PALETTES = {"steps": "ink", "checklist": "sage", "highlight": "linen", "evidence": "slate", "note": "clay"}
_PALETTE_TONES = {"ink": "dark", "sage": "light", "linen": "light", "slate": "dark", "clay": "dark"}
_LAYOUTS = ("stack", "stairs", "grid")
POINT_CAPTION_TOP = .81


def read_point_overlay(raw, frames, fps):
    if not isinstance(raw, dict) or "items" not in raw or set(raw) - {"items", "style", "layout", "palette", "tone", "marker", "until"}:
        raise ProductionError("point_overlay 需要 items，每项包含 title 和镜内秒数 at")
    style = raw.get("style", "highlight")
    if style not in tuple(_DEFAULT_PALETTES):
        raise ProductionError("point_overlay.style 支持 steps、checklist、highlight、evidence、note")
    marker = raw.get("marker", "auto")
    if marker not in ("auto", "none"):
        raise ProductionError("point_overlay.marker 支持 auto、none。steps 默认编号，none 隐藏标记。")
    layout = raw.get("layout", "auto")
    if layout not in ("auto", *_LAYOUTS):
        raise ProductionError("point_overlay.layout 支持 auto、stack、stairs、grid")
    palette = raw.get("palette", _DEFAULT_PALETTES[style])
    if palette not in tuple(_PALETTE_TONES):
        raise ProductionError("point_overlay.palette 支持 ink、sage、linen、slate、clay")
    tone = raw.get("tone", "auto")
    if tone not in ("auto", "light", "dark"):
        raise ProductionError("point_overlay.tone 支持 auto、light、dark")
    items = raw["items"]
    if not isinstance(items, list) or not 1 <= len(items) <= 4:
        raise ProductionError("透明分点卡用 3–4 条短论点，1–2 项沿用口播字幕")
    points = []
    if "until" in raw:
        until = raw["until"]
        if type(until) not in (int, float) or not math.isfinite(until) or not 0 < until <= frames / fps:
            raise ProductionError("point_overlay.until 须为该镜内的退场秒数")
        frames = round(until * fps)
    minimum = max(1, round(.4 * fps))
    last = -minimum
    for item in items:
        if not isinstance(item, dict) or not {"title", "at"} <= item.keys() or item.keys() - {"title", "at", "detail"}:
            raise ProductionError("每条论点需要 title 和 at，可加 detail")
        title, at = item["title"], item["at"]
        if not isinstance(title, str) or not 1 <= len(title.strip()) <= 16 or len(title.splitlines()) != 1:
            raise ProductionError("每条论点用一行文字，最多 16 字")
        detail = item.get("detail", "")
        if not isinstance(detail, str) or len(detail.strip()) > 18 or len(detail.splitlines()) > 1:
            raise ProductionError("每条论点的 detail 最多 18 字，写成一行")
        if type(at) not in (int, float) or not math.isfinite(at) or not 0 <= at < frames / fps:
            raise ProductionError("论点的 at 必须落在本镜内")
        frame = round(at * fps)
        if not last + minimum <= frame <= frames - minimum:
            raise ProductionError("论点入点须递增，前后至少留约 0.4 秒供阅读")
        points.append({"title": title.strip(), "detail": detail.strip(), "frame": frame})
        last = frame
    return (points, {"style": style, "layout": layout, "palette": palette, "tone": tone,
                     "marker": marker, **({"until": frames / fps} if "until" in raw else {})}) if len(points) >= 3 else ([], {})


def vary_point_overlays(spec):
    """Use spoken subtitles on repeats of the same card animation within one episode."""
    if not isinstance(spec.get("beats"), list):
        return spec
    seen, beats = set(), []
    alternates = ("staggered", "checklist", "fan", "zigzag")
    next_alternate = 0
    fps = spec.get("fps", 30)
    for beat in spec["beats"]:
        if isinstance(beat, dict) and has_point_overlay(beat) and type(fps) is int and fps > 0:
            raw = beat["point_overlay"]
            start, end = beat.get("start", 0), beat.get("end")
            duration = beat.get("seconds") if end is None else (end - start if type(end) in (int, float)
                                                                and type(start) in (int, float) else None)
            if type(duration) in (int, float) and math.isfinite(duration) and 0 < duration <= 3600:
                _, options = read_point_overlay(raw, max(1, round(duration * fps)), fps)
                if options:
                    style = options["style"]
                    if style in seen:
                        beat = {key: value for key, value in beat.items() if key != "point_overlay"}
                        beat["_point_caption_alternate"] = style
                        if beat.get("captions", True) and isinstance(beat.get("caption", {}), dict):
                            caption = dict(beat.get("caption") or {})
                            caption.setdefault("presentation", alternates[next_alternate % len(alternates)])
                            next_alternate += 1
                            beat["caption"] = caption
                    seen.add(style)
        beats.append(beat)
    return {**spec, "beats": beats}


def has_point_overlay(beat):
    raw = beat.get("point_overlay")
    return isinstance(raw, dict) and isinstance(raw.get("items"), list) and len(raw["items"]) >= 3


def _scene_tone(clip, begin, fallback):
    start = begin / clip["duration"]
    levels = []
    for _, frame in video_range_frames(clip, (start + (1 - start) * p for p in (.17, .5, .83))):
        sample = cv2.resize(frame, (96, 96), interpolation=cv2.INTER_AREA)[8:-8, 8:-8]
        levels.append(float(np.median(cv2.cvtColor(sample, cv2.COLOR_BGR2GRAY))))
    return ("light" if np.median(levels) >= 115 else "dark") if levels else fallback


class PointOverlaySpaceError(ProductionError):
    """No card arrangement fits the visible face-safe area."""


def _place_cards(count, font_px, content_width, row_height, width, height, faces, preferred, *,
                 faces_by_card=None, compact=False):
    gap = max(3, round(font_px * .38))
    # Reserve the bottom band for ordinary captions and keep motion inside the card canvases.
    region = (round(.05 * width), round(.05 * height), round(.95 * width), round(POINT_CAPTION_TOP * height))
    span = region[2] - region[0]
    left, bottom = round(.08 * width), round(.79 * height)
    stack_min, stair_min = (.36, .36) if compact else (.64, .52)
    stack_width = min(2 * math.floor(span / 2), 2 * math.ceil(max(width * stack_min, content_width) / 2))
    stair_width = min(stack_width, 2 * math.ceil(max(width * stair_min, content_width) / 2))
    step = min(round(1.9 * font_px), (span - stair_width) // (count - 1))
    grid_width = min(2 * math.floor((span - gap) / 4), 2 * math.ceil(max(width * .39, content_width) / 2))
    base_y = bottom - row_height - (count - 1) * (row_height + gap)
    grid_y = bottom - row_height - ((count - 1) // 2) * (row_height + gap)
    candidates = [("stack", stack_width, [(left, base_y + i * (row_height + gap)) for i in range(count)])]
    if step >= gap:
        for indices in (range(count), reversed(range(count))):
            candidates.append(("stairs", stair_width, [
                (left + n * step, base_y + i * (row_height + gap)) for i, n in enumerate(indices)
            ]))
    if grid_width >= content_width:
        candidates.append(("grid", grid_width, [
            (left + i % 2 * (grid_width + gap), grid_y + i // 2 * (row_height + gap)) for i in range(count)
        ]))

    # Align fractional face boxes outward to whole pixels before placing the encoded layers.
    def pixel_boxes(boxes):
        return list(dict.fromkeys((math.floor(l), math.floor(t), math.ceil(r), math.ceil(b)) for l, t, r, b in boxes))

    faces = pixel_boxes(faces)
    if faces_by_card is not None:
        faces_by_card = [pixel_boxes(boxes) for boxes in faces_by_card]
    results = []
    for mode, card_width, positions in candidates:
        boxes = [(x, y, x + card_width, y + row_height) for x, y in positions]
        move = _shift_boxes(boxes, faces, region, faces_by_box=faces_by_card)
        if move is not None:
            dx, dy = map(round, move)
            cost = abs(dx) * 2 + abs(dy) + _LAYOUTS.index(mode) * 1.1 * font_px
            results.append((preferred not in ("auto", mode), cost, mode, card_width,
                            [(x + dx, y + dy) for x, y in positions]))
    if not results:
        raise PointOverlaySpaceError("这段实拍用竖排、楼梯形或双列都找不到避开人脸的分点空间。")
    _, _, mode, card_width, positions = min(results, key=lambda result: result[:2])
    return mode, card_width, positions


def _fit_cards(points, clip, width, height, fps, font_px, content_width, row_height, preferred):
    cache = {}
    for padding in FACE_PADDINGS:
        faces_by_card = []
        sampled_all = True
        partial = padding == (0., 0.)
        for point in points:
            start = round(point["frame"] * 1_000_000 / fps)
            faces, sampled = _screen_faces(clip, start, clip["duration"], width, height, cache,
                                           padding=padding, sample_margin=.5)
            sampled_all &= sampled
            faces_by_card.append([face_center(face) for face in faces] if partial else faces)
        for compact in (False, True):
            try:
                mode, card_width, positions = _place_cards(len(points), font_px, content_width, row_height,
                                                          width, height, [], preferred,
                                                          faces_by_card=faces_by_card, compact=compact)
            except PointOverlaySpaceError:
                continue
            return mode, card_width, positions, {"compact": compact, "face_padding": list(padding),
                                                "face_policy": "center" if partial else "clear", "face_sampled": sampled_all}
    raise PointOverlaySpaceError("常规与紧凑排布都无法保留可读卡片和可辨识的人脸。")


def render_point_overlay(settings, points, shot, width, height, fps, *, style, layout, palette, tone, marker="auto", until=None):
    """Keep the entire motion inside the verified card rectangles."""
    frames = shot["frames"] if until is None else round(until * fps)
    duration = round(frames * 1_000_000 / fps)
    visible = {"source": shot["source"], "start": 0, "duration": duration,
               "source_start": round(shot["source_start_frame"] * 1_000_000 / fps), "source_duration": duration}
    begin = round(points[0]["frame"] * 1_000_000 / fps)
    if tone == "auto":
        tone = _scene_tone(visible, begin, _PALETTE_TONES[palette])
    font_px = max(10, round(min(width * .042, height * .044)))
    # Allow for the marker, side insets, and the larger supporting line.
    text_ems = max(max(len(p["title"]), .74 * len(p["detail"])) for p in points)
    row_height = 2 * round(font_px * (1.58 if any(p["detail"] for p in points) else 1.34))
    mode, row_width, positions, fit = _fit_cards(points, visible, width, height, fps, font_px,
                                               font_px * (text_ems + (2.45 if marker == "none" else 4.15)), row_height, layout)
    folder = create_output_folder(settings, "point_overlays")
    reveals = [min(max(2, round(.58 * fps)), end - p["frame"])
               for p, end in zip(points, [p["frame"] for p in points[1:]] + [frames])]
    samples = [min(18, duration) for duration in reveals]
    payload = {"width": row_width, "height": row_height, "fontSize": font_px, "style": style, "palette": palette, "tone": tone,
               "marker": marker,
               "items": [{"title": p["title"], "detail": p["detail"], "samples": count}
                         for p, count in zip(points, samples)]}
    overlays = []
    with TemporaryDirectory(dir=folder) as scratch:
        temp = Path(scratch)
        run_openfilm_worker(settings, "openfilm_av.mjs", ["transparent-points"], cwd=temp,
                            timeout=90, input_text=json.dumps(payload, ensure_ascii=False))
        for index, (point, reveal, count) in enumerate(zip(points, reveals, samples)):
            x, y = positions[index]
            panel = stock_panel((row_width, row_height), (x, y, row_width, row_height), (width, height))
            start = point["frame"]
            style_fields = {**panel, "volume": 0, "_point_overlay": True, "_overlay_alpha": True}
            if count > 1:
                entry = folder / f"point-{index}-entry.mov"
                run_ffmpeg(settings, ["-protocol_whitelist", "file", "-f", "image2pipe", "-c:v", "png",
                                      "-framerate", f"{count * fps}/{reveal}",
                                      "-i", str(temp / f"point-{index}.pngstream"), "-an",
                                      *ALPHA_MOV, str(entry)])
                overlays.append({**style_fields, "source": str(entry), "offset_frame": start, "frames": reveal})
                start += reveal
            if start < frames:
                still = folder / f"point-{index}-hold.png"
                (temp / f"point-{index}-hold.png").replace(still)
                overlays.append({**style_fields, "source": str(still), "offset_frame": start, "frames": frames - start})
    rects = [[x / width, y / height, (x + row_width) / width, (y + row_height) / height] for x, y in positions]
    return overlays, rects, {"point_overlay_style": style, "point_overlay_palette": palette, "point_overlay_tone": tone,
                             "point_overlay_layout": mode, "point_overlay_requested_layout": layout,
                             "point_overlay_marker": ("none" if marker == "none" else "number" if style == "steps" else "symbol"),
                             "point_overlay_fit": fit}
