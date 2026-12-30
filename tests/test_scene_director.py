"""Policy tests use no media and reach the same selector the production recipe runs."""
from __future__ import annotations

from copy import deepcopy
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import numpy as np
from pydantic import ValidationError

from jianying_ai_mcp.production_graphics import ProductionError
from jianying_ai_mcp.scene_bridges import _exposures, accent_frames, compile_motion
from jianying_ai_mcp.scene_continuity import MOVES
from jianying_ai_mcp.scene_director import (
    BANKS, STYLES, TRANSITIONS, catalogue, companion_styles, impact, select_motion, validate_plan,
)
from jianying_ai_mcp.series_foley import events, resolve_labels
from jianying_ai_mcp.series_recipes import Overrides, SeriesFacts
from jianying_ai_mcp.series_scene_review import report_scenes


def plan(index, role, *styles, tag=None):
    a = index * 450
    shots = [{"style": style, "move": MOVES[style], "frames": [a+i*225, a+(i+1)*225 if len(styles) == 2 else a+120]}
             for i, style in enumerate(styles)]
    tags = [{"kind": tag, "text": "何时开始" if tag == "condition" else "决定",
             "at": a+34, "end": a+100}] if tag else []
    if "brief" in styles:
        tags = [{"kind": "pair", "text": "一", "second": "二", "at": a+380, "end": a+450}]
    return {"role": role, "continuous_framing": True, "frames": [a, a+450], "frame_clock": "floor",
            "join": "opening" if not index else "new_topic", "topic": index, "continuous_source": False,
            "illustrations": shots, "tags": tags}


def sequence():
    return [plan(0, "question", tag="choice"), plan(1, "claim", "brief", "delivery"),
            plan(2, "evidence", tag="item"), plan(3, "evidence", "workroom", "workbench"),
            plan(4, "condition", tag="condition"), plan(5, "evidence", "palette"),
            plan(6, "evidence", tag="action"), plan(7, "step", "detail_window"),
            plan(8, "claim", tag="pair"), plan(9, "evidence"), plan(10, "step", "detail_portrait")]


def direct(plans=None, *, modules=None, recent=(), rotate=False, **options):
    plans = sequence() if plans is None else plans
    audit = {"modules": modules or dict(picture="camera", motion="speaker"),
             "timeline": [{} for p in plans],
             "illustrations": [deepcopy(s) for p in plans for s in p["illustrations"]]}
    job = SimpleNamespace(title="产品演示", subject="新品", required_terms={}, overrides=Overrides(**options))
    select_motion(job, {"speaker_edit": plans}, audit, recent, rotate=rotate)
    return plans, audit


