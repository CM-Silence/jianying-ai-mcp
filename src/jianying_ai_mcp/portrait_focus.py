"""Offline moving portrait matte and a separate defocused camera plate for Jianying."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from functools import lru_cache
import hashlib
import json
from math import ceil
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

import cv2
import numpy as np

from .caption_faces import _detect
from .media_info import parse_media_info
from .media_prepare import run_ffmpeg
from .openfilm_runtime import runtime_roots
from .production_graphics import ProductionError
from .production_layouts import ALPHA_MOV
from .scene_continuity import PRESENTER_OUTLINE_PX


class NoPortraitDetected(ProductionError):
    pass


def portrait_options(value):
    if value is None or value is False:
        return None
    raw = {} if value is True else value
    limits = {"height": (.64, .25, 1.), "x": (.50, 0., 1.), "y": (1., 0., 1.25),
              "outline": (PRESENTER_OUTLINE_PX/1080, .002, 60/1080),
              "blur": (.035, .008, .09)}
    if not isinstance(raw, dict) or raw.keys() - limits.keys() - {"framing"}:
        raise ProductionError("portrait_focus 支持 true 或含 framing、height、x、y、outline、blur 的对象")
    framing = raw.get("framing", "upper_body")
    if framing not in ("upper_body", "full"):
        raise ProductionError("portrait_focus.framing 支持 upper_body 和 full")
    options = {"framing": framing}
    for key, (default, low, high) in limits.items():
        number = raw.get(key, default)
        if type(number) not in (float, int) or not low <= number <= high:
            raise ProductionError(f"portrait_focus.{key} 的范围是 {low:g}–{high:g}")
        options[key] = float(number)
    return options


@lru_cache(maxsize=1)
def _session():
    import onnxruntime as ort

    for root in runtime_roots():
        model = root / "node_modules/openfilm/models/vision/portrait.onnx"
        if model.is_file():
            options = ort.SessionOptions()
            options.intra_op_num_threads = 8 if (os.cpu_count() or 1) >= 16 else 4
            return ort.InferenceSession(str(model), options, providers=["CPUExecutionProvider"])
    raise ProductionError("人像分镜缺少 OpenFilm 随附的 MODNet 模型 portrait.onnx，请安装项目锁定的 OpenFilm 运行时。")


def _matte(session, frame):
    h, w = frame.shape[:2]
    ratio = min(512 / min(h, w), 768 / max(h, w), 1.)
    size = tuple(max(32, 32 * round(n * ratio / 32)) for n in (w, h))
    rgb = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)[:, :, ::-1]
    tensor = np.ascontiguousarray((rgb.astype(np.float32) / 127.5 - 1).transpose(2, 0, 1)[None])
    alpha = session.run(None, {session.get_inputs()[0].name: tensor})[-1][0, 0]
    return cv2.resize((alpha.clip(0, 1) * 255).round().astype(np.uint8), (w, h))


def _subject_alpha(alpha):
    """Keep the speaker and nearby detached details, without outlining distant matte specks."""
    count, labels, stats, _ = cv2.connectedComponentsWithStats((alpha >= 128).astype(np.uint8))
    if count <= 1:
        return np.zeros_like(alpha)
    main = 1 + int(stats[1:, cv2.CC_STAT_AREA].argmax())
    x, y, w, h, area = stats[main]
    keep = np.zeros(count, np.uint8)
    for index, (left, top, width, height, size) in enumerate(stats[1:], 1):
        if (size >= max(3, area * .001) and left <= x + 1.2*w and left + width >= x - .2*w
                and top <= y + 1.1*h and top + height >= y - .1*h):
            keep[index] = 1
    support = cv2.dilate(keep[labels], np.ones((5, 5), np.uint8))
    return alpha * support


def _aligned_neighbor(current, neighbor):
    """Estimate motion at preview size, then sample the neighbour at the current frame's coordinates."""
    gray, alpha = current[1:]
    other_gray, other_alpha = neighbor[1:]
    flow = cv2.calcOpticalFlowFarneback(gray, other_gray, None, .5, 3, 15, 3, 5, 1.2, 0)
    h, w = alpha.shape
    flow = cv2.resize(flow, (w, h)) * np.float32([w / gray.shape[1], h / gray.shape[0]])
    flow[:, :, 0] += np.arange(w, dtype=np.float32)
    flow[:, :, 1] += np.arange(h, dtype=np.float32)[:, None]
    return cv2.remap(other_alpha, flow, None, cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)


