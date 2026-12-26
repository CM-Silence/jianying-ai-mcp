"""The division return uses one silent exposure on the final program frame."""
from __future__ import annotations

from contextlib import nullcontext
from copy import deepcopy
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from jianying_ai_mcp.draft_ops import native_position_keys
from jianying_ai_mcp.scene_continuity import RECTS
from jianying_ai_mcp.scene_designs import DESIGNS
from jianying_ai_mcp.scene_exposure import last_division
from jianying_ai_mcp.scene_motion import _plate, _pose
from jianying_ai_mcp.scene_story import layers
from jianying_ai_mcp.speaker_edit import _align_targets


class ExposureTests(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.first, self.middle, self.cut = 13, 67, 113

    def tracks(self, design="contact_print"):
        clips, rows = [], []
        for style, rgb, a, b in (("brief", (213, 77, 38), self.first, self.middle),
                                 ("delivery", (83, 142, 192), self.middle, self.cut)):
            x, y, w, h = RECTS[style]
            scene = dict(style=style, frames=[a, b])
            if design:
                scene["design"] = design
            rows.append({"speaker_scene": scene})
            start = round(a*1e6/30)
            base = dict(start=start, duration=round(b*1e6/30)-start)
            clips.append(_plate(self.root, style, base, (x+w/2, y+h/2), Image.new("RGB", (w, h), rgb)))
        back, front = layers(None, self.root, rows, clips)
        tracks = [dict(type="video", name=name, segments=items) for name, items in
                  [*back, ("补充镜头", clips), *front]]
        for track in tracks:
            for item in track["segments"]:
                item["keyframes"] = native_position_keys(item)
            _align_targets(track["segments"])
        return tracks

    def test_all_twelve_and_original_desk_render_both_images_only(self):
        designs = [k for k, v in DESIGNS.items() if "division" in v["roles"]]
        self.assertEqual(len(designs), 12)
        for key in [None, *designs]:
            with self.subTest(design=key):
                tracks = self.tracks(key)
                # Dereferencing any of these would fail. Nor should the next clip enter early.
                bad = dict(start=0, duration=12_000_000, source="unavailable", volume=1)
                for name, kind in (("主画面", "video"), ("补充镜头人物", "video"), ("白边人物", "video"),
                                   ("分镜主讲前景", "video"), ("分镜工位交接", "video"), ("图文", "text"),
                                   ("字幕", "text"), ("口播题签 1", "text"), ("旁白", "audio")):
                    tracks.append(dict(type=kind, name=name, segments=[bad]))
                live = next(t for t in tracks if t["name"] == "补充镜头")
                live["segments"].append(dict(bad, start=self.cut*1_000_000//30))
                before = deepcopy(tracks)
                frame = last_division(tracks, self.cut)
                self.assertEqual(tracks, before)
                self.assertEqual(frame.shape, (1920, 1080, 3))
                self.assertEqual(frame.dtype, np.uint8)
                self.assertTrue(frame.flags.c_contiguous)
                self.assertEqual(frame[529, 540].tolist(), [38, 77, 213])
                self.assertEqual(frame[1137, 540].tolist(), [192, 142, 83])
                self.assertTrue(frame[1640, 540].any())

    def test_use_only_one_final_source_frame_after_floor_alignment(self):
        tracks = self.tracks()
        live = next(t for t in tracks if t["name"] == "补充镜头")["segments"][1]
        path = self.root / "moving.mp4"
        path.touch()
        live.update(source=str(path), source_start=600_000, source_duration=2_300_000)
        # 46 program frames map to 69 source frames. At 45 * 1.5 = 67.5,
        # the sampled source key is at 2.85 s, half way between these two keys.
        live["keyframes"] = [
            {"property": "position_x", "time": 2_800_000, "value": 0.},
            {"property": "position_x", "time": 2_900_000, "value": .1}]
        image = np.zeros((530, 944, 3), np.uint8)
        image[:, 467:477] = (24, 88, 146)
        read = Mock(return_value=image)
        with patch("jianying_ai_mcp.scene_exposure.proxy_frames", return_value=nullcontext(read)) as proxy:
            result = last_division(tracks, self.cut)
        proxy.assert_called_once_with(live, 85)
        read.assert_called_once_with()
        self.assertEqual(result[1137, 567].tolist(), [24, 88, 146])
        self.assertEqual(result[1137, 540].tolist(), [0, 0, 0])

    def test_clockwise_rotation_native_y_and_transparent_overprint(self):
        tracks = self.tracks("copy_stand")
        live = next(t for t in tracks if t["name"] == "补充镜头")["segments"][1]
        art = Image.new("RGBA", (100, 100))
        art.paste((255, 0, 0, 255), (71, 45, 90, 55))
        upper = _plate(self.root, "turn", live, (540, 1137), art)
        _pose(upper, [(0, 1, 0, 0, 0, 0), (45, 2, 0, .125, 90, .5)])
        tracks.append(dict(type="video", name="分镜对照上层 9", segments=[upper]))
        frame = last_division(tracks, self.cut)
        np.testing.assert_allclose(frame[1077, 540], [96, 71, 169], atol=1)
        self.assertEqual(frame[1017, 600].tolist(), [192, 142, 83])

    def test_bad_or_partial_exposure_falls_back_without_a_black_frame(self):
        tracks = self.tracks()
        self.assertIsNone(last_division([], self.cut))
        self.assertIsNone(last_division(tracks[1:], self.cut))
        self.assertIsNone(last_division([t for t in tracks if t["name"] != "分镜留样"], self.cut))
        for cut in (0, False, self.first, self.middle, self.cut-1, self.cut+1):
            self.assertIsNone(last_division(tracks, cut))
        still = next(t for t in tracks if t["name"] == "分镜留样")["segments"][0]
        Path(still["source"]).write_bytes(b"broken")
        self.assertIsNone(last_division(tracks, self.cut))
        tracks = self.tracks()
        desk = tracks[0]["segments"][0]
        desk["clip"]["alpha"] = .97
        self.assertIsNone(last_division(tracks, self.cut))
