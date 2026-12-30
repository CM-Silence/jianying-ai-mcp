"""Select only gestures that have somewhere to land on the speaker timeline.

One inventory of semantic seats is used by the planner and the script reader.
The former fills compatible seats. The latter never rerolls an edited script.
Coordinates are integer programme frames at 30 fps.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from json import dumps
import re

from .production_graphics import ProductionError
from .scene_accents import ACCENTS
from .scene_continuity import DETAILS, PAIRS
from .scene_designs import DESIGNS
from .scene_ribbons import RIBBON_KEYS
from .scene_transitions import TRANSITIONS


BANKS = {"design": DESIGNS, "transition": TRANSITIONS, "accent": ACCENTS}
# Coherent sets, not Cartesian products. Families have meaning within a bank only.
STYLES = {
    "press": {
        "design": ("paper", "print", "measure", "ink", "light"),
        "transition": ("paper", "organic", "editorial", "darkroom"),
        "accent": ("paper", "pen", "voice", "route"),
    },
    "optical": {
        "design": ("camera", "film", "light", "print", "measure"),
        "transition": ("camera", "glass", "darkroom", "editorial"),
        "accent": ("frame", "signal", "voice", "route"),
    },
    "stage": {
        "design": ("stage", "mechanism", "measure", "light", "camera"),
        "transition": ("architecture", "mechanism", "camera", "editorial"),
        "accent": ("mechanism", "route", "frame", "action"),
    },
    "workshop": {
        "design": ("mechanism", "paper", "measure", "print", "stage"),
        "transition": ("architecture", "paper", "mechanism", "editorial"),
        "accent": ("mechanism", "pen", "paper", "action", "route"),
    },
}
ZONES = {"division": "双幅对照", "setting": "人物后景", "detail": "实物细节",
         "palette": "取样小窗", "return": "对照页回主讲", "topic": "新话题",
         "choice": "开场选项", "pair": "两项原话", "condition": "条件限定",
         "item": "分点序号", "action": "操作提示"}
TAG_ROLES = {"question": "condition", "condition": "condition", "close": "pair",
             "choice": "choice", "pair": "pair", "item": "item", "action": "action"}
# These limits protect legibility and movement, not editorial timing or retention.
CUT_GAP = 165
STRONG_GAP = 360
MIN_REST = 15
FIELDS = ("design", "accent", "transition", "bridge")
TIME_HINT = re.compile(r"何时|时候|时间|时长|多久|之前|之后|期限|几时|几天|哪天|按月|每[天周月年]|"
                       r"[\d一二两三四五六七八九十半几多]+个?(?:小时|分钟|秒钟?|天|周|月|年|季度)")


def catalogue(bank=None):
    """Human documentation and QA use the same entries the selector sees."""
    if bank and bank not in BANKS:
        raise ValueError("请选择 design、transition 或 accent")
    return [{"bank": b, "id": key, **spec, "styles": [s for s, f in STYLES.items() if spec["family"] in f[b]],
             "uses": [ZONES[r] for r in spec["roles"]]}
            for b, lib in BANKS.items() if not bank or b == bank for key, spec in lib.items()]


def _unit(*parts):
    return int.from_bytes(sha256(dumps(parts, ensure_ascii=False, sort_keys=True).encode()).digest()[:8], "big")


def impact(spec):
    return round((spec["frames"] - 1) * spec["impact"])


def title_contact(key, length):
    """Short titles contract both tails. Long titles hold the resolved pose."""
    return min(impact(ACCENTS[key]), max(1, (length-2)//3))


@dataclass(frozen=True)
class Seat:
    bank: str
    role: str
    owners: tuple
    field: str
    start: int
    end: int
    stage: int | None = None

    @property
    def name(self):
        return self.bank + "." + self.role

    def bounds(self, key):
        if self.bank != "transition":
            return self.start, self.end
        meta = TRANSITIONS[key]
        a = self.start if self.role in ("setting", "return") else self.start - impact(meta)
        return a, a + meta["frames"]


def _overlaps(a, b, spans, pad=0):
    return any(x < b+pad and a-pad < y for x, y in spans)


def _seats(plans):
    scenes = [s for p in plans for s in p.get("illustrations", ())]
    spans = [s["frames"] for s in scenes]
    # Receipts for proof shots, app operations and comparison boards take precedence.
    blocked = {"operation", "result"}
    clear = [p for p in plans if p.get("continuous_framing") and p.get("frame_clock") == "floor"
             and p.get("role") not in blocked and not p.get("motion_protected")]
    clear_ids = {id(p) for p in clear}
    starts, ends = {}, {}
    ordinary = []
    for p in clear:
        shots = p.get("illustrations", ())
        for i, s in enumerate(shots):
            style, (a, b) = s.get("style"), s["frames"]
            if style in ("brief", "workroom"):
                role = "division" if style == "brief" else "setting"
                if i+1 == len(shots) or shots[i+1].get("style") != PAIRS[role][1]:
                    continue
                other = shots[i+1]
                mid, end = other["frames"]
                if b != mid:
                    continue
                yield Seat("design", role, (s, other), "design", a, end, a)
                if role == "setting":
                    # The background alone changes. This is never a full-screen transition.
                    if end-mid >= 42:
                        yield Seat("transition", role, (other,), "transition", mid, end, a)
                else:
                    starts[a] = ("division", a)
                    ends[end] = ("return", a)
                    recap = next((t["at"] for t in p.get("tags", ())
                                  if t["kind"] == "pair" and t["end"] == end), None)
                    if recap is not None and recap >= mid+30 and end-recap >= 38:
                        yield Seat("accent", role, (other,), "accent", recap, end, a)
            elif style in (*DETAILS, "palette"):
                role = "palette" if style == "palette" else "detail"
                yield Seat("design", role, (s,), "design", a, b, a)
                if role == "detail":
                    starts[a] = (role, a)
        for tag in p.get("tags", ()):
            a, b = tag["at"], tag["end"]
            role = TAG_ROLES.get(tag["kind"])
            if (role and 30 <= b-a <= 78 and p["frames"][0] <= a < b <= p["frames"][1]
                    and not _overlaps(a, b, spans) and (p.get("join") != "continue" or a >= p["frames"][0]+15)):
                ordinary.append((a, b))
                yield Seat("accent", role, (tag,), "accent", a, b)
    for left, p in zip(plans, plans[1:]):
        cut, end = p["frames"]
        previous_topic = left["subtopics"][-1]["topic"] if left.get("subtopics") else left["topic"]
        if (id(left) not in clear_ids or id(p) not in clear_ids or p.get("join") != "new_topic"
                or p.get("continuous_source") or previous_topic == p["topic"] or left["frames"][1] != cut
                or cut-left["frames"][0] < 54 or end-cut < 54
                or any(cut-26 < mark["frame"] < cut+36
                       for part in (left, p) for mark in part.get("subtopics", ()))
                or _overlaps(cut-12, cut+25, ordinary)):
            continue
        if cut in ends and not _overlaps(cut, cut+36, spans):
            role, stage = ends[cut]
        elif cut in starts and not _overlaps(cut-25, cut, spans):
            role, stage = starts[cut]
        elif not _overlaps(cut-45, cut+45, spans):
            role, stage = "topic", None
        else:
            continue
        yield Seat("transition", role, (p,), "bridge", cut, end, stage)


def _stack_problem(design, kind, extra):
    if kind == "accent" and extra["energy"] == 3:
        return "双幅两行原话保持稳定，强动作仅用于独立题签"
    if design["energy"] + extra["energy"] > 4:
        return "同一页只能有一个主动作"
    if kind == "transition":
        if design["family"] in ("paper", "print", "ink") and extra["family"] in ("camera", "glass"):
            return "纸页不叠推拉或折射"
        if design["family"] == extra["family"] and extra["energy"] > 1:
            return "禁止在同一动作上再叠一次同类运动"
        if "detail" in design["roles"] and design["energy"] > 1:
            return "细节入镜时避免两个动作争抢焦点"
    return ""


def companion_styles(design_key, bank, key):
    """Editorial browsing only. Actual seats still need clearance, timing and pair checks."""
    design, extra = DESIGNS[design_key], BANKS[bank][key]
    role = design["roles"][0]
    allowed = ({"division": {"division", "return"}, "setting": {"setting"}, "detail": {"detail"}}
               if bank == "transition" else {"division": {"division"}} if bank == "accent" else {})
    if not allowed.get(role, set()).intersection(extra["roles"]) or _stack_problem(design, bank, extra):
        return []
    return [name for name, style in STYLES.items() if design["family"] in style["design"]
            and extra["family"] in style[bank]]


def _conflict(style, seat, key, used):
    spec = BANKS[seat.bank].get(key) if isinstance(key, str) else None
    if not spec or seat.role not in spec["roles"]:
        return "用途不符"
    if seat.field == "bridge" and seat.role != "return" and key not in RIBBON_KEYS:
        return "缺少适合边缘处理的画面"
    if spec["family"] not in STYLES[style][seat.bank]:
        return "不属于本片的视觉风格"
    a, b = seat.bounds(key)
    level = spec["energy"]
    if seat.bank == "accent":
        tag = seat.owners[0]
        if seat.role == "item" and not tag.get("numbered_step") and key in ("proof_tick", "seal_press"):
            return "提问序号不使用已完成或已认证的符号"
        if key == "hourglass_turn" and not TIME_HINT.search(tag.get("text", "")):
            return "没有时间信息，不使用计时图形"
    if seat.bank == "accent" and (seat.end-seat.start < 42 and level == 3):
        return "短题签先保读时"
    if seat.bank == "transition" and b+18 > seat.end:
        return "镜头没有落稳时间"
    for other, old in used:
        meta = BANKS[other.bank][old]
        x, y = other.bounds(old)
        shared = seat.stage is not None and other.stage == seat.stage
        if shared and "design" in (seat.bank, other.bank):
            design, extra = (spec, meta) if seat.bank == "design" else (meta, spec)
            kind = other.bank if seat.bank == "design" else seat.bank
            if why := _stack_problem(design, kind, extra):
                return why
            continue
        if "design" not in (other.bank, seat.bank):
            if a < y and x < b:
                return "两个装饰层抢占同一时间"
            if (seat.bank == other.bank == "transition"
                    and (shared or abs(seat.start-other.start) < CUT_GAP)):
                return "同一页只进或出一次，转场需留间隔"
            if (min(abs(a-y), abs(b-x)) < MIN_REST
                    and not (shared and "return" in (seat.role, other.role) and level+meta["energy"] <= 4)):
                return "两个动作之间没有稳定阅读时间"
        if level == meta["energy"] == 3 and abs(a-x) < STRONG_GAP:
            return "强动作过密"
        if seat.bank == other.bank and key == old and abs(a-x) < 600:
            return "相邻段落不重复使用同一效果"
    return ""


def _plans_style(plans):
    return plans[0].get("motion_style") if plans else None


def _neighbours(seat, used):
    """Priority can reserve a later cut first. Check both sides in viewer order."""
    previous, following = None, None
    for other, key in used:
        if other.bank == seat.bank:
            if other.start < seat.start and (previous is None or previous[0] < other.start):
                previous = (other.start, key)
            elif other.start > seat.start and (following is None or following[0] > other.start):
                following = (other.start, key)
    return [row[1] for row in (previous, following) if row]


def validate_plan(plans):
    """At compile time reject even hand-edited, detached or mixed slots."""
    plans = plans or []
    rows = [r for p in plans for r in (p, *p.get("illustrations", ()), *p.get("tags", ()))]
    pending = {(id(r), f) for r in rows for f in FIELDS if f in r}
    style = _plans_style(plans)
    if not pending and style is None and not any("bridge_role" in r for r in rows):
        return []
    if any(("bridge" in r) != ("bridge_role" in r) for r in rows):
        raise ProductionError("转场缺少对应的用途")
    if not isinstance(style, str) or style not in STYLES or any("motion_style" in r for r in rows[1:]):
        raise ProductionError("动效风格缺失或在片中被改写")
    used = []
    for seat in _seats(plans):
        if not any(seat.field in r for r in seat.owners):
            continue
        key = seat.owners[0].get(seat.field)
        if seat.field == "bridge" and seat.owners[0]["bridge_role"] != seat.role:
            raise ProductionError("转场用途与实际分镜不符")
        if any(r.get(seat.field) != key for r in seat.owners):
            raise ProductionError("同一组分镜必须共用一个设计")
        if why := _conflict(style, seat, key, used):
            raise ProductionError(f"动效禁配 {seat.name} {key}，{why}")
        used.append((seat, key))
        for r in seat.owners:
            pending.discard((id(r), seat.field))
    if pending:
        raise ProductionError("动效没有匹配的镜头、题签或真实话题切点")
    stages = {seat.stage for seat, _ in used if seat.bank == "design"}
    if any(seat.stage is not None and seat.stage not in stages for seat, _ in used):
        raise ProductionError("附加动作缺少对应的主分镜")
    if any(k in _neighbours(s, used) for s, k in used):
        raise ProductionError("按播出顺序检查到连续重复的同类动作")
    return used


def _seed(job, plans):
    # No filesystem path, model, process hash, job UUID or production timestamp.
    return _unit(job.title, job.subject, job.required_terms, job.overrides.motion_variant,
                 [(p["role"], p["frames"], p.get("subtopics"), [t["text"] for t in p.get("tags", ())])
                  for p in plans])


def _motion_style(ov, seats, seed, recent):
    allowed = [ov.motion_style] if ov.motion_style != "auto" else list(STYLES)
    for name, key in ov.motion_pins.items():
        bank, _, role = name.partition(".")
        spec = BANKS.get(bank, {}).get(key)
        if not spec or role not in spec["roles"] or not any(seat.name == name for seat in seats):
            raise ProductionError(f"指定动效 {name}={key} 缺少匹配的素材、角色或时段")
        allowed = [s for s in allowed if spec["family"] in STYLES[s][bank]]
    if not allowed:
        raise ProductionError("指定的分镜、转场与题签无法组成同一视觉风格")

    def score(style):
        coverage = sum(any(seat.role in spec["roles"] and spec["family"] in STYLES[style][seat.bank]
                           for spec in BANKS[seat.bank].values()) for seat in seats)
        repeat = sum(3-i for i, old in enumerate(recent[:3]) if old.get("motion_style") == style)
        return -coverage, repeat, _unit(seed, style)
    return min(allowed, key=score)


def _pick(style, seat, used, pin, recent, seed):
    choices = []
    previous = [key for s, key in used if s.bank == seat.bank]
    adjacent = _neighbours(seat, used)
    for key, meta in BANKS[seat.bank].items():
        if (pin and pin != key) or _conflict(style, seat, key, used):
            continue
        if key in adjacent:
            continue
        family = meta["family"]
        repeat = sum((3-i) for i, old in enumerate(recent[:3])
                     if key in old.get("motion_ids", {}).get(seat.bank, ()))
        same = sum(BANKS[seat.bank][other]["family"] == family for other in adjacent)
        # Prefer a perceivable relationship between the two labels rather
        # than a decorative interruption. Preserve some quieter alternatives.
        relation = (seat.bank == "accent" and seat.role in ("division", "pair") and
                    family not in ("route", "mechanism", "pen", "voice"))
        choices.append(((same, previous.count(key), repeat,
                         _unit(seed, seat.name, seat.start, key)*(2 if relation else 1)), key))
    if choices:
        return min(choices)[1]
    return None


def _rotate_arrangement(style, used, recent, seed):
    """An early choice can force a repeat at a later cut. Compare whole sets
    on exactly the same seats and style, before generating any media.
    """
    def cost(items):
        reuse = adjacent = 0
        repeats = [0] * len(recent[:3])
        ordered = sorted(items, key=lambda item: item[0].start)
        for bank, catalogue in BANKS.items():
            keys = [key for seat, key in ordered if seat.bank == bank]
            families = [catalogue[key]["family"] for key in keys]
            reuse += len(keys) - len(set(keys))
            adjacent += sum(a == b for a, b in zip(families, families[1:]))
            for i, old in enumerate(recent[:3]):
                repeats[i] += sum(k in old["motion_ids"].get(bank, ()) for k in keys)
        return reuse, adjacent, repeats

    best = used
    reuse, adjacent, repeats = cost(best)
    for offset in range(1, 9):
        if not any(repeats):
            break
        trial, tie = [], _unit(seed, offset)
        for seat, _ in used:
            key = _pick(style, seat, trial, None, recent, tie)
            if key is None:
                break
            trial.append((seat, key))
        else:
            new_reuse, new_adjacent, new_repeats = cost(trial)
            if new_reuse <= reuse and new_adjacent <= adjacent and new_repeats < repeats:
                best = trial
                reuse, adjacent, repeats = new_reuse, new_adjacent, new_repeats
    return best


def _entry(seat, key):
    meta = BANKS[seat.bank][key]
    a, b = seat.bounds(key)
    return {"bank": seat.bank, "role": seat.role, "id": key, "name": meta["name"], "family": meta["family"],
            "energy": meta["energy"], "frames": [a, b], "purpose": ZONES[seat.role],
            **({"impact": a + (impact(meta) if seat.bank == "transition" else title_contact(key, b-a))}
               if seat.bank != "design" else {})}


def select_motion(job, spec, audit, recent=(), *, rotate=False):
    """Editor overrides are preferences for a compatible cut, never additional scenes."""
    plans = spec.get("speaker_edit") or []
    ov, modules = job.overrides, audit["modules"]
    if (not plans or modules.get("picture") != "camera" or modules.get("card", "none") != "none"
            or modules.get("motion") != "speaker" or ov.illustration_policy != "story"
            or ov.scene_motion == "simple" or ov.captions == "plain" or ov.picture):
        if ov.motion_pins:
            raise ProductionError("实证画面、纯字幕或简洁模式不接受动效指定")
        return
    for p, row in zip(plans, audit["timeline"], strict=True):
        if row.get("insert"):
            p["motion_protected"] = True
    seats = list(_seats(plans))
    seed = _seed(job, plans)
    style = _motion_style(ov, seats, seed, recent)
    # Prioritise the shot itself. Reserve returns before optional entrance ribbons.
    order = {"design": 0, "accent": 2, "transition": 4}
    pins = dict(ov.motion_pins)
    def priority(seat):
        rank = 1 if seat.role == "setting" and seat.bank == "transition" else order[seat.bank]
        if seat.role == "return":
            rank = 3
        return (seat.name not in ov.motion_pins, rank, seat.start)

    used, skipped = [], []
    for seat in sorted(seats, key=priority):
        pin = pins.pop(seat.name, None)
        key = _pick(style, seat, used, pin, recent, seed)
        if key is None:
            if pin:
                reason = _conflict(style, seat, pin, used) or "避免连续使用同一效果"
                raise ProductionError(f"指定动效 {seat.name}={pin} 禁配，{reason}")
            if seat.bank == "design" and any(s.stage == seat.stage for s, _ in used):
                raise ProductionError("指定的附加动作没有可兼容的主分镜")
            skipped.append({"seat": seat.name, "at": seat.start, "reason": "保留主动作、稳定读时或相邻去重"})
            continue
        used.append((seat, key))
    if not used:
        return
    if rotate and recent and not ov.motion_pins:
        used = _rotate_arrangement(style, used, recent, seed)
    for seat, key in used:
        for owner in seat.owners:
            owner[seat.field] = key
            if seat.field == "bridge":
                owner["bridge_role"] = seat.role
    plans[0]["motion_style"] = style
    used = validate_plan(plans)
    entries = sorted((_entry(*pair) for pair in used), key=lambda e: e["frames"][0])
    audit["motion_direction"] = {"style": style, "variant": ov.motion_variant, "selections": entries,
                                 "skipped": skipped, "reason": "先匹配用途、位置、风格及动作间隔，再按近三期与本片去重"}
    ids = {b: [e["id"] for e in entries if e["bank"] == b] for b in BANKS}
    modules["motion_ids"] = ids
    modules["motion_style"] = style
    audit.setdefault("scene_history", {}).update(motion_ids=ids, motion_style=style)
    # Illustration receipts and the script are two views of the same locked actions.
    selected = {tuple(s["frames"]): s for p in plans for s in p.get("illustrations", ())}
    for row in audit.get("illustrations", ()):
        s = selected.get(tuple(row["frames"]), {})
        row.update({k: s[k] for k in FIELDS if k in s})
