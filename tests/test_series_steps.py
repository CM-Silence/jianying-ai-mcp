"""Strict one-take instruction candidates and all-or-none spoken point labels."""
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.series import assemble
from jianying_ai_mcp.series_foley import events
from jianying_ai_mcp.series_intake import prepare_episode
from jianying_ai_mcp.series_recipes import SeriesFacts
from jianying_ai_mcp.series_scene_review import scene_state
from jianying_ai_mcp.series_steps import mark_steps, tutorial_candidate


SOURCE = Path(__file__).resolve().parents[1]/"test_assets"/"compat_test_video.mp4"


class SpokenSteps(TestCase):
    texts = ["两步做好库存核对", "第一步核对日期", "第二步清点数量", "这样就完成了核对"]

    def rows(self, texts=None):
        return [("m01", i+1, {"start_ms": i*2000+160, "end_ms": i*2000+1840, "text": text})
                for i, text in enumerate(texts or self.texts)]

    def test_only_complete_spoken_lists_with_a_stated_result_are_candidates(self):
        candidate = tutorial_candidate(self.rows(), "库存")
        self.assertEqual(candidate["content_type"], "tutorial")
        self.assertEqual([f["role"] for f in candidate["facts"]], ["claim", "step", "step", "result"])
        self.assertEqual([f["topic"] for f in candidate["facts"]], [1, 2, 3, 4])
        for i, line in ((0, "十二步做好库存核对"), (0, "三步做好库存核对"), (0, "库存核对"),
                        (1, "先想一下库存"), (1, "第一步点击按钮"), (1, "第二步核对日期"),
                        (2, "第三步清点数量"), (2, "第二步"), (3, "下一次再说"), (3, "这样不一定能完成")):
            texts = self.texts.copy()
            texts[i] = line
            with self.subTest(line=line):
                self.assertIsNone(tutorial_candidate(self.rows(texts), "库存"))
        mixed = self.rows()
        mixed[2] = ("m02", 3, mixed[2][2])
        self.assertIsNone(tutorial_candidate(mixed, "库存"))
        self.assertIsNone(tutorial_candidate(self.rows(), "咖啡"))

    def test_number_labels_follow_speech_and_retire_together_for_conflicting_illustrations(self):
        plans = [dict(role="step", join="new_topic", tags=[], frames=[i*110, i*110+110],
                      take=i+1) for i in range(3)]
        clock = [dict(scene=i+1, speech_frame=i*110+4) for i in range(3)]
        plans[1]["illustrations"] = [{"frames": [125, 213]}]
        self.assertFalse(mark_steps(plans, 3))
        self.assertFalse(any(p["tags"] for p in plans))
        plans[1].pop("illustrations")
        plans[2]["join"] = "continue"
        self.assertFalse(mark_steps(plans, 3))
        plans[2]["join"] = "new_topic"
        self.assertTrue(mark_steps(plans, 3, clock))
        self.assertEqual([p["tags"][0]["text"] for p in plans], ["01  /  03", "02  /  03", "03  /  03"])
        self.assertEqual(list(events(plans[1]["tags"][0])), [("press", 118)])

    def test_provided_only_tutorial_compiles_native_numbering_without_a_library(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        settings = replace(Settings.from_env(), draft_root=root/"drafts", work_root=root)
        if not settings.ffmpeg_exe or not settings.ffprobe_exe:
            self.skipTest("需要 FFmpeg")
        settings.draft_root.mkdir()
        folder = root/"media_batches"/("a"*32)
        folder.mkdir(parents=True)
        report = folder/"analysis.json"
        cues = [{**c, "words": [c]} for _, _, c in self.rows()]
        report.write_text(json.dumps({"transcript": cues, "local_video_path": str(SOURCE)}), encoding="utf8")
        catalog = {"local_edit": {"title": "如何做好库存核对", "include_jianying": False},
                   "sources": [{"media_path": str(SOURCE), "source_id": "m01", "analysis_report_path": str(report),
                                "media_info": {"type": "video", "duration": 8, "video_duration": 8, "has_audio": True}}]}
        (folder/"batch.json").write_text(json.dumps(catalog), encoding="utf8")
        episode = prepare_episode(folder, catalog)
        self.assertEqual(episode["candidate_form"]["content_type"], "tutorial")
        request = SeriesFacts.model_validate(episode["candidate_form"])
        with patch("jianying_ai_mcp.series_search.search_web_stock", side_effect=AssertionError):
            wrong = assemble(settings, episode["intake_path"], request.model_copy(update={"content_type": "decision"}))
            self.assertFalse(wrong["success"])
            result = assemble(settings, episode["intake_path"], request, dry_run=False)
        self.assertTrue(result["success"], result.get("reason"))
        self.assertEqual(result["recipe"], "goal_first")
        self.assertEqual(result["modules"]["step_display"], "item")
        # This horizontal compatibility fixture has no verified portrait. Both labels must be withdrawn.
        self.assertEqual(result["source_report"]["marks"], [])
        self.assertTrue(any("分步题签" in r["reason"] for r in result["speaker_review"]["review"]))
        self.assertEqual(result["source_report"]["step_display"], "caption")
        self.assertEqual(result["source_report"]["status"], "provided_only")
        self.assertFalse(result["source_report"]["music"])

    def test_replay_checks_visible_numbering_even_without_sound_marks(self):
        step = {"kind": "item", "frames": [3, 35], "numbered_step": True}
        self.assertEqual(scene_state({"marks": [step]}), [step])
        self.assertEqual(scene_state({"marks": [{"kind": "item", "frames": [3, 35]}]}), [])
