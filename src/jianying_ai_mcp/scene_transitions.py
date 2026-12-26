"""Thirty-fps room changes under the speaker and captions.

The outgoing room is a single BGR exposure. Each call returns an independent
straight-alpha plate for scene_frames.encode_layer. The space revealed between
shapes belongs to the incoming *live* track, including during optical effects.
"""
from __future__ import annotations

from math import cos, pi, sin

import cv2
import numpy as np


def _spec(name, family, description, frames, energy, roles, impact):
    return dict(name=name, family=family, description=description, frames=frames,
                energy=energy, roles=tuple(roles.split()), impact=impact)


# impact is a fraction of the interval from frame zero to frame (frames - 1).
# Each key names its own motion in _Exposure below.
TRANSITIONS: dict[str, dict] = {
    "focus_pull": _spec("焦外呼吸", "camera", "焦点向后移，旧景微微放大，边角先散开。",
                        16, 1, "setting return", .53),
    "rail_post": _spec("掠过廊柱", "camera", "镜头横移，虚焦的近柱比远景更快掠过镜前。",
                       14, 2, "setting division", .50),
    "whip_pan": _spec("甩镜跟拍", "camera", "横摇加速，旧景拖成水平光迹，从一侧甩出。",
                      10, 3, "setting topic", .56),
    "crash_dolly": _spec("推入近景", "camera", "沿上三分点快速推进，径向拖影向四边展开。",
                         12, 3, "detail topic", .54),
    "tilt_plane": _spec("移轴留焦", "camera", "俯仰镜头把实焦压成一条斜带，焦带滑出画面。",
                        17, 1, "detail return", .43),
    "lens_drop": _spec("透镜取景", "glass", "上方一点先聚光放大，圆弧折射带向画外扩张。",
                       17, 2, "detail setting", .40),
    "prism_walk": _spec("棱镜移光", "glass", "一块斜切棱镜横穿画幅，两个切面各借走一段旧景。",
                        14, 2, "division detail", .51),
    "fluted_glass": _spec("长虹退雾", "glass", "竖纹玻璃从中缝向两边退去，纹路逐列拉直。",
                          16, 2, "setting topic", .46),
    "waterline": _spec("浮出水面", "glass", "弯月形水面向下退，倒影沿水线短促起伏。",
                       18, 2, "setting return", .44),
    "split_diopter": _spec("分焦对开", "glass", "两枚相切的半镜沿斜轴分离，留下一道渐宽的透光缝。",
                           15, 2, "detail division", .39),
    "folio_curl": _spec("斜角揭页", "paper", "从右上掀起纸角，纸背绕斜折线回卷，投下窄影。",
                        19, 2, "division topic", .49),
    "deck_lift": _spec("提起相片", "paper", "满幅画面退成有白边的照片，略作停顿再斜提离桌。",
                       21, 2, "return division", .58),
    "torn_fiber": _spec("毛边撕纸", "paper", "从中间撕开一条带纸纤维的口子，纸片错位分离。",
                        16, 3, "topic division", .39),
    "spine_fold": _spec("书脊合拢", "paper", "书页从左右立起，两面向留在原处的书脊合拢。",
                        18, 2, "return division", .55),
    "contact_strip": _spec("底片过片", "paper", "旧景收进有齿孔的胶片条，片门将它向上抽走。",
                           17, 3, "topic detail", .56),
    "lintel_pass": _spec("穿过门廊", "architecture", "朝偏左的消失点推进，门楣和两侧内墙向外掠过。",
                         19, 2, "setting topic", .48),
    "sliding_wall": _spec("错层移门", "architecture", "窄扇先走，宽扇随后滑开，露出两层门框之间的新空间。",
                          16, 2, "setting division", .49),
    "corner_turn": _spec("转过墙角", "architecture", "转弯时旧景向侧面透视收窄，一线墙角的反光跟着退场。",
                         15, 2, "setting return", .50),
    "lift_shaft": _spec("升降换层", "architecture", "旧景随升降梯上行，近处楼板带着底面的反光经过。",
                        15, 3, "setting topic", .47),
    "light_well": _spec("天井落光", "architecture", "一束梯形天光从上沿落入，向两侧撑开至满幅。",
                        18, 1, "setting detail", .44),
    "ink_bloom": _spec("水墨洇开", "organic", "几个墨点先后落下，纤维间的湿边连成一片。",
                       20, 2, "division topic", .45),
    "silk_draw": _spec("绸幕收束", "organic", "柔软的褶线向侧上方聚拢，幕布下摆稍迟才跟上。",
                       20, 2, "setting division", .51),
    "leaf_shade": _spec("叶影掩映", "organic", "失焦的长叶从画外相继扫入，叶影交叠处先透出新景。",
                        19, 1, "setting return", .48),
    "coast_mist": _spec("雾层消散", "organic", "横向雾层在远处散开，近处薄雾沿地平线退去。",
                        21, 1, "setting return", .45),
    "dry_brush": _spec("枯笔铺色", "organic", "宽笔折返铺过三道，笔锋露出长短不同的细丝。",
                       19, 3, "division topic", .49),
    "iris_blades": _spec("叶片开光", "mechanism", "七片金属光圈叶旋开，斜切边依次掠过高光。",
                         16, 3, "topic detail", .41),
    "louvers": _spec("百叶转轴", "mechanism", "几排宽叶从上到下依次翻转，边缘收成细线。",
                     16, 2, "setting division", .52),
    "reel_wind": _spec("卷轴收画", "mechanism", "画面从下沿绕上水平卷筒，卷筒越卷越厚。",
                       18, 2, "return topic", .48),
    "concertina": _spec("折板归拢", "mechanism", "错落折板绕纵轴依次折向左侧，迎光面与背光面交替收起。",
                        18, 3, "division topic", .53),
    "eccentric_cam": _spec("偏心扫臂", "mechanism", "以画幅外的一点为轴，宽弧形挡片转过画面。",
                           14, 2, "division detail", .50),
    "silver_print": _spec("银盐显影", "darkroom", "原景高光先褪去，深色轮廓在银灰调中多留片刻。",
                          16, 1, "return setting", .49),
    "edge_trace": _spec("线稿留影", "darkroom", "色块先退，保留物体真实边线，细线最后消隐。",
                        16, 1, "return", .43),
    "light_leak": _spec("暗房漏光", "darkroom", "一束暖色斜光从边角渗入，反射光斑随之离开。",
                        17, 1, "return setting", .51),
    "grain_scatter": _spec("银砂离散", "darkroom", "细密乳剂从下往上松开，颗粒沿斜向漂散。",
                           18, 2, "detail division", .49),
    "film_burn": _spec("片基熔边", "darkroom", "片基从左下起卷，琥珀色的热边绕过不规则缺口。",
                       17, 3, "topic division", .49),
    "triptych": _spec("三联留幅", "editorial", "上下两幅反向滑离，中段停留一拍再向内收窄。",
                      17, 2, "division detail", .45),
    "survey_crop": _spec("取样裁框", "editorial", "四角取景标记向一处细节聚拢，裁框收成一个点。",
                         15, 1, "detail return", .49),
    "index_tab": _spec("抽出索引", "editorial", "圆角页签先从右边缘显形，再牵引索引页斜向抽离。",
                       17, 2, "topic division", .53),
    "cut_grid": _spec("版面移交", "editorial", "大小不等的版块沿各自装订边收起，留出交错的负形。",
                      18, 2, "division topic", .51),
    "matte_bars": _spec("宽银幕开场", "editorial", "一条横向片门从视线上方打开，上下遮幅退向画外。",
                        14, 1, "setting return", .47),
}


