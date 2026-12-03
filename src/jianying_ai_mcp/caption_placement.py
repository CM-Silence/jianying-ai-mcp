"""Choose where captions sit in a shot without covering the speaker.

A talking-head clip almost always has a face in the upper middle and shoulders
below it. Rather than pinning captions to one fixed line, sample a few frames,
score horizontal bands for skin and visual detail, and put the caption in the
calmest band. The result is a vertical anchor the timeline applies to that
beat's captions, so captions move with the subject instead of repeating.
"""

from __future__ import annotations

import math
import subprocess
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, get_args

from PIL import Image, ImageFont

from .config import Settings
from .managed_fonts import font_path
from .production_graphics import ProductionError


CaptionPresentation = Literal[
    "auto", "plain", "staggered", "checklist", "fan", "stairs", "contrast", "pyramid", "zigzag", "wings", "diagonal",
    "slant_stack", "rise_stack",
]
CAPTION_PRESENTATIONS = get_args(CaptionPresentation)
CAPTION_TRANSFORM_PROPERTIES = ("scale_x", "scale_y", "rotation")


@dataclass(frozen=True)
class CaptionMotion:
    start_scale: float
    peak_scale: float
    turn: float
    duration_us: int


MOTION_CAPTION_PRESENTATIONS = {
    "fan": CaptionMotion(.92, 1.035, 4, 210_000),
    "stairs": CaptionMotion(.95, 1.025, 3, 180_000),
    "contrast": CaptionMotion(.96, 1, 4, 190_000),
    "pyramid": CaptionMotion(.94, 1.055, 3, 230_000),
    "zigzag": CaptionMotion(.91, 1.045, 5, 220_000),
    "wings": CaptionMotion(.92, 1.035, 3, 200_000),
    "diagonal": CaptionMotion(.94, 1.025, 3, 190_000),
    "slant_stack": CaptionMotion(.96, 1.02, 2, 180_000),
    "rise_stack": CaptionMotion(.98, 1.01, 2, 200_000),
}


@dataclass(frozen=True)
class CaptionAnchor:
    zone: str
    transform_y: float
    skin: float
    detail: float

    def as_dict(self) -> dict[str, Any]:
        return {"zone": self.zone, "transform_y": round(self.transform_y, 3)}


# (zone, band centre as a 0–1 fraction from the top, matching 剪映 transform_y)
BANDS = (
    ("top", 0.13, 0.74),
    ("upper", 0.32, 0.36),
    ("lower", 0.70, -0.40),
    ("bottom", 0.87, -0.74),
)
# A caption whose centre sits near the bottom is the familiar default, so ties
# resolve downwards unless skin pushes them away.
BOTTOM_BIAS = -0.12
SAMPLE_SECONDS = (0.25, 0.5, 0.75)


def _frames(settings: Settings, source: Path, start: float, end: float, size: tuple[int, int]) -> list[Image.Image]:
    ffmpeg = settings.ffmpeg_exe
    if ffmpeg is None or not ffmpeg.is_file():
        return []
    images = []
    span = max(0.0, end - start)
    for fraction in SAMPLE_SECONDS:
        moment = start + span * fraction
        with subprocess.Popen(
            [
                str(ffmpeg), "-v", "error", "-nostdin", "-ss", f"{moment:.3f}", "-i", str(source),
                "-frames:v", "1", "-vf", f"scale={size[0]}:{size[1]}", "-f", "image2pipe", "-vcodec", "png", "-",
            ],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        ) as process:
            data = process.stdout.read() if process.stdout else b""
        if data:
            import io

            images.append(Image.open(io.BytesIO(data)).convert("RGB"))
    return images


