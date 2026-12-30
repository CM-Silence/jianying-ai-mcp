"""Freeze the selected edit's verified word clocks and audio decisions before compilation."""
from __future__ import annotations

import json
import math
import re
import subprocess
import wave
from dataclasses import replace
from pathlib import Path

import numpy as np

from .asset_batch import _cue_clock
from .config import Settings
from .export_review import dialogue_levels
from .file_io import atomic_text_writer
from .production_graphics import absolute_file
from .series_assembly import FPS, NeedsReview
from .series_decision import setting_term
from .series_foley import library_receipt, set_actions
from .series_illustrations import illustrate, retain_context
from .series_recipes import Intake, SeriesFacts
from .series_steps import mark_steps
from .storyboard import _line_onsets, _normalise, _similarity, source_caption_cues


def _word_track(source: Path, path: str) -> list[dict]:
    raw = json.loads(absolute_file(path, "原片词时码").read_text(encoding="utf-8-sig"))
    if not isinstance(raw, dict) or not isinstance(raw.get("source"), str) or Path(raw["source"]).resolve() != source:
        raise NeedsReview("词时码和主讲原片不匹配")
    cues = raw.get("cues")
    if not isinstance(cues, list) or not all(isinstance(c, dict) and isinstance(c.get("words", []), list) for c in cues):
        raise NeedsReview("词时码需要批次导出的源 SRT 旁证")
    words = [w for cue in cues if cue.get("quality") != "review" for w in cue.get("words", [])]
    if not all(isinstance(w, dict) and isinstance(w.get("text"), str)
               and all(type(w.get(k)) is int for k in ("start_ms", "end_ms"))
               and 0 <= w["start_ms"] <= w["end_ms"] for w in words):
        raise NeedsReview("无效原片词时码")
    if any(b["start_ms"] < a["start_ms"] for a, b in zip(words, words[1:])):
        raise NeedsReview("原片词时码顺序错误")
    return words


def _write_cues(path: Path, rows: list[dict]) -> None:
    with atomic_text_writer(path) as out:
        for n, row in enumerate(rows, 1):
            a, b = (_cue_clock(row[k]).replace(".", ",") for k in ("start_ms", "end_ms"))
            out.write(f'{n}\n{a} --> {b}\n{row["text"]}\n\n')


def isolated_ordinal(settings: Settings, job: Intake, form: SeriesFacts, clips, folder: Path):
    """An extracted example may still announce a missing list item.

    Restrict the edit to a sole spoken ordinal preceding an independent
    '先…再…' instruction. Require an actual token boundary and quiet handle.
    Never remove a numbered step, a quoted word, or an editor-bound visual.
    """
    if form.content_type != "decision" or not settings.ffmpeg_exe:
        return job, [], []
    ordinal = re.compile(r"^第[一二三四五六七八九十][，、：,]")
    found = [(i, n) for i, clip in enumerate(clips) for n, cue in enumerate(clip.cues)
             if ordinal.match(cue["text"].strip())]
    if len(found) != 1:
        return job, [], []
    i, n = found[0]
    clip, fact = clips[i], form.facts[i]
    src = clip.source
    if (n or fact.quote or clip.role != "evidence" or len(clip.cues) < 2
            or any(clip.cue(v.source_id, v.cue) for v in job.visuals)):
        return job, [], []
    note = f"{src.source_id} 第 {clip.first} 条"
    review = (job, [], [note + "有单独的序号，未确认可剪气口，保留原话待复听"])
    cue = clip.cues[0]
    text = cue["text"].strip()
    rest = ordinal.sub("", text, count=1).strip()
    if (not re.fullmatch(r"先[\u4e00-\u9fff]{2,6}[，,]?", rest) or "再" not in clip.cues[1]["text"]
            or not src.word_timing_path or any(t in text[:3] for t in job.required_terms.get("evidence", []))):
        return review
    media = Path(src.source).resolve()
    a, b = cue["start_ms"], cue["end_ms"]
    words = [w for w in _word_track(media, src.word_timing_path)
             if a <= (w["start_ms"] + w["end_ms"]) / 2 < b]
    clocks = _line_onsets(text[:3] + "\n" + rest, words)
    if not clocks or not a + 550 <= clocks[0] <= min(a + 1800, b - 600):
        return review
    start = (round(clocks[0] * FPS / 1000) - 5) / FPS
    probe = {"source": str(media), "start": start, "end": start+.10}
    level = _edge_level(settings, probe, tail=False)
    if level is None or level > -43:
        return review
    rows = source_caption_cues({}, str(media), src.transcript_srt_path)
    rows[clip.first-1] = {**cue, "text": rest, "start_ms": clocks[0]}
    derived = folder / f"ordinal-{i+1:03d}.srt"
    _write_cues(derived, rows)
    sources = [s.model_copy(update={"transcript_srt_path": str(derived)}) if s == src else s
               for s in job.source_subtitles]
    return (job.model_copy(update={"source_subtitles": sources}),
            [src.transcript_srt_path, src.word_timing_path],
            [f"{note} 去掉孤立的列表序号，保留完整先后动作。原声起词 {clocks[0]} ms，切点 {level} dBFS"])


