"""Text-only Jianying handoff. No media upload, silent voice substitution or guessed durations."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import wave

import numpy as np

from .draft_ops import build_manifest
from .production import _srt_time
from .production_graphics import absolute_file
from .screen_director import FPS
from .screen_speaker import DEFAULT, VOICE, draft_speaker


def _normal(text):
    return re.sub(r"[\s，。！？：、；,.!?:;“”《》…]", "", text)


def _sha256(file):
    with file.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def request_voice(settings, folder, lines, *, make_draft=False, tone=DEFAULT):
    """Only the newly authored lines go in this sidecar. Slots are deliberately roomy."""
    lines = [s for s in lines if s]
    if not lines:
        return {}
    cues, block, slots, clock = [], [], [], 0
    for i, s in enumerate(lines, 1):
        duration = max(5, 1+math.ceil(len(s)/3))*1000
        end = clock+duration
        slots.append({"text": s, "file": f"{i:02d}.wav", "start_ms": clock, "end_ms": end})
        cues.append(f"{i}\n{_srt_time(clock)} --> {_srt_time(end)}\n{s}\n")
        block.append({"text": s, "start": clock*1000, "duration": duration*1000,
                      "style": {"size": 7., "align": 1, "bold": True, "auto_wrapping": True,
                                "max_line_width": .85}})
        clock = end+300
    receipt = {**tone.identity(), "provider": "jianying", "lines": slots}
    path = folder/"voice-request.json"
    path.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    text = folder/"朗读稿.txt"
    text.write_text("\n".join(lines)+"\n", encoding="utf-8")
    srt = folder/"逐句朗读.srt"
    srt.write_text("\n".join(cues), encoding="utf-8")
    result = {"request_path": str(path), "text_path": str(text), "srt_path": str(srt),
              **tone.identity(), "count": len(lines),
              "notice": "仅供文字朗读，留意同名变声。不能从目录判断账户权益，未确认免费时不提交合成。"}
    if make_draft:
        title = f"逐句待朗读-{folder.name}"
        manifest = {"draft": {"name": title, "width": 1920, "height": 1080, "fps": FPS},
                    "tracks": [{"name": "逐句朗读", "type": "text", "segments": block}]}
        result["text_draft"] = build_manifest(settings, manifest)["draft_path"]
    return result


def _draft_rows(path, lines, speakers=None, *, tone=DEFAULT):
    """Accept a voice-only draft, not a mixed music/ambience/video project."""
    doc = json.loads(path.read_text(encoding="utf-8-sig"))
    materials = doc["materials"]
    by_id = {row["id"]: row for row in materials.get("audios", [])}
    text = {row["id"]: json.loads(row["content"])["text"] for row in materials.get("texts", [])}
    audio = [s for t in doc["tracks"] if t["type"] == "audio" for s in t["segments"]]
    subtitles = [s for t in doc["tracks"] if t["type"] == "text" for s in t["segments"]]
    def start(s):
        return int(s["target_timerange"]["start"])
    if len(audio) != len(lines) or len(subtitles) != len(lines):
        raise ValueError("请使用仅含逐句朗读稿和对应音频的剪映草稿，不能缺句或混入音乐")
    for line, caption, seg in zip(lines, sorted(subtitles, key=start), sorted(audio, key=start)):
        if _normal(text[caption["material_id"]]) != _normal(line) or abs(start(caption)-start(seg)) > 150_000:
            raise ValueError("朗读草稿的字幕或时码与旁白顺序不匹配")
        item = by_id[seg["material_id"]]
        speaker = draft_speaker(item, tone)
        if speakers is not None:
            speakers.add(speaker)
        source = absolute_file(item["path"], "剪映朗读文件")
        span = seg.get("source_timerange") or {}
        if seg.get("speed", 1.) != 1. or seg.get("reverse", False):
            raise ValueError("请提供未变速、未倒放的原始朗读轨")
        yield source, int(span.get("start", 0))/1e6, int(span.get("duration", 0))/1e6, None, False


def _pack_rows(path, lines, speakers=None, *, tone=DEFAULT):
    pack = json.loads(path.read_text(encoding="utf-8-sig"))
    if not (isinstance(pack, dict) and pack.get("provider") == "jianying" and pack.get("name", tone.name) == tone.name
            and pack.get("speaker") and draft_speaker(pack, tone) == pack["speaker"]
            and pack.get("confirmed_by_editor") is True):
        raise ValueError(f"只接收编辑核实的剪映「{tone.name}」配音，不接受其他音色或自动降级")
    if not isinstance(pack.get("lines"), list) or len(pack["lines"]) != len(lines):
        raise ValueError("旁白音频必须与朗读稿逐句对应")
    if speakers is not None:
        speakers.add(pack["speaker"])
    aligned = "aligned_audio" in pack
    last = 0
    for line, row in zip(lines, pack["lines"]):
        if not isinstance(row, dict) or row.get("text") != line:
            raise ValueError("语音清单文案与事实表顺序不符")
        name = pack["aligned_audio"] if aligned else row.get("file")
        if not isinstance(name, str) or not re.fullmatch(r"[\w -]+\.(wav|mp3|m4a|ogg|opus|flac)", name, re.I):
            raise ValueError("只允许语音清单同目录下的音频文件名")
        source = absolute_file(str(path.parent/name), "旁白")
        if source.parent != path.parent:
            raise ValueError("旁白不能指向清单目录之外")
        if aligned:
            a, b = row.get("start_ms"), row.get("end_ms")
            if type(a) is not int or type(b) is not int or not last <= a < b or b > 86_400_000:
                raise ValueError("整轨朗读的原始槽位必须依次递增，不能重叠")
            last = b
            yield source, a/1000, (b-a)/1000, pack.get("sha256"), True
        else:
            yield source, 0., 0., row.get("sha256"), False


def _trim_slot(samples, index):
    """Trim only outside voiced blocks, preserving pauses inside a Jianying SRT slot."""
    count = len(samples)//480
    levels = samples[:count*480].reshape(-1, 480).astype(np.float32)
    rms = np.sqrt(np.mean(levels*levels, axis=1))
    active = np.flatnonzero(rms > max(45., rms.max(initial=0)*.012))
    if not len(active):
        raise ValueError(f"第 {index} 句朗读槽位缺音频")
    if active[-1] >= count-2:
        raise ValueError(f"第 {index} 句读到了槽位边界，请核对是否截断并保留句尾空白")
    return samples[max(0, active[0]-6)*480:(active[-1]+9)*480]


def _validate_signal(samples, index):
    # Some FFmpeg builds map sub-second digital silence to constant -32768
    # on loudnorm output. Peak alone cannot distinguish either one from voice.
    if not 4800 <= len(samples) <= 90*48000 or np.std(samples) < 26:
        raise ValueError(f"第 {index} 句音频为空、静音或时长不符")
    if np.mean(np.abs(samples.astype(np.int32)) >= 32760) > .01:
        raise ValueError(f"第 {index} 句音频存在持续削波，请检查导出")


def _pcm(settings, index, args, data=None):
    try:
        result = subprocess.run([str(settings.ffmpeg_exe), "-nostdin", "-loglevel", "error", *args,
                                 "-ac", "1", "-ar", "48000", "-f", "s16le", "pipe:1"],
                                input=data, check=True, capture_output=True, timeout=90)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f"无法解码第 {index} 句朗读音频，请检查本机文件") from exc
    samples = np.frombuffer(result.stdout, dtype="<i2")
    _validate_signal(samples, index)
    return samples


def read_voice(settings, folder: Path, origin: str, facts, *, tone=DEFAULT):
    """Normalize individual, checked voice files locally and measure actual PCM frames."""
    path = absolute_file(origin, "剪映旁白清单")
    if path.suffix.lower() != ".json" or path.stat().st_size > 32_000_000:
        raise ValueError("请提供本地 JSON 旁白清单或明文剪映草稿")
    lines = [f.line for f in facts if f.line]
    if not lines:
        raise ValueError("事实表没有需要朗读的文案")
    native = path.name == "draft_content.json"
    try:
        speakers = set()
        rows = list((_draft_rows if native else _pack_rows)(path, lines, speakers, tone=tone))
        if len(speakers) != 1:
            raise ValueError("多种音色编号不能混在同一条片中，请检查来源")
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError, UnicodeError) as exc:
        raise ValueError("朗读清单或草稿无法解析，请核对明文内容和音色信息") from exc
    files, checksums, seen = {}, {}, {}
    for index, (src, offset, seconds, expected, aligned) in enumerate(rows, 1):
        if src not in checksums:
            checksums[src] = _sha256(src)
        checksum = checksums[src]
        if expected and checksum != expected:
            raise ValueError(f"第 {index} 句音频内容已改变")
        if not (0 <= offset and 0 <= seconds <= 90):
            raise ValueError("朗读片段源时码不合法")
        dest = folder/f"voice-{index:03d}.wav"
        samples = _pcm(settings, index, ["-ss", str(offset), "-protocol_whitelist", "file", "-i", str(src),
                                         "-vn", "-t", str(seconds or 91)])
        if aligned:
            samples = _trim_slot(samples, index)
            _validate_signal(samples, index)
        elif seconds and len(samples)/48000 < seconds-.08:
            raise ValueError(f"第 {index} 句音频源区间缺失")
        samples = _pcm(settings, index, ["-f", "s16le", "-ar", "48000", "-ac", "1", "-i", "pipe:0",
                                         "-af", "loudnorm=I=-16:TP=-2:LRA=9"], samples.tobytes())
        fingerprint = hashlib.sha256(samples.tobytes()).hexdigest()
        if seen.setdefault(fingerprint, lines[index-1]) != lines[index-1]:
            raise ValueError(f"第 {index} 句把同一段音频配给了不同文案")
        with wave.open(str(dest), "wb") as stream:
            stream.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            stream.writeframes(samples.tobytes())
        files[index] = {"source": str(dest), "source_sha256": checksum, "pcm_sha256": fingerprint,
                        "source_offset_s": offset, "samples": len(samples),
                        "frames": math.ceil(FPS*len(samples)/48000)}
    it = iter(files.values())
    return {**tone.identity(), "speaker": speakers.pop(), "verification": "draft_metadata" if native else "editor_confirmed",
            "takes": [next(it) if f.line else None for f in facts]}
