"""Native motion for a photographed insert. All paper, guides and swatches are separate layers."""
from __future__ import annotations

from collections import defaultdict
from statistics import median

from PIL import Image, ImageDraw, ImageFilter

from .caption_faces import _sample
from .production_graphics import ProductionError
from .scene_aperture import ink_wipe, paper_motion
from .scene_fold import unfolding_layer
from .scene_product import example_layers, product_layers
from .scene_swatches import flight, placement


def _pose(clip, points):
    """(program frame, magnification, dx, dy, tilt, opacity) about the clip centre, on its source clock."""
    base = clip["clip"]
    rotate = any(p[4] for p in points)
    fade = any(p[5] != 1 for p in points)
    keys = []
    for frame, zoom, dx, dy, angle, opacity in points:
        time = clip["source_start"] + round(clip["source_duration"] * frame / round(clip["duration"]*30/1e6))
        pose = dict(uniform_scale=base["scale_x"]*zoom, position_x=base.get("transform_x", 0)+dx,
                    position_y=base.get("transform_y", 0)+dy)
        if rotate:
            pose["rotation"] = angle
        if fade:
            pose["alpha"] = opacity
        for prop, value in pose.items():
            keys.append({"property": prop, "time": time, "value": round(value, 6)})
    clip["keyframes"] = keys


def _plate(folder, name, base, center, image):
    """Place a transparent drawing at 1:1 resolution in the 1080 x 1920 speaker canvas."""
    path = folder / f"scene-{base['start']}-{name}.png"
    image.save(path)
    w, h = image.size
    x, y = center
    scale = max(w/1080, h/1920)
    return {"source": str(path), "volume": 0, "source_start": 0, "source_duration": base["duration"],
            "start": base["start"], "duration": base["duration"], "_overlay_alpha": True,
            "panel_rect": [round(x-w/2), round(y-h/2), w, h],
            "clip": {"scale_x": scale, "scale_y": scale, "transform_x": x/540-1, "transform_y": 1-y/960}}


def _sheet(size, color, radius=4):
    w, h = size
    layer = Image.new("RGBA", (w+88, h+88))
    draw = ImageDraw.Draw(layer)
    draw.rounded_rectangle((44, 55, w+44, h+55), radius, fill=(12, 14, 18, 97))
    layer = layer.filter(ImageFilter.GaussianBlur(14))
    ImageDraw.Draw(layer).rounded_rectangle((44, 44, w+43, h+43), radius, fill=color)
    return layer


