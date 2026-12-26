"""One-shot motion graphics for editable speaker headings.

The rectangle from (11%, 21%) to (89%, 79%) belongs to the type layer.
Keep the type centred there, including any scale animation and stroke. Geometry
uses 100 units per canvas height so round details stay round from 3:1 to 7:1.
No glyphs, source pixels, randomness or frame history enter this renderer.
"""
from __future__ import annotations

from math import cos, hypot, pi, sin

import cv2
import numpy as np


ACCENTS: dict[str, dict] = {}
_DRAW = {}


def _accent(name, family, description, frames, energy, roles, impact):
    """Keep the public, serialisable catalogue together with each drawing."""
    def register(draw):
        key = draw.__name__
        ACCENTS[key] = dict(name=name, family=family, description=description, frames=frames,
                            energy=energy, roles=roles, impact=impact)
        _DRAW[key] = draw
        return draw

    return register


def _paint(rgb, alpha=255):
    # Pre-multiply before coverage sampling. Reconstruct straight colour once,
    # after downsampling and adding the soft contact shadow.
    return (*(round(((rgb >> shift) & 255)*alpha/255) for shift in (0, 8, 16)), alpha)


INK = _paint(0x111425, 238)
TEAL = _paint(0x07252C, 236)
BLUE = _paint(0x12203B, 240)
PLUM = _paint(0x29182F, 240)
EDGE = _paint(0x3C4761)
SHADE = _paint(0x060B17, 248)
DIM = _paint(0x7285A4)
GOLD = _paint(0xFFCD52)
HONEY = _paint(0xD27B30)
MILK = _paint(0xFFF5DB)
MINT = _paint(0x60E7CA)
JADE = _paint(0x17908A)
CLEAR = (0, 0, 0, 0)


def _ease(t, start=0., end=1.):
    u = min(1., max(0., (t-start)/(end-start)))
    return u*u*(3-2*u)


def _arc(x, y, r, a=0., b=360., ry=None, n=24):
    ry = r if ry is None else ry
    angles = ((a+(b-a)*i/n)*pi/180 for i in range(n+1))
    return [(x+r*cos(t), y+ry*sin(t)) for t in angles]


def _curve(a, b, c, n=22):
    return [tuple((a[k]*(n-i)**2 + 2*b[k]*i*(n-i) + c[k]*i*i)/(n*n) for k in (0, 1))
            for i in range(n+1)]


def _round(x, y, right, bottom, r):
    r = max(0., min(r, (right-x)/2, (bottom-y)/2))
    return (_arc(x+r, y+r, r, 180, 270, n=9) + _arc(right-r, y+r, r, 270, 360, n=9)
            + _arc(right-r, bottom-r, r, 0, 90, n=9) + _arc(x+r, bottom-r, r, 90, 180, n=9))


def _cut(path, start, end):
    """Trim by travelled length, including partial segments at both ends."""
    lengths = [hypot(b[0]-a[0], b[1]-a[1]) for a, b in zip(path, path[1:])]
    total = sum(lengths)
    left, right = total*start, total*end
    pts = []
    for a, b, length in zip(path, path[1:], lengths):
        if left < length and right > 0 and length:
            for f in (max(0., left/length), min(1., right/length)):
                pts.append((a[0]+(b[0]-a[0])*f, a[1]+(b[1]-a[1])*f))
        left -= length
        right -= length
    return pts


class _Canvas:
    def __init__(self, size, time, impact):
        w, h = self.size = size
        scale = 3 if h < 135 else 2
        self.unit = h*scale/100
        self.frame = np.zeros((h*scale, w*scale, 4), np.uint8)
        self.w = 100*w/h
        self.mid = self.w/2
        self.side = min(48., self.w*.10)  # icon gutter, including its inner padding
        self.beat = time/impact
        self.land = _ease(self.beat)
        self.out = _ease(time, .73, 1)
        self.rest = _ease(time, impact, .77)
        self.opacity = _ease(time, 0, .14)*(1-self.out)

    def _xy(self, pts):
        return np.rint(np.asarray(pts)*self.unit).astype(np.int32)

    def fill(self, color, pts):
        cv2.fillPoly(self.frame, [self._xy(pts)], color)

    def line(self, color, width, pts, end=1., start=0.):
        if width <= 0 or end <= start:
            return
        if start > 0 or end < 1:
            pts = _cut(pts, start, end)
        if len(pts) >= 2:
            cv2.polylines(self.frame, [self._xy(pts)], False, color, max(1, round(width*self.unit)))

    def dot(self, color, x, y, r):
        if r > 0:
            center = (round(x*self.unit), round(y*self.unit))
            cv2.circle(self.frame, center, round(r*self.unit), color, -1)

    def plate(self, color, x, y, r):
        self.fill(color, _round(x, y, self.w-x, 100-y, r))

    def finish(self):
        w, h = self.size
        small = cv2.resize(self.frame, self.size, interpolation=cv2.INTER_AREA)
        b, g, r, a = cv2.split(small)
        shadow = cv2.GaussianBlur(a, (0, 0), h*.018, borderType=cv2.BORDER_CONSTANT)
        offset = max(1, round(.015*h))
        shadow[offset:] = shadow[:-offset].copy()
        shadow[:offset] = 0
        coverage = cv2.add(a, cv2.multiply(shadow, 255-a, scale=.48/255))
        # Low directional wash across the whole cutout, including the ink.
        wash = cv2.resize(np.uint8([[24, 7, 14], [2, 4, 0]]), (w, h), interpolation=cv2.INTER_LINEAR)
        sheen = cv2.multiply(a, wash, scale=1/255)
        alpha = cv2.convertScaleAbs(coverage, alpha=self.opacity)
        result = cv2.merge([cv2.divide(cv2.add(channel, sheen), coverage, scale=255)
                            for channel in (b, g, r)] + [alpha])
        result[alpha == 0] = 0
        return result


