"""Keep shot-wide captions and complete animated groups clear of faces."""
from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import Counter, defaultdict
from itertools import product
from math import ceil, cos, radians, sin
from pathlib import Path
from threading import local
from unicodedata import east_asian_width

import cv2
import numpy as np

from .production_graphics import ProductionError


_thread = local()
FACE_PADDINGS = ((.13, .20), (.05, .08), (0., 0.))


def _detect(frame):
    if not hasattr(_thread, "detector"):
        xml = Path(cv2.data.haarcascades) / "haarcascade_frontalface_default.xml"
        _thread.detector = cv2.CascadeClassifier(str(xml))
        if _thread.detector.empty():
            raise ProductionError("无法加载本机人脸检测模型")
    h, w = frame.shape[:2]
    scale = min(1, 480 / max(w, h))
    preview = cv2.resize(frame, (max(1, round(w * scale)), max(1, round(h * scale))), interpolation=cv2.INTER_AREA)
    gray = cv2.equalizeHist(cv2.cvtColor(preview, cv2.COLOR_BGR2GRAY))
    h, w = gray.shape
    return [(int(x) / w, int(y) / h, int(x + dx) / w, int(y + dy) / h)
            for x, y, dx, dy in _thread.detector.detectMultiScale(gray, 1.1, 5, minSize=(18, 18))]


def _confirm_lower_box(frame, box):
    """A second cascade at a larger scale, only for ambiguous lower-body hits."""
    if not hasattr(_thread, "confirmation"):
        _thread.confirmation = [
            cv2.CascadeClassifier(str(Path(cv2.data.haarcascades) / f"haarcascade_{name}.xml"))
            for name in ("frontalface_alt2", "eye_tree_eyeglasses")
        ]
    face, eye = _thread.confirmation
    if face.empty() or eye.empty():
        return True
    h, w = frame.shape[:2]
    l, t, r, b = box
    dx, dy = .45 * (r - l), .45 * (b - t)
    crop = frame[max(0, round((t - dy) * h)):round((b + dy) * h),
                 max(0, round((l - dx) * w)):round((r + dx) * w)]
    if not crop.size or (r - l) * w < 24:
        return True
    zoom = 150 / ((r - l) * w)
    roi = cv2.resize(crop, None, fx=zoom, fy=zoom, interpolation=cv2.INTER_AREA)
    gray = cv2.equalizeHist(cv2.cvtColor(roi, cv2.COLOR_BGR2GRAY))
    return (len(face.detectMultiScale(gray, 1.1, 4, minSize=(80, 80))) > 0
            or len(eye.detectMultiScale(gray, 1.1, 4, minSize=(20, 20))) > 0)


def _speaker_boxes(frame, boxes):
    # Only question a lower detection if a plausible presenter is also present.
    # Side-by-side speakers and solitary faces stay under the original protection.
    if len(boxes) < 2 or not any((t+b)/2 < .48 and b-t >= .10 for _, t, _, b in boxes):
        return boxes
    return [box for box in boxes if (box[1] + box[3]) / 2 < .54 or _confirm_lower_box(frame, box)]


def _check_isolated_box(clip, samples):
    # A single raised hand can pass both detectors. Look on both sides of an
    # isolated hit, retaining the box in ambiguous or unreadable footage.
    if len(samples) < 5:
        return samples
    out = list(samples)
    for i, (at, size, boxes) in enumerate(samples[1:-1], 1):
        if len(boxes) != 2 or len(samples[i-1][2]) != 1 or len(samples[i+1][2]) != 1:
            continue
        main, low = sorted(boxes, key=lambda box: box[1] + box[3])
        if (main[1]+main[3]) / 2 >= .48 or (low[1]+low[3]) / 2 < .54:
            continue
        step = 120_000 / clip["source_duration"]
        if not 0 < at - step < at + step < 1:
            continue
        nearby = [_detect(img) for _, img in video_range_frames(clip, (at-step, at+step))]
        if len(nearby) == 2 and all(len(row) == 1 and (row[0][1]+row[0][3])/2 < .48 for row in nearby):
            out[i] = at, size, [main]
    return out


