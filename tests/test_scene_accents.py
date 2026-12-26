"""Exercise the same local BGRA frames consumed by the silent overlay encoder."""
from unittest import TestCase

import cv2
import numpy as np

from jianying_ai_mcp.scene_accents import ACCENTS, render_accent


class AccentTests(TestCase):
    def test_catalogue_is_usable_by_the_speaker_planner(self):
        self.assertEqual(len(ACCENTS), 40)
        self.assertEqual(len({entry["name"] for entry in ACCENTS.values()}), 40)
        self.assertEqual(len({entry["description"] for entry in ACCENTS.values()}), 40)
        roles = set()
        for key, entry in ACCENTS.items():
            with self.subTest(key=key):
                self.assertRegex(key, r"^[a-z]+(?:_[a-z]+)*$")
                self.assertRegex(entry["family"], r"^[a-z]+$")
                self.assertRegex(entry["description"], r"[一-龥]")
                self.assertRegex(entry["name"], r"[一-龥]")
                self.assertIs(type(entry["frames"]), int)
                self.assertIn(entry["frames"], range(18, 41))
                self.assertIn(entry["energy"], (1, 2, 3))
                self.assertIsInstance(entry["roles"], tuple)
                self.assertTrue(entry["roles"])
                self.assertTrue(0 < entry["impact"] < 1)
                roles.update(entry["roles"])
        self.assertEqual(roles, {"choice", "pair", "item", "action", "condition", "division"})

    def test_every_frame_respects_native_type_and_clears_at_the_cut(self):
        # At the narrowest normal aspect, moving details have the least space.
        for key, entry in ACCENTS.items():
            with self.subTest(key=key):
                count = entry["frames"]
                moving = set()
                for i in range(count):
                    t = i / (count-1)
                    frame = render_accent(key, (270, 90), t)
                    self.assertEqual(frame.shape, (90, 270, 4))
                    self.assertEqual(frame.dtype, np.uint8)
                    self.assertTrue(frame.flags.c_contiguous)
                    if i in (0, count-1):
                        self.assertFalse(frame.any())
                        continue
                    a = frame[:, :, 3]
                    gray = cv2.cvtColor(frame, cv2.COLOR_BGRA2GRAY)
                    inside = np.s_[19:71, 30:240]
                    self.assertFalse(np.any((gray[inside] > 135) & (a[inside] > 110)), i)
                    self.assertLess(max(a[[0, -1]].max(), a[:, [0, -1]].max()), 110, i)
                    if entry["impact"] <= t <= .68:
                        self.assertGreater(a[inside].min(), 205, i)
                    if .12 <= t <= .72:
                        moving.add(np.packbits(gray > 150).tobytes())
                # A static plate with an alpha fade cannot pass this check.
                self.assertGreaterEqual(len(moving), 3)

    def test_impact_masks_are_distinct_after_discarding_colour_and_reflections(self):
        seen = set()
        for key, entry in ACCENTS.items():
            with self.subTest(key=key):
                frame = render_accent(key, (630, 90), entry["impact"])
                mask = cv2.cvtColor(frame, cv2.COLOR_BGRA2GRAY) > 150
                self.assertGreater(int(mask.sum()), 25)
                self.assertLess(int(mask[19:71, 70:560].sum()), 1)
                self.assertGreater(frame[19:71, 70:560, 3].min(), 205)
                signature = min(np.packbits(m).tobytes() for m in
                                (mask, mask[::-1], mask[:, ::-1], mask[::-1, ::-1]))
                self.assertNotIn(signature, seen)
                seen.add(signature)

    def test_straight_bgra_is_repeatable_without_frame_history(self):
        size = (540, 140)
        onset = render_accent("bookmark_drop", size, .07)
        render_accent("fork_path", (900, 158), .54)
        again = render_accent("bookmark_drop", size, .07)
        np.testing.assert_array_equal(onset, again)
        # Unassociated gold highlights retain their red and green during a fade.
        b, g, r, a = cv2.split(onset)
        self.assertTrue(np.any((a > 110) & (a < 150) & (b < 130) & (g > 190) & (r > 245)))
        self.assertFalse(np.any(onset[a == 0]))

    def test_unknown_keys_and_invalid_geometry_are_not_silently_replaced(self):
        with self.assertRaises(KeyError):
            render_accent("missing", (360, 90), 0)
        with self.assertRaises(ValueError):
            render_accent("focus_lock", (360, 0), .5)
        with self.assertRaises(ValueError):
            render_accent("focus_lock", (360, 90), float("nan"))
