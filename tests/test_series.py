from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from pydantic import ValidationError

from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.series import _caption_issues, _listen_points, assemble, assemble_batch, replay
from jianying_ai_mcp.series_assembly import NeedsReview, build_spec, read_clips, retain_breath
from jianying_ai_mcp.series_recipes import RECIPES, Intake, SeriesFacts, SeriesJob, rank_recipes


MEDIA = Path(__file__).resolve().parents[1] / "test_assets"
VIDEO = str(MEDIA / "compat_test_video.mp4")
OTHER = str(MEDIA / "compat_test_video_alt.mp4")
PROBE = {"media_info": {"type": "video", "has_audio": True, "duration": 8, "video_duration": 8}}


def form(*roles, content="decision", **extra):
    return SeriesFacts(content_type=content, facts=[
        {"source_id": "a", "first": i, "role": role} for i, role in enumerate(roles, 1)
    ], **extra)


def write_srt(path, lines):
    path.write_text("".join(f"{i}\n00:00:{(i-1)*2:02},200 --> 00:00:{i*2-1:02},800\n{line}\n\n"
                            for i, line in enumerate(lines, 1)), encoding="utf-8")


class AssemblyTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.srt = self.root / "speech.srt"
        write_srt(self.srt, ["库存该怎么查？", "库存先核对日期。", "入库记录里有日期。", "缺记录时先补单。"])
        self.data = {"series": "示例", "episode": "第一期", "subject": "库存", "title": "库存该怎么查",
                     "source_subtitles": [{"source_id": "a", "source": VIDEO,
                                           "transcript_srt_path": str(self.srt), "rights": "cleared"}]}
        self.job = Intake(**self.data)
        self.form = form("question", "claim", "evidence", "condition")
        self.visual = {"source": OTHER, "source_id": "a", "cue": 3, "anchor": "入库记录",
                       "adds": "日期栏显示实际批次", "rights": "cleared"}
        self.settings = Settings(self.root / "draft", self.root, None)
        self.probe = self.enterContext(patch("jianying_ai_mcp.series_assembly.parse_media_info", return_value=PROBE))

    def real_settings(self):
        cfg = replace(Settings.from_env(), work_root=self.root, draft_root=self.root / "drafts")
        if not cfg.ffmpeg_exe or not cfg.ffprobe_exe:
            self.skipTest("需要 FFmpeg")
        cfg.draft_root.mkdir()
        return cfg

    def job_path(self, name="in", **changes):
        path = self.root / (name + ".json")
        path.write_text(json.dumps({**self.data, **changes}, ensure_ascii=False), encoding="utf8")
        return str(path)

    def build(self, facts=None, **options):
        job = Intake(**{**self.data, **options})
        facts = facts or self.form
        clips = read_clips(self.settings, job, facts)
        pick = rank_recipes(facts.content_type, clips, job.subject, [])[0]
        return build_spec(self.settings, job, clips, pick, "示例")

    def test_agent_cannot_set_design_permissions_or_arbitrary_text(self):
        for key in ("recipe", "rights", "mix", "html", "overrides", "bgm"):
            with self.assertRaises(ValidationError):
                SeriesFacts(**self.form.model_dump(), **{key: "x"})
        for edit in ({"first": 9}, {"last": 0}, {"source_id": "other"}, {"quote": "全网最低价"},
                     {"first": 2}, {"last": 3}):
            with self.subTest(edit), self.assertRaises(ValueError):
                data = self.form.model_dump()
                data["facts"][0].update(edit)
                self.build(SeriesFacts(**data))

    def test_required_facts_and_source_permission_fail_closed(self):
        for f in (form("claim"), form("question", "evidence"), form("question", "claim", "evidence", needs_cta=True),
                  form("question", "claim", "evidence", "cta")):
            p = self.root / "in.json"
            p.write_text(self.job.model_dump_json(), encoding="utf8")
            result = assemble(self.settings, str(p), f)
            self.assertFalse(result["success"])
            self.assertIsNone(result["draft_path"])
        self.data["source_subtitles"][0].pop("rights")
        with self.assertRaises(NeedsReview):
            self.build()

    def test_fit_then_history_then_stable_order(self):
        clips = read_clips(self.settings, self.job, self.form)
        first = rank_recipes("decision", clips, "库存", [])
        self.assertEqual([p["recipe"] for p in first], ["choice_first", "rule_first", "boundary_first", "test_first"])
        recent = [first[0]["signature"]]
        self.assertEqual(rank_recipes("decision", clips, "库存", recent)[0]["recipe"], "rule_first")
        self.assertEqual(rank_recipes("decision", clips, "怎么查", recent)[0]["recipe"], "boundary_first")
        self.assertEqual(rank_recipes("decision", clips, "库存", []), first)
        self.assertEqual(rank_recipes("case", clips, "库存", []), [])

    def test_reviewed_actions_enable_other_speaking_recipes_and_respect_manual_or_real_proof(self):
        action = dict(source=OTHER, origin="provided", rights="cleared", anchors=["日期"],
                      adds="包装上日期在批号右侧", subject_box=[.42, .15, .60, .75],
                      explains=dict(kind="detail", anchor="日期", detail="在批号右侧"))
        for f in [form("claim", "step", "result", content="tutorial"),
                  form("result", "claim", "evidence", content="case"),
                  form("myth", "claim", "evidence", content="correction")]:
            self.assertEqual(self.build(f)[1]["modules"]["motion"], "still")
            self.assertEqual(self.build(f, illustrations=[dict(action, anchors=["日期", "没有提到的细节"])])
                             [1]["modules"]["motion"], "still")
            self.assertEqual(self.build(f, illustrations=[action])[1]["modules"]["motion"], "speaker")
            for overrides in ({"motion": "still"}, {"captions": "plain"}, {"picture": "camera"}):
                result = self.build(f, illustrations=[action], overrides=overrides)
                self.assertEqual(result[1]["modules"]["motion"], "still")
        _, audit = self.build(form("result", "claim", "evidence", content="case"),
                              illustrations=[action], visuals=[self.visual])
        self.assertEqual(audit["modules"]["picture"], "proof")
        self.assertEqual(audit["modules"]["motion"], "still")

    def test_missing_promise_suggests_authorized_source_locations_without_substitution(self):
        other = self.root / "extra.srt"
        write_srt(other, ["库存变动后，", "先查批次。", "再复核。"])
        alt = dict(source_id="b", source=OTHER, transcript_srt_path=str(other), rights="cleared")

        def check(source):
            location = self.job_path(required_terms={"claim": ["库存变动", "先查批次"]},
                                     source_subtitles=self.data["source_subtitles"] + [source])
            result = assemble(self.settings, location, self.form, dry_run=False)
            self.assertFalse(result["success"])
            self.assertIsNone(result["draft_path"])
            self.assertEqual(result["recheck"]["role"], "claim")
            return result["recheck"]["matches"]

        self.assertEqual(check({**alt, "rights": "denied"}), [])
        self.assertEqual(check(alt), [{"source_id": "b", "cue_numbers": [1, 2], "start_ms": 200, "end_ms": 3800}])
        write_srt(other, ["库存变动后，", "重新来", "先查批次。"])
        self.assertEqual(check(alt), [])

    def test_listen_points_include_both_source_clocks_without_duplicate_joins(self):
        timeline = [{"source_id": "a", "source_frames": [60, 90], "frames": [0, 30]},
                    {"source_id": "b", "source_frames": [15, 75], "frames": [30, 90]},
                    {"source_id": "c", "source_frames": [30, 60], "frames": [90, 120]}]
        sync = [{"scene": 2, "issues": ["cut_crosses_cue"]}]
        joins = [{"scene": 2, "status": "review"}, {"scene": 3, "status": "continuous_source"}]
        left, right = _listen_points(timeline, sync, joins)
        self.assertEqual([left["at"], right["at"]], [1, 3])
        self.assertEqual(left["issues"], ["cut_crosses_cue", "review"])
        self.assertEqual(right["issues"], ["cut_crosses_cue"])
        self.assertEqual(left["left"], {"source_id": "a", "at": 3})
        self.assertEqual(left["right"], {"source_id": "b", "at": .5})
        self.assertEqual(_listen_points(timeline, [], joins[1:]), [])

    def test_only_generic_question_lead_is_removable_and_quote_pins_the_range(self):
        f = SeriesFacts(content_type="decision", facts=[
            dict(role="question", source_id="a", first=1, last=3),
            dict(role="claim", source_id="a", first=4),
        ])
        job = Intake(**self.data, required_terms={"question": ["怎么查"]})
        rows = ["今天说个问题，", "库存怎么查？", "有人还在问，", "先核对日期。"]
        write_srt(self.srt, rows)
        c = read_clips(self.settings, job, f)[0]
        self.assertEqual((c.first, c.last, c.text, c.requested), (2, 2, rows[1], (1, 3)))
        f.facts[0].quote = "".join(rows[:3])
        self.assertIsNone(read_clips(self.settings, job, f)[0].requested)
        f.facts[0].quote = None
        for lead in ("如果库存不足就会有这个问题，", "仓库有两套账。", "另一个问题？"):
            write_srt(self.srt, [lead, *rows[1:]])
            self.assertIsNone(read_clips(self.settings, job, f)[0].requested)
        job.required_terms["claim"] = ["核对", "单据"]
        with self.assertRaisesRegex(NeedsReview, "限定词"):
            read_clips(self.settings, job, f)

    def test_roles_cannot_invent_or_drop_a_qualifier_or_action(self):
        with self.assertRaises(NeedsReview):
            self.build(required_terms={"condition": ["缺记录", "其他条件"]})
        with self.assertRaises(NeedsReview):
            self.build(required_terms={"claim": []})
        f = form("question", "claim", "evidence", "cta", needs_cta=True)
        spec, audit = self.build(f)
        self.assertEqual(audit["timeline"][-1]["role"], "cta")
        self.assertEqual(spec["beats"][-1]["text"], "缺记录时先补单。")
        write_srt(self.srt, ["库存永远不会变。", "库存核对日期。", "重新来", "缺记录先补单。"])
        with self.assertRaisesRegex(NeedsReview, "重录"):
            self.build()
        write_srt(self.srt, ["库存永远不会变。", "库存核对日期。", "每天有出库记录。", "缺记录先补单。"])
        clips = read_clips(self.settings, self.job, form("myth", "claim", "evidence", content="correction"))
        self.assertEqual([p["recipe"] for p in rank_recipes("correction", clips, "库存", [])], ["fix_first"])

    def test_unavailable_music_and_manual_conflicts(self):
        for rights in ("denied", "unknown", "cleared"):
            music = {"source": str(self.root / "missing.mp3"), "rights": rights}
            spec, audit = self.build(music=music)
            self.assertNotIn("bgm", spec)
            self.assertEqual(audit["modules"]["sound"], "voice")
            with self.assertRaises(NeedsReview):
                self.build(music=music, overrides={"sound": "ducked"})
        for override in ({"motion": "pair_reveal"}, {"picture": "proof"}, {"card": "compare"}):
            with self.assertRaises(NeedsReview):
                self.build(overrides=override)
        bad = assemble(self.settings, self.job_path(overrides={"recipe": "show_first"}), self.form)
        self.assertFalse(bad["success"])
        self.assertIsNone(bad["draft_path"])

    def test_tutorial_preserves_mixed_action_order_and_never_hides_a_missing_operation(self):
        f = form("claim", "operation", "step", "result", content="tutorial")
        with self.assertRaises(NeedsReview):
            self.build(f)
        visual = {**self.visual, "anchor": "核对日期", "cue": 2, "protect": [.1, .2, .4, .6]}
        spec, audit = self.build(f, visuals=[visual])
        self.assertEqual([row["role"] for row in audit["timeline"]], ["claim", "operation", "step", "result"])
        self.assertEqual(spec["beats"][1]["caption"]["keywords"], [])
        self.assertEqual(audit["modules"]["picture"], "operation")
        self.assertNotIn("bgm", spec)

    def test_ordinary_insert_never_substitutes_for_a_protected_tutorial_step(self):
        facts = form("claim", "question", "step", "result", content="tutorial")
        marked = {**self.visual, "protect": [.15, .35, .75, .8]}
        for images in ([self.visual, marked], [marked, self.visual]):
            spec, audit = self.build(facts, visuals=images)
            row = next(r for r in audit["timeline"] if r["role"] == "step")
            self.assertEqual(row["protect"], marked["protect"])
            self.assertIn(marked["protect"], spec["beats"][row["scene"] - 1]["caption"]["avoid"])
        with self.assertRaisesRegex(NeedsReview, "完整操作镜头"):
            self.build(facts, visuals=[self.visual, {**marked, "rights": "denied"}])

    def test_each_format_has_two_meaningfully_different_orders(self):
        roles = {"decision": ("question", "claim", "evidence", "condition"),
                 "tutorial": ("question", "claim", "step", "result"),
                 "case": ("result", "evidence", "claim", "condition"),
                 "correction": ("myth", "claim", "evidence", "condition"),
                 "demo": ("result", "question", "operation", "claim")}
        self.assertEqual({r.content for r in RECIPES}, set(roles))
        for content, items in roles.items():
            with self.subTest(content):
                clips = read_clips(self.settings, self.job, form(*items, content=content))
                ranked = rank_recipes(content, clips, "库存", [])
                self.assertIn(len(ranked), (2, 4))
                self.assertNotEqual(ranked[0]["order"], ranked[1]["order"])
                for row in ranked:
                    self.assertEqual(sorted(row["order"]), list(range(len(items))))

    def test_optional_insert_requires_relevance_duration_rights_and_new_information(self):
        for edit in ({"rights": "unknown"}, {"anchor": "海景"}, {"adds": "入库记录"}, {"source": VIDEO},
                     {"source": str(self.root / "missing.mp4")}, {"end_ms": 800}, {"cue": 1}):
            with self.subTest(edit):
                spec, audit = self.build(visuals=[{**self.visual, **edit}])
                self.assertEqual(spec["broll"], [])
                self.assertEqual(audit["modules"]["picture"], "camera")
                self.assertEqual(spec["auxiliary_sources"], "provided_only")
        spec, audit = self.build(visuals=[self.visual])
        self.assertEqual(audit["modules"]["picture"], "proof")
        self.assertEqual(spec["broll"][0]["source"], OTHER)
        self.assertEqual(round(spec["broll"][0]["at"] * 30), audit["timeline"][2]["speech_frame"])
        self.assertNotIn("bgm", spec)
        spec, _ = self.build(visuals=[self.visual], overrides={"picture": "camera"})
        self.assertFalse(spec["broll"])

    def test_only_existing_room_can_extend_a_join(self):
        clips = read_clips(self.settings, self.job, self.form)
        a = replace(clips[0], tail_room=2)
        b = replace(clips[1], source=clips[1].source.model_copy(update={"source": OTHER}), head_room=1)
        join = {"status": "needs_pause", "previous_scene": 1, "scene": 2, "target_ms": 480,
                "gap_ms": 250, "tail_ms": 250, "lead_ms": 0}
        first, second = retain_breath([a, b], [0, 1], [join])
        self.assertEqual((first.end_frame, second.start_frame), (a.end_frame + 2, b.start_frame - 1))
        self.assertEqual(first.cues, a.cues)
        self.assertEqual(second.text, b.text)
        self.assertEqual(retain_breath(clips, list(range(4)), [join]), clips)

    def test_batch_proxy_groups_ranges_by_original_and_keeps_scene_indices(self):
        from jianying_ai_mcp.storyboard import _batch_takes
        from threading import get_ident
        beats = [{"kind": "talk", "source": path, "start": 0, "end": end}
                 for path, end in ((VIDEO, 1), (OTHER, 7), (VIDEO, 3))]
        with patch("jianying_ai_mcp.storyboard.os.cpu_count", return_value=12), \
             patch("jianying_ai_mcp.storyboard._footage_beat",
                   side_effect=lambda _, raw, i, kind, **kw: (i, get_ident(), kw["upright"])) as prepare:
            result = _batch_takes(self.settings, beats)
            self.assertEqual(prepare.call_count, 3)
            self.assertEqual([result[i][0] for i in range(3)], [0, 1, 2])
            self.assertEqual(result[0][1], result[2][1])
            self.assertTrue(all(item[2] for item in result.values()))
            self.assertFalse(_batch_takes(self.settings, beats[::2]))
            self.assertFalse(_batch_takes(self.settings, [*beats, {"kind": "graphic"}]))
            with patch("jianying_ai_mcp.storyboard.os.cpu_count", return_value=4):
                self.assertFalse(_batch_takes(self.settings, beats))
            self.assertEqual(prepare.call_count, 3)

    def test_only_the_selected_order_gets_a_full_plan_and_tight_alternatives_are_excluded(self):
        from jianying_ai_mcp.video_script import plan_script
        cfg = self.real_settings()
        def planning(settings, brief, spec, **kw):
            if kw.get("rough_cut_only") and spec["beats"][1]["intent"] == "claim":
                return {"status": "dialogue_pause_required", "next_action": "复听", "dialogue_cut_review": {"joins": []}}
            return plan_script(settings, brief, spec, **kw)
        q = self.job_path(title="库存怎么查", subject="怎么查")
        with patch("jianying_ai_mcp.series.plan_script", side_effect=planning) as call:
            result = assemble(cfg, q, self.form)
            self.assertEqual(sum(not c.kwargs.get("rough_cut_only", False) for c in call.call_args_list), 1)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["recipe"], "test_first")
        self.assertEqual(result["alternatives"], ["rule_first"])
        record = json.loads(Path(result["lock_path"]).read_text(encoding="utf8"))
        self.assertEqual({row["recipe"] for row in record["excluded"]}, {"choice_first", "boundary_first"})

    def test_operation_is_mandatory_and_keeps_static_captions_out_of_the_way(self):
        f = form("question", "claim", "operation", "result", content="demo")
        region = [.2, .6, .8, .93]
        v = {**self.visual, "protect": region}
        for visuals in ([], [self.visual], [{**v, "rights": "denied"}]):
            with self.assertRaises(NeedsReview):
                self.build(f, visuals=visuals)
        for change in ({"picture": "camera"}, {"card": "compare"}, {"motion": "pair_reveal"},
                       {"sound": "ducked"}, {"captions": "focus"}):
            with self.subTest(change), self.assertRaises(NeedsReview):
                self.build(f, visuals=[v], overrides=change)
        spec, audit = self.build(f, visuals=[v])
        row = next(r for r in audit["timeline"] if r["role"] == "operation")
        camera = spec["beats"][row["scene"]-1]
        self.assertIn(region, camera["caption"]["avoid"])
        self.assertFalse(spec["multi_captions"])
        self.assertNotIn("point_overlay", camera)
        self.assertEqual(round(spec["broll"][0]["at"] * 30), row["frames"][0])
        self.assertEqual(audit["modules"]["motion"], "still")

    def test_card_requires_matching_spoken_measures_and_a_readable_ending(self):
        extra = self.root / "long.srt"
        extra.write_text("1\n00:00:00,200 --> 00:00:07,700\n库存需按同一口径计算。\n", encoding="utf8")
        write_srt(self.srt, ["库存如何？", "库存已有变化。", "甲本月同店销量10件。", "乙本月同店销量12件。"])
        data = form("question", "claim", "evidence", "evidence").model_dump()
        data["facts"].append({"source_id": "b", "role": "condition", "first": 1})
        self.data["source_subtitles"].append({"source_id": "b", "source": OTHER, "transcript_srt_path": str(extra),
                                              "rights": "cleared"})
        f = SeriesFacts(**data)
        pair = [dict(source_id="a", cue=i, label=label, metric="销量", unit="件", period="本月",
                     population="同店", value=value) for i, label, value in ((3, "甲", "10"), (4, "乙", "12"))]
        spec, audit = self.build(f, measures=pair)
        self.assertEqual(spec["beats"][-1]["recipe"], "compare")
        self.assertEqual(spec["beats"][-1]["voice"]["source"], OTHER)
        self.assertEqual(audit["modules"]["motion"], "pair_reveal")
        for change in ({"period": "上月"}, {"unit": "套"}, {"population": "全网"}, {"metric": "退货"},
                       {"value": "2"}, {"label": "甲"}, {"cue": 3}):
            with self.subTest(change):
                bad = [pair[0], {**pair[1], **change}]
                spec, audit = self.build(f, measures=bad)
                self.assertEqual(spec["beats"][-1]["kind"], "talk")
                self.assertEqual(audit["modules"]["card"], "none")
                with self.assertRaises(NeedsReview):
                    self.build(f, measures=bad, overrides={"card": "compare"})
        for claim in ("乙本月同店销量约12件。", "乙本月同店销量不是12件。", "乙本月同店销量12件至20件。",
                      "乙本月同店销量没到12件。", "乙本月同店销量预计12件。", "乙本月同店销量12件多。",
                      "乙本月同店销量比甲多12件。", "乙本月同店销量增长12件。"):
            write_srt(self.srt, ["库存如何？", "库存已有变化。", "甲本月同店销量10件。", claim])
            self.assertEqual(self.build(f, measures=pair)[1]["modules"]["card"], "none")
        write_srt(self.srt, ["库存如何？", "库存已有变化。", "甲本月同店销量10件。", "乙本月同店销量12件。"])
        extra.write_text(extra.read_text(encoding="utf8").replace("07,700", "01,700"), encoding="utf8")
        self.assertEqual(self.build(f, measures=pair)[1]["modules"]["card"], "none")

    def test_mcp_schema_is_narrow_and_nested(self):
        from jianying_ai_mcp.server import mcp
        manager = mcp._tool_manager
        single = manager.get_tool("assemble_series_episode").parameters
        self.assertEqual(set(single["properties"]), {"intake_path", "form", "dry_run"})
        self.assertTrue(single["properties"]["dry_run"]["default"])
        form = single["$defs"]["SeriesFacts"]
        self.assertEqual(set(form["properties"]),
                         {"facts", "content_type", "needs_cta", "candidate_id", "verified_readings"})
        self.assertFalse(form["additionalProperties"])
        self.assertFalse(single["$defs"]["Fact"]["additionalProperties"])
        self.assertIn("SeriesJob", manager.get_tool("assemble_series_batch").parameters["$defs"])
        self.assertIsNotNone(manager.get_tool("replay_series_episode"))

    def test_readback_requires_every_cue_in_order_with_one_frame_tolerance(self):
        script = {"video_script": {"scenes": [{"at": 0, "caption_cues": [{"text": "核对库存", "at": 1, "end": 3}]}]}}
        cue = {"text": "核对\n库存", "target_range_us": {"start": 1_033_333, "duration": 2_000_000}}
        result = {"caption_readback": [cue]}
        self.assertFalse(_caption_issues(script, result))
        for bad in ([], [cue, cue], [{**cue, "text": "改了"}],
                    [{**cue, "target_range_us": {"start": 1_100_000, "duration": 2_000_000}}]):
            self.assertTrue(_caption_issues(script, {"caption_readback": bad}))
        self.assertTrue(_caption_issues(script, {**result, "caption_overlap_review": {"peak_segments": 2}}))

    def test_native_readback_catches_words_pushed_into_a_product_image(self):
        script = {"video_script": {"scenes": [{"at": 0, "caption_cues": [{"text": "核对样品", "at": 1, "end": 3}]}]}}
        row = dict(text="核对样品", sizes=[15.2], position={"y": 1-1410/960},
                   target_range_us={"start": 1_000_000, "duration": 2_000_000})
        scene = dict(frames=[30, 150], caption_band="below")
        result = dict(caption_readback=[row], speaker_review={"illustrations": [scene]})
        self.assertFalse(_caption_issues(script, result))
        for y in (1132, 1230, 1810):
            row["position"]["y"] = 1-y/960
            self.assertIn("商品示例", _caption_issues(script, result)[0])
        row["target_range_us"]["start"] -= 33_333
        self.assertIn("商品示例", _caption_issues(script, result)[0])
        row.pop("position")
        self.assertTrue(_caption_issues(script, result))
        scene.pop("caption_band")  # A locked 1.9 example keeps its original layout.
        self.assertFalse(_caption_issues(script, result))

    def test_cfr_proxy_sampling_keeps_pixel_identity_and_originals_keep_timestamp_seeks(self):
        import cv2
        from jianying_ai_mcp.caption_faces import video_range_frames
        raw = {"source": VIDEO, "source_start": 200_000, "source_duration": 7_500_000}
        capture = cv2.VideoCapture(VIDEO)
        rate = capture.get(cv2.CAP_PROP_FPS)
        capture.release()
        self.assertGreater(rate, 0)
        self.assertEqual(rate, int(rate))
        positions = [.02, .06, .16, .16, .05, .78, .88]
        baseline = list(video_range_frames(raw, positions))
        self.assertEqual(len(baseline), len(positions))
        for fps in (int(rate), int(rate) + 1):
            with self.subTest(fps=fps):
                actual = list(video_range_frames({**raw, "_caption_proxy_fps": fps}, positions))
                self.assertEqual([pos for pos, _ in actual], positions)
                self.assertTrue(all((a == b).all() for (_, a), (_, b) in zip(baseline, actual)))

    def test_proxy_decoder_does_not_seek_repeatedly_or_change_an_originals_clock(self):
        import cv2
        from jianying_ai_mcp.caption_faces import video_range_frames
        for options, expected_seeks in (({}, 3), ({"_caption_proxy_fps": 30}, 1),
                                        ({"_caption_proxy_fps": 25}, 3)):
            with self.subTest(options=options), patch("jianying_ai_mcp.caption_faces.cv2.VideoCapture") as capture:
                reader = capture.return_value
                reader.get.side_effect = [30, 1, 7, 13]
                reader.read.return_value = True, object()
                reader.grab.return_value = True
                clip = {"source": VIDEO, "source_start": 0, "source_duration": 1_000_000, **options}
                self.assertEqual(len(list(video_range_frames(clip, [0, .2, .4]))), 3)
                seeks = [call for call in reader.set.call_args_list if call.args[0] == cv2.CAP_PROP_POS_MSEC]
                self.assertEqual(len(seeks), expected_seeks)
                reader.release.assert_called_once()

    def test_static_subtitles_can_break_at_a_predicate_without_a_fake_onset(self):
        from jianying_ai_mcp.caption_wrap import fit_caption_rows
        row = {"text": "如果你的库存已经明显不足", "start_frame": 3, "end_frame": 69}
        options = dict(width=1080, height=1920, size=11.5, serif=True, multi=False)
        rows, report = fit_caption_rows([row], **options)
        self.assertEqual(report[0]["status"], "explicit_lines")
        self.assertEqual(rows, [{**row, "text": "如果你的库存\n已经明显不足"}])
        _, report = fit_caption_rows([row], **options, terms=["库存已经"])
        self.assertEqual(report[0]["status"], "needs_phrasing")

    def test_real_operation_readback_must_clear_the_button_and_screen_edges(self):
        cfg = self.real_settings()
        f = form("question", "claim", "operation", "result", content="demo")
        for region, safe in (([.2, .6, .8, .93], True), ([0., 0., 1., 1.], False)):
            with self.subTest(region=region):
                p = self.job_path(visuals=[{**self.visual, "protect": region}])
                r = assemble(cfg, p, f, dry_run=False)
                self.assertEqual(r["success"], safe, r)
                if not safe:
                    self.assertEqual(r["status"], "caption_layout_required")
                    continue
                receipt = json.loads(Path(r["receipt_path"]).read_text(encoding="utf8"))
                rows = receipt["caption_readback"]
                caption = next(c for c in rows if "入库记录" in c["text"])
                self.assertTrue(.08 < (1 - caption["position"]["y"]) / 2 < .6)
                self.assertFalse(any(c["entrances"] for c in rows))
                self.assertFalse(receipt["caption_safety"]["review"])

    def test_short_complete_click_gets_a_visual_review_not_a_universal_duration_veto(self):
        cfg = self.real_settings()
        self.srt.write_text(self.srt.read_text(encoding="utf8").replace("05,800", "04,950")
                            .replace("入库记录里有日期。", "点入库记录。"), encoding="utf8")
        f = form("question", "claim", "operation", "result", content="demo")
        op = {**self.visual, "protect": [.2, .6, .8, .93]}
        result = assemble(cfg, self.job_path(visuals=[op]), f, dry_run=False)
        self.assertTrue(result["success"], result)
        self.assertTrue(any("短画面" in text for text in result["checks"]["screening"]))
        lock = json.loads(Path(result["lock_path"]).read_text(encoding="utf8"))
        step = next(t for t in lock["timeline"] if t["role"] == "operation")
        self.assertLess(step["insert"]["duration"], 1.5)
        self.assertEqual(round(step["insert"]["duration"] * 30), step["frames"][1] - step["frames"][0])
        self.assertFalse(assemble(cfg, self.job_path(visuals=[{**op, "end_ms": 500}]), f)["success"])

    def test_batch_preview_simulates_recency_skips_failures_and_leaves_no_draft_history(self):
        cfg = self.real_settings()
        jobs = [SeriesJob(intake_path=self.job_path(f"item{i}", episode=str(i)),
                          form=form("claim") if i == 2 else self.form) for i in (1, 2, 3)]
        batch = assemble_batch(cfg, jobs)
        self.assertFalse(batch["success"])
        self.assertEqual([r["success"] for r in batch["results"]], [True, False, True])
        a, _, b = batch["results"]
        self.assertNotEqual(a["recipe"], b["recipe"])
        self.assertLessEqual(len(a["alternatives"]), 2)
        self.assertFalse(list(cfg.draft_root.iterdir()))
        self.assertFalse(list((self.root / "production/series").glob("job-*/assembled.json")))
        self.assertEqual(assemble(cfg, jobs[2].intake_path, jobs[2].form)["recipe"], a["recipe"])

    def test_local_batch_uses_stable_cue_numbers_without_overwriting_corrections(self):
        from jianying_ai_mcp.asset_batch import get_media_batch_context
        from jianying_ai_mcp.storyboard import parse_subtitle_file
        cfg = self.real_settings()
        ident = "b" * 32
        directory = self.root / "media_batches" / ident
        directory.mkdir(parents=True)
        report = directory / "report.json"
        report.write_text(json.dumps({"transcript": parse_subtitle_file(self.srt)}), encoding="utf8")
        source = dict(source_id="a", media_path=VIDEO, analysis_report_path=str(report))
        (directory / "batch.json").write_text(json.dumps({"sources": [source], "frames": []}), encoding="utf8")
        original = directory / "source-0001.srt"
        original.write_text("编辑校对内容", encoding="utf8")
        hit = get_media_batch_context(cfg, ident, source_id="a", query="入库记录")["dialogue_evidence"][0]
        self.assertEqual(hit["cue_number"], 3)
        p = self.job_path(batch_id=ident, source_subtitles=[])
        self.assertFalse(assemble(cfg, p, self.form)["success"])
        p = self.job_path(batch_id=ident, source_subtitles=[], batch_rights="cleared")
        result = assemble(cfg, p, self.form)
        self.assertTrue(result["success"], result)
        self.assertEqual(original.read_text(encoding="utf8"), "编辑校对内容")
        inventory = json.loads(Path(result["lock_path"]).read_text(encoding="utf8"))["inputs"]
        self.assertTrue(any(path.endswith(".srt.json") for path in inventory))

    def test_unusable_catalogue_does_not_retime_a_tutorial_or_change_its_mix(self):
        cfg = self.real_settings()
        facts = form("claim", "step", "result", content="tutorial")
        write_srt(self.srt, ["库存要按批次记。", "先看入库单的日期。", "就能对上入库批次。"])
        item = dict(source=str(self.root/"missing.png"), origin="provided", rights="cleared",
                    anchors=["入库单", "日期"], adds="入库单日期在右侧第二列", subject_box=[.39, .22, .55, .75],
                    explains=dict(kind="detail", anchor="日期", detail="右侧第二列"))
        a = assemble(cfg, self.job_path(), facts)
        b = assemble(cfg, self.job_path("other.json", illustrations=[item]), facts)
        self.assertTrue(a["success"], a)
        self.assertTrue(b["success"], b)
        self.assertEqual(a["modules"], b["modules"])
        self.assertEqual(b["modules"]["motion"], "still")
        self.assertTrue(any("场景 1" in n for n in b["notes"]))
        original, fallback = [json.loads(Path(r["script_path"]).read_text(encoding="utf8")) for r in (a, b)]
        for key in ("beats", "broll", "bgm", "speaker_edit"):
            self.assertEqual(original.get(key), fallback.get(key))

    def test_provided_still_catalogue_compiles_and_replays_without_reopening_a_changed_shelf(self):
        from PIL import Image
        cfg = self.real_settings()
        image = self.root / "shipping.png"
        Image.new("RGB", (600, 700), "#ACD6D1").save(image)
        self.srt.write_text("1\n00:00:00,150 --> 00:00:01,260\n库存怎么查？\n\n"
                            "2\n00:00:01,620 --> 00:00:03,900\n先核对库存记录。\n\n"
                            "3\n00:00:04,250 --> 00:00:06,650\n入库单上有一行日期。\n\n", encoding="utf8")
        item = dict(source=str(image), origin="provided", rights="cleared", anchors=["入库单", "日期"],
                    adds="入库单日期在右侧第二列", subject_box=[.39, .22, .55, .75],
                    explains=dict(kind="detail", anchor="日期", detail="右侧第二列"))
        shelf = self.root / "shelf.json"
        shelf.write_text(json.dumps(dict(version=1, illustrations=[item])), encoding="utf8")
        location = self.job_path(illustration_catalog_path=str(shelf))
        result = assemble(cfg, location, form("question", "claim", "evidence"), dry_run=False)
        self.assertTrue(result["success"], result)
        self.assertEqual(result["checks"]["scene_review"]["illustrated_topics"], 1)
        self.assertIn("右侧第二列", result["checks"]["scene_review"]["watch"][0]["reason"])
        lock = json.loads(Path(result["lock_path"]).read_text(encoding="utf8"))
        self.assertIn(str(image), lock["inputs"])
        self.assertEqual(len(lock["scene_state"]), 1)
        self.assertTrue(lock["illustrations"][0]["reason"])
        shelf.write_text("{}", encoding="utf8")
        copy = replay(cfg, result["lock_path"], dry_run=False)
        self.assertTrue(copy["success"], copy)
        self.assertEqual(result["checks"]["scene_review"], copy["checks"]["scene_review"])
        altered = self.root / "changed-lock.json"
        lock["scene_state"][0]["style"] = "cutout"
        altered.write_text(json.dumps(lock), encoding="utf8")
        review = replay(cfg, str(altered))
        self.assertFalse(review["success"])
        self.assertEqual(review["status"], "scene_replay_review")
        self.assertTrue(review["review_required"])

    def test_real_planner_readback_replay_and_no_overwrite(self):
        cfg = self.real_settings()
        path = self.root / "in.json"
        path.write_text(self.job.model_dump_json(), encoding="utf8")
        with patch("jianying_ai_mcp.video_script.search_web_stock", side_effect=AssertionError), \
             patch("jianying_ai_mcp.video_script.export_draft_at_canvas", side_effect=AssertionError):
            result = assemble(cfg, str(path), self.form, dry_run=False)
            self.assertTrue(result["success"], result)
            self.assertGreater(result["caption_count"], 0)
            self.assertTrue(result["review_required"])
            old = Path(result["draft_path"]) / "draft_content.json"
            original = old.read_bytes()
            copy = replay(cfg, result["lock_path"], dry_run=False)
            self.assertTrue(copy["success"], copy)
            self.assertNotEqual(copy["draft_path"], result["draft_path"])
            self.assertEqual(original, old.read_bytes())
            path.write_text(json.dumps({**self.data, "episode": "第二期"}), encoding="utf8")
            second = assemble(cfg, str(path), self.form)
            self.assertTrue(second["success"], second)
            self.assertNotEqual(second["recipe"], result["recipe"])
            altered = json.loads(Path(result["lock_path"]).read_text(encoding="utf8"))
            altered["inputs"].clear()
            invalid_lock = self.root / "partial.json"
            invalid_lock.write_text(json.dumps(altered), encoding="utf8")
            self.assertFalse(replay(cfg, str(invalid_lock))["success"])
            self.srt.write_text("修改", encoding="utf8")
            blocked = replay(cfg, result["lock_path"], dry_run=False)
            self.assertFalse(blocked["success"])
            self.assertEqual(original, old.read_bytes())
