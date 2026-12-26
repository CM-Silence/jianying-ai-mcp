"""Exercise all native scene designs with generated local proxies, no editor or model."""
from __future__ import annotations

from collections import Counter
from copy import deepcopy
from math import cos, isfinite, radians, sin
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import Mock, patch

import numpy as np
from PIL import Image

from jianying_ai_mcp import scene_story
from jianying_ai_mcp.scene_continuity import DETAILS, DIVISION_BAND, PAIRS, RECTS
from jianying_ai_mcp.scene_designs import DESIGNS


def _designs(role):
    return [key for key, definition in DESIGNS.items() if role in definition["roles"]]


def _sample(layer, frame):
    """Interpolate the actual native keys, on their source clock, in canvas pixels."""
    base = layer["clip"]
    t = layer["source_start"] + round(frame*layer["source_duration"]/round(layer["duration"]*30/1e6))

    def value(prop, default):
        curve = [(k["time"], k["value"]) for k in layer.get("keyframes", []) if k["property"] == prop]
        return float(np.interp(t, *zip(*curve))) if curve else default

    return ((1+value("position_x", base["transform_x"]))*540,
            (1-value("position_y", base["transform_y"]))*960,
            value("uniform_scale", base["scale_x"])/base["scale_x"],
            value("rotation", 0.), value("alpha", 1.))


def _bounds(layer, frame):
    x, y, z, r, _ = _sample(layer, frame)
    w, h = layer["panel_rect"][2:]
    c, s = abs(cos(radians(r))), abs(sin(radians(r)))
    return x-z*(w*c+h*s)/2, y-z*(w*s+h*c)/2, x+z*(w*c+h*s)/2, y+z*(w*s+h*c)/2


