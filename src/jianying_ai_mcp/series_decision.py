"""Find optional, checkable source ranges for a recorded A-or-B discussion."""
from __future__ import annotations

from collections import defaultdict
import re

from .series_recipes import Fact, SeriesFacts


def cue_terms(role: str, lines: list[str]) -> list[str]:
    """Only literal options and unqualified paired actions can become labels."""
    if role == "question" and len(lines) <= 2:
        question = re.fullmatch(
            r"([\u4e00-\u9fff]{2,4}?)(?:应该|到底|该|是|要|选|得){1,3}"
            r"([\u4e00-\u9fff]{2,4})[，,]?还是(?:应该|该|要|选)?([\u4e00-\u9fff]{2,4}?)[呢吗]?[?？]?",
            "".join(lines),
        )
        if question and len(set(question.groups())) == 3 and not re.search(
                r"不|没|只有|如果|无|除非|或者|才|别|未", question[0]):
            return list(question.groups())
    if role == "claim" and 2 <= len(lines) <= 4:
        a, b = [t.rstrip("，,。；;") for t in lines[:2]]
        left = re.split(r"[，,:：是由]", a)[-1]
        if (not re.search("不|未|别|无|没|避免|如果|除非|只有|可能|或|才|[？?]", a+b)
                and left != b and all(re.fullmatch(
                    r"[\u4e00-\u9fff]{1,3}[做定管用看选抓分给配留找带靠][\u4e00-\u9fff]{1,3}", t
                ) and len(t) <= 6 for t in [left, b])):
            return [left, b]
    return []


def setting_term(line: str) -> str:
    """A concrete circumstance, including one after a short introductory clause."""
    m = re.search(r"(?:^|[，,])([\u4e00-\u9fff]{2,6})的时候", line.strip())
    if not m or re.search(r"不|未|没|别|无|如果|避免|并非|[?？]", line[:m.end()]) or re.search("[?？]", line):
        return ""
    return m[1]


def _runs(rows):
    """Do not suggest a cut across a discarded cue, retake, or another recording."""
    runs = []
    for sid, n, cue in rows:
        if (not runs or sid != runs[-1][-1][0] or n != runs[-1][-1][1]+1
                or not 0 <= cue["start_ms"] - runs[-1][-1][2]["end_ms"] <= 1400):
            runs.append([])
        runs[-1].append((sid, n, cue))
    return runs


def _protected_edges(runs):
    """Keep a premise and its conclusion together, even across a long pause in one take."""
    edges = set()
    for group in runs:
        for sid, n, cue in group:
            line = cue["text"].strip()
            if re.match(r"(?:(?:但是?|不过|注意)[，,]?)?(?:如果|假如|只有|只要|一旦|除非|前提是|仅当)", line):
                edges.add((sid, n))
            if re.match(r"但|不过|前提|除非|否则|然而|仅限|只限|例外|条件是|只有", line):
                edges.add((sid, n-1))
    return edges


def _make(role, group, *breaks):
    return Fact(role=role, source_id=group[0][0], first=group[0][1], last=group[-1][1],
                topic=("question", "claim", "evidence", "condition").index(role)+1,
                subtopics=[group[i][1] for i in breaks if i])


def _word(option):
    if len(option) >= 3:
        return re.sub("^(?:自己|自行|找|请|用|选|做)", "", option)
    return option


def _has_consequence(lines, setting):
    result = "".join(lines).split(setting+"的时候")[-1].strip("，,。！!. ")
    return len(result) >= 3 and not re.search(
        r"(?:需要|只用|可以|就能|才能|必须|应该|要把|因为|或者|而且)$", result)


def _proof(lines, start, option):
    """Require the named advantage, two different situations and their consequences."""
    if not re.search(re.escape(option) + r".{0,5}(?:优势|好处|优点|适合|方便|省钱)", lines[start]):
        return
    marks = [(j, t) for j in range(start, min(len(lines), start+6)) if (t := setting_term(lines[j]))]
    if len(marks) != 2:
        return
    (a, left), (b, right) = marks
    if a == start or left in right or right in left:
        return
    last = b
    if len(lines[b].split(right + "的时候")[-1].strip("，,。")) < 3:
        if b+1 == len(lines):
            return
        last += 1
    if (not _has_consequence(lines[a:b], left) or not _has_consequence(lines[b:last+1], right)
            or lines[last].endswith(("，", ",", "、", "：", ":"))
            or any(re.search(r"^(?:但|不过|除非|前提|第[一二三])|[?？]", s) for s in lines[start:last+1])):
        return
    yield a, b, last, left, right