class DirectorTests(unittest.TestCase):
    def test_reachable_not_a_list_of_unusable_names(self):
        # Require a legal end-to-end selection, not just a renderer or a metadata entry.
        self.assertEqual(len(catalogue()), sum(map(len, BANKS.values())))
        for bank, items in BANKS.items():
            self.assertGreaterEqual(len(items), 40)
            for key, entry in items.items():
                with self.subTest(bank=bank, key=key):
                    self.assertTrue(any(entry["family"] in style[bank] for style in STYLES.values()))
                    role = next((r for r in entry["roles"] if r != "item"), entry["roles"][0])
                    clips = sequence()
                    clips[2]["tags"][0]["numbered_step"] = True
                    plans, audit = direct(clips, motion_pins={bank+"."+role: key})
                    self.assertIn(key, audit["modules"]["motion_ids"][bank])
                    self.assertTrue(any(k == key and seat.bank == bank and seat.role == role
                                        for seat, k in validate_plan(plans)))

    def test_unpinned_variation_and_replay_are_deterministic(self):
        plans, audit = direct()
        self.assertEqual(direct(), (plans, audit))
        self.assertEqual(direct(motion_variant=0), (plans, audit))
        self.assertNotEqual(direct(motion_variant=1), (plans, audit))
        _, another = direct(recent=[audit["scene_history"]])
        self.assertNotEqual(audit["modules"]["motion_style"], another["modules"]["motion_style"])
        for row in audit["illustrations"]:
            self.assertTrue(row.get("design"))
        seen = {bank: set() for bank in BANKS}
        for v in range(192):
            clips = sequence()
            # A longer return needs enough room before the next label. Exercise
            # both dense and loose timing, with real steps and spoken questions.
            clips[2]["tags"][0]["numbered_step"] = bool(v % 2)
            if v % 3:
                clips[2]["tags"][0].update(at=960, end=1026)
            p, info = direct(clips, motion_variant=v)
            self.assertEqual(p[1]["illustrations"][0]["design"], p[1]["illustrations"][1]["design"])
            self.assertEqual(p[3]["illustrations"][0]["design"], p[3]["illustrations"][1]["design"])
            items = info["motion_direction"]["selections"]
            strong = [e["frames"][0] for e in items if e["energy"] == 3]
            self.assertTrue(all(y-x >= 360 for x, y in zip(strong, strong[1:])))
            for bank, ids in info["modules"]["motion_ids"].items():
                seen[bank].update(ids)
                self.assertFalse(any(a == b for a, b in zip(ids, ids[1:])), ids)
        for bank, ids in seen.items():
            self.assertEqual(ids, set(BANKS[bank]), bank)

    def test_whole_arrangement_retry_keeps_the_same_seats_and_reduces_repeats(self):
        def repeats(history, info):
            keys = info["modules"]["motion_ids"]
            return [sum(k in old["motion_ids"][bank] for bank in keys for k in keys[bank]) for old in history]

        history = []
        improved = 0
        for variant in range(20):
            base, initial = direct(recent=history, motion_variant=variant)
            plans, result = direct(recent=history, motion_variant=variant, rotate=True)
            self.assertEqual((plans, result), direct(recent=history, motion_variant=variant, rotate=True))
            self.assertEqual(initial["modules"]["motion_style"], result["modules"]["motion_style"])
            self.assertEqual([(s.name, s.start) for s, _ in validate_plan(plans)],
                             [(s.name, s.start) for s, _ in validate_plan(base)])
            before, after = repeats(history, initial), repeats(history, result)
            self.assertLessEqual(after, before)
            improved += int(after < before)
            history = [result["scene_history"], *history[:2]]
        self.assertGreater(improved, 0)

    def test_no_visual_action_on_same_topic_splice_screens_or_protected_proof(self):
        for flag in (dict(continuous_source=True), dict(join="continue"), dict(topic=0),
                     dict(role="operation"), dict(motion_protected=True)):
            p = [plan(0, "question"), {**plan(1, "evidence"), **flag}]
            self.assertEqual(validate_plan(direct(p)[0]), [])
            with self.assertRaises(ProductionError):
                direct(p, motion_pins={"transition.topic": "ink_bloom"})
        for opt in (dict(scene_motion="simple"), dict(illustration_policy="legacy"),
                    dict(captions="plain"), dict(picture="camera"),
                    dict(modules={"motion": "still", "picture": "camera"}),
                    dict(modules={"motion": "speaker", "picture": "proof"}),
                    dict(modules={"motion": "speaker", "picture": "camera", "card": "compare"})):
            self.assertEqual(validate_plan(direct(**opt)[0]), [])
            with self.assertRaises(ProductionError):
                direct(**opt, motion_pins={"accent.choice": "fork_path"})

    def test_mixed_themes_heavy_pairs_and_orphans_rejected(self):
        for pins in ({"design.setting": "studio_iris", "transition.setting": "whip_pan"},
                     {"design.setting": "paper_arch", "transition.setting": "lens_drop"},
                     {"design.division": "binding_tape", "accent.division": "split_gate"},
                     {"design.division": "instantly_missing"},
                     {"design.division": "studio_iris"},
                     {"transition.return": "folio_curl"},
                     {"transition.return": "survey_crop"},
                     {"accent.division": "clapper_close"},
                     {"transition.division": "deck_lift", "transition.return": "edge_trace"}):
            with self.subTest(pins=pins), self.assertRaises(ProductionError):
                direct(motion_pins=pins)
        p, _ = direct(motion_pins={"design.setting": "studio_iris"})
        for change in ({"design": "studio_wings"}, {"transition": "whip_pan"}, {"accent": "fork_path"}):
            clone = deepcopy(p)
            clone[3]["illustrations"][1].update(change)
            with self.assertRaises(ProductionError):
                validate_plan(clone)
        p[0]["tags"][0]["accent"] = "seal_press"
        with self.assertRaises(ProductionError):
            validate_plan(p)

    def test_no_certification_symbol_on_question_or_timer_without_time(self):
        for key in ("proof_tick", "seal_press", "quote_hooks"):
            with self.assertRaises(ProductionError):
                direct(motion_pins={"accent.item": key})
        for text in ("是否合适", "怎么分工", "这期分几类", "设计分几步"):
            q = sequence()
            q[4]["tags"][0]["text"] = text
            with self.assertRaises(ProductionError):
                direct(q, motion_pins={"accent.condition": "hourglass_turn"})
        for text in ("何时开始", "等三个月吗", "需要几分钟", "什么时候签约"):
            q = sequence()
            q[4]["tags"][0]["text"] = text
            direct(q, motion_pins={"accent.condition": "hourglass_turn"})

    def test_gallery_and_director_share_companion_rules_and_never_stack_palette(self):
        for name, item in BANKS["design"].items():
            if "palette" in item["roles"]:
                for bank in ("transition", "accent"):
                    self.assertFalse(any(companion_styles(name, bank, k) for k in BANKS[bank]))
        self.assertFalse(companion_styles("paper_arch", "transition", "lens_drop"))
        self.assertIn("workshop", companion_styles("drafting_square", "transition", "matte_bars"))
        self.assertIn("workshop", companion_styles("drafting_square", "accent", "relay_pass"))
        clips, _ = direct(motion_pins={"design.setting": "plan_elevation", "transition.setting": "light_well"})
        for shot in clips[3]["illustrations"]:
            shot.pop("design")
        with self.assertRaisesRegex(ProductionError, "主分镜"):
            validate_plan(clips)

    def test_face_is_clear_by_the_late_release_including_an_off_centre_face(self):
        img = np.full((192, 108, 3), 128, np.uint8)
        for key, meta in TRANSITIONS.items():
            if "return" not in meta["roles"]:
                continue
            for f, bgra in enumerate(_exposures(key, img, face=([.42, .38], .15))):
                if not f:
                    self.assertTrue((bgra[:, :, 3] == 255).all())
                if f/(meta["frames"]-1) >= .61:
                    self.assertFalse(bgra[64:82, 34:57, 3].any(), (key, f))

    def test_editor_controls_are_not_part_of_fact_form(self):
        with self.assertRaises(ValidationError):
            SeriesFacts.model_validate({"content_type": "tutorial", "motion_variant": 2,
                                        "facts": [{"role": "claim", "source_id": "a", "first": 1}]})
        for value in (True, -1, 65536, 1.2):
            with self.assertRaises(ValidationError):
                Overrides(motion_variant=value)

    def test_no_accents_under_photos_and_no_duplicate_desk_bridge(self):
        p, _ = direct()
        self.assertNotIn("accent", p[1]["tags"][0])
        self.assertNotIn("bridge", p[3])
        self.assertNotIn("bridge", p[4])
        self.assertNotIn("transition", p[3]["illustrations"][0])
        self.assertIn("transition", p[3]["illustrations"][1])
        self.assertNotEqual("bridge" in p[1], "bridge" in p[2])
        p[2]["join"] = "continue"
        with self.assertRaises(ProductionError):
            validate_plan(p)

    def test_edge_overlays_can_be_removed_with_sound_without_a_missing_face(self):
        p, _ = direct([plan(0, "claim"), plan(1, "evidence")], motion_pins={"transition.topic": "folio_curl"})
        q = p[1]
        at = q["frames"][0]
        q["sound_marks"] = [{"action": "turn", "start": at, "impact": at, "frames": 6, "volume": .03}]
        sounds = [{"source": "action-turn.wav", "start": at*1_000_000//30, "duration": 200000, "volume": .03}]
        report = {"camera": [dict(frames=row["frames"], clear_edges=False) for row in p], "marks": []}
        self.assertEqual(compile_motion(None, None, p, [], [], report, validate_plan(p)), ([], []))
        resolve_labels(p, report, sounds, 30)
        self.assertFalse(sounds)
        self.assertEqual(len(report_scenes(report, 900)["omitted_motion"]), 1)

    def test_omit_a_division_recap_contact_when_text_does_not_clear(self):
        p, _ = direct(motion_pins={"accent.division": "relay_pass"})
        q = p[1]
        tag = q["tags"][0]
        at = dict(events(tag, q))["press"]
        tag["sound_marks"] = [{"action": "press", "start": at, "impact": at, "frames": 6, "volume": .03}]
        sounds = [{"source": "action-press.wav", "start": at*1_000_000//30, "duration": 200000, "volume": .03}]
        mark = {"kind": "division", "frames": q["illustrations"][1]["frames"], "accent": "relay_pass"}
        resolve_labels(p, {"marks": [mark]}, sounds, 30)
        self.assertEqual(mark["sound_marks"][0]["impact"], at)
        resolve_labels(p, {"marks": []}, sounds, 30)
        self.assertFalse(sounds)

    def test_real_contacts_align_with_reveal_and_native_tag(self):
        p, _ = direct()
        for seat, key in validate_plan(p):
            if seat.field == "transition" or seat.role == "return":
                mark = dict(events(seat.owners[0]))
                self.assertEqual(mark["turn" if seat.role == "return" else "slide"],
                                 seat.start + impact(TRANSITIONS[key]))
            if seat.bank == "accent" and seat.role != "division":
                tag = seat.owners[0]
                sample = list(accent_frames(key, (324, 88), seat.end-seat.start))
                self.assertFalse(sample[0].any() or sample[-1].any())
                hit = next(events(tag))[1] - seat.start
                self.assertGreater(np.mean(sample[hit][32:55, 85:225, 3]), 200)

    def test_untracked_sample_does_not_claim_a_rendered_palette(self):
        p, _ = direct([plan(0, "evidence", "palette")])
        scene = p[0]["illustrations"][0]
        report = {"illustrations": [{**scene, "fallback": "取样点不稳定"}]}
        self.assertEqual(compile_motion(None, None, p, [], [], report, validate_plan(p)), ([], []))
        self.assertEqual(report["motion"]["placed"], [])
        self.assertEqual(report["motion"]["omitted"][0]["id"], scene["design"])

    def test_empty_or_unreadable_headroom_never_leaves_a_lonely_effect(self):
        p, _ = direct([plan(0, "question", tag="choice")])
        report = {"marks": []}
        with patch("jianying_ai_mcp.scene_bridges.encode_layer", side_effect=AssertionError):
            self.assertEqual(compile_motion(None, None, p, [], [], report, validate_plan(p)), ([], []))
        self.assertEqual(report["motion"]["placed"], [])
        self.assertEqual(len(report["motion"]["omitted"]), 1)
