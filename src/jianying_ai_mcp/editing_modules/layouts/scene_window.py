"""A sharp scene rectangle above a full-canvas camera plate."""
from .. import EditingModule
from ...production_graphics import ProductionError
from .common import LayoutDefinition, read_split_layout


def window_bounds(raw, label):
    """Return canvas bounds shared by caption avoidance and the actual panel."""
    rect = raw.get("rect", [.12, .08, .76, .32])
    if (not isinstance(rect, list) or len(rect) != 4
            or any(type(v) not in (int, float) or not 0 <= v <= 1 for v in rect)):
        raise ProductionError(f"{label}.rect 需要画布比例 [左,上,宽,高]")
    x, y, w, h = rect
    if x + w > 1.000001 or y + h > 1.000001:
        raise ProductionError(f"{label}.rect 超出画布")
    if w <= 0 or h <= 0:
        raise ProductionError(f"{label}.rect 需要至少 2×2 像素")
    return [x, y, min(1., x + w), min(1., y + h)]


def _resolve(raw, width, height, label):
    if set(raw) - {"kind", "top", "rect", "main"} or raw.get("main", "bottom") != "bottom":
        raise ProductionError(f"{label} 的 scene_window 支持 top、rect；主镜保持全屏")
    left, top, right, bottom = (2 * round(v * n / 2) for v, n in
                                zip(window_bounds(raw, label), (width, height, width, height), strict=True))
    if right <= left or bottom <= top:
        raise ProductionError(f"{label}.rect 需要至少 2×2 像素")
    return read_split_layout({k: v for k, v in raw.items() if k != "rect"}, width, height, label,
                             default_top_fraction=.5, default_background="#000000",
                             rectangles=lambda *_: ((left, top, right - left, bottom - top), (0, 0, width, height)))


LAYOUT = LayoutDefinition(EditingModule(
    id="scene_window", summary="主镜占满背景，单块清晰场景按指定画框摆放。",
    parameters={"shots[].layout.top.source": "场景文件路径", "shots[].layout.rect": "左、上、宽、高的画布比例"},
    examples=({"shots": [{"layout": {"kind": "scene_window", "top": {"source": "D:/素材/工作室.mp4"}}}]},),
), _resolve)
