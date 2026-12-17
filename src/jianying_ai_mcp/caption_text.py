"""Caption line breaking and punctuation for Chinese short-video subtitles.

Two rules keep burned-in captions readable:

* Break at clause boundaries. A caption ends where the speaker pauses, so a
  cue never starts with the comma that belonged to the previous clause and a
  word is not cut in half just because a character budget ran out.
* Short-video captions do not print sentence punctuation. Commas, full stops
  and enumeration marks become a space (or disappear at the end of a cue);
  question and exclamation marks, quotes and title marks stay because they
  carry tone or meaning.
"""

from __future__ import annotations

import math
import re
from collections.abc import Iterable, Set
from itertools import groupby
from typing import Any, Literal

from .production_graphics import ProductionError


CaptionPunctuation = Literal["spaced", "keep", "strip"]
PUNCTUATION_MODES: tuple[str, ...] = ("spaced", "keep", "strip")

# A clause ends after one of these; the mark stays attached to the clause it closes.
_CLAUSE_END = "，。！？；：、,.!?;:…—"
# Marks that must never open a caption line.
_NO_LEADING = "，。！？；：、,.!?;:…）)」』”’》〉】]—·"
# Pause marks that become a space inside a caption and vanish at its edges.
_PAUSE = "，。；：、,.;:…—"
# Tone marks survive "spaced" mode.
_TONE = "！？!?"
_BREAK = re.compile(r"(?:[。！？!?；;：\n，、…—]|(?<!\d)[.,:]|[.,:](?!\d))+")


def visible_length(text: str) -> int:
    """Characters a viewer reads; punctuation and spaces do not count."""
    return sum(1 for char in text if not char.isspace() and char not in _NO_LEADING and char not in _PAUSE)


def compact_caption_points(texts: Iterable[str]) -> bool:
    lengths = [visible_length(text) for text in texts]
    return all(length <= 7 for length in lengths) and sum(lengths) <= 18


def limit_caption_groups(rows: list[dict[str, Any]], max_chars: int) -> list[dict[str, Any]]:
    """Keep at most two ordinary dialogue phrases on a page and limit on-screen text."""
    for group, members in groupby(rows, key=lambda row: row.get("caption_group")):
        if group is None:
            continue
        page = list(members)
        if 2 <= len(page) <= 3 and compact_caption_points(row["text"] for row in page):
            continue
        first = None
        for row in page:
            row.pop("caption_group")
            length = visible_length(row["text"])
            fits = length <= max_chars and "\n" not in row["text"]
            if first is not None and fits and visible_length(first["text"]) + length <= max_chars * 3 // 2:
                first["caption_group"] = row["caption_group"] = first["start_frame"]
                first = None
            else:
                first = row if fits else None
    return rows


def ends_caption_sentence(text: str) -> bool:
    return text.rstrip().endswith(("。", "！", "？", ".", "!", "?"))


# Fixed expressions can introduce a clause. Individual characters from them
# (果 in 成果, 为 in 行为) are not Chinese word boundaries.
_CLAUSE_START = re.compile(r"但是|而且|并且|然后|因此|所以|如果|否则|与此同时|接下来|也懂|再确认|再安排")


def _clauses(text: str) -> list[str]:
    parts: list[str] = []
    stops = [match.end() for match in _BREAK.finditer(text)]
    begin = 0
    for end in [*stops, len(text)]:
        chunk = text[begin:end]
        begin = end
        if not chunk.strip():
            continue
        if parts and (chunk.strip()[0] in _NO_LEADING or (parts[-1].endswith("、") and visible_length(parts[-1]) <= 4)):
            # Stray punctuation runs fold back, and a short enumeration ("做细、做准、做透")
            # stays one unit so it is never split across two captions.
            parts[-1] += chunk.strip()
        else:
            parts.append(chunk.strip())
    return parts


def _cut_points(body: str) -> list[int]:
    points = {match.start() for match in _CLAUSE_START.finditer(body)}
    points.update(match.end() for match in re.finditer(r"\s+", body))
    return sorted(_readable_breaks(body, points))


