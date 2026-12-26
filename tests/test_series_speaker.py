"""Semantic cuts, original speech handles and native caption direction."""
from __future__ import annotations

import json
import wave
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from pydantic import ValidationError

from jianying_ai_mcp.caption_faces import _check_isolated_box, _speaker_boxes
from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.export_review import _channel_levels
from jianying_ai_mcp.media_prepare import extract_audio_range
from jianying_ai_mcp.production_graphics import ProductionError
from jianying_ai_mcp.series import _listen_points, assemble, replay
from jianying_ai_mcp.series_assembly import NeedsReview, _repeat_at_splice, build_spec, read_clips
from jianying_ai_mcp.series_finish import (
    _accent_source,
    _direct,
    _inspect_splices,
    _pace,
    _pages,
    _paired_claim,
    _parallel_conditions,
    _timing_coverage,
    _voice,
    _word_track,
    clean_handles,
    isolated_ordinal,
)
from jianying_ai_mcp.series_recipes import Fact, Intake, SeriesFacts, rank_recipes
from jianying_ai_mcp.series_steps import mark_steps
from jianying_ai_mcp.speaker_edit import _align_targets, _clock, _subject, _topic_parts, direct, readback
from jianying_ai_mcp.storyboard import _dialogue_tracks, pace_spoken_rows, speaker_frames
from tests.test_series import OTHER, PROBE, VIDEO, write_srt


def _take(name, first, last, source_start=0):
    return {
        "source": name,
        "_caption_talk": True,
        "start": _clock(first),
        "duration": _clock(last) - _clock(first),
        "source_start": source_start,
        "source_duration": _clock(last) - _clock(first),
    }


def _direction(a, b, topic, join, **extra):
    return dict(frames=[a, b], topic=topic, role="evidence", join=join, tags=[], stress=[], **extra)


def _faces(cx=0.5, cy=0.37):
    return [(pos, (1920, 1080), [(cx - 0.12, cy - 0.07, cx + 0.12, cy + 0.07)]) for pos in (0.0, 0.5, 0.97)]


def _caption(frame, text="车队选型"):
    return dict(start=_clock(frame), duration=_clock(26), text=text, style={"align": 1})


class SemanticEditingTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.srt = self.root / "sentences.srt"
        write_srt(self.srt, ["车队该买车还是租车？", "短期按月租。", "按月租更灵活。", "旺季随时加车。"])
        self.end = self.root / "second.srt"
        write_srt(self.end, ["淡季可以减车。", "什么时候要买车？", "固定线路可考虑。", "还有例外。"])
        self.job = Intake(
            series="车队",
            episode="一",
            title="车队该买车还是租车",
            subject="车队",
            source_subtitles=[
                dict(source_id=k, source=path, transcript_srt_path=str(srt), rights="cleared")
                for k, path, srt in (("a", VIDEO, self.srt), ("b", OTHER, self.end))
            ],
        )
        self.facts = [
            dict(role="question", source_id="a", first=1, topic=1),
            dict(role="claim", source_id="a", first=2, topic=2),
            dict(role="evidence", source_id="a", first=3, last=4, topic=3, subtopics=[4]),
            dict(role="evidence", source_id="b", first=1, topic=3),
            dict(role="condition", source_id="b", first=2, last=3, topic=4),
        ]
        self.settings = Settings(self.root / "draft", self.root, None)
        self.enterContext(patch("jianying_ai_mcp.series_assembly.parse_media_info", return_value=PROBE))

    def compile(self, recipe="choice_first"):
        form = SeriesFacts(content_type="decision", facts=self.facts)
        clips = read_clips(self.settings, self.job, form)
        pick = next(p for p in rank_recipes("decision", clips, self.job.subject, []) if p["recipe"] == recipe)
        return build_spec(self.settings, self.job, clips, pick, "车队")

    def test_cross_take_topic_and_multiple_topics_within_a_single_take(self):
        spec, audit = self.compile()
        rows, topics = audit["timeline"], audit["topics"]
        self.assertEqual([t["takes"] for t in topics], [[1], [2], [3], [3, 4], [5]])
        self.assertEqual([r["join"] for r in rows], ["opening", "new_topic", "new_topic", "continue", "new_topic"])
        self.assertEqual([r["continuous_source"] for r in rows], [False, True, True, False, True])
        self.assertEqual(rows[3]["topic"], rows[2]["subtopics"][0]["topic"])
        self.assertEqual(rows[2]["subtopics"][0]["first_cue"], 4)
        self.assertEqual(
            rows[2]["subtopics"][0]["frame"] - rows[2]["frames"][0] + rows[2]["source_frames"][0], 180
        )
        self.assertEqual(rows[0]["source_frames"][1], rows[1]["source_frames"][0])
        self.assertEqual(rows[0]["source_frames"][1], 60)
        self.assertEqual(topics[-1]["frames"][1], rows[-1]["frames"][1])
        self.assertTrue(all(a["frames"][1] == b["frames"][0] for a, b in zip(topics, topics[1:])))
        self.assertEqual(spec["transitions"], "none")
        self.assertEqual(spec["topics"], topics)
        self.assertEqual(audit["modules"]["motion"], "speaker")
        (point,) = _listen_points(
            rows, [], [{"scene": 4, "status": "ok", "join": "continue", "continuous_source": False}]
        )
        self.assertEqual(point["issues"], ["same_topic_splice"])
        self.assertEqual([point[k]["source_id"] for k in ("left", "right")], ["a", "b"])

    def test_unmarked_adjacent_evidence_uses_function_even_across_files(self):
        for f in self.facts:
            f.pop("topic")
            f.pop("subtopics", None)
        _, audit = self.compile()
        self.assertEqual([t["takes"] for t in audit["topics"]], [[1], [2], [3, 4], [5]])

    def test_same_topic_case_uses_splice_checks_with_no_stock_and_respects_a_manual_cut(self):
        job = self.job.model_copy(update={"subject": "按月租", "title": "车队按月租的结果"})
        form = SeriesFacts(content_type="case", facts=[
            dict(role="result", source_id="a", first=3, topic=1),
            dict(role="evidence", source_id="a", first=4, topic=2),
            dict(role="evidence", source_id="b", first=1, topic=2),
            dict(role="claim", source_id="b", first=3, topic=3),
        ])
        clips = read_clips(self.settings, job, form)
        pick = rank_recipes("case", clips, job.subject, [])[0]
        _, audit = build_spec(self.settings, job, clips, pick, "车队")
        self.assertTrue(audit["modules"]["matched_splice"])
        self.assertEqual(audit["modules"]["motion"], "speaker")
        self.assertEqual(audit["timeline"][2]["join"], "continue")
        job.overrides.splice = "cut"
        _, audit = build_spec(self.settings, job, clips, pick, "车队")
        self.assertNotIn("matched_splice", audit["modules"])
        self.assertEqual(audit["modules"]["motion"], "still")

    def test_explicit_case_subjects_can_turn_without_stock_but_never_on_a_file_change_alone(self):
        job = self.job.model_copy(update={"subject": "按月租", "title": "车队按月租的结果"})
        facts = [dict(role="result", source_id="a", first=3, topic=1),
                 dict(role="evidence", source_id="a", first=4, topic=2),
                 dict(role="claim", source_id="b", first=3, topic=3)]

        def modules():
            form = SeriesFacts(content_type="case", facts=facts)
            clips = read_clips(self.settings, job, form)
            pick = next(p for p in rank_recipes("case", clips, job.subject, []) if p["recipe"] == "outcome_first")
            return build_spec(self.settings, job, clips, pick, "车队")[1]["modules"]

        self.assertTrue(modules()["topic_cuts"])
        self.assertEqual(modules()["motion"], "speaker")
        job.overrides.scene_motion = "simple"
        self.assertEqual(modules()["motion"], "still")
        job.overrides.scene_motion = "auto"
        facts[1].pop("topic")
        self.assertEqual(modules()["motion"], "still")
        job.overrides.motion_pins = {"transition.topic": "folio_curl"}
        self.assertEqual(modules()["motion"], "still")  # No stock resolution yet.
        job.overrides.motion = "still"
        with self.assertRaisesRegex(NeedsReview, "可指定"):
            modules()

    def test_unmatched_pinned_action_cannot_silently_turn_into_a_static_draft(self):
        cfg = replace(Settings.from_env(), work_root=self.root, draft_root=self.root / "draft")
        if not cfg.ffmpeg_exe or not cfg.ffprobe_exe:
            self.skipTest("需要 FFmpeg")
        job = self.job.model_copy(update={"subject": "按月租", "title": "车队按月租的结果"})
        job.overrides.motion_pins = {"design.division": "drafting_square"}
        path = self.root/"job.json"
        path.write_text(job.model_dump_json(), encoding="utf8")
        form = SeriesFacts(content_type="case", facts=[
            dict(role="result", source_id="a", first=3),
            dict(role="evidence", source_id="a", first=4),
            dict(role="claim", source_id="b", first=3)])
        report = assemble(cfg, str(path), form, dry_run=True)
        self.assertFalse(report["success"])
        self.assertIn("指定动效", report["reason"])
        self.assertIsNone(report["draft_path"])

    def test_recap_accepts_a_spoken_pair_in_one_or_two_cues_but_keeps_negation(self):
        def close(lines):
            cues = [{"text": t, "start_ms": i*1800} for i, t in enumerate(lines)]
            row = dict(role="condition", topic=2, join="new_topic", scene=2,
                       frames=[200, 420], source_frames=[0, 220], continuous_source=False)
            return [t["text"] for t in _direct(self.job, row, cues)["tags"] if t["kind"] == "close"]

        self.assertEqual(close(["运量稳定", "可以找一个懂调度也懂得维修的人", "这样更合算"]),
                         ["懂调度  +  懂得维修"])
        self.assertEqual(close(["可以找一个懂调度", "也懂得维修的人", "这样更合算"]), ["懂调度  +  懂得维修"])
        for text in ("并不需要", "或许要找", "没有必要找"):
            self.assertEqual(close([text, "懂调度也懂得维修的人", "这样更合算"]), [])
        self.assertEqual(close(["懂调度", "也懂调度", "这样更合算"]), [])
        self.assertEqual(close(["懂调度", "也会维修", "这样更合算"]), [])

    def test_documented_topic_form_compiles_against_two_recordings(self):
        sample = Path(__file__).resolve().parents[1] / "examples/series/topic_form.json"
        form = SeriesFacts.model_validate_json(sample.read_text(encoding="utf-8"))
        clips = read_clips(self.settings, self.job, form)
        pick = rank_recipes(form.content_type, clips, self.job.subject, [])[0]
        spec, audit = build_spec(self.settings, self.job, clips, pick, "车队")
        self.assertEqual(pick["recipe"], "choice_first")
        self.assertEqual([t["key"] for t in spec["topics"]], [1, 2, 3, 3, 4])
        self.assertEqual([t["takes"] for t in spec["topics"]], [[1], [2], [3], [3, 4], [5]])
        self.assertEqual(audit["timeline"][3]["join"], "continue")

    def test_semantic_table_and_draft_preserve_two_continuous_audio_runs(self):
        cfg = replace(Settings.from_env(), work_root=self.root, draft_root=self.root / "draft")
        if not cfg.ffmpeg_exe or not cfg.ffprobe_exe:
            self.skipTest("需要 FFmpeg")
        cfg.draft_root.mkdir()
        job = self.root / "input.json"
        job.write_text(self.job.model_dump_json(), encoding="utf-8")
        form = SeriesFacts(content_type="decision", facts=self.facts)
        result = assemble(cfg, str(job), form, dry_run=False)
        self.assertTrue(result["success"], result)
        self.assertEqual([r["takes"] for r in result["topics"]], [[1], [2], [3], [3, 4], [5]])
        table = Path(result["script_table_path"]).read_text(encoding="utf-8")
        for label in ("## 内容分镜", "## 原片取段", "## 取段接话", "分镜 4 内接话", "视线、手势和尾音"):
            self.assertIn(label, table)
        self.assertNotIn("跨镜接话", table)
        counts = result["speaker_review"]["readback"]
        self.assertEqual((counts["pictures"], counts["stems"]), (6, 2))
        points = [j for j in result["checks"]["listen"] if "same_topic_splice" in j["issues"]]
        self.assertEqual(len(points), 1)
        self.assertEqual(points[0]["right"]["source_id"], "b")
        copy = replay(cfg, result["lock_path"], dry_run=False)
        self.assertTrue(copy["success"], copy)
        self.assertEqual(copy["topics"], result["topics"])
        self.assertEqual(copy["speaker_review"], result["speaker_review"])
        self.assertNotEqual(copy["draft_path"], result["draft_path"])

    def test_bad_boundaries_and_style_injection_are_rejected(self):
        for invalid in ([3], [4, 4], [5], [4, 3]):
            self.facts[2]["subtopics"] = invalid
            with self.assertRaisesRegex(NeedsReview, "子主题"):
                self.compile()
        with self.assertRaises(ValidationError):
            Fact(role="claim", source_id="a", first=1, topic=True)
        with self.assertRaises(ValidationError):
            Fact(role="claim", source_id="a", first=1, transition="flash")

    def test_recipes_must_keep_a_coherent_topic_together_and_in_order(self):
        self.facts[4]["topic"] = 2
        with self.assertRaisesRegex(NeedsReview, "拆开"):
            self.compile()
        self.facts[4]["topic"] = 4
        self.facts[1]["topic"] = 1
        with self.assertRaisesRegex(NeedsReview, "逆转"):
            self.compile("rule_first")

    def test_one_episode_number_cannot_hide_a_new_explicit_question(self):
        for f in self.facts:
            f["topic"] = 1
        with self.assertRaisesRegex(NeedsReview, "重新提问"):
            self.compile()
        with self.assertRaises(NeedsReview):
            self.compile("test_first")

    def test_plain_and_editor_locked_still_do_not_enlist_director(self):
        for override in ({"motion": "still"}, {"captions": "plain"}):
            self.job = Intake.model_validate({**self.job.model_dump(), "overrides": override})
            spec, audit = self.compile()
            self.assertEqual(audit["modules"]["motion"], "still")
            self.assertNotIn("speaker_edit", spec)
        self.job = Intake.model_validate(
            {**self.job.model_dump(), "overrides": {"captions": "plain", "motion": "speaker"}}
        )
        with self.assertRaises(NeedsReview):
            self.compile()

    def test_cut_within_topic_does_not_receive_a_fresh_title_sound_or_push(self):
        row = {
            "role": "question",
            "frames": [90, 150],
            "topic": 2,
            "join": "continue",
            "scene": 2,
            "continuous_source": False,
            "source_frames": [0, 60],
        }
        plan = _direct(self.job, row, [{"start_ms": 0, "text": "车队该买车还是租车？"}])
        self.assertEqual([plan[k] for k in ("tags", "hits", "stress")], [[], [], []])

    def test_only_the_literal_short_question_can_open_on_both_choices(self):
        row = {
            "role": "question",
            "frames": [0, 90],
            "topic": 1,
            "join": "opening",
            "scene": 1,
            "continuous_source": False,
            "source_frames": [0, 90],
        }

        def plan(text):
            return _direct(self.job, row, [{"start_ms": 120, "text": text}])

        start = plan("车队是要买车，还是要租车？")
        self.assertEqual(start["tags"][0]["kind"], "choice")
        self.assertEqual(start["tags"][0]["options"], ["买车", "租车"])
        for text in ("车队该租车还是买车？", "车队有钱就买车还是租车？", "车队不买车还是租车？", "车队今天买车明天租车。", "只有车队该买车还是租车？"):
            self.assertNotIn("choice", [t["kind"] for t in plan(text)["tags"]])
        row["join"] = "new_topic"
        self.assertNotIn("choice", [t["kind"] for t in plan("车队该买车还是租车？")["tags"]])

    def test_one_voice_gain_per_continuous_recording_and_no_ramp_inside_speech(self):
        spec, audit = self.compile()
        levels = {
            "integrated_lufs": -24.0,
            "true_peak_dbtp": -2.7,
            "channel_rms_dbfs": [None, -24.0],
            "single_active_channel": "right",
        }
        with patch("jianying_ai_mcp.series_finish.dialogue_levels", return_value=levels) as analyse:
            _voice(self.settings, spec["beats"], audit["timeline"])
        self.assertEqual(analyse.call_count, 2)
        self.assertEqual([r["audio"]["takes"] for r in audit["timeline"]], [[1, 3]] * 3 + [[4, 5]] * 2)
        self.assertEqual([i for i, b in enumerate(spec["beats"]) if b.get("dialogue_fade_out")], [2])
        self.assertEqual([i for i, b in enumerate(spec["beats"]) if b.get("dialogue_fade_in")], [3])
        self.assertTrue(all(b["volume"] == 1 and b["dialogue_channel"] == "right" for b in spec["beats"]))

    def test_word_clock_source_binding_is_enforced(self):
        path = self.root / "source.json"
        for source, words in (
            (OTHER, []),
            (VIDEO, [{"start_ms": 10, "end_ms": 1, "text": "甲"}]),
            (VIDEO, [{"start_ms": 5, "end_ms": 8, "text": "甲"}, {"start_ms": 1, "end_ms": 2, "text": "乙"}]),
        ):
            path.write_text(json.dumps({"source": source, "cues": [{"words": words}]}), encoding="utf8")
            with self.assertRaises(NeedsReview):
                _word_track(Path(VIDEO), str(path))

    def test_stereo_uses_an_unbroken_stem_without_discarding_a_channel(self):
        spec, audit = self.compile()
        levels = {
            "integrated_lufs": -22.0,
            "true_peak_dbtp": -3.0,
            "channel_rms_dbfs": [-21.0, -22.0],
            "single_active_channel": None,
        }
        with patch("jianying_ai_mcp.series_finish.dialogue_levels", return_value=levels):
            _voice(self.settings, spec["beats"], audit["timeline"], speaker=True)
        self.assertTrue(all(b.get("dialogue_stem") for b in spec["beats"]))
        self.assertTrue(all("dialogue_channel" not in b and "volume" not in b for b in spec["beats"]))
        self.assertEqual([i for i, b in enumerate(spec["beats"]) if b.get("dialogue_fade_out")], [2])
        self.assertEqual([i for i, b in enumerate(spec["beats"]) if b.get("dialogue_fade_in")], [3])

    def test_review_asymmetric_stereo_once_per_run_and_retain_both_channels(self):
        spec, audit = self.compile()
        levels = dict(integrated_lufs=-22., true_peak_dbtp=-2., channel_rms_dbfs=[-41., -21.],
                      single_active_channel=None, channel_review={"rms_gap_db": 20, "louder": "right"})
        with patch("jianying_ai_mcp.series_finish.dialogue_levels", return_value=levels):
            _voice(self.settings, spec["beats"], audit["timeline"], speaker=True)
        flagged = [r["audio"]["takes"] for r in audit["timeline"] if "channel_review" in r["audio"]]
        self.assertEqual(len(flagged), len({tuple(r["audio"]["takes"]) for r in audit["timeline"]}))
        self.assertTrue(all("dialogue_channel" not in b and "volume" not in b for b in spec["beats"]))

    def test_clock_requires_selected_utterances_not_just_the_sidecar_filename(self):
        cues = [
            {"start_ms": 200, "end_ms": 1200, "text": "临时用车"},
            {"start_ms": 1500, "end_ms": 3000, "text": "先看使用时长"},
        ]
        self.assertTrue(_timing_coverage(cues, cues))
        for words in (
            [],
            cues[:1],
            [cues[0], {**cues[1], "text": "下一批货"}],
            [cues[0], {**cues[1], "start_ms": 2500}],
        ):
            self.assertFalse(_timing_coverage(cues, words))

    def test_verified_library_accent_requires_a_short_wave_and_matching_receipt(self):
        ident = "d" * 32
        path = self.root / "downloads" / f"{ident}.wav"
        path.parent.mkdir()
        receipt = self.root / "candidates" / f"{ident}.json"
        receipt.parent.mkdir()
        with wave.open(str(path), "wb") as f:
            f.setparams((1, 2, 48000, 0, "NONE", ""))
            pulse = np.zeros(24000, dtype="<i2")
            pulse[4800] = 24000
            f.writeframes(pulse.tobytes())
        asset = {"rights": "cleared", "source": str(path), "resource_key": "123456"}

        def read(**overrides):
            return _accent_source(
                Intake.model_validate({**self.job.model_dump(), "accent": {**asset, **overrides}})
            )

        self.assertIsNone(read())
        receipt.write_text(
            json.dumps(
                dict(
                    candidate_id=ident, resource_key="123456", asset_type="sound", acquisition="official_audio_cdn"
                )
            ),
            encoding="utf8",
        )
        self.assertIsNone(read(rights="unknown"))
        self.assertIsNone(read(resource_key="654321"))
        self.assertEqual(read()[:3], (receipt, 3, 15))
        path.write_bytes(b"corrupt")
        self.assertIsNone(read())

    def test_pcm_copy_keeps_the_active_channel_and_cache_is_channel_aware(self):
        settings = replace(Settings.from_env(), work_root=self.root)
        if not settings.ffmpeg_exe:
            self.skipTest("需要 FFmpeg")
        path = self.root / "camera.wav"
        pcm = np.zeros((48000, 2), dtype="<i2")
        pcm[:, 1] = np.rint(16000 * np.sin(np.arange(48000) * 0.07))
        with wave.open(str(path), "wb") as f:
            f.setparams((2, 2, 48000, 0, "NONE", ""))
            f.writeframes(pcm.tobytes())
        raw = extract_audio_range(settings, path, 0.25, 0.75)
        centered = extract_audio_range(settings, path, 0.25, 0.75, channel="right")
        self.assertNotEqual(raw["path"], centered["path"])
        with wave.open(centered["path"], "rb") as f:
            output = np.frombuffer(f.readframes(f.getnframes()), dtype="<i2").reshape(-1, 2)
        np.testing.assert_array_equal(output[:, 0], pcm[12000:36000, 1])
        np.testing.assert_array_equal(output[:, 1], output[:, 0])
        with self.assertRaises(ValueError):
            extract_audio_range(settings, path, 0, 1, channel="mix")

    def test_overlap_needs_a_passage_and_complementary_takes_are_allowed(self):
        clips = read_clips(self.settings, self.job, SeriesFacts(content_type="decision", facts=self.facts))
        a, b = clips[2:4]
        common = "每次出车都要先登记日期和用车人再确认里程数"
        self.assertTrue(_repeat_at_splice(replace(a, text="先按月租。" + common), replace(b, text=common + "记下路线。")))
        self.assertFalse(_repeat_at_splice(replace(a, text=common), replace(b, text="每次出车都要先登记出发地和时间。")))
        self.assertFalse(_repeat_at_splice(replace(a, text=common), replace(b, text=common, role="condition")))

    def test_only_a_repeated_subject_introduction_can_be_removed(self):
        write_srt(self.srt, ["车队该买车还是租车？", "短期按月租。", "先说旺季，", "旺季随时加车。"])
        self.facts[2]["subtopics"] = []
        _, audit = self.compile()
        self.assertEqual(audit["timeline"][2]["first"], 4)
        self.assertEqual(audit["timeline"][2]["requested"], [3, 4])
        self.facts[2]["quote"] = "先说旺季，旺季随时加车。"
        self.assertEqual(self.compile()[1]["timeline"][2]["first"], 3)

    def test_orphan_list_number_needs_quiet_word_onset_and_preserves_the_source(self):
        write_srt(self.srt, ["车队该买车还是租车？", "短期按月租。", "第二，先试用，", "满意再付钱。"])
        old = self.srt.read_bytes()
        evidence = self.root / "words.json"
        words = [
            dict(text=t, start_ms=a, end_ms=b)
            for t, a, b in [("第二", 4200, 4900), ("先", 5000, 5300), ("试用", 5300, 5800)]
        ]
        evidence.write_text(json.dumps({"source": VIDEO, "cues": [{"words": words}]}), encoding="utf8")
        data = self.job.model_dump()
        data["source_subtitles"][0]["word_timing_path"] = str(evidence)
        job = Intake.model_validate(data)
        cfg = replace(self.settings, ffmpeg_exe=Path("ffmpeg"))
        facts = SeriesFacts(content_type="decision", facts=self.facts)
        clips = read_clips(cfg, job, facts)
        with patch("jianying_ai_mcp.series_finish._edge_level", return_value=-52.0) as level:
            updated, inputs, notes = isolated_ordinal(cfg, job, facts, clips, self.root)
            self.assertEqual(set(inputs), {str(self.srt), str(evidence)})
            self.assertIn("5000", notes[0])
            prepared = read_clips(cfg, updated, facts)
            self.assertEqual(prepared[2].text, "先试用，满意再付钱。")
            self.assertEqual(prepared[2].start_frame, 145)
            self.assertEqual(self.srt.read_bytes(), old)
            level.return_value = -21.0
            self.assertIs(isolated_ordinal(cfg, job, facts, clips, self.root)[0], job)
            facts.facts[2].quote = clips[2].text
            level.return_value = -52.0
            self.assertIs(isolated_ordinal(cfg, job, facts, clips, self.root)[0], job)

    def test_loud_preroll_moves_only_in_unused_handle_not_into_a_cue(self):
        cfg = replace(self.settings, ffmpeg_exe=Path("ffmpeg"))
        rows = read_clips(cfg, self.job, SeriesFacts(content_type="decision", facts=self.facts))
        take = replace(rows[2], head_room=0)
        pcm = np.zeros((4800, 2))
        pcm[:1250, 1] = 0.2
        notes = []
        with patch("jianying_ai_mcp.series_finish._signal", return_value=pcm):
            (adjusted,) = clean_handles(cfg, [take], notes)
            self.assertEqual(adjusted.start_frame, take.start_frame + 3)
            self.assertLessEqual(adjusted.start_frame, take.cues[0]["start_ms"] * 30 / 1000)
            self.assertTrue(notes)
            self.assertEqual(clean_handles(cfg, [rows[1], take], [])[1], take)
            pcm[:, 1] = 0.25
            self.assertEqual(clean_handles(cfg, [take], []), [take])

    def test_asr_cut_can_be_loud_despite_an_acceptable_gap(self):
        spec, audit = self.compile()
        with patch("jianying_ai_mcp.series_finish._edge_level", side_effect=[-20.0, -60.0]) as measure:
            _inspect_splices(None, spec["beats"], audit["timeline"])
            self.assertEqual(measure.call_count, 2)
        report = audit["timeline"][3]["splice_audio"]
        self.assertEqual(report["status"], "review")
        (point,) = _listen_points(
            audit["timeline"], [], [{"scene": 4, "status": "ok", "join": "continue", "audio": report}]
        )
        self.assertEqual(point["issues"], ["check_word_edge", "same_topic_splice"])

    def test_editor_cannot_accelerate_a_static_or_covered_example(self):
        data = self.job.model_dump()
        data["overrides"] = {"motion": "still", "pace": "adaptive"}
        self.job = Intake.model_validate(data)
        with self.assertRaisesRegex(NeedsReview, "全屏主讲"):
            self.compile()


