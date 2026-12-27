"""One-shot overlays for software demonstrations and horror gameplay.

At 30 fps sample t = frame / (frames - 1). A transition removes the previous
BGR exposure over live footage. An accent sits *under* editable type in the
same 11–89% by 21–79% safe area as scene_accents, on a 3:1 to 7:1 canvas.
Both renderers return independent, straight-alpha uint8 BGRA frames.
"""
from __future__ import annotations

from math import cos, pi, sin

import cv2
import numpy as np

from . import scene_accents, scene_transitions
from .scene_accents import _Canvas, _arc, _curve, _paint, _round
from .scene_transitions import (
    _Exposure, _blur, _clip, _ease, _keep, _mix, _noise, _plate, _ridge, _smooth,
)

_BOTH = ("software", "horror")
TRANSITIONS = {k: dict(v, genres=_BOTH) for k, v in scene_transitions.TRANSITIONS.items()}
# Leave controls and quantitative readouts entirely to the recording.
ACCENTS = {k: dict(v, genres=_BOTH) for k, v in scene_accents.ACCENTS.items()
           if k not in {"toggle_slide", "level_stop"}}


def _effect(catalogue, name, family, description, frames, energy, roles, impact):
    """Register locally. Neither shared renderer nor its catalogue is patched."""
    def register(draw):
        key = draw.__name__
        genre = {"ui": "software", "fear": "horror"}[key.split("_")[0]]
        catalogue[key] = dict(name=name, family=family, description=description,
                              frames=frames, energy=energy, roles=tuple(roles.split()),
                              impact=impact, genres=(genre,))
        return draw

    return register


_ICE = (245, 214, 96)  # BGR
_DARK = (15, 12, 10)
_RUST = (46, 69, 136)


