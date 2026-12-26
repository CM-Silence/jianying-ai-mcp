"""Resolve cue references to the existing planner's episode format. Local inputs only."""
from __future__ import annotations

import math
import re
from dataclasses import replace
from difflib import SequenceMatcher
from pathlib import Path

from .asset_batch import is_retake_marker
from .config import Settings
from .media_info import parse_media_info
from .production_graphics import absolute_file
from .series_recipes import Clip, Fact, Intake, SeriesFacts, Visual
from .series_steps import numbered_steps
from .storyboard import _normalise, source_caption_cues


FPS = 30
_QUALIFIER = re.compile(r"如果|除非|只有|对于|当|不|但|只|先|除了|否则|要是|并非|新手|预算|前提|[0-9]")
_UNCERTAIN_MEASURE = re.compile(
    r"不[是到足超及满止]|并非|未达|没[有达够到]|超过|少于|大于|高于|低于|至多|至少|接近|约|大概|差不多|"
    r"左右|以上|以下|上下|预计|估计|预测|可能|目标|计划|如果|假设|同比|环比|多了|少了|相差|增长|下降|[<>≈~～]"
)


class NeedsReview(ValueError):
    """No safe automatic edit for these facts."""


class MissingEvidence(NeedsReview):
    """Show where to recheck a promise, without choosing replacement speech."""

    def __init__(self, role: str, reason: str, matches: list[dict]):
        super().__init__(f"本期 {role} 缺少约定的证据或限定词（{reason}），需回查完整原话")
        self.recheck = {"role": role, "matches": matches,
                        "instruction": "仅提示命中位置。核对完整句、限定词和气口再补交，无法确认则留缺"}


def _locate_terms(job: Intake, terms: list[str]) -> list[dict]:
    """At most two local leads. Never quote, grant permission or auto-substitute a take."""
    if not terms or not all(terms):
        return []
    matches = []
    for src in job.source_subtitles:
        if src.rights != "cleared":
            continue
        try:
            media = absolute_file(src.source, "主讲")
            srt = absolute_file(src.transcript_srt_path, "源字幕")
            rows = source_caption_cues({}, str(media), str(srt))
        except (OSError, ValueError, RuntimeError):
            continue
        hits = {}
        for i, row in enumerate(rows, 1):
            if is_retake_marker(row["text"]) or row.get("quality") == "review":
                hits.clear()
                continue
            hits.update({t: i for t in terms if t in row["text"]})
            if all(t in hits for t in terms):
                nums = sorted(set(hits.values()))
                matches.append({"source_id": src.source_id, "cue_numbers": nums,
                                "start_ms": rows[nums[0] - 1]["start_ms"], "end_ms": row["end_ms"]})
                break
        if len(matches) == 2:
            break
    return matches


def _frame(ms: int) -> int:
    return round(ms * FPS / 1000)


def _fact_range(job: Intake, fact: Fact, rows: list[dict]) -> tuple[int, int]:
    """Narrow a generic lead at SRT boundaries only. A quoted span is pinned."""
    whole = (fact.first, fact.last or fact.first)
    if fact.role == "evidence" and not fact.quote and len(rows) > 1 and fact.first+1 not in fact.subtopics:
        # "先说库存，库存…" only. A date, qualification, instruction or
        # different subject is not a removable introduction.
        lead = re.fullmatch(r"先(?:说|讲|聊|谈)([\u4e00-\u9fff]{2,5})[，。]", rows[0]["text"].strip())
        if (lead and rows[1]["text"].strip().startswith(lead[1])
                and not _QUALIFIER.search(lead[1]) and rows[0]["end_ms"]-rows[0]["start_ms"] <= 2000
                and all(term in "".join(row["text"] for row in rows[1:]) for term in job.required_terms.get("evidence", []))):
            return fact.first+1, whole[1]
    terms = job.required_terms.get("question")
    if fact.role != "question" or not terms or fact.quote or len(rows) < 2:
        return whole
    lines = [r["text"].strip() for r in rows]
    marks = [i for i, t in enumerate(lines) if re.search(r"[?？]", t)]
    if len(marks) != 1 or not lines[marks[0]].endswith(("?", "？")):
        return whole
    end = marks[0]
    # Only drop a single, generic lead-in, never a stated condition or audience boundary.
    lead = lines[0]
    if (not end or len(lead) > 24 or not re.search(r"(问题|话题|有人问)[，。,:：]$", lead)
            or _QUALIFIER.search(lead)):
        return whole
    question = "".join(lines[1:end + 1])
    if not all(t in question for t in [job.subject, *terms]):
        return whole
    # A trailing fragment after the question is part of a different utterance.
    if len(lines) > end + 1 and (len(lines) != end + 2 or not lines[-1].endswith(("，", ","))
                                 or _QUALIFIER.search(lines[-1])):
        return whole
    return fact.first + 1, fact.first + end


