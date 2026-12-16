"""Reveal a new action through the shared object. Only the short moving matte is precomposed."""
from __future__ import annotations

import math
import subprocess
from tempfile import TemporaryFile

import cv2
import numpy as np

from .portrait_focus import _pipe
from .production_graphics import ProductionError
from .production_layouts import ALPHA_MOV


TRACE, REVEAL = 16, 18
WIDTH, HEIGHT = 1080, 1920
PRINT_RECT = 60, 94, 960, 690
PAPER_STOPS = (0, 4, 9, 14, REVEAL)


def _ease(t):
    return t*t*(3-2*t)


def _center(scene, frame):
    """Travel from the first object's centre to the print, in the native 9:16 canvas."""
    x, y, w, h = PRINT_RECT
    dest = x+w*scene["target"][0], y+h*scene["target"][1]
    origin = scene["entry"][0]*WIDTH, scene["entry"][1]*HEIGHT
    f = _ease(max(0, frame)/REVEAL)
    return tuple(a+(b-a)*f for a, b in zip(origin, dest))


def paper_motion(scene):
    """Match scale about the object, not the middle of the photograph."""
    _, _, w, h = PRINT_RECT
    rx, ry = (scene["target"][0]-.5)*w, (scene["target"][1]-.5)*h
    for frame in PAPER_STOPS:
        cx, cy = _center(scene, frame)
        t = _ease(frame/REVEAL)
        angle = -1.45*t
        theta = math.radians(angle)
        scale = 1+.82*(1-t)
        x = cx - scale*(math.cos(theta)*rx - math.sin(theta)*ry)
        y = cy - scale*(math.sin(theta)*rx + math.cos(theta)*ry)
        yield (frame, scale, x/540-1, (439-y)/960, angle, 1.)


def _ring(image, center, radius, arc, opacity):
    """A single warm stroke, with a narrow paper edge visible against both light and dark objects."""
    a = round(255*opacity)
    for r, thickness, bgr in ((radius+7, 3, (237, 251, 255)), (radius, 10, (85, 200, 255))):
        cv2.ellipse(image, center, (r, r), -47, 0, arc, (*bgr, a), thickness, cv2.LINE_AA)
    if arc < 360:
        angle = math.radians(arc-47)
        tip = tuple(round(c+radius*d) for c, d in zip(center, (math.cos(angle), math.sin(angle))))
        cv2.circle(image, tip, 9, (244, 252, 255, a), -1, cv2.LINE_AA)


def _frame(scene, frame, outgoing=None):
    """The next picture remains live and editable below the transparent centre."""
    center = tuple(round(v) for v in _center(scene, frame))
    if frame < 0:
        image = np.zeros((HEIGHT, WIDTH, 4), np.uint8)
        t = (frame+TRACE+1)/TRACE
        _ring(image, center, 208, 360*_ease(t), min(1., t*5))
        return image
    image = cv2.cvtColor(outgoing, cv2.COLOR_BGR2BGRA)
    x, y = center
    # At first the hole follows the drawn circle. Then the stroke carries on to the edge.
    t = (frame+1)/REVEAL
    radius = round(1560*_ease(t))
    yy, xx = np.ogrid[-y:HEIGHT-y, -x:WIDTH-x]
    dist = np.sqrt(yy*yy + xx*xx, dtype=np.float32)
    image[:, :, 3] = np.clip((dist-radius+1.5)*85, 0, 255).astype(np.uint8)
    _ring(image, center, max(208, radius), 360, 1.-_ease(t))
    return image


def ink_wipe(settings, folder, clip, scene, following):
    """Read just the approved handle of the already-cropped silent proxy at the true cut."""
    a, b = scene["frames"]
    path = folder / f"scene-{b}-ink.mov"
    cmd = [str(settings.ffmpeg_exe), "-hide_banner", "-nostdin", "-loglevel", "error", "-y",
           "-f", "rawvideo", "-pixel_format", "bgra", "-video_size", f"{WIDTH}x{HEIGHT}",
           "-framerate", "30", "-i", "pipe:0", "-an", *ALPHA_MOV, str(path)]
    cap = cv2.VideoCapture(str(clip["source"]))
    try:
        if not cap.set(cv2.CAP_PROP_POS_FRAMES, b-a):
            raise ProductionError("未找到物件接续的连续源画面")
        with TemporaryFile(dir=folder) as log, _pipe(cmd, log, stdin=subprocess.PIPE) as encoder:
            for frame in range(-TRACE, REVEAL):
                source = None
                if frame >= 0:
                    ok, source = cap.read()
                    if not ok or source.shape[:2] != (HEIGHT, WIDTH):
                        raise ProductionError("物件接续需要完整的竖屏源画面余量")
                encoder.stdin.write(_frame(following, frame, source).tobytes())
            encoder.stdin.close()
            if encoder.wait():
                log.seek(0)
                raise ProductionError("物件接续透明层编码失败 " + log.read().decode(errors="replace")[-500:])
    except BrokenPipeError as exc:
        raise ProductionError("物件接续透明层编码中断") from exc
    finally:
        cap.release()
    start = round((b-TRACE)*1e6/30)
    duration = round((b+REVEAL)*1e6/30)-start
    return {"source": str(path), "start": start, "duration": duration, "volume": 0,
            "source_start": 0, "source_duration": duration, "_overlay_alpha": True,
            "panel_rect": [0, 0, WIDTH, HEIGHT]}