def _pages(cue: dict, words: list[dict], terms: list[str]) -> list[dict]:
    """Map editorial line breaks to heard word starts. Never synthesize a clock."""
    text = cue["text"].strip()
    if not words:
        return [cue]
    a, b = cue["start_ms"], cue["end_ms"]
    local = [w for w in words if a <= (w["start_ms"] + w["end_ms"]) / 2 < b]
    pieces = [s.strip() for s in text.splitlines() if s.strip()]
    if len(pieces) == 1 and len(_normalise(text)) >= 12:
        # A long, punctuated pair may be represented by a single SRT cue.
        # Keep punctuation, and require the same word-clock proof as a newline.
        parts = re.split(r"(?<=[，。！？；,!?;])(?=.)", text)
        if len(parts) == 2 and _normalise(parts[0]) in {"嗯", "呃", "那", "好", "啊"}:
            # A hesitation must not occupy a page or suppress the real
            # break further into the sentence. Its audio and text stay.
            parts = [text]
        if len(parts) == 1:
            # Do not leave a long condition and its consequence on one page.
            # _line_onsets below still requires the actual start of the next word.
            parts = re.split(r"(?<=的时候)(?=[\u4e00-\u9fff])", text)
            if len(parts) == 2:
                first_word = _line_onsets("\n".join(parts), local)
                if not first_word or not a + 800 <= first_word[0] <= b - 800:
                    parts = [text]
        if len(parts) == 1:
            # Avoid forcing a short tail onto its own page just to meet a
            # character limit. Restrict new cuts to audible clause boundaries.
            candidates = []
            for m in re.finditer(r"还是|也(?:要|想|懂|会|能|可以|需要)|都(?:有|很|要|是|在)|"
                                 r"什么(?:样|时候|情况|条件|原因)|(?:很|非常|比较)(?=[\u4e00-\u9fff]{2,4}的)|"
                                 r"更(?:懂|擅长|容易|方便|适合|了解)|(?:你|您|他|我们)(?:能不能|是否|要不要)|"
                                 r"几个|多位|多名|每个|一两[张个份件]|已经|可以同时|多安排|比如|这样|"
                                 r"然后|但是|而且|所以|就(?:要|可以|能)|再(?:去|做|看|选)|否则", text):
                l, r = text[:m.start()], text[m.start():]
                sizes = [len(_normalise(part)) for part in (l, r)]
                if min(sizes) >= 4 and max(sizes) <= 12 and not l.endswith(("的", "和", "不", "没")):
                    at = _line_onsets(l+"\n"+r, local)
                    if (at and at[0]-a >= max(800, 125*sizes[0]) and b-at[0] >= max(800, 125*sizes[1])):
                        candidates.append((max(sizes), l, r))
            if candidates:
                _, l, r = min(candidates)
                parts = [l, r]
        if 2 <= len(parts) <= 3 and all(len(_normalise(t)) >= 4 for t in parts):
            pieces = parts
    joined = "".join(pieces)
    if not local or len(pieces) < 2 or len(pieces) > 12:
        return [cue]
    boundaries = [a]
    pages = []
    begin = offset = line_start = 0
    protected = [m.span() for t in terms if t for m in re.finditer(re.escape(t), joined)]
    for index, line in enumerate(pieces[:-1], 1):
        offset += len(line)
        left, right = joined[begin:offset], joined[offset:]
        if (min(len(_normalise(x)) for x in (left, right)) < 3
                or any(l < offset < r for l, r in protected)):
            continue
        clocks = _line_onsets(joined[:offset] + "\n" + right, local)
        if not clocks or not boundaries[-1] + 800 <= clocks[0] <= b - 800:
            continue
        if len(_normalise(left)) > (clocks[0] - boundaries[-1]) * .008:
            continue
        # A short phrase can share a page with its neighbour. Keep any
        # authored line breaks inside the page for the wrap preflight.
        pages.append("\n".join(pieces[line_start:index]))
        boundaries.append(clocks[0])
        begin = offset
        line_start = index
    if not pages or len(_normalise(joined[begin:])) > (b - boundaries[-1]) * .008:
        return [cue]
    pages.append("\n".join(pieces[line_start:]))
    boundaries.append(b)
    return [{"start_ms": x, "end_ms": y, "text": t} for x, y, t in zip(boundaries, boundaries[1:], pages)]


