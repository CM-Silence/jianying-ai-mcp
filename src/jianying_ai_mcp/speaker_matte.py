"""One full-frame, straight-alpha speaker. No stock pixels or simulated body extensions."""
from __future__ import annotations

from collections import deque
from concurrent.futures import ThreadPoolExecutor
from functools import lru_cache
import hashlib
from itertools import chain, islice
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from urllib.request import urlopen

import cv2
import numpy as np

from .openfilm_runtime import runtime_home
from .portrait_focus import NoPortraitDetected, _aligned_neighbor


MODEL = "rvm_mobilenetv3_fp32.onnx"
URL = f"https://github.com/PeterL1n/RobustVideoMatting/releases/download/v1.0.0/{MODEL}"
MODEL_HASH = "88d4531297118f595bf2fd60f6f566aec2e559393802d1f436c380f0cbbd2828"
MODEL_SIZE = 14_975_696
EDGE_FLOOR = 14


def model_path() -> Path:
    return runtime_home() / "models" / "rvm-v1.0.0" / MODEL


def available(path=None):
    path = path or model_path()
    try:
        return (path.is_file() and path.stat().st_size == MODEL_SIZE
                and hashlib.sha256(path.read_bytes()).hexdigest() == MODEL_HASH)
    except OSError:
        return False


def install_model():
    """Only called by explicit setup. Nothing in the rendering path fetches code or weights."""
    path = model_path()
    if available(path):
        return path
    if path.exists():
        raise ValueError("现有人像模型摘要不符，请检查模型路径")
    path.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=path.parent) as tmp:
        new = Path(tmp) / MODEL
        with urlopen(URL, timeout=120) as stream:
            new.write_bytes(stream.read(MODEL_SIZE + 1))
        if not available(new):
            raise ValueError("人像模型下载校验失败")
        if not available(path):
            new.rename(path)
    return path


@lru_cache(maxsize=1)
def _network():
    import onnxruntime as ort

    if not available():
        raise NoPortraitDetected("缺少已校验的时序人像模型")
    options = ort.SessionOptions()
    options.intra_op_num_threads = min(6, max(1, (os.cpu_count() or 2)//2))
    try:
        return ort.InferenceSession(model_path().read_bytes(), options, providers=["CPUExecutionProvider"])
    except Exception as exc:
        raise NoPortraitDetected("本机无法加载时序人像模型") from exc


def _infer(network, images, *, warmup=8):
    """Reset memory per recording. Warm the first frame from the same side of the edit."""
    state = [np.zeros((1, 1, 1, 1), np.float32)] * 4
    names = [n.name for n in network.get_inputs()]

    def infer(image):
        nonlocal state
        small = cv2.resize(image, (540, 960), interpolation=cv2.INTER_AREA)
        rgb = np.ascontiguousarray(small[:, :, ::-1].transpose(2, 0, 1)[None], np.float32) / 255
        inputs = dict(zip(names, [rgb, *state, np.array([.5], np.float32)], strict=True))
        try:
            _, alpha, *state = network.run(None, inputs)
        except Exception as exc:
            raise NoPortraitDetected("时序人像推理失败") from exc
        if alpha.shape != (1, 1, 960, 540) or not np.isfinite(alpha).all():
            raise NoPortraitDetected("无效的人物透明度")
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY)
        return image, gray, (alpha[0, 0].clip(0, 1)*255).round().astype(np.uint8)

    images = iter(images)
    first = deque(islice(images, warmup))
    if not first:
        raise NoPortraitDetected("主讲没有可读帧")
    # Use only frames from this continuous answer. Release each buffered
    # image as soon as it has run forwards, even on very long takes.
    for frame in islice(reversed(first), len(first)-1):
        infer(frame)
    while first:
        yield infer(first.popleft())
    for frame in images:
        yield infer(frame)


def _temporal(current, left, right):
    """Suppress short holes when both neighbours agree. Prioritise real moving fingers."""
    filtered = np.clip(current, np.minimum(left, right), np.maximum(left, right))
    shrink = cv2.addWeighted(current, .62, filtered, .38, 0)
    fill = cv2.addWeighted(current, .24, filtered, .76, 0)
    stable = np.maximum(shrink, fill)
    # At an occlusion both flow estimates can project the same fingertip
    # onto empty background. Only undo a small, disconnected component
    # created entirely by interpolation, never a hand in the current mask.
    limit = current.size // 4000
    if limit and np.any((current < EDGE_FLOOR) & (stable >= EDGE_FLOOR)):
        count, labels, stats, _ = cv2.connectedComponentsWithStats(
            (stable >= EDGE_FLOOR).astype(np.uint8), connectivity=8)
        if count > 2:
            spurious = stats[:, cv2.CC_STAT_AREA] <= limit
            spurious[0] = False
            if spurious.any():
                spurious[labels[current >= EDGE_FLOOR]] = False
                if spurious.any():
                    np.copyto(stable, current, where=spurious[labels])
    return stable


def _refine(frame, gray, alpha):
    """Transfer local edge contrast to the native grid without outlining or cropping the subject."""
    # A narrow guided pass follows fine finger/hair luminance. Keep the original prediction
    # for low contrast and solid regions, where sharpening would manufacture seams.
    x, y = gray.astype(np.float32), alpha.astype(np.float32)
    def mean(a):
        return cv2.blur(a, (5, 5))
    mx, my = mean(x), mean(y)
    slope = (mean(x*y)-mx*my)/(np.maximum(0, mean(x*x)-mx*mx)+64)
    offset = mean(my-slope*mx)
    size = frame.shape[1::-1]
    fine = cv2.resize(mean(slope), size)*cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) + cv2.resize(offset, size)
    raw = cv2.resize(y, size)
    matte = raw + np.clip(fine-raw, -32, 56)*.46
    # Bias the soft edge by less than one native pixel, without expanding into
    # confident background or adding a white rim.
    matte = np.uint8(np.clip((matte-EDGE_FLOOR)*(255./175.), 0., 255.)+.5)
    outer = cv2.dilate(matte, cv2.getStructuringElement(cv2.MORPH_CROSS, (3, 3)))
    return cv2.addWeighted(matte, .58, outer, .42, 0)


