"""Geometry and structural checks shared by the series planner and native timeline."""
from __future__ import annotations

from .production_graphics import ProductionError


# All rectangles are native 1080x1920 pixels. The two phases of each pair are inseparable.
RECTS = {"brief": (68, 264, 944, 530), "delivery": (68, 872, 944, 530),
         "workroom": (0, 0, 1080, 740), "workbench": (0, 0, 1080, 740),
         "palette": (70, 78, 250, 264), "detail_window": (252, 74, 576, 266),
         "detail_portrait": (80, 66, 280, 282)}
DETAILS = ("detail_window", "detail_portrait")
UPPER_BAND = (24., 50., 1056., 238.)
DIVISION_BAND = (24., 1438., 1056., 1650.)
# Approved at native 1080x1920. The standalone portrait renderer scales with canvas width.
PRESENTER_OUTLINE_PX = 24
PAIRS = {"division": ("brief", "delivery"), "setting": ("workroom", "workbench")}
MOVES = {"brief": "pin", "delivery": "join", "workroom": "open_room",
         "workbench": "shift_desk", "palette": "sample", **dict.fromkeys(DETAILS, "detail")}
FAMILY = {key: kind for kind, keys in PAIRS.items() for key in keys}
FAMILY.update(palette="palette", **dict.fromkeys(DETAILS, "detail_window"))


def rectangle(style):
    x, y, w, h = RECTS[style]
    return [x/1080, y/1920, w/1080, h/1920]


def sample_fits(at, count, chips):
    """Allow all the lifted chips to rest together before the closing fade."""
    flight_end = at + 2*(chips-1) + 8
    return at >= 10 and count - 8 - flight_end >= 24


def validate_groups(entries):
    """Reject a missing half, a speaker cut, an early return or a substituted time marker."""
    for i, (plan, scene) in enumerate(entries):
        style = scene.get("style")
        if "presenter_outline_px" in scene and (
                style not in ("workroom", "workbench", "cutout")
                or type(scene["presenter_outline_px"]) is not int
                or not 0 <= scene["presenter_outline_px"] <= 60):
            raise ProductionError("白边仅适用于独立人物层，原生画布宽度须在 0–60 像素内")
        if style not in RECTS:
            continue
        purpose = scene.get("purpose")
        if (not plan.get("continuous_framing") or scene.get("move") != MOVES[style]
                or (purpose not in ("detail", "change") if style in DETAILS else purpose != FAMILY[style])):
            raise ProductionError("分镜的说明用途和构图不匹配")
        if "caption_band" in scene and purpose != "setting":
            raise ProductionError("此构图不能更换主讲字幕位置")
        if "track_samples" in scene and (style != "palette" or scene["track_samples"] is not True):
            raise ProductionError("跟踪取样点只适用于实物配色")
        if "opening_focus" in scene and (style != "brief" or type(scene["opening_focus"]) not in (float, int)
                                         or not 0 <= scene["opening_focus"] <= 1):
            raise ProductionError("近景应从首项已核对的画幅内开始")
        if style == "palette":
            chips = scene.get("colors")
            samples = scene.get("samples")
            if (not isinstance(chips, list) or not 3 <= len(chips) <= 5 or not isinstance(samples, list)
                    or len(chips) != len(samples) or type(scene.get("sample_frame")) is not int
                    or not sample_fits(scene["sample_frame"], scene["frames"][1]-scene["frames"][0], len(chips))
                    or any(not isinstance(point, list) or len(point) != 2
                           or any(type(v) not in (int, float) or not 0 <= v <= 1 for v in point) for point in samples)
                    or any(not isinstance(c, list) or len(c) != 3 or
                           any(type(v) is not int or not 0 <= v <= 255 for v in c) for c in chips)):
                raise ProductionError("配色镜头缺实拍色样")
        if purpose not in PAIRS:
            continue
        first, second = PAIRS[purpose]
        start = i if style == first else i-1
        if not 0 <= start < len(entries)-1:
            raise ProductionError("连续分镜不能缺半段")
        (left, a), (right, b) = entries[start:start+2]
        if (left is not plan or right is not plan or (a.get("style"), b.get("style")) != (first, second)
                or a.get("presenter_outline_px") != b.get("presenter_outline_px")
                or a.get("frames", [None])[-1] != b.get("frames", [None])[0]):
            raise ProductionError("同一次讲解须有连续的两段画面和同一条主讲")
        marks = [(plan["topic"], plan["frames"][0])]
        marks.extend((m["topic"], m["frame"]) for m in plan.get("subtopics", []))
        marks.append((None, plan["frames"][1]))
        bounds = {k: (pos, end) for (k, pos), (_, end) in zip(marks, marks[1:])}
        labels = [a.get("label"), b.get("label")]
        x, mid = a["frames"]
        _, z = b["frames"]
        if not all(isinstance(t, str) and 2 <= len(t) <= 6 for t in labels) or labels[0] == labels[1]:
            raise ProductionError("连续分镜缺少两处已核对的原话")
        if purpose == "division":
            pair = next((t for t in plan["tags"] if t.get("kind") == "pair"
                         and [t["text"], t["second"]] == labels and mid < t["at"] < t["end"] == z), None)
            if (not pair or a["topic"] != b["topic"] or bounds.get(a["topic"]) != (x, z)
                    or min(mid-x, z-mid) < 45 or z-x > 210 or plan.get("role") != "claim"):
                raise ProductionError("分工对照须保留原话两项和完整判断")
        elif (bounds.get(a["topic"]) != (x, mid) or bounds.get(b["topic"]) != (mid, z)
              or not 66 <= z-mid <= 210 or not 96 <= mid-x <= 210
              or a.get("caption_band") != b.get("caption_band") or a.get("caption_band") not in (None, "above")
              or plan.get("parallel") != labels or plan.get("role") != "evidence"):
            raise ProductionError("工作场景必须覆盖两个相邻的完整条件")


def identify_inserts(plans, inserts):
    """Use the same visible composition for the planning and compilation spacing checks."""
    if not plans:
        return
    by_range = {(a, b): s for plan in plans for s in plan.get("illustrations", ())
                for a, b in [s["frames"]] if s.get("style") in RECTS}
    for row in inserts:
        scene = by_range.get((row["start_frame"], row["end_frame"]))
        if scene and (row.get("layout") or {}).get("rect") == rectangle(scene["style"]):
            row["speaker_scene"] = scene
