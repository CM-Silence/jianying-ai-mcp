import asyncio
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from unittest import TestCase, skipUnless
from unittest.mock import AsyncMock, patch

from jianying_ai_mcp.ai_video import produce_ai_video
from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.media_info import parse_media_info
from jianying_ai_mcp.server import mcp, production_server


class AiVideoContractTest(TestCase):
    def test_both_profiles_need_only_ordered_clips(self):
        for server in (mcp, production_server()):
            tool = server._tool_manager.get_tool("produce_ai_video")
            self.assertIsNotNone(tool.output_schema)
            schema = tool.parameters
            self.assertEqual(schema["required"], ["clips"])
            self.assertEqual(set(schema["properties"]), {"clips", "name", "workspace", "transitions", "delivery"})
            self.assertEqual(schema["properties"]["delivery"]["default"], "draft")
            join = schema["$defs"]["ClipTransition"]
            self.assertFalse(join["additionalProperties"])
            self.assertEqual(join["properties"]["name"]["enum"], ["叠化", "闪黑"])

    @patch("jianying_ai_mcp.ai_video.absolute_file", side_effect=AssertionError)
    def test_invalid_joins_fail_before_reading_or_writing_files(self, _file):
        first = {"after": 1, "name": "叠化"}
        invalid = [[first, first], [{**first, "extra": 1}], [{**first, "name": "未知"}],
                   *[[{**first, "after": value}] for value in (0, 2, -1, 1.5, True, "1")],
                   *[[{**first, "duration_s": value}] for value in (0, -1, .01, 2, "0.5", True, float("nan"))]]
        for joins in invalid:
            with self.subTest(joins=joins), self.assertRaises(ValueError):
                produce_ai_video(None, ["a", "b"], transitions=joins)

    def test_local_files_only(self):
        for clips in ([], ["relative.mp4"], ["https://example.com/video.mp4"], [str(Path.cwd())]):
            with self.subTest(clips=clips), self.assertRaises(ValueError):
                produce_ai_video(None, clips)
        with self.assertRaisesRegex(ValueError, "delivery"):
            produce_ai_video(None, ["a"], delivery="publish")
        with self.assertRaisesRegex(ValueError, "绝对路径"):
            produce_ai_video(None, ["a"], workspace="relative")


@skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "需要 FFmpeg 和 ffprobe")
class AiVideoDraftTest(TestCase):
    @classmethod
    def setUpClass(cls):
        root = Path(cls.enterClassContext(TemporaryDirectory())).resolve()
        cls.settings = Settings(root / "drafts", root / "work", None,
                                Path(shutil.which("ffmpeg")), Path(shutil.which("ffprobe")))
        cls.a, cls.b = str(root / "乙 有声.mp4"), str(root / "甲 静音.mp4")
        for path, video, audio in (
            (cls.a, "red:s=96x64:r=24:d=0.75", ["-f", "lavfi", "-i", "sine=duration=0.75"]),
            (cls.b, "blue:s=64x96:r=30:d=0.5", []),
        ):
            subprocess.run([str(cls.settings.ffmpeg_exe), "-v", "error", "-nostdin", "-f", "lavfi",
                            "-i", "color=" + video, *audio, "-c:v", "libx264", path], check=True, timeout=20)

    def read(self, result):
        return json.loads(Path(result["draft_path"], "draft_content.json").read_text(encoding="utf-8"))

    @patch("jianying_ai_mcp.ai_video.export_or_handoff", side_effect=AssertionError)
    def test_hard_cuts_preserve_repeated_clips_source_audio_and_timing(self, _export):
        result = produce_ai_video(self.settings, [self.a, self.b, self.a], name="测试顺序")
        self.assertEqual(result["status"], "draft")
        self.assertNotIn("transition_dir", result)
        self.assertEqual(Path(result["draft_path"]).parent, self.settings.draft_root)
        self.assertEqual(result["canvas"], {"width": 96, "height": 64, "fps": 24})
        self.assertEqual([clip["has_audio"] for clip in result["clips"]], [True, False, True])
        content = self.read(result)
        self.assertEqual(content["duration"], 2_000_000)
        self.assertFalse(content["materials"]["transitions"])
        materials = {row["id"]: Path(row["path"]) for row in content["materials"]["videos"]}
        track, = content["tracks"]
        segments = track["segments"]
        self.assertEqual([materials[s["material_id"]] for s in segments], list(map(Path, [self.a, self.b, self.a])))
        self.assertEqual([s["target_timerange"]["start"] for s in segments], [0, 750000, 1250000])
        self.assertTrue(all(s["volume"] == 1 and s["source_timerange"]["start"] == 0 for s in segments))
        with self.assertRaises(FileExistsError):
            produce_ai_video(self.settings, [self.b, self.a], name="测试顺序",
                             transitions=[{"after": 1, "name": "叠化"}])
        self.assertFalse((self.settings.work_root / "production/ai-video").exists())
        self.assertEqual(self.read(result), content)

    def test_mcp_selective_transitions_are_silent_editable_overlays(self):
        tool = production_server()._tool_manager.get_tool("produce_ai_video")
        workspace = self.settings.work_root.parent / "独立目录"
        args = {"clips": [self.a, self.b, self.a, self.b], "workspace": str(workspace),
                "transitions": [{"after": 3, "name": "闪黑", "duration_s": .25}, {"after": 2, "name": "叠化"}]}
        with patch.object(Settings, "from_env", return_value=self.settings):
            result = asyncio.run(tool.run(args, context=AsyncMock()))
        self.assertEqual(Path(result["draft_path"]).parent, workspace / "drafts")
        self.assertTrue((workspace / "work").is_dir())
        content = self.read(result)
        self.assertEqual(content["duration"], 2_500_000)
        main, effects = content["tracks"]
        self.assertEqual(len(main["segments"]), 4)
        self.assertTrue(all(s["volume"] == 1 for s in main["segments"]))
        self.assertFalse(content["materials"]["transitions"])
        self.assertEqual([s["target_timerange"] for s in effects["segments"]],
                         [{"start": 1050000, "duration": 400000}, {"start": 1875000, "duration": 250000}])
        materials = {v["id"]: v["path"] for v in content["materials"]["videos"]}
        colors = []
        for segment in effects["segments"]:
            path = materials[segment["material_id"]]
            self.assertEqual(Path(path).parent, Path(result["transition_dir"]))
            self.assertFalse(parse_media_info(self.settings, path)["media_info"]["has_audio"])
            self.assertEqual(segment["volume"], 0)
            rgb = subprocess.check_output([str(self.settings.ffmpeg_exe), "-nostdin", "-v", "error", "-i", path,
                                           "-vf", "crop=8:8,scale=1:1", "-f", "rawvideo", "-pix_fmt", "rgb24", "-"],
                                          timeout=20)
            colors.append([tuple(rgb[i:i+3]) for i in range(0, len(rgb), 3)])
        dissolve, dip = colors
        self.assertGreater(dissolve[0][2], 230)
        self.assertGreater(dissolve[-1][0], 230)
        self.assertTrue(any(r > 85 and b > 85 for r, _, b in dissolve))
        self.assertGreater(dip[0][0], 230)
        self.assertLess(max(dip[len(dip)//2]), 65)
        self.assertGreater(dip[-1][2], 230)

    def test_too_long_for_either_neighbor_or_non_video_never_publishes(self):
        name = "不应发布"
        for clips in ([self.a, self.b], [self.b, self.a]):
            with self.assertRaisesRegex(ValueError, "较短片段"):
                produce_ai_video(self.settings, clips, name=name,
                                 transitions=[{"after": 1, "name": "闪黑", "duration_s": .6}])
        image = Path(self.a).with_suffix(".ppm")
        image.write_bytes(b"P6\n1 1\n255\n\x00\x00\x00")
        with self.assertRaisesRegex(ValueError, "有效画面"):
            produce_ai_video(self.settings, [str(image)], name=name)
        self.assertFalse((self.settings.draft_root / name).exists())

    def test_missing_engine_keeps_the_editable_draft(self):
        result = produce_ai_video(self.settings, [self.a, self.b], delivery="mp4")
        self.assertFalse(result["success"])
        self.assertEqual(result["status"], "manual_export_required")
        self.assertIn(result["draft_name"], result["user_message"])
        self.assertEqual(len(self.read(result)["tracks"][0]["segments"]), 2)

    @patch("jianying_ai_mcp.ai_video.export_or_handoff")
    def test_headless_mp4_checks_for_required_audio(self, export):
        export.return_value = {"success": True, "output_path": "render.mp4", "media_info": {"has_audio": False}}
        failed = produce_ai_video(self.settings, [self.b, self.a], delivery="mp4")
        self.assertFalse(failed["success"])
        self.assertEqual(failed["status"], "audio_review_required")
        export.assert_called_once_with(self.settings, failed["draft_name"], headless_only=True,
                                       resolution="original", framerate=30)
        rendered = produce_ai_video(self.settings, [self.b, self.b], delivery="mp4")
        self.assertEqual((rendered["success"], rendered["status"], rendered["mp4_path"]),
                         (True, "exported", "render.mp4"))
