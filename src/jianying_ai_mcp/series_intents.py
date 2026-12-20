"""Translate spoken evidence into reusable shot purposes and public, generic search terms.

No media identifiers, episode names, private ASR strings or user paths are search queries.
The same picture treatment can be filled by unrelated subjects in different episodes.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from .series_decision import setting_term
from .series_recipes import Clip


@dataclass(frozen=True)
class Subject:
    # Each required group must match the independent library title or description.
    queries: tuple[str, ...]
    required: tuple[str, ...]
    prefer: str = ""
    avoid: str = ""


@dataclass(frozen=True)
class Shot:
    source_id: str
    cue: int
    anchor: str
    subject: Subject


@dataclass(frozen=True)
class Group:
    purpose: str
    shots: tuple[Shot, ...]

    def summary(self):
        return {"purpose": self.purpose, "items": [s.subject.queries[0] for s in self.shots]}


_NEGATIVE = re.compile(r"不|没|未|(?<![特分区个识])别|无须|无需|禁止|并非|取消|避免|[？?]")
_DRAWING = Subject(("平板绘图", "数位板"), ("平板|数位板|绘图板", "绘图|绘画|画草图|插画|画画"), "数字笔|手写笔|触控笔")

# Controlled vocabulary, not a list of clips. Prefer visible objects *and* verbs.
# A search for pouring coffee must not accept a clip of someone stirring a cup.
_ACTIONS = (
    Subject(("咖啡研磨", "研磨咖啡豆"), ("咖啡|磨豆", "研磨|磨豆|磨咖啡"), "手工|手动|研磨机"),
    Subject(("手冲咖啡", "咖啡冲泡"), ("咖啡", "手冲|冲泡|注水|滤杯|滴滤"), "手部|特写"),
    Subject(("城市骑行", "骑自行车"), ("自行车|单车", "骑行|骑车|骑着?|骑乘"), "道路|城市|街道"),
    Subject(("乘坐地铁", "地铁通勤"), ("地铁", "乘|车站|站台|车厢|通勤|进站")),
    Subject(("打包发货", "快递打包"), ("快递|包裹|纸箱|发货", "打包|包装|封箱|装箱"), "打包发货|订单|封箱",
            "签收|扫描|写|签字|拆箱|拆包|开箱"),
    Subject(("仓库拣货", "仓库分拣"), ("仓库|货架|仓储", "分拣|拣货|出库|发货|搬运")),
    Subject(("商品摄影", "产品拍摄"), ("商品|产品|静物", "拍摄|拍照|摄影|布光")),
    _DRAWING,
    Subject(("视频剪辑", "剪辑师"), ("视频|电影|影片", "剪辑|剪切|后期制作")),
    Subject(("键盘打字", "电脑办公"), ("键盘|电脑", "打字|敲击|输入")),
    Subject(("健身跑步", "户外跑步"), ("跑步|慢跑", "健身|训练|运动|户外|公园")),
    Subject(("瑜伽拉伸", "运动拉伸"), ("瑜伽|运动|健身", "伸展|拉伸|热身")),
    Subject(("切蔬菜", "厨房切菜"), ("蔬菜|切菜|胡萝卜|西红柿", "切菜|切片|切丁|切蔬菜|切碎")),
    Subject(("揉面", "面包制作"), ("面团|面包|揉面", "揉|制作|烘焙")),
    Subject(("植物浇水", "浇花"), ("绿植|植物|盆栽|浇花", "浇水|浇花")),
    Subject(("遛狗", "宠物散步"), ("狗|犬", "散步|牵引|遛狗|遛犬")),
    Subject(("课堂笔记", "写笔记"), ("笔记|笔记本", "写|记录|学习|上课")),
    Subject(("行李打包", "收拾行李"), ("行李|旅行箱", "打包|装箱|整理|收拾")),
)

# A specific noun is usable when the surrounding phrase describes a physical action.
# These public names can safely be sent to the library, including for unfamiliar shows.
_OBJECTS = tuple("""咖啡机 咖啡豆 磨豆机 滤杯 茶壶 茶叶 水壶 面包 烤箱 锅铲 菜板 蔬菜 鸡蛋 牛奶 水果 苹果 香蕉
厨房 冰箱 洗衣机 吸尘器 扫地机器人 窗帘 家具 书架 衣柜 台灯 沙发 涂料 瓷砖 床垫 纸箱 货架 传送带 生产线
机器人 机床 焊接 车间 仓库 集装箱 卡车 快递 包裹 相机 镜头 三脚架 补光灯 闪光灯 麦克风 耳机 键盘 鼠标
显示器 笔记本电脑 手机 平板电脑 打印机 扫描仪 路由器 服务器 芯片 电路板 充电器 电池 充电桩 无人机
自行车 地铁 公交车 高铁 火车 飞机 汽车 电动车 摩托车 背包 行李箱 帐篷 登山鞋 地图 雨伞 雪板 球鞋
跑步机 哑铃 杠铃 跳绳 网球 羽毛球 足球 篮球 游泳池 球场 吉他 钢琴 画笔 画布 颜料 黑板 粉笔 书本 课本
铅笔 尺子 剪刀 胶带 白板 便签 日历 收据 发票 合同 表格 报表 账本 计算器 购物车 购物袋 收银台 货柜
面料 布料 缝纫机 服装 鞋子 口红 化妆刷 防晒霜 护肤品 花盆 土壤 种子 盆栽 鲜花 水族箱 猫粮 狗粮""".split())
_VISIBLE = re.compile("放入|打开|装入|插入|连接|切换|拍摄|使用|拿起|手持|安装|检查|清洗|清理|擦拭|叠好|摆放|放在|"
                      "调整|更换|收起|折叠|倒入|装好|制作|切开|包好|骑着|拧紧|种植|加热|搅拌|涂抹|核对|扫描")


def _match_subject(line: str):
    if _NEGATIVE.search(line):
        return None
    for subject in _ACTIONS:
        hits = [re.search(group, line) for group in subject.required]
        if all(hits) and max(m.end() for m in hits)-min(m.start() for m in hits) <= 20:
            anchor = min((m for m in hits if len(m.group()) >= 2), key=lambda m: m.start(), default=None)
            if anchor:
                return anchor.group(), subject
    if motion := _VISIBLE.search(line):
        nouns = [obj for obj in _OBJECTS if obj in line and abs(line.index(obj)-motion.start()) <= 8]
        if nouns:
            noun = max(nouns, key=len)
            verb = motion[0]
            return noun, Subject((verb+noun, noun), (noun, verb), "特写|手部|操作|使用|安装|制作")
    return None


_TEAM = Subject(("团队讨论", "团队协作"), ("团队|多人|同事", "一起|协作|讨论|工作|会议|合作"), "办公室|一起|同事")
_SOLO = Subject(("手敲键盘", "键盘打字", "电脑办公"), ("键盘|电脑", "打字|敲击|输入"), "手|键盘|特写",
                "多人|团队|疲惫|沮丧")
_DESIGN_TEAM = Subject(("设计团队", "团队讨论"), ("设计|品牌|草图|画板", "团队|讨论|会议"), "品牌|思路|草案|头脑风暴",
                       "建筑|住宅|装修|施工")
_DESIGN_OFFICE = Subject(("平面设计师", "设计工作室"), ("设计|创意", "工作室|团队|同事|工作空间"), "员工|多人|团队")
_COLORS = Subject(("配色方案", "色卡"), ("色卡|色板|色样|调色板|配色", "面料|样品|纸张|色卡|色板|布料"), "特写|微距")


def _pair(clip: Clip, terms: list[str], design: bool):
    if len(terms) != 2 or len(clip.cues) != 3:
        return None
    left, right = terms
    if (not all(term in cue["text"] for term, cue in zip(terms, clip.cues))
            or _NEGATIVE.search(clip.text) or not all(2 <= len(t) <= 6 for t in terms)):
        return None
    if (design and re.search("标准|规划|规范|方案|方向|需求", left)
            and re.search("做图|生产|产能|绘图|画图|执行|出图|制作", right)):
        return _DESIGN_TEAM, _DRAWING
    subjects = [_match_subject(t) for t in terms]
    if all(subjects) and subjects[0][1] != subjects[1][1]:
        return subjects[0][1], subjects[1][1]
    return None


def _settings(clip: Clip, design: bool):
    runs = [clip.first, *clip.subtopics, clip.last+1]
    sections = []
    for i, j in zip(runs, runs[1:]):
        group = clip.cues[i-clip.first:j-clip.first]
        if group and (label := setting_term(group[0]["text"])):
            sections.append((i, label, "".join(c["text"] for c in group)))
    if len(sections) != 2:
        return None
    (a, left, first), (b, right, second) = sections
    if left == right or _NEGATIVE.search(first) or re.search("不|无|未|没", first):
        return None
    subjects = [_match_subject(t) for t in (first, second)]
    if all(subjects) and subjects[0][1] != subjects[1][1]:
        front, back = subjects[0][1], subjects[1][1]
    elif (re.search("同时|一起|并行", first) and re.search("多个|几个|多人|多名", first)
          and re.search("日常|平时|淡季|维护", right) and re.search("人|独自|单独", second)):
        front, back = (_DESIGN_OFFICE if design else _TEAM), _SOLO
    else:
        return None
    sid = clip.source.source_id
    return Group("setting", (Shot(sid, a, left, front), Shot(sid, b, right, back)))


def plan_groups(job, clips: list[Clip]) -> list[Group]:
    """The spoken clause determines the shot. A filename, title or general topic alone never does."""
    design = any(re.search("美工|平面设计|视觉设计|插画|设计师|设计稿|绘图", c.text) for c in clips)
    groups, seen = [], set()
    for c in clips:
        sid = c.source.source_id
        if c.role == "claim":
            terms = job.required_terms.get("claim", [])
            if pair := _pair(c, terms, design):
                groups.append(Group("division", tuple(Shot(sid, c.first+i, terms[i], v) for i, v in enumerate(pair))))
        if c.role not in ("condition", "evidence", "step"):
            continue
        if c.role == "evidence" and (group := _settings(c, design)):
            groups.append(group)
            continue
        for i, cue in enumerate(c.cues, c.first):
            line = cue["text"]
            if _NEGATIVE.search(line) or i > c.first and _NEGATIVE.search(c.cues[i-c.first-1]["text"][-5:]):
                continue
            palette = re.search("配色|品牌调性|色彩|色卡", line)
            if (palette and c.role != "step" and re.search("统一|稳定|一致|色差|选色", line)
                    and not re.search("不|没|无|未", line) and (design or palette[0] != "品牌调性")):
                purpose, anchor, subject = "palette", palette[0], _COLORS
            elif c.role != "condition" and (hit := _match_subject(line)):
                purpose, (anchor, subject) = "detail", hit
            else:
                continue
            if subject not in seen:
                groups.append(Group(purpose, (Shot(sid, i, anchor, subject),)))
                seen.add(subject)
                break
    # Bound library work without ever splitting a pair.
    return groups[:5]
