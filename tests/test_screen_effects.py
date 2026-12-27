"""Small, deterministic frame clocks. No footage, encoder or draft required."""
from itertools import combinations
from unittest import TestCase

import cv2
import numpy as np

from jianying_ai_mcp import scene_accents, scene_transitions
from jianying_ai_mcp.screen_effects import ACCENTS, TRANSITIONS, render_accent, render_transition


def _source(w, h):
    y, x = np.ogrid[:h, :w]
    bgr = np.zeros((h, w, 3), np.uint8)
    bgr[:, :, 0] = 25+x*192//w
    bgr[:, :, 1] = 27+y*190//h
    bgr[:, :, 2] = 48+((x//9+y//13) % 2)*129
    return bgr


def _special(catalogue):
    return [(k, v) for k, v in catalogue.items() if len(v["genres"]) == 1]


def _variants(seq):
    """Mirror the entire animation as a unit, never a frame at a time."""
    for a in (seq, seq[:, ::-1]):
        yield a
        yield a[:, :, ::-1]


class ScreenEffectsTests(TestCase):
    def test_genre_counts_metadata_and_unchanged_shared_catalogues(self):
        for catalogue, original in ((TRANSITIONS, scene_transitions.TRANSITIONS),
                                    (ACCENTS, scene_accents.ACCENTS)):
            self.assertEqual(len({v["name"] for v in catalogue.values()}), len(catalogue))
            self.assertEqual(len({v["description"] for v in catalogue.values()}), len(catalogue))
            self.assertIn(len(set(catalogue) & set(original)), range(38, 41))
            for genre, prefix in (("software", "ui_"), ("horror", "fear_")):
                exclusive = [k for k, v in catalogue.items() if v["genres"] == (genre,)]
                self.assertGreaterEqual(len(exclusive), 10)
                self.assertTrue(all(k.startswith(prefix) for k in exclusive))
            for key, spec in catalogue.items():
                with self.subTest(key=key):
                    if key in original:
                        self.assertNotIn("genres", original[key])
                        self.assertEqual(spec, dict(original[key], genres=("software", "horror")))
                        self.assertIsNot(spec, original[key])
                    else:
                        self.assertIn(spec["genres"], (("software",), ("horror",)))
                    self.assertIn(spec["energy"], (1, 2, 3))
                    self.assertTrue(0 < spec["impact"] < 1)
                    self.assertRegex(spec["name"], "[一-龥]")
                    self.assertRegex(spec["description"], "[一-龥]")
                    self.assertTrue(spec["family"] and spec["roles"])
                    self.assertIn(spec["frames"], range(9, 22) if catalogue is TRANSITIONS
                                  else range(18, 41))
        self.assertNotIn("toggle_slide", ACCENTS)
        self.assertNotIn("level_stop", ACCENTS)

    def test_shared_effects_have_identical_pixels(self):
        src = _source(112, 63)
        for key in TRANSITIONS.keys() & scene_transitions.TRANSITIONS.keys():
            with self.subTest(key=key):
                np.testing.assert_array_equal(render_transition(key, src, .41),
                                              scene_transitions.render_transition(key, src, .41))
        for key in ACCENTS.keys() & scene_accents.ACCENTS.keys():
            with self.subTest(key=key):
                np.testing.assert_array_equal(render_accent(key, (192, 48), .41),
                                              scene_accents.render_accent(key, (192, 48), .41))

    def test_transition_clock_is_continuous_and_only_unveils_live_footage(self):
        for w, h in ((96, 54), (54, 96)):
            src = _source(w, h)[:, :, ::-1]
            saved = src.copy()
            for key, spec in _special(TRANSITIONS):
                with self.subTest(key=key, w=w):
                    times = np.linspace(0, 1, spec["frames"])
                    frames = [render_transition(key, src, t) for t in times]
                    for frame in frames:
                        self.assertEqual(frame.shape, (h, w, 4))
                        self.assertEqual(frame.dtype, np.uint8)
                        self.assertTrue(frame.flags.c_contiguous)
                    np.testing.assert_array_equal(frames[0][:, :, :3], saved)
                    self.assertEqual(frames[0][:, :, 3].min(), 255)
                    self.assertFalse(frames[-1].any())
                    alpha = np.array([f[:, :, 3].mean()/255 for f in frames])
                    self.assertLess(np.diff(alpha).max(), .015)
                    self.assertGreater(np.diff(alpha).min(), -.32)
                    self.assertTrue(.14 < np.interp(spec["impact"], times, alpha) < .86)
                    self.assertGreater(render_transition(key, src, .0001)[:, :, 3].min(), 253)
                    self.assertLess(render_transition(key, src, .9999)[:, :, 3].max(), 2)
                    np.testing.assert_array_equal(render_transition(key, src, times[5]), frames[5])
                    np.testing.assert_array_equal(src, saved)

    def test_heading_clock_leaves_a_dark_clear_zone_for_native_text(self):
        for w, h in ((216, 72), (504, 72)):
            inside = np.s_[round(.21*h):round(.79*h), round(.11*w):round(.89*w)]
            for key, spec in _special(ACCENTS):
                with self.subTest(key=key, w=w):
                    moving = set()
                    for t in np.linspace(0, 1, spec["frames"]):
                        frame = render_accent(key, (w, h), t)
                        self.assertEqual(frame.shape, (h, w, 4))
                        self.assertEqual(frame.dtype, np.uint8)
                        self.assertTrue(frame.flags.c_contiguous)
                        if t in (0., 1.):
                            self.assertFalse(frame.any())
                            continue
                        gray = cv2.cvtColor(frame, cv2.COLOR_BGRA2GRAY)
                        a = frame[:, :, 3]
                        self.assertFalse(frame[a == 0].any())
                        self.assertLess(max(a[[0, -1]].max(), a[:, [0, -1]].max()), 110)
                        self.assertFalse(np.any((gray[inside] > 135) & (a[inside] > 110)))
                        if spec["impact"] <= t <= .68:
                            self.assertGreater(a[inside].min(), 205)
                        if .14 < t < .72:
                            moving.add(np.packbits(gray > 150).tobytes())
                    self.assertGreaterEqual(len(moving), 3)

    def test_animation_signatures_discard_colour_and_direction(self):
        # Coarse coverage distinguishes the cut geometry. For headings, drop
        # the dark text backing and compare only the moving highlight shapes.
        src = _source(112, 63)
        for catalogue in (TRANSITIONS, ACCENTS):
            signatures = {}
            for key in catalogue:
                seq = []
                for t in np.linspace(.16, .77, 7):
                    if catalogue is TRANSITIONS:
                        matte = render_transition(key, src, t)[:, :, 3]
                        shape = (20, 12)
                    else:
                        plate = render_accent(key, (192, 48), t)
                        gray = cv2.cvtColor(plate, cv2.COLOR_BGRA2GRAY)
                        matte = np.uint8((gray > 150) & (plate[:, :, 3] > 110))*255
                        shape = (48, 16)
                    seq.append(cv2.resize(matte, shape, interpolation=cv2.INTER_AREA))
                signatures[key] = np.stack(seq).astype(np.float32)
            for a, b in combinations(signatures, 2):
                if len(catalogue[a]["genres"]) == len(catalogue[b]["genres"]) == 2:
                    continue
                left, right = signatures[a], signatures[b]
                diff = min(np.abs(left-v).sum() for v in _variants(right))
                scale = max(1., left.sum()+right.sum())
                threshold = .025 if catalogue is TRANSITIONS else .15
                self.assertGreater(diff/scale, threshold, (a, b))

    def test_real_luminance_and_repeatable_unassociated_colours(self):
        src = np.full((80, 140, 3), 32, np.uint8)
        src[:, 70:] = 230
        after = render_transition("fear_afterimage", src, .54)
        self.assertGreater(after[40, 104, 3], after[40, 35, 3])
        compare = render_transition("ui_compare", src, .5)
        np.testing.assert_array_equal(compare[:, 90:, :3], src[:, 90:])
        accent = render_accent("ui_crop", (288, 72), .07)
        render_accent("fear_hush", (216, 72), .8)
        np.testing.assert_array_equal(accent, render_accent("ui_crop", (288, 72), .07))
        b, g, r, a = cv2.split(accent)
        self.assertTrue(np.any((b > 225) & (g > 190) & (r < 140) & (a > 110) & (a < 150)))

    def test_invalid_inputs_never_fall_back_to_other_effects(self):
        src = _source(96, 54)
        for key in ("__init__", "sample", "missing"):
            with self.assertRaises(KeyError):
                render_transition(key, src, 0)
            with self.assertRaises(KeyError):
                render_accent(key, (192, 48), 0)
        for bad in (src[:, :, 0], src[:0], src.astype(float)):
            with self.assertRaises(ValueError):
                render_transition("ui_compare", bad, .5)
        with self.assertRaises(ValueError):
            render_transition("fear_blink", src, float("nan"))
        with self.assertRaises(ValueError):
            render_accent("ui_lasso", (256, 0), .5)
        with self.assertRaises(ValueError):
            render_accent("fear_chill", (192, 48), float("inf"))
