"""Native, topic-led talking head treatment. No bitmap overlays or rendered templates."""
from __future__ import annotations

import json
import math
from pathlib import Path
from statistics import median
from unicodedata import east_asian_width

import cv2
import numpy as np
from pyJianYingDraft import FontType

from .caption_faces import _sample, video_range_frames
from .draft_ops import native_position_keys
from .production_graphics import ProductionError
from .scene_continuity import DIVISION_BAND, UPPER_BAND
from .scene_product import EXAMPLE_BAND, EXAMPLE_BASELINE
from .production_styles import (
    SPEAKER_DISPLAY, SPEAKER_FONT, SPEAKER_HIGHLIGHT, SPEAKER_SECONDARY, jianying_font_file,
)


def _clock(frame):
    return round(frame * 1_000_000 / 30)


def _align_targets(items):
    """The native renderer samples frame n at floor(n * 1e6 / 30) microseconds.

    Nearest rounding can miss that sample by 1 µs and defer the picture
    or caption by one frame. Snap shared edges together, never round
    individual lengths. Leave source, keyframe and sound clocks untouched.
    """
    def at(t):
        return round(t * 30 / 1_000_000) * 1_000_000 // 30

    for item in items:
        first = at(item["start"])
        last = at(item["start"] + item["duration"])
        if first >= last:
            raise ProductionError("口播画面或字幕不足一帧，请检查原始时码")
        item.update(start=first, duration=last - first)
        if "_caption_cue_end" in item:
            item["_caption_cue_end"] = at(item["_caption_cue_end"])


def _key(prop, at, value):
    return {"property": prop, "time": at, "value": round(value, 6)}


def _subject(samples):
    """Require one persistent, prominent face. Never reframe on a lone spurious detection."""
    faces = []
    bottom_hits = 0
    for _, _, found in samples:
        usable = sorted((b for b in found if b[3] - b[1] >= .085), key=lambda b: b[3] - b[1], reverse=True)
        if usable:
            if len(usable) > 1 and usable[1][3] - usable[1][1] > .72 * (usable[0][3] - usable[0][1]):
                # Sporadic detections by the very bottom edge must not restart
                # a shot. They remain protected in the caption safety pass.
                if len(usable) > 2 or usable[1][1] < .76:
                    return None
                bottom_hits += 1
            faces.append(usable[0])
    if len(faces) < max(2, math.ceil(len(samples) * .6)) or bottom_hits * 2 >= len(samples):
        return None
    xs = [(b[0] + b[2]) / 2 for b in faces]
    ys = [(b[1] + b[3]) / 2 for b in faces]
    if max(xs) - min(xs) > .26 or max(ys) - min(ys) > .16:
        return None
    if not all(.1 < t < b < .64 and .03 < l < r < .97 for l, t, r, b in faces):
        return None
    return median(xs), median(ys), faces


