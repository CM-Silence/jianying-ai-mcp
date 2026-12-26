"""No model downloads or licensed media needed for these checks."""
from __future__ import annotations

import hashlib
from io import BytesIO
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from jianying_ai_mcp import scene_presenter as scene
from jianying_ai_mcp import speaker_matte as matte
from jianying_ai_mcp.portrait_focus import NoPortraitDetected
from jianying_ai_mcp.setup_runtime import _presenter


class WholePresenterTests(TestCase):
    def test_confirm_lower_hits_without_accepting_two_faces_or_a_missing_face(self):
        frame = np.full((1920, 1080, 4), 255, np.uint8)
        main, low = (.36, .22, .62, .39), (.56, .56, .74, .69)
        with (patch.object(scene, "_detect", return_value=[main, low]) as detect,
              patch("jianying_ai_mcp.caption_faces._confirm_lower_box", return_value=False) as check):
            self.assertTrue(scene._check_face(frame))
            check.assert_called_once()
            check.return_value = True
            self.assertFalse(scene._check_face(frame))
            detect.return_value = [main, (.64, .22, .86, .39)]
            check.return_value = False
            self.assertFalse(scene._check_face(frame))
            detect.return_value = [main]
            frame[:, :, 3] = 0
            self.assertFalse(scene._check_face(frame))

    def test_setup_is_opt_in_and_a_failed_download_leaves_the_camera_available(self):
        with patch.object(matte, "available", return_value=False), \
             patch.object(matte, "install_model", side_effect=[OSError("offline"), Path("verified.onnx")]) as fetch:
            self.assertFalse(_presenter(False)["ready"])
            fetch.assert_not_called()
            issue = _presenter(True)
            self.assertEqual((issue["ready"], issue["reason"]), (False, "offline"))
            self.assertIn("主讲", issue["fallback"])
            self.assertEqual(_presenter(True), {"ready": True, "path": "verified.onnx"})
            self.assertEqual(fetch.call_count, 2)

    def test_only_explicit_setup_downloads_and_it_rejects_wrong_bytes(self):
        home = Path(self.enterContext(TemporaryDirectory()))
        data = b"pinned"
        with patch.object(matte, "runtime_home", return_value=home), \
             patch.object(matte, "MODEL_SIZE", len(data)), \
             patch.object(matte, "MODEL_HASH", hashlib.sha256(data).hexdigest()), \
             patch.object(matte, "urlopen", side_effect=[BytesIO(b"broken"), BytesIO(data)]) as fetch:
            self.assertFalse(matte.available())
            fetch.assert_not_called()
            with self.assertRaises(ValueError):
                matte.install_model()
            self.assertFalse(matte.model_path().exists())
            dest = matte.install_model()
            self.assertEqual(matte.install_model(), dest)
            self.assertEqual(fetch.call_count, 2)
            dest.write_bytes(b"edited")
            with self.assertRaises(ValueError):
                matte.install_model()
            self.assertEqual(dest.read_bytes(), b"edited")

    def test_backward_warmup_is_local_and_state_is_reset_on_a_new_cut(self):
        class Model:
            def __init__(self):
                self.hits = []

            def get_inputs(self):
                return [SimpleNamespace(name=n) for n in "abcdef"]

            def run(self, _, data):
                self.hits.append((round(data["a"][0, 0, 0, 0]*255), data["b"].item()))
                return [None, np.ones((1, 1, 960, 540), np.float32), *[data["b"]+1]*4]

        net = Model()
        for values in ([1, 2, 3], [7, 8]):
            shots = (np.full((8, 5, 3), n, np.uint8) for n in values)
            self.assertEqual([im[0,0,0] for im, _, _ in matte._infer(net, shots)], values)
        self.assertEqual(net.hits, [(3,0), (2,1), (1,2), (2,3), (3,4), (8,0), (7,1), (8,2)])
        net = Model()
        shots = (np.full((8, 5, 3), n, np.uint8) for n in range(40))
        self.assertEqual([im[0,0,0] for im, _, _ in matte._infer(net, shots, warmup=32)], list(range(40)))
        self.assertEqual([n for n, _ in net.hits[:31]], list(range(31, 0, -1)))

    def test_a_moving_tip_survives_and_a_one_frame_hole_is_filled(self):
        current = np.array([[255, 0, 0, 255, 0]], np.uint8)
        left = np.array([[0, 255, 255, 255, 0]], np.uint8)
        right = np.array([[0, 255, 0, 0, 0]], np.uint8)
        stable = matte._temporal(current, left, right)
        self.assertEqual((stable >= 128).tolist(), [[True, True, False, True, False]])

    def test_temporal_fill_cannot_paint_an_isolated_speck_over_empty_background(self):
        current = np.zeros((960, 540), np.uint8)
        current[380:, 120:400] = 255
        current[500:510, 190:197] = 0  # real one-frame hole inside the body
        current[400:410, 420:427] = 235  # a detached fingertip in the current frame
        prior = current.copy()
        prior[500:510, 190:197] = 255
        prior[400:410, 420:429] = 255  # connected soft edge
        prior[398:409, 445:452] = 255  # both neighbours project onto bare background
        prior[600:630, 425:455] = 255  # larger ambiguous regions keep temporal support
        prior[374:380, 150:165] = 255  # connected to the shoulder
        after = matte._temporal(current, prior, prior)
        self.assertFalse(after[398:409, 445:452].any())
        for region in (after[500:510, 190:197], after[400:410, 420:429],
                       after[600:630, 425:455], after[374:380, 150:165]):
            self.assertTrue((region >= 128).all())

    def test_edge_work_is_bounded_ordered_and_preserves_the_serial_result(self):
        frames = []
        for i in range(17):
            frame = np.full((96, 54, 3), i, np.uint8)
            alpha = np.zeros((48, 27), np.uint8)
            alpha[8:, 9+i%3:19+i%3] = 255
            frames.append((frame, alpha, alpha))

        def run(cores):
            read, checked = [], []

            def predicted():
                for i, item in enumerate(frames):
                    read.append(i)
                    yield item

            with patch.object(matte.os, "cpu_count", return_value=cores), patch.object(matte, "_network"), \
                 patch.object(matte, "_infer", return_value=predicted()):
                layers = matte.whole_frames([], observe=lambda i, *_: checked.append(i))
                first = next(layers)
                self.assertLessEqual(len(read), 7)
                pixels = np.stack([first, *layers])
            self.assertEqual(checked, list(range(1, len(frames))))
            self.assertEqual(pixels[:, 0, 0, 0].tolist(), list(range(len(frames))))
            return pixels

        self.assertTrue(np.array_equal(run(1), run(20)))

    def test_lower_edge_and_detached_hand_are_preserved_in_original_coordinates(self):
        image = np.zeros((96, 54, 3), np.uint8)
        image[:, :, 1] = 120
        gray = np.full((48, 27), 100, np.uint8)
        alpha = np.zeros_like(gray)
        alpha[7:, 11:22] = 255
        alpha[25:41, 25:] = 255
        with patch.object(matte, "_network"), patch.object(matte, "_infer", return_value=iter([(image, gray, alpha)])):
            frame, = matte.whole_frames([])
        self.assertTrue(np.array_equal(frame[:, :, :3], image))
        self.assertEqual(frame[-1, 30, 3], 255)
        self.assertEqual(frame[60, -1, 3], 255)
        self.assertEqual(frame[20, 1, 3], 0)
        for bad in [0, 255]:
            with patch.object(matte, "_network"), patch.object(matte, "_infer",
                    return_value=iter([(image, gray, np.full_like(gray, bad))])):
                with self.assertRaises(NoPortraitDetected):
                    list(matte.whole_frames([]))

    def test_one_voice_clock_across_two_backgrounds_or_both_removed(self):
        rows = [dict(speaker_scene=dict(style=s, frames=f))
                for s, f in (("workroom", [30, 85]), ("workbench", [85, 150]))]
        camera = [(dict(source="local.mp4", source_start=3_000_000, start=0, duration=5_000_000,
                        source_duration=6_000_000), False)]
        actor = scene._body_span(camera, 30, 150)
        self.assertEqual((actor["source_start"], actor["source_duration"], actor["duration"], actor["volume"]),
                         (4_200_000, 4_800_000, 4_000_000, 0))
        with patch.object(scene, "_foreground", return_value=(actor, {})) as cut:
            active, front = scene.foregrounds(None, camera, rows)
            self.assertEqual((active, front), (rows, [actor]))
            cut.assert_called_once()
            self.assertEqual(cut.call_args.kwargs["warmup"], 8)
            for row in rows:
                row["speaker_scene"]["design"] = "studio_wings"
            scene.foregrounds(None, camera, rows)
            self.assertEqual(cut.call_args.kwargs["warmup"], 32)
        self.assertEqual(rows[1]["speaker_scene"]["presenter_frames"], [30, 150])
        with patch.object(scene, "_foreground", side_effect=NoPortraitDetected("无可用人物")):
            self.assertEqual(scene.foregrounds(None, camera, rows), ([], []))
        self.assertTrue(all(row["speaker_scene"]["omitted"] for row in rows))
        with self.assertRaises(NoPortraitDetected):
            scene._body_span(camera, 11, 151)