def _sample(clip, *, speaker=False):
    """Source-normalized boxes, indexed by the fraction of the visible clip elapsed."""
    if clip.get("stock_shot_id"):
        return []
    path = Path(clip["source"])
    if path.suffix.lower() in {".png", ".jpg", ".jpeg", ".bmp", ".webp", ".tif", ".tiff"}:
        frame = cv2.imdecode(np.fromfile(path, np.uint8), cv2.IMREAD_COLOR)
        if frame is None:
            return []
        return [(0.5, frame.shape[:2], _detect(frame))]
    count = max(3, min(90, ceil(clip["source_duration"] / 750_000)))
    fractions = [(i + .5) / count for i in range(count)]
    if speaker:
        # Include the actual first and last visible frames when matching a splice.
        fractions[0] = 0.
        fractions[-1] = max(0., 1 - 1_000_000 / (30 * clip["source_duration"]))
    samples = []
    for pos, frame in video_range_frames(clip, fractions):
        found = _detect(frame)
        samples.append((pos, frame.shape[:2], _speaker_boxes(frame, found) if speaker else found))
    return _check_isolated_box(clip, samples) if speaker else samples


def video_range_frames(clip, fractions):
    capture = cv2.VideoCapture(str(clip["source"]))
    try:
        capture.set(cv2.CAP_PROP_ORIENTATION_AUTO, 1)
        # editing_clip creates CFR proxies. Re-seeking to the previous keyframe for
        # every sample repeatedly decodes the same GOP. Keep original/VFR media on
        # timestamp seeks, and only advance sequentially between nearby CFR samples.
        rate = clip.get("_caption_proxy_fps")
        if type(rate) is not int or rate <= 0 or capture.get(cv2.CAP_PROP_FPS) != rate:
            rate = None
        cursor = None
        for pos in fractions:
            ms = (clip["source_start"] + pos * clip["source_duration"]) / 1000
            target = int(ms * rate / 1000 + .5) if rate else None
            if (cursor is None or not 0 <= target - cursor < 2 * rate
                    or not all(capture.grab() for _ in range(target - cursor))):
                capture.set(cv2.CAP_PROP_POS_MSEC, ms)
            ok, frame = capture.read()
            cursor = None
            if ok and rate and capture.get(cv2.CAP_PROP_POS_FRAMES) == target + 1:
                cursor = target + 1
            if ok:
                yield pos, frame
    finally:
        capture.release()


def _screen_faces(clip, start, end, width, height, cache, *, padding=(.13, .20), sample_margin=1.):
    key = (clip["source"], clip["source_start"], clip["source_duration"], bool(clip.get("stock_shot_id")))
    if key not in cache:
        cache[key] = _sample(clip)
    samples = cache[key]
    if not samples:
        return [], False
    # Include neighbouring samples when a caption is shorter than the sampling interval.
    first = (start - clip["start"]) / clip["duration"]
    last = (end - clip["start"]) / clip["duration"]
    margin = sample_margin / len(samples)
    nearby = [s for s in samples if first - margin <= s[0] <= last + margin]
    if not nearby:
        nearby = [min(samples, key=lambda s: max(first - s[0], s[0] - last, 0))]
    boxes = []
    for pos, (h, w), faces in nearby:
        transform = clip.get("clip", {})
        if clip.get("_speaker_path"):
            # Use the moving camera's source clock, not its initial pose.
            transform = transform.copy()
            for key, prop in (("uniform_scale", "scale_x"), ("position_x", "transform_x"),
                              ("position_y", "transform_y")):
                points = [k for k in clip["keyframes"] if k["property"] == key]
                transform[prop] = float(np.interp(clip["source_start"] + pos * clip["source_duration"],
                                                  [k["time"] for k in points], [k["value"] for k in points]))
            transform["scale_y"] = transform["scale_x"]
        if clip.get("panel_rect"):
            x, y, dw, dh = clip["panel_rect"]
        else:
            fit = min(width / w, height / h)
            dw, dh = w * fit * transform.get("scale_x", 1), h * fit * transform.get("scale_y", 1)
            x = (width * (1 + transform.get("transform_x", 0)) - dw) / 2
            y = (height * (1 - transform.get("transform_y", 0)) - dh) / 2
        for l, t, r, b in faces:
            # Include forehead, chin and a little room around animated glyphs.
            mx, my = (r - l) * dw * padding[0], (b - t) * dh * padding[1]
            boxes.append((x + l * dw - mx, y + t * dh - my, x + r * dw + mx, y + b * dh + my))
    return boxes, True