class NativeDesignTests(TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.seen = set()

    def _compile(self, design, styles, counts, *, options=None, offset=17):
        clips, rows = [], []
        for i, (style, n) in enumerate(zip(styles, counts, strict=True)):
            scene = dict(style=style, frames=[offset, offset+n], **(options or {}).get(style, {}))
            if design:
                scene["design"] = design
            rows.append(dict(speaker_scene=scene))
            x, y, w, h = RECTS[style]
            scale = max(w/1080, h/1920)
            density = 2 if "opening_focus" in scene else 1
            path = self.folder / f"{style}-{density}.png"
            if not path.exists():
                Image.new("RGB", (w*density, h*density), (86, 142, 182) if i == 0 else (161, 92, 71)).save(path)
            start = round(offset*1e6/30)
            length = round((offset+n)*1e6/30)-start
            clips.append(dict(source=str(path), volume=0, start=start, duration=length,
                              source_start=0, source_duration=length, panel_rect=[x, y, w, h],
                              clip=dict(scale_x=scale, scale_y=scale, transform_x=(x+w/2)/540-1,
                                        transform_y=1-(y+h/2)/960)))
            offset += n
        raw = deepcopy(clips)
        back, front = scene_story.layers(None, self.folder, rows, clips)
        self.assertEqual([{k: v for k, v in c.items() if k != "keyframes"} for c in clips], raw)
        tracks = [*back, ("live", clips), *front]
        self.assertEqual(len(dict(tracks)), len(tracks))
        for name, layers in tracks:
            end = 0
            for item in layers:
                self.assertEqual(item["volume"], 0)
                self.assertGreaterEqual(item["start"], end)
                end = item["start"]+item["duration"]
                self.assertLessEqual(end, clips[-1]["start"]+clips[-1]["duration"])
                if name != "分镜工位交接":
                    self.assertTrue(Path(item["source"]).is_file())
                prior = {}
                for key in item.get("keyframes", []):
                    prop, t, value = key["property"], key["time"], key["value"]
                    self.assertTrue(isfinite(value))
                    self.assertGreater(t, prior.get(prop, item["source_start"]-1))
                    self.assertLess(t, item["source_start"]+item["source_duration"])
                    prior[prop] = t
                if prior:
                    self.assertEqual(prior["position_x"], prior["position_y"])
        return [row["speaker_scene"] for row in rows], dict(tracks)

    def _different_motion(self, tracks):
        # No file name, ID, paint colour or track label participates in this comparison.
        signature = tuple(tuple((key["property"], key["time"], key["value"]) for key in item["keyframes"])
                          for layers in tracks.values() for item in layers if item.get("keyframes"))
        self.assertTrue(signature)
        self.assertNotIn(signature, self.seen)
        self.seen.add(signature)

    def test_catalogue(self):
        self.assertEqual(len(DESIGNS), 40)
        self.assertEqual(len({d["name"] for d in DESIGNS.values()}), 40)
        for key, definition in DESIGNS.items():
            self.assertRegex(key, r"^[a-z]+(?:_[a-z]+)*$")
            self.assertRegex(definition["family"], "^[a-z]+$")
            self.assertRegex(definition["description"], "[一-龥]")
            self.assertIn(definition["energy"], (1, 2, 3))
            self.assertIsInstance(definition["roles"], tuple)
        self.assertEqual(Counter(role for d in DESIGNS.values() for role in d["roles"]),
                         dict(division=12, setting=10, detail=10, palette=8))

    def test_two_prints_hold_into_the_last_frame_of_the_conclusion(self):
        for key in _designs("division"):
            with self.subTest(key=key):
                _, tracks = self._compile(key, PAIRS["division"], [45, 45],
                                          options={"brief": {"opening_focus": .26}})
                self._different_motion(tracks)
                first, second = tracks["live"]
                still, = tracks["分镜留样"]
                self.assertEqual(still["panel_rect"], first["panel_rect"])
                self.assertEqual((still["start"], still["duration"]), (second["start"], second["duration"]))
                with Image.open(still["source"]) as image:
                    self.assertEqual(image.getpixel((472, 265))[:3], (86, 142, 182))
                x, y, z, _, _ = _sample(first, 0)
                self.assertAlmostEqual(z*530, 1920, delta=.01)
                self.assertAlmostEqual(x, 540+.24*(944*z-1080), delta=.01)
                self.assertAlmostEqual(y, 960, delta=.01)
                np.testing.assert_allclose(_sample(first, 44), _sample(still, 0), atol=.001)
                np.testing.assert_allclose(_sample(second, 44), (540, 1137, 1, 0, 1), atol=.001)
                for frame in range(45):
                    left, _, right, bottom = _bounds(second, frame)
                    self.assertGreaterEqual(left, 0)
                    self.assertLessEqual(right, 1080)
                    self.assertLess(bottom, DIVISION_BAND[1])

    def test_without_reviewed_focus_the_whole_first_image_stays_in_view(self):
        for key in _designs("division"):
            with self.subTest(key=key):
                _, tracks = self._compile(key, PAIRS["division"], [49, 50])
                for frame in range(49):
                    left, top, right, bottom = _bounds(tracks["live"][0], frame)
                    self.assertGreaterEqual(min(left, top), 0)
                    self.assertLessEqual(right, 1080)
                    self.assertLess(bottom, DIVISION_BAND[1])

    def test_single_print_carries_its_ruler_and_is_not_a_static_letterbox(self):
        _, tracks = self._compile("drafting_square", PAIRS["division"], [95, 115])
        first, second = tracks["live"]
        lights, = tracks["分镜对照底层 2"]
        foot, = tracks["分镜对照底层 3"]
        leg, = tracks["分镜对照底层 4"]
        self.assertEqual(lights["duration"], first["duration"])
        self.assertEqual(_sample(lights, 94)[4], 0)
        self.assertEqual(leg["start"], second["start"])
        self.assertGreater(_sample(first, 65)[2], _sample(first, 0)[2]+.035)
        self.assertGreater(_sample(first, 65)[1], _sample(first, 0)[1]+40)
        for frame in range(95):
            x, y, z, _, _ = _sample(first, frame)
            np.testing.assert_allclose(_sample(foot, frame)[:3], (x, y+283*z, z), atol=.002)
        for frame in range(15):
            self.assertAlmostEqual(_bounds(leg, frame)[1], 812, delta=.003)
        with Image.open(lights["source"]) as art:
            self.assertGreater(art.getpixel((540, 230))[3], 110)
            self.assertEqual(art.getpixel((540, 1540))[3], 0)

    def test_both_rooms_keep_the_bottom_anchor_and_one_caption_band(self):
        with patch.object(scene_story, "encode_layer") as encode:
            for key in _designs("setting"):
                with self.subTest(key=key):
                    _, tracks = self._compile(key, PAIRS["setting"], [96, 66],
                                              options={s: dict(caption_band="above") for s in PAIRS["setting"]})
                    self._different_motion(tracks)
                    first, second = tracks["live"]
                    for clip, length in zip((first, second), (96, 66), strict=True):
                        for frame in range(length):
                            x, y, z, r, _ = _sample(clip, frame)
                            self.assertAlmostEqual(x, 540, delta=.001)
                            self.assertAlmostEqual(y+370*z, 740, delta=.001)
                            self.assertTrue(1. <= z <= 1.042001)
                            self.assertEqual(r, 0)
                    self.assertEqual(_sample(second, 0), _sample(second, 22))
                    self.assertEqual(list(tracks)[-3:], ["分镜过渡光", "分镜工位交接", "分镜字幕衬光"])
                    shade, = tracks["分镜字幕衬光"]
                    self.assertEqual(shade["duration"], first["duration"]+second["duration"])
                    for wash in tracks["分镜过渡光"]:
                        self.assertEqual(wash["panel_rect"], [0, 518, 1080, 1402])
                    self.assertEqual(encode.call_args.args[2], (1080, 1920))
                    encode.reset_mock()

    def test_bridge_receives_the_whole_previous_exposure(self):
        def bridge(settings, folder, base, start, frame, name):
            self.assertEqual(name, "test_shot")
            self.assertEqual(start, round(113*1e6/30))
            self.assertEqual(frame.shape, (1920, 1080, 3))
            self.assertEqual(frame[310, 540].tolist(), [182, 142, 86])
            self.assertEqual(frame[739, 540].tolist(), frame[740, 540].tolist())
            return {**base, "start": start, "duration": 400_000, "source_duration": 400_000}

        hook = Mock(side_effect=bridge)
        with patch.dict("sys.modules", {"jianying_ai_mcp.scene_bridges": SimpleNamespace(bridge_layer=hook)}):
            self._compile("studio_wings", PAIRS["setting"], [96, 66],
                          options={"workbench": {"transition": "test_shot"}})
        hook.assert_called_once()

    def test_detail_is_registered_before_the_earliest_action(self):
        for style in DETAILS:
            for key in _designs("detail"):
                with self.subTest(key=key, style=style):
                    _, tracks = self._compile(key, [style], [33], options={style: {"change_at": 9}})
                    if style == DETAILS[0]:
                        self._different_motion(tracks)
                    live, = tracks["live"]
                    x, y, w, h = RECTS[style]
                    for frame in range(33):
                        left, top, right, bottom = _bounds(live, frame)
                        self.assertGreaterEqual(min(left, top), 0)
                        self.assertLessEqual(right, 1080)
                        self.assertLessEqual(bottom, 364)
                        if 9 <= frame <= 25:
                            np.testing.assert_allclose(_sample(live, frame), (x+w/2, y+h/2, 1, 0, 1), atol=.001)

    def test_all_three_to_five_tracked_samples_lift_from_the_right_pixels(self):
        origins = [[56, 68], [80, 94], [128, 131], [159, 204], [201, 230]]
        for count in (3, 4, 5):
            n = 10+2*(count-1)+8+24+8
            options = dict(sample_frame=10, colors=[[60+i*29, 126, 186] for i in range(count)],
                           samples=[[.1, .1]]*count, track_samples=True)
            for key in _designs("palette"):
                with self.subTest(key=key, count=count), patch.object(
                        scene_story, "sample_origins", return_value=origins[:count]):
                    (scene,), tracks = self._compile(key, ["palette"], [n], options={"palette": options})
                    if count == 5:
                        self._different_motion(tracks)
                    self.assertEqual(scene["chip_origins"], origins[:count])
                    self.assertEqual(scene["chip_starts"], [10+2*i for i in range(count)])
                    for i, (u, v) in enumerate(origins[:count]):
                        t = 10+2*i
                        chip, = tracks[f"分镜色票 {i+1}"]
                        np.testing.assert_allclose(_sample(tracks["live"][0], t), (195, 210, 1, 0, 1), atol=.001)
                        np.testing.assert_allclose(_sample(chip, t)[:2], (70+u, 78+v), atol=.001)
                        self.assertEqual(_sample(chip, t-1)[4], 0)
                        self.assertGreater(_sample(chip, t)[4], .75)
                        self.assertEqual(_sample(chip, t+8)[4], 1)
                        self.assertEqual(_sample(chip, t+8), _sample(chip, n-8))
                        with Image.open(chip["source"]) as image:
                            self.assertEqual(image.getpixel((image.width//2, image.height//2))[:3],
                                             tuple(options["colors"][i]))

    def test_failed_tracking_leaves_no_empty_holder_or_untracked_samples(self):
        options = dict(track_samples=True, sample_frame=10, colors=[[50, 50, 50]]*3, samples=[[.5, .5]]*3)
        with patch.object(scene_story, "sample_origins", return_value=None):
            (scene,), tracks = self._compile("fabric_line", ["palette"], [54], options={"palette": options})
        self.assertIn("fallback", scene)
        self.assertNotIn("chip_starts", scene)
        self.assertEqual(list(tracks)[-1], "live")

    def test_mixed_legacy_and_new_swatches_stay_over_the_holder(self):
        options = dict(sample_frame=10, colors=[[50, 50, 50]]*3, samples=[[.5, .5]]*3)
        rows, clips = [], []
        for key, offset in ((None, 0), ("book_tabs", 100)):
            (scene,), tracks = self._compile(key, ["palette"], [55], options={"palette": options}, offset=offset)
            rows.append({"speaker_scene": scene})
            clips.append(tracks["live"][0])
        _, front = scene_story.layers(None, self.folder, rows, clips)
        self.assertEqual([name for name, _ in front], ["分镜比色底座", "分镜色票 1", "分镜色票 2", "分镜色票 3"])
        self.assertEqual([len(items) for _, items in front], [1, 2, 2, 2])

    def test_old_lock_still_uses_the_original_desks_and_cards(self):
        _, tracks = self._compile(None, PAIRS["division"], [45, 45])
        self.assertEqual(list(tracks), ["分镜桌面", "分镜任务纸", "live", "分镜留样"])
        _, tracks = self._compile(None, ["detail_window"], [30])
        self.assertEqual(list(tracks), ["分镜取样纸", "live"])
