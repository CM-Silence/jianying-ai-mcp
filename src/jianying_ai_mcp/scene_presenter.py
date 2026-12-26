"""A single source-clock presenter above every background in one continuous answer."""
from __future__ import annotations

import hashlib
import json
from math import ceil
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile

import cv2
import numpy as np

from .caption_faces import _detect, _speaker_boxes
from .edit_recipe import _digest
from .media_info import parse_media_info
from .portrait_focus import EdgeWatch, NoPortraitDetected, _pipe, program_edges, smooth_outline
from .production_graphics import ProductionError
from .scene_frames import encode_layer
from .speaker_matte import MODEL_HASH, whole_frames


def _us(frame):
    return round(frame*1_000_000/30)


def _body_span(primary, first, last):
    """Trim on the actor's clock once, keeping source and target durations distinct."""
    a, b = _us(first), _us(last)
    matches = [clip for clip, photo in primary if not photo and clip["start"] <= a+1
               and b <= clip["start"]+clip["duration"]+1]
    if len(matches) != 1:
        raise NoPortraitDetected("无法在同一段连续实拍中分离人物")
    clip = matches[0]

    def pos(t):
        dt = min(clip["duration"], max(0, t-clip["start"]))
        return round(dt * clip["source_duration"]/clip["duration"])

    start = pos(a)
    return dict(source=clip["source"], start=a, duration=b-a, source_start=clip["source_start"]+start,
                source_duration=pos(b)-start, volume=0)


def _check_face(image):
    rgb = image[:, :, :3]
    # Apply the same larger-scale eye/face confirmation as caption placement.
    # Folded arms and shirt sleeves can otherwise veto a whole continuous scene.
    boxes = [box for box in _detect(rgb) if box[3]-box[1] >= .085 and box[1] < .72]
    faces = _speaker_boxes(rgb, boxes)
    if len(faces) != 1:
        return False
    l, t, r, b = faces[0]
    y, x = (t+b)*960, (l+r)*540
    w, h = (r-l)*310, (b-t)*530
    region = image[round(y-h):round(y+h), round(x-w):round(x+w), 3]
    return bool(region.size and np.mean(region >= 192) > .985)