def _timing_coverage(cues, words):
    """A companion file may contain only rejected, unrelated or out-of-range words."""
    for cue in cues:
        a, b = cue["start_ms"], cue["end_ms"]
        heard = [w for w in words if a <= (w["start_ms"] + w["end_ms"]) / 2 < b]
        if (not heard or abs(heard[0]["start_ms"] - a) > 500 or abs(heard[-1]["end_ms"] - b) > 500
                or _similarity(cue["text"], "".join(w["text"] for w in heard)) < .6):
            return False
    return bool(cues)


def _retime(source, beats, entries, job, folder, inputs):
    path = source.transcript_srt_path
    media = Path(source.source).resolve()
    cues = source_caption_cues({}, str(media), path)
    companion = Path(path + ".json")
    raw = source.word_timing_path or (str(companion) if companion.is_file() and
                                      any(c.get("words") for c in cues) else None)
    if not raw:
        return cues
    words = _word_track(media, raw)
    inputs.update((path, raw))
    for entry in entries:
        entry["word_coverage"] = _timing_coverage(cues[entry["first"]-1:entry["last"]], words)
    selected = {i for e in entries for i in range(e["first"], e["last"] + 1)}
    terms = [t for ts in job.required_terms.values() for t in ts]
    rows = []
    for i, cue in enumerate(cues, 1):
        if i not in selected:
            rows.append(cue)
            continue
        pages = _pages(cue, words, terms)
        # A long consequence can still overflow after splitting off the condition.
        # A second pass only accepts another fully verified word boundary.
        if len(pages) > 1:
            pages = [piece for page in pages for piece in _pages(page, words, terms)]
        rows.extend(pages)
        if len(pages) > 1:
            entry = next(e for e in entries if e["first"] <= i <= e["last"])
            timing = {"cue": i, "source_ms": [p["start_ms"] for p in pages[1:]]}
            label = setting_term(cue["text"])
            if label and pages[1]["text"].startswith(label + "的时候"):
                timing["condition_start_ms"] = pages[1]["start_ms"]
            entry.setdefault("page_onsets", []).append(timing)
    if len(rows) != len(cues):
        # Use a generated name, not an untrusted source identifier. Retain every
        # neighbouring cue so the original cut and pause checks still run.
        derived = folder / f'pages-{entries[0]["scene"]:03d}.srt'
        _write_cues(derived, rows)
        for beat in beats:
            beat["caption"]["transcript_srt_path"] = str(derived)
    return cues


def _accent_source(job):
    asset = job.accent
    if not asset or asset.rights != "cleared" or job.overrides.sound == "voice":
        return None
    try:
        receipt = library_receipt(asset, "sound")
        with wave.open(asset.source, "rb") as f:
            rate = f.getframerate()
            samples = f.getnframes()
            if f.getsampwidth() != 2 or not .1 <= samples / rate <= 2 or f.getnchannels() not in (1, 2):
                return None
            values = np.frombuffer(f.readframes(samples), dtype="<i2")
            if values.size != samples * f.getnchannels():
                return None
            envelope = np.abs(values.astype(np.float32).reshape(-1, f.getnchannels())).max(axis=1)
            peak = float(envelope.max()) / 32768
            at = int(envelope.argmax()) / rate
            if peak < .03 or at > .45:
                return None
            return receipt, round(at * FPS), math.floor(samples / rate * FPS), min(.18, .106 / peak)
    except (OSError, ValueError, EOFError, wave.Error):
        return None


