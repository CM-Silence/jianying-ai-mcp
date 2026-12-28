from __future__ import annotations

import asyncio
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from unittest import TestCase, skipUnless
from unittest.mock import AsyncMock, patch
import wave

import cv2
import numpy as np

from jianying_ai_mcp.config import Settings, workspace_settings
from jianying_ai_mcp.screen_director import Fact, VOICE
from jianying_ai_mcp.screen_evidence import (
    _busy_caption_area, _check, _fit_result, _guard_scroll, _in_focus, _missing_phrases,
    _opening_inset, _panel_edge, _select_peaks, _verify_words, ruler,
)
from jianying_ai_mcp.screen_locator import boxes, dark_details, highlight_position, locate, risk
from jianying_ai_mcp.screen_production import _review, inspect_recording, produce_screen
from jianying_ai_mcp.screen_scout import _recurring, _similarity, _thumb, _words, suggestions


def read(file):
    return json.loads(Path(file).read_text(encoding="utf-8-sig"))


def fact(**kw):
    return {"topic": "图像生成", "role": "result", "area": [.2, .1, .6, .8],
            "focus": [.28, .2, .3, .6], "start": .1, "end": 1.6, "line": "这是结果。", **kw}


def frame():
    image = np.full((180, 320, 3), 20, np.uint8)
    image[57:150, 101:270] = 240
    image[60:146, 113:249] = 178
    return image


