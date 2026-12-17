"""Use a reviewed object from the actual shot, then reveal the context around the same pixels."""
from __future__ import annotations

from math import cos, radians, sin

import cv2
import numpy as np
from PIL import Image, ImageFilter

from .scene_frames import proxy_frames
from .production_graphics import ProductionError


# The two views share exactly one crop and a single neutral surround. The bottom is kept for speech.
EXAMPLE_RECT = (0, 394, 1080, 810)
EXAMPLE_BAND = (24, EXAMPLE_RECT[1]+EXAMPLE_RECT[3]+24, 1056, 1640)
EXAMPLE_BASELINE = 1410/1920


def valid_contours(outline, holes, target):
    """All cut-outs, such as the space in a handle, must be inside the static object."""
    contour = np.float32(outline)
    if (not .015 <= cv2.contourArea(contour) <= .5 or np.min(contour) < .02 or np.max(contour) > .98
            or cv2.pointPolygonTest(contour, tuple(target), False) <= 0):
        return False
    if not holes:
        return True
    def pixels(ring):
        return np.rint(np.asarray(ring)*EXAMPLE_RECT[2:]).astype(np.int32)
    outer = np.zeros((EXAMPLE_RECT[3], EXAMPLE_RECT[2]), np.uint8)
    cv2.fillPoly(outer, [pixels(outline)], 1)
    for ring in holes:
        if cv2.contourArea(np.float32(ring)) < .00008 or cv2.pointPolygonTest(np.float32(ring), tuple(target), False) >= 0:
            return False
        inner = np.zeros_like(outer)
        cv2.fillPoly(inner, [pixels(ring)], 1)
        if np.any(inner > cv2.erode(outer, np.ones((3, 3), np.uint8))):
            return False
        outer[inner > 0] = 0
    return True


def subject_planes(frame, outline, holes=()):
    """Return the untouched still, a neutral sweep, and its actual isolated subject with contact shadow."""
    h, w = frame.shape[:2]
    polygon = np.rint(np.asarray(outline)*[w, h]).astype(np.int32)
    mask = np.zeros((h, w), np.uint8)
    cv2.fillPoly(mask, [polygon], 255, cv2.LINE_AA)
    for hole in holes:
        inner = np.rint(np.asarray(hole)*[w, h]).astype(np.int32)
        cv2.fillPoly(mask, [inner], 0, cv2.LINE_AA)
    mask = cv2.GaussianBlur(mask, (5, 5), .76)
    x, y, width, height = cv2.boundingRect(polygon)
    cx, cy = x+width/2, y+height/2
    yy, xx = np.ogrid[:h, :w]
    r = ((xx-cx)/(.48*width))**2
    d = ((yy-y-height)/(.06*height))**2
    shade = np.exp(-1.25*r-.5*d)*52 + np.exp(-1.92*r-7*d)*104
    contact = np.zeros((h, w, 4), np.uint8)
    contact[:, :, :3] = [53, 36, 23]
    contact[:, :, 3] = shade.astype(np.uint8)
    still = Image.fromarray(cv2.cvtColor(frame, cv2.COLOR_BGR2RGB))
    subject = still.copy()
    subject.putalpha(Image.fromarray(mask))
    subject = Image.alpha_composite(Image.fromarray(contact), subject)
    # A subtle falloff lets the object read as a product photograph rather than a flash frame.
    paper = 245-14*((xx/w-.48)**2+(yy/h-.54)**2)-5*xx/w
    paper = Image.fromarray((paper[..., None]+[4, 2, -3]).astype(np.uint8))
    return still, paper, subject, (cx-w/2, cy-h/2, width, height)


