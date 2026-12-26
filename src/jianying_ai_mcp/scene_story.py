"""Physical picture layers for complete thoughts, assembled on the 30 fps speaker clock."""
from __future__ import annotations

from collections import defaultdict
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from .scene_continuity import DETAILS, UPPER_BAND
from .scene_fold import unfolding_layer
from .scene_frames import encode_layer, proxy_frames
from .scene_motion import _plate, _pose, _sheet
from .scene_swatches import sample_origins


def _us(frame):
    return round(frame*1_000_000/30)


def _still(clip, index):
    if Path(clip["source"]).suffix.lower() == ".png":
        with Image.open(clip["source"]) as im:
            return im.convert("RGB")
    with proxy_frames(clip, index) as read:
        return Image.fromarray(cv2.cvtColor(read(), cv2.COLOR_BGR2RGB))


def _table():
    """A quiet charcoal desk. Crop marks leave the lower subtitle band clear."""
    yy, xx = np.ogrid[:1920, :1080]
    shade = 42 - np.minimum(25, ((yy-580)/260)**2 + ((xx-320)/160)**2)
    paper = Image.fromarray(np.uint8(shade[..., None]+[2, 3, 5]))
    pen = ImageDraw.Draw(paper)
    for x in (38, 1042):
        for y in (228, 1432):
            dx, dy = 1 if x == 38 else -1, 1 if y == 228 else -1
            pen.line([(x+dx*40, y), (x, y), (x, y+dy*40)], fill="#A6A399", width=3)
    return paper.convert("RGBA")


def _card(folder, clip, name, poses):
    x, y, w, h = clip["panel_rect"]
    backing = _plate(folder, name, clip, (x+w/2, y+h/2), _sheet((w+18, h+18), "#FBF9EE", 8))
    for layer in (clip, backing):
        _pose(layer, poses)
    return backing


def _desk(folder, a, b, first, second, back, front):
    """The first example stays pinned as the second arrives. Neither label is invented."""
    x, mid = a["frames"]
    end = b["frames"][1]
    if a.get("design"):
        from .scene_designs import division
        sample = dict(first)
        if "opening_focus" in a:
            sample["panel_rect"] = [v*2 for v in first["panel_rect"]]
        still = _still(sample, mid-x-1).resize(tuple(first["panel_rect"][2:]), Image.Resampling.LANCZOS)
        return division(folder, a, first, second, still, back, front)
    stage = _plate(folder, "table", {**first, "duration": _us(end)-_us(x)}, (540, 960), _table())
    back["桌面"].append(stage)
    n = mid-x
    sample = dict(first)
    if "opening_focus" in a:
        sample["panel_rect"] = [v*2 for v in first["panel_rect"]]
        _, _, w, h = first["panel_rect"]
        # Retract the very same shot. A cut would incorrectly suggest a third task.
        def wide(f, z):
            return (f, z, (.5-a["opening_focus"])*(w*z-1080)/540, -first["clip"]["transform_y"], 0., 1.)

        z = 1920/h
        full = wide(n-23, z*1.025)
        raise_card = [wide(0, z*1.003), full]
        for f, t in ((n-19, .054), (n-15, .251), (n-10, .69), (n-6, .938), (n-1, 1.)):
            raise_card.append((f, 1+(full[1]-1)*(1-t), full[2]*(1-t), full[3]*(1-t), 0., 1.))
    else:
        raise_card = [(0, .98, -.035, -.355, -2., .86), (6, 1.042, 0, -.34, -.9, 1.),
                      (11, 1.03, 0, -.33, -.6, 1.), (n-16, 1.054, 0, -.31, -.4, 1.),
                      (n-10, 1.04, 0, -.189, -.32, 1.), (n-5, 1.006, 0, -.039, -.08, 1.),
                      (n-1, 1., 0, 0, 0., 1.)]
    back["任务纸"].append(_card(folder, first, "primary", raise_card))
    # Freeze only the completed sheet. The second task is live video on its own track.
    still = _still(sample, n-1)
    if "opening_focus" in a:
        still = still.resize((w, h), Image.Resampling.LANCZOS)
    pinned = _sheet((still.width+18, still.height+18), "#FBF9EE", 8)
    pinned.paste(still, (53, 53))
    front["留样"].append(_plate(folder, "pinned", second, (540, 529), pinned))
    incoming = [(0, .932, .12, -.04, 3.4, .76), (5, .988, .016, -.005, .65, 1.),
                (10, 1., 0, 0, 0., 1.), (end-mid-1, 1.013, 0, .004, -.25, 1.)]
    back["任务纸"].append(_card(folder, second, "secondary", incoming))


