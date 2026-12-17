"""The episode facts stay unchanged. All scene choices come from a reviewed local intake."""
from __future__ import annotations

import json
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from pydantic import ValidationError

from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.draft_ops import native_position_keys
from jianying_ai_mcp.picture_pacing import check_layout_spacing
from jianying_ai_mcp.production_graphics import ProductionError
from jianying_ai_mcp.series import _catalog
from jianying_ai_mcp.series_illustrations import Moment, _asset, _focus, _interval, _sample_swatches, illustrate
from jianying_ai_mcp.series_recipes import Illustration, IllustrationCatalog, Intake, SeriesFacts
from jianying_ai_mcp.series_scene_review import compact, report_scenes, scene_state
from jianying_ai_mcp.speaker_scenes import animate, bind_scenes, cutout_layers
from tests.test_series import VIDEO


class ActionSelectionTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.settings = Settings(self.root / "drafts", self.root, None)
        self.probe = self.enterContext(patch("jianying_ai_mcp.series_illustrations.parse_media_info", return_value={
            "media_info": {"type": "video", "duration": 8, "display_width": 1920, "display_height": 1080}}))
        self.data = {"series": "试片", "episode": "甲", "title": "如何配货", "subject": "配货",
                     "source_subtitles": [{"source_id": "a", "source": VIDEO, "transcript_srt_path": "a.srt"}]}
        self.words = ["条码核对", "货架布局", "发货单号", "打包流程", "快递面单", "装车顺序"]
        self.actions = []
        for i, word in enumerate(self.words):
            path = self.root / f"{i}.mp4"
            path.touch()
            self.actions.append(dict(source=str(path), origin="provided", rights="cleared", anchors=[word],
                                     subject_box=[.16 if i%2 else .43, .2, .82 if i%2 else .55, .6],
                                     adds=f"工位{i}的手部操作细节"))
        self.cues = {"a": [{"text": word, "start_ms": 5000*i, "end_ms": 5000*i+3000}
                            for i, word in enumerate(self.words)]}
        self.pages = [[(i*150, i*150+90, word) for i, word in enumerate(self.words)]]
        self.enterContext(patch("jianying_ai_mcp.series_illustrations._caption_edges", return_value=self.pages))
        self.row = dict(scene=1, source_id="a", first=1, last=6, role="evidence", topic=1, join="new_topic",
                        frames=[0, 900], source_frames=[0, 900],
                        subtopics=[dict(topic=i+1, frame=i*150, first_cue=i+1) for i in range(1, 6)])
        self.spec = {"speaker_edit": [{**self.row, "frame_clock": "floor", "tags": []}], "broll": []}
        self.audit = {"timeline": [self.row], "notes": [], "modules": {"picture": "camera", "motion": "speaker"},
                      "topics": [dict(topic=i+1, frames=[i*150, (i+1)*150]) for i in range(6)]}

    def select(self, actions, *, recent=(), **overrides):
        # These regression cases exercise explicit compatibility with 1.8 art direction.
        overrides.setdefault("illustration_policy", "legacy")
        job = Intake(**self.data, illustrations=actions, overrides=overrides)
        inputs = set()
        illustrate(self.settings, job, self.spec, self.audit, self.cues, inputs, recent=recent)
        return inputs

    def test_distinct_crops_on_subtopics_within_one_take_and_bounded_coverage(self):
        self.select(self.actions)
        picked = self.audit["illustrations"]
        self.assertEqual([s["style"] for s in picked], ["push", "stacked", "pull", "cutout", "push"])
        self.assertLessEqual(sum(s["frames"][1]-s["frames"][0] for s in picked), 450)
        self.assertEqual(self.row["frames"], [0, 900])
        self.assertTrue(all(b["speed"] == 1 for b in self.spec["broll"]))

    def story(self, actions):
        job = Intake(**self.data, illustrations=actions)
        self.assertEqual(job.overrides.illustration_policy, "story")
        self.spec["speaker_edit"][0]["continuous_framing"] = True
        illustrate(self.settings, job, self.spec, self.audit, self.cues, set())

    def explained(self, i=0, detail="左侧一行红字"):
        word = self.words[i]
        return dict(self.actions[i], adds=word + "显示" + detail,
                    explains=dict(kind="detail", anchor=word, detail=detail))

    def continue_topic(self, i, text):
        # A second subtitle page alone cannot attest to a second spoken line.
        self.pages[0].insert(i+1, (i*150+90, (i+1)*150, text))
        self.cues["a"].insert(i+1, dict(start_ms=i*5000+3000, end_ms=(i+1)*5000, text=text))
        self.row["last"] += 1
        for section in self.row["subtopics"]:
            if section["first_cue"] > i+1:
                section["first_cue"] += 1

    def test_old_shelf_does_not_fill_a_story_on_word_hits_or_use_masks(self):
        self.story(self.actions)
        self.assertFalse(self.spec["broll"])
        self.assertEqual(len(self.audit["notes"]), len(self.actions))
        self.probe.assert_not_called()
        self.assertFalse(self.audit.get("illustrations"))

    def test_story_preserves_verdict_and_limits_and_rejects_repeated_details(self):
        for role in ("question", "condition", "claim", "result", "operation"):
            self.row["role"] = role
            self.story([self.explained()])
            self.assertFalse(self.spec["broll"])
        self.probe.assert_not_called()
        self.row["role"] = "evidence"
        self.pages[0][1] = (150, 240, self.words[1]+"上方标签")
        self.continue_topic(5, "直到最后一件上车")
        self.story([self.explained(), self.explained(1, "上方标签"), self.explained(2),
                    self.explained(3, "相关画面"), self.explained(5, "右下角倒计时")])
        picked = self.audit["illustrations"]
        self.assertEqual([p["index"] for p in picked], [1, 5])
        self.assertEqual([s["style"] for s in picked], ["detail_window", "stacked"])
        self.assertEqual(picked[-1]["frames"], [750, 900])
        self.assertIn("左侧一行红字", picked[0]["reason"])

    def test_explanation_links_a_spoken_anchor_to_an_actual_catalogue_detail(self):
        a = self.explained()
        for change in [dict(anchor="承诺"), dict(detail="自己编的"), dict(at_ms=900), dict(kind="change")]:
            with self.assertRaises(ValidationError):
                Illustration(**dict(a, explains={**a["explains"], **change}))
        with self.assertRaises(ValidationError):
            SeriesFacts(content_type="case", facts=[], explains=a["explains"])

    def test_split_negative_and_generic_decorations_do_not_qualify(self):
        self.row["subtopics"].pop(0)
        self.cues["a"][0]["text"] = "这一项不需要"
        self.story([self.explained(1), self.explained(2, "丰富画面节奏"), self.explained(3, "背景氛围")])
        self.probe.assert_not_called()
        self.assertEqual(self.spec["broll"], [])

    def test_change_has_to_be_visible_at_the_corresponding_line_with_time_to_read_it(self):
        import numpy as np
        def change(t):
            item = self.explained(detail="红灯变绿")
            return dict(item, end_ms=4500, explains=dict(item["explains"], kind="change", at_ms=t))
        self.pages[0][:1] = [(0, 45, self.words[0]), (45, 90, "下一步")]
        before = np.zeros((100, 150, 3), np.uint8)
        outside = before.copy()
        outside[:10] = 255
        after = outside.copy()
        after[22:33, 69:79, 1] = 180
        with patch("jianying_ai_mcp.series_illustrations.video_range_frames",
                   side_effect=[[], [(0., before), (1., before)], [(0., before), (1., outside)],
                                [(0., before), (1., after)]]) as frames:
            self.story([change(110), change(2000), change(2900), self.explained(),
                        change(600), change(700), change(800), change(1000)])
        self.assertEqual(frames.call_count, 4)
        self.assertEqual(frames.call_args.args[0]["source_start"], 800_000)
        self.assertEqual(len(self.spec["broll"]), 1)
        chosen = self.audit["illustrations"][0]
        self.assertEqual((chosen["index"], chosen["change_at"], chosen["purpose"]), (8, 30, "change"))

    def example(self, connector="或者", first_end=33):
        import hashlib

        action = self.actions[1]
        first, second = "单品图", "场景图"
        self.cues["a"][1].update(text=first+connector+second, end_ms=9000)
        self.pages[0][1:2] = [(150, 150+first_end, first), (150+first_end, 270, connector+second)]
        return dict(action, anchors=[first, second], adds="单品图看清水壶，场景图显示壶嘴出水",
                    explains=dict(kind="alternatives", anchor=first, detail="壶嘴出水"),
                    motif="水壶", point=[.45, .39], end_ms=7100,
                    product=dict(at_ms=2400, sha256=hashlib.sha256(b"").hexdigest(), context_anchor=second,
                                 outline=[[.31, .23], [.65, .23], [.65, .57], [.31, .57]],
                                 holes=[[[.54, .29], [.61, .29], [.61, .48], [.54, .48]]]))

    def test_real_change_is_checked_at_the_source_marker_in_the_reviewed_region(self):
        import cv2
        import numpy as np
        from jianying_ai_mcp.series_illustrations import _visible_change
        path = self.root / "scan.avi"
        writer = cv2.VideoWriter(str(path), cv2.VideoWriter_fourcc(*"MJPG"), 30, (160, 120))
        if not writer.isOpened():
            self.skipTest("本机 OpenCV 缺少 MJPG 编码")
        try:
            for t in range(90):
                frame = np.zeros((120, 160, 3), np.uint8)
                frame[32:56, 72:84, int(t >= 45)] = 220
                writer.write(frame)
        finally:
            writer.release()
        action = self.explained(detail="灯由蓝转绿")
        def item(at):
            return Illustration(**dict(action, source=str(path), start_ms=550, end_ms=2850,
                                       explains=dict(action["explains"], kind="change", at_ms=at)))
        self.assertTrue(_visible_change(path, item(1500)))
        self.assertFalse(_visible_change(path, item(960)))
        self.assertFalse(_visible_change(path, item(2210)))

    def test_one_stable_product_example_needs_no_other_take_or_person_matte(self):
        item = self.example()
        self.story([item, self.explained(3), self.explained(4, "另一个号码")])
        shot = self.audit["illustrations"][0]
        self.assertEqual((shot["style"], shot["move"], shot["product"]["at"]), ("example", "alternatives", 33))
        self.assertEqual(shot["caption_band"], "below")
        self.assertAlmostEqual(self.spec["broll"][0]["source_start"], 1.3)
        self.assertEqual(self.audit["modules"]["illustrations"], ["example", "detail_window"])
        self.assertEqual(report_scenes(self.audit, 900)["watch"][0]["context_s"], 6.1)
        self.assertNotIn("holes", compact(shot)["product"])
        self.assertIn("holes", shot["product"])
        rows = [dict(start_frame=a, end_frame=b, layout=item["layout"], speed=1, source_start=item["source_start"])
                for item, (a, b) in zip(self.spec["broll"], [[150, 270], [450, 540]])]
        bind_scenes(self.spec["speaker_edit"], rows)
        for change in (dict(speed=2), dict(source_start=0), dict(layout=dict(rows[0]["layout"], rect=[0, 0, 1, 1]))):
            with self.assertRaises(ProductionError):
                bind_scenes(self.spec["speaker_edit"], [dict(rows[0], **change), rows[1]])

    def test_wide_detail_cannot_crowd_out_a_later_comparison(self):
        lesser = dict(self.explained(), subject_box=self.actions[1]["subject_box"])
        example = self.example()
        self.continue_topic(0, "核对无误后再出库")
        self.story([lesser, example])
        self.assertEqual(self.audit["modules"]["illustrations"], ["example"])
        self.assertEqual(self.audit["illustrations"][0]["index"], 2)
        self.assertTrue(any("构图重复" in n for n in self.audit["notes"]))

    def test_reserving_a_later_comparison_keeps_earlier_valid_detail_in_order(self):
        self.story([self.example(), self.explained(), self.explained(4, "左边的批号")])
        self.assertEqual(self.audit["modules"]["illustrations"], ["detail_window", "example", "detail_window"])
        self.assertEqual([p["at"] for p in self.spec["broll"]], [0, 5, 20])
        plan, = self.spec["speaker_edit"]
        self.assertEqual([s["topic"] for s in plan["illustrations"]], [1, 2, 5])
        plan["continuous_framing"] = True
        rows = [dict(start_frame=s["frames"][0], end_frame=s["frames"][1], layout=p["layout"],
                     speed=1, source_start=p["source_start"]) for s, p in zip(plan["illustrations"], self.spec["broll"])]
        bind_scenes([plan], rows)
        plan["illustrations"][0]["move"] = "register"
        with self.assertRaisesRegex(ProductionError, "说明用途和构图"):
            bind_scenes([plan], rows)

    def test_choice_must_be_spoken_with_time_for_both_examples_and_matching_geometry(self):
        for speech, first_end in [("接着做", 36), ("或者", 12), ("和", 35), ("或许", 30),
                                  ("还是两者都得做", 30), ("或者同时做", 31), ("或者都要", 46), ("不用做或者", 39)]:
            with self.subTest(speech=speech, cut=first_end):
                self.set_example_pages(speech, first_end)
                self.assertFalse(self.spec["broll"])
        item = self.example()
        self.story([dict(item, rights="unknown"), dict(item, product=dict(item["product"], sha256="1"*64)),
                    dict(item, point=[.58, .33]), dict(item, point=[.72, .23])])
        self.assertFalse(self.spec["broll"])
        with self.assertRaises(ValidationError):
            Illustration(**dict(item, product=dict(item["product"], holes=[[[.23, .25]]])))

    def set_example_pages(self, connector, first_end):
        self.pages[0] = [(i*150, i*150+90, word) for i, word in enumerate(self.words)]
        self.story([self.example(connector, first_end)])

    def test_example_shelf_is_valid_and_does_not_confer_rights(self):
        path = Path(__file__).resolve().parents[1] / "examples/series/illustrations.json"
        shelf = IllustrationCatalog.model_validate_json(path.read_text(encoding="utf8"))
        self.assertEqual({a.rights for a in shelf.illustrations}, {"unknown"})
        self.assertEqual({a.end_ms is None for a in shelf.illustrations}, {True, False})
        self.assertEqual([a.explains.kind for a in shelf.illustrations], ["detail", "change"])

    def test_action_shelf_is_a_local_snapshot_and_cannot_introduce_a_per_episode_binding(self):
        path = self.root / "actions.json"
        source = Intake(**self.data, illustrations=self.actions[:1], illustration_catalog_path=str(path))
        for value in (None, {}, dict(version=2, illustrations=self.actions[1:]),
                      dict(version=1, illustrations=[dict(self.actions[1], source_id="a", cue=1)])):
            if value is not None:
                path.write_text(json.dumps(value))
            plain, notes = _catalog(source)
            self.assertEqual(plain, source)
            self.assertTrue(notes)
        path.write_text(json.dumps(dict(version=1, illustrations=self.actions[1:])))
        complete, notes = _catalog(source)
        self.assertEqual(len(source.illustrations), 1)
        self.assertEqual(len(complete.illustrations), len(self.actions))
        self.assertEqual(complete.illustrations[0], source.illustrations[0])
        self.assertFalse(notes)

    def test_history_only_breaks_ties_between_compatible_assets_and_directions(self):
        from jianying_ai_mcp.series_illustrations import _asset_id
        other = {**self.actions[0], "source": self.actions[-1]["source"]}
        history = [{"first_detail": "push", "first_panel": "stacked",
                    "scene_assets": [_asset_id(Illustration(**self.actions[0]))]}]
        self.select([self.actions[0], other, self.actions[1]], recent=history)
        self.assertEqual([(s["index"], s["style"]) for s in self.audit["illustrations"]],
                         [(2, "pull"), (3, "cutout")])
        self.assertEqual(self.audit["scene_history"]["first_detail"], "pull")
        self.assertEqual(self.audit["scene_history"]["first_panel"], "cutout")
        self.assertNotIn(history[0]["scene_assets"][0], self.audit["scene_history"]["scene_assets"])

    def test_ambiguous_repeated_action_inside_one_topic_and_anchor_trimmed_out_are_skipped(self):
        self.row["subtopics"] = self.row["subtopics"][1:]
        self.audit["topics"][0]["frames"][1] = 300
        self.cues["a"][1]["text"] = self.words[0]
        self.pages[0][1] = (150, 240, self.words[0])
        self.select(self.actions[:1])
        self.assertFalse(self.spec["broll"])
        self.pages[0][0:1] = [(0, 60, "先准备"), (60, 90, self.words[0])]
        self.select([{**self.actions[0], "source_id": "a", "cue": 1, "end_ms": 2000}])
        self.assertFalse(self.spec["broll"])

    def test_still_provided_by_the_editor_works_without_source_time_or_a_fake_business_claim(self):
        self.probe.return_value = {"media_info": {"type": "image", "display_width": 900, "display_height": 1600}}
        self.select(self.actions[:1])
        self.assertEqual(self.audit["illustrations"][0]["origin"], "provided")
        self.assertEqual(self.spec["broll"][0]["duration"], 3)
        with self.assertRaises(ValueError):
            _asset(self.settings, Illustration(**self.actions[0], end_ms=1200), set())

    def test_board_requires_real_pixels_a_single_action_and_the_correct_spoken_page(self):
        import hashlib
        action = {**self.actions[1], "end_ms": 6000}
        corners = [[.3, .25], [.46, .25], [.46, .4], [.3, .4]]
        board = dict(at_ms=1100, sha256=hashlib.sha256(b"").hexdigest(), anchor=self.words[1], contact=[.56, .5],
                     heading=corners, details=[[[.5, .22], [.7, .22], [.7, .4], [.5, .4]]])
        for bad in (dict(heading=corners[::-1]), dict(heading=corners[:2]+corners[2:][::-1]),
                    dict(details=[corners[:3]]), dict(contact=[.07, .21]), dict(anchor="过期登记"),
                    dict(at_ms=6000), dict(sha256="")):
            with self.assertRaises(ValidationError):
                Illustration(**action, board={**board, **bad})
        with self.assertRaises(ValidationError):
            Illustration(**action, board=board, swatches=[[.4, .3]]*3)
        other = Illustration(**action, board={**board, "sha256": "0"*64})
        with self.assertRaisesRegex(ValueError, "源文件"):
            _asset(self.settings, other, set())
        self.cues["a"][1]["end_ms"] = 9200
        self.pages[0][1:2] = [(150, 208, self.words[1]), (208, 276, "已经完成")]
        for when, motion, expected in ((1100, "auto", "board"), (300, "auto", "folio"),
                                        (2400, "auto", "folio"), (1100, "simple", None)):
            with self.subTest(at_ms=when, motion=motion):
                self.spec["broll"].clear()
                self.spec["speaker_edit"][0].pop("illustrations", None)
                self.audit.pop("illustrations", None)
                self.select([{**action, "board": dict(board, at_ms=when)}], scene_motion=motion)
                row = self.audit["illustrations"][0]
                self.assertEqual(row.get("move"), expected)
                if expected == "board":
                    self.assertEqual(row["board"]["at"], 33)
                    self.assertEqual(compact(row)["board"], {"at": 33})
                    self.assertEqual(row["style"], "window")
                    layout = dict(start_frame=150, end_frame=276, source_start=0., speed=1.,
                                  layout={"kind": "scene_window"})
                    plan = self.spec["speaker_edit"][0]
                    bind_scenes([plan], [layout])
                    for change in ({"source_start": .15}, {"speed": .92}):
                        with self.assertRaises(ProductionError):
                            bind_scenes([plan], [{**layout, **change}])

    def test_a_still_cannot_split_a_long_page_and_the_editor_gets_the_reason(self):
        self.probe.return_value = {"media_info": {"type": "image", "display_width": 900, "display_height": 1600}}
        self.cues["a"][0]["end_ms"] = 3900
        self.pages[0][0] = (0, 117, self.words[0])
        self.select(self.actions[:1])
        self.assertEqual(self.spec["broll"], [])
        self.assertIn("整页字幕", self.audit["notes"][0])

    def test_camera_override_and_critical_operation_take_precedence(self):
        self.select(self.actions, picture="camera")
        self.audit["modules"]["picture"] = "operation"
        self.select(self.actions)
        self.assertEqual(self.spec["broll"], [])
        self.probe.assert_not_called()

    def test_unknown_rights_off_topic_camera_short_or_negated_actions_do_not_fill_time(self):
        self.cues["a"][4]["text"] = "不需要快递面单"
        self.select([{**self.actions[0], "rights": "unknown"}, {**self.actions[1], "source": VIDEO},
                     {**self.actions[2], "end_ms": 250}, {**self.actions[3], "source": "missing"},
                     self.actions[4], {**self.actions[5], "anchors": ["无人机拍摄"]}])
        self.assertEqual(self.spec["broll"], [])

    def test_pin_resolves_an_ambiguous_anchor_and_cannot_cross_another_topic(self):
        self.cues["a"][2]["text"] = self.words[0]
        self.pages[0][2] = (300, 390, self.words[0])
        self.select([self.actions[0], {**self.actions[0], "source_id": "a", "cue": 3},
                     {**self.actions[1], "anchors": [self.words[1], self.words[0]]}])
        self.assertEqual([(a["index"], a["cue"]) for a in self.audit["illustrations"]], [(2, 3)])

    def test_same_topic_does_not_restart_effect_or_win_a_second_camera_join(self):
        self.row["join"] = "continue"
        self.row["subtopics"] = self.row["subtopics"][2:]
        self.audit["topics"][0]["frames"][1] = 450
        self.select(self.actions[:3])
        self.assertEqual([a["index"] for a in self.audit["illustrations"]], [2])

    def test_no_repeated_source_and_no_alternating_two_splits_without_a_detail(self):
        self.select([self.actions[1], {**self.actions[2], "source": self.actions[1]["source"]}, self.actions[3]])
        self.assertEqual(len(self.spec["broll"]), 1)

    def test_provenance_requires_official_matching_video_and_receipt_enters_replay(self):
        file = self.root / "stock_web/downloads" / ("b"*32 + ".mp4")
        receipt = self.root / "stock_web/candidates" / (file.stem+".json")
        for p in (file, receipt):
            p.parent.mkdir(parents=True)
            p.touch()
        action = {**self.actions[0], "origin": "jianying", "source": str(file), "resource_key": "123456789"}
        record = dict(candidate_id=file.stem, resource_key="123456789", asset_type="video",
                      acquisition="official_download")
        for bad in ({"origin": "provided", "resource_key": None}, {"resource_key": "987654321"}):
            receipt.write_text(json.dumps(record))
            with self.assertRaises(ValueError):
                _asset(self.settings, Illustration(**{**action, **bad}), set())
        for bad in (dict(asset_type="audio"), dict(candidate_id="x"), dict(acquisition="preview")):
            receipt.write_text(json.dumps({**record, **bad}))
            with self.assertRaises(ValueError):
                _asset(self.settings, Illustration(**action), set())
        receipt.write_text(json.dumps(record))
        with patch("jianying_ai_mcp.series_illustrations.parse_media_info",
                   return_value={"media_info": {"type": "image", "display_width": 800, "display_height": 600}}):
            with self.assertRaises(ValueError):
                _asset(self.settings, Illustration(**action), set())
        self.assertEqual(self.select([action, self.actions[1]]), {str(receipt)})

    def test_form_has_no_effects_and_bad_metadata_is_rejected(self):
        with self.assertRaises(ValidationError):
            SeriesFacts(content_type="decision", facts=[], illustrations=self.actions)
        for invalid in (dict(style="push"), dict(subject_box=[.1, .2, .1, .3]), dict(start_ms=50, end_ms=30),
                        dict(source_id="a"), dict(anchors=[""])):
            with self.assertRaises(ValidationError):
                Illustration(**{**self.actions[0], **invalid})

    def test_watch_points_describe_resolved_layers_without_exposing_masks_or_double_counting_tags(self):
        scenes = [
            dict(topic=1, frames=[30, 120], style="match", move="ink"),
            dict(topic=1, frames=[120, 210], style="cutout", move="print",
                 product={"at": 32, "outline": [[.1, .2]]}),
            dict(topic=2, frames=[300, 420], style="stacked", move="unfold"),
            dict(topic=3, frames=[420, 480], style="pull", move="expand", lead_frames=50),
            dict(topic=4, frames=[525, 610], style="push", move="swatch", chip_starts=[20, 22, 24]),
            dict(topic=5, frames=[700, 790], style="stacked", move="print", fallback="改用实拍"),
        ]
        report = {"illustrations": scenes, "marks": [{"frames": [15, 45]}, {"frames": [22, 37]},
                                                        {"frames": [615, 666]}]}
        review = report_scenes(report, 800)
        self.assertEqual((review["illustrated_topics"], review["illustration_frames"]), (5, 535))
        self.assertEqual(review["longest_camera_only"], {
            "frames": [210, 300], "start_s": 7., "end_s": 10., "duration_s": 3.})
        watch = review["watch"]
        self.assertEqual(watch[0]["match_s"], 4.)
        self.assertEqual(watch[1]["context_s"], 5.067)
        self.assertEqual(watch[3]["enter_s"], 12.333)
        self.assertEqual(watch[4]["color_s"], 18.167)
        self.assertEqual(watch[5]["treatment"], "stacked")
        self.assertIn("review", watch[5])
        self.assertEqual(compact(scenes[1])["product"], {"at": 32})
        self.assertIn("outline", scenes[1]["product"])
        self.assertIn("fallback", scene_state(report)[-1])
        self.assertEqual(report_scenes({}, 300)["longest_camera_only"]["duration_s"], 10.)

    def test_crop_keeps_the_whole_action_and_end_never_bisects_a_page(self):
        self.assertIsNone(_focus([.1, .3, .9, .7], 16/9, 9/16, .04))
        self.assertGreater(_focus([.6, .3, .8, .7], 16/9, 9/16, .04)[0], .7)
        m = Moment(1, 0, 1, 0, 180)
        self.assertEqual(_interval(m, [(0, 94, "一"), (94, 180, "二")], 180, 120, False), (0, 94))
        self.assertIsNone(_interval(m, [(0, 180, "一")], 180, 120, False))

    def test_parallel_to_detail_only_if_both_subjects_include_the_action(self):
        for anchor, duration, option, expected in [
            (self.words[1], 6000, "auto", 60), (self.words[2], 6000, "auto", 0),
            (self.words[1], 3400, "auto", 0), (self.words[1], 6000, "simple", 0),
        ]:
            with self.subTest(anchor=anchor, duration=duration, option=option):
                self.spec["broll"].clear()
                self.spec["speaker_edit"][0].pop("illustrations", None)
                self.audit.pop("illustrations", None)
                self.cues["a"][1]["end_ms"] = 10000
                self.pages[0][1:2] = [(150, 240, "工位")]
                pages = [*self.pages[0][:2], (240, 300, self.words[1]), *self.pages[0][2:]]
                with patch("jianying_ai_mcp.series_illustrations._caption_edges", return_value=[pages]):
                    self.select([self.actions[1], {**self.actions[2], "lead_anchor": anchor, "end_ms": duration}],
                                scene_motion=option)
                self.assertEqual(len(self.spec["broll"]), 2)
                self.assertEqual(self.audit["illustrations"][-1].get("lead_frames", 0), expected)
                self.assertAlmostEqual(self.spec["broll"][-1]["source_start"], expected/30)

    def test_real_flat_color_patches_only(self):
        import numpy as np
        image = np.zeros((100, 100, 3), np.uint8)
        for y, bgr in ((30, [191, 144, 113]), (40, [1, 2, 3]), (50, [60, 70, 80])):
            image[y-4:y+4, 46:54] = bgr
        action = Illustration(**self.actions[0], swatches=[[.5, y] for y in (.3, .4, .5)], end_ms=3000)
        with patch("jianying_ai_mcp.series_illustrations.video_range_frames", return_value=[(.5, image)]):
            self.assertEqual(_sample_swatches("file", action), [[113, 144, 191], [3, 2, 1], [80, 70, 60]])
            image[27:31] = 0
            self.assertFalse(_sample_swatches("file", action))
        with self.assertRaises(ValidationError):
            Illustration(**self.actions[0], swatches=[[.1, .1]]*3, end_ms=3000)

    def prepare_pair(self):
        self.row["subtopics"] = self.row["subtopics"][1:]
        self.spec["speaker_edit"][0]["subtopics"] = self.row["subtopics"]
        self.audit["topics"][0]["frames"] = [0, 300]
        self.cues["a"][1].update(start_ms=3000, end_ms=6000)
        self.pages[0][1] = (90, 180, self.words[1])
        return [{**a, "adds": f"纸箱在工位{i}的操作", "motif": "纸箱", "point": [.49, .4],
                 "end_ms": 3600} for i, a in enumerate(self.actions[:2])]

    def test_one_motif_is_one_topic_and_one_continuous_motion_with_a_real_handle(self):
        pair = self.prepare_pair()
        self.select(pair)
        left, right = self.audit["illustrations"]
        self.assertEqual((left["style"], right["style"]), ("match", "cutout"))
        self.assertEqual(left["point"], right["entry"])
        self.assertEqual((left["topic"], right["topic"]), (1, 1))
        self.assertEqual([left["frames"], right["frames"]], [[0, 90], [90, 180]])
        rows = [dict(start_frame=a, end_frame=b, layout=item["layout"], speed=1)
                for item, (a, b) in zip(self.spec["broll"], [[0, 90], [90, 180]])]
        plans = self.spec["speaker_edit"]
        bind_scenes(plans, rows)
        with self.assertRaises(ProductionError):
            bind_scenes([{**plans[0], "illustrations": plans[0]["illustrations"][:1]}], rows[:1])
        for change in (dict(entry=[.2, .3]), dict(target=[1.1, .4]), dict(move=None), dict(topic=2)):
            broken = deepcopy(plans)
            broken[0]["illustrations"][1].update(change)
            with self.assertRaises(ProductionError):
                bind_scenes(broken, rows)

    def test_product_phase_lands_on_the_page_showing_the_context_and_uses_the_verified_source_frame(self):
        import hashlib
        left, right = self.prepare_pair()
        self.cues["a"][1]["text"] += "仓库全景"
        self.pages[0][1:2] = [(90, 123, self.words[1]), (123, 180, "仓库全景")]
        right.update(end_ms=6000, anchors=[self.words[1], "仓库全景"], product=dict(
            sha256=hashlib.sha256(b"").hexdigest(), at_ms=2600, context_anchor="仓库全景",
            outline=[[.40, .32], [.57, .32], [.56, .54], [.4, .54]]))
        self.select([left, right])
        shot = self.audit["illustrations"][1]
        phase = shot["product"]
        self.assertEqual(phase["at"], 33)
        self.assertAlmostEqual(phase["source_start"]+phase["at"]/30, 2.6)
        self.assertEqual(phase["source_start"], self.spec["broll"][1]["source_start"])
        for edit in (dict(at_ms=7500), dict(context_anchor="办公室"),
                     dict(outline=[[.2, .3], [.4, .4], [2, .18]])):
            with self.assertRaises(ValidationError):
                Illustration(**{**right, "product": {**right["product"], **edit}})
        Path(right["source"]).write_bytes(b"replaced")
        with self.assertRaisesRegex(ValueError, "源文件"):
            _asset(self.settings, Illustration(**right), set())

    def test_no_fake_pairs_without_a_handle_permission_shared_object_or_contiguous_cues(self):
        pair = self.prepare_pair()
        for changes, kwargs in (({"end_ms": 3599}, {}), ({"rights": "denied"}, {}), ({}, {"scene_motion": "simple"}),
                                ({"motif": "工位"}, {}), ({"source": pair[1]["source"]}, {})):
            self.spec["broll"].clear()
            self.spec["speaker_edit"][0].pop("illustrations", None)
            self.audit.pop("illustrations", None)
            self.select([{**pair[0], **changes}, pair[1]], **kwargs)
            self.assertEqual(len(self.spec["broll"]), 1)
            self.assertNotEqual(self.audit["illustrations"][0].get("move"), "ink")
        for change in (dict(motif=None), dict(point=None), dict(point=[.2, .37]), dict(motif="包裹")):
            with self.assertRaises(ValidationError):
                Illustration(**{**pair[0], **change})


