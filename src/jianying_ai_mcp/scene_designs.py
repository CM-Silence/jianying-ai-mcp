"""Story pictures on the native 1080 × 1920, 30 fps speaker stage.

Only the stock, guides and individual samples are drawn. Each shot stays on
its own source clock. A pose is (frame, zoom, right_px, down_px, degrees, alpha)
relative to the reviewed panel, never a new crop of the original media.
"""
from __future__ import annotations

from math import cos, radians, sin

import numpy as np
from PIL import Image, ImageDraw, ImageFilter

from .production_graphics import ProductionError
from .scene_motion import _plate, _pose, _sheet


def _spec(role, family, energy, name, description):
    return dict(name=name, family=family, description=description, energy=energy, roles=(role,))


DESIGNS: dict[str, dict] = {
    "contact_print": _spec("division", "film", 2, "接触印相", "第一格沿片轨上卷停片，第二格从暗红底光里显影。"),
    "bound_spread": _spec("division", "paper", 2, "骑马钉跨页", "上页落定露出装订线，下页沿书脊打开，两幅共用一条折痕。"),
    "drafting_square": _spec("division", "measure", 1, "制图直角尺", "横尺定第一幅的底，竖尺沿右缘下行校齐第二幅。"),
    "pinned_proofs": _spec("division", "print", 2, "晾相夹", "夹子咬住第一张相片，另一张以夹口为轴短摆后停稳。"),
    "sliding_mount": _spec("division", "mechanism", 2, "抽屉片匣", "片匣先抽出空槽，第二镜连同底托滑进倒角卡口。"),
    "copy_stand": _spec("division", "camera", 1, "翻拍台", "镜头由单幅退到双幅，四个对位角同时合到两幅的外沿。"),
    "counterweight": _spec("division", "mechanism", 3, "对重吊架", "第一张沿吊索上提，配重下滑到第二张的托架，两项一起停稳。"),
    "transfer_leaf": _spec("division", "paper", 2, "复写联单", "蓝色复写衬从第一联抽出，移到底下承接第二联。"),
    "album_corners": _spec("division", "print", 1, "相册插角", "两张实拍先后斜插进对角纸袋，插角压住边缘。"),
    "exposure_gate": _spec("division", "camera", 3, "双片闸门", "上幅定位时下方留出一道窄缝，遮幅片分开露出第二格。"),
    "binding_tape": _spec("division", "paper", 3, "封样布带", "窄布带从第一张样片背后放出，拐过中缝将两张样片联结。"),
    "inspection_lamp": _spec("division", "light", 1, "校样灯台", "灯池从单样下移，第二幅接光，再退成均匀双幅灯面。"),
    "studio_wings": _spec("setting", "stage", 2, "双层侧幕", "近侧遮片先退，后排景片从窄门两侧卸开，工位承接推镜。"),
    "studio_iris": _spec("setting", "camera", 3, "光圈入室", "多叶光圈旋开到工作室全景，进入第二处环境后缓慢拉远。"),
    "roller_blind": _spec("setting", "mechanism", 2, "卷帘见景", "透光卷帘抬起，背光随帘杆向上收，第二处场景逐渐靠近。"),
    "paper_arch": _spec("setting", "paper", 2, "穿过拱门", "镜头越过两重错开的纸拱，转到工位后沿原轴刹住。"),
    "sun_louvres": _spec("setting", "light", 1, "百叶斜光", "窗棂和漫射斜光以不同速度掠过远景，工位在散光中停下。"),
    "focus_bellows": _spec("setting", "camera", 1, "皮腔调焦", "焦外的室内色块凝成清晰背景，取景皮腔的两层暗角依次退开。"),
    "stage_apron": _spec("setting", "stage", 2, "越过台口", "机位越过低处的台沿和高处檐口，落进工作室后保持水平。"),
    "plan_elevation": _spec("setting", "measure", 2, "平面起立", "制图纸上露出取景框，标尺沿两轴分离，实景从网格后显出。"),
    "vellum_cascade": _spec("setting", "paper", 3, "描图纸翻叠", "三张透光薄页绕纸钉先后掀开，最后一页带出第二处景深。"),
    "rail_parallax": _spec("setting", "stage", 1, "廊道横移", "从近处虚化立柱与远处细框之间横移进入，工位停在画面轴心。"),
    "loupe_focus": _spec("detail", "camera", 2, "放大镜合焦", "环形刻度围住小窗，两侧焦标在实拍变化点锁合。"),
    "film_feed": _spec("detail", "film", 2, "胶片进齿", "胶片沿横向进给，齿孔停住，压片簧扣下对准动作。"),
    "hinged_index": _spec("detail", "paper", 2, "索引翻签", "窗页绕左上角展开，动作发生时索引耳从页后探出。"),
    "iris_matte": _spec("detail", "camera", 3, "双刃取景", "两枚斜口遮片分开校准视野，动作结束后沿原缝合回。"),
    "print_stack": _spec("detail", "print", 2, "抽出拍立得", "实拍从两张错位相纸里抽起，后两张在动作处收拢。"),
    "split_caliper": _spec("detail", "measure", 1, "游标量距", "两只量爪先夹定画幅，游标走到变化时刻再松开。"),
    "trace_overlay": _spec("detail", "measure", 1, "描图套准", "半透明坐标纸先落下，实拍与对位十字从两侧合拢。"),
    "adhesive_seal": _spec("detail", "paper", 2, "纸胶封边", "图纸向一角归位，胶带沿对角压实，结束时先揭开胶带。"),
    "lightbox_slide": _spec("detail", "light", 1, "灯箱透片", "透明片先入暗匣，灯池从一侧扫到另一侧，曝光落稳。"),
    "pull_tab": _spec("detail", "mechanism", 3, "抽拉观察窗", "纸尾滑出套封，带动实拍居中，最后由拉耳将小窗收回。"),
    "pigment_fan": _spec("palette", "paper", 2, "铆钉扇谱", "每张色页从书上取出，围着同一枚铆钉展开，合扇收尾。"),
    "book_tabs": _spec("palette", "print", 1, "索引色册", "各块实物色签按取样顺序立入槽口，页耳交错留出比色面。"),
    "specimen_tray": _spec("palette", "mechanism", 2, "颜料瓷盘", "色点抛到白瓷凹槽，落成一排独立色碟，末尾整盘撤走。"),
    "fabric_line": _spec("palette", "stage", 2, "挂布比色", "带齿布样沿弧线飞向晾绳，各自绕夹点摆稳。"),
    "ribbon_loom": _spec("palette", "print", 1, "横织色带", "从实物中逐条拉出长色带，沿共同切边依次排成横向色谱。"),
    "brush_archive": _spec("palette", "ink", 3, "试笔留色", "取样色点在试纸上铺成干笔刷痕，保留每一笔的实色中心。"),
    "accordion_book": _spec("palette", "paper", 3, "手风琴色折", "色页沿交替斜边拼成连续折页，末尾向中线合拢。"),
    "tile_mosaic": _spec("palette", "measure", 2, "拼样砖", "实物色块错峰升起，落成两排相接的菱形样砖。"),
}


PAPER = "#F7F3E7"
INK = "#222529"
BRASS = "#DCB574"


