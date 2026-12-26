"""Small moving edges for cuts between live, centrally framed speakers.

A ribbon is made from the changing footprint of a scene_transitions exposure
on a piece of satin foil. No speaker pixels are ever sampled. The middle 60%
of the frame is clear for its full height. An off-centre face still needs a
placement check by the caller.
"""
from __future__ import annotations

from collections.abc import Iterator

import cv2
import numpy as np

from .scene_transitions import TRANSITIONS, render_transition


# A drawing of the real outgoing contours needs an actual image. It has no
# meaningful surrogate on a piece of blank foil.
RIBBON_KEYS = frozenset(
    k for k, item in TRANSITIONS.items()
    if {"topic", "division", "detail"}.intersection(item["roles"])
)

# Source windows on either side of the speaking space. The crop follows the
# original direction of travel. Do not mirror or time-shift the second side.
# Values are the centres of the two windows and their shared width.
_WINDOWS = {
    "rail_post": (.344, .558, .49),
    "whip_pan": (.482, .683, .54),
    "prism_walk": (.266, .487, .47),
    "split_diopter": (.263, .725, .41),
    "fluted_glass": (.292, .704, .42),
    "spine_fold": (.223, .778, .445),
    "torn_fiber": (.301, .709, .455),
    "sliding_wall": (.157, .597, .308),
    "light_well": (.232, .768, .421),
    "dry_brush": (.361, .633, .470),
    "film_burn": (.231, .711, .421),
    "silk_draw": (.474, .718, .49),
    "index_tab": (.45, .686, .51),
    "concertina": (.517, .746, .495),
    "survey_crop": (.244, .818, .356),
    "cut_grid": (.207, .71, .41),
}
# Soft shadow, foil, specular edge. All triples are BGR.
_FINISH = {
    "camera": ((38, 29, 24), (135, 154, 165), (208, 237, 255)),
    "glass": ((48, 40, 20), (195, 170, 110), (239, 251, 231)),
    "paper": ((32, 34, 48), (153, 195, 222), (207, 231, 251)),
    "architecture": ((32, 26, 18), (115, 134, 144), (147, 209, 240)),
    "organic": ((34, 33, 23), (109, 151, 165), (162, 217, 244)),
    "mechanism": ((37, 31, 26), (145, 148, 141), (138, 208, 247)),
    "darkroom": ((23, 22, 35), (65, 123, 190), (155, 215, 248)),
    "editorial": ((48, 30, 25), (133, 151, 180), (191, 225, 250)),
}


def _ease(u):
    v = np.clip(u, 0, 1)
    return v*v*(3-2*v)


def _foil(size, finish):
    """Broad brushed reflections give refraction and folds something to move."""
    w, h = size
    x = np.arange(w, dtype=np.float32)[None, :]/w
    y = np.arange(h, dtype=np.float32)[:, None]/h
    shade, alloy, light = np.float32(finish)
    u = .77*x+.43*y+.08*np.sin(4*y)
    field = _ease(.58+.34*np.cos(14*u)+.16*np.sin(32*u))
    shine = .51*_ease(1-np.abs(u-.704)/.061)+.31*_ease(1-np.abs(u-.314)/.016)
    foil = shade+(alloy-shade)*field[..., None]
    foil += (light-foil)*shine[..., None]
    return np.rint(foil).astype(np.uint8)


