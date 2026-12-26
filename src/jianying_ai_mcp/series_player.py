"""Offline, read-only review of the local MP4. One fixed page, no agent-authored code."""
from __future__ import annotations

import json
import os
from pathlib import Path
from urllib.parse import quote

from .file_io import atomic_text_writer


def _row(start, end, title, note):
    return {"a": round(max(0, start), 3), "b": round(max(start+.12, end), 3), "title": title, "note": note}


def review_sections(result, listen, scenes, extra=()):
    """Use existing measurements. Never infer or adjust a cue from a second transcription."""
    dialogue, movements, sounds, picture = [], [], [], []
    flags = result.get("review_flags", {})
    for line in listen:
        if "end_ms" not in line:
            continue
        start, end = line.get("listen_ms") or (line["start_ms"], line["end_ms"])
        note = {"spoken_outside_caption_window": "语音与字幕起止有差异", "homophone_only": "近音待核对"}.get(
            line.get("reason"), "按原声核对字幕")
        if line.get("alternate_reading"):
            note += " · 二次识别为“" + line["alternate_reading"] + "”"
        dialogue.append(_row(start/1000, end/1000, line["text"], note))
    for item in scenes.get("motion", ()):
        start, end = item["start_s"], item["end_s"]
        movements.append(_row(start-.5, end+.5, item["name"], item["purpose"]+" · "+item["id"]))
    for item in scenes.get("watch", ()):
        peaks = [e["program_s"] for e in item.get("edge_watch", {}).values() if "program_s" in e]
        for at in sorted(peaks):
            if picture and picture[-1]["title"] == "人物边缘" and at <= picture[-1]["b"]:
                picture[-1]["b"] = round(at+.65, 3)
            else:
                picture.append(_row(at-.65, at+.65, "人物边缘", "观察手势、轮廓和白边是否稳定"))
        if not scenes.get("motion") or item.get("review"):
            movements.append(_row(item["start_s"]-.4, item["end_s"]+.4,
                                  item.get("reason") or "示意镜头", item.get("review") or "核对画面能否补充信息"))
    for key, title in (("green_segments", "疑似绿屏"), ("black_segments", "疑似黑场"),
                       ("alternating_segments", "疑似隔帧重复")):
        for span in flags.get(key, ()):
            if "start_ms" in span and "end_ms" in span:
                picture.append(_row(span["start_ms"]/1000-.4, span["end_ms"]/1000+.4, title, "核对实际成片"))
    for t in extra:
        picture.append(_row(t-.6, t+.6, "补充抽查", "查看未覆盖的重点时刻"))
    for key, title, length in (("action_check", "动作声", .85), ("music_check", "配乐", 4)):
        for probe in result.get(key, {}).get("probes", ()):
            at = probe["at_s"]
            label = title + (" · " + probe["action"] if probe.get("action") else "")
            note = "检测到同步信号，复听与原声的平衡" if probe.get("match") else "未确认同步信号，请复听"
            sounds.append(_row(at-.5, at+length, label, note))
    sections = {"对白": dialogue, "动效": movements, "声音": sounds, "画面": picture}
    return {name: sorted(rows, key=lambda row: row["a"]) for name, rows in sections.items() if rows}


def _media_url(folder, source):
    # Keep relative links portable. Refuse web/UNC names even if an input field is hand-edited.
    source = Path(source)
    if not source.is_absolute() or str(source).startswith(("\\\\", "//")) or source.suffix.lower() != ".mp4":
        raise ValueError("审片页只引用本机 MP4")
    if source.drive.lower() != folder.drive.lower():
        return source.as_uri()
    relative = Path(os.path.relpath(source, folder)).as_posix()
    return quote(relative, safe="/")


def write_player(path: Path, title: str, films, sections, notice=""):
    """Only times, local media references and human-facing notes belong on this page."""
    sources = [{"label": label, "url": _media_url(path.parent, file)} for label, file in films]
    data = dict(title=title, films=sources, sections=sections, notice=notice)
    encoded = json.dumps(data, ensure_ascii=False, allow_nan=False).replace("<", "\\u003c")
    template = Path(__file__).with_name("series_player.html").read_text(encoding="utf-8-sig")
    with atomic_text_writer(path) as stream:
        stream.write(template.replace("/* REVIEW */null", encoded))
    return str(path)