def render_accent(key: str, size: tuple[int, int], t: float) -> np.ndarray:
    """Return a straight-alpha uint8 BGRA frame for t = frame / (frames - 1)."""
    spec = ACCENTS[key]
    w, h = size
    if min(w, h) <= 0 or not np.isfinite(t):
        raise ValueError("重点提示需要正尺寸与有限时刻")
    if t <= 0 or t >= 1:
        return np.zeros((h, w, 4), np.uint8)
    canvas = _Canvas(size, t, spec["impact"])
    _DRAW[key](canvas)
    return canvas.finish()


# Drawn marks. The hand travels along the path rather than scaling a finished line.
@_accent("墨锋挑线", "pen", "墨刷铺开，金笔顺着底边加重，再向上挑锋。", 27, 2,
         ("item", "action"), .36)
def ink_swoop(c):
    w, p = c.w, c.land
    right = 35 + (w-40)*_ease(c.beat, 0, .78)
    x = 6 + (right-40)*c.out
    c.fill(INK, [(x+10, 14), (right*.68+x*.32, 9), (right-6, 11), (right-13, 17),
                 (right, 14), (right-12, 27), (right-4, 26), (right-18, 69),
                 (right-6, 64), (right-15, 79), (right-6, 78), (right-27, 87),
                 (x+11, 90), (x+14, 84), (x, 87), (x+8, 72), (x, 72), (x+7, 34), (x, 38)])
    c.line(BLUE, 2, [(x+14, 9), (x+(right-x)*.58, 8)])
    c.line(INK, 2.5, [(x+1, 43), (x-3, 68)])
    start = w*.09
    sweep = _curve((start, 91), (w*.69, 86), (w-6, 81))
    u = _ease(c.beat, .18, 1)
    if u > c.out:
        pts = _cut(sweep, c.out, u)
        c.fill(GOLD, pts + [(a, b-6*max(0., sin(pi*(a-start)/(w-6-start)))**.65) for a, b in pts[::-1]])
    c.line(GOLD, 1.8, [(w*.4, 92), (w*.84, 89), (w-13, 86)], _ease(c.beat, .69, 1.18), c.out)
    c.line(MILK, 2.5, [(w-24, 72), (w-8, 61)], _ease(p, .8, 1), c.rest)


@_accent("手圈重点", "pen", "椭圆沿字外缘一笔圈拢，收笔处留一小段重叠。", 33, 2,
         ("item", "condition"), .45)
def loop_mark(c):
    w = c.w
    x = 10 + 9*(1-c.land)
    c.plate(TEAL, x, 12, 37)
    loop = (_curve((.32*w, 11), (w-10, -1), (w-8, 28))
            + _curve((w-8, 28), (w+4, 91), (w-55, 90))
            + _curve((w-55, 90), (-3, 102), (9, 69))
            + _curve((9, 69), (-4, 10), (55, 11))
            + _curve((55, 11), (.32*w, 7), (.54*w, 7)))
    c.line(GOLD, 4.5, loop, c.land, c.out)
    c.line(MILK, 1.2, _curve((w*.48, 87), (w-47, 95), (w-17, 75)),
           _ease(c.beat, .39, .63), c.out)


@_accent("校对勾选", "pen", "圆框先写成，短笔下压后长笔挑出一个勾。", 26, 2,
         ("action", "item"), .41)
def proof_tick(c):
    x = c.side*.57
    c.plate(INK, x*.6, 11+8*c.out, 9)
    c.line(EDGE, 2, [(2*x, 84), (c.w-x, 84)], c.land, c.out)
    c.dot(SHADE, x, 50, x*.91)
    c.line(MINT, 3, _arc(x, 50, x*.8, 0, 310, n=40), _ease(c.beat, 0, .69), c.out)
    c.line(MILK, 4.2, [(x*.49, 49), (x*.93, 50+x*.39), (x*1.71, 50-x*.68)],
           _ease(c.beat, .48, 1), c.out)


@_accent("压角纸胶", "pen", "撕边便笺舒展，两片斜胶带先后压住对角。", 29, 1,
         ("item", "division"), .38)
def corner_tape(c):
    w = c.w
    a = 12+11*(1-c.land)+7*c.out
    c.fill(PLUM, [(a, 11), (w-a, 13), (w-a+2, 30), (w-a-1, 46), (w-a+2, 64),
                  (w-a, 89), (a, 87), (a+2, 61), (a-2, 42), (a+1, 26)])
    for i, color in enumerate((GOLD, MINT)):
        u = _ease(c.beat, i*.29, .71+i*.29)*(1-c.out)
        if u:
            tape = [(3, 31), (33, 4), (46, 4), (46, 8), (5, 44)]
            glint = [(8, 30), (33, 8)]
            for pts in (tape, glint):
                for j, (x, y) in enumerate(pts):
                    a, b = 3+(x-3)*u, 4+(y-4)*u
                    pts[j] = (w-a, 100-b) if i else (a, b)
            c.fill(color, tape)
            c.line(MILK, 1.3, glint)


