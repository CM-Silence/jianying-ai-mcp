"""Bind reviewed actions to speech after pacing. No stock searches or copywriting."""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
import json
from pathlib import Path
import re

import cv2
import numpy as np

from .caption_faces import video_range_frames
from .edit_recipe import _digest
from .jianying_stock import is_stock_scene, stock_origin, stock_roots, stock_scene_keys
from .media_info import parse_media_info
from .production_graphics import absolute_file
from .scene_aperture import PRINT_RECT, REVEAL
from .scene_continuity import DETAILS, MOVES, PAIRS, PRESENTER_OUTLINE_PX, RECTS, UPPER_BAND, rectangle, sample_fits
from .scene_product import EXAMPLE_RECT, valid_contours
from .series_assembly import FPS
from .series_recipes import Illustration
from .storyboard import _normalise


@dataclass(frozen=True)
class Moment:
    topic: int
    take: int
    cue: int
    first: int
    last: int
    has_next_cue: bool = False


def _match(action: Illustration, timeline, cues, directions, *, legacy: bool) -> Moment | None:
    """A unique positive anchor in one subject. A take boundary is never a trigger."""
    found = []
    for i, row in enumerate(timeline):
        if not action.supports(row["role"], legacy=legacy):
            continue
        if action.source_id and row["source_id"] != action.source_id:
            continue
        start, stop = row["frames"]
        a, b = row["source_frames"]
        def frame(ms):
            return start + round((round(ms * FPS / 1000) - a) * (stop-start) / (b-a))
        marks = [(row["first"], start, row["topic"])]
        marks.extend((m["first_cue"], m["frame"], m["topic"]) for m in row.get("subtopics", []))
        marks.append((row["last"] + 1, stop, None))
        source = cues[row["source_id"]]
        for (n, left, topic), (limit, right, _) in zip(marks, marks[1:]):
            for j in range(n, limit):
                if action.cue and action.cue != j:
                    continue
                begin = source[j-1]
                if not any(t in begin["text"] for t in action.anchors):
                    continue
                text = begin["text"]
                end = begin
                if not all(t in text for t in action.anchors) and j+1 < limit:
                    end = source[j]
                    text += end["text"]
                if (not all(t in text for t in action.anchors) or re.search(r"不需要|不要|不能|没有|并非|取消|[？?]", text)
                        or _normalise(action.adds) in _normalise(text)):
                    continue
                if not legacy:
                    previous = source[j-2]["text"].strip() if j > n else ""
                    # In a paired setting the second location can explain a reduced
                    # staffing need. Negating the setting itself still blocks the shot.
                    setting = (action.explains.kind == "setting" and text.startswith(action.explains.anchor + "的时候")
                               and re.fullmatch(r".{2,6}的时候[，,]?也?(?:不用|无需|不必)(?:再)?(?:养着?|安排|留)?"
                                                r"(?:一堆|那么多|这么多|很多|多个)人(?:空转|等着)?[，,。.]?", text))
                    if (re.search(r"不是|不用|无需|不必|不该|不建议|别用|不选|不做|避免|并没有", text) and not setting
                            or re.search(r"(?:不是|不用|无需|不要|不必|不建议|避免|不需要|不能)(?:做|用|放|看|拍)?[，,]?$", previous)):
                        continue
                first, last = max(left, frame(begin["start_ms"])), min(right, frame(end["end_ms"]))
                if first-left <= 9:
                    first = left
                if right-last <= 9:
                    last = right
                # Keep both sides of a continuous-topic camera splice clear.
                if ((row["join"] == "continue" and first-start < FPS//2)
                        or (i+1 < len(timeline) and timeline[i+1]["join"] == "continue" and stop-last < FPS//2)
                        or any(t["at"] < last and first < t["end"] for t in directions[i]["tags"])):
                    continue
                found.append(Moment(topic, i, j, first, last, j+1 < limit))
    return found[0] if len(found) == 1 else None


def _asset(settings, action, cameras):
    if action.rights != "cleared":
        raise ValueError("权限未确认")
    path = absolute_file(action.source, "场景素材")
    if path in cameras:
        raise ValueError("不能把主讲当补镜")
    registered = action.product or action.board
    if registered and _digest(path) != registered.sha256:
        raise ValueError("源文件与核对画面时不一致")
    record, receipt = {}, None
    if action.origin == "jianying":
        if (not action.resource_key or path.parent.name != "downloads" or path.parent.parent.name != "stock_web"
                or not re.fullmatch(r"[0-9a-f]{32}", path.stem)):
            raise ValueError("缺剪映场景回执")
        receipt = path.parent.parent / "candidates" / (path.stem + ".json")
        record = json.loads(receipt.read_text(encoding="utf-8-sig"))
        if (not isinstance(record, dict) or any(record.get(k) != v for k, v in {
                "candidate_id": path.stem, "resource_key": action.resource_key,
                "asset_type": "video", "acquisition": "official_download",
        }.items()) or not is_stock_scene(record)):
            raise ValueError("剪映实景编号、类型或下载记录不符")
    elif action.resource_key or stock_origin(stock_roots(settings), path) or path.parent.parent.name == "stock_web":
        raise ValueError("库存素材不能标为用户实拍")
    info = parse_media_info(settings, str(path))["media_info"]
    if action.origin == "provided" and info["type"] == "image" and not action.start_ms and not action.end_ms:
        length = 3 * FPS
    elif info["type"] == "video":
        duration = (info.get("video_duration") or info["duration"] or 0) * 1000
        end = action.end_ms or duration
        if end > duration + .5 or action.start_ms >= end:
            raise ValueError("场景出点越界")
        length = int((end - action.start_ms) * FPS / 1000)
    else:
        raise ValueError("仅接受视频或未指定时段的用户图片")
    return path, receipt, stock_scene_keys(record, path), length, info["display_width"]/info["display_height"]


def _focus(box, aspect, target, margin):
    """Convert action bounds into cover-crop offsets, excluding unsafe reframes."""
    anchors = []
    for lo, hi, visible in zip(box[:2], box[2:], (min(1., target/aspect), min(1., aspect/target))):
        offset = max(0., min(1.-visible, (lo+hi-visible)/2))
        if lo < offset + visible*margin or hi > offset + visible*(1-margin):
            return None
        anchors.append(round(offset/(1-visible), 6) if visible < 1 else .5)
    return anchors


def _history_score(history, field, value):
    return sum(3-i for i, record in enumerate(history[:3]) if record.get(field) == value)


def _asset_id(action):
    # History stores no local filenames. Replay separately verifies the file content.
    return action.resource_key or sha256(str(Path(action.source)).casefold().encode()).hexdigest()[:24]


def _recent_uses(action, history):
    key = _asset_id(action)
    return sum(3-i for i, record in enumerate(history[:3])
               if isinstance(record.get("scene_assets"), list) and key in record["scene_assets"])


def _detail_style(styles, history):
    last = next((s for s in reversed(styles) if s in ("push", "pull")), None)
    if last:
        return "pull" if last == "push" else "push"
    return min(("push", "pull"), key=lambda s: _history_score(history, "first_detail", s))


def _treatments(action, aspect, recent, last_panel, *, legacy, paired=False, history=(), relay=False):
    """Select a crop before considering variety. Never force a wide action to fill a portrait canvas."""
    previous = recent[-1] if recent else None
    if not legacy and action.product:
        x, y, w, h = EXAMPLE_RECT
        focus = _focus(action.subject_box, aspect, w/h, .024)
        if focus and previous not in ("stacked", "example"):
            yield "example", {"kind": "scene_window", "rect": [x/1080, y/1920, w/1080, h/1920],
                              "broll_focus": focus}, focus
        return
    full = _focus(action.subject_box, aspect, 9/16, .045)
    if full and previous not in ("push", "pull") and not paired:
        yield _detail_style(recent, history), {"kind": "full"}, full
    # Never invent a second layout for a detail that already fits in portrait.
    if (not legacy and full) or previous in ("stacked", "cutout", "window", "example"):
        return
    panels = ["stacked", "cutout", "window"] if legacy else ["stacked"]
    if last_panel in panels:
        index = panels.index(last_panel) + 1
        panels = panels[index:] + panels[:index]
    elif not relay:
        panels.sort(key=lambda s: _history_score(history, "first_panel", s))
    if paired:
        panels = ["cutout", "stacked", "window"]
    for style in panels:
        if style == last_panel:
            continue
        if style == "window":
            rect = [.072, .635, .856, .271]
            focus = _focus(action.subject_box, aspect, rect[2]/rect[3]*9/16, .025)
            if focus:
                yield style, {"kind": "scene_window", "rect": rect, "broll_focus": focus}, focus
        else:
            split = .408 if style == "cutout" else .358
            feather = .036 if style == "cutout" else 0
            focus = _focus(action.subject_box, aspect, 9/16/(split+feather/2), .035)
            if focus:
                yield style, {"kind": "stacked", "split": split, "focus": [.5, .37], "broll_focus": focus,
                              "background": "#F7D562", "feather": feather}, focus


def _caption_edges(spec):
    """Use the same word pages, holds and rate conversion as the script table."""
    from .video_script import _scenes
    return [[(round((s["at"]+c["at"])*FPS), round((s["at"]+c["end"])*FPS), _normalise(c["text"]))
             for c in s["caption_cues"]] for s in _scenes(spec, {})]


def _context_labels(plan, pages, row):
    """Once a condition leaves the caption, keep it visible over its consequence on camera."""
    terms = plan.get("parallel", [])
    if (len(terms) != 2 or plan.get("role") != "evidence" or plan.get("illustrations")
            or plan.get("tags") or not plan.get("continuous_framing") or not row.get("page_onsets")):
        return []
    # Only bridge two verified pages of the same spoken cue. An adjacent sentence,
    # even a few frames later in the same topic, need not be the consequence.
    splits = {p["cue"]: len(p["source_ms"]) for p in row["page_onsets"]}
    owners = [i for i in range(row["first"], row["last"]+1) for _ in range(1+splits.get(i, 0))]
    if len(owners) != len(pages):
        return []
    edges = [plan["frames"][0], *(m["frame"] for m in plan.get("subtopics", [])), plan["frames"][1]]
    result = []
    for side, term in enumerate(terms):
        hits = [i for i, (_, _, text) in enumerate(pages) if text.startswith(term + "的时候")]
        if len(hits) != 1 or hits[0]+1 >= len(pages) or owners[hits[0]] != owners[hits[0]+1]:
            return []
        first, end, _ = pages[hits[0]]
        at, stop, text = pages[hits[0]+1]
        boundary = next((b for a, b in zip(edges, edges[1:]) if a <= first < b), None)
        if (not boundary or at < end or at-end > 8 or stop > boundary or stop-at < 30
                or len(text) < 3 or any(t in text for t in terms)
                or side and result[0]["end"]+15 > at):
            return []
        result.append({"kind": "context", "text": term, "side": side, "at": at, "end": min(stop, at+54)})
    return result


def retain_context(spec, audit):
    """No layout or sound selection by the caller. Existing face and overlay limits still apply."""
    if ("source_policy" not in audit or audit["modules"]["picture"] != "camera" or spec.get("broll")
            or not any(p.get("parallel") and not p.get("illustrations") for p in spec["speaker_edit"])):
        return
    for plan, pages, row in zip(spec["speaker_edit"], _caption_edges(spec), audit["timeline"], strict=True):
        labels = _context_labels(plan, pages, row)
        if labels:
            plan["tags"].extend(labels)
            audit["notes"].append("两种情形没有成组补镜。仅在字幕翻到结果后保留原话条件，按人脸空间决定显示。")


def _on_page(pages, span, anchors):
    """After a trim, do not show an action while its qualifying words are still several pages away."""
    text = "".join(t for a, b, t in pages if a < span[1] and b > span[0])
    return all(_normalise(anchor) and _normalise(anchor) in text for anchor in anchors)


def _new_detail(action, pages, span):
    """Screen the editor's asserted detail against the whole subject, not only the current line."""
    detail = _normalise(action.explains.detail)
    visible = re.sub(r"示意图?|画面|相关|展示|镜头|特写|素材|操作|场景|图片|细节|视频|演示|氛围|装饰|背景|补充|丰富|节奏", "", detail)
    if len(visible) < 2 or any(visible in _normalise(term) for term in action.anchors):
        return False
    spoken = "".join(text for a, b, text in pages if a < span[1] and b > span[0])
    return detail not in spoken and visible not in spoken


def _purpose(action):
    use = action.explains
    if use.kind == "alternatives":
        return (f"原话把「{use.anchor}」和「{action.product.context_anchor}」列为选项。"
                f"同一件物品在后一种呈现中能看到「{use.detail}」")
    why = {"detail": "定位原话中的具体细节", "change": "在说到动作时展示可见变化",
           "division": "保留分工的两侧，等这次判断讲完再回主讲",
           "setting": "保留前景主讲，后景与完整的条件及其结果同步",
           "palette": "只在主讲旁展示取自实物的颜色"}[use.kind]
    return f"{why}。说到「{use.anchor}」时，画面补充「{use.detail}」"


def _visible_change(path, action, marker=None):
    """Reject frozen or unreadable shots. Only an editor can verify what changed."""
    if marker is None:
        marker = action.explains.at_ms
    # Both samples are inside the selected range after the 9 / 24 frame hold checks.
    clip = {"source": str(path), "source_start": (marker-200)*1000, "source_duration": 400_000}
    try:
        samples = list(video_range_frames(clip, [0., 1.]))
        if len(samples) != 2 or samples[0][1].shape != samples[1][1].shape:
            return False
        h, w = samples[0][1].shape[:2]
        x, y, r, b = (round(v*n) for v, n in zip(action.subject_box, (w, h, w, h)))
        if r-x < 4 or b-y < 4:
            return False
        delta = cv2.absdiff(*(frame[y:b, x:r] for _, frame in samples))
        # A single noisy pixel or a moving background outside the box cannot qualify.
        return bool(cv2.blur(delta, (4, 4)).max() >= 16)
    except (OSError, ValueError, cv2.error):
        return False


def _interval(moment, pages, boundary, available, detail):
    """Do not split one readable page between two caption baselines."""
    first, end = moment.first, moment.last
    for a, b, _ in pages:
        if a < first < b:
            first = a if first-a <= 2 else b
        if a < end < b and b-end <= 8:
            end = b
    last = min(end, first + min(available, 99 if detail else 158))
    if 0 < boundary-last < 18:
        last = boundary-18
    for a, b, _ in pages:
        if a < last < b:
            last = a
    if last-first >= (51 if detail else 66):
        return first, last
    return None


def _swatch_offset(action):
    if action.swatch_at_ms is None:
        return (action.end_ms-action.start_ms)/2
    return action.swatch_at_ms-action.start_ms


def _sample_swatches(path, action):
    """Read tiny, flat patches from the approved frame. Never invent a brand colour."""
    source = {"source": str(path), "source_start": action.start_ms * 1000,
              "source_duration": (action.end_ms-action.start_ms) * 1000}
    frames = list(video_range_frames(source, [_swatch_offset(action)/(action.end_ms-action.start_ms)]))
    if not frames:
        return []
    image = frames[0][1]
    h, w = image.shape[:2]
    pixels = []
    for x, y in action.swatches:
        i, j = round(x*w), round(y*h)
        patch = image[max(0, j-3):j+4, max(0, i-3):i+4]
        if patch.shape != (7, 7, 3) or np.std(patch, axis=(0, 1)).max() > 12:
            return []
        pixels.append(np.median(patch, axis=(0, 1))[::-1].astype(int).tolist())
    return pixels if np.ptp(pixels, axis=0).max() >= 24 else []


def _movement(action, path, moment, row, plan, pages, previous, cues, timeline, length, aspect):
    """Use a second angle only where the same physical action is relevant to both subjects."""
    first, last = row["frames"]
    style = row["style"]
    if style == "cutout":
        return {"move": "print"}
    if style == "window":
        if action.board:
            board = action.board
            at = round((board.at_ms-action.start_ms)*FPS/1000)
            if (24 <= at <= last-first-65 and _on_page(pages, (first+at, first+at+1), [board.anchor])):
                rect = 9/16 * .856/.271
                return {"move": "board", "board": {
                    "at": at, "at_ms": board.at_ms, "heading": board.heading, "details": board.details,
                    "contact": _point(board.contact, aspect, rect, row["focus"])}}
        return {"move": "folio"}
    if style == "stacked":
        # Leave room to read the panorama before a handoff. Do not start a second accordion in one edit.
        return {"move": "unfold"} if last-first >= 96 and "stacked" not in previous else {}
    if action.swatches:
        at = round(_swatch_offset(action)*FPS/1000)
        if not 10 <= at <= last-first-30:
            return {}
        colors = _sample_swatches(path, action)
        samples = [_point(p, aspect, 9/16, row["focus"]) for p in action.swatches]
        return {"move": "swatch", "colors": colors, "sample_frame": at, "samples": samples} if colors else {}
    prior = plan.get("illustrations", [])
    if (action.lead_anchor and prior and previous and prior[-1]["style"] == "stacked"
            and prior[-1]["frames"][1] == first and prior[-1]["topic"]+1 == moment.topic
            and moment.cue > timeline["first"] and length >= last-first+42):
        cue = cues[timeline["source_id"]][moment.cue-2]
        if (action.lead_anchor in cue["text"] and not re.search(r"不需要|不要|不能|没有|并非|取消|[？?]", cue["text"])
                and any(m["first_cue"] == moment.cue and m["frame"] == first for m in plan["subtopics"])):
            start = prior[-1]["frames"][0]
            for a, _, text in pages:
                if (a-start >= 36 and 42 <= first-a <= 78 and last-a <= length and
                        _normalise(action.lead_anchor) in text):
                    return {"move": "expand", "lead_frames": first-a}
    return {"move": "register"} if not previous else {}


def _point(point, aspect, ratio, focus):
    """Project an observed object through the same cover crop as the native picture."""
    visible = (min(1., ratio/aspect), min(1., aspect/ratio))
    return [round((p-(1-v)*f)/v, 5) for p, v, f in zip(point, visible, focus)]


def _product(action, aspect, row, pages):
    """First show the isolated product. Reveal its surroundings when explicitly mentioned."""
    obj = action.product
    first, last = row["frames"]
    marks = [a for a, b, text in pages if first <= a < b <= last and _normalise(obj.context_anchor) in text]
    if len(marks) != 1 or not 28 <= marks[0]-first <= 86 or last-marks[0] < 40:
        return None
    if not _on_page(pages, (first, marks[0]), [a for a in action.anchors if a != obj.context_anchor]):
        return None
    at = marks[0]-first
    start = obj.at_ms/1000 - at/FPS
    if start < action.start_ms/1000 or start+(last-first)/FPS > action.end_ms/1000:
        return None
    rect = PRINT_RECT
    if row["style"] == "example":
        # Showing two alternatives is misleading for a checklist, sequence or single deliverable.
        text = "".join(t for a, b, t in pages if first <= a < b <= last)
        left, right = map(_normalise, [action.explains.anchor, obj.context_anchor])
        if (not re.search(r"单品|主图|白底|商品图|产品图|静物|实物", left) or not re.search(r"场景|使用|实拍环境", right)
                or text.count(left) != 1 or text.count(right) != 1 or text.index(left) >= text.index(right)
                or not re.search(r"或者|或是|也可以|还是|或(?!许|将|多|少|有)", text.split(left)[1].split(right)[0])
                or re.search(r"必须|都要|都得|缺一|同时|不是|先做|再做|还要|两者|两个都|少不了", text)):
            return None
        rect = EXAMPLE_RECT
        row["target"] = _point(action.point, aspect, rect[2]/rect[3], row["focus"])
    aspect_out = rect[2]/rect[3]
    outline = [_point(p, aspect, aspect_out, row["focus"]) for p in obj.outline]
    holes = [[_point(p, aspect, aspect_out, row["focus"]) for p in ring] for ring in obj.holes]
    if not valid_contours(outline, holes, row["target"]):
        return None
    return {"at": at, "outline": outline, **({"holes": holes} if holes else {}), "source_start": round(start, 6)}


def _partners(candidates):
    """Only two explicitly paired adjacent actions can share one topic treatment."""
    groups = {}
    for m, i, action in candidates:
        if action.motif:
            groups.setdefault((m.topic, m.take, action.motif), []).append((m, i, action))
    pairs = {}
    for group in groups.values():
        if len(group) == 2:
            left, right = sorted(group, key=lambda x: x[0].cue)
            if left[0].cue+1 == right[0].cue and left[2].adds != right[2].adds:
                pairs[right[1]] = left
    return pairs


def _register(spec, audit, inputs, plan, m, i, action, row, layout, path, receipt):
    first, last = row["frames"]
    if row["style"] in ("workroom", "workbench", "cutout"):
        # Put the decision in the frozen script. A replay of an older edit keeps its original edge.
        row["presenter_outline_px"] = PRESENTER_OUTLINE_PX
    plan.setdefault("illustrations", []).append(row)
    source_start = action.start_ms/1000 + row.get("lead_frames", 0)/FPS
    if "product" in row:
        source_start = row["product"]["source_start"]
    spec["broll"].append({"source": str(path), "source_start": source_start, "at": first/FPS,
                          "duration": (last-first)/FPS, "speed": 1, "layout": layout})
    reason = {"ink": "同一子题中有两个连续动作，两镜能对齐同一种实物",
              "print": "保留主讲和拍摄现场的主次，按轮廓避让",
              "unfold": "横向动作需要全景，展开后有足够时间看清",
              "expand": "前后子题都提到同一动作，用同一串源帧接到近景",
              "register": "动作完整落在竖屏内，短暂提示取景范围",
              "swatch": "核对实拍色块后显示对应颜色",
              "board": "原话与手指落点同步，从同一帧取出手写图示，放在主讲身后",
              "folio": "横向动作适合放在下方短窗，保留上方主讲"
              }.get(row.get("move"), "在不裁掉动作的构图中选择与上一处不同的画面")
    if row.get("product"):
        reason = "两个连续字幕页分别提到单品和使用场景，按同一帧实物对位"
    if "purpose" in row:
        reason = _purpose(action)
    audit.setdefault("illustrations", []).append({
        **row, "index": i, "source_id": audit["timeline"][m.take]["source_id"], "cue": m.cue,
        "origin": action.origin, "resource_key": action.resource_key, "adds": action.adds, "reason": reason,
    })
    if receipt:
        inputs.add(str(receipt))


@dataclass
class _Selection:
    moment: Moment
    index: int
    action: Illustration
    row: dict
    layout: dict
    path: Path
    receipt: Path | None

    def family(self):
        if self.row.get("purpose") in (*PAIRS, "palette"):
            return self.row["purpose"]
        if self.row["style"] in DETAILS:
            return "detail"
        return "detail" if self.layout["kind"] == "full" else "panel"

    def fits(self, chosen, last=None):
        """Reject both kinds of adjacent panels, even when another label separates them."""
        topic = self.moment.topic
        earlier = max((t for t in chosen if t < topic), default=None)
        later = min((t for t in chosen if t > topic), default=None)
        for key in (earlier, later):
            if key is None:
                continue
            other = chosen[key][0]
            a, b = self.row["frames"][0], last or self.row["frames"][1]
            c, d = other.row["frames"][0], chosen[key][-1].row["frames"][1]
            if max(a-d, c-b) < FPS or self.family() == other.family():
                return False
        return True


def _window(style, action, aspect):
    _, _, w, h = RECTS[style]
    focus = _focus(action.subject_box, aspect, w/h, .025)
    if focus:
        return {"kind": "scene_window", "rect": rectangle(style), "broll_focus": focus}
    return None


def _group(first, second, pages, plan, subjects):
    """Derive the hold from the spoken pair and topic ends. Never from an asset's out point."""
    a, _, left = first
    b, _, right = second
    kind = left.explains.kind
    if (a.take != b.take or a.cue >= b.cue or right.explains.kind != kind
            or _normalise(left.explains.detail) == _normalise(right.explains.detail)):
        return None
    labels = [left.explains.anchor, right.explains.anchor]
    x, y = subjects[a.topic-1]["frames"]
    z = subjects[b.topic-1]["frames"][1]
    if not plan["frames"][0] <= x < z <= plan["frames"][1]:
        return None
    lines = [(u, v, t) for u, v, t in pages if u < z and x < v]
    # An ambiguous reference, a crossed page or a title that would be lost invalidates both halves.
    if (not lines or lines[0][0] < x or lines[-1][1] > z or
            any(sum(t.count(_normalise(word)) for _, _, t in lines) != 1 for word in labels)):
        return None
    tags = [tag for tag in plan["tags"] if x < tag["end"] and tag["at"] < z]
    if kind == "division":
        if (a.topic != b.topic or b.cue != a.cue+1 or len(tags) != 1 or tags[0]["kind"] != "pair"
                or [tags[0]["text"], tags[0]["second"]] != labels or tags[0]["end"] != z
                or len(lines) < 3 or _normalise(labels[0]) not in lines[0][2]
                or _normalise(labels[1]) not in lines[1][2]):
            return None
        y = lines[1][0]
        if min(y-x, z-y) < 45 or z-x > 210 or y >= tags[0]["at"]:
            return None
    else:
        if (a.topic+1 != b.topic or tags or plan.get("parallel") != labels
                or not 96 <= y-x <= 210 or not 66 <= z-y <= 210):
            return None
        for lo, hi, term in ((x, y, labels[0]), (y, z, labels[1])):
            part = [t for u, v, t in lines if lo <= u < v <= hi]
            if len(part) < 2 or _normalise(term) not in part[0]:
                return None
    if (not _on_page(lines, (x, y), left.anchors) or not _on_page(lines, (y, z), right.anchors)
            or any(u < y < v for u, v, _ in lines)):
        return None
    return x, y, z


def _group_assets(settings, cameras, candidates, edges, pages, used, details):
    kind = candidates[0][2].explains.kind
    group, seen = [], set()
    top_clear = kind == "setting"
    for (m, i, action), style, a, b in zip(candidates, PAIRS[kind], edges[:2], edges[1:], strict=True):
        if (_normalise(action.explains.detail) in details or not _new_detail(action, pages, (edges[0], edges[-1]))
                or not action.end_ms):
            return None
        try:
            path, receipt, keys, available, aspect = _asset(settings, action, cameras)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, ZeroDivisionError):
            return None
        layout = _window(style, action, aspect)
        if not layout or available < b-a or (used | seen) & keys:
            return None
        seen.update(keys)
        row = dict(topic=m.topic, frames=[a, b], focus=layout["broll_focus"], style=style,
                   purpose=kind, move=MOVES[style], label=action.explains.anchor)
        if top_clear:
            _, _, w, h = RECTS[style]
            y = _point(action.subject_box[:2], aspect, w/h, row["focus"])[1]
            # The peak zoom is bottom anchored. Require space on both sides of the handoff.
            top_clear = h*(1-(1-y)*1.042) >= UPPER_BAND[3]
        if style == "brief":
            # An opening close-up is only safe if the whole approved action survives
            # the portrait crop. Register its centre in the wide proxy's coordinates.
            ratio = RECTS[style][2]/RECTS[style][3]
            x, y, r, bottom = action.subject_box
            start = _point([x, y], aspect, ratio, row["focus"])
            stop = _point([r, bottom], aspect, ratio, row["focus"])
            if crop := _focus([*start, *stop], ratio, 9/16, .045):
                row["opening_focus"] = crop[0]
        group.append(_Selection(m, i, action, row, layout, path, receipt))
    if top_clear:
        for shot in group:
            shot.row["caption_band"] = "above"
    return group, seen


def _complete_span(span, pages, boundary, length, limit, plan):
    """Keep a cutaway through the rest of the thought, or keep the live camera visible."""
    first, last = span
    remaining = [(a, b) for a, b, _ in pages if first <= a < boundary]
    if (len(remaining) < 2 or remaining[-1][1] > boundary or boundary > plan["frames"][1]
            or any(t["at"] < boundary and first < t["end"] for t in plan["tags"])
            or boundary-first > min(length, limit) or boundary-remaining[-1][1] > 15):
        return None
    return first, max(last, boundary)


def illustrate(settings, job, spec, audit, cues, inputs, *, recent=()):
    if not job.illustrations:
        return
    notes, modules = audit["notes"], audit["modules"]
    if (job.overrides.picture == "camera" or modules["picture"] != "camera" or modules["motion"] != "speaker"
            or spec["broll"]):
        notes.append("保留指定主讲、证据、图卡或操作，不添加示意镜头")
        return
    legacy = job.overrides.illustration_policy == "legacy"
    modules["illustration_policy"] = job.overrides.illustration_policy
    candidates = []
    for i, action in enumerate(job.illustrations, 1):
        if not legacy and not action.explains:
            notes.append(f"场景 {i} 缺少已核对的解释对象和新增细节，仅匹配关键词不插入")
            continue
        moment = _match(action, audit["timeline"], cues, spec["speaker_edit"], legacy=legacy)
        if moment is None:
            notes.append(f"场景 {i} 未找到唯一可用的原话位置，保留主讲")
        else:
            candidates.append((moment, i, action))
    cameras = {Path(s.source).resolve() for s in job.source_subtitles}
    used, topics, styles = set(), set(), []
    last_panel, end = None, -FPS
    total = audit["timeline"][-1]["frames"][1]
    remaining = total // 2
    pages = _caption_edges(spec) if candidates else []
    elaborate = legacy and job.overrides.scene_motion == "auto"
    partners = _partners(candidates) if elaborate else {}
    relays = {(m.take, m.topic-1) for m, _, a in candidates if a.lead_anchor and a.rights == "cleared"}
    paired, details = set(), set()
    # Reserve stronger explanations before incidental details, then emit in speech order.
    chosen: dict[int, list[_Selection]] = {}
    priority = {"alternatives": 0, "change": 1, "setting": 2, "division": 3, "palette": 4, "detail": 5}
    ranked = sorted(candidates, key=lambda v: (
            0 if legacy else priority[v[2].explains.kind], v[0].topic,
            not v[2].source_id, v[2].origin != "provided", v[1] not in partners,
            _recent_uses(v[2], recent)))
    for m, i, action in ranked:
        if i in paired:
            continue
        if m.topic in topics or ((not legacy or m.first != end) and m.first-end < FPS):
            notes.append(f"场景 {i} 同题已有画面或回到主讲时间过短，跳过")
            continue
        left, boundary = audit["topics"][m.topic-1]["frames"]
        if not legacy:
            kind = action.explains.kind
            if kind in PAIRS:
                if job.overrides.scene_motion == "simple":
                    notes.append(f"场景 {i} 简化模式保留主讲")
                    continue
                if kind == "setting":
                    from .speaker_matte import available
                    if not available():
                        notes.append(f"场景 {i} 缺少完整人物模型，不把后景盖在实拍上")
                        continue
                for target in ranked:
                    if target[0].topic in topics:
                        continue
                    pair = ((m, i, action), target)
                    edges = _group(*pair, pages[m.take], spec["speaker_edit"][m.take], audit["topics"])
                    if not edges or edges[2]-edges[0] > remaining:
                        continue
                    row = audit["timeline"][m.take]
                    if (row["join"] == "continue" and edges[0]-row["frames"][0] < FPS//2
                            or (m.take+1 < len(audit["timeline"]) and audit["timeline"][m.take+1]["join"] == "continue"
                                and row["frames"][1]-edges[-1] < FPS//2)):
                        continue
                    result = _group_assets(settings, cameras, pair, edges, pages[m.take], used, details)
                    if not result or not result[0][0].fits(chosen, last=edges[-1]):
                        continue
                    group, keys = result
                    chosen[m.topic] = group
                    remaining -= edges[-1]-edges[0]
                    topics.update(s.moment.topic for s in group)
                    details.update(_normalise(s.action.explains.detail) for s in group)
                    used.update(keys)
                    paired.add(target[1])
                    break
                else:
                    notes.append(f"场景 {i} 无法用两份已核对的素材讲完整个对照，保留主讲")
                continue
            topic_pages = [p for take in pages for p in take if left <= p[0] < boundary]
            if (_normalise(action.explains.detail) in details or
                    not _new_detail(action, topic_pages, (left, boundary))):
                notes.append(f"场景 {i} 未提供区别于本题原话和已用镜头的具体细节，保留主讲")
                continue
        try:
            path, receipt, keys, length, aspect = _asset(settings, action, cameras)
        except (OSError, ValueError, RuntimeError, KeyError, TypeError, ZeroDivisionError):
            notes.append(f"场景 {i} 来源、权限、格式或可用区间未核实，保留主讲")
            continue
        if used & keys:
            notes.append(f"场景 {i} 已使用同一素材，跳过")
            continue
        skipped = "没有能保留完整动作且不重复的构图"
        treatments = _treatments(action, aspect, styles, last_panel, legacy=legacy, paired=i in partners,
                                 history=recent, relay=legacy and (m.take, m.topic) in relays)
        if not legacy and action.explains.kind == "palette":
            window = _window("palette", action, aspect)
            treatments = [("palette", window, window["broll_focus"])] if window else []
        if action.board and elaborate:
            treatments = sorted(treatments, key=lambda option: option[0] != "window")
        for style, layout, focus in treatments:
            detail = layout["kind"] == "full"
            span = _interval(m, pages[m.take], boundary, min(length, remaining), detail)
            if not span:
                skipped = "整页字幕超出展示区间或停留时间不足"
                continue
            if not _on_page(pages[m.take], span, action.anchors):
                skipped = "展示期间没有完整的对应原话"
                continue
            plan = spec["speaker_edit"][m.take]
            if not legacy and action.explains.kind in ("detail", "change"):
                # Pagination may have split one spoken line into several short subtitle pages.
                complete = m.has_next_cue and _complete_span(span, pages[m.take], boundary,
                                                              min(length, remaining), 158, plan)
                if complete:
                    span = complete
                else:
                    # A lone page must not displace the host for a single line.
                    for style in DETAILS:
                        window = _window(style, action, aspect)
                        if window:
                            break
                    if not window:
                        skipped = "不能覆盖完整讲解，局部构图也会裁掉细节"
                        continue
                    layout, focus = window, window["broll_focus"]
            first, last = span
            if not legacy and any(t["at"] < last and first < t["end"] for t in plan["tags"]):
                skipped = "延续到整页后会盖住原话题签"
                continue
            if (first < max(left, end) or last > boundary or (first == end and first != left)
                    or (not legacy and first-end < FPS)):
                skipped = "与相邻画面或主题边界冲突"
                continue
            frames = [first, last]
            row = {"topic": m.topic, "frames": frames, "style": style, "focus": focus}
            if not legacy:
                use = action.explains
                row["purpose"] = use.kind
                if style in DETAILS:
                    row["move"] = MOVES[style]
                if use.kind == "palette":
                    at = round(_swatch_offset(action)*FPS/1000)
                    colors = _sample_swatches(path, action) if sample_fits(at, last-first, len(action.swatches)) else []
                    if not colors:
                        skipped = "没有可核对的实物色样或停留时间不足"
                        continue
                    _, _, w, h = RECTS["palette"]
                    row.update(move="sample", colors=colors, sample_frame=at, track_samples=True,
                               samples=[_point(pt, aspect, w/h, focus) for pt in action.swatches])
                selection = _Selection(m, i, action, row, layout, path, receipt)
                if not selection.fits(chosen):
                    skipped = "与更有说明作用的镜头过近或构图重复"
                    continue
                if use.kind == "change":
                    at = round((use.at_ms - action.start_ms)*FPS/1000)
                    if not (9 <= at <= last-first-24 and
                            _on_page(pages[m.take], (first+at, first+at+1), [use.anchor])):
                        skipped = "变化与原话不同步或没有看清前后状态的时间"
                        continue
                    if not _visible_change(path, action):
                        skipped = "变化时码前后的动作框内看不到清晰差异"
                        continue
                    row["change_at"] = at
                if use.kind == "alternatives":
                    product = _product(action, aspect, row, pages[m.take])
                    if not product:
                        skipped = "两种呈现缺少明确的可选关系，或同一物件未对齐读时与轮廓"
                        continue
                    row.update(move="alternatives", product=product, labels=[use.anchor, action.product.context_anchor],
                               caption_band="below")
                    if event := action.product.event:
                        at = product["at"] + round((event.at_ms-action.product.at_ms)*FPS/1000)
                        if (product["at"]+6 <= at <= last-first-12 and _visible_change(path, action, event.at_ms)):
                            row["event"] = {"action": event.action, "at": at, "source_ms": event.at_ms}
                        else:
                            notes.append(f"场景 {i} 未能核对动作时码和前后变化，略过现场声")
                chosen[m.topic] = [selection]
                details.add(_normalise(use.detail))
            if elaborate:
                row.update(_movement(action, path, m, row, plan, pages[m.take], styles, cues,
                                     audit["timeline"][m.take], length, aspect))
                if row.get("move") == "print":
                    # Allow a crop only when the action fits the actual inset as well as its fallback.
                    print_aspect = PRINT_RECT[2]/PRINT_RECT[3]
                    if not _focus(action.subject_box, aspect, print_aspect, .035):
                        row.pop("move")
                        notes.append(f"场景 {i} 照片边缘会裁到动作，保留原分屏")
                if (action.lead_anchor or action.swatches) and row.get("move") not in ("expand", "swatch"):
                    notes.append(f"场景 {i} 的前置语句、余量或色样不符，只用常规镜头")
                if action.board and row.get("move") != "board":
                    notes.append(f"场景 {i} 的指示动作与原话、停留或构图不符，保留基础画面")
            if i in partners and row.get("move") == "print":
                before, index, other = partners[i]
                try:
                    p, rec, ids, available, ratio = _asset(settings, other, cameras)
                except (OSError, ValueError, RuntimeError, KeyError, TypeError, ZeroDivisionError):
                    notes.append(f"场景 {index} 素材或权限不足，取消物件接续")
                else:
                    crop = _focus(other.subject_box, ratio, 9/16, .04)
                    interval = _interval(before, pages[m.take], boundary, available-REVEAL, True)
                    if (crop and interval and interval[1] == first and interval[0] >= max(left, end+FPS)
                            and _on_page(pages[m.take], interval, other.anchors)
                            and not (used | keys) & ids and last-interval[0] <= remaining and other.end_ms):
                        point = _point(other.point, ratio, 9/16, crop)
                        row.update(target=_point(action.point, aspect, print_aspect, focus), entry=point)
                        prelude = {"topic": m.topic, "frames": list(interval), "style": "match", "move": "ink",
                                   "focus": crop, "point": point, "motif": other.motif}
                        _register(spec, audit, inputs, plan, before, index, other, prelude, {"kind": "full"}, p, rec)
                        paired.add(index)
                        styles.append("match")
                        used.update(ids)
                        remaining -= first-interval[0]
            if action.product and elaborate:
                product = _product(action, aspect, row, pages[m.take]) if row.get("entry") else None
                if product:
                    row["product"] = product
                else:
                    notes.append(f"场景 {i} 没有对齐两种展示的原话、轮廓或源时间，取消单品展示")
            if legacy:
                _register(spec, audit, inputs, plan, m, i, action, row, layout, path, receipt)
                styles.append(style)
                end = last
                if not detail:
                    last_panel = style
            remaining -= last-first
            topics.add(m.topic)
            used.update(keys)
            break
        else:
            notes.append(f"场景 {i} {skipped}，保留主讲")
    for topic in sorted(chosen):
        for shot in chosen[topic]:
            plan = spec["speaker_edit"][shot.moment.take]
            if shot.layout["kind"] == "full":
                shot.row["style"] = _detail_style(styles, recent)
            styles.append(shot.row["style"])
            _register(spec, audit, inputs, plan, shot.moment, shot.index, shot.action, shot.row,
                      shot.layout, shot.path, shot.receipt)
    if styles:
        if legacy:
            notes.append("人工指定旧版选镜，可能出现人物抠像或人后图板，需检查轮廓与每一处新增信息")
        modules["illustrations"] = styles
        history = {"scene_assets": [_asset_id(job.illustrations[s["index"]-1]) for s in audit["illustrations"]]}
        for style in styles:
            if style in ("push", "pull"):
                history.setdefault("first_detail", style)
            elif style in ("stacked", "cutout", "window"):
                history.setdefault("first_panel", style)
        audit["scene_history"] = history
        notes.append("示意镜头只说明可见细节，不充当案例证据。复看时确认拿掉画面会丢失什么信息")
