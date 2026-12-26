"""Balance the bed, then check the rendered music and action cues in the actual MP4."""
from __future__ import annotations

import json
import math
from pathlib import Path
import subprocess

import numpy as np

from .export_review import dialogue_levels
from .series_assembly import FPS


def _speech_level(rows):
    """Combine the selected durations in power space. A centered single live mic feeds two channels."""
    levels = []
    for row in rows:
        audio = row.get("audio", {})
        level = audio.get("integrated_lufs")
        if level is None or not math.isfinite(level) or audio.get("gain", 1.) <= 0:
            continue
        level += 20*math.log10(audio.get("gain", 1.))
        if audio.get("single_active_channel"):
            level += 10*math.log10(2)
        levels.append((row["frames"][1]-row["frames"][0], 10**(level/10)))
    if levels:
        return 10*math.log10(sum(t*p for t, p in levels)/sum(t for t, p in levels))
    return None


def balance(settings, spec, audit):
    """Use one gain across a thought. Never ride the music up between adjacent words."""
    bed = spec.get("bgm")
    if not bed:
        return
    rows = audit["timeline"]
    span = rows[-1]["frames"][1]/FPS
    voice = _speech_level(rows)
    try:
        probe = dialogue_levels(settings, bed["source"], 0, span)
        loudness, peak = probe["integrated_lufs"], probe["true_peak_dbtp"]
    except (ValueError, OSError, subprocess.SubprocessError):
        loudness = peak = None
    if not all(v is not None and math.isfinite(v) for v in (loudness, peak, voice)):
        audit["notes"].append("配乐或原声响度不可测，保留安全增益并标记复听")
        audit["music_mix"] = {"status": "unmeasured"}
        return
    # Editorial default for talking heads, not a platform loudness standard.
    # Preserve room for the mic and short action cues, even on transient-heavy tracks.
    target = min(-29., voice-11.5)
    ceiling = min(2., 10**((-15.-peak)/20))
    gain = min(ceiling, 10**((target-loudness)/20))
    bed.update(volume=round(min(ceiling, gain*1.28), 6), duck_volume=round(gain, 6))
    actual = loudness+20*math.log10(gain)
    audit["music_mix"] = {
        "status": "peak_limited" if actual < target-1 else "balanced",
        "voice_lufs": round(voice, 1), "source_lufs": loudness, "source_peak_dbtp": peak,
        "target_lufs": round(target, 1), "ducked_lufs": round(actual, 1),
        "duck_volume": bed["duck_volume"], "volume": bed["volume"],
    }
    if actual < target-3:
        audit["notes"].append("配乐瞬态峰值较高，限制了增益，导出后复听音乐是否清晰")


_RATE = 12000


def _samples(settings, path, offset, seconds):
    args = [str(settings.ffmpeg_exe), "-v", "error", "-nostdin", "-protocol_whitelist", "file",
            "-ss", f"{offset:.5f}", "-t", f"{seconds:.5f}", "-i", str(path), "-map", "0:a:0",
            "-ac", "2", "-ar", str(_RATE), "-f", "f32le", "-"]
    out = subprocess.run(args, check=True, capture_output=True, timeout=45).stdout
    return np.frombuffer(out, dtype="<f4").reshape(-1, 2)


