"""Record the Windows primary monitor with a companion file of mouse-down events."""

import argparse
import ctypes
import json
import math
import re
import shutil
import subprocess
import sys
import tempfile
import time
from ctypes.wintypes import POINT
from pathlib import Path

from make_manifest import probe_video


def map_clicks(captured, log, width, height, duration_us):
    # gdigrab assigns wall-clock packet timestamps, which FFmpeg reports as the input start.
    start = re.search(r"Duration:[^\r\n]*?\bstart:\s*(\d+\.\d+)", log)
    if start is None:
        raise ValueError("FFmpeg 未报告录屏的开始时间，无法对齐鼠标记录")
    start_s = float(start[1])
    if start_s < 1_000_000_000:
        raise ValueError("FFmpeg 未提供可与点击记录对齐的墙钟时间")
    clicks = []
    for timestamp, x, y in captured:
        offset_us = round((timestamp - start_s) * 1_000_000)
        if 0 <= offset_us < duration_us:
            clicks.append({"time_s": offset_us / 1_000_000, "x": x / width, "y": y / height})
    return {"size": [width, height], "clicks": clicks}


def record_clicks(output, ffmpeg, ffprobe, fps, countdown, seconds):
    if sys.platform != "win32":
        raise ValueError("现场录制需要 Windows。已有录屏仍可用 make_manifest.py 生成清单")
    if output.suffix.lower() != ".mp4" or not output.parent.is_dir():
        raise ValueError("请选择已存在的目录，并使用 .mp4 文件名")
    sidecar = output.with_suffix(".clicks.json")
    if output.exists() or sidecar.exists():
        raise FileExistsError("录屏或点击记录已存在，请使用另一个文件名")
    if not shutil.which(ffmpeg) or not shutil.which(ffprobe):
        raise FileNotFoundError("请在 PATH 中提供 FFmpeg 和 ffprobe，或通过参数指定可执行文件")

    desktop = ctypes.windll.user32
    desktop.SetProcessDPIAware()
    width, height = (desktop.GetSystemMetrics(axis) // 2 * 2 for axis in (0, 1))
    if width <= 0 or height <= 0:
        raise ValueError("未找到可录制的交互式 Windows 主屏")
    mouse = POINT()
    buttons = (0x01, 0x02)  # Physical left and right buttons.
    captured = []
    print("即将录制主屏和鼠标点击。按 Ctrl+C 停止并保存。", flush=True)
    for remaining in range(countdown, 0, -1):
        print(remaining, flush=True)
        time.sleep(1)

    with tempfile.TemporaryDirectory(dir=output.parent, prefix=".click-zoom-") as scratch:
        folder = Path(scratch)
        video = folder / "capture.mp4"
        log_path = folder / "ffmpeg.log"
        duration_arg = ["-t", str(seconds)] if seconds is not None else []
        command = [ffmpeg, "-hide_banner", "-loglevel", "info", "-nostats", "-n",
                   "-f", "gdigrab", "-framerate", str(fps), "-draw_mouse", "1",
                   "-video_size", f"{width}x{height}", "-offset_x", "0", "-offset_y", "0", "-i", "desktop",
                   "-an", "-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p",
                   "-movflags", "+faststart", *duration_arg, str(video)]
        down = [bool(desktop.GetAsyncKeyState(button) & 0x8000) for button in buttons]
        with log_path.open("wb") as log, subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=log,
            creationflags=subprocess.CREATE_NEW_PROCESS_GROUP,
        ) as process:
            try:
                while process.poll() is None:
                    current = [bool(desktop.GetAsyncKeyState(button) & 0x8000) for button in buttons]
                    if any(active and not previous for active, previous in zip(current, down, strict=True)):
                        timestamp = time.time()
                        if desktop.GetPhysicalCursorPos(ctypes.byref(mouse)) and 0 <= mouse.x < width and 0 <= mouse.y < height:
                            captured.append((timestamp, mouse.x, mouse.y))
                    down = current
                    time.sleep(0.01)
            except KeyboardInterrupt:
                try:
                    process.stdin.write(b"q\n")
                    process.stdin.flush()
                except BrokenPipeError:
                    pass
            finally:
                try:
                    process.wait(timeout=20)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait()
                    raise ValueError("FFmpeg 未能及时结束并封装录屏") from None
        log = log_path.read_text(encoding="utf-8", errors="replace")
        if process.returncode:
            raise ValueError(f"FFmpeg 录屏失败：{log[-1600:].strip()}")
        video.rename(output)
        try:
            actual_width, actual_height, _, duration_us = probe_video(output, ffprobe)
            if (actual_width, actual_height) != (width, height):
                raise ValueError("录屏尺寸与点击记录使用的主屏尺寸不一致")
            events = map_clicks(captured, log, width, height, duration_us)
            event_file = folder / "clicks.json"
            event_file.write_text(json.dumps(events, ensure_ascii=False, indent=2), encoding="utf-8")
            event_file.rename(sidecar)
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            raise ValueError(f"录屏保存在 {output}，点击记录生成失败：{error}") from error
    return {"video": str(output), "events_path": str(sidecar), "click_count": len(events["clicks"])}


def main():
    parser = argparse.ArgumentParser(description="同时录制 Windows 主屏与鼠标点击位置")
    parser.add_argument("output", type=Path)
    parser.add_argument("--ffmpeg", default="ffmpeg")
    parser.add_argument("--ffprobe", default="ffprobe")
    parser.add_argument("--fps", type=int, default=30)
    parser.add_argument("--countdown", type=int, default=3)
    parser.add_argument("--seconds", type=float, help="最长录制时间，单位为秒")
    args = parser.parse_args()
    if not 1 <= args.fps <= 60 or args.countdown < 0 or (
        args.seconds is not None and (not math.isfinite(args.seconds) or args.seconds <= 0)
    ):
        parser.error("fps 须为 1 到 60，countdown 须非负，seconds 须为有限正数")
    try:
        result = record_clicks(args.output.resolve(), args.ffmpeg, args.ffprobe, args.fps, args.countdown, args.seconds)
        print(json.dumps(result, ensure_ascii=False))
    except KeyboardInterrupt:
        parser.exit(130, "录制已取消。\n")
    except subprocess.CalledProcessError as error:
        parser.exit(2, f"无法验证录屏：{error.stderr.strip()}\n")
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        parser.exit(2, f"{error}\n")


if __name__ == "__main__":
    main()