# Geometry is expressed at pixel centres in frame fractions. Isotropic effects
# use short-edge units, so a lens stays round on either side of a 90° edit.
_PAPER = (208, 227, 236)
_BRASS = (114, 183, 224)
_INK = (34, 31, 27)


def _clip(a):
    return np.clip(a, 0., 1.)


def _smooth(a):
    a = _clip(a)
    return a*a*(3-2*a)


def _ease(t, start=0., end=1.):
    u = min(1., max(0., (t-start)/(end-start)))
    return u*u*(3-2*u)


def _keep(distance, width):
    """Keep the positive half-plane, with a soft seam centred on zero."""
    return _smooth(.5 + distance/width)


def _ridge(distance, radius):
    return _smooth(1 - np.abs(distance)/radius)


def _field(a, img):
    return np.broadcast_to(np.asarray(a, np.float32), img.shape[:2])


def _mix(base, overlay, weight):
    if isinstance(overlay, tuple):
        overlay = np.full_like(base, overlay)
    k = _field(weight, base)
    return cv2.blendLinear(base, overlay, 1-k, k)


def _blur(img, sigma):
    # Very soft glass at HD is cheaper to convolve at reduced resolution.
    if sigma < .35:
        return img
    h, w = img.shape[:2]
    if sigma > 3.:
        factor = sigma/2.5
        small = cv2.resize(img, (max(1, round(w/factor)), max(1, round(h/factor))),
                           interpolation=cv2.INTER_AREA)
        soft = cv2.GaussianBlur(small, (0, 0), 2.5)
        return cv2.resize(soft, (w, h), interpolation=cv2.INTER_LINEAR)
    return cv2.GaussianBlur(img, (0, 0), sigma)


def _noise(shape, cols, rows, seed):
    # Fixed in scene coordinates. No temporal crawling on a still exposure.
    grid = np.random.default_rng(seed).uniform(-1, 1, (rows, cols)).astype(np.float32)
    return cv2.resize(grid, shape, interpolation=cv2.INTER_CUBIC)


def _plate(img, opacity):
    plate = cv2.cvtColor(img, cv2.COLOR_BGR2BGRA)
    plate[:, :, 3] = np.rint(_clip(opacity)*255).astype(np.uint8)
    return plate