def _render(settings, folder, actor, outline_px=0, warmup=8):
    info = parse_media_info(settings, actor["source"])["media_info"]
    if info["type"] != "video" or info["display_width"]*16 != info["display_height"]*9:
        raise NoPortraitDetected("完整主讲分层需要原生竖屏实拍")
    count = ceil((actor["source_duration"]-.5)*30/1_000_000)
    if count < 30:
        raise NoPortraitDetected("完整主讲分层需要连续的原声区间")
    cmd = [str(settings.ffmpeg_exe), "-v", "error", "-nostdin", "-protocol_whitelist", "file",
           "-ss", f'{actor["source_start"]/1e6:.6f}', "-t", f'{actor["source_duration"]/1e6:.6f}',
           "-i", str(actor["source"]), "-map", "0:V:0", "-an", "-vf",
           "fps=30,tpad=stop_mode=clone:stop_duration=0.10,scale=1080:1920:flags=lanczos",
           "-frames:v", str(count), "-pix_fmt", "bgr24", "-f", "rawvideo", "-"]
    watch = EdgeWatch()
    stroke = EdgeWatch()
    checks = []
    coverage = []
    max_jump = 0.

    def track(i, prior, now):
        nonlocal max_jump
        watch.observe(i, prior, now)
        a, b = prior >= 128, now >= 128
        max_jump = max(max_jump, np.count_nonzero(a ^ b)/max(1, np.count_nonzero(a | b)))
        if max_jump > .20:
            raise NoPortraitDetected("人物轮廓突变，保留连续主讲")

    def images(pipe):
        for _ in range(count):
            buf = pipe.read(1080*1920*3)
            if len(buf) != 1080*1920*3:
                raise NoPortraitDetected("分层没有读到完整的实拍区间")
            yield np.frombuffer(buf, np.uint8).reshape(1920, 1080, 3)

    def layers(pipe):
        probes = {3, count//4, count//2, 3*count//4, count-4}
        previous = None
        for i, image in enumerate(whole_frames(images(pipe), observe=track, warmup=warmup)):
            if i in probes:
                checks.append(_check_face(image))
            alpha = image[:, :, 3]
            coverage.append(float((alpha[1344::4, ::4] >= 128).mean()))
            if outline_px:
                image = smooth_outline(image[:, :, :3], alpha, outline_px)
                outer = image[:, :, 3].copy()
                if previous is not None:
                    stroke.observe(i, previous, outer)
                previous = outer
            yield image
        if sum(checks) < 4 or len(coverage) != count:
            raise NoPortraitDetected("未能稳定确认单人脸部的前景覆盖")
        if min(coverage) < .25*np.median(coverage):
            raise NoPortraitDetected("实拍下方人物区域突然缺失")

    path = folder/"presenter.mov"
    with TemporaryFile(dir=folder) as log, _pipe(cmd, log, stdout=subprocess.PIPE) as decoder:
        encode_layer(settings, path, (1080, 1920), layers(decoder.stdout), alpha=True)
        if decoder.wait():
            raise NoPortraitDetected("无法读取所选实拍")
    peaks = {**watch.peaks, **{"stroke_"+name: peak for name, peak in stroke.peaks.items()}}
    review = {"frames_checked": count, "face_probes": sum(checks), "edge_watch": peaks,
              "max_aligned_change": round(max_jump, 5), "model_hash": MODEL_HASH,
              "lower_area_range": [round(float(f(coverage)), 5) for f in (min, max)],
              "outline_px": outline_px, "warmup_frames": min(warmup, count)-1, "sha256": _digest(path)}
    (folder/"review.json").write_text(json.dumps(review), encoding="utf8")


def _foreground(settings, actor, *, outline_px=0, warmup=8):
    # These paths can change between equivalent proxy builds. Key by the source's content.
    key = ["whole-v2", MODEL_HASH, _digest(Path(actor["source"])), actor["source_start"], actor["source_duration"]]
    if warmup != 8:
        key.extend(["backward-warmup", warmup])
    if outline_px:
        key.extend(["smooth-outline-v2", outline_px])
    cache = settings.work_root / "speaker_matte"
    cache.mkdir(parents=True, exist_ok=True)
    dest = cache/hashlib.sha256(json.dumps(key).encode()).hexdigest()
    if not dest.is_dir():
        with TemporaryDirectory(dir=cache) as tmp:
            stage = Path(tmp)/"stage"
            stage.mkdir()
            _render(settings, stage, actor, outline_px, warmup)
            try:
                stage.rename(dest)
            except OSError:
                if not dest.is_dir():
                    raise
    path = dest/"presenter.mov"
    review = json.loads((dest/"review.json").read_text("utf8"))
    if (not isinstance(review, dict) or review.get("model_hash") != MODEL_HASH or review.get("outline_px", 0) != outline_px or
            not isinstance(review.get("edge_watch"), dict) or review.get("sha256") != _digest(path)):
        raise NoPortraitDetected("人物层校验不一致")
    speed = actor["source_duration"]/actor["duration"]
    review["edge_watch"] = program_edges(review["edge_watch"], actor["start"]/1e6, 30, speed)
    return ({**actor, "source": str(path), "source_start": 0, "_overlay_alpha": True,
             "panel_rect": [0, 0, 1080, 1920], "clip": {"scale_x": 1., "scale_y": 1.}}, review)


def foregrounds(settings, primary, rows):
    """Fail closed as a pair. Never leave an opaque insert covering an absent presenter."""
    active, layers = [], []
    for i, row in enumerate(rows):
        scene = row.get("speaker_scene") or {}
        if scene.get("style") == "workbench":
            continue
        if scene.get("style") != "workroom":
            active.append(row)
            continue
        partner = rows[i+1]["speaker_scene"]
        a, b = scene["frames"][0], partner["frames"][1]
        try:
            layer, review = _foreground(settings, _body_span(primary, a, b),
                                        outline_px=scene.get("presenter_outline_px", 0),
                                        warmup=32 if scene.get("design") else 8)
        except (NoPortraitDetected, ProductionError, ImportError, OSError, ValueError, cv2.error) as exc:
            message = str(exc) if isinstance(exc, NoPortraitDetected) else "无法生成独立人物层"
            for part in (scene, partner):
                part.update(fallback=f"{message}，两段均保留主讲原画", omitted=True)
            continue
        layers.append(layer)
        for part in (scene, partner):
            part.update(presenter_frames=[a, b])
        scene["temporal"] = review
        active.extend((row, rows[i+1]))
    return active, layers