def _camera(clip, plan, subject, previous):
    """Frame the subject, not the raw frame centre. Video key times are on the source clock."""
    cx, cy, faces = subject
    length = plan["frames"][1] - plan["frames"][0]
    if length < 24:
        return None
    # One gesture per topic. An ordinary take splice neither restarts the push
    # nor receives a transition. Match the prior screen centre and apparent size.
    follow = plan["join"] == "continue"
    sustain = plan["join"] == "subtopic" and plan.get("continuous_framing")
    face_height = median(b - t for l, t, r, b in faces)
    if follow:
        if not previous:
            return None
        # Use the last visible frame and first incoming frame, not the median
        # location of two long takes. Keep a continuous source pixel-aligned.
        l, t, r, b = faces[0]
        cx, cy = (l + r) / 2, (t + b) / 2
        zoom = min(1.28, max(1., previous["height"] / (b - t)))
        target_x, target_y = previous["centre"]
        if plan.get("continuous_source"):
            zoom = previous["end_pose"][0]
        keys = [(0, zoom), (length - 1, zoom)]
    elif sustain:
        # A chapter mark in a continuous answer is not a new camera angle.
        if not previous:
            return None
        keys = [(0, previous["end_pose"][0]), (length - 1, previous["end_pose"][0])]
    else:
        target_x, target_y = .5, .347
        if plan["join"] == "subtopic":
            prior = previous["scale"][-1] if previous else 1.1
            keys = [(0, 1.105), (length - 1, 1.14)] if prior >= 1.18 else [(0, 1.235), (length - 1, 1.26)]
        elif plan["join"] == "opening" and plan.get("continuous_framing"):
            keys = [(0, 1.12), (length - 1, 1.20)]
        elif plan["join"] == "opening":
            keys = [(0, 1.12), (6, 1.213), (12, 1.20), (length - 1, 1.235)]
        elif plan["role"] == "claim":
            keys = [(0, 1.105), (length - 1, 1.175)]
        elif plan["role"] == "condition":
            keys = [(0, 1.225), (length - 1, 1.185)]
        else:
            keys = [(0, 1.15), (length - 1, 1.115)]
    # Limit extreme close-ups and avoid exposing the canvas beyond the video.
    ceiling = min(1.32, .224 / face_height)
    if ceiling < 1.035:
        return None
    poses = []
    for frame, z in keys:
        if sustain or (follow and plan.get("continuous_source")):
            if z > ceiling:
                return None
            z, dx, dy = previous["end_pose"]
        else:
            z = min(ceiling, z)
            margin = max(0., z - 1.012)
            dx = min(margin, max(-margin, 2 * (target_x - .5 - (cx - .5) * z)))
            dy = min(margin, max(-margin, 2 * (.5 + (cy - .5) * z - target_y)))
        for l, t, r, b in faces:
            if (.5 + (l - .5) * z + dx / 2 < .04 or .5 + (r - .5) * z + dx / 2 > .96
                    or .5 + (t - .5) * z - dy / 2 < .155 or .5 + (b - .5) * z - dy / 2 > .56):
                return None
        poses.append((frame, z, dx, dy))
    _, s, x, y = poses[0]
    clip["clip"] = {"scale_x": s, "scale_y": s, "transform_x": x, "transform_y": y}
    clip["_speaker_path"] = True
    clip["keyframes"] = [_key(k, clip["source_start"] + round(clip["source_duration"]*f/length), v)
                         for f, scale, dx, dy in poses
                         for k, v in (("uniform_scale", scale), ("position_x", dx), ("position_y", dy))]
    def edge(face, pose):
        l, t, r, b = face
        _, scale, dx, dy = pose
        return [.5 + ((l+r)/2 - .5) * scale + dx/2, .5 + ((t+b)/2 - .5) * scale - dy/2], (b-t)*scale

    centre, height = edge(faces[-1], poses[-1])
    return {"centre": centre, "height": height, "entry": edge(faces[0], poses[0]),
            "clear_edges": all(.216 <= .5 + (l-.5)*z + dx/2 and .5 + (r-.5)*z + dx/2 <= .784
                               for l, _, r, _ in faces for _, z, dx, _ in poses),
            "end_pose": poses[-1][1:], "scale": [round(p[1], 4) for p in poses],
            "top": min(.5 + (t - .5) * z - dy / 2 for _, z, _, dy in poses for _, t, _, _ in faces),
            "bottom": max(.5 + (b - .5) * z - dy / 2 for _, z, _, dy in poses for _, _, _, b in faces)}


def _header(tag, index=0):
    """Compact removable native label. Only the text area has a background."""
    start, end, text = tag["at"], tag["end"], tag["text"]
    pair = tag["kind"] == "pair"
    if pair and index:
        start, text = start + 3, tag["second"]
    size = min({"question": 16.5, "item": 11.8, "pair": 12.3}.get(tag["kind"], 13.6),
               (61 if pair else 124) / max(1, len(text)))
    mint = tag["kind"] in ("question", "close") or (pair and not index)
    x = (-.4 if not index else .4) if pair else 0.
    if tag["kind"] == "context":
        mint = tag["side"] == 0
        x = -.36 if mint else .36
        size = min(size, 12.)
    y = .766 + (.008 if index else -.008) if pair else .766
    return {"text": text, "font": SPEAKER_DISPLAY, "start": _clock(start), "duration": _clock(end) - _clock(start),
            "style": {"size": size, "color": [.065, .067, .09], "align": 1, "auto_wrapping": False},
            "clip": {"transform_x": x, "transform_y": y, "rotation": -2.6 if tag["kind"] == "question" else 0.},
            "background": {"color": "#7BFFDD" if mint else "#FFE264", "width": .105,
                           "height": .03, "round_radius": .055},
            "keyframes": [_key("uniform_scale", _clock(t), value)
                          for t, value in [(0, .89), (4, 1.042), (8, 1.), (end-start-5, 1.), (end-start-1, .94)]]}