def _band_scores(image: Image.Image) -> list[tuple[float, float]]:
    """(skin share, detail) for each band, computed off a small RGB frame."""
    import numpy as np

    pixels = np.asarray(image, dtype=np.float32)
    height = pixels.shape[0]
    red, green, blue = pixels[..., 0], pixels[..., 1], pixels[..., 2]
    luma = 0.299 * red + 0.587 * green + 0.114 * blue
    cb = 128 - 0.168736 * red - 0.331264 * green + 0.5 * blue
    cr = 128 + 0.5 * red - 0.418688 * green - 0.081312 * blue
    skin = (cb >= 77) & (cb <= 127) & (cr >= 133) & (cr <= 173) & (luma > 60)
    edges = np.abs(np.diff(luma, axis=1)).sum(axis=1) / max(1, luma.shape[1])
    scores = []
    for _, centre, _ in BANDS:
        half = max(1, int(height * 0.07))
        middle = int(height * centre)
        top, bottom = max(0, middle - half), min(height, middle + half)
        scores.append((float(skin[top:bottom].mean()), float(edges[top:bottom].mean()) / 255.0))
    return scores


def choose_caption_anchor(
    settings: Settings, source: str | Path, start: float, end: float,
) -> CaptionAnchor | None:
    """Pick the calmest band for captions in one shot; ``None`` when it cannot be analysed."""
    path = Path(source)
    if not path.is_file() or path.suffix.lower() != ".mp4":
        return None
    frames = _frames(settings, path, start, end, (180, 320))
    if not frames:
        return None
    try:
        import numpy  # noqa: F401
    except ImportError:
        return None
    totals = [0.0, 0.0, 0.0, 0.0]
    details = [0.0, 0.0, 0.0, 0.0]
    for frame in frames:
        for index, (skin, detail) in enumerate(_band_scores(frame)):
            totals[index] += skin
            details[index] += detail
    count = len(frames)
    scores = [
        (totals[index] / count) * 2.2 + (details[index] / count) * 0.6 + (BOTTOM_BIAS if index == 3 else 0.0)
        for index in range(len(BANDS))
    ]
    best = min(range(len(BANDS)), key=lambda index: scores[index])
    zone, _, transform_y = BANDS[best]
    return CaptionAnchor(zone, transform_y, totals[best] / count, details[best] / count)


@lru_cache(maxsize=2)
def _measurement_font(serif):
    path = font_path(serif)
    font = ImageFont.truetype(str(path), 128) if path.is_file() else None
    if font is not None:
        font.set_variation_by_axes([700])
    return font


def _caption_widths(texts: tuple[str, ...], em: float, serif: bool) -> list[float]:
    font = _measurement_font(serif)

    def text_width(text: str) -> float:
        if font is not None:
            return font.getlength(text) * em / 128
        return em * sum(1 if unicodedata.east_asian_width(c) in "WF" else 0.65 for c in text)

    return [text_width(t) for t in texts]


def _indented_centres(widths, footprints, available, em):
    """Indent visible left edges and centre the resulting group within its safe width."""
    step = min(.55 * em, max(0., available - max(footprints)) / max(1, len(widths) - 1))
    centres = [i * step + w / 2 for i, w in enumerate(widths)]
    lo = min(x - w / 2 for x, w in zip(centres, footprints))
    hi = max(x + w / 2 for x, w in zip(centres, footprints))
    return [x - (lo + hi) / 2 for x in centres]


