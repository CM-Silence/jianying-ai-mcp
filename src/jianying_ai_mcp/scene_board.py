"""Move the readable pieces of a real tabletop diagram into a second plane, behind the speaker."""
from __future__ import annotations

from math import cos, radians, sin

import cv2
import numpy as np

from .production_graphics import ProductionError
from .scene_fold import _board


WIDTH, HEIGHT = 1080, 1152


def _ease(t):
    x = min(1., max(0., t))
    return x*x*(3-2*x)


def _quad(x, y, w, h, angle, pitch=0., turn=0.):
    """Project rigid sheets through a common camera. The heading and notes have different depths."""
    up, side, tilt = map(radians, (pitch, turn, angle))
    corners = []
    for i, j in ((-1, -1), (1, -1), (1, 1), (-1, 1)):
        u, v = i*w/2, j*h/2
        v, z = v*cos(up), -v*sin(up)
        u, z = u*cos(side)+z*sin(side), z*cos(side)-u*sin(side)
        k = 1500/(1500+z)
        corners.append((x+k*(u*cos(tilt)-v*sin(tilt)), y+k*(u*sin(tilt)+v*cos(tilt))))
    return np.float32(corners)


def _rect(w, h):
    return np.float32([[0, 0], [w-1, 0], [w-1, h-1], [0, h-1]])


def _extract(frame, points, w, h):
    p = np.float32(points)*np.float32(frame.shape[1::-1])
    if (cv2.contourArea(p, oriented=True) < 2600 or not cv2.isContourConvex(p)
            or min(np.linalg.norm(p-np.roll(p, 1, axis=0), axis=1)) < 24):
        raise ProductionError("实物纸面像素不足或角点异常")
    tile = cv2.warpPerspective(frame, cv2.getPerspectiveTransform(np.float32(p), _rect(w, h)),
                               (w, h), flags=cv2.INTER_CUBIC)
    # Recover foreshortened marker strokes. Never recognise, regenerate or substitute lettering.
    base = np.percentile(tile, 82, axis=(0, 1))
    if np.std(cv2.cvtColor(tile, cv2.COLOR_BGR2GRAY)) < 6:
        raise ProductionError("实物纸面没有可辨认的图示")
    tile = np.clip(base-(base-tile)*1.86, 0, 255).astype(np.uint8)
    return cv2.addWeighted(tile, 1.38, cv2.GaussianBlur(tile, (0, 0), 2.5), -.38, 0)


def artwork(frame, board):
    title = _extract(frame, board["heading"], 612, 145)
    edge = np.median(title, axis=(0, 1)).tolist()
    title = cv2.copyMakeBorder(title, 12, 12, 18, 18, cv2.BORDER_CONSTANT, value=edge)
    notes = [_extract(frame, item, 242, 240) for item in board["details"]]
    # Reuse the drafting grid from the panorama as a common material across the episode.
    return _board(1230, 840), title, notes


def _place(canvas, paper, points, opacity, *, shadow=True):
    if opacity <= 0:
        return
    x, y, w, h = cv2.boundingRect(points)
    a, b = max(0, x-56), max(0, y-56)
    c, d = min(WIDTH, x+w+56), min(HEIGHT, y+h+64)
    if c-a < 4 or d-b < 4:
        return
    size = c-a, d-b
    region = canvas[b:d, a:c]
    q = points-np.float32([a, b])
    matrix = cv2.getPerspectiveTransform(_rect(*paper.shape[1::-1]), q)
    texture = cv2.warpPerspective(paper, matrix, size, borderMode=cv2.BORDER_REPLICATE)
    shape = np.zeros(size[::-1], np.uint8)
    cv2.fillConvexPoly(shape, np.int32(np.round(q)), round(255*opacity), cv2.LINE_AA)
    if shadow:
        # A clipped shadow must never wrap to the opposite edge of the paper.
        mask = cv2.warpAffine(shape, np.float32([[1, 0, 5], [0, 1, 11]]), size)
        mask = cv2.resize(cv2.GaussianBlur(cv2.resize(mask, None, fx=.25, fy=.25), (0, 0), 2.2), size)
        region[:, :, :3] = cv2.multiply(region[:, :, :3], cv2.cvtColor(255-mask//2, cv2.COLOR_GRAY2BGR),
                                       scale=1/255)
        region[:, :, 3] = np.maximum(region[:, :, 3], mask//2)
    # Draw into premultiplied alpha, then convert to straight alpha once per frame.
    weight = cv2.cvtColor(shape, cv2.COLOR_GRAY2BGR)
    region[:, :, :3] = cv2.add(cv2.multiply(region[:, :, :3], 255-weight, scale=1/255),
                               cv2.multiply(texture, weight, scale=1/255))
    region[:, :, 3] = cv2.add(shape, cv2.multiply(region[:, :, 3], 255-shape, scale=1/255))


def _trace(layer, side, length, progress):
    """Draw a single curved leader underneath the two pieces of paper, in the order they arrive."""
    if progress <= 0:
        return
    t = np.linspace(0, progress, 46)
    x = 540 + side*(281+96*(1-(1-t)**2))
    y = 224+length*t*t
    points = np.rint(np.stack((x, y), axis=1)).astype(np.int32)
    cv2.polylines(layer, [points], False, (152, 190, 216, 255), 4, cv2.LINE_AA)


def draw(planes, t, total, origin, side):
    """The press leads, then the board rises, the header clears the hairline, and the notes tilt out."""
    paper, title, notes = planes
    ox, oy = origin
    layer = np.zeros((HEIGHT, WIDTH, 4), np.uint8)
    s = _ease(t/17)*_ease((total-t-1)/14)
    if not s:
        return layer
    a = 1-s
    pts = _quad(540+(ox-540)*a, 468+(oy-468)*a, 1230-700*a, 872, -3.2+13*a, -49*a, 13*a)
    _place(layer, paper, pts, .98*s, shadow=False)
    for i in range(len(notes)):
        growth = _ease((t-17-5*i)/10)*_ease((total-17-t)/7)
        _trace(layer, side if not i else -side, 218+88*i, growth)
    u = _ease((t-3)/16)*_ease((total-t-1)/15)
    pts = _quad(530+(ox-530)*(1-u), 238+(oy-238)*(1-u), 540*u+82, 151,
                -2.6-7*(1-u), -56*(1-u), 13*(1-u))
    _place(layer, title, pts, u)
    for i, note in enumerate(notes):
        k = side if i == 0 else -side
        v = _ease((t-10-6*i)/16)*_ease((total-t-4-3*i)/15)
        offset = _ease((t-21)/max(1, total-37))
        w = 244-i*29
        x = 540+k*(354-9*offset)
        y = 512+i*90+offset*12
        angle = k*(10-4*offset+18*(1-v))
        pts = _quad(x+(ox-x)*(1-v), y+(oy-y)*(1-v), w, w, angle, -60*(1-v), k*36*(1-v))
        _place(layer, note, pts, v)
    alpha = cv2.cvtColor(layer[:, :, 3], cv2.COLOR_GRAY2BGR)
    layer[:, :, :3] = cv2.divide(layer[:, :, :3], alpha, scale=255)
    return layer