@_accent("大括归纳", "pen", "两侧大括号从腰间分笔写向上下，将一句归在一起。", 28, 1,
         ("division", "pair", "condition"), .4)
def margin_brace(c):
    c.plate(BLUE, 13, 12+12*(1-c.land), 10)
    for s in (-1, 1):
        edge = 0 if s == 1 else c.w
        for d in (-1, 1):
            path = (_curve((6, 0), (17, 1), (17, 16)) + _curve((17, 16), (14, 42), (31, 40)))
            c.line(MINT, 5.2, [(edge+s*x, 50+d*y) for x, y in path], c.land, c.out)


# Physical stationery. Each surface has its own way of arriving and leaving.
@_accent("索引抽页", "paper", "叠页错开，索引签从后页探出，前页向下拉齐。", 32, 1,
         ("item", "division"), .4)
def index_tab(c):
    w, p = c.w, c.land
    for i, color in enumerate((JADE, EDGE, INK)):
        u = _ease(c.beat, i*.18, .64+i*.18)
        x = 25-9*i + (1-u)*16
        y = 8+4*i+3*(1-u)+4*c.out
        if i == 1:
            a = x+10+(w*.23-32)*(1-p)
            c.fill(GOLD, _round(a, 3, a+w*.21, 18, 6))
        c.fill(color, _round(x, y, w-x, 86+i*2, 7))
    c.line(MILK, 1.5, [(a+5, 9), (a+w*.13, 9)], p, c.out)


@_accent("书签落位", "paper", "书脊展平，燕尾签顺着左页落下，越过页脚再回弹。", 27, 2,
         ("item", "division"), .33)
def bookmark_drop(c):
    x = c.side*.59
    c.plate(BLUE, x*.57, 12, 6)
    c.line(EDGE, 1.5, [(x*1.74, 16), (x*1.74, 84)])
    c.line(DIM, 1.5, [(x*1.82, 84), (c.w-x, 84)], _ease(c.beat, 0, .8), c.out)
    y = 15+78*c.land-6*_ease(c.beat, 1, 1.5)-75*c.out
    a = x*.57
    c.fill(HONEY, _round(x-a, 6, x+a+5, 14, 4))
    c.fill(GOLD, [(x-a, 7), (x+a, 7), (x+a, y), (x, y-a*.89), (x-a, y)])
    c.line(MILK, 1.5, [(x-a+2, 10), (x-a+2, y-5)])
    c.line(HONEY, 2, [(x-a+4, 16), (x+a-4, 16)])


@_accent("票根撕线", "paper", "一道虚线打孔，小票根从上到下撕离，露出内页切口。", 31, 2,
         ("action", "item"), .43)
def ticket_tear(c):
    w, u = c.w, _ease(c.beat, .39, 1)
    x = w-c.side*.6
    c.fill(INK, [(9, 10), (x, 10), (x, 90), (9, 90)] + _arc(9, 50, 10, 90, -90))
    gap = (w-x)*.42*u
    c.fill(GOLD, [(x+gap, 10+u*4), (w-4, 10+u*5)] + _arc(w-4, 50+u*4, 5, -90, -270)
           + [(w-4, 90+5*u), (x+gap*.3, 90+u*4)])
    for i in range(7):
        y = 18+10*i
        c.line(DIM, 2, [(x-4, y), (x-4, y+4)], _ease(c.beat, i*.065, i*.065+.16), c.out)
    c.dot(CLEAR, x, 10, 6)
    c.dot(CLEAR, x, 90, 6)


@_accent("页角翻卷", "paper", "纸页右上角沿斜折痕翻回，折痕底下留下投影。", 31, 1,
         ("item", "condition"), .44)
def page_turn(c):
    w = c.w
    d = 21+3*(1-c.land)-14*c.out
    x = w-8
    c.fill(TEAL, [(12, 10), (x-d, 10), (x, 10+d), (x, 89), (12, 89)])
    size = 2+19*_ease(c.beat, .3, 1)*(1-c.out)
    c.fill(SHADE, [(x-d, 10), (x-d-2, 15+size), (x, 14+d)])
    c.fill(GOLD, [(x-d, 10), (x-d+1, 10+size), (x, 10+d)])
    c.line(MILK, 2, [(x-d, 10), (x-d+1, 10+size), (x, 10+d)])
    c.line(JADE, 2.4, [(18, 85), (x-5, 85)], c.land, c.out)


@_accent("线圈装订", "paper", "四枚金属装订环逐枚翻落，扣进左侧孔眼。", 29, 2,
         ("division", "item"), .43)
def binder_snap(c):
    x = c.side*.68
    c.plate(PLUM, x*.53, 10, 7)
    c.line(EDGE, 1.5, [(x+7, 14), (x+7, 86)])
    for j in range(4):
        u = _ease(c.beat, .17*j, .49+.17*j)*(1-c.out)
        y = 23+j*18
        c.dot(SHADE, x, y, 5)
        arc = _curve((x, y), (x*.45, y-3-7*(1-u)), (4, y-1))
        c.line(HONEY, 5, arc, u)
        c.line(GOLD, 3.5, [(a, b-2) for a, b in arc], u)
        c.line(MILK, 1.5, [(x*.83, y-3), (x*.53, y-4)], u)