def _p(t, z=1., x=0., y=0., r=0., a=1.):
    return t, z, x, y, r, a


def _pivot(t, anchor, z, r, a=1.):
    """Rotate/scale about a physical pin, expressed relative to the sheet centre."""
    x, y = anchor
    c, s = cos(radians(r)), sin(radians(r))
    return _p(t, z, x-z*(x*c-y*s), y-z*(x*s+y*c), r, a)


def _move(layer, points):
    if points:
        _pose(layer, [(t, z, x/540, -y/960, r, a) for t, z, x, y, r, a in points])


def _stock(size, color=(0, 0, 0, 0)):
    return Image.new("RGBA", size, color)


class _Stage:
    """Use numbered lanes so an earlier insert cannot reverse the layer order of a later one."""
    def __init__(self, folder, back, front, kind):
        self.folder = folder
        self.back, self.front = back, front
        self.kind = kind
        self.order = [0, 0]

    def put(self, base, center, art, points=(), *, above=False, lane=None):
        self.order[above] += 1
        side = "上" if above else "底"
        index = self.order[above]
        track = lane or f"{self.kind}{side}层 {index}"
        name = f"plane-{'top' if above else 'base'}-{index}"
        item = _plate(self.folder, name, base, center, art)
        _move(item, points)
        (self.front if above else self.back)[track].append(item)
        return item

    def mount(self, clip, points, margin=8, color=PAPER, art=None):
        x, y, w, h = clip["panel_rect"]
        _move(clip, points)
        if art is None:
            art = _sheet((w+margin*2, h+margin*2), color, min(8, margin))
        return self.put(clip, (x+w/2, y+h/2), art, points)


def _desk_surface(design):
    """A fixed dark caption shelf below the moving prints."""
    paper = design in ("bound_spread", "pinned_proofs", "transfer_leaf", "binding_tape", "album_corners")
    y, x = np.ogrid[:160, :90]
    color = (74, 63, 54) if paper else (35, 42, 49)
    light = (1-.45*((x-36)/62)**2-.22*((y-42)/88)**2) * np.clip((159-y)/47, .35, 1)
    image = Image.fromarray(np.uint8(light[..., None]*color)).resize((1080, 1920)).convert("RGBA")
    d = ImageDraw.Draw(image)
    if design == "drafting_square":
        for u in range(28, 1080, 32):
            d.line((u, 0, u, 1430), "#35404A")
        for v in range(0, 1432, 32):
            d.line((0, v, 1080, v), "#35404A")
    if design in ("bound_spread", "album_corners"):
        d.rounded_rectangle((37, 201, 1043, 1430), 16, "#BAA989" if design == "bound_spread" else "#736250")
        for v in range(214, 1423, 11):
            for u in (48, 1032):
                d.line((u, v, u, v+4), "#F0DDC0", 2)
    if design in ("counterweight", "sliding_mount"):
        for u in (35, 1045):
            d.rounded_rectangle((u-9, 182, u+9, 1414), 9, "#161B1F", outline="#586069", width=2)
            if design == "counterweight":
                d.line((u, 0, u, 1410), "#A49882", 3)
    if design == "contact_print":
        d.rounded_rectangle((8, 90, 1072, 1430), 16, "#171615", outline="#5E5446", width=2)
    return image


def _film_rail(w, h):
    strip = _stock((w, h), "#17181A")
    d = ImageDraw.Draw(strip)
    for u in range(10, w-19, 37):
        d.rounded_rectangle((u, 4, u+18, h-5), 3, "#D4CBB6")
    return strip


def _corner_marks(w, h, *, fill=BRASS, solid=False):
    guide = _stock((w, h))
    d = ImageDraw.Draw(guide)
    for x, i in ((0, 1), (w-1, -1)):
        for y, j in ((0, 1), (h-1, -1)):
            if solid:
                d.polygon([(x, y), (x+45*i, y), (x, y+45*j)], fill)
                d.line((x+43*i, y, x, y+43*j), "#BCA886", 2)
            else:
                d.line([(x+41*i, y), (x, y), (x, y+41*j)], fill, 6)
    return guide


def _soft_box(size, color, radius):
    w, h = size
    image = _stock(size)
    ImageDraw.Draw(image).rounded_rectangle((radius, radius, w-radius, h-radius), radius, color)
    return image.filter(ImageFilter.GaussianBlur(radius*.58))


def _desk_light(still, design):
    """Spill the first print's colours over the desk while there is only one task.

    Eight by five colour averages carry no discernible detail or second image.
    The shelf below the paper stays dark enough for dialogue throughout.
    """
    colors = still.resize((8, 5), Image.Resampling.BOX)
    light = colors.resize((1080, 1920), Image.Resampling.BICUBIC).convert("RGBA")
    if design == "drafting_square":
        grid = ImageDraw.Draw(light)
        for x in range(28, 1080, 32):
            grid.line((x, 0, x, 1430), "#78848B")
        for y in range(0, 1432, 32):
            grid.line((0, y, 1080, y), "#78848B")
    y, x = np.ogrid[:192, :108]
    pool = np.maximum(0, 1-((x-35)/125)**2-((y-51)/132)**2)
    mask = np.uint8(192*pool*np.clip((144-y)/57, 0, 1))
    light.putalpha(Image.fromarray(mask).resize(light.size, Image.Resampling.BICUBIC))
    return light


def _approach(scene, first):
    """Retract a checked portrait crop along a convex path to the wide print.

    Each interpolated frame contains the portion common to both endpoints.
    When there is no approved close-up the entire landscape starts in view.
    """
    _, y, w, h = first["panel_rect"]
    dy = 960-(y+h/2)
    if "opening_focus" in scene:
        z = 1920/h
        x = (.5-scene["opening_focus"])*(w*z-1080)
    else:
        z, x, dy = 1.104, 0, 273

    def draw(t, left, to_y=0, to_x=0, angle=0):
        if not t and "opening_focus" not in scene:
            # Start high in the light, then push gently into the uncut landscape.
            return _p(0, 1.058, y=221)
        return _p(t, 1+(z-1)*left, left*x+(1-left)*to_x, left*dy+(1-left)*to_y, angle)
    return draw


