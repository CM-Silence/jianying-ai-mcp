from __future__ import annotations

import json
import re
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from itertools import islice
from pathlib import Path
from typing import Any, Literal
from uuid import uuid4

from .config import Settings
from .episode_sources import source_policy
from .file_io import atomic_text_writer
from .media_info import parse_media_info
from .video_local_asr import clean_asr_context, local_asr_workers, suspect_transcript_span
from .video_observer import analyze_video


VIDEO_EXTENSIONS = frozenset(".mp4 .mov .mkv .webm .m4v .avi .mts .m2ts .mpg .mpeg .wmv .ts .flv .3gp .mxf".split())
MEDIA_EXTENSIONS = VIDEO_EXTENSIONS | frozenset(
    ".jpg .jpeg .png .webp .heic .heif .avif .bmp .tif .tiff .gif .apng "
    ".wav .mp3 .m4a .aac .flac .ogg .opus .aiff .wma".split()
)


def collect_local_media(sources: list[str], recursive: bool) -> list[Path]:
    if not sources:
        raise ValueError("请至少提供一个本地素材文件或目录")
    paths: dict[Path, None] = {}
    for source in sources:
        path = Path(source).expanduser()
        if not path.is_absolute() or str(path).startswith(("\\\\", "//")):
            raise ValueError(f"素材必须使用本地绝对路径: {source}")
        if path.is_dir():
            entries = path.rglob("*") if recursive else path.iterdir()
            files = sorted(
                (entry for entry in entries if entry.suffix.lower() in MEDIA_EXTENSIONS and entry.is_file()),
                key=lambda entry: str(entry).casefold(),
            )
            for entry in files:
                paths[entry.resolve()] = None
        else:
            paths[path.resolve()] = None
    if not paths:
        raise ValueError("目录中没有可识别的媒体文件")
    return list(paths)