def _voice(settings, beats, timeline, *, speaker=False):
    """A continuous take gets one measurement, one channel choice and one gain."""
    runs = []
    for i, row in enumerate(timeline):
        if not runs or not row["continuous_source"] or "voice" in beats[i] or "voice" in beats[i-1]:
            runs.append([])
        runs[-1].append(i)
    for run in runs:
        first, last = run[0], run[-1]
        head, tail = beats[first], beats[last]
        begin, end = head.get("voice") or head, tail.get("voice") or tail
        levels = dialogue_levels(settings, begin["source"], begin["start"], end["end"])
        active = levels["single_active_channel"]
        loudness, peak = levels["integrated_lufs"], levels["true_peak_dbtp"]
        # On a healthy stereo or mono mic, cut only the picture for a
        # subtopic. A single uninterrupted stem also avoids two independent
        # time stretches meeting in the middle of a word.
        separate = speaker and "voice" not in head and (len(run) > 1 or any(
            timeline[i].get("subtopics") or timeline[i]["join"] == "continue"
            or i + 1 < len(timeline) and timeline[i+1]["join"] == "continue" for i in run))
        for i in run:
            beat, row = beats[i], timeline[i]
            row["audio"] = {k: levels[k] for k in (
                "channel_rms_dbfs", "single_active_channel", "true_peak_dbtp", "integrated_lufs")}
            row["audio"]["takes"] = [first + 1, last + 1]
            if i == first and levels.get("channel_review"):
                row["audio"]["channel_review"] = levels["channel_review"]
            if not active:
                if separate:
                    beat["dialogue_stem"] = True
                continue
            beat["dialogue_channel"] = active
            if loudness is not None and peak is not None:
                # Duplicating a live mic adds about 3 LU. Leave room for music.
                gain = min(3., -21.5 - loudness, -2.7 - peak)
                raw = beat.get("voice") or beat
                raw["volume"] = round(10 ** (max(-6, gain) / 20), 5)
                row["audio"]["gain"] = raw["volume"]
        if (active or separate) and "voice" not in head:
            # A tiny native de-click ramp only in the available handles. Never
            # fade a touching word or a picture-only cut in continuous speech.
            a, b = timeline[first], timeline[last]
            if first and a["speech_frame"] - a["frames"][0] >= 2:
                head["dialogue_fade_in"] = True
            if last+1 < len(beats) and b["frames"][1] - b["speech_end_frame"] >= 2:
                tail["dialogue_fade_out"] = True


def _signal(settings, source, at, duration):
    command = [str(settings.ffmpeg_exe), "-v", "error", "-nostdin", "-protocol_whitelist", "file",
               "-ss", f"{at:.9f}", "-t", f"{duration:.9f}", "-i", source, "-map", "0:a:0",
               "-vn", "-ac", "2", "-ar", "16000", "-f", "f32le", "-"]
    try:
        result = subprocess.run(command, capture_output=True, timeout=20)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if result.returncode or len(result.stdout) % 8 or len(result.stdout) < .9 * duration * 16000 * 8:
        return None
    return np.frombuffer(result.stdout, dtype="<f4").reshape(-1, 2)


def _level(samples):
    if samples is None or not len(samples):
        return None
    power = float(np.mean(samples**2, axis=0).max())
    return round(10 * math.log10(max(1e-12, power)), 1) if math.isfinite(power) else None


def _edge_level(settings, beat, *, tail):
    """Measure the louder input at the physical cut, before music and fades."""
    raw = beat.get("voice") or beat
    duration = min(.04, raw["end"] - raw["start"])
    at = raw["end"] - duration if tail else raw["start"]
    return _level(_signal(settings, raw["source"], at, duration))


def clean_handles(settings, clips, notes):
    """Remove an audible tail of a discarded lead only from the *unused* handle."""
    if not settings.ffmpeg_exe:
        return clips
    result = clips.copy()
    for i, clip in enumerate(clips):
        if (clip.first == 1 or clip.head_room > 3 or
                any(c.source == clip.source and c.last + 1 == clip.first for c in clips)):
            continue
        source_onset = clip.cues[0]["start_ms"] * FPS // 1000
        room = source_onset - clip.start_frame
        if room < 1:
            continue
        samples = _signal(settings, clip.source.source, clip.start_frame/FPS, (room+2)/FPS)
        if samples is None:
            continue
        before = _level(samples[:640])
        if before is None or before < -34:
            continue
        for step in range(1, room+1):
            at = round(16000 * step / FPS)
            level = _level(samples[at:at+640])
            if level is not None and level <= -46:
                result[i] = replace(clip, start_frame=clip.start_frame+step, head_room=0)
                notes.append(f"{clip.source.source_id} 第 {clip.first} 条前检测到上句尾音，"
                             f"只收短句前余量 {step} 帧，保留所选字头，切点 {before} → {level} dBFS")
                break
    return result


def _inspect_splices(settings, beats, timeline):
    for i, row in enumerate(timeline):
        if not i or row["join"] != "continue" or row["continuous_source"]:
            continue
        levels = [_edge_level(settings, beats[i-1], tail=True), _edge_level(settings, beats[i], tail=False)]
        # A clock may place two ASR cues edge-to-edge while the previous vowel
        # is still audible. Never extend into an unselected neighbour on a guess.
        risk = any(v is None or v > -34 for v in levels)
        row["splice_audio"] = {"edge_rms_dbfs": levels, "window_ms": 40,
                               "status": "review" if risk else "quiet"}
        if risk:
            # Don't hide a questionable boundary under a synchronized accent.
            row["splice_audio"]["reason"] = "接点原声仍较响或无法测量，核对尾音和下句开头"