def _text_box(item, width, height):
    style, pos = item["style"], item["clip"]
    em = style["size"] * item.get("_speaker_em", min(width, height) / 144)
    limit = width * style.get("max_line_width", .9)
    lines = [max(em, em * sum(1 if east_asian_width(c) in "WFA" else .72 for c in line))
             for line in item["text"].split("\n")]
    w = min(limit, max(lines)) + .30 * em
    h = em * (1.35 * sum(max(1, ceil(line / limit)) for line in lines) + .35)
    angle = radians(pos.get("rotation", 0))
    w *= pos.get("scale_x", 1)
    h *= pos.get("scale_y", 1)
    if item.get("portable_caption_transform"):
        keyframes = item["keyframes"]
        turn = max(abs(key["value"]) for key in keyframes if key["property"] == "rotation")
        scale = max(key["value"] for key in keyframes if key["property"] in ("scale_x", "scale_y"))
        travel = sin(radians(turn))
        w, h = (w + h * travel) * scale, (h + w * travel) * scale
    else:
        w, h = w * abs(cos(angle)) + h * abs(sin(angle)), w * abs(sin(angle)) + h * abs(cos(angle))
        if "_speaker_em" in item:
            scale = max([1.] + [k["value"] for k in item.get("keyframes", []) if k["property"] == "uniform_scale"])
            w *= scale
            h *= scale
    cx, cy = (1 + pos.get("transform_x", 0)) * width / 2, (1 - pos["transform_y"]) * height / 2
    rise = .72 * em if item.get("portable_caption_transform") and (item.get("portable_animation") or {}).get("kind") == "rise" else 0
    return cx - w / 2, cy - h / 2, cx + w / 2, cy + h / 2 + rise


def _shift(bounds, faces, region):
    return _shift_boxes([bounds], faces, region)


def face_center(box):
    """Keep the center visible when an overlay may graze the face edges."""
    l, t, r, b = box
    mx, my = .32 * (r - l), .30 * (b - t)
    return l + mx, t + my, r - mx, b - my


def _shift_boxes(boxes, faces, region, *, faces_by_box=None):
    checks = list(zip(boxes, [faces] * len(boxes) if faces_by_box is None else faces_by_box, strict=True))
    l, t = min(box[0] for box in boxes), min(box[1] for box in boxes)
    r, b = max(box[2] for box in boxes), max(box[3] for box in boxes)
    left, top, right, bottom = region
    if r - l > right - left + 1e-6 or b - t > bottom - top + 1e-6:
        return None
    dx = {0., left - l, right - r}
    dy = {0., top - t, bottom - b}
    if left <= l and top <= t and r <= right and b <= bottom and all(
        br <= x1 or bl >= x2 or bb <= y1 or bt >= y2
        for (bl, bt, br, bb), obstacles in checks for x1, y1, x2, y2 in obstacles
    ):
        return 0., 0.
    for (bl, bt, br, bb), obstacles in checks:
        for x1, y1, x2, y2 in obstacles:
            dx.update((x1 - br, x2 - bl))
            dy.update((y1 - bb, y2 - bt))
    xs = [x for x in dx if left-l-1e-6 <= x <= right-r+1e-6]
    ys = [y for y in dy if top-t-1e-6 <= y <= bottom-b+1e-6]
    for x, y in sorted(product(xs, ys), key=lambda p: (abs(p[0])*2 + abs(p[1]), abs(p[0]), -p[1], p[0])):
        if all(br+x <= x1+1e-6 or bl+x >= x2-1e-6 or bb+y <= y1+1e-6 or bt+y >= y2-1e-6
               for (bl, bt, br, bb), obstacles in checks for x1, y1, x2, y2 in obstacles):
            return x, y
    return None