def _spread(items: list[Any], count: int) -> list[Any]:
    if count <= 0:
        return []
    if len(items) <= count:
        return items
    if count == 1:
        return [items[len(items) // 2]]
    return [items[round(i * (len(items) - 1) / (count - 1))] for i in range(count)]


def _read_transcript(source: dict[str, Any]) -> list[dict[str, Any]]:
    report = source.get("analysis_report_path")
    if not report:
        return []
    payload = json.loads(Path(report).read_text(encoding="utf-8"))
    if not isinstance(payload, dict) or not isinstance(payload.get("transcript", []), list):
        raise ValueError("转写报告格式无效")
    if payload.get("local_video_path") and Path(payload["local_video_path"]).resolve() != Path(source["media_path"]).resolve():
        raise ValueError("转写报告记录的原片与批次素材不符")
    cues = payload.get("transcript", [])
    # Cached local reports can predate the decoder check. Preserve numbering,
    # text and clocks, including flagged lines, without modifying the source file.
    for cue in cues:
        if not isinstance(cue, dict) or not isinstance(cue.get("text"), str):
            raise ValueError("对白记录格式无效")
        if suspect_transcript_span(cue["text"], cue["start_ms"], cue["end_ms"]):
            cue["quality"] = "review"
    if changes := source.get("question_onsets"):
        from .series_onsets import apply_onsets
        apply_onsets(cues, changes)
    return cues


def _cue_clock(ms: int) -> str:
    seconds, milliseconds = divmod(ms, 1000)
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours:02}:{minutes:02}:{seconds:02}.{milliseconds:03}"


_RETAKE = re.compile(r"(?:我|我们)?(?:重新来|重来|再来一遍|重新录)(?:一下|一遍|一次)?")
_OPENING_ANGLES = (
    ("具体问题", re.compile(r"为什么|如何|怎么办|怎么|哪些|什么问题")),
    ("结论或方法", re.compile(r"[一二两三四五六七八九十\d]+个(?:问题|办法|步骤)|第一步|关键是|结果|下降|提高")),
)


def is_retake_marker(text: str) -> bool:
    return bool(_RETAKE.fullmatch(text.strip(" ，,。.!！?？\r\n\t")))


def _opening_evidence(source, cues, openings, retakes):
    lines = [cue["text"].strip(" ，,。.!！?？") for cue in cues]
    for index, (cue, line) in enumerate(zip(cues, lines)):
        if is_retake_marker(line):
            retakes.append(_compact_evidence(source, cue, 80))
            continue
        if cue.get("quality") == "review" or not 6 <= len(line) <= 48:
            continue
        if index + 1 < len(lines) and is_retake_marker(lines[index + 1]):
            continue
        for angle, pattern in _OPENING_ANGLES:
            if angle not in openings and pattern.search(line):
                openings[angle] = {"angle": angle, **_compact_evidence(source, cue, 80)}
                break


def _write_batch_transcript(directory: Path, sources: list[dict], *, export_srt=False, read=None) -> dict:
    target = directory / "transcripts.txt"
    total = 0
    unavailable = []
    subtitles = []
    openings = {}
    retakes = []
    with atomic_text_writer(target) as out:
        for number, source in enumerate(sources, 1):
            source_id = source["source_id"]
            out.write(f"[{source_id}] {source['media_path']}\n")
            lines = []
            issue = None
            try:
                cues = (read or _read_transcript)(source)
                if not cues:
                    issue = source.get("error") or source.get("transcript_warning")
                    if source.get("transcript_count") or source.get("transcript_status") == "unavailable":
                        issue = issue or "缺少可读的转写缓存"
                for cue in cues:
                    if not isinstance(cue, dict) or not isinstance(cue.get("text"), str):
                        raise ValueError("对白记录格式无效")
                    flag = " [待复听]" if cue.get("quality") == "review" else ""
                    lines.append(f"{_cue_clock(cue['start_ms'])} --> {_cue_clock(cue['end_ms'])}{flag}  {cue['text']}\n")
            except (OSError, ValueError, TypeError, KeyError) as exc:
                issue = f"转写缓存不可读：{exc}"
            if export_srt and lines and not issue:
                path = directory / f"source-{number:04d}.srt"
                with atomic_text_writer(path) as srt:
                    for index, cue in enumerate(cues, 1):
                        begin, end = (_cue_clock(cue[key]).replace(".", ",") for key in ("start_ms", "end_ms"))
                        srt.write(f"{index}\n{begin} --> {end}\n{cue['text']}\n\n")
                with atomic_text_writer(path.with_suffix(".srt.json")) as evidence:
                    json.dump({"source": source["media_path"], "cues": cues}, evidence, ensure_ascii=False)
                entry = {"source_id": source_id, "source": source["media_path"], "transcript_srt_path": str(path)}
                if any(c.get("words") and c.get("quality") != "review" for c in cues):
                    entry["word_timing_path"] = str(path.with_suffix(".srt.json"))
                subtitles.append(entry)
            if lines and not issue:
                _opening_evidence(source, cues, openings, retakes)
            out.writelines(lines)
            total += len(lines)
            if issue:
                unavailable.append(source_id)
            if issue or not lines:
                out.write(f"（{issue or '无对白记录'}）\n")
            out.write("\n")
    result = {"transcript_path": str(target), "source_count": len(sources), "transcript_cue_count": total,
              "unavailable_source_ids": unavailable, "opening_candidates": list(openings.values()),
              "retake_markers": retakes[:40], "retake_marker_count": len(retakes)}
    if export_srt:
        ready = {entry["source_id"] for entry in subtitles}
        result.update(source_subtitles=subtitles, missing_subtitle_source_ids=[
            s["source_id"] for s in sources if s["source_id"] not in ready])
    return result


def _compact_evidence(source: dict[str, Any], cue: dict[str, Any], char_limit: int) -> dict[str, Any]:
    text = cue["text"]
    return {
        "source_id": source["source_id"],
        "start_ms": cue["start_ms"],
        "end_ms": cue["end_ms"],
        "text": text[:char_limit],
        **({"quality": "review"} if cue.get("quality") == "review" else {}),
        **({"text_truncated": True} if len(text) > char_limit else {}),
    }


def _source_summary(item: dict[str, Any]) -> dict[str, Any]:
    info = item.get("media_info", {})
    fields = (
        "source_id", "media_path", "transcript_status", "transcript_source", "transcript_count", "analysis_id",
        "transcript_warning", "transcript_cache_hit", "preview_warning", "error",
    )
    return {**{key: item[key] for key in fields if key in item}, **{
        key: info[key] for key in ("type", "duration_ms", "resolution", "has_audio") if key in info
    }}


def _overview(sources: list[dict[str, Any]], char_budget: int, *, read=None) -> list[dict[str, Any]]:
    if not char_budget:
        return []
    available = [source for source in sources if source.get("transcript_count", 0)]
    char_per_cue = min(180, max(50, char_budget // max(1, min(24, len(available)))))
    selected = _spread(available, min(24, max(1, char_budget // char_per_cue)))
    queues = [(source, _spread((read or _read_transcript)(source), 3)) for source in selected]
    evidence = []
    remaining = char_budget
    for slot in range(3):
        for source, cues in queues:
            # Start from the middle for each source, then add earlier and later context.
            order = [1, 0, 2] if len(cues) == 3 else list(range(len(cues)))
            if slot >= len(order) or not remaining:
                continue
            item = _compact_evidence(source, cues[order[slot]], min(remaining, char_per_cue))
            evidence.append(item)
            remaining -= len(item["text"])
    return evidence


MaterialScope = Literal["workflow", "provided_only"]


def _episode_context(title: str, context: str) -> str:
    """Whisper treats prose as prior speech. Supply only the given title and explicit terminology."""
    terms = dict.fromkeys(re.findall(r"「[\w+\-·. ]{2,24}」", context))
    if re.search(r"[\u3400-\u9fff]", title):
        # Hosts quote the same title differently. Don't double its delimiters in
        # the ASR prompt, or change the original title stored on the intake.
        quoted = re.fullmatch(r"《([^《》]+)》", title)
        topic = quoted[1].strip() if quoted else title
        label = f"本期主题为《{topic}》。"
    else:
        label = title
    for term in terms:
        if len(label) + len(term) + 1 <= 200:
            label += " " + term
    return label


def _allow_library(scope: MaterialScope | None, legacy: bool | None) -> bool:
    """Source permission is explicit. The editor decides whether any shot is useful later."""
    if legacy is not None and type(legacy) is not bool:
        raise ValueError("include_jianying 需要布尔值")
    if scope is None:
        return legacy is True
    if scope not in ("workflow", "provided_only"):
        raise ValueError("source_scope 只接受 workflow 或 provided_only")
    allowed = scope == "workflow"
    if legacy is not None and legacy != allowed:
        raise ValueError("两项素材范围冲突，请仅按用户授权填 source_scope")
    return allowed


def analyze_media_batch(
    settings: Settings,
    sources: list[str],
    *,
    recursive: bool = False,
    transcription: str = "local",
    max_preview_frames: int = 12,
    transcript_chars: int = 3500,
    asr_context: str = "",
    episode_title: str | None = None,
    source_scope: MaterialScope | None = None,
    include_jianying: bool | None = None,
) -> dict[str, Any]:
    explicit_scope = source_scope is not None or include_jianying is not None
    allowed = _allow_library(source_scope, include_jianying)
    if episode_title is not None:
        episode_title = episode_title.strip()
        if not episode_title or len(episode_title) > 120 or transcription != "local":
            raise ValueError("独立口播进料需提供 1–120 字的原题，并用 local 在本机转写")
    elif allowed or source_scope is not None:
        raise ValueError("只有明确要求剪辑本批实拍时才填写 episode_title 和剪映库范围")
    if transcription not in {"local", "none", "groq", "openai"}:
        raise ValueError("批量转写请选择 local、none、groq 或 openai")
    asr_context = clean_asr_context(asr_context)
    if episode_title:
        asr_context = _episode_context(episode_title, asr_context)
    if type(max_preview_frames) is not int or not 0 <= max_preview_frames <= 24:
        raise ValueError("max_preview_frames 必须是 0–24 的整数")
    if type(transcript_chars) is not int or not 0 <= transcript_chars <= 12000:
        raise ValueError("transcript_chars 必须是 0–12000 的整数")
    paths = collect_local_media(sources, recursive)
    if episode_title:
        # A host may send a directory or an unordered file selection. Keep
        # stable source numbers and tie-breaks without reordering inventories.
        paths.sort(key=lambda p: (str(p).casefold(), str(p)))
        policy = source_policy(paths, allowed if explicit_scope else None)
    batch_id = uuid4().hex
    directory = settings.work_root / "media_batches" / batch_id
    directory.mkdir(parents=True)
    items: list[dict[str, Any]] = []
    for number, path in enumerate(paths, 1):
        row: dict[str, Any] = {"source_id": f"m{number:04d}", "media_path": str(path)}
        items.append(row)
        try:
            row["media_info"] = parse_media_info(settings, str(path))["media_info"]
        except (ValueError, RuntimeError, OSError) as exc:
            row["error"] = str(exc)

    visual = [item for item in items if item.get("media_info", {}).get("type") in {"video", "image"}]
    preview = _spread(visual, max_preview_frames)
    preview_ids = {item["source_id"] for item in preview}
    per_video = min(4, max_preview_frames // max(1, len(preview)))
    inputs = [row for row in items if row.get("media_info", {}).get("type") in {"audio", "video"}]
    workers = max(1, min(len(inputs), local_asr_workers())) if transcription == "local" else 1

    def transcribe(row: dict[str, Any]) -> None:
        try:
            report = analyze_video(
                settings, row["media_path"], detail="transcript", max_frames=0,
                transcription=transcription, transcript_limit=0, asr_context=asr_context,
            )
            row.update(
                analysis_id=report["analysis_id"], analysis_report_path=report["report_path"],
                transcript_status=report["transcript_status"], transcript_count=report["transcript_total"],
                transcript_source=report.get("transcript_source"), audio_evidence=report.get("audio_evidence"),
                transcript_cache_hit=bool(report.get("cache_hit") or report.get("asr_cache_hit")),
            )
            if report.get("transcript_warning"):
                row["transcript_warning"] = report["transcript_warning"]
            if report.get("asr_term_review"):
                row["asr_term_review"] = report["asr_term_review"]
        except (ValueError, RuntimeError, OSError) as exc:
            row.update(transcript_status="unavailable", transcript_warning=str(exc))

    if workers > 1:
        with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="jianying-asr") as pool:
            list(pool.map(transcribe, inputs))
    else:
        for row in inputs:
            transcribe(row)

    frames: list[dict[str, Any]] = []
    for row in visual:
        source_id = row["source_id"]
        if source_id not in preview_ids:
            continue
        if row["media_info"]["type"] == "image":
            frames.append({"source_id": source_id, "path": row["media_path"], "time_ms": 0})
            continue
        try:
            visual_report = analyze_video(
                settings, row["media_path"], detail="efficient", max_frames=per_video,
                transcription="none", transcript_limit=0,
            )
            row["visual_analysis_id"] = visual_report["analysis_id"]
            frames.extend({"source_id": source_id, **frame} for frame in visual_report["frames"])
        except (ValueError, RuntimeError, OSError) as exc:
            row["preview_warning"] = str(exc)

    # Keep the full catalog locally. Only excerpts and path references enter the default response.
    catalog = directory / "batch.json"
    data = {"sources": items, "frames": frames}
    # All views of *this* analysis use the same validated rows. Re-open the
    # original reports at assembly time so an intervening edit is still caught.
    transcripts = {}

    def read(source):
        sid = source["source_id"]
        if sid not in transcripts:
            transcripts[sid] = _read_transcript(source)
        return transcripts[sid]

    onset_checks = []
    if episode_title:
        from .series_onsets import apply_onsets, question_onsets
        for row in inputs:
            if row.get("transcript_source") != "whisper:local":
                continue
            cues = read(row)
            changes = question_onsets(settings.ffmpeg_exe, row["media_path"], cues)
            if changes:
                apply_onsets(cues, changes)
                row["question_onsets"] = changes
                onset_checks.extend({"source_id": row["source_id"], **change} for change in changes)
        data["local_edit"] = {"title": episode_title, "include_jianying": policy["source_scope"] == "workflow"}
        data["source_policy"] = policy
    catalog.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    result: dict[str, Any] = {
        "success": any("media_info" in row for row in items),
        "batch_id": batch_id,
        "catalog_path": str(catalog),
        "source_counts": dict(Counter(item.get("media_info", {}).get("type", "error") for item in items)),
        "transcript_status_counts": dict(Counter(item["transcript_status"] for item in items if "transcript_status" in item)),
        "transcription_workers": workers,
        "transcript_cache_hits": sum(row.get("transcript_cache_hit", False) for row in inputs),
        "sources": [_source_summary(item) for item in items[:16]],
        "next_source_offset": 16 if len(items) > 16 else None,
        "dialogue_evidence": _overview(items, transcript_chars, read=read),
        "asr_term_review": [{"source_id": item["source_id"], **issue} for item in items
                            for issue in item.get("asr_term_review", [])][:24],
        "asr_term_review_total": sum(len(item.get("asr_term_review", [])) for item in items),
        "preview_frames": frames,
        **_write_batch_transcript(directory, items, read=read),
    }
    if episode_title:
        from .series_intake import prepare_episode
        # Keep the next production call ahead of the (potentially very long)
        # media inventory. Editorial alternatives remain available in the transcript.
        episode = prepare_episode(directory, data, read=read)
        episode["local_asr_context"] = asr_context
        if onset_checks:
            episode["question_onsets"] = onset_checks
        result = {"success": result["success"], "episode": episode, **result}
    if frames:
        from .production_graphics import write_contact_sheet

        sheet = directory / "preview.jpg"
        try:
            write_contact_sheet(
                [(Path(frame["path"]), f'{frame["source_id"]}  {frame["time_ms"] / 1000:.2f}s') for frame in frames],
                sheet,
            )
            result["preview_sheet_path"] = str(sheet)
        except (OSError, ValueError) as exc:
            result["preview_warning"] = str(exc)
    return result


def load_batch_catalog(settings: Settings, batch_id: str) -> dict:
    if not re.fullmatch(r"[0-9a-f]{32}", batch_id):
        raise ValueError("batch_id 格式无效")
    catalog = settings.work_root / "media_batches" / batch_id / "batch.json"
    return json.loads(catalog.read_text(encoding="utf-8"))


def export_media_batch_transcript(settings: Settings, batch_id: str) -> dict:
    rows = load_batch_catalog(settings, batch_id)["sources"]
    return {"batch_id": batch_id, **_write_batch_transcript(settings.work_root / "media_batches" / batch_id, rows, export_srt=True)}


def get_media_batch_context(
    settings: Settings,
    batch_id: str,
    *,
    query: str | None = None,
    source_id: str | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    offset: int = 0,
    limit: int = 20,
) -> dict[str, Any]:
    if type(offset) is not int or offset < 0 or type(limit) is not int or not 1 <= limit <= 60:
        raise ValueError("offset 必须非负，limit 必须是 1–60 的整数")
    if (start_ms is not None and start_ms < 0) or (end_ms is not None and end_ms < (start_ms or 0)):
        raise ValueError("时间范围无效")
    batch = load_batch_catalog(settings, batch_id)
    rows = batch["sources"]
    if source_id is not None:
        rows = [item for item in rows if item["source_id"] == source_id]
        if not rows:
            raise ValueError(f"批次中没有素材 {source_id}")
    if query is None and source_id is None and start_ms is None and end_ms is None:
        return {
            "batch_id": batch_id, "sources": [_source_summary(item) for item in rows[offset:offset + limit]],
            "next_offset": offset + limit if offset + limit < len(rows) else None,
        }

    terms = (query or "").casefold().split()
    matches = (
        {**_compact_evidence(row, cue, 300), "cue_number": index}
        for row in rows
        for index, cue in enumerate(_read_transcript(row), 1)
        if (start_ms is None or cue["end_ms"] >= start_ms)
        and (end_ms is None or cue["start_ms"] <= end_ms)
        and all(term in cue["text"].casefold() for term in terms)
    )
    page = list(islice(matches, offset, offset + limit + 1))
    matched_ids = {item["source_id"] for item in page[:limit]}
    result = {
        "batch_id": batch_id,
        "sources": rows if source_id is not None else [_source_summary(item) for item in rows if item["source_id"] in matched_ids],
        "dialogue_evidence": page[:limit],
        "next_offset": offset + limit if len(page) > limit else None,
    }
    if source_id is not None:
        result["preview_frames"] = [frame for frame in batch["frames"] if frame["source_id"] == source_id]
    return result