def _complete_result(text: str) -> bool:
    """ASR often omits all punctuation. Only admit an explicit, closed result clause then."""
    if text.endswith(("。", "！", "!", ".")):
        return True
    return (bool(re.fullmatch(
        r"(?:这样|那样|这么|因此|所以)[\u4e00-\u9fff]{0,10}(?:会更|更|很|就能|就可以)[\u4e00-\u9fff]{1,5}",
        text))
        and not re.search(r"不|没|未|但|除非|否则|如果|只有|可能|[的而和或与就更才很会能也要]$", text))


def _limit(lines, i, option):
    """Keep a follow-up question, its prerequisites and the resulting action together."""
    if (not re.fullmatch(r"(?:那|那么)?(?:什么时候|何时|什么情况)[\u4e00-\u9fff]+(?:[?？]|呢)", lines[i])
            or option not in lines[i] or not re.match("如果|当|只要|假如|一旦", lines[i+1])):
        return
    for j in range(i+1, min(len(lines), i+7)):
        if re.search(r"[？?]|^第[一二三]|^(?:但|否则|除非|不过)", lines[j]):
            return
        if option in lines[j] and re.search(r"(?:那?就|可以|适合|建议|应该)", lines[j]):
            end = j
            # An audible second predicate may sit on its own cue. Keep both
            # halves only when a complete result follows immediately.
            if (j+2 < len(lines) and not lines[j].endswith(("。", "！", "!", "."))
                    and re.fullmatch(r"(?:也|还|又|并且|而且)[\u4e00-\u9fff]{2,15}[，,]?", lines[j+1])
                    and not re.search("不|未|没|但|如果|除非|否则", lines[j+1])
                    and re.match(r"那样|这样|因此|所以", lines[j+2]) and _complete_result(lines[j+2])):
                end += 2
            elif j+1 < len(lines) and re.match(r"(?:那样|这样|因此|所以)", lines[j+1]):
                end += 1
            if not _complete_result(lines[end]):
                return
            yield j, end
            return