def division(folder, scene, first, second, still, back, front):
    """Hold the final live exposure of item one throughout the whole spoken conclusion."""
    design = scene["design"]
    st = _Stage(folder, back, front, "对照")
    n = scene["frames"][1]-scene["frames"][0]
    length = second["start"]+second["duration"]-first["start"]
    both = {**first, "duration": length, "source_duration": length}
    st.put(both, (540, 960), _desk_surface(design))
    if "opening_focus" not in scene:
        # Register the wash with the underlying desk grid. A drifting second
        # grid would produce a moiré pattern during the pull-back.
        st.put(first, (540, 960), _desk_light(still, design), [
            _p(0, a=.91), _p(n-26), _p(n-16, a=.74), _p(n-5, a=.05), _p(n-1, a=0)])
    st.put(second, (540, 529), still, above=True, lane="留样")
    pull = _approach(scene, first)
    margin, stock = 10, PAPER
    if design == "contact_print":
        margin, stock = 5, "#DFD1AC"
        # The sprockets keep travelling as the first frame arrives at the gate.
        for side in (-1, 1):
            strip = _film_rail(1332, 25).transpose(Image.Transpose.ROTATE_90)
            st.put(both, (540+side*508, 759), strip, [
                _p(0, y=96), _p(n-22, y=85), _p(n-11, y=18), _p(n-2), _p(n+5, y=-8), _p(n+10, y=-9)])
        top = [pull(0, 1), pull(n-25, .99), pull(n-20, .85, 246), pull(n-14, .32, 216),
               pull(n-9, .08, 135), _p(n-4, y=24), _p(n-1)]
        lower = [_p(0, .91, y=40, a=.56), _p(4, .968, y=21), _p(9, y=2), _p(12)]
        st.put(second, (540, 1137), _stock((944, 530), "#792610"),
               [(*p[:5], alpha) for p, alpha in zip(lower, (.44, .21, .028, 0.), strict=True)], above=True)
    elif design == "bound_spread":
        # The book gutter is shared. Both leaves open towards the same binding.
        leaf = _stock((1000, 62))
        d = ImageDraw.Draw(leaf)
        for i in range(31):
            shade = int(105*(1-i/31)**2)
            d.line((0, 30-i, 999, 30-i), (31, 14, 5, shade))
            d.line((0, 31+i, 999, 31+i), (249, 241, 216, shade))
        for u in (216, 752):
            d.rounded_rectangle((u, 28, u+40, 34), 2, "#75695B")
            d.line((u+2, 30, u+38, 30), PAPER, 2)
        st.put(both, (540, 833), leaf, [_p(0, .7, a=0), _p(n-17, .7, a=0), _p(n-4), _p(n+8, 1.004)])
        top = [pull(0, 1), pull(n-26, .98), pull(n-20, .81), pull(n-11, .21),
               _pivot(n-6, (0, 303), .962, -1.1), _p(n-1)]
        lower = [_pivot(0, (0, -303), .72, 2.8, .83), _pivot(4, (0, -303), .91, 1.3),
                 _pivot(9, (0, -303), .994, .26), _p(15)]
    elif design == "drafting_square":
        margin = 5
        stock = "#CBD9D9"
        top = [pull(0, 1), pull(n-27, 1), pull(n-18, .69), pull(n-8, .085), _p(n-1)]
        rule = _stock((970, 25), "#ACBAB7")
        d = ImageDraw.Draw(rule)
        for i in range(8, 966, 10):
            d.line((i, 0, i, 17 if i % 50 == 8 else 8), "#334040", 2)
        # Socket the first ruler directly under the print. The second leg only
        # extends from that joint when the second photograph actually begins.
        foot = [(t, z, x, y+283*(z-1), r, 1. if z < 1.3 else 0.) for t, z, x, y, r, _ in top]
        st.put(both, (540, 812), rule, foot)
        leg = rule.crop((0, 0, 590, 25)).transpose(Image.Transpose.ROTATE_90)
        st.put(second, (1037, 1107), leg, [
            _pivot(0, (0, -295), .04, 0, .25), _pivot(5, (0, -295), .47, 0),
            _pivot(10, (0, -295), .94, 0), _p(14)])
        lower = [_p(0, .972, x=-47, a=.52), _p(6, .99, x=-15), _p(14)]
    elif design == "pinned_proofs":
        margin = 15
        for k, y in enumerate((242, 850)):
            clip = _stock((116, 70))
            d = ImageDraw.Draw(clip)
            d.rounded_rectangle((3, 28, 112, 65), 5, "#252525")
            d.rounded_rectangle((30, 2, 86, 45), 11, outline="#ECD6A8", width=5)
            d.line((9, 58, 108, 58), "#6D6857", 2)
            base, t = (second, 1) if k else (first, n-9)
            st.put(base, (703, y), clip, [_p(0, .6, y=-44, r=9, a=0), _p(t, .6, y=-44, r=9, a=0),
                                           _p(t+4, 1.08, y=3, r=-1), _p(t+7)], above=True)
            if not k:
                # Continue the same physical clip, without replaying its entrance.
                st.put(second, (703, y), clip, above=True)
        top = [pull(0, 1), pull(n-23, .985), pull(n-15, .53), _pivot(n-9, (163, -280), .955, -4),
               _pivot(n-4, (163, -280), .995, .8), _p(n-1)]
        lower = [_pivot(0, (163, -280), .898, -7, .71), _pivot(5, (163, -280), .983, -2),
                 _pivot(10, (163, -280), .99, 1.1), _p(18)]
    elif design == "sliding_mount":
        tray = _sheet((994, 574), "#555C5B", 19)
        d = ImageDraw.Draw(tray)
        d.rounded_rectangle((55, 53, 1026, 609), 13, "#171B1D")
        d.rounded_rectangle((975, 312, 1039, 353), 14, "#70746F")
        st.put(both, (540, 1137), tray, [_p(0, x=1040), _p(n-19, x=1040), _p(n-11, x=593),
                                         _p(n-4, x=67), _p(n)])
        top = [pull(0, 1), pull(n-29, 1), pull(n-23, .78), pull(n-16, .29), pull(n-8, .02), _p(n-1)]
        lower = [_p(0, .972, x=59, a=.78), _p(4, .972, x=19), _p(8, .974), _p(13)]
        margin, stock = 6, "#C7C7BB"
    elif design == "copy_stand":
        margin = 4
        st.put(both, (540, 833), _corner_marks(1003, 1196), [
            _p(0, .63, a=0), _p(n-24, .63, a=0), _p(n-12, .8, a=.56), _p(n+3, .989), _p(n+12)])
        top = [pull(0, 1), pull(n-35, 1), pull(n-29, .83, 297), pull(n-21, .19, 289),
               pull(n-17, 0, 267), pull(n-12, 0, 223), pull(n-6, 0, 54), _p(n-1)]
        lower = [_p(0, .829, y=-57, a=.72), _p(6, .961, y=-14), _p(12)]
    elif design == "counterweight":
        block = _stock((44, 146))
        d = ImageDraw.Draw(block)
        d.rounded_rectangle((2, 4, 41, 139), 12, "#887046", outline=BRASS, width=3)
        for j in (24, 108):
            d.rectangle((2, j, 41, j+11), "#292828")
        for i, x in enumerate((35, 1045)):
            st.put(both, (x, 1137), block, [
                _p(0, y=-794), _p(n-19+i, y=-774), _p(n-11+i, y=-554), _p(n-4+i, y=-113),
                _p(n+2+i, y=13), _p(n+8+i)])
        top = [pull(0, 1), pull(n-21, 1), pull(n-16, .73, 338), pull(n-10, .135, 266),
               pull(n-6, 0, 83), pull(n-3, 0, -5), _p(n-1)]
        lower = [_p(0, .94, y=23, r=-1.1), _p(5, .995, y=-6, r=.3), _p(12)]
    elif design == "transfer_leaf":
        tissue = _sheet((978, 558), "#3C6782")
        d = ImageDraw.Draw(tissue)
        for j in range(60, 597, 26):
            d.ellipse((48, j, 57, j+9), "#242C37")
        st.put(both, (540, 1137), tissue, [
            _p(0, y=-608), _p(n-23, y=-451, r=-2.8), _p(n-11, x=13, y=-242, r=2.4),
            _p(n-3, x=26, y=-48, r=1.4), _p(n+6, x=11, r=.4)])
        top = [pull(0, 1), pull(n-30, .98), pull(n-22, .42), pull(n-15, .05), _p(n-8, x=-22, r=-2.1),
               _p(n-1)]
        lower = [_p(0, .985, x=40, y=-31, r=2.4, a=.39), _p(5, x=16, y=-4, r=.7), _p(10)]
    elif design == "album_corners":
        margin = 15
        for i, y in enumerate((529, 1137)):
            base = second if i else both
            t = 3 if i else n-9
            st.put(base, (540, y), _corner_marks(980, 566, fill="#E2CC9D", solid=True),
                   [_p(0, 1.085, a=0), _p(t, 1.085, a=0), _p(t+6, 1.008), _p(t+9)], above=True)
        top = [pull(0, 1), pull(n-27, .99), pull(n-20, .83), pull(n-12, .20),
               _p(n-8, .955, x=-41, y=37, r=-2.6), _p(n-1)]
        lower = [_p(0, .932, x=65, y=-32, r=2.1), _p(5, .991, x=14, y=-8, r=.5), _p(10)]
    elif design == "exposure_gate":
        margin, stock = 6, "#D8D3C0"
        for s in (-1, 1):
            mask = _stock((470, 525), "#171D21")
            d = ImageDraw.Draw(mask)
            d.line((4, 0, 4, 524), BRASS, 3)
            if s < 0:
                mask = mask.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            st.put(second, (540+s*235, 1137), mask, [
                _p(0, x=s*29), _p(3, x=s*104), _p(8, x=s*397), _p(13, x=s*544)], above=True)
        top = [pull(0, 1), pull(n-18, .995), pull(n-12, .71), pull(n-6, .13), _p(n-1)]
        lower = [_p(0, 1.024), _p(11, 1.016), _p(30)]
    elif design == "binding_tape":
        tape = _stock((968, 43), "#B07943")
        d = ImageDraw.Draw(tape)
        for y in (5, 36):
            for x in range(0, 968, 12):
                d.line((x, y, x+6, y), "#E8D3A4", 2)
        for side in (-1, 1):
            st.put(both, (540+side*473, 833), tape.transpose(Image.Transpose.ROTATE_90), [
                _p(0, y=-724), _p(n-17, y=-572), _p(n-7, y=-182), _p(n+1, y=-12), _p(n+5)])
        st.put(both, (540, 833), tape, [_p(0, .05, x=-479), _p(n-6, .05, x=-479),
                                       _p(n+1, .48, x=-250), _p(n+8, .949, x=-25), _p(n+12)])
        top = [pull(0, 1), pull(n-22, 1), pull(n-15, .72), pull(n-7, .08), _p(n-1)]
        lower = [_pivot(0, (-470, -264), .86, 1, .71), _pivot(7, (-470, -264), .985, .4), _p(12)]
    elif design == "inspection_lamp":
        margin = 4
        glow = _soft_box((1072, 744), "#FCEBC8", 76)
        st.put(both, (540, 529), glow, [
            _p(0, 1.18, y=258, a=.49), _p(n-22, 1.1, y=93, a=.82), _p(n-12, 1.1, y=32),
            _p(n+3, 1.09, y=533), _p(n+11, 1.075, y=608, a=.86), _p(n+25, 1.7, y=304, a=.19)])
        top = [pull(0, 1), pull(n-33, .96), pull(n-26, .76), pull(n-14, .16), pull(n-6, .015), _p(n-1)]
        lower = [_p(0, .982, a=.42), _p(8, .995, a=.91), _p(18)]
    else:
        raise ProductionError("对照分镜没有匹配的双幅场景")
    st.mount(first, top, margin, stock)
    st.mount(second, lower, margin, stock)
    # The backing is a separate, stationary native piece after the freeze.
    st.put(second, (540, 529), _sheet((944+margin*2, 530+margin*2), stock, min(8, margin)))