def _split_long(clause: str, max_chars: int, min_chars: int) -> list[str]:
    """Cut an over-long clause into balanced pieces at function-word boundaries."""
    body = clause.rstrip(_CLAUSE_END)
    tail = clause[len(body):]
    count = max(1, math.ceil(visible_length(body) / max_chars))
    if count == 1:
        return [clause]
    candidates = _cut_points(body)
    pieces, begin = [], 0
    for part in range(1, count):
        ideal = round(len(body) * part / count)
        usable = [p for p in candidates if begin + min_chars <= p <= begin + max_chars and len(body) - p >= min_chars]
        if not usable:
            break
        cut = min(usable, key=lambda p: abs(p - ideal))
        pieces.append(body[begin:cut])
        begin = cut
    pieces.append(body[begin:])
    if len(pieces) > 1 and visible_length(pieces[-1]) < min_chars:
        pieces[-2] += pieces.pop()
    pieces[-1] += tail
    return pieces


def _pack(units: list[str], max_chars: int) -> list[str]:
    """Group clause units into the fewest lines, then the most even ones."""
    sizes = [visible_length(unit) for unit in units]
    count = len(units)
    best: list[tuple[int, int, int] | None] = [None] * (count + 1)
    best[0] = (0, 0, 0)
    for end in range(1, count + 1):
        length = 0
        for begin in range(end - 1, -1, -1):
            length += sizes[begin]
            if length > max_chars and begin != end - 1:
                break
            previous = best[begin]
            if previous is None:
                continue
            candidate = (previous[0] + 1, previous[1] + (max_chars - min(length, max_chars)) ** 2, begin)
            if best[end] is None or candidate[:2] < best[end][:2]:
                best[end] = candidate
    lines, end = [], count
    while end:
        begin = best[end][2]
        lines.append("".join(units[begin:end]))
        end = begin
    return lines[::-1]


def split_caption(text: str, *, max_chars: int = 14, min_chars: int = 4) -> list[str]:
    """Split spoken text into caption cues at clause boundaries.

    Sentences (and clauses closed by ；：) always end a cue. Inside a sentence,
    Aim for ``max_chars`` and keep punctuation with the clause it closes.
    If a long phrase has no reliable internal boundary, keep it intact so
    the editor can choose a break in context.
    """
    if type(max_chars) is not int or not 6 <= max_chars <= 40:
        raise ProductionError("字幕每条字数上限需为 6–40")
    lines = [line.strip() for line in str(text or "").splitlines() if line.strip()]
    cues: list[str] = []
    for line in lines:
        sentence: list[str] = []
        for clause in _clauses(line):
            pieces = _split_long(clause, max_chars, min_chars) if visible_length(clause) > max_chars else [clause]
            sentence.extend(pieces)
            if clause[-1] in "。！？!?…；;：:":
                cues.extend(_pack(sentence, max_chars))
                sentence = []
        if sentence:
            cues.extend(_pack(sentence, max_chars))
    # Never leave a tiny orphan behind when it can join its neighbour.
    merged: list[str] = []
    for cue in cues:
        if merged and visible_length(cue) < min_chars and visible_length(merged[-1]) + visible_length(cue) <= max_chars + 2:
            merged[-1] += cue
        else:
            merged.append(cue)
    return merged


def tidy_caption(text: str, punctuation: CaptionPunctuation = "spaced") -> str:
    """Apply the caption punctuation policy to one cue."""
    if punctuation not in PUNCTUATION_MODES:
        raise ProductionError(f"caption_punctuation 支持 {'、'.join(PUNCTUATION_MODES)}")
    lines = []
    for line in str(text or "").splitlines():
        line = line.strip().lstrip(_NO_LEADING + " 　")
        if punctuation == "keep":
            lines.append(line)
            continue
        removable = _PAUSE + (_TONE if punctuation == "strip" else "")
        # Decimal points, thousands separators and times belong to the spoken number.
        numeric = ".,:"
        pauses = "".join(ch for ch in removable if ch not in numeric)
        line = re.sub(rf"[{re.escape(pauses)}]+|(?<!\d)[.,:]|[.,:](?!\d)", " ", line)
        line = re.sub(r"[ 　]{2,}", " ", line).strip()
        # A tone mark hugs its clause even after a following pause became a space.
        line = re.sub(rf"\s+([{re.escape(_TONE)}])", r"\1", line)
        if line:
            lines.append(line)
    return "\n".join(line for line in lines if line)


