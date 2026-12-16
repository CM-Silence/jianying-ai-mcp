"""Editable shot treatments for the native speaker pass. Times remain on the program clock."""
from __future__ import annotations

from .portrait_focus import NoPortraitDetected, portrait_layers, portrait_options
from .production_graphics import ProductionError


LAYOUTS = {"push": "full", "pull": "full", "stacked": "stacked", "cutout": "stacked", "window": "scene_window"}


def bind_scenes(plans, placements):
    """Match each approved action to exactly one already validated B-roll placement."""
    scenes = [(plan, s) for plan in plans or () for s in plan.get("illustrations", ())]
    if not scenes:
        return
    if len(scenes) != len(placements):
        raise ProductionError("口播分镜与补镜数量不符，请重新装配")
    topics, previous = set(), None
    for (plan, scene), row in zip(scenes, placements):
        a, b = row["start_frame"], row["end_frame"]
        first, last = plan["frames"]
        marks = [(first, plan["topic"]), *((m["frame"], m["topic"]) for m in plan.get("subtopics", []))]
        topic = next((key for start, key in reversed(marks) if start <= a), None)
        style = scene.get("style")
        focus = scene.get("focus")
        if (scene.get("frames") != [a, b] or not first <= a < b <= last or b-a < 30
                or any(a < start < b for start, _ in marks) or topic != scene.get("topic") or topic in topics
                or plan.get("frame_clock") != "floor" or style not in LAYOUTS or style == previous
                or LAYOUTS[style] != row["layout"].get("kind") or "native_size" in row
                or not isinstance(focus, list) or len(focus) != 2
                or any(type(v) not in (float, int) or not 0 <= v <= 1 for v in focus)):
            raise ProductionError("口播分镜的主题、时码或构图与补镜冲突，请重新装配")
        topics.add(topic)
        previous = style
        row["speaker_scene"] = dict(scene)


def cutout_layers(settings, speaker, scene, width, height, fps):
    """Use the exact source interval of the lower panel, never re-time or duplicate the voice."""
    options = portrait_options({"height": .614, "outline": .0075, "blur": .042})
    try:
        plate, foreground = portrait_layers(settings, speaker, width, height, fps, options)
    except (NoPortraitDetected, ProductionError, OSError, ImportError):
        scene.update(style="stacked", fallback="白边人物不可用，保留清晰实拍分屏，请复看人物和字幕")
        return None
    scene["temporal"] = foreground.pop("_temporal_review")
    animate(foreground, "foreground", fps)
    return plate, foreground


def animate(clip, style, fps):
    """Small single-direction moves. Lock a split's seam and the cutout's lower edge."""
    count = round(clip["duration"] * fps / 1e6)
    base = clip["clip"]
    scale, y = base["scale_x"], base["transform_y"]
    if style in ("push", "pull"):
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
        at = round(frame * 1e6 / fps)
        keys.append({"property": "uniform_scale", "time": at, "value": round(scale*z, 6)})
        if style in ("stacked", "cutout", "foreground", "window"):
            distance = {"foreground": 1+y, "window": .56}.get(style, 1-y)
            keys.append({"property": "position_y", "time": at, "value": round(y+distance*(z-1), 6)})
    clip["keyframes"] = keys