def example_layers(folder, clip, scene, plate):
    """One still over its own scene. No second take, presenter mask, simulated camera or extra sound."""
    record = scene["product"]
    at = record["at"]
    if tuple(clip["panel_rect"]) != EXAMPLE_RECT:
        raise ProductionError("单品与使用场景的取景框不一致，需重新核对")
    with proxy_frames(clip, at) as read:
        still, paper, subject, _ = subject_planes(read(), record["outline"], record.get("holes", []))
    # Keep the same warm/cool environment across the match. A static plate absorbs the
    # horizontal shot's unused space without showing a second, moving copy of the scene.
    tint = still.resize((8, 6), Image.Resampling.BOX).resize((1080, 1920), Image.Resampling.BICUBIC)
    tint = tint.filter(ImageFilter.GaussianBlur(90))
    tint = Image.blend(Image.new("RGB", tint.size, (16, 16, 20)), tint, .19)
    base = plate(folder, "example", clip, (540, 960), tint.convert("RGBA"))
    _, top, w, h = EXAMPLE_RECT
    duration = round((scene["frames"][0]+at)*1e6/30)-clip["start"]
    first = {**clip, "duration": duration}
    image = Image.alpha_composite(paper.convert("RGBA"), subject)
    sample = plate(folder, "sample", first, (w/2, top+h/2), image)
    return base, sample


def _follow(poses, frame):
    for a, b in zip(poses, poses[1:]):
        if a[0] <= frame <= b[0]:
            t = (frame-a[0])/(b[0]-a[0])
            return (frame, *(u+(v-u)*t for u, v in zip(a[1:], b[1:])))
    raise ValueError("产品展示超出照片有效区间")


def _isolate(pose, shape, size, release, target):
    """Magnify about the subject, then match the real photo transform before lifting the sweep."""
    f, zoom, dx, dy, angle, _ = pose
    x, y, w, h = shape
    enter = min(1., max(0., (f-3)/7))
    enter = enter*enter*(3-2*enter)
    leave = min(1., max(0., (release-5-f)/10))
    weight = leave*leave*(3-2*leave)
    mag = min(2.45, .65*size[0]/w, .71*size[1]/h)
    scale = 1+max(0, mag-1)*weight*(.51+.49*enter)
    move = enter*weight
    # Anchor the initial aperture to the named feature (for example the fruit rather than its basket).
    # Re-centre the silhouette only once viewers can see the whole object.
    px, py = ((p-.5)*s for p, s in zip(target, size))
    u = ((1-scale)*(1-enter)*px + ((1-scale)*enter-move)*x)*zoom
    v = ((1-scale)*(1-enter)*py + ((1-scale)*enter-move)*y)*zoom
    a = radians(angle)
    tx = cos(a)*u - sin(a)*v
    ty = sin(a)*u + cos(a)*v
    return f, zoom*scale, dx+tx/540, dy-ty/960, angle, 1.


def product_layers(folder, clip, scene, poses, plate, pose):
    """Keep all three planes separately removable, with the uncut video underneath."""
    record = scene["product"]
    stop = record["at"]
    with proxy_frames(clip, stop) as read:
        still, paper, subject, shape = subject_planes(read(), record["outline"], record.get("holes", []))
    x, y, w, h = clip["panel_rect"]
    center = x+w/2, y+h/2
    duration = round((scene["frames"][0]+stop)*1e6/30)-clip["start"]
    timing = {**clip, "duration": duration}
    stamps = sorted({f for f, *_ in poses if f < stop} |
                    {3, 7, 10, stop-15, stop-10, stop-5, stop-1})
    follow = [_follow(poses, f) for f in stamps]
    for key, name, image in (("studio", "定格", still), ("sweep", "白底", paper), ("object", "单品", subject)):
        layer = plate(folder, key, timing, center, image.convert("RGBA"))
        if key == "sweep":
            keys = [(*p[:-1], min(1., (stop-1-p[0])/9)) for p in follow]
        elif key == "object":
            keys = [_isolate(p, shape, (w, h), stop, scene["target"]) for p in follow]
        else:
            keys = follow
        pose(layer, keys)
        yield name, layer
