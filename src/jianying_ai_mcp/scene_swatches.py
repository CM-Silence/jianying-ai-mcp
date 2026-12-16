"""Lift actual colour patches off a sample book. Check the pixels on the cropped proxy too."""
from __future__ import annotations

import cv2
import numpy as np

from .caption_faces import _detect
from .scene_frames import proxy_frames


def _clearance(frames, x):
    """Prefer the quieter side, avoiding moving detail, faces and the controls on the far right."""
    tiles = [cv2.cvtColor(f[172:1060, x-110:x+110], cv2.COLOR_BGR2GRAY) for f in frames]
    motion = sum(cv2.absdiff(a, b).mean() for a, b in zip(tiles, tiles[1:]))
    edges = sum(cv2.Canny(t, 50, 100).mean() for t in tiles)
    return float(motion + edges)


def _zoom(clip, t):
    keys = [k for k in clip["keyframes"] if k["property"] == "uniform_scale"]
    return float(np.interp(t*1e6/30, [k["time"] for k in keys], [k["value"] for k in keys]))


def placement(clip, scene, count):
    """Stagger by at most four frames and only where the original patch is still present."""
    at = scene["sample_frame"]
    samples = scene["samples"]
    spread = len(samples)-1
    frames, checks = {}, (at-spread, at, at+spread, count-9)
    with proxy_frames(clip, at-spread) as read:
        for t in range(at-spread, count-8):
            frame = read()
            if t <= at+spread or t in checks:
                frames[t] = frame
    origins = []
    for i, ((x, y), color) in enumerate(zip(samples, scene["colors"], strict=True)):
        px, py = round(x*1080), round(y*1920)
        nominal = at+2*i-spread
        for t in dict.fromkeys([nominal, (at+nominal)//2, at]):
            patch = frames[t][py-3:py+4, px-3:px+4, ::-1]
            if (patch.shape == (7, 7, 3) and np.std(patch, axis=(0, 1)).max() <= 15
                    and np.max(np.abs(np.median(patch, axis=(0, 1))-color)) <= 18):
                z = _zoom(clip, t)
                origins.append((t, round(540+(px-540)*z), round(960+(py-960)*z)))
                break
        else:
            return None
    faces = [box for t in checks for box in _detect(frames[t])]
    choices = [x for x in (202, 814) if all(abs(px-x) > 154 for _, px, _ in origins)
               and not any(l*1080 < x+120 and r*1080 > x-120 and y < .56 for l, y, r, _ in faces)]
    if not choices:
        return None
    dest = min(choices, key=lambda x: _clearance([frames[t] for t in checks], x))
    scene["chip_side"] = "left" if dest < 540 else "right"
    scene["chip_starts"] = [v[0] for v in origins]
    return dest, origins


def flight(target, origin, i, count, total):
    """An arc away from the physical swatch, a still hold, then close the stack."""
    t, x, y = origin
    row = i-(total-1)/2
    sign = 1 if target > 540 else -1
    center = (target-sign*round(row**2*10), 555+row*169)
    dx, dy = (x-center[0])/540, (center[1]-y)/960
    angle = sign*row*5.5
    pts = [(0, .4, dx, dy, 13., 0.), (t, .4, dx, dy, 13., 0.),
           (t+3, .63, .74*dx, .74*dy+.026, 8., .86),
           (t+7, .91, .19*dx, .19*dy+.034, angle+2., 1.),
           (t+11, 1., 0., 0., angle, 1.), (count-9, 1., 0., 0., angle, 1.),
           (count-5, .93, -.014*sign, .037*row, .6*angle, .92),
           (count-1, .78, -.06*sign, .128*row, 0., 0.)]
    return center, pts