def decision_candidate(rows, subject: str):
    """High-precision aid, never an edit instruction. Ambiguity leaves the normal form blank."""
    runs = _runs(rows)
    protected = _protected_edges(runs)

    def in_scope(group, start, end):
        sid = group[0][0]
        return (sid, group[start][1]-1) not in protected and (sid, group[end][1]) not in protected

    pools, questions = [], {}
    for group in runs:
        lines = [cue["text"].strip() for _, _, cue in group]
        pools.append((group, lines))
        for i, line in enumerate(lines):
            for length in (1, 2):
                if i+length > len(lines):
                    break
                sample = lines[i:i+length]
                terms = cue_terms("question", sample)
                if (terms and subject in "".join(sample) and len("".join(terms)) <= 10
                        and in_scope(group, i, i+length-1)):
                    questions.setdefault(tuple(terms), _make("question", group[i:i+length]))
    if len(questions) != 1:
        return
    (_, first, second), question = next(iter(questions.items()))
    focus, other = _word(first), _word(second)
    if len(focus) < 2 or not other or focus == other:
        return
    # Independent repetitions reduce the risk of presenting a misheard one-liner as the rule.
    claims, examples, limits = defaultdict(dict), [], []
    witnesses = defaultdict(set)
    counts = defaultdict(set)
    for group, lines in pools:
        sid = group[0][0]
        for i, line in enumerate(lines):
            if term := setting_term(line):
                counts[term].add(sid)
            if i+2 < len(lines):
                pair = cue_terms("claim", lines[i:i+2])
                tail = lines[i+2]
                if (pair and focus in "".join(pair) and re.match("这样|这么|因此|所以", tail)
                        and not re.search(r"不|没|未|但|除非|否则|如果|[?？]", tail)
                        and _complete_result(tail.rstrip("，,"))
                        and in_scope(group, i, i+2)):
                    # A comma-ended repetition supports matching words in
                    # another take but cannot close the cut itself.
                    witnesses[tuple(pair)].add(sid)
                    if not _complete_result(tail):
                        continue
                    # Keep the complete take with room for the native cut. An
                    # adjacent ASR segment can end on the first syllable.
                    lead = group[i][2]["start_ms"] - (group[i-1][2]["end_ms"] if i else 0)
                    room = group[i+3][2]["start_ms"] - group[i+2][2]["end_ms"] if i+3 < len(group) else 0
                    summary = group[i+2][2]["end_ms"] - group[i+2][2]["start_ms"]
                    rank = min(lead, room, 300), min(summary, 2000)
                    claims[tuple(pair)].setdefault(sid, (rank, _make("claim", group[i:i+3])))
            for a, b, end, left, right in _proof(lines, i, focus):
                if in_scope(group, i, end):
                    examples.append((left, right, lines[end], _make("evidence", group[i:end+1], a-i, b-i)))
            if i+1 < len(lines):
                for action, end in _limit(lines, i, other):
                    if in_scope(group, i, end):
                        limits.append((end > action, _make("condition", group[i:end+1], 1, action-i)
                                       if action > i+1 else _make("condition", group[i:end+1], 1)))
    repeated = [group for pair, group in claims.items() if len(witnesses[pair]) >= 2]
    if len(repeated) != 1 or not examples or not limits:
        return
    claim = max(repeated[0].values(), key=lambda entry: entry[0])[1]
    # Use supporting contexts elsewhere in this batch only. Never rewrite the selected speech.
    contexts = [line for _, lines in pools for line in lines if "的时候" not in line]
    supported = {t for t in counts if any(t in line for line in contexts)}
    def score(item):
        left, right, last, _ = item
        return (int(left in supported)+int(right in supported), last.endswith(("。", "！", "!", ".")),
                min(len(counts[left]), len(counts[right])))
    proof = max(examples, key=score)[-1]
    condition = max(limits, key=lambda entry: entry[0])[1]
    facts = [question, claim, proof, condition]
    selected = {(f.source_id, n) for f in facts for n in range(f.first, f.last+1)}
    if len(selected) != sum(f.last-f.first+1 for f in facts):
        return
    return SeriesFacts(content_type="decision", facts=facts).model_dump(exclude_defaults=True)


def decision_review(scenes, timeline, flags):
    """Locate screen cues for the editor. No timestamp proves the viewer understood a claim."""
    windows = []
    for scene, row in zip(scenes, timeline):
        role = row["role"]
        if role not in {"question", "claim", "evidence", "condition"} or not scene["caption_cues"]:
            continue
        cues = scene["caption_cues"]
        start = scene["at"]
        item = {"role": role, "scene": scene["scene"], "source_id": row["source_id"],
                "start_s": round(start+cues[0]["at"], 3), "end_s": round(start+cues[-1]["end"], 3)}
        if "first" in row:
            item["source_cues"] = [row["first"], row["last"]]
        lines = ["".join(c["text"].split()) for c in cues]
        if role == "claim":
            text = "".join(lines)
            if (re.search("没有标准答案|没有标准的答案|看情况|什么样的阶段|因人而异", text)
                    and not re.search("如果|只要|否则|建议|适合|优先|可以|应当", text)):
                flags.append("判断可能只说看情况，复核本批是否有能直接执行的原话")
        if role == "condition":
            # Leave the full condition in the window. This mark only helps
            # seek to the pivot during review and never cuts the premise.
            for line, cue in zip(lines, cues):
                if re.match(r"^(?:那?就|才可以|更适合|建议|应该|可以考虑)", line):
                    item["action_cue_s"] = round(start+cue["at"], 3)
                    break
        windows.append(item)
    if any(w["role"] == "question" for w in windows) and not any(w["role"] == "condition" for w in windows):
        flags.append("未单列另一种选择的适用条件，复核判断或例子里是否已经回答两边")
    return windows