class DirectionTests(TestCase):
    def test_target_clock_hits_rendered_frame_without_moving_the_source(self):
        # Nearest microsecond rounding at frame 89 falls after the frame's native sample.
        cuts = [0, 5, 50, 89, 260, 371, 525, 722, 1404]
        clips = [_take("x", a, b, 10_000_000 + _clock(a)) for a, b in zip(cuts, cuts[1:])]
        original = [(s["source_start"], s["source_duration"]) for s in clips]
        _align_targets(clips)
        for s, a, b in zip(clips, cuts, cuts[1:]):
            self.assertEqual(s["start"], a * 1_000_000 // 30)
            self.assertEqual(s["start"] + s["duration"], b * 1_000_000 // 30)
        self.assertEqual(original, [(s["source_start"], s["source_duration"]) for s in clips])

    def test_only_a_quiet_moderate_splice_can_use_two_muted_selected_frames(self):
        for quiet, change, nearby, expected in [
            (False, 22, False, "cut"),
            (True, 5, False, "cut"),
            (True, 85, False, "cut"),
            (True, 22, True, "cut"),
            (True, 22, False, "soft_cut"),
        ]:
            shots = [
                {
                    "type": "video",
                    "name": "主画面",
                    "segments": [_take("a", 0, 119, 4_000_000), _take("b", 119, 239, 1_000_000)],
                }
            ]
            p = [
                _direction(0, 119, 1, "opening", frame_clock="floor"),
                _direction(119, 239, 1, "continue", frame_clock="floor", quiet_splice=quiet),
            ]
            images = [np.zeros((480, 270, 3), np.uint8) for _ in range(2)]
            images[1][310:] = change
            captions = [_caption(10), _caption(119 if nearby else 125)]
            with patch("jianying_ai_mcp.speaker_edit._sample", return_value=_faces()), patch(
                "jianying_ai_mcp.speaker_edit._edge_picture", side_effect=images
            ), patch("jianying_ai_mcp.speaker_edit.jianying_font_file", return_value=Path("present")):
                _, report = direct(p, shots, captions, {}, 1080, 1920, 30)
            self.assertEqual(report["splices"][0]["treatment"], expected)
            self.assertEqual([row["topic"] for row in report["camera"]], [1, 1])
            if expected == "cut":
                self.assertEqual(len(shots), 1)
                continue
            self.assertEqual(shots[-1]["name"], "同题接话")
            a, b = shots[-1]["segments"]
            self.assertEqual([a["source"], b["source"]], ["b", "a"])
            self.assertEqual(a["source_start"], 1_000_000)
            self.assertEqual(b["source_start"] + b["source_duration"], 4_000_000 + _clock(119))
            self.assertEqual(a["start"] + a["duration"], b["start"])
            self.assertEqual(b["start"], shots[0]["segments"][1]["start"])
            self.assertTrue(all(s["volume"] == 0 and s["clip"]["alpha"] == 0.14 for s in (a, b)))

    def test_short_gap_holds_only_previous_line_in_same_topic(self):
        def run(cuts, hold=8):
            cues = [dict(start_frame=a, end_frame=b) for a, b in [(100, 120), (128, 150), (159, 180)]]
            return pace_spoken_rows(cues, 90, 95, 95, {"cuts": cuts, "hold": hold})

        self.assertEqual([r["start_frame"] for r in run([])], [100, 128, 159])
        self.assertEqual([r["end_frame"] for r in run([])], [128, 150, 180])
        self.assertEqual([r["end_frame"] for r in run([34])], [120, 150, 180])
        self.assertEqual(run([38])[0]["end_frame"], 120)
        with self.assertRaises(ProductionError):
            run([], 9)

    def test_numbered_steps_use_native_marks_only_with_room_for_every_step(self):
        for second in (_faces(), []):
            tracks = [{"type": "video", "name": "主画面", "segments": [
                _take("front", 0, 150), _take("side", 150, 300)]}]
            plans = [_direction(0, 150, 1, "opening"), _direction(150, 300, 2, "new_topic")]
            for plan in plans:
                plan["role"] = "step"
            self.assertTrue(mark_steps(plans, 2))
            with patch("jianying_ai_mcp.speaker_edit._sample", side_effect=[_faces(), second]), patch(
                "jianying_ai_mcp.speaker_edit.jianying_font_file", return_value=Path("present")
            ):
                tags, report = direct(plans, tracks, [_caption(4), _caption(154)], {}, 1080, 1920, 30)
            self.assertEqual([tag["text"] for tag in tags], ["01  /  02", "02  /  02"] if second else [])
            self.assertEqual(len(report["marks"]), 2 if second else 0)
            self.assertEqual(report["extra_frames"], 72 if second else 0)

    def test_native_choice_is_one_short_mark_above_the_presenter(self):
        clip = _take("front", 0, 390)
        tracks = [{"type": "video", "name": "主画面", "segments": [clip]}]
        p = _direction(0, 390, 1, "opening")
        p["tags"] = [dict(kind="choice", text="车队", options=["买新车", "按月租"], at=0, end=78)]
        with patch("jianying_ai_mcp.speaker_edit._sample", return_value=_faces()), patch(
            "jianying_ai_mcp.speaker_edit.jianying_font_file", return_value=Path("present")
        ):
            tags, report = direct([p], tracks, [_caption(4)], {}, 1080, 1920, 30)
        self.assertEqual([t["text"] for t in tags], ["车队", "买新车", "按月租"])
        self.assertEqual([t["background"]["color"] for t in tags[1:]], ["#FFE264", "#7BFFDD"])
        self.assertTrue(all(t["clip"]["transform_y"] > 0.7 for t in tags))
        self.assertEqual(report["extra_frames"], 78)
        self.assertEqual(len(report["marks"]), 1)
        self.assertEqual(report["marks"][0]["layers"], 3)

    def test_intermediate_face_is_not_a_verified_splice_endpoint(self):
        for n, k in ((0, -1), (1, 0)):
            clips = [_take("before", 0, 120), _take("after", 120, 240)]
            shots = [{"type": "video", "name": "主画面", "segments": clips}]
            p = [_direction(0, 120, 1, "opening"), _direction(120, 240, 1, "continue")]
            faces = [_faces(), _faces()]
            faces[n][k][2].clear()
            with patch("jianying_ai_mcp.speaker_edit._sample", side_effect=faces), patch(
                "jianying_ai_mcp.speaker_edit.jianying_font_file", return_value=Path("present")
            ):
                _, report = direct(p, shots, [_caption(2), _caption(121)], {}, 1080, 1920, 30)
            self.assertEqual(report["splices"][0]["status"], "review")
            self.assertEqual(report["camera"][1]["action"], "original")

    def test_clock_change_keeps_source_boundaries_and_maps_all_program_events(self):
        beats = [
            {"kind": "talk", "text": "车队的临时订单可以考虑按月用车", "end": 4.0, "portrait_focus": False},
            {"kind": "talk", "text": "单程费用十二元，先保留原速", "end": 4.0, "portrait_focus": False},
        ]
        cues = [
            {"text": "车队需要临时用车", "start_ms": 100, "end_ms": 1700},
            {"text": "可以考虑按月用车", "start_ms": 2000, "end_ms": 3700},
        ]
        rows = [
            dict(
                source_id="a",
                topic=1,
                join="opening",
                continuous_source=False,
                role="claim",
                first=1,
                last=2,
                word_coverage=True,
                frames=[0, 120],
                speech_frame=3,
                speech_end_frame=111,
                source_frames=[0, 120],
                subtopics=[{"topic": 2, "frame": 60}],
            ),
            dict(
                source_id="a",
                join="new_topic",
                continuous_source=False,
                role="condition",
                first=1,
                last=2,
                word_coverage=True,
                frames=[120, 240],
                speech_frame=123,
                speech_end_frame=231,
                source_frames=[0, 120],
            ),
        ]
        beats[1]["text"] = "单程费用12元，先保留原速"
        spec = {"beats": beats}
        audit = {
            "timeline": rows,
            "topics": [{"frames": f} for f in ([0, 60], [60, 120], [120, 240])],
            "notes": [],
            "modules": {},
        }
        _pace(spec, audit, {"a": cues})
        self.assertEqual(beats[0]["speaker_frames"], 110)
        self.assertNotIn("speaker_frames", beats[1])
        self.assertEqual(rows[0]["source_frames"], [0, 120])
        self.assertEqual(rows[0]["subtopics"][0]["frame"], 55)
        self.assertEqual(rows[1]["speech_frame"], 113)
        self.assertEqual([t["frames"] for t in spec["topics"]], [[0, 55], [55, 110], [110, 230]])
        self.assertEqual(speaker_frames(beats[0], 120), 110)
        with self.assertRaises(ProductionError):
            speaker_frames({**beats[0], "speaker_frames": 80}, 120)
        timed = pace_spoken_rows(
            [dict(start_frame=140, end_frame=200, caption_group=140, word_reveals=[(170, 2)])], 110, 120, 110
        )
        self.assertEqual(
            timed[0], dict(start_frame=138, end_frame=192, caption_group=138, word_reveals=[(165, 2)])
        )
        shots = [_take("a", 0, 110)]
        shots[0]["source_duration"] = _clock(120)
        _topic_parts(shots, [{**rows[0], "tags": []}])
        self.assertEqual([c["source_duration"] for c in shots], [_clock(60)] * 2)
        self.assertEqual(shots[1]["source_start"], _clock(60))

    def test_one_off_secondary_hit_gets_temporal_confirmation(self):
        first = (0.37, 0.26, 0.63, 0.41)
        low = (0.55, 0.5, 0.76, 0.65)
        seq = [(f, (1920, 1080), [first]) for f in (0.05, 0.25, 0.5, 0.75, 0.96)]
        seq[2][2].append(low)
        with patch("jianying_ai_mcp.caption_faces.video_range_frames", return_value=[(0, None), (1, None)]), patch(
            "jianying_ai_mcp.caption_faces._detect", return_value=[first]
        ) as detect:
            self.assertEqual(_check_isolated_box({"source_duration": 4000000}, seq)[2][2], [first])
            detect.return_value = [first, low]
            self.assertEqual(_check_isolated_box({"source_duration": 4000000}, seq)[2][2], [first, low])

    def test_native_readback_rejects_lost_camera_keys_and_audible_camera(self):
        clip = _take("x.mp4", 0, 60)
        clip.update(volume=0, keyframes=[dict(property="uniform_scale", time=0, value=1.1)])
        manifest = {"tracks": [{"type": "video", "name": "主画面", "segments": [clip]}]}
        key = {"property_type": "KFTypeScaleX", "keyframe_list": [{"time_offset": 0, "values": [1.1]}]}
        seg = {
            "material_id": "id",
            "volume": 0,
            "clip": {"transform": {"x": 0, "y": 0}},
            "source_timerange": {"start": 0, "duration": 2000000},
            "target_timerange": {"start": 0, "duration": 2000000},
            "common_keyframes": [key],
        }
        content = {
            "materials": {"videos": [{"id": "id", "path": "x.mp4"}]},
            "tracks": [{"name": "主画面", "segments": [seg]}],
        }
        self.assertEqual(readback(content, manifest)["keys"], 1)
        seg["volume"] = 1.0
        with self.assertRaisesRegex(ValueError, "音量"):
            readback(content, manifest)
        seg["volume"] = 0
        seg["common_keyframes"] = []
        with self.assertRaisesRegex(ValueError, "关键帧"):
            readback(content, manifest)

    def test_shared_page_preserves_authored_breaks_and_never_guesses_timing(self):
        text = "同时\n核对这笔货款记录\n检查采购单\n核对日期"
        cue = {"text": text, "start_ms": 0, "end_ms": 5000}
        words = [
            {"text": t, "start_ms": a, "end_ms": b}
            for t, a, b in zip(text.splitlines(), [0, 400, 2400, 3700], [400, 2400, 3700, 5000])
        ]
        pages = _pages(cue, words, [])
        self.assertEqual([p["start_ms"] for p in pages], [0, 2400, 3700])
        self.assertEqual(pages[0]["text"], "同时\n核对这笔货款记录")
        self.assertEqual(_pages(cue, [], []), [cue])
        self.assertEqual(_pages(cue, words, ["记录检查"])[0]["end_ms"], 3700)
        self.assertEqual(_pages(cue, [{"text": "无关", "start_ms": 0, "end_ms": 1}], []), [cue])

    def test_affirmative_pair_is_a_recap_not_a_leak_or_negated_fragment(self):
        terms = ["甲方定标准", "乙方做排期"]
        texts = ["项目里甲方定标准，", "乙方做排期。", "核对完再动工。"]
        tag = _paired_claim(texts, terms, [5, 56, 106], 160)
        self.assertEqual((tag["text"], tag["second"], tag["at"]), (*terms, 106))
        self.assertIsNone(_paired_claim(["不是" + texts[0], *texts[1:]], terms, [5, 56, 106], 160))
        self.assertIsNone(_paired_claim(texts, terms, [5, 56, 106], 120))
        self.assertIsNone(_paired_claim(texts[:2], terms, [5, 56], 160))

    def test_ambiguous_face_and_sole_face_are_protected(self):
        face = (0.35, 0.2, 0.65, 0.4)
        hand = (0.3, 0.71, 0.45, 0.84)
        with patch("jianying_ai_mcp.caption_faces._confirm_lower_box", return_value=False) as confirm:
            self.assertEqual(_speaker_boxes(None, [hand]), [hand])
            self.assertEqual(_speaker_boxes(None, [face, face]), [face, face])
            confirm.assert_not_called()
            self.assertEqual(_speaker_boxes(None, [hand, face]), [face])
            confirm.return_value = True
            self.assertEqual(_speaker_boxes(None, [face, hand]), [face, hand])
        self.assertIsNone(_subject([(i, (1920, 1080), [face, face]) for i in (0.0, 0.5, 1.0)]))

    def test_parallel_time_conditions_require_two_unique_spoken_phrases(self):
        row = dict(role="evidence", first=2, subtopics=[dict(first_cue=3), dict(first_cue=5)])
        cues = [{"text": s} for s in ["怎么安排？", "旺季的时候，", "可以租车。", "淡季的时候就退。"]]
        self.assertEqual(_parallel_conditions(row, cues), ["旺季", "淡季"])
        self.assertFalse(_parallel_conditions(dict(row, role="claim"), cues))
        for ambiguous in ("旺季的时候", "不忙的时候", "淡季的时候吗？", "没有第二个条件"):
            self.assertFalse(_parallel_conditions(row, [*cues[:-1], {"text": ambiguous}]))

    def test_real_caption_protection_leaves_example_and_adjacent_talk_separate(self):
        from jianying_ai_mcp.caption_faces import _text_box, protect_captions
        from jianying_ai_mcp.episode_broll import broll_tracks
        from jianying_ai_mcp.scene_product import EXAMPLE_RECT
        scene = dict(style="example", topic=1, frames=[61, 181], product={"at": 33},
                     labels=["单品图", "场景图"], caption_band="below", move="alternatives")
        row = dict(source="pot.mp4", speaker_scene=scene, start_frame=61, end_frame=181,
                   source_start=0, source_duration_us=4_000_000,
                   layout={"kind": "scene_window", "rect": [0, 394/1920, 1, 810/1920]})
        for font in (Path("present"), None):
            camera = _take("a", 0, 220)
            tracks = [{"type": "video", "name": "主画面", "segments": [camera]}]
            panel = dict(_take("pot.mp4", 61, 181), panel_rect=EXAMPLE_RECT)
            with patch("jianying_ai_mcp.episode_broll.parse_media_info", return_value={"media_info": {"type": "video"}}), \
                 patch("jianying_ai_mcp.episode_broll.prepare_layout_panel", return_value=panel), \
                 patch("jianying_ai_mcp.scene_motion.motion_layers", return_value=([], [], [])):
                tracks.extend(broll_tracks(None, Path("."), [row], [(camera, False)], fps=30, width=1080, height=1920))
            plan = _direction(0, 220, 1, "new_topic", frame_clock="floor")
            captions = [_caption(n) for n in (9, 61, 94, 125, 185)]
            for item in captions:
                item["style"]["size"] = 12.
                item["clip"] = {"transform_y": -.12}
            cache = {}
            with patch("jianying_ai_mcp.speaker_edit._sample", return_value=_faces()), \
                 patch("jianying_ai_mcp.speaker_edit.jianying_font_file", return_value=font):
                direct([plan], tracks, captions, cache, 1080, 1920, 30, scenes=[scene])
            safety = protect_captions(captions, tracks, 1080, 1920, cache=cache)
            self.assertFalse(safety["review"], safety)
            for item in captions[1:-1]:
                self.assertAlmostEqual((1-item["clip"]["transform_y"])*960, 1410)
                self.assertGreater(_text_box(item, 1080, 1920)[1], EXAMPLE_RECT[1]+EXAMPLE_RECT[3])
            for item in (captions[0], captions[-1]):
                self.assertLess((1-item["clip"]["transform_y"])*960, 1204)

    def test_subtopics_in_a_continuous_answer_share_the_camera_pose(self):
        clips = [_take("a", 0, 240, 6_000_000)]
        shots = [{"type": "video", "name": "主画面", "segments": clips}]
        plan = _direction(0, 240, 1, "new_topic", continuous_framing=True,
                          subtopics=[{"frame": 70, "topic": 2}, {"frame": 160, "topic": 3}])
        with patch("jianying_ai_mcp.speaker_edit._sample", side_effect=[_faces(), _faces(.52), _faces(.45)]):
            _, report = direct([plan], shots, [], {}, 1080, 1920, 30)
        self.assertEqual([p["action"] for p in report["camera"]], ["topic", "sustain", "sustain"])
        self.assertEqual([p["topic"] for p in report["camera"]], [1, 2, 3])
        for a, b in zip(clips, clips[1:]):
            self.assertEqual([k["value"] for k in a["keyframes"][-3:]],
                             [k["value"] for k in b["keyframes"][:3]])
            self.assertEqual(a["source_start"]+a["source_duration"], b["source_start"])

    def test_picture_only_subtopic_split_preserves_original_clock_and_duration(self):
        shots = [_take("same", 0, 145, 7_000_000)]
        plan = _direction(0, 145, 1, "opening", subtopics=[{"frame": 65, "topic": 2}])
        plans = _topic_parts(shots, [plan])
        self.assertEqual([p["join"] for p in plans], ["opening", "subtopic"])
        self.assertEqual(sum(s["source_duration"] for s in shots), _clock(145))
        self.assertEqual(shots[1]["source_start"], 7_000_000 + _clock(65))
        self.assertEqual(shots[0]["duration"], shots[1]["start"])
        with self.assertRaises(ProductionError):
            _topic_parts([_take("same", 0, 145)], [{**plan, "subtopics": [{"frame": 145, "topic": 2}]}])

    def test_joins_match_real_endpoints_without_repeating_opening_or_hiding_hands(self):
        clips = [_take("a", 0, 120, 5_000_000), _take("b", 120, 240, 3_000_000)]
        shots = [{"type": "video", "name": "主画面", "segments": clips}]
        p = [_direction(0, 120, 1, "opening"), _direction(120, 240, 1, "continue")]
        p[0]["tags"] = [
            dict(at=0, end=45, text="车队怎么选", kind="question"),
            dict(at=60, end=110, text="车队怎么选", kind="question"),
        ]
        captions = [_caption(8), _caption(125)]
        f1, f2 = _faces(), _faces(0.54)
        f1[-1] = _faces(0.52)[-1]
        f2[0] = _faces(0.51)[0]
        with patch("jianying_ai_mcp.speaker_edit._sample", side_effect=[f1, f2]), patch(
            "jianying_ai_mcp.speaker_edit.jianying_font_file", return_value=Path("present")
        ):
            tags, report = direct(p, shots, captions, {}, 1080, 1920, 30)
        self.assertEqual(report["splices"][0]["delta_px"], [0, 0])
        self.assertEqual(report["splices"][0]["status"], "aligned")
        self.assertEqual(report["camera"][1]["action"], "matched")
        self.assertEqual(len(set(report["camera"][1]["scale"])), 1)
        self.assertEqual(len(tags), 1)
        self.assertLessEqual(report["extra_frames"], 60)
        self.assertGreater(tags[0]["clip"]["transform_y"], 0.65)
        self.assertEqual(captions[0]["clip"], captions[1]["clip"])
        self.assertGreater(captions[0]["clip"]["transform_y"], -0.25)
        for clip in clips:
            self.assertEqual(clip["keyframes"][0]["time"], clip["source_start"])
            self.assertTrue(
                all(k["time"] < clip["source_start"] + clip["source_duration"] for k in clip["keyframes"])
            )

    def test_missing_face_or_missing_font_never_generates_a_title(self):
        p = [_direction(0, 240, 1, "opening")]
        p[0]["tags"] = [dict(at=0, end=45, text="车队怎么选", kind="question")]
        for samples, font in (([], Path("present")), (_faces(), None)):
            shots = [{"type": "video", "name": "主画面", "segments": [_take("a", 0, 240)]}]
            with patch("jianying_ai_mcp.speaker_edit._sample", return_value=samples), patch(
                "jianying_ai_mcp.speaker_edit.jianying_font_file", return_value=font
            ):
                tags, report = direct(p, shots, [_caption(8)], {}, 1080, 1920, 30)
            self.assertFalse(tags)
            if not samples:
                self.assertEqual(report["camera"][0]["action"], "original")

    def test_only_a_truly_empty_stereo_mic_is_centered(self):
        def detect(*pairs):
            return _channel_levels("\n".join(f"Peak level dB: {p}\nRMS level dB: {v}" for p, v in pairs))[
                "single_active_channel"
            ]

        mic = (-3, -24)
        self.assertEqual(detect(("-inf", "-inf"), mic), "right")
        self.assertEqual(detect(mic, (-80, -92)), "left")
        self.assertIsNone(detect(mic, (-32, -84)))
        self.assertIsNone(detect(mic, (-54, -55)))
        self.assertIsNone(detect(mic))
        self.assertIsNone(detect(mic, mic))
        self.assertIsNone(detect(mic, mic, mic))

    def test_one_centered_stem_across_continuous_picture_cuts(self):
        part = dict(
            source=VIDEO,
            volume=1.0,
            frames=30,
            channel="right",
            start_frame=0,
            first=120,
            fade_in=False,
            fade_out=False,
        )
        with patch("jianying_ai_mcp.storyboard.extract_audio_range", return_value={"path": "v.wav"}) as extract:
            tracks = _dialogue_tracks(
                None,
                [
                    part,
                    {**part, "first": 150, "start_frame": 30, "fade_out": True},
                    {**part, "first": 200, "start_frame": 60},
                ],
                30,
            )
        self.assertEqual([t["frames"] for t in tracks], [60, 30])
        self.assertTrue(tracks[0]["dialogue_fade_out"])
        self.assertEqual(extract.call_args_list[0].args[2:], (4.0, 6.0))
