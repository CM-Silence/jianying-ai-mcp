"""Offline screen motion viewer. Run python examples/series/screen_atlas.py DEST.

This exercises the same renderers and compatibility tables used for real drafts.
Only the existing synthetic calibration artwork is read, never a user's recording.
"""
from __future__ import annotations

import argparse
from copy import deepcopy
import json
from pathlib import Path

import cv2
import numpy as np

from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.scene_frames import encode_layer
from jianying_ai_mcp.screen_designs import DESIGNS, render_design
from jianying_ai_mcp.screen_director import _eligible_pairs, catalogue
from jianying_ai_mcp.screen_effects import ACCENTS, TRANSITIONS, render_accent, render_transition

if __package__:
    from .motion_atlas import blend, studio
else:
    from motion_atlas import blend, studio


SIZE = (480, 270)


def swatch(size, dusk):
    return cv2.cvtColor(np.asarray(studio(size, dusk)), cv2.COLOR_RGB2BGR)


def fixtures(genre):
    """A three-panel work area and an inset view give focus effects visible landmarks."""
    old = swatch(SIZE, True)
    new = swatch(SIZE, False)
    if genre == "software":
        strip = np.hstack([swatch((126, 186), dusk) for dusk in (True, False, True)])
        # Distinct marks let the viewer check order and loss at the edges.
        for i, tag in enumerate("ABC"):
            cv2.putText(strip, tag, (126*i+12, 38), cv2.FONT_HERSHEY_DUPLEX, 1., (234, 246, 255), 2, cv2.LINE_AA)
        new[:] = (36, 26, 20)
        new[40:226, 51:429] = strip
        focus = (51/480, 40/270, 126/480, 186/270)
        columns = (51/480, 40/270, 378/480, 186/270)
    else:
        new = np.uint8(old*.3)
        new[104:194, 160:320] = swatch((160, 90), False)
        focus = (160/480, 104/270, 160/480, 90/270)
        columns = None
    return old, new, focus, columns


def render(settings, genre, bank, key, spec, output, sources):
    old, new, focus, columns = sources
    n = 48 if bank == "designs" else spec["frames"]
    intro, tail = (4, 6) if bank == "designs" else (6, 10)
    poster = round((n-1)*spec.get("impact", .52))

    def picture(t):
        if bank == "transitions":
            return blend(new, render_transition(key, old, t))
        if bank == "accents":
            frame = np.uint8(old*.24)
            roi = frame[92:178, 68:412]
            roi[:] = blend(roi, render_accent(key, (344, 86), t))
            for ink, thickness in [((24, 17, 26), 5), ((224, 243, 252), 2)]:
                cv2.putText(frame, "01  /  03", (163, 147), cv2.FONT_HERSHEY_DUPLEX, 1., ink, thickness, cv2.LINE_AA)
            return frame
        needs = spec["needs"]
        region = columns if needs == "columns" else focus if needs == "focus" else None
        return render_design(key, new, t, genre=genre, focus=region,
                             proof=old if needs == "proof" else None, size=SIZE)

    def frames():
        for j in range(n):
            frame = picture(j/(n-1))
            if j == poster:
                output.with_suffix(".jpg").write_bytes(cv2.imencode(".jpg", frame)[1].tobytes())
            for _ in range(1+(intro if j == 0 else tail if j == n-1 else 0)):
                yield frame

    encode_layer(settings, output, SIZE, frames())
    return n+intro+tail


def records(genre):
    # Keep demo metadata and compact indexes out of the live module dictionaries.
    cat = deepcopy(catalogue(genre))
    for key, spec in cat["designs"].items():
        legal = set(_eligible_pairs(genre, DESIGNS[key], TRANSITIONS, ACCENTS))
        spec["pairs"] = ["".join("1" if (t, a) in legal else "0" for a in cat["accents"])
                         for t in cat["transitions"]]
    return cat


def build(dest, settings):
    if not settings.ffmpeg_exe:
        raise ValueError("请先配置 FFmpeg")
    dest.mkdir(parents=True, exist_ok=False)
    data = {}
    for genre in ("software", "horror"):
        (dest/genre).mkdir()
        sources = fixtures(genre)
        cat = data[genre] = records(genre)
        for bank in ("designs", "transitions", "accents"):
            for key, spec in cat[bank].items():
                output = dest/genre/f"{bank}_{key}.mp4"
                spec["demo_frames"] = render(settings, genre, bank, key, spec, output, sources)
                spec["file"] = output.relative_to(dest).as_posix()
            print(genre, bank, len(cat[bank]), flush=True)
    manifest = json.dumps(data, ensure_ascii=False, separators=(",", ":"))
    (dest/"catalogues.json").write_text(manifest, encoding="utf8")
    page = Path(__file__).with_suffix(".html").read_text(encoding="utf8")
    (dest/"index.html").write_text(page.replace("/* CATALOG */null", manifest.replace("<", r"\u003c")), encoding="utf8")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("dest", type=Path, help="新建本机输出目录")
    cv2.setNumThreads(1)
    build(parser.parse_args().dest.resolve(), Settings.from_env())
