"""Bind a reviewed hit to a picture action. All audio stays on editable, existing sound-cue tracks."""
from __future__ import annotations

import json
import math
from pathlib import Path
import re
import wave

import numpy as np

from .edit_recipe import _digest
from .production_graphics import ProductionError, absolute_file
from .series_assembly import FPS
from .series_recipes import Music, SoundSample


# Jianying public catalogue IDs, SHA-256 of the auditioned WAV and source in/contact/out in ms.
# No embedded audio, downloads or inferred rights. The same paper recording has two distinct actions.
_PAPER = ("7385620690349967401", "451cac1b75f2d9ef8e3044125a14b0009df20e63cba63ec3998b17db77b6d1cd")
_TAB = ("7385615397570185252", "0b6eb884ef32e97c417a03494a030767439b7fef708774a6ca6fe80781ed7ce3", 11, 79, 248)
SAMPLES = {
    "choice": ("7385614319382612022", "6c38b1a9551fc868c3487c39548154db87c555cffb537d97db104784df8c0203",
               0, 6, 674),
    "paper": (*_PAPER, 590, 923, 1160),
    "slide": (*_PAPER, 162, 295, 567),
    "fold": ("7385620667780515852", "4fcdaba96fe643c01c967593d1b95b816035c520d7512660a0b209477c6317d3",
             314, 1013, 1150),
    "shutter": ("7385629873921280019", "328ffde4863d2abfbd8a7c85968d4b0bf4b28102eafc076368f7f69a5ec6172b",
                103, 170, 540),
    "pour": ("7385616836154132499", "ded3b53a508047f4133308cbf61df21ed203b8f358bd3f85a73121f9df380eff",
             32, 99, 1300),
    "stamp": _TAB,
    "sample": _TAB,
}


def library_receipt(asset: Music, kind: str) -> Path:
    """Validate the existing web-stock cache pair. Never acquire assets or grant rights here."""
    path = absolute_file(asset.source, "剪映音频")
    if path.parent.name != "downloads" or not re.fullmatch(r"[0-9a-f]{32}", path.stem):
        raise ValueError("缺剪映音源下载记录")
    receipt = path.parent.parent / "candidates" / (path.stem + ".json")
    raw = json.loads(receipt.read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict) or any(raw.get(k) != v for k, v in {
        "candidate_id": path.stem, "resource_key": asset.resource_key,
        "asset_type": kind, "acquisition": "official_audio_cdn",
    }.items()):
        raise ValueError("剪映音源编号或类型不符")
    return receipt


def _sample(action, asset):
    sample = asset.sample
    if sample is None:
        entry = SAMPLES.get(action)
        if not entry or entry[0] != asset.resource_key:
            raise ValueError("没有此动作的已试听音源")
        _, digest, a, at, b = entry
        sample = SoundSample(sha256=digest, start_ms=a, impact_ms=at, end_ms=b)
    if _digest(Path(asset.source)) != sample.sha256:
        raise ValueError("与已试听音源不一致")
    return sample


def _shape_contact(action, data, rate, gain):
    """Lift the two chime attacks or the first splash without making the later ring or stream louder."""
    # Only the pinned recordings have known quiet attacks, measured from the approved in point.
    # Reduce the tail in the PCM and compensate on the editable track to avoid clipping the file.
    start, stop, lift = {"choice": (.132, .2, 1.64), "pour": (.225, .425, 1.84)}[action]
    t = np.clip((np.arange(len(data))/rate - start)/(stop-start), 0., 1.)
    multiplier = min(.64/gain, lift)
    envelope = 1.-t*t*(3.-2.*t)*(1.-1./multiplier)
    data *= envelope[:, None]
    return min(gain*multiplier, .18/float(np.abs(data).max()))


