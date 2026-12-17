"""Project a live panorama through connected paper hinges, avoiding detected faces."""
from __future__ import annotations

from math import cos, radians, sin
from pathlib import Path

import cv2
import numpy as np

from .scene_frames import encode_layer, proxy_frames


OPEN_FRAMES = 26


def _creases(faces):
    """Move both accordion wings independently to keep faces on one flat sheet where possible."""
    def wing(reverse):
        bounds = [(1-r, 1-l) if reverse else (l, r) for l, r in faces]
        def cost(x):
            return (sum(l-.026 < seam < r+.026 for seam in (x/2, x) for l, r in bounds),
                    abs(.32-x))
        return min((i/100 for i in range(22, 39, 2)), key=cost)
    a, b = wing(False), 1-wing(True)
    if b-a > .38:
        # A centre ridge can pass between people where a wide flat panel would pinch the outer folds.
        for x in (.5, .48, .52, .46, .54):
            edges = (0., x/2, x, (1+x)/2, 1.)
            if not any(l-.025 < p < r+.025 for p in edges[1:-1] for l, r in faces):
                return edges
    return 0., a/2, a, b, (1+b)/2, 1.


def _faces(frames):
    """Check both profiles as well as frontal views during the moving part of the fold."""
    detectors = [cv2.CascadeClassifier(cv2.data.haarcascades+f"haarcascade_{key}.xml")
                 for key in ("frontalface_default", "profileface")]
    for frame in frames:
        gray = cv2.equalizeHist(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY))
        width = gray.shape[1]
        for detector, flipped in ((detectors[0], False), (detectors[1], False), (detectors[1], True)):
            if detector.empty():
                continue
            for x, y, w, _ in detector.detectMultiScale(
                    cv2.flip(gray, 1) if flipped else gray, 1.09, 4, minSize=(42, 42)):
                if flipped:
                    x = width-x-w
                if y < gray.shape[0]*.72 or w > width*.07:
                    yield x/width, (x+w)/width


def _hinges(w, h, progress, creases):
    """One centre face, two equal and opposite folds on each side, with shared 3D edges."""
    a = 1-progress
    ridge = len(creases) == 5
    pitch = radians((66 if ridge else 73)*a)
    left, right = creases[2], creases[-3]
    z = [0., w*left/2*sin(pitch), 0., w*(1-right)/2*sin(pitch), 0.]
    if not ridge:
        z.insert(2, 0.)
    origin = .5 + ((left+right)/2-.5)*(1-cos(pitch))
    def project(p):
        pivot = min(right, max(left, p))
        return w*(pivot-origin + (p-pivot)*cos(pitch))
    x = [project(p) for p in creases]
    angle = radians(-4.1*a)
    points = []
    for offset, distance in zip(x, z):
        scale = (1-.24*a)/(1+distance/(1.26*w))
        u = offset*scale
        points.append([(w/2+u*cos(angle)-v*sin(angle), h/2+u*sin(angle)+v*cos(angle)-.018*h*a)
                       for v in (-h/2*scale, h/2*scale)])
    return np.float32(points)


def _board(w, h):
    """The drawing surface is visible only while the paper is opening."""
    y, x = np.ogrid[:h, :w]
    d = ((x-.36*w)**2 + (y-.32*h)**2)/(w*w)
    sheet = (np.array([54, 52, 48]) - np.minimum(1., d[..., None])*26).astype(np.uint8)
    sheet[::54] += 7
    sheet[:, ::54] += 7
    for j in range(54, h, 108):
        for i in range(54, w, 108):
            cv2.drawMarker(sheet, (i, j), (98, 100, 97), markerSize=9, thickness=1)
    return sheet


