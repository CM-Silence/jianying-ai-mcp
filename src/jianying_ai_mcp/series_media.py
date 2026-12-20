"""Measure current Jianying candidates locally before passing them to the scene and audio compilers."""
from __future__ import annotations

from pathlib import Path
import wave

import cv2
import numpy as np

from .caption_faces import video_range_frames
from .export_review import dialogue_levels
from .scene_continuity import RECTS
from .series_recipes import SoundSample


def _swatches(image, box):
    """Find separated, flat coloured areas inside the visible crop, in screen reading order."""
    h, w = image.shape[:2]
    left, top, right, bottom = box
    options = []
    # Test a wider neighbourhood than the final 7x7 patch to tolerate downsampling.
    margin = max(5, round(h*.013))
    for y in np.linspace(top+.045, bottom-.045, 28):
        for x in np.linspace(left+.03, right-.03, 14):
            i, j = round(x*w), round(y*h)
            patch = image[j-margin:j+margin+1, i-margin:i+margin+1]
            if not patch.size or patch.std(axis=(0, 1)).max() > 10:
                continue
            colour = np.mean(patch, axis=(0, 1))
            if np.ptp(colour) >= 15 and 30 <= colour.mean() <= 231:
                options.append((np.ptp(colour), float(x), float(y), colour))
    chosen = []
    for _, x, y, colour in sorted(options, key=lambda r: -r[0]):
        if all(abs(y-yy) >= .135 and abs(colour-c).max() >= 34 for _, yy, c in chosen):
            chosen.append((x, y, colour))
            if len(chosen) == 4:
                break
    if len(chosen) < 3:
        raise ValueError("未找到三块互异、平整且可见的实物色样")
    return [[round(x, 6), round(y, 6)] for x, y, _ in sorted(chosen, key=lambda p: p[1])]


def _activity_frames(source):
    """Measure actual adjacent frames. Distant samples of a moving hand can look like a hard cut."""
    cap = cv2.VideoCapture(str(source["source"]))
    frames, previous = [], None
    try:
        cap.set(cv2.CAP_PROP_ORIENTATION_AUTO, 1)
        cap.set(cv2.CAP_PROP_POS_MSEC, source["source_start"]/1000)
        rate = cap.get(cv2.CAP_PROP_FPS)
        if not 10 <= rate <= 120:
            raise ValueError("实景帧率不可核对")
        for i in range(int(source["source_duration"]*rate/1e6)):
            ok, image = cap.read()
            if not ok:
                raise ValueError("实景无法连续解码")
            small = cv2.resize(image, (160, 90), interpolation=cv2.INTER_AREA)
            if previous is not None and cv2.absdiff(previous, small).mean() > 48:
                raise ValueError("实景内部可能有硬切或闪白")
            previous = small
            if i % max(1, round(rate/4)) == 0:
                frames.append(small)
    finally:
        cap.release()
    return frames, max(1, round(rate/4))*1000/rate


def _active_window(frames, tick_ms, length_ms):
    """Prefer a sustained action already under way. One flash cannot win the first second."""
    count = min(len(frames), round(length_ms/tick_ms))
    if count < 5:
        raise ValueError("读取的实景不足以判断动作")
    deltas = np.abs(np.diff(np.float32(frames), axis=0)).mean(axis=3)
    # Saturate large motion and give preference to a useful first second over a late peak.
    density = np.clip(deltas-3., 0., 35.).mean(axis=(1, 2))
    starts = [i for i in range(len(frames)-count+1) if np.count_nonzero(density[i:i+4] >= .35) >= 3]
    if not starts:
        raise ValueError("镜头开头没有可辨认的动作")

    def relevance(i):
        part = density[i:i+count-1]
        score = np.median(part[:4]) + np.percentile(part[:8], 25) + .5*np.median(part)
        return round(float(score), 2), -abs(i-(len(frames)-count)/2)

    best = max(starts, key=relevance)
    return best, frames[best:best+count]