def _predictions(reader, session, w, h, frames):
    """Read in order, with bounded lookahead. Only the independent matte estimates may run together."""
    size = (max(8, round(288 * w / max(w, h))), max(8, round(288 * h / max(w, h))))

    def read():
        data = reader.read(w * h * 3)
        if len(data) != w * h * 3:
            raise ProductionError("人像分镜未读到完整的源帧，请核对口播源区间")
        return np.frombuffer(data, np.uint8).reshape(h, w, 3)

    def infer(frame):
        small = cv2.resize(frame, size, interpolation=cv2.INTER_AREA)
        return frame, cv2.cvtColor(small, cv2.COLOR_BGR2GRAY), _subject_alpha(_matte(session, frame))

    if frames < 9 or (os.cpu_count() or 1) < 16:
        for _ in range(frames):
            yield infer(read())
        return
    pending = deque()
    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="portrait") as pool:
        for _ in range(frames):
            pending.append(pool.submit(infer, read()))
            if len(pending) == 3:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()


class EdgeWatch:
    """Locate local losses and quick reversals hidden by a whole-person average.

    Measurements concern the aligned matte, before styling or compositing. A moving
    hand can also trigger a peak. Use them as seek points, never as a quality score.
    """

    def __init__(self, *, outline=False):
        self.outline = outline
        self.peaks = {}
        self.recent = deque(maxlen=3)

    def _peak(self, kind, area, frame, since=None):
        _, score, _, (x, y) = cv2.minMaxLoc(area)
        if score <= self.peaks.get(kind, {}).get("fraction", 0):
            return
        h, w = area.shape
        self.peaks[kind] = {"frame": frame, "fraction": round(score, 5),
                            "mask_xy": [round((x+.5)/w, 3), round((y+.5)/h, 3)]}
        if since is not None:
            self.peaks[kind]["since_frame"] = since

    @staticmethod
    def preview(image):
        h, w = image.shape
        scale = min(1., 240/min(h, w), 480/max(h, w))
        size = (max(1, round(w*scale)), max(1, round(h*scale)))
        return cv2.resize(image, size, interpolation=cv2.INTER_AREA)

    def observe(self, frame, previous, current, coverage=None):
        if self.outline:
            # _outlined draws around the 128 contour. Threshold at source resolution:
            # a one-pixel jump can disappear when the soft matte is averaged first.
            previous, current = (cv2.threshold(mask, 127, 255, cv2.THRESH_BINARY)[1] for mask in (previous, current))
        before, after = self.preview(previous), self.preview(current)
        side = max(7, round(.1*min(after.shape)) | 1)
        weight = None if coverage is None else cv2.resize(coverage, after.shape[::-1], interpolation=cv2.INTER_AREA)

        def area(a, b):
            difference = cv2.subtract(a, b)
            if weight is not None:
                difference = cv2.multiply(difference, weight, scale=1/255)
            return cv2.boxFilter(difference, cv2.CV_32F, (side, side), borderType=cv2.BORDER_CONSTANT)/255

        loss, gain = area(before, after), area(after, before)
        self._peak("loss", loss, frame)
        for earlier, lost, gained in self.recent:
            reversal = cv2.max(cv2.min(lost, gain), cv2.min(gained, loss))
            self._peak("reversal", reversal, frame, earlier)
        self.recent.append((frame, loss, gain))


def program_edges(peaks, start_s, fps, rate=1.):
    """The same cached matte can be used at different positions and speeds."""
    def clock(frame):
        return round(start_s + frame/(fps*rate), 3)
    return {key: {**event, "program_s": clock(event["frame"]),
                  **({"since_s": clock(event["since_frame"])} if "since_frame" in event else {})}
            for key, event in peaks.items()}


