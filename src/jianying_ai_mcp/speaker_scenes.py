"""Editable shot treatments for the native speaker pass. Times remain on the program clock."""
from __future__ import annotations

from .portrait_focus import NoPortraitDetected, portrait_layers, portrait_options
from .production_graphics import ProductionError
from .scene_aperture import TRACE, REVEAL
from .scene_product import EXAMPLE_RECT, valid_contours
from .scene_continuity import MOVES as GROUP_MOVES, RECTS, rectangle, validate_groups


LAYOUTS = {"push": "full", "pull": "full", "stacked": "stacked", "cutout": "stacked", "window": "scene_window",
           "match": "full", "example": "scene_window", **dict.fromkeys(RECTS, "scene_window")}
MOVES = {"push": {"register", "expand", "swatch"}, "pull": {"register", "expand", "swatch"},
         "stacked": {"unfold"}, "cutout": {"print"}, "window": {"folio", "board"}, "match": {"ink"},
         "example": {"alternatives"}, **{k: {v} for k, v in GROUP_MOVES.items()}}


def _valid_point(point):
    return (isinstance(point, list) and len(point) == 2
            and all(type(v) in (float, int) and 0 <= v <= 1 for v in point))


def bind_scenes(plans, placements):
    """Match each approved action to exactly one already validated B-roll placement."""
    scenes = [(plan, s) for plan in plans or () for s in plan.get("illustrations", ())]
    if not scenes:
        return
    if len(scenes) != len(placements):
        raise ProductionError("口播分镜与补镜数量不符，请重新装配")
    validate_groups(scenes)
    topics, previous = set(), None
    prior = prior_plan = None
    for (plan, scene), row in zip(scenes, placements):
        # All time-specific points, masks and subject bounds were reviewed on the upright source.
        # A late change of coordinate system would silently detach the artwork from the object.
        if (row.get("preprocessing") or {}).get("source_crop"):
            raise ProductionError("自动去黑边会改变已核对的分镜坐标，请复核素材，或改用原始主讲")
        a, b = row["start_frame"], row["end_frame"]
        first, last = plan["frames"]
        marks = [(first, plan["topic"]), *((m["frame"], m["topic"]) for m in plan.get("subtopics", []))]
        topic = next((key for start, key in reversed(marks) if start <= a), None)
        style = scene.get("style")
        focus = scene.get("focus")
        move = scene.get("move")
        if plan.get("continuous_framing"):
            if style in RECTS:
                if (row.get("speed") != 1 or row["layout"].get("rect") != rectangle(style)
                        or row["layout"].get("broll_focus") != focus):
                    raise ProductionError("连续分镜的速度、取景范围或位置被更改")
            elif (style not in ("push", "pull", "stacked", "example")
                    or scene.get("purpose") not in ("detail", "change", "alternatives")
                    or (scene["purpose"] == "alternatives") != (style == "example")
                    or (style != "example" and move is not None)):
                raise ProductionError("此口播只允许已核对的细节、变化或同款示例，不能替换为人物抠像或装饰动效")
            if scene["purpose"] == "change" and (
                    type(scene.get("change_at")) is not int or not 9 <= scene["change_at"] <= b-a-24):
                raise ProductionError("可见变化没有对齐讲解时码和前后读时")
        paired = (previous == "match" and move == "print" and prior_plan is plan and prior["frames"][1] == a
                  and prior.get("point") == scene.get("entry") and _valid_point(scene.get("target"))
                  and topic == prior["topic"])
        if (scene.get("frames") != [a, b] or not first <= a < b <= last or b-a < 30
                or any(a < start < b for start, _ in marks) or topic != scene.get("topic")
                or ((topic in topics or previous == "match" or "entry" in scene) and not paired
                    and not (style == "delivery" and previous == "brief"))
                or plan.get("frame_clock") != "floor" or style not in LAYOUTS or style == previous
                or LAYOUTS[style] != row["layout"].get("kind") or "native_size" in row
                or (move is not None and move not in MOVES[style])
                or (move == "unfold" and (b-a < 96 or row.get("speed") != 1
                                          or row["layout"].get("feather") or row["layout"].get("main", "bottom") != "bottom"))
                or (style == "match" and (move != "ink" or not _valid_point(scene.get("point"))
                                          or b-a < 51 or row["speed"] != 1))
                or not _valid_point(focus)):
            raise ProductionError("口播分镜的主题、时码或构图与补镜冲突，请重新装配")
        if style == "example":
            x, y, w, h = EXAMPLE_RECT
            labels = scene.get("labels")
            if (move != "alternatives" or "product" not in scene or not _valid_point(scene.get("target"))
                    or scene.get("caption_band") not in (None, "below")
                    or not isinstance(labels, list) or len(labels) != 2
                    or not all(isinstance(t, str) and 2 <= len(t) <= 24 for t in labels)
                    or row["layout"].get("rect") != [x/1080, y/1920, w/1080, h/1920]
                    or row["layout"].get("broll_focus") != focus):
                raise ProductionError("双选示例需要同一物品、构图和明确的两种呈现")
        if "product" in scene:
            product = scene["product"]
            if not isinstance(product, dict) or not (paired or style == "example"):
                raise ProductionError("单品展示需要连续且已核对的物件")
            hold, outline = product.get("at"), product.get("outline")
            holes = product.get("holes", [])
            if (type(hold) is not int or not 28 <= hold <= min(86, b-a-40)
                    or not isinstance(outline, list) or not 3 <= len(outline) <= 160
                    or not all(map(_valid_point, outline)) or row.get("speed") != 1
                    or not isinstance(holes, list) or len(holes) > 6
                    or any(not isinstance(ring, list) or not 3 <= len(ring) <= 160
                           or not all(map(_valid_point, ring)) for ring in holes)
                    or ((style == "example" or holes) and not valid_contours(outline, holes, scene["target"]))
                    or row.get("source_start") != product.get("source_start")):
                raise ProductionError("单品展示的原画面、轮廓或停留时长不符")
        if "event" in scene:
            event = scene["event"]
            if (style != "example" or not isinstance(event, dict) or event.get("action") not in ("pour", "press", "turn")
                    or type(event.get("at")) is not int or type(event.get("source_ms")) is not int
                    or not scene["product"]["at"]+6 <= event["at"] <= b-a-12
                    or abs((event["source_ms"]/1000-row["source_start"])*30-event["at"]) > .50002):
                raise ProductionError("实物动作未对应核准的源时刻")
        if move == "board" or "board" in scene:
            board = scene.get("board")
            if (move != "board" or not isinstance(board, dict) or type(board.get("at")) is not int
                    or not 24 <= board["at"] <= b-a-65 or not _valid_point(board.get("contact"))
                    or type(board.get("at_ms")) is not int or row.get("speed") != 1
                    or round((board["at_ms"]/1000-row["source_start"])*30) != board["at"]
                    or not isinstance(board.get("details"), list) or not 1 <= len(board["details"]) <= 2
                    or any(not isinstance(quad, list) or len(quad) != 4 or not all(map(_valid_point, quad))
                           for quad in [board.get("heading"), *board["details"]])):
                raise ProductionError("指示动作、纸面范围或可用时段与横向画面不符")
        if move == "expand":
            lead = scene.get("lead_frames")
            if (previous != "stacked" or prior["frames"][1] != a or prior_plan is not plan
                    or type(lead) is not int or not 42 <= lead <= 78 or a-lead-prior["frames"][0] < 36
                    or row["source_start"]*30 < lead-1e-5 or row["speed"] != 1):
                raise ProductionError("分镜接力需要相邻的子主题、同一段实拍和足够的连续源画面")
        if move == "swatch":
            colors = scene.get("colors")
            if (b-a < 51 or not isinstance(colors, list) or not 3 <= len(colors) <= 5
                    or any(not isinstance(c, list) or len(c) != 3 or
                           any(type(v) is not int or not 0 <= v <= 255 for v in c) for c in colors)):
                raise ProductionError("实物色票需要 3–5 个核对过的 RGB 取样")
            if "samples" in scene or "sample_frame" in scene:
                points, at = scene.get("samples"), scene.get("sample_frame")
                if (not isinstance(points, list) or len(points) != len(colors) or not all(map(_valid_point, points))
                        or type(at) is not int or not 10 <= at <= b-a-30):
                    raise ProductionError("取色位置必须落在本镜范围内，并留够时间展示")
        topics.add(topic)
        previous = style
        prior, prior_plan = scene, plan
        row["speaker_scene"] = dict(scene)
    if previous == "match":
        raise ProductionError("物件接续缺少后一段画面")


