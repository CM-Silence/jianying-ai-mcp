from __future__ import annotations

import math
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any

import numpy as np

from .config import Settings
from .media_info import parse_media_info
from .video_observer import _parse_time


MAX_REVIEW_SECONDS = 600
MAX_REVIEW_FRAMES = 30
BLACK_FILTER = "blackdetect=d=0.2:pix_th=0.1:pic_th=0.98"
# Measure decoded pixels on every frame, independently of the retained JPEG samples.
GREEN_SIMILARITY = 0.20
GREEN_PERCENT = 85
GREEN_GRID = f"scale=32:32:flags=neighbor,format=rgba,colorkey=0x00ff00:{GREEN_SIMILARITY}:0,alphaextract,blackframe=amount=0:threshold=1"
GRID = 24
NUMBER = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][-+]?\d+)?"
GREEN_FRAME = re.compile(rf"\[Parsed_blackframe_\d+ @ [^\]]+\]\s+frame:\d+\s+pblack:(\d+)\s+pts:-?\d+\s+t:({NUMBER})")
BLACK_PATTERN = re.compile(rf"black_start:({NUMBER})\s+black_end:({NUMBER})")
FRAME_PATTERN = re.compile(rf"^\[Parsed_showinfo_\d+ @ [^\r\n]+?\]\s+n:\s*\d+\s+pts:\s*-?\d+\s+pts_time:({NUMBER})", re.M)
LOUDNESS_PATTERN = re.compile(rf"^\s*I:\s*({NUMBER})\s+LUFS", re.M)
PEAK_PATTERN = re.compile(rf"^\s*Peak:\s*({NUMBER})\s+dB(?:FS|TP)", re.M)
CHANNEL_PATTERN = re.compile(rf"(Peak|RMS) level dB:\s*({NUMBER}|-inf)", re.I)


class ExportReviewError(ValueError):
    pass


def _run_ffmpeg(command: list[str], output: list[str], label: str) -> str:
    try:
        result = subprocess.run(
            [*command, *output], stdin=subprocess.DEVNULL, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=180,
        )
    except subprocess.TimeoutExpired as exc:
        raise ExportReviewError(f"{label}超时。请缩短检查区间。") from exc
    if result.returncode:
        detail = (result.stderr or result.stdout).strip()[-1200:]
        raise ExportReviewError(f"{label}失败。{detail}")
    return result.stderr


def _channel_levels(log: str) -> dict[str, Any]:
    """A stereo imbalance warrants listening. Only an empty mic may trigger automatic centering."""
    levels = {"peak": [], "rms": []}
    for kind, value in CHANNEL_PATTERN.findall(log):
        level = float(value)
        levels[kind.lower()].append(round(level, 2) if math.isfinite(level) else None)
    active = None
    review = {}
    if len(levels["rms"]) == len(levels["peak"]) == 2:
        left, right = [-math.inf if v is None else v for v in levels["rms"]]
        quiet = 0 if left < right else 1
        peak = levels["peak"][quiet]
        if (min(left, right) < -65 and max(left, right) > -45 and abs(left - right) > 30
                and (peak is None or peak < -55)):
            active = "right" if quiet == 0 else "left"
        elif math.isfinite(left + right) and max(left, right) > -45 and abs(left - right) >= 12:
            review["channel_review"] = {"rms_gap_db": round(abs(left-right), 2),
                                        "louder": "right" if quiet == 0 else "left",
                                        "listen": "左右声道平均电平差较大，戴耳机复听人声位置和立体声设计"}
    return {"channel_rms_dbfs": levels["rms"], "channel_peak_dbfs": levels["peak"],
            "single_active_channel": active, **review}


def channel_warning(audio: dict[str, Any]) -> str | None:
    """Do not claim a loudness pass fixes missing or badly panned speech."""
    if active := audio.get("single_active_channel"):
        side = "右" if active == "right" else "左"
        return (f"这段只有{side}声道有明显声音。如为单麦口播，请核对草稿中的原声居中后重导。"
                "单独调响度无法修复偏声。")
    if issue := audio.get("channel_review"):
        return (f"这段左右声道电平相差 {issue['rms_gap_db']} dB，复听对白位置。"
                "两侧可能都有有效内容，保留原声道。")
    return None