def fixed_caption_slots(texts: tuple[str, ...], mode: str, width: int, height: int,
                        size: float, base_y: float, serif: bool, *, bottom_aligned: bool = False,
                        slanted: bool = False) -> list[tuple[float, float]]:
    """Measure the completed group once; return its centres in Jianying coordinates."""
    em = size * min(width, height) / 144
    widths = _caption_widths(texts, em, serif)
    gap = em * 0.55
    available = width * 0.88
    total = sum(widths) + gap * (len(texts) - 1)
    cy = (1 - base_y) * height / 2
    if mode == "blocks" and total <= available:
        left = (width - total) / 2
        y = min(height - em * 0.8, max(em * 0.8, cy))
        slots = []
        for w in widths:
            slots.append((round((2 * left + w) / width - 1, 6), round(1 - 2 * y / height, 6)))
            left += w + gap
        return slots
    heights = [max(1, math.ceil(w / available)) * em * 1.3 for w in widths]
    gap = em * 0.28
    span = sum(heights) + gap * (len(texts) - 1)
    if span > height * 0.9:
        return []
    top = cy - span + heights[-1] / 2 if bottom_aligned else cy - span / 2
    top = max(height * 0.05, min(top, height * 0.95 - span))
    slots = []
    shown = [min(w, available) for w in widths]
    centres = _indented_centres(shown, shown, available, em) if slanted else [0.] * len(texts)
    for dx, h in zip(centres, heights):
        slots.append((round(2 * dx / width, 6), round(1 - (2 * top + h) / height, 6)))
        top += h + gap
    return slots


def expressive_caption_slots(texts: tuple[str, ...], presentation: str, width: int, height: int,
                             size: float, base_y: float, serif: bool) -> list[tuple[float, float, float]]:
    """Give short on-camera points fixed positions, including their tilt clearance."""
    em = size * min(width, height) / 144
    widths = _caption_widths(texts, em, serif)
    if not 2 <= len(widths) <= 4 or any(w + em > width * .72 for w in widths):
        return []
    if presentation in MOTION_CAPTION_PRESENTATIONS:
        return _motion_caption_slots(widths, presentation, width, height, em, base_y)
    tilt = (0, -7, 6, -5)[:len(widths)] if presentation == "staggered" else (0,) * len(widths)
    heights = [1.70 * em + abs(math.sin(math.radians(angle))) * (w + .30 * em)
               for w, angle in zip(widths, tilt)]
    gap = .20 * em
    span = sum(heights) + gap * (len(widths) - 1)
    if span > height * .6:
        return []
    center = (1 - base_y) * height / 2
    top = max(height * .05, min(center - span / 2, height * .95 - span))
    if presentation == "staggered":
        offsets = (0, -.21, .19, -.14)
        slots = []
        bottom = top + span
        for i, (w, h, angle) in enumerate(zip(widths, heights, tilt)):
            x_limit = max(0, .90 - (w + .65 * em) / width)
            x = max(-x_limit, min(x_limit, offsets[i]))
            slots.append((x, 1 - (2 * bottom - h) / height, angle))
            bottom -= h + gap
        return slots
    left = (width - max(widths)) / 2
    slots = []
    for w, h in zip(widths, heights):
        slots.append(((2 * left + w) / width - 1, 1 - (2 * top + h) / height, 0))
        top += h + gap
    return slots


def _row_centres(widths: list[float], width: int, gap: float) -> list[float]:
    span = sum(widths) + gap * (len(widths) - 1)
    if span > width * .90:
        return []
    left = (width - span) / 2
    centres = []
    for size in widths:
        centres.append(left + size / 2)
        left += size + gap
    return centres


