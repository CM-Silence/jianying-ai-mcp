"""Compile approved actions to removable plates. Native type stays editable."""
from __future__ import annotations

import numpy as np
from PIL import Image

from .scene_accents import ACCENTS, render_accent
from .scene_director import _entry, title_contact
from .scene_frames import encode_layer
from .scene_transitions import TRANSITIONS, render_transition


def _clock(frame):
    return frame * 1_000_000 // 30


def _exposures(key, source, face=None):
    """Keep a continuous return. The remaining sheet must not land across the eyes."""
    count = TRANSITIONS[key]["frames"]
    if face:
        (cx, cy), size = face
        h, w = source.shape[:2]
        x = (np.arange(w, dtype=np.float32)/w - cx) / (size*h/w)
        y = (np.arange(h, dtype=np.float32)/h - cy) / size
        # Protect a full face, feather into the surrounding shot. Do not
        # cut a hard circular hole into an opaque comparison page.
        radius = np.sqrt(y[:, None]**2 + x[None, :]**2)
        amount = np.clip((1.46-radius)/.66, 0., 1.)
        amount *= amount * (3-2*amount)
    for f in range(count):
        t = f/(count-1)
        exposure = render_transition(key, source, t)
        if face and t > .32:
            progress = min(1., (t-.32)/.29)
            exposure[:, :, 3] = np.rint(exposure[:, :, 3] * (1.-amount*progress**2*(3-2*progress)))
        yield exposure


def bridge_layer(settings, folder, base, start, source, key, *, face=None):
    """Move just the last approved exposure away from the live next layer."""
    h, w = source.shape[:2]
    count = TRANSITIONS[key]["frames"]
    path = folder / f"reveal-{start}-{key}.mov"
    encode_layer(settings, path, (w, h), _exposures(key, source, face), alpha=True)
    return {**base, "start": start, "source": str(path), "source_start": 0,
            "duration": round(count*1e6/30), "source_duration": round(count*1e6/30)}


def _layer(path, a, b, size=(1080, 1920), centre=(540, 960)):
    w, h = size
    x, y = centre
    scale = max(w/1080, h/1920)
    return {"start": _clock(a), "duration": _clock(b)-_clock(a),
            "source": str(path), "source_start": 0, "source_duration": round((b-a)*1e6/30),
            "volume": 0, "_overlay_alpha": True, "panel_rect": [round(x-w/2), round(y-h/2), w, h],
            "clip": {"scale_x": scale, "scale_y": scale, "transform_x": x/540-1, "transform_y": 1-y/960}}


