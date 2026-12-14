"""Check native text-box capacity before laying out timed caption entities."""
import math
import re

from .caption_placement import _caption_widths
from .caption_text import _readable_breaks, caption_entities, caption_word_times, visible_length


# A sentence-timed SRT can still have a grammatical boundary without a word clock.
# Keep interrogatives together and prefer the beginning of their verb phrase.
_PHRASE_START = re.compile(r"(?:需要|要)?解决|是什么|是哪一|有哪些|有多少|为什么|怎么样|如何|但是|而且|因此|所以|然后|接下来")
_STATIC_BREAK = re.compile(r"(?<=就是)|(?<=关键是)|(?<=原因是)|已经|也想|也需要|也要|才适合|可以考虑|能不能")


def line_metrics(text, em, limit, serif=False, spacing=0):
    lines = text.split("\n")
    lengths = [w + max(0, len(line) - 1) * spacing * em
               for line, w in zip(lines, _caption_widths(tuple(lines), em, serif))]
    boundaries = []
    for n, (line, length) in enumerate(zip(lines, lengths), 1):
        if length <= limit:
            continue
        lo, hi = 0, len(line)
        while hi - lo > 1:
            mid = (lo + hi) // 2
            advance, = _caption_widths((line[:mid],), em, serif)
            if advance + (mid - 1) * spacing * em <= limit:
                lo = mid
            else:
                hi = mid
        boundaries.append({"authored_line": n, "before": line[max(0, lo - 8):lo], "after": line[lo:lo + 8]})
    return {"authored_lines": lines, "estimated_line_count": sum(max(1, math.ceil(w / limit)) for w in lengths),
            "estimated_first_breaks": boundaries,
            "estimated_overflow": any(w > limit for w in lengths), "box_width_px": round(limit, 1),
            "estimated_line_widths_px": [round(w, 1) for w in lengths]}


def fit_caption_rows(rows, *, width, height, size, serif, windows=(), multi=True, terms=()):
    fitted, review = [], []
    replaced_groups = set()
    em = size * min(width, height) / 144
    for row in rows:
        text = row["text"]
        panels = [rect[2] for a, b, rect in windows if a < row["end_frame"] and row["start_frame"] < b]
        limit = .9 * min([width, *panels])
        metrics = line_metrics(text, em, limit, serif)
        if not metrics["estimated_overflow"]:
            fitted.append(row)
            continue
        times = row.get("_wrap_onsets") or row.get("wrap_onsets", {})
        pauses = {m.end() for m in re.finditer(r"[\s，。！？、；：,;!?]+", text)}
        phrases = {m.start() for m in _PHRASE_START.finditer(text)}
        if not multi and not (pauses or times or phrases):
            # A line break on a static page introduces no new speech time.
            phrases.update(m.start() for m in _STATIC_BREAK.finditer(text))
        candidates = _readable_breaks(text, pauses | set(times) | phrases)
        protected = [m.span() for term in terms if term for m in re.finditer(re.escape(term), text)]
        choices = []
        for i, pair in candidates.items():
            if "\n" in text or any(a < i < b for a, b in protected):
                continue
            left, right = _caption_widths(pair, em, serif)
            if min(map(visible_length, pair)) >= 2 and max(left, right) <= limit * .98:
                choices.append(((i not in times, i not in pauses, left > right, abs(left - right), i), i, pair))
        status = "needs_phrasing"
        if choices and "word_reveals" not in row:
            if "caption_group" in row:
                replaced_groups.add(row["caption_group"])
            _, i, (first, second) = min(choices)
            if multi and i in times:
                boundary = times[i]
                for phrase, start, end in ((first, row["start_frame"], boundary), (second, boundary, row["end_frame"])):
                    piece = {**row, "text": phrase, "start_frame": start, "end_frame": end,
                             "caption_group": row["start_frame"], "_stack_wrap": True}
                    if "highlights" in piece:
                        piece["highlights"] = [term for term in piece["highlights"] if term in phrase]
                    fitted.append(piece)
                status = "timed_stack"
            else:
                fitted.append({**row, "text": first + "\n" + second})
                status = "explicit_lines"
        else:
            fitted.append(row)
        review.append({"start_frame": row["start_frame"], "end_frame": row["end_frame"], "text": text,
                       **metrics, "status": status, **({"lines": [first, second]} if status != "needs_phrasing" else {})})
    # Repaired dialogue owns its own page; an adjacent list item cannot share
    # a slot with either half of the newly split sentence.
    if replaced_groups:
        fitted = [{k: v for k, v in row.items() if k != "caption_group"}
                  if row.get("caption_group") in replaced_groups and not row.get("_stack_wrap") else row for row in fitted]
    return fitted, review


def fitted_caption_entities(rows, fps, mode):
    forced = {row["caption_group"] / fps for row in rows if row.get("_stack_wrap")}
    entities = caption_entities(
        [(c["start_frame"] / fps, c["end_frame"] / fps, c["text"]) for c in rows],
        mode="stack" if forced and mode == "single" else mode,
        groups=[c.get("caption_group") for c in rows], word_reveals=caption_word_times(rows, fps),
    )
    for entity in entities:
        if entity.get("group_start") in forced:
            entity["_stack_wrap"] = True
    return entities


def draft_line_layout(canvas, material, body):
    width, height = canvas.get("width"), canvas.get("height")
    fraction = material.get("line_max_width")
    sizes = [s.get("size") for s in body.get("styles", []) if isinstance(s, dict) and isinstance(s.get("size"), (float, int))]
    if not all(isinstance(v, (float, int)) and v > 0 for v in (width, height, fraction)) or not sizes or material.get("typesetting"):
        return {}
    metrics = line_metrics(body.get("text", ""), max(sizes) * min(width, height) / 144,
                           width * fraction, spacing=material.get("letter_spacing") or 0)
    auto = material.get("type") == "subtitle" or bool(material.get("force_apply_line_max_width"))
    if not auto:
        metrics["estimated_line_count"] = len(metrics["authored_lines"])
        metrics["estimated_first_breaks"] = []
    return {"line_layout": {**metrics, "native_auto_wrap": auto,
                            "native_wrap_risk": auto and metrics["estimated_overflow"]}}
