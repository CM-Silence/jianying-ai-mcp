"""Evidence in, locked landscape decisions out. No dependency on the speaker selector."""
from __future__ import annotations

import hashlib
import json
import math
import re
from dataclasses import asdict
from functools import lru_cache
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, model_validator

from .screen_designs import DESIGNS
from .screen_effects import ACCENTS, TRANSITIONS
from .screen_speaker import Membership, VOICE, resolve_voice

REVISION = "screen-1.4"
LOOK_REVISION = "screen-1.3"  # Timing changes must not reshuffle the visual bank.
MAX_FACTS = 240
FPS = 30
Genre = Literal["software", "horror"]
Role = Literal["context", "choice", "action", "result", "compare", "play", "clue", "pause", "reset"]
Coordinate = Annotated[float, Field(strict=True)]
EvidenceName = Annotated[str, Field(min_length=1, max_length=32, pattern=r"^[^\s0-9\W][\w.-]*$")]
Rect = tuple[Coordinate, Coordinate, Coordinate, Coordinate]
FULL = (0., 0., 1., 1.)
ROLES = {"software": ("context", "choice", "action", "result", "compare"),
         "horror": ("context", "action", "result", "compare", "play", "clue", "pause", "reset")}
SOUND_MARKS = {"fear_footfall": "footsteps", "fear_knock": "knock", "fear_drizzle": "rain"}

# Role tags from the shared bank guide ranking, never override safety interlocks.
PREFERRED_CUT = {"context": "setting", "reset": "return", "choice": "division", "action": "detail",
                 "compare": "detail", "result": "return", "clue": "detail", "play": "topic"}
PREFERRED_ACCENT = {"context": "item", "reset": "division", "choice": "choice", "action": "action",
                    "compare": "pair", "result": "item", "clue": "condition", "play": "action"}


