"""Keep a visible black edge on dialogue glyphs in both draft and preview styles."""

from typing import Any


CAPTION_OUTLINE_WIDTH = 50  # Jianying width 50 maps to 0.10 em in the portable renderer.


def _black_ink(effect: dict) -> bool:
    color = effect.get("color", [0, 0, 0])
    return color in ([0, 0, 0], (0, 0, 0)) and float(effect.get("alpha", 1)) >= 0.5


def with_caption_contrast(item: dict[str, Any]) -> dict[str, Any]:
    result = item.copy()
    border = result.pop("border", None) or {}
    shadow = result.pop("shadow", None) or {}
    if not _black_ink(border) or not border:
        if shadow and _black_ink(shadow) and (float(shadow.get("distance", 5)) >= 1
                                             or float(shadow.get("diffuse", 15)) >= 2):
            result["shadow"] = shadow
            return result
    if not _black_ink(border):
        border = {}
    result["border"] = {**border, "color": [0, 0, 0], "alpha": max(0.96, float(border.get("alpha", 1))),
                        "width": max(CAPTION_OUTLINE_WIDTH, float(border.get("width", 0)))}
    return result
