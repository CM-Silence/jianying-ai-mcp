import json
import shutil
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from jianying_ai_mcp.broll_library import index_broll_shots, get_broll_shot
from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.media_info import parse_media_info
from jianying_ai_mcp.stock_web import _login_worker, _profile_access, get_web_stock, search_web_stock
from jianying_ai_mcp.video_script import execute_script, plan_script


class StockWebTests(unittest.TestCase):
    def setUp(self):
        scratch = Path(__file__).resolve().parents[1] / ".build"
        scratch.mkdir(exist_ok=True)
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(dir=scratch)))
        self.settings = replace(Settings.from_env(), work_root=self.root / "work", draft_root=self.root / "drafts")
        self.candidate = {"candidate_id": "a" * 32, "display_seconds": None}

    @unittest.skipUnless(sys.platform == "win32", "Windows Chrome session lock")
    def test_first_use_and_active_login_do_not_start_a_background_browser(self):
        with patch("jianying_ai_mcp.stock_web._home", return_value=self.root):
            required = search_web_stock(self.settings, "实拍")
            self.assertEqual(required["next_tool"], "authorize_jianying_web_stock")
            (self.root / "stock-web-profile").mkdir()
            with _profile_access() as held, patch("jianying_ai_mcp.stock_web.subprocess.Popen") as launch:
                self.assertTrue(held)
                _login_worker(self.root / "ack.json")
                self.assertEqual(json.loads((self.root / "ack.json").read_text())["status"], "session_busy")
                with patch("jianying_ai_mcp.stock_web.resolve_openfilm_runtime", return_value=("node", "cli")):
                    self.assertEqual(search_web_stock(self.settings, "实拍")["status"], "session_busy")
                launch.assert_not_called()

    def test_query_errors_are_distinct_from_recommendations(self):
        with patch("jianying_ai_mcp.stock_web._browser", return_value={"status": "stock_search_error", "success": False}):
            result = search_web_stock(self.settings, "包裹分拣")
        self.assertFalse(result["success"])
        self.assertNotIn("candidates", result)
        with self.assertRaises(ValueError):
            search_web_stock(self.settings, "包裹分拣", "recommended")

    def test_failed_music_can_return_an_opt_in_local_bed(self):
        key = self.candidate["candidate_id"]
        with patch("jianying_ai_mcp.stock_web._browser", return_value={"status": "listed", "candidates": [self.candidate]}):
            search_web_stock(self.settings, "纯音乐", asset_type="music")
        with patch("jianying_ai_mcp.stock_web._browser", return_value={"status": "audio_not_added", "success": False}):
            result = get_web_stock(self.settings, key)
            self.assertEqual(result["status"], "audio_not_added")
            fallback = get_web_stock(self.settings, key, fallback_music_seconds=2)
        self.assertEqual(fallback["status"], "music_fallback")
        self.assertEqual(fallback["online_failure"]["status"], "audio_not_added")
        self.assertTrue(Path(fallback["source"]).is_file())

    def test_opt_in_opens_login_only_on_an_auth_challenge(self):
        with patch("jianying_ai_mcp.stock_web._home", return_value=self.root), patch(
            "jianying_ai_mcp.stock_web.open_stock_login", return_value={"status": "login_window_opened"}
        ) as login:
            ready = search_web_stock(self.settings, "装箱", open_login_if_needed=True)
            self.assertEqual(ready["status"], "login_window_opened")
            self.assertEqual(ready["retry_arguments"]["query"], "装箱")
            with patch("jianying_ai_mcp.stock_web._browser", return_value={"status": "stock_search_error"}):
                search_web_stock(self.settings, "装箱", open_login_if_needed=True)
            login.assert_called_once()

    def test_download_requires_a_known_candidate_and_an_actual_video(self):
        key = self.candidate["candidate_id"]
        with self.assertRaises(ValueError):
            get_web_stock(self.settings, "../data")
        with self.assertRaises(ValueError):
            get_web_stock(self.settings, key)
        with patch("jianying_ai_mcp.stock_web._browser", return_value={"status": "listed", "candidates": [self.candidate]}):
            search_web_stock(self.settings, collection="favorites")
        receipt = json.loads((self.settings.work_root / f"stock_web/candidates/{key}.json").read_text())
        self.assertEqual(receipt["collection"], "favorites")
        with patch("jianying_ai_mcp.stock_web._browser", return_value={"status": "candidate_changed", "success": False}):
            self.assertEqual(get_web_stock(self.settings, key)["status"], "candidate_changed")
        self.assertFalse((self.settings.work_root / f"stock_web/downloads/{key}.mp4").exists())
        if not self.settings.ffprobe_exe:
            self.skipTest("需要 ffprobe")

        def export(settings, action, payload):
            self.assertEqual(action, "export")
            shutil.copyfile(Path(__file__).resolve().parents[1] / "test_assets/compat_test_video.mp4", payload["target"])
            return {"status": "downloaded"}

        with patch("jianying_ai_mcp.stock_web._browser", side_effect=export) as browser:
            got = get_web_stock(self.settings, key)
            self.assertEqual(get_web_stock(self.settings, key), got)
            self.assertEqual(browser.call_count, 1)
        shot, = index_broll_shots(self.settings, [{"source": got["source"], "start_ms": 0,
                                  "end_ms": got["end_ms"], "description": "测试画面"}])["shot_ids"]
        live = get_broll_shot(self.settings, shot)
        self.assertEqual(live["origin"], "jianying_web_stock_export")
        self.assertTrue(live["timeline_ready"])

    def test_official_audio_selection_becomes_an_audio_track_source(self):
        candidate = {**self.candidate, "title": "测试音乐", "display_seconds": None}
        with patch("jianying_ai_mcp.stock_web._browser", return_value={"status": "listed", "candidates": [candidate]}):
            search_web_stock(self.settings, "纯音乐", asset_type="music")

        def export(_settings, action, payload):
            self.assertEqual(action, "export")
            shutil.copyfile(Path(__file__).resolve().parents[1] / "test_assets/compat_test_music.wav", payload["target"])
            return {"status": "downloaded"}

        with patch("jianying_ai_mcp.stock_web._browser", side_effect=export) as browser:
            got = get_web_stock(self.settings, candidate["candidate_id"])
            self.assertEqual(got["media_info"]["type"], "audio")
            self.assertEqual(got["timeline_field"], "bgm.source")
            self.assertEqual(get_web_stock(self.settings, candidate["candidate_id"]), got)
            browser.assert_called_once()
        indexed, = search_web_stock(self.settings, "测试音乐", "indexed", asset_type="music")["candidates"]
        self.assertEqual(indexed["source"], got["source"])
        self.assertEqual(indexed["availability"], "local_audio")

    def test_stock_index_keeps_cloud_identity_and_context_after_cache_cleanup(self):
        resource = "7411436611667281936"
        first = {**self.candidate, "resource_key": resource, "title": "包裹通过传送带"}
        second = {**first, "candidate_id": "b" * 32}
        exports = []

        def browser(_settings, action, payload):
            if action == "search":
                return {"status": "listed", "candidates": [first if payload["query"] == "包裹分拣" else second]}
            exports.append((payload["query"], payload["candidate_id"], payload["resource_key"]))
            shutil.copyfile(Path(__file__).resolve().parents[1] / "test_assets/compat_test_video.mp4", payload["target"])
            return {"status": "downloaded"}

        with patch("jianying_ai_mcp.stock_web._browser", side_effect=browser):
            search_web_stock(self.settings, "包裹分拣")
            initial = get_web_stock(self.settings, first["candidate_id"], description="快递经过传送带",
                                    use_case="仓库出货")
            search_web_stock(self.settings, "履约流程")
            repeat = get_web_stock(self.settings, second["candidate_id"], use_case="物流效率")
            self.assertEqual(initial["source"], repeat["source"])
            self.assertEqual(initial["stock_index"], repeat["stock_index"])
            self.assertEqual(len(exports), 1)
            hit, = search_web_stock(self.settings, "仓库出货", "indexed")["candidates"]
            self.assertEqual(hit["description"], "快递经过传送带")
            self.assertIn("物流效率", hit["use_cases"])
            self.assertEqual(get_broll_shot(self.settings, hit["candidate_id"])["media"]["path"], initial["source"])

            Path(initial["source"]).unlink()
            for record in (self.settings.work_root / "stock_web/candidates").glob("*.json"):
                record.unlink()
            missing, = search_web_stock(self.settings, "仓库出货", "indexed")["candidates"]
            self.assertEqual(missing["availability"], "cloud_lookup")
            self.assertIsNone(missing["source"])
            self.assertEqual(missing["cloud"]["resource_key"], resource)
            indexed_by_id, = search_web_stock(self.settings, resource, "indexed")["candidates"]
            self.assertEqual(indexed_by_id["candidate_id"], missing["candidate_id"])
            plan = plan_script(self.settings, "素材索引", {
                "name": "重新获取库存素材",
                "beats": [{"source": str(Path(__file__).resolve().parents[1] / "test_assets/compat_test_video.mp4"),
                           "end": 5, "captions": False, "sfx": False, "stock": {"query": "仓库出货"}}],
            })
            self.assertEqual(plan["scenes"][0]["web_stock"]["candidates"][0]["candidate_id"], hit["candidate_id"])
            self.assertEqual(len(exports), 1)
            with patch("jianying_ai_mcp.stock_web._browser", return_value={"status": "candidate_changed"}):
                unavailable = get_web_stock(self.settings, missing["candidate_id"])
            self.assertEqual(unavailable["cloud_lookup"]["arguments"]["query"], "包裹通过传送带")
            self.assertEqual(unavailable["cloud_lookup"]["resource_key"], resource)
            restored = get_web_stock(self.settings, missing["candidate_id"])
            self.assertEqual(exports[-1], ("履约流程", second["candidate_id"], resource))
            self.assertEqual(restored["stock_index"], initial["stock_index"])
            recovered, = search_web_stock(self.settings, "快递", "indexed")["candidates"]
            self.assertTrue(recovered["local_available"])

    def test_official_audio_cdn_provenance_and_verified_audio_reach_both_tracks(self):
        assets = Path(__file__).resolve().parents[1] / "test_assets"
        clips = {"music": assets / "compat_test_music.wav", "sound": assets / "speech_test.wav"}
        ids = {"music": "7411436611667281936", "sound": "7428290652305885195"}

        def official(_settings, action, payload):
            kind = payload["asset_type"]
            if kind not in clips:
                return {"status": "listed", "candidates": []}
            source = clips[kind]
            if action == "search":
                seconds = parse_media_info(self.settings, str(source))["media_info"]["duration"]
                return {"status": "listed", "candidates": [{"candidate_id": ids[kind].zfill(32),
                        "resource_key": ids[kind], "display_seconds": int(seconds), "acquisition": "official_audio_cdn"}]}
            self.assertEqual(payload["resource_key"], ids[kind])
            shutil.copyfile(source, payload["target"])
            return {"status": "downloaded", "retrieval": "official_audio_cdn"}

        with patch("jianying_ai_mcp.stock_web._browser", side_effect=official):
            plan = plan_script(self.settings, "官方配乐和音效", {
                "name": "官方双音轨", "style_preset": "editorial",
                "library_queries": {"music": "柔和钢琴", "sound": "确认提示"},
                "beats": [{"source": str(assets / "compat_test_video.mp4"), "end": 5, "captions": False, "sfx": False}],
            }, check_library=True)
            tracks = {}
            for kind in clips:
                candidate, = plan["library_review"]["assets"][kind]["candidates"]
                got = get_web_stock(self.settings, candidate["candidate_id"])
                self.assertEqual(got["origin"], "jianying_official_audio")
                self.assertEqual(got["resource_key"], ids[kind])
                self.assertTrue(got["media_info"]["has_audio"])
                tracks[kind] = got["source"]

        script = Path(plan["script_path"])
        spec = json.loads(script.read_text(encoding="utf-8"))
        spec["bgm"] = {"source": tracks["music"], "volume": .25}
        spec["beats"][0]["sound_cues"] = [{"at": 1, "duration": .2, "source": tracks["sound"]}]
        script.write_text(json.dumps(spec, ensure_ascii=False), encoding="utf-8")
        result = execute_script(self.settings, str(script), {}, None, False)
        draft = json.loads((Path(result["draft_path"]) / "draft_content.json").read_text(encoding="utf-8"))
        music, = (track for track in draft["tracks"] if track["name"] == "配乐")
        sound, = (track for track in draft["tracks"] if track["name"].startswith("音效"))
        self.assertEqual(music["segments"][0]["target_timerange"], {"start": 0, "duration": 5_000_000})
        self.assertEqual(sound["segments"][0]["target_timerange"], {"start": 1_000_000, "duration": 200_000})

    @unittest.skipUnless(sys.platform == "win32", "Windows desktop music cache")
    def test_desktop_music_uses_download_index_without_browser_or_draft_materials(self):
        cache = self.root / "Cache/music"
        cache.mkdir(parents=True)
        path = cache / ("b" * 32 + ".mp3")
        key = "7377840886598043675"
        shutil.copyfile(Path(__file__).resolve().parents[1] / "test_assets/compat_test_music.wav", path)
        (cache / "downLoadcfg").write_text(json.dumps({"list": [
            {"resourceId": key, "cacheType": 4, "path": path.name},
            {"resourceId": "6896679424402394376", "cacheType": 3, "path": path.name},
            {"resourceId": "7546565022856628233", "cacheType": 4, "path": "../../external.mp3"},
        ]}), encoding="utf-8")
        with patch("jianying_ai_mcp.stock_web.default_draft_root", return_value=self.root / "Projects/com.lveditor.draft"), \
             patch("jianying_ai_mcp.stock_web._browser") as browser:
            listing = search_web_stock(self.settings, collection="downloaded", asset_type="music")
            row, = listing["candidates"]
            self.assertEqual(row["resource_key"], key)
            result = get_web_stock(self.settings, row["candidate_id"])
            self.assertEqual(result["origin"], "jianying_desktop_music_cache")
            self.assertEqual(result["timeline_field"], "bgm.source")
            path.unlink()
            self.assertEqual(get_web_stock(self.settings, row["candidate_id"], refresh=True)["status"],
                             "desktop_cached_music_unavailable")
            browser.assert_not_called()