def _pace(spec, audit, cues_by_source):
    """One native rate per take. Keep the source clock and re-map only the program clock."""
    rows = audit["timeline"]
    # Leave compound takes alone. Their audio joins must retain the measured
    # handles, and the two halves of a single topic must not change cadence.
    protected = {i+j for i, r in enumerate(rows) if r["continuous_source"] or r["join"] == "continue"
                 for j in (-1, 0)}
    for join in audit.get("cut_gaps", []):
        # A pivot needs more room than an ordinary sentence ending. Protect
        # both sides of marginal joins before changing the program clock.
        floor = 320 if join.get("target_ms") == 480 else 220
        if join["status"] != "ok" or (join["gap_ms"] or 0) < math.ceil(floor * 1.10):
            protected.update((join["scene"]-2, join["scene"]-1))
    times = {}
    cursor = 0
    for i, (beat, row) in enumerate(zip(spec["beats"], rows)):
        a, b = row["frames"]
        count = b-a
        cues = cues_by_source[row["source_id"]][row["first"]-1:row["last"]]
        text = _normalise(beat["text"])
        rate = 1.
        if (i not in protected and row.get("word_coverage") and len(cues) >= 2 and count >= 75 and len(text) >= 10
                and not re.search(r"\d|百分之|负增长|第[一二三四五六七八九十]步|[零一二两三四五六七八九十百千万亿](?:万|亿|元|块钱|成|倍)", text)
                and len(re.findall(r"[\u4e00-\u9fff]", text)) >= .85 * len(text)
                and not any(c.get("_batch_verbatim") for c in cues)):
            # Reserve time for audible qualifications, small print, and the
            # decision at the end. Never accelerate an already dense delivery.
            rate = min(1.075 if row["role"] == "condition" else 1.10, count * 5.2 / (len(text) * FPS))
            for c in cues:
                seconds = (c["end_ms"] - c["start_ms"]) / 1000
                rate = min(rate, seconds / max(.60, len(_normalise(c["text"])) / 7.))
        frames = math.ceil(count/rate) if rate >= 1.035 else count
        if frames < count:
            beat["speaker_frames"] = frames
            row["playback_rate"] = round(count/frames, 5)
        def convert(f):
            return cursor + round((f-a)*frames/count)
        times[a], times[b] = cursor, cursor + frames
        for key in ("speech_frame", "speech_end_frame"):
            row[key] = convert(row[key])
        for marker in row.get("subtopics", []):
            old = marker["frame"]
            times[old] = marker["frame"] = convert(old)
        row["frames"] = [cursor, cursor + frames]
        cursor += frames
    for topic in audit["topics"]:
        topic["frames"] = [times[f] for f in topic["frames"]]
    spec["topics"] = audit["topics"]
    if any("speaker_frames" in beat for beat in spec["beats"]):
        audit["modules"]["pace"] = "adaptive"
        audit["notes"].append("慢速主讲按读时轻微提速，原片时码不变。复听气口与音色，pace=original 可保留原速")


def _paired_claim(texts, terms, starts, last):
    """Replay a spoken parallel pair only after its second half has been heard."""
    for i in range(1, len(texts) - 1):
        a, b = [t.rstrip("，,。；;") for t in texts[i-1:i+1]]
        left = next((t for t in terms if 3 <= len(t) <= 6 and a.endswith(t)), None)
        if (not left or b not in terms or not 3 <= len(b) <= 6 or left == b
                or re.search(r"不|未|别|无|没|避免|不要|如果|除非|只有|可能|或|才|[？?]", a+b)):
            continue
        # Do not turn isolated nouns or quantities into an invented contrast.
        if not all(re.fullmatch(r"[\u4e00-\u9fff]{1,3}[做定管用看选抓分给配留找带靠][\u4e00-\u9fff]{1,3}", t)
                   for t in (left, b)):
            continue
        at = starts[i+1]
        stop = min(last, at+78, starts[i+2] if i+2 < len(starts) else last)
        if stop - at >= 45:
            return {"kind": "pair", "text": left, "second": b, "at": at, "end": stop}
    return None


def _opening_choices(subject: str, options: list[str], texts: list[str]) -> bool:
    """Only show a simultaneous pair for a short, unqualified, literal A-or-B question."""
    if not (len(texts) <= 2 and len(options) == 2 and texts[-1].endswith(("?", "？"))):
        return False
    parts = [subject, *options]
    if sum(map(len, parts)) > 10 or not all(re.fullmatch(r"[\u4e00-\u9fff]{2,4}", t) for t in parts):
        return False
    if re.search("不|无|未|别|没|或|仅|只|除|才|但", "".join(parts)):
        return False
    optional = r"(?:应该|该|要|是|选|到底|得){0,2}"
    question = subject + optional + options[0] + "还是" + optional + options[1] + "[呢吗]?"
    return bool(re.fullmatch(question, _normalise("".join(texts))))