class _Exposure:
    """One time sample. Allow out-of-order seeks without retaining HD arrays."""

    def __init__(self, img, t):
        self.src = img
        # A mixed ease gives the short, 30 fps moves enough frames in shot.
        self.t, self.p = t, .64*_ease(t)+.36*t
        self.pulse = sin(pi*self.p)
        self.h, self.w = img.shape[:2]
        self.size = self.w, self.h
        self.s = min(self.size)
        self.dx, self.dy = self.w/self.s, self.h/self.s
        self.ax, self.ay = 1.7/self.w, 1.7/self.h
        self.x = (np.arange(self.w, dtype=np.float32)[None, :]+.5)/self.w
        self.y = (np.arange(self.h, dtype=np.float32)[:, None]+.5)/self.h

    def sample(self, u, v, img=None):
        """Inverse map from frame fractions. Extend colour beyond the matte."""
        return cv2.remap(self.src if img is None else img,
                         _field(u*self.w-.5, self.src), _field(v*self.h-.5, self.src),
                         cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)

    def push(self, amount, cx=.5, cy=.37):
        return self.sample(cx + (self.x-cx)/(1+amount), cy + (self.y-cy)/(1+amount))

    def light(self, distance, width, strength, img=None):
        return _mix(self.src if img is None else img, _PAPER,
                    strength*self.pulse*_ridge(distance, width))

    def cast(self, img, distance, feather, spread, density=.32):
        """Opaque sheet over an outside shadow. Emit unassociated BGR."""
        mask = _keep(distance, feather)
        shadow = density*self.pulse*_smooth(1 + distance/spread)
        alpha = mask + shadow*(1-mask)
        weight = mask/np.maximum(alpha, 1e-6)
        return _plate(_mix(np.full_like(img, _INK), img, weight), alpha)

    # Camera. Motion blur belongs to the outgoing exposure only.
    def focus_pull(self):
        r2 = (self.x-.5)**2 + (self.y-.39)**2
        soft = _blur(self.push(.058*self.p), .024*self.s*self.p)
        return _plate(soft, 1-_smooth(self.p + (.87*r2-.16)*self.pulse))

    def rail_post(self):
        depth = self.x - (1.37*self.p-.192) + .04*(self.y-.5)
        bg = self.sample(.5+(self.x-.5-.075*self.p)/(1+.16*self.p), self.y)
        bg = cv2.blur(bg, (1+round(.024*self.w*self.pulse), 1))
        # Near cylindrical occluder with a very soft grazing reflection.
        post = _mix(bg, _INK, .88*_ridge(depth-.018, .173))
        post = self.light(depth+.048, .05, .085, post)
        return _plate(post, _keep(depth+.074, .145))

    def whip_pan(self):
        travel = self.t**2 * 1.29
        smear = cv2.blur(self.src, (1+round(self.w*.235*self.pulse), 1))
        u = self.x+travel
        return _plate(self.sample(u, self.y, smear), _keep(1-u, .48*self.pulse+self.ax))

    def crash_dolly(self):
        zoom = 2.55*self.t**2
        # Accumulate a narrowing radial shutter interval.
        near = self.push(zoom)
        for index in range(1, 6):
            part = self.push(zoom*(1-.043*index))
            near = cv2.addWeighted(near, index/(index+1), part, 1/(index+1), 0.)
        r = np.sqrt((self.x-.49)**2+(self.y-.32)**2)
        return _plate(_blur(near, self.s*.0035*self.pulse), _keep(.49*r+.35-self.p, .54))

    def tilt_plane(self):
        d = self.y-.33 + .22*(self.x-.5) - .542*self.p**2
        falloff = _smooth((np.abs(d)-.08)/.3)
        tilted = self.sample(self.x, self.y*(1-.14*self.p))
        soft = _blur(tilted, .026*self.s*_ease(self.t, 0, .6))
        img = _mix(tilted, soft, falloff)
        band = _keep(.702-.836*self.p-np.abs(d), .26)
        return _plate(img, 1-(1-band)*_ease(self.t, .02, .35))

    # Glass. Only the glass front samples the old image, so incoming details
    # never double through the middle of a lens.
    def lens_drop(self):
        u, v = (self.x-.35)*self.dx, (self.y-.285)*self.dy
        r = np.sqrt(u*u+v*v)
        radius = ((.65*self.dx)**2+(.715*self.dy)**2)**.5
        d = r - ((radius+.094)*self.p-.07)
        gain = .16*self.pulse*_ridge(d-.038, .132)/np.maximum(r, .24)
        lens = self.sample(self.x-u*gain/self.dx, self.y-v*gain/self.dy)
        lens = _mix(lens, _INK, .20*_ridge(d-.054, .062))
        glint = .32+.58*_clip(.5-.5*(u+v)/np.maximum(.05, r))
        lens = self.light(d-.014, .019, glint, lens)
        return _plate(lens, _keep(d, .033))

    def prism_walk(self):
        d = self.x-.27*(self.y-.5) - (1.59*self.p-.295)
        ridge = _clip(1-np.abs(d)/.135)
        shift = np.where(d < 0, np.float32(-.105), np.float32(.127))*ridge*self.pulse
        prism = self.sample(self.x+shift, self.y-.17*shift)
        prism = _mix(prism, _INK, .24*ridge*(d < 0))
        prism = self.light(d-.058, .102, .16, prism)
        prism = self.light(d, max(self.ax, .007), .8, prism)
        return _plate(prism, _keep(d+.123, .026))

    def fluted_glass(self):
        d = np.abs(self.x-.5)-(.75*self.p-.13)
        # A fixed array of ribs resolves from the centre. The rib positions
        # themselves never slide across the image.
        rib = (self.x*13.0) % 1.-.5
        amp = _ridge(d-.048, .176)*self.pulse
        glass = self.sample(self.x-amp*(.154*rib-.35*rib**3), self.y)
        glass = _mix(glass, _INK, .22*amp*_ridge(rib-.30, .17))
        glass = _mix(glass, _PAPER, .36*amp*_ridge(rib+.38, .13))
        return _plate(glass, _keep(d+.03*rib, .093))

    def waterline(self):
        phase = self.x*7.1 - self.p*4.5
        curve = .033*np.sin(phase)+.011*np.sin(2.7*phase+.62)
        d = self.y - (1.22*self.p-.11+curve)
        reflection = _ridge(d-.018, .047)*self.pulse
        img = self.sample(self.x+.018*np.cos(phase)*reflection, self.y-2*d*reflection)
        img = _mix(img, _INK, .21*reflection)
        img = self.light(d-.006, max(.011, self.ay), .63, img)
        return _plate(img, _keep(d, .018))

    def split_diopter(self):
        a = self.x-.48+.49*(self.y-.45)
        b = self.y-.46-.28*(self.x-.5)
        d = np.abs(a) - self.p**1.22*(.83-.25*b*b)
        shift = np.sign(a)*self.pulse*_ridge(d, .39)
        img = self.sample(self.x-.108*shift, self.y-.053*shift-.13*b*np.abs(shift))
        img = self.light(d-.019, .043, .27, img)
        return _plate(img, _keep(d, .027*self.pulse+.001))

    # Paper. Turn the same exposure over, including a little of its colour on
    # the reverse. Shadows decay to transparent instead of painting a backdrop.
    def folio_curl(self):
        diagonal = .78*(1-self.x)*self.dx+.626*self.y*self.dy
        sweep = .78*self.dx+.626*self.dy
        d = diagonal-self.p*(sweep+.07)
        width = .157*self.pulse
        bend = _clip(d/max(width, .001))
        reverse = self.sample(self.x+.78*2*d/self.dx, self.y-.626*2*d/self.dy)
        reverse = _mix(reverse, _PAPER, .85)
        reverse = _mix(reverse, _INK, .32*(1-bend)**2+.15*bend**5)
        paper = _mix(self.src, _INK, .36*self.pulse*_ridge(d-width, .084))
        paper = _mix(paper, reverse, _keep(width-d, 2./self.s))
        paper = self.light(d-.63*width, .033, .42, paper)
        return self.cast(paper, d, 1.85/self.s, .09)

    def deck_lift(self):
        retreat, fly = _ease(self.t, 0, .46), _ease(self.t, .42, 1)
        z = 1-.275*retreat
        angle = -.052*retreat-.125*fly
        x, y = (self.x-.5+.175*fly)*self.dx, (self.y-.5+1.08*fly)*self.dy
        u = (x*cos(angle)+y*sin(angle))/(self.dx*z)
        v = (y*cos(angle)-x*sin(angle))/(self.dy*z)
        d = np.minimum((.5-np.abs(u))*self.dx, (.5-np.abs(v))*self.dy)
        paper = self.sample(u+.5, v+.5)
        border = _keep(.022*retreat-d, 2./self.s)
        paper = _mix(paper, _PAPER, border*retreat)
        return self.cast(paper, d, 2./self.s, .065+.056*fly, .41)

    def torn_fiber(self):
        shape = (1, self.h)
        ridge = (.044*_noise(shape, 1, 7, 1)+.012*_noise(shape, 1, 33, 2)
                 +.008*_noise(shape, 1, 164, 3)+.004*_noise(shape, 1, 401, 4))
        tear = self.x-.48-ridge
        side = np.sign(tear)
        gap = .61*_smooth((self.t-.19*self.y)/.81)
        d = np.abs(tear)-gap
        img = self.sample(self.x-side*gap, self.y+.034*side*self.pulse)
        edge = _keep(.015+.006*side-d, self.ax)
        img = _mix(img, _PAPER, edge*_ease(self.t, 0, .2))
        return self.cast(img, d, self.ax, .048, .43)

    def spine_fold(self):
        width = 1-self.p**1.34
        u = (self.x-.5)/max(.003, width)
        v = (self.y-.5)*(1-.42*self.p*np.abs(u))
        paper = self.sample(u+.5, v+.5)
        shade = np.where(u < 0, .34, .09)+.43*_ridge(u, .11)
        paper = _mix(paper, _INK, self.p*shade)
        paper = self.light(u-.035, .07, .16, paper)
        # Do not multiply a clamped inverse coordinate by the true width.
        # For an almost closed book that would reopen a translucent full frame.
        d = width/2-np.abs(self.x-.5)
        return self.cast(paper, d, self.ax, .085)

    def contact_strip(self):
        mount, wind = _ease(self.t, 0, .38), _ease(self.t, .34, 1)
        zoom = 1-.232*mount
        u = (self.x-.5)/zoom
        v = (self.y-.5+wind)/zoom
        neg = self.sample(u+.5, v+.5)
        mat = np.maximum(np.abs(u)-.5, np.abs(v)-.5)
        strip = _mix(neg, _INK, mount*_keep(mat, self.ax))
        across = (.58-np.abs(u))*self.dx
        along = (.53-np.abs(v))*self.dy
        tooth = np.abs((v*self.dy+.041) % .082-.041)
        hole = np.hypot(np.maximum(0, np.abs(across-.04)-.014),
                        np.maximum(0, tooth-.016))-.005
        d = np.minimum(np.minimum(across, along), hole)
        return self.cast(strip, d, 1.7/self.s, .027, .21)

    # Architectural occlusion. The separating surfaces have their own depth
    # and speed, independent of the vanishing point of the old room.
    def lintel_pass(self):
        cx, cy = .41, .455
        width = .662*self.p-.035
        wall = np.abs(self.x-cx)-width
        beam = cy-self.y-1.13*width
        d = np.maximum(wall, beam)
        depth = .077*self.pulse
        room = self.push(.36*self.p, cx, cy)
        reveal = _keep(depth-d, self.ax)
        shade = np.where(beam > wall, .82, np.where(self.x < cx, .57, .32))
        room = _mix(room, _INK, shade*reveal)
        room = self.light(d-depth, .011, .54, room)
        room = self.light(d, .02, .26, room)
        return self.cast(room, d, self.ax, .046, .27)

    def sliding_wall(self):
        rail = .314
        left = self.x+.383*_ease(self.t, 0, .78)-rail
        right = self.x-.775*_ease(self.t, .16, 1)-rail
        d = np.maximum(-left, right)
        u = np.where(left < 0, left, right)+rail
        doors = self.sample(u, self.y)
        doors = _mix(doors, _INK, .38*self.pulse*_ridge(d-.016, .034))
        doors = self.light(d-.009, .007, .51, doors)
        return self.cast(doors, d, self.ax, .062, .41)

    def corner_turn(self):
        # The far vertical edge shortens first as the camera rounds the wall.
        width = max(.001, 1-self.p)
        plane = self.x/width
        u = plane/(1+.34*self.p*(1-plane).clip(0))
        v = (self.y-.4)*(1+.52*self.p*plane)+.4
        d = np.minimum((width-self.x)*self.dx, np.minimum(v, 1-v)*self.dy)
        wall = self.sample(u, v)
        wall = _mix(wall, _INK, .29*self.p*_clip(plane))
        wall = self.light((width-self.x)*self.dx, .033, .57, wall)
        return self.cast(wall, d, 1.7/self.s, .048)

    def lift_shaft(self):
        travel = 1.23*self.p-.085
        d = 1-travel-self.y
        smear = cv2.blur(self.src, (1, 1+round(self.h*.043*self.pulse)))
        scene = self.sample(self.x, self.y+.73*self.p, smear)
        slab = _mix(scene, _INK, .91*_keep(.042-d, self.ay))
        slab = self.light(d-.035, .006, .59, slab)
        slab = self.light(d+.031, .036, .29, slab)
        return _plate(slab, _keep(d+.064, .038))

    def light_well(self):
        # A beam descends from a narrow skylight before fanning outwards.
        reach = 1.337*self.p-.065
        width = .123+.73*reach-.42*self.y
        side = np.abs(self.x-.62+.27*self.y)-width
        bottom = self.y-.93*reach+.13*(self.x-.58)
        d = np.maximum(side, bottom)
        room = self.light(d-.032, .103, .29)
        room = _mix(room, _INK, .13*self.pulse*_ridge(side-.16, .078))
        return _plate(room, _keep(d, .039+self.pulse*.106))

    # Organic mattes. Noise is seeded in the moving material, never per frame.
    def ink_bloom(self):
        edge = (.048*_noise(self.size, 9, 11, 10)+.018*_noise(self.size, 27, 45, 11)
                +.007*_noise(self.size, 145, 195, 12))
        d = np.full(self.src.shape[:2], 2., np.float32)
        for cx, cy, lag in ((.34, .31, 0), (.81, .66, .14), (.18, .91, .27), (.86, .16, .34)):
            radius = .525*(max(0., self.t-lag)/(1-lag))**.8-.015
            blob = np.sqrt((self.x-cx)**2+(self.y-cy)**2)-radius
            np.minimum(d, blob, out=d)
        d += edge*self.pulse
        bloom = _mix(self.src, _INK, .39*self.pulse*_ridge(d-.018, .032))
        bloom = self.light(d-.038, .034, .18, bloom)
        return _plate(bloom, _keep(d, .045))

    def silk_draw(self):
        # Pin the cloth near the upper corner. Pleats narrow as they gather.
        drag = _smooth((self.t-.19*self.y)/.81)
        span = 1.0-.93*drag
        across = (1-self.x)/span
        phase = 29*across+.61*np.sin(7*across+3*self.y)+3.5*self.y
        folds = np.sin(phase)
        d = self.x-1.15*drag+.034*self.pulse*np.sin(7*self.y)
        u = 1-across+.032*self.pulse*folds
        v = self.y+.014*self.pulse*np.cos(phase)
        silk = self.sample(u, v)
        silk = _mix(silk, _INK, .44*self.pulse*_clip(.5-.5*folds)**2)
        silk = _mix(silk, _PAPER, .18*self.pulse*_clip(folds)**3)
        return self.cast(silk, d, .013, .064)

    def leaf_shade(self):
        d = np.full(self.src.shape[:2], 2., np.float32)
        # A fan of curved, tapering leaves, all rooted off the left edge.
        for i, (slope, bow, delay) in enumerate(((-.25, -.13, .21), (-.1, -.07, .04),
                                                (.12, -.046, .14), (.29, .05, 0), (.45, .07, .27))):
            growth = _ease(self.t, delay, 1)
            centre = .21+.09*i+slope*self.x+bow*np.sin(pi*self.x)
            half = .043+.29*growth+.19*_ease(self.t, .67, 1)
            front = 1.82*growth-.125
            leaf = np.maximum(self.x-front, np.abs(self.y-centre)-half*(1-.46*self.x))
            # Soften the tip into a point as it moves through the focal plane.
            leaf = np.maximum(leaf, (self.x-front)*.35+np.abs(self.y-centre))
            np.minimum(d, leaf, out=d)
        soft = _blur(self.src, self.s*.027*self.pulse)
        shade = _mix(self.src, soft, _ridge(d, .19))
        shade = _mix(shade, _INK, .29*self.pulse*_ridge(d-.06, .108))
        return _plate(shade, _keep(d, .109))

    def coast_mist(self):
        low = _noise(self.size, 4, 14, 20)
        high = _noise(self.size, 9, 42, 21)
        haze = (.15*low+.08*high)*self.pulse
        depth = np.abs(self.y-.35)+haze
        fog = _smooth(self.p + self.pulse*(.34-depth))
        img = _blur(self.src, .013*self.s*self.pulse)
        img = _mix(img, _PAPER, .15*self.pulse*_clip(.66+low))
        return _plate(img, 1-fog)

    def dry_brush(self):
        d = np.full(self.src.shape[:2], 2., np.float32)
        for i, direction in enumerate((1, -1, 1)):
            x = self.x if direction == 1 else 1-self.x
            stroke = _ease(self.t, .255*i, .49+.255*i)
            y = self.y-(i+.5)/3+.076*(self.x-.5)
            hairs = _noise((1, self.h), 1, 250, 30+i)
            tufts = _noise((1, self.h), 1, 34, 33+i)
            front = x-(1.49*stroke-.22)+.12*hairs+.074*tufts
            across = np.abs(y)-.242+.022*hairs
            np.minimum(d, np.maximum(front, across), out=d)
        brush = self.light(d-.015, .055, .42)
        return _plate(brush, _keep(d, .012))

    # Mechanical travel. Each hinge carries its own piece of the exposure.
    def iris_blades(self):
        u, v = (self.x-.54)*self.dx, (self.y-.435)*self.dy
        angle = np.arctan2(v, u)-.58*self.p
        r = np.sqrt(u*u+v*v)
        step = 2*pi/7
        extent = ((.54*self.dx)**2+(.565*self.dy)**2)**.5
        radius = extent*self.p
        facet = (angle+step/2) % step-step/2
        d = r*np.cos(facet)-radius
        # Continue each polygon corner into a curved overlapping metal blade.
        sector = (facet+.73*_clip(d/.56)+step/2) % step-step/2
        blade = self.pulse*_ridge(d, .47)
        seam = r*(step/2-np.abs(sector))
        shutter = _mix(self.src, _INK, blade*(.47-.52*sector+.14*_ridge(seam, .02)))
        shutter = _mix(shutter, _PAPER, .29*blade*_ridge(seam, .008))
        shutter = self.light(d-.01, .013, .61, shutter)
        return self.cast(shutter, d, 1.8/self.s, .041)

    def louvers(self):
        row = np.floor(self.y*5)
        y = self.y*5-row-.5
        turn = _smooth((self.t-.067*row)/.732)
        height = np.cos((pi/2)*turn)
        d = (.5*height-np.abs(y))*.2
        v = (row+.5+y/np.maximum(height, .01))*.2
        vanes = self.sample(self.x, v)
        vanes = _mix(vanes, _INK, .54*turn)
        vanes = self.light(d, .009, .60, vanes)
        opacity = _keep(d, self.ay)*(1-_smooth((turn-.94)/.06))
        opacity = 1-(1-opacity)*_smooth(turn*8)
        return _plate(vanes, opacity)

    def reel_wind(self):
        # A cylindrical wrap. Its radius grows with the amount of paper taken up.
        radius = .018+.073*np.sqrt(self.p)
        centre = 1.027-1.14*self.p
        depth = (self.y-centre)/radius
        edge = (1-depth)*radius
        cylinder = _clip(.5+depth*.5)
        v = centre-radius*(1+1.38*np.arccos(1-2*cylinder))
        reverse = self.sample(self.x, v)
        reverse = _mix(reverse, _PAPER, .28)
        reverse = _mix(reverse, _INK, .43*depth.clip(-1, 1)**2)
        paper = _mix(self.src, _INK, .42*_ridge(depth+1, .85)*self.pulse)
        paper = _mix(paper, reverse, _keep(depth+1, self.ay/radius))
        paper = self.light(depth+.3, .34, .49, paper)
        return self.cast(paper, edge, self.ay, .067)

    def concertina(self):
        hinges = np.array([0., .155, .39, .64, .84, 1.])
        angle = _smooth((self.t-np.arange(4, -1, -1)*.052)/.792)
        widths = np.diff(hinges)*np.cos(.5*pi*angle)
        edges = np.r_[0., np.cumsum(widths)]
        u = np.interp(self.x, edges, hinges).astype(np.float32)
        fold = np.interp(u, hinges, [0, 1, 0, 1, 0, 1]).astype(np.float32)
        lit = np.interp(u, hinges[:-1], angle).astype(np.float32)
        facing = np.searchsorted(hinges, u, side="right") % 2
        v = .5+(self.y-.5)*(1-.34*fold*lit)
        img = self.sample(u, v)
        img = _mix(img, _INK, (.12+.32*facing)*lit)
        img = self.light(fold-1, .09, .32, img)
        return self.cast(img, float(edges[-1])-self.x, self.ax, .04)

    def eccentric_cam(self):
        x, y = self.x+.38, self.y-.65
        r = np.sqrt(x*x+y*y)
        angle = np.arctan2(y, x)+.24*(r-.77)
        d = (angle+1.29-2.05*self.p)*r
        arm = _mix(self.src, _INK, .67*_keep(.104-d, .017))
        arm = _mix(arm, _BRASS, .69*_ridge(d-.028, .011))
        arm = self.light(d-.082, .009, .24, arm)
        return self.cast(arm, d, .011, .072)

    # Darkroom. Use the old frame's actual density and edges. Centre density
    # around each exposure so a dark shot still cuts on the same syllable.
    def silver_print(self):
        gray = cv2.cvtColor(self.src, cv2.COLOR_BGR2GRAY)
        value = _blur(gray, .002*self.s).astype(np.float32)
        density = np.clip((value-value.mean())/max(125., 3*value.std()), -.5, .5)
        stamp = cv2.cvtColor(gray, cv2.COLOR_GRAY2BGR)
        stamp = cv2.addWeighted(stamp, .93, np.full_like(stamp, (179, 155, 124)), .07, 0.)
        img = _mix(self.src, stamp, _ease(self.t, .07, .64))
        alpha = 1-_smooth(self.t + .74*density*self.pulse)
        return _plate(img, alpha)

    def edge_trace(self):
        gray = _blur(cv2.cvtColor(self.src, cv2.COLOR_BGR2GRAY), .0024*self.s)
        u = cv2.Sobel(gray, cv2.CV_32F, 1, 0)
        v = cv2.Sobel(gray, cv2.CV_32F, 0, 1)
        ink = _smooth(cv2.magnitude(u, v)*max(1., self.s/420)/166.)
        drain = _ease(self.t, .05, .72)
        pencil = _mix(self.src, _INK, drain*ink)
        return _plate(pencil, 1-drain+.92*ink*drain*(1-_ease(self.t, .46, 1)))

    def light_leak(self):
        u, v = self.x-.16, self.y-.07
        d = u+.63*v-2.17*self.p+.38
        leak = _ridge(d, .64)
        ghost = np.hypot(u-.83*(1-self.p), v-.64*(1-self.p))
        ray = _ridge(ghost-.16, .083)
        img = _mix(self.src, (59, 138, 245), .37*leak*self.pulse)
        img = self.light(d-.08, .29, .26, img)
        img = self.light(ghost, .32, .16*ray, img)
        return _plate(img, _keep(d+.02, .22+1.07*self.pulse))

    def grain_scatter(self):
        grains = _noise(self.size, round(self.dx*194), round(self.dy*194), 40)
        cluster = _noise(self.size, round(self.dx*38), round(self.dy*38), 41)
        lift = self.p**2
        drift = .038*lift
        dust = self.sample(self.x-drift, self.y+1.6*drift, grains)
        spread = .29*dust+.19*cluster
        depth = self.y + spread
        offset = self.pulse*_ridge(depth+.97*self.p-1., .84)*.062*spread
        img = self.sample(self.x-offset, self.y+offset*1.6)
        return _plate(img, 1-_smooth(self.t + self.pulse*(depth-.5)))

    def film_burn(self):
        bumps = .039*_noise(self.size, 7, 10, 47)+.009*_noise(self.size, 45, 52, 48)
        radius = np.hypot(self.x+.11, 1.06-self.y)
        d = radius-self.p*1.62+bumps*self.pulse
        # Keep the thermal rim local. No full-frame flash, even on a black shot.
        film = _mix(self.src, _INK, .54*_ridge(d-.078, .094))
        film = _mix(film, (35, 97, 201), .78*_ridge(d-.04, .04))
        film = _mix(film, _BRASS, .92*_ridge(d-.014, .019))
        return _plate(film, _keep(d, .023))

    # Editorial masks. The matte, not an extra image, carries the timing.
    def triptych(self):
        top = _ease(self.t, 0, .65)
        bottom = _ease(self.t, .135, .8)
        middle = _ease(self.t, .34, 1)
        shift = np.where(self.y < .295, top, np.where(self.y > .608, -bottom, 0.))
        parts = self.sample(self.x+shift, self.y)
        edge = np.minimum(np.abs(self.y-.295), np.abs(self.y-.608))
        parts = self.light(edge, max(.006, self.ay), .68, parts)
        d = np.where(self.y < .295, 1-self.x-top,
                     np.where(self.y > .608, self.x-bottom, .5*(1-middle)-np.abs(self.x-.5)))
        return _plate(parts, _keep(d, self.ax))

    def survey_crop(self):
        crop = self.p**1.56
        dx = (.5*(1-crop)-np.abs(self.x-.5-.126*crop))*self.dx
        dy = (.5*(1-crop)-np.abs(self.y-.5+.19*crop))*self.dy
        d = np.minimum(dx, dy)
        short = np.maximum(dx, dy)
        marks = _ridge(d-.022, max(.007, 1.9/self.s))*_keep(.098-short, .008)
        scene = self.push(.125*self.p, .626, .31)
        scene = _mix(scene, _INK, .28*self.pulse*_ridge(d, .065))
        scene = _mix(scene, _PAPER, .93*marks*self.pulse)
        return self.cast(scene, d, 1.8/self.s, .066)

    def index_tab(self):
        mount = _ease(self.t, 0, .27)
        pull = _ease(self.t, .18, 1)
        u, v = self.x+.127*mount+pull, self.y-.081*pull
        paper = self.sample(u, v)
        # The tab and body share a contour, with a concave fillet at the join.
        tab = np.abs(v-.285)-.111
        body = (u-1)*self.dx
        corner = np.hypot(np.maximum(body-.080, 0.), np.maximum((tab+.026)*self.dy, 0.))
        ear = np.maximum(tab*self.dy, corner-.027)
        d = np.minimum(-np.minimum(body, ear), (v+.035)*self.dy)
        paper = _mix(paper, _PAPER, .92*mount*_keep(body+.012, .012))
        paper = _mix(paper, _BRASS, .72*mount*_ridge(body-.044, .019)*_ridge(tab+.11, .083))
        return self.cast(paper, d, 1.85/self.s, .05, .36)

    def cut_grid(self):
        # A staggered print layout. Anchor each disappearing block to a
        # different edge, without squeezing the image into its cell.
        x, y = self.x, self.y
        left = np.where(y < .59, x-.42*_ease(self.t, .09, .78),
                        1-y-.41*_ease(self.t, .32, 1.))
        upper = .295-y-.295*_ease(self.t, 0, .57)
        centre = 1-x-.58*_ease(self.t, .26, .95)
        lower = y-.732-.268*_ease(self.t, .17, .79)
        right = np.where(y < .295, upper, np.where(y < .732, centre, lower))
        d = np.where(x < .42, left, right)
        page = self.light(d, .013, .66)
        return self.cast(page, d, 1.8/self.s, .034, .24)

    def matte_bars(self):
        d = np.abs(self.y-.407)-(.628*self.p-.014)
        gate = _mix(self.src, _INK, .90*self.pulse*_keep(.045-d, .015))
        gate = self.light(d-.035, .004, .37, gate)
        return _plate(gate, _keep(d, self.ay+.009*self.pulse))