def read_clips(settings: Settings, job: Intake, form: SeriesFacts) -> list[Clip]:
    sources = {s.source_id: s for s in job.source_subtitles}
    if len(sources) != len(job.source_subtitles):
        raise NeedsReview("进料 source_id 重复")
    if job.subject not in job.title:
        raise NeedsReview("标题中找不到本期主题词")
    if sum(f.role == "claim" for f in form.facts) != 1:
        raise NeedsReview("需要恰好一个可回查的核心判断")
    if sum(f.role == "cta" for f in form.facts) != int(form.needs_cta):
        raise NeedsReview("行动引导与已提供原话不符")
    bounds = {}
    for f in form.facts:
        bounds.setdefault(f.source_id, set()).update((f.first, f.last or f.first))
    loaded, selected, clips = {}, set(), []
    for f in form.facts:
        src = sources.get(f.source_id)
        if src is None or src.rights != "cleared":
            raise NeedsReview(f"{f.source_id} 未提供或未获使用许可")
        if f.source_id not in loaded:
            path = absolute_file(src.source, "主讲")
            if any(p == path for p, _, _ in loaded.values()):
                raise NeedsReview("同一原片使用了不同 source_id，需确认唯一的源字幕")
            absolute_file(src.transcript_srt_path, "源字幕")
            info = parse_media_info(settings, str(path))["media_info"]
            if info["type"] != "video" or not info["has_audio"]:
                raise NeedsReview(f"{f.source_id} 需要含原声的实拍")
            cues = source_caption_cues({}, str(path), src.transcript_srt_path)
            duration = info["video_duration"] or info["duration"]
            if not duration or duration <= 0:
                raise NeedsReview(f"{f.source_id} 无法核对原片时长")
            loaded[f.source_id] = (path, cues, duration)
        path, cues, duration = loaded[f.source_id]
        length = math.floor(duration * FPS + 1e-6)
        last = f.last or f.first
        if not f.first <= last <= len(cues):
            raise NeedsReview(f"{f.source_id} 的字幕编号越界或顺序错误")
        requested = (f.first, last)
        first, last = _fact_range(job, f, cues[f.first - 1:last])
        if sorted(set(f.subtopics)) != f.subtopics or any(not first < n <= last for n in f.subtopics):
            raise NeedsReview(f"{f.source_id} 子主题起句必须在选段首句之后，按源字幕编号递增且不重复")
        rows = cues[first - 1:last]
        text = "".join(r["text"] for r in rows)
        if f.quote is not None and f.quote != text:
            raise NeedsReview(f"{f.source_id} 引文与指定范围原话不一致")
        if any(is_retake_marker(r["text"]) or r.get("quality") == "review" for r in rows):
            raise NeedsReview(f"{f.source_id} 选段含重录口令或低置信度字幕")
        a, b = rows[0]["start_ms"], rows[-1]["end_ms"]
        prev = cues[first - 2]["end_ms"] if first > 1 else 0
        following = cues[last]["start_ms"] if last < len(cues) else duration * 1000
        if (a < prev or b > duration * 1000 + .5 or b > following + 0.5 or
                any(r["end_ms"] <= r["start_ms"] for r in rows) or
                any(x["end_ms"] > y["start_ms"] for x, y in zip(rows, rows[1:]))):
            raise NeedsReview(f"{f.source_id} 源时码重叠或超出素材")
        # Keep natural handles, splitting the available gap with an adjacent selected line.
        head, tail = max(0, _frame(a) - 5), min(length, _frame(b) + (8 if f.role == "question" else 7))
        edges = bounds[f.source_id]
        left_adjacent = first == requested[0] and first - 1 in edges
        right_adjacent = last == requested[1] and last + 1 in edges
        # Round away from an unselected neighbour, with a single shared frame edge for touching cues.
        earliest = (_frame((prev + a) / 2) if left_adjacent else min(_frame(a), math.ceil(prev * FPS / 1000)))
        latest = (_frame((following + b) / 2) if right_adjacent else max(_frame(b), math.floor(following * FPS / 1000)))
        latest = min(length, latest)
        head = max(head, earliest)
        tail = min(tail, latest)
        if tail <= head or any(p == path and start < tail and head < end for p, start, end in selected):
            raise NeedsReview(f"{f.source_id} 源片段为空或重复")
        selected.add((path, head, tail))
        clips.append(Clip(f.role, src, first, last, text, head, tail, rows,
                          requested if requested != (first, last) else None, head - earliest, latest - tail,
                          f.topic, tuple(f.subtopics)))
    for role, terms in job.required_terms.items():
        if not terms or not any(c.role == role and all(t and t in c.text for t in terms) for c in clips):
            missing = [t for t in terms if t and not any(t in c.text for c in clips if c.role == role)]
            reason = "、".join(missing) if missing else "同一段内的完整依据"
            raise MissingEvidence(role, reason, _locate_terms(job, terms))
    return clips


