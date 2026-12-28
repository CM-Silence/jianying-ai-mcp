"""Local checks before an expensive draft render. Never infer a fact from pixel statistics."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile

import cv2
import numpy as np

from .screen_designs import crop, fit
from .portrait_focus import _pipe
from .screen_director import FPS, Fact, compatible
from .screen_local_ocr import confirms
from .screen_locator import boxes, dark_details, highlight_position, ocr_panel, recognized, risk
from .screen_render import _frames, compose_frame


def _save(path, image):
    options = [cv2.IMWRITE_PNG_COMPRESSION, 2] if path.suffix == ".png" else [cv2.IMWRITE_JPEG_QUALITY, 92]
    ok, encoded = cv2.imencode(path.suffix, image, options)
    if not ok:
        raise ValueError("无法写入本地校验图")
    path.write_bytes(encoded.tobytes())
    return str(path)


def ruler(path, target):
    """Mark normalized coordinates outside the image. No guides burnt into the cut."""
    frame = cv2.imdecode(np.frombuffer(Path(path).read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    h, w = frame.shape[:2]
    edge = 30
    image = cv2.copyMakeBorder(frame, edge, edge, edge, edge, cv2.BORDER_CONSTANT, value=(25, 21, 16))
    for pct in range(0, 101, 5):
        x, y = edge+round((w-1)*pct/100), edge+round((h-1)*pct/100)
        color = (189, 244, 142) if pct % 10 == 0 else (168, 156, 147)
        for i, j in ((x-9, 18), (x-9, edge+h+21), (2, y+4), (edge+w+2, y+4)):
            cv2.putText(image, str(pct), (i, j), cv2.FONT_HERSHEY_SIMPLEX, .42, color, 1, cv2.LINE_AA)
        for s in (0, 1):
            a, b = edge+(h-1)*s, edge+(w-1)*s
            cv2.line(image, (x, a), (x, a+6*(2*s-1)), color, 1)
            cv2.line(image, (b, y), (b+6*(2*s-1), y), color, 1)
    return _save(target, image)


def _preview_tile(source, text, focus=None):
    tile = np.full((278, 448, 3), (23, 17, 13), np.uint8)
    w, h = fit(source, 444, 246)
    x, y = (448-w)//2, (250-h)//2
    tile[y:y+h, x:x+w] = cv2.resize(source, (w, h), interpolation=cv2.INTER_AREA)
    if focus:
        a, b, u, v = focus
        cv2.rectangle(tile, (x+round(a*w), y+round(b*h)), (x+round((a+u)*w)-1, y+round((b+v)*h)-1),
                      (128, 254, 119), 1, cv2.LINE_AA)
    cv2.putText(tile, text, (11, 270), cv2.FONT_HERSHEY_DUPLEX, .53, (191, 225, 225), 1, cv2.LINE_AA)
    return tile


def _flat(detail):
    # Don't equate darkness with blank. Detect almost uniform areas including the two
    # common failure cases of cropping an empty canvas and missed result columns.
    sample = cv2.resize(detail, (128, 72), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(sample, cv2.COLOR_BGR2GRAY)
    return bool(np.std(gray) < 3.5 or np.ptp(np.percentile(gray, (1, 99))) < 7)


def _guard_scroll(row, frames, plan):
    """Keep a short, stable result readable if the user starts scrolling away.

    Only the first half of a tightly framed silent result may become a hold.
    Do not touch moving demos, controls, reference audio or game evidence.
    """
    f = Fact.model_validate(row["fact"])
    if (plan["genre"] != "software" or plan["original_audio"] or f.still or not f.focus
            or f.role not in ("result", "compare") or len(frames) != 3 or row["source_frames"] > FPS*6):
        return
    rect = f.local_focus()
    if rect[2]*rect[3] < .65:
        return
    tiny = [cv2.resize(crop(img, rect), (192, 108), interpolation=cv2.INTER_AREA) for img in frames]
    early, late = (cv2.absdiff(a, b) for a, b in zip(tiny, tiny[1:]))
    if np.mean(early) < 1.5 and np.mean(late > 32) > .18 and not _flat(tiny[1]):
        row["hold_at"] = row["source_frames"]//2
        row["reason"] += " · 结果稳定后画面移出，保留中帧"
        plan["warnings"].append(f"第 {row['index']} 段后半有明显变化，已保留稳定结果。请复核源片末尾，"
                                "若需展示滚动过程请将移动部分单列为 action")


def _bright_direction(text):
    if not re.search(r"[亮白红光蓝绿黄小]点|光斑|亮斑", text):
        return None
    target = re.findall(r"[左右][上下]?(?=角|方|侧|边|面)", text)
    return target[0] if len(target) == 1 else None


def _check_placement(fact, sample):
    """Return a direction conflict and whether a claimed bright detail went undetected."""
    text = fact.line or fact.line_tail
    target = _bright_direction(text)
    if not target:
        return None, False
    x, y, u, v = fact.local_focus()
    detected = False
    for mark in dark_details(sample):
        a, b, w, h = mark
        if not (x <= a+w/2 <= x+u and y <= b+h/2 <= y+v):
            continue
        detected = True
        if len(target) != 2:
            break
        measured = highlight_position(sample, mark)
        if not measured:
            continue
        opposite = dict(zip("左右上下", "右左下上"))
        if any(opposite[ch] in measured["placement"] for ch in target):
            return (f"旁白说「{target}」，亮点在候选矩形的{measured['placement']}侧。请复查参照物、"
                    "dark_candidates 的 placement 及前后动作，不能凭亮点猜测对象"), False
    return None, not detected


def _check(row, samples, genre):
    fact = Fact.model_validate(row["fact"])
    warnings, blockers = [], []
    idx = row["index"]
    if genre == "horror":
        if fact.role == "clue" and not fact.focus:
            warnings.append(f"第 {idx} 段线索没有 focus，请在原图定位，避免观众错过暗处细节")
        if fact.role == "clue" and fact.focus and not fact.sound and not fact.surprise:
            position, missing = _check_placement(fact, samples[0])
            if position:
                blockers.append(f"第 {idx} 段{position}")
            details = [crop(frame, fact.local_focus()) for frame in samples]
            dim = [np.max(cv2.cvtColor(d, cv2.COLOR_BGR2GRAY)) < 54 for d in details]
            if all(dim):
                warnings.append(f"第 {idx} 段线索取样中没有明显亮点。核对 dark_candidates 与前后动作，"
                                "特别检查是否在事件之后才定格")
            elif fact.still and missing:
                warnings.append(f"第 {idx} 段定格起点 {fact.start:g} 秒的焦点内未检出所述亮点。"
                                "即使画面明亮也可能是遮挡。逐帧核对 candidate_sheets 对应局部和起始帧，"
                                "勿用相邻时刻代替实际可见的一帧")
            elif dim[-1] and not fact.still:
                note = (f"第 {idx} 段的局部亮点在末尾取样中消失。回看原片确认时码和位置，"
                        "只展示静态细节时可把起点选在可见的一帧并用 still 定格")
                if "source_frames" in row and row["frames"]-row["source_frames"] > FPS//2:
                    blockers.append(note+"，当前会延长已看不到亮点的末帧")
                else:
                    warnings.append(note)
        if fact.surprise and row["frames"] > 6*FPS:
            warnings.append(f"第 {idx} 段突发镜头较长，请单独取实况冲击点，保留前奏和事后反应")
        if (fact.role not in ("pause", "clue") and not fact.surprise and row.get("frames", 0) >= 2*FPS
                and all(np.percentile(cv2.resize(img, (160, 90)), 99.5) < 43 for img in samples)):
            warnings.append(f"第 {idx} 段取样持续很暗，请核实操作能否看清或是否确实需要留黑")
        return warnings, blockers
    if not fact.focus:
        if fact.role in ("action", "choice", "result", "compare"):
            warnings.append(f"第 {idx} 段没有 focus，请确认观众能读清控件或结果")
        return warnings, blockers
    details = [crop(frame, fact.local_focus()) for frame in samples]
    blanks = sum(map(_flat, details))
    if blanks == len(details):
        blockers.append(f"第 {idx} 段焦点取样接近纯色，请核实框选、等待和空白窗口")
    elif blanks and fact.role in ("result", "compare") and _flat(details[len(details)//2]):
        blockers.append(f"第 {idx} 段结果中帧近乎空白。请回看首、中、尾三帧并重新选择稳定时码。"
                        "确认起点是完整结果时可用 still 定格，不要自动替换框选范围")
    elif blanks:
        warnings.append(f"第 {idx} 段部分焦点取样接近纯色，请核实是否切走或出现等待")
    if fact.columns and any(_flat(col) for col in np.array_split(details[len(details)//2], 3, axis=1)):
        blockers.append(f"第 {idx} 段有近乎空白的结果栏，请核实三个等宽区域是否完整可见")
    if fact.role in ("result", "compare") and not row.get("panel_focus"):
        clipped = _panel_edge(fact.local_focus(), samples[len(samples)//2])
        if clipped:
            warnings.append(f"第 {idx} 段焦点可能切掉原件{clipped}，请回看完整图再定框，不要越过可公开区域")
    return warnings, blockers


def _cut_panel(focus, sample):
    """Find a substantial panel that intersects the requested crop."""
    x, y, w, h = focus
    for a, b, u, v in boxes(sample):
        iw = min(a+u, x+w)-max(a, x)
        ih = min(b+v, y+h)-max(b, y)
        if (min(iw, ih) <= 0 or iw*ih < .36*u*v or iw*ih < .28*w*h
                or u*v < .035 or min(u, v) < .1):
            continue
        sides = [name for name, over in (("上边", (y-b)/v), ("下边", (b+v-y-h)/v),
                                         ("左边", (x-a)/u), ("右边", (a+u-x-w)/u)) if over > .095]
        if sides:
            return "、".join(sides), (a, b, u, v)
    return "", None


def _panel_edge(focus, sample):
    return _cut_panel(focus, sample)[0]


def _fit_result(row, fact, samples, plan):
    """Keep the entire indicated focus and a stable result panel inside the approved area.

    Do not enlarge a control, a literal text detail, a labelled crop or a
    comparison. Only the composition changes, leaving the facts intact.
    """
    if (plan["genre"] != "software" or fact.role != "result" or not fact.focus
            or fact.label or fact.on_screen or fact.columns or fact.compare_to):
        return
    focus = fact.local_focus()
    x, y, w, h = focus
    if w*h > .7:
        return
    panels = [_cut_panel(focus, img)[1] for img in samples]
    if not all(panels):
        return
    a, b, u, v = panels[0]
    if (not .65 < u/w < 1.55 or not .65 < v/h < 1.55
            or any(max(abs(p-q) for p, q in zip(r, panels[0])) > .012 for r in panels)):
        return
    left = min(x, *(p[0] for p in panels))
    top = min(y, *(p[1] for p in panels))
    right = min(1., max(x+w, *(p[0]+p[2] for p in panels)))
    bottom = min(1., max(y+h, *(p[1]+p[3] for p in panels)))
    if (right-left)*(bottom-top) > 2.2*w*h:
        return
    row["panel_focus"] = [left, top, right-left, bottom-top]
    row["reason"] += " · 在可展示区域内保留原焦点和完整结果框"
    plan["warnings"].append(f"第 {row['index']} 段原焦点切到稳定图框，已在 area 内扩大构图。"
                            "请核对证据图，若只需局部可收紧 area")


def _aligned_reference(row, fact, sample, plan):
    """Frame only the comparison copy, never the original shot or the submitted facts."""
    if (plan["genre"] != "software" or fact.role != "result" or not fact.focus or not fact.area
            or fact.on_screen or fact.label or fact.columns or fact.compare_to or row.get("panel_focus")):
        return None
    pairs = [s for s in plan["shots"] if s["fact"]["compare_to"] == row["index"]]
    if len(pairs) != 1 or pairs[0]["design"] not in ("matched", "ui_baseline"):
        return None
    right = Fact.model_validate(pairs[0]["fact"])
    if not right.focus or right.on_screen or right.label or right.role not in ("compare", "result"):
        return None
    x, y, w, h = fact.local_focus()
    media = plan["media"]
    goal = right.focus[2]*media["width"]/(right.focus[3]*media["height"])
    ratio = sample.shape[1]/sample.shape[0]
    if .75 < (w/h)*ratio/goal < 1.33:
        return None
    panels = []
    for a, b, u, v in boxes(sample):
        iw = min(a+u, x+w)-max(a, x)
        ih = min(b+v, y+h)-max(b, y)
        if (min(iw, ih) > 0 and .3*w*h <= u*v <= .85*w*h and iw*ih >= .78*u*v
                and min(sample.shape[1]*u, sample.shape[0]*v) >= 120):
            panels.append((a, b, u, v))
    if len(panels) == 1 and .90 <= (panels[0][2]/panels[0][3])*ratio/goal <= 1.10:
        return list(panels[0])
    return None


def _verify_words(root, plan, tasks):
    """OCR only the source, without the generated labels, overlays or narration captions."""
    def clean(t):
        return "".join(t.casefold().split())

    if not tasks:
        return
    checks, indexes = [], []
    for idx, (token, samples, focus) in tasks.items():
        for position, sample in enumerate(samples):
            detail = crop(sample, focus) if focus else sample
            variants = [detail, ocr_panel(detail)]
            context = None
            if min(detail.shape[:2]) < 240 or token.isascii():
                # Blocky HUD keycaps often disappear in smooth interpolation. OCR
                # a separate native-resolution binary image with a quiet border.
                mono = 255-cv2.cvtColor(detail, cv2.COLOR_BGR2GRAY)
                binary = cv2.threshold(mono, 0, 255, cv2.THRESH_BINARY+cv2.THRESH_OTSU)[1]
                variants.append(cv2.copyMakeBorder(binary, 20, 20, 30, 30, cv2.BORDER_REPLICATE))
            if plan["genre"] == "horror":
                panel = next((r for r in boxes(sample) if .13 < r[2] < .75 and .1 < r[3] < .7), None)
                if panel:
                    if not focus:
                        variants.append(ocr_panel(crop(sample, panel)))
                    elif _intersection(focus, panel):
                        # Pixel text can need the scale and contrast of its parent
                        # panel. Accept only lines contained by the chosen focus.
                        x, y, w, h = panel
                        a, b, u, v = focus
                        context = ((a-x)/w, (b-y)/h, u/w, v/h)
            for img in variants:
                checks.append(_save(root/f"word-{len(checks)}.png", img))
                indexes.append((idx, position, None))
            if context:
                checks.append(_save(root/f"word-{len(checks)}.png", ocr_panel(crop(sample, panel))))
                indexes.append((idx, position, context))
    lines = recognized(checks)
    matched = {(idx, pos) for (idx, pos, limit), words in zip(indexes, lines or [])
               if any(clean(tasks[idx][0]) in clean(line["text"]) and _in_focus(line, limit) for line in words)}
    status = plan.setdefault("word_checks", {})
    for idx in tasks:
        token, frames, focus = tasks[idx]
        hits = [pos for pos in range(len(frames)) if (idx, pos) in matched]
        if not hits:
            hits = [pos for pos, sample in enumerate(frames)
                    if confirms(crop(sample, focus) if focus else sample, token)]
            if hits:
                plan.setdefault("ocr_fallback_hits", []).append(idx)
        status[str(idx)] = "hit" if hits else "unavailable" if lines is None else "unconfirmed"
        if hits and len(hits) == 1 and len(tasks[idx][1]) == 3:
            where = ("首", "中", "尾")[hits[0]]
            plan.setdefault("warnings", []).append(
                f"第 {idx} 段只在{where}帧读到指定文字。缩小时间窗口复核提示出现和消失的时刻，"
                "必要时将提示定格并把后续动作、突发画面拆开")
        if not hits:
            reason = "本机 OCR 不可用" if lines is None else "取样未读到指定文字"
            plan["blockers"].append(f"第 {idx} 段{reason}，请复核原件、定格起点及 focus。"
                                    "未命中不代表原片没有，勿改写屏幕内容")


def _in_focus(line, limit):
    if limit is None:
        return True
    x, y, w, h = limit
    return (x <= line["x"] and line["x"]+line["w"] <= x+w
            and y <= line["y"] and line["y"]+line["h"] <= y+h)


def _intersection(a, b):
    x, y = max(a[0], b[0]), max(a[1], b[1])
    w, h = min(a[0]+a[2], b[0]+b[2])-x, min(a[1]+a[3], b[1]+b[3])-y
    return (x, y, w, h) if min(w, h) > .025 else None


def _sample(settings, folder, plan, row, frame):
    f = Fact.model_validate(row["fact"])
    offset = f.start+frame/FPS
    sample = f.model_copy(update={"start": offset, "still": True})
    picture, = _frames(settings, folder, plan["source"], plan["media"], sample, 1)
    return offset, picture


def candidate_sheets(settings, folder, plan, candidates):
    """Give a cold reader a bounded proof sheet of the query matches, not an edit list."""
    items, seen = [], set()
    for row in candidates.get("text_candidates", []):
        for hit in row["candidates"][:3]:
            key = hit["at"], tuple(hit["box"])
            if key not in seen:
                items.append((f"#{row['index']:02d}", hit))
                seen.add(key)
    items = items[:24]
    items.extend(("D", hit) for hit in candidates.get("dark_candidates", [])[:12])
    output, tiles = [], []
    for label, hit in items:
        x, y, w, h = hit["box"]
        l, t = max(0., x-.025), max(0., y-.04)
        rect = (l, t, min(1., x+w+.025)-l, min(1., y+h+.04)-t)
        at = hit["at"]
        if at*1000+75 > plan["media"]["duration_ms"]:
            continue
        fact = Fact(topic="lookup", role="context", start=at, end=at+1, area=rect, still=True)
        picture, = _frames(settings, folder, plan["source"], plan["media"], fact, 1)
        tiles.append(_preview_tile(picture, f"{label}  {at}s"))
    while tiles:
        page, tiles = tiles[:12], tiles[12:]
        page.extend(np.zeros_like(page[0]) for _ in range(-len(page) % 3))
        sheet = np.vstack([np.hstack(page[n:n+3]) for n in range(0, len(page), 3)])
        output.append(_save(folder/f"candidates-{len(output)+1:02d}.jpg", sheet))
    return output


def _busy_caption_area(image):
    """A compact strip of high-contrast strokes where the bottom subtitle will sit."""
    img = cv2.resize(image, (896, 504), interpolation=cv2.INTER_AREA)
    gray = cv2.cvtColor(img[410:487, 220:676], cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(gray, 42, 96) > 0
    peak = np.convolve(edges.sum(1), np.ones(14), "valid").max()
    return bool(peak > 610 and peak > .31*edges.sum())


def sequence_sheets(settings, folder, plan, candidates):
    """Put brief clues and different possible consequences side by side, at real source times."""
    if plan["genre"] != "horror" or not candidates:
        return []
    marks = {}
    for hit in candidates.get("text_candidates", []):
        if len(hit["candidates"]) <= 3:
            for candidate in hit["candidates"]:
                marks.setdefault(candidate["at"], f"#{hit['index']:02d}")
    for item in candidates.get("dark_candidates", [])[:12]:
        marks.setdefault(item["at"], "D")
    for repeat in candidates.get("recurring_regions", [])[:2]:
        for start, _ in repeat["windows"][1:5]:
            marks.setdefault(start, "R")
    if not marks:
        return []
    output, rows = [], []
    duration = plan["media"]["duration_ms"]/1000
    def cell(t):
        if t < 0 or t+.1 > duration:
            return np.zeros((278, 448, 3), dtype=np.uint8)
        f = Fact(start=t, end=t+1, role="context", topic="lookup", still=True)
        picture, = _frames(settings, folder, plan["source"], plan["media"], f, 1)
        return _preview_tile(picture, f"{code}  {t:.2f}s")

    with ThreadPoolExecutor(max_workers=3) as pool:
        anchors = sorted(list(marks.items())[:20])
        for t, code in anchors:
            offsets = (-5., -1., 0., .75) if code == "R" else (0., .65, 2., 5.)
            rows.append(np.hstack(list(pool.map(cell, [t+v for v in offsets]))))
            if len(rows) == 4 or t == anchors[-1][0]:
                output.append(_save(folder/f"sequence-{len(output)+1:02d}.jpg", np.vstack(rows)))
                rows.clear()
    return output


def _opening_inset(row, samples):
    """Frame a stable bright game within a much darker image, only on an unmarked opening.

    Do not infer a story object or modify the fact sheet. A camera move remains
    inside the supplied pixels and requires agreement across the entire sample.
    """
    fact = Fact.model_validate(row["fact"])
    if (row["index"] != 1 or fact.role != "play" or fact.still or fact.focus or fact.sound
            or fact.on_screen or fact.surprise or row["warning"] or len(samples) != 3 or row["frames"] < 60
            or not compatible("horror", "fear_screen", row["transition"], row["accent"])):
        return
    panels = []
    for frame in samples:
        small = cv2.resize(frame, (180, 100), interpolation=cv2.INTER_AREA)
        if np.mean(small) > 46 or np.percentile(small[:30, :42], 97) > 65:
            return
        h, w = frame.shape[:2]
        options = [panel for panel in boxes(frame)
                   if .2 <= panel[2] <= .36 and .15 <= panel[3] <= .42
                   and abs(panel[0]+panel[2]/2-.5) < .06 and abs(panel[1]+panel[3]/2-.5) < .16
                   and 1.3 <= panel[2]*w/(panel[3]*h) <= 2.6]
        if len(options) != 1 or np.mean(crop(frame, options[0])) < np.mean(small)+45:
            return
        panels.append(options[0])
    if np.max(np.ptp(panels, axis=0)) > .012:
        return
    row["initial_design"] = row["design"]
    row["design"] = "fear_screen"
    row["inset_focus"] = panels[1]
    row["reason"] = "首镜 · 三处取样均有同一明亮内屏，先交代周围环境再推近"
    if not fact.label and row["heading"] and row["line_frames"] >= 66:
        parts = re.fullmatch(r"([^，。！？]{2,5})，([^，。！？]{2,6})[。！]([^，。！？]{2,5})，([^，。！？]{2,6}？)", fact.line)
        if parts and row["heading"] == parts[4]:
            fraction = len(parts[1]+parts[2])/sum(len(v) for v in parts.groups())
            split = max(30, min(row["frames"]-30, round(row["line_frames"]*fraction)))
            row["opening_phrases"] = [{"at": 0, "text": parts[1], "key": parts[2]},
                                      {"at": split, "text": parts[3], "key": parts[4]}]


def _missing_phrases(plan, checks, words):
    """Point the editor to script fragments found elsewhere, without returning raw OCR."""
    fragments = {}
    for hit in plan["candidates"].get("text_candidates", []):
        fragments.setdefault(hit["index"], {})[hit["match"]] = [c["at"] for c in hit["candidates"]]
    for row in plan["shots"]:
        i, fact = row["index"], row["fact"]
        if i not in fragments or fact["on_screen"] or fact["role"] not in ("action", "context", "choice"):
            continue
        terms = fragments[i]
        if max(map(len, terms)) < 3 and len(terms) < 2:
            continue
        text = [re.sub(r"\s", "", line["text"]).casefold()
                for n, lines in zip(checks.values(), words) if n == i for line in lines]
        if any(k.casefold() in s for k in terms for s in text):
            continue
        term = max(terms, key=len)
        times = "、".join(f"{t} 秒" for t in terms[term][:4])
        plan["warnings"].append(f"第 {i} 段构图取样未读到文案中「{term}」等词，原片约 {times} 有候选。"
                                "若在展示文字或控件，精查原片后把确有的短词填入 on_screen。识别可能漏字")


def _near_identical(left, right):
    """Only a review hint. Similar samples can be meaningful in a spot-the-difference edit."""
    def normalized(img):
        return cv2.resize(img, (144, 81), interpolation=cv2.INTER_AREA)
    delta = cv2.absdiff(normalized(left), normalized(right))
    return bool(delta.mean() < 2.1 and np.mean(delta > 20) < .015)


def _scrolled_repeat(left, right):
    """Compare the full overlap after a scroll, not just the fixed toolbar."""
    def gray(image):
        return cv2.resize(cv2.cvtColor(image, cv2.COLOR_BGR2GRAY), (192, 144), interpolation=cv2.INTER_AREA)

    a, b = gray(left), gray(right)
    strip = a.shape[0]//3
    margin = 4
    for top in (0, 2*strip):
        patch = a[top:top+strip, margin:-margin]
        if patch.std() < 18:
            continue
        _, peak, _, (x, y) = cv2.minMaxLoc(cv2.matchTemplate(b, patch, cv2.TM_CCOEFF_NORMED))
        dy = y-top
        if abs(dy) < 4 or peak < .95:
            continue
        start, end = max(0, -dy), min(len(a), len(a)-dy)
        first = a[start:end, margin:-margin]
        other = b[start+dy:end+dy, x:x+patch.shape[1]]
        delta = cv2.absdiff(first, other)
        if delta.mean() < 6.0 and np.mean(delta > 28) < .06:
            return True
    return False


def _review_repeats(plan, samples):
    """Prompt a frame check when changing commentary stays over one static screen."""
    run = []

    def finish():
        if len(run) < 3 or len({r["caption_text"] for r, _ in run}) < 3:
            return
        first, last = run[0][0]["index"], run[-1][0]["index"]
        total = sum(r["frames"] for r, _ in run)/FPS
        note = "请确认是否仍在菜单，逐句核对实际玩法和事件轮次" if plan["genre"] == "horror" else "请确认操作与结果是否落在所选区间"
        plan["warnings"].append(f"第 {first}–{last} 段共 {total:.1f} 秒，连续多句的源画面取样几乎相同。{note}")

    for row, thumb in samples:
        if thumb is None or (run and not _near_identical(run[0][1], thumb)):
            finish()
            run = []
        if thumb is not None:
            run.append((row, thumb))
    finish()


def _change_peak(frames, reference):
    """The frame differing most from *all* anchors may be a brief switch or a scroll."""
    def thumb(frame):
        return cv2.resize(frame, (144, 81), interpolation=cv2.INTER_AREA)
    anchors = [thumb(frame) for frame in reference]
    high, peak = .11, None
    for pos, image in enumerate(frames):
        small = thumb(image)
        score = min(float(np.mean(cv2.absdiff(small, ref) > 30)) for ref in anchors)
        if score > high:
            high, peak = score, (pos, image)
    return peak


def _screen_change(settings, folder, plan, row, fact, visible):
    if fact.still or plan["genre"] != "software":
        return None
    n = min(row["source_frames"], row["frames"], row.get("hold_at", row["frames"]))
    # One bounded low-rate pass over the approved crop. Never submit to a service.
    if n < 2*FPS:
        return None
    rate = 4
    frames = _frames(settings, folder, plan["source"], plan["media"], fact, n*rate//FPS, rate=rate)
    peak = _change_peak(frames, visible)
    if peak:
        pos, img = peak
        return fact.start+pos/rate, img
    return None


def _review_recurring(plan):
    """A recurring region is evidence for a check, not proof that the user was in a menu."""
    seen = set()
    isolated = set()
    for hit in plan["candidates"].get("recurring_regions", []):
        for a, b in hit["windows"]:
            if b-a < 4:
                for row in plan["shots"]:
                    f = row["fact"]
                    middle = f["start"] if f["still"] else (f["start"]+f["end"])/2
                    if f["role"] in ("play", "action", "clue") and f["line"] and a <= middle < b+1:
                        isolated.add(row["index"])
                continue
            run = []
            for row in plan["shots"]:
                f = row["fact"]
                if (a <= f["start"] <= b and f["end"] <= b+1 and f["line"] and not f["still"]
                        and f["role"] != "reset"):
                    run.append(row["index"])
                    if len(run) == 3 and not any(j in seen for j in run):
                        seen.update(run)
                        plan["warnings"].append(
                            f"第 {run[0]}–{run[-1]} 段都落在反复出现的界面区间 {a:g}–{b:g} 秒。"
                            "核对是否仍在菜单，勿用重复界面代替动作、线索或实际游玩")
                else:
                    run = []
    if isolated-seen:
        ids = "、".join(str(i) for i in sorted(isolated-seen))
        plan["warnings"].append(f"第 {ids} 段的中心时刻落在短暂重现的界面。请精查是否仍在菜单或重开画面")
    # A spatial claim can be buried in an ordinary play shot. The positions
    # below are hints for inspection, never evidence to move a cut automatically.
    candidates = plan["candidates"].get("dark_candidates", [])
    for row in plan["shots"]:
        f = row["fact"]
        if f["role"] not in ("play", "action") or f.get("focus") or f.get("sound"):
            continue
        direction = _bright_direction(f["line"])
        if not direction:
            continue
        hits = [c["at"] for c in candidates if c.get("placement", "").startswith(direction)]
        nearby = sorted(hits, key=lambda t: abs(t-f["start"]))[:3]
        note = "。相同方位候选约在 " + "、".join(f"{t:g}" for t in nearby) + " 秒" if nearby else ""
        plan["warnings"].append(f"第 {row['index']} 段提到{direction}侧亮点却没有定位{note}。"
                                "请核对原片的参照物和前后动作，确认后填 clue 和 focus，勿凭候选移镜")


def inspect_plan(settings, folder, plan, *, suggest=False):
    """Three instants and a representative composition per shot. No audio or network."""
    sheets, tiles, references, lookup_refs = [], [], {}, {}
    needed = {r["fact"]["compare_to"] for r in plan["shots"] if r["fact"]["compare_to"]}
    checks, tasks_for_words, static_samples = {}, {}, []
    changes = []
    with TemporaryDirectory(dir=folder) as tmp, ThreadPoolExecutor(max_workers=3) as pool:
        for row in plan["shots"]:
            fact = Fact.model_validate(row["fact"])
            n = row["source_frames"]
            instants = [0] if fact.still else [0, n//2, max(n//2, n-2)]
            tasks = [pool.submit(_sample, settings, folder, plan, row, i) for i in instants]
            pairs = [task.result() for task in tasks]
            samples = [frame for _, frame in pairs]
            if plan["genre"] == "horror" and row["index"] not in needed:
                _opening_inset(row, samples)
            _guard_scroll(row, samples, plan)
            visible = samples[:2] if row.get("hold_at") else samples
            _fit_result(row, fact, visible, plan)
            effective = row.get("panel_focus") or fact.local_focus()
            if fact.on_screen:
                tasks_for_words[row["index"]] = (fact.on_screen, visible, fact.local_focus())
            warnings, blockers = _check(row, visible, plan["genre"])
            plan["warnings"].extend(warnings)
            plan["blockers"].extend(blockers)
            middle = samples[len(samples)//2]
            if (plan["genre"] == "horror" and fact.still and effective and not fact.compare_to
                    and fact.role in ("clue", "context") and row["index"] not in needed
                    and np.percentile(cv2.resize(middle, (160, 90)), 95) < 45):
                row["lift_shadows"] = True
                row["reason"] += " · 静帧回看轻提暗部，保留黑白端点"
            stable = (not fact.still and fact.role != "pause" and not fact.surprise
                      and all(_near_identical(middle, other) for other in (samples[0], samples[-1])))
            thumb = cv2.resize(middle, (144, 81), interpolation=cv2.INTER_AREA) if stable else None
            static_samples.append((row, thumb))
            if row["index"] in needed:
                ref_focus = _aligned_reference(row, fact, middle, plan)
                if ref_focus:
                    row["reference_focus"] = ref_focus
                    row["reason"] += " · 仅并排回看时使用可展示区内的同形结果框"
                    plan["warnings"].append(f"第 {row['index']} 段的对照副本按结果框取景。请核实两版是否完整、口径一致")
                view = ref_focus or effective
                detail = crop(middle, view) if view else middle
                w, h = fit(detail, 960, 540)
                # Keep the true resolution for small evidence. Enlarging a thumbnail
                # here concealed low quality and defeated the source lookup.
                references[row["index"]] = (detail.copy() if w >= detail.shape[1] else
                                              cv2.resize(detail, (w, h), interpolation=cv2.INTER_AREA))
                reference = references[row["index"]]
                lookup_refs[row["index"]] = reference
                if plan["genre"] == "software" and _flat(reference):
                    # The renderer always takes the middle. A clearer end may
                    # seed a search, never silently become the evidence.
                    if not blockers:
                        plan["blockers"].append(f"第 {row['index']} 段用于对照的中帧近乎空白，"
                                                "请重新选择可见原件的时码，核准后可定格")
                    for img in visible:
                        alt = crop(img, fact.local_focus()) if fact.focus else img
                        if not _flat(alt):
                            lookup_refs[row["index"]] = alt.copy()
                            break
                if min(detail.shape[:2]) < 180:
                    plan["warnings"].append(f"第 {row['index']} 段被对照引用的原图仅 "
                                            f"{detail.shape[1]}×{detail.shape[0]}，建议回看是否有同图大图")
            proof = references.get(fact.compare_to)
            if proof is not None:
                current = crop(middle, effective) if effective else middle
                if _near_identical(proof, current):
                    plan["warnings"].append(f"第 {row['index']} 段对照与引用的第 {fact.compare_to} 段原图几乎相同。"
                                            "若要呈现变化，请核实两处源时码、焦点和版本")
                elif plan["genre"] == "software" and _scrolled_repeat(proof, current):
                    plan["warnings"].append(f"第 {row['index']} 段与引用的第 {fact.compare_to} 段像是同一页滚动前后。"
                                            "对照若要展示两版，核对新结果首次出现的位置，别用旧图的滚动代替变化")
            picture = compose_frame(row, middle, .55, plan["genre"], proof, size=(896, 504))
            if (row["caption_text"] and (fact.role in ("play", "action", "choice", "context", "pause")
                    or (plan["genre"] == "software" and fact.role == "result" and not row.get("points")))
                    and not (row["warning"] or row.get("inset_focus") or proof is not None)
                    and (_busy_caption_area(picture) or (not fact.still and _busy_caption_area(
                        compose_frame(row, samples[0], 0., plan["genre"], proof, size=(896, 504)))))):
                row["reserve_caption"] = True
                row["reason"] += " · 底部有密集笔画，为按键与字幕分留空间"
                picture = compose_frame(row, middle, .55, plan["genre"], proof, size=(896, 504))
            if plan["genre"] == "software":
                if extra := _screen_change(settings, folder, plan, row, fact, visible):
                    at, raw = extra
                    shown = compose_frame(row, raw, (at-fact.start)*FPS/row["frames"], plan["genre"], proof)
                    checks[_save(Path(tmp)/f"change-{row['index']}.jpg", shown)] = row["index"]
                    row["check_source_s"] = round(at, 3)
                    changes.append(_preview_tile(shown, f"#{row['index']}  ~{at:.2f} s  CHECK"))
                # Scan the visible framing, including any previous image used in comparisons.
                for pos, img in enumerate(visible):
                    at = (0., .55, .97)[pos] if len(samples) > 1 else .55
                    shown = compose_frame(row, img, at, plan["genre"], proof)
                    asset = Path(tmp)/f"s-{row['index']}-{pos}.jpg"
                    checks[_save(asset, shown)] = row["index"]
            cells = [_preview_tile(img, f"#{row['index']:02d}  {t:.3f} s", row.get("inset_focus") or effective)
                     for t, img in pairs]
            if row.get("hold_at"):
                cells[-1] = _preview_tile(pairs[-1][1], f"{pairs[-1][0]:.3f} s  OMITTED / HOLD", fact.local_focus())
            while len(cells) < 3:
                cells.append(_preview_tile(crop(middle, effective) if effective else middle,
                                           "STILL / DETAIL"))
            cells.append(_preview_tile(picture, row["design"]))
            tiles.append(np.hstack(cells))
            if len(tiles) == 4 or row["index"] == len(plan["shots"]):
                sheets.append(_save(folder/f"proof-{len(sheets)+1:02d}.jpg", np.vstack(tiles)))
                tiles.clear()
            if len(tasks_for_words) >= 4 or row["index"] == len(plan["shots"]):
                _verify_words(Path(tmp), plan, tasks_for_words)
                tasks_for_words.clear()
        if checks:
            words = recognized(list(checks))
            plan["screen_text_check"] = "unavailable" if words is None else "windows_local_sample"
            if words is None:
                plan["warnings"].append("未能使用 Windows 离线中文 OCR，请手动核对可见区域的隐私和日志")
            else:
                flags = {(i, reason) for i, lines in zip(checks.values(), words) if (reason := risk(lines))}
                for i, reason in sorted(flags):
                    plan["blockers"].append(f"第 {i} 段取样疑似出现{reason}，请重选时码或缩窄可见区域")
    plan["change_sheets"] = []
    for n in range(0, len(changes), 12):
        page = changes[n:n+12]
        page += [np.zeros_like(page[0])]*(-len(page) % 3)
        board = np.vstack([np.hstack(page[i:i+3]) for i in range(0, len(page), 3)])
        plan["change_sheets"].append(_save(folder/f"change-{n//12+1:02d}.jpg", board))
    if changes:
        plan["warnings"].append("首中尾之间另有明显画面变化。检查 change_sheets 中的源时刻，留意切窗、日志和结果滚出")
    _review_repeats(plan, static_samples)
    from .screen_scout import suggestions

    # Preserve evidence warnings at export without repeating the recording scan.
    found = suggestions(settings, folder, plan, lookup_refs, cache_only=not suggest)
    if found or suggest:
        plan["candidates"] = found
        if plan["genre"] == "horror":
            _review_recurring(plan)
        if checks and words is not None:
            _missing_phrases(plan, checks, words)
    return sheets


def _peak_add(peaks, score, frame, nearby):
    if score < 5:
        return
    # Prefer one sharp change to a train of adjacent samples. Bound retained memory.
    if peaks and frame-peaks[-1][1] < 10:
        if score <= peaks[-1][0]:
            return
        peaks.pop()
    peaks.append((score, frame, nearby))
    if len(peaks) > 32:
        peaks.remove(min(peaks, key=lambda p: p[0]))


def _select_peaks(peaks, regional):
    # A single vivid scene must not crowd every subtle interlude off the list.
    top = sorted(peaks, key=lambda p: -p[0])[:20]
    for peak in sorted(regional.values(), key=lambda p: -p[0]):
        if all(abs(peak[1]-other[1]) >= 8 for other in top):
            top.append(peak)
    return sorted(top, key=lambda p: p[1])


def event_sheets(settings, folder, source, duration_ms):
    """Four samples per second, for finding brief game cutaways missed in a long overview."""
    command = [str(settings.ffmpeg_exe), "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file",
               "-i", str(source), "-an", "-sn", "-vf", "fps=4,scale=384:216:force_original_aspect_ratio=decrease,"
               "pad=384:216:(ow-iw)/2:(oh-ih)/2", "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
    recent, peaks, n = deque(maxlen=6), [], 0
    stride, regional = max(32, round(duration_ms/1000*4/48)), {}
    size = 384*216*3
    with TemporaryFile(dir=folder) as log, _pipe(command, log, stdout=subprocess.PIPE) as proc:
        while chunk := proc.stdout.read(size):
            if len(chunk) != size:
                raise ValueError("无法读取录屏变化点")
            frame = np.frombuffer(chunk, dtype=np.uint8).reshape(216, 384, 3)
            recent.append(frame)
            if len(recent) == 6:
                diff = cv2.absdiff(recent[-3], recent[-2])
                # A shift across most of the image outweighs movement in a small HUD.
                # A brief local status change can be lost in a nearly black frame.
                tiles = diff.reshape(6, 36, 8, 48, 3).mean(axis=(1, 3, 4))
                scale = np.mean(diff)+np.count_nonzero(diff > 12)/diff.size*45+.05*tiles.max()
                nearby = [recent[0], recent[-3], recent[-2], frame]
                _peak_add(peaks, scale, n-1, nearby)
                region = min(47, (n-1)//stride)
                if scale > regional.get(region, (6.,))[0]:
                    regional[region] = scale, n-1, nearby
            n += 1
        if proc.wait():
            raise ValueError("录屏变化点分析失败")
    top = _select_peaks(peaks, regional)
    sheets, times, tiles = [], [], []
    for _, i, pictures in top:
        times.append(i/4)
        cells = [_preview_tile(image, f"{(i+offset)/4:.2f} s")
                 for image, offset in zip(pictures, (-4, -1, 0, 1))]
        tiles.append(np.hstack(cells))
        if len(tiles) == 5 or len(times) == len(top):
            sheets.append(_save(folder/f"events-{len(sheets)+1:02d}.jpg", np.vstack(tiles)))
            tiles.clear()
    return {"sheets": sheets, "seconds": times, "guidance": "按行看剧变前 1 秒、前 0.25 秒、当刻和后 0.25 秒。"
            "变化点可能包含突发惊吓。这里只标变化，需在小窗口里核对提示文字、线索、声音和实际时码。"}
