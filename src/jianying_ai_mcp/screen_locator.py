"""Local recording landmarks. Candidate rectangles are observations, not edit instructions."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from .screen_designs import crop, fit


def recognized(paths):
    """Return line boxes in memory only. Optional system OCR, never a network fallback."""
    if os.name != "nt" or not paths:
        return None
    system = Path(os.environ["SystemRoot"])
    exe = system/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
    ps = Path(__file__).with_name("screen_ocr.ps1")
    if not exe.is_file() or not ps.is_file():
        return None
    try:
        result = subprocess.run([str(exe), "-NoProfile", "-NonInteractive", "-File", str(ps)],
                                input=json.dumps([str(p) for p in paths]).encode("utf-8"), capture_output=True,
                                timeout=25+2*len(paths), creationflags=subprocess.CREATE_NO_WINDOW)
        if result.returncode:
            return None
        rows = [json.loads(line) for line in result.stdout.decode("utf-8-sig").splitlines()]
        if len(rows) == len(paths) and all(isinstance(row, list) for row in rows):
            return rows
    except (ValueError, OSError, subprocess.SubprocessError):
        pass
    return None


def _clean(text):
    return re.sub(r"\s", "", text).casefold()


def risk(lines):
    """Surface a reason only. Never return a matched secret, file path or line."""
    body = "\n".join(_clean(line["text"]) for line in lines)
    if re.search(r"(?:\\|/)[\w. -]+(?:\\|/)[\w.-]+(?:\\|/)|file://|(?:api[_-]?key|password|bearer|密钥)[:=：]", body):
        return "本机路径或敏感字段"
    if re.search(r"\b(?:output_index|source_path|tool_calls?|output_path)\b|思考.{0,10}(?:config|preset)|工具调用", body):
        return "调试或工具日志"
    return None


def _rect(rect, shape, margin):
    x, y, w, h = rect
    height, width = shape[:2]
    left, top = max(0, x-margin), max(0, y-margin)
    right, bottom = min(width, x+w+margin), min(height, y+h+margin)
    return [round(v, 5) for v in (left/width, top/height, (right-left)/width, (bottom-top)/height)]


def boxes(image):
    """Find distinct filled thumbnails and panels on light or dark interfaces."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    base = float(np.median(cv2.resize(gray, (96, 54), interpolation=cv2.INTER_AREA)))
    contrast = cv2.absdiff(gray, np.full_like(gray, int(base)))
    kernel = np.ones((max(2, h//160), max(2, w//260)), np.uint8)
    proposals = []
    for threshold in (68, 16):
        binary = cv2.morphologyEx(np.uint8(contrast > threshold)*255, cv2.MORPH_CLOSE, kernel)
        for contour in cv2.findContours(binary, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0]:
            x, y, a, b = cv2.boundingRect(contour)
            if not (.0011*h*w < a*b < .62*h*w and a >= .025*w and b >= .039*h and .26 < a/b < 13):
                continue
            if min(x, y, w-x-a, h-y-b) < 1:
                continue
            fraction = cv2.contourArea(contour)/(a*b)
            if fraction < .38:
                continue
            sample = gray[y:y+b, x:x+a]
            if np.std(sample) < 6:
                continue
            priority = (1.5 if threshold > 30 else 1)*min(.18, a*b/(h*w))**.35*fraction
            proposals.append((priority, (x, y, a, b)))
    results = []
    for _, rect in sorted(proposals, reverse=True):
        p = _rect(rect, image.shape, max(3, round(w*.005)))
        if any(max(abs(a-b) for a, b in zip(p, q)) < .025 for q in results):
            continue
        results.append(p)
        if len(results) == 6:
            break
    return results


def dark_details(image):
    """Group real small highlights in a dim field for inspection only, not threat detection."""
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    h, w = gray.shape
    if np.mean(gray) > 50 or min(w, h) < 120:
        return []
    mask = np.uint8(gray >= 95)
    # Suppress the edge HUD and large panels. A cluster must have a dark surround.
    mask[:h//9] = mask[-h//10:] = 0
    mask[:, :w//20] = mask[:, -w//20:] = 0
    small = []
    for c in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        x, y, a, b = cv2.boundingRect(c)
        if 2 <= min(a, b) and max(a, b) < max(9, h*.025) and .3 < a/b < 3.3:
            small.append((x+a//2, y+b//2))
    if len(small) > 80:
        return []
    scored = []
    u, v = max(24, int(.18*w)), max(22, int(.24*h))
    for x, y in small:
        group = [(a, b) for a, b in small if abs(a-x) <= w*.055 and abs(b-y) <= h*.055]
        if not 2 <= len(group) <= 12:
            continue
        left = min(w-u, max(0, round(sum(a for a, _ in group)/len(group)-u/2)))
        top = min(h-v, max(0, round(sum(b for _, b in group)/len(group)-v/2)))
        roi = gray[top:top+v, left:left+u]
        if np.mean(roi) > 40 or np.mean(roi >= 95) > .018:
            continue
        scored.append((float(np.mean(roi)), _rect((left, top, u, v), gray.shape, 0)))
    return [min(scored)[1]] if scored else []


def highlight_position(image, mark):
    """Measure a highlight relative to a bounded panel, never to the whole screen.

    Nearby panes may be separated by thin dividers. Abstain on noisy, faint
    or open contours. This describes geometry, not what the highlights are.
    """
    h, w = image.shape[:2]
    x, y, u, v = mark
    cx, cy = (x+u/2)*w, (y+v/2)*h
    gray = cv2.cvtColor(image, cv2.COLOR_BGR2GRAY)
    base = float(np.median(cv2.resize(gray, (96, 54), interpolation=cv2.INTER_AREA)))
    if base > 55:
        return None
    # Close narrow gaps, without merging a panel with an adjacent HUD.
    kernel = np.ones((max(3, h//65), max(3, w//70)), np.uint8)
    mask = cv2.morphologyEx(np.uint8(gray >= base+10), cv2.MORPH_CLOSE, kernel)
    panels = []
    for contour in cv2.findContours(mask, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)[0]:
        a, b, cw, ch = cv2.boundingRect(contour)
        if (not (a < cx < a+cw and b < cy < b+ch) or min(a, b, w-a-cw, h-b-ch) < 2
                or not .05*w <= cw <= .5*w or not .065*h <= ch <= .55*h
                or not .35 < cw/ch < 3.8 or cv2.contourArea(contour) < .78*cw*ch):
            continue
        dx, dy = (cx-a)/cw, (cy-b)/ch
        horizontal = "左" if dx < .36 else "右" if dx > .64 else ""
        vertical = "上" if dy < .36 else "下" if dy > .64 else ""
        panels.append({"panel": _rect((a, b, cw, ch), image.shape, 0),
                       "relative": [round(dx, 3), round(dy, 3)],
                       "placement": horizontal+vertical})
    return panels[0] if len(panels) == 1 else None


def ocr_panel(part):
    """Normalize small reversed-out text for OCR only. Never use this as a video insert."""
    detail = cv2.resize(part, fit(part, 920, 570), interpolation=cv2.INTER_CUBIC)
    return 255-cv2.cvtColor(detail, cv2.COLOR_BGR2GRAY)


def locate(frames, folder, *, software, keywords):
    """Optional search in screenshots. Return only the query and hit location, never OCR body."""
    if keywords is None:
        keywords = []
    if (not isinstance(keywords, list) or len(keywords) > 12
            or any(not isinstance(k, str) or not 1 <= len(k.strip()) <= 20 for k in keywords)):
        raise ValueError("请只传需要核对的原画面关键词，最多 12 个，每个 1 至 20 字")
    index, hits, search, extra = [], [], [], []
    for i, frame in enumerate(frames):
        img = cv2.imdecode(np.frombuffer(Path(frame["path"]).read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        highlights = [] if software else dark_details(img)
        panels = highlights+boxes(img)
        row = {"time_ms": frame["time_ms"], "path": frame["path"], "panels": panels}
        search.append((row["path"], row["time_ms"], (0., 0., 1., 1.)))
        if panels:
            if not software:
                # Read the inset independently. A small game HUD can be only a few
                # pixels high after fitting an entire 1080p capture in a contact sheet.
                for j, panel in enumerate(panels, 1):
                    if not .055 <= panel[2] <= .8 or not .045 <= panel[3] <= .85:
                        continue
                    sample = crop(img, panel)
                    width, height = fit(sample, 1440, 810)
                    detail = cv2.resize(sample, (width, height), interpolation=cv2.INTER_CUBIC)
                    dest = folder/f"detail-{i+1:03d}-{j}.jpg"
                    dest.write_bytes(cv2.imencode(".jpg", detail, [cv2.IMWRITE_JPEG_QUALITY, 94])[1].tobytes())
                    row.update(detail_path=str(dest), detail_panel=j)
                    row["detail_kind"] = "dark_highlights" if highlights else "panel"
                    search.append((str(dest), row["time_ms"], panel))
                    if keywords and not highlights:
                        extra.append((ocr_panel(sample), row["time_ms"], panel))
                    break
            for j, (x, y, w, h) in enumerate(panels, 1):
                a, b = img.shape[1], img.shape[0]
                tl = round(x*a), round(y*b)
                cv2.rectangle(img, tl, (round((x+w)*a), round((y+h)*b)), (107, 247, 170), 2)
                pt = tl[0]+4, max(18, tl[1]-5)
                for thickness, color in [(5, (22, 14, 10)), (1, (107, 247, 170))]:
                    cv2.putText(img, str(j), pt, cv2.FONT_HERSHEY_DUPLEX, .60, color, thickness, cv2.LINE_AA)
            path = folder/f"regions-{i+1:03d}.jpg"
            path.write_bytes(cv2.imencode(".jpg", img, [cv2.IMWRITE_JPEG_QUALITY, 90])[1].tobytes())
            row["numbered"] = str(path)
        index.append(row)
    with TemporaryDirectory(dir=folder) as tmp:
        for i, (image, time, panel) in enumerate(extra):
            path = Path(tmp)/f"ocr-{i}.jpg"
            path.write_bytes(cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 93])[1].tobytes())
            search.append((str(path), time, panel))
        words = recognized([s[0] for s in search]) if keywords else None
    seen = set()
    if words is not None:
        for (_, time, (x, y, w, h)), lines in zip(search, words):
            for line in lines:
                for k in keywords:
                    if _clean(k) in _clean(line["text"]) and (time, k) not in seen:
                        seen.add((time, k))
                        rect = (x+w*line["x"], y+h*line["y"], w*line["w"], h*line["h"])
                        hits.append({"time_ms": time, "match": k, "line": [round(v, 5) for v in rect]})
    return {"frames": index, "hits": hits, "ocr": "windows_local" if words is not None else
            "unavailable" if keywords else "not_requested"}
