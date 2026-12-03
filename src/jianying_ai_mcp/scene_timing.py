"""Keep scene footage's source range separate from its time on the edit."""
from __future__ import annotations

from .production_graphics import ProductionError


MIN_AUTO_SCENE_SPEED = .8


def read_scene_speed(value, label: str) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or not .1 <= value <= 100:
        raise ProductionError(f"{label} 需要为 0.1–100 的数值。0.8 表示放慢，1.25 表示加速。")
    return float(value)


def fit_source_duration(target_us: int, available_us: int, speed: float | None = None, *, allow_slowdown=True) -> int | None:
    """Trim at natural speed, or slow down enough to fit when the range is only slightly short."""
    if available_us < 1:
        return None
    if speed is not None:
        requested = target_us * speed
        return min(available_us, round(requested)) if .5 <= requested <= available_us + 1 else None
    if available_us >= target_us - 1:
        return min(available_us, target_us)
    if allow_slowdown and available_us >= round(target_us * MIN_AUTO_SCENE_SPEED):
        return available_us
    return None
