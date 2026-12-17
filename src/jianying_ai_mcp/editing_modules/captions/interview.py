from .theme import CaptionThemeModule
from .contrast import CAPTION_OUTLINE_WIDTH


MODULE = CaptionThemeModule(
    id="interview",
    summary="访谈字幕采用白字和清晰黑描边，可搭配关键词黄字。",
    parameters={
        "caption_theme": "interview",
        "caption_style": "可覆盖字号、字重和颜色等文字样式。",
        "caption_clip": "可覆盖字幕位置，transform_y 默认为 -0.43。",
        "caption_decoration": "可改用清晰黑阴影。字幕描边和阴影择一。",
    },
    examples=({"caption_theme": "interview"},),
    style={"size": 11.5, "color": [1, 1, 1], "bold": True},
    decoration={
        "border": {"color": [0, 0, 0], "alpha": .96, "width": CAPTION_OUTLINE_WIDTH},
    },
    position=-.43,
    inherit_background=False,
)
