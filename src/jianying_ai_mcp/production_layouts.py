from __future__ import annotations

from dataclasses import replace
from math import ceil, gcd
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw, ImageOps

from .caption_faces import _detect, video_range_frames
from .config import Settings
from .editing_modules.layouts import DEFAULT_LAYOUT_ID, InterviewLayout, read_interview_layout
from .editing_modules.layouts.common import Focus, Rect
from .media_prepare import run_ffmpeg
from .production_graphics import absolute_file


ALPHA_MOV = ("-c:v", "prores_ks", "-profile:v", "4444", "-pix_fmt", "yuva444p10le", "-alpha_bits", "8")


def fit_scene_split(layout: InterviewLayout, size: tuple[int, int], width: int, height: int, *, automatic: bool) -> InterviewLayout:
    """Fill the scene band, sizing it to the picture when the split is automatic."""
    if layout.kind != "stacked":
        return layout
    if not automatic:
        return replace(layout, top_fit="cover")
    gap = layout.bottom[1] - layout.top[3]
    source_width, source_height = size
    # The scene can adapt to its aspect ratio while leaving the larger band for the speaker and captions.
    scene_height = width * source_height / source_width - layout.feather // 2
    scene_height = 2 * round(min(.48 * (height - gap), max(.20 * (height - gap), scene_height)) / 2)
    split = scene_height if layout.main == "bottom" else height - gap - scene_height
    return replace(layout, top=(0, 0, width, split), bottom=(0, split + gap, width, height - split - gap),
                   top_fit="cover")


def overlap_panel(layout: InterviewLayout, rect: Rect) -> tuple[Rect, tuple[str, int] | None]:
    """Extend each picture halfway into the seam. Only the higher track uses the alpha ramp."""
    if not layout.feather or (layout.bottom_radius and rect == layout.bottom):
        return rect, None
    x, y, w, h = rect
    half = layout.feather // 2
    if y == 0:
        return (x, y, w, h + half), ("bottom", layout.feather)
    return (x, y - half, w, h + half), ("top", layout.feather)


def _edge_mask(width: int, height: int, edge: tuple[str, int]) -> Image.Image:
    side, length = edge
    ramp = [round(255 * (3 - 2 * t) * t * t) for t in (row / (length - 1) for row in range(length))]
    column = Image.new("L", (1, height), 255)
    start = 0 if side == "top" else height - length
    for row, opacity in enumerate(ramp if side == "top" else reversed(ramp), start):
        column.putpixel((0, row), opacity)
    return column.resize((width, height))


def draw_layout_background(path: Path, layout: InterviewLayout, width: int, height: int) -> None:
    if layout.background_image:
        source = absolute_file(layout.background_image, "圆角人脸框背景图")
        with Image.open(source) as still:
            image = ImageOps.fit(ImageOps.exif_transpose(still).convert("RGB"), (width, height), Image.Resampling.LANCZOS)
    else:
        image = Image.new("RGB", (width, height), layout.background)
    if layout.bottom_frame_color is not None:
        x, y, w, h = layout.bottom
        rim = max(2, round(min(width, height) * .004))
        frame = (x - rim, y - rim, x + w + rim, y + h + rim)
        if layout.bottom_radius:
            image.paste(layout.bottom_frame_color, frame, _rounded_mask(w + 2 * rim, h + 2 * rim, layout.bottom_radius + rim))
        else:
            image.paste(layout.bottom_frame_color, frame)
    image.save(path)


def _rounded_mask(width: int, height: int, radius: int) -> Image.Image:
    scale = 3
    mask = Image.new("L", (width * scale, height * scale))
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, mask.width - 1, mask.height - 1), radius * scale, fill=255)
    return mask.resize((width, height), Image.Resampling.LANCZOS)