class _Screen(_Exposure):
    """Pixel-centred geometry. The previous recording supplies all imagery."""

    def seam(self, d, img=None, width=.005):
        # A fine cyan edge backed by a dark keyline reads on both app themes.
        px = max(width, 1.7/self.s)
        face = _mix(self.src if img is None else img, _DARK,
                    .42*self.pulse*_ridge(d-px, px*2.8))
        return _mix(face, _ICE, .87*self.pulse*_ridge(d-.42*px, px))

    @_effect(TRANSITIONS, "对照推尺", "layout", "竖直细线匀滑划过，前后两版始终像素对齐。",
             16, 1, "detail return", .50)
    def ui_compare(self):
        d = (self.x - (1.02*self.p-.01))*self.dx
        return self.cast(self.seam(d), d, 1.6/self.s, .027, .23)

    @_effect(TRANSITIONS, "收进坞栏", "window", "旧画面下沿先收窄，沿曲线汇入左下角。",
             18, 2, "return division", .43)
    def ui_dock(self):
        top = self.p**1.55
        v = (self.y-top)/max(.001, 1-top)
        pinch = self.p**1.35+.35*self.pulse*_smooth(v)
        width = np.maximum(.001, 1-pinch)
        u = (self.x-.5+.27*pinch)/width+.5
        d = np.minimum((self.y-top)*self.dy, (.5-np.abs(u-.5))*width*self.dx)
        return self.cast(self.sample(u, v), d, 1.9/self.s, .042)

    @_effect(TRANSITIONS, "逐行重排", "layout", "六道横幅依阅读顺序开始退让，短光边在行末收笔。",
             17, 2, "topic detail", .50)
    def ui_reflow(self):
        row = np.floor(self.y*6)
        front = _smooth((self.t-.108*row)/.46)
        d = (self.x-1.024*front+.012)*self.dx
        return _plate(self.seam(d), _keep(d, 1.8/self.s))

    @_effect(TRANSITIONS, "网点扩选", "grid", "左上角起一排菱形开口，邻格相接后露出整张画布。",
             16, 2, "topic division", .5)
    def ui_lattice(self):
        a, b = self.x*self.dx*5, self.y*self.dy*5
        delay = .24*np.floor(a)/(5*self.dx)+.20*np.floor(b)/(5*self.dy)
        gap = 1.04*_smooth((self.t-delay)/.62)-.02
        d = (np.abs(a % 1-.5)+np.abs(b % 1-.5)-gap)/5
        return _plate(self.seam(d, width=.0035), _keep(d, 1.7/self.s))

    @_effect(TRANSITIONS, "边栏留置", "window", "工作区先退至左侧，上沿与侧边停半拍后各自移开。",
             19, 1, "setting detail", .49)
    def ui_shelf(self):
        horizontal = .155-_ease(self.t, .54, .95)*.17-self.y
        vertical = .235-_ease(self.t, .46, 1)*.25-self.x
        content = 1.01-.79*_ease(self.t, 0, .58)-self.x
        # The moving workspace stops behind the pinned strip, then lets go.
        edge = np.maximum(vertical, content-_ease(self.t, .51, .82)*.25)
        d = np.maximum(edge*self.dx, horizontal*self.dy)
        return self.cast(self.seam(d), d, 1.7/self.s, .039, .25)

    @_effect(TRANSITIONS, "拉出选区", "layout", "一圈虚线沿对角线向外拉开，从选区内部切到下一步。",
             16, 1, "detail topic", .49)
    def ui_marquee(self):
        x, y = self.x-.29, self.y-.37
        a = (np.abs(x)-.735*self.p)*self.dx
        b = (np.abs(y)-.655*self.p)*self.dy
        d = np.maximum(a, b)
        along = np.where(a > b, y*self.dy, x*self.dx)
        ink = _mix(self.src, _DARK, .44*self.pulse*_ridge(d-.006, .013))
        dash = _keep(.013-np.abs((along-.05*self.p) % .046-.023), .004)
        face = _mix(ink, _ICE, dash*self.pulse*_ridge(d-.006, max(.005, 1.6/self.s)))
        return _plate(face, _keep(d+.003, 1.5/self.s))

    @_effect(TRANSITIONS, "分窗联动", "window", "先打开竖直分隔线，再从右窗中部展开横向分区。",
             17, 2, "division detail", .5)
    def ui_elbow(self):
        x = self.x-.39
        split = np.abs(x)-.408*self.p**1.32
        branch = np.abs(self.y-.56)+.012-.602*_ease(self.t, .20, 1)
        d = np.minimum(split*self.dx, np.maximum(-x*self.dx, branch*self.dy))
        return self.cast(self.seam(d), d, 1.7/self.s, .032, .23)

    @_effect(TRANSITIONS, "画布回旋", "window", "以画布左上角为轴转开旧景，底边轻轻脱离。",
             15, 2, "setting topic", .5)
    def ui_pivot(self):
        a = 1.60*self.p
        x, y = self.x*self.dx, self.y*self.dy
        u = (x*cos(a)+y*sin(a))/self.dx
        v = (y*cos(a)-x*sin(a))/self.dy
        d = np.minimum((1-u)*self.dx, v*self.dy)
        return self.cast(self.sample(u, v), d, 1.7/self.s, .046)

    @_effect(TRANSITIONS, "像素归格", "grid", "原图色块在固定方格中聚合，按错落节拍逐格让位。",
             15, 2, "topic division", .5)
    def ui_mosaic(self):
        size = round(15*self.dx), round(15*self.dy)
        small = cv2.resize(self.src, size, interpolation=cv2.INTER_AREA)
        tiles = cv2.resize(small, self.size, interpolation=cv2.INTER_NEAREST)
        delays = np.random.default_rng(701).uniform(0, .66, size[::-1]).astype(np.float32)
        fade = _smooth((self.t-delays)/.34)
        mask = cv2.resize(fade, self.size, interpolation=cv2.INTER_NEAREST)
        return _plate(_mix(self.src, tiles, .8*self.pulse), 1-mask)

    @_effect(TRANSITIONS, "惯性翻滚", "window", "画面从顶边滚入下一步，移动的下沿带一点弹性弧度。",
             13, 3, "topic setting", .49)
    def ui_scroll(self):
        bow = self.pulse*(.092-.48*(self.x-.5)**2)
        d = self.y-self.p-bow
        v = self.y-self.p-bow*_ridge(d, .42)
        moving = cv2.blur(self.src, (1, 1+round(.011*self.h*self.pulse)))
        return self.cast(self.sample(self.x, v, moving), d, self.ay, .057, .39)

    @_effect(TRANSITIONS, "闭目再睁", "senses", "视野上下合拢，暗处停一瞬，再从弧形窄缝睁眼。",
             20, 2, "setting return", .62)
    def fear_blink(self):
        crease = self.y-.46+.14*(self.x-.5)**2
        curve = .19*(2*self.x-1)**2
        shut = _ease(self.t, 0, .42)
        opening = _ease(self.t, .36, 1)
        covered = _keep(np.abs(crease)+curve*(1-shut)-.84*(1-shut)+.041*shut, .087)
        veil = _mix(self.src, _DARK, covered*.96)
        d = np.abs(crease)+curve*opening-.87*opening
        return _plate(veil, 1-opening*.17-.83*_keep(-d, .086)*_ease(opening, 0, .08))

    @_effect(TRANSITIONS, "锁孔窥光", "threshold", "先从圆孔和下方狭缝窥见新景，接着穿过暗边。",
             21, 2, "setting detail", .57)
    def fear_keyhole(self):
        u, v = (self.x-.49)*self.dx, (self.y-.4)*self.dy
        extent = np.hypot(.51*self.dx, .60*self.dy)
        r = (.16*self.p+.84*self.p**2.1)*extent
        circle = np.hypot(u, v)-r
        slot = np.maximum(np.abs(u)-(.24*r+.19*v), np.maximum(-v, v-3*r))
        d = np.minimum(circle, slot)
        face = _mix(self.push(.18*self.p, .49, .4), _DARK, .81*self.pulse*_ridge(d, .18))
        return _plate(face, _keep(d, .015+.022*self.p))

    @_effect(TRANSITIONS, "暗处残像", "senses", "旧景轻微下坠，原有亮部拖出冷色余影，四周先退。",
             20, 1, "return detail", .5)
    def fear_afterimage(self):
        gray = cv2.cvtColor(self.src, cv2.COLOR_BGR2GRAY)
        glow = _blur(gray, self.s*.015).astype(np.float32)/255
        fall = .039*self.p
        trail = self.sample(self.x, self.y-fall)
        cool = cv2.transform(trail, np.diag([.98, .84, .65]))
        face = _mix(self.src, cool, .64*self.pulse)
        edge = np.hypot((self.x-.5)*.73, self.y-.48)
        lag = .57*(glow-glow.mean())-.69*(edge-.32)
        return _plate(face, 1-_smooth(self.t-self.pulse*lag))

    @_effect(TRANSITIONS, "冷凝下坠", "weather", "上沿暗痕聚成不等长的水珠，沿湿边缓缓落下。",
             21, 2, "setting division", .52)
    def fear_drip(self):
        # Run the film down in broad scallops, with a few faster rivulets.
        wave = _noise((self.w, 1), round(6*self.dx), 1, 707)
        ahead = .080*wave-.053
        for center, width, reach in ((.076, .028, .12), (.23, .055, .24), (.34, .019, .14),
                                     (.51, .046, .17), (.74, .024, .23), (.86, .03, .12)):
            ahead += reach*_ridge(self.x-center, width)
        d = self.y-1.08*self.p+.04-self.pulse*ahead
        drag = .092*self.pulse*_ridge(d, .15)
        face = _mix(self.sample(self.x, self.y-drag), _DARK, .71*_ridge(d, .067))
        return _plate(face, _keep(d, .041))

    @_effect(TRANSITIONS, "灯晕熄灭", "senses", "照明范围收回偏右的光心，圈外的暗纹先融入新景。",
             20, 1, "return setting", .46)
    def fear_moth(self):
        u, v = self.x-.61, self.y-.43
        r = np.hypot(u, v)+.047*_noise(self.size, 7, 6, 711)
        dim = _smooth((r-.59+.71*self.p)/.38)
        face = _mix(self.src, _DARK, .65*self.pulse*dim)
        return _plate(face, 1-_smooth(self.t+self.pulse*(r-.37)))

    @_effect(TRANSITIONS, "廊道坍缩", "threshold", "四面暗角沿透视线收向远处，旧景向纵深退去。",
             19, 3, "setting topic", .44)
    def fear_corridor(self):
        x, y = self.x-.45, self.y-.41
        a, b = np.abs(x)*.92, np.abs(y)
        r = np.maximum(a, b)
        depth = 1.08*self.p**1.3
        d = .65*(1-depth)-r
        rays = _ridge(a-b, .064)*self.pulse
        scale = 1+depth*(1.28-1.72*r)
        face = self.sample(.45+x*scale, .41+y*scale)
        face = _mix(face, _DARK, self.pulse*_keep(.14-d, .25)*(.86-.26*rays))
        return _plate(face, _keep(d, .079))

    @_effect(TRANSITIONS, "裂隙蔓延", "threshold", "三道细裂在偏左处交汇，沿不规则断面逐渐分离。",
             16, 3, "topic division", .47)
    def fear_rift(self):
        u, v = self.x-.44, self.y-.54
        noise = .027*_noise(self.size, 10, 12, 719)+.007*_noise(self.size, 43, 47, 720)
        a = np.maximum(np.abs(u+.23*v+noise), v)
        b = np.maximum(np.abs(v-.46*u-noise)*.92, -u)
        c = np.maximum(np.abs(v+.82*u+noise)*.79, u)
        d = np.minimum(np.minimum(a, b), c)-.68*self.p**1.58+.008
        face = _mix(self.src, _DARK, .78*self.pulse*_ridge(d, .067))
        face = _mix(face, _RUST, .54*self.pulse*_ridge(d-.009, .009))
        return _plate(face, _keep(d, .019))

    @_effect(TRANSITIONS, "低雾漫顶", "weather", "两层贴地雾先后升起，远处的轮廓在雾后变软。",
             21, 1, "setting return", .5)
    def fear_flood(self):
        low = _noise(self.size, 5, 9, 727)
        high = _noise(self.size, 12, 21, 728)
        d = 1.17-self.y-1.34*self.p+(.14*low+.045*high)*self.pulse
        face = _mix(self.src, _blur(self.src, self.s*.019), _ridge(d, .42))
        face = _mix(face, (69, 63, 49), .54*self.pulse*_ridge(d-.053*low, .3))
        return _plate(face, .58*_keep(d+.08, .21)+.42*_keep(d-.1, .35))

    @_effect(TRANSITIONS, "磁带失步", "signal", "失步带从画面上部向两端滚开，原有扫描行在带内错开后消退。",
             15, 3, "topic detail", .49)
    def fear_tracking(self):
        d = np.abs(self.y-.34)+.026-.766*self.p**1.42
        wobble = _noise((1, self.h), 1, 67, 731)
        band = _ridge(d-.028, .126)*self.pulse
        offset = (.086*wobble+.03*np.sin(67*d))*band
        face = self.sample(self.x+offset, self.y-.31*offset)
        face = _mix(face, _DARK, .59*band)
        return _plate(face, _keep(d+.064*wobble*self.pulse, .049))

    @_effect(TRANSITIONS, "斜影摆渡", "threshold", "近处暗影绕上方支点摆过，半影随距离渐宽。",
             18, 2, "setting division", .49)
    def fear_pendulum(self):
        angle = 1.95*(self.p-.5)
        d = (.64-self.x)*cos(angle)-(self.y+.58)*sin(angle)
        soft = .077+.19*self.y
        face = _mix(self.src, _blur(self.src, .016*self.s), _ridge(d, .31)*self.pulse)
        face = _mix(face, _DARK, .82*_ridge(d-.03, soft+.11)*self.pulse)
        return _plate(face, _keep(d, soft))


