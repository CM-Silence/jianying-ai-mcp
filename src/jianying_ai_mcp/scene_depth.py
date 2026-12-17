"""Place a verified diagram behind the presenter, without copying face pixels to a new track."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory, TemporaryFile

import cv2
import numpy as np

from .caption_faces import _detect, video_range_frames
from .draft_ops import native_position_keys
from .edit_recipe import _digest
from .media_info import parse_media_info
from .portrait_focus import EdgeWatch, NoPortraitDetected, _pipe, _session, _stable_frames, program_edges
from .production_graphics import ProductionError
from .scene_board import HEIGHT, WIDTH, artwork, draw
from .scene_frames import encode_layer
from .scene_motion import roll_film


def _clock(frame):
    return frame*1_000_000//30


def _camera(actor, source_us):
    """Follow the locked source-clock camera, including speech speed and the sign of native Y."""
    def value(name, default):
        points = [(k["time"], k["value"]) for k in actor.get("keyframes", []) if k["property"] == name]
        return float(np.interp(source_us, *zip(*points))) if points else default
    base = actor.get("clip") or {}
    zoom = value("uniform_scale", base.get("scale_x", 1.))
    x = value("position_x", base.get("transform_x", 0.))
    y = value("position_y", base.get("transform_y", 0.))
    return np.float32([[zoom, 0., 270*(1-zoom+x)], [0., zoom, 480*(1-zoom-y)]])


def _mattes(settings, folder, actor, first, count):
    """Read only the active span. Store small screen-space mattes, never a second rendered speaker."""
    info = parse_media_info(settings, actor["source"])["media_info"]
    if info["type"] != "video" or info["display_width"]*16 != info["display_height"]*9:
        raise NoPortraitDetected("背景图板需要竖屏主讲")
    rate = actor["source_duration"]/actor["duration"]
    start = actor["source_start"]+(_clock(first)-actor["start"])*rate
    session = _session()
    cmd = [str(settings.ffmpeg_exe), "-nostdin", "-hide_banner", "-loglevel", "error",
           "-protocol_whitelist", "file", "-ss", f"{start/1e6:.6f}", "-t", f"{count*rate/30:.6f}",
           "-i", actor["source"], "-map", "0:V:0", "-an", "-vf",
           f"setpts=(PTS-STARTPTS)/{rate:.8f},fps=30,tpad=stop_mode=clone:stop_duration=0.10,scale=540:960:flags=area",
           "-frames:v", str(count), "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
    masks, drift, previous = [], [], [None]

    def project(alpha, i):
        return cv2.warpAffine(alpha, _camera(actor, start+i*rate*1e6/30), (WIDTH//2, HEIGHT//2))

    def aligned(i, prior, _):
        # The panel coverage is known only after choosing the clearer side.
        previous.append(EdgeWatch.preview(project(prior, i)))

    with TemporaryFile(dir=folder) as log, _pipe(cmd, log, stdout=subprocess.PIPE) as decoder:
        stable = _stable_frames(decoder.stdout, session, 540, 960, count, watch=aligned)
        for i, (frame, alpha, change) in enumerate(stable):
            if change > .35 or np.count_nonzero(alpha > 128) < .05*alpha.size:
                raise NoPortraitDetected("人像轮廓不连续")
            if i in (3, count//2, count-4):
                faces = [(l, t, r, b) for l, t, r, b in _detect(frame) if b-t >= .085]
                if len(faces) != 1:
                    raise NoPortraitDetected("没有识别到唯一清晰的主讲")
                l, t, r, b = faces[0]
                x, y = (l+r)*270, (t+b)*480
                w, h = (r-l)*160, (b-t)*288
                if np.mean(alpha[round(y-h):round(y+h), round(x-w):round(x+w)] >= 192) < .98:
                    raise NoPortraitDetected("面部未被轮廓完整保护")
            masks.append(project(alpha, i))
            drift.append(change)
        if decoder.wait():
            raise ProductionError("背景图板未读到完整主讲")
    return np.stack(masks), float(max(drift)), previous


def _space(masks, notes):
    """Hold one side throughout. Abandon the whole reveal if a label would be hidden by hair or a hand."""
    def occupied(left, top, right, bottom):
        region = masks[:, top//2:bottom//2, left//2:right//2]
        return float((region > 80).mean(axis=(1, 2)).max())
    if occupied(202, 141, 866, 334) > .008:
        raise NoPortraitDetected("头顶没有完整展示图示的空间")
    sides = [(occupied(58, 368, 316, 722), -1), (occupied(764, 368, 1022, 722), 1)]
    if sorted(sides)[notes-1][0] > .09:
        raise NoPortraitDetected("人物两侧余量不足")
    return min(sides)[1]


def _behind(layer, mask):
    """Leave the original image untouched through the silhouette. Soften only its contact shadow."""
    mask = cv2.dilate(mask, np.ones((3, 3), np.uint8))
    edge = cv2.resize(cv2.GaussianBlur(mask, (5, 5), .86), (WIDTH, HEIGHT))
    layer[:, :, 3] = cv2.multiply(layer[:, :, 3], 255-edge, scale=1/255)
    shadow = cv2.GaussianBlur(cv2.resize(mask, (180, HEIGHT//6)), (0, 0), 4.)
    shade = 255-cv2.resize(shadow, (WIDTH, HEIGHT))//3
    layer[:, :, :3] = cv2.multiply(layer[:, :, :3], cv2.cvtColor(shade, cv2.COLOR_GRAY2BGR), scale=1/255)
    return layer


def _create(settings, folder, actor, row, panel):
    scene = row["speaker_scene"]
    board = scene["board"]
    first, end = scene["frames"]
    press = first+board["at"]
    count = end-press
    source = {"source": row["source"], "source_start": board["at_ms"]*1000, "source_duration": 1}
    frame = next(video_range_frames(source, (0.,)), None)
    if frame is None:
        raise ProductionError("示意板源帧不可用")
    planes = artwork(frame[1], board)
    masks, change, previous = _mattes(settings, folder, actor, press, count)
    side = _space(masks, len(planes[2]))
    x, y, w, h = panel["panel_rect"]
    u, v = board["contact"]
    origin = (x+w*u, y+h*v)
    path = folder / "board.mov"
    watch = EdgeWatch()

    def frames():
        for i, mask in enumerate(masks):
            layer = draw(planes, i, count, origin, side)
            if i:
                watch.observe(i, previous[i], mask, coverage=layer[:, :, 3])
            yield _behind(layer, mask)

    encode_layer(settings, path, (WIDTH, HEIGHT), frames(), alpha=True)
    info = {"sha256": _digest(path), "side": "left" if side == -1 else "right",
            "frames_checked": count, "max_aligned_change": round(change, 4),
            "edge_watch": program_edges(watch.peaks, press/30, 30)}
    (folder/"layer.json").write_text(json.dumps(info), encoding="utf8")


def _render(settings, actor, row, panel):
    """Cache only a verified silent overlay. Any source, clock, framing or artwork change invalidates it."""
    scene = row["speaker_scene"]
    first, end = scene["frames"]
    press = first + scene["board"]["at"]
    key = ["contour-v1", _digest(Path(actor["source"])), _digest(Path(row["source"])), scene["board"],
           first, end, panel["panel_rect"],
           {k: actor.get(k) for k in ("source_start", "source_duration", "start", "duration", "clip", "keyframes")}]
    cache = settings.work_root / "scene_board"
    cache.mkdir(parents=True, exist_ok=True)
    stored = cache/hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()
    if not stored.is_dir():
        with TemporaryDirectory(dir=cache) as tmp:
            stage = Path(tmp)/"new"
            stage.mkdir()
            _create(settings, stage, actor, row, panel)
            try:
                stage.rename(stored)
            except OSError:
                if not stored.is_dir():
                    raise
    path = stored/"board.mov"
    try:
        info = json.loads((stored/"layer.json").read_text(encoding="utf8"))
        if (not isinstance(info, dict) or info.get("sha256") != _digest(path)
                or info.get("side") not in ("left", "right") or info.get("frames_checked") != end-press):
            raise ProductionError("图板缓存内容有变化")
    except ValueError as exc:
        raise ProductionError("图板缓存记录不可用") from exc
    duration = _clock(end)-_clock(press)
    scene.update(board_side=info.pop("side"), desk_end=scene["board"]["at"]+34, board_review=info)
    return {"source": str(path), "start": _clock(press), "duration": duration, "volume": 0,
            "source_start": 0, "source_duration": duration, "_overlay_alpha": True,
            "clip": {"scale_x": 1., "scale_y": 1., "transform_x": 0., "transform_y": 1.-HEIGHT/1920},
            "panel_rect": [0, 0, WIDTH, HEIGHT]}


def lift_boards(settings, tracks, placements, report):
    """Resolve only after the speaker pass has selected the camera move. Keep the plain edit on failure."""
    layers = {t["name"]: t["segments"] for t in tracks if t["type"] == "video"}
    boards = []
    for row in placements:
        scene = row.get("speaker_scene", {})
        if scene.get("move") != "board":
            continue
        start, end = scene["frames"]
        def find(name):
            return next((s for s in layers.get(name, []) if s["start"] <= _clock(start)
                         and s["start"]+s["duration"] >= _clock(end)), None)
        actor, panel, sleeve = map(find, ("主画面", "补充镜头", "分镜胶片"))
        if not panel or not sleeve or any(s["start"] != _clock(start) for s in (panel, sleeve)):
            raise ProductionError("示意板与原实拍窗口未对齐")
        try:
            if not actor:
                raise NoPortraitDetected("示意板不能跨主讲切点")
            boards.append(_render(settings, actor, row, panel))
        except (ProductionError, ImportError, OSError, cv2.error) as exc:
            reason = str(exc) if isinstance(exc, NoPortraitDetected) else "图板素材、人物模型或透明层不可用"
            scene["fallback"] = f"{reason}，保留原胶片窗"
            report["review"].append({"at": start/30, "reason": scene["fallback"]})
            continue
        # Only retire the foreground early after the rear plane has actually been built.
        duration = _clock(start+scene["desk_end"])-_clock(start)
        for layer in (panel, sleeve):
            layer.update(duration=duration, source_duration=duration)
        roll_film(panel, sleeve, scene["desk_end"])
        for layer in (panel, sleeve):
            layer["keyframes"] = native_position_keys(layer)
    if boards:
        index = next(i for i, track in enumerate(tracks) if track["name"] == "主画面")
        tracks.insert(index+1, {"type": "video", "name": "分镜图板", "segments": boards})