def _motion_caption_slots(widths, presentation, width, height, em, base_y):
    # Reserve room for the widest and tallest footprint during each entrance.
    count = len(widths)
    if count > 3 or (presentation in ("contrast", "diagonal") and count != 2) or (presentation in ("pyramid", "wings") and count != 3):
        return []
    tilt = {
        "fan": (-8, 8) if count == 2 else (-8, 0, 8),
        "stairs": (-4, 4) if count == 2 else (-4, 0, 4),
        "contrast": (0, 0),
        "pyramid": (0, -3, 3),
        "zigzag": (-6, 6, -5)[:count],
        "wings": (0, -14, 13),
        "diagonal": (-10, 9),
        "slant_stack": (-2, 2) if count == 2 else (-2, 0, 2),
        "rise_stack": (0, -11, 9)[:count],
    }[presentation]
    motion = MOTION_CAPTION_PRESENTATIONS[presentation]
    padding = [math.sin(math.radians(abs(angle) + motion.turn)) for angle in tilt]
    box_widths = [(w + .30 * em + 1.7 * em * allowance) * motion.peak_scale
                  for w, allowance in zip(widths, padding)]
    box_heights = [(1.7 * em + (w + .30 * em) * allowance) * motion.peak_scale
                   for w, allowance in zip(widths, padding)]
    xy = []
    if presentation in ("fan", "contrast"):
        centres = _row_centres(box_widths, width, (.45 if presentation == "fan" else .85) * em)
        if not centres:
            return []
        arc = (.18, -.18) if count == 2 else (.30, -.42, .30)
        xy = [(x, lift * em if presentation == "fan" else 0) for x, lift in zip(centres, arc)]
    elif presentation in ("pyramid", "wings"):
        centres = _row_centres(box_widths[1:], width, .55 * em)
        if not centres or box_widths[0] > width * .90:
            return []
        second_row = box_heights[0] + .28 * em + max(box_heights[1:]) / 2
        xy = [(width / 2, box_heights[0] / 2), *((x, second_row) for x in centres)]
        if presentation == "wings":
            xy = [(x, -y - (.45 * em if i == 2 else 0)) for i, (x, y) in enumerate(xy)]
    elif presentation == "rise_stack":
        bottom = 0
        for direction, w, h in zip((0, -1, 1), box_widths, box_heights):
            step = direction * min(.18 * width, max(0, (width * .90 - w) / 2))
            xy.append((width / 2 + step, bottom - h / 2))
            bottom -= h + .24 * em
    else:
        top = 0
        indent = _indented_centres(widths, box_widths, width * .90, em) if presentation == "slant_stack" else None
        for index, (w, h) in enumerate(zip(box_widths, box_heights)):
            offset = index - (count - 1) / 2 if presentation == "stairs" else (-1, 1, -1)[index] * 1.5
            if presentation == "diagonal":
                offset *= 1.35
            step = indent[index] if indent is not None else offset * min(.13 * width, .8 * em)
            if w + 2 * abs(step) > width * .90:
                return []
            xy.append((width / 2 + step, top + h / 2))
            top += h + .24 * em
    lo = min(y - h / 2 for (_, y), h in zip(xy, box_heights))
    travel = .72 * em if presentation == "rise_stack" else 0
    hi = max(y + h / 2 for (_, y), h in zip(xy, box_heights)) + travel
    if hi - lo > height * .6:
        return []
    centre = (1 - base_y) * height / 2 - (hi + lo) / 2
    shift = max(.05 * height - lo, min(centre, .95 * height - hi))
    return [(2 * x / width - 1, 1 - 2 * (y + shift) / height, angle)
            for (x, y), angle in zip(xy, tilt)]


def caption_transform_keyframes(presentation: str, rotation: float, slot: int, cue_duration_us: int) -> list[dict[str, Any]]:
    motion = MOTION_CAPTION_PRESENTATIONS[presentation]
    duration_us = min(motion.duration_us, cue_duration_us // 2)
    direction = -1 if rotation < 0 or (rotation == 0 and slot % 2 == 0) else 1
    settle_nudge = 0 if motion.peak_scale == 1 else direction * 1.25
    stages = ((0, motion.start_scale, rotation + direction * motion.turn),
              (duration_us * 2 // 3, motion.peak_scale, rotation - settle_nudge),
              (duration_us, 1, rotation))
    return [{"property": property_name, "time": at, "value": value}
            for at, scale, angle in stages
            for property_name, value in zip(CAPTION_TRANSFORM_PROPERTIES, (scale, scale, angle))]


def zone_anchor(zone: str) -> CaptionAnchor:
    for name, _, transform_y in BANDS:
        if name == zone:
            return CaptionAnchor(name, transform_y, 0.0, 0.0)
    raise ProductionError(f"caption.zone 支持 {'、'.join(name for name, _, _ in BANDS)}")