def render_transition(key: str, outgoing: np.ndarray, t: float) -> np.ndarray:
    """Overlay the previous uint8 BGR frame on the next live shot."""
    if key not in TRANSITIONS:
        raise KeyError(key)
    if key in scene_transitions.TRANSITIONS:
        return scene_transitions.render_transition(key, outgoing, t)
    if (not isinstance(outgoing, np.ndarray) or outgoing.dtype != np.uint8
            or outgoing.ndim != 3 or outgoing.shape[2] != 3 or not outgoing.size):
        raise ValueError("转场需要非空的 uint8 BGR 三通道画面")
    t = float(t)
    if not np.isfinite(t):
        raise ValueError("转场进度需要有限数值")
    if t <= 0:
        return cv2.cvtColor(outgoing, cv2.COLOR_BGR2BGRA)
    if t >= 1:
        return np.zeros((*outgoing.shape[:2], 4), np.uint8)
    frame = getattr(_Screen(outgoing, t), key)()
    # Clear fractional coverage at raster edges during sub-frame seeks.
    if t < .05:
        k = _ease(t, 0, .05)
        frame = cv2.addWeighted(cv2.cvtColor(outgoing, cv2.COLOR_BGR2BGRA),
                                1-k, frame, k, 0.)
    elif t > .95:
        frame[:, :, 3] = cv2.convertScaleAbs(frame[:, :, 3], alpha=_ease(1-t, 0, .05))
    return frame