def _audio_review(command: list[str], has_audio: bool, target: float | None) -> dict[str, Any]:
    integrated = peak = None
    log = ""
    if has_audio:
        log = _run_ffmpeg(command, [
            "-map", "0:a:0", "-af", "astats=measure_perchannel=RMS_level+Peak_level:measure_overall=none,"
            "ebur128=peak=true:framelog=verbose", "-f", "null", "-",
        ], "检测响度")
        loudness_match = LOUDNESS_PATTERN.search(log)
        peak_match = PEAK_PATTERN.search(log)
        # EBU R128's -70 LUFS absolute gate is also the sum-up value for no gated blocks.
        if loudness_match and float(loudness_match[1]) > -70:
            integrated = float(loudness_match[1])
        if peak_match:
            peak = float(peak_match[1])
    return {
        "has_audio": has_audio,
        **_channel_levels(log),
        "integrated_lufs": integrated,
        "true_peak_dbtp": peak,
        "target_loudness_lufs": target,
        "difference_from_target_lu": round(integrated - target, 1) if integrated is not None and target is not None else None,
    }


def dialogue_levels(settings: Settings, source: str, start: float, end: float) -> dict:
    """Measure the exact selected dialogue range before mixing music or effects."""
    if not settings.ffmpeg_exe or end <= start:
        raise ExportReviewError("检查原声需要 FFmpeg 和正时长的选段")
    return _audio_review([
        str(settings.ffmpeg_exe), "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info",
        "-protocol_whitelist", "file", "-ss", f"{start:.9f}", "-t", f"{end-start:.9f}", "-i", source,
    ], True, None)


def _green_report(log: str, start: float, end: float, fps: float | None) -> tuple[list[dict], dict]:
    segments = []
    suspect = total = 0
    first = None
    last = start
    for percent, timestamp in GREEN_FRAME.findall(log):
        total += 1
        last = min(end, start + max(0.0, float(timestamp)))
        if int(percent) >= GREEN_PERCENT:
            suspect += 1
            if first is None:
                first = last
        elif first is not None:
            segments.append({"start_ms": round(first * 1000), "end_ms": round(last * 1000)})
            first = None
    if first is not None:
        finish = min(end, last + 1 / fps) if fps else end
        segments.append({"start_ms": round(first * 1000), "end_ms": round(finish * 1000)})
    return segments, {"frames_checked": total, "suspect_frames": suspect,
                      "fraction": round(suspect / total, 6) if total else 0,
                      "minimum_green_percent": GREEN_PERCENT}


def _alternating_report(grid: Path, times: list[float], start: float, end: float) -> tuple[list[dict], dict]:
    """Find sustained A/B/A/B position or colour changes. A single cut is never enough."""
    size = GRID*GRID*3
    if grid.stat().st_size != len(times)*size:
        raise ExportReviewError("交替画面检测帧数与视频流时间戳不符")
    # The rest of the canvas can look stable while one split oscillates every other frame.
    regions = ("full", "top", "middle", "bottom")
    thresholds = (16, 24, 24, 24)
    runs = [0]*len(regions)
    peaks = [0.]*len(regions)
    hits = []
    previous = older = None
    with grid.open("rb") as fp:
        for i in range(len(times)+1):
            current = np.frombuffer(fp.read(size), dtype=np.uint8).astype(np.int16) if i < len(times) else None
            if older is not None and current is not None:
                one = np.abs(current-previous).reshape(3, -1).mean(axis=1)
                two = np.abs(current-older).reshape(3, -1).mean(axis=1)
                adjacent, alternate = (one.mean(), *one), (two.mean(), *two)
            else:
                adjacent = alternate = (0.,)*len(regions)
            for j, name in enumerate(regions):
                if adjacent[j] >= thresholds[j] and adjacent[j] >= 3*alternate[j]:
                    runs[j] += 1
                    peaks[j] = max(peaks[j], adjacent[j])
                else:
                    if runs[j] >= 4:
                        hits.append((i-runs[j]-2, i, name, float(peaks[j])))
                    runs[j], peaks[j] = 0, 0.
            older, previous = previous, current

    # Overlapping reports describe one playback hazard. Keep the affected areas on that interval.
    merged = []
    for a, b, name, peak in sorted(hits):
        if merged and a < merged[-1][1]:
            row = merged[-1]
            row[1] = max(b, row[1])
            row[2].add(name)
            row[3] = max(peak, row[3])
        else:
            merged.append([a, b, {name}, peak])
    segments = []
    for a, b, areas, peak in merged:
        left = max(start, start+times[a])
        right = min(end, start+times[b]) if b < len(times) else end
        segments.append({"start_ms": round(left*1000), "end_ms": round(right*1000),
                         "frames": b-a, "peak_mean_difference": round(peak, 2),
                         "regions": [name for name in regions if name in areas]})
    return segments, {"frames_checked": len(times), "minimum_run_frames": 6, "grid": [GRID, GRID],
                      "minimum_mean_difference": dict(zip(regions, thresholds)), "ratio": 3}


