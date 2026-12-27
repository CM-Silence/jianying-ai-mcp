"""Landscape shot vocabulary. Rectangles use fractions of *already safe* pixels.

Each picture uses the current recording and optionally one earlier proof.
No surrounding desktop is available to a zoom, an insert or a transition.
"""
from __future__ import annotations

from dataclasses import dataclass
from functools import lru_cache

import cv2
import numpy as np


@dataclass(frozen=True)
class Layout:
    name: str
    family: str
    roles: tuple[str, ...]
    energy: int
    genres: tuple[str, ...]
    needs: str = ""


DESIGNS: dict[str, Layout] = {}


def _layout(name, family, roles, energy=1, *, needs=""):
    def register(draw):
        key = draw.__name__
        genres = (("software",) if key.startswith("ui_") else
                  ("horror",) if key.startswith("fear_") else ("software", "horror"))
        DESIGNS[key] = Layout(name, family, tuple(roles.split()), energy, genres, needs)
        return draw
    return register


def ease(x):
    x = min(1., max(0., x))
    return x*x*(3-2*x)


def crop(img, rect):
    x, y, w, h = rect
    rows, cols = img.shape[:2]
    left, top = round(x*cols), round(y*rows)
    right, bottom = round((x+w)*cols), round((y+h)*rows)
    if left < 0 or top < 0 or right > cols or bottom > rows or right <= left or bottom <= top:
        raise ValueError("请确认取景框完全位于已核实的画面内")
    return img[top:bottom, left:right]


@lru_cache(maxsize=6)
def _stage(w, h, game):
    """Low contrast colour field behind the evidence. Never simulate controls or a HUD."""
    y, x = np.mgrid[:90, :160]
    halo = np.exp(-((x-101)**2+(y-29)**2)/3600.)
    a, b = (([12, 8, 6], [20, 12, 5]) if game else ([34, 13, 19], [57, 24, 34]))
    field = a+halo[..., None]*b
    if not game:
        field += np.exp(-((x-18)**2+(y-72)**2)/2200.)[..., None]*[32, 12, 19]
        field += np.exp(-((x-101)**2+(y-28)**2)/780.)[..., None]*[31, 15, 18]
    paper = cv2.resize(np.uint8(field), (w, h), interpolation=cv2.INTER_CUBIC)
    paper.flags.writeable = False
    return paper


def fit(src, w, h):
    factor = min(w/src.shape[1], h/src.shape[0])
    return max(1, round(src.shape[1]*factor)), max(1, round(src.shape[0]*factor))


def _resize(src, w, h):
    return cv2.resize(src, (w, h), interpolation=cv2.INTER_AREA if w < src.shape[1] else cv2.INTER_CUBIC)


def _center(rect):
    x, y, w, h = rect
    return x+w/2, y+h/2


def _around(rect, scale, aspect):
    """Expand the crop around a click. Stop at the edge before panning."""
    x, y = _center(rect)
    width = max(rect[2], rect[3]*aspect)*scale
    height = width/aspect
    if max(width, height) > 1:
        width, height = width/max(width, height), height/max(width, height)
    return min(1-width, max(0., x-width/2)), min(1-height, max(0., y-height/2)), width, height