class Fact(BaseModel):
    """Seconds on the original file. Coordinates are [left, top, width, height], fractions of that file."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True, allow_inf_nan=False)
    start: float = Field(ge=0, strict=True)
    end: float = Field(gt=0, strict=True)
    topic: str = Field(min_length=1, max_length=32)
    role: Role
    line: str = Field(default="", max_length=64)
    line_tail: str = Field(default="", max_length=63)
    label: str = Field(default="", max_length=14)
    on_screen: str = Field(default="", max_length=18)
    area: Rect | None = None
    focus: Rect | None = None
    evidence_id: EvidenceName | None = None
    compare_to: Annotated[StrictInt, Field(ge=1)] | EvidenceName | None = None
    columns: Literal[3] | None = None
    surprise: StrictBool = False
    sound: Literal["knock", "footsteps", "rain"] | None = None
    still: StrictBool = False

    @model_validator(mode="after")
    def geometry(self):
        # Decimal source times such as 172.2 - 172.0 can fall just below 0.2.
        if not .2 <= round(self.end-self.start, 9) <= 45:
            raise ValueError("每条事实需提供原片 0.2 至 45 秒的有效区间")
        for rect in [self.area, self.focus]:
            if rect is not None:
                x, y, w, h = rect
                if min(x, y) < 0 or min(w, h) < .006 or x+w > 1.000001 or y+h > 1.000001:
                    raise ValueError("area / focus 应在原画面内，格式为 [左,上,宽,高]，单位为 0–1")
        if self.focus:
            a, b, u, v = self.local_focus()
            if min(a, b) < -1e-6 or a+u > 1.000001 or b+v > 1.000001:
                raise ValueError("焦点不得越过可展示区域")
        if self.columns and (not self.focus or self.role != "result"):
            raise ValueError("三栏展示必须有已核对的等宽三栏结果及其焦点框")
        if self.columns and self.compare_to:
            raise ValueError("一镜只能解释一个对照，请把三栏结果与跨时段比较拆开")
        if self.sound and self.still:
            raise ValueError("定格不能作为现场音的依据")
        if self.surprise and (self.still or self.compare_to or self.role in ("compare", "pause")):
            raise ValueError("突发事件保留实速，不得定格或用作对比")
        if re.search(r"[\x00-\x1f]", self.label+self.line+self.topic+self.line_tail+self.on_screen):
            raise ValueError("文案只接受单行纯文本")
        return self

    def local_focus(self):
        if not self.focus:
            return None
        x, y, w, h = self.area or FULL
        a, b, u, v = self.focus
        return (a-x)/w, (b-y)/h, u/w, v/h


class Brief(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    source: str = Field(min_length=1)
    title: str = Field(min_length=1, max_length=80)
    genre: Genre
    facts: list[Fact] = Field(min_length=1, max_length=MAX_FACTS)
    edit_intent: Literal["complete", "highlights"] = "complete"
    duration_range_s: tuple[Coordinate, Coordinate] | None = None
    original_audio: StrictBool = False
    use_source_speech: StrictBool = False
    voice_name: str = Field(default="", max_length=128, pattern=r"^[^\x00-\x1f]*$")
    choose_voice: StrictBool = False
    membership: Membership = "unknown"

    @model_validator(mode="after")
    def check(self):
        if self.duration_range_s:
            a, b = self.duration_range_s
            if not 0 < a <= b or not math.isfinite(b):
                raise ValueError("duration_range_s 应为用户要求的最短与最长秒数，须为有限正数且按升序")
        if self.use_source_speech:
            if self.voice_name or self.choose_voice:
                raise ValueError("保留源片讲解时无需配音或选音色，请移除 voice_name 和 choose_voice")
            if "original_audio" in self.model_fields_set and not self.original_audio:
                raise ValueError("保留讲解须允许使用录屏原声")
            self.original_audio = True
            if any(f.still or f.line_tail for f in self.facts):
                raise ValueError("源片讲解按真实区间同步，请使用连续动作镜头，不要定格或分割旁白")
        if re.search(r"[\x00-\x1f]", self.title):
            raise ValueError("片名只接受单行文字")
        names = {}
        for i, f in enumerate(self.facts, 1):
            if f.line_tail:
                prev = self.facts[i-2] if i > 1 else None
                if (f.line or not prev or not prev.still or f.surprise or not prev.line.endswith(f.line_tail)
                        or _count(prev.line[:-len(f.line_tail)]) < 2 or _count(f.line_tail) < 2):
                    raise ValueError("line_tail 必须是上一条定格旁白的完整后半句，当前镜头不再填 line 或突发事件")
            if f.role not in ROLES[self.genre]:
                raise ValueError(f"第 {i} 段用途不适合本题材")
            if self.genre == "software" and (f.surprise or f.sound):
                raise ValueError("软件操作不能触发游戏预警或环境提示")
            if f.columns and self.genre != "software":
                raise ValueError("三栏结果仅用于软件演示")
            if f.compare_to:
                target = names.get(f.compare_to) if isinstance(f.compare_to, str) else f.compare_to
                if not target or target >= i:
                    raise ValueError("compare_to 只能指向另一条已核实的前序证据，编号从 1 起")
                ref = self.facts[target-1]
                if not (f.end <= ref.start or f.start >= ref.end):
                    raise ValueError("前后对照需指向不重叠的源时段")
                if f.role not in ("compare", "result", "clue", "action", "reset", "play", "context"):
                    raise ValueError("该用途不支持画面对照")
            if f.sound and not self.original_audio:
                raise ValueError("现场声标注需先确认可以使用原录屏声音")
            if f.evidence_id:
                if f.evidence_id in names:
                    raise ValueError("evidence_id 在同一事实表内不能重复")
                names[f.evidence_id] = i
        return self


def _allowed(genre, d, tr, ac):
    if genre not in d.genres or (tr and genre not in tr["genres"]) or (ac and genre not in ac["genres"]):
        return False
    # Decoration can enter after the cut, never in its impact window.
    if tr and ac and (tr["energy"]+ac["energy"]+d.energy > 6 or tr["family"] == ac["family"]):
        return False
    if d.energy >= 2 and ((tr and tr["energy"] >= 3) or (ac and ac["energy"] >= 3)):
        return False
    return True


def compatible(genre, design, transition=None, accent=None):
    return _allowed(genre, DESIGNS[design], TRANSITIONS[transition] if transition else None,
                    ACCENTS[accent] if accent else None)


def _role_allows(genre, role, proof, key, spec):
    if key == "ui_compare" and not proof:
        return False
    if key == "fear_blink" and role not in ("pause", "reset"):
        return False
    if role in ("choice", "action", "clue") and spec["energy"] > 1:
        return False
    if genre == "horror" and spec["family"] in ("paper", "pen") and role not in ("context", "reset", "result"):
        return False
    return True


def _joint_roles(genre, layout):
    # An opening has no incoming transition. A pause never takes decoration.
    # For a clue, only a still can take a cut, so a live sound tag is impossible.
    roles = set(layout.roles).intersection(ROLES[genre])-{"pause"}
    if "end" in layout.roles and layout.needs not in ("proof", "columns"):
        roles.update(("context", "result"))
    if layout.needs != "proof":
        roles.discard("compare")
    return roles


def _eligible_pairs(genre, layout, transitions, accents):
    proof = layout.needs == "proof"
    by_role = _joint_roles(genre, layout)
    def options(pool):
        for k, spec in pool.items():
            if genre in spec["genres"]:
                yield k, spec, {r for r in by_role if _role_allows(genre, r, proof, k, spec)
                                and not (r == "clue" and k in SOUND_MARKS)}
    marks = list(options(accents))
    for cut, tr, cut_roles in options(transitions):
        for mark, ac, mark_roles in marks:
            if not cut_roles.isdisjoint(mark_roles) and _allowed(genre, layout, tr, ac):
                yield cut, mark


@lru_cache(maxsize=2)
def inventory(genre):
    if genre not in ROLES:
        raise ValueError("请选择 software 或 horror")
    ds = [d for d in DESIGNS.values() if genre in d.genres]
    ts = [t for t in TRANSITIONS.values() if genre in t["genres"]]
    aa = [a for a in ACCENTS.values() if genre in a["genres"]]
    total = len(ds)*len(ts)*len(aa)
    return {"design": len(ds), "transition": len(ts), "accent": len(aa), "cartesian": total,
            "compatible_before_timing": sum(1 for d in ds for _ in _eligible_pairs(genre, d, TRANSITIONS, ACCENTS))}


def catalogue(genre):
    return {"recipe": REVISION, **inventory(genre),
            "designs": {key: asdict(v) for key, v in DESIGNS.items() if genre in v.genres},
            "transitions": {key: v for key, v in TRANSITIONS.items() if genre in v["genres"]},
            "accents": {key: v for key, v in ACCENTS.items() if genre in v["genres"]}}


def _digest(*items):
    return hashlib.sha256(json.dumps(items, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def _selection(keys, seed, previous):
    if not keys:
        return None
    # Rotate within the best semantic tier only. No random state or directory order.
    fresh = [key for key in keys if key not in previous[-3:]]
    keys = fresh or [key for key in keys if key not in previous[-1:]] or keys
    return min(keys, key=lambda k: _digest(seed, k))


def _pair_labels(left, right):
    """Only reuse short evidence names. A hook or instruction is not a label for a picture."""
    if (not left or not right or left == right or max(len(left), len(right)) > 7
            or any(re.search(r"[，。！？；、,.?!]|^(对照|注意|点击|看看|再看)", s) for s in (left, right))):
        return []
    return [left, right]


def _picture(brief, f, role, seed, previous, proof, aspect=16/9):
    eligible = []
    for key, spec in DESIGNS.items():
        if brief.genre not in spec.genres or role not in spec.roles:
            continue
        if (spec.needs == "proof") != bool(proof) or spec.needs == "focus" and not f.focus:
            continue
        if (spec.needs == "columns") != bool(f.columns):
            continue
        if key == "caption_side" and not f.label:
            continue
        if f.surprise and key != "drift":
            continue
        eligible.append(key)

    def best(*bands):
        for band in bands:
            usable = [k for k in band if k in eligible and k not in previous[-1:]]
            if usable:
                return _selection(usable, seed, previous)
        return _selection(eligible, seed, previous) or "drift"

    if f.surprise:
        return "drift"
    if f.columns:
        if not previous:
            return "ui_join"
        if previous[0] == "ui_join" and previous[-1] != "ui_inspect":
            return "ui_inspect"
        return best(["ui_columns", "ui_join", "ui_inspect"])
    if proof and brief.genre == "software" and role in ("compare", "result"):
        other = brief.facts[proof-1]
        # Give two finished results equal visual weight even without labels.
        # An input control paired with its output can still use an inset.
        if _pair_labels(other.label, f.label) or other.role in ("compare", "result"):
            return best(["matched", "ui_baseline"])
    if brief.genre == "software" and role == "opening" and f.focus and f.label:
        return "caption_side"
    if f.on_screen and f.focus and role in ("choice", "action") and not proof:
        # An exact label must be fully visible on entry, even during a short
        # clause. A circular magnifier can crop a long horizontal key legend.
        if aspect*f.focus[2]/f.focus[3] >= 2.4:
            # If the safe crop is already just the field, repeating the same strip
            # under itself contributes no context and makes the letters smaller.
            if brief.genre == "software" and f.local_focus()[2] * f.local_focus()[3] > .42:
                return best(["ui_field", "ui_paragraph"], ["ui_read"])
            return best(["detail_strip"], ["ui_field", "ui_paragraph", "navigator"])
    if brief.genre == "horror" and f.focus and not proof and f.on_screen:
        # The phone HUD and chat text must be readable before attention returns to the room.
        if f.focus[2] < .4 and f.focus[3] < .38:
            return best(["navigator", "fear_room"], ["click_zoom", "fear_screen"])
    if brief.genre == "horror" and role == "context" and f.still and f.focus and not proof:
        return best(["fear_room"], ["drift", "retreat"])
    if brief.genre == "horror" and role == "clue" and f.still and f.focus and not proof:
        return best(["fear_review"], ["magnifier", "callout"])
    if brief.genre == "horror" and role == "opening" and f.focus:
        return best(["fear_screen", "fear_peek"])
    if brief.genre == "software" and f.focus and not proof:
        shape = aspect*f.focus[2]/f.focus[3]
        if role in ("choice", "action", "result", "end"):
            if shape > 3.2:
                return best(["ui_field", "ui_paragraph"], ["ui_read", "underline"])
            if min(f.focus[2:]) < .07 and f.local_focus()[2] < .4:
                return best(["callout", "ui_index"], ["detail_strip", "sample"])
            if role in ("action", "choice") and f.still and shape < 1.6:
                return best(["ui_menu", "ui_float", "callout"] if f.local_focus()[2] < .5
                            else ["ui_float", "subject", "ui_read"])
    if brief.genre == "horror" and f.focus and role in ("play", "action") and not proof:
        if max(f.local_focus()[2:]) < .15:
            return best(["magnifier", "navigator", "sample"], ["callout"])
    # A second equally valid take can draw from the broader pool. Keep the
    # applicable evidence class, including a proof partner or column count.
    if int(_digest(seed, "range")[:4], 16) % 5 == 0:
        need = "proof" if proof else "columns" if f.columns else "focus" if f.focus else ""
        broad = [k for k in eligible if DESIGNS[k].needs == need and k not in previous[-1:]]
        if broad:
            return _selection(broad, seed, previous)
    if proof:
        ref = brief.facts[f.compare_to-1]
        if f.focus and ref.focus and min(f.focus[2]*f.focus[3], ref.focus[2]*ref.focus[3]) < .012:
            return best(["matched", "make_room", "ui_baseline", "fear_parallel"])
        return best(["ui_baseline", "ui_origin", "fear_parallel", "matched", "make_room"],
                    [k for k in eligible if DESIGNS[k].needs == "proof"])
    if f.focus:
        fx, fy, fw, fh = f.local_focus()
        if brief.genre == "software":
            if role == "choice":
                return best(["ui_menu", "ui_float", "ui_selected"], ["ui_index", "click_zoom"])
            if role == "action":
                if fw > 2.2*fh:
                    return best(["ui_field", "ui_paragraph"], ["ui_read", "underline"])
                return best(["ui_press", "click_zoom", "ui_float"], ["ui_drawer", "track"])
            if role in ("opening", "result", "end"):
                return best(["caption_side", "ui_lightbox", "subject"], ["pop_out"])
        elif role in ("pause", "clue"):
            return best(["fear_review", "fear_pool", "fear_peek", "magnifier"] if not f.still
                        else ["fear_review", "magnifier"], ["track", "fear_listen"])
        elif role in ("play", "opening"):
            return best(["fear_screen", "click_zoom", "fear_room"])
        return best([k for k in eligible if DESIGNS[k].needs == "focus"])
    if brief.genre == "horror":
        if role == "clue":
            return best(["showcase", "drift"])
        return best(["drift", "fear_edges", "pull_back", "fear_reset", "aperture"])
    return best(["mount", "showcase", "gallery", "lift", "drift"])


def _choose_decoration(genre, f, design, bank, seed, recent, transition=None):
    candidates = TRANSITIONS if bank == "transition" else ACCENTS
    allowed = []
    for key, v in candidates.items():
        if key in SOUND_MARKS and f.sound != SOUND_MARKS[key]:
            continue
        if not _role_allows(genre, f.role, bool(f.compare_to), key, v):
            continue
        t, a = (key, None) if bank == "transition" else (transition, key)
        if compatible(genre, design, t, a):
            allowed.append(key)
    available = [k for k in allowed if k not in recent[-1:]] or allowed
    tag = (PREFERRED_CUT if bank == "transition" else PREFERRED_ACCENT).get(f.role)
    semantic = [k for k in available if tag in candidates[k]["roles"]]
    specific = int(_digest(seed, bank)[:4], 16) % 5
    best = semantic if semantic and specific else available
    dedicated = [k for k in best if len(candidates[k]["genres"]) == 1]
    return _selection(dedicated if dedicated and specific >= 2 else best, seed, recent)


def _count(line):
    # ASCII technical words do not take one syllable per letter.
    return len(re.sub(r"[a-zA-Z]{4,}", "abc", re.sub(r"[\s，。！？、…,.!?]", "", line)))


def _line_frames(text, genre):
    if not text:
        return 0
    pace = 5.1 if genre == "software" else 5.8
    breaks = len(re.findall(r"[，。！？、；,.?!]", text[:-1]))
    return math.ceil(FPS*(_count(text)/pace+.11*breaks))


def script_budget(lines, genre):
    return {"lines": len(lines), "estimated_speech_s": round(sum(_line_frames(s, genre) for s in lines)/FPS, 2),
            "basis": "按文案粗估，不含操作、气口和悬念留白，接回实音后重排"}


def _runtime(brief, rows, warnings, timing):
    """Chapter cues and an optional duration check. Never pad or cut to hit a target."""
    total = sum(r["frames"] for r in rows)
    chapters = []
    spoken, live, held = 0, 0, 0
    for r in rows:
        f, n = r["fact"], r["frames"]
        if not chapters or r["change"]:
            chapters.append({"topic": f["topic"], "at_s": round(r["at"]/FPS, 3), "first": r["index"]})
        chapters[-1].update(end_s=round((r["at"]+n)/FPS, 3), last=r["index"])
        spoken += r["voice_frames"]
        if f["still"]:
            held += n
        else:
            live += min(n, r["source_frames"])
    seconds = total/FPS
    target, fit = brief.duration_range_s, "unspecified"
    if target:
        fit = "short" if seconds < target[0] else "long" if seconds > target[1] else "within"
        if fit != "within":
            advice = ("回查缺失的步骤、尝试或结果，素材不足时保留实际长度。" if fit == "short"
                      else "先查无关等待和重复说明，保留必要动作与气口。")
            warnings.append(f"本版 {seconds:.1f} 秒，用户期望 {target[0]:g}–{target[1]:g} 秒。"+advice)
    return {"edit_intent": brief.edit_intent, "target_s": list(target) if target else None, "fit": fit,
            "seconds": round(seconds, 3), "basis": timing, "chapters": chapters,
            "speech_s": None if timing == "source" else round(spoken/FPS, 3),
            "motion_source_s": round(live/FPS, 3), "still_s": round(held/FPS, 3),
            "extra_hold_s": round((total-live-held)/FPS, 3)}


def _audit_intervals(rows, warnings):
    """Catch uniform allocation and non-adjacent reuse without deciding what the picture means."""
    run = []
    seen = {}
    def report():
        if len(run) >= 4 and len({r["fact"]["line"] for r in run}) >= 3:
            warnings.append(f"第 {run[0]['index']}–{run[-1]['index']} 段源区间连续近似等分。"
                            "请逐句核对事件、动作和原片秒数，勿按文案数量均摊录屏")
    for row in rows:
        f = row["fact"]
        stamp = (round(f["start"]*FPS), round(f["end"]*FPS))
        previous = seen.get(stamp)
        if (previous and not f["still"] and row["index"] > previous["index"]+1
                and f["line"] != previous["fact"]["line"] and not f["compare_to"]):
            warnings.append(f"第 {row['index']} 和第 {previous['index']} 段使用同一源区间。"
                            "若在讲变化，请核对是否确有不同版本，并用 compare_to 关联原件")
        seen[stamp] = row
        if run and (not f["line"] or f["still"] or f["surprise"] or f["role"] == "pause"
                    or abs(f["start"]-run[-1]["fact"]["end"]) > .35
                    or abs(row["source_frames"]-run[0]["source_frames"]) > max(3, run[0]["source_frames"]*.09)):
            report()
            run = []
        if f["line"] and not (f["still"] or f["surprise"] or f["role"] == "pause"):
            run.append(row)
    report()


def _heading(fact, index, new, genre):
    """No generated copy. A first question and a topic are already in the fact sheet."""
    if fact.surprise or fact.role == "pause":
        return ""
    if fact.label:
        return fact.label
    if index == 0:
        question = re.search(r"([^，。！？、；,.?!]{2,9}[?？])$", fact.line)
        if question:
            return question.group(1)
    if genre == "horror" and index and fact.role not in ("reset", "context"):
        return ""
    if (not index or new) and len(fact.topic) <= 10 and fact.topic in fact.line and fact.topic != fact.line.strip("。！"):
        return fact.topic
    return ""


def _point_list(f, text, genre, length, heading):
    """A compact list in the actual copy, never nouns guessed from screen contents."""
    if (genre != "software" or f.role != "result" or length < 69 or not f.focus
            or f.compare_to or f.columns or heading or f.line_tail or f.focus[2] > .68*f.focus[3]):
        return []
    sentence = text.rstrip("。！.")
    parts = [p.strip() for p in re.split(r"[、，,]", sentence)]
    if (len(parts) != 3 or len(set(parts)) != 3 or not all(1 < len(s) <= 8 for s in parts)
            or any(len(s) > 5 for s in parts[:2]) or re.search(r"[。！？?!…：:]", sentence)):
        return []
    # Three short adjacent phrases can share one held image. Keep every word
    # (including qualifications), and give each entry time to settle.
    total = sum(map(_count, parts))
    if not total:
        return []
    onsets = [round(length*sum(map(_count, parts[:i]))/total) for i in range(3)]
    onsets[1] = min(length-44, max(12, onsets[1]))
    onsets[2] = min(length-30, max(onsets[1]+12, onsets[2]))
    return [{"text": p, "at": t} for p, t in zip(parts, onsets)]


def _speech(brief, measured):
    full = list(measured) if measured is not None else [_line_frames(f.line, brief.genre) for f in brief.facts]
    text, spans, lead = [f.line for f in brief.facts], full.copy(), set()
    for i, fact in enumerate(brief.facts):
        if (type(full[i]) is not int or (measured is not None and bool(full[i]) != bool(fact.line)) or full[i] < 0):
            raise ValueError(f"第 {i+1} 段旁白未逐句对应")
        if not fact.line_tail:
            continue
        # One voice file crosses a cut. Only the verified still preceding the
        # second image can be shortened. Phrase timing is proportional, not ASR.
        prefix = text[i-1][:-len(fact.line_tail)]
        total = full[i-1]
        if total < 30:
            raise ValueError(f"第 {i} 段旁白太短，不足以分配两个可读画面")
        first = _count(prefix)
        cut = min(total-15, max(15, round(total*first/(first+_count(fact.line_tail)))))
        if brief.facts[i-1].on_screen and total >= 48:
            cut = max(cut, min(33, total-24))
        text[i-1], text[i] = prefix, fact.line_tail
        spans[i-1], spans[i] = cut, total-cut
        lead.add(i-1)
    return full, text, spans, lead


def _review_game_clues(rows, warnings):
    """Separate a replay of a freeze from evidence of a second event."""
    freezes = {}
    for i, row in enumerate(rows):
        f = row["fact"]
        replay = f["compare_to"] or re.search(r"回放|回看|回顾|再看一遍|倒回|慢放|重播", f["line"] or f["line_tail"])
        if f["role"] == "clue" and f["still"]:
            # A still uses the first frame, regardless of the chosen search interval.
            frame = round(f["start"]*1000)
            if frame in freezes and not replay:
                first = freezes[frame]
                if row["index"] > first+1:
                    warnings.append(f"第 {first}、{row['index']} 段线索定格取自同一时刻（原片 {f['start']:.3f} 秒）。"
                                    "若是不同事件，按 dark_candidates 和 sequence_sheets 核对每次线索前后的动作。"
                                    "确为回放时请在解说中说明")
            if not replay:
                freezes.setdefault(frame, row["index"])
        if i < 2 or replay or f["role"] not in ("play", "action", "result"):
            continue
        clue, reaction = rows[i-2]["fact"], rows[i-1]["fact"]
        if (clue["role"] == "clue" and reaction["role"] in ("play", "action", "result")
                and clue["topic"] == reaction["topic"] == f["topic"]
                and not reaction["compare_to"] and reaction["start"] >= clue["start"]
                and f["start"] < clue["start"]-1/FPS):
            warnings.append(f"第 {row['index']} 段在线索和反应后跳回更早的原片。"
                            f"请连看第 {rows[i-2]['index']}–{row['index']} 段，核对是否混入另一局")


def _pacing(brief, rows, warnings, blockers):
    """Screen only. A sustained play, a pause or a silent demo can be intentional."""
    if brief.genre == "horror":
        _review_game_clues(rows, warnings)
    if len(rows) >= 5 and sum(bool(f.label) for f in brief.facts) > .75*len(rows):
        warnings.append("大部分镜头都填了 label，这些短词会直接上屏。请删除制作笔记和重复旁白的标签")
    if len(rows) >= 4 and brief.facts[0].role == "context":
        warnings.append("开头是背景介绍。请核对是否能先给结果或玩法冲突，避免静止菜单占用开场")
    if len(rows) >= 5 and len({f.topic for f in brief.facts}) == 1 and len({f.role for f in brief.facts}) >= 3:
        warnings.append("全片只有一个 topic，请按实际子主题复核。仅换素材、同一动作不要另起主题")
    tail, clue = [], None
    for row in rows:
        fact = row["fact"]
        if brief.genre == "horror":
            if clue and fact["topic"] != clue["fact"]["topic"]:
                clue = None
            if fact["role"] == "clue":
                clue = row
            elif clue and fact["role"] in ("pause", "play", "action", "result", "reset"):
                # A source jump is legitimate in a montage. Only flag a
                # promised immediate consequence in this same event.
                elapsed = fact["start"]-clue["fact"]["end"]
                adjacent = re.search(r"接下来|紧接|下一秒|下一刻|随即|立刻|马上|转眼|一转头",
                                     fact["line"] or fact["line_tail"])
                if fact["compare_to"]:
                    clue = None
                elif fact["start"] < clue["fact"]["start"]-1/FPS:
                    blockers.append(f"第 {row['index']} 段在原片早于同一子题的第 {clue['index']} 段线索。"
                                    "请按 sequence_sheets 核对先后，勿把此前的动作剪成后果。"
                                    "确为回看对比时请标注 compare_to")
                    clue = None
                elif adjacent and elapsed > 8:
                    warnings.append(f"第 {row['index']} 段说「{adjacent.group()}」，但与第 {clue['index']} 段"
                                    f"线索隔了 {elapsed:.1f} 秒原片。请精查原片 {clue['fact']['start']:.2f} 秒"
                                    "起的连续动作，连同提问与揭晓一起核对，避免远处相似动作冒充当场反应")
                    clue = None
                elif fact["role"] != "pause":
                    clue = None
        if row["index"] > 1:
            prev = rows[row["index"]-2]["fact"]
            if (brief.genre == "horror" and fact["role"] == "reset" and prev["role"] in ("play", "action", "clue")
                    and (fact["start"] < prev["start"] or fact["start"] - prev["end"] > 8)):
                warnings.append(f"第 {row['index']} 段重置与前一动作的原片时码不连续。"
                                "回查动作后几秒和 recurring_regions，不能把不同局拼成即时因果")
            if fact["start"] == prev["start"] and fact["end"] == prev["end"] and fact["line"] != prev["line"]:
                warnings.append(f"第 {row['index']-1}、{row['index']} 段重复同一源时段，请确认确实能说明两句不同的话")
        if not fact["line"] or fact["role"] == "pause" or fact["surprise"]:
            continue
        excess = row["frames"]-row["line_frames"]
        if excess > max(3*FPS, row["line_frames"]*.9):
            tail.append((row["index"], excess))
    if tail:
        summary = "、".join(f"{i}（{n/FPS:.1f} 秒）" for i, n in tail)
        note = ("请核对实况是否仍在推进，保留必要的悬念和环境声，删去无关等待。" if brief.genre == "horror"
                else "请核对等待、日志和无关窗口，必要时缩短源区间。")
        warnings.append("这些镜头在旁白后有较长留白，" + note + "第 " + summary + " 段")
        if (brief.genre == "software" and len(tail) >= 3
                and sum(n for _, n in tail) > .4*sum(row["frames"] for row in rows)):
            blockers.append("多处长等待占软件演示四成以上，请核对动作范围。确需保留的实操请单独标成无旁白段")


def compile_plan(brief, media, *, voice_frames=None, tone=None):
    """Return frame-exact shots before rendering. Missing authority never becomes a publishable job."""
    if not isinstance(brief, Brief):
        brief = Brief.model_validate(brief)
    if not media["has_video"] or min(media["width"], media["height"]) <= 0:
        raise ValueError("需要可读的录屏视频流")
    original = brief.use_source_speech
    if original:
        if tone or voice_frames is not None or not media.get("has_audio"):
            raise ValueError("保留源片讲解须有原音轨且不能再叠旁白")
    else:
        if brief.choose_voice and not brief.voice_name:
            raise ValueError("请先选择音色")
        tone = tone or resolve_voice(brief.voice_name)
    if voice_frames is not None and len(voice_frames) != len(brief.facts):
        raise ValueError("真实旁白与事实表条数不一致")
    seed = _digest(REVISION, brief.genre, brief.title, [f.model_dump() for f in brief.facts])
    voice_lengths, caption_texts, speech, leads = _speech(brief, voice_frames)
    warnings, blockers, rows = [], [], []
    names = {f.evidence_id: i for i, f in enumerate(brief.facts, 1) if f.evidence_id}
    comparisons = []
    if brief.original_audio and not media.get("has_audio"):
        warnings.append("原录屏没有音轨，将保留画面和独立旁白")
    if brief.genre == "software" and not any(f.role == "result" for f in brief.facts):
        blockers.append("缺少实际结果镜头，不凭文案断言已成功")
    if brief.genre == "horror" and not any(f.role in ("play", "action") for f in brief.facts):
        blockers.append("缺少实际游玩片段")
    if not original and not any(f.line for f in brief.facts):
        blockers.append("没有可朗读的事实文案")
    if not original and voice_frames is None:
        blockers.append(f"等待剪映「{tone.name}」逐句音轨，当前只可审画面和原声")
    used = {b: [] for b in ("design", "transition", "accent")}
    clock, last_tr, last_ac, chapter = 0, -999, -999, 0
    for i, f in enumerate(brief.facts):
        if round(1000*f.end) > media["duration_ms"]:
            raise ValueError(f"第 {i+1} 段超过录屏时长")
        for box in (f.area, f.focus):
            if box and min(box[2]*media["width"], box[3]*media["height"]) < 4:
                raise ValueError(f"第 {i+1} 段取景太小，无法辨读")
        if brief.genre == "software" and not f.area:
            raise ValueError(f"第 {i+1} 段需要确认可公开的 area，排除侧栏、密钥、个人资料和其他窗口")
        if f.columns and f.focus[2]*media["width"] < 30:
            raise ValueError(f"第 {i+1} 段的三栏区域太小，无法核对")
        proof = f.compare_to
        if proof:
            if isinstance(proof, str):
                proof = names[proof]
                f = f.model_copy(update={"compare_to": proof})
            else:
                other = brief.facts[proof-1]
                if not other.line or other.role == "context":
                    warnings.append(f"第 {i+1} 段数字引用指向第 {proof} 段「{other.label or other.topic}」。"
                                    "请核对是否因插镜错位，建议用 evidence_id 固定来源")
            def evidence(n, item):
                return {"index": n, "name": item.evidence_id or item.label or item.topic, "role": item.role,
                        "source_s": [item.start, item.end], "line": item.line}
            comparisons.append({"before": evidence(proof, brief.facts[proof-1]), "after": evidence(i+1, f)})
        if f.role == "compare" and not proof:
            blockers.append(f"第 {i+1} 段未给前序证据，只展示当前画面，需复核对比描述")
        role = "result" if f.role == "compare" and not proof else f.role
        if i == 0 and role in ("context", "result", "play") and not (proof or f.columns):
            role = "opening"
        if i == len(brief.facts)-1 and i > 0 and role in ("context", "result") and not proof and not f.columns:
            role = "end"
        n = max(1, int((f.end-f.start)*FPS+1e-6))
        line_frames = speech[i]
        # Preserve quiet beats and all real-time action. Only hold the final safe frame.
        length = line_frames if i in leads else max(n, line_frames+3, 36 if caption_texts[i] else 1)
        if f.still and caption_texts[i] and i not in leads and role != "pause":
            # The end of a source search window cannot dictate the reading time of one still.
            length = max(line_frames+3, 36)
        if original:
            length = n
            line_frames = n if f.line else 0
            voice_lengths[i] = 0
            if f.line and _count(f.line)*FPS > 9*n:
                warnings.append(f"第 {i+1} 段字幕较密，请按原声断句复核")
        if length-n > 18 and not f.still:
            warnings.append(f"第 {i+1} 段末帧延长 {(length-n)/FPS:.2f} 秒，请复核动作")
        if (f.surprise or (f.role == "play" and not f.still)) and length-n > 15:
            blockers.append(f"第 {i+1} 段实况不足以覆盖旁白，请补足区间或缩短这句")
        new = i > 0 and f.topic != brief.facts[i-1].topic
        chapter += int(not i or new)
        heading = _heading(f, i, new, brief.genre)
        shown = f.model_copy(update={"label": heading})
        # Repairing one fact need not reshuffle the rest of the film.
        local = _digest(LOOK_REVISION, brief.genre, brief.title, f.topic, f.role, f.line or f.line_tail or f.label)
        design = _picture(brief, shown, role, local, used["design"], proof, media["width"]/media["height"])
        pair = []
        if proof and design in ("matched", "ui_baseline") and brief.genre == "software":
            first = brief.facts[proof-1].label
            pair = _pair_labels(first, f.label)
            if pair:
                heading = ""
        points = _point_list(f, caption_texts[i], brief.genre, min(length, line_frames), heading)
        if points and i and used["design"][-1:] != ["caption_side"]:
            design = "caption_side"
        else:
            points = []
        lead_in = ""
        if not i and heading and (design == "caption_side" or (f.columns and design == "ui_join")):
            first = re.split("[。！？.!?]", f.line, maxsplit=1)[0].strip()
            if f.line.endswith(heading) and heading.endswith(("?", "？")):
                first = f.line[:-len(heading)].rstrip("，,。.!！ ")
            if 2 <= len(first) <= 10 and first not in heading and heading not in first:
                lead_in = first
        warn = f.surprise or (i+1 < len(brief.facts) and brief.facts[i+1].surprise)
        protected = f.surprise or role == "pause" or (f.role == "clue" and not f.still)
        tr = ac = None
        if new and not (protected or warn or f.line_tail or points) and length >= 62 and clock-last_tr >= 104:
            tr = _choose_decoration(brief.genre, f, design, "transition", (local, "cut"), used["transition"])
        ac_start = (TRANSITIONS[tr]["frames"]+6) if tr else 7
        if heading and not (protected or warn) and clock+ac_start-last_ac >= 72:
            ac = _choose_decoration(brief.genre, f, design, "accent", (local, "mark"), used["accent"], tr)
            if ac and ac_start+ACCENTS[ac]["frames"]+4 > length:
                ac = None
        if tr:
            last_tr = clock
        if ac:
            last_ac = clock+ac_start
        for bank, key in [("design", design), ("transition", tr), ("accent", ac)]:
            if key:
                used[bank].append(key)
        rows.append({"index": i+1, "at": clock, "frames": length, "source_frames": n,
                     "heading": heading, "lead_in": lead_in, "points": points, "pair_labels": pair,
                     "chapter": chapter, "change": new,
                     "cover": i == 0 and bool(f.columns and heading) and design == "ui_join",
                     "fact": f.model_dump(mode="json"), "design": design, "transition": tr, "accent": ac,
                     "accent_at": ac_start if ac else None, "warning": warn, "line_frames": line_frames,
                     "caption_text": caption_texts[i], "voice_frames": voice_lengths[i],
                     "phrase_timing": "proportional" if i in leads or f.line_tail else "whole",
                     "selection_seed": local,
                     "reason": f"{role} · {DESIGNS[design].name} · "
                               + ("首镜" if not i else "换题" if new else "同题保持连续")
                               + (" · 原句三项依次提示" if points else "")
                               + (" · 保护实况" if protected else "")})
        clock += length
    _pacing(brief, rows, warnings, blockers)
    _audit_intervals(rows, warnings)
    timing = "source" if original else "measured" if voice_frames is not None else "estimated"
    runtime = _runtime(brief, rows, warnings, timing)
    if rows[0]["fact"]["surprise"]:
        blockers.append("首镜惊吓前缺少预警时间，应先加入可见的铺垫镜头")
    for before, hit in zip(rows, rows[1:]):
        if hit["fact"]["surprise"] and not before["fact"]["surprise"] and before["frames"] < FPS:
            blockers.append(f"第 {hit['index']} 段前预警不足一秒，请留出可见的铺垫")
    return {"recipe": REVISION, "title": brief.title, "genre": brief.genre, "source": brief.source,
            "original_audio": brief.original_audio and media.get("has_audio", False),
            "voice": tone.speaker if tone else None, "narrator": asdict(tone) if tone else None,
            "timing": timing, "runtime": runtime,
            "fps": FPS, "seed": seed, "total_frames": clock, "inventory": inventory(brief.genre),
            "comparisons": comparisons, "shots": rows, "warnings": warnings, "blockers": blockers}
