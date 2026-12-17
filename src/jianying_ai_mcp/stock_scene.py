"""Detect stable paired black mattes in the selected span of a stock scene."""
from __future__ import annotations

import re
import subprocess

from .config import Settings
from .editing_modules.layouts.common import Rect
from .media_info import parse_media_info


def _paired_margins(samples: list[tuple[int, int]], size: int) -> tuple[int, int]:
    leading, trailing = zip(*samples)
    minimum = max(2, round(size * .008))
    if min(*leading, *trailing) < minimum:
        return 0, 0
    if max(leading) - min(leading) > 2 or max(trailing) - min(trailing) > 2:
        return 0, 0
    a, b = max(leading), max(trailing)
    if abs(a - b) > max(2, round(size * .012)) or a + b >= size // 2:
        return 0, 0
    return a, b


def stock_scene_crop(settings: Settings, clip: dict, info: dict | None = None) -> Rect | None:
    """Crop only stable opposing edges. Keep dark scenes and unreliable samples intact."""
    if not settings.ffmpeg_exe:
        return None
    source = clip["source"]
    if info is None:
        info = parse_media_info(settings, source)["media_info"]
    if info["type"] != "video":
        return None
    width, height = info["display_width"], info["display_height"]
    duration = clip["source_duration"] / 1_000_000
    rate = min(12, 6 / duration)
    try:
        result = subprocess.run([
            str(settings.ffmpeg_exe), "-hide_banner", "-nostdin", "-loglevel", "info", "-protocol_whitelist", "file",
            "-ss", f'{clip["source_start"] / 1_000_000:.6f}', "-i", source, "-map", "0:V:0", "-an",
            "-t", f"{duration:.6f}", "-vf", f"fps={rate:.8f},cropdetect=limit=20:round=2:reset=1:skip=0",
            "-frames:v", "6", "-f", "null", "-",
        ], capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode:
        return None
    crops = [tuple(map(int, values)) for values in re.findall(r"\bcrop=(\d+):(\d+):(\d+):(\d+)\b", result.stderr)]
    if len(crops) < 3 or any(not (width // 2 < w <= width - x and height // 2 < h <= height - y)
                             for w, h, x, y in crops):
        return None
    left, right = _paired_margins([(x, width - x - w) for w, _, x, _ in crops], width)
    top, bottom = _paired_margins([(y, height - y - h) for _, h, _, y in crops], height)
    if not any((left, right, top, bottom)):
        return None
    # The even crop is compatible with the yuv420p panel encoder.
    crop_width, crop_height = width - left - right, height - top - bottom
    return left, top, crop_width - crop_width % 2, crop_height - crop_height % 2
