"""Native scene movement uses real panel geometry, colours and frame clocks."""
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import cv2
import numpy as np

from jianying_ai_mcp.production_graphics import ProductionError
from jianying_ai_mcp.scene_fold import OPEN_FRAMES, _board, _creases, _fold, _hinges, unfolding_layer
from jianying_ai_mcp.scene_product import _isolate, subject_planes
from jianying_ai_mcp.scene_swatches import flight, placement
from jianying_ai_mcp.speaker_scenes import animate, bind_scenes


class FoldTests(TestCase):
    def test_crease_avoids_subjects_and_the_last_frame_is_the_unaltered_panorama(self):
        subjects = [(.31, .42), (.63, .69), (.85, .91)]
        for faces in (subjects, []):
            seams = _creases(faces)
            self.assertFalse(any(a < x < b for x in seams for a, b in faces))
            widths = []
            for p in np.linspace(0, 1, OPEN_FRAMES):
                xy = _hinges(540, 344, p, seams)
                self.assertTrue(np.all(np.diff(xy[:, :, 0], axis=0) > 0))
                widths.append(xy[-1, 0, 0]-xy[0, 0, 0])
            self.assertEqual(widths, sorted(widths))
            self.assertEqual(widths[-1], 540)
            self.assertTrue(np.allclose(xy[:, 0, 0], np.array(seams)*540))
            frame = np.tile(np.arange(540, dtype=np.uint8)[None, :, None], (344, 1, 3))
            board = _board(540, 344)
            self.assertFalse(np.array_equal(_fold(frame, board, 5, seams), frame))
            self.assertTrue(np.array_equal(_fold(frame, board, OPEN_FRAMES-1, seams), frame))

    def test_fold_uses_silent_native_panel_with_exact_cut_and_seam(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            source = base/"sample.png"
            cv2.imencode(".png", np.zeros((200, 300, 3), np.uint8))[1].tofile(source)
            shot = {"source": str(source), "panel_rect": [0, 0, 300, 200], "start": 33333,
                    "clip": {"scale_x": 1., "transform_y": .65}}
            with patch("jianying_ai_mcp.scene_fold.encode_layer") as encode:
                overlay = unfolding_layer(None, base, shot, {"frames": [1, 119]})
                encode.assert_called_once()
            self.assertEqual(overlay["volume"], 0)
            self.assertEqual(overlay["start"]+overlay["duration"], round((OPEN_FRAMES+1)*1e6/30))
            for wide, y in zip(shot["keyframes"][::2], shot["keyframes"][1::2]):
                self.assertAlmostEqual(y["value"]-wide["value"]*.35, .3)

    def test_unfold_requires_a_long_enough_level_upper_panel(self):
        plan = dict(frames=[0, 180], topic=1, frame_clock="floor")
        for frames, opts, speed in ((60, {}, 1), (100, {"main": "top"}, 1), (100, {}, .75)):
            plan["illustrations"] = [dict(frames=[0, frames], topic=1, style="stacked", focus=[.5, .5], move="unfold")]
            with self.assertRaises(ProductionError):
                bind_scenes([plan], [dict(start_frame=0, end_frame=frames, speed=speed,
                                          layout={"kind": "stacked", **opts})])


class ObjectMatchTests(TestCase):
    def test_matte_uses_source_pixels_and_returns_to_the_exact_photo_pose(self):
        pixels = np.full((690, 960, 3), (11, 85, 231), np.uint8)
        stamp, paper, obj, shape = subject_planes(pixels, [[.3, .5], [.6, .5], [.5, .8], [.4, .8]])
        self.assertEqual(obj.getpixel((420, 417)), (231, 85, 11, 255))
        self.assertEqual(obj.getpixel((0, 0))[-1], 0)
        self.assertEqual(stamp.getpixel((420, 417)), (231, 85, 11))
        self.assertNotEqual(stamp.tobytes(), paper.tobytes())
        begin = (0, 1.82, 0., 0., 0., 1.)
        point = (.43, .56)
        entry = _isolate(begin, shape, (960, 690), 32, point)
        self.assertAlmostEqual(entry[2]*540+entry[1]*(point[0]-.5)*960, begin[1]*(point[0]-.5)*960)
        self.assertAlmostEqual(-entry[3]*960+entry[1]*(point[1]-.5)*690, begin[1]*(point[1]-.5)*690)
        final = (31, 1.03, .2, -.13, 1.7, 1.)
        self.assertEqual(_isolate(final, shape, (960, 690), 32, point), final)


class SampleMotionTests(TestCase):
    def test_each_colour_starts_on_the_matching_physical_patch_and_misses_are_not_fabricated(self):
        rgb = [[224, 67, 89], [129, 77, 24], [198, 31, 57]]
        scene = {"samples": [[.5, y] for y in (.2, .3, .4)], "sample_frame": 33, "colors": rgb}
        frame = np.zeros((1920, 1080, 3), np.uint8)
        for (x, y), c in zip(scene["samples"], rgb):
            cv2.circle(frame, (round(x*1080), round(y*1920)), 16, c[::-1], -1)
        clip = {"duration": 2400000, "clip": {"scale_x": 1., "transform_y": 0.}}
        animate(clip, "push", 30)
        with patch("jianying_ai_mcp.scene_swatches.proxy_frames") as source, \
                patch("jianying_ai_mcp.scene_swatches._detect") as detect:
            source.return_value.__enter__.return_value = lambda: frame
            detect.return_value = [(.1, .3, .25, .4)]
            dest, origins = placement(clip, scene, 72)
            self.assertEqual(dest, 814)
            for i, origin in enumerate(origins):
                (x, y), keys = flight(dest, origin, i, 72, 3)
                self.assertAlmostEqual(x+keys[1][2]*540, origin[1])
                self.assertAlmostEqual(y-keys[1][3]*960, origin[2])
                self.assertEqual(keys[-1][-1], 0)
                self.assertEqual(sorted(set(k[0] for k in keys)), [k[0] for k in keys])
            detect.return_value = [(.04, .3, .83, .45)]
            self.assertIsNone(placement(clip, scene, 72))
            detect.return_value = []
            frame[:] = 120
            self.assertIsNone(placement(clip, scene, 72))