def _wing(w, h, edge, side, alpha, light=False):
    """A cut paper side flat. The bevel is on the inner edge, towards the stage."""
    image = _stock((w, h))
    d = ImageDraw.Draw(image)
    pts = [(0, h), (0, 0), *edge]
    shade = (182, 169, 144) if light else (26, 29, 34)
    d.polygon(pts, (*shade, alpha))
    d.line(edge, (213, 193, 147, alpha), 5)
    return image if side < 0 else image.transpose(Image.Transpose.FLIP_LEFT_RIGHT)


def _iris():
    """An eight-blade aperture with a real transparent centre."""
    image = _stock((1230, 1230))
    draw = ImageDraw.Draw(image)
    def radial(r, a):
        return (615+cos(radians(a))*r, 615+sin(radians(a))*r)
    for i in range(8):
        angle = i*45
        contour = [radial(243, angle), radial(243, angle+45), radial(576, angle+70),
                   radial(576, angle+25)]
        draw.polygon(contour, (19+i*2, 23+i*2, 29+i*2, 227))
        draw.line(contour[1:3], (220, 207, 178, 78), 3)
        draw.line(contour[:2], (199, 176, 127, 225), 4)
    return image


def _camera(clip, keys):
    # Bottom anchor is shared by the crop safety test and the outgoing exposure.
    h = clip["panel_rect"][3]
    _move(clip, [_p(t, z, y=(1-z)*h/2, a=alpha[0] if alpha else 1.) for t, z, *alpha in keys])


