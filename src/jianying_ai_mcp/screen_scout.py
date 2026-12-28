"""Suggest source instants, never select them or expand an approved crop automatically."""
from __future__ import annotations

from collections import defaultdict
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from .file_io import atomic_text_writer
from .screen_designs import crop
from .screen_locator import boxes, dark_details, highlight_position, ocr_panel, recognized


def _words(text):
    words = set()
    for match in re.findall(r"[\u4e00-\u9fff]{2,}|[A-Za-z][A-Za-z0-9_-]+", text):
        if match[0].isascii():
            words.add(match.lower())
        else:
            for length in range(2, min(6, len(match))+1):
                words.update(match[i:i+length] for i in range(len(match)-length+1))
    return words


def _thumb(frame):
    luma = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    return cv2.resize(luma, (72, 72), interpolation=cv2.INTER_AREA)


def _similarity(small, candidate):
    # Compare scale-independent silhouettes, allowing for padding around thumbnails.
    if min(np.std(small), np.std(candidate)) < 16:
        return 0.
    pad = cv2.copyMakeBorder(small, 10, 10, 10, 10, cv2.BORDER_CONSTANT, value=int(small[0, 0]))
    score = cv2.matchTemplate(pad, candidate, cv2.TM_CCOEFF_NORMED)
    return float(cv2.minMaxLoc(score)[1])


def _position(line, rect):
    x, y, w, h = rect
    return [round(v, 5) for v in (x+w*line["x"], y+h*line["y"], w*line["w"], h*line["h"])]


def _nearest_distinct(items, seconds=4, maximum=4):
    distinct = []
    for row in items:
        if all(abs(row["at"]-x["at"]) >= seconds for x in distinct):
            distinct.append(row)
            if len(distinct) >= maximum:
                break
    return distinct