def review_export(
    settings: Settings,
    media_path: str,
    *,
    start: str | float | int | None = None,
    end: str | float | int | None = None,
    max_frames: int = 12,
    focus_times: list[float] | None = None,
    target_loudness: float | None = None,
) -> dict[str, Any]:
    """Measure a local finished video's picture and audio, without changing the file."""
    if type(max_frames) is not int or not 0 <= max_frames <= MAX_REVIEW_FRAMES:
        raise ExportReviewError(f"max_frames 必须是 0 到 {MAX_REVIEW_FRAMES} 之间的整数")
    if target_loudness is not None and not math.isfinite(target_loudness):
        raise ExportReviewError("target_loudness 必须是有限数值")

    metadata = parse_media_info(settings, media_path)
    info = metadata["media_info"]
    duration = info["duration"]
    if info["type"] != "video" or duration is None or duration <= 0:
        raise ExportReviewError("请提供有可读时长的视频文件")
    from_s = _parse_time(start) if start is not None else 0.0
    to_s = _parse_time(end) if end is not None else duration
    if not (math.isfinite(from_s) and math.isfinite(to_s) and 0 <= from_s < to_s <= duration):
        raise ExportReviewError("检查范围须位于视频内，且结束时间晚于起始时间")
    length = to_s - from_s
    focus_times = focus_times or []
    if any(type(t) not in (int, float) or not from_s <= t < to_s for t in focus_times):
        raise ExportReviewError("focus_times 须为检查区间内的成片秒数")
    if length > MAX_REVIEW_SECONDS:
        raise ExportReviewError(f"单次最多检查 {MAX_REVIEW_SECONDS} 秒。请给出较短的 start 和 end。")

    ffmpeg = settings.ffmpeg_exe
    if ffmpeg is None or not ffmpeg.is_file():
        raise ExportReviewError("未找到 ffmpeg。请设置 JIANYING_FFMPEG 或将 ffmpeg 加入 PATH。")
    command = [
        str(ffmpeg), "-hide_banner", "-nostdin", "-nostats", "-loglevel", "info",
        "-protocol_whitelist", "file", "-threads", "2", "-filter_threads", "2",
        "-ss", f"{from_s:.9f}", "-t", f"{length:.9f}", "-i", metadata["media_path"],
    ]
    root = (settings.work_root / "export_reviews").resolve()
    root.mkdir(parents=True, exist_ok=True)
    review_dir = Path(tempfile.mkdtemp(prefix="review-", dir=root))
    try:
        graph = (f"[0:V:0]split=3[image][green][motion];[green]{GREEN_GRID},nullsink;"
                 f"[image]{BLACK_FILTER},nullsink;[motion]scale={GRID}:{GRID}:flags=area,format=rgb24[review]")
        with tempfile.TemporaryDirectory(dir=review_dir) as scratch:
            grid = Path(scratch) / "motion.rgb"
            log = _run_ffmpeg(command, ["-filter_complex_threads", "2", "-filter_complex", graph,
                                        "-map", "[review]", "-fps_mode", "passthrough", "-threads", "1",
                                        "-f", "rawvideo", str(grid)], "检测画面")
            times = [float(t) for _, t in GREEN_FRAME.findall(log)]
            alternating, motion_scan = _alternating_report(grid, times, from_s, to_s)
        green_segments, green_detection = _green_report(log, from_s, to_s, info.get("frame_rate"))
        if not green_detection["frames_checked"] and from_s < (info.get("video_duration") or duration) - 1 / (info.get("frame_rate") or 1):
            raise ExportReviewError("未能读取区间内的逐帧颜色检测结果")

        def absolute_ms(timestamp: str) -> int:
            return round((from_s + min(length, max(0.0, float(timestamp)))) * 1000)

        frame_log = ""
        if times and max_frames:
            indices = {0, len(times)-1} if max_frames >= 2 else {0}
            def nearest(target):
                return min(range(len(times)), key=lambda i: abs(times[i] - target))
            indices.update(nearest(t - from_s) for t in focus_times)
            if len(indices) > max_frames:
                raise ExportReviewError("max_frames 不足以覆盖首尾和指定的片尾页，请增加抽帧数")
            slots = min(max_frames, len(times)) - len(indices)
            for step in range(1, slots + 1):
                indices.add(nearest(times[0] + (times[-1] - times[0]) * step / (slots + 1)))
            while len(indices) < min(max_frames, len(times)):
                a, b = max(zip(sorted(indices), sorted(indices)[1:]), key=lambda pair: pair[1] - pair[0])
                indices.add((a + b) // 2)
            select = "+".join(f"eq(n,{i})" for i in sorted(indices))
            filters = f"select='{select}',scale='min(512,iw)':'min(512,ih)':force_original_aspect_ratio=decrease,showinfo=checksum=0"
            frame_log = _run_ffmpeg(command, ["-map", "0:V:0", "-vf", filters, "-fps_mode", "vfr", "-q:v", "3",
                                             "-f", "image2", str(review_dir / "frame-%03d.jpg")], "抽取审片帧")
        elif focus_times:
            raise ExportReviewError("指定的目检时刻缺少可输出的画面或帧预算")
        frame_files = sorted(review_dir.glob("frame-*.jpg"))
        frame_times = FRAME_PATTERN.findall(frame_log)
        if len(frame_files) != len(frame_times):
            raise ExportReviewError("预览帧数量与报告的时间戳不一致")
        frames = [{"time_ms": absolute_ms(t), "path": str(p)} for t, p in zip(frame_times, frame_files)]
        black_segments = []
        for first, last in BLACK_PATTERN.findall(log):
            first_ms, last_ms = absolute_ms(first), absolute_ms(last)
            if last_ms > first_ms:
                black_segments.append({"start_ms": first_ms, "end_ms": last_ms, "duration_ms": last_ms - first_ms})
        audio = _audio_review(command, info["has_audio"], target_loudness)
    except BaseException:
        shutil.rmtree(review_dir, ignore_errors=True)
        raise

    warnings = []
    if alternating:
        warnings.append("检测到持续隔帧跳动，请勿播放或交付，检查位置关键帧后重新导出。")
    if warning := channel_warning(audio):
        warnings.append(warning)
    return {
        **metadata,
        "range": {"start_ms": round(from_s * 1000), "end_ms": round(to_s * 1000)},
        "frames": frames,
        "black_segments": black_segments,
        "green_segments": green_segments,
        "green_detection": green_detection,
        "alternating_segments": alternating,
        "alternating_detection": motion_scan,
        **({"review_required": True, "warnings": warnings} if warnings else {}),
        "black_detection": {"minimum_duration_ms": 200, "pixel_threshold": 0.1, "frame_threshold": 0.98},
        "audio": audio,
        "review_dir": str(review_dir),
        "limitations": [
            "仅检查已导出文件的首个视频流和首个音频流。",
            "alternating_segments 检查持续的隔帧重复。短闪光、局部小范围变化和其他频率可能漏检。",
            "抽帧供人工或视觉模型核对。黑场可能是有意的转场，时间按检测到的帧计算。",
            "green_segments 列出画面大面积接近纯绿的时段。可用工程预览辨认有意的绿底，deliver_video_edit 会自动核对。",
            "响度结果取决于选定区间。片段太短或没有有效响度时，综合响度为空。",
            "此检查无法核实剪映中的草稿效果、字幕内容或音画同步。",
        ],
    }