def caption_cues(
    text: str, start: float, end: float, *, max_chars: int = 14,
    punctuation: CaptionPunctuation = "spaced",
) -> list[tuple[float, float, str]]:
    """Split ``text`` and spread the pieces over ``start``–``end`` by reading length."""
    pieces = [(piece, tidy_caption(piece, punctuation)) for piece in split_caption(text, max_chars=max_chars)]
    pieces = [(raw, shown) for raw, shown in pieces if shown]
    if not pieces or end <= start:
        return []
    weights = [max(1, visible_length(raw)) for raw, _ in pieces]
    total = sum(weights)
    span = end - start
    cursor = start
    cues = []
    for (_, shown), weight in zip(pieces, weights):
        stop = cursor + span * weight / total
        cues.append((cursor, stop, shown))
        cursor = stop
    return cues


# ---------------------------------------------------------------- presentation

CAPTION_MODES = ("single", "stack", "blocks", "words")



def _group(phrases: list[str], count: int) -> list[str]:
    """Merge adjacent phrases into ``count`` groups of similar length."""
    if count <= 1 or len(phrases) <= count:
        return phrases
    groups: list[str] = []
    index = 0
    while index < len(phrases):
        left_groups = count - len(groups)
        left_phrases = len(phrases) - index
        take = max(1, round(left_phrases / left_groups))
        groups.append(" ".join(phrases[index:index + take]))
        index += take
    return groups


def _read_chunks(line: str, count: int) -> list[str]:
    """Cut one caption line into ``count`` readable chunks, never mid-word.

    Captions keep a space where a pause mark was, so those spaces are the safe
    places to break. Only a line with no internal pause falls back to a
    function-word cut.
    """
    phrases = [part for part in line.split(" ") if part]
    if len(phrases) > 1:
        return _group(phrases, count)
    body = line.rstrip(_CLAUSE_END)
    if visible_length(body) <= count * 2:
        return [line]
    cuts = _cut_points(body)
    parts, begin = [], 0
    for index in range(1, count):
        ideal = round(len(body) * index / count)
        usable = [p for p in cuts if begin + 3 <= p <= len(body) - 3 and p > begin]
        if not usable:
            break
        cut = min(usable, key=lambda p: abs(p - ideal))
        parts.append(body[begin:cut])
        begin = cut
    parts.append(body[begin:] + line[len(body):])
    return [part.strip() for part in parts if part.strip()]


_SENTENCE_END = re.compile(r"[。！？!?]|(?<!\d)\.|\.(?!\d)")
_LINE_SPACES = re.compile(r"[^\S\n]+")
_PROTECTED_TEXT = re.compile(
    r"[A-Za-z]+(?:[._+\-][A-Za-z0-9]+|[0-9]+)*"
    r"|\d+(?:[.,:．，：]\d+)*(?:\s*(?:万亿元|亿元|万元|千元|元|%|％|公斤|小时|分钟|秒))?"
    r"|《[^》]+》|「[^」]+」|“[^”]+”"
)


def _readable_breaks(text: str, positions: Set[int]) -> dict[int, tuple[str, str]]:
    protected = [(match.start(), match.end()) for match in _PROTECTED_TEXT.finditer(text)]
    breaks = {}
    glued = ("因为", "如果", "虽然", "以及", "不能", "不得", "不超过", "不低于", "至少")
    for index in positions:
        if any(a < index < b for a, b in protected):
            continue
        first, second = text[:index].rstrip(), text[index:].lstrip()
        if (first and second and first[-1] not in "（(【[“‘《〈「『" and second[0] not in _NO_LEADING
                and not first.endswith(glued)):
            breaks[index] = first, second
    return breaks


