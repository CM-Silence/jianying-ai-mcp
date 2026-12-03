"""Turn click timestamps and frame-relative positions into Jianying transform keyframes."""

import argparse
import json
import math
import subprocess
from fractions import Fraction
from pathlib import Path


PROPERTIES = ("uniform_scale", "position_x", "position_y")
FULL_FRAME = (1.0, 0.0, 0.0)


def probe_video(video, ffprobe):
    result = subprocess.run(
        [ffprobe, "-v", "error", "-select_streams", "v:0", "-show_streams", "-show_format",
         "-of", "json", str(video)],
        check=True, capture_output=True, text=True, encoding="utf-8", timeout=30,
    )
    report = json.loads(result.stdout)
    stream = next(iter(report.get("streams", [])), None)
    if stream is None:
        raise ValueError("录屏文件没有视频流")
    if any(row.get("rotation") for row in stream.get("side_data_list", [])) or stream.get("tags", {}).get("rotate") not in (None, "0"):
        raise ValueError("请先把带旋转标记的录屏转成方向正确的画面，再标记点击坐标")
    aspect = stream.get("sample_aspect_ratio")
    if aspect not in (None, "N/A", "0:1", "1:1"):
        raise ValueError("请先将录屏转换成方形像素，再标记点击坐标")
    duration = stream.get("duration")
    if duration in (None, "N/A"):
        duration = report.get("format", {}).get("duration")
    duration = float(duration) if duration else 0
    width, height = stream["width"], stream["height"]
    if width <= 0 or height <= 0 or not math.isfinite(duration) or duration <= 0:
        raise ValueError("无法读取录屏的尺寸或时长")
    rate_text = stream.get("avg_frame_rate", "0/1")
    rate = Fraction("0/1" if rate_text == "0/0" else rate_text)
    fps = min(120, max(1, round(rate))) if rate else 30
    return width, height, fps, round(duration * 1_000_000)


def _coordinate(value, label):
    if type(value) not in (float, int) or not 0 <= value <= 1:
        raise ValueError(f"{label} 必须是 0 到 1 之间的数字")
    return value