class EvidenceTest(TestCase):
    def test_comparison_reference_only_fits_a_single_matching_panel_inside_the_allowed_area(self):
        from jianying_ai_mcp.screen_evidence import _aligned_reference
        from jianying_ai_mcp.screen_director import Fact
        image = np.zeros((600, 960, 3), dtype=np.uint8)
        left = Fact.model_validate(fact(area=(.1, .1, .8, .8), focus=(.18, .18, .48, .6)))
        right = Fact.model_validate(fact(area=(.1, .1, .8, .8), focus=(.2, .18, .24, .60), compare_to=1))
        row = {"index": 1, "fact": left.model_dump()}
        plan = {"genre": "software", "media": {"width": 1920, "height": 1200},
                "shots": [row, {"index": 2, "design": "matched", "fact": right.model_dump()}]}
        original = json.dumps(plan)
        rect = [.12, .05, .30, .75]
        with patch("jianying_ai_mcp.screen_evidence.boxes", return_value=[rect]) as detector:
            self.assertEqual(_aligned_reference(row, left, image, plan), rect)
            self.assertEqual(original, json.dumps(plan))
            self.assertIsNone(_aligned_reference(row, left.model_copy(update={"label": "局部"}), image, plan))
            self.assertIsNone(_aligned_reference(row, left.model_copy(update={"area": None}), image, plan))
            detector.return_value = [rect, [.4, .06, .3, .75]]
            self.assertIsNone(_aligned_reference(row, left, image, plan))
            detector.return_value = [[.12, .05, .22, .75]]
            self.assertIsNone(_aligned_reference(row, left, image, plan))
            detector.return_value = [rect]
            plan["genre"] = "horror"
            self.assertIsNone(_aligned_reference(row, left, image, plan))

    def test_same_result_scrolled_out_of_frame_is_distinct_from_a_new_version(self):
        from jianying_ai_mcp.screen_evidence import _scrolled_repeat
        rng = np.random.default_rng(25)
        page = rng.integers(0, 255, (215, 192, 3), dtype=np.uint8)
        first, later = page[:144].copy(), page[60:204].copy()
        self.assertTrue(_scrolled_repeat(first, later))
        self.assertTrue(_scrolled_repeat(later, first))
        self.assertFalse(_scrolled_repeat(first, first))
        later[2:32] = 0  # One matching strip no longer explains the full overlap.
        self.assertFalse(_scrolled_repeat(first, later))
        later[:38] = first[:38]  # A common header alone must not identify a version.
        self.assertFalse(_scrolled_repeat(first, later))
        self.assertFalse(_scrolled_repeat(first*0, later*0))

    def test_change_between_identical_anchors_and_menu_sampling_need_review(self):
        from jianying_ai_mcp.screen_evidence import _change_peak, _review_recurring
        a, b = frame(), np.flipud(frame())
        self.assertIsNone(_change_peak([a, b, a], [a, b, a]))
        self.assertEqual(_change_peak([a, a, b, a], [a, a, a])[0], 2)
        plan = {"candidates": {"recurring_regions": [{"windows": [[0, 23], [30, 31]]}]}, "warnings": [],
                "shots": [{"index": i+1, "fact": fact(start=i*5., end=i*5.+4, still=False, role="play")}
                          for i in range(4)]}
        _review_recurring(plan)
        self.assertEqual(len(plan["warnings"]), 1)
        self.assertIn("菜单", plan["warnings"][0])

    def test_isolated_menu_and_unlocated_visual_claims_are_review_hints_only(self):
        from jianying_ai_mcp.screen_evidence import _review_recurring
        shots = [fact(role="play", start=9, end=13, line="左下角有个光斑。", focus=None, still=False),
                 fact(role="reset", start=9, end=13, line="重新出发。", focus=None, still=False),
                 fact(role="play", start=14, end=17, line="右边的按钮。", focus=None, still=False)]
        plan = {"shots": [{"index": i+1, "fact": f} for i, f in enumerate(shots)],
                "warnings": [], "candidates": {"recurring_regions": [{"windows": [[11, 12]]}],
                "dark_candidates": [{"at": 6, "placement": "左下"}, {"at": 9, "placement": "右"}]}}
        before = json.dumps(shots)
        _review_recurring(plan)
        self.assertEqual(len(plan["warnings"]), 2)
        self.assertTrue(all("第 1 段" in note for note in plan["warnings"]))
        self.assertIn("6 秒", plan["warnings"][1])
        self.assertNotIn("9 秒", plan["warnings"][1])
        self.assertEqual(json.dumps(shots), before)

    def test_nonadjacent_looks_and_three_similar_samples_only_request_review(self):
        from jianying_ai_mcp.screen_evidence import _near_identical, _review_repeats
        self.assertTrue(_near_identical(frame(), frame()))
        self.assertFalse(_near_identical(frame(), np.flipud(frame())))
        data = [({"index": i, "caption_text": str(i), "frames": 58}, frame()) for i in range(1, 4)]
        plan = {"genre": "horror", "warnings": []}
        _review_repeats(plan, data)
        self.assertIn("菜单", plan["warnings"][0])
        data[1] = data[1][0], None
        _review_repeats(plan, data)
        self.assertEqual(len(plan["warnings"]), 1)

    def test_stable_result_panel_fit_contains_focus_without_mutating_facts(self):
        panel = (.3, .24, .36, .43)
        original = fact(focus=(.4, .13, .35, .43), area=(0., 0., 1., 1.))
        for params, enabled in [({}, True), ({"label": "放大"}, False),
                                ({"on_screen": "预设"}, False), ({"role": "choice"}, False)]:
            f = Fact.model_validate({**original, **params})
            row = {"fact": f.model_dump(), "index": 1, "reason": ""}
            with patch("jianying_ai_mcp.screen_evidence.boxes", return_value=[panel]):
                _fit_result(row, f, [frame()]*3, {"genre": "software", "warnings": []})
            self.assertEqual("panel_focus" in row, enabled)
            if enabled:
                np.testing.assert_allclose(row["panel_focus"], (.3, .13, .45, .54))
            self.assertEqual(row["fact"], f.model_dump())
        f = Fact.model_validate(original)
        row = {"fact": f.model_dump(), "index": 1}
        with patch("jianying_ai_mcp.screen_evidence.boxes", side_effect=[[panel], [], [panel]]):
            _fit_result(row, f, [frame()]*3, {"genre": "software"})
        self.assertNotIn("panel_focus", row)

    def test_ocr_crosscheck_recommends_review_without_disclosing_other_text(self):
        plan = {"shots": [{"index": 2, "fact": {"role": "action", "on_screen": ""}}],
                "warnings": [], "candidates": {"text_candidates": [
                    {"index": 2, "match": "导入预设", "candidates": [{"at": 12}]}]}}
        _missing_phrases(plan, {"frame": 2}, [[{"text": "导 入 预 设"}]])
        self.assertFalse(plan["warnings"])
        _missing_phrases(plan, {"frame": 2}, [[{"text": "无关内容"}]])
        self.assertIn("12 秒", plan["warnings"][0])
        self.assertNotIn("无关内容", str(plan))
    def test_recurring_text_windows_remain_distinct_from_ocr_claims(self):
        title = np.zeros((270, 480), np.uint8)
        cv2.putText(title, "MENU", (140, 42), cv2.FONT_HERSHEY_SIMPLEX, 1., 220, 2)
        frames = [title, title, title*0, title*0, title, title]
        hits = {"menu": [{"at": 0, "box": [.25, .025, .33, .17]}]}
        before = json.dumps(hits)
        result = _recurring(frames, hits, 2)
        self.assertEqual(result[0]["windows"], [[0, 2], [8, 10]])
        self.assertEqual(before, json.dumps(hits))
        self.assertEqual(_recurring(frames[:2], hits, 2), [])

    def test_panel_ocr_cannot_validate_text_outside_selected_rectangle(self):
        word = {"x": .32, "y": .51, "w": .14, "h": .08}
        self.assertTrue(_in_focus(word, (.3, .48, .17, .13)))
        self.assertFalse(_in_focus(word, (.3, .48, .12, .13)))
        self.assertFalse(_in_focus(word, (.4, .51, .24, .15)))

    def test_sparse_dark_game_and_lower_hud_use_different_caption_spaces(self):
        from jianying_ai_mcp.screen_render import compose_frame

        scene = np.zeros((504, 896, 3), np.uint8)
        self.assertFalse(_busy_caption_area(scene))
        cv2.putText(scene, "Press SPACE to continue", (257, 446), cv2.FONT_HERSHEY_SIMPLEX, 1., (240,)*3, 2)
        self.assertTrue(_busy_caption_area(scene))
        row = {"design": "drift", "fact": fact(role="action", area=None, focus=None), "reserve_caption": True}
        adapted = compose_frame(row, scene, .5, "horror", None, size=(896, 504))
        self.assertFalse(_busy_caption_area(adapted))
        self.assertGreater(np.count_nonzero(adapted[320:406] > 180), 240)

    def test_opening_inset_requires_consistent_measurements_and_never_edits_original_facts(self):
        source = np.zeros((540, 960, 3), np.uint8)
        source[213:356, 346:614] = 172
        source[218:291, 350:610] = 201
        original = fact(role="play", line="场内，我在守门。场外，谁来接应？", focus=None, area=None)
        base = {"index": 1, "frames": 104, "line_frames": 92, "warning": False, "heading": "谁来接应？",
                "design": "drift", "transition": None, "accent": None, "fact": original}
        ready = dict(base)
        _opening_inset(ready, [source]*3)
        self.assertEqual(ready["design"], "fear_screen")
        self.assertIsNone(original["focus"])
        self.assertEqual([x["key"] for x in ready["opening_phrases"]], ["我在守门", "谁来接应？"])
        moved = np.roll(source, 60, axis=1)
        for changes, samples in [({}, [source, moved, source]), ({"warning": True}, [source]*3),
                                 ({"fact": {**original, "focus": [.3, .3, .2, .2]}}, [source]*3)]:
            row = {**base, **changes}
            _opening_inset(row, samples)
            self.assertEqual(row["design"], "drift")
            self.assertNotIn("opening_phrases", row)

    def test_only_observed_words_confirm_the_evidence_and_checks_survive_batching(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = {"genre": "software", "blockers": []}
            readings = [[{"text": "未请求文本 确 认"}], []]
            with patch("jianying_ai_mcp.screen_evidence.recognized", return_value=readings):
                for index, term in [(1, "确认"), (2, "取消")]:
                    _verify_words(Path(tmp), plan, {index: (term, [frame()], None)})
            with patch("jianying_ai_mcp.screen_evidence.recognized", return_value=None):
                _verify_words(Path(tmp), plan, {3: ("确认", [frame()], None)})
            self.assertEqual(plan["word_checks"], {"1": "hit", "2": "unconfirmed", "3": "unavailable"})
            self.assertEqual(len(plan["blockers"]), 2)
            self.assertNotIn("未请求文本", str(plan))

    def test_panel_edge_warns_on_partial_artwork_only(self):
        with patch("jianying_ai_mcp.screen_evidence.boxes", return_value=[(.2, .1, .4, .6)]):
            self.assertIn("上边", _panel_edge((.2, .25, .45, .6), frame()))
            self.assertFalse(_panel_edge((.2, .1, .4, .6), frame()))
            self.assertFalse(_panel_edge((.7, .75, .15, .2), frame()))

    def test_momentary_word_hit_recommends_splitting_the_prompt(self):
        with tempfile.TemporaryDirectory() as tmp:
            plan = {"genre": "software", "blockers": []}
            # Multiple image variants from a single instant count just once.
            def first_only(images):
                return [[{"text": "进入"}] if i < 3 else [] for i in range(len(images))]
            with patch("jianying_ai_mcp.screen_evidence.recognized", side_effect=first_only):
                _verify_words(Path(tmp), plan, {1: ("进入", [frame()]*3, None)})
            self.assertEqual(plan["word_checks"], {"1": "hit"})
            self.assertIn("只在首帧", plan["warnings"][0])
            self.assertEqual(plan["blockers"], [])

    def test_partial_empty_result_cannot_become_a_blank_reference(self):
        row = {"index": 1, "fact": fact(focus=None, area=None)}
        # No focus claim means no fabricated automatic crop.
        _, blocked = _check(row, [frame(), frame()*0, frame()], "software")
        self.assertFalse(blocked)
        row["fact"] = fact(focus=(0., 0., 1., 1.), area=None)
        _, blocked = _check(row, [frame(), frame()*0, frame()], "software")
        self.assertIn("中帧", blocked[0])
        warnings, blocked = _check(row, [frame(), frame(), frame()*0], "software")
        self.assertTrue(warnings)
        self.assertFalse(blocked)
        row["fact"]["role"] = "action"
        _, blocked = _check(row, [frame(), frame()*0, frame()], "software")
        self.assertFalse(blocked)

    def test_script_lookup_is_opt_in_for_full_recording_only(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            test = home/"a.mp4"
            test.touch()
            settings = Settings(home/"drafts", home/"work", None)
            for params in ({"script_lines": [""]}, {"script_lines": ["观测"]*241},
                           {"script_lines": ["操作"], "start": 1.}, {"script_lines": "菜单"}):
                with self.assertRaisesRegex(ValueError, "script_lines"):
                    inspect_recording(settings, str(test), "horror", **params)

    def test_scout_returns_only_submitted_terms_and_preserves_original_crops(self):
        self.assertIn("复活", _words("DSH里，复活读秒。"))
        self.assertIn("dsh", _words("DSH里，复活读秒。"))
        self.assertNotIn("活", _words("复活。"))
        thumb = _thumb(frame())
        self.assertGreater(_similarity(thumb, thumb), .99)
        self.assertEqual(_similarity(thumb, thumb*0), 0)
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            settings = Settings(home/"drafts", home/"work", None)
            plan = {"genre": "software", "media": {"duration_ms": 16000, "width": 320, "height": 180},
                    "source": "sample.mp4", "shots": [{"index": i, "fact": fact(label="", line="复活。")}
                                                       for i in range(1, 5)]}
            before = json.dumps(plan)
            def sample(args, **kw):
                Path(args[-1] % 1).write_bytes(cv2.imencode(".jpg", frame())[1].tobytes())
            lines = [[{"text": "复 活 未请求内容", "x": .2, "y": .1, "w": .4, "h": .1}]]
            with (patch("jianying_ai_mcp.screen_scout.subprocess.run", side_effect=sample) as proc,
                  patch("jianying_ai_mcp.screen_scout.recognized", return_value=lines)):
                self.assertEqual(suggestions(settings, home, plan, {}, cache_only=True), {})
                first = suggestions(settings, home, plan, {})
                again = suggestions(settings, home, plan, {}, cache_only=True)
                self.assertEqual(first, again)
                changed = {**plan, "media": {**plan["media"], "bytes": 99}}
                self.assertEqual(suggestions(settings, home, changed, {}, cache_only=True), {})
                self.assertEqual(proc.call_count, 1)
            self.assertEqual(first["text_candidates"][0]["match"], "复活")
            self.assertEqual(first["text_candidates"][0]["candidates"][0]["at"], 0)
            self.assertNotIn("未请求", str(first))
            self.assertNotIn("未请求", str(read(next((home/"work/screen-lookups").glob("*.json")))))
            self.assertEqual(json.dumps(plan), before)
            self.assertFalse(list(home.rglob("*.jpg")))

    def test_dark_probe_between_menu_samples_does_not_shift_ocr_or_repeat_windows(self):
        from jianying_ai_mcp.screen_scout import _scan
        source = frame()
        def sample(args, **kw):
            for n, value in enumerate((0, 35, 90, 120), 1):
                payload = cv2.imencode(".jpg", np.full_like(source, value))[1].tobytes()
                Path(args[-1] % n).write_bytes(payload)

        def details(image):
            return [[.25, .25, .2, .2]] if 30 < image.mean() < 40 else []

        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp)
            cfg = Settings(home/"drafts", home/"work", None)
            p = {"genre": "horror", "media": {"duration_ms": 2000}, "source": "local.mp4"}
            with (patch("jianying_ai_mcp.screen_scout.subprocess.run", side_effect=sample),
                  patch("jianying_ai_mcp.screen_scout.dark_details", side_effect=details),
                  patch("jianying_ai_mcp.screen_scout.highlight_position", return_value={"placement": "右"}),
                  patch("jianying_ai_mcp.screen_scout.recognized", return_value=[[], []]) as ocr):
                result = _scan(cfg, home, p, {"菜单"}, {})
        self.assertEqual(result["dark"][0]["at"], .5)
        self.assertEqual(result["dark"][0]["placement"], "右")
        self.assertEqual((result["sample_count"], result["dark_samples"]), (2, 4))
        self.assertEqual([p.name for p in ocr.call_args.args[0]], ["sample-0001.jpg", "sample-0003.jpg"])

    def test_scout_is_optional_and_skips_a_short_clip(self):
        plan = {"shots": [], "media": {"duration_ms": 1000}}
        self.assertEqual(suggestions(None, None, plan, {}), {})

    def test_workspace_cannot_escape_or_replace_defaults(self):
        with tempfile.TemporaryDirectory() as tmp:
            home = Path(tmp).resolve()
            initial = Settings(home/"drafts", home/"work", None)
            local = workspace_settings(initial, str(home/"different"))
            self.assertEqual(local.draft_root.parent, home/"different")
            self.assertEqual(initial.draft_root, home/"drafts")
            self.assertIs(workspace_settings(initial, None), initial)
            for wrong in ("", "relative", home.anchor):
                with self.assertRaises(ValueError):
                    workspace_settings(initial, wrong)

    def test_extra_review_uses_explicit_workspace_only_for_this_call(self):
        from jianying_ai_mcp.mcp_tools import media

        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp).resolve()
            initial = Settings(base/"drafts", base/"work", None)
            ctx = AsyncMock()
            with patch.object(Settings, "from_env", return_value=initial), \
                    patch.object(media, "inspect_export", return_value={}) as review:
                for root in (str(base/"project"), None):
                    result = asyncio.run(media.review_export("a.mp4", ctx, workspace=root, focus_times=[.8]))
                    self.assertTrue(result["success"])
                    self.assertEqual(review.call_args.args, (workspace_settings(initial, root), "a.mp4"))
                    self.assertEqual(review.call_args.kwargs["focus_times"], [.8])
                result = asyncio.run(media.review_export("a.mp4", ctx, workspace="relative"))
                self.assertFalse(result["success"])
                self.assertEqual(review.call_count, 2)

    def test_local_ocr_returns_locations_but_no_other_recognized_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            test = folder/"screen.jpg"
            test.write_bytes(cv2.imencode(".jpg", frame())[1].tobytes())
            ruler(test, folder/"scale.jpg")
            self.assertGreater((folder/"scale.jpg").stat().st_size, 0)
            lines = [[{"text": "未请求文本 菜 单 设 置", "x": .2, "y": .3, "w": .1, "h": .05}]]
            with patch("jianying_ai_mcp.screen_locator.recognized", return_value=lines):
                result = locate([{"path": str(test), "time_ms": 280}], folder, software=True,
                                keywords=["菜单"])
            self.assertEqual(result["hits"], [{"match": "菜单", "time_ms": 280, "line": [.2, .3, .1, .05]}])
            self.assertNotIn("未请求", str(result))
            self.assertTrue(result["frames"][0]["panels"])
            self.assertNotIn("未请求", risk([{"text": "未请求 /mock/folder/file"}]))
            self.assertIsNone(risk([{"text": "打开菜单"}]))

    def test_privacy_check_never_reproduces_a_path_or_key(self):
        for text in ("C:/Users/example/work/item.json", "API_KEY:example", "password=example", "output_index"):
            reason = risk([{"text": text}])
            self.assertIsNotNone(reason)
            self.assertNotIn("example", reason)

    def test_blank_region_stops_software_but_darkness_is_valid_game_evidence(self):
        empty = np.zeros((100, 180, 3), np.uint8)
        for genre in ("software", "horror"):
            row = {"fact": fact(), "index": 1, "frames": 150}
            _, blocked = _check(row, [empty]*3, genre)
            self.assertEqual(bool(blocked), genre == "software")
        self.assertFalse(boxes(empty))
        self.assertTrue(boxes(frame()))

    def test_region_sampling_preserves_quiet_part_after_many_major_cuts(self):
        bright = [(100-i, 20*i, []) for i in range(30)]
        peaks = _select_peaks(bright, {1: (8, 390, []), 2: (9, 120, []), 3: (9, 387, [])})
        self.assertTrue(any(i == 390 for _, i, _ in peaks))
        self.assertFalse(any(i == 387 for _, i, _ in peaks))
        self.assertEqual(sum(i == 120 for _, i, _ in peaks), 1)

    def test_a_held_black_tail_cannot_stand_in_for_a_fleeting_highlight(self):
        dark = np.zeros((120, 200, 3), np.uint8)
        bright = dark.copy()
        bright[65:68, 101:104] = 180
        row = {"fact": fact(role="clue", area=None, focus=(.25, .25, .6, .6)),
               "index": 1, "frames": 66, "source_frames": 30}
        _, blockers = _check(row, [bright, dark, dark], "horror")
        self.assertIn("末帧", blockers[0])
        row["frames"] = 30
        warnings, blockers = _check(row, [bright, dark, dark], "horror")
        self.assertFalse(blockers)
        self.assertIn("消失", warnings[0])
        row["fact"]["sound"] = "knock"
        self.assertEqual(_check(row, [bright, dark, dark], "horror"), ([], []))

    def test_dark_detail_crops_only_highlights_that_are_actually_there(self):
        room = np.full((540, 960, 3), 13, np.uint8)
        self.assertFalse(dark_details(room))
        for x in (420, 445):
            cv2.circle(room, (x, 225), 2, (170, 170, 170), -1)
        saved = room.copy()
        (x, y, w, h), = dark_details(room)
        self.assertLess(x*960, 418)
        self.assertGreater((x+w)*960, 447)
        self.assertTrue(y*540 < 225 < (y+h)*540)
        np.testing.assert_array_equal(saved, room)

    def test_bright_mark_uses_its_panel_as_reference_and_does_not_guess_what_it_is(self):
        screen = np.full((540, 960, 3), 7, np.uint8)
        screen[130:302, 530:760] = 28
        for x in (580, 600):
            cv2.circle(screen, (x, 254), 3, (205,)*3, -1)
        mark, = dark_details(screen)
        self.assertEqual(highlight_position(screen, mark)["placement"], "左下")
        row = {"fact": fact(role="clue", line="看右下角的亮点。", still=True, area=None,
                            focus=(.52, .2, .3, .4)), "index": 1}
        self.assertIn("候选矩形", _check(row, [screen], "horror")[1][0])
        for line in ("注意右下角的表格。", "看左下角的亮点。", "亮点在左下角还是右上角？"):
            row["fact"]["line"] = line
            self.assertEqual(_check(row, [screen], "horror")[1], [])
        screen[screen == 28] = 7
        self.assertIsNone(highlight_position(screen, mark))

    def test_bright_occluder_is_not_evidence_of_a_small_spot_on_the_frozen_frame(self):
        row = {"fact": fact(role="clue", line="左下角有白点。", still=True, area=None,
                            focus=(.25, .25, .45, .45)), "index": 3}
        screen = np.full((540, 960, 3), 12, np.uint8)
        screen[160:350, 260:600] = 244
        warnings, blockers = _check(row, [screen], "horror")
        self.assertFalse(blockers)
        self.assertTrue(any("定格起点" in w and "第 3" in w for w in warnings))
        row["fact"]["line"] = "左下角有菜单。"
        self.assertEqual(_check(row, [screen], "horror"), ([], []))
        row["fact"]["line"] = "右侧有两个白点。"
        screen.fill(12)
        for x in (420, 445):
            cv2.circle(screen, (x, 225), 2, (170,)*3, -1)
        self.assertEqual(_check(row, [screen], "horror"), ([], []))

    def test_only_tight_silent_stable_results_may_drop_a_scroll_away(self):
        img = frame()
        end = np.roll(img, 90, axis=0)
        for role, game, audio, moving in (("result", False, False, False), ("action", False, False, False),
                                          ("result", True, False, False), ("result", False, True, False),
                                          ("result", False, False, True)):
            row = {"index": 2, "source_frames": 90, "reason": "", "fact": fact(role=role,
                   area=[0., 0., 1., 1.], focus=[0., 0., 1., 1.])}
            plan = {"genre": "horror" if game else "software", "original_audio": audio, "warnings": []}
            _guard_scroll(row, [end if moving else img, img, end], plan)
            self.assertEqual(row.get("hold_at"), 45 if role == "result" and not (game or audio or moving) else None)

    def test_export_review_reserves_first_and_last_frames_beyond_shot_focus(self):
        with tempfile.TemporaryDirectory() as tmp, patch("jianying_ai_mcp.screen_production.review_export",
                                                          return_value={}) as review:
            p = Path(tmp)
            for count in (6, 10, 16, 30, 80):
                shots = [{"at": i*75, "frames": 75, "reason": "开始", "fact": fact(label="")} for i in range(count)]
                plan = {"title": "示例", "shots": shots, "blockers": [], "warnings": []}
                _review(None, p, plan, str(p/"output.mp4"))
                actual = review.call_args.kwargs
                self.assertGreaterEqual(actual["max_frames"], len(actual["focus_times"])+2)
                self.assertLessEqual(actual["max_frames"], 30)

    def test_game_review_checks_clue_freezes_skipped_by_uniform_sampling(self):
        with tempfile.TemporaryDirectory() as tmp, patch("jianying_ai_mcp.screen_production.review_export",
                                                         return_value={}) as review:
            shots = [{"at": i*60, "frames": 60, "reason": "原片", "fact": fact(label="", role="play")}
                     for i in range(65)]
            plan = {"title": "示例", "genre": "horror", "shots": shots, "blockers": [], "warnings": []}
            for i in (12, 32, 52):
                shots[i]["fact"].update(role="clue", still=True)
            _review(None, Path(tmp), plan, str(Path(tmp)/"clip.mp4"))
            times = review.call_args.kwargs["focus_times"]
            self.assertEqual(times, sorted(set(times)))
            for i in (12, 32, 52):
                self.assertIn((i*60+60*.55)/30, times)
            for s in shots:
                s["fact"]["role"] = "clue"
            _review(None, Path(tmp), plan, str(Path(tmp)/"clip.mp4"))
            self.assertLessEqual(review.call_args.kwargs["max_frames"], 30)


@skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "requires local FFmpeg")
class DraftTest(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = Settings(self.root/"drafts", self.root/"work", None,
                               ffmpeg_exe=Path(shutil.which("ffmpeg")), ffprobe_exe=Path(shutil.which("ffprobe")))
        self.source = self.root/"example.mp4"
        self.enterContext(patch("jianying_ai_mcp.screen_evidence.recognized", return_value=None))
        subprocess.run([str(self.config.ffmpeg_exe), "-nostdin", "-loglevel", "error", "-f", "lavfi",
                        "-i", "testsrc2=size=320x180:rate=30:duration=4", "-f", "lavfi", "-i",
                        "anullsrc=r=48000:cl=stereo:d=4", "-c:v", "libx264", "-c:a", "aac",
                        "-threads", "1", str(self.source)], capture_output=True, check=True)
        self.form = {"genre": "software", "source": str(self.source), "title": "录屏校验",
                     "facts": [fact(label="结果"), fact(start=1.7, end=3.6, line="", still=True, compare_to=1)]}

    def test_game_plan_shows_local_clue_crops_without_changing_the_cut(self):
        form = dict(self.form, genre="horror", facts=[fact(role="play", area=None, focus=None)])
        hit = {"at": 2.5, "box": [.45, .15, .15, .31], "placement": "左"}
        with patch("jianying_ai_mcp.screen_scout.suggestions", return_value={"dark_candidates": [hit]}) as find:
            result = produce_screen(self.config, form)
            find.assert_called_once()
            self.assertEqual(len(result["candidate_sheets"]), 1)
            self.assertTrue(Path(result["candidate_sheets"][0]).is_file())
            self.assertEqual(read(result["lock_path"])["shots"][0]["fact"]["start"], .1)
            self.assertIn("candidate_sheets", result["check"])
            self.assertNotIn("candidate_sheets", produce_screen(self.config, self.form))

    def test_plan_handoff_and_no_export_with_missing_voice(self):
        result = produce_screen(self.config, self.form)
        self.assertEqual(result["narrator"]["name"], "解说小帅")
        self.assertNotIn("voice_menu", result)
        self.assertEqual(result["status"], "planned")
        self.assertTrue(Path(result["evidence_sheets"][0]).is_file())
        self.assertTrue(Path(result["narration"]["srt_path"]).is_file())
        with patch("jianying_ai_mcp.screen_production.export_or_handoff") as export:
            blocked = produce_screen(self.config, result["brief_path"], delivery="mp4")
            export.assert_not_called()
        self.assertEqual(blocked["status"], "review_required")
        self.assertNotEqual(blocked["work"], result["work"])
        self.assertEqual(read(Path(blocked["work"])/"receipt.json"), blocked)
        self.assertNotIn("mp4_path", blocked)
        self.assertTrue(Path(result["lock_path"]).is_file())

    def test_finite_source_audio_ends_exactly_at_the_last_frame(self):
        from jianying_ai_mcp.screen_render import _source_audio
        row = {"index": 1, "at": 0, "frames": 101, "source_frames": 101,
               "fact": {"start": 0, "surprise": False}}
        cue = _source_audio(self.config, self.root, self.source, row, None)
        with wave.open(cue["source"], "rb") as source:
            self.assertEqual(source.getnframes(), 161600)
        self.assertEqual(cue["frames"], 101)
        self.assertTrue(Path(cue["source"]).name.startswith("source-audio-"))
        result = produce_screen(self.config, dict(self.form, original_audio=True,
                                facts=[fact(start=0., end=3.38)]), delivery="draft")
        self.assertFalse(result["audio_sources"]["synthesis_requested"])
        self.assertTrue(result["audio_sources"]["original"])
        self.assertEqual(result["audio_sources"]["narration"], "awaiting_voice")
        self.assertEqual(read(result["lock_path"])["total_frames"], 101)
        self.assertEqual(result["readback"]["main_segments"], 1)

    def test_voice_menu_is_opt_in_and_honours_specific_name_before_rendering(self):
        with patch("jianying_ai_mcp.screen_speaker._catalogue", return_value=([], set(), False)):
            for tier, count in (("free", 6), ("pro", 12)):
                response = produce_screen(self.config, dict(self.form, choose_voice=True, membership=tier))
                self.assertEqual(response["status"], "voice_selection_required")
                self.assertEqual(len(response["voice_menu"]["options"]), count)
                self.assertNotIn("work", response)
            locked = produce_screen(self.config, dict(self.form, voice_name="混剪解说", membership="free"))
            self.assertEqual(locked["status"], "voice_selection_required")
            response = produce_screen(self.config, dict(self.form, choose_voice=True, voice_name="深情诉说"))
        self.assertEqual(response["narration"]["name"], "深情诉说")
        self.assertEqual(response["speaker"], read(response["lock_path"])["voice"])
        self.assertEqual(response["speaker"], read(response["narration"]["request_path"])["speaker"])

    def test_implicit_voice_honours_a_new_catalogue_restriction(self):
        from dataclasses import replace
        from jianying_ai_mcp.screen_speaker import DEFAULT
        restricted = replace(DEFAULT, access="pro")
        with patch("jianying_ai_mcp.screen_speaker._catalogue", return_value=([(restricted, "new")], set(), True)):
            result = produce_screen(self.config, dict(self.form, membership="free"))
        self.assertEqual(result["status"], "voice_selection_required")
        self.assertNotIn(DEFAULT.name, [o["name"] for o in result["voice_menu"]["options"]])
        self.assertNotIn("work", result)

    def test_use_source_speech_skips_all_voice_handoffs_and_plans_in_real_time(self):
        form = dict(self.form, facts=[fact()], use_source_speech=True)
        with patch("jianying_ai_mcp.screen_production.request_voice") as handoff:
            response = produce_screen(self.config, form)
        handoff.assert_not_called()
        self.assertNotIn("narrator", response)
        self.assertEqual(response["timing"], "source")
        self.assertEqual(response["seconds"], 1.5)
        with self.assertRaisesRegex(ValueError, "voice_path"):
            produce_screen(self.config, form, voice_path="voice.json")

    def test_text_audio_and_visuals_survive_real_draft_round_trip(self):
        # A transport fixture. No provider is called, inferred or represented in a real project.
        pcm = np.int16(np.sin(np.arange(28000)*.1)*5000)
        with wave.open(str(self.root/"tone.wav"), "wb") as audio:
            audio.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            audio.writeframes(pcm.tobytes())
        pack = self.root/"fixture.json"
        pack.write_text(json.dumps({"speaker": VOICE, "provider": "jianying", "confirmed_by_editor": True,
                                    "lines": [{"text": "这是结果。", "file": "tone.wav"}]}), encoding="utf-8")
        result = produce_screen(self.config, self.form, delivery="draft", voice_path=str(pack))
        self.assertTrue(result["voice_attached"])
        self.assertTrue(any(t.startswith("旁白") for t in result["readback"]["tracks"]))
        self.assertEqual(result["readback"]["main_segments"], 2)
        self.assertEqual(result["timing"], "measured")
        self.assertIn("这是结果。", Path(result["srt_path"]).read_text(encoding="utf-8-sig"))
        from jianying_ai_mcp.mcp_tools.drafts import analyze_reference_draft

        with patch.object(Settings, "from_env", return_value=Settings(self.root/"other", self.root/"other", None)):
            workspace = Path(result["draft_path"]).parent.parent
            review = asyncio.run(analyze_reference_draft(Path(result["draft_path"]).name, AsyncMock(),
                                                          workspace=str(workspace)))
        self.assertTrue(review["success"], review)

    def test_software_risk_is_a_blocker_not_a_tts_failure(self):
        with patch("jianying_ai_mcp.screen_evidence.recognized", side_effect=lambda paths:
                   [[{"text": "C:/Users/example/log.txt"}] for _ in paths]):
            plan = produce_screen(self.config, self.form)
        self.assertTrue(any("路径" in item for item in plan["blockers"]))
        self.assertNotIn("example/log", Path(plan["lock_path"]).read_text(encoding="utf-8"))

    def test_single_voice_file_spans_two_images_and_named_evidence(self):
        line = "这是原图。现在再比较一下。"
        self.form["facts"] = [fact(line=line, still=True, evidence_id="input"),
                              fact(line="", start=2., end=3.3, line_tail="现在再比较一下。", compare_to="input")]
        pack = self.root/"fixture.json"
        pack.write_text(json.dumps({"speaker": VOICE, "provider": "jianying", "confirmed_by_editor": True,
                                    "lines": [{"text": line, "file": "sound.wav"}]}), encoding="utf-8")
        with wave.open(str(self.root/"sound.wav"), "wb") as sound:
            sound.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
            sound.writeframes(np.int16(np.sin(np.arange(92000)*.1)*3500).tobytes())
        r = produce_screen(self.config, self.form, delivery="draft", voice_path=str(pack))
        self.assertEqual(r["comparisons"][0]["before"]["name"], "input")
        self.assertEqual(r["readback"]["caption_segments"], 2)
        self.assertEqual(sum(n for k, n in r["readback"]["tracks"].items() if k.startswith("旁白")), 1)

    def test_local_inspection_works_without_transcription(self):
        local = str(self.root/"fresh")
        d = inspect_recording(self.config, str(self.source), "software", workspace=local, start=.4, end=.85)
        self.assertTrue(d["frames"])
        self.assertTrue(Path(d["frames"][0]["ruler"]).is_file())
        self.assertTrue(Path(d["regions_path"]).is_relative_to(local))
        self.assertEqual(d["ocr"], "not_requested")
        self.assertFalse(self.config.draft_root.exists())