class _Margins:
    """Keep only narrow side strips of three adjacent poses at proxy scale."""

    def __init__(self, key, size):
        self.key, self.size = key, size
        self.spec = TRANSITIONS[key]
        self.n = self.spec["frames"]
        self.finish = _FINISH[self.spec["family"]]
        w, h = size
        shrink = min(1., 640/max(w, h))
        pw, ph = max(1, round(w*shrink)), max(1, round(h*shrink))
        self.foil = _foil((pw, ph), self.finish)
        self.width = w//5
        self.band = max(1, pw//5)
        self.sigma = max(.75, .005*min(pw, ph))
        # Concatenate just the left and right margins. The common join is
        # fully transparent, so a blur never transfers detail between them.
        pos = (np.arange(self.band, dtype=np.float32)[None, :]+.5)/self.band
        y = (np.arange(ph, dtype=np.float32)[:, None]+.5)/ph
        a, b, extent = _WINDOWS.get(key, (.157, .843, .314))
        x = np.hstack((a+(pos-.5)*extent, b+(pos-.5)*extent))
        self.u = np.broadcast_to(x*pw-.5, (ph, self.band*2)).copy()
        self.v = np.broadcast_to(y*ph-.5, self.u.shape).copy()
        side = np.hstack((pos, 1-pos))
        weight = _ease((.97-side)/.65)
        # Fade towards the centre. One side catches the overhead light first.
        focus = np.hstack((.27+.12*pos, .63-.14*pos))
        self.taper = weight*(.53+.47*np.exp(-((y-focus)/.32)**2))
        self.material = self.sample(self.foil).astype(np.float32)/255

    def sample(self, image):
        return cv2.remap(image, self.u, self.v, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

    def pose(self, i):
        raw = render_transition(self.key, self.foil, i/(self.n-1))
        return self.sample(raw).astype(np.float32)/255

    def frame(self, i, before, now, after):
        # Use temporal displacement for the swept area and a smaller spatial
        # derivative for the bevel. A stationary uniform matte gives neither.
        t = i/(self.n-1)
        a = now[:, :, 3]
        swept = np.maximum(before[:, :, 3]-after[:, :, 3], 0)
        edge = cv2.GaussianBlur(a, (0, 0), self.sigma)
        wide = cv2.GaussianBlur(a, (0, 0), 4*self.sigma)
        bevel = _ease(np.abs(edge-wide)*3.2)
        line = _ease(1-np.abs(edge-.58)/.34)
        motion = cv2.GaussianBlur(swept, (0, 0), self.sigma*1.8)
        relief = np.abs(now[:, :, :3]-self.material).mean(axis=2)
        raised = _ease(relief*3.55)*a
        at = self.spec["impact"]
        distance = (at-t)/at if t < at else (t-at)/(1-at)
        gate = 1-_ease(distance)
        light = .61*line+.39*bevel
        density = .43*motion+.45*light+.47*raised
        # Radial shutter blur mobilises both entire strips simultaneously.
        # Reduce its weight to match the quieter, narrow specular passes.
        if self.key == "crash_dolly":
            density *= .54
        opacity = np.minimum(.86, density)*self.taper*float(gate)
        shadow, _, glint = np.float32(self.finish)
        surface = now[:, :, :3]*255
        image = shadow+(surface-shadow)*a[..., None]
        image += (glint-image)*light[..., None]
        plate = np.empty(now.shape, np.uint8)
        plate[:, :, :3] = np.rint(image).astype(np.uint8)
        plate[:, :, 3] = np.rint(255*opacity).astype(np.uint8)
        w, h = self.size
        result = np.zeros((h, w, 4), np.uint8)
        strips = cv2.resize(plate, (self.width*2, h), interpolation=cv2.INTER_LINEAR)
        result[:, :self.width] = strips[:, :self.width]
        result[:, -self.width:] = strips[:, self.width:]
        return result


def ribbon_frames(key: str, size: tuple[int, int]) -> Iterator[np.ndarray]:
    """Yield straight BGRA frames. Align frame round((n-1)*impact) to the cut."""
    if key not in RIBBON_KEYS:
        raise KeyError(key)
    w, h = size
    if min(w, h) < 10:
        raise ValueError("边缘转场画幅过小")
    cut = _Margins(key, size)
    yield np.zeros((h, w, 4), np.uint8)
    before, now = cut.pose(0), cut.pose(1)
    for i in range(1, cut.n-1):
        after = cut.pose(i+1)
        yield cut.frame(i, before, now, after)
        before, now = now, after
    yield np.zeros((h, w, 4), np.uint8)