# Premultiplied paint for the existing supersampled heading canvas.
_NAVY = _paint(0x08192D, 239)
_SLATE = _paint(0x14233B, 240)
_PURPLE = _paint(0x211E42, 238)
_CYAN = _paint(0x63DCFF)
_SKY = _paint(0x3179B3)
_LILAC = _paint(0xB6A3FF)
_LEMON = _paint(0xFFE292)
_PAPER = _paint(0xEBFAFF)
_COAL = _paint(0x0E1115, 237)
_BARK = _paint(0x1F1315, 237)
_COLD = _paint(0x0D1C21, 240)
_TIN = _paint(0x547582)
_FOG = _paint(0xAECBD0)
_BONE = _paint(0xEEE1C9)
_COPPER = _paint(0xAB5539)
_EMBER = _paint(0xFFA471)


class _Heading(_Canvas):
    """Keep the action on the outer rails, away from the editable text."""

    @_effect(ACCENTS, "吸附对齐", "layout", "两枚斜角沿底轨滑到中线，触碰时短暂挑起一道亮边。",
             25, 2, "action condition", .39)
    def ui_magnet(self):
        m = self.mid
        self.plate(_NAVY, 9, 12, 6)
        travel = 1-self.land+.36*self.out
        for s, color in ((-1, _CYAN), (1, _LILAC)):
            x = m+s*(6+(m-26)*travel)
            self.line(_SKY, 2, [(m+s*(m-13), 87), (m, 87)])
            self.line(color, 4, [(x+s*29, 87), (x, 87), (x+s*6, 95)])
            self.line(color, 3, [(m+s*38, 12), (m+s*5, 12)], self.land, self.out)
        self.line(_PAPER, 3, [(m, 95), (m, 82)], _ease(self.beat, .76, 1), self.rest)

    @_effect(ACCENTS, "套索绕线", "gesture", "一笔绕出不规则小环，收窄绳结后从下方引出长尾。",
             32, 1, "item condition", .43)
    def ui_lasso(self):
        x = self.side*.56
        self.plate(_PURPLE, x*.46, 11, 21)
        path = (_curve((x*.27, 54), (x*.19, 16), (x, 24))
                + _curve((x, 24), (x*2.42, 36), (x*1.44, 59))
                + _curve((x*1.44, 59), (-x*.09, 77), (x*.27, 49))
                + _curve((x*.27, 49), (x*.44, 87), (2*x, 88)))
        self.line(_LILAC, 3.5, path, self.land, self.out)
        self.line(_CYAN, 2.5, _curve((2*x, 88), (self.mid, 98), (self.w-22, 85)),
                  _ease(self.beat, .93, 1.68), self.out)
        self.dot(_LEMON, .4*x, 59, 4*self.land)

    @_effect(ACCENTS, "菱点入拍", "motion", "菱形沿下沿加速，越过浅弧后转正落在中心。",
             28, 2, "action item", .42)
    def ui_keyframe(self):
        m, w = self.mid, self.w
        self.fill(_SLATE, [(8, 23), (21, 10), (w-7, 10), (w-7, 76), (w-20, 89), (8, 89)])
        self.line(_SKY, 2.6, [(20, 88), (w-20, 88)])
        p = self.land+self.out
        x = 24+(m-24)*p
        y = 89-1.75*abs(sin(pi*p))
        self.line(_CYAN, 2, [(24, 88), (x, y)], 1, self.out)
        for radius, color in ((6.7, _LEMON), (3.1, _NAVY)):
            self.fill(color, [(x+radius*cos(i*pi/2+pi*p), y+radius*sin(i*pi/2+pi*p))
                              for i in range(4)])
        self.line(_LEMON, 3, [(m-31, 10), (m+31, 10)], self.land, self.rest)

    @_effect(ACCENTS, "分层抬升", "layout", "三层薄片从同一处逐张升起，底边也跟着错开。",
             31, 2, "item division", .43)
    def ui_layers(self):
        w, x = self.w, self.side*.55
        for i, color in enumerate((_SKY, _PURPLE, _NAVY)):
            offset = (2-i)*4*self.land
            self.fill(color, _round(14-offset, 11+offset, w-7-offset, 86+offset, 9))
        for i, color in enumerate((_SKY, _LILAC, _CYAN)):
            u = _ease(self.beat, .16*i, .68+.16*i)*(1-self.out)
            y = 60-(16*i-7)*u
            self.fill(color, [(x*.17, y), (x, y-8), (x*1.83, y), (x, y+8)])
            self.line(_PAPER, 1.4, [(x*.17, y), (x, y+8), (x*1.83, y)], u)

    @_effect(ACCENTS, "曲线展柄", "motion", "底边中点的两根切线转开，曲线随切线改变弧度。",
             34, 1, "condition item", .44)
    def ui_anchor(self):
        w, m = self.w, self.mid
        self.plate(_PURPLE, 11, 10, 17)
        dy = 6-12*self.land+6*self.out
        for s in (-1, 1):
            end = m+s*(m-22)
            arm = (m+s*(m-24)*.48, 88+s*dy)
            self.line(_LILAC, 1.6, [(m, 88), arm], self.land)
            self.dot(_LILAC, *arm, 3.1*self.land)
            self.line(_CYAN, 3.2, _curve((m, 88), arm, (end, 88-s*5)),
                      _ease(self.beat, .12, 1.21), self.out)
        self.fill(_PAPER, _round(m-4, 84, m+4, 92, 1))
        self.line(_SKY, 2, [(26, 10), (w-26, 10)], self.land, self.rest)

    @_effect(ACCENTS, "缩进接续", "layout", "外层直角先落笔，再向内折出两层逐级缩进的线。",
             29, 1, "division pair", .45)
    def ui_indent(self):
        x, w = self.side, self.w
        self.fill(_SLATE, [(6, 10), (w-19, 10), (w-7, 22), (w-7, 88),
                           (x, 88), (x, 78), (6, 78)])
        for i, color in enumerate((_CYAN, _LILAC, _LEMON)):
            u = _ease(self.beat, i*.22, .56+i*.22)
            a, y = x*(.25+.25*i), 35+i*18
            self.line(color, 3, [(a, y-17), (a, y), (a+x*.26, y)], u, self.out)
        self.line(_LEMON, 2, [(x, 72), (x, 88), (w-18, 88)],
                  _ease(self.beat, .95, 1.66), self.out)

    @_effect(ACCENTS, "双轨环行", "motion", "两个细环从同一平面转开，光点沿各自的斜轨穿行。",
             36, 2, "pair action", .42)
    def ui_orbit(self):
        x = self.side*.56
        self.plate(_NAVY, x*.65, 11, 32)
        for s, color in ((-1, _LILAC), (1, _CYAN)):
            a = .39*s*self.land
            def orbit(v):
                dx, dy = x*.49*cos(v), x*sin(v)
                return x+dx*cos(a)-dy*sin(a), 50+dx*sin(a)+dy*cos(a)
            self.line(color, 2, [orbit(i*pi/25) for i in range(51)], self.land, self.out)
            self.dot(_PAPER, *orbit(pi*(1.5*self.beat+s*.5)), 3.7)
        self.dot(_LEMON, x, 50, 3.7*self.land)

    @_effect(ACCENTS, "交角裁切", "layout", "对角两把裁尺滑入，伸出的端头在相交后收短。",
             25, 2, "condition action", .36)
    def ui_crop(self):
        w = self.w
        self.plate(_SLATE, 15, 12, 2)
        d = 6*(1-self.land+self.out)
        for sign, color in ((1, _CYAN), (-1, _LILAC)):
            x = 18 if sign == 1 else w-18
            y = 85 if sign == 1 else 15
            self.line(color, 4, [(x+sign*d, y-51*sign), (x+sign*d, y+sign*(9-6*self.rest))])
            self.line(_PAPER, 3, [(x-10*sign, y-d*sign), (x+55*sign, y-d*sign)],
                      self.land, self.out)

    @_effect(ACCENTS, "双线编合", "motion", "两道色线在下沿交织，错开的末端收束成一根线。",
             33, 2, "pair division", .41)
    def ui_weave(self):
        self.plate(_PURPLE, 9, 11, 13)
        amplitude = 5*(1-.87*self.rest)
        for s, color in ((-1, _LILAC), (1, _CYAN)):
            path = [(16+(self.w-32)*i/96, 88+s*amplitude*sin(pi*i/16)) for i in range(97)]
            self.line(color, 3.3, path, _ease(self.beat, .07*(s+1), 1), self.out)
        self.dot(_PAPER, self.w-16, 88, 4.1*self.land)

    @_effect(ACCENTS, "色页扇开", "gesture", "几枚窄色片绕左下端依次扇开，在同一轴心合拢。",
             31, 2, "choice item", .43)
    def ui_fan(self):
        x = self.side*.55
        self.plate(_NAVY, x*.65, 11, 13)
        for i, color in enumerate((_SKY, _LILAC, _LEMON, _CYAN)):
            turn = _ease(self.beat, i*.12, .64+i*.12)*(1-self.out)
            a = (i-1.5)*.22*turn
            self.fill(color, [(x+u*cos(a)-v*sin(a), 69+v*cos(a)+u*sin(a))
                              for u, v in _round(-4.4, -x*1.65, 4.4, 4.4, 2)])
        self.dot(_NAVY, x, 69, 2.7)

    @_effect(ACCENTS, "远近落步", "senses", "底边的两处浅痕先后受力，椭圆余震从远到近扩散。",
             34, 2, "action pair", .46)
    def fear_footfall(self):
        w = self.w
        self.fill(_COLD, [(7, 15), (w-18, 11), (w-6, 77), (w-26, 87), (12, 89)])
        for i, amount in enumerate((.33, .63)):
            x = w*amount
            pulse = _ease(self.beat, .08+i*.57, .41+i*.57)
            decay = _ease(self.beat, .32+i*.57, 1.39+i*.57)
            radius = (18+48*decay)*(1+i*.38)
            arc = _arc(x, 87, radius, 0, 360, 3+3*decay, n=48)
            self.line(_FOG if i else _TIN, 2.4, arc, pulse, decay**2)
            self.line(_BONE, 3.2, [(x-radius*.7, 87), (x+radius*.7, 87)], pulse, decay)

    @_effect(ACCENTS, "屏息收音", "senses", "两束气流从左右收进狭缝，停住片刻后轻轻舒开。",
             37, 1, "condition item", .46)
    def fear_hush(self):
        w, x = self.w, self.side*.54
        self.plate(_COLD, 11, 12, 25)
        gap = 4+19*(1-self.land+.31*self.rest+.73*self.out)
        for cx, s in ((x, 1), (w-x, -1)):
            for v in (-1, 1):
                path = _curve((cx-s*x*.71, 50+v*gap), (cx, 50), (cx+s*x*.74, 50+v*gap))
                self.line(_FOG, 2.7, path)
            self.line(_BONE, 2, [(cx-x*.57, 50), (cx+x*.57, 50)],
                      _ease(self.beat, .42, .97), self.rest)
        self.line(_TIN, 2, [(x, 11), (w-x, 11)], self.land, self.out)

    @_effect(ACCENTS, "崩边细裂", "fracture", "细裂沿下沿折行，在偏右处岔开，两枚小碎屑稍后落下。",
             25, 3, "action condition", .34)
    def fear_fracture(self):
        w = self.w
        self.fill(_BARK, [(8, 14), (w*.36, 10), (w*.41, 13), (w-7, 10),
                          (w-11, 86), (.76*w, 90), (.43*w, 85), (8, 88)])
        crack = [(w*f, y) for f, y in ((.07, 88), (.36, 85), (.38, 91), (.58, 84),
                                        (.565, 88), (.68, 87), (.73, 82), (.91, 87))]
        self.line(_COPPER, 4, crack, self.land, self.out)
        self.line(_BONE, 2, crack, self.land, self.rest)
        self.line(_EMBER, 2.6, [(w*.68, 87), (w*.65, 93), (w*.78, 92)],
                  _ease(self.beat, .73, 1.22), self.out)
        for i in (0, 1):
            x = w*(.37+.35*i)
            y = 89+(7-2*i)*self.rest
            self.fill(_EMBER, [(x, y), (x-5, y-4), (x+6, y-3)])

    @_effect(ACCENTS, "灯芯余烬", "weather", "一线微火沿上沿退去，角落的余烬落入暗处。",
             35, 1, "division item", .45)
    def fear_wick(self):
        w, x = self.w, self.side*.55
        self.plate(_BARK, 9, 11, 8)
        path = _curve((w-13, 12), (x*2, 3), (x, 16))
        self.line(_COPPER, 3, path, 1, self.land)
        self.line(_EMBER, 2.5, path, self.land, _ease(self.beat, .28, 1.36))
        for i in range(6):
            u = _ease(self.beat, .68+.13*i, 1.63+.13*i)
            a = x+(.59*x)*sin(i*4+u*3)
            y = 16+(46+i*5)*u
            self.dot(_EMBER if i % 2 else _COPPER, a, y, (2.2+i*.28)*sin(pi*u))

    @_effect(ACCENTS, "霜枝爬升", "weather", "冷色霜枝沿两侧逆向生长，末端依次分出细小冰叉。",
             36, 1, "item condition", .44)
    def fear_chill(self):
        self.plate(_COLD, 11, 12, 7)
        for x, s in ((self.side*.55, 1), (self.w-self.side*.55, -1)):
            stem = [(x-s*6, 89), (x, 56), (x-s*3, 34), (x+s*6, 8)]
            self.line(_FOG, 2.5, stem, self.land, self.out)
            for i in range(6):
                y = 79-11*i
                left = (1 if i % 2 else -1)*s
                a = x-s*3
                self.line(_BONE if i % 2 else _TIN, 2.3,
                          [(a, y), (a+left*8, y-8), (a+left*9, y-14)],
                          _ease(self.beat, .09+.13*i, .52+.13*i), self.out)

    @_effect(ACCENTS, "悬滴坠落", "weather", "上沿积起一滴冷水，拉丝断开，落在左下角溅出细弧。",
             32, 2, "item action", .42)
    def fear_drizzle(self):
        x = self.side*.56
        self.plate(_COLD, x*.66, 12, 13)
        pull = _ease(self.beat, 0, .47)
        fall = _ease(self.beat, .45, 1)
        y = 14+13*pull+56*fall
        r = (3+3.2*pull)*(1-_ease(self.beat, .95, 1.19))
        self.line(_TIN, 2.5, [(x, 13), (x, y)], 1, _ease(self.beat, .34, .64))
        self.fill(_FOG, [(x, y-r*2.6)]+_arc(x, y, r, -30, 210))
        self.dot(_BONE, x-r*.38, y-r*.22, r*.31)
        ripple = _ease(self.beat, .94, 1.8)
        self.line(_FOG, 2.6, _arc(x+39*ripple, 87, 8+43*ripple, 180, 540, 3+3*ripple),
                  _ease(self.beat, .83, 1.14), ripple**2)
        splash = _ease(self.beat, .96, 1.63)
        for sign in (-1, 1):
            self.dot(_BONE, x+sign*.65*x*splash, 82-17*sin(pi*splash), 2.4*sin(pi*splash))

    @_effect(ACCENTS, "巡光掠顶", "senses", "像手电余光一样的窄光束扫过上沿，在另一端缩短消失。",
             32, 1, "choice item", .42)
    def fear_beam(self):
        w = self.w
        self.fill(_COAL, [(8, 9), (w-20, 13), (w-6, 23), (w-12, 87), (8, 90)])
        start = 14+(w-28)*_ease(self.beat, .34, 1.88)
        end = 14+(w-28)*_ease(self.beat, 0, 1.34)
        self.fill(_TIN, [(start, 12), (end, 5), (end, 17)])
        self.line(_FOG, 2.4, [(start, 12), (end, 10)])
        self.line(_BONE, 3, [(end, 5), (end, 17)])
        self.line(_TIN, 2.2, [(w-13, 86), (18, 89)], self.land, self.rest)

    @_effect(ACCENTS, "断线反弹", "fracture", "绷紧的细线在左侧断开，两端弯曲回弹，末梢散开。",
             27, 3, "action division", .38)
    def fear_unravel(self):
        w = self.w
        self.plate(_BARK, 8, 11, 5)
        center = w*.39
        recoil = _ease(self.beat, .72, 1.15)
        slack = 1-self.land+.77*sin(pi*self.rest)
        for s, x in ((1, w-13), (-1, 13)):
            tip = center+s*w*.19*recoil
            y = 88+s*4*recoil
            line = _curve((x, 87), ((x+tip)*.5, 86+8*slack), (tip, y))
            self.line(_COPPER, 4.2, line, 1, self.out)
            self.line(_BONE, 1.8, line, 1, self.out)
            for j in (-1, 0, 1):
                self.line(_EMBER, 2, [(tip, y), (tip-s*(21-abs(j)*6), y+4*j)], recoil)

    @_effect(ACCENTS, "木板闷响", "fracture", "三条竖向木纹受力倾斜，错拍弹回，顶边落下少量粉屑。",
             26, 3, "action condition", .36)
    def fear_knock(self):
        x = self.side*.54
        self.fill(_BARK, [(x, 8), (self.w-8, 14), (self.w-12, 88), (7, 86)])
        for i in range(3):
            u = _ease(self.beat, .14*i, .71+.14*i)
            a = x+(i-1)*x*.48
            d = (5-i)*sin(pi*u)-3*sin(pi*self.rest)
            self.line((_COPPER, _BONE, _EMBER)[i], 3.2,
                      [(a+d, 24+i*3), (a-d, 58), (a-2, 83-7*i)], u, self.out)
            self.dot(_FOG, x*(.5+.4*i), 12+24*self.rest, 2.1*sin(pi*self.rest))

    @_effect(ACCENTS, "门缝合暗", "threshold", "一线暖光从左侧三角缝透入，随门扇合拢而熄灭。",
             36, 1, "division condition", .43)
    def fear_hinge(self):
        w, x = self.w, self.side
        self.plate(_COAL, 13, 12, 3)
        angle = (1-.82*self.land)*(1-self.rest)
        a, b = x*.25, x*(.36+.58*angle)
        self.fill(_COPPER, [(a, 15), (b, 25), (b, 82), (a, 86)])
        self.line(_BONE, 2.7, [(a, 15), (a, 86)], 1, self.rest)
        self.fill(_EMBER, [(a, 86), (b, 82), (b+w*.38*angle, 92)])


def render_accent(key: str, size: tuple[int, int], t: float) -> np.ndarray:
    """Draw a heading backing at (width, height), leaving both endpoints clear."""
    spec = ACCENTS[key]
    if key in scene_accents.ACCENTS:
        return scene_accents.render_accent(key, size, t)
    w, h = size
    if min(w, h) <= 0 or not np.isfinite(t):
        raise ValueError("重点提示需要正尺寸与有限时刻")
    if t <= 0 or t >= 1:
        return np.zeros((h, w, 4), np.uint8)
    canvas = _Heading(size, t, spec["impact"])
    getattr(canvas, key)()
    return canvas.finish()