def _choice_headers(tag):
    """Fit the subject and both choices in one top row, matching the caption colours."""
    labels = [tag["text"], *tag["options"]]
    if len(labels) != 3 or any(not 2 <= len(t) <= 4 for t in labels) or sum(map(len, labels)) > 10:
        raise ProductionError("同屏选择需要简短主题和两个已核对的选项")
    # Native background padding scales with this font. Include the peak of
    # the scale animation and leave a gap between rotating neighbours.
    units = [5.7 * len(label) + 4 for label in labels]
    size = min(13.5, 790 / sum(units))
    gap = 42
    cursor = (1080 - sum(units) * size - 2 * gap) / 2
    result = []
    for i, (text, unit) in enumerate(zip(labels, units)):
        width = unit * size
        layer = _header({**tag, "text": text, "at": tag["at"] + i*tag.get("stagger", 0)})
        layer["clip"].update(transform_x=(cursor + width / 2) / 540 - 1, rotation=(0., -2., 2.)[i])
        layer["background"]["color"] = ("#191926", "#FFE264", "#7BFFDD")[i]
        layer["style"]["size"] = round(size, 3)
        if not i:
            layer["style"]["color"] = [1., 1., 1.]
        result.append(layer)
        cursor += width + gap
    return result


def _example_headers(scene):
    """Static reading cues on the example itself. These never overlay the presenter or quote a result."""
    start, end = scene["frames"]
    change = start + scene["product"]["at"]

    def heading(a, b, text, y, size, color, font):
        return {"text": text, "font": font, "start": _clock(a), "duration": _clock(b)-_clock(a),
                "style": {"size": size, "color": color, "align": 1, "auto_wrapping": False},
                "clip": {"transform_x": 0., "transform_y": 1-y/960}}

    return [heading(start, end, "同款示例", 169, 10., [1., .87, .61], SPEAKER_FONT),
            heading(start, change, "看商品本身", 286, 18., [1., .99, .97], SPEAKER_DISPLAY),
            heading(change, end, "看使用场景", 286, 18., [1., .99, .97], SPEAKER_DISPLAY)]


def _division_headers(first, second, recap):
    """Pin each quote to its own image after that part has been spoken."""
    _, mid = first["frames"]
    end = second["frames"][1]
    result = []
    for i, (entry, begin, y) in enumerate(((first, mid, 241), (second, recap, 854))):
        tag = _header(dict(text=entry["label"], kind="division", at=begin, end=end))
        tag["clip"].update(transform_x=-.435, transform_y=1-y/960)
        tag["background"]["color"] = ("#7BFFDD", "#FFE264")[i]
        result.append(tag)
    return result


