"""Conservative handling of spoken numbered instructions. Never count recordings as steps."""
from __future__ import annotations

import re

from .series_decision import _runs
from .series_recipes import Fact, SeriesFacts


_NUMBERS = "零一二三四五六"
_STEP = re.compile(r"^第([一二三四五六1-6])步(?!骤)")
_COUNT = re.compile(r"(?<![第零一二三四五六七八九十百两0-9])([两二三四五六2-6])(?:个步骤|步)(?!骤)")
_RESULT = re.compile(r"^(?:这样|这时|现在|至此|到这里|做完这[两二三四五六2-6]步|完成后|最后的结果)")
_SCREEN = re.compile(r"屏幕|按钮|图标|点击|双击|菜单|如图|看这里|看演示|看我操作|点这里")
_QUALIFIER = re.compile(r"假如|如果|除非|否则|未必|不一定|不建议|但[是，,]|前提|例外|[?？]")


def _number(value):
    return int(value) if value.isdigit() else _NUMBERS.index(value.replace("两", "二"))


def numbered_steps(clips):
    steps = [c for c in clips if c.role == "step"]
    if not 2 <= len(steps) <= 6 or any(c.role == "operation" for c in clips):
        return 0
    for index, step in enumerate(steps, 1):
        match = _STEP.match(step.cues[0]["text"].strip())
        if (not match or _number(match[1]) != index or step.frames < 45
                or any(_STEP.match(c["text"].strip()) for c in step.cues[1:])):
            return 0
    return len(steps)


def mark_steps(plans, total, timeline=None):
    """Use one treatment throughout. A held illustration or a protected splice takes precedence."""
    steps = [p for p in plans if p["role"] == "step"]
    if not total or len(steps) != total:
        return False
    onsets = {row["scene"]: row["speech_frame"] for row in (timeline or ()) if "speech_frame" in row}
    hold = min(36, plans[-1]["frames"][1]//(4*total))
    placements = []
    for n, plan in enumerate(steps, 1):
        first, last = plan["frames"]
        at = max(first, onsets.get(plan.get("take"), first))
        end = min(last-6, at+hold)
        if (plan["join"] == "continue" or end-at < 24 or plan.get("subtopics")
                or plan["tags"] or any(s["frames"][0] < end+6 for s in plan.get("illustrations", []))):
            return False
        placements.append({"kind": "item", "numbered_step": True, "text": f"{n:02}  /  {total:02}",
                           "at": at, "end": end})
    for plan, tag in zip(steps, placements, strict=True):
        plan["tags"].append(tag)
    return True


def tutorial_candidate(rows, subject):
    """One unbroken take with an explicit promise, all numbered steps and a stated result."""
    groups = _runs(rows)
    if len(groups) != 1 or not 4 <= len(rows) <= 32 or rows[0][1] != 1:
        return None
    lines = [c["text"].strip() for _, _, c in rows]
    declared = _COUNT.search(lines[0])
    if (not declared or subject not in lines[0] or _QUALIFIER.search(lines[0]) or _SCREEN.search("".join(lines))
            or re.search(r"下一期|关注|点赞|订阅|私信|转发|链接", "".join(lines))):
        return None
    total = _number(declared[1])
    numbers = [(i, _number(match[1])) for i, text in enumerate(lines) if (match := _STEP.match(text))]
    if [n for _, n in numbers] != list(range(1, total+1)) or numbers[0][0] != 1:
        return None
    end = [i for i in range(numbers[-1][0]+1, len(rows)) if _RESULT.search(lines[i])]
    if (len(end) != 1 or _QUALIFIER.search("".join(lines[end[0]:]))
            or not re.search(r"完成|做好|成功|得到|看到|可以|就能|就有|已经", "".join(lines[end[0]:]))):
        return None
    bounds = [0, *(i for i, _ in numbers), end[0], len(rows)]
    facts = []
    for i, (a, b) in enumerate(zip(bounds, bounds[1:]), 1):
        role = "claim" if a == 0 else "result" if b == len(rows) else "step"
        if role == "step" and (len("".join(lines[a:b]).strip("。，, ")) < 6
                               or rows[b-1][2]["end_ms"] - rows[a][2]["start_ms"] < 1500):
            return None
        facts.append(Fact(role=role, source_id=rows[a][0], first=rows[a][1], last=rows[b-1][1], topic=i))
    return SeriesFacts(content_type="tutorial", facts=facts).model_dump(exclude_defaults=True)