def render_transition(key: str, outgoing: np.ndarray, t: float) -> np.ndarray:
    """Return one straight BGRA overlay. Sample t = frame / (frames - 1)."""
    if key not in TRANSITIONS:
        raise KeyError(key)
    if (not isinstance(outgoing, np.ndarray) or outgoing.dtype != np.uint8
            or outgoing.ndim != 3 or outgoing.shape[2] != 3 or not outgoing.size):
        raise ValueError("转场需要非空的 uint8 BGR 三通道画面")
    t = float(t)
    if not np.isfinite(t):
        raise ValueError("转场进度需要有限数值")
    if t <= 0.:
        return cv2.cvtColor(outgoing, cv2.COLOR_BGR2BGRA)
    if t >= 1.:
        return np.zeros((*outgoing.shape[:2], 4), np.uint8)
    frame = getattr(_Exposure(outgoing, t), key)()
    # Rasterised corners can retain a fraction of one pixel just inside the
    # cut. Limit the correction to sub-frame seeks, never to a scheduled pose.
    if t < .05:
        amount = _ease(t, 0, .05)
        frame = cv2.addWeighted(cv2.cvtColor(outgoing, cv2.COLOR_BGR2BGRA),
                                1-amount, frame, amount, 0.)
    elif t > .95:
        frame[:, :, 3] = np.rint(frame[:, :, 3]*_ease(1-t, 0, .05)).astype(np.uint8)
    return frame