def _style(line, plan, font, display, baseline):
    """Keep the original native caption, including its clock and complete words."""
    text = line["text"]
    frame = round(line["start"] * 30 / 1e6)
    emphasis = frame in plan["stress"]
    if len(text.splitlines()) > 2:
        return False
    if "\n" in text and len(text) <= 15 and font == SPEAKER_FONT:
        text = line["text"] = text.replace("\n", " ")  # one-for-one, keeps highlight offsets
    face = display if emphasis and max(map(len, text.splitlines())) <= 9 else font
    px = 6.12 if face == SPEAKER_DISPLAY else 5.55 if face == SPEAKER_FONT else 7.5
    units = max(sum(1 if east_asian_width(c) in "WFA" else .74 for c in s) for s in text.splitlines())
    size = min(18.6 if emphasis else 15.2, 886 / max(1., units * px))
    if size < 10.5:
        return False
    line.update(font=face, clip={"transform_y": 1 - 2 * baseline}, _caption_dialogue_top=None,
                _caption_base_y=1 - 2 * baseline, _speaker_topic=plan["topic"], _speaker_em=px,
                _caption_region=(24., 0., 1056., 1640.), _adaptive_caption=True,
                _caption_exclusions=[[0, 0, 1, .19]], portable_serif=False)
    line["style"].update(size=round(size, 3), color=[1., .996, .973], bold=False, auto_wrapping=False)
    line.update(border={"color": [0, 0, 0], "alpha": 1., "width": 37},
                shadow={"color": [0, 0, 0], "alpha": .62, "distance": 5, "diffuse": 4})
    line.pop("animations", None)
    line.pop("portable_animation", None)
    if line.get("highlight_ranges"):
        options = plan.get("options", [])
        second = len(options) == 2 and options[1] in text and options[0] not in text
        line["highlight_color"] = list(SPEAKER_SECONDARY if second else SPEAKER_HIGHLIGHT)
    if emphasis and line["duration"] >= _clock(21):
        line["keyframes"] = [_key("uniform_scale", _clock(t), scale)
                             for t, scale in ((0, .925), (4, 1.04), (8, 1.0))]
    return True


def _topic_parts(main, plans):
    """Split pictures at internal subject changes, never split the continuous voice stem."""
    segments, directions = [], []
    for n, (clip, plan) in enumerate(zip(main, plans), 1):
        first, last = plan["frames"]
        if (not clip.get("_caption_talk") or clip.get("clip") or clip.get("keyframes")
                or _clock(first) != clip["start"] or _clock(last) - _clock(first) != clip["duration"]):
            raise ProductionError("原生口播设计仅用于未另设构图的全屏主讲，请重新装配")
        marks = plan.get("subtopics", [])
        boundaries = [first, *(m["frame"] for m in marks), last]
        for i, (a, b) in enumerate(zip(boundaries, boundaries[1:])):
            if b <= a:
                raise ProductionError("子主题时码必须在口播范围内递增")
            delta = round(clip["source_duration"] * (a-first) / (last-first))
            duration = _clock(b) - _clock(a)
            source_length = round(clip["source_duration"] * (b-first) / (last-first)) - delta
            segments.append({**clip, "start": _clock(a), "duration": duration,
                             "source_start": clip["source_start"] + delta, "source_duration": source_length})
            directions.append({**plan, "frames": [a, b], "take": n,
                               "join": plan["join"] if not i else "subtopic",
                               "topic": plan["topic"] if not i else marks[i-1]["topic"],
                               "tags": [t for t in plan["tags"] if a <= t["at"] < b]})
    main[:] = segments
    return directions


def _edge_picture(clip, pose, outgoing):
    """Project just one in-range frame for a local, low-resolution change test."""
    position = (1 - _clock(1) / clip["source_duration"]) if outgoing else 0.
    frames = list(video_range_frames(clip, (position,)))
    if not frames:
        return None
    small = cv2.resize(frames[0][1], (270, 480), interpolation=cv2.INTER_AREA)
    z, dx, dy = pose
    matrix = np.float32([[z, 0, 135 * (1 - z + dx)], [0, z, 240 * (1 - z - dy)]])
    return cv2.warpAffine(small, matrix, (270, 480))


