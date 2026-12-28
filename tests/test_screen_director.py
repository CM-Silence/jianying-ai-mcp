import hashlib
from itertools import product
from unittest import TestCase

import numpy as np

from jianying_ai_mcp import screen_director as director
from jianying_ai_mcp.screen_designs import DESIGNS, Stage, render_design
from jianying_ai_mcp.screen_director import (
    ACCENTS, TRANSITIONS, Brief, Fact, catalogue, compatible, compile_plan, inventory,
)
from jianying_ai_mcp.screen_render import _camera, _caption_lines, _captions, _label, _shadow_detail


MEDIA = {"duration_ms": 50000, "has_video": True, "width": 1920, "height": 1080, "has_audio": True}
FRAME = (.12, .2, .78, .75)
FOCUS = (.13, .23, .32, .48)


def shot(role="result", start=1., end=4., **kwargs):
    return {"topic": "对照", "role": role, "line": "看这个按钮。", "start": start, "end": end,
            "area": FRAME, **kwargs}


def brief(*items, game=False):
    return {"title": "短片", "source": "clip.mp4", "genre": "horror" if game else "software",
            "facts": list(items)}


class DirectorTest(TestCase):
    def test_decimal_source_interval_keeps_its_bounds_late_in_a_recording(self):
        for end in (172.2, 217.0):
            self.assertEqual(Fact.model_validate(shot(start=172., end=end)).end, end)
        for end in (172.199999, 217.000001):
            with self.assertRaisesRegex(ValueError, "有效区间"):
                Fact.model_validate(shot(start=172., end=end))

    def test_long_programs_keep_all_beats_without_a_short_form_ceiling(self):
        facts = [shot(start=i*4., end=i*4.+3.9, topic=f"第{i//25}步", line=f"保留操作{i}。")
                 for i in range(120)]
        media = {**MEDIA, "duration_ms": 490000}
        base = brief(*facts)
        p = compile_plan(base, media)
        r = p["runtime"]
        self.assertEqual((r["edit_intent"], r["fit"], r["seconds"]), ("complete", "unspecified", 468.))
        self.assertEqual(len(r["chapters"]), 5)
        self.assertEqual(r["chapters"][-1]["end_s"], 468.)
        self.assertTrue(any("等分" in m for m in p["warnings"]))
        for bounds, expected in (([15, 60], "long"), ([470, 490], "short"), ([460, 470], "within")):
            test = compile_plan(dict(base, duration_range_s=bounds, edit_intent="highlights"), media)
            self.assertEqual(test["shots"], p["shots"])
            self.assertEqual(test["runtime"]["fit"], expected)
        for bounds in ([3, 2], [0, 1], [1, float("inf")], [True, 4]):
            with self.assertRaises(ValueError):
                Brief.model_validate(dict(base, duration_range_s=bounds))
        with self.assertRaises(ValueError):
            Brief.model_validate(brief(*(facts*2+facts[:1])))

    def test_narrated_still_does_not_inherit_long_search_window_or_lose_a_quiet_beat(self):
        p = compile_plan(brief(shot(still=True, end=31.), shot(line="", start=31., end=35., still=True)),
                         MEDIA, voice_frames=[63, 0])
        self.assertEqual([o["frames"] for o in p["shots"]], [66, 120])
        self.assertEqual(p["runtime"]["still_s"], 6.2)
        self.assertEqual(p["runtime"]["speech_s"], 2.1)
        self.assertEqual(p["runtime"]["extra_hold_s"], 0)
        self.assertEqual(p["runtime"]["basis"], "measured")

    def test_already_tightly_cropped_control_does_not_duplicate_itself(self):
        s = shot("action", area=(.1, .5, .4, .12), focus=(.12, .51, .36, .09), on_screen="开始")
        row = compile_plan(brief(s), MEDIA)["shots"][0]
        self.assertIn(row["design"], ("ui_field", "ui_paragraph", "ui_read"))

    def test_existing_explanation_never_requires_voice_or_extends_shots(self):
        data = dict(brief(shot(start=0., end=1.)), use_source_speech=True)
        plan = compile_plan(data, MEDIA)
        self.assertEqual((plan["total_frames"], plan["timing"], plan["voice"]), (30, "source", None))
        self.assertTrue(plan["original_audio"])
        self.assertFalse(plan["blockers"])
        for opts in (dict(choose_voice=True), dict(voice_name="解说小帅"), dict(original_audio=False),
                     dict(facts=[shot(still=True)])):
            with self.assertRaises(ValueError):
                compile_plan({**data, **opts}, MEDIA)
        with self.assertRaises(ValueError):
            compile_plan(data, dict(MEDIA, has_audio=False))
        with self.assertRaises(ValueError):
            compile_plan(data, MEDIA, voice_frames=[20])
        effects_only = compile_plan(dict(brief(shot()), original_audio=True), MEDIA)
        self.assertEqual(effects_only["narrator"]["name"], "解说小帅")

    def test_immediate_language_only_prompts_review_for_a_distant_game_payoff(self):
        for start, topic, line, expected in [
            (30., "对照", "你猜接下来怎样？", True),
            (30., "第二局", "你猜接下来怎样？", False),
            (30., "对照", "过了一会儿。", False),
            (7., "对照", "你猜接下来怎样？", False),
        ]:
            shots = [shot("clue", 1., 3.), shot("pause", start, start+2., line=line, topic=topic),
                     shot("action", start+2., start+4., topic=topic)]
            p = compile_plan(brief(*shots, game=True), MEDIA)
            self.assertEqual(any("当场反应" in w for w in p["warnings"]), expected)
            self.assertFalse(any("当场反应" in w for w in p["blockers"]))

    def test_clue_needs_a_later_payoff_in_the_same_game_event(self):
        clue = shot("clue", 11., 12., still=True)
        wait = shot("pause", 12., 13.)
        for role, t, topic, should_block in [
            ("action", 9., "对照", True), ("play", 9., "对照", True),
            ("action", 13., "对照", False), ("action", 9., "另一局", False),
        ]:
            action = shot(role, t, t+2., topic=topic)
            p = compile_plan(brief(clue, wait, action, game=True), MEDIA)
            self.assertEqual(any("早于" in b for b in p["blockers"]), should_block)
        p = compile_plan(brief(clue, shot("action", 9., 10., compare_to=1), game=True), MEDIA)
        self.assertFalse(any("早于" in b for b in p["blockers"]))

    def test_a_clue_freeze_is_not_evidence_of_a_second_occurrence(self):
        start = shot("clue", 9., 10., still=True, evidence_id="first", line="这里亮了。")
        next_round = shot("play", 11., 13., topic="新一局")
        for t, line, expected in [(9., "这次又亮了。", True), (9., "回放一下。", False),
                                  (15., "这次又亮了。", False)]:
            second = shot("clue", t, t+2., still=True, topic="新一局", line=line, evidence_id="another")
            p = compile_plan(brief(start, next_round, second, game=True), MEDIA)
            self.assertEqual(any("线索定格" in w for w in p["warnings"]), expected)
            self.assertFalse(any("线索定格" in w for w in p["blockers"]))
            self.assertEqual(p["shots"][2]["fact"]["start"], t)

    def test_backtracking_after_a_reaction_only_prompts_review_within_one_event(self):
        first = [shot("clue", 20., 21., still=True), shot("play", 21., 22.)]
        for topic, role, text, expected in [
            ("对照", "play", "它来了。", True), ("下一局", "play", "它来了。", False),
            ("对照", "reset", "又开始了。", False), ("对照", "action", "再看一遍。", False),
        ]:
            last = shot(role, 9., 11., line=text, topic=topic)
            p = compile_plan(brief(*first, last, game=True), MEDIA)
            self.assertEqual(any("在线索和反应后" in w for w in p["warnings"]), expected)
            self.assertFalse(any("在线索和反应后" in w for w in p["blockers"]))

    def test_distant_reset_prompts_continuity_review_on_game_only(self):
        for start, expected in [(5., False), (24., True)]:
            shots = [shot("play", 1., 4.), shot("reset", start, start+2.)]
            p = compile_plan(brief(*shots, game=True), MEDIA)
            self.assertEqual(any("不同局" in w for w in p["warnings"]), expected)

    def test_wide_control_in_a_short_opening_clause_keeps_all_its_letters(self):
        a = shot("action", line="点开，继续下一关。", still=True, focus=(.2, .8, .33, .065),
                 on_screen="NEXT")
        b = shot("action", 6., 8., line="", line_tail="继续下一关。")
        result = compile_plan(brief(a, b, game=True), MEDIA, voice_frames=[72, 0])
        first, second = result["shots"]
        self.assertEqual(first["design"], "detail_strip")
        self.assertGreaterEqual(first["line_frames"], 30)
        self.assertEqual(first["line_frames"]+second["line_frames"], 72)

    def test_literal_list_and_question_use_only_the_supplied_copy(self):
        wide = shot("result", line="我只给了一个框。能画好吗？", focus=FOCUS, columns=3)
        narrow = shot("result", 6., 9.3, line="宽边，圆角，阴影都还在。", focus=(.2, .24, .22, .52))
        plan = compile_plan(brief(wide, narrow), MEDIA, voice_frames=[78, 95])
        a, b = plan["shots"]
        self.assertEqual((a["lead_in"], a["heading"]), ("我只给了一个框", "能画好吗？"))
        self.assertEqual(b["design"], "caption_side")
        self.assertEqual([p["text"] for p in b["points"]], ["宽边", "圆角", "阴影都还在"])
        shot_data = {"overlays": []}
        _label(b, shot_data, False)
        self.assertEqual(len(shot_data["overlays"]), 3)
        for overlay in shot_data["overlays"]:
            self.assertIn(overlay["text"], narrow["line"])
            self.assertGreaterEqual(overlay["frames"], 30)
            self.assertEqual(overlay["frames"]+overlay["offset_frame"], b["frames"])
        self.assertFalse(b["accent"] or b["transition"])
        for other in ({"role": "action"}, {"label": "手动标签"}, {"focus": FOCUS, "columns": 3},
                      {"line": "这是很长的一段，不能，恰好拆成三排。"}, {"compare_to": 1}):
            row = compile_plan(brief(wide, {**narrow, **other}), MEDIA, voice_frames=[78, 95])["shots"][1]
            self.assertFalse(row["points"])

    def test_internal_topic_does_not_become_screen_copy(self):
        draft = brief(shot("context", topic="镜头备注"), shot("result", 6, 10, topic="制作步骤"))
        plan = compile_plan(draft, MEDIA)
        self.assertFalse(any(row["heading"] for row in plan["shots"]))
        draft["facts"][0]["line"] = "没有声音。怎么操作？"
        self.assertEqual(compile_plan(draft, MEDIA)["shots"][0]["heading"], "怎么操作？")

    def test_shot_geometry_is_always_in_source_space(self):
        f = Fact.model_validate(shot(focus=FOCUS))
        self.assertAlmostEqual(f.local_focus()[0], .01/.78)
        self.assertAlmostEqual(f.local_focus()[3], .48/.75)
        for invalid in ({"start": -1.}, {"start": True}, {"focus": (.01, .21, .11, .4)},
                        {"area": [-1., .1, 1., 1.]}, {"focus": [0., .3, float("nan"), .4]},
                        {"area": [False, .1, .2, .4]}, {"design": "matched"}, {"line": "a\nb"}):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                Fact.model_validate({**shot(), **invalid})

    def test_gate_evidence_and_genre_conflicts(self):
        for row in (brief(shot(area=None)), brief(shot("play")), brief(shot(surprise=True)),
                    brief(shot("context", sound="rain"), game=True), brief(shot(end=8., columns=3)),
                    brief(shot(columns=3, focus=FOCUS), game=True), brief(shot("compare", compare_to=1)),
                    brief(shot(), shot("compare", 3., 6., compare_to=1)),
                    brief(shot(), shot("result", 4., 7., compare_to=1, columns=3, focus=FOCUS)),
                    brief(shot("play", still=True, surprise=True), game=True),
                    brief(shot("play", start=47., end=51.), game=True)):
            with self.subTest(row=row), self.assertRaises(ValueError):
                compile_plan(row, MEDIA)

    def test_unproven_comparison_never_renders_an_invented_pair(self):
        plan = compile_plan(brief(shot("compare", focus=FOCUS)), MEDIA)
        self.assertTrue(any("前序证据" in x for x in plan["blockers"]))
        self.assertNotEqual(DESIGNS[plan["shots"][0]["design"]].needs, "proof")
        self.assertTrue(any("解说小帅" in x for x in plan["blockers"]))

    def test_reference_pair_uses_two_editable_labels_but_never_a_question_or_direction(self):
        left = shot("result", label="原图", evidence_id="基线", focus=FOCUS, still=True)
        right = shot("compare", 8, 12, label="修订后", compare_to="基线", focus=FOCUS, still=True)
        row = compile_plan(brief(left, right), MEDIA)["shots"][1]
        self.assertIn(row["design"], ("matched", "ui_baseline"))
        self.assertEqual(row["pair_labels"], ["原图", "修订后"])
        self.assertFalse(row["heading"])
        data = {"overlays": []}
        _label(row, data, False)
        self.assertEqual([o["text"] for o in data["overlays"]], row["pair_labels"])
        x = [o["clip"]["transform_x"] for o in data["overlays"]]
        self.assertLess(x[0], 0)
        self.assertGreater(x[1], 0)
        unlabelled = brief({**left, "label": ""}, {**right, "label": "", "role": "result"})
        result = compile_plan(unlabelled, MEDIA)["shots"][1]
        self.assertIn(result["design"], ("matched", "ui_baseline"))
        self.assertEqual(result["pair_labels"], [])
        for a, b in [("看清了吗？", "修订后"), ("原图", "对照原图"), ("初版", "初版"), ("", "图")]:
            p = compile_plan(brief({**left, "label": a}, {**right, "label": b}), MEDIA)
            self.assertEqual(p["shots"][1]["pair_labels"], [], (a, b))

    def test_shadow_detail_preserves_black_and_white_does_not_reverse_contrast(self):
        ramp = np.arange(256, dtype=np.uint8)
        frame = np.tile(ramp[None, :, None], (4, 1, 3))
        out = _shadow_detail(frame)
        curve = out[0, :, 0].astype(int)
        self.assertEqual((curve[0], curve[-1]), (0, 255))
        self.assertTrue((np.diff(curve) >= 0).all())
        self.assertGreater(curve[24], 24)
        np.testing.assert_array_equal(out[:, :, 0], out[:, :, 2])
        np.testing.assert_array_equal(frame[0, :, 0], ramp)

    def test_reference_name_survives_inserting_a_silent_menu_or_reordering(self):
        source = shot("action", evidence_id="原始图", focus=FOCUS)
        result = shot("compare", 9, 13, compare_to="原始图", focus=FOCUS)
        before = brief(source, result)
        after = brief(shot("context", 5, 7, line=""), source, result)
        for b, ref in ((before, 1), (after, 2)):
            p = compile_plan(b, MEDIA)
            self.assertEqual(p["comparisons"][0]["before"]["index"], ref)
            self.assertEqual(p["shots"][-1]["fact"]["compare_to"], ref)
            self.assertEqual(b["facts"][-1]["compare_to"], "原始图")
        with self.assertRaises(ValueError):
            compile_plan(brief(result, source), MEDIA)
        with self.assertRaises(ValueError):
            compile_plan(brief(source, source, result), MEDIA)

    def test_voice_is_measured_per_line_and_keeps_breath_gap(self):
        b = brief(shot(), shot("action", 8, 10, line=""), shot(start=15, end=18))
        plan = compile_plan(b, MEDIA, voice_frames=[108, 0, 65])
        self.assertFalse(plan["blockers"])
        self.assertEqual([r["at"] for r in plan["shots"]], [0, 111, 171])
        self.assertEqual(plan["total_frames"], 261)
        self.assertEqual(plan["timing"], "measured")
        for bad in ([1, 2], [1, 3, 1], [1, 0, -1], [1., 0, 2], [True, 0, 4]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                compile_plan(b, MEDIA, voice_frames=bad)

    def test_columns_proof_and_same_topic_continuity_are_deterministic(self):
        b = brief(shot(focus=FOCUS), shot("compare", 5, 9, compare_to=1, focus=FOCUS),
                  shot("result", 10, 14, columns=3, focus=FOCUS, topic="成品"))
        plan = compile_plan(b, MEDIA)
        self.assertEqual(plan, compile_plan(Brief.model_validate(b), MEDIA))
        self.assertEqual(plan["seed"], compile_plan({**b, "source": "other/clip.mp4"}, MEDIA)["seed"])
        one, two, three = plan["shots"]
        self.assertIsNone(two["transition"])
        self.assertEqual(DESIGNS[two["design"]].needs, "proof")
        self.assertEqual(DESIGNS[three["design"]].needs, "columns")
        self.assertIsNotNone(three["transition"])
        self.assertNotEqual(one["design"], two["design"])

    def test_one_sentence_can_bridge_a_still_and_live_action_without_double_reading(self):
        line = "这是原图。现在打开另一个开关。"
        first = shot(line=line, still=True)
        tail = shot("action", 5, 7, line="", line_tail="现在打开另一个开关。")
        a, b = compile_plan(brief(first, tail), MEDIA, voice_frames=[105, 0])["shots"]
        self.assertEqual((a["voice_frames"], b["voice_frames"]), (105, 0))
        self.assertEqual(a["frames"], b["at"])
        self.assertEqual(a["line_frames"]+b["line_frames"], 105)
        self.assertIsNone(b["transition"])
        self.assertEqual("".join(c["text"] for s in (a, b) for c in _captions(s)), line)
        for bad in ({"line_tail": "未出现的文字"}, {"line": "重复朗读"}, {"line_tail": line}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                compile_plan(brief(first, {**tail, **bad}), MEDIA)

    def test_correction_does_not_randomize_unrelated_shots(self):
        items = [shot("action", 1, 5), shot("result", 8, 13, topic="结果", focus=FOCUS)]
        a = compile_plan(brief(*items), MEDIA)
        items[0].update(start=1.2, end=5.2)
        b = compile_plan(brief(*items), MEDIA)
        self.assertNotEqual(a["seed"], b["seed"])
        self.assertEqual(a["shots"][1], b["shots"][1])

    def test_scare_restrictions_survive_timing_changes(self):
        b = brief(shot("play", 1, 5), shot("action", 5, 6, line="", surprise=True, topic="突发", label="高能"),
                  shot("reset", 6, 10, topic="重来"), game=True)
        plan = compile_plan(b, MEDIA, voice_frames=[60, 0, 32])
        self.assertEqual([r["warning"] for r in plan["shots"]], [True, True, False])
        for r in plan["shots"][:2]:
            self.assertIsNone(r["accent"])
            self.assertIsNone(r["transition"])
        self.assertFalse(plan["blockers"])
        b["facts"][0]["end"] = 1.4
        self.assertTrue(compile_plan(b, MEDIA, voice_frames=[63, 0, 32])["blockers"])

    def test_play_warns_on_dead_air_but_explicit_detail_freeze_is_allowed(self):
        live = compile_plan(brief(shot("play", 1, 13), game=True), MEDIA)
        self.assertTrue(any("实况是否仍在推进" in w for w in live["warnings"]))
        self.assertFalse(any("四成" in w for w in live["blockers"]))
        for still in (False, True):
            item = shot("play", 1, 1.4, still=still, focus=FOCUS)
            plan = compile_plan(brief(item, game=True), MEDIA, voice_frames=[90])
            self.assertEqual(any("实况不足" in b for b in plan["blockers"]), not still)

    def test_long_wait_gate_exempts_deliberate_silent_shots(self):
        slow = [shot(start=t, end=t+11, line="看！") for t in (1., 12., 23.)]
        self.assertTrue(any("长等待" in b for b in compile_plan(brief(*slow), MEDIA)["blockers"]))
        for f in slow:
            f["line"] = ""
        self.assertFalse(any("长等待" in b for b in compile_plan(brief(*slow), MEDIA)["blockers"]))

    def test_focus_camera_axes_are_complete_with_no_edges_exposed(self):
        row = Fact.model_validate(shot(focus=FOCUS))
        for key in ("click_zoom", "retreat", "pull_back", "fear_room", "fear_peek", "drift"):
            axes = _camera(key, row, 100)
            for i in range(0, len(axes), 3):
                z, x, y = axes[i:i+3]
                self.assertEqual(z["time"], x["time"])
                self.assertEqual(z["time"], y["time"])
                self.assertLessEqual(max(abs(x["value"]), abs(y["value"])), z["value"]-1+1e-5)

    def test_readable_captions_never_change_source_or_exceed_a_shot(self):
        line = "打开这个对话框，再换成刚存好的版本。看，前后的变化，清楚吗？"
        self.assertEqual("".join(_caption_lines(line)), line)
        row = compile_plan(brief(shot(line=line)), MEDIA)["shots"][0]
        cues = _captions(row)
        self.assertTrue(all(c["end_frame"] > c["start_frame"] for c in cues))
        self.assertLessEqual(cues[-1]["end_frame"], row["frames"])
        self.assertEqual("".join(c["text"] for c in cues), line)


class ScreenBanksTest(TestCase):
    def test_registry_disjointness_and_joint_eligibility(self):
        for genre, other in (("software", "fear_"), ("horror", "ui_")):
            db = catalogue(genre)
            for group in ("designs", "transitions", "accents"):
                self.assertGreaterEqual(len(db[group]), 40)
                self.assertFalse(any(k.startswith(other) for k in db[group]))
            reached = [set(), set(), set()]
            total = 0
            for key in db["designs"]:
                for tr, ac in director._eligible_pairs(genre, DESIGNS[key], TRANSITIONS, ACCENTS):
                    total += 1
                    reached[0].add(key)
                    reached[1].add(tr)
                    reached[2].add(ac)
            self.assertEqual(total, inventory(genre)["compatible_before_timing"])
            self.assertGreaterEqual(total, 40**3)
            self.assertLess(total, db["cartesian"])
            for found, bank in zip(reached, ("designs", "transitions", "accents")):
                self.assertEqual(found, set(db[bank]))

    def test_forbidden_energies_families_and_cross_genre_combinations(self):
        self.assertFalse(compatible("software", "fear_parallel"))
        self.assertFalse(compatible("horror", "drift", "ui_compare"))
        for (k, t), (a, mark) in product(TRANSITIONS.items(), ACCENTS.items()):
            if t["family"] == mark["family"] or t["energy"]+mark["energy"] > 5:
                self.assertFalse(compatible("software", "drift", k, a))

    def test_all_layouts_make_distinguishable_frames_without_mutating_evidence(self):
        rng = np.random.default_rng(237)
        source = rng.integers(0, 255, (180, 320, 3), dtype=np.uint8)
        copy = source.copy()
        for genre in director.ROLES:
            found = {}
            for key, layout in DESIGNS.items():
                if genre not in layout.genres:
                    continue
                digest = hashlib.sha256()
                for t in (0., .25, .66, 1.):
                    needs = {"focus": FOCUS} if layout.needs in ("columns", "focus") else {}
                    if layout.needs == "proof":
                        needs["proof"] = 255-source
                    img = render_design(key, source, t, genre=genre, size=(320, 180), **needs)
                    self.assertEqual(img.shape, source.shape)
                    self.assertGreater(float(np.std(img)), 1.)
                    digest.update(img.tobytes())
                self.assertNotIn(digest.digest(), found, key)
                found[digest.digest()] = key
        np.testing.assert_array_equal(source, copy)

    def test_edge_focus_keeps_both_ends_inside_a_portrait_crop(self):
        frame = np.zeros((380, 100, 3), np.uint8)
        for y in (0., .95):
            stage = Stage(frame, .5, (320, 180), "software", (.94, y, .06, .05), None)
            x, top, w, h = stage.locate(stage.live(1.42))
            self.assertGreaterEqual(min(x, top), -1e-6)
            self.assertLessEqual(max(x+w, top+h), 1.000001)
