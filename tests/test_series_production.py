"""An external host only needs the footage and the title. Production always returns a review."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from jianying_ai_mcp.client_cli import run_client
from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.desktop_export import export_or_handoff
from jianying_ai_mcp.mcp_tools.status import _capabilities
from jianying_ai_mcp.series_production import produce
from jianying_ai_mcp.server import production_server


class ProductionCommandTest(TestCase):
    @patch("builtins.print")
    @patch("jianying_ai_mcp.client_cli._request", return_value={"success": True})
    def test_produce_cli_is_an_alias_for_the_same_local_tool(self, request, _print):
        with TemporaryDirectory() as temp, patch("jianying_ai_mcp.client_cli.runtime_home", return_value=Path(temp)):
            profile = Path(temp)/"mcp-production.json"
            profile.touch()
            run_client("produce", ["D:/拍摄/episode 1", "买车还是租车", "--delivery", "mp4"])
            opts, action, args = request.await_args.args
            self.assertEqual((opts.config, opts.url, opts.name, action), (profile, None, "produce_talking_head", "call"))
            self.assertEqual(args, {"sources": ["D:/拍摄/episode 1"], "episode_title": "买车还是租车", "delivery": "mp4"})
            run_client("produce", ["D:/素材", "原题", "--config", "isolated.json", "--source-scope", "provided_only"])
            opts, _, args = request.await_args.args
            self.assertEqual(opts.config, Path("isolated.json"))
            self.assertEqual((args["delivery"], args["source_scope"]), ("draft", "provided_only"))


class ProductionClientTest(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.settings = Settings(self.root, self.root / "work", None, headless_export_home=self.root / "engine")
        self.form = {"content_type": "decision", "candidate_id": "c" + "1"*16}
        self.ep = {"candidate_form": self.form, "status": "ready", "source_policy": {"library": "pinned"},
                   "intake_path": str(self.root / "intake.json"), "cue_sheet_path": "cues.txt",
                   "omitted_source_ids": [], "candidate_readings": {"r1": "仅供复核"}}
        self.batch = {"episode": self.ep, "success": True, "batch_id": "a"*32, "transcript_cache_hits": 0,
                      "source_counts": {"video": 7}}
        self.assembly = {"status": "placed", "success": True, "draft_path": str(self.root / "draft"),
                         "recipe": "choice_first", "source_report": {"illustrations": 5},
                         "export_args": {"draft_name": "this-draft", "series_job_id": "job-abcd1234"}}
        self.video = str(self.root / "video.mp4")
        self.export = {"success": True, "output_path": self.video, "review_args_path": self.args(
            "frames", focus_times=[1.5], max_frames=12), "dialogue_args_paths": [
                self.args("speech", expected=[{"text": "待听", "start_ms": 330}], transcription="groq")]}

        def mock(method, result):
            return self.enterContext(patch("jianying_ai_mcp.series_production."+method, return_value=result))
        self.analyze = mock("analyze_media_batch", self.batch)
        self.assemble = mock("assemble", self.assembly)
        self.render = mock("export_or_handoff", self.export)
        self.frames = mock("review_export", {"green_segments": []})
        self.dialogue = mock("verify_audio_dialogue", {"checks": [{
            "index": 0, "needs_manual_review": True, "review_reason": "homophone_only"}]})

    def args(self, name, **data):
        file = self.root / f"{name}.json"
        file.write_text(json.dumps({"media_path": self.video, **data}), encoding="utf8")
        return str(file)

    def run_production(self, **options):
        return produce(self.settings, ["local-footage"], "原题", **options)

    def test_no_silent_pass_for_missing_or_unconfirmed_music(self):
        self.assembly["source_report"]["music"] = True
        for check in (None, {"status": "review", "reason": "分轨静音"}):
            if check:
                self.export["music_check"] = check
            result = self.run_production(delivery="mp4")
            self.assertEqual(result["status"], "music_review_required")
            self.assertTrue(result["review_flags"]["music"])
            self.assertEqual(result["music_check"]["status"], "review")
        self.export["music_check"] = {"status": "present"}
        self.assertEqual(self.run_production(delivery="mp4")["status"], "exported")
        self.assembly["source_report"] = {"music": False, "music_notice": "本次无合格候选"}
        self.export.pop("music_check")
        self.assertEqual(self.run_production(delivery="mp4")["status"], "music_review_required")

    def test_short_interface_has_no_edit_design_or_cloud_asr_controls(self):
        tools = {t.name: t.parameters for t in production_server()._tool_manager.list_tools()}
        self.assertEqual(set(tools), {"produce_talking_head", "get_media_batch_context", "assemble_series_episode",
                                     "export_jianying_mp4", "review_export", "verify_audio_dialogue",
                                     "get_jianying_capabilities", "inspect_screen_recording", "produce_screen_video",
                                     "produce_ai_video"})
        entry = tools["produce_talking_head"]
        self.assertEqual(entry["required"], ["sources", "episode_title"])
        self.assertEqual(set(entry["properties"]), {"sources", "episode_title", "delivery", "source_scope"})
        self.assertIsNone(entry["properties"]["source_scope"]["default"])
        self.assertIn("省略", entry["properties"]["source_scope"]["description"])
        self.assertNotIn("transcription", tools["verify_audio_dialogue"]["properties"])
        self.assertEqual(set(tools["export_jianying_mp4"]["properties"]), {"draft_name", "series_job_id"})

    def test_production_discovery_only_points_to_available_workflow(self):
        settings = Settings(self.root, self.root / "work", None)
        with patch("jianying_ai_mcp.mcp_tools.status.observer_status",
                   return_value={"transcription": {"local_whisper": {"ready": True}}}):
            caps = _capabilities(settings, production_only=True)
        self.assertEqual(caps["talking_head"]["tool"], "produce_talking_head")
        self.assertEqual(caps["ai_video"]["tool"], "produce_ai_video")
        self.assertEqual(caps["profile"], "production")
        self.assertNotIn("recommended_modes", caps)
        self.assertFalse(caps["headless_export"]["ready"])
        (self.root / "draft").mkdir()
        with patch("jianying_ai_mcp.desktop_export.export_desktop_mp4", side_effect=AssertionError):
            report = export_or_handoff(settings, "draft", headless_only=True)
        self.assertEqual(report["status"], "manual_export_required")

    def test_draft_or_trial_do_not_export(self):
        report = self.run_production()
        self.analyze.assert_called_once_with(self.settings, ["local-footage"], episode_title="原题",
                                             transcription="local", max_preview_frames=0, source_scope=None)
        self.assertEqual(self.assemble.call_args.args[2].model_dump(exclude_defaults=True), self.form)
        self.assertFalse(self.assemble.call_args.kwargs["dry_run"])
        self.assertIn("candidate_readings", report)
        self.assertTrue(report["review_required"])
        self.assertEqual(report["source_report"]["illustrations"], 5)
        self.run_production(source_scope="provided_only", delivery="trial")
        self.assertEqual(self.analyze.call_args.kwargs["source_scope"], "provided_only")
        self.assertTrue(self.assemble.call_args.kwargs["dry_run"])
        self.render.assert_not_called()
        with self.assertRaises(ValueError):
            self.run_production(delivery="publish")

    def test_missing_candidate_returns_the_same_batch_for_facts_without_compiling(self):
        del self.ep["candidate_form"]
        self.ep.update(next_tool="assemble_series_episode", next_action="核对原片编号")
        got = self.run_production(delivery="mp4")
        self.assertFalse(got["success"])
        self.assertEqual(got["status"], "review_required")
        self.assertEqual(got["next_tool"], "assemble_series_episode")
        self.assertEqual(got["intake_path"], self.ep["intake_path"])
        self.assemble.assert_not_called()
        self.render.assert_not_called()

    def test_failed_compile_or_missing_backend_never_drives_the_desktop(self):
        self.assembly["success"] = False
        self.assertFalse(self.run_production(delivery="mp4")["success"])
        self.assembly["success"] = True
        self.settings = Settings(self.root, self.root / "work", None)
        result = self.run_production(delivery="mp4")
        self.assertEqual(result["status"], "manual_export_required")
        self.assertTrue(result["draft_ready"])
        self.render.assert_not_called()

    def test_mp4_runs_native_export_then_local_checks_without_auto_signoff(self):
        result = self.run_production(delivery="mp4")
        self.render.assert_called_once_with(self.settings, **self.assembly["export_args"])
        self.frames.assert_called_once_with(self.settings, self.video, focus_times=[1.5], max_frames=12)
        self.dialogue.assert_called_once_with(self.settings, self.video, [{"text": "待听", "start_ms": 330}],
                                             transcription="local")
        self.assertEqual(result["mp4_path"], self.video)
        self.assertLess(list(result).index("mp4_path"), list(result).index("candidate_form"))
        self.assertTrue(result["review_required"])
        self.assertEqual(result["listen"][0]["reason"], "homophone_only")
        self.assertEqual(result["review_summary"]["completed"], ["review_export", "verify_audio_dialogue"])
        self.assertEqual(result["review_summary"]["relisten"], 1)
        self.assertTrue(Path(result["review_path"]).is_file())
        self.assertGreaterEqual(result["total_s"], result["to_mp4_s"])

    def test_listen_window_covers_both_clocks_without_changing_the_caption(self):
        self.export["dialogue_args_paths"] = [self.args(
            "voice", expected=[dict(text="上新", start_ms=2200, end_ms=3100)])]
        self.dialogue.return_value = {"checks": [dict(
            index=0, needs_manual_review=True, review_reason="homophone_only",
            evidence=dict(start_ms=1710, end_ms=3040, matched_text="上心"))]}
        result = self.run_production(delivery="mp4")
        self.assertEqual(result["listen"], [dict(text="上新", start_ms=2200, end_ms=3100,
                         recognized_ms=[1710, 3040], listen_ms=[1530, 3280], alternate_reading="上心",
                         reason="homophone_only")])
        self.assertTrue(result["review_required"])

    def test_local_player_reuses_review_without_running_checks_again(self):
        Path(self.video).touch()
        self.export["dialogue_args_paths"] = [self.args(
            "voice", expected=[dict(text="测试原话", start_ms=900, end_ms=2400)])]
        self.dialogue.return_value = {"checks": [dict(
            index=0, needs_manual_review=True, review_reason="homophone_only",
            evidence=dict(start_ms=740, end_ms=2270, matched_text="测试异文"))]}
        result = self.run_production(delivery="mp4")
        page = Path(result["review_player_path"]).read_text(encoding="utf8")
        self.assertIn("video.mp4", page)
        self.assertIn("测试异文", page)
        self.assertIn('"a": 0.56', page)
        self.assertIn('"b": 2.58', page)
        self.frames.assert_called_once()
        self.dialogue.assert_called_once()
        self.assertTrue(result["review_required"])
        with patch("jianying_ai_mcp.series_player.write_player", side_effect=OSError("只读")):
            second = self.run_production(delivery="mp4")
        self.assertEqual(second["status"], "exported")
        self.assertIn("review_player_notice", second)
        self.assertTrue(Path(second["review_path"]).is_file())

    def test_player_data_is_local_only_and_cannot_insert_html(self):
        from jianying_ai_mcp.series_player import review_sections, write_player
        path = self.root/"page.html"
        for source in ("https://example.org/movie.mp4", "//host/share/file.mp4", "relative.mp4"):
            with self.assertRaises(ValueError):
                write_player(path, "题", [("片", source)], {})
        title = "</script><img src=x>"
        scenes = {"watch": [{"start_s": 2., "end_s": 5., "edge_watch": {
            "loss": {"program_s": 3.5}, "reversal": {"program_s": 3.6}}}],
            "motion": [{"start_s": 2., "end_s": 5., "name": title, "purpose": "题签", "id": "name"}]}
        sections = review_sections({"action_check": {"probes": [{"at_s": .1, "match": None}]}}, [], scenes)
        self.assertEqual(len(sections["画面"]), 1)
        self.assertEqual(sections["声音"][0]["a"], 0)
        self.assertEqual(sections["动效"][0]["b"], 5.5)
        write_player(path, title, [("片", self.root/"# 甲.mp4")], sections)
        page = path.read_text(encoding="utf8")
        self.assertNotIn(title, page)
        self.assertIn("%23%20", page)
        self.assertNotIn("innerHTML", page)

    def test_mismatched_review_instructions_keep_draft_and_export_but_stop_checks(self):
        self.export["review_args_path"] = self.args("foreign", media_path="other.mp4")
        report = self.run_production(delivery="mp4")
        self.assertEqual(report["status"], "review_incomplete")
        self.assertEqual(report["mp4_path"], self.video)
        self.assertTrue(report["draft_path"])
        self.frames.assert_not_called()
        self.dialogue.assert_not_called()

    def test_missing_or_incomplete_dialogue_checks_are_reported(self):
        self.dialogue.return_value["transcript_status"] = "unavailable"
        unavailable = self.run_production(delivery="mp4")
        self.assertEqual(unavailable["status"], "review_incomplete")
        self.assertTrue(unavailable["review_flags"]["dialogue_unavailable"])
        self.dialogue.return_value["checks"] = []
        self.assertEqual(self.run_production(delivery="mp4")["status"], "review_incomplete")
        self.export["dialogue_args_paths"] = []
        self.assertEqual(self.run_production(delivery="mp4")["status"], "review_incomplete")

    def test_picture_warning_survives_completed_dialogue_checks(self):
        for issue in ("black_segments", "green_segments"):
            self.frames.return_value = {issue: [{"start": 1}]}
            report = self.run_production(delivery="mp4")
            self.assertEqual(report["status"], "picture_review_required")
            self.assertIn(issue, report["review_flags"])
            self.assertTrue(report["review_required"])
            self.assertTrue(report["mp4_path"])

    def test_action_track_requires_an_export_probe_and_surfaces_the_missing_contact(self):
        self.assembly["source_report"] = {"action_sounds": ["slide"]}
        self.assertEqual(self.run_production(delivery="mp4")["status"], "action_review_required")
        self.export["action_check"] = {"status": "review", "reason": "有动作声未确认",
                                       "probes": [{"action": "slide", "at_s": 5., "match": None}]}
        result = self.run_production(delivery="mp4")
        self.assertIn("action", result["review_flags"])
        self.assertEqual(result["action_check"]["probes"][0]["at_s"], 5.)
        self.export["action_check"] = {"status": "present"}
        result = self.run_production(delivery="mp4")
        self.assertNotIn("action", result["review_flags"])
        self.assertTrue(result["review_required"])

    def test_motion_warning_and_export_failure_are_never_green(self):
        self.render.return_value = {"success": False, "status": "manual_export_required"}
        self.assertFalse(self.run_production(delivery="mp4")["success"])
        self.frames.assert_not_called()
        self.render.return_value = self.export
        self.frames.return_value = {"alternating_segments": [{"start": 12}]}
        self.dialogue.side_effect = RuntimeError("ASR unavailable")
        report = self.run_production(delivery="mp4")
        self.assertFalse(report["success"])
        self.assertEqual(report["status"], "motion_review_required")
        self.assertEqual(report["review_error"], "ASR unavailable")
        self.assertTrue(Path(report["review_path"]).is_file())
