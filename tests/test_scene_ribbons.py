"""The cut must still be visible at the margins without touching the speaker."""
from itertools import combinations
from unittest import TestCase
from unittest.mock import patch

import cv2
import numpy as np

from jianying_ai_mcp.scene_ribbons import RIBBON_KEYS, ribbon_frames
from jianying_ai_mcp.scene_transitions import TRANSITIONS, render_transition


class SceneRibbonTests(TestCase):
    def test_only_supported_editorial_roles(self):
        roles = {"topic", "division", "detail"}
        expected = {k for k, v in TRANSITIONS.items() if roles.intersection(v["roles"])}
        self.assertEqual(RIBBON_KEYS, expected - {"edge_trace"})
        for key in ("edge_trace", "focus_pull", "not_an_effect"):
            with self.assertRaises(KeyError):
                next(ribbon_frames(key, (270, 480)))
        with self.assertRaises(ValueError):
            next(ribbon_frames("folio_curl", (0, 0)))

    def test_every_pose_keeps_the_entire_central_strip_clear(self):
        width, height = 135, 240
        margin = width//5
        signatures = {}
        for key in sorted(RIBBON_KEYS):
            with self.subTest(key=key):
                spec = TRANSITIONS[key]
                impact = round((spec["frames"]-1)*spec["impact"])
                footprint, patterns = [], []
                for i, frame in enumerate(ribbon_frames(key, (width, height))):
                    self.assertEqual(frame.shape, (height, width, 4))
                    self.assertEqual(frame.dtype, np.uint8)
                    self.assertTrue(frame.flags.c_contiguous)
                    self.assertFalse(frame[:, margin:-margin].any())
                    if i in (0, spec["frames"]-1):
                        self.assertFalse(frame.any())
                    alpha = frame[:, :, 3]
                    self.assertLessEqual(alpha.max(), 220)
                    footprint.append(alpha.mean()/255)
                    rims = np.hstack((alpha[:, :margin], alpha[:, -margin:]))
                    patterns.append(cv2.resize(rims, (10, 24), interpolation=cv2.INTER_AREA))
                self.assertEqual(len(footprint), spec["frames"])
                self.assertLess(max(footprint), .12)
                self.assertGreater(footprint[impact], .012)
                self.assertLessEqual(abs(np.argmax(footprint)-impact), 2)
                signatures[key] = np.float32(patterns)[impact-2:impact+3]
        for k, other in combinations(signatures, 2):
            self.assertGreater(np.abs(signatures[k]-signatures[other]).mean(), 2., (k, other))

    def test_uses_original_poses_once_and_does_not_prerender_the_clip(self):
        with patch("jianying_ai_mcp.scene_ribbons.render_transition", wraps=render_transition) as render:
            n = TRANSITIONS["iris_blades"]["frames"]
            stream = ribbon_frames("iris_blades", (540, 960))
            first = next(stream)
            self.assertFalse(first.any())
            self.assertEqual(render.call_count, 0)
            second = next(stream)
            self.assertEqual(render.call_count, 3)
            self.assertFalse(np.shares_memory(first, second))
            self.assertEqual(sum(1 for _ in stream), n-2)
            self.assertEqual(render.call_count, n)
            for index, call in enumerate(render.call_args_list):
                key, foil, time = call.args
                self.assertEqual(key, "iris_blades")
                self.assertLessEqual(max(foil.shape), 640)
                self.assertEqual(time, index/(n-1))

    def test_straight_bgra_and_reproducible_grain(self):
        size = (270, 480)
        sample = list(ribbon_frames("grain_scatter", size))
        for a, b in zip(sample, ribbon_frames("grain_scatter", size), strict=True):
            np.testing.assert_array_equal(a, b)
        frame = sample[len(sample)//2]
        alpha = frame[:, :, 3]
        faint = frame[:, :, :3][(alpha > 0) & (alpha < 32)]
        # A premultiplied pixel can have no channel brighter than its alpha.
        self.assertGreater(faint.max(), 80)