def _soft_splice(left, right, previous, splice, captions):
    """A two-frame, muted overlap only within a quiet, visibly matched cut.

    Both pictures come from the selected ranges. Nothing is inserted into
    the primary track. Deleting the one overlay track restores the straight cut.
    """
    edge = right["start"]
    if (abs(left["source_duration"] - left["duration"]) > 2
            or abs(right["source_duration"] - right["duration"]) > 2
            or any(c["start"] < edge + _clock(2) and c["start"] + c["duration"] > edge - _clock(2)
                   for c in captions)):
        return []
    incoming = right["clip"]
    pose = (incoming["scale_x"], incoming["transform_x"], incoming["transform_y"])
    before = _edge_picture(left, previous["end_pose"], True)
    after = _edge_picture(right, pose, False)
    if before is None or after is None:
        splice["motion"] = "unreadable"
        return []
    x, y = previous["centre"]
    x, y, h = round(270*x), round(480*y), round(240*previous["height"])
    delta = cv2.absdiff(before, after).max(axis=2)
    # Deliberately conservative thresholds for this vertical, seated setup.
    # A matched face centre alone cannot rule out a change of pose or set.
    head = float(delta[max(0,y-h):y+h, max(0,x-h):x+h].mean())
    lower = float(delta[293:427].mean())
    background = float(delta[40:105].mean())
    splice["image_change"] = dict(head=round(head, 1), lower=round(lower, 1), top=round(background, 1))
    if head > 42 or lower > 42 or background > 24 or splice["height_change"] > .06:
        splice["motion"] = "review"
        return []
    if max(head, lower) < 16:
        splice["motion"] = "small"
        return []

    def layer(clip, at, source_at, z, dx, dy):
        return {"source": clip["source"], "source_start": source_at, "source_duration": _clock(1),
                "volume": 0., "start": at, "duration": _clock(1),
                "clip": {"scale_x": z, "scale_y": z, "transform_x": dx, "transform_y": dy, "alpha": .14},
                **({"beauty": clip["beauty"]} if "beauty" in clip else {})}

    splice.update(motion="moderate", treatment="soft_cut", frames=2, alpha=.14)
    return [layer(right, edge - _clock(1), right["source_start"], *pose),
            layer(left, edge, left["source_start"] + left["source_duration"] - _clock(1), *previous["end_pose"])]