def _depth(folder, clip, *, cover_flats=False):
    """Extend the room underneath the presenter with a soft, colour-matched falloff."""
    x, y, w, h = clip["panel_rect"]
    sample = _still(clip, 0)
    env = sample.resize((36, 64), Image.Resampling.BILINEAR).resize((1080, 1920), Image.Resampling.BICUBIC)
    env = env.filter(ImageFilter.GaussianBlur(42))
    bottom = Image.blend(env, Image.new("RGB", env.size, "#1B1D25"), .59).convert("RGBA")
    # Enlarging a proscenium or lens otherwise pushes its lower edge through
    # the blur. Extend the wash under it without introducing another seam.
    n = round(h*.30)
    edge = bottom.crop((0, h-n, w, bottom.height if cover_flats else h))
    t = np.linspace(0., 1., n)
    alpha = Image.new("L", edge.size, 255)
    alpha.paste(Image.fromarray(np.uint8(255*t*t*(3-2*t))[:, None]).resize((w, n)))
    edge.putalpha(alpha)
    return (_plate(folder, "ambient", clip, (540, 960), bottom),
            _plate(folder, "falloff", clip, (540, h-n+edge.height/2), edge))


def _handoff(settings, folder, previous, last, current, base, falloff, scene=None):
    """A travelling edge changes the room, never the person's pose or speech."""
    w, h = current["panel_rect"][2:]
    source = np.array(_still(previous, last))
    # Match the outgoing native zoom (bottom anchored), including the desk wash.
    # Switching only the top rectangle would flash a sharp seam on the first frame.
    scale = next(k["value"] for k in reversed(previous["keyframes"]) if k["property"] == "uniform_scale")
    z = scale/previous["clip"]["scale_x"]
    view = cv2.warpAffine(source, np.float32([[z, 0, w*(1-z)/2], [0, z, h*(1-z)]]), (w, h))
    with Image.open(base["source"]) as raw, Image.open(falloff["source"]) as edge:
        desk = raw.convert("RGBA")
        desk.paste(Image.fromarray(view), (0, 0))
        desk.alpha_composite(edge, (0, falloff["panel_rect"][1]))
    source = np.ascontiguousarray(np.asarray(desk)[:, :, 2::-1])
    if scene and scene.get("transition"):
        from .scene_bridges import bridge_layer
        return bridge_layer(settings, folder, base, current["start"], source, scene["transition"])
    w, h = desk.size
    y, x = np.ogrid[:h, :w]
    dist = np.float32((x+.19*y)/(w+.19*h))
    path = folder / f'edge-{current["start"]}.mov'
    frames = 12

    def transition():
        for f in range(frames):
            t = f/(frames-1)
            k = (t*t*(3-2*t)*1.10-.05)
            a = np.clip((dist-k)*30, 0., 1.)
            yield np.dstack((source, np.uint8(255*a)))

    encode_layer(settings, path, (w, h), transition(), alpha=True)
    return {**base, "start": current["start"], "source": str(path), "source_start": 0,
            "duration": _us(frames), "source_duration": _us(frames)}