def make_manifest(video, events, name, *, ffprobe="ffprobe", start=0, end=None,
                  scale=1.5, hold=0.75, ramp=0.20, min_gap=1.15):
    if not name.strip():
        raise ValueError("草稿名称不能为空")
    values = (start, scale, hold, ramp, min_gap) if end is None else (start, end, scale, hold, ramp, min_gap)
    if not all(math.isfinite(value) for value in values):
        raise ValueError("时间及缩放参数必须是有限数字")
    if start < 0 or not 1 < scale <= 4 or hold < 0 or ramp <= 0 or min_gap < 0:
        raise ValueError("start、hold 和 min-gap 须非负，ramp 须为正，scale 须大于 1 且不超过 4")
    width, height, fps, duration_us = probe_video(video, ffprobe)
    video_seconds = duration_us / 1_000_000
    end = video_seconds if end is None else end
    if not 0 <= start < end <= video_seconds:
        raise ValueError("导出的源区间须位于录屏时长内")
    start_us = round(start * 1_000_000)
    end_us = round(end * 1_000_000)
    if not 0 <= start_us < end_us <= duration_us:
        raise ValueError("导出的源区间须位于录屏时长内")
    duration_us = end_us - start_us
    last_frame = math.ceil(duration_us * fps / 1_000_000) - 1
    clip_seconds = duration_us / 1_000_000
    ramp_frames = max(1, round(min(ramp, clip_seconds) * fps))
    hold_frames = round(min(hold, clip_seconds) * fps)
    gap_frames = max(2, math.ceil(min(min_gap, clip_seconds) * fps))
    if not isinstance(events, dict) or not isinstance(events.get("clicks"), list):
        raise ValueError("点击记录须包含 clicks 数组")
    if events.get("size") not in (None, [width, height]):
        raise ValueError("点击记录的画面尺寸和录屏不一致")

    clicks = []
    for number, event in enumerate(events["clicks"], 1):
        if not isinstance(event, dict) or type(event.get("selected", True)) is not bool:
            raise ValueError(f"第 {number} 条点击须为对象，selected 须为布尔值")
        if not event.get("selected", True):
            continue
        seconds = event.get("time_s")
        if type(seconds) not in (float, int) or not math.isfinite(seconds) or seconds < 0:
            raise ValueError(f"第 {number} 条点击的 time_s 必须是有限的非负秒数")
        x = _coordinate(event.get("x"), f"第 {number} 条点击的 x")
        y = _coordinate(event.get("y"), f"第 {number} 条点击的 y")
        if start <= seconds < end:
            time_us = round(seconds * 1_000_000)
            frame = min(last_frame, round((time_us - start_us) * fps / 1_000_000))
            clicks.append((frame, seconds, x, y))

    selected = []
    for click in sorted(clicks):
        if not selected or click[0] - selected[-1][0] >= gap_frames:
            selected.append(click)
    if not selected:
        raise ValueError("所选视频区间内没有可用的点击")

    frames = {0: FULL_FRAME}
    limit = scale - 1
    for index, (frame, _, x, y) in enumerate(selected):
        begin = max(0, frame - ramp_frames)
        stop = min(last_frame, frame + hold_frames + ramp_frames)
        if index:
            begin = max(begin, (selected[index - 1][0] + frame) // 2)
        if index + 1 < len(selected):
            next_frame = selected[index + 1][0]
            next_begin = max(next_frame - ramp_frames, (frame + next_frame) // 2)
            stop = min(stop, next_begin)
        focus = (scale, max(-limit, min(limit, (1 - 2 * x) * scale)),
                 max(-limit, min(limit, (2 * y - 1) * scale)))
        frames[begin] = FULL_FRAME
        frames[frame] = focus
        if stop > frame:
            frames[max(frame, stop - ramp_frames)] = focus
            frames[stop] = FULL_FRAME

    keyframes = [
        {"property": prop, "time": round(frame * 1_000_000 / fps), "value": round(value, 8)}
        for frame, values in sorted(frames.items())
        for prop, value in zip(PROPERTIES, values, strict=True)
    ]
    segment = {"source": str(video), "start": 0, "duration": duration_us,
               "source_start": start_us, "keyframes": keyframes}
    return {
        "draft": {"name": name, "width": width, "height": height, "fps": fps},
        "tracks": [{"type": "video", "name": "录屏变焦", "segments": [segment]}],
    }, {"selected_clicks": [item[1] for item in selected], "skipped_close_clicks": len(clicks) - len(selected)}


def main():
    parser = argparse.ArgumentParser(description="生成带原生变焦关键帧的剪映编辑清单")
    parser.add_argument("video", type=Path)
    parser.add_argument("events", type=Path)
    parser.add_argument("output", type=Path)
    parser.add_argument("--name", required=True, help="新草稿名称")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--start", type=float, default=0)
    parser.add_argument("--end", type=float)
    parser.add_argument("--scale", type=float, default=1.5)
    parser.add_argument("--hold", type=float, default=0.75)
    parser.add_argument("--ramp", type=float, default=0.20)
    parser.add_argument("--min-gap", type=float, default=1.15)
    args = parser.parse_args()
    try:
        video = args.video.resolve(strict=True)
        events = json.loads(args.events.read_text(encoding="utf-8-sig"))
        manifest, review = make_manifest(video, events, args.name, ffprobe=args.ffprobe,
                                         start=args.start, end=args.end, scale=args.scale,
                                         hold=args.hold, ramp=args.ramp, min_gap=args.min_gap)
        with args.output.open("x", encoding="utf-8") as stream:
            json.dump(manifest, stream, ensure_ascii=False, indent=2)
        print(json.dumps({"manifest_path": str(args.output.resolve()), **review}, ensure_ascii=False))
    except subprocess.CalledProcessError as error:
        parser.exit(2, f"无法读取录屏：{error.stderr.strip()}\n")
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