def _fold(frame, board, at, creases):
    if at >= OPEN_FRAMES-1:
        return frame
    h, w = frame.shape[:2]
    t = at/(OPEN_FRAMES-1)
    progress = t*t*(3-2*t)
    edges = _hinges(w, h, progress, creases)
    silhouette = np.vstack([edges[:, 0], edges[::-1, 1]])
    shadow = np.zeros((h, w), np.uint8)
    cv2.fillPoly(shadow, [np.rint(silhouette+[0, 16]).astype(np.int32)], 145)
    shadow = cv2.GaussianBlur(shadow, (0, 0), 13)
    canvas = (board*(1-shadow[..., None]/255)).astype(np.uint8)
    # Alternating light follows the tilt of each real paper face. No mirrored duplicate shots.
    strength = 1-progress
    shading = (-.17, -.37, 0., -.19, .07) if len(creases) == 6 else (-.07, -.32, .05, -.26)
    for j, shade in enumerate(shading):
        left, right = round(creases[j]*w), round(creases[j+1]*w)
        face = frame[:, left:right]
        source = np.float32([[0, 0], [right-left, 0], [right-left, h], [0, h]])
        target = np.vstack([edges[j, 0], edges[j+1, 0], edges[j+1, 1], edges[j, 1]])
        x, y, width, height = cv2.boundingRect(target)
        x, y = max(x, 0), max(y, 0)
        width, height = min(w-x, width), min(h-y, height)
        target -= (x, y)
        transform = cv2.getPerspectiveTransform(source, target)
        tile = cv2.warpPerspective(face, transform, (width, height), borderMode=cv2.BORDER_REPLICATE)
        tile = cv2.convertScaleAbs(tile, alpha=1+shade*strength)
        mask = np.zeros((height, width), np.uint8)
        cv2.fillConvexPoly(mask, np.rint(target).astype(np.int32), 255)
        cv2.copyTo(tile, mask, canvas[y:y+height, x:x+width])
    if strength > .06:
        pen = canvas.copy()
        cv2.polylines(pen, [np.rint(silhouette).astype(np.int32)], True, (235, 249, 255), 9, cv2.LINE_AA)
        for edge in edges[1:-1]:
            cv2.line(pen, *[tuple(p) for p in np.rint(edge).astype(np.int32)], (196, 229, 255), 2, cv2.LINE_AA)
        canvas = cv2.addWeighted(pen, strength, canvas, 1-strength, 0)
    return canvas


def unfolding_layer(settings, folder, clip, scene):
    """Only the opening is a proxy. Muting its track reveals the same uninterrupted source."""
    a, b = scene["frames"]
    size = tuple(clip["panel_rect"][2:])
    board = _board(*size)
    path = folder / f"scene-{a}-fold.mp4"
    if Path(clip["source"]).suffix == ".png":
        still = cv2.imdecode(np.fromfile(clip["source"], np.uint8), cv2.IMREAD_COLOR)
        creases = _creases(list(_faces([still])))
        encode_layer(settings, path, size, (_fold(still, board, i, creases) for i in range(OPEN_FRAMES)))
    else:
        with proxy_frames(clip) as read:
            samples = []
            for i in range(22):
                frame = read()
                if i % 7 == 0:
                    samples.append(frame)
        creases = _creases(list(_faces(samples)))
        with proxy_frames(clip) as read:
            encode_layer(settings, path, size, (_fold(read(), board, i, creases) for i in range(OPEN_FRAMES)))
    scene["creases"] = [round(p, 3) for p in creases[1:-1]]
    duration = round((a+OPEN_FRAMES)*1e6/30)-clip["start"]
    base = clip["clip"]
    # The unmasked frame at the boundary is at exactly the same optical scale and source PTS.
    clip["keyframes"] = []
    for f, mag in ((0, 1.), (OPEN_FRAMES, 1.), (b-a-1, 1.038)):
        for prop, value in (("uniform_scale", base["scale_x"]*mag),
                            ("position_y", base["transform_y"]+(1-base["transform_y"])*(mag-1))):
            clip["keyframes"].append({"property": prop, "time": round(f*1e6/30), "value": round(value, 6)})
    return {"source": str(path), "start": clip["start"], "duration": duration, "volume": 0,
            "source_start": 0, "source_duration": duration, "panel_rect": clip["panel_rect"], "clip": dict(base)}