def retain_breath(clips: list[Clip], order: list[int], joins: list[dict]) -> list[Clip]:
    """Use existing pauses only. A second planner pass must still approve every join."""
    adjusted = clips.copy()
    for join in joins:
        if join["status"] not in ("needs_pause", "review"):
            continue
        i, j = order[join["previous_scene"] - 1], order[join["scene"] - 1]
        a, b = adjusted[i], adjusted[j]
        if a.source.source == b.source.source:
            continue
        wanted = _frame((join["target_ms"] or 240) - join["gap_ms"])
        tail = max(0, min(wanted, a.tail_room, _frame(320 - join["tail_ms"])))
        lead = max(0, min(wanted - tail, b.head_room, _frame(320 - join["lead_ms"])))
        adjusted[i] = replace(a, end_frame=a.end_frame + tail)
        adjusted[j] = replace(b, start_frame=b.start_frame - lead)
    return adjusted


def _repeat_at_splice(a: Clip, b: Clip) -> bool:
    """Flag a near-repeated passage across takes. Shared jargon is insufficient."""
    if a.source == b.source or a.role != b.role:
        return False
    left, right = _normalise(a.text)[-120:], _normalise(b.text)[:120]
    if min(len(left), len(right)) < 14:
        return False
    blocks = [block for block in SequenceMatcher(None, left, right, autojunk=False).get_matching_blocks()
              if block.size >= 3]
    if not blocks or blocks[0].b > 5 or len(left) - blocks[-1].a - blocks[-1].size > 8:
        return False
    overlap = sum(block.size for block in blocks)
    # Both the end of A and the beginning of B must repeat substantially.
    span = max(len(left)-blocks[0].a, blocks[-1].b + blocks[-1].size)
    return overlap >= 14 and overlap >= .72 * span and max(x.size for x in blocks) >= 8


