import json
import shutil
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw

from jianying_ai_mcp.broll_library import index_broll_shots
from jianying_ai_mcp.broll_placement import caption_overlap_review, place_broll_shots
from jianying_ai_mcp.caption_faces import _text_box, face_center, protect_captions
from jianying_ai_mcp.caption_text import semantic_caption_runs
from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.episode_broll import plan_broll
from jianying_ai_mcp.media_prepare import run_ffmpeg
from jianying_ai_mcp.media_info import parse_media_info
from jianying_ai_mcp.openfilm import run_openfilm_worker
from jianying_ai_mcp.overlay_media import overlay_compositing
from jianying_ai_mcp.point_overlay import PointOverlaySpaceError, _fit_cards, _place_cards, read_point_overlay
from jianying_ai_mcp.production_graphics import ProductionError
from jianying_ai_mcp.video_script import execute_script, plan_script, review_stock_split


ROOT = Path(__file__).resolve().parents[1]


class ScriptWorkflowTests(unittest.TestCase):
    def setUp(self):
        (ROOT / ".build").mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=ROOT / ".build")))
        self.settings = replace(Settings.from_env(), work_root=self.root / "work", draft_root=self.root / "drafts",
                                jianying_stock_root=self.root / "stock")
        self.settings.jianying_stock_root.mkdir()
        self.camera = str(ROOT / "test_assets/compat_test_video.mp4")
        self.beat = {"kind": "talk", "source": self.camera, "start": 0, "end": 6, "sfx": False}

    def test_trial_and_draft_block_the_same_unreadable_caption_before_rendering(self):
        srt = self.root / "long.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:06,000\n"
                       "请先核对这份报价单上每一条记录里的运输时长和对应的计价单位\n", encoding="utf8")
        spec = {"name": "核报价", "auxiliary_sources": "provided_only", "require_timed_lines": False,
                "caption_size": 14, "publication": {"title": "如何核对报价", "cover_text": "先核报价"},
                "beats": [{**self.beat, "caption": {"transcript_srt_path": str(srt)}}]}
        plan = plan_script(self.settings, "报价审核", spec)
        with (patch("jianying_ai_mcp.video_script.create_video_graphic", side_effect=AssertionError),
              patch("jianying_ai_mcp.video_script.publish_episode", side_effect=AssertionError)):
            trial, draft = [execute_script(self.settings, plan["script_path"], {}, None, dry)
                            for dry in (True, False)]
        self.assertEqual(trial["status"], "caption_phrasing_required")
        self.assertEqual(draft["caption_wrap_review"], trial["caption_wrap_review"])
        self.assertIsNone(trial["draft_path"])

    def test_publication_exports_the_draft_and_keeps_sentence_timed_phrases(self):
        srt = self.root / "reviewed.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:06,000\n先了解客户的产品有哪些优势\n", encoding="utf-8")
        spec = {"name": "接单三问", "auxiliary_sources": "provided_only", "require_timed_lines": False,
                "publication": {"title": "接单前问哪三句", "cover_text": "先问这三句"},
                "beats": [{**self.beat, "caption": {"transcript_srt_path": str(srt)}}]}
        plan = plan_script(self.settings, "给设计师讲解接单方法", spec)
        with self.assertRaises(ValueError):
            execute_script(self.settings, plan["script_path"], {}, None, True, export_mp4=True)
        with patch("jianying_ai_mcp.video_script.export_draft_at_canvas",
                   return_value={"success": True, "output_path": str(self.root / "video.mp4")}) as export:
            result = execute_script(self.settings, plan["script_path"], {}, None, False, export_mp4=True)
        self.assertEqual(result["status"], "exported")
        self.assertEqual(result["mp4_path"], str(self.root / "video.mp4"))
        self.assertEqual(result["publication"]["title"], "接单前问哪三句")
        self.assertTrue(Path(result["publication"]["cover_path"]).is_file())
        self.assertTrue(Path(result["draft_path"]).is_dir())
        export.assert_called_once_with(self.settings, Path(result["draft_path"]), 1080, 1920, 30)
        self.assertEqual(result["caption_readback"][0]["text"], "先了解客户的产品\n有哪些优势")

    def test_short_parallel_predicates_overlap_in_native_draft_only_until_page_end(self):
        srt = self.root / "parallel.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:02,000\n他们懂得主图要抓点击\n\n"
                       "2\n00:00:02,000 --> 00:00:04,000\n副图要打消顾虑\n\n"
                       "3\n00:00:04,000 --> 00:00:06,000\nA+ 要让人赶下单\n", encoding="utf-8")
        spec = {"name": "对照", "auxiliary_sources": "provided_only",
                "beats": [{**self.beat, "caption": {"transcript_srt_path": str(srt)}}]}
        plan = plan_script(self.settings, "说明不同图片的用途", spec)
        result = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(result["caption_overlap_review"], {"peak_segments": 2, "total_overlap_us": 2000000,
                         "windows": [{"start_us": 2000000, "end_us": 4000000}]})
        self.assertEqual(caption_overlap_review([])["peak_segments"], 0)

    def test_script_search_acquire_place_and_actual_caption_reveals(self):
        # Isolated provider fixture exercises the official-library branch without touching the user's catalog.
        video = self.settings.jianying_stock_root / "fixture.mp4"
        shutil.copy(ROOT / "test_assets/compat_test_video_alt.mp4", video)
        sid, = index_broll_shots(self.settings, [{"source": str(video), "start_ms": 0, "end_ms": 7000,
                                                  "description": "测试传送带"}])["shot_ids"]
        spec = {"name": "脚本回归", "width": 360, "height": 640, "beats": [
            {**self.beat, "text": "今天正常发货。"},
            {**self.beat, "source": str(ROOT / "test_assets/compat_test_video_alt.mp4"),
             "text": "先扫码，再封箱。", "stock": {"query": "测试传送带",
             "layout": {"kind": "stacked", "main": "bottom"}}}]}
        plan = plan_script(self.settings, "让观众看清动作", spec)
        self.assertEqual(plan["scenes"][1]["candidates"][0]["shot_id"], sid)
        sheet = Path(plan["script_table_path"]).read_text(encoding="utf-8")
        self.assertIn("6.00–12.00s", sheet)
        self.assertFalse(self.settings.draft_root.exists())
        pending = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(pending["status"], "stock_selection_required")
        result = execute_script(self.settings, plan["script_path"], {"2": sid}, None, False, openfilm_project=True)
        self.assertEqual(result["preview_call"]["tool"], "look_openfilm")
        self.assertTrue(Path(result["preview_call"]["arguments"]["project_path"]).is_dir())
        self.assertNotIn("render_call", result)
        self.assertEqual(result["status"], "placed")
        self.assertEqual(result["readback"][0]["target_range_us"], {"start": 6_000_000, "duration": 6_000_000})
        normal, first, last = result["caption_readback"]
        self.assertFalse(normal["entrances"])
        self.assertEqual(first["entrances"], ["渐显"])
        self.assertEqual(last["entrances"], ["渐显"])
        self.assertEqual(first["sizes"], last["sizes"])
        self.assertNotEqual(first["position"], last["position"])
        self.assertIn("KFTypeRotation", last["transform_keyframes"])
        self.assertGreater(last["target_range_us"]["start"], first["target_range_us"]["start"])
        self.assertEqual(sum(first["target_range_us"].values()), sum(last["target_range_us"].values()))

    def test_known_face_and_manual_exclusion_move_the_completed_group(self):
        # Face covers the exact reference subtitle baseline in an otherwise empty test frame.
        spec = {"name": "避让", "width": 360, "height": 640, "beats": [{
            **self.beat, "text": "先核对客户货号，再清点包裹数量。",
            "caption": {"avoid": [[0, .62, 1, .82]], "presentation": "plain"},
        }]}
        plan = plan_script(self.settings, "保留脸与手的区域", spec)
        with patch("jianying_ai_mcp.caption_faces._sample", return_value=[(.5,(640,360),[(.4,.63,.6,.77)])]):
            result = execute_script(self.settings, plan["script_path"], {}, None, False)
        report = result["caption_safety"]
        self.assertEqual((report["groups_with_faces"], report["moved_groups"], report["review"]), (1,1,[]))
        rows = result["caption_readback"]
        self.assertEqual(len(rows), 2)
        self.assertNotEqual(rows[0]["position"]["y"], rows[1]["position"]["y"])
        self.assertEqual(rows[0]["position"]["x"], rows[1]["position"]["x"])
        for row in rows:
            pos = row["position"]
            _, t, _, b = _text_box({"style":{"size":row["sizes"][0]}, "text":row["text"],
                                    "clip":{"transform_x":pos["x"],"transform_y":pos["y"]}}, 360, 640)
            self.assertTrue(b <= .62*640+1e-4 or t >= .82*640-1e-4)

    def test_ordinary_captions_share_one_position_when_the_face_moves_within_a_shot(self):
        spec = {"name": "同镜字幕落位", "width": 360, "height": 640, "beats": [{
            **self.beat, "caption": {"cues": [{"at": 0, "text": "今天正常发货。"},
                                             {"at": 3, "text": "明天见。"}]},
        }]}
        plan = plan_script(self.settings, "保持字幕位置", spec)
        samples = [(i / 8, (640, 360), [(0.4, 0.63, 0.6, 0.77)] if i > 6 else []) for i in range(1, 9)]
        with patch("jianying_ai_mcp.caption_faces._sample", return_value=samples):
            result = execute_script(self.settings, plan["script_path"], {}, None, False)
        first, last = result["caption_readback"]
        self.assertEqual(first["position"], last["position"])
        self.assertEqual(result["caption_safety"]["moved_groups"], 1)
        self.assertEqual(result["caption_safety"]["review"], [])
        for row in (first, last):
            _, top, _, bottom = _text_box({"style": {"size": row["sizes"][0]}, "text": row["text"],
                                           "clip": {"transform_y": row["position"]["y"]}}, 360, 640)
            self.assertTrue(bottom <= .602 * 640 + 1e-4 or top >= .798 * 640 - 1e-4)

    def test_two_full_screen_files_share_caption_baseline_even_with_conflicting_anchors(self):
        alternate = str(ROOT / "test_assets/compat_test_video_alt.mp4")
        spec = {"name": "全屏口播放稳字幕", "width": 360, "height": 640, "auxiliary_sources": "provided_only",
                "beats": [{**self.beat, "text": "今天正常发货。", "caption": {"zone": "top"}},
                          {**self.beat, "source": alternate, "text": "明天继续整理。", "caption": {"zone": "bottom"}}]}
        plan = plan_script(self.settings, "保持同一场景的普通字幕位置", spec)
        with patch("jianying_ai_mcp.caption_faces._sample", return_value=[(.5, (640, 360), [])]):
            result = execute_script(self.settings, plan["script_path"], {}, None, False)
        first, last = result["caption_readback"]
        self.assertEqual(first["position"], last["position"])

    def test_card_collision_can_sequence_tall_subtitles_without_losing_cues(self):
        tracks = [{"type": "video", "name": "主画面", "segments": [{"start": 0, "duration": 3_000_000}]},
                  {"type": "video", "name": "论点动画", "segments": [{"start": 0, "duration": 3_000_000,
                      "_point_overlay": True, "panel_rect": [0, 0, 360, 504]}]}]
        items = [{"text": text, "start": index * 1_000_000, "duration": (3 - index) * 1_000_000,
                  "style": {"size": 12}, "clip": {"transform_x": 0, "transform_y": y}, "_adaptive_caption": True,
                  "_caption_animation_group": 0, "_caption_cue_end": (index + 1) * 1_000_000, "_caption_base_y": -.76}
                 for index, (text, y) in enumerate(zip(("核对交付标准", "比对两份样稿", "安排最终验收"), (.0, -.26, -.52)))]
        with patch("jianying_ai_mcp.caption_faces._screen_faces", return_value=([(0, 300, 360, 640)], True)):
            report = protect_captions(items, tracks, 360, 640)
        self.assertIn("caption_sequence", [issue["code"] for issue in report["review"]])
        self.assertNotIn("no_safe_space", [issue["code"] for issue in report["review"]])
        self.assertEqual([item["duration"] for item in items], [1_000_000] * 3)
        self.assertTrue(all(_text_box(item, 360, 640)[1] >= 504 for item in items))

    def test_short_stock_scene_is_suggested_and_placed_at_a_slower_speed(self):
        video = self.settings.jianying_stock_root / "short.mp4"
        shutil.copy(ROOT / "test_assets/compat_test_video_alt.mp4", video)
        sid, = index_broll_shots(self.settings, [{"source": str(video), "start_ms": 1000, "end_ms": 6000,
                                                "description": "检验扫码入库"}])["shot_ids"]
        spec = {"name": "短镜适配", "width": 360, "height": 640, "beats": [
            {**self.beat, "captions": False, "stock": {"query": "扫码入库", "layout": {"kind": "stacked"}}},
        ]}
        plan = plan_script(self.settings, "核对短镜头播放长度", spec)
        hit, = plan["scenes"][0]["candidates"]
        self.assertEqual((hit["shot_id"], hit["timing_fit"]), (sid, "slow_down"))
        self.assertAlmostEqual(hit["suggested_speed"], 5 / 6, places=5)
        result = execute_script(self.settings, plan["script_path"], {"1": sid}, None, False, openfilm_project=True)
        self.assertEqual(result["status"], "placed")
        shot, = result["readback"]
        self.assertEqual(shot["target_range_us"]["duration"], 6000000)
        self.assertEqual(shot["track_source_range_us"]["duration"], 5000000)
        self.assertAlmostEqual(shot["speed"], 5 / 6)
        self.assertEqual(shot["volume"], 0)
        project = Path(result["openfilm_project_path"])
        self.assertIn('speed="0.833', (project / "film.html").read_text("utf8"))

    def test_empty_stock_requires_recorded_fallback_and_ordinary_timed_lines_stay_single(self):
        scene = {**self.beat, "stock":{"query":"没有这种动作"}, "caption":{
            "cues":[{"at":0,"text":"今天正常发货。"},{"at":3,"text":"明天见。"}]}}
        with patch("jianying_ai_mcp.video_script.search_web_stock",
                   return_value={"status": "listed", "candidates": []}):
            plan = plan_script(self.settings, "保留实拍", {"name":"空库","beats":[scene]})
        self.assertEqual(plan["scenes"][0]["candidates"], [])
        self.assertEqual(plan["stock_calls"], [])
        result = execute_script(self.settings, plan["script_path"], {"1":"keep_camera"}, None, False)
        self.assertEqual(result["stock_decisions"][0]["status"], "kept_camera")
        self.assertEqual(result["readback"], [])
        self.assertTrue(all(not r["entrances"] for r in result["caption_readback"]))
        self.assertEqual(result["caption_readback"][0]["target_range_us"]["duration"], 3_000_000)

    def test_stock_auth_opens_once_and_is_not_a_skip_reason(self):
        spec = {"name": "先授权再选材", "beats": [
            {**self.beat, "stock": {"query": "仓库扫码"}},
            {**self.beat, "source": str(ROOT / "test_assets/compat_test_video_alt.mp4"),
             "accents": [{"query": "圆形对勾", "at": 2, "rect": [.66, .10, .25, .15]}]},
        ]}
        with patch("jianying_ai_mcp.video_script.search_web_stock", return_value={"status": "authorization_required"}), patch(
            "jianying_ai_mcp.video_script.open_stock_login", return_value={"status": "login_window_opened"},
        ) as login:
            plan = plan_script(self.settings, "按脚本获取素材", spec, open_login_if_needed=True)
            login.assert_called_once_with()
            explicit = plan_script(self.settings, "只做后台检查", spec)
            self.assertEqual(explicit["next_tool"], "authorize_jianying_web_stock")
            login.assert_called_once_with()
        self.assertEqual(plan["authorization"]["retry_tool"], "plan_video_script")
        skipped = execute_script(self.settings, plan["script_path"], {"1": "keep_camera", "2.1": "keep_camera"}, None, False)
        self.assertEqual(skipped["status"], "authorization_required")
        self.assertFalse(self.settings.draft_root.exists())

    def test_full_library_review_checks_each_type_and_waits_for_asset_use(self):
        spec = {"name": "五类取材", "beats": [self.beat], "library_queries": {"gif": "动态箭头", "music": "轻快钢琴"}}
        with patch("jianying_ai_mcp.video_script.search_web_stock", return_value={
            "status": "listed", "candidates": [{"candidate_id": "fixture"}],
        }) as search:
            plan = plan_script(self.settings, "制作口播", spec, check_library=True, open_login_if_needed=True)
        self.assertEqual(set(plan["library_review"]["assets"]), {"video", "sticker", "gif", "sound", "music"})
        self.assertEqual([(call.kwargs.get("asset_type", "video"), call.kwargs["query"]) for call in search.call_args_list], [
            ("music", "轻快钢琴"), ("video", ""), ("sticker", ""), ("gif", "动态箭头"), ("sound", "提示音"),
        ])
        outcome = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(outcome["status"], "library_selection_required")
        self.assertFalse(self.settings.draft_root.exists())

        with patch("jianying_ai_mcp.video_script.search_web_stock", return_value={"status": "authorization_required"}) as search, patch(
            "jianying_ai_mcp.video_script.open_stock_login", return_value={"status": "login_window_opened"},
        ) as login:
            plan = plan_script(self.settings, "首次授权", spec, check_library=True, open_login_if_needed=True)
        login.assert_called_once_with()
        search.assert_called_once()
        self.assertEqual(plan["library_review"]["assets"]["music"]["status"], "authorization_required")
        self.assertEqual(plan["library_review"]["assets"]["video"]["status"], "waiting_for_authorization")
        self.assertEqual(execute_script(self.settings, plan["script_path"], {}, None, False)["status"], "authorization_required")

    def test_only_authored_stock_scenes_search_and_reasons_alone_keep_the_camera(self):
        video = self.settings.jianying_stock_root / "fixture.mp4"
        shutil.copy(ROOT / "test_assets/compat_test_video_alt.mp4", video)
        sid, = index_broll_shots(self.settings, [{"source": str(video), "start_ms": 0, "end_ms": 7000,
                                                  "description": "纸箱封口"}])["shot_ids"]
        spec = {"name": "默认检索", "beats": [
            {**self.beat, "text": "现在给纸箱封口。"},
            {**self.beat, "source": str(ROOT / "test_assets/compat_test_video_alt.mp4"),
             "text": "现在给纸箱封口。", "stock": {"query": "纸箱封口"}}]}
        with patch("jianying_ai_mcp.video_script.search_web_stock") as web:
            plan = plan_script(self.settings, "检验默认选材", spec)
        web.assert_not_called()
        self.assertEqual(plan["stock_review"]["local_searches"], 1)
        self.assertEqual(plan["stock_review"]["scenes_to_select"], [2])
        self.assertIsNone(plan["scenes"][0]["query"])
        self.assertEqual(plan["scenes"][1]["candidates"][0]["shot_id"], sid)
        pending = execute_script(self.settings, plan["script_path"], {"2": "keep_camera"}, None, False)
        self.assertEqual(pending["pending"][0]["status"], "stock_skip_reason_required")
        self.assertFalse(self.settings.draft_root.exists())
        kept = execute_script(self.settings, plan["script_path"], {}, None, True,
                              stock_skip_reasons={"2": "画面没有拍到胶带贴合的细节"})
        self.assertEqual(kept["status"], "validated")
        self.assertEqual(kept["stock_decisions"][0]["reason"], "画面没有拍到胶带贴合的细节")
        result = execute_script(self.settings, plan["script_path"], {"2": sid}, None, False)
        self.assertEqual(result["status"], "placed")
        self.assertEqual(result["readback"][0]["shot_id"], sid)
        self.assertEqual(result["readback"][0]["layout"]["kind"], "stacked")
        self.assertEqual(result["readback"][0]["volume"], 0)

    def test_missing_local_match_searches_the_web_and_groups_fallback_previews(self):
        scene = {**self.beat, "stock": {"query": "仓库扫码", "layout": {"kind": "full"}}}
        spec = {"name": "主动查询", "beats": [scene, {**scene, "source": str(ROOT / "test_assets/compat_test_video_alt.mp4")}]}
        with patch("jianying_ai_mcp.video_script.search_web_stock", side_effect=[
            {"status": "stock_search_error"},
            {"status": "listed", "candidates": [{"candidate_id": "favorite", "display_seconds": 8}]},
            {"status": "listed", "candidates": [{"candidate_id": "short", "display_seconds": 3}]},
        ]) as web:
            plan = plan_script(self.settings, "检查真实动作", spec)
        self.assertEqual([(call.kwargs["query"], call.kwargs["collection"]) for call in web.call_args_list],
                         [("仓库扫码", "keyword"), ("", "favorites"), ("", "recommended")])
        pending = execute_script(self.settings, plan["script_path"], {}, None, False)
        for scene in pending["pending"]:
            self.assertEqual(scene["web_stock"]["status"], "stock_search_error")
            self.assertEqual(scene["web_stock"]["candidates"], [])
            self.assertEqual(scene["web_stock"]["collections"]["recommended"]["candidates"], [])
        favorites = [scene["web_stock"]["collections"]["favorites"]["candidates"] for scene in pending["pending"]]
        self.assertEqual([item["candidate_id"] for group in favorites for item in group], ["favorite"])

    def test_two_shot_ids_from_one_stock_video_cannot_fill_two_scenes(self):
        video = self.settings.jianying_stock_root / "same.mp4"
        shutil.copy(ROOT / "test_assets/compat_test_video_alt.mp4", video)
        first, second = index_broll_shots(self.settings, [
            {"source": str(video), "start_ms": at, "end_ms": at + 6000, "description": "仓库扫码"}
            for at in (0, 500)
        ])["shot_ids"]
        beat = {**self.beat, "captions": False, "stock": {"query": "仓库扫码", "layout": {"kind": "full"}}}
        second_beat = {**beat, "source": str(ROOT / "test_assets/compat_test_video_alt.mp4")}
        with patch("jianying_ai_mcp.video_script.search_web_stock", return_value={"status": "listed", "candidates": []}):
            plan = plan_script(self.settings, "素材只出现一次", {"name": "去重", "beats": [beat, second_beat]})
        self.assertTrue(plan["scenes"][0]["candidates"])
        self.assertEqual(plan["scenes"][1]["candidates"], [])
        result = execute_script(self.settings, plan["script_path"], {"1": first, "2": second}, None, True)
        self.assertEqual(result["status"], "stock_selection_required")
        self.assertEqual(result["pending"][0]["status"], "duplicate_stock_source")
        alternative = self.settings.jianying_stock_root / "other.mp4"
        shutil.copy(ROOT / "test_assets/compat_test_video.mp4", alternative)
        index_broll_shots(self.settings, [{"source": str(alternative), "start_ms": 0, "end_ms": 6500,
                                           "description": "仓库扫码"}])
        plan = plan_script(self.settings, "每镜有一条不同的候选", {"name": "分配备选", "beats": [beat, second_beat]})
        choices = [scene["candidates"][0]["source"] for scene in plan["scenes"]]
        self.assertEqual(set(choices), {str(video), str(alternative)})

    def test_continuous_camera_suggests_a_sticker_at_a_warning(self):
        spec = {"name": "提示动效", "beats": [{**self.beat, "text": "这个风险要注意。"}]}
        with patch("jianying_ai_mcp.video_script.search_web_stock", return_value={"status": "listed", "candidates": [
            {"candidate_id": "exclamation", "display_seconds": None}]}) as web:
            result = plan_script(self.settings, "先提示重要风险", spec)
        web.assert_called_once_with(self.settings, query="感叹号", collection="keyword", asset_type="sticker")
        suggestion = result["motion_suggestion"]
        self.assertEqual(suggestion["web_stock"]["candidates"][0]["candidate_id"], "exclamation")
        self.assertEqual(suggestion["offset"], 0)

    def test_copied_script_omits_detached_series_audio_before_resolving_its_source(self):
        missing = self.settings.work_root / "production" / "series" / "job-copied" / "action-sample.wav"
        beat = {**self.beat, "text": "选择适合的颜色", "sound_cues": [
            {"at": 1., "source": str(missing), "purpose": "动作声 sample", "duration": .3}]}
        spec = {"name": "撤下色板", "width": 360, "height": 640, "beats": [beat], "auxiliary_sources": "provided_only"}
        plan = plan_script(self.settings, "只保留口播", spec)
        result = execute_script(self.settings, plan["script_path"], {}, None, True)
        self.assertTrue(result["success"], result.get("status"))
        self.assertTrue(any("撤下自动配套的动作声 sample" in w for w in result["warnings"]))
        self.assertNotIn(missing.name, Path(result["timeline_path"]).read_text(encoding="utf8"))

    def test_short_motion_layers_with_position_and_does_not_split_the_camera(self):
        source = self.settings.jianying_stock_root / "marker.mov"
        icon = Image.new("RGBA", (96, 96))
        ImageDraw.Draw(icon).polygon([(22, 45), (55, 45), (55, 30), (76, 48), (55, 66), (55, 52), (22, 52)], fill="gold")
        image = self.root / "marker.png"
        icon.save(image)
        run_ffmpeg(self.settings, ["-loop", "1", "-i", str(image), "-t", "3.5", "-c:v", "qtrle", "-pix_fmt", "argb", str(source)])
        shot, = index_broll_shots(self.settings, [{"source": str(source), "start_ms": 500, "end_ms": 3000,
                                                  "description": "手绘箭头指向目标"}])["shot_ids"]
        spec = {"name": "叠加动效", "width": 360, "height": 640, "beats": [{**self.beat,
            "text": "这里是看订单的入口。", "sound_cues": [
                {"at": 2, "name": "tick", "volume": .22, "purpose": "标记出现"}
            ], "accents": [
                {"query": "手绘箭头", "at": 2, "rect": [.60, .10, .30, .20]}
            ]}]}
        plan = plan_script(self.settings, "标记入口", spec)
        marker, = plan["scenes"][0]["accents"]
        self.assertEqual((marker["scene"], marker["candidates"][0]["shot_id"]), ("1.1", shot))
        result = execute_script(self.settings, plan["script_path"], {"1.1": shot}, None, False, openfilm_project=True)
        self.assertEqual(result["status"], "placed")
        entry, = result["readback"]
        self.assertEqual(entry["track"], "素材动效")
        self.assertEqual(entry["target_range_us"], {"start": 2_000_000, "duration": 1_500_000})
        self.assertEqual(entry["track_source_range_us"]["start"], 500_000)
        self.assertEqual(entry["volume"], 0)
        self.assertEqual(entry["compositing"], "alpha")
        self.assertGreater(entry["transform"]["x"], .4)
        self.assertGreater(entry["transform"]["y"], .5)
        self.assertLess(entry["scale"]["x"], 1)
        self.assertIn("openfilm_project_path", result)
        self.assertIn("本镜 +2s 音效 标记出现", Path(plan["script_table_path"]).read_text(encoding="utf-8"))
        content = json.loads((Path(result["draft_path"]) / "draft_content.json").read_text(encoding="utf-8"))
        sound, = next(track for track in content["tracks"] if track["name"].startswith("音效"))["segments"]
        self.assertEqual((sound["target_timerange"]["start"], sound["volume"]), (2_000_000, .22))

    def test_stock_inset_checks_actual_alpha_and_writes_explicit_native_screen_mode(self):
        icon = Image.new("RGB", (96, 96), "black")
        ImageDraw.Draw(icon).ellipse((26, 26, 69, 69), fill="white")
        image = self.root / "light.png"
        icon.save(image)
        source = self.settings.jianying_stock_root / "light.mp4"
        run_ffmpeg(self.settings, ["-loop", "1", "-i", str(image), "-t", "2.5", "-c:v", "libx264",
                                  "-pix_fmt", "yuv420p", str(source)])
        shot, = index_broll_shots(self.settings, [{"source": str(source), "start_ms": 0, "end_ms": 2000,
                                                  "description": "黑底亮点"}])["shot_ids"]
        layout = {"kind": "inset", "rect": [.62, .1, .25, .2]}
        placement = {"shot_id": shot, "at": 2, "duration": 1.5, "layout": layout}
        spec = {"name": "滤色实测", "width": 360, "height": 640, "beats": [self.beat]}
        with self.assertRaisesRegex(ProductionError, "black_screen_candidate"):
            place_broll_shots(self.settings, spec, [placement], dry_run=True)
        result = place_broll_shots(self.settings, spec, [{**placement, "layout": {**layout, "blend": "screen"}}],
                                   dry_run=False, openfilm_project=True)
        self.assertEqual(result["status"], "placed")
        self.assertEqual(result["readback"][0]["mix_mode"], "滤色")
        film = Path(result["openfilm_project_path"]) / "film.html"
        self.assertIn("mix-blend-mode:screen", film.read_text(encoding="utf-8"))

    def test_repeated_or_decorative_stock_cannot_fill_scene_splits(self):
        file = self.settings.jianying_stock_root / "footage.mp4"
        shutil.copyfile(self.camera, file)
        base = {"source": str(file), "start_ms": 0, "end_ms": 7000, "description": "现场工作镜头"}
        first, other = index_broll_shots(self.settings, [base, {**base, "start_ms": 1000}])["shot_ids"]
        layout = {"kind": "stacked", "main": "bottom"}
        placement = {"shot_id": first, "at": 0, "duration": 4, "layout": layout}
        options = {"fps": 30, "total_frames": 240, "width": 360, "height": 640}
        with self.assertRaisesRegex(ProductionError, "库存源已用于另一处"):
            plan_broll(self.settings, [placement, {**placement, "shot_id": other, "at": 4}], **options)
        index_broll_shots(self.settings, [{**base, "description": "深色涂鸦背景"}])
        with self.assertRaisesRegex(ProductionError, "图形或模板背景"):
            plan_broll(self.settings, [placement], **options)

    def test_script_records_semantic_choice_before_render(self):
        statement = "今天上午，我们检查了发货清单。"
        self.assertTrue(all(len(group) == 1 for group in semantic_caption_runs(statement, 14)))
        self.assertEqual(semantic_caption_runs("需求表里写清对象、预算、交期。", 14), [["需求表里写清对象、预算、交期。"]])
        steps = "先确认清单上每一个商品对应的库存货号，再检查纸箱里每种商品实际装入的件数。"
        groups = semantic_caption_runs(steps, 14)
        self.assertEqual([len(g) for g in groups], [2])
        plan = plan_script(self.settings, "排版", {"name":"分句","beats":[
            {**self.beat,"text":statement}, {**self.beat,"text":steps}]})
        a,b = plan["scenes"]
        self.assertEqual(len(a["caption_cues"]), 1)
        self.assertEqual(a["caption_cues"][0]["text"].splitlines(), ["今天上午", "我们检查了发货清单"])
        self.assertEqual(b["caption"], "单句")
        self.assertEqual([row["text"] for row in b["caption_cues"]], [
            "先确认清单上每一个商品对应的库存货号", "再检查纸箱里每种商品实际装入的件数"])
        self.assertTrue(all("group_at" not in row for row in b["caption_cues"]))

    def test_editorial_pause_rejoins_asr_cut_inside_word_and_uses_real_clock(self):
        left, right = "今天要核对验收标准", "准备交付需求表"
        text = left + right
        # The ASR closed one cue between 验 and 收 and timestamps each character.
        words = [{"text": ch, "start_ms": 300 + 140*i, "end_ms": 430 + 140*i} for i, ch in enumerate(text)]
        middle = text.index("收")
        parts = [words[:middle], words[middle:]]
        report = self.settings.work_root / "video_analyses/source/analysis.json"
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"local_video_path": self.camera, "transcript": [
            {"text": "".join(w["text"] for w in part), "start_ms": part[0]["start_ms"],
             "end_ms": part[-1]["end_ms"], "words": part} for part in parts]}), encoding="utf-8")
        spec = {"name": "词内切点", "auxiliary_sources": "provided_only", "caption_max_chars": 10,
                "beats": [{**self.beat, "text": left + "，" + right}]}
        plan = plan_script(self.settings, "按中文逗号断行", spec)
        cues = plan["scenes"][0]["caption_cues"]
        self.assertEqual([c["text"] for c in cues], [left, right])
        self.assertEqual(cues[1]["at"], round(words[len(left)]["start_ms"] * .03) / 30)
        placed = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual([c["text"] for c in placed["caption_readback"]], [left, right])
        self.assertEqual(placed["caption_readback"][1]["target_range_us"]["start"], round(cues[1]["at"] * 1e6))

    def test_unpunctuated_single_character_asr_keeps_an_unresolved_phrase_whole(self):
        from jianying_ai_mcp.storyboard import spoken_caption_rows
        text = "供应链管理系统验收成果展示"
        words = [{"text": c, "start_ms": i*100, "end_ms": (i+1)*100} for i,c in enumerate(text)]
        rows, sync = spoken_caption_rows([{"text": text, "start_ms": 0, "end_ms": 100*len(text), "words": words}],
            "", None, source_start=0, source_end=2, offset=0, fps=30, max_chars=8, punctuation="spaced",
            highlights=[], duck=False, mode="stack")
        self.assertEqual([r["text"] for r in rows], [text])
        self.assertIn("phrasing_review", sync["issues"])

    def test_physical_width_triggers_timed_stack_before_native_wrap(self):
        words = [{"text": t, "start_ms": a, "end_ms": b} for t, a, b in
                 [("我们这次", 200, 1000), ("重点核对", 1000, 2200), ("供应链管理系统", 2200, 3900)]]
        raw = "".join(w["text"] for w in words)
        report = self.settings.work_root / "video_analyses/source/analysis.json"
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"local_video_path": self.camera, "transcript": [
            {"text": raw, "start_ms": 200, "end_ms": 3900, "words": words}]}), encoding="utf-8")
        srt = self.root / "校对.srt"
        srt.write_text(f"1\n00:00:00,200 --> 00:00:03,900\n{raw}\n", encoding="utf-8")
        spec = {"name": "按实宽分行", "width": 360, "height": 640, "caption_size": 12,
                "caption_max_chars": 24, "auxiliary_sources": "provided_only",
                "beats": [{**self.beat, "caption": {"transcript_srt_path": str(srt)}, "highlights": ["供应链管理系统"]}]}
        plan = plan_script(self.settings, "保留完整词和真实入点", spec)
        planned, = plan["scenes"][0]["caption_wrap_review"]
        self.assertEqual(planned["status"], "timed_stack")
        result = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(result["status"], "placed")
        first, second = result["caption_readback"]
        self.assertEqual([first["text"], second["text"]], ["我们这次重点核对", "供应链管理系统"])
        self.assertGreater(first["position"]["y"], second["position"]["y"])
        self.assertEqual(first["target_range_us"], {"start": 200000, "duration": 3700000})
        self.assertEqual(second["target_range_us"]["start"], 2200000)
        self.assertEqual(second["entrances"], ["渐显"])
        self.assertFalse(any(r["line_layout"]["native_auto_wrap"] for r in (first, second)))

        spec["multi_captions"] = False
        disabled = plan_script(self.settings, "保留普通字幕", spec)["scenes"][0]
        self.assertEqual(disabled["caption_wrap_review"][0]["status"], "explicit_lines")
        self.assertEqual(len(disabled["caption_cues"]), 1)

    def test_existing_native_auto_wrap_is_visible_in_draft_inspection(self):
        from jianying_ai_mcp.draft_ops import analyze_reference_draft, build_manifest
        text = "我们这次重点核对供应链管理系统"
        spec = {"draft": {"name": "原生自动换行", "width": 360, "height": 640},
                "tracks": [{"type": "text", "name": "字幕", "segments": [
                    {"text": text, "start": 0, "duration": 2300000,
                     "style": {"size": 12, "max_line_width": .9, "auto_wrapping": True}}]}]}
        build_manifest(self.settings, spec, dry_run=False)
        result = analyze_reference_draft(self.settings, "原生自动换行", include_text=True, include_edit_details=True)
        segment = next(t for t in result["profile"]["tracks"] if t["type"] == "text")["segments"][0]
        layout = segment["line_layout"]
        self.assertEqual(layout["authored_lines"], [text])
        self.assertEqual(layout["estimated_line_count"], 2)
        self.assertTrue(layout["native_wrap_risk"])
        self.assertEqual(len(layout["estimated_first_breaks"]), 1)

    def test_short_parallel_sentences_use_three_source_onsets_even_across_asr_cues(self):
        from jianying_ai_mcp.storyboard import spoken_caption_rows
        phrases = ("看交付。", "看预算。", "看权限。")
        self.assertEqual(semantic_caption_runs("".join(phrases), 14), [list(phrases)])
        source = [{"text": phrase, "start_ms": 1000*i, "end_ms": 1000*i + 900} for i, phrase in enumerate(phrases)]
        rows, _ = spoken_caption_rows(source, None, None, source_start=0, source_end=3, offset=0, fps=30,
                                      max_chars=14, punctuation="spaced", highlights=[], duck=False, mode="stack")
        self.assertEqual([row["start_frame"] for row in rows], [0, 30, 60])
        self.assertEqual([row.get("caption_group") for row in rows], [0, 0, 0])

    def test_script_suggests_variety_by_argument_group_and_respects_long_hold(self):
        items = [{"title": t, "at": n} for t,n in zip(("范围","样稿","源文件"), (1, 7, 13))]
        card = {"items": items, "until": 18}
        beat = {**self.beat, "end": 22, "point_overlay": card}
        plan = plan_script(self.settings, "各组按本段原话编排", {"name": "编排", "auxiliary_sources": "provided_only",
            "beats": [beat, {**self.beat, "text": "今天上午，我们收到了样稿。"},
                      {**beat, "point_overlay": {**card, "style": "note"}},
                      {**self.beat, "text": "有人看交付，有人看价格，有人看质量。"}]})
        first, ordinary, following, parallel = plan["scenes"]
        self.assertEqual(first["point_overlay_until"], 18)
        self.assertNotIn("point_editing", ordinary)
        self.assertEqual(following["point_editing"]["consider"], "多字幕分点")
        self.assertEqual(following["point_editing"]["planned"], "透明分点卡")
        self.assertEqual(parallel["point_editing"]["relation"], "排比")

    def test_point_cards_hold_through_explanation_on_the_real_draft_tracks(self):
        source = self.root / "continuous.mp4"
        run_ffmpeg(self.settings, ["-f", "lavfi", "-i", "color=c=gray:s=240x320:r=12:d=21",
                                   "-c:v", "libx264", "-pix_fmt", "yuv420p", str(source)])
        beat = {**self.beat, "source": str(source), "end": 21, "point_overlay": {"until": 18, "items": [
            {"title": "适用对象", "at": 1}, {"title": "预算范围", "at": 7}, {"title": "交付时间", "at": 13}]},
            "caption": {"cues": [{"at": 0, "text": "先核对需求"}, {"at": 12, "text": "约定好交付时间"},
                                 {"at": 18, "text": "下面看个案例"}]}}
        plan = plan_script(self.settings, "保留已有要点供对照", {"name": "长时间分点", "auxiliary_sources": "provided_only",
                           "width": 360, "height": 640, "fps": 12, "beats": [beat]})
        result = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(result["status"], "placed")
        draft = json.loads((Path(result["draft_path"]) / "draft_content.json").read_text(encoding="utf-8"))
        holds = {m["id"] for m in draft["materials"]["videos"] if m["path"].endswith("-hold.png")}
        spans = [s["target_timerange"] for track in draft["tracks"] for s in track["segments"] if s["material_id"] in holds]
        self.assertEqual(len(spans), 3)
        self.assertTrue(all(r["start"] + r["duration"] == 18_000_000 for r in spans))
        self.assertGreater(max(r["duration"] for r in spans), 16_000_000)
        self.assertEqual([r["target_range_us"]["start"] for r in result["caption_readback"]], [0, 12_000_000, 18_000_000])

    def test_script_reports_a_fully_occupied_caption_area_without_publishing(self):
        plan = plan_script(self.settings, "避让操作画面", {"name":"需调整","beats":[{
            **self.beat, "text":"查看完整画面。", "caption":{"avoid":[[0,0,1,1]]}}]})
        result = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(result["status"], "caption_layout_required")
        self.assertFalse((self.settings.draft_root/"需调整").exists())

    def test_reference_style_points_stay_on_one_camera_with_fixed_tilt_and_fade(self):
        spec = {"name": "实拍错位分点", "width": 360, "height": 640, "beats": [{
            **self.beat, "text": "我们都懂工具，懂构图，懂色彩搭配。",
            "caption": {"mode": "stack", "presentation": "staggered", "keywords": ["色彩"], "cues": [
                {"at": 0, "text": "我们都懂工具"}, {"at": 1.6, "text": "懂构图"}, {"at": 2.53, "text": "懂色彩搭配"}
            ]},
        }]}
        plan = plan_script(self.settings, "连续口播分点", spec)
        result = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(result["status"], "placed")
        rows = result["caption_readback"]
        self.assertEqual([r["rotation"] for r in rows], [0, -7, 6])
        self.assertEqual([r["yellow_terms"] for r in rows], [[], [], ["色彩"]])
        self.assertEqual([r["entrances"] for r in rows], [["渐显"]] * 3)
        self.assertEqual({tuple(r["sizes"]) for r in rows}, {(12,)})
        self.assertTrue(all(r["contrast_effects"] == ["outline"] for r in rows))
        self.assertEqual({sum(r["target_range_us"].values()) for r in rows}, {6_000_000})
        data = json.loads((Path(result["draft_path"]) / "draft_content.json").read_text("utf-8"))
        video_tracks = [t for t in data["tracks"] if t["type"] == "video"]
        self.assertEqual([(t["name"], len(t["segments"])) for t in video_tracks], [("主画面", 1)])

    def test_reviewed_srt_short_parallel_points_and_native_speaker_effect(self):
        from jianying_ai_mcp.portrait_beauty import SMOOTH_ID
        settings = replace(self.settings, draft_root=self.root / "Projects/com.lveditor.draft")
        effect = self.root / "Cache/effect" / SMOOTH_ID / "fixture"
        effect.mkdir(parents=True)
        for config in ("config.json", "algorithmConfig.json"):
            (effect / config).write_text("{}", encoding="utf-8")
        subtitles = self.root / "口播.srt"
        texts = ["如何让设计师", "懂美术", "懂需求", "懂用户"]
        stamps = ["00:00:00,000", "00:00:01,100", "00:00:01,900", "00:00:02,700", "00:00:03,700"]
        subtitles.write_text("\n\n".join(f"{i+1}\n{stamps[i]} --> {stamps[i+1]}\n{text}"
                                           for i, text in enumerate(texts)), encoding="utf-8")
        spec = {"name": "口播分项", "width": 360, "height": 640, "auxiliary_sources": "provided_only",
                "beats": [{**self.beat, "scene_preset": "story_push", "caption": {"transcript_srt_path": str(subtitles)}},
                          {**self.beat, "kind": "media", "source": str(ROOT / "test_assets/compat_test_video_alt.mp4")}]}
        plan = plan_script(settings, "引句后分三项", spec)
        self.assertEqual(plan["scenes"][0]["scene_preset"], "story_push")
        result = execute_script(settings, plan["script_path"], {}, None, False, openfilm_project=True)
        self.assertTrue(Path(result["openfilm_project_path"]).is_dir())
        self.assertEqual(result["status"], "placed", result)
        rows = result["caption_readback"]
        self.assertEqual([row["text"] for row in rows], texts)
        self.assertEqual([row["yellow_terms"] for row in rows], [[], ["美术"], ["需求"], ["用户"]])
        self.assertNotIn("transform_keyframes", rows[0])
        self.assertEqual([row["target_range_us"]["start"] for row in rows], [0, 1100000, 1900000, 2700000])
        for row in rows[1:]:
            self.assertEqual(sum(row["target_range_us"].values()), 3700000)
            self.assertEqual(set(row["transform_keyframes"]), {"KFTypeScaleX", "KFTypeScaleY", "KFTypeRotation"})
        data = json.loads((Path(result["draft_path"]) / "draft_content.json").read_text("utf-8"))
        camera, media = next(t["segments"] for t in data["tracks"] if t["name"] == "主画面")
        zoom = next(k for k in camera["common_keyframes"] if k["property_type"] == "KFTypeScaleX")
        self.assertEqual([k["values"][0] for k in zoom["keyframe_list"]], [1.04, 1.2])
        native, = [e for e in data["materials"]["effects"] if e.get("resource_id") == SMOOTH_ID]
        self.assertEqual((native["name"], native["value"]), ("磨皮", .20))
        self.assertIn(native["id"], camera["extra_material_refs"])
        self.assertNotIn(native["id"], media["extra_material_refs"])
        self.assertEqual(result["beauty_review"]["status"], "attached")

    def test_reference_window_and_circle_presets(self):
        from jianying_ai_mcp.storyboard import _caption_options, prepare_ending, compile_episode
        local = {"with": {"media": {"source": self.camera}}}
        for beat in ({"layout": local}, {"stock": {"query": "客户确认设计稿的聊天界面"}}):
            raw = {**self.beat, "scene_preset": "message_window", **beat}
            expanded, = prepare_ending({"beats": [raw]})["beats"]
            window = (expanded.get("stock") or expanded)["layout"]
            self.assertEqual(window["kind"], "scene_window")
            self.assertFalse(expanded["portrait_focus"])
            self.assertGreater(window["rect"][1], .55)
            original = [[0, .1, .3, .18]]
            auto = _caption_options(dict(expanded, caption={"avoid": original}), {}, None)
            self.assertEqual(auto["avoid"], [original[0], [.14, .59, .14+.72, .59+.23]])
            self.assertEqual(len(original), 1)
            self.assertFalse(_caption_options(dict(expanded, caption={"zone": "top"}), {}, None)["avoid"])
            explicit, = prepare_ending({"beats": [dict(raw, portrait_focus={"x": .30})]})["beats"]
            self.assertEqual(explicit["portrait_focus"]["x"], .30)
            self.assertEqual((explicit.get("stock") or explicit)["layout"]["rect"][1], .10)
            window["rect"] = [.4, .6]
            with self.assertRaisesRegex(ProductionError, "message_window.rect"):
                _caption_options(expanded, {}, None)
        result = compile_episode(self.settings, {"name": "转折", "width": 360, "height": 640, "beats": [
            {**self.beat, "scene_preset": "pivot_circle", "beauty": False}]}, include_manifest=True)
        clips = [s for t in result["manifest"]["tracks"] if t["type"] == "video" for s in t["segments"]]
        self.assertEqual(len(clips), 2)
        self.assertLess(abs(clips[1]["duration"] - 1530000), 34000)
        self.assertTrue(all(not s.get("beauty") for s in clips))
        stock = self.settings.jianying_stock_root / "chat-window.mp4"
        shutil.copy(ROOT / "test_assets/compat_test_video_alt.mp4", stock)
        shot_id, = index_broll_shots(self.settings, [{"source": str(stock), "start_ms": 0, "end_ms": 7000,
                                                      "description": "客户确认稿件"}])["shot_ids"]
        plan = plan_script(self.settings, "展示确认消息", {"name": "库存画窗", "width": 360, "height": 640,
            "beats": [{**self.beat, "scene_preset": "message_window", "stock": {"query": "客户确认稿件"},
                       "captions": False, "portrait_focus": False}]})
        placed = execute_script(self.settings, plan["script_path"], {"1": shot_id}, None, False)
        self.assertEqual(placed["status"], "placed", placed)
        self.assertEqual(placed["readback"][0]["layout"]["kind"], "scene_window")

    def test_two_line_break_prefers_shorter_top_and_indents_the_visible_left_edge(self):
        from jianying_ai_mcp.caption_placement import _caption_widths, fixed_caption_slots
        from jianying_ai_mcp.caption_text import two_caption_lines
        from jianying_ai_mcp.caption_wrap import fit_caption_rows
        sentence = "核对预算，看样稿，再确认交付日"
        self.assertEqual(two_caption_lines(sentence, 9), ("核对预算，", "看样稿，再确认交付日"))
        fitted, _ = fit_caption_rows([{"start_frame": 0, "end_frame": 90, "text": sentence}],
                                     width=360, height=640, size=12, serif=False)
        self.assertEqual(fitted[0]["text"].splitlines(), ["核对预算，", "看样稿，再确认交付日"])
        lines = ("核对预算", "再确认交付日期")
        widths = _caption_widths(lines, 30, False)
        slots = fixed_caption_slots(lines, "stack", 360, 640, 12, -.6, False, slanted=True)
        left = [(1+x)*180-w/2 for (x, y), w in zip(slots, widths)]
        self.assertAlmostEqual(left[1] - left[0], .55 * 30, places=3)
        self.assertLess(slots[1][1], slots[0][1])

    def test_motion_caption_layouts_keep_cues_and_write_transform_keyframes(self):
        variants = [("fan", [-8, 0, 8], [.92, 1.035, 1], 210_000),
                    ("stairs", [-4, 0, 4], [.95, 1.025, 1], 180_000),
                    ("contrast", [0, 0], [.96, 1, 1], 190_000),
                    ("pyramid", [0, -3, 3], [.94, 1.055, 1], 230_000),
                    ("zigzag", [-6, 6, -5], [.91, 1.045, 1], 220_000),
                    ("wings", [0, -14, 13], [.92, 1.035, 1], 200_000),
                    ("diagonal", [-10, 9], [.94, 1.025, 1], 190_000),
                    ("slant_stack", [-2, 0, 2], [.96, 1.02, 1], 180_000),
                    ("rise_stack", [0, -11, 9], [.98, 1.01, 1], 200_000)]
        for presentation, angles, scales, settled in variants:
            with self.subTest(presentation=presentation):
                titles = ["构图", "配色", "节奏"][:len(angles)]
                plan = plan_script(self.settings, "三个短项依原声逐项出现", {
                    "name": presentation, "width": 360, "height": 640, "auxiliary_sources": "provided_only",
                    "beats": [{**self.beat, "caption": {"mode": "stack", "presentation": presentation,
                        "cues": [{"at": 0.4 + i, "text": text} for i, text in enumerate(titles)],
                    }}],
                })
                result = execute_script(self.settings, plan["script_path"], {}, None, False, openfilm_project=True)
                self.assertEqual(result["status"], "placed")
                rows = result["caption_readback"]
                self.assertEqual([row["text"] for row in rows], titles)
                expected = [[title] if i == len(titles) - 1 or (presentation in ("wings", "rise_stack") and i > 0) else []
                            for i, title in enumerate(titles)]
                self.assertEqual([row["yellow_terms"] for row in rows], expected)
                self.assertEqual([row["target_range_us"]["start"] for row in rows],
                                 [400_000, 1_400_000, 2_400_000][:len(angles)])
                self.assertEqual({sum(row["target_range_us"].values()) for row in rows}, {6_000_000})
                self.assertEqual([row["rotation"] for row in rows], angles)
                xs = [row["position"]["x"] for row in rows]
                ys = [row["position"]["y"] for row in rows]
                if presentation == "rise_stack":
                    self.assertTrue(xs[1] < xs[0] < xs[2])
                    self.assertTrue(ys[0] < ys[1] < ys[2])
                elif presentation == "fan":
                    self.assertTrue(xs[0] < xs[1] < xs[2])
                    self.assertGreater(ys[1], max(ys[0], ys[2]))
                elif presentation in ("stairs", "slant_stack"):
                    self.assertTrue(xs[0] < xs[1] < xs[2])
                    self.assertTrue(ys[0] > ys[1] > ys[2])
                elif presentation == "contrast":
                    self.assertLess(xs[0], xs[1])
                    self.assertAlmostEqual(ys[0], ys[1])
                elif presentation == "wings":
                    self.assertTrue(xs[1] < xs[0] < xs[2] and ys[0] < ys[1] < ys[2])
                elif presentation == "diagonal":
                    self.assertTrue(xs[0] < xs[1] and ys[0] > ys[1])
                elif presentation == "pyramid":
                    self.assertTrue(xs[1] < xs[0] < xs[2])
                    self.assertTrue(ys[0] > ys[1] == ys[2])
                else:
                    self.assertTrue(xs[0] < xs[1] > xs[2] and ys[0] > ys[1] > ys[2])
                for row, angle in zip(rows, angles, strict=True):
                    transform = row["transform_keyframes"]
                    self.assertEqual([point["value"] for point in transform["KFTypeScaleX"]], scales)
                    self.assertEqual(transform["KFTypeScaleY"], transform["KFTypeScaleX"])
                    self.assertEqual(transform["KFTypeRotation"][-1], {"time_us": settled, "value": angle})
                    self.assertEqual(row["entrances"], ["向上滑动" if presentation == "rise_stack" else "渐显"])
                project = Path(result["openfilm_project_path"])
                pages = [page.read_text(encoding="utf-8") for page in (project / "scenes").glob("*.html")]
                self.assertEqual(sum("@keyframes jianying-caption-transform" in page for page in pages), len(angles))
                if presentation == "rise_stack":
                    self.assertEqual(sum("translate:0 .72em" in page for page in pages), len(angles))

    def test_similar_layouts_need_two_distinct_visible_shots_between_them(self):
        from jianying_ai_mcp.storyboard import compile_episode

        scene = str(ROOT / "test_assets/compat_test_video_alt.mp4")
        shared = {"with": {"media": {"source": scene}}}
        stacked = {**self.beat, "end": 1, "portrait_focus": False,
                   "layout": {"kind": "stacked", **shared}}
        framed = {**self.beat, "start": 3, "end": 4, "portrait_focus": False,
                  "layout": {"kind": "interview_box", **shared}}
        white_edge = {**framed, "portrait_focus": True, "layout": {"kind": "scene_window", **shared}}
        full = {**self.beat, "start": 1, "end": 2}
        cutaway = {**self.beat, "kind": "media", "source": scene, "start": 2, "end": 3}
        spec = {"name": "构图间隔", "width": 360, "height": 640, "min_scene_seconds": 0}
        window = {**white_edge, "portrait_focus": False}
        for beats in ([stacked, framed], [stacked, full, framed], [stacked, full, white_edge], [stacked, full, window]):
            with self.subTest(beats=len(beats)):
                result = plan_script(self.settings, "按原话顺序安排构图", {**spec, "beats": beats})
                self.assertEqual(result["status"], "layout_spacing_required")
        continuous = {**full, "start": 2, "end": 3}
        with self.assertRaisesRegex(ProductionError, "至少要隔两个"):
            compile_episode(self.settings, {**spec, "beats": [stacked, full, continuous, framed]})
        other_take = {**full, "source": scene, "start": 4, "end": 5}
        repeated_layout = {**spec, "beats": [stacked, full, other_take, framed]}
        result = plan_script(self.settings, "全屏换录次仍是同种构图", repeated_layout)
        self.assertEqual(result["composition_review"]["violations"][0]["intervening_runs"], 1)
        with self.assertRaisesRegex(ProductionError, "实有 1 段"):
            compile_episode(self.settings, repeated_layout)
        for middle in ([full, cutaway], [full, cutaway, other_take]):
            padded = {**spec, "beats": [stacked, *middle, framed]}
            result = plan_script(self.settings, "独立静音素材不能凑间隔", padded)
            issue, = result["composition_review"]["violations"]
            self.assertEqual(issue["intervening_runs"], 1)
            self.assertEqual(issue["excluded_runs"][0]["first_scene"], 3)
            with self.assertRaisesRegex(ProductionError, "无口播素材"):
                compile_episode(self.settings, padded)
        valid = {**spec, "beats": [stacked, full, continuous, framed],
                 "broll": [{"source": scene, "at": 2, "duration": 1, "layout": {"kind": "full"}}]}
        self.assertEqual(len(plan_script(self.settings, "按原话顺序安排构图", valid)["scenes"]), 4)
        self.assertEqual(compile_episode(self.settings, valid)["shot_count"], 4)

    def test_cue_outside_a_cut_at_an_exact_boundary_is_reported_before_export(self):
        subtitles = self.root / "source.srt"
        subtitles.write_text("1\n00:00:00,000 --> 00:00:01,000\n什么时候该养人？\n\n"
                             "2\n00:00:01,100 --> 00:00:03,000\n对很多卖家来说，\n\n"
                             "3\n00:00:03,250 --> 00:00:05,000\n现金流会舒服很多。\n", encoding="utf-8")
        beat = {**self.beat, "start": 1.1, "end": 3,
                "text": "什么时候该养人？对很多卖家来说，现金流会舒服很多。",
                "caption": {"transcript_srt_path": str(subtitles)}}
        spec = {"name": "不丢问句", "auxiliary_sources": "provided_only", "beats": [beat]}
        plan = plan_script(self.settings, "完整问答", spec)
        cuts = plan["dialogue_cut_review"]["cuts"]
        self.assertEqual([(r["edge"], r["suggested_cut_ms"]) for r in cuts], [("start", 0), ("end", 5000)])
        with patch("jianying_ai_mcp.video_script.publish_episode") as publish:
            result = execute_script(self.settings, plan["script_path"], {}, None, False, export_mp4=True)
            self.assertEqual(result["status"], "dialogue_cut_required")
            publish.assert_not_called()
        complete = plan_script(self.settings, "完整问答", {**spec, "beats": [{**beat, "start": 0, "end": 5}]})
        self.assertEqual(complete["dialogue_cut_review"]["cuts"], [])

    def test_rough_cut_reads_source_cues_and_defers_appearance_music_and_stock(self):
        srt = self.root / "rough.srt"
        srt.write_text("1\n00:00:00,100 --> 00:00:00,900\n我重新录一遍。\n\n"
                       "2\n00:00:01,100 --> 00:00:01,350\n嗯。\n\n"
                       "3\n00:00:03,000 --> 00:00:04,600\n先核对预算。\n", encoding="utf-8")
        beat = {**self.beat, "end": 5, "caption": {"transcript_srt_path": str(srt)},
                "stock": {"query": "对照预算表"}}
        spec = {"name": "先听口播", "require_summary": True, "beats": [beat], "beauty": .3}
        with patch("jianying_ai_mcp.video_script.speaker_beauty") as beauty, patch(
            "jianying_ai_mcp.video_script.audio_library_plan") as music, patch(
            "jianying_ai_mcp.video_script.search_web_stock") as search:
            plan = plan_script(self.settings, "整理试说", spec, rough_cut_only=True, check_library=True)
            beauty.assert_not_called()
            music.assert_not_called()
            search.assert_not_called()
        review = plan["dialogue_cut_review"]
        self.assertEqual([(r["kind"], r["start_ms"], r["end_ms"]) for r in review["cleanup_candidates"]],
                         [("retake_marker", 100, 900), ("filler", 1100, 1350), ("pause", 1350, 3000)])
        self.assertEqual(len(review["boundaries"][0]["source_cues"]), 3)
        self.assertEqual(plan["missing_source_timing"], [])
        kept = plan_script(self.settings, "保留完整结论", {**spec, "beats": [{**beat, "start": 2.8}]}, rough_cut_only=True)
        self.assertEqual(kept["dialogue_cut_review"]["cleanup_candidates"], [])

    def test_retake_between_two_reads_blocks_packaging_and_preserves_word_timed_pauses(self):
        report = self.settings.work_root / "video_analyses/source/analysis.json"
        report.parent.mkdir(parents=True)
        cues = [
            {"start_ms": 0, "end_ms": 3300, "text": "先确认预算。",
             "words": [{"text": "先确认", "start_ms": 0, "end_ms": 800}, {"text": "预算。", "start_ms": 2400, "end_ms": 3300}]},
            {"start_ms": 3400, "end_ms": 3900, "text": "再来一遍。"},
            {"start_ms": 4200, "end_ms": 5600, "text": "先确认预算。"}]
        report.write_text(json.dumps({"local_video_path": self.camera, "transcript": cues}), encoding="utf-8")
        spec = {"name": "保留一次结论", "beats": [{**self.beat, "stock": {"query": "预算表"}}]}
        with patch("jianying_ai_mcp.video_script.search_web_stock") as search:
            result = plan_script(self.settings, "去掉重录", spec, check_library=True)
            self.assertEqual(result["status"], "dialogue_cleanup_required")
            self.assertEqual(execute_script(self.settings, result["script_path"], {}, None, False)["status"],
                             "dialogue_cleanup_required")
            search.assert_not_called()
        pause, marker = result["dialogue_cut_review"]["cleanup_candidates"]
        self.assertEqual((pause["start_ms"], pause["end_ms"]), (800, 2400))
        self.assertEqual(marker["repeated_line"], "先确认预算。")
        kept = {**self.beat, "start": 4.0, "end": 5.9}
        final = plan_script(self.settings, "只留一遍", {**spec, "beats": [kept]}, rough_cut_only=True)
        self.assertEqual(final["dialogue_cut_review"]["cleanup_candidates"], [])

    def test_complete_sentences_need_breath_at_a_new_topic_before_export(self):
        left = self.root / "left.srt"
        right = self.root / "right.srt"
        left.write_text("1\n00:00:00,400 --> 00:00:02,000\n这样就选好了。\n", encoding="utf-8")
        right.write_text("1\n00:00:01,000 --> 00:00:03,300\n第二，先试稿。\n", encoding="utf-8")
        before = {**self.beat, "end": 2.0, "caption": {"transcript_srt_path": str(left)}}
        after = {**self.beat, "source": str(ROOT / "test_assets/compat_test_video_alt.mp4"),
                 "start": 1.0, "end": 3.5, "caption": {"transcript_srt_path": str(right)}}
        spec = {"name": "换题留气口", "min_scene_seconds": 0, "auxiliary_sources": "provided_only",
                "beats": [before, after]}
        plan = plan_script(self.settings, "按原声换题", spec)
        review = plan["dialogue_cut_review"]
        self.assertEqual(review["cuts"], [])
        join, = review["joins"]
        self.assertEqual((join["status"], join["gap_ms"]), ("needs_pause", 0))
        self.assertIn("需补原声气口", Path(plan["script_table_path"]).read_text(encoding="utf-8"))
        self.assertGreater(join["check_previous_until_ms"], 2000)
        self.assertLess(join["check_next_from_ms"], 1000)
        staged = {**spec, "auxiliary_sources": "allowed", "publication": {"title": "选稿"},
                  "beats": [before, {**after, "stock": {"query": "审稿"}}]}
        with patch("jianying_ai_mcp.video_script.speaker_beauty") as beauty, patch(
            "jianying_ai_mcp.video_script.search_web_stock") as search:
            stalled = plan_script(self.settings, "先保留问答气口", staged, check_library=True)
            self.assertEqual(stalled["status"], "dialogue_pause_required")
            self.assertEqual(stalled["stage"], "rough_cut")
            beauty.assert_not_called()
            search.assert_not_called()
        with patch("jianying_ai_mcp.video_script.publish_episode") as publish:
            result = execute_script(self.settings, plan["script_path"], {}, None, False, export_mp4=True)
            self.assertEqual(result["status"], "dialogue_pause_required")
            self.assertIsNone(result["draft_path"])
            publish.assert_not_called()
        revised = {**spec, "beats": [{**before, "end": 2.22}, {**after, "start": .76}]}
        review = plan_script(self.settings, "接回两边原声", revised)["dialogue_cut_review"]
        self.assertFalse(review["needs_pause"])
        self.assertEqual(review["joins"][0]["gap_ms"], 460)

    def test_same_take_preserves_a_natural_breath_and_continuous_picture_edits(self):
        from jianying_ai_mcp.storyboard import review_dialogue_cuts
        words = [{"start_ms": 0, "end_ms": 1000, "text": "看一下产品，"},
                 {"start_ms": 1400, "end_ms": 2400, "text": "确认一下尺寸。"}]
        sources = {str(Path(self.camera).resolve()): words}

        def review(left_end, right_start):
            beats = [{**self.beat, "end": left_end}, {**self.beat, "start": right_start, "end": 2.6}]
            return review_dialogue_cuts(beats, sources, 30)

        join, = review(1, 1.4)["joins"]
        self.assertEqual((join["status"], join["target_ms"]), ("needs_pause", 400))
        self.assertLessEqual(join["check_previous_until_ms"], join["check_next_from_ms"])
        for picture_cut in (.5, 1.2):
            with self.subTest(picture_cut=picture_cut):
                result = review(picture_cut, picture_cut)
                self.assertEqual(result["cuts"], [])
                self.assertEqual(result["joins"][0]["status"], "continuous_source")

    def test_narrated_card_counts_its_hold_after_speech_and_skips_muted_voice(self):
        from jianying_ai_mcp.storyboard import review_dialogue_cuts
        other = str(ROOT / "test_assets/compat_test_video_alt.mp4")
        sources = {self.camera: [{"start_ms": 0, "end_ms": 1000, "text": "先试稿。"}],
                   other: [{"start_ms": 0, "end_ms": 1000, "text": "接下来，看数据。"}]}
        voice = {"source": self.camera, "start": 0, "end": 1}
        card = {"kind": "graphic", "recipe": "list", "data": {}, "voice": voice}
        talk = {**self.beat, "source": other, "start": 0, "end": 1}
        def joins(first):
            return review_dialogue_cuts([first, talk], sources, 30)["joins"]
        self.assertEqual(joins(card)[0]["status"], "needs_pause")
        self.assertEqual(joins({**card, "seconds": 1.5})[0]["gap_ms"], 500)
        self.assertEqual(joins({**card, "voice": {**voice, "volume": 0}}), [])

    def test_formal_export_identifies_the_unverified_quote_when_the_cut_is_complete(self):
        srt = self.root / "source.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:06,000\n先确认需求。\n", encoding="utf-8")
        beat = {**self.beat, "text": "先敲定预算。", "caption": {"transcript_srt_path": str(srt)}}
        spec = {"name": "核对逐字稿", "auxiliary_sources": "provided_only", "beats": [beat]}
        plan = plan_script(self.settings, "按原声发布", spec)
        with patch("jianying_ai_mcp.video_script.publish_episode") as publish:
            result = execute_script(self.settings, plan["script_path"], {}, None, False, export_mp4=True)
            publish.assert_not_called()
        self.assertEqual(result["status"], "dialogue_text_review_required")
        difference, = result["script_differences"]
        self.assertEqual(difference["scene"], 1)
        self.assertEqual(difference["script"], "先敲定预算。")
        self.assertIn("先确认需求", difference["retained"])

    def test_final_dialogue_with_only_an_estimated_script_requests_source_timing(self):
        spec = {"name": "取原片字幕", "auxiliary_sources": "provided_only", "beats": [{**self.beat, "text": "先确认需求。"}]}
        plan = plan_script(self.settings, "按原声发布", spec)
        with patch("jianying_ai_mcp.video_script.publish_episode") as publish:
            result = execute_script(self.settings, plan["script_path"], {}, None, False, export_mp4=True)
            publish.assert_not_called()
        self.assertEqual(result["status"], "caption_source_timing_required")
        self.assertEqual(result["missing_source_timing"][0]["source"], self.camera)
        self.assertEqual(plan["caption_sync_calls"][0]["arguments"]["source"], self.camera)

    def test_cropped_reviewed_srt_still_uses_the_surrounding_source_transcript(self):
        srt = self.root / "excerpt.srt"
        srt.write_text("1\n00:00:01,000 --> 00:00:03,000\n对卖家来说，\n", encoding="utf-8")
        report = self.settings.work_root / "video_analyses/source/analysis.json"
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"local_video_path": self.camera, "transcript": [
            {"start_ms": 1000, "end_ms": 3000, "text": "对卖家来说，"},
            {"start_ms": 3100, "end_ms": 4900, "text": "现金流舒服很多。"}]}), encoding="utf-8")
        beat = {**self.beat, "start": 1, "end": 3, "caption": {"transcript_srt_path": str(srt)}}
        plan = plan_script(self.settings, "保留整句话", {"name": "原片续句", "auxiliary_sources": "provided_only", "beats": [beat]})
        cut, = plan["dialogue_cut_review"]["cuts"]
        self.assertEqual((cut["reason"], cut["cue_text"], cut["suggested_cut_ms"]), ("unfinished_clause", "现金流舒服很多。", 4900))

    def test_reviewed_multiline_uses_real_onsets_and_flags_missing_clocks(self):
        srt = self.root / "reviewed.srt"
        srt.write_text("1\n00:00:00,000 --> 00:00:05,000\n先了解对方\n再确认需求。\n", encoding="utf-8")
        beat = {**self.beat, "caption": {"mode": "stack", "transcript_srt_path": str(srt)}}
        spec = {"name": "逐行核对", "auxiliary_sources": "provided_only", "beats": [beat]}
        missing = plan_script(self.settings, "原声逐行", spec)
        blocked = execute_script(self.settings, missing["script_path"], {}, None, False, export_mp4=True)
        self.assertEqual(blocked["status"], "caption_line_timing_required")
        # The edited copy differs from the ASR while the words around the second line still match.
        words = [{"text": "线", "start_ms": 0, "end_ms": 520}, {"text": "了解对方", "start_ms": 520, "end_ms": 1420},
                 {"text": "再确认需求", "start_ms": 2700, "end_ms": 5000}]
        report = self.settings.work_root / "video_analyses/source/analysis.json"
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"local_video_path": self.camera, "transcript": [
            {"start_ms": 0, "end_ms": 5000, "text": "线了解对方再确认需求", "words": words}]}), encoding="utf-8")
        plan = plan_script(self.settings, "原声逐行", spec)
        self.assertEqual([c["at"] for c in plan["scenes"][0]["caption_cues"]], [0, 2.7])
        result = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(result["caption_overlap_review"]["windows"], [{"start_us": 2700000, "end_us": 5000000}])

    def test_rounded_face_box_keeps_background_scene_and_speaker_on_distinct_tracks(self):
        background = self.root / "backdrop.png"
        Image.new("RGB", (360, 640), "#BBA583").save(background)
        scene = str(ROOT / "test_assets/compat_test_video_alt.mp4")
        spec = {"name": "圆角框", "width": 360, "height": 640, "auxiliary_sources": "provided_only",
                "beats": [{**self.beat, "end": 2, "beauty": False,
                           "layout": {"kind": "rounded_face_box", "background_image": background.name,
                                      "with": {"media": {"source": scene}}},
                           "caption": {"cues": [{"at": 0.4, "text": "先看样稿"}]}}]}
        plan = plan_script(self.settings, "用场景动画引出口播", spec, media_root=str(self.root))
        self.assertEqual(plan["scenes"][0]["layout"], "rounded_face_box")
        with patch("jianying_ai_mcp.production.face_panel_crop", return_value=(0, 0, 160, 160)):
            result = execute_script(self.settings, plan["script_path"], {}, None, False, openfilm_project=True)
        self.assertEqual(result["status"], "placed", result)
        resolved = result["resolved_split_layouts"][0]
        self.assertEqual(resolved["background_image"], str(background))
        self.assertEqual(resolved["face_framing"], "detected")
        self.assertEqual(resolved["face_crop"], [0, 0, 160, 160])
        draft = json.loads((Path(result["draft_path"]) / "draft_content.json").read_text(encoding="utf-8"))
        tracks = {track["name"]: track["segments"][0] for track in draft["tracks"] if track["type"] == "video"}
        materials = {item["id"]: Path(item["path"]) for item in draft["materials"]["videos"]}
        self.assertEqual(set(tracks), {"主画面", "分屏底板", "分屏上方画面"})
        self.assertEqual(tracks["主画面"]["volume"], 1)
        self.assertEqual(tracks["分屏上方画面"]["volume"], 0)
        matte = materials[tracks["分屏底板"]["material_id"]]
        face = materials[tracks["主画面"]["material_id"]]
        with Image.open(matte) as image:
            self.assertEqual(image.getpixel((12, 480)), (187, 165, 131))
        alpha = self.root / "alpha.png"
        run_ffmpeg(self.settings, ["-i", str(face), "-vf", "alphaextract", "-frames:v", "1", str(alpha)])
        with Image.open(alpha) as image:
            self.assertLess(image.getpixel((0, 0)), 10)
            self.assertGreater(image.getpixel((image.width // 2, image.height // 2)), 240)
        caption, = result["caption_readback"]
        self.assertLess((1 - caption["position"]["y"]) * 320, resolved["speaker_box"][1])

    def test_dialogue_subtitles_use_retained_word_times_instead_of_the_script(self):
        report = self.settings.work_root / "video_analyses/source/analysis.json"
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"local_video_path": self.camera, "transcript": [
            {"start_ms": 800, "end_ms": 3100, "text": "旧版本，正确版本。", "words": [
                {"start_ms": 800, "end_ms": 1700, "text": "旧版本，"},
                {"start_ms": 2600, "end_ms": 3100, "text": "正确版本。"},
            ]},
            {"start_ms": 4500, "end_ms": 5100, "text": "不要收13.5元。"},
            {"start_ms": 5650, "end_ms": 6300, "text": "出点截断的整句话。"},
        ]}, ensure_ascii=False), encoding="utf-8")
        spec = {"name": "原声时码回读", "auxiliary_sources": "provided_only", "beats": [
            {**self.beat, "source": str(ROOT / "test_assets/compat_test_video_alt.mp4"), "end": 4, "captions": False},
            {**self.beat, "start": 2, "text": "旧版本，要收135元。", "caption": {"cues": [
                {"at": 0, "text": "旧版本"}, {"at": 1, "text": "要收135元"},
            ]}},
        ]}
        plan = plan_script(self.settings, "按原声取字幕", spec)
        scene = plan["scenes"][1]
        self.assertEqual(scene["caption_cues"], [
            {"at": .6, "end": 1.1, "text": "正确版本"},
            {"at": 2.5, "end": 3.1, "text": "不要收13.5元"},
        ])
        result = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(result["status"], "placed")
        self.assertEqual(set(result["caption_sync_review"][0]["issues"]),
                         {"cut_crosses_cue", "manual_cues_differ", "script_text_differs"})
        readback = sorted((row["target_range_us"]["start"], row["text"]) for row in result["caption_readback"])
        self.assertEqual(readback, [(4_600_000, "正确版本"), (6_500_000, "不要收13.5元")])

    def test_one_minute_camera_script_requires_a_stock_split_before_publishing(self):
        beat = {**self.beat, "text": "保留现在的讲述。"}
        beat = {**beat, "repeat_reason": "以短测试素材反复取镜，覆盖一分钟场景分屏"}
        spec = {"name": "一分钟场景", "beats": [beat] * 10}
        self.assertEqual(review_stock_split(self.settings, spec)["status"], "optional")
        spec["require_scene_split"] = True
        plan = plan_script(self.settings, "检查场景分屏", spec)
        self.assertEqual(plan["stock_split_review"]["status"], "required")
        self.assertEqual(plan["next_tool"], "plan_video_script")
        result = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(result["status"], "stock_split_required")
        self.assertFalse(self.settings.draft_root.exists())
        limited = plan_script(self.settings, "用户限制全片来源", {**spec, "auxiliary_sources": "provided_only"})
        self.assertEqual(limited["stock_split_review"]["status"], "provided_only")
        layout = {"kind": "stacked", "main": "bottom"}
        personal, = index_broll_shots(self.settings, [{"source": self.camera, "start_ms": 0,
            "end_ms": 6500, "description": "自摄场景"}], source_pool="personal")["shot_ids"]
        placement = {"shot_id": personal, "at": 0, "duration": 6, "layout": layout}
        self.assertEqual(review_stock_split(self.settings, {**spec, "broll": [placement]})["status"], "required")
        self.assertEqual(review_stock_split(self.settings, {**spec, "beats": [{**beat, "stock": False}] * 10})["status"], "required")
        uploaded = str(ROOT / "test_assets/compat_test_video_alt.mp4")
        supplied = {**spec, "beats": [{**beat, "layout": {**layout, "with": {"media": {"source": uploaded}}}}, *([beat] * 9)]}
        with patch("jianying_ai_mcp.video_script.search_web_stock") as web:
            supplied_plan = plan_script(self.settings, "优先本期上传场景", supplied, open_login_if_needed=True)
        web.assert_not_called()
        self.assertEqual(supplied_plan["stock_split_review"], {"status": "selected", "source": "provided", "scenes": [1]})
        material = self.settings.jianying_stock_root / "split-fixture.mp4"
        shutil.copy(ROOT / "test_assets/compat_test_video_alt.mp4", material)
        shot, = index_broll_shots(self.settings, [{"source": str(material), "start_ms": 0,
            "end_ms": 6500, "description": "特定场景装箱动作"}])["shot_ids"]
        preselected = {**spec, "broll": [{**placement, "shot_id": shot}]}
        self.assertEqual(review_stock_split(self.settings, preselected)["status"], "selected")
        spec.update(width=360, height=640, beats=[
            {**beat, "stock": {"query": "特定场景装箱动作", "layout": layout}},
            *([{**beat, "repeat_reason": "在测试夹具中重复取镜以覆盖一分钟分屏门禁"}] * 9),
        ])
        ready = plan_script(self.settings, "检查真实分屏轨道", spec)
        self.assertEqual(ready["stock_split_review"]["scenes"], [1])
        published = execute_script(self.settings, ready["script_path"], {"1": shot}, None, False)
        self.assertEqual(published["status"], "placed")
        self.assertEqual(published["readback"][0]["target_range_us"]["duration"], 6_000_000)
        self.assertEqual(published["readback"][0]["layout"]["kind"], "stacked")

    def test_nearby_script_typo_uses_source_caption_timing(self):
        report = self.settings.work_root / "video_analyses/source/analysis.json"
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"local_video_path": self.camera, "transcript": [
            {"start_ms": 700, "end_ms": 3100, "text": "这个产品的提亮会影响制作成本。"},
        ]}, ensure_ascii=False), encoding="utf8")
        spec = {"name": "脚本校对", "auxiliary_sources": "provided_only", "beats": [
            {**self.beat, "text": "这个产品的体量会影响制作成本。"},
        ]}
        plan = plan_script(self.settings, "保留源时码", spec)
        self.assertEqual(plan["caption_sync_review"][0]["script_corrections"], [{"from": "提亮", "to": "体量"}])
        result = execute_script(self.settings, plan["script_path"], {}, None, False)
        row, = result["caption_readback"]
        self.assertIn("体量", row["text"])
        self.assertEqual(row["target_range_us"], {"start": 700000, "duration": 2400000})

    def test_reviewed_srt_groups_at_exact_source_cues_without_switching_the_whole_film(self):
        subtitle = self.root / "reviewed.srt"
        subtitle.write_text(
            "1\n00:00:00,500 --> 00:00:01,200\n懂构图\n\n"
            "2\n00:00:01,300 --> 00:00:02,200\n懂色彩搭配\n\n"
            "3\n00:00:03,100 --> 00:00:04,000\n工具已经\n准备好了\n",
            encoding="utf-8",
        )
        spec = {"name": "按校对时码分组", "auxiliary_sources": "provided_only", "caption_mode": "single",
                "beats": [{**self.beat, "caption": {"mode": "stack", "transcript_srt_path": str(subtitle)}}]}
        plan = plan_script(self.settings, "前两项并列，后一项单独陈述", spec)
        captions = plan["scenes"][0]["caption_cues"]
        self.assertEqual([(row["at"], row.get("group_at")) for row in captions],
                         [(0.5, 0.5), (1.3, 0.5), (3.1, None)])
        placed = execute_script(self.settings, plan["script_path"], {}, None, False)
        rows = placed["caption_readback"]
        self.assertEqual([row["target_range_us"]["start"] for row in rows], [500_000, 1_300_000, 3_100_000])
        self.assertTrue(all(row["entrances"] == ["渐显"] for row in rows[:2]))
        self.assertNotIn("渐显", rows[-1]["entrances"])
        self.assertEqual(rows[-1]["text"], "工具已经\n准备好了")

    def test_long_dialogue_wraps_at_source_words_or_on_the_existing_cue(self):
        report = self.settings.work_root / "video_analyses/source/analysis.json"
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"local_video_path": self.camera, "transcript": [
            {"start_ms": 400, "end_ms": 2800, "text": "项目交付规范需要覆盖每个关键验收环节", "words": [
                {"text": text, "start_ms": start, "end_ms": end} for text, start, end in [
                    ("项目交付规范", 400, 900), ("需要覆盖", 950, 1420),
                    ("每个关键", 1650, 2030), ("验收环节", 2050, 2800),
                ]
            ]},
            {"start_ms": 3300, "end_ms": 5500, "text": "已经核对3.5万元预算，也确认下周交付范围。"},
        ]}, ensure_ascii=False), encoding="utf-8")
        plan = plan_script(self.settings, "按句子结构落两行", {
            "name": "长句语义断行", "auxiliary_sources": "provided_only", "caption_max_chars": 12,
            "beats": [self.beat],
        })
        cues = plan["scenes"][0]["caption_cues"]
        left, right, whole = cues
        self.assertEqual([left["text"], right["text"]], ["项目交付规范需要覆盖", "每个关键验收环节"])
        self.assertEqual([left["group_at"], right["group_at"]], [.4, .4])
        self.assertEqual(right["at"], 50 / 30)
        self.assertEqual(whole, {"at": 3.3, "end": 5.5, "text": "已经核对3.5万元预算\n也确认下周交付范围"})

        placed = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(placed["status"], "placed")
        rows = placed["caption_readback"]
        self.assertEqual([row["text"] for row in rows], [cue["text"] for cue in cues])
        self.assertEqual(rows[1]["target_range_us"], {"start": 1666667, "duration": 1133333})
        self.assertEqual(rows[2]["target_range_us"], {"start": 3300000, "duration": 2200000})
        self.assertGreater(rows[0]["position"]["y"], rows[1]["position"]["y"])

    def test_long_dialogue_pages_stay_low_while_short_points_can_keep_three_rows(self):
        text = ("先核对本周交付范围，", "再确认页面修改时间，", "最后约定下一次回访安排。",
                "构图", "配色", "节奏")
        spec = {"name": "长句与短分点", "width": 360, "height": 640, "auxiliary_sources": "provided_only",
                "beats": [{**self.beat, "caption": {"mode": "stack", "presentation": "staggered",
                           "cues": [{"at": i, "text": phrase} for i, phrase in enumerate(text)]}}]}
        plan = plan_script(self.settings, "长对白两行，短知识点逐项出现", spec)
        self.assertEqual([c.get("group_at") for c in plan["scenes"][0]["caption_cues"]], [0, 0, None, 3, 3, 3])
        samples = [(.30, (640, 360), [(0, .68, 1, .95)]), (.85, (640, 360), [])]
        with patch("jianying_ai_mcp.caption_faces._sample", return_value=samples):
            result = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(result["status"], "placed")
        first, second, third, *points = result["caption_readback"]
        self.assertEqual(sum(first["target_range_us"].values()), 2_000_000)
        self.assertEqual(sum(second["target_range_us"].values()), 2_000_000)
        self.assertEqual(third["target_range_us"]["start"], 2_000_000)
        for row in (first, second, third):
            _, top, _, _ = _text_box({"style": {"size": row["sizes"][0]}, "text": row["text"],
                                     "clip": {"transform_y": row["position"]["y"]}}, 360, 640)
            self.assertGreaterEqual(top, .60 * 640 - 1e-5)
        self.assertEqual({sum(row["target_range_us"].values()) for row in points}, {6_000_000})

    def test_per_beat_words_reveal_at_source_words_and_keep_sentences_without_word_timing(self):
        report = self.settings.work_root / "video_analyses/source/analysis.json"
        report.parent.mkdir(parents=True)
        report.write_text(json.dumps({"local_video_path": self.camera, "transcript": [
            {"start_ms": 600, "end_ms": 2200, "text": "先核对货号", "words": [
                {"text": "先", "start_ms": 600, "end_ms": 830},
                {"text": "核对", "start_ms": 900, "end_ms": 1230},
                {"text": "货号", "start_ms": 1400, "end_ms": 2200},
            ]},
            {"start_ms": 3200, "end_ms": 4100, "text": "通知已经发出"},
        ]}, ensure_ascii=False), encoding="utf-8")
        plan = plan_script(self.settings, "强调本镜短句", {
            "name": "词级字幕", "auxiliary_sources": "provided_only",
            "beats": [{**self.beat, "caption": {"mode": "words"}}],
        })
        scene, = plan["scenes"]
        self.assertEqual(scene["caption_cues"][0]["word_reveals"], [
            {"at": .6, "text": "先"}, {"at": .9, "text": "先核对"}, {"at": 1.4, "text": "先核对货号"},
        ])
        self.assertIn("missing_word_timing", scene["caption_sync"]["issues"])
        result = execute_script(self.settings, plan["script_path"], {}, None, False)
        rows = result["caption_readback"]
        self.assertEqual([(r["text"], r["target_range_us"]["start"], r["target_range_us"]["duration"]) for r in rows],
                         [("先", 600_000, 300_000), ("先核对", 900_000, 500_000),
                          ("先核对货号", 1_400_000, 800_000), ("通知已经发出", 3_200_000, 900_000)])
        self.assertEqual(rows[0]["entrances"], ["渐显"])
        self.assertEqual(rows[1]["entrances"], [])

    def test_duplicate_ranges_block_publish_but_distinct_source_windows_are_allowed(self):
        first = {**self.beat, "end": 3, "captions": False}
        spec = {"name": "复用检查", "auxiliary_sources": "provided_only", "beats": [first, first]}
        plan = plan_script(self.settings, "校验重复选段", spec)
        self.assertEqual(plan["repeated_take_review"][0]["scene"], 2)
        self.assertEqual(execute_script(self.settings, plan["script_path"], {}, None, False)["status"],
                         "repeated_take_review_required")
        spec.update(beats=[first, {**first, "start": 3, "end": 6}])
        plan = plan_script(self.settings, "校验连续选段", spec)
        self.assertNotIn("repeated_take_review", plan)
        self.assertEqual(execute_script(self.settings, plan["script_path"], {}, None, False)["status"], "placed")

    def test_split_returns_with_a_full_frame_transition_and_short_lists_use_subtitles(self):
        alt = str(ROOT / "test_assets/compat_test_video_alt.mp4")
        short = {"items": [{"at": .1, "title": "选片"}, {"at": 1, "title": "确认"}]}
        spec = {"name": "切回全屏", "width": 360, "height": 640, "style_preset": "editorial",
                "auxiliary_sources": "provided_only", "beats": [
            {**self.beat, "end": 2, "captions": False,
             "layout": {"kind": "stacked", "with": {"media": {"source": alt}}}},
            {**self.beat, "start": 2, "point_overlay": short, "caption": {"mode": "blocks", "cues": [
                {"at": .1, "text": "先选镜头"}, {"at": 1, "text": "再确认入点"},
            ]}},
        ]}
        plan = plan_script(self.settings, "画面回到讲者", spec)
        self.assertNotIn("point_overlay", plan["scenes"][1])
        result = execute_script(self.settings, plan["script_path"], {}, None, False, openfilm_project=True)
        one, = result["split_return_transitions"]
        self.assertEqual(one["at"], 2)
        content = json.loads((Path(result["draft_path"]) / "draft_content.json").read_text("utf8"))
        track, = (t for t in content["tracks"] if t["name"].startswith("回全屏转场 "))
        segment, = track["segments"]
        self.assertEqual(segment["volume"], 0)
        self.assertTrue(any(row["entrances"] == ["渐显"] for row in result["caption_readback"]))

    def test_opaque_html_is_limited_to_the_ending_summary(self):
        graphic = {"kind": "graphic", "recipe": "headline", "seconds": 4, "data": {"title": "总结"}}
        spec = {"name": "画面限制", "beats": [self.beat, graphic]}
        with self.assertRaisesRegex(ProductionError, "全屏 HTML"):
            plan_script(self.settings, "检查正文", spec)
        split = {**self.beat, "layout": {"kind": "stacked", "with": {"graphic": graphic}}}
        with self.assertRaisesRegex(ProductionError, "point_overlay"):
            plan_script(self.settings, "检查上下屏", {**spec, "beats": [split]})
        with self.assertRaisesRegex(ProductionError, "片尾"):
            plan_script(self.settings, "检查片尾", {**spec, "beats": [{**graphic, "role": "summary"}, self.beat]})
        result = plan_script(self.settings, "片尾回顾", {**spec, "beats": [self.beat, {**graphic, "role": "summary"}]})
        self.assertEqual(result["scenes"][1]["picture"], "HTML 动画")

    def test_ending_reuses_last_talk_with_a_readable_hold_and_verifies_draft_tracks(self):
        last = {**self.beat, "start": 4, "end": 4.83, "role": "closer", "text": "评论区留外包"}
        spec = {"name": "带原声的片尾", "width": 360, "height": 640, "auxiliary_sources": "provided_only",
                "beats": [{**self.beat, "end": 4}, last], "require_summary": True}
        rejected = plan_script(self.settings, "补好片尾", spec)
        self.assertEqual(rejected["status"], "summary_invalid")
        self.assertIn("kind=graphic、role=summary", rejected["error"])
        planned = plan_script(self.settings, "补好片尾", {**spec, "ending": {
            "data": {"brand": "阿蓝", "slogan": "先定标准再发包", "cta": "评论区留外包"}, "voice": "last_talk"}})
        self.assertEqual(planned["summary_review"]["status"], "planned")
        self.assertEqual(planned["scenes"][-1]["duration"], 4)
        self.assertEqual(planned["scenes"][-1]["source_end"], 4.83)
        self.assertIn("先定标准再发包", Path(planned["script_table_path"]).read_text(encoding="utf-8"))
        with patch("jianying_ai_mcp.storyboard.render_motion", return_value={"mp4_path": self.camera}):
            published = execute_script(self.settings, planned["script_path"], {}, None, False)
        self.assertEqual(published["status"], "placed")
        review = published["summary_review"]
        self.assertEqual(review["status"], "placed")
        card, = review["cards"]
        self.assertEqual(card["target_range_us"], {"start": 4_000_000, "duration": 4_000_000})
        self.assertAlmostEqual(card["voice_target_range_us"]["duration"], 830_000, delta=5_000)
        caption, = published["caption_readback"]
        self.assertEqual(caption["text"], "评论区留外包")
        self.assertLess(caption["target_range_us"]["duration"], 900_000)

        path = Path(planned["script_path"])
        saved = json.loads(path.read_text(encoding="utf-8"))
        saved["beats"][-1] = {key: value for key, value in last.items() if key != "role"}
        del saved["require_summary"]
        path.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(execute_script(self.settings, str(path), {}, None, True)["status"], "summary_required")

    def test_old_closer_role_is_normalized_only_for_an_actual_end_card(self):
        spec = {"name": "旧片尾标签", "beats": [self.beat, {"kind": "graphic", "recipe": "end", "role": "closer",
                "data": {"brand": "阿蓝", "slogan": "按交付验收"}}]}
        result = plan_script(self.settings, "修正片尾标签", spec)
        saved = json.loads(Path(result["script_path"]).read_text(encoding="utf-8"))
        self.assertEqual(saved["beats"][-1]["role"], "summary")
        blocked = plan_script(self.settings, "查场景遮挡", {**spec, "broll": [{"at": 7, "duration": 1}]})
        self.assertEqual(blocked["status"], "summary_invalid")
        self.assertIn("补镜重叠", blocked["error"])

    def test_required_recap_is_placed_before_end_and_only_end_reuses_last_talk(self):
        spec = {"name": "两页片尾", "require_summary": True, "require_recap": True,
                "width": 360, "height": 640, "auxiliary_sources": "provided_only",
                "beats": [{**self.beat, "end": 4}, {**self.beat, "start": 4, "end": 5, "text": "评论区留外包"}],
                "ending": {"voice": "last_talk", "data": {"brand": "阿蓝", "slogan": "先定交付标准",
                                                          "preset": "signature", "tone": "dark"}}}
        rejected = plan_script(self.settings, "回顾全片再收束", spec)
        self.assertEqual(rejected["status"], "summary_required")
        spec["ending"]["recap"] = {"data": {"title": "全片回顾", "items": ["先写需求", "再做试稿"]}}
        plan = plan_script(self.settings, "回顾全片再收束", spec)
        self.assertEqual([row["recipe"] for row in plan["summary_review"]["cards"]], ["list", "end"])
        self.assertEqual(plan["scenes"][-2]["graphic_data"]["ending_palette"], {"preset": "signature", "tone": "dark"})
        with patch("jianying_ai_mcp.storyboard.render_motion", return_value={"mp4_path": self.camera}):
            result = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(result["summary_review"]["status"], "placed")
        recap, end = result["summary_review"]["cards"]
        order = result["narrative_order"]
        self.assertEqual([r["kind"] for r in order], ["talk", "graphic", "graphic"])
        self.assertIn("先写需求", order[-2]["picture"])
        self.assertIn("先定交付标准", order[-1]["picture"])
        self.assertEqual(order[-1]["dialogue"], "评论区留外包")
        self.assertTrue(all(r["start_s"] < card["review_at_s"] < r["end_s"]
                            for r, card in zip(order[-2:], (recap, end))))
        self.assertEqual(result["warning_review"]["pending_count"], len(result["warnings"]))
        self.assertNotIn("voice_target_range_us", recap)
        self.assertEqual(end["target_range_us"]["start"],
                         recap["target_range_us"]["start"] + recap["target_range_us"]["duration"])
        self.assertEqual(end["voice_target_range_us"], {"start": end["target_range_us"]["start"], "duration": 1_000_000})
        file = Path(plan["script_path"])
        saved = json.loads(file.read_text(encoding="utf-8"))
        saved.pop("require_recap")
        saved["beats"].pop(-2)
        file.write_text(json.dumps(saved, ensure_ascii=False), encoding="utf-8")
        self.assertEqual(execute_script(self.settings, str(file), {}, None, True)["status"], "summary_required")

    def test_point_overlay_auto_uses_stairs_or_grid_to_avoid_faces(self):
        for face, expected in [((0, 420, 54, 518), "stairs"), ((0, 32, 360, 403), "grid")]:
            mode, card_width, positions = _place_cards(3, 15, 125, 40, 360, 640, [face], "auto")
            self.assertEqual(mode, expected)
            l, t, r, b = face
            for x, y in positions:
                self.assertTrue(x >= r or y >= b or x + card_width <= l or y + 40 <= t)
            self.assertGreater(len({x for x, _ in positions}), 1)
        mode, _, _ = _place_cards(3, 15, 250, 40, 360, 640, [], "grid")
        self.assertEqual(mode, "stack")
        mode, card_width, _ = _place_cards(3, 15, 152.25, 40, 360, 640, [], "grid")
        self.assertEqual((mode, card_width), ("grid", 154))

    def test_point_cards_use_their_own_visible_intervals(self):
        points = [{"frame": i * 60} for i in range(3)]
        clip = {"duration": 6_000_000}
        early = [(0, 0, 360, 350), (0, 400, 360, 520)]
        with self.assertRaises(PointOverlaySpaceError):
            _place_cards(3, 15, 125, 40, 360, 640, early, "auto")
        def visible_faces(_clip, start, *_args, **_kwargs):
            return (early if start == 0 else []), True
        with patch("jianying_ai_mcp.point_overlay._screen_faces", side_effect=visible_faces):
            _, _, positions, _ = _fit_cards(points, clip, 360, 640, 30, 15, 125, 40, "auto")
        self.assertTrue(350 <= positions[0][1] <= 360)
        self.assertGreater(positions[-1][1], 400)

    def test_point_cards_try_narrow_width_and_keep_the_detected_face_clear(self):
        points = [{"frame": i * 60} for i in range(3)]
        clip = {"source": "fixture", "start": 0, "duration": 6_000_000,
                "source_start": 0, "source_duration": 6_000_000}
        with patch("jianying_ai_mcp.point_overlay._screen_faces", return_value=([(160, 0, 360, 640)], True)):
            _, width, positions, fit = _fit_cards(points, clip, 360, 640, 30, 15, 125, 40, "auto")
        self.assertTrue(fit["compact"])
        self.assertTrue(all(x + width <= 160 for x, _ in positions))
        with patch("jianying_ai_mcp.caption_faces._sample", return_value=[(.5, (640, 360), [(0, .07, 1, .62)])]):
            _, _, positions, fit = _fit_cards(points, clip, 360, 640, 30, 15, 125, 40, "auto")
        self.assertEqual(fit["face_padding"], [.05, .08])
        self.assertTrue(all(y >= .62 * 640 for _, y in positions))

    def test_legacy_single_setting_keeps_semantic_groups_until_explicit_opt_out(self):
        spec = {"name": "语义字幕", "caption_mode": "single", "width": 360, "height": 640,
                "auxiliary_sources": "provided_only", "beats": [{**self.beat, "caption": {"mode": "single", "cues": [
                    {"at": 0, "text": "先核对货号"}, {"at": 2, "text": "再确认地址"}, {"at": 4, "text": "今天正常发货。"},
                ]}}]}
        plan = plan_script(self.settings, "按语义显示字幕", spec)
        self.assertNotIn("caption_mode", json.loads(Path(plan["script_path"]).read_text(encoding="utf8")))
        self.assertIn("逐项淡入", plan["scenes"][0]["caption"])
        actual = execute_script(self.settings, plan["script_path"], {}, None, False)
        first, second, ordinary = actual["caption_readback"]
        self.assertEqual([row["entrances"] for row in (first, second, ordinary)], [["渐显"], ["渐显"], []])
        self.assertEqual([sum(row["target_range_us"].values()) for row in (first, second, ordinary)],
                         [4_000_000, 4_000_000, 6_000_000])
        opt_out = plan_script(self.settings, "用户要求禁用多字幕", {**spec, "name": "关闭多字幕", "multi_captions": False})
        self.assertEqual(opt_out["scenes"][0]["caption"], "单句")
        no_groups = execute_script(self.settings, opt_out["script_path"], {}, None, False)
        rows = no_groups["caption_readback"]
        self.assertEqual([sum(row["target_range_us"].values()) for row in rows], [2_000_000, 4_000_000, 6_000_000])

    def test_point_overlay_all_card_types_support_both_tones(self):
        items = [{"at": 0, "title": "第一条"}, {"at": 2, "title": "第二条"}, {"at": 4, "title": "第三条"}]
        defaults = {"steps": "ink", "checklist": "sage", "highlight": "linen", "evidence": "slate", "note": "clay"}
        for style, palette in defaults.items():
            for tone in ("light", "dark"):
                _, options = read_point_overlay({"style": style, "tone": tone, "items": items}, 180, 30)
                self.assertEqual(options, {"style": style, "palette": palette, "layout": "auto", "tone": tone, "marker": "auto"})
        self.assertEqual(read_point_overlay({"items": items}, 180, 30)[1]["style"], "highlight")
        self.assertEqual(read_point_overlay({"style": "steps", "marker": "none", "items": items}, 180, 30)[1]["marker"], "none")
        with self.assertRaisesRegex(ProductionError, "point_overlay.tone"):
            read_point_overlay({"tone": "invalid", "items": items}, 180, 30)

    def test_transparent_html_points_avoid_a_face_and_keep_reveal_and_hold_layers(self):
        spec = {"name": "透明分点", "width": 360, "height": 640, "auxiliary_sources": "provided_only", "beats": [
            {**self.beat, "caption": {"cues": [{"at": 0, "text": "几个重要的事项"}]}, "point_overlay": {
                "style": "checklist", "layout": "stairs", "palette": "slate", "tone": "light", "items": [
                {"at": 0, "title": "核对货号", "detail": "与订单确认"}, {"at": 2, "title": "清点件数"}, {"at": 4, "title": "确认地址"},
            ]}},
        ]}
        plan = plan_script(self.settings, "用全屏口播逐项说明", spec)
        self.assertIn("清点件数", Path(plan["script_table_path"]).read_text(encoding="utf-8"))
        self.assertEqual(plan["scenes"][0]["point_overlay_layout"], "stairs")
        self.assertEqual(plan["scenes"][0]["point_overlay_palette"], "slate")
        self.assertEqual(plan["scenes"][0]["point_overlay_tone"], "light")
        self.assertEqual([cue["text"] for cue in plan["scenes"][0]["caption_cues"]], ["几个重要的事项"])
        face = (0, 420, 360, 550)
        temporary_files = []

        def render(*args, **kwargs):
            value = run_openfilm_worker(*args, **kwargs)
            temporary_files.extend(path.name for path in kwargs["cwd"].iterdir() if path.suffix in {".png", ".pngstream"})
            return value

        with patch("jianying_ai_mcp.point_overlay._screen_faces", return_value=([face], True)), patch(
            "jianying_ai_mcp.point_overlay.run_openfilm_worker", side_effect=render,
        ):
            result = execute_script(self.settings, plan["script_path"], {}, None, False, openfilm_project=True)
        self.assertEqual(result["status"], "placed")
        self.assertCountEqual(temporary_files, [f"point-{i}{suffix}" for i in range(3) for suffix in ("-hold.png", ".pngstream")])
        self.assertEqual(result["point_overlay_review"][0]["layout"], "stairs")
        self.assertEqual(result["point_overlay_review"][0]["caption_policy"], "ordinary_captions")
        self.assertEqual(result["point_overlay_review"][0]["marker"], "symbol")
        caption, = result["caption_readback"]
        self.assertEqual(caption["text"], "几个重要的事项")
        self.assertEqual(caption["target_range_us"], {"start": 0, "duration": 6_000_000})
        _, top, _, _ = _text_box({"style": {"size": caption["sizes"][0]}, "text": caption["text"],
                                  "clip": {"transform_y": caption["position"]["y"]}}, 360, 640)
        self.assertGreaterEqual(top, .81 * 640 - 1e-5)
        self.assertGreaterEqual(top, max(r[3] for r in result["point_overlay_review"][0]["rects"]) * 640)
        data = json.loads((Path(result["draft_path"]) / "draft_content.json").read_text(encoding="utf-8"))
        videos = {track["name"]: track["segments"] for track in data["tracks"] if track["type"] == "video"}
        self.assertEqual(len(videos.pop("主画面")), 1)
        self.assertEqual(len(videos), 3)
        segments = sorted((s for lane in videos.values() for s in lane), key=lambda s: s["target_timerange"]["start"])
        materials = {m["id"]: Path(m["path"]) for m in data["materials"]["videos"]}
        entries = [row for row in segments if materials[row["material_id"]].suffix == ".mov"]
        holds = [row for row in segments if materials[row["material_id"]].suffix == ".png"]
        self.assertEqual([s["target_timerange"]["start"] for s in entries], [0, 2_000_000, 4_000_000])
        self.assertEqual(len(holds), 3)
        self.assertEqual(len({row["clip"]["transform"]["x"] for row in holds}), 3)
        for entry, row in zip(entries, holds, strict=True):
            timeline = entry["target_timerange"]
            self.assertEqual(timeline["start"] + timeline["duration"], row["target_timerange"]["start"])
            self.assertEqual(entry["clip"]["transform"], row["clip"]["transform"])
            media = materials[entry["material_id"]]
            info = parse_media_info(self.settings, str(media))["media_info"]
            self.assertEqual(overlay_compositing(self.settings, media, info), "alpha")
            with Image.open(materials[row["material_id"]]) as point:
                alpha = point.getchannel("A")
                self.assertEqual(alpha.getpixel((0, 0)), 0)
                r, g, b, _ = point.getpixel((point.width - 10, point.height // 2))
                self.assertTrue(210 < r < g < b)
                center_y = 320 * (1 - row["clip"]["transform"]["y"])
                self.assertLessEqual(center_y + point.height / 2, face[1])
        with patch("jianying_ai_mcp.point_overlay._screen_faces", return_value=([(0, 0, 360, 640)], True)):
            relaxed = execute_script(self.settings, plan["script_path"], {}, None, True)
        self.assertEqual(relaxed["status"], "validated")
        self.assertEqual(relaxed["point_overlay_review"][0]["face_policy"], "center")
        left, top, right, bottom = face_center((0, 0, 360, 640))
        for x1, y1, x2, y2 in relaxed["point_overlay_review"][0]["rects"]:
            self.assertTrue(x2 * 360 <= left + 1 or x1 * 360 >= right - 1 or
                            y2 * 640 <= top + 1 or y1 * 640 >= bottom - 1)
        with patch("jianying_ai_mcp.storyboard.render_point_overlay", side_effect=PointOverlaySpaceError("测试超出画布")):
            fallback = execute_script(self.settings, plan["script_path"], {}, None, True)
        self.assertEqual(fallback["status"], "validated")
        self.assertEqual(fallback["point_overlay_fallbacks"][0]["status"], "single_caption")

    def test_repeated_point_animation_uses_spoken_multi_captions_on_later_shots(self):
        items = [{"title": label, "at": i + 1} for i, label in enumerate(("明确范围", "验收样稿", "留存记录"))]
        card = {"items": items, "style": "evidence", "marker": "none"}
        cues = [{"text": label + "、", "at": i + 1} for i, label in enumerate(("交付时间", "试稿费用", "参考样式"))]
        plan = plan_script(self.settings, "同类分点换一种表现", {
            "name": "分点混用", "auxiliary_sources": "provided_only", "width": 360, "height": 640,
            "beats": [{**self.beat, "captions": False, "point_overlay": card},
                      {**self.beat, "source": str(ROOT / "test_assets/compat_test_video_alt.mp4"),
                       "point_overlay": {**card, "palette": "clay"}, "caption": {"mode": "stack", "cues": cues}}],
        })
        first, second = plan["scenes"]
        self.assertEqual(first["point_overlay_marker"], "none")
        self.assertEqual(second["point_overlay_alternate"], "evidence")
        self.assertNotIn("point_overlay", second)
        self.assertEqual([c["group_at"] for c in second["caption_cues"]], [1, 1, 1])

    def test_explicit_bgm_replaces_synthesized_template_and_revision_keeps_backup(self):
        beat = {**self.beat, "text": "修改之前的句子"}
        spec = {"name": "同名修订", "beats": [beat], "music": {"preset": "calm"},
                "bgm": {"source": str(ROOT / "test_assets/compat_test_music.wav")}}
        plan = plan_script(self.settings, "使用明确指定的配乐", spec)
        self.assertNotIn("music", json.loads(Path(plan["script_path"]).read_text(encoding="utf8")))
        first = execute_script(self.settings, plan["script_path"], {}, None, False)
        path = Path(first["draft_path"])
        old_content = (path / "draft_content.json").read_bytes()
        old_meta = json.loads((path / "draft_meta_info.json").read_bytes())
        revised = plan_script(self.settings, "更新正文字幕", {**spec, "beats": [{**beat, "text": "现在已经修订"}]})
        with self.assertRaises(FileExistsError):
            execute_script(self.settings, revised["script_path"], {}, None, False)
        execute_script(self.settings, revised["script_path"], {}, None, True, update_existing=True)
        self.assertEqual((path / "draft_content.json").read_bytes(), old_content)
        result = execute_script(self.settings, revised["script_path"], {}, None, False, update_existing=True)
        self.assertEqual(Path(result["draft_path"]), path)
        self.assertEqual(result["caption_readback"][0]["text"], "现在已经修订")
        self.assertEqual(json.loads((path / "draft_meta_info.json").read_bytes())["draft_id"], old_meta["draft_id"])
        self.assertEqual((Path(result["draft_backup_path"]) / "draft_content.json").read_bytes(), old_content)

    def test_short_vertical_scene_can_loop_and_reserves_the_larger_speaker_panel(self):
        vertical = self.root / "portrait.mp4"
        run_ffmpeg(self.settings, ["-f", "lavfi", "-i", "testsrc2=s=180x320:r=30:d=2", "-c:v", "libx264", str(vertical)])
        beat = {**self.beat, "caption": {"cues": [{"at": 0, "text": "试拍字幕不遮脸"}]},
                "layout": {"kind": "stacked", "with": {"media": {"source": str(vertical), "start": .2, "loop": True}}}}
        plan = plan_script(self.settings, "竖屏素材入上栏", {"name": "场景循环", "width": 360, "height": 640, "beats": [beat]})
        result = execute_script(self.settings, plan["script_path"], {}, None, False)
        self.assertEqual(result["status"], "placed")
        self.assertEqual(result["scene_timing_adjustments"][0]["mode"], "loop")
        self.assertLess(result["resolved_split_layouts"][0]["resolved_split"], .5)
        content = json.loads((Path(result["draft_path"]) / "draft_content.json").read_bytes())
        scene = next(track["segments"][0] for track in content["tracks"] if track["name"] == "分屏上方画面")
        self.assertEqual((scene["target_timerange"]["duration"], scene["volume"]), (6_000_000, 0))