def direct(plans, tracks, captions, cache, width, height, fps, *, scenes=()):
    main = next(t["segments"] for t in tracks if t["name"] == "主画面")
    if (width, height, fps) != (1080, 1920, 30) or not isinstance(plans, list) or len(main) != len(plans):
        raise ProductionError("口播镜头设计需要匹配的 1080×1920、30 fps 取段")
    plans = _topic_parts(main, plans)
    body = SPEAKER_FONT if jianying_font_file(FontType[SPEAKER_FONT].value) else None
    display = SPEAKER_DISPLAY if jianying_font_file(FontType[SPEAKER_DISPLAY].value) else None
    report = {"camera": [], "marks": [], "splices": [], "review": [], "font": body, "display": display}
    if scenes:
        report["illustrations"] = scenes
        report["review"].extend({"at": s["frames"][0]/fps, "reason": s["fallback"]}
                                for s in scenes if "fallback" in s)
        scenes = [s for s in scenes if not s.get("omitted")]
    if not body:
        report["review"].append({"at": 0., "reason": "缺少口播正文字体，沿用普通字幕并检查断行"})
    if not display:
        report["review"].append({"at": 0., "reason": "缺少标题字体，已撤下题签"})
    tags, poses, blends = [], [], []
    inserts = [(s["start"], s["start"] + s["duration"]) for t in tracks if t["type"] == "video"
               and t["name"].startswith("补充镜头") for s in t["segments"]]
    total = round((main[-1]["start"] + main[-1]["duration"]) * fps / 1e6)
    budget = total // 4
    end = -15
    numbered = [tag for plan in plans for tag in plan["tags"] if tag.get("numbered_step")]
    step_layers = []
    for plan, clip in zip(plans, main):
        a, b = plan["frames"]
        i = plan["take"]
        key = (clip["source"], clip["source_start"], clip["source_duration"], False)
        if key not in cache:
            cache[key] = _sample(clip, speaker=True)
        samples = cache[key]
        subject = _subject(samples)
        pose = None
        previous = poses[-1] if poses else None
        splice_cut = plan["join"] == "continue" and not plan.get("continuous_source")
        if splice_cut and (not previous or not previous["visible_exit"] or not subject
                           or samples[0][0] > .001 or subject[2][0] not in samples[0][2]):
            # A median elsewhere in the take is not proof of a match at the cut.
            subject = None
        if subject and all(abs(w / h - width / height) <= .01 for _, (h, w), _ in samples):
            pose = _camera(clip, plan, subject, previous)
            if pose:
                pose["visible_exit"] = samples[-1][0] >= .95 and subject[2][-1] in samples[-1][2]
        poses.append(pose)
        move = "matched" if plan["join"] == "continue" else "topic"
        if plan["join"] == "subtopic" and plan.get("continuous_framing"):
            move = "sustain"
        if not pose:
            move = "original"
            report["review"].append({"take": i, "at": a / fps, "reason": "构图余量不足或人脸不稳定，保留原构图"})
        if splice_cut:
            splice = {"at": round(a / fps, 3), "topic": plan["topic"], "takes": [i-1, i],
                      "status": "review", "treatment": "cut"}
            if pose and len(poses) > 1 and poses[-2]:
                centre, size = pose["entry"]
                old = poses[-2]
                dx, dy = (abs(x-y) for x, y in zip(centre, old["centre"]))
                change = abs(size / old["height"] - 1)
                splice.update(delta_px=[round(width*dx), round(height*dy)], height_change=round(change, 3))
                if dx < .035 and dy < .025 and change < .12:
                    splice["status"] = "aligned"
                    clear = not any(left < _clock(a+3) and _clock(a-3) < right for left, right in inserts)
                    if plan.get("quiet_splice") and plan.get("frame_clock") == "floor" and clear:
                        blends.extend(_soft_splice(main[len(poses)-2], clip, old, splice, captions))
                        if splice.get("motion") in ("unreadable", "review"):
                            report["review"].append({"take": i, "at": a/fps,
                                                     "reason": "同题接点画面变化较大或未知，保留直切，复看手势和背景"})
            if splice["status"] == "review":
                report["review"].append({"take": i, "at": a/fps, "reason": "同主题拼接构图未能确认对齐，复看姿态和手势"})
            report["splices"].append(splice)
        report["camera"].append({"take": i, "frames": [a, b], "topic": plan["topic"], "join": plan["join"], "action": move,
                                 "scale": pose["scale"] if pose else []})
        if pose:
            report["camera"][-1]["clear_edges"] = pose["clear_edges"]
            if plan.get("bridge_role") == "return":
                centre, height_at_cut = pose["entry"]
                report["camera"][-1]["entry_face"] = [centre, height_at_cut]
        for tag in plan["tags"]:
            begin, stop = tag["at"], tag["end"]
            span = stop - begin
            if not (a <= begin < stop <= b and 24 <= span <= min(budget, 78) and begin - end >= 15
                    and len(tag["text"]) <= 14 and pose and pose["top"] >= .225 and display):
                continue
            if any(left < _clock(stop) and _clock(begin) < right for left, right in inserts):
                continue
            layers = _choice_headers(tag) if tag["kind"] == "choice" else [_header(tag)]
            if tag["kind"] == "pair":
                layers.append(_header(tag, 1))
            tags.extend(layers)
            budget -= span
            end = stop
            report["marks"].append({"kind": tag["kind"], "topic": plan["topic"], "frames": [begin, stop],
                                    "layers": len(layers)})
            if tag.get("numbered_step"):
                report["marks"][-1]["numbered_step"] = True
                step_layers.append((layers[0], report["marks"][-1]))
    if len(step_layers) != len(numbered):
        # Partial numbering misrepresents the list. The original spoken ordinal stays in the caption.
        for layer, mark in step_layers:
            tags.remove(layer)
            report["marks"].remove(mark)
            budget += mark["frames"][1]-mark["frames"][0]
        report["review"].append({"at": numbered[0]["at"]/fps, "reason": "分步题签未能全部避让，整组保留原话字幕"})
    # A comparison has an opaque plate of its own. Its headings never spend the presenter overlay budget.
    for i, scene in enumerate(scenes):
        if scene["style"] == "example" and body and display:
            layers = _example_headers(scene)
            tags.extend(layers)
            report["marks"].append({"kind": "example", "topic": scene["topic"], "frames": scene["frames"],
                                    "layers": len(layers)})
        if scene["style"] == "brief" and display:
            after = scenes[i+1]
            recap = next(t["at"] for p in plans for t in p["tags"]
                         if t["kind"] == "pair" and t["end"] == after["frames"][1])
            layers = _division_headers(scene, after, recap)
            tags.extend(layers)
            report["marks"].append({"kind": "division", "topic": scene["topic"], "frames": after["frames"],
                                    "layers": len(layers)})
    report["marks"].sort(key=lambda m: m["frames"][0])
    # Fixed baseline for each subject, including across a camera-file splice.
    for plan, clip, pose in zip(plans, main, poses):
        if not body:
            continue
        # The camera and subtitle fallbacks are independent. A rejected crop
        # still uses the same font and the existing face-aware placement pass.
        bottom = max((p["bottom"] for r, p in zip(plans, poses) if p and r["topic"] == plan["topic"]), default=0.)
        y = max(.552, bottom + .067)
        for item in captions:
            if clip["start"] <= item["start"] < clip["start"] + clip["duration"]:
                scene = next((s for s in scenes if _clock(s["frames"][0]) <= item["start"] <
                              _clock(s["frames"][1])), None)
                baseline = {"stacked": .745, "cutout": .754, "push": .772, "pull": .772, "match": .754,
                            "example": .756, "brief": .80, "delivery": .80, "workroom": .57, "workbench": .57}.get(
                    scene["style"], y) if scene else y
                if scene and scene["style"] == "example" and not item.get("highlight_ranges"):
                    context = item["start"] >= _clock(scene["frames"][0]+scene["product"]["at"])
                    term = scene["labels"][int(context)]
                    if item["text"].count(term) == 1:
                        index = item["text"].index(term)
                        item["highlight_ranges"] = [[index, index+len(term)]]
                if not _style(item, plan, body, display or body, baseline):
                    report["review"].append({"at": item["start"] / 1e6, "reason": "长句保留原排版，需检查读时与断行"})
                elif scene and scene["style"] == "window":
                    item["_caption_exclusions"].append([0, .62, 1, 1])
    # Keep this region independent of the preceding talk in the same topic.
    # Also reserve it when fonts are missing and _style has fallen back to plain text.
    for scene in scenes:
        division = scene["style"] in ("brief", "delivery")
        above = scene.get("caption_band") == "above"
        if not division and not above and (scene["style"] != "example" or scene.get("caption_band") != "below"):
            continue
        first, last = scene["frames"]
        for item in captions:
            frame = round(item["start"]*fps/1e6)
            if first <= frame < last:
                if above:
                    y, region = 1 - 154/960, UPPER_BAND
                    item["_caption_exclusions"] = []
                else:
                    y = 1 - 2 * (.80 if division else EXAMPLE_BASELINE)
                    region = DIVISION_BAND if division else EXAMPLE_BAND
                item.update(_caption_region=region, _adaptive_caption=True, _caption_dialogue_top=None,
                            _caption_base_y=y, clip={**(item.get("clip") or {}), "transform_y": y})
    if (not inserts or scenes) and all(p.get("frame_clock") == "floor" for p in plans):
        pictures = [s for t in tracks if t["type"] == "video" and t["name"].startswith(("补充镜头", "白边人物", "分镜"))
                    for s in t["segments"]] if scenes else []
        for item in pictures:
            if item.get("keyframes"):
                item["keyframes"] = native_position_keys(item)
        _align_targets([*main, *captions, *tags, *blends, *pictures])
        report["frame_clock"] = "floor"
    if blends:
        tracks.append({"type": "video", "name": "同题接话", "segments": blends})
    report["extra_frames"] = total // 4 - budget
    return tags, report