def _windows(predictions):
    """Run the recurrent network in source order. Workers never share its state."""
    previous, current = None, next(predictions)
    for following in chain(predictions, [None]):
        yield previous, current, following
        previous, current = current, following


def _composite(previous, current, following):
    frame, gray, alpha = current
    left = None
    if previous is not None:
        left = _aligned_neighbor(current, previous)
        if following is not None:
            alpha = _temporal(alpha, left, _aligned_neighbor(current, following))
    if not .045 < np.count_nonzero(alpha >= 128) / alpha.size < .89:
        raise NoPortraitDetected("未能分离连续的完整主讲")
    mask = _refine(frame, gray, alpha)
    return cv2.merge((*cv2.split(frame), mask)), left, alpha


def _ordered(windows, workers):
    """Only the two optical flows and local refinement are independent between frames."""
    if workers <= 1:
        for window in windows:
            yield _composite(*window)
        return
    # Keep at most one extra future. An eager map here would buffer full-resolution video.
    pending = deque()
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="speaker-edge") as pool:
        for window in windows:
            pending.append(pool.submit(_composite, *window))
            if len(pending) > workers:
                yield pending.popleft().result()
        while pending:
            yield pending.popleft().result()


def whole_frames(images, *, observe=None, warmup=8):
    """Yield the visible body in the original coordinates. Pass a new stream at every cut."""
    predictions = iter(_infer(_network(), images, warmup=warmup))
    workers = min(4, (os.cpu_count() or 1)//4)
    for i, (image, left, alpha) in enumerate(_ordered(_windows(predictions), workers)):
        if observe is not None and left is not None:
            observe(i, left, alpha)
        yield image


if __name__ == "__main__":
    import argparse

    parser = argparse.ArgumentParser(description="安装完整人物分层模型，渲染时离线使用")
    parser.add_argument("--install", action="store_true", required=True)
    parser.parse_args()
    print(install_model())
