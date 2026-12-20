import unittest
import subprocess
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

import numpy as np

from jianying_ai_mcp.caption_faces import _caption_scenes
from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.editing_modules.layouts import read_interview_layout
from jianying_ai_mcp.episode_broll import _layout, broll_tracks
from jianying_ai_mcp.picture_pacing import PortraitPacing
from jianying_ai_mcp.portrait_focus import _outlined, _placement, portrait_options, smooth_outline
from jianying_ai_mcp.production import compile_video_timeline
from jianying_ai_mcp.production_graphics import ProductionError
from jianying_ai_mcp.video_script import _scenes


class PortraitFocusTests(unittest.TestCase):
    def test_compiler_keeps_subject_over_both_scene_routes_and_reuses_the_matte(self):
        assets = Path(__file__).resolve().parents[1] / "test_assets"
        camera, scene = (str(assets / n) for n in ("compat_test_video.mp4", "compat_test_video_alt.mp4"))
        settings = Settings.from_env()
        if not settings.ffmpeg_exe or not settings.ffprobe_exe:
            self.skipTest("需要 FFmpeg 和 FFprobe")
        build = assets.parent / ".build"
        build.mkdir(exist_ok=True)

        def matte(_, frame):
            alpha = np.zeros(frame.shape[:2], np.uint8)
            h, w = alpha.shape
            alpha[h // 4:, w // 3:2 * w // 3] = 255
            return alpha

        with TemporaryDirectory(dir=build) as tmp, patch("jianying_ai_mcp.portrait_focus._session"), \
             patch("jianying_ai_mcp.portrait_focus._matte", side_effect=matte) as infer:
            settings = replace(settings, work_root=Path(tmp))
            shot = {"source": camera, "source_start_frame": 12, "frames": 12, "portrait_focus": {"x": .2}}
            window = {"kind": "scene_window", "top": {"source": scene}}
            args = {"fps": 12, "width": 320, "height": 480, "include_manifest": True}
            local = compile_video_timeline(settings, "画窗", [{**shot, "layout": window}], openfilm_project=True, **args)
            self.assertTrue(Path(local["openfilm_project_path"]).exists())
            moved = {**shot, "portrait_focus": {"x": .55, "y": .9}}
            stock = compile_video_timeline(settings, "分屏", [moved], broll=[
                {"source": scene, "at": 0, "duration": 1, "layout": {"kind": "stacked"}}], **args)
            self.assertEqual(infer.call_count, 12)
            for result, track in ((local, "分屏上方画面"), (stock, "补充镜头")):
                tracks = {t["name"]: t["segments"] for t in result["manifest"]["tracks"]}
                self.assertEqual(list(tracks), ["主画面", track, "白边人物"])
                self.assertEqual(tracks["主画面"][0]["volume"], 1)
                subject, = tracks["白边人物"]
                self.assertTrue(subject["_overlay_alpha"])
                self.assertEqual((subject["volume"], subject["source_start"], subject["duration"]), (0, 0, 1_000_000))
                self.assertEqual(result["portrait_beats"], [1])
                review, = result["portrait_temporal_review"]
                self.assertEqual((review["beat"], review["frames_checked"], review["fps"]), (1, 12, 12))
            original = local["manifest"]["tracks"][-1]["segments"][0]
            shifted = stock["manifest"]["tracks"][-1]["segments"][0]
            self.assertEqual(original["source"], shifted["source"])
            self.assertEqual([a - b for a, b in zip(shifted["panel_rect"], original["panel_rect"])], [112, -48, 0, 0])
            matte_frame = subprocess.check_output([str(settings.ffmpeg_exe), "-loglevel", "error", "-i", original["source"],
                                                   "-vf", "alphaextract,scale=320:-1", "-frames:v", "1", "-f", "rawvideo",
                                                   "-pix_fmt", "gray", "pipe:1"])
            rows = np.frombuffer(matte_frame, np.uint8).reshape(-1, 320)
            self.assertGreater(rows[: len(rows) // 2].max(), 200)
            self.assertLess(rows[-len(rows) // 5:].max(), 5)
            episode = compile_video_timeline(settings, "场景节奏", [shot, {**shot, "layout": window},
                                         {**moved, "layout": window}], **args)
            self.assertEqual(episode["portrait_beats"], [2, 3])
            self.assertEqual([row["beat"] for row in episode["portrait_skipped"]], [1])
            layers = {t["name"]: t["segments"] for t in episode["manifest"]["tracks"]}
            self.assertEqual(layers["主画面"][0]["source"], camera)
            self.assertEqual(len(layers["分屏上方画面"]), 2)
            self.assertEqual([s["start"] for s in layers["白边人物"]], [1_000_000, 2_000_000])
            self.assertEqual(infer.call_count, 12)

    def test_temporal_matte_repairs_one_frame_dropout_and_distant_specks(self):
        from io import BytesIO
        from jianying_ai_mcp.portrait_focus import EdgeWatch, _stable_frames
        frames = 7
        frame = np.zeros((96, 80, 3), np.uint8)
        healthy = np.zeros(frame.shape[:2], np.uint8)
        healthy[15:90, 22:58] = 255
        noisy = healthy.copy()
        noisy[2:4, 2:4] = 255
        masks = [noisy, noisy, healthy * 0, noisy, noisy, noisy, noisy]
        watch = EdgeWatch()
        with patch("jianying_ai_mcp.portrait_focus._matte", side_effect=masks):
            stable = list(_stable_frames(BytesIO(frame.tobytes()*frames), None, 80, 96, frames, watch=watch.observe))
        self.assertEqual(watch.peaks, {})
        self.assertEqual(len(stable), frames)
        self.assertTrue(all(np.array_equal(matte, healthy) for _, matte, _ in stable))
        self.assertTrue(all(change == 0 for _, _, change in stable))

    def test_local_edge_loss_can_reverse_while_the_global_change_is_small(self):
        from io import BytesIO
        from jianying_ai_mcp.portrait_focus import EdgeWatch, _stable_frames, program_edges
        good = np.zeros((128, 128), np.uint8)
        good[6:122, 16:112] = 255
        lost = good.copy()
        lost[55:65, 16:22] = 0
        watch = EdgeWatch()
        with patch("jianying_ai_mcp.portrait_focus._matte", side_effect=[good, good, lost, lost, good, good]):
            stable = list(_stable_frames(BytesIO(bytes(128*128*3*6)), None, 128, 128, 6, watch=watch.observe))
        self.assertLess(max(v for _, _, v in stable), .01)
        self.assertGreater(watch.peaks["loss"]["fraction"], .3)
        self.assertLess(watch.peaks["loss"]["mask_xy"][0], .2)
        event = program_edges(watch.peaks, 10., 25, 2.)["reversal"]
        self.assertEqual((event["since_s"], event["program_s"]), (10.04, 10.08))
        self.assertEqual(program_edges(watch.peaks, 2., 25)["loss"]["program_s"], 2.08)
        self.assertNotIn("program_s", watch.peaks["loss"])

    def test_outline_is_measured_at_native_threshold_before_resizing(self):
        from jianying_ai_mcp.portrait_focus import EdgeWatch
        watch = EdgeWatch(outline=True)
        original = np.full((960, 540), 129, np.uint8)
        changed = original.copy()
        changed[320:450, 312] = 127
        watch.observe(1, original, changed)
        watch.observe(2, changed, original)
        self.assertGreater(watch.peaks["reversal"]["fraction"], .01)
        soft = EdgeWatch()
        soft.observe(1, original, changed)
        self.assertLess(soft.peaks.get("loss", {}).get("fraction", 0), .001)

    def test_edge_review_excludes_hidden_areas_and_unrelated_motion(self):
        from jianying_ai_mcp.portrait_focus import EdgeWatch
        watch = EdgeWatch()
        mask = np.zeros((120, 90), np.uint8)
        left, right = mask.copy(), mask.copy()
        left[40:60, 10:25] = right[40:60, 65:80] = 255
        watch.observe(1, left, mask, coverage=right)
        self.assertFalse(watch.peaks)
        watch.observe(2, left, mask)
        watch.observe(3, mask, right)
        watch.observe(4, right, right)
        watch.observe(5, right, right)
        watch.observe(6, mask, left)
        self.assertEqual(set(watch.peaks), {"loss"})

    def test_parallel_prediction_is_bounded_and_never_reorders_source_frames(self):
        from io import BytesIO
        from threading import Event
        from jianying_ai_mcp.portrait_focus import _predictions

        first_pair = Event()
        source = b"".join(bytes([i]) * (48*48*3) for i in range(12))

        def predict(session, frame):
            i = int(frame[0, 0, 0])
            if i == 0:
                self.assertTrue(first_pair.wait(5))
            if i == 1:
                first_pair.set()
            return np.full((48, 48), 192+i, np.uint8)

        with patch("jianying_ai_mcp.portrait_focus.os.cpu_count", return_value=16), \
                patch("jianying_ai_mcp.portrait_focus._matte", side_effect=predict):
            reader = BytesIO(source)
            ordered = _predictions(reader, None, 48, 48, 12)
            first = next(ordered)
            self.assertLessEqual(reader.tell(), 3*48*48*3)
            layers = [first, *ordered]
            self.assertEqual([int(a[0, 0, 0]) for a, _, _ in layers], list(range(12)))
            self.assertEqual([int(mask[0, 0]) for _, _, mask in layers], list(range(192, 204)))
            with self.assertRaisesRegex(ProductionError, "完整"):
                list(_predictions(BytesIO(source[:-1]), None, 48, 48, 12))

    def test_small_cpu_or_short_spans_do_not_launch_a_worker_pool(self):
        from io import BytesIO
        from jianying_ai_mcp.portrait_focus import _predictions

        for cpus, n in ((None, 15), (8, 24), (20, 5)):
            with patch("jianying_ai_mcp.portrait_focus.os.cpu_count", return_value=cpus), \
                    patch("jianying_ai_mcp.portrait_focus.ThreadPoolExecutor") as pool, \
                    patch("jianying_ai_mcp.portrait_focus._matte", return_value=np.ones((32, 32), np.uint8)):
                frames = list(_predictions(BytesIO(bytes(n*32*32*3)), None, 32, 32, n))
                pool.assert_not_called()
                self.assertEqual(len(frames), n)

    def test_stroke_preserves_transparency_and_opaque_person_pixels(self):
        alpha = np.zeros((96, 64), np.uint8)
        alpha[24:80, 12:40] = 255
        camera = np.full((*alpha.shape, 3), 32, np.uint8)
        layer = _outlined(camera, alpha, 2)
        self.assertEqual(layer[36, 10].tolist(), [255, 255, 255, 255])
        self.assertEqual(layer[36, 20].tolist(), [32, 32, 32, 255])
        self.assertEqual(layer[36, 7, 3], 0)
        rect, _, cut = _placement(alpha, 360, 640, portrait_options({"framing": "full", "height": .6, "x": .3}))
        self.assertEqual(cut, 80)
        self.assertAlmostEqual(rect[0] + 26 * rect[2] / 64, .3 * 360, delta=1)
        self.assertAlmostEqual(rect[1] + 80 * rect[3] / 96, 640, delta=1)
        self.assertIsNone(_placement(alpha * 0, 360, 640, portrait_options(True)))

    def test_smooth_stroke_radius_tracks_display_width_and_keeps_hair_hands_and_lower_body(self):
        self.assertEqual(portrait_options(True)["outline"]*1080, 24)
        self.assertEqual(portrait_options({"outline": .01})["outline"], .01)
        alpha = np.zeros((420, 440), np.uint8)
        alpha[96:, 104:246] = 255
        alpha[110:140, 330:360] = 255
        alpha[92, 130] = 90
        alpha[392, 400] = 255
        frame = np.full((*alpha.shape, 3), (93, 125, 137), np.uint8)
        layer = smooth_outline(frame, alpha, 24)
        self.assertTrue(np.array_equal(layer[alpha == 255, :3], frame[alpha == 255]))
        self.assertTrue(np.all(layer[:, :, 3] >= alpha))
        self.assertEqual(layer[-1, 120].tolist(), [93, 125, 137, 255])
        self.assertEqual(layer[125, 378].tolist(), [255, 255, 255, 255])
        self.assertTrue(150 < layer[92, 130, 0] < 255)
        self.assertEqual(layer[390, 420, 3], 0)  # a tiny detached speck does not grow a disc
        edge = layer[250, :104, 3]
        self.assertAlmostEqual(int(np.sum(edge >= 128)), 24, delta=1)
        self.assertTrue(np.all(np.diff(edge.astype(int)) >= 0))
        self.assertGreater(int(np.sum((edge > 0) & (edge < 255))), 2)
        self.assertEqual(layer[250, 89].tolist(), [255, 255, 255, 255])
        self.assertTrue(np.array_equal(smooth_outline(frame, alpha, 0), np.dstack((frame, alpha))))

    def test_legacy_soft_matte_has_a_solid_wider_stroke_and_one_pixel_outer_edge(self):
        alpha = np.tile(np.clip((np.arange(80) - 30) * 12 + 128, 0, 255).astype(np.uint8), (40, 1))
        camera = np.full((*alpha.shape, 3), 32, np.uint8)
        row = _outlined(camera, alpha, 8.5)[20]
        self.assertTrue((row[:21, 3] == 0).all())
        self.assertTrue(0 < row[21, 3] < 255)
        self.assertTrue((row[22:, 3] == 255).all())
        self.assertEqual(row[22].tolist(), [255] * 4)
        self.assertEqual(row[55].tolist(), [32, 32, 32, 255])

    def test_sparse_effect_only_uses_complete_video_panels(self):
        def panel(kind, start, duration, source):
            return {"layout": {"kind": kind}, "source": source, "at": start, "duration": duration}

        pacing = PortraitPacing(10, [panel("inset", 0, 3, "spark.mov"), panel("stacked", 3, 3, "still.png"),
                                     panel("stacked", 6, 2, "studio.mp4"), panel("scene_window", 9, 3, "studio.mp4")])
        for i in range(3):
            self.assertIsNotNone(pacing.skip_reason(i + 1, i * 30, (i + 1) * 30, scene_in_shot=False))
        self.assertIsNone(pacing.skip_reason(4, 90, 120, scene_in_shot=False))
        self.assertIsNone(pacing.skip_reason(5, 120, 150, scene_in_shot=True))
        self.assertIsNone(pacing.skip_reason(6, 689, 699, scene_in_shot=True))
        self.assertIsNone(pacing.skip_reason(7, 690, 720, scene_in_shot=True))
        self.assertIsNone(pacing.skip_reason(8, 1390, 1400, scene_in_shot=True))

    def test_script_preserves_stock_search_and_normal_camera_when_effect_is_omitted(self):
        camera = {"kind": "talk", "source": "camera.mp4", "start": 0, "end": 4,
                  "portrait_focus": True, "captions": False}
        push = {**camera, "scene_preset": "story_push", "portrait_focus": False}
        rows = list(_scenes({"name": "节奏", "beats": [camera, {**camera, "stock": {"query": "仓库打包"}}, camera, push,
                          {**camera, "layout": {"kind": "stacked", "with": {"media": {"source": "doors.mp4"}}}}]}, {}))
        self.assertEqual(rows[0]["picture"], "实拍")
        self.assertIn("portrait_skip_reason", rows[0])
        self.assertEqual(rows[1]["query"], "仓库打包")
        self.assertIn("白边人物", rows[1]["picture"])
        self.assertTrue(rows[4]["portrait_focus"])
        self.assertNotIn("portrait_skip_reason", rows[4])

    def test_optional_stock_and_splits_never_trigger_an_implicit_cutout(self):
        camera = {"kind": "talk", "source": "camera.mp4", "end": 12, "captions": False}
        scene = {**camera, "end": 6, "stock": {"query": "设计师现场打样"}}
        push = {**camera, "scene_preset": "story_push"}
        spec = {"name": "选镜", "beats": [camera, scene, camera, push, scene, camera]}
        def check(script):
            review = {}
            rows = list(_scenes(script, {}, portrait_review=review))
            return [r["scene"] for r in rows if r.get("portrait_focus")], review["status"]
        self.assertEqual(check(spec), ([], "original"))
        requested = {**scene, "portrait_focus": True}
        self.assertEqual(check({**spec, "beats": [camera, requested, camera, push, requested]}), ([2, 5], "explicit"))
        with self.assertRaisesRegex(ProductionError, "至少要隔两个"):
            check({**spec, "beats": [camera, scene, scene, camera]})
        self.assertEqual(check({**spec, "beats": [camera, {**scene, "portrait_focus": False}, camera, push, scene]}),
                         ([], "original"))
        self.assertEqual(check({**spec, "beats": [camera, scene]}), ([], "original"))
        self.assertEqual(check({**spec, "portrait_skip_reason": "观众需要看清整个操作界面"}), ([], "editorial_skip"))
        self.assertEqual(check({**spec, "beats": [camera] * 3}), ([], "original"))

    def test_default_upper_body_framing_uses_speakers_face_and_visible_waist(self):
        alpha = np.zeros((1000, 600), np.uint8)
        alpha[100:, 80:550] = 255
        options = portrait_options({"height": .62, "x": .38, "y": .96})
        faces = [(0, .06, .1, .14), (.34, .15, .54, .30)]
        rect, _, cut = _placement(alpha, 540, 960, options, faces)
        self.assertLess(cut, 650)
        self.assertGreater(cut, 500)
        self.assertAlmostEqual(rect[1] + cut * rect[3] / 1000, .96 * 960, delta=1)
        self.assertAlmostEqual(rect[0] + .44 * rect[2], .38 * 540, delta=1)
        self.assertAlmostEqual((cut - 100) * rect[3] / 1000, .62 * 960, delta=1)
        _, _, fallback = _placement(alpha, 540, 960, options)
        self.assertTrue(500 < fallback < 750)
        with self.assertRaises(ProductionError):
            portrait_options({"framing": "unsupported"})

    def test_uploaded_and_stock_scene_windows_share_coordinates(self):
        config = {"kind": "scene_window", "rect": [.1, .15, .8, .25]}
        camera = read_interview_layout({**config, "top": {"source": "scene"}}, 360, 640, "shot")
        stock = _layout({"source": "scene", "layout": config}, 360, 640)
        self.assertEqual(camera.secondary_rect, (36, 96, 288, 160))
        self.assertEqual(camera.secondary_rect, stock.secondary_rect)
        self.assertEqual(camera.top_fit, stock.top_fit)
        self.assertEqual(camera.main_rect, (0, 0, 360, 640))
        with self.assertRaises(ProductionError):
            _layout({"source": "scene", "layout": {**config, "rect": [.2, 0, .9, .5]}}, 360, 640)

    def test_split_stock_foreground_leaves_camera_visible_and_drives_face_checks(self):
        base = {"source": "camera.mp4", "start": 0, "duration": 1_000_000}
        row = {"source": "stock.mp4", "start_frame": 0, "end_frame": 24, "source_start": 0,
               "source_duration_us": 1_000_000, "layout": {"kind": "stacked"}}
        with patch("jianying_ai_mcp.episode_broll.parse_media_info", return_value={"media_info": {"type": "video"}}), \
             patch("jianying_ai_mcp.episode_broll.prepare_layout_panel", return_value=base) as panel:
            tracks = broll_tracks(None, Path("."), [row], [(base, False)], fps=24, width=360, height=640,
                                  portrait_shots={0})
        self.assertEqual([track["name"] for track in tracks], ["补充镜头"])
        self.assertEqual(panel.call_args.kwargs["edge"][0], "bottom")
        person = {**base, "source": "foreground.mov"}
        tracks.append({"type": "video", "name": "白边人物", "segments": [person]})
        self.assertIs(_caption_scenes(tracks)[0][2], person)
