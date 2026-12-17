"""Verify a Chinese follow-up whose first syllable was aligned to the preceding take."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path
import re

from .video_local_asr import SAMPLE_RATE, _decode_audio, _load_model, model_options


def _quiet_window(samples, original_ms: int, word_end_ms: int) -> int | None:
    """Find an intact breath before a sustained attack near the end of the long token."""
    import numpy as np

    step = SAMPLE_RATE // 50
    y = samples[:len(samples) // step * step].reshape(-1, step)
    db = 10 * np.log10(np.maximum(1e-12, (y*y).mean(axis=1)))
    if not np.isfinite(db).all():
        return None
    # 17 quiet frames provide 340 ms for the second decode and the native
    # edit handles. A transient or ambiguous second attack is insufficient.
    starts = [i for i in range(17, len(db)-2)
              if max(db[i-17:i]) < -46 and min(db[i:i+3]) > -33
              and 40 <= word_end_ms-original_ms-i*20 <= 200]
    return starts[0]*20-140 if len(starts) == 1 else None


def _confirm(samples, offset: int, cue: dict) -> int | None:
    """A fresh, local reading must keep every word, including the first one."""
    from .audio_production import _normalized

    options = model_options()
    model = _load_model(options["model"], options["model_revision"], False)
    segments, _ = model.transcribe(
        samples[offset*SAMPLE_RATE//1000:], language="zh", beam_size=options["beam_size"],
        condition_on_previous_text=False, vad_filter=False, word_timestamps=True,
    )
    lines = list(segments)
    if (len(lines) != 1 or lines[0].no_speech_prob > .3 or lines[0].avg_logprob < -.7
            or _normalized(lines[0].text) != _normalized(cue["text"])):
        return None
    words = lines[0].words or []
    prior = cue["words"]
    if len(words) < 2 or any(_normalized(w.word) != _normalized(t["text"]) for w, t in zip(words[:2], prior)):
        return None
    base = cue["start_ms"] + offset
    start = base + round(float(words[0].start) * 1000)
    anchor = base + round(float(words[1].start) * 1000)
    if (base <= start <= base + 60 and start + 80 <= prior[0]["end_ms"]
            and abs(anchor - prior[1]["start_ms"]) <= 80):
        return start
    return None


def question_onsets(ffmpeg, media: str, cues: list[dict]) -> list[dict]:
    """Only consider a touching, unusually long first syllable on an explicit new question."""
    changes = []
    if not ffmpeg:
        return changes
    for n, (preceding, cue) in enumerate(zip(cues, cues[1:]), 2):
        words = cue.get("words") or []
        a, b = cue["start_ms"], cue["end_ms"]
        if (cue.get("quality") == "review" or preceding.get("quality") == "review"
                or not 0 <= a-preceding["end_ms"] <= 40 or not 1000 <= b-a <= 5000
                or not re.fullmatch(r"(?:那|那么)?(?:什么时候|何时|什么情况|什么条件).{1,14}[?？]", cue["text"])
                or len(words) < 2 or words[0]["text"].strip() != cue["text"][0]
                or words[0]["start_ms"] != a or not 480 <= words[0]["end_ms"]-a <= 1100):
            continue
        try:
            samples = _decode_audio(Path(media), ffmpeg, a, b)
            offset = _quiet_window(samples, a, words[0]["end_ms"])
            if offset is None:
                continue
            revised = _confirm(samples, offset, cue)
        except (OSError, RuntimeError, ValueError, ImportError, TypeError, AttributeError):
            continue  # Optional cross-check. Keep the first decode and its normal cut review.
        if revised:
            changes.append(dict(cue=n, original_ms=a, start_ms=revised, end_ms=b,
                                text_hash=sha256(cue["text"].encode()).hexdigest()))
    return changes


def apply_onsets(cues: list[dict], changes: list[dict]) -> None:
    """Apply only to an in-memory copy. A changed cue must never inherit a previous correction."""
    for change in changes:
        n, start = change["cue"], change["start_ms"]
        cue = cues[n-1] if 1 <= n <= len(cues) else {}
        words = cue.get("words") or []
        if (not words or cue.get("quality") == "review" or cue["start_ms"] != change["original_ms"]
                or cue["end_ms"] != change["end_ms"] or not cue["start_ms"] < start < words[0]["end_ms"]
                or sha256(cue["text"].encode()).hexdigest() != change["text_hash"]):
            raise ValueError("问句时码复核与当前原话不符，请重新盘点")
        cue["asr_start_ms"] = cue["start_ms"]
        cue["start_ms"] = words[0]["start_ms"] = start