def accent_frames(key, size, count):
    """Land exactly on the audio contact, hold, then release without looping."""
    meta = ACCENTS[key]
    hit = title_contact(key, count)
    leave = count-1-min(round((meta["frames"]-1)*.30), (count-2)//3)
    for f in range(count):
        if f <= hit:
            t = meta["impact"] * f/hit
        elif f <= leave:
            t = meta["impact"] + (.68-meta["impact"])*(f-hit)/(leave-hit)
        else:
            t = .68 + .32*(f-leave)/(count-1-leave)
        yield render_accent(key, size, t)


def _dress(label, colour, size, x, y):
    label.pop("background", None)
    label["style"].update(color=colour, size=round(size, 3))
    label["clip"].update(transform_x=x/540-1, transform_y=1-y/960, rotation=0.)
    label.update(border={"color": [.045, .052, .075], "alpha": 1., "width": 30},
                 shadow={"color": [0, 0, 0], "alpha": .60, "distance": 3, "diffuse": 3})


def _title(seat, key, tags, marks):
    """Use only labels that survived headroom, font, occlusion and list checks."""
    a, b = seat.start, seat.end
    kind = "division" if seat.role == "division" else seat.owners[0]["kind"]
    mark = next((m for m in marks if m["kind"] == kind and m["frames"][1] == b
                 and (kind == "division" or m["frames"][0] == a)), None)
    if not mark:
        return None
    labels = [t for t in tags if _clock(a) <= t["start"] < _clock(a+8)
              and t["start"]+t["duration"] == _clock(b)]
    if not labels or len(labels) != (1 if kind == "division" else mark["layers"]):
        return None
    # One backing per heading, including a three-part opening. Do not animate
    # three competing boxes. The upper face clearance is checked by direct().
    multi = len(labels) > 1
    centre = (305, 854) if kind == "division" else (540, 225)
    units = [max(1., sum(1. if ord(c) > 255 else .56 for c in t["text"])) for t in labels]
    gap = 34
    w = 568 if kind == "division" else (1016 if multi else min(996, max(532, round(units[0]*113))))
    w += w % 2
    h = 162 if w >= 900 else 148
    size = min((.76*w-gap*(len(labels)-1))/(sum(units)*6.12*1.042), .56*h/(6.12*1.042), 14.2)
    if size < 8:
        return None
    palette = [[1., .99, .93], [1., .875, .445], [.53, 1., .865]]
    if kind == "division":
        # The two quotations have equal status. The earlier one is a quiet
        # settled still. Only the response gets a second moving entrance.
        first = next((t for t in tags if t["start"] == _clock(mark["frames"][0])
                      and t["start"]+t["duration"] == _clock(b)), None)
        if first is None:
            return None
        size = min(size, .76*w/(max(1, len(first["text"]))*6.12*1.042))
        if size < 8:
            return None
        _dress(first, palette[2], size, centre[0], 241)
    cursor = centre[0]-(sum(units)*6.12*size+gap*(len(labels)-1))/2
    for i, (t, u) in enumerate(zip(labels, units)):
        width = u * 6.12 * size
        color = palette[i if kind == "choice" else (1 if kind == "division" or i else 2)]
        _dress(t, color, size, cursor+width/2, centre[1])
        cursor += width + gap
    mark["accent"] = key
    return (w, h), centre


def _cut(settings, folder, tracks, report, seat, key):
    a, b = seat.bounds(key)
    if seat.role == "return":
        from .scene_exposure import last_division
        face = next((r.get("entry_face") for r in report["camera"] if r["frames"][0] == a), None)
        if not face:
            return None
        source = last_division(tracks, a)
        if source is None:
            return None
        base = _layer("", a, b)
        item = bridge_layer(settings, folder, base, _clock(a), source, key, face=face)
        item["duration"] = base["duration"]
        return item
    # Edge-only kinetic masks never sample or stop a speaker's mouth.
    from .scene_ribbons import ribbon_frames
    nearby = [p for p in report["camera"] if p["frames"][0] < b and a < p["frames"][1]]
    if len(nearby) != 2 or any(not p.get("clear_edges") for p in nearby):
        return None
    path = folder / f"cut-{a}-{key}.mov"
    encode_layer(settings, path, (1080, 1920), ribbon_frames(key, (1080, 1920)), alpha=True)
    return _layer(path, a, b)


def compile_motion(settings, folder, plans, tracks, tags, report, used):
    """Report actual presence independently of the recipe or of an MP4 export."""
    titles, cuts, placed, skipped = [], [], [], []
    active = {tuple(s["frames"]) for s in report.get("illustrations", ())
              if not s.get("omitted") and not (s["style"] == "palette" and s.get("fallback"))}
    for seat, key in used:
        entry = _entry(seat, key)
        a, b = entry["frames"]
        if seat.bank == "accent":
            result = _title(seat, key, tags, report["marks"])
            if not result:
                skipped.append({**entry, "reason": "题签未能整组避让或文字太长"})
                continue
            size, centre = result
            path = folder / f"accent-{a}-{key}.mov"
            encode_layer(settings, path, size, accent_frames(key, size, b-a), alpha=True)
            titles.append(_layer(path, a, b, size, centre))
            if seat.role == "division":
                still = folder / f"quote-{a}-{key}.png"
                bgra = render_accent(key, size, .62)
                Image.fromarray(bgra[:, :, [2, 1, 0, 3]]).save(still)
                titles.append(_layer(still, seat.owners[0]["frames"][0], b, size, (305, 241)))
        elif seat.field == "bridge":
            layer = _cut(settings, folder, tracks, report, seat, key)
            if not layer:
                skipped.append({**entry, "reason": "未核实留白或末帧，保留直切"})
                continue
            cuts.append(layer)
        elif not all(tuple(s["frames"]) in active for s in seat.owners):
            skipped.append({**entry, "reason": "分镜或取样已撤下，同时撤下动作"})
            continue
        placed.append(entry)
    report["motion"] = {"style": plans[0]["motion_style"], "placed": sorted(placed, key=lambda x: x["frames"][0]),
                        "omitted": skipped}
    return cuts, titles
