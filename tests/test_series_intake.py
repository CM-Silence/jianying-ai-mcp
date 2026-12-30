import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from jianying_ai_mcp.asset_batch import _allow_library, _episode_context, _read_transcript, analyze_media_batch
from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.series import _checks, _resolve_batch, assemble
from jianying_ai_mcp.series_assembly import NeedsReview, read_clips
from jianying_ai_mcp.series_finish import _direct, _pages
from jianying_ai_mcp.series_intake import apply_readings, prepare_episode, spoken_terms, _variants
from jianying_ai_mcp.series_recipes import Intake, SeriesFacts


MEDIA = Path(__file__).resolve().parents[1] / "test_assets"
SOURCE = MEDIA / "compat_test_video.mp4"
OTHER = MEDIA / "compat_test_video_alt.mp4"
INFO = {"type": "video", "duration": 8, "video_duration": 8, "has_audio": True}


class ColdStart(TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.settings = Settings(root / "drafts", root, None)
        self.folder = root / "media_batches" / ("a" * 32)
        self.folder.mkdir(parents=True)
        self.catalog = {"local_edit": {"title": "是否要买车", "include_jianying": False}, "sources": []}
        for sid, path, texts in [
            ("a", SOURCE, ["通勤是要买车还是租车？", "旺季租车更灵活。", "淡季车辆容易空赚。"]),
            ("b", OTHER, ["重来。", "淡季车辆容易空转。"]),
        ]:
            report = self.folder / (sid + ".json")
            cues = [{"start_ms": 100+2000*i, "end_ms": 1810+2000*i, "text": t,
                     "words": [{"text": t, "start_ms": 100+2000*i, "end_ms": 1810+2000*i}]}
                    for i, t in enumerate(texts)]
            report.write_text(json.dumps({"transcript": cues, "local_video_path": str(path)}), encoding="utf8")
            self.catalog["sources"].append({"source_id": sid, "media_path": str(path),
                                            "media_info": INFO, "analysis_report_path": str(report)})
        (self.folder/"batch.json").write_text(json.dumps(self.catalog), encoding="utf8")
        self.result = prepare_episode(self.folder, self.catalog)
        self.job = Intake.model_validate_json(Path(self.result["intake_path"]).read_bytes())
        self.out = root / "job"
        self.out.mkdir()
        self.form = SeriesFacts(content_type="decision", facts=[
            {"source_id": "a", "role": role, "first": i, "topic": i}
            for i, role in enumerate(("question", "claim", "evidence"), 1)
        ])

    def test_local_request_produces_numbered_sheet_and_never_claims_publication_rights(self):
        self.assertEqual(self.job.subject, "买车")
        self.assertEqual(self.job.batch_rights, "local_edit")
        self.assertFalse(self.job.include_jianying)
        sheet = Path(self.result["cue_sheet_path"]).read_text(encoding="utf8")
        self.assertIn("1 00:00:00.100", sheet)
        self.assertIn("[复听] 重来", sheet)
        self.assertIn("空转", sheet)
        resolved = _resolve_batch(self.settings, self.job, self.out)
        self.assertTrue(Path(resolved.source_subtitles[0].word_timing_path).is_file())
        self.assertFalse((self.folder / "source-0001.srt").exists())
        self.catalog["local_edit"]["title"] = "如何制作蛋糕"
        self.assertIsNone(prepare_episode(self.folder, self.catalog)["intake_path"])

    def test_scope_cannot_be_switched_on_an_existing_batch(self):
        for update in ({"batch_rights": "unknown"}, {"include_jianying": True}, {"title": "买车省钱"}):
            with self.subTest(update=update), self.assertRaises(NeedsReview):
                _resolve_batch(self.settings, self.job.model_copy(update=update), self.out)
        del self.catalog["local_edit"]
        (self.folder/"batch.json").write_text(json.dumps(self.catalog), encoding="utf8")
        with self.assertRaises(NeedsReview):
            _resolve_batch(self.settings, self.job, self.out)
        with self.assertRaises(ValueError):
            analyze_media_batch(self.settings, [str(SOURCE)], episode_title="车", transcription="openai")
        with self.assertRaises(ValueError):
            analyze_media_batch(self.settings, [str(SOURCE)], include_jianying=True)

    def test_copy_permissions_without_inferring_an_editing_choice(self):
        self.assertFalse(_allow_library(None, None))
        self.assertFalse(_allow_library("provided_only", None))
        self.assertTrue(_allow_library("workflow", None))
        for legacy in (True, False):
            self.assertEqual(_allow_library(None, legacy), legacy)
        for scope, legacy in (("provided_only", True), ("workflow", False), ("web", None), (None, "false")):
            with self.subTest(scope=scope, legacy=legacy), self.assertRaises(ValueError):
                analyze_media_batch(self.settings, [str(SOURCE)], episode_title="是否要买车",
                                    source_scope=scope, include_jianying=legacy)
        with self.assertRaises(ValueError):
            analyze_media_batch(self.settings, [str(SOURCE)], source_scope="workflow")
        # Ingest records the permitted pool but does not search for illustrations.
        report = self.catalog["sources"][0]["analysis_report_path"]
        for scope in ("provided_only", "workflow", None):
            with (patch("jianying_ai_mcp.asset_batch.parse_media_info", return_value={"media_info": INFO}),
                  patch("jianying_ai_mcp.asset_batch._read_transcript", wraps=_read_transcript) as read,
                  patch("jianying_ai_mcp.asset_batch.analyze_video",
                        return_value={"analysis_id": "new", "report_path": report, "transcript_status": "ready",
                                      "transcript_total": 3, "transcript_source": "whisper:local"}),
                  patch("jianying_ai_mcp.series_search.get_web_stock", side_effect=AssertionError)):
                result = analyze_media_batch(self.settings, [str(SOURCE)], episode_title="是否要买车",
                                             source_scope=scope, max_preview_frames=0)
            episode = result["episode"]
            self.assertEqual(read.call_count, 1)
            self.assertEqual(episode["source_scope"], scope or "provided_only")
            self.assertEqual(episode["local_asr_context"], "本期主题为《是否要买车》。")
            intake = Intake.model_validate_json(Path(episode["intake_path"]).read_bytes())
            self.assertEqual(intake.include_jianying, scope == "workflow")
            self.assertEqual(json.loads(Path(result["catalog_path"]).read_bytes())["local_edit"],
                             {"title": "是否要买车", "include_jianying": scope == "workflow"})

    def test_editorial_instructions_are_not_a_whisper_prompt(self):
        title = "选择代步方式"
        plain = _episode_context(title, "")
        self.assertEqual(plain, _episode_context("《" + title + "》", ""))
        self.assertIn("《甲》还是《乙》", _episode_context("《甲》还是《乙》", ""))
        self.assertEqual(plain, _episode_context(title, "请提取有吸引力的证据，注意不要推断。"))
        self.assertEqual(_episode_context(title, "行业名词「通勤」「MPV」「通勤」"), plain+" 「通勤」 「MPV」")
        self.assertEqual(_episode_context("First trip", "how to cut"), "First trip")
        self.assertLessEqual(len(_episode_context("片"*120, "".join(f"「术语{i}」" for i in range(25)))), 200)

    def test_old_reports_with_damaged_text_or_infeasible_tail_stay_numbered_for_review(self):
        src = self.catalog["sources"][0]
        report = Path(src["analysis_report_path"])
        payload = json.loads(report.read_bytes())
        payload["transcript"][0].update(text="通勤买车还\ufffd租车", quality="accepted")
        payload["transcript"][1].update(end_ms=2150, text="几个字挤在一个音节", quality="accepted")
        report.write_text(json.dumps(payload), encoding="utf8")
        before = report.read_bytes()
        self.assertEqual([c.get("quality") for c in _read_transcript(src)], ["review", "review", None])
        result = prepare_episode(self.folder, self.catalog)
        self.assertIsNone(result["intake_path"])
        sheet = Path(result["cue_sheet_path"]).read_text(encoding="utf8")
        self.assertIn("3 00:00:04.100", sheet)
        self.assertIn("[复听] 通勤买车", sheet)
        self.assertEqual(report.read_bytes(), before)

    def test_reviewed_reading_needs_another_take_and_preserves_word_clocks(self):
        job = _resolve_batch(self.settings, self.job, self.out)
        path = Path(job.source_subtitles[0].word_timing_path)
        original = json.loads(path.read_text(encoding="utf8"))["cues"][2]
        variants = _variants([("a", 3, "淡季车辆容易空赚。"), ("b", 2, "淡季车辆容易空转。")])
        key = next(k for k, item in variants.items() if item["source_id"] == "a")
        self.assertIn(key, Path(self.result["cue_sheet_path"]).read_text(encoding="utf8"))
        self.form.facts[2].verified_readings = [key]
        apply_readings(self.out, job, self.form, [])
        cue = json.loads(path.read_text(encoding="utf8"))["cues"][2]
        self.assertEqual(cue["text"], "淡季车辆容易空转。")
        self.assertEqual(cue["asr_text"], original["text"])
        for k in ("start_ms", "end_ms", "words"):
            self.assertEqual(cue[k], original[k])
        self.form.facts[0].verified_readings = [key]
        with self.assertRaises(ValueError):
            apply_readings(self.out, job, self.form, [])
        self.assertFalse(_variants([("a", 1, "需要三天才能到"), ("b", 1, "需要山天才能到")]))
        self.assertFalse(_variants([("a", 1, "车辆容易空转"), ("a", 2, "车辆容易空赚")]))

    def test_standalone_uses_no_history_and_sends_no_search_without_scope(self):
        with (patch("jianying_ai_mcp.series_assembly.parse_media_info", return_value={"media_info": INFO}),
              patch("jianying_ai_mcp.series._recent", side_effect=AssertionError),
              patch("jianying_ai_mcp.storyboard.transcript_pool", side_effect=AssertionError),
              patch("jianying_ai_mcp.series_search.search_web_stock", side_effect=AssertionError),
              patch("jianying_ai_mcp.series._run", return_value={"success": True}) as run):
            result = assemble(self.settings, self.result["intake_path"], self.form)
        self.assertTrue(result["success"], result)
        lock = run.call_args.args[2]
        self.assertFalse(run.call_args.args[0].use_transcript_pool)
        self.assertTrue(self.settings.use_transcript_pool)
        self.assertEqual(lock["recent"], [])
        self.assertEqual(lock["recipe"], "choice_first")
        self.assertEqual(lock["intake"]["batch_rights"], "local_edit")

    def test_new_cuts_rotate_after_readback_but_keep_facts_and_skip_missing_inserts(self):
        # The fixture has only a speaker. One choice label is appropriate here.
        def cut(*, trial=False, success=True, placed=True):
            def compile_draft(settings, folder, lock, dry_run):
                direction = lock["motion_direction"]
                lock["motion_state"] = {"style": direction["style"],
                                        "placed": direction["selections"] if placed else []}
                return {"success": success, "lock": lock}

            with (patch("jianying_ai_mcp.series_assembly.parse_media_info", return_value={"media_info": INFO}),
                  patch("jianying_ai_mcp.series._recent", side_effect=AssertionError),
                  patch("jianying_ai_mcp.series._run", side_effect=compile_draft)):
                result = assemble(self.settings, self.result["intake_path"], self.form, dry_run=trial)
            self.assertEqual(result["success"], success, result)
            return result["lock"]

        first = cut(trial=True)
        self.assertFalse((self.settings.work_root / "production/motion_variants").exists())
        self.assertEqual(first["motion_direction"], cut()["motion_direction"])
        second = cut(trial=True)
        self.assertEqual(second["motion_direction"], cut(success=False)["motion_direction"])
        self.assertEqual(second["motion_direction"], cut(placed=False)["motion_direction"])
        self.assertEqual(second["motion_direction"], cut()["motion_direction"])
        self.assertNotEqual(first["modules"]["motion_ids"], second["modules"]["motion_ids"])
        self.assertEqual(first["form"], second["form"])
        self.assertEqual(first["timeline"], second["timeline"])
        self.assertEqual(second["recent"], [])
        self.assertEqual(second["intake"]["overrides"]["motion_variant"], 1)
        self.assertEqual(second["modules"]["motion_ids"]["design"], [])
        self.assertEqual(second["modules"]["motion_ids"]["transition"], [])
        self.assertEqual(len(second["modules"]["motion_ids"]["accent"]), 1)

        # Explicit zero must pin the original selection, without consuming version 2.
        intake = Path(self.result["intake_path"])
        original = intake.read_bytes()
        intake.write_text(json.dumps({**json.loads(original), "overrides": {"motion_variant": 0}}), encoding="utf8")
        pinned = cut()
        self.assertEqual(pinned["modules"], first["modules"])
        self.assertNotIn("lookback", pinned["motion_direction"])
        intake.write_bytes(original)
        self.assertEqual(cut()["motion_direction"]["variant"], 2)

    def test_options_come_from_spoken_question_not_a_new_title(self):
        job = _resolve_batch(self.settings, self.job, self.out)
        with patch("jianying_ai_mcp.series_assembly.parse_media_info", return_value={"media_info": INFO}):
            clips = read_clips(self.settings, job, self.form)
        terms = spoken_terms(clips)
        self.assertEqual(terms["question"], ["通勤", "买车", "租车"])
        row = {"frames": [0, 66], "source_frames": [0, 66], "topic": 1, "role": "question",
               "scene": 1, "join": "opening", "continuous_source": False}
        plan = _direct(job.model_copy(update={"required_terms": terms}), row, clips[0].cues)
        self.assertEqual(plan["tags"][0]["options"], ["买车", "租车"])
        self.assertEqual(job.title, "是否要买车")
        clips[0].cues[0]["text"] = "通勤不应该买车还是租车？"
        self.assertNotIn("question", spoken_terms(clips))

    def test_unresolved_native_caption_points_back_to_the_fact_instead_of_srt_editing(self):
        issue = dict(status="caption_phrasing_required", success=False, next_tool="plan_video_script",
                     next_action="手改 SRT", caption_wrap_review=[{"scene": 2, "text": "旺季租车更灵活"}])
        with (patch("jianying_ai_mcp.series_assembly.parse_media_info", return_value={"media_info": INFO}),
              patch("jianying_ai_mcp.series.execute_script", return_value=issue)):
            result = assemble(self.settings, self.result["intake_path"], self.form)
        self.assertFalse(result["success"])
        self.assertEqual(result["caption_recheck"], [
            {"scene": 2, "role": "claim", "source_id": "a", "first": 2, "last": 2, "text": "旺季租车更灵活"}
        ])
        receipt = json.loads(Path(result["receipt_path"]).read_bytes())
        self.assertEqual(receipt["next_tool"], "assemble_series_episode")
        self.assertIn("无法安全换段", result["next_action"])

    def test_review_only_the_confirmed_overlapping_edge(self):
        timeline = [{"role": "claim", "scene": 1, "frames": [0, 90], "source_id": "a",
                     "source_frames": [60, 150], "speech_frame": 0}]
        bound = {"scene": 1, "source_start_ms": 2000, "source_end_ms": 5000}
        plan = {"scenes": [{"at": 0, "scene": 1, "caption_cues": []}],
                "caption_sync_review": [{"at": 0, "scene": 1, "issues": ["cut_crosses_cue"]}],
                "dialogue_cut_review": {"joins": [], "boundaries": [bound]}}
        for prev, following, expected in ((2010, None, [0]), (1990, 4980, [3]),
                                          (2010, 4980, [0, 3]), (1990, None, [0, 3])):
            bound.update(previous_cue_end_ms=prev, next_cue_start_ms=following)
            checks = _checks("decision", self.job, plan, timeline)
            self.assertEqual([a["at"] for a in checks["listen"]], expected)
            if prev == 2010:
                self.assertEqual(checks["sync"][0]["overlap_ms"]["in"], 10)

    def test_long_conditional_split_needs_a_word_clock_and_reading_time(self):
        cue = {"start_ms": 0, "end_ms": 3300, "text": "节假日的时候可以临时增加车辆"}
        self.assertEqual(_pages(cue, [], []), [cue])
        words = [{"text": "节假日的时候", "start_ms": 0, "end_ms": 1300},
                 {"text": "可以临时增加车辆", "start_ms": 1380, "end_ms": 3300}]
        self.assertEqual([p["start_ms"] for p in _pages(cue, words, [])], [0, 1380])
        words[1]["start_ms"] = 2980
        self.assertEqual(_pages(cue, words, []), [cue])