@_accent("四角合焦", "frame", "四枚取景角向内对齐，中央短刻度随合焦落定。", 24, 2,
         ("condition", "item", "choice"), .35)
def focus_lock(c):
    w = c.w
    d = (1-c.land)*9+7*c.out-2*sin(pi*c.rest)
    c.plate(INK, 13, 13, 6)
    for x, s in ((14-d, 1), (w-14+d, -1)):
        for y, r in ((14-d, 1), (86+d, -1)):
            c.line(MINT, 4, [(x, y+19*r), (x, y), (x+s*26, y)])
        c.line(MILK, 2, [(x, 50), (x+6*s, 50)], c.land, c.out)
    for y, r in ((7, 1), (93, -1)):
        c.line(MILK, 3, [(c.mid, y), (c.mid, y+8*r)], _ease(c.beat, .5, 1), c.out)


@_accent("光圈开合", "frame", "镜头叶片旋开，光孔露出一颗暖色焦点后闭合。", 30, 2,
         ("item", "condition"), .43)
def iris_open(c):
    x = c.side*.56
    u = c.land*(1-c.out)
    c.plate(BLUE, x*.43, 12, 20)
    c.dot(SHADE, x, 50, x*.89)
    c.dot(GOLD, x, 50, x*.75)
    n = 6
    for i in range(n):
        a = 360*i/n + (1-u)*41
        r = x*(.06+.34*u)
        c.fill((JADE, MINT)[i % 2], _arc(x, 50, x*.8, a, a+60, n=7)
               + _arc(x, 50, r, a+102, a+42, n=1))
    c.dot(MILK, x, 50, x*.20*u)


@_accent("胶片过格", "frame", "上下齿孔一起向前走片，定位孔在边缘停稳。", 28, 2,
         ("pair", "division"), .39)
def film_advance(c):
    w = c.w
    c.plate(INK, 8, 5, 6)
    count = round((w-32)/19)
    step = (w-32)/count
    dx = ((1-c.land)*2-c.out)*step
    for j in range(-2, count+2):
        x = j*step+16+dx
        if 9 < x < w-9:
            for y in (11, 89):
                c.fill(GOLD if j == 0 else DIM, _round(max(14, x-5), y-3, min(w-14, x+5), y+3, 1.6))


@_accent("场记合板", "frame", "斜纹板绕左铆钉打下，在横拍合拢时落音。", 24, 3,
         ("action", "division"), .32)
def clapper_close(c):
    w = c.w
    c.fill(INK, _round(10, 18, w-10, 89, 5))
    lift = 7.5*(1-c.land+c.out)-sin(pi*_ease(c.beat, 1, 1.48))

    def top(x):
        return 14-lift*(x-10)/w

    c.fill(BLUE, [(10, 10), (w-10, top(w-10)-4), (w-10, top(w-10)+4), (10, 18)])
    step = (w-40)/round((w-40)/28)
    for i in range(round((w-40)/step)):
        x = 23+step*i
        c.fill(MILK if i else GOLD, [(x, top(x)+4), (x+7, top(x)-4),
                                     (x+20, top(x)-4), (x+13, top(x)+4)])
    c.dot(GOLD, 16, 13, 3.4)
    c.line(EDGE, 2, [(15, 83), (w-15, 83)], c.land, c.out)


@_accent("光束开幕", "frame", "投影口从窄缝展开，光束两边张成宽银幕。", 32, 2,
         ("action", "choice"), .4)
def projector_beam(c):
    w, x = c.w, c.side*.61
    spread = c.land*(1-c.out)
    for s in (-1, 1):
        points = [(x, 50+s*8), (w-12, 50+s*(6+37*spread))]
        c.line(JADE, 3, points, spread)
    c.fill(TEAL, [(x, 50), (x+12, 19), (w-9, 38-30*spread),
                  (w-9, 62+30*spread), (x+12, 81)])
    c.fill(JADE, [(5, 34), (x, 38), (x, 62), (5, 66)])
    c.line(MINT, 5, [(x+1, 32), (x+1, 68)], _ease(c.beat, 0, .45), c.out)
    c.line(MILK, 3, [(w-8, 48-39*spread), (w-8, 52+39*spread)])


# Routes, junctions and hand-offs.
@_accent("双路分岔", "route", "中央一颗节点向两边分出金、青两路，箭头同时抵达。", 30, 2,
         ("choice",), .42)
def fork_path(c):
    w = c.w
    c.plate(INK, 14, 12, 18)
    c.dot(MILK, c.mid, 88, 5*(1-c.out))
    for side, color in ((-1, GOLD), (1, MINT)):
        x = c.mid + side*(c.mid-16)
        path = ([(c.mid, 88), (x-side*18, 88)] + _arc(x-side*18, 70, 18, 90, 90-side*90)
                + [(x, 35)])
        c.line(color, 4, path, _ease(c.beat, .08, .93), c.out)
        h = 10*_ease(c.beat, .76, 1)*(1-c.out)
        if h:
            c.fill(color, [(x-h, 38), (x, 38-h*1.4), (x+h, 38)])
    c.dot(INK, c.mid, 88, 2.3*(1-c.out))


@_accent("接力传点", "route", "第一段送点到中心，接点变亮，下一段接力驶出。", 34, 2,
         ("division", "pair", "action"), .4)
