from dataclasses import replace
from pathlib import Path

from ...production_graphics import ProductionError
from .. import EditingModule
from .common import InterviewLayout, LayoutDefinition, Rect, read_split_layout, split_parameters


ID = "rounded_face_box"
TOP_FRACTION = .32
BACKGROUND = "#E9DFCC"
STILL_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp", ".bmp"}


def _rectangles(width: int, height: int, split: int) -> tuple[Rect, Rect]:
    box_width = max(2, 2 * round(width * .64 / 2))
    box_top = min(height - 4, 2 * round((split + height * .19) / 2))
    box_bottom = max(box_top + 2, 2 * round(height * .92 / 2))
    return (0, 0, width, split), ((width - box_width) // 2, box_top, box_width, box_bottom - box_top)


def _resolve(raw: dict, width: int, height: int, label: str) -> InterviewLayout:
    if raw.get("main", "bottom") != "bottom":
        raise ProductionError(f"{label} 的圆角人脸框固定在下方")
    background = raw.get("background_image")
    if not isinstance(background, str) or Path(background).suffix.lower() not in STILL_SUFFIXES:
        raise ProductionError(f"{label}.background_image 需要一张静态背景图（JPG、PNG、WebP 或 BMP）")
    layout = read_split_layout(
        {key: value for key, value in raw.items() if key != "background_image"}, width, height, label,
        default_top_fraction=TOP_FRACTION, default_background=BACKGROUND,
        rectangles=_rectangles, bottom_frame_color="#F4DF86",
    )
    return replace(layout, background_image=background, bottom_radius=max(1, round(min(layout.bottom[2:]) * .075)),
                   feather=4 * max(1, round(height * .045 / 4)))


LAYOUT = LayoutDefinition(
    module=EditingModule(
        id=ID,
        summary="上方播放场景动画，下方静态背景上放有圆角描边的人脸框，字幕置于中间留白。",
        parameters={
            **{key: value for key, value in split_parameters(ID, TOP_FRACTION, BACKGROUND).items()
               if key != "shots[].layout.main"},
            "shots[].layout.top.source": "必填。上方场景视频或已渲染的动画，本地绝对路径。",
            "shots[].layout.background_image": "必填。铺在场景和圆角人脸框下方的本地静态图。",
            "shots[].layout.bottom_focus": "选填。手动指定下方裁切重心。省略时从主讲源视频抽帧并居中裁切人脸。",
        },
        examples=({"shots": [{"source": "D:/素材/主讲.mp4", "layout": {
            "kind": ID, "top": {"source": "D:/素材/场景动画.mp4"}, "background_image": "D:/素材/底图.png",
        }}]},),
    ),
    resolve=_resolve,
)