def _region(images, aspect, purpose):
    """Estimate crop from sustained local contrast and motion. This does not establish semantics."""
    frames = []
    for small in images:
        gray = cv2.cvtColor(small, cv2.COLOR_BGR2GRAY).astype(np.float32)
        b, g, r = cv2.split(small.astype(np.float32))
        if gray.std() < 10 or np.mean((g > 110) & (g > r*1.5) & (g > b*1.5)) > .45:
            raise ValueError("场景为空白或大面积绿幕")
        frames.append(gray)
    motion = np.abs(np.diff(frames, axis=0))
    if purpose == "palette":
        # Swatches are tested again after the exact final crop, including their movement.
        ratio = RECTS["palette"][2]/RECTS["palette"][3]
        dx, dy = min(1., ratio/aspect)*.4, min(1., aspect/ratio)*.42
        return [.5-dx, .5-dy, .5+dx, .5+dy]
    focus = np.mean([np.abs(cv2.Laplacian(f, cv2.CV_32F)) for f in frames], axis=0)
    weight = np.clip(focus, 0, 35) + np.clip(motion.mean(axis=0), 0, 50)
    # Outer edges should not pull a hand or tool out of the centre of a talking-head inset.
    weight *= np.outer(np.hanning(90), np.hanning(160))
    ys, xs = np.indices(weight.shape)
    if weight.mean() < .45:
        raise ValueError("未找到可读的画面细节")
    cx = float(np.average(xs+.5, weights=weight)/160)
    cy = float(np.average(ys+.5, weights=weight)/90)
    # Conservative support around the active area. The existing layout checks can still veto this crop.
    width, height = (.64, .58) if purpose != "detail" else (.59, .6)
    cx = min(1-width/2-.05, max(width/2+.05, cx))
    cy = min(1-height/2-.05, max(height/2+.05, cy))
    return [round(v, 5) for v in (cx-width/2, cy-height/2, cx+width/2, cy+height/2)]


def scene_range(path: Path, info: dict, purpose: str) -> dict:
    if info["type"] != "video" or min(info["display_width"], info["display_height"]) < 360:
        raise ValueError("实景类型或分辨率不足")
    duration = int((info.get("video_duration") or info["duration"])*1000)
    # Prefer the body of a shot, away from title frames, fades and end logos.
    length = min(7600 if purpose in ("division", "setting") else 5400, duration-320)
    if length < 2260:
        raise ValueError("实景时长不足")
    scan = min(14000, duration-320) if purpose == "detail" else length
    start = (duration-scan)//2
    source = {"source": str(path), "source_start": start*1000, "source_duration": scan*1000}
    frames, tick = _activity_frames(source)
    if purpose == "detail":
        index, frames = _active_window(frames, tick, length)
        start += min(scan-length, round(index*tick))
    box = _region(frames, info["display_width"]/info["display_height"], purpose)
    result = {"subject_box": box, "start_ms": start, "end_ms": start+length}
    if purpose == "palette":
        frames = list(video_range_frames(source, [500/length]))
        if not frames:
            raise ValueError("实物色样无法解码")
        result.update(swatches=_swatches(frames[0][1], box), swatch_at_ms=start+500)
    return result


def music_window(settings, path: Path, info: dict, span: float) -> dict:
    if info["type"] != "audio" or info["duration"] < span:
        raise ValueError("曲目短于本片，避免循环接缝")
    # Reject a long silent intro or breakdown before selecting the music.
    levels = []
    for start in (0., (span-6)/2, span-6):
        reading = dialogue_levels(settings, str(path), start, start+6)
        loudness = reading["integrated_lufs"]
        if loudness is None or not -36 <= loudness <= -5:
            raise ValueError("曲目有静音或响度异常段落")
        levels.append(loudness)
    if max(levels)-min(levels) > 12:
        raise ValueError("曲目段落间响度变化过大")
    return {"probes_lufs": levels}


def sound_window(path: Path, digest: str, action: str) -> SoundSample:
    """Find the strongest short attack. Retain a little paper rustle leading into a fold."""
    with wave.open(str(path), "rb") as stream:
        rate, channels = stream.getframerate(), stream.getnchannels()
        if (not 8000 <= rate <= 96000 or channels not in (1, 2) or stream.getsampwidth() != 2
                or stream.getnframes() > 8*rate):
            raise ValueError("非短促动作声")
        samples = np.frombuffer(stream.readframes(stream.getnframes()), dtype="<i2")
    data = samples.reshape(-1, channels).astype(np.float32)/32768.
    block = round(rate*.005)
    n = len(data)//block
    if n < 24:
        raise ValueError("动作声过短")
    rms = np.sqrt(np.mean(data[:n*block].reshape(n, -1)**2, axis=1))
    if rms.max() < .012 or np.median(rms) > .65*rms.max():
        raise ValueError("缺少清楚的动作落点")
    peak = int(np.argmax(rms))
    at = round((peak+.5)*block*1000/rate)
    pre = {"fold": 260, "slide": 135, "paper": 90}.get(action, 14)
    tail = 290 if action in ("fold", "paper", "slide") else 205
    end = min(len(data)*1000//rate, at+tail)
    start = max(0, min(at-pre, end-120))
    return SoundSample(sha256=digest, start_ms=start, impact_ms=at, end_ms=end)
