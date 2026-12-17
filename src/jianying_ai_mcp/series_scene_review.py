"""Report actual editorial decisions and useful viewing times, without prescribing a cut frequency."""
from __future__ import annotations

from .series_assembly import FPS


def _clock(frame):
    return round(frame/FPS, 3)


def _plain(total, intervals):
    """The longest stretch without an authored label or an illustration. Camera moves do not count."""
    cursor = 0
    best = (0, 0)
    for a, b in sorted(intervals)+[(total, total)]:
        if a-cursor > best[1]-best[0]:
            best = cursor, a
        cursor = max(cursor, b)
    return {"frames": list(best), "start_s": _clock(best[0]), "end_s": _clock(best[1]),
            "duration_s": _clock(best[1]-best[0])}


def compact(scene):
    """The full polygon stays in the receipt and lock. The production agent needs only its timing."""
    if "board" in scene:
        return {**scene, "board": {"at": scene["board"]["at"]}}
    if "product" in scene:
        return {**scene, "product": {k: v for k, v in scene["product"].items() if k not in ("outline", "holes")}}
    return scene


def report_scenes(report, total, planned=()):
    """Report on the assembled layers, including rendering-time downgrades."""
    scenes = report.get("illustrations", [])
    purposes = {(s["topic"], tuple(s["frames"])): s["reason"] for s in planned if s.get("reason")}
    occupied = [m["frames"] for m in report.get("marks", [])]
    cues, topics = [], set()
    used = 0
    for scene in scenes:
        a, b = scene["frames"]
        if scene.get("omitted"):
            cues.append({"topic": scene["topic"], "start_s": _clock(a), "end_s": _clock(b),
                         "treatment": "camera", "review": scene["fallback"]})
            continue
        topics.add(scene["topic"])
        occupied.append([a, b])
        used += b-a
        actual = scene.get("move") if not scene.get("fallback") else None
        cue = {"topic": scene["topic"], "start_s": _clock(a), "end_s": _clock(b),
               "treatment": actual or scene["style"]}
        if "purpose" in scene:
            cue["purpose"] = scene["purpose"]
            if reason := purposes.get((scene["topic"], (a, b))):
                cue["reason"] = reason
        if scene.get("presenter_frames"):
            cue["presenter_s"] = [_clock(f) for f in scene["presenter_frames"]]
        if event := scene.get("event"):
            cue["event_s"] = _clock(a+event["at"])
        if scene.get("sound_marks"):
            cue["sounds"] = [{"action": m["action"], "at_s": _clock(m["impact"])}
                             for m in scene["sound_marks"]]
        matte = scene.get("temporal") or scene.get("board_review") or {}
        if matte.get("edge_watch"):
            cue["edge_watch"] = matte["edge_watch"]
        if scene.get("fallback"):
            cue["review"] = scene["fallback"]
            if scene.get("move") == "board":
                cue["treatment"] = "folio"
            elif scene.get("move") == "sample":
                cue["treatment"] = "detail_portrait"
                cue["purpose"] = "detail"
                cue.pop("reason", None)
        elif actual == "expand":
            cue["enter_s"] = _clock(a-scene["lead_frames"])
        elif actual == "ink":
            cue["match_s"] = _clock(b)
        elif actual in ("print", "alternatives") and "product" in scene:
            cue["context_s"] = _clock(a+scene["product"]["at"])
        elif "change_at" in scene:
            cue["change_s"] = _clock(a+scene["change_at"])
        elif actual in ("swatch", "sample") and scene.get("chip_starts"):
            cue["color_s"] = _clock(a+min(scene["chip_starts"]))
        elif actual == "board":
            cue["touch_s"] = _clock(a+scene["board"]["at"])
            cue["foreground_exit_s"] = _clock(a+scene["desk_end"])
        cues.append(cue)
    result = {"illustrated_topics": len(topics), "illustration_frames": used,
              "longest_camera_only": _plain(total, occupied), "watch": cues}
    labels = [{"action": m["action"], "at_s": _clock(m["impact"])}
              for tag in report.get("marks", []) for m in tag.get("sound_marks", [])]
    if labels:
        result["label_sounds"] = labels
    return result


def scene_state(report):
    """Keep the resolved picture choices, not detector scores or machine-local paths."""
    pictures = [{k: s[k] for k in ("frames", "topic", "style", "move", "fallback", "creases", "caption_band",
                              "omitted", "presenter_frames", "event", "opening_focus", "sound_marks",
                              "chip_side", "chip_starts", "chip_origins", "lead_frames", "desk_end", "board_side") if k in s}
                for s in report.get("illustrations", [])]
    return pictures + [{"kind": t["kind"], "frames": t["frames"], "sound_marks": t["sound_marks"]}
                       for t in report.get("marks", []) if t.get("sound_marks")]