def _topics(ordered: list[Clip]) -> tuple[list[Clip], list[dict]]:
    """Group by the subject of speech. A file change has no editorial meaning."""
    clips = ordered.copy()
    topics, used = [], set()
    previous = None
    for i, c in enumerate(clips):
        key = c.topic if c.topic is not None else c.role
        if i and key == previous and c.role in {"condition", "question"} and clips[i-1].role != c.role:
            # A second, explicit decision question cannot silently inherit the
            # previous argument. Do not infer a boundary from a new file alone.
            line = c.cues[0]["text"].strip()
            if line.endswith(("?", "？")) and re.search(r"什么时候|何时|什么情况|什么条件|哪种情况|什么阶段", line):
                raise NeedsReview(f"{c.source.source_id} 第 {c.first} 条重新提问，请核对 topic。"
                                  "同一期可有多个分镜，按正在回答的小问题分组，换文件本身不换分镜")
        if key != previous:
            if key in used and c.topic is not None:
                guidance = ("后续的条件问句和回答连在同一段 condition 中，给这个小问题一个独立编号。"
                            "不要删掉判断所需的条件" if any(s.role == "condition" for s in clips)
                            else "核对各段在回答的具体问题，只有相邻且同题的原话共用编号")
                raise NeedsReview(f"该剪序会把同一主题拆开。topic={key} 在 {c.source.source_id} 第 {c.first} 条重新出现。"
                                  + guidance)
            topics.append({"topic": len(topics) + 1, "key": key, "roles": [], "takes": []})
            used.add(key)
        if i:
            a = clips[i - 1]
            if key == previous and _repeat_at_splice(a, c):
                raise NeedsReview(f"{a.source.source_id} 第 {a.first}–{a.last} 条与 "
                                  f"{c.source.source_id} 第 {c.first}–{c.last} 条疑似重复录次。"
                                  "同一主题跨素材时只选互补的完整原话，保留条件，回听接点")
            # Rejoin adjacent speech in the same take, including the original breath.
            # Do not recover unselected words or carry a long retake gap into the cut.
            if (a.source == c.source and a.last + 1 == c.first
                    and 0 <= c.cues[0]["start_ms"] - a.cues[-1]["end_ms"] <= 800):
                boundary = _frame((a.cues[-1]["end_ms"] + c.cues[0]["start_ms"]) / 2)
                clips[i - 1] = replace(a, end_frame=boundary, tail_room=0)
                clips[i] = replace(c, start_frame=boundary, head_room=0)
        for n in (c.first, *c.subtopics):
            if n != c.first:
                topics.append({"topic": len(topics) + 1, "key": key, "roles": [], "takes": []})
            if c.role not in topics[-1]["roles"]:
                topics[-1]["roles"].append(c.role)
            topics[-1]["takes"].append(i + 1)
            topics[-1].setdefault("first_cue", n)
        previous = key
    return clips, topics


def _comparison(job: Intake, clips: list[Clip]) -> dict | None:
    if len(job.measures) != 2:
        return None
    left, right = job.measures
    if left.label == right.label or (left.source_id, left.cue) == (right.source_id, right.cue):
        return None
    fields = ("metric", "unit", "period", "population")
    if any(getattr(left, k) != getattr(right, k) for k in fields):
        return None
    panels = {}
    for side, value in zip(("left", "right"), job.measures):
        row = next((cue for c in clips if c.role in ("evidence", "result")
                    and (cue := c.cue(value.source_id, value.cue))), None)
        number = value.value + value.unit
        if not row or not all(t in row["text"] for t in (value.label, value.metric, value.period, value.population)):
            return None
        # A single positive match is insufficient for "不是 12 件" or a range with two values.
        text = re.sub(r"\s+", "", row["text"])
        other = right if side == "left" else left
        if (other.label in text or _UNCERTAIN_MEASURE.search(text.replace(value.metric, "", 1))
                or not re.search(r"(?<![\d.,+\-−])" + re.escape(number) + r"(?![\d%％/多余])", text)
                or re.findall(r"[+\-−]?\d+(?:\.\d+)?", text.replace(value.period, "", 1)) != [value.value]):
            return None
        panels[side] = {"title": value.label, "items": [number]}
    title = f"{left.period} {left.population} {left.metric}"
    if len(title) > 24:
        return None
    return {"title": title, **panels}