def readback(content: dict, manifest: dict) -> dict:
    """Check the physical cuts, camera clocks, native labels and mic tracks on disk."""
    actual = {t["name"]: t["segments"] for t in content["tracks"]}
    # Layer order matters independently of coordinates. A complete matte below a
    # moving panel would still let the panel walk over the speaker's hands.
    names = list(actual)
    if any(t["name"] == "分镜主讲前景" for t in manifest["tracks"]):
        if ("分镜主讲前景" not in names or "补充镜头" not in names or
                any(n.startswith(("分镜", "补充镜头")) for n in names[names.index("分镜主讲前景")+1:])):
            raise ValueError("主讲前景须位于所有分镜背景和活动窗口之上")
    materials = {m["id"]: m for group in ("videos", "audios", "texts")
                 for m in content["materials"].get(group, [])}
    fades = {m["id"]: m for m in content["materials"].get("audio_fades", [])}
    props = {"uniform_scale": "KFTypeScaleX", "position_x": "KFTypePositionX", "position_y": "KFTypePositionY",
             "rotation": "KFTypeRotation", "alpha": "KFTypeAlpha"}
    counts = {"pictures": 0, "labels": 0, "stems": 0, "keys": 0}
    for track in manifest["tracks"]:
        name = track["name"]
        panel = name.startswith(("补充镜头", "白边人物", "分镜", "题签动效 ", "叙事转场 "))
        if not panel and name not in ("主画面", "同题接话") and not name.startswith(("口播题签 ", "旁白 ", "音效 ")):
            continue
        rows = actual.get(name, [])
        if len(track["segments"]) != len(rows):
            raise ValueError(f"{name} 段数与装配计划不符")
        for clip, row in zip(track["segments"], rows):
            at = clip["start"]
            material = materials[row["material_id"]]
            target = row["target_timerange"]
            if target["start"] != at or target["duration"] != clip["duration"]:
                raise ValueError(f"{name} 成片区间不符，起点 {at} 微秒")
            if track["type"] == "text":
                if json.loads(material["content"])["text"] != clip["text"]:
                    raise ValueError(f"口播题签回读不一致，起点 {at} 微秒")
                counts["labels"] += 1
            else:
                source = row["source_timerange"]
                if (Path(material["path"]) != Path(clip["source"]) or source["start"] != clip["source_start"]
                        or abs(source["duration"] - clip["source_duration"]) > 1000
                        or abs(row["volume"] - clip["volume"]) > 1e-5):
                    raise ValueError(f"{name} 源片、时码或音量与装配计划不符，起点 {at} 微秒")
                if track["type"] == "audio":
                    if name.startswith("音效 "):
                        if Path(clip["source"]).name.startswith("action-"):
                            counts["action_sounds"] = counts.get("action_sounds", 0) + 1
                        continue
                    counts["stems"] += 1
                    if fade := clip.get("fade"):
                        saved = next((fades[k] for k in row.get("extra_material_refs", []) if k in fades), {})
                        if any(saved.get(f"fade_{k}_duration") != v for k, v in fade.items()):
                            raise ValueError(f"原声气口淡化回读不符，起点 {at} 微秒")
                    continue
                if panel:
                    if row["volume"] != 0:
                        raise ValueError(f"补镜必须静音，起点 {at} 微秒")
                    counts["scene_layers"] = counts.get("scene_layers", 0) + 1
                elif name == "同题接话":
                    if abs(row["clip"]["alpha"] - clip["clip"]["alpha"]) > 1e-5 or row["volume"] != 0:
                        raise ValueError(f"接话过渡透明度或静音回读不符，起点 {at} 微秒")
                    counts["blend_frames"] = counts.get("blend_frames", 0) + 1
                else:
                    counts["pictures"] += 1
            transform = row["clip"]["transform"]
            if any(abs(clip.get("clip", {}).get("transform_" + k, 0) - transform[k]) > 1e-5 for k in ("x","y")):
                raise ValueError(f"{name} 位置回读不符，起点 {at} 微秒")
            expected = sorted((props[k["property"]], k["time"], k["value"]) for k in native_position_keys(clip))
            keys = sorted((g["property_type"], k["time_offset"], k["values"][0])
                          for g in row.get("common_keyframes", []) if g["property_type"] in props.values()
                          for k in g["keyframe_list"])
            if len(keys) != len(expected) or any(a[:2] != b[:2] or abs(a[2]-b[2]) > 1e-5
                                                 for a, b in zip(keys, expected)):
                raise ValueError(f"{name} 运镜或题签关键帧不符，起点 {at} 微秒")
            counts["keys"] += len(keys)
    return counts