def relay_pass(c):
    w, m = c.w, c.mid
    c.fill(BLUE, [(8, 36), (29, 11), (w-29, 11), (w-8, 36),
                  (w-8, 64), (w-27, 86), (27, 86), (8, 64)])
    c.line(EDGE, 4, [(24, 87), (w-24, 87)])
    for x, target, u, color in ((24, m, c.land, GOLD), (m, w-24, c.rest, MINT)):
        c.line(color, 3, [(x, 87), (target, 87)], u, c.out)
        if u:
            c.dot(color, x+(target-x)*u, 87, 4)
    c.dot(MILK, m, 87, 4+2.8*sin(pi*_ease(c.beat, .65, 1.35)))
    c.dot(SHADE, m, 87, 2)


@_accent("两岸架桥", "route", "桥柱先升起，两条悬索由外向内搭接，吊杆依次落位。", 37, 1,
         ("pair", "division"), .46)
def bridge_span(c):
    w, m = c.w, c.mid
    c.fill(TEAL, _round(13, 16, w-13, 87, 8))
    for x, sign in ((21, 1), (w-21, -1)):
        c.line(GOLD, 5, [(x, 92), (x, 6)], _ease(c.beat, 0, .45), c.out)
        path = _curve((x, 6), ((x+m)/2, 15), (m, 15))
        c.line(MILK, 2.5, path, _ease(c.beat, .24, 1), c.out)
        for i in range(4):
            k = (i+.5)/5
            xx = x + sign*(m-21)*k
            c.line(MINT, 1.7, [(xx, 15-9*(1-k)**2), (xx, 18)],
                   _ease(c.beat, .39+i*.12, .61+i*.12), c.out)
    c.line(JADE, 3, [(10, 86), (w-10, 86)], c.land, c.out)


@_accent("双板拼合", "route", "左右两片沿折口合拢，金青双边在中央咬合。", 25, 3,
         ("division", "pair"), .34)
def split_gate(c):
    w, m = c.w, c.mid
    gap = min(55, w*.12)*(1-c.land+c.out*.8)
    a, b = m-gap, m+gap
    c.fill(BLUE, [(12, 12), (a+7, 12), (a-8, 50), (a+7, 88),
                  (20, 88), (8, 75), (8, 26)])
    c.fill(TEAL, [(b+7, 12), (w-20, 12), (w-8, 25), (w-8, 74),
                  (w-12, 88), (b+7, 88), (b-8, 50)])
    c.line(GOLD, 5, [(10, 52), (10, 25), (20, 12), (a+4, 12)], _ease(c.beat, 0, .95), c.out)
    c.line(MINT, 5, [(w-10, 48), (w-10, 75), (w-20, 88), (b+10, 88)],
           _ease(c.beat, 0, .95), c.out)
    for y in (12, 88):
        c.dot(MILK, m+7, y, 4.6*_ease(c.beat, .88, 1)*(1-c.rest))


@_accent("落针定位", "route", "水滴标记沿左侧落下，触点向外扩出一圈涟漪。", 27, 2,
         ("condition", "item"), .36)
def pin_drop(c):
    x = c.side*.56
    y = 18+25*c.land-4*sin(pi*c.rest)-20*c.out
    r = .76*x
    c.plate(INK, x*.56, 11, 13)
    c.line(JADE, 2, _arc(x, 75, x*(.64+.29*c.rest), ry=4+3*c.rest), 1., c.rest)
    c.fill(MINT, _arc(x, y, r, 135, 405) + [(x, y+31)])
    c.dot(INK, x, y, r*.5)
    c.dot(MILK, x, y, r*.2)


# Timing and thresholds.
@_accent("刻度限位", "signal", "一排刻度逐格展开，金色指针减速停在限位线上。", 30, 2,
         ("condition", "choice"), .46)
def level_stop(c):
    w = c.w
    c.fill(INK, _round(8, 10, w-8, 90, 12))
    stop = 19+(w-38)*.75
    for i in range(21):
        x = 19+(w-38)*i/20
        y = 82 if i % 5 == 0 else 86
        c.line(MINT if i == 15 else DIM, 2, [(x, 90), (x, y)],
               _ease(c.beat, i*.027, .3+i*.027), c.out)
    x = 19+(stop-19)*c.land
    c.fill(GOLD, [(x, 81), (x+8, 95), (x-8, 95)])
    c.line(GOLD, 3, [(stop-9, 11), (stop+9, 11)], _ease(c.beat, .72, 1), c.out)


@_accent("脉冲过线", "signal", "微光掠过底边，在右侧跳出一记波峰后归于平直。", 29, 2,
         ("action", "condition"), .38)
def pulse_trace(c):
    w, x = c.w, c.w-c.side*.66
    c.plate(TEAL, 11, 11, 20)
    c.line(JADE, 3, [(26, 87), (x-9, 87)], _ease(c.beat, 0, .78), c.out)
    c.line(MILK, 3.3, [(26, 87), (x-9, 87)], _ease(c.beat, 0, .78),
           _ease(c.beat, .14, 1))
    paths = [(x-9, 87), (x-4, 63), (x, 86), (x+5, 36), (x+10, 85), (x+14, 85)]
    c.line(MINT, 3.5, paths, _ease(c.beat, .6, 1.17), c.out)
    c.dot(MILK, x+5, 36, 4.5*sin(pi*_ease(c.beat, .98, 1.24)))


@_accent("沙漏计时", "signal", "沙漏半转站稳，砂粒随后流向下半格。", 38, 1,
         ("condition",), .38)
