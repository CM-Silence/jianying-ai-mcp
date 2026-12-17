import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from jianying_ai_mcp.desktop_export import export_or_handoff
from jianying_ai_mcp.production_graphics import create_output_folder
from jianying_ai_mcp.series_review import _dialogue, prepare_export


def page(text, start, length):
    return {"text": text, "target_range_us": {"start": start, "duration": length}}


def read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


class ReviewHandoff(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.settings = SimpleNamespace(work_root=root / "work", draft_root=root / "drafts")
        self.job = create_output_folder(self.settings, "series")
        self.draft = self.settings.draft_root / ("口播-" + self.job.name)
        self.draft.mkdir(parents=True)
        self.manifest = self.draft / "draft_content.json"
        self.manifest.write_bytes(b"{}")
        self.out = str(root / "render.mp4")
        self.native = self.enterContext(patch("jianying_ai_mcp.desktop_export.export_desktop_mp4",
                                             side_effect=lambda *_: {"success": True, "output_path": self.out}))
        self.lock = {"timeline": [{"frames": [0, 60], "scene": 1, "first": 3, "last": 3,
                                   "page_onsets": [{"cue": 3, "source_ms": [3110]}]},
                                  {"frames": [60, 180], "scene": 2}],
                     "checks": {"listen": [{"at": 2.0}], "scene_review": {"watch": [
                         {"start_s": 2., "end_s": 4.9, "sounds": [{"at_s": 2.8}],
                          "edge_watch": {"loss": {"program_s": 3.68}}}]}}}
        self.receipt = {"draft_path": str(self.draft), "caption_readback": [
            page("去上班", 166666, 800000), page("怎么走", 966666, 933334), page("可以坐公交", 2200000, 3500000)]}

    def test_parameters_come_from_actual_draft_and_export_without_discovery(self):
        info = prepare_export(self.job, self.lock, self.receipt)
        args = read(info["export_args_path"])
        self.assertEqual(info["export_args"], args)
        result = export_or_handoff(self.settings, **args)
        self.native.assert_called_once_with(self.settings, self.draft.name)
        self.assertTrue(result["review_required"])
        frames = read(result["review_args_path"])
        self.assertEqual(frames["media_path"], self.out)
        self.assertTrue({2., 2.8, 3.68}.issubset(frames["focus_times"]))
        self.assertGreaterEqual(frames["max_frames"], len(frames["focus_times"]) + 2)
        words = read(result["dialogue_args_paths"][0])
        self.assertEqual(words, dict(media_path=self.out, transcription="local", expected=[
            dict(text="去上班怎么走", start_ms=167, end_ms=1900),
            dict(text="可以坐公交", start_ms=2200, end_ms=5700)]))
        self.out = str(self.job / "new-output.mp4")
        fresh = export_or_handoff(self.settings, **args)
        self.assertNotEqual(result["review_args_path"], fresh["review_args_path"])
        self.assertEqual(read(fresh["review_args_path"])["media_path"], self.out)
        self.assertEqual(read(result["review_args_path"]), frames)

    def test_manually_edited_draft_or_wrong_job_never_reuses_old_cues(self):
        args = prepare_export(self.job, self.lock, self.receipt)["export_args"]
        self.manifest.write_bytes(b'{"manual":true}')
        for job in (self.job.name, "../" + self.job.name, "job-11223344"):
            result = export_or_handoff(self.settings, self.draft.name, series_job_id=job)
            self.assertTrue(result["success"])
            self.assertIn("review_notice", result)
            self.assertNotIn("dialogue_args_paths", result)
        ordinary = export_or_handoff(self.settings, self.draft.name)
        self.assertEqual(ordinary, {"success": True, "output_path": self.out})
        self.native.side_effect = RuntimeError("Export unavailable")
        handoff = export_or_handoff(self.settings, **args)
        self.assertEqual(handoff["status"], "manual_export_required")
        self.assertNotIn("review_args_path", handoff)

    def test_tool_limits_do_not_drop_late_dialogue_or_hide_additional_points(self):
        self.lock["timeline"] = [{"scene": i, "frames": [i*30, i*30+30]} for i in range(27)]
        self.lock["checks"]["listen"] = [{"at": i*.5} for i in range(48)]
        self.receipt["caption_readback"] = [page("第" + str(i), i*1000000, 900000) for i in range(27)]
        args = prepare_export(self.job, self.lock, self.receipt)["export_args"]
        result = export_or_handoff(self.settings, **args)
        self.assertEqual([len(read(f)["expected"]) for f in result["dialogue_args_paths"]], [24, 3])
        frames = read(result["review_args_path"])
        self.assertEqual(frames["max_frames"], 30)
        self.assertEqual(len(frames["focus_times"]), 28)
        self.assertIn(23.5, result["additional_focus_times"])
        long = _dialogue(self.lock["timeline"], [page("现"*210, 0, 350000), page("在"*210, 350000, 450000)])
        self.assertEqual([len(x["text"]) for x in long], [210, 210])

    def test_long_answer_preserves_every_source_cue_with_its_native_pages(self):
        row = dict(scene=1, frames=[0, 360], first=5, last=11,
                   page_onsets=[{"cue": 9, "source_ms": [8500, 9200]}])
        captions = [page("字"+str(i), i*1000000, 900000) for i in range(9)]
        words = _dialogue([row], captions)
        self.assertEqual(len(words), 7)
        self.assertEqual(words[4], dict(start_ms=4000, end_ms=6900, text="字4字5字6"))
        self.assertEqual(words[-1], dict(start_ms=8000, end_ms=8900, text="字8"))
        self.assertEqual(len(_dialogue([row], captions[:-1])), 8)