def _proof(settings: Settings, job: Intake, clips: list[Clip], operations: set[int],
           notes: list[str]) -> dict[int, Visual]:
    """Use the approved detail at the cue where the viewer can actually see it."""
    matched, used = {}, set()
    if not job.visuals:
        return {}
    cameras = {Path(c.source.source).resolve() for c in clips}
    cameras.update(Path(s.source).expanduser() for s in job.source_subtitles)
    # A regular insert must never displace a required operation (even when both
    # refer to the same clip). Resolve all protected actions before optional cutaways.
    for v in sorted(job.visuals, key=lambda item: item.protect is None):
        match = next(((i, row) for i, c in enumerate(clips)
                      if c.role in ("evidence", "operation", "step", "result")
                      and (row := c.cue(v.source_id, v.cue))), None)
        if (not match or v.anchor not in match[1]["text"] or v.adds in clips[match[0]].text
                or v.adds == v.anchor):
            notes.append("补镜没有对应证据或可辨认的新细节，保留主讲")
            continue
        i, row = match
        clip = clips[i]
        if v.rights != "cleared":
            notes.append(f"{v.source_id} 补镜权限未确认，弃用")
            continue
        if i in matched or bool(v.protect) != (i in operations):
            notes.append("同拍多镜或操作区域标注不匹配，弃用")
            continue
        try:
            p = absolute_file(v.source, "本期补镜")
            if p in cameras or p in used:
                notes.append("补镜重复或复用主讲画面，弃用")
                continue
            info = parse_media_info(settings, str(p))["media_info"]
        except (OSError, ValueError):
            notes.append("本地补镜不可读，保留主讲")
            continue
        # An operation must cover the entire beat. Never crop an action to fit a short insert.
        span = (clip.frames if v.protect else
                min(clip.end_frame, _frame(row["end_ms"])) - _frame(row["start_ms"]))
        duration = info["video_duration"] or info["duration"]
        end_ms = v.end_ms if v.end_ms is not None else (duration or 0) * 1000
        if (info["type"] != "video" or not duration or end_ms > duration * 1000 + 0.5
                or (end_ms - v.start_ms) * FPS < span * 1000 - 0.01 or span < 1):
            notes.append(f"{v.source_id} 补镜时长或类型不符，保留主讲")
            continue
        matched[i] = v
        used.add(p)
    return matched