def cutout_layers(settings, speaker, scene, width, height, fps):
    """Use the exact source interval of the lower panel, never re-time or duplicate the voice."""
    options = portrait_options({"height": .614, "outline": .0075, "blur": .042})
    if "presenter_outline_px" in scene:
        options.update(outline=scene["presenter_outline_px"]/1080, smooth_outline=True)
    else:
        options["smooth_outline"] = False  # Pre-1.13 frozen series scripts.
    try:
        plate, foreground = portrait_layers(settings, speaker, width, height, fps, options)
    except (NoPortraitDetected, ProductionError, OSError, ImportError):
        scene.update(style="stacked", fallback="白边人物不可用，保留清晰实拍分屏，请复看人物和字幕")
        return None
    scene["temporal"] = foreground.pop("_temporal_review")
    animate(foreground, "foreground", fps)
    if "entry" in scene:
        frames = round(foreground["duration"]*fps/1e6)
        foreground["keyframes"].extend(
            {"property": "alpha", "time": round(foreground["source_duration"]*t/frames), "value": value}
            for t, value in ((0, 0), (8, 0), (REVEAL-1, 1)))
    return plate, foreground


def animate(clip, style, fps):
    """Small single-direction moves. Lock a split's seam and the cutout's lower edge."""
    count = round(clip["duration"] * fps / 1e6)
    base = clip["clip"]
    scale, y = base["scale_x"], base["transform_y"]
    if style == "match":
        values = [(0, 1.06), (count//2, 1.018), (count-TRACE, 1.), (count-1, 1.)]
    elif style in ("push", "pull"):
        values = [(0, 1.), (round(count*.38), 1.032), (count-1, 1.054)]
        if style == "pull":
            values = [(f, 2.054-z) for f, z in values]
    elif style == "window":
        values = [(0, .949), (4, .985), (9, 1.), (count-1, 1.)]
    elif style == "foreground":
        values = [(0, .962), (4, .991), (9, 1.), (count-1, 1.)]
    else:
        values = [(0, 1.042), (7, 1.015), (16, 1.008), (count-1, 1.)]
    keys = []
    for frame, z in values:
        at = clip.get("source_start", 0) + round(frame * 1e6 / fps)
        keys.append({"property": "uniform_scale", "time": at, "value": round(scale*z, 6)})
        if style in ("stacked", "cutout", "foreground", "window"):
            distance = {"foreground": 1+y, "window": .56}.get(style, 1-y)
            keys.append({"property": "position_y", "time": at, "value": round(y+distance*(z-1), 6)})
    clip["keyframes"] = keys
