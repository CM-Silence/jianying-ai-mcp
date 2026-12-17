"""A hand signal can introduce a real diagram. An unsafe presenter matte must preserve the original shot."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import cv2
import numpy as np

from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.edit_recipe import _digest
from jianying_ai_mcp.portrait_focus import NoPortraitDetected
from jianying_ai_mcp.production_graphics import ProductionError
from jianying_ai_mcp.scene_board import HEIGHT, WIDTH, artwork, draw
from jianying_ai_mcp.scene_depth import _behind, _camera, _clock, _space, lift_boards
from jianying_ai_mcp.series_scene_review import report_scenes, scene_state


class DepthTests(TestCase):
    def test_readable_order_and_layer_boundaries(self):
        img = np.full((540, 960, 3), [200, 225, 225], np.uint8)
        cv2.rectangle(img, (105, 109), (288, 204), (30, 21, 230), -1)
        cv2.circle(img, (700, 418), 34, (225, 100, 10), -1)
        board = dict(heading=[[.1, .19], [.61, .19], [.61, .41], [.1, .41]],
                     details=[[[.55, .58], [.94, .58], [.94, .94], [.55, .94]]])
        planes = artwork(img, board)
        self.assertGreater(int(planes[1][70, 111, 2]), int(planes[1][70, 111, 0]))
        for frame in (0, 69):
            self.assertFalse(draw(planes, frame, 70, (504, 1440), -1)[:, :, 3].any())
        middle = draw(planes, 35, 70, (504, 1440), -1)
        self.assertEqual(middle.shape, (HEIGHT, WIDTH, 4))
        self.assertEqual(int(middle[240, 540, 3]), 255)
        self.assertTrue(np.all(middle[1030:, :, 3] == 0))
        with self.assertRaises(ProductionError):
            artwork(np.zeros_like(img), board)
        with self.assertRaises(ProductionError):
            artwork(img, {**board, "heading": board["heading"][::-1]})

    def test_space_and_matte_follow_the_moving_subject(self):
        masks = np.zeros((12, HEIGHT//2, WIDTH//2), np.uint8)
        masks[:, 220:, 201:361] = 255
        self.assertIn(_space(masks, 2), (-1, 1))
        overlay = np.full((HEIGHT, WIDTH, 4), 255, np.uint8)
        masked = _behind(overlay, masks[0])
        self.assertTrue(np.all(masked[480:840, 440:670, 3] == 0))
        self.assertTrue(np.all(masked[200:540, :175, 3] == 255))
        masks[7, 240:, 70:170] = 255
        self.assertEqual(_space(masks, 1), 1)
        with self.assertRaises(NoPortraitDetected):
            _space(masks, 2)
        masks[0, 90:140, 208:299] = 255
        with self.assertRaises(NoPortraitDetected):
            _space(masks, 1)

    def test_pose_uses_absolute_source_keys_and_inverts_native_y(self):
        actor = dict(clip=dict(scale_x=1., transform_x=0., transform_y=0.), keyframes=[
            {"time": 2_000_000, "property": "uniform_scale", "value": 1.0},
            {"time": 3_000_000, "property": "uniform_scale", "value": 1.2},
            {"time": 3_000_000, "property": "position_y", "value": .1},
        ])
        self.assertTrue(np.allclose(_camera(actor, 2_500_000), [[1.1, 0., -27], [0., 1.1, -96]]))


class BoardIntegrationTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.settings = Settings(self.root/"draft", self.root, None)
        self.actor = self.root/"speaker.mp4"
        self.sheet = self.root/"desk.mp4"
        self.actor.write_bytes(b"a")
        self.sheet.write_bytes(b"b")

    def assemble(self):
        first, last = 151, 272
        a, b = _clock(first), _clock(last)
        base = dict(start=a, source_start=0, duration=b-a, source_duration=b-a)
        scene = dict(frames=[first, last], topic=2, style="window", move="board", board={"at": 40})
        rows = [dict(speaker_scene=scene, source=str(self.sheet))]
        panel = {**base, "panel_rect": [78, 1220, 924, 520], "clip": {"scale_x": .85, "transform_y": -.54}}
        layers = [("主画面", dict(base, source=str(self.actor))), ("补充镜头", panel),
                  ("分镜胶片", {**panel, "clip": {"scale_x": .97, "transform_y": -.54}})]
        tracks = [dict(type="video", name=n, segments=[s]) for n, s in layers]
        report = {"illustrations": [scene], "review": []}
        lift_boards(self.settings, tracks, rows, report)
        return tracks, report

    def test_unavailable_matte_keeps_the_complete_foreground_and_reports_the_actual_style(self):
        with patch("jianying_ai_mcp.scene_depth._create", side_effect=NoPortraitDetected("侧面不足")):
            tracks, report = self.assemble()
        self.assertEqual(len(tracks), 3)
        for t in tracks:
            self.assertEqual(t["segments"][0]["duration"], _clock(272)-_clock(151))
        watch = report_scenes(report, 272)["watch"][0]
        self.assertEqual(watch["treatment"], "folio")
        self.assertIn("侧面不足", watch["review"])
        self.assertNotIn("touch_s", watch)
        self.assertTrue(report["review"])

    def test_source_bound_cache_reuses_only_verified_alpha_and_shortens_both_front_layers(self):
        def create(settings, folder, actor, row, panel):
            path = folder/"board.mov"
            path.write_bytes(b"verified")
            (folder/"layer.json").write_text(json.dumps(
                dict(sha256=_digest(path), side="left", frames_checked=81,
                     edge_watch={"loss": {"frame": 10, "program_s": 6.7}})), encoding="utf8")
        with patch("jianying_ai_mcp.scene_depth._create", side_effect=create) as render:
            tracks, report = self.assemble()
            self.assertEqual(tracks[1]["name"], "分镜图板")
            rear = tracks[1]["segments"][0]
            self.assertEqual(rear["start"], _clock(191))
            self.assertEqual(rear["duration"]+rear["start"], _clock(272))
            self.assertEqual(rear["volume"], 0)
            self.assertTrue(rear["_overlay_alpha"])
            for track in tracks[2:]:
                clip = track["segments"][0]
                self.assertEqual(clip["duration"], _clock(225)-_clock(151))
                self.assertEqual(clip["source_duration"], clip["duration"])
                self.assertLess(max(k["time"] for k in clip["keyframes"]), clip["duration"])
            watch = report_scenes(report, 272)["watch"][0]
            self.assertEqual((watch["touch_s"], watch["foreground_exit_s"]), (6.367, 7.5))
            self.assertEqual(watch["edge_watch"]["loss"]["program_s"], 6.7)
            self.assertNotIn("edge_watch", scene_state(report)[0])
            self.assertEqual(scene_state(report), scene_state(self.assemble()[1]))
            render.assert_called_once()
            Path(rear["source"]).write_bytes(b"changed")
            self.assertEqual(len(self.assemble()[0]), 3)
            self.sheet.write_bytes(b"new sheet")
            self.assertEqual(len(self.assemble()[0]), 4)
            self.actor.write_bytes(b"other angle")
            self.assertEqual(len(self.assemble()[0]), 4)
            self.assertEqual(render.call_count, 3)