def _stable_frames(reader, session, w, h, frames, *, watch=None):
    predictions = _predictions(reader, session, w, h, frames)
    previous, current = None, next(predictions, None)
    for index in range(frames):
        following = next(predictions, None)
        alpha = current[2]
        change = 0.
        if previous is not None:
            left = _aligned_neighbor(current, previous)
            if following is not None:
                right = _aligned_neighbor(current, following)
                # Median of three motion-aligned mattes rejects one-frame holes and excursions.
                alpha = np.clip(alpha, np.minimum(left, right), np.maximum(left, right))
            mask, prior = alpha >= 128, left >= 128
            change = np.count_nonzero(mask ^ prior) / max(1, np.count_nonzero(mask | prior))
            if watch is not None:
                watch(index, left, alpha)
        yield current[0], alpha, change
        previous, current = (current[0], current[1], alpha), following


def _placement(alpha, width, height, options, faces=()):
    count, labels, stats, _ = cv2.connectedComponentsWithStats((alpha > 128).astype(np.uint8))
    if count <= 1:
        return None
    subject = 1 + stats[1:, cv2.CC_STAT_AREA].argmax()
    x, y, w, h, area = stats[subject]
    if area < .012 * alpha.size or h < .14 * alpha.shape[0]:
        return None
    # Lock the transform for the whole take. Hands moving on a later frame never move the camera.
    center_x, bottom = x + w / 2, int(y + h)
    if options["framing"] == "upper_body":
        ih, iw = alpha.shape
        face_boxes = [(l * iw, t * ih, r * iw, b * ih) for l, t, r, b in faces
                      if labels[min(ih - 1, int((t + b) * ih / 2)), min(iw - 1, int((l + r) * iw / 2))] == subject]
        if face_boxes:
            l, t, r, b = max(face_boxes, key=lambda box: (box[2] - box[0]) * (box[3] - box[1]))
            center_x = (l + r) / 2
            face_h = b - t
            head_top = max(y, t - .5 * face_h)
            # Anchor the lower cut to the face rather than a chair, skirt or cushion in the matte.
            bottom = min(bottom, round(b + 1.85 * face_h))
            scale = min(options["height"] * height / (bottom - head_top), .80 * width / (r - l))
        else:
            bottom = int(y + max(1, round(.63 * h)))
            scale = options["height"] * height / (bottom - y)
    else:
        scale = min(options["height"] * height / h, .98 * width / w)
    rect = [round(options["x"] * width - center_x * scale), round(options["y"] * height - bottom * scale),
            max(1, round(alpha.shape[1] * scale)), max(1, round(alpha.shape[0] * scale))]
    radius = options["outline"] * min(width, height) / scale
    return rect, max(.5, radius) if radius else 0, bottom


def _outlined(frame, alpha, radius):
    # Stroke the confident silhouette; dilating the soft model matte also expands its haze.
    outside = (alpha < 128).astype(np.uint8)
    distance = cv2.distanceTransform(outside, cv2.DIST_L2, 5)
    outer = (255 * np.clip(radius + 1 - distance, 0, 1)).round().astype(np.uint8)
    # Keep a soft inner hairline. The outermost antialiased pixels carry pure white.
    weight = np.clip((alpha.astype(np.float32) - 32) / (240 - 32), 0, 1)
    weight[outer < 255] = 0
    rgb = (255 - (255 - frame) * weight[..., None]).round().astype(np.uint8)
    return np.dstack((rgb, outer))