def _parallel_conditions(row: dict, cues: list[dict]) -> list[str]:
    """Emphasise a repeated spoken construction using only the existing subtitle words."""
    if row["role"] != "evidence":
        return []
    phrases = []
    for cue in [row["first"], *(p["first_cue"] for p in row.get("subtopics", []))]:
        line = cues[cue-row["first"]]["text"].strip()
        if term := setting_term(line):
            phrases.append(term)
    if len(phrases) != 2 or any(x in y for x, y in (phrases, phrases[::-1])):
        return []
    text = "".join(c["text"] for c in cues)
    return phrases if all(text.count(p) == 1 for p in phrases) else []


def _align_conditions(spec, audit, by_source):
    """An ASR cue may start with the end of the preceding thought.

    Move the semantic boundary only to a verified page onset in that same
    cue. The caption hold, shot and action sound share this one clock.
    """
    for row in audit["timeline"]:
        if row["role"] != "evidence" or not row.get("page_onsets") or not row.get("subtopics"):
            continue
        cues = by_source[row["source_id"]][row["first"]-1:row["last"]]
        if not _parallel_conditions(row, cues):
            continue
        pages = {p["cue"]: p.get("condition_start_ms") for p in row["page_onsets"]}
        for mark in row["subtopics"]:
            n = mark["first_cue"]
            if not pages.get(n):
                continue
            text = cues[n-row["first"]]["text"]
            term = setting_term(text)
            if not term or not re.match(r"^[\u4e00-\u9fff]{2,6}[，,]" + re.escape(term) + "的时候", text):
                continue
            ms = pages[n]
            onset = row["frames"][0] + round(ms*FPS/1000) - row["source_frames"][0]
            previous, current = audit["topics"][mark["topic"]-2:mark["topic"]]
            if mark["frame"] < onset < current["frames"][1]:
                mark["frame"] = previous["frames"][1] = current["frames"][0] = onset
    spec["topics"] = audit["topics"]