def _recurring(frames, matches, step):
    """Look for the same visible title coming back after play, without naming a screen."""
    runs, seen = [], set()
    for term in sorted(matches, key=lambda s: (-len(s), s)):
        for first in matches[term][:2]:
            rect = first["box"]
            if (len(term) < 3 or rect[2] < .09 or not .023 <= rect[3] <= .24
                    or rect[1] > .4 or tuple(rect) in seen or len(seen) >= 5):
                continue
            seen.add(tuple(rect))
            ref = crop(frames[first["at"]//step], rect)
            if np.std(ref) < 22:
                continue
            spans = []
            for n, frame in enumerate(frames):
                sample = crop(frame, rect)
                if np.std(sample) < 20 or cv2.matchTemplate(sample, ref, cv2.TM_CCOEFF_NORMED)[0, 0] < .90:
                    continue
                if spans and n*step <= spans[-1][1]+step:
                    spans[-1][1] = n*step
                else:
                    spans.append([n*step, n*step])
            if len(spans) > 1:
                runs.append({"match": term, "box": rect, "windows": spans[:16]})
    return runs


def _scan(settings, folder, plan, terms, refs):
    media = plan["media"]
    game = plan["genre"] == "horror"
    step = max(1, math.ceil(media["duration_ms"]/450000))
    # A clue can appear and disappear between two menu samples. Interleave
    # detail checks in the same decode without doubling the OCR workload.
    stride = 2 if game else 1
    args = [str(settings.ffmpeg_exe), "-nostdin", "-loglevel", "error", "-protocol_whitelist", "file",
            "-noautorotate", "-i", plan["source"], "-an", "-sn", "-vf",
            f"fps={stride}/{step}:round=up,scale='min(1920,iw)':-2", "-frames:v", str(450*stride),
            "-threads", "2", "-q:v", "3", str(folder/"sample-%04d.jpg")]
    subprocess.run(args, timeout=600, capture_output=True, check=True)
    paths, mapping, details, similar = [], [], [], defaultdict(list)
    previous, landmarks = None, []
    samples = sorted(folder.glob("sample-*.jpg"))
    for i, p in enumerate(samples):
        at = i*step//stride if i % stride == 0 else i*step/stride
        frame = cv2.imdecode(np.frombuffer(p.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
        if game:
            for box in dark_details(frame):
                details.append({"at": at, "box": box, **(highlight_position(frame, box) or {})})
            if i % stride:
                continue
        rect = (0., 0., 1., 1.)
        panels = boxes(frame) if game or refs else []
        image_for_ocr = frame
        if game:
            landmarks.append(cv2.cvtColor(cv2.resize(frame, (480, 270), interpolation=cv2.INTER_AREA),
                                          cv2.COLOR_BGR2GRAY))
            # Give text inside a small game or device the full OCR canvas.
            panel = next((b for b in panels if .13 < b[2] < .75 and .1 < b[3] < .7), None)
            if panel:
                rect = panel
                image_for_ocr = ocr_panel(crop(frame, panel))
                p = p.with_name("detail-"+p.name)
                p.write_bytes(cv2.imencode(".jpg", image_for_ocr, [cv2.IMWRITE_JPEG_QUALITY, 93])[1].tobytes())
        elif refs:
            for idx, (shape, ref) in refs.items():
                h, w = shape
                for panel in panels:
                    cw, ch = panel[2]*media["width"], panel[3]*media["height"]
                    if min(cw/w, ch/h) < 1.5 or not .78 <= cw*h/(ch*w) <= 1.28:
                        continue
                    score = _similarity(ref, _thumb(crop(frame, panel)))
                    if score >= .78:
                        similar[str(idx)].append({"at": at, "box": panel, "similarity": round(score, 3)})
        # Identical menus are common. Keep a heartbeat to retain later occurrences,
        # and never suppress the independent dark-detail or thumbnail passes.
        tiny = cv2.resize(image_for_ocr, (480, 270), interpolation=cv2.INTER_AREA)
        if (previous is not None and previous.shape == tiny.shape and at-mapping[-1][0] < 4
                and np.count_nonzero(cv2.absdiff(previous, tiny) > 8) < 16):
            continue
        previous = tiny
        paths.append(p)
        mapping.append((at, rect))
    matches = defaultdict(list)
    result = recognized(paths) if terms else None
    for (at, rect), lines in zip(mapping, result or []):
        for line in lines:
            # Return only strings already in the submitted brief. The raw OCR never leaves this call.
            tokens = _words(re.sub(r"\s", "", line["text"][:220])) & terms
            for term in tokens:
                if any(term != other and term in other for other in tokens):
                    continue
                matches[term].append({"at": at, "box": _position(line, rect)})
    details.sort(key=lambda d: (not d.get("placement"), d["at"]))
    details = sorted(_nearest_distinct(details, 2, 24), key=lambda d: d["at"])
    return {"step_s": step, "sample_count": len(samples[::stride]),
            "dark_step_s": step/stride if game else None, "dark_samples": len(samples) if game else 0,
            "ocr_samples": len(mapping) if result is not None else 0, "ocr": result is not None,
            "returns": _recurring(landmarks, matches, step) if game else [],
            "matches": {k: _nearest_distinct(v, 2, 12) for k, v in sorted(matches.items())},
            "larger": {k: _nearest_distinct(sorted(v, key=lambda r: -r["similarity"]), 8, 3)
                       for k, v in similar.items()}, "dark": details}


def suggestions(settings, folder, plan, references, *, explicit=False, cache_only=False):
    """One bounded offline pass per recording and text set. Never cache unrequested screen text."""
    if not explicit and (len(plan["shots"]) < 4 or plan["media"]["duration_ms"] < 15000):
        return {}
    lines = {r["index"]: r.get("caption_text", r["fact"]["line"]) for r in plan["shots"]}
    queries = {i: _words(s) for i, s in lines.items()}
    for row in plan["shots"]:
        queries[row["index"]].update(_words(row["fact"].get("on_screen", "")))
    terms = set().union(*queries.values())
    refs = {i: (frame.shape[:2], _thumb(frame)) for i, frame in references.items() if min(frame.shape[:2]) < 180}
    identities = {k: [shape, hashlib.sha256(thumb.tobytes()).hexdigest()] for k, (shape, thumb) in refs.items()}
    identity = {k: plan["media"].get(k) for k in ("duration_ms", "width", "height", "bytes", "mtime_ns")}
    def cache(ids):
        key = json.dumps([5 if plan["genre"] == "horror" else 3, plan["source"], identity,
                          plan["genre"], sorted(terms), ids], sort_keys=True)
        return settings.work_root/"screen-lookups"/(hashlib.sha256(key.encode()).hexdigest()+".json")

    data, base = cache(identities), cache({})
    try:
        if data.is_file():
            found = json.loads(data.read_text(encoding="utf-8"))
        elif cache_only:
            if not base.is_file():
                return {}
            found = json.loads(base.read_text(encoding="utf-8"))
            found["larger"] = {}
        else:
            with TemporaryDirectory(dir=folder) as tmp:
                if refs and base.is_file():
                    found = json.loads(base.read_text(encoding="utf-8"))
                    found["larger"] = _scan(settings, Path(tmp), plan, set(), refs)["larger"]
                else:
                    found = _scan(settings, Path(tmp), plan, terms, refs)
            if found["ocr"]:
                data.parent.mkdir(parents=True, exist_ok=True)
                if refs and not base.exists():
                    with atomic_text_writer(base) as out:
                        json.dump({**found, "larger": {}}, out, ensure_ascii=False)
                with atomic_text_writer(data) as out:
                    json.dump(found, out, ensure_ascii=False)
        hints = []
        for row in plan["shots"]:
            i, fact = row["index"], row["fact"]
            tokens = [k for k in queries[i] if k in found["matches"]]
            tokens.sort(key=lambda k: (-(len(k)+int(k in fact["label"])), len(found["matches"][k]), k))
            for k in tokens[:2]:
                hits = found["matches"][k]
                hints.append({"index": i, "match": k, "candidates": _nearest_distinct(hits, 5, 5)})
        return {"sample_step_s": found["step_s"], "sample_count": found["sample_count"], "ocr": found["ocr"],
                "recurring_regions": found["returns"],
                "dark_step_s": found.get("dark_step_s"), "dark_samples": found.get("dark_samples", 0),
                "ocr_samples": found["ocr_samples"],
                "larger_candidates": found["larger"], "dark_candidates": found["dark"], "text_candidates": hints,
                "guidance": "候选仅用于回看原片。at 为原片约秒数，box 为所在文字行或区域。较清晰候选按原镜号列出。"
                            "亮点的 placement 是相对于 panel 矩形的位置。请核对矩形是否对应文案里的参照物。"
                            "recurring_regions 仅表示文字区域外观重复，windows 为连续命中的首末取样秒。"
                            "不要直接入轨，先用小窗口核实原件、时码、前后因果和隐私范围。"}
    except (OSError, subprocess.SubprocessError, cv2.error, ValueError, IndexError, TypeError, KeyError):
        return {"guidance": "未取得全片候选，请用 inspect_screen_recording 的时段精查核实。"}