def two_caption_lines(text: str, max_chars: int, *, word_boundaries: Set[int] | None = None,
                      spoken_pauses: Set[int] = frozenset()) -> tuple[str, str] | None:
    """Break one long sentence at an authored pause, a space, or an aligned word boundary."""
    text = text.strip()
    length = visible_length(text)
    if not max_chars < length <= 2 * (max_chars + 2) or _SENTENCE_END.search(text.rstrip(_NO_LEADING)):
        return None

    pauses = {match.end() for match in _BREAK.finditer(text)}
    spaces = {match.end() for match in _LINE_SPACES.finditer(text)}
    candidates = pauses | spaces if word_boundaries is None else word_boundaries
    choices = []
    for index, (first, second) in _readable_breaks(text, candidates).items():
        left, right = visible_length(first), visible_length(second)
        punctuation = index in pauses or first[-1] in _CLAUSE_END
        limit = max_chars + 2 if punctuation else max_chars
        if 3 <= left <= limit and 3 <= right <= limit:
            # Prefer a natural pause, then a balanced pair with the shorter line on top.
            rank = (not punctuation, index not in spoken_pauses, left > right, abs(left - right), index)
            choices.append((rank, (first, second)))
    return min(choices)[1] if choices else None


def aligned_caption_lines(text: str, max_chars: int, *, word_boundaries: Set[int],
                          spoken_pauses: Set[int]) -> list[str]:
    """Paginate an overlong timed cue using source-aligned breaks only."""
    breaks = _readable_breaks(text, word_boundaries)
    length = len(text)
    stops = sorted([*breaks, length])
    pages, begin = [], 0
    while begin < length:
        available = [at for at in stops if at > begin]
        if visible_length(text[begin:]) <= max_chars:
            pages.append(text[begin:])
            break
        fitting = [at for at in available if 3 <= visible_length(text[begin:at]) <= max_chars]
        punctuation = [at for at in available if max_chars // 2 <= visible_length(text[begin:at]) <= max_chars + 2
                       and at in breaks and breaks[at][0][-1] in _CLAUSE_END]
        natural = [at for at in fitting if at in spoken_pauses and visible_length(text[begin:at]) >= max_chars // 2]
        choices = punctuation or natural or fitting
        stop = max(choices) if choices else available[0]
        pages.append(text[begin:stop])
        begin = stop
    return pages


def wrap_timed_caption(text: str, max_chars: int, punctuation: CaptionPunctuation) -> str:
    """Keep a cue's times and render a deliberately authored two-line wrap."""
    lines = two_caption_lines(text, max_chars) if "\n" not in text else None
    return tidy_caption("\n".join(lines) if lines else text, punctuation)


def follows_caption_step(previous: str, current: str) -> bool:
    """Explicit consecutive list items can arrive in separate timed ASR cues."""
    ordinal = r"^第?([一二三四五六七八九十]|\d+)(?=[、,，.．：:）)\s]|点|项|步|是)"
    left, right = re.match(ordinal, previous), re.match(ordinal, current)
    if left and right:
        def index(mark: str) -> int:
            return int(mark) if mark.isdecimal() else "一二三四五六七八九十".index(mark) + 1
        return index(right[1]) == index(left[1]) + 1
    return bool(re.match(r"^(?:首先|先(?!生|天|前)|其次|然后|接着|再(?!见))", previous)
                and re.match(r"^(?:其次|然后|接着|再(?!见)|最后)", current))


_INLINE_LIST = re.compile(r"^[^，。！？、；：]*(?:包括|写清|附上|包含|填上)[^，。！？、；：]{1,5}(?:、[^，。！？、；：]{1,5})+[。！？]?$")


def point_passage(text: str) -> str | None:
    """Recognize explicit list or parallel structures as suggestions for the editor."""
    clauses = [s for s in re.split(r"[，。！？、；：,;!?\s]+", text) if s]
    if len(clauses) < 3 or _INLINE_LIST.fullmatch(text):
        return None
    if text.count("、") >= 2 or len(set(re.findall(r"第[一二三四五六七八九十\d]+", text))) >= 3:
        return "列举"
    if all(any(s.startswith(prefix) for s in clauses) for prefix in ("首先", "其次", "最后")):
        return "步骤"
    for first, second, third in zip(clauses, clauses[1:], clauses[2:]):
        if parallel_clauses((first, second, third)):
            return "排比"
    return None


def parallel_clauses(parts: tuple[str, str, str]) -> bool:
    first, second, third = parts
    return min(map(visible_length, parts)) >= 3 and (
        first[:2] == second[:2] == third[:2] or
        first[0] == second[0] == third[0] and first[0] in "要看让把从为用懂学会选")


def semantic_caption_runs(text: str, max_chars: int) -> list[list[str]]:
    """Group only authored clauses or explicit list/step markers, before stripping punctuation."""
    runs: list[list[str]] = []
    sentence: list[str] = []

    def flush() -> None:
        if not sentence:
            return
        lengths = [visible_length(part) for part in sentence]
        parts = [part.strip().rstrip(_CLAUSE_END) for part in sentence]
        if len(parts) == 4 and parallel_clauses(tuple(parts[1:])) and compact_caption_points(parts[1:]):
            runs.extend([[sentence[0]], sentence[1:]])
            sentence.clear()
            return
        # A lead-in can share the first ASR clause with item one. Preserve
        # every spoken character and let the source clocks decide the reveals.
        if len(parts) == 3 and parts[1] and parts[2] and parts[1][0] == parts[2][0]:
            head = parts[1][0]
            pivot = parts[0].rfind(head)
            items = [sentence[0][pivot:], *sentence[1:]]
            if pivot >= 2 and parallel_clauses(tuple(items)) and compact_caption_points(items):
                runs.extend([[sentence[0][:pivot]], items])
                sentence.clear()
                return
        fillers = {"其实", "但是", "如果", "因为", "所以", "比如", "也就是说", "换句话说"}
        incomplete = ("不能", "不得", "不超过", "不低于", "不高于", "至少", "包括", "以及", "对于", "的", "和", "与")
        enumeration = any("、" in p for p in sentence)
        progression = all(follows_caption_step(a, b) for a, b in zip(sentence, sentence[1:]))
        # A time/place lead-in followed by a comma still belongs to the same statement.
        framing = re.fullmatch(r"(?:今天|昨天|明天|当天|本周|上周|这天)(?:上午|下午|早上|晚上|中午)?|"
                               r"(?:在|从).{1,12}(?:之前|之后|的时候|期间|来看|来说)", parts[0])
        clauses = not framing and min(lengths) >= 4 and sum(lengths) >= 12
        inline = sum(lengths) <= max_chars and _INLINE_LIST.fullmatch("".join(sentence))
        eligible = (len(parts) >= 2 and max(lengths) <= 2 * max_chars and min(lengths) >= 1
                    and not any(p in fillers or p.endswith(incomplete) for p in parts[:-1])
                    and not inline and (enumeration or progression or clauses))
        if eligible:
            per_page = 3 if enumeration or progression or point_passage("".join(sentence)) else 2
            pos = 0
            while pos < len(sentence):
                count = 2 if len(sentence) - pos == 4 else per_page
                runs.append(sentence[pos:pos + count])
                pos += count
        else:
            runs.append(["".join(sentence)])
        sentence.clear()

    start = 0
    for mark in _BREAK.finditer(text):
        # Keep punctuation following a short enumeration marker with its item.
        if re.fullmatch(r"\s*(?:第?[一二三四五六七八九十]+|\d+)", text[start:mark.start()]) and mark[0] in ("、", ".", "，"):
            continue
        part = text[start:mark.end()].strip()
        if part:
            sentence.append(part)
        start = mark.end()
        if any(ch in "。！？!?；;：:.\n" for ch in mark[0]):
            # Consecutive explicit steps can span sentence punctuation.
            if not (sentence and follows_caption_step(sentence[-1], text[start:].lstrip())):
                flush()
    if tail := text[start:].strip():
        sentence.append(tail)
    flush()
    # Oral parallelism can span short sentences, including ASR-inserted full stops.
    pages = []
    pos = 0
    while pos < len(runs):
        triple = runs[pos:pos + 3]
        if len(triple) == 3 and all(len(run) == 1 for run in triple):
            parts = tuple(run[0] for run in triple)
            if compact_caption_points(parts) and parallel_clauses(parts):
                pages.append(list(parts))
                pos += 3
                continue
        pages.append(runs[pos])
        pos += 1
    return pages


def caption_word_times(rows: list[dict[str, Any]], fps: int) -> list[list[tuple[float, int]] | None]:
    return [None if row.get("word_reveals") is None else [(at / fps, length) for at, length in row["word_reveals"]]
            for row in rows]


def caption_entities(
    cues: list[tuple[float, float, str]], *, mode: str = "single", groups: list[int | None] | None = None,
    word_reveals: list[list[tuple[float, int]] | None] | None = None,
) -> list[dict[str, Any]]:
    """A multi-caption group owns its slots from the first reveal until the group ends."""
    if mode not in CAPTION_MODES:
        raise ProductionError(f"caption_mode 支持 {'、'.join(CAPTION_MODES)}")
    groups = groups if groups is not None else [None] * len(cues)
    if len(groups) != len(cues):
        raise ProductionError("字幕分组与时码数目不符")
    word_reveals = word_reveals if word_reveals is not None else [None] * len(cues)
    if len(word_reveals) != len(cues):
        raise ProductionError("逐词字幕与字幕条数不符")
    entities = []
    pos = 0
    while pos < len(cues):
        start, end, text = cues[pos]
        stop = pos + 1
        if mode in ("stack", "blocks") and groups[pos] is not None:
            while stop < len(cues) and groups[stop] == groups[pos]:
                stop += 1
        if stop - pos > 1:
            siblings = [c[2] for c in cues[pos:stop]]
            for slot, (at, cue_end, phrase) in enumerate(cues[pos:stop]):
                entities.append({"start": at, "end": cues[stop - 1][1], "text": phrase, "slot": slot,
                                 "siblings": siblings, "group_start": start, "cue_end": cue_end, "anim": mode})
        elif mode == "words" and (reveals := word_reveals[pos]):
            reveals = [(at, length) for at, length in reveals if start <= at < end]
            if len(reveals) > 1 and reveals[0][0] == start and reveals[-1][1] == len(text):
                ends = [at for at, _ in reveals[1:]] + [end]
                for (at, length), last in zip(reveals, ends, strict=True):
                    entities.append({"start": at, "end": last, "text": text[:length], "anim": "words",
                                     "revealed_line": text, "group_start": start, "group_end": end})
            else:
                entities.append({"start": start, "end": end, "text": text, "anim": "single"})
        elif mode == "words" and word_reveals[pos] is None:
            chunks = _read_chunks(text, 3)
            span = (end - start) / len(chunks)
            for i in range(len(chunks)):
                entities.append({"start": start + i * span, "end": start + (i + 1) * span,
                                 "text": " ".join(chunks[:i + 1]), "anim": "words"})
        else:
            entities.append({"start": start, "end": end, "text": text, "anim": "single"})
        pos = stop
    return entities


def emphasis_ranges(text: str, terms: list[str] | None, *, siblings=(), slot: int = 0,
                    presentation: str = "auto") -> list[tuple[int, int]]:
    """Keep authored emphasis across a group, with a default accent for compact lists."""
    terms = terms or []
    ranges = [m.span() for term in terms if term for m in re.finditer(re.escape(term), text)]
    if ranges or not 2 <= len(siblings) <= 3 or not compact_caption_points(siblings):
        return ranges
    if any(term and term in phrase for phrase in siblings for term in terms):
        return []  # Another item already carries the editor's chosen emphasis.
    points = [phrase.strip().rstrip(_CLAUSE_END).rstrip() for phrase in siblings]
    for verb in ("确认", "关注", "检查", "核对", "比较", "懂", "看", "选"):
        if all(p.startswith(verb) and visible_length(p[len(verb):]) >= 2 for p in points):
            start = text.index(points[slot])
            return [(start + len(verb), start + len(points[slot]))]
    accent_slot = slot > 0 if presentation in ("wings", "staggered", "rise_stack") else slot == len(points) - 1
    if accent_slot and points[slot]:
        start = text.index(points[slot])
        return [(start, start + len(points[slot]))]
    return []