def _direct(job: Intake, row: dict, cues: list[dict]) -> dict:
    """Plan accents from the topic and source cue edges, never from the filename."""
    first, last = row["frames"]
    role = row["role"]
    boundary = row["join"] != "continue"
    terms = job.required_terms.get(role, [])
    hits, tags, stress = [], [], []
    a, b = row["source_frames"]
    starts = [first + max(0, round((round(c["start_ms"] * FPS / 1000) - a) * (last-first) / (b-a)))
              for c in cues]
    texts = ["".join(c["text"].split()) for c in cues]
    options = []
    if (role == "question" and row["join"] == "opening" and len(terms) == 3 and not row.get("subtopics")
            and 54 <= last - first <= 135 and _opening_choices(terms[0], terms[1:], texts)):
        options = terms[1:]
        tags.append({"kind": "choice", "at": first, "end": min(last, first + 78),
                     "text": terms[0], "options": options})
    elif role == "question" and boundary and "还是" in job.title and job.subject in "".join(texts):
        question = job.title.split(job.subject, 1)[-1].strip("，：？? ")
        sides = question.split("还是")
        if len(sides) == 2:
            left = re.sub(r"^(应该|该|要不要|要)", "", sides[0])
            right = sides[1]
            if all(1 < len(t) <= 5 and t in "".join(texts) for t in (left, right)) and left != right:
                options = [left, right]
                if (row["join"] == "opening" and job.title.startswith(job.subject)
                        and 54 <= last - first <= 135 and not row.get("subtopics")
                        and _opening_choices(job.subject, options, texts)):
                    tags.append({"kind": "choice", "at": first, "end": min(last, first + 78),
                                 "text": job.subject, "options": options})
                elif len(job.subject) <= 6:
                    tags.append({"kind": "question", "at": first, "end": min(last, first + 78),
                                 "text": f"{job.subject}怎么选"})
    if role == "evidence" and boundary and not row.get("insert"):
        if (len(texts) > 1 and re.fullmatch(r"先[\u4e00-\u9fff]{2,5}[，,]?", texts[0])
                and "再" in texts[1] and not re.search(r"不|无|没|别|否|[？?]", texts[0]+texts[1])):
            tags.append({"kind":"action", "text":texts[0].rstrip("，,"), "at":starts[1],
                         "end":min(last, starts[1]+54, starts[2] if len(starts)>2 else last)})
            hits.append(starts[0])
        questions = [i for i, t in enumerate(texts) if t.endswith(("？", "?"))]
        if 2 <= len(questions) <= 6 and questions == list(range(questions[0], questions[-1] + 1)):
            for n, i in enumerate(questions, 1):
                stop = starts[i+1] if i + 1 < len(starts) else last
                if stop - starts[i] >= 40:
                    tags.append({"kind": "item", "text": f"{n:02}  /  {len(questions):02}", "at": starts[i],
                                 "end": min(starts[i] + 36, stop - 10)})
                    hits.append(starts[i])
    if role == "condition" and boundary and texts[0].endswith(("?", "？")):
        stress.append(starts[0])
        hits.append(starts[0])
        # Repeat a short spoken question only once the explanation has started.
        # Never turn a condition into a positive assertion or an invented label.
        if (job.overrides.illustration_policy == "story" and job.overrides.scene_motion == "auto"
                and not row.get("insert") and 4 <= len(texts[0]) <= 11 and len(starts) >= 2
                and not re.search(r"[，,。！!？?]", texts[0][:-1])):
            stop = min(last, starts[1]+67, *(m["frame"] for m in row.get("subtopics", ())
                                             if m["frame"] > starts[1]+1))
            if stop-starts[1] >= 45:
                tags.append({"kind": "condition", "at": starts[1], "end": stop, "text": texts[0]})
    if role == "claim":
        indices = [i for i, line in enumerate(texts) if any(t in line for t in terms)]
        if indices:
            stress.append(starts[indices[-1]])
            hits.append(starts[indices[-1]])
        pair = _paired_claim(texts, terms, starts, last)
        if pair and not row.get("insert"):
            tags.append(pair)
    if role == "evidence":
        # Keep a short list of spoken advantages together on the same page.
        for t, frame in zip(texts, starts):
            if (2 <= len(_normalise(t)) <= 9 and len(terms) >= 2 and all(w in t for w in terms)
                    and not re.search(r"不|无|没|否|[？?]", t)):
                stress.append(frame)
                hits.append(frame)
    if role == "question" and boundary:
        stress.extend(starts[:2])
        hits.extend(starts[:2])
    if role == "condition" and len(texts) >= 3:
        # Repeat only parallel, affirmative qualifications immediately before
        # the verdict. Never infer an implied benefit, number or recommendation.
        a, b = texts[-3:-1]
        context = "".join(texts[-3:])
        # ASR often returns both qualifications in a single sentence. Split
        # only at a repeated verb, retaining the exact spoken words on both sides.
        if joined := re.search(r"((懂|会|能|有|要)[\u4e00-\u9fff]{2,4})[，,]?(也\2[\u4e00-\u9fff]{2,4}?(?:的|[，,。]|$).*)$", b):
            a, b = b[:joined.start(3)], joined[3]
        left = re.search(r"((懂|会|能|有|要)[\u4e00-\u9fff]{2,4})[，,。]?$", a)
        if left and not re.search(r"不|无|没|未|少|避免|别|除|可能|或|[？?]", context):
            right = re.match(r"也(" + left[2] + r"[\u4e00-\u9fff]{2,4}?)(?:的|[，,。]|$)", b)
            if right and right[1] != left[1]:
                tags.append({"kind": "close", "text": left[1] + "  +  " + right[1],
                             "at": starts[-1], "end": min(last, starts[-1] + 60)})
                stress.append(starts[-1])
                hits.append(starts[-1])
    if not boundary:
        stress = [f for f in stress if f >= first + 15]
        hits = [f for f in hits if f >= first + 15]
        tags = [t for t in tags if t["at"] >= first + 15]
    return {"role": role, "topic": row["topic"], "join": row["join"], "frames": row["frames"],
            "continuous_source": row["continuous_source"],
            "take": row["scene"], "subtopics": row.get("subtopics", []),
            "options": options, "stress": sorted(set(stress)), "hits": sorted(set(hits)), "tags": tags}