def hourglass_turn(c):
    w, x = c.w, c.side*.55
    a = pi*(1-c.land)
    u = x*.57
    c.fill(PLUM, [(7, 28), (c.side, 11), (w-7, 11), (w-7, 89), (c.side, 89), (7, 72)])

    def turn(i, j):
        return (x+u*(i*cos(a)-j*sin(a)), 50+u*(i*sin(a)+j*cos(a)))

    for sign in (-1, 1):
        c.line(MILK, 2, [turn(-.73, sign), turn(0, 0), turn(.73, sign)])
        c.line(GOLD, 3.4, [turn(-.9, sign), turn(.9, sign)])
    level = .5*(1-c.rest)
    c.fill(GOLD, [turn(-level, -1.4*level), turn(0, 0), turn(level, -1.4*level)])
    c.fill(GOLD, [turn(-.57, .88), turn(.57, .88), turn(0, .88-.47*c.rest)])
    c.line(GOLD, 1.5, [turn(0, 0), turn(0, .72)], _ease(c.rest, 0, .25), _ease(c.rest, .65, 1))


@_accent("灯塔示意", "signal", "信号灯上升、点亮，扇形光芒只展开一次。", 24, 3,
         ("condition", "action"), .34)
def beacon_flare(c):
    w, x = c.w, c.side*.53
    y = 49+16*(1-c.land+c.out)
    c.fill(INK, _round(6, 17, w-6, 88, 14))
    c.fill(HONEY, _round(x*.49, y-12, x*1.51, y+12, 8))
    c.fill(GOLD, _round(x*.56, y-12, x*1.34, y+9, 8))
    c.line(MILK, 2.7, [(x*.8, y-6), (x*.8, y+2)], c.land)
    c.line(DIM, 4, [(x*.36, y+11), (x*1.64, y+11)])
    for i in range(-1, 2):
        angle = i*pi/5
        path = [(x+sin(angle)*x*r, y-cos(angle)*29*r) for r in (.63, 1.21)]
        c.line(GOLD, 3.4, path, _ease(c.beat, .55, 1), c.rest)


@_accent("条件筛选", "signal", "三路细线依次进入筛口，收成一根明亮的引线。", 34, 1,
         ("condition", "choice"), .46)
def filter_lines(c):
    w = c.w
    x = c.side*.59
    c.fill(BLUE, [(12, 10), (w-13, 10), (w-13, 90), (x, 90), (6, 61), (6, 22)])
    for i in range(3):
        xx = x+(i-1)*x*.64
        c.line(MILK, 2.6, [(xx, 23), (xx, 41), (x, 57)],
               _ease(c.beat, i*.13, .7+i*.13), c.out)
    c.fill(MINT, [(x*.18, 39), (x*1.82, 39), (x*1.19, 56),
                  (x*1.19, 64), (x*.81, 64), (x*.81, 56)])
    c.line(MINT, 3.4, [(x, 56), (x, 73), (x+9, 87), (w-22, 87)],
           _ease(c.beat, .88, 1.5), c.out)


# Mechanisms.
@_accent("滑动开关", "mechanism", "短拨杆从低位推到高位，顶边的状态带随之展开。", 25, 2,
         ("choice", "condition", "action"), .34)
def toggle_slide(c):
    w = c.w
    x = c.side*.59
    p = c.land*(1-c.out)
    c.plate(TEAL, x*.45, 11, 30)
    c.fill(SHADE, _round(x*.34, 21, x*1.66, 79, 17))
    c.fill(JADE, _round(x*.42, 23, x*1.58, 77, 17))
    y = 65-30*p
    c.dot(TEAL, x, y+2, x*.5)
    c.dot(MILK, x, y, x*.46)
    c.dot(MINT, x, y, x*.29*p)
    c.line(MINT, 4.8, [(x*1.89, 11), (w-x*1.68, 11)], _ease(c.beat, .82, 1.6), c.out)


@_accent("卡榫锁定", "mechanism", "两只卡爪沿顶轨相向滑行，锁芯在中央弹入槽口。", 28, 2,
         ("condition", "division"), .43)
def latch_lock(c):
    m = c.mid
    c.fill(INK, _round(13, 13, c.w-13, 89, 7))
    c.line(EDGE, 6, [(22, 13), (c.w-22, 13)])
    for sign in (-1, 1):
        x = m+sign*(9+(m-52)*(1-_ease(c.beat, 0, .81)+.55*c.out))
        c.fill(MINT, [(x+sign*30, 8), (x, 8), (x, 17), (x+sign*8, 17),
                      (x+sign*8, 13), (x+sign*30, 13)])
    y = 1+7*_ease(c.beat, .68, 1)-7*c.out
    c.fill(GOLD, _round(m-6, y, m+6, y+10, 3))
    c.line(MILK, 2, [(m-2, y+2), (m+2, y+2)])


@_accent("拉链归拢", "mechanism", "滑块牵引两排错齿咬合，拉片到头后转向下垂。", 34, 2,
         ("pair", "division"), .47)
def zip_join(c):
    w = c.w
    x = 23+(w-53)*c.land
    c.fill(BLUE, _round(10, 10, w-10, 85, 9))
    count = round((w-40)/10)
    for i in range(count):
        xx = 20+i*(w-40)/count
        offset = 1 if i % 2 else -1
        spread = max(0., (xx-x)/w)*5
        y = 87+offset*(1+spread)
        c.fill(MINT if i % 2 else MILK, _round(xx, y-2, xx+6, y+2, 1))
    c.fill(HONEY, _round(x-8, 81, x+7, 94, 4))
    a = _ease(c.beat, .82, 1.26)
    c.line(GOLD, 7, [(x+3, 87), (x+14, 82+10*a)])
    c.dot(HONEY, x+13, 82+10*a, 1.7)