def setting(folder, scene, clip, back, front):
    """Move only the room, below the source-clock portrait and subtitle shade.

    Every flat is fully clear before the handoff. The incoming camera rests
    through the first 22 frames so the edge never has a second reveal under it.
    """
    st = _Stage(folder, back, front, "景片")
    design = scene["design"]
    n = scene["frames"][1]-scene["frames"][0]
    last = n-1
    if scene["style"] == "workbench":
        # Continue the optical direction specific to the entrance, including its braking point.
        moves = {
            "studio_wings": [(22, 1.007), (last-14, 1.036), (last, 1.038)],
            "studio_iris": [(22, 1.042), (last-15, 1.01), (last, 1.)],
            "roller_blind": [(22, 1.), (34, 1.004), (last, 1.03)],
            "paper_arch": [(22, 1.017), (39, 1.033), (last, 1.039)],
            "sun_louvres": [(22, 1.031), (last, 1.012)],
            "focus_bellows": [(22, 1.014), (last-15, 1.005), (last, 1.003)],
            "stage_apron": [(22, 1.), (last//2+8, 1.008), (last, 1.036)],
            "plan_elevation": [(22, 1.038), (42, 1.011), (last, 1.01)],
            "vellum_cascade": [(22, 1.005), (38, 1.013), (last, 1.032)],
            "rail_parallax": [(22, 1.04), (last-11, 1.004), (last, 1.)],
        }
        if design not in moves:
            raise ProductionError("工位分镜没有匹配的环境")
        motion = moves[design]
        _camera(clip, [(0, motion[0][1]), *motion])
        return

    def flat(center, image, keys):
        return st.put(clip, center, image, keys, above=True)

    if design == "studio_wings":
        # Four stage flats with different silhouettes and vanishing speeds.
        for side in (-1, 1):
            far = _wing(425, 740, [(421, 0), (392, 92), (347, 118), (347, 740)], side, 188, True)
            flat((540+side*336, 370), far, [
                _p(0), _p(5, x=side*18), _p(11, x=side*142), _p(18, x=side*377), _p(22, x=side*432)])
        for side in (-1, 1):
            near = _wing(328, 740, [(325, 0), (325, 163), (285, 203), (231, 740)], side, 244)
            flat((540+side*385, 370), near, [
                _p(0), _p(4, x=side*61), _p(9, x=side*254), _p(14, x=side*340)])
        motion = [(0, 1.), (11, 1.012), (21, 1.026), (last, 1.04)]
    elif design == "studio_iris":
        flat((540, 402), _iris(), [
            _p(0, 1.29, r=-25), _p(5, 1.42, r=-19), _p(12, 1.99, r=-6, a=.85),
            _p(18, 2.74, r=3, a=.36), _p(21, 2.96, r=5, a=0)])
        motion = [(0, 1.042), (13, 1.017), (23, 1.012), (last, 1.)]
    elif design == "roller_blind":
        blind = _stock((1080, 672), (47, 47, 45, 168))
        d = ImageDraw.Draw(blind)
        for j in range(0, 651, 13):
            d.line((0, j, 1079, j), (241, 224, 186, 32), 2)
        for j in range(30):
            level = round(130+89*sin(j/9))
            d.line((0, 642+j, 1079, 642+j), (level, level-9, level-24, 254))
        flat((540, 316), blind, [_p(0), _p(5, y=-39), _p(12, y=-361), _p(18, y=-608), _p(22, y=-678)])
        glow = _soft_box((1254, 125), (255, 237, 193, 98), 26)
        flat((540, 668), glow, [_p(0, a=.17), _p(5, y=-39), _p(12, y=-361),
                                _p(18, y=-608, a=.63), _p(22, y=-714, a=0)])
        motion = [(0, 1.036), (21, 1.011), (42, 1.005), (last, 1.)]
    elif design == "paper_arch":
        for i, width in enumerate((640, 851)):
            arch = _stock((1160, 806), (71, 65, 53, 154) if not i else (19, 23, 31, 207))
            d = ImageDraw.Draw(arch)
            x = (1160-width)//2
            d.rounded_rectangle((x, 96-i*66, x+width, 1240), width//2,
                                fill=(0, 0, 0, 0), outline="#CAB68C", width=5)
            flat((540, 378), arch, [
                _p(0, 1.01), _p(5, 1.084+i*.13), _p(13, 1.41+i*.39, a=.78-i*.53),
                _p(21, 1.86+i*.34, a=0)])
        motion = [(0, 1.), (7, 1.003), (21, 1.024), (last//2, 1.033), (last, 1.037)]
    elif design == "sun_louvres":
        for i in range(2):
            light = _stock((1620, 740))
            d = ImageDraw.Draw(light)
            for j in range(-400, 1640, 319):
                w = 95 if i else 40
                d.polygon([(j+220, 0), (j+220+w, 0), (j+w, 740), (j, 740)],
                          (253, 228, 175, 59) if i else (33, 30, 27, 79))
            flat((540, 370), light.filter(ImageFilter.GaussianBlur(26 if i else 11)), [
                _p(0, x=-215), _p(10, x=-142+79*i), _p(21, x=18+79*i, a=.44), _p(38, x=95+148*i, a=0)])
        motion = [(0, 1.007, .66), (21, 1.014, 1.), (last, 1.031)]
    elif design == "focus_bellows":
        # Use the actual soft environment below the footage as the initial focus plane.
        for i in range(2):
            image = _stock((1220, 803), (5, 8, 13, 131))
            d = ImageDraw.Draw(image)
            d.rounded_rectangle((213-i*80, 105-i*29, 1008+i*80, 699+i*29), 157, fill=(0, 0, 0, 0))
            flat((540, 370), image.filter(ImageFilter.GaussianBlur(47)), [
                _p(0), _p(6, 1.04+i*.18), _p(15, 1.17+i*.35, a=.55), _p(22, 1.43+i*.32, a=0)])
        motion = [(0, 1.035, 0.), (5, 1.032, .135), (13, 1.008, .88),
                  (21, 1., 1.), (36, 1.003), (last, 1.014)]
    elif design == "stage_apron":
        # Rise over the near sill. Its shadow follows a shallower parallax path.
        sill = _stock((1080, 307))
        d = ImageDraw.Draw(sill)
        d.polygon([(0, 0), (882, 63), (1080, 23), (1080, 306), (0, 306)], (29, 30, 33, 221))
        d.line([(0, 3), (882, 66), (1080, 26)], BRASS, 6)
        flat((540, 594), sill, [_p(0), _p(6, y=32), _p(15, y=204, a=.89), _p(22, y=307, a=0)])
        lintel = _stock((1080, 195), (23, 24, 29, 190))
        flat((540, 97), lintel, [_p(0), _p(5, y=-60), _p(11, y=-167), _p(16, y=-210)])
        motion = [(0, 1.038), (6, 1.035), (21, 1.013), (last, 1.)]
    elif design == "plan_elevation":
        blueprint = _stock((1080, 740), (21, 50, 67, 184))
        d = ImageDraw.Draw(blueprint)
        for u in range(0, 1080, 54):
            d.line((u, 0, u, 740), (155, 202, 221, 123), 2)
        for v in range(0, 740, 54):
            d.line((0, v, 1080, v), (155, 202, 221, 123), 2)
        d.rectangle((216, 108, 864, 626), fill=(0, 0, 0, 0), outline=PAPER, width=3)
        flat((540, 370), blueprint, [_p(0), _p(6, 1.025), _p(13, 1.29, a=.85), _p(22, 1.73, a=0)])
        flat((540, 370), _corner_marks(685, 568, fill=PAPER), [
            _p(0, .951), _p(7), _p(16, 1.38), _p(23, 1.67, a=0)])
        motion = [(0, 1., .55), (13, 1., .93), (21, 1., 1.), (last, 1.038)]
    elif design == "vellum_cascade":
        for i in range(3):
            paper = _stock((1115, 759), (180+16*i, 178+13*i, 154+6*i, 66))
            d = ImageDraw.Draw(paper)
            d.line((0, 756, 1114, 756), (252, 241, 203, 192), 4)
            t = (2-i)*3
            flat((540, 352), paper, [
                _pivot(t, (-513, -331), 1., 0), _pivot(t+5, (-513, -331), 1., -12),
                _pivot(t+12, (-513, -331), 1., -62, .91), _pivot(t+17, (-513, -331), 1., -105, 0)])
        motion = [(0, 1.026), (21, 1.003), (40, 1.), (last, 1.005)]
    elif design == "rail_parallax":
        for x, w, end in ((318, 91, 24), (701, 246, 17)):
            post = _stock((w, 740))
            d = ImageDraw.Draw(post)
            d.rectangle((w*.13, 0, w*.81, 740), (30, 34, 39, 211))
            d.rectangle((w*.62, 0, w*.81, 740), (170, 155, 123, 163))
            flat((x, 370), post.filter(ImageFilter.GaussianBlur(w*.078)), [
                _p(0), _p(end//3, x=-x*.19), _p(end-4, x=-x*.935), _p(end, x=-x-w/2)])
        motion = [(0, 1.012), (22, 1.024), (last, 1.04)]
    else:
        raise ProductionError("环境分镜没有匹配的景片")
    _camera(clip, motion)


def _focus_ring(w, h):
    """Lens shoulders and two short engraved scales, inside the reserved top strip."""
    width = w+106
    art = _stock((width, h+8))
    d = ImageDraw.Draw(art)
    cx, cy = width/2, h/2+4
    d.ellipse((1, 1, width-2, h+6), fill=INK, outline="#BEB59D", width=4)
    for side in (-1, 1):
        for j in range(-5, 6):
            c, s = cos(radians(j*4)), sin(radians(j*4))
            x, y = cx+side*(cx-8)*c, cy+(cy-8)*s
            reach = 24 if j == 0 else 12 if j%2 == 0 else 7
            d.line((x, y, x-side*reach*c, y-reach*s), BRASS if j == 0 else PAPER, 4 if j == 0 else 2)
    return art


def _tab(width, color, *, seal=False):
    art = _stock((width, 36))
    d = ImageDraw.Draw(art)
    if seal:
        d.polygon([(0, 4), (width-6, 1), (width-1, 31), (3, 35)], color)
        for x in range(3, width, 6):
            d.line((x, 7, x, 29), (228, 214, 187, 151), 1)
    else:
        d.rounded_rectangle((0, 0, width-1, 35), 7, color)
        d.line((width*.34, 10, width*.66, 10), "#69604C", 3)
    return art


def detail(folder, scene, clip, back, front):
    """Place the real observation under the mechanics, with no retimed cutaway.

    First/last readable frames are shared by both the action and its mount.
    In palette mode the whole book is stationary before any sample launch.
    """
    st = _Stage(folder, back, front, "局部")
    n = scene["frames"][1]-scene["frames"][0]
    x, y, w, h = clip["panel_rect"]
    cx, cy = x+w/2, y+h/2
    at = scene.get("change_at", min(n-14, max(9, n//3)))
    design = scene["design"]
    margin, stock = 6, PAPER

    def place(dx, dy, art, points, above=False):
        return st.put(clip, (cx+dx, cy+dy), art, points, above=above)

    if scene["style"] == "palette":
        # An unregistered or lost patch can safely leave the physical book on its own.
        poses = [_pivot(0, (-w/2, -h/2), .82, -5, 0), _pivot(4, (-w/2, -h/2), .96, -1.4, .92),
                 _p(8), _p(n-7), _p(n-3, .97, x=-8, r=-1, a=.64), _p(n-1, .93, x=-21, r=-2.1, a=0)]
    elif design == "loupe_focus":
        stock = INK
        place(0, 0, _focus_ring(w, h), [
            _p(0, .69, a=0), _p(5, 1.034, r=1), _p(at, .986), _p(at+6), _p(n-8),
            _p(n-1, 1.07, a=0)])
        for s in (-1, 1):
            reticle = _stock((26, 8), BRASS)
            place(s*(w/2+22), 0, reticle, [
                _p(0, x=s*31, a=0), _p(at-4, x=s*16, a=.69), _p(at, x=-s*3), _p(at+6), _p(n-5, a=0)], True)
        poses = [_p(0, .72, a=.37), _p(4, .92, a=.95), _p(8), _p(n-7), _p(n-1, .957, a=0)]
    elif design == "film_feed":
        stock, margin = "#1D1B1B", 8
        for s in (-1, 1):
            place(0, s*(h/2+7), _film_rail(w+35, 14), [
                _p(0, .88, x=-55, a=.19), _p(4, .978, x=-24), _p(8, x=-8), _p(at+1),
                _p(n-7), _p(n-1, .97, x=48, a=0)])
        place(w/2+13, 0, _stock((24, 93), "#AD9F80"), [
            _p(0, x=26, a=0), _p(at-4, x=21, a=0), _p(at), _p(at+7), _p(n-5, x=21, a=0)], True)
        poses = [_p(0, .95, x=-51, a=.18), _p(4, .993, x=-14), _p(7), _p(n-6), _p(n-1, x=42, a=0)]
    elif design == "hinged_index":
        ear = _tab(99, BRASS)
        place(w/2-60, -h/2-10, ear, [
            _p(0, y=30, a=0), _p(at-5, y=27), _p(at, y=-2), _p(at+4), _p(n-7), _p(n-2, y=29, a=0)])
        pin = (-w/2, -h/2)
        poses = [_pivot(0, pin, .68, -8, .15), _pivot(4, pin, .955, -3), _p(8), _p(n-6),
                 _pivot(n-1, pin, .806, -6, 0)]
    elif design == "iris_matte":
        stock = INK
        for s in (-1, 1):
            blade = _wing(w//2+28, h, [(w//2+26, 0), (w//2-24, h-1)], s, 219)
            # A short diagonal mask stays inside the window and clears before an early action.
            if s > 0:
                blade = blade.transpose(Image.Transpose.FLIP_TOP_BOTTOM)
            place(s*(w/4-14), 0, blade, [
                _p(0), _p(4, x=s*22, a=.32), _p(7, x=s*39, a=0),
                _p(n-6, x=s*39, a=0), _p(n-3, x=s*16, a=.42), _p(n-1, a=0)], True)
        poses = [_p(0, a=.26), _p(4, a=.91), _p(7), _p(at+3), _p(n-7), _p(n-1, a=0)]
    elif design == "print_stack":
        for i, s in enumerate((-1, 1)):
            place(0, 0, _sheet((w+17, h+12), ("#756C58", "#D6B777")[i]), [
                _p(0, .78, x=s*29, a=0), _p(5, .932, x=s*27, r=s*3),
                _p(at, .96, x=s*13, r=s*1.4), _p(n-8), _p(n-1, .84, x=s*21, a=0)])
        poses = [_p(0, .73, y=26, r=1.4, a=0), _p(5, .964, y=-12, r=-1.2),
                 _p(8), _p(n-7), _p(n-1, .86, y=24, a=0)]
    elif design == "split_caliper":
        margin, stock = 4, INK
        for s in (-1, 1):
            jaw = _stock((43, h))
            d = ImageDraw.Draw(jaw)
            d.line([(42, 5), (5, 5), (5, h-6), (42, h-6)], PAPER, 9)
            for j in range(24, h-12, 17):
                d.line((6, j, 20 if j%3 else 26, j), "#E5CC91", 3)
            if s > 0:
                jaw = jaw.transpose(Image.Transpose.FLIP_LEFT_RIGHT)
            place(s*(w/2+17), 0, jaw, [
                _p(0, x=s*27, a=0), _p(5, x=s*14), _p(at), _p(n-7), _p(n-1, x=s*24, a=0)])
        place(0, -h/2-7, _stock((66, 12), BRASS), [
            _p(0, x=-w/2+33, a=0), _p(at-5, x=-w*.32), _p(at, x=w*.07), _p(at+5, x=w*.08), _p(n-6, a=0)], True)
        poses = [_p(0, .96, a=0), _p(6), _p(n-6), _p(n-1, .96, a=0)]
    elif design == "trace_overlay":
        paper = _stock((w+88, h+14), (245, 243, 231, 167))
        d = ImageDraw.Draw(paper)
        for j in range(11, h+10, 24):
            d.line((0, j, w+87, j), (63, 84, 102, 123), 1)
        for i in range(5, w+88, 24):
            d.line((i, 0, i, h+13), (63, 84, 102, 123), 1)
        place(0, 0, paper, [_p(0, x=-31, a=.3), _p(7, x=-16), _p(at), _p(n-8), _p(n-1, x=-23, a=0)])
        for s in (-1, 1):
            cross = _stock((31, 31))
            d = ImageDraw.Draw(cross)
            d.line((1, 15, 29, 15), "#1F394F", 3)
            d.line((15, 1, 15, 29), "#1F394F", 3)
            place(s*(w/2+24), 0, cross, [_p(0, y=s*67, a=0), _p(at-4, y=s*19),
                                         _p(at), _p(n-7), _p(n-1, a=0)], True)
        poses = [_p(0, .97, x=42, a=0), _p(6, 1., x=3), _p(8), _p(n-6), _p(n-1, x=28, a=0)]
    elif design == "adhesive_seal":
        for i, s in enumerate((-1, 1)):
            tape = _tab(91, (211, 182, 119, 201), seal=True)
            place(s*(w/2+9), -h/2-7, tape, [
                _p(0, .44, x=21*s, y=6, r=s*24, a=0), _p(3+i, .58, x=s*13, r=s*31, a=0),
                _p(8+i, r=s*36), _p(n-9+i, r=s*36), _p(n-5+i, .81, x=17*s, r=s*48, a=0)], True)
        poses = [_p(0, .938, x=-19, y=-18, r=-3.4, a=.23), _p(5, .984, x=-4, y=-3), _p(7),
                 _p(n-5), _p(n-1, .91, y=-21, a=0)]
    elif design == "lightbox_slide":
        stock = "#CFCAB8"
        place(0, 0, _soft_box((w+114, h+58), "#FFF2BC", 22), [
            _p(0, .86, x=-49, a=0), _p(5, .927, x=-32, a=.42), _p(at),
            _p(at+6, .98, x=17, a=.56), _p(n-6, .99, a=.67), _p(n-1, .89, a=0)])
        poses = [_p(0, .88, x=31, a=.14), _p(4, .955, x=11, a=.69), _p(8),
                 _p(n-7), _p(n-1, .968, x=-29, a=0)]
    elif design == "pull_tab":
        sleeve = _sheet((w+44, h+13), "#968369", 9)
        place(0, 0, sleeve, [_p(0, .86, x=-32, a=0), _p(6, .983, x=-6), _p(at), _p(n-6), _p(n-1, .91, a=0)])
        tab = _tab(66, BRASS).transpose(Image.Transpose.ROTATE_270)
        place(w/2+27, 0, tab, [
            _p(0, x=-48, a=0), _p(5, x=14), _p(at, x=9), _p(at+5), _p(n-7), _p(n-1, x=-51, a=0)])
        poses = [_p(0, .86, x=-44, a=0), _p(4, .976, x=-21), _p(7), _p(n-7), _p(n-1, .825, x=-42, a=0)]
    else:
        raise ProductionError("细节分镜没有匹配的观察窗")
    st.mount(clip, poses, margin, stock)


def _holder(design, count):
    """One low-contrast support occupies the clear space beside the real sample book."""
    if design == "pigment_fan":
        art = _stock((493, 273))
        d = ImageDraw.Draw(art)
        d.arc((13, 23, 479, 489), 215, 325, fill="#D7C8A2", width=4)
        for i in range(count):
            a = radians(-48+96*i/(count-1))
            d.line([(246+sin(a)*r, 256-cos(a)*r) for r in (228, 241)], PAPER, 4)
        return (677, 44+136.5), art
    if design == "book_tabs":
        tray = _sheet((592, 190), "#332E2C", 11)
        ImageDraw.Draw(tray).line((55, 220, 628, 220), BRASS, 3)
        return (675, 226), tray
    if design == "specimen_tray":
        tray = _sheet((615, 178), "#F7F0DF", 65)
        d = ImageDraw.Draw(tray)
        for i in range(count):
            x = 351.5+(i-(count-1)/2)*565/count
            r = min(73, 269/count)
            d.ellipse((x-r, 133-r, x+r, 133+r), "#BDB4A0", outline="#DDD4C2", width=4)
        return (672, 201), tray
    if design == "fabric_line":
        rail = _stock((612, 43))
        d = ImageDraw.Draw(rail)
        d.line([(u, 33-26*((u-306)/306)**2) for u in range(612)], PAPER, 4)
        return (673, 95), rail
    if design == "ribbon_loom":
        return (676, 205), _sheet((558, 249), "#2D2B29", 5)
    if design == "brush_archive":
        return (673, 205), _sheet((575, 255), PAPER, 9)
    if design == "accordion_book":
        return (676, 232), _soft_box((651, 250), (15, 15, 17, 132), 29)
    if design == "tile_mosaic":
        support = _stock((615, 260))
        ImageDraw.Draw(support).ellipse((49, 168, 588, 231), (17, 16, 18, 126))
        return (670, 200), support.filter(ImageFilter.GaussianBlur(19))
    raise ProductionError("取色分镜没有匹配的展面")


def _fan(angle):
    a = radians(angle)
    return 677+101*sin(a), 300-101*cos(a)


def _chip(design, i, count, rgb):
    """Return the shape, resting pose, two flight controls and closing gesture.

    A flight control is (fraction of the remaining distance, zoom, lift, rotation).
    The last colour always lands on launch + 8 to retain the checked read time.
    """
    row = i-(count-1)/2
    theta = 0.
    if design == "pigment_fan":
        theta = row*96/(count-1)
        cx, cy = _fan(theta)
        art = _stock((94, 238))
        d = ImageDraw.Draw(art)
        d.rounded_rectangle((3, 2, 93, 184), 14, (21, 18, 15, 92))
        d.rounded_rectangle((1, 0, 91, 182), 14, PAPER, outline="#CDC2AC", width=2)
        d.polygon([(2, 171), (90, 171), (61, 229), (33, 229)], PAPER)
        d.ellipse((30, 203, 64, 237), PAPER)
        d.rounded_rectangle((7, 6, 85, 175), 7, rgb)
        d.ellipse((36, 209, 58, 231), "#B49962", outline="#866F45", width=2)
        d.ellipse((43, 216, 51, 224), "#E9D7A6")
        flight = ((.55, .53, 26, -27), (.13, .92, 11, theta*.61-9))
        end = (1., 677-cx, 199-cy, 0)
    elif design == "book_tabs":
        pitch = 551/count
        cx, cy = 675+pitch*row, 199+9*(i%2)
        w = round(pitch-7)
        art = _stock((w, 199))
        d = ImageDraw.Draw(art)
        d.rounded_rectangle((0, 0, w*.59, 27), 6, PAPER)
        d.rounded_rectangle((0, 17, w-1, 198), 5, PAPER)
        d.rectangle((6, 23, w-7, 181), rgb)
        d.line((11, 10, w*.45, 10), "#ABA18F", 3)
        flight = ((.67, .41, 26, 6), (.05, .95, 27, .7))
        end = (.81, 0, 29, 0)
    elif design == "specimen_tray":
        cx, cy = 672+row*565/count, 201
        w = int(min(135, 506/count))
        art = _stock((w, w))
        d = ImageDraw.Draw(art)
        d.ellipse((0, 0, w-1, w-1), PAPER)
        d.ellipse((6, 6, w-7, w-7), rgb)
        d.arc((12, 12, w-13, w-13), 194, 231, (255, 255, 252, 164), 3)
        flight = ((.58, .71, 48, 0), (.09, 1.08, 19, 0))
        end = (.95, 28, -9, 0)
    elif design == "fabric_line":
        pitch = 572/count
        cx = 673+row*pitch
        cy = 95+33-26*((cx-673)/306)**2-21.5+94
        w = round(min(154, pitch-8))
        art = _stock((w, 202))
        d = ImageDraw.Draw(art)
        d.polygon([(1, 17), (w-2, 17), (w-2, 193),
                   *((u, 201 if (u//7)%2 else 193) for u in reversed(range(1, w-1, 7)))], rgb)
        d.line((4, 26, w-5, 26), (255, 249, 230, 156), 2)
        d.rounded_rectangle((w/2-7, 0, w/2+7, 36), 4, "#D5B37D", outline="#A78A5F", width=2)
        d.line((w/2-6, 14, w/2+6, 14), INK, 3)
        flight = ((.47, .61, 4, 14), (.015, .97, 2, -4))
        end = (.77, -13, 18, 7)
    elif design == "ribbon_loom":
        h = round(220/count)-4
        cx, cy = 676, 205+row*220/count
        art = _stock((527, h), rgb)
        d = ImageDraw.Draw(art)
        for u in (10, 515):
            d.line((u, 3, u, h-4), (250, 240, 217, 120), 2)
        flight = ((.63, .265, 0, 0), (.18, .74, 0, 0))
        end = (.48, -136, 0, 0)
    elif design == "brush_archive":
        w, h = 414+27*(i%3), round(191/count)
        cx, cy = 659+(28 if i%2 else -12), 205+row*219/count
        art = _stock((w, h))
        d = ImageDraw.Draw(art)
        # Ragged bristles, deterministic across previews. The solid centre is the exact RGB sample.
        for j in range(1, h-1):
            left = int((1-j/h)*24)+(j*37+i*13)%17
            right = w-7-(j*53+i*9)%31
            if h*.12 < j < h*.9 or j%3:
                d.line((left, j, right, j), rgb)
        flight = ((.58, .24, 9, -4), (.31, .58, 6, -1))
        end = (.71, 53, -9, -2)
    elif design == "accordion_book":
        w = round(552/count)
        cx, cy = 676+row*w, 203
        art = _stock((w, 222))
        d = ImageDraw.Draw(art)
        left, right = (0, 28) if i%2 == 0 else (28, 0)
        d.polygon([(0, left), (w-1, right), (w-1, 193+right), (0, 193+left)], PAPER)
        d.polygon([(4, left+7), (w-5, right+7), (w-5, 184+right), (4, 184+left)], rgb)
        d.line((1, left, 1, 193+left), "#B5A88B", 2)
        d.line((6, left+7, 6, 184+left), (27, 26, 24, 38), 4)
        flight = ((.58, .61, 31, 14), (.11, .977, 8, -6 if i%2 else 6))
        end = (.86, -row*w*.81, 5, row*4)
    elif design == "tile_mosaic":
        w = 178 if count >= 5 else 193
        top = (count+1)//2
        ceil_row = i < top
        k = i if ceil_row else i-top
        cx = 674+(k-((top if ceil_row else count-top)-1)/2)*w
        cy = 169 if ceil_row else 225
        if count%2 == 0:
            cx += (-1 if ceil_row else 1)*w/4
        art = _stock((w, 138))
        d = ImageDraw.Draw(art)
        d.polygon([(0, 56), (w-1, 56), (w-1, 80), (w/2, 137), (0, 80)], "#BEA985")
        d.polygon([(0, 56), (w/2, 0), (w-1, 56), (w/2, 112)], rgb)
        d.line([(0, 56), (w/2, 112), (w-1, 56)], PAPER, 3)
        d.line((w/2, 113, w/2, 137), "#F0E0C1", 2)
        flight = ((.44, .63, 32, -8), (.035, .984, 26, 0))
        end = (.72, (674-cx)*.62, -19, 3)
    else:
        raise ProductionError("取色分镜没有匹配的色样")
    return art, (cx, cy), theta, flight, end


def palette(folder, scene, clip, origins, front):
    """The tracked launch is the origin of each native sample, including after optical flow."""
    st = _Stage(folder, {}, front, "比色")
    n = scene["frames"][1]-scene["frames"][0]
    x, y = clip["panel_rect"][:2]
    colors, at, design = scene["colors"], scene["sample_frame"], scene["design"]
    center, base = _holder(design, len(colors))
    end_x, end_y = (28, -9) if design == "specimen_tray" else (0, 6)
    st.put(clip, center, base, [
        _p(0, .91, y=9, a=0), _p(at-5, .91, y=9, a=0), _p(at+4),
        _p(n-8), _p(n-1, .95, x=end_x, y=end_y, a=0)], above=True, lane="比色底座")
    starts = []
    for i, (color, (u, v)) in enumerate(zip(colors, origins, strict=True)):
        art, (cx, cy), angle, flight, end = _chip(design, i, len(colors), tuple(color))
        dx, dy = x+u-cx, y+v-cy
        t = at+2*i
        starts.append(t)
        z = 13/max(art.size)
        # The first *visible* key is exactly on the independently tracked swatch.
        # Fading in over a long chord would reveal a chip already far from its origin.
        poses = [_p(0, z, dx, dy, a=0), _p(t-1, z, dx, dy, a=0), _p(t, z, dx, dy, a=.81),
                 _p(t+1, z*1.6, .969*dx, .969*dy-3, a=.87)]
        for f, (remain, scale, lift, tilt) in zip((3, 6), flight, strict=True):
            poses.append(_p(t+f, scale, dx*remain, dy*remain-lift, tilt, .89 if f == 3 else 1.))
        poses.extend([_p(t+8, r=angle), _p(n-8, r=angle)])
        if design == "pigment_fan":
            # Keep the rivet fixed while closing around it. A straight chord lifts the pin.
            for f, factor, alpha in ((n-6, .75, .89), (n-4, .33, .69), (n-2, .06, .24)):
                px, py = _fan(angle*factor)
                poses.append(_p(f, x=px-cx, y=py-cy, r=angle*factor, a=alpha))
        poses.append(_p(n-1, *end, a=0))
        st.put(clip, (cx, cy), art, poses, above=True, lane=f"色票 {i+1}")
    scene["chip_starts"] = starts