def _trim(action, asset, folder):
    if asset.rights != "cleared":
        raise ValueError("未确认使用权限")
    receipt = library_receipt(asset, "sound")
    sample = _sample(action, asset)
    with wave.open(asset.source, "rb") as stream:
        rate, channels = stream.getframerate(), stream.getnchannels()
        if (not 8000 <= rate <= 96000 or channels not in (1, 2) or stream.getsampwidth() != 2
                or sample.end_ms*rate > 1000*stream.getnframes()):
            raise ValueError("动作声格式或源时间不符")
        frames = (sample.end_ms-sample.start_ms)*FPS//1000
        attack = round((sample.impact_ms-sample.start_ms)*FPS/1000)
        count = math.floor(frames*rate/FPS)
        stream.setpos(round(sample.start_ms*rate/1000))
        data = np.frombuffer(stream.readframes(count), dtype="<i2").reshape(count, channels).astype(np.float32)
    data /= 32768
    # Fade only inside the approved window. Leave the natural attack and the main voice alone.
    fade = min(count//5, round(rate*.006))
    tail = min(count//4, round(rate*(.09 if action in ("pour", "choice") else .035)))
    data[:fade] *= np.linspace(0, 1, fade)[:, None]
    data[-tail:] *= np.linspace(1, 0, tail)[:, None]
    peak = float(np.abs(data).max())
    energy = np.cumsum(np.r_[0., np.mean(data**2, axis=1)], dtype=np.float64)
    box = round(rate*.03)
    loud = math.sqrt(float(np.max(energy[box:]-energy[:-box]))/box)
    centre = round((sample.impact_ms-sample.start_ms)*rate/1000)
    if (not 0 <= attack < frames or peak < .02 or not np.any(
            np.abs(data[max(0, centre-box):centre+box]) >= max(.006, .04*peak))):
        raise ValueError("落点所在窗口内没有可核对的声音")
    # A pitched chime in the speech band needs less energy than cloth or paper.
    level = {"choice": .019, "stamp": .027, "sample": .031}.get(action, .038)
    gain = round(min(.64, .18/peak, level/loud), 5)
    if asset.sample is None and action in ("choice", "pour"):
        gain = round(_shape_contact(action, data, rate, gain), 5)
    target = folder / f"action-{action}.wav"
    with wave.open(str(target), "wb") as out:
        out.setparams((channels, 2, rate, 0, "NONE", "NONE"))
        out.writeframes(np.rint(data*32768).astype("<i2").tobytes())
        # Protect the last picture frame against duration rounding in the media probe.
        out.writeframes(bytes((math.ceil(rate*.001)+1)*channels*2))
    return target, receipt, frames, attack, gain


def _span(scene):
    return scene["frames"] if "frames" in scene else (scene["at"], scene["end"])


def _recap(tag, plan):
    if tag.get("kind") == "pair" and plan:
        return next((s for s in plan.get("illustrations", ()) if s.get("style") == "delivery"
                     and s.get("accent") and s["frames"][1] == tag["end"]), None)


def events(scene, plan=None):
    """Program-frame contacts of the native gestures, independent of the attached sound."""
    a, b = _span(scene)
    move = scene.get("move")
    if scene.get("bridge"):
        from .scene_director import TRANSITIONS, impact
        delay = impact(TRANSITIONS[scene["bridge"]]) if scene.get("bridge_role") == "return" else 0
        yield "turn", a+delay
    elif paired := _recap(scene, plan):
        from .scene_director import title_contact
        yield "press", a+title_contact(paired["accent"], b-a)
    elif "kind" in scene and scene.get("accent"):
        from .scene_director import title_contact
        yield {"choice": "choice", "action": "stamp"}.get(scene["kind"], "press"), a+title_contact(scene["accent"], b-a)
    elif scene.get("kind") == "choice" and scene.get("stagger") == 3:
        # The two options settle three frames apart, on the two notes in the same recording.
        yield "choice", a+7
    elif scene.get("kind") == "action":
        yield "stamp", a+4
    elif scene.get("kind") == "item" and scene.get("numbered_step"):
        yield "press", a+4
    elif move == "join":
        yield "paper", a
    elif move == "open_room":
        yield "fold", a+21
    elif move == "shift_desk":
        from .scene_director import TRANSITIONS, impact
        yield "slide", a+(impact(TRANSITIONS[scene["transition"]]) if scene.get("transition") else 6)
    elif move == "sample":
        yield "sample", a+scene["sample_frame"]+7
    elif move == "alternatives":
        yield "shutter", a
        if event := scene.get("event"):
            yield event["action"], a+event["at"]


def _gestures(plan):
    if plan.get("bridge"):
        yield plan
    yield from plan.get("illustrations", ())
    yield from plan.get("tags", ())


def set_actions(job, spec, audit, folder, inputs, *, library=None):
    if job.overrides.sound == "voice" or job.overrides.illustration_policy != "story":
        return
    if (not job.action_sounds and not job.accent and library is not None
            and audit.get("stock") is library.log):
        # The very same contacts drive search, placement and readback. Don't
        # acquire sound for a half pair or for scenes discarded by illustration.
        needed = dict.fromkeys(k for p in spec["speaker_edit"] if p.get("continuous_framing")
                               for s in _gestures(p) for k, _ in events(s, p))
        job.action_sounds.update({k: hit for k in needed if (hit := library.sound(k))})
    if not job.action_sounds:
        return
    cache, used = {}, {}
    previous_end = -FPS
    for plan, beat in zip(spec["speaker_edit"], spec["beats"], strict=True):
        first, last = plan["frames"]
        if not plan.get("continuous_framing"):
            continue
        scenes = _gestures(plan)
        for scene in sorted(scenes, key=lambda s: _span(s)[0]):
            a, b = _span(scene)
            for action, impact in events(scene, plan):
                if not (asset := job.action_sounds.get(action)):
                    continue
                if action not in cache:
                    try:
                        cache[action] = _trim(action, asset, folder)
                    except (OSError, ValueError, EOFError, wave.Error, ProductionError):
                        cache[action] = None
                        audit["notes"].append(f"动作声 {action} 的许可、回执或已试听片段不符，保留原声")
                if not cache[action]:
                    continue
                path, receipt, frames, attack, gain = cache[action]
                at = impact-attack
                if at < max(first, previous_end+3, a-15) or at+frames > min(last, b):
                    audit["notes"].append(f"动作声 {action} 余量不足或与相邻动作重叠，略过")
                    continue
                cues = beat.setdefault("sound_cues", [])
                # Replace a word accent here instead of doubling the impact.
                def separate(cue):
                    start = first+round(cue["at"]*FPS)
                    end = start+round(cue["duration"]*FPS)
                    return cue.get("purpose") != "原话重音" or end+5 <= at or start >= at+frames+5

                cues[:] = [cue for cue in cues if separate(cue)]
                cues.append(dict(source=str(path), at=(at-first)/FPS, duration=frames/FPS,
                                 volume=gain, purpose="动作声 "+action))
                cues.sort(key=lambda c: c["at"])
                mark = dict(action=action, start=at, frames=frames, impact=impact, volume=gain,
                            resource_key=asset.resource_key)
                scene.setdefault("sound_marks", []).append(mark)
                inputs.update((asset.source, str(receipt)))
                used[action] = asset.resource_key
                previous_end = at+frames
    if used:
        audit["modules"]["action_sounds"] = used
        if not any(c.get("purpose") == "原话重音" for b in spec["beats"] for c in b.get("sound_cues", [])):
            audit["modules"].pop("accent", None)


def attached_cues(cues, plans, index, warnings):
    """A copied beat can outlive its illustration. Leave manually authored sounds alone."""
    plan = plans[index] if isinstance(plans, list) and index < len(plans) else {}
    marked = {mark["action"] for scene in _gestures(plan)
              for mark in scene.get("sound_marks", [])}
    retained = []
    for cue in cues:
        path = Path(cue.get("source", ""))
        action = path.stem.removeprefix("action-")
        if (action in (*SAMPLES, "press", "turn") and path.name == f"action-{action}.wav"
                and cue.get("purpose") == "动作声 " + action
                and path.parent.name.startswith("job-") and path.parent.parent.name == "series"
                and path.parent.parent.parent.name == "production" and action not in marked):
            warnings.append(f"第 {index+1} 镜没有对应的画面动作，已撤下自动配套的动作声 {action}")
        else:
            retained.append(cue)
    return retained


def resolve_labels(plans, report, sounds, fps):
    """A planned title may be dropped for missing type or face clearance."""
    labels = {(s["kind"], *s["frames"]): s for s in (report or {}).get("marks", [])}
    for plan in plans:
        if plan.get("bridge") and plan.get("sound_marks"):
            actual = next((s for s in (report or {}).get("motion", {}).get("placed", ())
                           if s["bank"] == "transition" and s["id"] == plan["bridge"]
                           and s["frames"][0] <= plan["frames"][0] < s["frames"][1]), None)
            resolve_actions([{**plan, "omitted": actual is None}], sounds, fps)
            if actual:
                actual["sound_marks"] = plan["sound_marks"]
        for tag in plan.get("tags", []):
            if tag.get("sound_marks"):
                recap = _recap(tag, plan)
                actual = (labels.get(("division", *recap["frames"])) if recap else
                          labels.get((tag["kind"], tag["at"], tag["end"])))
                if actual and (recap or tag).get("accent") != actual.get("accent"):
                    actual = None
                resolve_actions([{**tag, "omitted": actual is None}], sounds, fps, plan=plan)
                if actual:
                    actual["sound_marks"] = tag["sound_marks"]


def resolve_actions(scenes, sounds, fps, *, plan=None):
    """Reject detached effects, and withdraw only the associated sound if a pair lost its foreground."""
    for scene in scenes:
        marks = scene.get("sound_marks", [])
        if not marks:
            continue
        expected = dict(events(scene, plan))
        withdrawn = scene.get("omitted") or (scene.get("move") == "sample" and scene.get("fallback"))
        seen = set()
        for mark in marks:
            action = mark["action"]
            if action in seen or action not in expected or expected[action] != mark["impact"]:
                raise ProductionError("动作声与分镜落点不符")
            matches = [clip for clip in sounds if (
                Path(clip.get("source", "")).name == f"action-{action}.wav"
                and round(clip["start"]*fps/1e6) == mark["start"]
                and round(clip["duration"]*fps/1e6) == mark["frames"]
                and abs(clip["volume"]-mark["volume"]) < 1e-5)]
            if len(matches) != 1 or not mark["start"] <= mark["impact"] < mark["start"]+mark["frames"]:
                raise ProductionError("动作声的音源、时间或音量与装配计划不符")
            seen.add(action)
            if withdrawn:
                sounds.remove(matches[0])
        if withdrawn:
            del scene["sound_marks"]