@_accent("链环相扣", "mechanism", "两道开口链环斜向穿入，缺口在交叠处补齐。", 30, 2,
         ("division", "pair", "condition"), .4)
def chain_link(c):
    x = c.side*.55
    c.plate(TEAL, x*.62, 11, 23)
    d = (1-c.land)*11+c.out*13
    for s, color in ((1, MINT), (-1, GOLD)):
        loop = _arc(0, 0, x*.34, 90*s+86, 90*s+446, x*.74, n=38)
        path = [(x+i*.85-j*.52+s*x*.20, 50+i*.52+j*.85-s*(x*.51+d)) for i, j in loop]
        c.line(SHADE, 6, path, .8+.2*c.land)
        c.line(color, 3.5, path, .8+.2*c.land)
        if s == 1:
            near = path[31:36]
    # One crossing passes above the gold ring, the other below.
    c.line(SHADE, 6, near, .68*_ease(c.beat, .58, .86), .32)
    c.line(MINT, 3.5, near, _ease(c.beat, .4, .84))


@_accent("罗盘定向", "mechanism", "指南针先摆过目标角，再小幅回到指向。", 30, 2,
         ("choice", "action"), .37)
def compass_stop(c):
    x = c.side*.55
    a = (-145+110*c.land-12*_ease(c.beat, 1, 1.44))*pi/180
    c.fill(BLUE, _round(x*.73, 11, c.w-x*.8, 89, 10))
    c.dot(INK, x, 50, x*.96)
    c.line(JADE, 2, _arc(x, 50, x*.85, n=48), _ease(c.beat, 0, .82), c.out)
    for sign, color in ((1, GOLD), (-1, MINT)):
        c.fill(color, [(x+x*.88*sign*cos(a), 50+x*.88*sign*sin(a)),
                       (x+x*.24*sin(a), 50-x*.24*cos(a)), (x-x*.24*sin(a), 50+x*.24*cos(a))])
    c.dot(MILK, x, 50, 2.5)


# Spoken cues. These are gestures, never a representation of the source audio.
@_accent("引句开合", "voice", "一对弯引号先后向外旋开，在两端托住引句。", 30, 1,
         ("pair",), .36)
def quote_hooks(c):
    w = c.w
    c.fill(PLUM, _round(14, 13, w-14, 87, 20))
    for s, color in ((1, GOLD), (-1, MINT)):
        u = _ease(c.beat, .26 if s < 0 else 0, 1 if s < 0 else .74)*(1-c.out)
        r = c.side*.19
        for i in (1, 2):
            x = (0 if s == 1 else w) + s*(i*2.42-.73)*r
            y = 50-s*(2+12*u)
            c.line(color, r*.84, _curve((x, y+s*r*2), (x-s*r*1.13, y-s*r),
                                         (x+s*r*.8, y-s*r*2.7)), u)
            c.dot(color, x, y+s*r*2, r)


@_accent("双句回应", "voice", "先露出后方气泡，前一句从中间撑开，两枚对话尾尖错落。", 29, 2,
         ("pair", "division"), .39)
def speech_fold(c):
    w, u = c.w, _ease(c.beat, .16, 1)
    c.fill(_paint(0x137478), _round(21, 7, w-6, 81, 24))
    c.fill(JADE, [(w-61, 74), (w-21, 92), (w-30, 65)])
    y = 9+11*(1-u)+8*c.out
    c.fill(INK, _round(6, y+3, w-15, 87, 27))
    x = .2*w
    c.fill(INK, [(x-10, 83), (x-24, 96), (x+13, 83)])
    c.line(MINT, 2.5, _curve((w-83, 8), (w-7, 0), (w-7, 29)), c.land, c.rest)


@_accent("声纹重拍", "voice", "两端声纹逐根扬起，重拍后回落到安静的短线。", 24, 2,
         ("action", "item"), .35)
def sound_bars(c):
    w = c.w
    c.plate(TEAL, 8, 11, 35)
    for s in (-1, 1):
        for j, peak in enumerate((7, 16, 24, 12, 5)):
            x = (0 if s == 1 else w)+s*c.side*(.23+.175*j)
            u = _ease(c.beat, j*.12, .76+j*.12) * (1-_ease(c.beat, 1.04+j*.09, 1.9+j*.09))
            h = (1.8+u*peak)*(1-c.out)
            c.line(MILK if j == 2 else MINT, 3.3, [(x, 50-h), (x, 50+h)])


@_accent("回声递远", "voice", "一句话向右送出，弧形回声离开末尾逐道消散。", 32, 1,
         ("pair", "item"), .37)
def echo_rings(c):
    w = c.w
    r = c.side*.86
    x = w-r
    c.fill(INK, _round(7, 12, x+7, 88, 17))
    for i in range(3):
        u = _ease(c.beat, .23*i, 1+.23*i)
        dx = (r-8)*(.2+.31*i)*u
        arc = _arc(x-1, 50, dx, -73, 73, 11+20*u)
        c.line((MILK, GOLD, HONEY)[i], 3.5, arc, u, _ease(c.beat, 1.46+i*.23, 2.2+i*.23))


