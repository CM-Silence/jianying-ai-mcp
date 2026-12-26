"""Developer preview of the actual speaker libraries, with synthetic calibration artwork.

Run python examples/series/motion_atlas.py DEST from the installed repository.
The target must be new. This does not create a production draft or access stock.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
import json
from pathlib import Path
from tempfile import TemporaryDirectory

import cv2
import numpy as np
from PIL import Image, ImageDraw

from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.scene_accents import ACCENTS
from jianying_ai_mcp.scene_bridges import accent_frames
from jianying_ai_mcp.scene_continuity import RECTS
from jianying_ai_mcp.scene_designs import DESIGNS
from jianying_ai_mcp.scene_director import catalogue, companion_styles
from jianying_ai_mcp.scene_frames import encode_layer
from jianying_ai_mcp.scene_ribbons import RIBBON_KEYS, ribbon_frames
from jianying_ai_mcp.scene_story import layers
from jianying_ai_mcp.scene_transitions import TRANSITIONS, render_transition


SWATCHES = [(232, 164, 110), (185, 82, 63), (126, 142, 115), (46, 94, 109), (63, 65, 86)]
NAMES = {"transition": "转场", "accent": "题签特效", "design": "分镜"}
LOOKS = {"press": "纸面印刷", "optical": "光学影像", "stage": "空间舞台", "workshop": "精密工坊"}
FAMILIES = {"camera": "镜头", "glass": "玻璃", "paper": "纸张", "architecture": "建筑",
            "organic": "有机形状", "mechanism": "机械", "darkroom": "暗房", "editorial": "版式",
            "pen": "笔触", "frame": "取景", "route": "路径", "signal": "信号", "action": "动作",
            "voice": "引语", "measure": "测量", "print": "印刷", "stage": "舞台", "light": "光影",
            "film": "胶片", "ink": "水墨"}


def studio(size, dusk=False, samples=False):
    """Abstract, contrasting workrooms make movement and scale visible."""
    w, h = size
    sky, trim, glow, table, flower = (
        ("#323C5D", "#2A3041", "#ED9476", "#9D6969", "#F3C57D") if dusk else
        ("#77B4B6", "#1D414F", "#FFE1AC", "#AB7156", "#CB593B"))
    im = Image.new("RGB", (1000, 1000), sky)
    d = ImageDraw.Draw(im)
    for y in range(0, 800, 20):
        d.line((0, y, 1000, y), fill=trim)
    d.ellipse((570, 115, 850, 395), glow)
    d.polygon([(0, 550), (0, 427), (243, 284), (401, 393), (591, 305), (1000, 498), (1000, 813),
               (0, 785)], "#52717D" if dusk else "#527E79")
    d.polygon([(0, 736), (0, 590), (360, 419), (571, 542), (924, 351), (1000, 397), (1000, 779)], trim)
    for x in (64, 368, 931):
        d.rectangle((x, 0, x+18, 775), trim)
    d.rectangle((0, 753, 1000, 1000), table)
    for x in range(105, 345, 47):
        d.rounded_rectangle((x, 657+(x%58), x+41, 789), 6, fill=glow if x % 2 else flower)
    d.rounded_rectangle((455, 696, 600, 830), radius=32, fill=glow)
    d.ellipse((461, 684, 594, 714), "#603D2D", outline=glow, width=8)
    d.ellipse((763, 642, 909, 844), sky)
    for a, b in ((719, 409), (780, 510), (890, 455)):
        d.line((838, 681, a, b), glow, 6)
        d.ellipse((a-34, b-36, a+33, b+28), flower)
    if samples:
        for i, colour in enumerate(SWATCHES):
            d.rectangle((155, 178+i*113, 825, 287+i*113), colour)
    if dusk:
        im = im.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
    return im.resize((w, h), Image.Resampling.LANCZOS)


def blend(background, foreground):
    a = foreground[:, :, 3:4].astype(np.float32)/255
    return np.rint(background*(1-a)+foreground[:, :, :3]*a).astype(np.uint8)


def transition(key):
    """Show a full exposure followed, where applicable, by the real live-edge variant."""
    size = 360, 640
    a, b = [np.ascontiguousarray(np.asarray(studio(size, d))[:, :, ::-1]) for d in (False, True)]
    count = TRANSITIONS[key]["frames"]
    for _ in range(12):
        yield a
    for i in range(count):
        yield blend(b, render_transition(key, a, i/(count-1)))
    for _ in range(15):
        yield b
    if key in RIBBON_KEYS:
        at = round((count-1)*TRANSITIONS[key]["impact"])
        for i, frame in enumerate(ribbon_frames(key, size)):
            yield blend(b if i < at else a, frame)
        for _ in range(14):
            yield a


def title(key):
    """Type is a guide only. Actual captions stay native and editable."""
    bg = cv2.GaussianBlur(np.asarray(studio((720, 320)))[:, :, ::-1], (0, 0), 12)
    for plate in accent_frames(key, (664, 164), 54):
        img = bg.copy()
        img[78:242, 28:692] = blend(img[78:242, 28:692], plate)
        label = "A    /    B" if "pair" in ACCENTS[key]["roles"] else "01   /   03"
        dim, _ = cv2.getTextSize(label, cv2.FONT_HERSHEY_DUPLEX, 2, 3)
        for colour, stroke in (((27, 28, 30), 8), ((180, 242, 250), 3)):
            cv2.putText(img, label, (360-dim[0]//2, 160+dim[1]//2), cv2.FONT_HERSHEY_DUPLEX, 2,
                        colour, stroke, cv2.LINE_AA)
        yield img


def native(folder, key):
    role = DESIGNS[key]["roles"][0]
    styles = {"division": ["brief", "delivery"], "setting": ["workroom"], "detail": ["detail_window"],
              "palette": ["palette"]}[role]
    rows, clips = [], []
    for i, style in enumerate(styles):
        x, y, w, h = RECTS[style]
        scale = max(w/1080, h/1920)
        first, end = i*60, (i+1)*60 if role == "division" else 84
        scene = {"style": style, "design": key, "frames": [first, end]}
        path = folder/(style+".png")
        if role == "palette":
            scene.update(samples=[[.32, .23+j*.113] for j in range(5)], colors=SWATCHES, sample_frame=13)
        studio((w, h), bool(i), role == "palette").save(path)
        frames = (end-first)*1_000_000//30
        clips.append(dict(source=str(path), start=first*1_000_000//30, source_start=0,
                          source_duration=frames, duration=frames, panel_rect=[x, y, w, h],
                          clip=dict(transform_x=(x+w/2)/540-1, transform_y=1-(y+h/2)/960,
                                    scale_x=scale, scale_y=scale)))
        rows.append({"speaker_scene": scene})
    back, front = layers(None, folder, rows, clips)
    return role, end, [clip for _, cuts in [*back, ("live", clips), *front] for clip in cuts]


def _surface(clip):
    with Image.open(clip["source"]) as src:
        _, _, w, h = clip["panel_rect"]
        rgba = src.convert("RGBA").resize((max(1, round(w*.5)), max(1, round(h*.5))), Image.Resampling.LANCZOS)
    keys = defaultdict(list)
    for key in clip.get("keyframes", ()):
        keys[key["property"]].append((key["time"], key["value"]))
    base = clip["clip"]
    props = dict(uniform_scale=base["scale_x"], position_x=base["transform_x"], position_y=base["transform_y"],
                 rotation=0., alpha=1.)
    img = cv2.cvtColor(np.asarray(rgba), cv2.COLOR_RGBA2BGRA)
    return clip, img, props, {k: tuple(zip(*points)) for k, points in keys.items()}


def board(folder, key):
    """Read the native motion paths at 30 fps. The figure marks reserved presenter space."""
    role, count, clips = native(folder, key)
    surfaces = [_surface(clip) for clip in clips]
    base = np.asarray(studio((360, 640), True))[:, :, ::-1]
    bg = cv2.GaussianBlur(base, (0, 0), 23)
    for f in range(count):
        img = bg.copy()
        for clip, pic, defaults, keys in surfaces:
            delta = round(f*1e6/30) - clip["start"]
            if not 0 <= delta < clip["duration"]:
                continue
            t = clip["source_start"] + delta*clip["source_duration"]/clip["duration"]
            p = {**defaults, **{name: np.interp(t, *values) for name, values in keys.items()}}
            cx, cy = (1+p["position_x"])*180, (1-p["position_y"])*320
            z = (2/3)*p["uniform_scale"]/defaults["uniform_scale"]
            rh, rw = pic.shape[:2]
            matrix = cv2.getRotationMatrix2D((rw/2, rh/2), -p["rotation"], z)
            matrix[:, 2] += [cx-rw/2, cy-rh/2]
            item = cv2.warpAffine(pic, matrix, (360, 640))
            if p["alpha"] < 1:
                item[:, :, 3] = np.uint8(item[:, :, 3] * p["alpha"])
            img = blend(img, item)
        if role != "division":
            for radius, colour in ((8, (239, 239, 239)), (0, (70, 60, 43))):
                cv2.circle(img, (180, 258), 57+radius, colour, -1, cv2.LINE_AA)
                cv2.ellipse(img, (180, 553), (132+radius, 223+radius), 0, 0, 360, colour, -1, cv2.LINE_AA)
                cv2.rectangle(img, (151-radius, 288), (209+radius, 365), colour, -1)
            cv2.putText(img, "A", (155, 478), cv2.FONT_HERSHEY_DUPLEX, 2.6, (211, 199, 174), 3, cv2.LINE_AA)
        yield img


def render(settings, path, item):
    b, k = item["bank"], item["id"]
    with TemporaryDirectory(dir=path) as tmp:
        if b == "transition":
            frames, poster = transition(k), 12+round((item["frames"]-1)*.48)
        elif b == "accent":
            frames, poster = title(k), 18
        else:
            frames = board(Path(tmp), k)
            poster = {"setting": 11, "division": 64, "palette": 28, "detail": 9}[item["roles"][0]]

        def record():
            for n, frame in enumerate(frames):
                if n == poster:
                    cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tofile(str(path/(b+"-"+k+".jpg")))
                yield frame
        encode_layer(settings, path/(b+"-"+k+".mp4"), (720, 320) if b == "accent" else (360, 640), record())


def index(dest):
    records = catalogue()
    for item in records:
        if item["bank"] != "design":
            item["compatible"] = {d: s for d in DESIGNS if (s := companion_styles(d, item["bank"], item["id"]))}
        item["ribbon"] = item["bank"] == "transition" and item["id"] in RIBBON_KEYS
        item.update(type=NAMES[item["bank"]], group=FAMILIES[item["family"]], looks=[LOOKS[k] for k in item["styles"]])
    data = json.dumps({"items": records, "looks": LOOKS, "types": NAMES}, ensure_ascii=False)
    page = Path(__file__).with_name("motion_atlas.html").read_text(encoding="utf8")
    (dest/"index.html").write_text(page.replace("/* CATALOG */null", data.replace("</", "<\\/")), encoding="utf8")


def build(dest, settings):
    dest.mkdir(parents=True)
    for n, item in enumerate(catalogue(), 1):
        print(n, item["bank"], item["id"], flush=True)
        render(settings, dest, item)
    index(dest)


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description="只用合成标尺图生成可离线查看的动效目录")
    ap.add_argument("dest", type=Path)
    args = ap.parse_args()
    build(args.dest.resolve(), Settings.from_env())