class SceneDirectionTests(TestCase):
    def test_iris_starts_at_the_labeled_pixel_and_exposes_the_live_shot_below(self):
        import numpy as np
        from jianying_ai_mcp.scene_aperture import REVEAL, TRACE, _frame, paper_motion
        scene = dict(entry=[.4, .45], target=[.42, .64])
        x, y = 432, 864
        source = np.full((1920, 1080, 3), (15, 130, 204), np.uint8)
        trace = _frame(scene, -TRACE)
        self.assertEqual(trace[y, x, 3], 0)
        self.assertGreater(trace[:, :, 3].max(), 0)
        self.assertGreater(_frame(scene, -1)[:, :, 3].sum(), trace[:, :, 3].sum())
        revealed = _frame(scene, 0, source)
        self.assertEqual(revealed[y, x, 3], 0)
        self.assertEqual(revealed[0, 0].tolist(), [15, 130, 204, 255])
        self.assertFalse(_frame(scene, REVEAL-1, source)[:, :, 3].any())
        start, *_, last = list(paper_motion(scene))
        self.assertAlmostEqual(540 + start[2]*540 + 960*(.42-.5)*start[1], x)
        self.assertAlmostEqual(439 - start[3]*960 + 690*(.64-.5)*start[1], y)
        self.assertEqual(last[:2], (REVEAL, 1.))

    def test_missing_portrait_cancels_the_wipe_even_with_an_approved_handle(self):
        from jianying_ai_mcp.scene_motion import motion_layers
        rows = [dict(start_frame=i*80, end_frame=i*80+80, speaker_scene=dict(style=style, move=move))
                for i, (style, move) in enumerate([("match", "ink"), ("stacked", "print")])]
        with patch("jianying_ai_mcp.scene_motion.ink_wipe") as wipe:
            self.assertEqual(motion_layers(None, None, rows, [{}, {}], []), [[], [], []])
            wipe.assert_not_called()
        self.assertIn("fallback", rows[0]["speaker_scene"])

    def test_nonzero_axis_is_pinned_at_every_matching_source_time_without_changing_authored_path(self):
        for a, b in (("x", "y"), ("y", "x")):
            frames = [dict(property="position_"+a, time=t, value=n/10) for n, t in enumerate([300000, 1200000])]
            source = {"clip": {"transform_"+b: -.375}, "keyframes": frames}
            result = native_position_keys(source)
            self.assertEqual(len(frames), 2)
            self.assertEqual(result[2:], [dict(k, property="position_"+b, value=-.375) for k in frames])
            self.assertEqual(native_position_keys({**source, "keyframes": result}), result)
            self.assertEqual(native_position_keys({"keyframes": frames}), frames)
            self.assertEqual(native_position_keys({**source, "keyframes": [*frames, result[-1]]}),
                             [*frames, result[-1]])

    def test_a_muted_camera_only_counts_when_its_synchronized_voice_is_on(self):
        shot = {"_caption_talk": True, "volume": 0, "frames": 600}
        inserts = [{"start_frame": a, "end_frame": a+80, "layout": {"kind": kind}}
                   for a, kind in ((0, "stacked"), (150, "full"), (350, "stacked"))]
        with self.assertRaises(ProductionError):
            check_layout_spacing([shot], inserts, 30, set())
        result = check_layout_spacing([{**shot, "_audible_stem": True}], inserts, 30, set())
        self.assertFalse(result["violations"])

    def test_camera_join_and_subject_boundaries_are_validated_before_render(self):
        scene = dict(style="cutout", frames=[90, 180], topic=2, focus=[.5, .5])
        plan = dict(frames=[0, 200], topic=1, frame_clock="floor", subtopics=[dict(frame=80, topic=2)],
                    illustrations=[scene])
        row = {"start_frame": 90, "end_frame": 180, "layout": {"kind": "stacked"}}
        bind_scenes([plan], [row])
        self.assertEqual(row["speaker_scene"], scene)
        with self.assertRaisesRegex(ProductionError, "去黑边"):
            bind_scenes([plan], [{**row, "preprocessing": {"source_crop": [0, 90, 1920, 900]}}])
        for change in (dict(style="window"), dict(topic=1), dict(frames=[50, 180]), dict(focus=[1.1, .4])):
            with self.assertRaises(ProductionError):
                bind_scenes([{**plan, "illustrations": [{**scene, **change}]}], [row])

    def test_offline_portrait_falls_back_and_split_motion_is_locked_to_seam(self):
        scene = dict(style="cutout")
        with patch("jianying_ai_mcp.speaker_scenes.portrait_layers", side_effect=ProductionError("no subject")):
            self.assertIsNone(cutout_layers(None, {}, scene, 1080, 1920, 30))
        self.assertEqual(scene["style"], "stacked")
        self.assertIn("fallback", scene)
        clip = {"clip": {"scale_x": 1., "transform_y": .65}, "duration": 2_000_000}
        animate(clip, "stacked", 30)
        for scale, pos in zip(clip["keyframes"][::2], clip["keyframes"][1::2]):
            self.assertAlmostEqual(pos["value"]-.35*scale["value"], .3)
            self.assertLess(pos["time"], clip["duration"])

    def test_expansion_has_no_repeat_or_dropped_frame_and_is_anchor_safe(self):
        from jianying_ai_mcp.scene_motion import _relay
        lead = 1_866_667
        clip = {"clip": {"scale_x": 1., "transform_y": 0}, "start": 6_000_000,
                "source_start": lead, "source_duration": 2_000_000, "duration": 2_000_000}
        actor = {"panel_rect": [0, 694, 1080, 1226], "start": 1_000_000, "duration": 5_000_000,
                 "source_duration": 5_400_000}
        animate(clip, "pull", 30)
        scene = {"frames": [180, 240], "lead_frames": 56}
        with TemporaryDirectory() as tmp, patch("jianying_ai_mcp.scene_motion._sample") as sample:
            sample.return_value = [(0, (), [(.42, .1, .68, .4)])]
            panel, divider = _relay(Path(tmp), clip, actor, scene)
            self.assertEqual(panel["source_duration"], clip["source_start"])
            self.assertEqual(panel["start"]+panel["duration"], clip["start"])
            self.assertEqual(clip["keyframes"][0]["time"], lead)
            self.assertEqual(divider["volume"], 0)
            scales = [p["value"] for p in panel["keyframes"] if p["property"] == "uniform_scale"]
            self.assertEqual(scales[-1], clip["keyframes"][0]["value"])
            actor = deepcopy(actor)
            actor.pop("keyframes")
            sample.return_value = [(0, (), [(.1, .1, .46, .4)])]
            self.assertIsNone(_relay(Path(tmp), clip, actor, scene))
            self.assertNotIn("keyframes", actor)
            self.assertIn("fallback", scene)