@_accent("瓣页展开", "paper", "折页像手风琴一样展开，折痕逐渐压平，露出连续底边。", 32, 2,
         ("division", "item"), .41)
def crease_fan(c):
    n = 8
    span = (c.w-28)*(.49+.51*c.land-.31*c.out)
    for i in range(n):
        x = c.mid+span*(i/n-.5)
        xx = x+span/n
        d = (-1)**i*(2+7*(1-c.land)+4*c.out)
        c.fill(BLUE if i % 2 else INK, [(x, 13+d), (xx, 13-d), (xx, 87-d), (x, 87+d)])
        c.line(MINT if i % 2 else JADE, 4, [(x, 87+d), (xx, 87-d)], _ease(c.beat, .52+i*.04, .72+i*.04))


# Direction and emphasis.
@_accent("快进引导", "action", "斜切箭身向右推开，箭簇分两拍向前接续。", 23, 3,
         ("action",), .34)
def dart_run(c):
    w = c.w
    x = w-c.side*(1.12-.18*c.land)
    c.fill(BLUE, [(7, 11), (x, 11), (x+13, 50), (x, 89), (7, 89), (20, 50)])
    for i, color in enumerate((JADE, MINT)):
        u = _ease(c.beat, i*.28, .72+i*.28)*(1-c.out)
        a = w-c.side*(.9-.36*i)
        c.line(color, 5.5, [(a, 17), (a+c.side*.32, 50), (a, 83)], u)
    c.line(GOLD, 3.4, [(11, 13), (22, 50), (11, 87)], c.land, c.out)


@_accent("弹簧起步", "action", "左侧弹簧先压紧再释放，将短挡板推到位。", 26, 3,
         ("action", "item"), .42)
def spring_release(c):
    w = c.w
    p = _ease(c.beat, 0, .44)
    u = _ease(c.beat, .44, 1)
    x = c.side*(.8-.41*p+.57*u-.12*sin(pi*c.rest))
    c.fill(TEAL, _round(x, 10, w-7, 90, 8))
    c.line(MILK, 2.5, [(5, 30), (5, 70)])
    springs = [(5, 50)] + [(5+(x-5)*i/6, 50+(-1)**i*10) for i in range(1, 6)] + [(x, 50)]
    c.line(GOLD, 2.7, springs)
    c.line(MINT, 4, [(x, 23), (x, 77)])
    c.line(MINT, 3.2, [(x+6, 13), (w-23, 13)], _ease(c.beat, .81, 1.54), c.out)


@_accent("斜切换段", "action", "三条斜片沿不同方向擦入，拼成一条带斜杠的横幅。", 22, 3,
         ("action", "division"), .35)
def cut_swipe(c):
    w = c.w
    for i, color in enumerate((TEAL, INK, BLUE)):
        y = 11+26*i
        u = _ease(c.beat, .12*i, .76+.12*i)
        left = 22-4*i
        right = w-8-4*i
        d = (right-left-3)*(1-u+c.out*.75)
        if i == 1:
            left += d
        else:
            right -= d
        c.fill(color, [(left, y), (right, y), (right-4, y+26), (left-4, y+26)])
    for x, color in ((20, GOLD), (w-7, MINT)):
        c.line(color, 4, [(x, 11), (x-12, 89)], c.land, c.out)


@_accent("跃点上扬", "action", "一颗点沿弧线轻弹两次，接着跃上右边缘，留下短尾。", 34, 2,
         ("action", "item"), .47)
def launch_arc(c):
    w = c.w
    x = w-c.side*.49
    c.plate(PLUM, 12, 11, 24)
    path = (_curve((23, 90), (w*.24, 77), (w*.5, 90))
            + _curve((w*.5, 90), (w*.77, 78), (x-7, 90))
            + _curve((x-7, 90), (x+9, 56), (x-1, 22)))
    u = _ease(c.beat, 0, 1.41)
    trail = _cut(path, max(0., u-.21), u)
    c.line(HONEY, 2.5, path, u, c.out)
    c.line(GOLD, 4, trail)
    if trail:
        c.dot(MILK, *trail[-1], 4.5)


@_accent("压印星章", "action", "两条绶带滑出，星章转正下压，外圈在接触时收紧。", 29, 3,
         ("item", "action"), .34)
def seal_press(c):
    w, x = c.w, c.side*.55
    r = x*(.68+.18*c.land-.07*c.rest)
    y = 31+13*c.land-6*c.out
    c.plate(INK, x*.7, 12, 8)
    for s in (-1, 1):
        u = _ease(c.beat, 0, .77)*(1-c.out)
        c.fill(HONEY, [(x, y), (x+s*r*.88, y), (x+s*r*.97, y+40*u),
                       (x+s*r*.6, y+34*u), (x+s*r*.23, y+40*u)])
    c.dot(SHADE, x, y+2, r)
    c.fill(GOLD, [(x+r*cos(i*pi/14)*(.93+.07*(-1)**i),
                   y+r*sin(i*pi/14)*(.93+.07*(-1)**i)) for i in range(28)])
    c.dot(HONEY, x, y, r*.68)
    a = -pi/2+.65*(1-c.land)
    c.fill(MILK, [(x+r*cos(a+i*pi/5)*(.4+.18*(-1)**i),
                   y+r*sin(a+i*pi/5)*(.4+.18*(-1)**i)) for i in range(10)])
