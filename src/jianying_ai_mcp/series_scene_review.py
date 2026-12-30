"""Report actual editorial decisions and useful viewing times, without prescribing a cut frequency."""
from __future__ import annotations

from hashlib import sha256
import json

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
        if scene.get("presenter_outline_px") and not scene.get("fallback"):
            cue["presenter_outline_px"] = scene["presenter_outline_px"]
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
    if motion := report.get("motion"):
        result["motion"] = [{**item, "start_s": _clock(item["frames"][0]), "end_s": _clock(item["frames"][1]),
                             **({"impact_s": _clock(item["impact"])} if "impact" in item else {})}
                            for item in motion["placed"]]
        if motion["omitted"]:
            result["omitted_motion"] = motion["omitted"]
    return result


def scene_state(report):
    """Keep the resolved picture choices, not detector scores or machine-local paths."""
    pictures = [{k: s[k] for k in ("frames", "topic", "style", "move", "design", "transition", "accent",
                              "fallback", "creases", "caption_band",
                              "omitted", "presenter_frames", "presenter_outline_px", "event", "opening_focus", "sound_marks",
                              "chip_side", "chip_starts", "chip_origins", "lead_frames", "desk_end", "board_side") if k in s}
                for s in report.get("illustrations", [])]
    return pictures + [{k: t[k] for k in ("kind", "frames", "numbered_step", "sound_marks") if k in t}
                       for t in report.get("marks", []) if t.get("sound_marks") or t.get("numbered_step")]


def landed_sounds(report):
    """Only real, surviving contacts. A planned mark can lose its title or picture."""
    groups = (report.get("illustrations", ()), report.get("marks", ()),
              report.get("motion", {}).get("placed", ()))
    return [m for group in groups for row in group if not row.get("omitted") for m in row.get("sound_marks", ())]


def source_report(lock: dict, report: dict, ok: bool) -> dict:
    """Separate permission, matching, retrieval and actual use. A cache hit isn't a shot."""
    policy = lock["source_policy"]
    groups = lock.get("library_groups", [])
    expected = [item for group in groups for item in group["items"]]
    assets = lock.get("stock", {}).get("assets", [])
    missing = [item["item"] for item in assets if item["status"] == "unavailable"]
    shown = [s for s in report.get("illustrations", []) if not s.get("omitted")]
    motion = report.get("motion", {})
    sounds = [m["action"] for m in landed_sounds(report)]
    marks = [m["kind"] for m in report.get("marks", [])]
    if not ok:
        status, reason = "review_required", "编译或回读未通过，先查看本次失败原因。"
    elif policy["library"] == "disabled":
        status, reason = "provided_only", policy.get("notice", "已限制来源，保留实拍和可用的原话动效。")
    elif "library_groups" not in lock:
        status, reason = "unsupported", "此题材没有匹配的自动素材规则，按原配方制作。"
    elif "stock" not in lock or lock["stock"].get("pictures") == "editor":
        status, reason = "editor_choice", "按编辑指定的素材或构图制作，未自动补配画面。"
    elif not expected:
        status, reason = "no_match", "原话没有命中可解释观点的镜头组，保留主讲。"
    elif len(shown) == len(expected) and not any(s.get("fallback") for s in shown):
        status, reason = "applied", "命中的示意镜头均已编译，按实际时码核对画面和声音。"
    elif shown:
        status, reason = "partial", "部分镜头未配齐或构图降级，查看 stock.assets 和 checks.scene_review。"
    elif set(expected).intersection(missing):
        status, reason = "unavailable", "已匹配原话，素材不可用或缺一侧。保留主讲，不用无关镜头补位。"
    else:
        status, reason = "not_used", "未通过时长、构图或画面检查。按 notes 和 checks.scene_review 复核。"
    result = {**policy, "status": status, "reason": reason, "matched_groups": groups,
              "unavailable": missing, "illustrations": len(shown), "marks": marks,
              "action_sounds": sounds, "music": lock["modules"].get("sound") == "ducked"}
    if total := lock["modules"].get("numbered_steps"):
        actual = sum(bool(m.get("numbered_step")) for m in report.get("marks", []))
        result["step_display"] = "item" if actual == total else "caption"
    if motion and ok:
        result["motion"] = {"style": motion["style"],
                            "placed": [s["bank"]+"."+s["id"] for s in motion["placed"]],
                            "omitted": len(motion["omitted"])}
        direction = lock.get("motion_direction", {})
        if "lookback" in direction:
            result["motion"].update(variant=direction["variant"], lookback=direction["lookback"])
    if lock.get("music_mix"):
        result["music_mix"] = lock["music_mix"]
    selected = []
    if lock.get("stock", {}).get("mode") == "search":
        spans = {(s["topic"], tuple(s["frames"])) for s in shown}
        pictures = {s.get("resource_key") for s in lock.get("illustrations", ())
                    if (s["topic"], tuple(s["frames"])) in spans}
        for asset in assets:
            used = (asset.get("resource_key") in pictures if asset["type"] == "video" else
                    result["music"] if asset["type"] == "music" else asset["item"] in sounds)
            used = bool(ok and used and asset["status"] == "verified_file")
            row = {k: asset[k] for k in ("type", "item", "query", "via", "resource_key", "title", "reason") if k in asset}
            selected.append({**row, "used": used, "skipped_candidates": len(asset["attempts"])})
        result["library_selections"] = selected
        if "music" in missing:
            result["music_notice"] = "剪映候选配乐均未通过，成片仅保留原声和可用的动作声。"
    if ok:
        # A comparison of editorial choices for the same recordings, not a media checksum.
        cuts = [{k: row[k] for k in ("source_id", "role", "first", "last", "source_frames",
                                      "frames", "topic", "subtopics", "page_onsets") if k in row}
                for row in lock["timeline"]]
        content = [lock["recipe"], cuts, lock["modules"], report.get("camera"),
                   report.get("marks"), scene_state(report)]
        if motion:
            content.append(motion)
        if selected:
            content.append([(asset["item"], asset["sha256"]) for asset, row in zip(assets, selected, strict=True)
                            if row["used"]])
        if lock.get("music_mix"):
            content.append(lock["music_mix"])
        result["edit_signature"] = sha256(json.dumps(content, sort_keys=True).encode()).hexdigest()
    return result
