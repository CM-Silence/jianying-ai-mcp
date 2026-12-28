"""Prepare safe scenery for the normal timeline compiler, not a flattened export."""
from __future__ import annotations

from contextlib import closing
import math
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryFile
import wave

import cv2
import numpy as np

from .portrait_focus import _pipe
from .production import compile_video_timeline
from .production_graphics import ProductionError
from .scene_frames import encode_layer
from .screen_designs import Stage, crop, ease, render_design
from .screen_director import ACCENTS, FPS, FULL, TRANSITIONS, Fact
from .screen_effects import render_accent, render_transition
from .sound_design import synthesize_sfx

CANVAS = (1920, 1080)


def _frames(settings, folder, source, meta, fact, count, *, rate=FPS):
    """Convert variable-rate sources on their timestamp clock before making cuts.

    Inward rounding keeps even the last pixel outside the approved area out of
    the visual asset. Raw full frames never touch disk. Each subprocess has
    a local-only input and the source audio is read separately.
    """
    w, h = meta["width"], meta["height"]
    x, y, u, v = fact.area or FULL
    left, top = math.ceil(x*w-1e-6), math.ceil(y*h-1e-6)
    right, bottom = math.floor((x+u)*w+1e-6), math.floor((y+v)*h+1e-6)
    n = 1 if fact.still else count
    command = [str(settings.ffmpeg_exe), "-nostdin", "-loglevel", "error", "-ss", f"{fact.start:.6f}",
               "-protocol_whitelist", "file,pipe", "-noautorotate", "-i", str(source), "-an", "-sn",
               "-vf", f"fps={rate}:round=near,format=bgr24,crop={right-left}:{bottom-top}:{left}:{top}:exact=1",
               "-frames:v", str(n), "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
    size = (right-left)*(bottom-top)*3
    with TemporaryFile(dir=folder) as log, _pipe(command, log, stdout=subprocess.PIPE) as process:
        for index in range(n):
            buf = process.stdout.read(size)
            if len(buf) != size:
                if index and index == n-1 and not buf:
                    # A fractional last frame at EOF. Never seek into a different scene.
                    break
                log.seek(0)
                raise ProductionError("源录屏解码不足 " + log.read().decode(errors="replace")[-240:])
            yield np.frombuffer(buf, np.uint8).reshape(bottom-top, right-left, 3)
        if process.wait():
            raise ProductionError("录屏源区间不能解码")


def _camera(key, f, frames):
    """Editable three-axis movement with clamped edges in the original frame."""
    if key not in ("click_zoom", "pull_back", "drift", "retreat", "fear_room", "fear_peek"):
        return None
    anchor = (.5, .5)
    z = 1.045
    if focus := f.local_focus():
        x, y, w, h = focus
        anchor = (x+w/2, y+h/2)
        z = min(2.15, max(1., .89/max(w, h)))
    if key == "retreat":
        z = min(1.48, z)
    if key == "fear_peek":
        z = min(1.38, z)
    if key == "pull_back":
        z = 1.16
    if key == "drift":
        z = 1.036
    start, end = (z, 1.) if key in ("retreat", "pull_back", "fear_room") else (1., z)
    if f.surprise:
        return None
    first = round({"retreat": .30, "fear_peek": .16, "fear_room": .09}.get(key, 0)*frames)
    last = frames-1 if key in ("drift", "fear_peek") else min(frames-1, first+max(12, min(28, int(frames*.38))))
    keys = []
    for i in sorted({round(first+(last-first)*k/6) for k in range(7)}):
        zoom = start+(end-start)*ease((i-first)/max(1, last-first))
        def axis(a):
            return max(1-zoom, min(zoom-1, (1-2*a)*zoom))
        for prop, value in (("uniform_scale", zoom), ("position_x", axis(anchor[0])),
                            ("position_y", -axis(anchor[1]))):
            keys.append({"property": prop, "time": round(i*1e6/FPS), "value": round(value, 6)})
    return keys


def compose_frame(row, frame, t, genre, proof, *, size=CANVAS):
    """The preflight and final plate use the same evidence crop and layout."""
    f = Fact.model_validate(row["fact"])
    if f.surprise:
        stage = Stage(frame, t, size, genre, None, None)
        stage.live()
        return stage.out
    focus = row.get("panel_focus") or row.get("inset_focus") or f.local_focus()
    if row.get("cover"):
        stage = Stage(frame, t, size, genre, focus, None)
        stage.opening_columns()
        return stage.out
    if proof is not None and focus:
        frame, focus = crop(frame, focus), None
    if row.get("lift_shadows"):
        frame = _shadow_detail(frame)
    picture = render_design(row["design"], frame, t, genre=genre, focus=focus, proof=proof, size=size)
    if row.get("reserve_caption"):
        # Keep every control. A single stable inset avoids chasing the HUD with moving subtitles.
        stage = Stage(picture, t, size, genre, None, None)
        stage.panel(picture, (.085, .014, .83, .83), radius=.009)
        return stage.out
    return picture


def _shadow_detail(frame):
    """A single monotone curve for a verified dark still. Preserve black and white points."""
    values = np.arange(256, dtype=np.float32)
    curve = np.rint(values + .69*values*(1.-values/255.)**3).astype(np.uint8)
    return cv2.LUT(frame, curve)


def _picture(settings, folder, source, meta, row, genre, previous, references):
    f = Fact.model_validate(row["fact"])
    length, count = row["frames"], row["source_frames"]
    if row.get("hold_at"):
        count = row["hold_at"]+1
    key = row["design"]
    path = folder/f"shot-{row['index']:03d}.mp4"
    proof = previous.get(f.compare_to)
    reference_focus = row.get("reference_focus") or row.get("panel_focus") or f.local_focus()
    native = _camera(key, f, length)
    area = f.area or FULL
    aspect = area[2]*meta["width"]/(area[3]*meta["height"])
    if (row.get("reserve_caption") or row.get("panel_focus") or row.get("lift_shadows")
            or abs(aspect/(CANVAS[0]/CANVAS[1])-1) > .015):
        native = None
    final = None

    def pictures():
        nonlocal final
        with closing(_frames(settings, folder, source, meta, f, count)) as stream:
            for i in range(length):
                if i == 0 or (not f.still and i < count):
                    current = next(stream, None)
                    if current is not None:
                        frame = current
                if i == min(length-1, row["source_frames"]//2) and row["index"] in references:
                    previous[row["index"]] = (crop(frame, reference_focus) if reference_focus else frame).copy()
                t = i/(length-1)
                if native:
                    output = cv2.resize(frame, CANVAS, interpolation=cv2.INTER_LINEAR)
                else:
                    output = compose_frame(row, frame, t, genre, proof)
                if i == length-1:
                    final = output
                yield output
            # Resume once after the last yield to check FFmpeg's exit status.
            next(stream, None)
    encode_layer(settings, path, CANVAS, pictures())
    if native:
        # An outgoing transition must start at the actual final camera pose.
        z, dx, dy = [p["value"] for p in native[-3:]]
        w, h = CANVAS
        final = cv2.warpAffine(final, np.float32([[z, 0, (1-z+dx)*w/2], [0, z, (1-z-dy)*h/2]]),
                               (w, h), borderMode=cv2.BORDER_REPLICATE)
    shot = {"source": str(path), "frames": length, "volume": 0., "overlays": [], "chapter": f.topic}
    if native:
        shot["keyframes"] = native
    return shot, final


def _overlay(settings, folder, row, outgoing, shot, center, size):
    index = row["index"]
    if key := row["transition"]:
        frames = TRANSITIONS[key]["frames"]
        target = folder/f"cut-{index:03d}.mov"
        # Only a short outgoing plate is needed. The live shot never pauses below it.
        plate = cv2.resize(outgoing, (1280, 720), interpolation=cv2.INTER_AREA)
        encode_layer(settings, target, (1280, 720),
                     (render_transition(key, plate, t/(frames-1)) for t in range(frames)), alpha=True)
        shot["overlays"].append({"source": str(target), "frames": frames, "_overlay_alpha": True})
    if key := row["accent"]:
        target = folder/f"mark-{index:03d}.mov"
        frames = ACCENTS[key]["frames"]
        encode_layer(settings, target, size,
                     (render_accent(key, size, t/(frames-1)) for t in range(frames)), alpha=True)
        scale = max(size[0]/CANVAS[0], size[1]/CANVAS[1])
        shot["overlays"].append({"source": str(target), "frames": frames, "offset_frame": row["accent_at"],
                                 "_overlay_alpha": True, "clip": {"transform_x": center[0]*2-1,
                                 "transform_y": 1-2*center[1], "scale_x": scale, "scale_y": scale}})


def _label(row, shot, game):
    f = row["fact"]
    center = (.161, .093)
    label = row["heading"]
    side = row["design"] == "caption_side" or row.get("cover")
    if side:
        center = (.225, .47)
    elif row["design"] == "navigator":
        center = (.847, .097)
    elif f["focus"]:
        x, y, w, h = Fact.model_validate(f).local_focus()
        if x < .31 and y < .22:
            center = (.847, .097)
    if row.get("pair_labels"):
        at = TRANSITIONS[row["transition"]]["frames"] if row["transition"] else 0
        for i, text in enumerate(row["pair_labels"]):
            shot["overlays"].append({
                "text": text, "offset_frame": at, "frames": row["frames"]-at,
                "clip": {"transform_x": (-.465, .465)[i], "transform_y": -.61},
                "style": {"size": 4.65, "bold": True, "align": 1,
                          "color": [.71, 1., .92] if i else [.92, .9, 1.]},
                "border": {"width": 18, "color": [.018, .02, .05], "alpha": .92}})
    if phrases := row.get("opening_phrases"):
        label = ""
        for i, part in enumerate(phrases):
            stop = phrases[i+1]["at"] if i+1 < len(phrases) else min(row["frames"], row["line_frames"]+6)
            color = [1., .55, .48] if i else [.81, 1., .64]
            for text, y, size, rgb in ((part["text"], .817, 6.3, [1., .97, .95]),
                                       (part["key"], .615, min(9.8, 42/len(part["key"])), color)):
                shot["overlays"].append({
                    "text": text, "offset_frame": part["at"], "frames": stop-part["at"],
                    "style": {"size": size, "bold": True, "align": 1, "color": rgb},
                    "clip": {"transform_x": -.68, "transform_y": y},
                    "keyframes": [{"property": "alpha", "time": 0, "value": .25},
                                  {"property": "alpha", "time": 166667, "value": 1.}],
                    "shadow": {"alpha": .85, "diffuse": 8., "distance": 3.},
                    "border": {"width": 22, "color": [.025, .03, .055]}})
    if row.get("points"):
        for i, p in enumerate(row["points"]):
            shot["overlays"].append({
                "text": p["text"], "offset_frame": p["at"], "frames": row["frames"]-p["at"],
                "clip": {"transform_x": -.555, "transform_y": .40-.275*i},
                "style": {"size": min(10.8, 58/len(p["text"])), "bold": True, "align": 1,
                          "color": ([.72, 1., .92], [1., .98, 1.], [.83, .74, 1.])[i]},
                "keyframes": [{"property": "alpha", "time": 0, "value": .12},
                              {"property": "alpha", "time": 200000, "value": 1.}],
                "shadow": {"alpha": .66, "diffuse": 11., "distance": 2.}})
    if row["warning"]:
        duration = min(row["frames"], 36 if f["surprise"] else 66)
        shot["overlays"].append({
            "text": "前方高能   ·   注意音量", "frames": duration,
            "offset_frame": 0 if f["surprise"] else row["frames"]-duration,
            "style": {"size": 4.4, "color": [1., .83, .67], "bold": True, "align": 1},
            "clip": {"transform_x": .65, "transform_y": .825},
            "background": {"color": "#411923", "alpha": .88, "round_radius": .24, "height": .3, "width": .3}})
        if center[0] > .5 or f["surprise"]:
            label = ""
    box = (540, 136)
    if label:
        size = min(5.7, 40/max(1, len(label)))
        if side:
            size = min(11., 68/max(1, len(label)))
            box = (680, 182)
        at = (TRANSITIONS[row["transition"]]["frames"] if row["transition"] else 0)
        duration = row["frames"]-at if side else min(row["frames"]-at, max(60, 7*len(label)))
        if side and row.get("lead_in"):
            shot["overlays"].append({
                "text": row["lead_in"], "offset_frame": at, "frames": duration,
                "clip": {"transform_x": center[0]*2-1, "transform_y": .355},
                "style": {"size": min(9.6, 60/len(row["lead_in"])), "bold": True,
                          "align": 1, "color": [.985, .98, 1.]},
                "shadow": {"alpha": .63, "diffuse": 10., "distance": 3.}})
        elif side and label != f["topic"] and f["topic"] in f["line"] and len(f["topic"]) <= 12:
            shot["overlays"].append({
                "text": f["topic"], "offset_frame": at, "frames": duration,
                "clip": {"transform_x": center[0]*2-1, "transform_y": .385},
                "style": {"size": 5.1, "bold": True, "align": 1, "color": [.72, 1., .92]},
                "background": {"color": "#182B32", "alpha": .90, "round_radius": .24,
                               "height": .3, "width": .3}})
        accent = [1., .78, .40] if game else ([.83, .75, 1.] if side else [.66, 1., .92])
        k = min(duration-1, 7)
        fade = [{"property": "alpha", "time": round(a*1e6/FPS), "value": value}
                for a, value in [(0, .18), (k, 1.)]] if k > 2 else []
        shot["overlays"].append({
            "text": label, "offset_frame": at, "frames": duration, "clip": {
                "transform_x": center[0]*2-1, "transform_y": 1-2*center[1]},
            "style": {"size": size, "bold": True, "align": 1, "color": accent},
            **({"keyframes": fade} if fade else {}),
            "border": {"width": 20, "color": [.018, .02, .05], "alpha": .93},
            "shadow": {"alpha": .74, "diffuse": 10., "distance": 3.}})
    return center, box


def _caption_lines(line, limit=17):
    if len(line) <= limit:
        return [line]
    # Use whole sentences where possible. Prefer a balanced break over a
    # dangling two-character interjection or splitting a Latin product name.
    marks = "。！？.!?"
    commas = "，、；,：:"
    best = {0: (0., [])}
    for end in range(1, len(line)+1):
        candidates = []
        for start in range(max(0, end-limit), end):
            if start not in best:
                continue
            part = line[start:end]
            if not part.strip() or part != part.strip():
                continue
            cost, rows = best[start]
            break_cost = 0 if end == len(line) or part[-1] in marks else 3 if part[-1] in commas else 17
            if end < len(line) and line[end] in marks+commas:
                break_cost += 80
            if end < len(line) and re.search(r"[A-Za-z0-9]$", part) and line[end].isascii():
                break_cost += 25
            balance = .052*(len(part)-12)**2+max(0, 5-len(part))*5
            candidates.append((cost+5+break_cost+balance, [*rows, part]))
        if candidates:
            best[end] = min(candidates, key=lambda x: x[0])
    return best.get(len(line), (0, [line]))[1]


def _captions(row):
    line = row.get("caption_text", row["fact"]["line"])
    if not line:
        return []
    start = row["at"]
    span = min(row["frames"], max(row["line_frames"]+3, 38))
    phrases = _caption_lines(line)
    # Short interjections must survive at least a glance.
    weights = [max(6, len(p)) for p in phrases]
    marks = [start+round(sum(weights[:j])*span/sum(weights)) for j in range(len(weights)+1)]
    return [{"text": text, "start_frame": a, "end_frame": b}
            for a, b, text in zip(marks, marks[1:], phrases)]


def _source_audio(settings, folder, source, row, voice):
    """Only retain the actual game interval. Protect transients, never extend audio over a hold."""
    fact = row["fact"]
    frames = min(row["source_frames"], row["frames"])
    length = frames/FPS
    fade = min(.025, length/5)
    target = folder/f"source-audio-{row['index']:03d}.wav"
    gain = .40 if fact["surprise"] else (.50 if voice else .82)
    fx = (f"afade=t=in:d={fade},afade=t=out:st={length-fade:.6f}:d={fade},"
          "acompressor=threshold=0.14:ratio=3:attack=8:release=120:makeup=1,"
          "alimiter=limit=0.78:attack=3:release=80:level=0:latency=1")
    args = [str(settings.ffmpeg_exe), "-nostdin", "-loglevel", "error", "-ss", str(fact["start"]),
            "-protocol_whitelist", "file,pipe", "-i", str(source), "-t", str(length),
            "-vn", "-af", fx, "-ar", "48000", "-ac", "2", "-c:a", "pcm_s16le", str(target)]
    subprocess.run(args, capture_output=True, check=True, timeout=75)
    cue = {"source": str(target), "start_frame": row["at"], "volume": gain}
    # A 101-frame take is exactly 161600 samples, but a millisecond-rounded
    # duration (3367 ms) would be rounded up a second time to 102 frames.
    # Lock complete takes to the picture clock. Keep short EOF audio natural.
    with wave.open(str(target), "rb") as audio:
        if audio.getnframes()*FPS >= frames*audio.getframerate():
            cue["frames"] = frames
    return cue


def _punctuate(settings, row, cues, cache, game):
    if row["warning"] or row["fact"]["role"] in ("clue", "pause", "play"):
        return
    if row.get("points"):
        if "point" not in cache:
            cache["point"] = synthesize_sfx(settings, "tick", gain_db=-11)
        cue = cache["point"]
        last = -FPS
        for p in row["points"]:
            if p["at"]-last >= max(12, math.ceil(cue["seconds"]*FPS)):
                cues.append({"source": cue["path"], "start_frame": row["at"]+p["at"], "volume": .41})
                last = p["at"]
        return
    if row["transition"]:
        spec = TRANSITIONS[row["transition"]]
        name, at = ("swipe" if spec["energy"] > 1 else "whoosh"), round(spec["frames"]*spec["impact"])-5
    elif row["accent"]:
        spec = ACCENTS[row["accent"]]
        name, at = "tick", row["accent_at"]+round(spec["frames"]*spec["impact"])
    elif row["design"] in ("ui_press", "ui_field", "ui_menu", "ui_selected"):
        name, at = "tick", round(.18*row["frames"])
    else:
        return
    if name not in cache:
        cache[name] = synthesize_sfx(settings, name, gain_db=-10 if game else -7)
    cue = cache[name]
    at = max(0, at)
    if at+math.ceil(cue["seconds"]*FPS) <= row["frames"]:
        cues.append({"source": cue["path"], "start_frame": row["at"]+at, "volume": .56})


def assemble(settings, folder, plan, media, voice):
    previous, cues, shots, captions, sound_cache, narration = {}, [], [], [], {}, []
    refs = {r["fact"]["compare_to"] for r in plan["shots"] if r["fact"]["compare_to"]}
    last = None
    game = plan["genre"] == "horror"
    for row in plan["shots"]:
        shot, current = _picture(settings, folder, plan["source"], media, row, plan["genre"], previous, refs)
        center, size = _label(row, shot, game)
        _overlay(settings, folder, row, last, shot, center, size)
        last = current
        if plan["original_audio"] and not row["fact"]["still"]:
            cues.append(_source_audio(settings, folder, plan["source"], row, voice))
        _punctuate(settings, row, cues, sound_cache, game)
        shots.append(shot)
        captions.extend(_captions(row))
        if voice and (take := voice["takes"][row["index"]-1]):
            narration.append({"source": take["source"], "start_frame": row["at"],
                              "dialogue_fade_in": True, "dialogue_fade_out": True})
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "", plan["title"]).strip(" .")[:30] or "录屏"
    return compile_video_timeline(
        settings, f"{name}-{folder.name}", shots, fps=FPS, width=CANVAS[0], height=CANVAS[1],
        audio=cues, narration=narration, captions=captions, include_manifest=True,
        caption_style={"size": 6.2, "align": 1, "bold": True, "max_line_width": .84},
        caption_clip={"transform_y": -.788},
        caption_decoration={"border": {"width": 36, "color": [.015, .01, .03]},
                            "shadow": {"alpha": .82, "diffuse": 9., "distance": 4.}})
