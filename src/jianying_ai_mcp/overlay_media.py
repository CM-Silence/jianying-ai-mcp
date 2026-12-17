"""Inspect the pixels of an inset before treating it as transparent."""
from __future__ import annotations

import subprocess
from pathlib import Path

import numpy as np
from PIL import Image

from .config import Settings
from .production_graphics import ProductionError


def alpha_decoder(info: dict) -> list[str]:
    codec = {"vp8": "libvpx", "vp9": "libvpx-vp9"}.get(info.get("video_codec"))
    return ["-c:v", codec] if codec and str(info.get("alpha_mode")) == "1" else []


def overlay_compositing(settings: Settings, path: Path, info: dict, *, start: float = 0,
                        duration: float | None = None) -> str:
    """Distinguish decoded alpha, black-backed light effects and opaque media."""
    size = 64
    if info["type"] == "image":
        with Image.open(path) as image:
            frames = np.asarray(image.convert("RGBA").resize((size, size), Image.Resampling.BOX))[None, ...]
    else:
        if not settings.ffmpeg_exe:
            raise ProductionError("检查动效透明度需要 FFmpeg")
        length = duration or info.get("video_duration") or info.get("duration")
        rate = min(24, 5 / length)
        result = subprocess.run([
            str(settings.ffmpeg_exe), "-hide_banner", "-nostdin", "-v", "error", "-protocol_whitelist", "file",
            "-ss", f"{start:.6f}", *alpha_decoder(info), "-i", str(path), "-map", "0:V:0", "-an",
            "-t", f"{length:.6f}", "-vf", f"fps={rate:.8f}:round=up,scale={size}:{size}:flags=area,format=rgba",
            "-threads:v", "1", "-frames:v", "5", "-f", "rawvideo", "pipe:1",
        ], capture_output=True, timeout=30)
        if result.returncode or not result.stdout:
            raise ProductionError(f"无法解码 {path.name} 验证动效的透明度")
        frames = np.frombuffer(result.stdout, dtype=np.uint8).reshape(-1, size, size, 4)
    alpha = frames[:, :, :, 3]
    if (alpha > 40).any() and ((alpha < 24).mean(axis=(1, 2)) >= .04).all():
        return "alpha"
    brightness = frames[:, :, :, :3].max(axis=3)
    border = np.concatenate([brightness[:, :4, :].reshape(len(frames), -1),
                             brightness[:, -4:, :].reshape(len(frames), -1),
                             brightness[:, :, :4].reshape(len(frames), -1),
                             brightness[:, :, -4:].reshape(len(frames), -1)], axis=1)
    if (brightness > 64).any() and ((border <= 12).mean(axis=1) >= .95).all():
        return "black_screen_candidate"
    return "opaque"