class Stage:
    def __init__(self, image, t, size, genre, focus, proof):
        self.w, self.h = size
        self.t, self.image, self.proof = t, image, proof
        self.game = genre == "horror"
        self.mark = (86, 180, 255) if self.game else (209, 250, 149)  # BGR
        self.light = (233, 230, 226)
        self.focus = focus
        self.detail = crop(image, focus) if focus else None
        self.out = _stage(*size, self.game).copy()
        self.p = ease(t/.23)
        self.q = ease((t-.13)/.25)

    def point(self, x, y):
        return round(x*self.w), round(y*self.h)

    def line(self, a, b, *, color=None, weight=2):
        cv2.line(self.out, self.point(*a), self.point(*b), color or self.mark,
                 max(1, round(weight*self.h/1080)), cv2.LINE_AA)

    def corners(self, box, gap=.008, length=.024):
        x, y, w, h = box
        for i in (-1, 1):
            for j in (-1, 1):
                a = x+w/2+(w/2+gap)*i
                b = y+h/2+(h/2+gap*self.w/self.h)*j
                self.line((a, b), (a-i*length, b), weight=3)
                self.line((a, b), (a, b-j*length*self.w/self.h), weight=3)

    def panel(self, src, box, *, radius=0., reveal=1., border=False, circle=False):
        """Contain, never stretch. A moving panel is clipped at the canvas edges."""
        x, y, w, h = box
        iw, ih = fit(src, max(1, w*self.w), max(1, h*self.h))
        left, top = self.point(x+w/2, y+h/2)
        left, top = left-iw//2, top-ih//2
        a, b = max(0, -left), max(0, -top)
        z, r = min(round(iw*reveal), self.w-left), min(ih, self.h-top)
        if a < z and b < r:
            picture = _resize(src, iw, ih)
            dest = self.out[top+b:top+r, left+a:left+z]
            if circle or radius:
                mask = np.zeros((ih, iw), np.uint8)
                k = min(round(radius*self.w), min(iw, ih)//2)
                if circle:
                    cv2.circle(mask, (iw//2, ih//2), min(iw, ih)//2, 255, -1, cv2.LINE_AA)
                else:
                    cv2.rectangle(mask, (k, 0), (iw-1-k, ih-1), 255, -1)
                    cv2.rectangle(mask, (0, k), (iw-1, ih-1-k), 255, -1)
                    for tx in (k, iw-1-k):
                        for ty in (k, ih-1-k):
                            cv2.circle(mask, (tx, ty), k, 255, -1, cv2.LINE_AA)
                cv2.copyTo(picture[b:r, a:z], mask[b:r, a:z], dest)
            else:
                dest[:] = picture[b:r, a:z]
            if border:
                cv2.rectangle(self.out, (left, top), (left+z-1, top+r-1), self.mark, 1, cv2.LINE_AA)
        return left/self.w, top/self.h, iw/self.w, ih/self.h

    def live(self, zoom=1., anchor=(.5, .5), dim=1.):
        w, h = self.w, self.h
        rows, cols = self.image.shape[:2]
        # Never lose a control on the edge of a tall or narrow safe region.
        f = min(w/cols, h/rows)*zoom
        if self.focus:
            f = min(f, w/(self.focus[2]*cols), h/(self.focus[3]*rows))

        def axis(i, source, target):
            if target >= source:
                return (source-target)/2
            lo, hi = 0., source-target
            if self.focus:
                a, span = self.focus[i]*source, self.focus[i+2]*source
                lo, hi = max(lo, a+span-target), min(hi, a)
            return max(lo, min(hi, anchor[i]*source-target/2))

        left, top = axis(0, cols, w/f), axis(1, rows, h/f)
        cv2.warpAffine(self.image, np.float32([[f, 0, -left*f], [0, f, -top*f]]), (w, h),
                       dst=self.out, flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_CONSTANT,
                       borderValue=(12, 8, 6) if self.game else (28, 17, 14))
        if dim != 1.:
            cv2.convertScaleAbs(self.out, dst=self.out, alpha=dim)
        return -left*f/w, -top*f/h, self.image.shape[1]*f/w, self.image.shape[0]*f/h

    def locate(self, panel):
        x, y, w, h = panel
        a, b, c, d = self.focus
        return x+a*w, y+b*h, c*w, d*h

    def isolate(self, amount=.52):
        rect = self.locate(self.live())
        x, y, w, h = rect
        a, b = self.point(x, y)
        z, r = self.point(x+w, y+h)
        cell = self.out[max(0, b):r, max(0, a):z]
        saved = cell.copy()
        cv2.convertScaleAbs(self.out, dst=self.out, alpha=1-amount*self.p)
        cell[:] = saved
        return rect

    # Shared single-source compositions.
    @_layout("原景微推", "camera", "context action play pause clue result opening end")
    def drift(self):
        self.live(1+.045*ease(self.t))

    @_layout("交代环境", "camera", "context opening reset result end")
    def pull_back(self):
        self.live(1+.17*(1-ease(self.t/.65)), (.5, .43))

    @_layout("宽银幕开合", "camera", "opening context pause end", 2)
    def aperture(self):
        self.live(1+.028*self.t)
        k = round(self.h*(.086+.13*(1-self.p)))
        self.out[:k] = self.out[-k:] = (9, 7, 6)

    @_layout("原画入框", "mount", "context action result opening end")
    def mount(self):
        a = .052+.04*(1-self.p)
        box = self.panel(self.image, (a, .082, 1-2*a, .735), radius=.016)
        self.corners(box, length=.014*self.p)

    @_layout("下缘落版", "mount", "context result opening reset end")
    def lift(self):
        box = self.panel(self.image, (.065, .105+.085*(1-self.p), .87, .70), radius=.01)
        x, y, w, h = box
        self.line((x, y+h+.019), (x+w*self.p, y+h+.019))

    @_layout("展柜聚光", "mount", "opening result clue end")
    def showcase(self):
        self.live(1.18, dim=.13)
        w = .67+.068*ease(self.t)
        self.panel(self.image, (.5-w/2, .45-w/2, w, w), radius=.024)

    @_layout("留边通栏", "mount", "context action choice play result")
    def gallery(self):
        x, y, w, h = self.panel(self.image, (.045, .12, .91, .66))
        self.line((x, y-.02), (x+w*self.p, y-.02))
        self.line((x+w, y+h+.02), (x+w*(1-self.p), y+h+.02), color=self.light)

    @_layout("从全景到指定操作", "camera", "action choice clue play opening", needs="focus")
    def click_zoom(self):
        f = self.focus
        target = min(2.1, .9/max(f[2:]))
        self.live(1+max(0., target-1)*ease(self.t/.32), _center(f))

    @_layout("近景退回原位", "camera", "context action result reset", needs="focus")
    def retreat(self):
        self.live(1+.48*(1-ease((self.t-.32)/.45)), _center(self.focus))

    @_layout("四角锁定", "spot", "action clue choice result", needs="focus")
    def track(self):
        box = self.locate(self.live())
        self.corners(box, gap=.009+.038*(1-self.p))

    @_layout("边缘降光", "spot", "action clue choice play", needs="focus")
    def isolate_subject(self):
        box = self.isolate()
        self.corners(box, gap=.009, length=.012*self.p)

    @_layout("旁注取样", "insert", "clue action result play", 2, needs="focus")
    def sample(self):
        src = self.live(dim=.57)
        side = .55 if _center(self.focus)[0] < .5 else .055
        rect = self.panel(self.detail, (side, .16, .395, .52), reveal=self.p)
        a, b = _center(self.locate(src))
        self.line((a, b), (rect[0]+rect[2]/2, rect[1]+rect[3]+.02))

    @_layout("光学圆窗", "insert", "clue play action", 2, needs="focus")
    def magnifier(self):
        src = self.live(dim=.47)
        x, y = _center(self.locate(src))
        r = .135*self.p+.017
        x, y = min(.78, max(.22, x)), min(.56, max(.28, y))
        region = crop(self.image, _around(self.focus, 1.5, self.image.shape[0]/self.image.shape[1]))
        self.panel(region, (x-r, y-r*self.w/self.h, 2*r, 2*r*self.w/self.h), circle=True)
        cv2.circle(self.out, self.point(x, y), round(r*self.w), self.light, 2, cv2.LINE_AA)

    @_layout("全景与局部连线", "insert", "action clue result context", 2, needs="focus")
    def callout(self):
        main = self.panel(self.image, (.04, .105, .56, .655), radius=.008)
        detail = self.panel(self.detail, (.64, .18, .32, .50), radius=.012, reveal=self.q)
        a = self.locate(main)
        self.corners(a, length=.012)
        x, y = a[0]+a[2], a[1]+a[3]/2
        z, r = detail[0], detail[1]+detail[3]/2
        self.line((x, y), (x+(z-x)*self.p, y+(r-y)*self.p))

    @_layout("上景下细节", "insert", "action clue result choice", needs="focus")
    def detail_strip(self):
        src = self.panel(self.image, (.07, .047, .86, .50))
        self.corners(self.locate(src), length=.012)
        self.panel(self.detail, (.09, .58+.06*(1-self.p), .82, .215), radius=.008)

    @_layout("画中画定位", "insert", "action result play clue", needs="focus")
    def navigator(self):
        self.panel(self.detail, (.11, .085, .83, .73), radius=.012)
        nested = self.panel(self.image, (.024, .05, .225, .21), border=True)
        self.corners(self.locate(nested), gap=.002, length=.008*self.p)

    @_layout("独幅推近", "hero", "opening result action clue end", needs="focus")
    def subject(self):
        if self.game:
            self.live(dim=.12)
        m = .068+.036*(1-ease(self.t/.55))
        panel = self.panel(self.detail, (m, m, 1-2*m, .90-2*m), radius=.012)
        if not self.game:
            self.corners(panel, gap=.012, length=.012*self.p)

    @_layout("右幅题签", "hero", "opening action result choice end", needs="focus")
    def caption_side(self):
        x, y, w, h = self.panel(self.detail, (.445+.032*(1-self.p), .095, .495, .70), radius=.015)
        self.corners((x, y, w, h), gap=.016+.018*(1-self.p), length=.018*self.p)
        if not self.game:
            # Draw a small four-point gleam outside the subject, once on arrival.
            a, b = min(.952, x+w+.01), y+.012
            r = .021*(1-abs(2*self.p-1))+.009*self.p
            for factor in (1., .46):
                c = [(0, -1), (.23, -.22), (1, 0), (.23, .22),
                     (0, 1), (-.23, .22), (-1, 0), (-.23, -.22)]
                pts = [self.point(a+dx*r*factor, b+dy*r*factor*self.w/self.h) for dx, dy in c]
                cv2.fillPoly(self.out, [np.int32(pts)], (100, 222, 255) if factor == 1 else self.light,
                             cv2.LINE_AA)

    @_layout("取景框内展开", "spot", "result action clue opening", 2, needs="focus")
    def pop_out(self):
        src = self.live(dim=1-.79*self.p)
        first = self.locate(src)
        box = tuple(a+(b-a)*self.p for a, b in zip(first, (.082, .066, .836, .76)))
        self.panel(self.detail, box, radius=.008*self.p)

    @_layout("按行扫读", "spot", "action result choice clue", needs="focus")
    def underline(self):
        x, y, w, h = self.isolate(.35)
        self.line((x, y+h+.01), (x+w*ease(self.t/.44), y+h+.01), weight=4)

    # Comparisons always use an explicitly related, *different* moment.
    @_layout("等高对照", "pair", "compare result opening end", needs="proof")
    def matched(self):
        for src, left in [(self.proof, .055), (self.image, .525)]:
            self.panel(src, (left, .12, .42, .62), radius=.01)
        self.line((.50, .17), (.50, .17+.52*self.p))

    @_layout("前后叠放", "pair", "compare result opening", 2, needs="proof")
    def stack(self):
        self.panel(self.proof, (.04, .075, .54, .57), radius=.014)
        self.panel(self.image, (.407+.12*(1-self.p), .23, .554, .56), radius=.014, border=True)

    @_layout("中轴拉幕", "pair", "compare result", 2, needs="proof")
    def wipe(self):
        box = (.075, .082, .85, .72)
        self.panel(self.proof, box)
        k = ease((self.t-.15)/.65)
        p = self.panel(self.image, box, reveal=k)
        x = p[0]+p[2]*k
        self.line((x, p[1]), (x, p[1]+p[3]), weight=4)

    @_layout("参考图钉在侧边", "pair", "compare action result", needs="proof")
    def reference(self):
        self.panel(self.image, (.285, .08, .68, .72), radius=.01)
        self.panel(self.proof, (.04, .18+.045*(1-self.p), .22, .49), radius=.01)
        self.corners((.04, .18, .22, .49), length=.018)

    @_layout("上下双轨", "pair", "compare context action", needs="proof")
    def ledger(self):
        self.panel(self.proof, (.08, .063, .84, .35))
        self.panel(self.image, (.08, .46, .84, .35), reveal=self.p)
        self.line((.22, .44), (.78, .44))

    @_layout("从单图到双幅", "pair", "opening compare result end", 2, needs="proof")
    def make_room(self):
        self.panel(self.proof, (.28-.235*self.p, .11, .44, .65), radius=.012)
        self.panel(self.image, (.515+.49*(1-self.p), .11, .44, .65), radius=.012)

    @_layout("暗底追溯", "pair", "opening compare context reset", 2, needs="proof")
    def flashback(self):
        self.live(1.05, dim=.28+.35*self.p)
        self.panel(self.proof, (.052, .1, .4-.08*self.p, .65), border=True)
        self.panel(self.image, (.48, .12, .48, .62), reveal=self.p)

    @_layout("上角底片", "pair", "compare play context result", needs="proof")
    def inset(self):
        self.live(1+.036*ease(self.t))
        self.panel(self.proof, (.03, .06, .255, .32), reveal=self.p, border=True)

    @_layout("实景变焦对照", "pair", "action compare result clue", 2, needs="proof")
    def relay(self):
        k = ease((self.t-.10)/.48)
        self.panel(self.proof, (.05, .09, .54-.18*k, .68), radius=.008)
        self.panel(self.image, (.62-.19*k, .09, .33+.19*k, .68), radius=.008)

    @_layout("全图与原始局部", "pair", "compare action result clue", needs="proof")
    def proof_lens(self):
        self.panel(self.image, (.28, .095, .68, .68), radius=.012)
        self.panel(self.proof, (.035, .18, .275, .49), circle=True)
        self.line((.33, .43), (.33+.082*self.p, .43))

    @_layout("左右依次显影", "pair", "opening compare result", 2, needs="proof")
    def proofs(self):
        self.panel(self.proof, (.045, .105, .435, .654), reveal=.35+.65*self.p)
        self.panel(self.image, (.52, .105, .435, .654), reveal=self.q)

    @_layout("斜向对页", "pair", "compare result end", needs="proof")
    def stagger(self):
        self.panel(self.proof, (.052, .068, .408, .54), radius=.009)
        self.panel(self.image, (.54, .245-.04*self.p, .408, .54), radius=.009)
        self.line((.476, .563), (.476+.047*self.p, .289))

    # Software-specific layouts. A field, table or preview is supplied by
    # observation, never reconstructed from a prompt or a fictional UI.
    @_layout("输入框放大", "field", "action choice", needs="focus")
    def ui_field(self):
        panel = self.panel(self.detail, (.08, .205, .84, .43), radius=.014)
        x, y, w, h = panel
        self.line((x+.012, y+h+.017), (x+.012+(w-.024)*ease(self.t/.5), y+h+.017), weight=4)

    @_layout("菜单旁路", "field", "choice action", 2, needs="focus")
    def ui_menu(self):
        src = self.panel(self.image, (.045, .1, .54, .68), radius=.01)
        rect = self.locate(src)
        self.corners(rect, gap=.004, length=.01)
        x, y, w, h = rect
        self.line((x+w, y), (.61, .12))
        self.line((x+w, y+h), (.61, .76))
        self.panel(self.detail, (.626, .12+.03*(1-self.p), .327, .64), radius=.01)

    @_layout("点按落圈", "field", "action choice", needs="focus")
    def ui_press(self):
        box = self.locate(self.live(1.32, _center(self.focus)))
        a, b = _center(box)
        for lag in (0, .055):
            k = ease((self.t-lag)/.27)
            if 0 < k < 1:
                cv2.ellipse(self.out, self.point(a, b), self.point(.012+.022*k, .022+.039*k),
                            0, -112, -112+360*(1-k), self.mark, max(1, round((1-k)*4)), cv2.LINE_AA)
        self.line((box[0], box[1]+box[3]), (box[0]+box[2]*self.p, box[1]+box[3]))

    @_layout("读框滑轨", "field", "action choice context", needs="focus")
    def ui_read(self):
        main = self.panel(self.image, (.055, .05, .89, .75), radius=.009)
        x, y, w, h = self.locate(main)
        for edge in (y-.01, y+h+.01):
            self.line((x-.057*(1-self.p), edge), (x+w+.057*(1-self.p), edge), weight=3)
        self.line((x-.012, y-.011), (x-.012, y+h+.011), color=self.light, weight=5)

    @_layout("局部悬浮窗", "field", "action result choice", 2, needs="focus")
    def ui_float(self):
        self.live(dim=.22)
        x, y, w, h = self.panel(self.detail, (.155, .123-.028*self.p, .69, .66), radius=.012)
        self.line((x, y-.018), (x+w*.22, y-.018), weight=5)
        self.line((x+w*.235, y-.018), (x+w, y-.018), weight=1, color=self.light)

    @_layout("选中行释义", "field", "choice action result", needs="focus")
    def ui_selected(self):
        x, y, w, h = self.isolate(.63)
        self.line((x-.009, y+h/2), (x-.009, y+h*.5*(1-self.p)), weight=6)
        self.line((x-.009, y+h/2), (x-.009, y+h*.5*(1+self.p)), weight=6)

    @_layout("索引侧栏", "field", "context action choice", needs="focus")
    def ui_index(self):
        self.panel(self.image, (.37-.025*self.p, .108, .61, .67), radius=.009)
        self.panel(self.detail, (.04, .115, .26, .66), reveal=self.p)
        self.line((.324, .155), (.324, .72), color=self.light)

    @_layout("抽屉展示", "field", "choice action result", 2, needs="focus")
    def ui_drawer(self):
        self.panel(self.image, (.05, .06, .9, .72-.31*self.p), radius=.012)
        self.panel(self.detail, (.085, .49+.46*(1-self.p), .83, .307), radius=.006)
        self.line((.44, .492), (.56, .492), weight=4)

    @_layout("列组依次展开", "columns", "opening result end", 2, needs="columns")
    def ui_columns(self):
        for i, col in enumerate(np.array_split(self.detail, 3, axis=1)):
            k = 1 if not i else ease((self.t-.095*i)/.18)
            self.panel(col, (.082+.287*i, .087+.054*(1-k), .261, .69), reveal=.01+.99*k, radius=.009)

    @_layout("原图合页归位", "columns", "result end", 2, needs="columns")
    def ui_join(self):
        x, y = fit(self.detail, self.w*.77, self.h*.70)
        a, b = x/self.w, y/self.h
        for i, col in enumerate(np.array_split(self.detail, 3, axis=1)):
            gap = (.036*(1-ease((self.t-.28)/.26)))*(i-1)
            self.panel(col, (.5-a/2+i*a/3+gap, .437-b/2, a/3, b))

    def opening_columns(self):
        """Show the first column on frame zero, then answer the opening question."""
        x, y = fit(self.detail, self.w*.512, self.h*.65)
        a, b = x/self.w, y/self.h
        reveal = (1+ease((self.t-.15)/.19)+ease((self.t-.35)/.19))/3
        left = .701-a*reveal/2
        self.panel(self.detail, (left, .447-b/2, a, b), reveal=reveal, radius=.008)
        self.corners((left+max(0, reveal-1/3)*a, .447-b/2, a/3, b),
                     gap=.011, length=.017*ease((self.t-.48)/.15))

    @_layout("三栏巡检", "columns", "result end", needs="columns")
    def ui_inspect(self):
        b = self.panel(self.detail, (.062, .08, .876, .714), radius=.006)
        x, y, w, h = b
        u = ease((self.t-.19)/.12)+ease((self.t-.5)/.12)
        self.corners((x+w*u/3, y, w/3, h))

    @_layout("导出预览灯箱", "proof", "opening result end", needs="focus")
    def ui_lightbox(self):
        self.panel(self.detail, (.11, .077, .78, .718), radius=.01)
        for i in range(11):
            length = .028 if i % 5 == 0 else .013
            self.line((.064, .16+.055*i), (.064+length*self.p, .16+.055*i))
            self.line((.936, .16+.055*i), (.936-length*self.p, .16+.055*i))

    @_layout("更改切线", "proof", "compare result", 2, needs="proof")
    def ui_difference(self):
        box = (.052, .067, .896, .724)
        self.panel(self.proof, box)
        k = (.04+.9*ease((self.t-.09)/.51)) if self.t < .77 else .94-.44*ease((self.t-.77)/.2)
        x, y, w, h = self.panel(self.image, box, reveal=k)
        self.line((x+w*k, y), (x+w*k, y+h), weight=3)
        cv2.circle(self.out, self.point(x+w*k, y+h/2), max(3, self.w//150), self.mark, -1, cv2.LINE_AA)

    @_layout("对齐基准线", "proof", "compare result opening", needs="proof")
    def ui_baseline(self):
        for i, src in enumerate((self.proof, self.image)):
            self.panel(src, (.061+i*.465, .098, .415, .665), radius=.008)
        for y in (.082, .78):
            self.line((.07, y), (.07+.86*self.p, y))
        self.line((.468, .43), (.532, .43), weight=4)
        self.line((.52, .41), (.532, .43), weight=4)
        self.line((.52, .45), (.532, .43), weight=4)

    @_layout("原件到成品", "proof", "opening result compare", 2, needs="proof")
    def ui_origin(self):
        self.panel(self.proof, (.053, .213, .24, .442), radius=.018)
        self.line((.315, .44), (.315+.1*self.p, .44))
        self.panel(self.image, (.424, .067, .521, .716), reveal=.1+.9*self.p, radius=.015)

    @_layout("宽幅正文聚焦", "field", "context action choice result", needs="focus")
    def ui_paragraph(self):
        x, y, w, h = self.panel(self.detail, (.06, .16, .88, .55), radius=.012)
        self.corners((x, y, w, h), gap=.012, length=.03*self.p)
        self.line((x+.02*w, y+h+.041), (x+.22*w, y+h+.041), color=self.light, weight=4)

    # Horror uses only pixels actually observed in the game. Light, movement
    # and off-screen space can guide attention, never manufacture a threat.
    @_layout("缓慢探身", "tension", "pause clue context opening", needs="focus")
    def fear_peek(self):
        a, b = _center(self.focus)
        k = ease((self.t-.17)/.64)
        self.live(1+.29*k, (.5+(a-.5)*k, .5+(b-.5)*k))

    @_layout("闭眼留缝", "tension", "pause reset context", 2)
    def fear_lids(self):
        self.live()
        k = .094+.26*(1-ease(self.t/.43))
        for sign in (-1, 1):
            pts = [self.point(x, (.5+sign*(.5-k-.055*(2*x-1)**2))) for x in np.linspace(0, 1, 32)]
            edge = self.h if sign == 1 else 0
            cv2.fillPoly(self.out, [np.int32([*pts, (self.w, edge), (0, edge)])], (7, 5, 4), cv2.LINE_AA)

    @_layout("门隙见景", "tension", "clue pause opening", 2, needs="focus")
    def fear_slit(self):
        x = _center(self.locate(self.live()))[0]
        left = round(max(0., x-.09-.54*self.p)*self.w)
        right = round(min(1., x+.09+.54*self.p)*self.w)
        self.out[:, :left] //= 5
        self.out[:, right:] //= 5

    @_layout("暗处引视", "tension", "pause clue context", needs="focus")
    def fear_pool(self):
        x, y = _center(self.locate(self.live()))
        yy, xx = np.mgrid[:90, :160]
        d = ((xx-x*160)**2+(yy-y*90)**2)/(2400.-1900.*self.p)
        mask = cv2.resize(np.float32(.39+.61*np.exp(-d)), (self.w, self.h))
        cv2.multiply(self.out, cv2.merge([mask]*3), dst=self.out, dtype=cv2.CV_8U)

    @_layout("窗边定点回看", "replay", "clue pause", needs="focus")
    def fear_review(self):
        src = self.panel(self.image, (.03, .08, .495, .68))
        focus = self.locate(src)
        self.corners(focus, gap=.007, length=.012)
        x, y, w, h = self.panel(self.detail, (.578, .134, .394, .585), reveal=self.p)
        start = (focus[0]+focus[2]+.008, focus[1]+focus[3]/2)
        stop = (x, y+h+.018)
        self.line(start, tuple(a+(b-a)*self.p for a, b in zip(start, stop)))
        self.line(stop, (x+w*self.p, stop[1]))

    @_layout("听声看向边缘", "tension", "clue pause play", needs="focus")
    def fear_listen(self):
        rect = self.locate(self.live())
        x, y = _center(rect)
        side = 0 if x < .5 else 1
        self.line((side, y), (side+(x-side)*.74*self.p, y), weight=1)
        self.corners(rect, length=.01*self.q)

    @_layout("锁定画内屏幕", "device", "play action opening", needs="focus")
    def fear_screen(self):
        box = self.locate(self.live(1+.7*ease(self.t/.32), _center(self.focus)))
        self.corners(box, gap=.013, length=.02*(1-ease((self.t-.6)/.23)))

    @_layout("从屏幕退回房间", "device", "context play reset clue", needs="focus")
    def fear_room(self):
        a, b = _center(self.focus)
        k = 1-ease((self.t-.09)/.43)
        self.live(1+min(1.55, max(.0, .9/max(self.focus[2:])-1))*k, (a, b))

    @_layout("双重视线", "device", "compare opening play clue", 2, needs="proof")
    def fear_parallel(self):
        self.panel(self.proof, (.026, .094, .448, .68))
        self.panel(self.image, (.526, .094, .448, .68))
        k = .19*self.p
        self.line((.5, .435-k), (.5, .435+k), color=(60, 84, 190), weight=4)
        for j in (-1, 1):
            self.line((.5, .43), (.5+j*.016, .43), weight=3)

    @_layout("收起旧画面", "device", "reset compare play", 2, needs="proof")
    def fear_pocket(self):
        self.live()
        k = ease(self.t/.42)
        self.panel(self.proof, (.03, .027+.46*k, .94-.72*k, .86-.55*k), border=True)

    @_layout("前情压在上沿", "replay", "reset compare clue", needs="proof")
    def fear_echo(self):
        self.live(dim=.59+.41*self.p)
        self.panel(self.proof, (.63, .056, .326, .273), border=True)
        self.line((.64, .352), (.64+.3*(1-ease(self.t)), .352))

    @_layout("暗角逼近", "tension", "play context pause opening")
    def fear_edges(self):
        self.live(1+.07*ease(self.t))
        y, x = np.mgrid[-1:1:90j, -1:1:160j]
        falloff = np.float32(1-np.clip((x*x+y*y)*(.18+.21*self.t), 0, .65))
        mask = cv2.resize(falloff, (self.w, self.h))
        cv2.multiply(self.out, cv2.merge([mask]*3), dst=self.out, dtype=cv2.CV_8U)

    @_layout("暗场重启", "reset", "reset end context")
    def fear_reset(self):
        self.live(1+.1*(1-self.p), dim=.43+.57*ease(self.t/.31))
        for y in (.078, .838):
            self.line((.5-.13*(1-self.q), y), (.5+.13*(1-self.q), y), weight=1)

    @_layout("盲区保留", "device", "play clue pause", needs="focus")
    def fear_blindspot(self):
        src = self.live()
        x, y, w, h = self.locate(src)
        a, b = self.point(x, y)
        z, r = self.point(x+w, y+h)
        part = self.out[max(0, b):r, max(0, a):z]
        cv2.convertScaleAbs(part, dst=part, alpha=1-.34*self.p)
        self.line((x, y-.01), (x+w*self.p, y-.01), weight=2)

    @_layout("两侧警戒线", "tension", "pause context play")
    def fear_perimeter(self):
        self.live()
        for side in (-1, 1):
            a = .5+side*(.475-.022*ease(self.t))
            self.line((a, .31), (a, .31+.32*self.p), color=(68, 86, 189), weight=2)
            for y in (.31, .63):
                self.line((a, y), (a-side*.012, y), weight=2)

    @_layout("回看前景让位", "replay", "compare clue reset", 2, needs="proof")
    def fear_overlap(self):
        self.panel(self.proof, (.045, .087, .67, .622))
        self.panel(self.image, (.373, .305-.112*self.p, .59, .568), border=True)


def render_design(key, image, t, *, genre, focus=None, proof=None, size=(1920, 1080)):
    spec = DESIGNS[key]
    if genre not in spec.genres or not 0 <= t <= 1:
        raise ValueError("分镜题材或画面时刻不匹配")
    if (spec.needs in ("focus", "columns") and not focus) or (spec.needs == "proof" and proof is None):
        raise ValueError("分镜缺少实际焦点或对照证据")
    canvas = Stage(image, t, size, genre, focus, proof)
    getattr(canvas, key)()
    return canvas.out
