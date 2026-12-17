from __future__ import annotations

import subprocess
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.export_review import (GRID, ExportReviewError, _alternating_report, _channel_levels,
                                           channel_warning, review_export)


ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "test_assets"


class ChannelReviewTests(unittest.TestCase):
    def test_lopsided_stereo_prompts_a_listen_without_discarding_a_real_channel(self):
        def levels(a, b, peak="-15"):
            return _channel_levels(f"RMS level dB: {a}\nPeak level dB: {peak}\n"
                                   f"RMS level dB: {b}\nPeak level dB: -3")
        marked = levels(-41, -21)
        self.assertEqual(marked["channel_review"]["rms_gap_db"], 20)
        self.assertEqual(marked["channel_review"]["louder"], "right")
        self.assertIsNone(marked["single_active_channel"])
        self.assertIn("保留原声道", channel_warning(marked))
        self.assertIsNone(channel_warning(levels(-18, -20)))
        self.assertNotIn("channel_review", levels(-18, -20))
        self.assertNotIn("channel_review", levels(-50, -65))
        self.assertEqual(levels("-inf", -20, "-inf")["single_active_channel"], "right")


class ExportReviewTests(unittest.TestCase):
    def setUp(self) -> None:
        settings = Settings.from_env()
        if settings.ffmpeg_exe is None or settings.ffprobe_exe is None:
            self.skipTest("本机没有 ffmpeg 或 ffprobe")
        build = ROOT / ".build"
        build.mkdir(exist_ok=True)
        temporary = self.enterContext(tempfile.TemporaryDirectory(dir=build))
        self.settings = replace(settings, work_root=Path(temporary))

    def test_one_sided_mix_flags_a_listen_even_if_a_loudness_reading_exists(self):
        path = self.settings.work_root / "one-sided.mp4"
        subprocess.run([
            str(self.settings.ffmpeg_exe), "-v", "error", "-nostdin",
            "-f", "lavfi", "-i", "color=blue:s=96x64:d=2:r=10",
            "-f", "lavfi", "-i", "sine=f=500:d=2", "-af", "pan=stereo|c0=0*c0|c1=c0",
            "-c:v", "mpeg4", "-c:a", "aac", str(path),
        ], check=True, capture_output=True, timeout=20)
        report = review_export(self.settings, str(path), max_frames=0)
        self.assertTrue(report["review_required"])
        self.assertEqual(report["audio"]["single_active_channel"], "right")
        self.assertIsNotNone(report["audio"]["integrated_lufs"])
        self.assertIn("右声道", report["warnings"][0])

    def test_video_range_audio_metrics_and_local_frame_paths(self) -> None:
        path = ASSETS / "compat_test_video.mp4"
        modified = path.stat().st_mtime_ns
        result = review_export(self.settings, str(path), start="1s", end="3s", max_frames=4, target_loudness=-14)

        self.assertTrue(result["success"])
        self.assertEqual(result["alternating_segments"], [])
        self.assertEqual(result["alternating_detection"]["frames_checked"], result["green_detection"]["frames_checked"])
        self.assertEqual(result["range"], {"start_ms": 1000, "end_ms": 3000})
        self.assertEqual(result["black_segments"], [])
        frame_times = [frame["time_ms"] for frame in result["frames"]]
        self.assertEqual(frame_times[0], 1000)
        self.assertTrue(2950 <= frame_times[-1] < 3000)
        self.assertEqual(len(frame_times), 4)
        for i in (1, 2):
            self.assertAlmostEqual(frame_times[i], 1000 + i * (frame_times[-1] - 1000) / 3, delta=35)
        for sample in result["frames"]:
            frame = Path(sample["path"])
            self.assertTrue(frame.is_relative_to(self.settings.work_root / "export_reviews"))
            self.assertGreater(frame.stat().st_size, 0)

        audio = result["audio"]
        self.assertTrue(audio["has_audio"])
        self.assertAlmostEqual(audio["integrated_lufs"], -21.8, delta=1)
        self.assertAlmostEqual(audio["true_peak_dbtp"], -17.6, delta=1)
        self.assertAlmostEqual(audio["difference_from_target_lu"], audio["integrated_lufs"] + 14, places=1)
        self.assertEqual(path.stat().st_mtime_ns, modified)

    def test_continuous_alternation_is_distinct_from_cuts_pans_and_one_bad_frame(self):
        grid = self.settings.work_root / "motion.bin"
        def analyse(colors):
            grid.write_bytes(b"".join(bytes(color)*GRID**2 for color in colors))
            return _alternating_report(grid, [i*.04 for i in range(len(colors))], 11, 11+.04*len(colors))
        a, b = (126, 67, 39), (66, 95, 161)
        self.assertEqual(analyse([a]*6+[b]*8+[a, b, a]+[b]*8)[0], [])
        self.assertEqual(analyse([(v, 60, 90) for v in range(0, 255, 30)])[0], [])
        changes, scan = analyse([a]*5+[a, b]*6)
        self.assertEqual((changes[0]["start_ms"], changes[0]["end_ms"], scan["frames_checked"]),
                         (11200, 11680, 17))
        with self.assertRaises(ExportReviewError):
            _alternating_report(grid, [0.0], 0.0, .5)

    def test_one_moving_panel_is_not_diluted_by_static_picture_or_counted_multiple_times(self):
        grid = self.settings.work_root / "split.bin"
        for lanes, expected in (([1], ["middle"]), ([0], ["top"]), ([2], ["bottom"]),
                                ([0, 1, 2], ["full", "top", "middle", "bottom"])):
            pixels = [bytes([85+(40 if i%2 and j in lanes else 0)])*GRID**2
                      for i in range(8) for j in range(3)]
            grid.write_bytes(b"".join(pixels))
            segments, meta = _alternating_report(grid, [i/25 for i in range(8)], 5, 5.32)
            self.assertEqual(len(segments), 1)
            self.assertEqual(segments[0]["regions"], expected)
            self.assertEqual((segments[0]["start_ms"], segments[0]["end_ms"]), (5000, 5320))
            self.assertEqual(meta["frames_checked"], 8)

    def test_black_segments_include_end_after_thumbnail_cap_without_audio(self) -> None:
        path = self.settings.work_root / "silent black and blue.mp4"
        command = [str(self.settings.ffmpeg_exe), "-hide_banner", "-loglevel", "error"]
        for color, duration in [("black", 1), ("blue", 2), ("black", 1)]:
            command.extend(["-f", "lavfi", "-i", f"color={color}:s=128x96:r=30:d={duration}"])
        subprocess.run([
            *command, "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0", "-an", "-c:v", "mpeg4", str(path),
        ], check=True, capture_output=True, timeout=30)

        report = review_export(self.settings, str(path), start=0.4, end=3.8, max_frames=1)
        self.assertEqual(len(report["frames"]), 1)
        lead, tail = report["black_segments"]
        self.assertEqual(lead, {"start_ms": 400, "end_ms": 1000, "duration_ms": 600})
        self.assertEqual(tail["start_ms"], 3000)
        self.assertLessEqual(abs(tail["end_ms"] - 3800), 34)
        self.assertFalse(report["audio"]["has_audio"])
        self.assertIsNone(report["audio"]["integrated_lufs"])
        self.assertIsNone(report["audio"]["true_peak_dbtp"])

    def test_188_second_export_includes_both_closing_pages_and_last_frame(self):
        from PIL import Image
        path = self.settings.work_root / "two-pages.mp4"
        args = [str(self.settings.ffmpeg_exe), "-v", "error", "-nostdin"]
        for color, length in [("black", 180), ("red", 4), ("blue", 4)]:
            args.extend(["-f", "lavfi", "-i", f"color={color}:s=64x48:r=5:d={length}"])
        subprocess.run([*args, "-filter_complex", "[0:v][1:v][2:v]concat=n=3:v=1:a=0", "-c:v", "mpeg4", str(path)], check=True)
        frames = review_export(self.settings, str(path), max_frames=12, focus_times=[182, 186])["frames"]
        lookup = {s["time_ms"]: s["path"] for s in frames}
        self.assertEqual((len(frames), min(lookup), max(lookup)), (12, 0, 187800))
        for ms, channel in [(182000, 0), (186000, 2)]:
            with Image.open(lookup[ms]) as image:
                self.assertGreater(image.getpixel((30, 20))[channel], 240)

    def test_invalid_range_and_non_video_fail_before_output(self) -> None:
        video = ASSETS / "compat_test_video.mp4"
        for kwargs in [{"start": 4, "end": 3}, {"end": float("nan")}, {"end": 9}, {"max_frames": 31}]:
            with self.subTest(kwargs=kwargs), self.assertRaises(ExportReviewError):
                review_export(self.settings, str(video), **kwargs)
        with self.assertRaisesRegex(ExportReviewError, "视频文件"):
            review_export(self.settings, str(ASSETS / "compat_test_image.png"))
        self.assertFalse((self.settings.work_root / "export_reviews").exists())
