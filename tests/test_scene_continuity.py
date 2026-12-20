"""Spoken units, native layers and editorial vetoes. No real recordings or model required."""
from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
from dataclasses import replace
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import numpy as np
from PIL import Image
from pydantic import ValidationError

from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.picture_pacing import check_layout_spacing
from jianying_ai_mcp.production import compile_video_timeline
from jianying_ai_mcp.production_graphics import ProductionError
from jianying_ai_mcp.scene_continuity import identify_inserts, sample_fits, validate_groups
from jianying_ai_mcp.scene_swatches import sample_origins
from jianying_ai_mcp.series import _caption_issues
from jianying_ai_mcp.series_finish import _paired_claim, _parallel_conditions
from jianying_ai_mcp.series_foley import SAMPLES
from jianying_ai_mcp.series_illustrations import illustrate
from jianying_ai_mcp.series_recipes import Illustration, IllustrationCatalog, Intake
from jianying_ai_mcp.series_scene_review import report_scenes
from jianying_ai_mcp.speaker_edit import _choice_headers, _division_headers, readback
from jianying_ai_mcp.speaker_scenes import bind_scenes


class StoryTests(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.settings = Settings(self.home/"drafts", self.home, None)
        self.enterContext(patch("jianying_ai_mcp.series_illustrations.parse_media_info", return_value={
            "media_info": {"type": "video", "duration": 15, "display_width": 1920, "display_height": 1080}}))
        self.ready = self.enterContext(patch("jianying_ai_mcp.speaker_matte.available", return_value=True))

    def fixture(self, kind):
        if kind == "division":
            labels = ["前台定路线", "车队送货"]
            phrases = [*labels, "各有各的分工", "还有一个细节"]
            edges, topics = [0, 75, 119, 171, 900], [0, 171, 900]
            role = "claim"
            tags = [dict(kind="pair", text=labels[0], second=labels[1], at=119, end=171)]
        else:
            labels = ["旺季", "淡季"]
            phrases = ["旺季的时候", "可以增加车次", "淡季的时候", "也不用让车闲着", "接着看看仓库"]
            edges, topics = [0, 64, 154, 212, 269, 900], [0, 154, 269, 900]
            role, tags = "evidence", []
        self.pages = [(a, b, t) for a, b, t in zip(edges, edges[1:], phrases)]
        self.cues = {"a": [dict(text=t, start_ms=round(a*1000/30), end_ms=round(b*1000/30))
                           for a, b, t in self.pages]}
        self.row = dict(topic=1, frames=[0, 900], source_frames=[0, 900], join="new_topic",
                        scene=1, first=1, last=len(phrases), source_id="a", role=role, subtopics=[
                            dict(frame=f, topic=i+2, first_cue=edges.index(f)+1) for i, f in enumerate(topics[1:-1])])
        self.plan = dict(self.row, continuous_framing=True, tags=tags, frame_clock="floor")
        if kind == "setting":
            self.plan["parallel"] = labels
        self.topics = [dict(topic=i+1, frames=[a, b]) for i, (a, b) in enumerate(zip(topics, topics[1:]))]
        self.items = []
        for i, (word, detail) in enumerate(zip(labels, ["地图上的蓝色箭头", "手写的货单编号"])):
            path = self.home / f"clip{i}.mp4"
            path.touch()
            self.items.append(dict(source=str(path), origin="provided", rights="cleared", anchors=[word],
                                   subject_box=[.42, .38, .59, .73], end_ms=7000, adds=word+"能看见"+detail,
                                   explains={"kind": kind, "anchor": word, "detail": detail}))

    def select(self, **overrides):
        job = Intake(series="测试", episode="一", title="怎么安排配送", subject="配送", overrides=overrides,
                     source_subtitles=[dict(source_id="a", source="speaker.mp4", transcript_srt_path="a.srt")],
                     illustrations=self.items)
        self.spec = dict(broll=[], speaker_edit=[deepcopy(self.plan)])
        self.audit = dict(timeline=[self.row], topics=self.topics, notes=[],
                          modules=dict(picture="camera", motion="speaker"))
        with patch("jianying_ai_mcp.series_illustrations._caption_edges", return_value=[self.pages]):
            illustrate(self.settings, job, self.spec, self.audit, self.cues, set())
        return self.audit.get("illustrations", [])

    def rows(self):
        return [dict(speed=1, start_frame=round(b["at"]*30), end_frame=round((b["at"]+b["duration"])*30),
                     source_start=b["source_start"], layout=b["layout"]) for b in self.spec["broll"]]

    def test_hold_both_tasks_through_the_spoken_recap(self):
        self.fixture("division")
        a, b = self.select()
        self.assertEqual((a["style"], b["style"]), ("brief", "delivery"))
        self.assertEqual((a["frames"], b["frames"]), ([0, 75], [75, 171]))
        self.assertIn("opening_focus", a)
        self.assertEqual(a["topic"], b["topic"])
        tags = _division_headers(a, b, 119)
        self.assertEqual([round(t["start"]*30/1e6) for t in tags], [75, 119])
        self.assertEqual([round((t["start"]+t["duration"])*30/1e6) for t in tags], [171, 171])
        rows = self.rows()
        bind_scenes(self.spec["speaker_edit"], rows)
        scenes = self.spec["speaker_edit"][0]["illustrations"]
        for edited in ([scenes[0]], [scenes[1]], [scenes[0], dict(scenes[1], frames=[75, 119])],
                       [scenes[0], dict(scenes[1], label="捏造原话")], [dict(scenes[0], opening_focus=1.8), scenes[1]]):
            with self.assertRaises(ProductionError):
                bind_scenes([dict(self.plan, illustrations=edited)], rows[:len(edited)])
        self.items[0]["subject_box"] = [.14, .3, .81, .7]
        self.assertNotIn("opening_focus", self.select()[0])

    def test_documented_example_requires_permissions_and_matches_real_spoken_patterns(self):
        path = Path(__file__).resolve().parents[1]/"examples/series/continuity.json"
        catalog = IllustrationCatalog.model_validate_json(path.read_bytes())
        self.assertTrue(all(item.rights == "unknown" for item in catalog.illustrations))
        self.assertEqual({k: v.resource_key for k, v in catalog.action_sounds.items()},
                         {k: v[0] for k, v in SAMPLES.items()})
        self.assertTrue(all(sound.rights == "unknown" for sound in catalog.action_sounds.values()))
        terms = [s.explains.anchor for s in catalog.illustrations]
        result = _paired_claim([*terms[:2], "两边各有分工"], terms[:2], [0, 75, 119], 171)
        self.assertEqual([result["text"], result["second"]], terms[:2])
        self.fixture("setting")
        self.assertEqual(_parallel_conditions(self.row, self.cues["a"]), terms[2:4])
        self.assertEqual(catalog.illustrations[-1].explains.kind, "palette")

    def test_a_pair_is_indivisible_even_with_a_missing_file_or_wrong_order(self):
        for variant in ("short", "same", "denied", "missing", "negated", "duplicate", "late", "open", "wrong"):
            with self.subTest(variant=variant):
                self.fixture("division")
                left, right = self.items
                if variant == "short":
                    right["end_ms"] = 2900
                elif variant == "same":
                    right["source"] = left["source"]
                elif variant == "denied":
                    right["rights"] = "unknown"
                elif variant == "missing":
                    self.items.pop()
                elif variant == "negated":
                    self.cues["a"][1]["text"] = "不需要车队送货"
                elif variant == "duplicate":
                    self.pages[2] = (119, 171, "车队送货")
                elif variant == "late":
                    self.pages[0] = (0, 76, self.pages[0][2])
                elif variant == "open":
                    right.pop("end_ms")
                elif variant == "wrong":
                    self.plan["tags"][0].update(text="车队送货", second="前台定路线")
                self.assertFalse(self.select())
                self.assertFalse(self.spec["broll"])

    def test_parallel_conditions_hold_to_the_result_and_count_as_one_composition(self):
        self.fixture("setting")
        a, b = self.select()
        self.assertEqual([a["frames"], b["frames"]], [[0, 154], [154, 269]])
        self.assertEqual([a["caption_band"], b["caption_band"]], ["above", "above"])
        self.assertEqual((a["topic"], b["topic"]), (1, 2))
        self.assertEqual((a["style"], b["style"]), ("workroom", "workbench"))
        self.assertEqual((a["presenter_outline_px"], b["presenter_outline_px"]), (24, 24))
        for value in (12, True, 61, -1):
            with self.subTest(value=value), self.assertRaises(ProductionError):
                validate_groups([(self.plan, a), (self.plan, {**b, "presenter_outline_px": value})])
        with self.assertRaises(ProductionError):
            validate_groups([(self.plan, {"style": "window", "presenter_outline_px": 48})])
        rows = self.rows()
        identify_inserts(self.spec["speaker_edit"], rows)
        report = check_layout_spacing([dict(kind="talk", frames=900)], rows, 30, set())
        self.assertEqual(report["kinds"], ["setting", "talk"])
        self.assertEqual(report["runs"][0]["end_s"], 269/30)
        bind_scenes(self.spec["speaker_edit"], rows)
        altered = self.spec["speaker_edit"][0]
        altered["illustrations"][1]["frames"][1] = 212
        rows[1]["end_frame"] = 212
        with self.assertRaises(ProductionError):
            bind_scenes([altered], rows)
        # If the diagram occupies the upper area, neither half gets that caption band.
        self.items[1]["subject_box"][1] = .12
        self.assertEqual([r.get("caption_band") for r in self.select()], [None, None])

    def test_no_filler_on_model_or_story_failure(self):
        self.fixture("setting")
        self.ready.return_value = False
        self.assertEqual(self.select(), [])
        self.ready.return_value = True
        self.assertEqual(self.select(scene_motion="simple"), [])
        self.assertEqual(self.select(picture="camera"), [])
        self.plan["parallel"].reverse()
        self.assertEqual(self.select(), [])
        self.plan["parallel"].reverse()
        self.cues["a"][2]["text"] = "淡季的时候不需要"
        self.assertFalse(self.select())

    def test_unavailable_foreground_removes_both_placements_from_native_readback_plan(self):
        self.fixture("setting")
        self.assertEqual(len(self.select()), 2)
        rows = self.rows()
        camera = self.home/"empty.png"
        Image.new("RGB", (90, 160), "#434142").save(camera)
        settings = replace(Settings.from_env(), draft_root=self.home/"drafts", work_root=self.home/"work")
        # A photo cannot supply a moving foreground. Keep the rejected decisions for the
        # report, but never send their intervals to the native B-roll readback verifier.
        with patch("jianying_ai_mcp.production.plan_broll", return_value=rows):
            result = compile_video_timeline(settings, "主讲不可分离",
                                            [dict(source=str(camera), frames=900)],
                                            speaker_edit=self.spec["speaker_edit"], include_manifest=True)
        self.assertTrue(all(row["speaker_scene"]["omitted"] for row in rows))
        self.assertFalse(result.get("broll"))
        self.assertFalse(json.loads(Path(result["timeline_path"]).read_text("utf-8")).get("broll"))
        self.assertEqual([tr["name"] for tr in result["manifest"]["tracks"]], ["主画面"])

    def test_no_implicit_same_topic_takeover_for_a_lone_detail(self):
        self.fixture("setting")
        self.items = [self.items[0]]
        item = self.items[0]
        item["explains"]["kind"] = "detail"
        item["end_ms"] = 2600
        detail, = self.select()
        self.assertEqual((detail["style"], detail["frames"]), ("detail_window", [0, 64]))
        item["end_ms"] = 5500
        full, = self.select()
        self.assertEqual((full["style"], full["frames"]), ("push", [0, 154]))
        self.plan["tags"] = [dict(kind="action", at=78, end=145)]
        small, = self.select()
        self.assertEqual((small["style"], small["frames"]), ("detail_window", [0, 64]))
        self.plan["tags"].clear()
        self.pages[1] = (64, 155, "跨页不能切")
        small, = self.select()
        self.assertEqual(small["style"], "detail_window")

    def test_swatch_read_time_includes_last_chip_and_exit(self):
        self.fixture("setting")
        item = self.items[0]
        item["explains"]["kind"] = "palette"
        item.update(swatches=[[.46, .46], [.52, .51], [.56, .56]], swatch_at_ms=2400)
        self.assertTrue(sample_fits(18, 71, 4))
        self.assertFalse(sample_fits(38, 71, 4))
        with self.assertRaises(ValidationError):
            Illustration(**dict(item, swatch_at_ms=7000))
        with self.assertRaises(ValidationError):
            Illustration(**dict(item, swatches=[]))

    def test_pagination_alone_cannot_turn_one_line_into_a_fullscreen_detail(self):
        self.fixture("setting")
        self.items = [self.items[0]]
        self.items[0]["explains"]["kind"] = "detail"
        self.cues["a"][0].update(text="旺季的时候可以增加车次", end_ms=5133)
        self.cues["a"].pop(1)
        self.row["last"] -= 1
        for section in self.row["subtopics"]:
            section["first_cue"] -= 1
        insert, = self.select()
        self.assertEqual(insert["style"], "detail_window")
        self.assertEqual(insert["frames"], [0, 64])

    def test_omitted_layers_make_no_false_claim_in_the_viewing_report(self):
        report = report_scenes({"illustrations": [
            dict(topic=1, frames=[0, 99], fallback="无人物层", omitted=True),
            dict(topic=2, frames=[99, 170], fallback="无人物层", omitted=True)]}, 210)
        self.assertEqual((report["illustration_frames"], report["illustrated_topics"]), (0, 0))
        self.assertEqual(report["longest_camera_only"]["frames"], [0, 210])
        self.assertEqual([m["treatment"] for m in report["watch"]], ["camera", "camera"])


class NativeSafetyTests(TestCase):
    def test_swatch_launch_tracks_local_motion_and_rejects_recoloured_or_missing_patches(self):
        colors = [[230, 95, 51], [18, 165, 233], [76, 46, 189]]
        pts = [(76, 84), (111, 122), (150, 182)]
        scene = dict(colors=colors, sample_frame=16, samples=[[x/250, y/264] for x, y in pts])
        image = np.random.default_rng(0).integers(80, 156, (264, 250, 3), dtype=np.uint8)
        for (x, y), rgb in zip(pts, colors):
            image[y-4:y+5, x-4:x+5] = rgb[::-1]
        frames = [np.roll(image, (t, 2*t), axis=(0, 1)) for t in range(5)]

        def origins():
            with patch("jianying_ai_mcp.scene_swatches.proxy_frames",
                       return_value=nullcontext(iter(frames).__next__)):
                return sample_origins({}, scene)

        self.assertEqual(origins(), [[76, 84], [115, 124], [158, 186]])
        frames[-1][167:203, 133:167] = 0
        frames[-1][205:224, 182:203] = colors[2][::-1]  # same colour on a different object
        self.assertIsNone(origins())
        frames[:] = [image]*5
        self.assertEqual(origins(), list(map(list, pts)))
        scene["samples"][1] = [0, .5]
        self.assertIsNone(origins())

    def test_subtitle_position_is_a_readback_condition_except_after_a_downgrade(self):
        script = {"video_script": {"scenes": [{"at": 0., "caption_cues": [dict(at=1., end=3., text="看这里")]}]}}
        row = dict(text="看这里", sizes=[15.2], target_range_us=dict(start=1_000_000, duration=2_000_000))
        for scene, centre in ((dict(style="workbench", caption_band="above"), 154), (dict(style="brief"), 1539)):
            scene["frames"] = [30, 90]
            result = dict(caption_readback=[row], speaker_review=dict(illustrations=[scene]))
            row["position"] = dict(y=1-centre/960)
            self.assertFalse(_caption_issues(script, result))
            row["position"] = dict(y=1-1094/960)
            self.assertTrue(_caption_issues(script, result))
            scene["omitted"] = True
            self.assertFalse(_caption_issues(script, result))

    def test_foreground_must_be_above_the_full_background_stack(self):
        def track(name):
            return dict(name=name, type="video", segments=[])

        back, base, actor = map(track, ["补充镜头", "分镜工位交接", "分镜主讲前景"])
        plan = dict(tracks=[back, base, actor])
        data = dict(plan, materials={})
        readback(data, plan)
        for order in ([back, actor, base], [actor, base, back], [back, base]):
            with self.assertRaisesRegex(ValueError, "主讲前景"):
                readback(dict(data, tracks=order), plan)

    def test_two_options_settle_on_separate_frames_and_end_together(self):
        tag = dict(kind="choice", text="车队", options=["新车", "旧车"], at=0, end=78, stagger=3)
        titles = _choice_headers(tag)
        self.assertEqual([t["start"] for t in titles], [0, 100000, 200000])
        self.assertEqual({t["start"]+t["duration"] for t in titles}, {2600000})