def face_panel_crop(clip: dict[str, Any], rect: Rect) -> Rect | None:
    """Choose a stable head-and-shoulders crop across the speaker's source range."""
    boxes = []
    for _, frame in video_range_frames(clip, (.15, .50, .85)):
        if faces := _detect(frame):
            boxes.append(max(faces, key=lambda face: (face[2] - face[0]) * (face[3] - face[1])))
            height, width = frame.shape[:2]
    if not boxes:
        return None
    left, top = min(f[0] for f in boxes) * width, min(f[1] for f in boxes) * height
    right, bottom = max(f[2] for f in boxes) * width, max(f[3] for f in boxes) * height
    aspect = rect[2] / rect[3]
    crop_h = max(2, round(min(height, width / aspect, max((bottom - top) * 2.05, (right - left) * 1.4 / aspect))))
    crop_w = min(width, max(2, round(crop_h * aspect)))
    x = max(0, min(width - crop_w, round((left + right - crop_w) / 2)))
    y = max(0, min(height - crop_h, round((top + bottom - crop_h) / 2 + .18 * (bottom - top))))
    return x, y, crop_w, crop_h


def split_return_windows(shots, ranges, layouts, inserts, fps):
    """Find visible split-to-full edges, including the end of an inset scene within one take."""
    inserts = [row for row in inserts if "inset_rect" not in row]
    blocked = {span["end_frame"] for shot, span in zip(shots, ranges, strict=True)
               if shot.get("_skip_split_return") or shot.get("transition") or shot.get("portable_transition")}
    boundaries = sorted({0, *(s["end_frame"] for s in ranges),
                         *(row[key] for row in inserts for key in ("start_frame", "end_frame"))})
    spans = []
    base = insert = 0
    for first, last in zip(boundaries, boundaries[1:]):
        while ranges[base]["end_frame"] <= first:
            base += 1
        while insert < len(inserts) and inserts[insert]["end_frame"] <= first:
            insert += 1
        split = base in layouts and layouts[base][0].kind != "scene_window"
        if insert < len(inserts) and inserts[insert]["start_frame"] <= first:
            split = inserts[insert]["layout"]["kind"] in ("stacked", "interview_box")
        if spans and spans[-1][2] == split:
            spans[-1] = (spans[-1][0], last, split)
        else:
            spans.append((first, last, split))
    windows = []
    for (first, cut, split), (_, last, following_split) in zip(spans, spans[1:]):
        if split and not following_split and cut not in blocked:
            half = min(max(1, round(.15 * fps)), (cut - first) // 2, (last - cut) // 2)
            if half:
                windows.append((cut - half, cut, cut + half))
    return windows


def render_split_return(settings: Settings, folder: Path, width: int, height: int, fps: int, frames: int) -> Path:
    """Render one transparent dip for both the editable draft and its preview."""
    stem = f"split-return-{frames}"
    divisor = gcd(width, height)
    aspect = width // divisor, height // divisor
    factor = min(divisor, 2 * ceil(8 / min(aspect)))
    size = aspect[0] * factor, aspect[1] * factor
    for index in range(frames):
        p = 1 - abs(2 * index / (frames - 1) - 1) if frames > 2 else 1
        opacity = round(232 * p * p * (3 - 2 * p))
        Image.new("RGBA", size, (20, 20, 20, opacity)).save(folder / f"{stem}-{index:02d}.png")
    output = folder / f"{stem}.mov"
    run_ffmpeg(settings, ["-protocol_whitelist", "file", "-framerate", str(fps), "-i", str(folder / f"{stem}-%02d.png"),
                          "-an", *ALPHA_MOV, str(output)])
    for index in range(frames):
        (folder / f"{stem}-{index:02d}.png").unlink()
    return output


def prepare_layout_panel(
    settings: Settings, folder: Path, clip: dict[str, Any], is_photo: bool, rect: Rect, focus: Focus,
    *, name: str, width: int, height: int, fps: int, fit: str = "cover", background: str = "#000000",
    edge: tuple[str, int] | None = None, source_crop: Rect | None = None, corner_radius: int = 0,
) -> dict[str, Any]:
    """Fit one picture into its panel rectangle and place it on the canvas.

    ``cover`` crops to fill the panel, which suits footage. ``contain`` keeps the
    whole frame on the layout background, which suits designed graphics whose
    aspect differs from the panel.
    """
    x, y, w, h = rect
    source = Path(clip["source"])
    alpha = bool(edge or corner_radius)
    suffix = ".png" if is_photo else ".mov" if alpha else ".mp4"
    output = folder / f"{name}{suffix}"
    mask = _rounded_mask(w, h, corner_radius) if corner_radius else _edge_mask(w, h, edge) if edge else None
    if is_photo:
        with Image.open(source) as image:
            picture = ImageOps.exif_transpose(image).convert("RGB")
            if fit == "contain":
                picture = ImageOps.pad(picture, (w, h), Image.Resampling.LANCZOS, color=background, centering=focus)
            else:
                picture = ImageOps.fit(picture, (w, h), Image.Resampling.LANCZOS, centering=focus)
            if mask is not None:
                picture.putalpha(mask)
            picture.save(output)
    else:
        duration = clip["source_duration"] / 1_000_000
        # A non-frame-aligned source range still needs a proxy long enough for the editable speed ratio.
        frames = max(1, ceil((clip["source_duration"] - .5) * fps / 1_000_000))
        # Bake the container rotation before fitting. Pad a short final frame
        # so differing source/project frame rates cannot shorten the panel.
        cover = (
            f"scale={w}:{h}:force_original_aspect_ratio=increase:force_divisible_by=2,"
            f"crop={w}:{h}:(in_w-out_w)*{focus[0]}:(in_h-out_h)*{focus[1]}"
        )
        contain = f"scale={w}:{h}:force_original_aspect_ratio=decrease:force_divisible_by=2"
        placement = cover
        if fit == "contain":
            placement = (f"{contain},pad={w}:{h}:(ow-iw)*{focus[0]}:(oh-ih)*{focus[1]}:"
                         f"color=0x{background.lstrip('#')}")
        crop = ""
        if source_crop:
            sx, sy, sw, sh = source_crop
            crop = f"crop={sw}:{sh}:{sx}:{sy}:exact=1,"
        filters = (
            f"{crop}"
            r"scale=max(2\,trunc(iw*sar/2)*2):ih,setsar=1,"
            f"{placement},"
            f"fps={fps},tpad=stop_mode=clone:stop_duration={1 / fps:.8f}"
        )
        arguments = [
            "-protocol_whitelist", "file", "-ss", f'{clip["source_start"] / 1_000_000:.6f}',
            "-t", f"{duration:.6f}", "-i", str(source),
        ]
        if mask is not None:
            mask_file = folder / f"{name}-mask.png"
            mask.save(mask_file)
            arguments.extend(["-i", str(mask_file), "-filter_complex_threads", "1", "-filter_complex",
                              f"[0:V:0]{filters},format=yuv444p[panel];[panel][1:v]alphamerge[out]", "-map", "[out]"])
        else:
            arguments.extend(["-map", "0:V:0", "-vf", filters])
        arguments.extend(["-map", "0:a:0?", "-c:a", "aac", "-ar", "48000"] if clip["volume"] else ["-an"])
        encoding = ALPHA_MOV if alpha else ("-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p")
        run_ffmpeg(settings, [
            *arguments, "-frames:v", str(frames), "-sn", "-dn", *encoding,
            "-map_metadata", "-1", "-movflags", "+faststart", str(output),
        ])
    # Editor placement scales the aspect-fitted panel. OpenFilm instead uses
    # the exact pixel rectangle directly.
    scale = max(w / width, h / height)
    return {
        **clip, "source": str(output), "source_start": 0, "panel_rect": list(rect),
        **({"_overlay_alpha": True} if alpha else {}),
        "clip": {**(clip.get("clip") or {}), "scale_x": scale, "scale_y": scale,
                 "transform_x": (2 * x + w) / width - 1, "transform_y": 1 - (2 * y + h) / height},
    }
