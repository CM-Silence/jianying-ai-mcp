"""Exercise room-change overlays without reading source or rendered videos."""
from itertools import combinations
from unittest import TestCase

import cv2
import numpy as np

from jianying_ai_mcp.scene_transitions import TRANSITIONS, render_transition


def _source(width, height):
    y, x = np.ogrid[:height, :width]
    sample = np.zeros((height, width, 3), np.uint8)
    sample[:, :, 0] = (x*191//width)+25
    sample[:, :, 1] = (y*189//height)+39
    sample[:, :, 2] = ((x//13+y//9) % 2)*155+50
    return sample


class SceneTransitionTests(TestCase):
    def test_catalog_contract(self):
        self.assertEqual(len(TRANSITIONS), 40)
        self.assertEqual(len({v["name"] for v in TRANSITIONS.values()}), 40)
        roles = {"setting", "division", "topic", "detail", "return"}
        for key, spec in TRANSITIONS.items():
            with self.subTest(key=key):
                self.assertRegex(key, r"^[a-z]+(?:_[a-z]+)*$")
                self.assertRegex(spec["family"], r"^[a-z]+$")
                for field in ("name", "description"):
                    self.assertRegex(spec[field], r"[一-龥]")
                self.assertIsInstance(spec["roles"], tuple)
                self.assertTrue(spec["roles"] and set(spec["roles"]) <= roles)
                self.assertIn(spec["frames"], range(9, 22))
                self.assertIn(spec["energy"], (1, 2, 3))
                self.assertTrue(0 <= spec["impact"] <= 1)

    def test_whole_frame_clocks_in_both_orientations(self):
        for size in ((81, 144), (144, 81)):
            original = _source(*size)
            # Also exercise the strided RGB -> BGR view used by callers.
            source = original[:, :, ::-1]
            saved = source.copy()
            for key, spec in TRANSITIONS.items():
                with self.subTest(key=key, size=size):
                    coverage = []
                    for t in np.linspace(0, 1, spec["frames"]):
                        img = render_transition(key, source, t)
                        self.assertEqual(img.shape, (*source.shape[:2], 4))
                        self.assertEqual(img.dtype, np.uint8)
                        self.assertTrue(img.flags.c_contiguous)
                        if t == 0:
                            np.testing.assert_array_equal(img[:, :, :3], saved)
                            self.assertEqual(img[:, :, 3].min(), 255)
                        if t == 1:
                            self.assertEqual(img[:, :, 3].max(), 0)
                        coverage.append(img[:, :, 3].mean()/255.)
                    # Subpixel rasterisation and shadows may alter a fraction
                    # of a percent. A re-opening or single-frame cut is visible.
                    self.assertLess(max(np.diff(coverage)), .015)
                    self.assertGreater(min(np.diff(coverage)), -.41)
                    self.assertTrue(.14 < np.interp(spec["impact"], np.linspace(0, 1, len(coverage)),
                                                     coverage) < .86)
                    np.testing.assert_array_equal(source, saved)

    def test_subframe_seeks_and_seeded_materials(self):
        src = _source(103, 151)
        for key in TRANSITIONS:
            with self.subTest(key=key):
                middle = render_transition(key, src, .48)
                self.assertLess(render_transition(key, src, .9999)[:, :, 3].max(), 2)
                self.assertGreater(render_transition(key, src, .0001)[:, :, 3].min(), 253)
                np.testing.assert_array_equal(render_transition(key, src, .48), middle)
        for t in (.98, .99, .995, .999):
            self.assertLess(render_transition("spine_fold", src, t)[:, :, 3].mean(), 7.)

    def test_distinct_spatial_signatures_even_without_colour(self):
        # Compare mattes only. A recolour cannot turn one move into two.
        src = _source(90, 160)
        signatures = {}
        for key in TRANSITIONS:
            frames = [render_transition(key, src, t) for t in np.linspace(.15, .85, 8)]
            signatures[key] = np.stack([
                cv2.resize(frame[:, :, 3], (18, 32), interpolation=cv2.INTER_AREA)
                for frame in frames
            ]).astype(np.float32)
        for a, b in combinations(signatures, 2):
            self.assertGreater(np.abs(signatures[a]-signatures[b]).mean(), 3., (a, b))

    def test_straight_colour_and_source_dependent_development(self):
        src = np.full((156, 98, 3), (50, 129, 207), np.uint8)
        rack = render_transition("focus_pull", src, .5)
        self.assertGreater(rack[:, :, 3].min(), 0)
        self.assertLess(rack[:, :, 3].max(), 255)
        np.testing.assert_array_equal(rack[:, :, :3], src)
        src[:, :49] = 16
        src[:, 49:] = 232
        silver = render_transition("silver_print", src, .5)
        self.assertGreater(silver[55, 20, 3], silver[55, 74, 3])
        edge = render_transition("edge_trace", src, .68)
        self.assertGreater(edge[55, 48, 3], edge[55, 20, 3])

    def test_invalid_input_fails_before_any_rendering(self):
        src = _source(90, 160)
        with self.assertRaises(KeyError):
            render_transition("__init__", src, 0.)
        with self.assertRaises(ValueError):
            render_transition("rail_post", src, float("nan"))
        for bad in (src[:, :, 0], src[:0], src.astype(float)):
            with self.assertRaises(ValueError):
                render_transition("rail_post", bad, .5)