def _caption_scenes(tracks):
    layers = {t["name"]: t["segments"] for t in tracks if t["type"] == "video"}
    clips = [s for name in ("主画面", "补充镜头", "补充镜头人物", "白边人物", "分镜主讲前景") for s in layers.get(name, [])
             if not (name == "补充镜头" and s.get("_caption_outside_panel"))]
    cuts = sorted({t for s in clips for t in (s["start"], s["start"] + s["duration"])})
    scenes = []
    for a, b in zip(cuts, cuts[1:]):
        # The speaker panel takes precedence over B-roll, and full B-roll over the primary shot.
        clip = next((s for s in reversed(clips) if s["start"] <= a < s["start"] + s["duration"]), None)
        if scenes and clip is scenes[-1][2]:
            scenes[-1] = (scenes[-1][0], b, clip)
        else:
            scenes.append((a, b, clip))
    return scenes


def protect_captions(items, tracks, width, height, *, cache=None):
    """Find a stable baseline for each composition and a shared offset for each animation."""
    scenes = _caption_scenes(tracks)
    foreground_ids = {id(s) for t in tracks if t["name"] == "白边人物" for s in t["segments"]}
    cuts = [a for a, _, _ in scenes] + ([scenes[-1][1]] if scenes else [])
    run_ids = []
    previous_talk = False
    for index, (_, _, clip) in enumerate(scenes):
        talk = bool(clip and clip.get("_caption_talk") and not clip.get("panel_rect"))
        run_ids.append(run_ids[-1] if talk and previous_talk else index)
        previous_talk = talk
    run_sizes = Counter(run_ids)
    card_ranges = []
    for track in tracks:
        for segment in track["segments"]:
            if segment.get("_point_overlay") and segment.get("panel_rect"):
                x, y, w, h = segment["panel_rect"]
                card_ranges.append((segment["start"], segment["start"] + segment["duration"], (x, y, x + w, y + h)))
    groups = defaultdict(list)
    exclusions = defaultdict(set)
    regions = {}
    dialogue_tops = {}
    fixed_runs = {}
    reset = {}
    for item in sorted(items, key=lambda s: s["start"]):
        start = item["start"]
        end = start + item["duration"]
        boxes = item.pop("_caption_exclusions", [])
        animation = item.pop("_caption_animation_group", None)
        animation_end = item.pop("_caption_animation_end", end)
        region = item.pop("_caption_region", None)
        topic = item.pop("_speaker_topic", None)
        item.pop("_caption_card_band", None)
        dialogue_top = item.pop("_caption_dialogue_top", None)
        reset[id(item)] = (item.pop("_caption_cue_end", end),
                           item.pop("_caption_base_y", (item.get("clip") or {}).get("transform_y", -.74)))
        first_scene = bisect_right(cuts, start) - 1
        last_scene = bisect_left(cuts, end) - 1
        same_full_run = (0 <= first_scene <= last_scene < len(run_ids) and
                         run_ids[first_scene] == run_ids[last_scene] and run_sizes[run_ids[first_scene]] > 1)
        if not item.pop("_adaptive_caption", False) and not (animation is None and same_full_run):
            continue
        item["clip"] = {"transform_y": -.74, **(item.get("clip") or {})}
        if animation is None:
            talk = 0 <= first_scene < len(scenes) and bool(scenes[first_scene][2] and
                   scenes[first_scene][2].get("_caption_talk") and not scenes[first_scene][2].get("panel_rect"))
            origin = (("talk", region, topic) if talk else
                      (item["clip"].get("transform_x", 0), item["clip"]["transform_y"], region))
            first_scene = run_ids[first_scene] if talk else first_scene
            if talk and 0 <= last_scene < len(run_ids):
                last_scene = run_ids[last_scene]
            # A line that spans a cut connects the two runs so it cannot jump mid-phrase.
            run_start, previous_scene = fixed_runs.get(origin, (start, -1))
            if first_scene > previous_scene:
                run_start = start
            fixed_runs[origin] = run_start, max(last_scene, previous_scene)
            key = ("fixed", origin, run_start)
        else:
            key = ("animated", animation, animation_end, region)
        groups[key].append(item)
        regions[key] = region
        if dialogue_top is not None:
            dialogue_tops[key] = dialogue_top
        exclusions[key].update((l * width, t * height, r * width, b * height) for l, t, r, b in boxes)
    report = {"groups": len(groups), "moved_groups": 0, "sampled_groups": 0, "groups_with_faces": 0, "review": []}
    if cache is None:
        cache = {}
    dropped = set()
    for key, group in groups.items():
        start = min(s["start"] for s in group)
        end = max(s["start"] + s["duration"] for s in group)
        faces, panels = [], []
        soft_faces, centers = [], []
        sampled = bool(cuts and cuts[0] <= start and end <= cuts[-1])
        for a, b, clip in scenes[max(0, bisect_right(cuts, start) - 1):bisect_left(cuts, end)]:
            if clip is None:
                sampled = False
                continue
            span = (clip, max(a, start), min(b, end), width, height, cache)
            found, ok = (_screen_faces(*span, padding=FACE_PADDINGS[0], sample_margin=.5)
                         if key[0] == "animated" else _screen_faces(*span))
            sampled &= ok
            faces.extend(found)
            if found and key[0] == "animated":
                soft, _ = _screen_faces(*span, padding=FACE_PADDINGS[1], sample_margin=.5)
                raw, _ = _screen_faces(*span, padding=FACE_PADDINGS[2], sample_margin=.5)
                soft_faces.extend(soft)
                centers.extend(face_center(face) for face in raw)
            # The portrait and rounded face frame locate the face without confining dialogue to the frame.
            panels.append((0, 0, width, height) if id(clip) in foreground_ids or clip.get("_caption_outside_panel")
                          else clip.get("panel_rect") or (0, 0, width, height))
        if sampled:
            report["sampled_groups"] += 1
        else:
            report["review"].append({"start_us": start, "end_us": end, "code": "unreadable",
                                     "reason": "画面需要在剪映中复核"})
        if not panels:
            continue
        if faces:
            report["groups_with_faces"] += 1
        if key[0] == "fixed":
            for item in group[1:]:
                item["clip"] = {**item["clip"], **group[0]["clip"]}
        if (region := regions[key]) is not None:
            l, t, r, b = region
            panels.append((l, t, r - l, b - t))
        rect = (max(p[0] for p in panels), max(dialogue_tops.get(key, 0), *(p[1] for p in panels)),
                min(p[0]+p[2] for p in panels), min(p[1]+p[3] for p in panels))
        faces = list(dict.fromkeys(faces))

        def fit(rows, *, sequence=False):
            boxes = [_text_box(item, width, height) for item in rows]
            hard = [exclusions[key] | {box for a, b, box in card_ranges
                                      if a < item["start"] + item["duration"] and item["start"] < b} for item in rows]

            def search(face_boxes):
                if key[0] == "fixed" and all(blocked == hard[0] for blocked in hard):
                    bounds = (min(b[0] for b in boxes), min(b[1] for b in boxes),
                              max(b[2] for b in boxes), max(b[3] for b in boxes))
                    return _shift(bounds, [*hard[0], *face_boxes], rect)
                return _shift_boxes(boxes, [], rect, faces_by_box=[[*blocked, *face_boxes] for blocked in hard])

            move = search(faces)
            if key[0] == "animated" and faces:
                if move == (0., 0.):
                    return move
                candidates = [move, search(list(dict.fromkeys(soft_faces))), search(list(dict.fromkeys(centers)))]
                move = min((offset for offset in candidates if offset is not None),
                           key=lambda pos: abs(pos[0]) * 2 + abs(pos[1]), default=None)
                if move is not None or not sequence:
                    return move
            if move is None and faces:
                move = search([face_center(face) for face in faces])
            if move is None and faces:
                move = search([])
                if move is not None:
                    report["review"].append({"start_us": start, "end_us": end, "code": "face_overlap",
                                             "reason": "字幕避开了卡片和文字，需要复看人脸遮挡"})
            return move

        def apply_move(rows, move):
            for row in rows:
                row["clip"] = {**row["clip"], "transform_x": row["clip"].get("transform_x", 0) + 2 * move[0] / width,
                               "transform_y": row["clip"]["transform_y"] - 2 * move[1] / height}

        move = fit(group)
        failed_rows = group
        if move is None and key[0] == "fixed":
            partitions = defaultdict(list)
            for item in group:
                partitions[bisect_right(cuts, item["start"])].append(item)
            if len(partitions) > 1:
                moves = [(rows, fit(rows)) for rows in partitions.values()]
                if all(offset is not None for _, offset in moves):
                    for rows, offset in moves:
                        apply_move(rows, offset)
                    report["review"].append({"start_us": start, "end_us": end, "code": "caption_reanchor",
                                             "reason": "切点两侧无法共用字幕位置，已按各自的可读空间落位"})
                    report["moved_groups"] += 1
                    continue
                failed_rows = [item for rows, offset in moves if offset is None for item in rows]
        if move is None and key[0] == "animated":
            plain = []
            for item in group:
                cue_end, base_y = reset[id(item)]
                duration = min(item["duration"], cue_end - item["start"])
                if duration <= 0:
                    dropped.add(id(item))
                    continue
                item["duration"] = duration
                item["clip"] = {"transform_x": 0, "transform_y": base_y}
                if item.pop("portable_caption_transform", False):
                    item.pop("keyframes", None)
                if "animations" in item:
                    item["animations"] = [{**entry, "duration": min(entry["duration"], duration)} for entry in item["animations"]]
                if isinstance(item.get("portable_animation"), dict):
                    entry = item["portable_animation"]
                    item["portable_animation"] = {**entry, "duration_us": min(entry["duration_us"], duration)}
                plain.append(item)
            if not plain:
                continue
            group = plain
            failed_rows = plain
            move = fit(group, sequence=True)
            if move is not None:
                report["review"].append({"start_us": start, "end_us": end, "code": "caption_sequence",
                                         "reason": "此组按原声逐句显示，保留可读区域"})
        if move is None:
            reason = ("字幕放不进预留区，请按原声缩短单屏文字"
                      if region is not None else "字幕整组空间不足，请缩短文字或调整人物构图")
            report["review"].append({"start_us": min(item["start"] for item in failed_rows),
                                     "end_us": max(item["start"] + item["duration"] for item in failed_rows),
                                     "code": "no_safe_space",
                                     "reason": reason})
        elif move != (0., 0.):
            apply_move(group, move)
            report["moved_groups"] += 1
    if dropped:
        items[:] = [item for item in items if id(item) not in dropped]
    for item in items:
        item.pop("_speaker_em", None)
    return report