def smooth_outline(frame, alpha, radius):
    """Composite straight-alpha footage over a rounded, antialiased white backing.

    Smooth the support of the stroke only. Hair, fingers and the bottom of the
    body keep their original opacity, including at the frame boundary.
    """
    if not radius:
        return np.dstack((frame, alpha))
    h, w = alpha.shape
    scale = 2 if radius >= 12 and not (h % 2 or w % 2) else 1
    mat = cv2.resize(alpha, (w//scale, h//scale), interpolation=cv2.INTER_AREA) if scale > 1 else alpha
    r = radius / scale
    # A one-pixel fleck must not turn into a large white disc. Retain narrow
    # real extremities via the original matte in the final composite.
    mask = cv2.GaussianBlur(mat, (0, 0), max(.65, r*.065), borderType=cv2.BORDER_REPLICATE)
    support = np.uint8(mask >= 128)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(support, connectivity=8)
    if count > 1:
        small = stats[:, cv2.CC_STAT_AREA] < max(4, r*r*.12)
        small[0] = False
        support[small[labels]] = 0
    distance = cv2.distanceTransform(1-support, cv2.DIST_L2, cv2.DIST_MASK_PRECISE)
    outer = np.uint8(255*np.clip(r+1-distance, 0, 1)+.5)
    outer = cv2.GaussianBlur(outer, (0, 0), max(.55, r*.047), borderType=cv2.BORDER_REPLICATE)
    if scale > 1:
        outer = cv2.resize(outer, (w, h), interpolation=cv2.INTER_CUBIC)
    # a_out = a_person + (1 - a_person) * a_stroke. Straight RGB avoids a
    # dark fringe on the transparent MOV when it is placed over a bright plate.
    a = cv2.add(alpha, cv2.multiply(255-alpha, outer, scale=1/255))
    weight = cv2.divide(alpha, a, scale=255)
    rgb = [255-cv2.multiply(255-c, weight, scale=1/255) for c in cv2.split(frame)]
    return cv2.merge([*rgb, a])


@contextmanager
def _pipe(command, log, **streams):
    # A failed model inference or a closed encoder must also release the other end of the pipeline.
    with subprocess.Popen(command, stderr=log, **streams) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                process.kill()


def _render(settings, folder, clip, width, height, fps, options):
    session = _session()
    info = parse_media_info(settings, clip["source"])["media_info"]
    sw, sh = info["display_width"], info["display_height"]
    fit = min(width / sw, height / sh, 1.)
    w, h = (max(2, 2 * round(n * fit / 2)) for n in (sw, sh))
    duration = clip["source_duration"] / 1e6
    # An accelerated shot can end between source frames. Cover its complete
    # requested time range with the same final-frame padding as a layout panel.
    frames = max(1, ceil((clip["source_duration"] - .5) * fps / 1_000_000))
    source = ["-protocol_whitelist", "file", "-ss", f'{clip["source_start"] / 1e6:.6f}',
              "-t", f"{duration:.6f}", "-i", clip["source"]]
    # Both layers sample exactly the same source clock, including VFR and display rotation.
    clock = f"fps={fps},tpad=stop_mode=clone:stop_duration={2/fps:.8f}"
    sigma = max(1, options["blur"] * min(width, height))
    run_ffmpeg(settings, [*source, "-map", "0:V:0", "-map", "0:a:0?", "-vf",
                          f"{clock},scale={width}:{height}:force_original_aspect_ratio=increase:force_divisible_by=2,"
                          f"crop={width}:{height},setsar=1,gblur=sigma={sigma:.3f}:steps=3",
                          "-t", f"{frames/fps:.8f}", "-map_metadata", "-1", "-c:v", "libx264", "-preset", "fast",
                          "-crf", "18", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k", str(folder / "background.mp4")])
    cmd = [str(settings.ffmpeg_exe), "-hide_banner", "-nostdin", "-loglevel", "error", "-y"]
    decoder = [*cmd, *source, "-map", "0:V:0", "-an", "-vf", f"{clock},scale={w}:{h},setsar=1",
               "-frames:v", str(frames), "-f", "rawvideo", "-pix_fmt", "bgr24", "pipe:1"]
    encoder = [*cmd, "-f", "rawvideo", "-pixel_format", "bgra", "-video_size", f"{w}x{h}",
               "-framerate", str(fps), "-i", "pipe:0", "-an", *ALPHA_MOV, str(folder / "foreground.mov")]
    placement = None
    worst_change, worst_frame = 0., 0
    watch = EdgeWatch(outline=True)

    def visible_edges(index, previous, current):
        if placement:
            limit = placement[2] if options["framing"] == "upper_body" else h
            watch.observe(index, previous[:limit], current[:limit])

    missing = 0
    log_path = folder / "ffmpeg.log"
    try:
        with (log_path.open("wb") as log, _pipe(decoder, log, stdout=subprocess.PIPE) as reader,
              _pipe(encoder, log, stdin=subprocess.PIPE) as writer):
            stable = _stable_frames(reader.stdout, session, w, h, frames, watch=visible_edges)
            for index, (frame, alpha, change) in enumerate(stable):
                if change > worst_change:
                    worst_change, worst_frame = change, index
                if np.count_nonzero(alpha >= 128) < .012 * alpha.size:
                    missing += 1
                if placement is None:
                    faces = _detect(frame) if options["framing"] == "upper_body" else ()
                    placement = _placement(alpha, width, height, options, faces)
                draw = smooth_outline if options.get("smooth_outline", True) else _outlined
                rgba = draw(frame, alpha, placement[1]) if placement else np.zeros((h, w, 4), np.uint8)
                if placement and options["framing"] == "upper_body":
                    # Cut after adding the outline so there is no horizontal white stripe at the waist.
                    rgba[placement[2]:] = 0
                writer.stdin.write(rgba.tobytes())
            writer.stdin.close()
            if writer.wait() or reader.wait():
                raise ProductionError("人像分镜的透明视频编码失败")
    except (BrokenPipeError, ProductionError) as exc:
        detail = log_path.read_text(encoding="utf-8", errors="replace").strip()[-1000:]
        raise ProductionError(f"人像分镜处理失败：{detail or exc}") from exc
    if placement is None:
        raise NoPortraitDetected("该区间未提取到可用人物，请选择讲者清晰的实拍区间")
    if missing or worst_change > .55:
        raise NoPortraitDetected(f"人物轮廓连续帧不稳定：{frames} 帧中 {missing} 帧缺少人物，"
                                 f"最大轮廓变化 {worst_change:.0%}（镜内 {worst_frame/fps:.2f} 秒）。请换用稳定区间。")
    log_path.unlink()
    (folder / "placement.json").write_text(json.dumps(placement[0]), encoding="utf-8")
    review = {"frames_checked": frames, "fps": fps, "worst_frame": worst_frame, "edge_watch": watch.peaks,
              "worst_at_seconds": round(worst_frame / fps, 3), "max_aligned_change": round(worst_change, 4)}
    (folder / "temporal.json").write_text(json.dumps(review), encoding="utf-8")


def portrait_layers(settings, clip, width, height, fps, options):
    if width % 2 or height % 2:
        raise ProductionError("人像分镜画幅的宽高须为偶数")
    source = Path(clip["source"])
    stat = source.stat()
    # A change of screen position only moves the editable track. Reuse the same matte and plate.
    centered = {**options, "x": .5, "y": 1.}
    version = "contour-smooth-v1" if options.get("smooth_outline", True) else "contour-v1"
    key = [version, str(source.resolve()), stat.st_size, stat.st_mtime_ns, clip["source_start"],
           clip["source_duration"], width, height, fps, centered]
    digest = hashlib.sha256(json.dumps(key, sort_keys=True).encode()).hexdigest()[:32]
    root = settings.work_root / "portrait_focus"
    root.mkdir(parents=True, exist_ok=True)
    folder = root / digest
    if not folder.is_dir():
        with TemporaryDirectory(dir=root) as scratch:
            stage = Path(scratch) / "layers"
            stage.mkdir()
            _render(settings, stage, clip, width, height, fps, centered)
            try:
                stage.rename(folder)
            except OSError:
                if not folder.is_dir():
                    raise
    rect = json.loads((folder / "placement.json").read_text(encoding="utf-8"))
    rect[0] += round((options["x"] - .5) * width)
    rect[1] += round((options["y"] - 1.) * height)
    x, y, w, h = rect
    scale = max(w / width, h / height)
    background = {**clip, "source": str(folder / "background.mp4"), "source_start": 0}
    review = json.loads((folder / "temporal.json").read_text(encoding="utf-8"))
    rate = clip["source_duration"]/clip["duration"]
    start = clip["start"]/1e6
    review["worst_program_s"] = round(start + review["worst_frame"]/(fps*rate), 3)
    review["edge_watch"] = program_edges(review["edge_watch"], start, fps, rate)
    foreground = {"source": str(folder / "foreground.mov"), "start": clip["start"], "duration": clip["duration"],
                  "source_start": 0, "source_duration": clip["source_duration"], "volume": 0, "_overlay_alpha": True,
                  "_temporal_review": review,
                  "panel_rect": rect, "clip": {"scale_x": scale, "scale_y": scale,
                  "transform_x": (2 * x + w) / width - 1, "transform_y": 1 - (2 * y + h) / height}}
    return background, foreground