def _register(folder, clip, count):
    """Brief, settling crop marks around a detail, above the caption line."""
    guide = Image.new("RGBA", (950, 800))
    draw = ImageDraw.Draw(guide)
    for x, u in ((10, 1), (940, -1)):
        for y, v in ((10, 1), (790, -1)):
            path = [(x+u*75, y), (x, y), (x, y+v*75)]
            draw.line(path, fill=(22, 19, 16, 80), width=12)
            draw.line(path, fill="#FFE082" if u == v else "#FFF9F0", width=7)
    frame = _plate(folder, "register", clip, (540, 872), guide)
    _pose(frame, [(0, 1.14, 0, 0, 0, 0), (4, 1.05, 0, 0, 0, .85), (11, 1., 0, 0, 0, .96),
                  (count//2, .995, 0, 0, 0, .96), (count-9, .99, 0, 0, 0, 0)])
    return frame


def _swatches(folder, clip, count, scene):
    """Flat samples travel in reading order, away from the moving sample book."""
    colors = scene["colors"]
    layout = None
    if "samples" in scene:
        layout = placement(clip, scene, count)
        if not layout:
            scene["fallback"] = "裁切后取色偏差或两侧无空间，保留色卡实拍"
            return
    for i, color in enumerate(colors):
        sheet = _sheet((126, 146), "#FFFCF4", 6)
        draw = ImageDraw.Draw(sheet)
        draw.rounded_rectangle((51, 51, 162, 160), radius=3, fill=tuple(color))
        draw.ellipse((98, 170, 110, 182), fill="#514F4C")
        if layout:
            center, poses = flight(layout[0], layout[1][i], i, count, len(colors))
            chip = _plate(folder, f"sample-{i}", clip, center, sheet)
            _pose(chip, poses)
            yield chip
            continue
        # Keep the earlier margin entrance for scripts locked without sample coordinates.
        chip = _plate(folder, f"sample-{i}", clip, (150, 254+i*151), sheet)
        t = int(count*.3)+i*3
        _pose(chip, [(0, .72, -.11, .03, -10., 0), (t, .72, -.11, .03, -10., 0),
                     (t+4, .95, -.015, .008, -2., .95), (t+8, 1., 0, 0, 0., 1.),
                     (count-10, 1., 0, 0, 0., 1.), (count-2, .96, -.025, 0, 0., 0)])
        yield chip


def _photo(folder, clip, count, scene):
    """Stagger the backing paper and print. Both remain below the live speaker's silhouette."""
    x, y, w, h = clip["panel_rect"]
    center = x+w/2, y+h/2
    poses = [(0, .83, .15, -.13, -7.2, .86), (5, .961, .039, -.036, -3.2, 1.),
             (13, 1., 0, 0, -1.45, 1.), (count-1, 1.02, -.01, -.012, 1.1, 1.)]
    if "entry" in scene:
        poses = [*paper_motion(scene), poses[-1]]
    _pose(clip, poses)
    paper = _plate(folder, "print", clip, center, _sheet((w+34, h+34), "#FFFCF2"))
    _pose(paper, poses)
    back = _plate(folder, "proof", clip, center, _sheet((w, h), "#F3C960"))
    _pose(back, [(0, .79, -.09, -.19, 6., .85), (6, .97, -.02, -.07, 5., 1.),
                 (16, 1., 0, -.032, 3.7, 1.), (count-1, 1., .008, -.016, -2.5, 1.)])
    return back, paper, poses


def _film(folder, clip, count):
    """A strip of live footage passes through the bottom of the frame during the recap."""
    x, y, w, h = clip["panel_rect"]
    strip = _sheet((w+44, h+86), "#232326", 18)
    draw = ImageDraw.Draw(strip)
    for j in range(18):
        xx = 64+j*(w-20)/17
        for yy in (56, h+99):
            draw.rounded_rectangle((xx, yy, xx+22, yy+15), radius=3,
                                   fill="#FADB77" if j == 0 else "#EEE6D4")
    sleeve = _plate(folder, "film", clip, (x+w/2, y+h/2), strip)
    roll_film(clip, sleeve, count)
    return sleeve


def roll_film(clip, sleeve, count):
    """Animate the plate and its frame together, even when the front plane exits early."""
    poses = [(0, .976, -.24, -.096, -2., .15), (5, .994, -.086, -.026, -1.15, .95),
             (12, 1., -.03, 0, -.55, 1.), (count-12, 1., .026, .004, .48, 1.),
             (count-5, .997, .109, -.021, 1., .92), (count-1, .985, .23, -.067, 1.7, .1)]
    for layer in (clip, sleeve):
        _pose(layer, poses)


def _relay(folder, clip, actor, scene):
    """Open a third panel on the preceding line. Its very next frame becomes the full-screen detail."""
    lead = scene["lead_frames"]
    a = scene["frames"][0]
    start = round((a-lead)*1e6/30)
    duration = clip["start"]-start
    if not actor or actor["start"]+actor["duration"] != clip["start"] or clip["source_start"] != duration:
        raise ProductionError("分镜接力需要连续的主讲和补镜源帧")
    samples = _sample(actor, speaker=True)
    heads = [max(boxes, key=lambda b: b[3]-b[1]) for _, _, boxes in samples if boxes]
    if heads:
        shift = min(.27, max(0., .758-median((b[0]+b[2])/2 for b in heads)))
    if not heads or len(heads) != len(samples) or any(l+shift < .542 or r+shift > .965 for l, _, r, _ in heads):
        scene["fallback"] = "侧移后人脸不在安全区，取消提前展开，保留原有分屏和近景"
        return None
    _, y, _, h = actor["panel_rect"]
    scale = h/1920
    x = 2*.492-1-scale
    y_center = 1-(y+h/2)/960
    t = a-lead-round(actor["start"]*30/1e6)
    actor["keyframes"] = [
        {"property": "position_x", "time": round(actor["source_duration"]*f/round(actor["duration"]*30/1e6)),
         "value": round(m*2*shift, 6)} for f, m in ((0, 0.), (t, 0.), (t+4, .22), (t+9, .78), (t+14, 1.))]
    panel = {**clip, "start": start, "duration": duration, "source_start": 0, "source_duration": duration}
    target = next(k["value"] for k in clip["keyframes"] if k["property"] == "uniform_scale")
    _pose(panel, [(0, scale, x-.984, y_center, 0, 1), (4, scale, x-.66, y_center, 0, 1),
                  (9, scale, x-.12, y_center, 0, 1), (14, scale, x, y_center, 0, 1),
                  (lead-14, scale, x, y_center, 0, 1),
                  (lead-10, scale+.064, x+.108, y_center*.84, 0, 1),
                  (lead-5, target-.074, x*.18, y_center*.19, 0, 1),
                  (lead-1, target, 0, 0, 0, 1)])
    divider = _plate(folder, "seam", panel, (.492*1080, y+h/2), Image.new("RGBA", (6, h), "#F7D562"))
    _pose(divider, [(0, 1., -.984, 0, 0, 0), (4, 1., -.66, 0, 0, 1), (9, 1., -.12, 0, 0, 1),
                    (14, 1., 0, 0, 0, 1), (lead-18, 1., 0, 0, 0, 1), (lead-14, 1., 0, 0, 0, 0)])
    return panel, divider


def motion_layers(settings, folder, rows, footage, actors):
    """Place printed elements behind moving media, marks above it and the cutout on top."""
    back, front, over = defaultdict(list), defaultdict(list), defaultdict(list)
    for i, (row, clip) in enumerate(zip(rows, footage, strict=True)):
        scene = row["speaker_scene"]
        move = scene.get("move")
        count = row["end_frame"]-row["start_frame"]
        if move == "alternatives":
            base, sample = example_layers(folder, clip, scene, _plate)
            back["示例底色"].append(base)
            front["商品示例"].append(sample)
        elif move == "register":
            front["取景"].append(_register(folder, clip, count))
        elif move == "unfold":
            front["折页"].append(unfolding_layer(settings, folder, clip, scene))
        elif move == "swatch":
            for i, chip in enumerate(_swatches(folder, clip, count, scene), 1):
                front[f"色票 {i}"].append(chip)
        elif move == "expand":
            actor = next((s for s in actors if s["start"]+s["duration"] == clip["start"]), None)
            layers = _relay(folder, clip, actor, scene)
            if layers:
                front["接力"].append(layers[0])
                front["接缝"].append(layers[1])
        elif move == "ink":
            following = rows[i+1]["speaker_scene"]
            if following["style"] == "cutout":
                over["笔触"].append(ink_wipe(settings, folder, clip, scene, following))
            else:
                scene["fallback"] = "后一镜未生成白边人物，取消物件接续，保留原切点"
        elif move == "print" and scene["style"] == "cutout":
            lower, upper, poses = _photo(folder, clip, count, scene)
            back["衬纸"].append(lower)
            back["相纸"].append(upper)
            if "product" in scene:
                for name, layer in product_layers(folder, clip, scene, poses, _plate, _pose):
                    front[name].append(layer)
        elif move in ("folio", "board"):
            back["胶片"].append(_film(folder, clip, count))
    return [[("分镜"+name, segments) for name, segments in layers.items()] for layers in (back, front, over)]