def _match(reference, actual, *, transient=False):
    """Stereo difference cancels a centered voice. Also test the mono sum for mono music."""
    n = min(len(reference), len(actual))
    if n < (_RATE//12 if transient else _RATE//2):
        return None
    best = None
    for polarity in (-1, 1):
        def channel(a):
            samples = (a[:n, 0]+polarity*a[:n, 1])*.5
            return samples-samples.mean()
        ref, mix = channel(reference), channel(actual)
        energy = float(ref@ref)
        if energy < n*1e-8 or float(mix@mix) < n*1e-9:
            continue
        size = 1 << (2*n-1).bit_length()
        corr = np.fft.irfft(np.fft.rfft(mix, size)*np.conj(np.fft.rfft(ref, size)), size)
        limit = round(.045*_RATE)
        lag = int(np.argmax(np.r_[corr[-limit:], corr[:limit+1]]))-limit
        score = float(corr[lag]/math.sqrt(energy*float(mix@mix)))
        ratio = float(corr[lag]/energy)
        # A short transient needs stronger evidence and must actually land at its mark.
        if transient and (score < .16 or abs(lag) > .008*_RATE):
            continue
        if score > .06 and .45 < ratio < 1.7 and (best is None or score > best["correlation"]):
            best = {"correlation": round(score, 4), "gain": round(ratio, 3),
                    "lag_ms": round(lag*1000/_RATE, 2), "channel": "side" if polarity == -1 else "mid"}
    return best


def check_actions(settings, draft: Path, output: str, marks: list[dict]) -> dict:
    """Compare the audible export to the actual trimmed, scaled WAVs. Bound decode memory per window."""
    try:
        doc = json.loads((draft/"draft_content.json").read_text(encoding="utf-8-sig"))
        sources = {m["id"]: Path(m["path"]) for m in doc["materials"]["audios"]}
        root = settings.work_root.resolve()/"production"/"series"
        cues = {}
        for track in doc["tracks"]:
            if track["type"] != "audio":
                continue
            for segment in track["segments"]:
                path = sources[segment["material_id"]]
                if path.name.startswith("action-") and path.suffix == ".wav":
                    key = (path.stem[7:], round(segment["target_timerange"]["start"]*FPS/1e6))
                    if key in cues:
                        raise ValueError("动作声重叠")
                    cues[key] = (path, segment)
        cache, probes = {}, []
        window = None
        for mark in marks:
            action, start, frames = mark["action"], mark["start"], mark["frames"]
            if not 0 <= start <= mark["impact"] < start + frames or not 3 <= frames <= 2*FPS:
                raise ValueError("动作声时间无效")
            stamp = {"action": action, "at_s": round(mark["impact"]/FPS, 3), "match": None}
            probes.append(stamp)
            if (action, start) not in cues:
                continue
            path, seg = cues[action, start]
            if (not path.parent.name.startswith("job-") or path.parent.parent != root
                    or path.resolve(strict=True) != path or seg.get("visible") is False
                    or seg.get("volume", 0) <= 0 or abs(seg["volume"]-mark["volume"]) > .00001
                    or seg["source_timerange"]["start"] or abs(seg.get("speed", 1)-1)*frames/FPS > .001
                    or any(round(seg[k]["duration"]*FPS/1e6) != frames for k in ("source_timerange", "target_timerange"))):
                continue
            if (path, frames) not in cache:
                cache[path, frames] = _samples(settings, path, 0, frames/FPS)
            reference = cache[path, frames]*seg["volume"]
            # Decode once per occupied 30 seconds, with handles for a cue on the edge.
            offset = start//(30*FPS)*30
            if window != offset:
                mix = _samples(settings, output, offset, 32)
                window = offset
            sample = (start-offset*FPS)*(_RATE//FPS)
            if len(mix)-sample >= len(reference)-_RATE//100:
                stamp["match"] = _match(reference, mix[sample:], transient=True)
        confirmed = sum(p["match"] is not None for p in probes)
        ok = confirmed == len(marks) and confirmed > 0
        return {"status": "present" if ok else "review", "confirmed": confirmed, "planned": len(marks),
                "reason": "成片有同步动作声信号，仍需复听平衡" if ok else "有动作声未确认，请按落点复听",
                "probes": probes}
    except (OSError, ValueError, KeyError, TypeError, OverflowError, subprocess.SubprocessError):
        return {"status": "review", "reason": "无法核对本次动作声和导出音频，按分镜落点复听"}


def check_export(settings, draft: Path, output: str, plan: dict) -> dict:
    """Measure the actual timeline's rendered WAV, not the unscaled song or the recipe flag."""
    try:
        doc = json.loads((draft/"draft_content.json").read_text(encoding="utf-8-sig"))
        segments = [s for t in doc["tracks"] if t["type"] == "audio" and t.get("name") == "配乐"
                    for s in t["segments"]]
        # WAV probe clocks are rounded to milliseconds. Jianying writes a compensating speed
        # ratio even for a 333 microsecond discrepancy. Limit drift over the entire programme.
        duration_us = doc["duration"]
        if (len(segments) != 1 or segments[0].get("volume") != 1 or segments[0].get("visible") is False
                or abs(segments[0].get("speed", 1.)-1.)*duration_us > 1000
                or any(span["start"] or abs(span["duration"]-duration_us) > 1000
                       for span in (segments[0]["source_timerange"], segments[0]["target_timerange"]))):
            return {"status": "review", "reason": "未找到本次制作的完整配乐轨或增益已变更"}
        item = next(m for m in doc["materials"]["audios"] if m["id"] == segments[0]["material_id"])
        stem = Path(item["path"]).resolve(strict=True)
        if stem.name != "background-music.wav" or not stem.is_relative_to(settings.work_root.resolve()):
            raise ValueError("未知的配乐分轨")
        duration = doc["duration"]/1e6
        level = dialogue_levels(settings, str(stem), 0, duration)["integrated_lufs"]
        if level is None:
            return {"status": "review", "reason": "配乐分轨静音或不可测"}
        length = min(7., duration/3)
        results = []
        for offset in (0., (duration-length)/2, duration-length):
            hit = _match(_samples(settings, stem, offset, length), _samples(settings, output, offset, length))
            results.append({"at_s": round(offset, 2), "match": hit})
        matches = [r["match"] for r in results if r["match"]]
        aligned = len(matches) == 3 and np.ptp([m["lag_ms"] for m in matches]) <= 3.
        status, reason = "present", "成片中检测到与本次配乐分轨同步的信号，仍需复听平衡"
        if not aligned:
            status, reason = "review", "未在成片首、中、尾三处都确认同一配乐，检查静音、剪点或导出设置"
        elif plan.get("voice_lufs") is None or not 8 <= plan["voice_lufs"]-level <= 16:
            status, reason = "review", "配乐与讲话的响度差需要复听"
        return {"status": status, "reason": reason, "stem_lufs": level, "probes": results}
    except (OSError, ValueError, KeyError, TypeError, StopIteration, subprocess.SubprocessError):
        return {"status": "review", "reason": "无法核对本次配乐分轨和导出音频，需复听"}