def finish(settings: Settings, job: Intake, spec: dict, audit: dict, folder: Path, *, recent=(), library=None,
           motion_recent=None) -> list[str]:
    """Finish the winning order and return the illustration decisions for an optional fallback."""
    timeline = audit["timeline"]
    beats = spec["beats"]
    inputs = set(spec.get("series_dependencies", []))
    speaker = audit["modules"]["motion"] == "speaker"
    if job.music and job.music.resource_key and spec.get("bgm"):
        try:
            inputs.add(str(library_receipt(job.music, "music")))
        except (ValueError, OSError) as exc:
            if job.overrides.sound == "ducked":
                raise NeedsReview("选定的剪映配乐没有匹配的下载回执") from exc
            spec.pop("bgm")
            audit["notes"].append("剪映配乐回执不符，撤下配乐")
            audit["modules"]["sound"] = "voice"
    sound = _accent_source(job) if speaker else None
    if job.accent and not sound:
        audit["notes"].append("未启用短音，核对许可、剪映目录、短音长度及原声设置")
    if job.overrides.dialogue == "auto" and settings.ffmpeg_exe:
        _voice(settings, beats, timeline, speaker=speaker)
        if any(b.get("dialogue_channel") for b in beats):
            audit["modules"]["dialogue"] = "center_single_mic"
            audit["notes"].append("单边近乎静音的原声已独立居中，主视频保留可恢复的原声")
    if settings.ffmpeg_exe:
        _inspect_splices(settings, beats, timeline)
    if speaker:
        directions = []
        cues_by_source = {}
        for src in job.source_subtitles:
            entries = [e for e in timeline if e["source_id"] == src.source_id]
            if entries:
                group = [beats[e["scene"] - 1] for e in entries]
                cues_by_source[src.source_id] = _retime(src, group, entries, job, folder, inputs)
        auto = (job.overrides.pace is None and audit["modules"]["picture"] == "camera"
                and all(src.word_timing_path for src in job.source_subtitles if src.source_id in cues_by_source))
        if job.overrides.illustration_policy == "story":
            _align_conditions(spec, audit, cues_by_source)
        if job.overrides.pace == "adaptive" or auto:
            if any(not r.get("word_coverage") for r in timeline):
                audit["notes"].append("部分取段缺少可对应的原片词时码，该段维持原速")
            _pace(spec, audit, cues_by_source)
        last_sound = -FPS
        for beat, row in zip(beats, timeline):
            cues = cues_by_source[row["source_id"]][row["first"] - 1:row["last"]]
            plan = _direct(job, row, cues)
            if row["role"] == "step" and audit["modules"].get("numbered_steps"):
                beat["caption"]["keywords"] = [cues[0]["text"].strip()[:3]]
            if audit["modules"]["picture"] == "camera":
                plan["frame_clock"] = "floor"
                if job.overrides.illustration_policy == "story":
                    plan["continuous_framing"] = True
                    for tag in plan["tags"]:
                        if tag["kind"] == "choice":
                            tag["stagger"] = 3
                if (job.overrides.splice == "auto" and directions and row["join"] == "continue"
                        and not row["continuous_source"] and row.get("splice_audio", {}).get("status") == "quiet"):
                    left = timeline[row["scene"] - 2]
                    at = row["frames"][0]
                    if left["speech_end_frame"] <= at - 3 and row["speech_frame"] >= at + 3:
                        plan["quiet_splice"] = True
            if not row.get("insert"):
                # Keep the previous line visible over a short pause, but never
                # across a change of subject. Freeze this in the replay script.
                beat["speaker_captions"] = {"hold": 8, "cuts": [
                    p["frame"] - row["frames"][0] for p in row.get("subtopics", [])]}
            if plan["options"]:
                beat["caption"]["keywords"] = plan["options"]
            if row["role"] == "evidence":
                anchors = job.required_terms.get("evidence", [])
                if anchors and any(all(w in c["text"] for w in anchors) for c in cues):
                    beat["caption"]["keywords"] = [w for w in anchors if 1 <= len(w) <= 10][:2]
                if plan.get("continuous_framing") and (phrases := _parallel_conditions(row, cues)):
                    beat["caption"]["keywords"] = list(dict.fromkeys([*beat["caption"]["keywords"], *phrases]))
                    plan["parallel"] = phrases
            directions.append(plan)
            if not sound:
                continue
            receipt, attack, frames, gain = sound
            first, last = row["frames"]
            for hit in plan["hits"]:
                at = hit - attack
                if not first <= at or at - last_sound < FPS or last - at < frames:
                    continue
                beat.setdefault("sound_cues", []).append({
                    "at": (at - first) / FPS, "source": job.accent.source, "volume": round(gain, 4),
                    "duration": frames / FPS, "purpose": "原话重音",
                })
                last_sound = at
                inputs.add(str(receipt))
                audit["modules"]["accent"] = job.accent.resource_key
        spec["speaker_edit"] = directions
        note_count = len(audit["notes"])
        illustrate(settings, job, spec, audit, cues_by_source, inputs, recent=recent)
        if not job.overrides.picture and not job.overrides.motion:
            retain_context(spec, audit)
        if total := audit["modules"].get("numbered_steps"):
            labelled = mark_steps(directions, total, timeline)
            audit["modules"]["step_display"] = "item" if labelled else "caption"
        from .scene_director import select_motion
        select_motion(job, spec, audit, recent if motion_recent is None else motion_recent,
                      rotate=motion_recent is not None)
        set_actions(job, spec, audit, folder, inputs, library=library)
    elif job.illustrations:
        audit["notes"].append("非主讲动效配方保留原分镜，不添加示意镜头")
    if spec.get("bgm"):
        from .series_music import balance
        balance(settings, spec, audit)
    if inputs:
        spec["series_dependencies"] = sorted(inputs)
    return audit["notes"][note_count:] if speaker else []