def build_spec(settings: Settings, job: Intake, clips: list[Clip], pick: dict, name: str) -> tuple[dict, dict]:
    """Only this adapter decides layout, sound and effects. The planner still owns all timeline math."""
    seen = {}
    for i in pick["order"]:
        key = clips[i].topic
        if key is not None:
            if i < seen.get(key, -1):
                prev, current = clips[seen[key]], clips[i]
                raise NeedsReview(
                    f"配方不能逆转同一 topic 内已核对的接话顺序。topic={key} 的 "
                    f"{current.role}（{current.source.source_id} 第 {current.first} 条）和 "
                    f"{prev.role}（{prev.source.source_id} 第 {prev.first} 条）顺序有冲突。"
                    "先核对分组。若在回答两个小问题，各给独立 topic。若属同题，保留原话接续关系，"
                    "把后续的条件问句与完整回答合为同一条 condition，勿删减判断依据。"
                )
            seen[key] = i
    ordered, topics = _topics([clips[i] for i in pick["order"]])
    override, notes = job.overrides, []
    ops = {i for i, c in enumerate(ordered) if c.role == "operation" or
           (c.role == "step" and any(v.protect and c.cue(v.source_id, v.cue) for v in job.visuals))}
    proof = _proof(settings, job, ordered, ops, notes)
    if ops - proof.keys():
        raise NeedsReview("缺少已授权的完整操作镜头或避让区，不能用主讲替代演示")
    picture = "operation" if ops else "proof" if proof else "camera"
    if override.picture == "camera" and not ops:
        proof, picture = {}, "camera"
    if override.picture and override.picture != picture:
        raise NeedsReview("指定画面无法满足证据或操作要求")
    if not proof and not job.illustrations:
        notes.append("没有可补充事实的镜头，使用主讲原画")
    card = _comparison(job, ordered)
    last = ordered[-1]
    # The existing compare animation settles at 1.36 s. Only use a later, independently
    # sourced spoken close. Never expose a number before its evidence has been heard.
    if card:
        chars = len(card["title"]) + sum(len(m.label + m.value + m.unit) for m in job.measures)
        if (ops or len(ordered) - 1 in proof or last.role not in ("condition", "claim")
                or not 1.36 + chars / 5 <= last.frames / FPS <= 30):
            card = None
    if override.card == "none":
        card = None
    if override.card == "compare" and not card:
        raise NeedsReview("对比卡缺少同口径原话、独立收尾或足够读时，或与操作冲突")
    if job.measures and not card:
        notes.append("对比卡未满足口径、读时或构图条件，保留原话")
    # Merely pointing several shows at the same shelf must not re-time unrelated material.
    reviewed = (not proof and override.picture != "camera"
                and any(a.rights == "cleared" and a.supports(c.role, legacy=override.illustration_policy == "legacy")
                        and (not a.source_id or c.cue(a.source_id, a.cue))
                        and all(term in c.text for term in a.anchors)
                        for a in job.illustrations for c in ordered))
    steps = (numbered_steps(ordered) if pick["recipe"] in ("goal_first", "task_first")
             and not proof and not override.picture else 0)
    # An explicitly shared topic may cross camera files in any format. Use the
    # same pose and pause checks even when no illustrative footage is available.
    story = (not proof and not override.picture and override.illustration_policy == "story"
             and override.splice == "auto")
    shared_splice = story and any(
        a.topic is not None and a.topic == b.topic and a.source.source_id != b.source.source_id
        for a, b in zip(ordered, ordered[1:]))
    # A case or correction can have an explicit subject change without a stock shot.
    # A bare role change, another filename or a continuous camera run is insufficient.
    topic_cuts = (story and override.scene_motion == "auto" and any(
        a.topic is not None and b.topic is not None and a.topic != b.topic
        and a.source.source_id != b.source.source_id and a.frames >= 54 and b.frames >= 54
        and "result" not in (a.role, b.role) for a, b in zip(ordered, ordered[1:])))
    can_direct = (not card and not ops and override.captions != "plain" and
                  (reviewed or steps or shared_splice or topic_cuts
                   or pick["recipe"] in ("choice_first", "rule_first", "boundary_first", "test_first")))
    motion = ("pair_reveal" if card else "speaker" if can_direct and override.motion != "still" else "still")
    if override.motion and override.motion != motion:
        raise NeedsReview("图卡与动效不兼容")
    # A library hit can still enable an eligible camera recipe after ranking.
    # Reject hard conflicts now and check for an unfilled pin again after finish().
    if override.motion_pins and (picture != "camera" or card or override.motion == "still"
                                 or override.captions == "plain" or override.picture
                                 or override.scene_motion == "simple" or override.illustration_policy != "story"):
        raise NeedsReview("当前配方没有可指定的主讲动效，请复核素材或取消动效指定")
    if override.pace == "adaptive" and (motion != "speaker" or picture != "camera"):
        raise NeedsReview("语速微调只用于全屏主讲，操作、补镜和图卡保留原速")
    captions = override.captions or ("plain" if ops else "focus")
    if ops and captions != "plain":
        raise NeedsReview("操作演示仅允许避让的静态原话字幕")
    bed = None
    if job.music and job.music.rights == "cleared" and override.sound != "voice" and not ops:
        try:
            path = absolute_file(job.music.source, "栏目配乐")
            info = parse_media_info(settings, str(path))["media_info"]
            if info["type"] == "audio" and info["duration"]:
                bed = {"source": str(path), "volume": .16, "duck_volume": .08, "loop": True}
        except (OSError, ValueError):
            pass
    if override.sound == "ducked" and not bed:
        raise NeedsReview("未找到可用且已授权的配乐，或操作演示要求仅用原声")
    if job.music and not bed:
        notes.append("配乐未获许可、不可用或不适用，保留原声")
    modules = {"captions": captions, "picture": picture, "card": "compare" if card else "none",
               "motion": motion, "sound": "ducked" if bed else "voice"}
    if steps and motion == "speaker":
        modules["numbered_steps"] = steps
    if shared_splice and motion == "speaker":
        modules["matched_splice"] = True
    if topic_cuts and motion == "speaker" and pick["recipe"] not in ("choice_first", "rule_first"):
        modules["topic_cuts"] = True
    beats, inserts, audit = [], [], []
    cursor = 0
    for i, clip in enumerate(ordered):
        v = proof.get(i)
        if clip.requested:
            kind = "问句" if clip.role == "question" else "依据"
            notes.append(f"{clip.source.source_id} {kind}从 {clip.requested[0]}–{clip.requested[1]} "
                         f"收至 {clip.first}–{clip.last}，去掉通用引子，保留完整{kind}")
        anchors = job.required_terms.get(clip.role) or [job.subject]
        caption = {"transcript_srt_path": clip.source.transcript_srt_path,
                   "keywords": [t for t in anchors if 1 < len(t) <= 10 and t in clip.text][:2]
                   if captions == "focus" else []}
        if v:
            offset, duration = 0, clip.frames
            if v.protect:
                caption.update(zone="auto", avoid=[v.protect, [0, 0, 1, .08], [0, .86, 1, 1]])
            else:
                cue = clip.cue(v.source_id, v.cue)
                offset = _frame(cue["start_ms"]) - clip.start_frame
                duration = min(clip.end_frame, _frame(cue["end_ms"])) - clip.start_frame - offset
            inserts.append({"source": v.source, "source_start": v.start_ms / 1000, "at": (cursor + offset) / FPS,
                            "duration": duration / FPS, "layout": {"kind": "full"}, "speed": 1})
        voice = {"source": clip.source.source, "start": clip.start_frame / FPS,
                 "end": clip.end_frame / FPS, "text": clip.text}
        beat = {"intent": v.adds if v else clip.role, "caption": caption, "sfx": False}
        if card and i == len(ordered) - 1:
            beat.update(kind="graphic", role="summary", recipe="compare", data=card, voice=voice)
        else:
            beat.update(kind="talk", portrait_focus=False, **voice)
        beats.append(beat)
        audit.append({"scene": i + 1, "role": clip.role, "source_id": clip.source.source_id,
                      "first": clip.first, "last": clip.last, "source_frames": [clip.start_frame, clip.end_frame],
                      "continuous_source": bool(i and ordered[i-1].source == clip.source
                                                and ordered[i-1].end_frame == clip.start_frame),
                      **({"requested": list(clip.requested)} if clip.requested else {}),
                      "frames": [cursor, cursor + clip.frames],
                      "speech_frame": cursor + _frame(clip.cues[0]["start_ms"]) - clip.start_frame,
                      "speech_end_frame": cursor + _frame(clip.cues[-1]["end_ms"]) - clip.start_frame,
                      **({"insert": inserts[-1], "adds": v.adds, "protect": v.protect} if v else {})})
        cursor += clip.frames
    for topic in topics:
        i = topic["takes"][0] - 1
        clip, row = ordered[i], audit[i]
        frame = row["frames"][0]
        if topic["first_cue"] != clip.first:
            j = topic["first_cue"] - clip.first
            # Midpoint of the original breath. No sound is removed or restarted.
            frame += _frame((clip.cues[j-1]["end_ms"] + clip.cues[j]["start_ms"]) / 2) - clip.start_frame
            if not row["frames"][0] < frame < row["frames"][1]:
                raise NeedsReview("子主题起点没有可用的画面帧")
            row.setdefault("subtopics", []).append({"topic": topic["topic"], "frame": frame,
                                                    "first_cue": topic["first_cue"]})
        else:
            row.update(topic=topic["topic"], join="opening" if i == 0 else "new_topic")
        if topic["topic"] > 1:
            prev = topics[topic["topic"] - 2]
            if frame <= prev["frames"][0]:
                raise NeedsReview("分镜时长不足一个画面帧")
            prev["frames"][1] = frame
        topic["frames"] = [frame, cursor]
        for n in topic["takes"][1:]:
            audit[n-1].update(topic=topic["topic"], join="continue")
    proof_scene = next(r["scene"] for r in audit if r["role"] == pick["signature"]["proof"])
    spec = {"name": name, "beats": beats, "fps": FPS, "style_preset": "seller_reference",
            "source_proxy": "batch", "min_scene_seconds": 0, "auxiliary_sources": "provided_only", "multi_captions": False,
            "transitions": "none", "caption_sfx": False, "caption_max_chars": 14, "caption_size": 11.5,
            "require_timed_lines": True, "broll": inserts, "topics": topics,
            "publication": {"title": job.title, "cover_text": job.title, "evidence_scene": proof_scene}}
    if bed:
        spec["bgm"] = bed
    return spec, {"modules": modules, "notes": notes, "timeline": audit, "topics": topics}