def _sample_cards(folder, clip, scene, front):
    n = scene["frames"][1]-scene["frames"][0]
    colors = scene["colors"]
    x, y, w, h = clip["panel_rect"]
    if scene.get("track_samples"):
        points = sample_origins(clip, scene)
        if not points:
            scene["fallback"] = "小窗色样与取样点未能连续对齐，只保留实物小窗"
            return
        scene["chip_origins"] = points
    else:
        # The 1.10 lock launched all chips from the original sample frame.
        points = [(u*w, v*h) for u, v in scene["samples"]]
    if scene.get("design"):
        from .scene_designs import palette
        return palette(folder, scene, clip, points, front)
    width = min(151, round(574/len(colors)))
    starts = []
    for i, (rgb, (u, v)) in enumerate(zip(colors, points, strict=True)):
        cx = 386 + (i+.5)*574/len(colors)
        cy = 203 + abs(i-(len(colors)-1)/2)*8
        card = _sheet((width, 189), "#FDFAF2", 6)
        pen = ImageDraw.Draw(card)
        pen.rounded_rectangle((51, 51, width+36, 198), radius=3, fill=tuple(rgb))
        pen.ellipse((width/2+39, 210, width/2+49, 220), fill="#615E56")
        chip = _plate(folder, f"shade-{i}", clip, (cx, cy), card)
        # Each card starts at its registered sample, once the live swatch book reaches that frame.
        dx, dy = (x+u-cx)/540, (cy-y-v)/960
        at = scene["sample_frame"]+i*2
        angle = (i-(len(colors)-1)/2)*3.1
        _pose(chip, [(0, .2, dx, dy, -7., 0.), (at, .2, dx, dy, -7., 0.),
                     (at+4, .76, .32*dx, dy*.35+.04, angle+3., .94),
                     (at+8, 1., 0, 0, angle, 1.), (n-8, 1., 0, 0, angle, 1.),
                     (n-1, .948, 0, -.014, angle, 0.)])
        starts.append(at)
        front[f"色票 {i+1}"].append(chip)
    scene["chip_starts"] = starts


def layers(settings, folder, rows, clips):
    back, front = defaultdict(list), defaultdict(list)
    shades = []
    for i, (row, clip) in enumerate(zip(rows, clips, strict=True)):
        scene = row.get("speaker_scene") or {}
        style = scene.get("style")
        if style == "brief":
            _desk(folder, scene, rows[i+1]["speaker_scene"], clip, clips[i+1], back, front)
        if style in ("workroom", "workbench"):
            base, falloff = _depth(folder, clip, cover_flats=bool(scene.get("design")))
            back["景深"].append(base)
            if scene.get("design"):
                from .scene_designs import setting
                setting(folder, scene, clip, back, front)
            if style == "workroom":
                if not scene.get("design"):
                    front["工作室展开"].append(unfolding_layer(settings, folder, clip, scene))
                if scene.get("caption_band") == "above":
                    stop = rows[i+1]["speaker_scene"]["frames"][1]
                    height = round(UPPER_BAND[3])
                    shade = Image.new("RGBA", (1080, height), "#11101A")
                    ramp = np.clip((height-np.arange(height))/113, 0., 1.)
                    shade.putalpha(Image.fromarray(np.uint8(156*ramp)[:, None]).resize(shade.size))
                    span = {**clip, "duration": _us(stop)-clip["start"]}
                    shades.append(_plate(folder, "shade", span, (540, height/2), shade))
            else:
                prev = rows[i-1]["speaker_scene"]
                last = prev["frames"][1]-prev["frames"][0]-1
                front["工位交接"].append(_handoff(settings, folder, clips[i-1], last, clip,
                                                     back["景深"][-2], front["过渡光"][-1], scene))
                if not scene.get("design"):
                    n = scene["frames"][1]-scene["frames"][0]
                    y = 1-clip["clip"]["transform_y"]
                    _pose(clip, [(0, 1.042, 0, .042*y, 0, 1.), (n-1, 1., 0, 0, 0, 1.)])
            front["过渡光"].append(falloff)
        if style == "palette" or style in DETAILS:
            if scene.get("design"):
                from .scene_designs import detail
                detail(folder, scene, clip, back, front)
            else:
                n = scene["frames"][1]-scene["frames"][0]
                poses = [(0, .91, -.06, .008, -3., .0), (6, 1., 0, 0, 0., 1.),
                         (n-8, 1., 0, 0, 0., 1.), (n-1, .946, -.018, .006, -1., 0.)]
                back["取样纸"].append(_card(folder, clip, "corner", poses))
            if style == "palette":
                _sample_cards(folder, clip, scene, front)
    # A legacy sample book may already have introduced some colour lanes.
    if "比色底座" in front:
        for name in [key for key in front if key.startswith("色票 ")]:
            front[name] = front.pop(name)
    # Later inserts can add new native flats. Keep the wash and full exposure above them.
    if "工位交接" in front and any(key.startswith("景片") for key in front):
        for name in ("过渡光", "工位交接"):
            front[name] = front.pop(name)
    # The shade spans both backgrounds including their travelling edge.
    if shades:
        front["字幕衬光"] = shades
    return [[("分镜"+name, segments) for name, segments in group.items()] for group in (back, front)]
