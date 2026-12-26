"""Different stories use the same scene treatments. No test downloads anything or needs a login."""
from dataclasses import replace
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import wave

import numpy as np

from jianying_ai_mcp import series_search as search
from jianying_ai_mcp.series_intents import plan_groups
from jianying_ai_mcp.series_media import _active_window, _swatches, music_window, sound_window
from jianying_ai_mcp.series_recipes import Clip, Intake, Overrides, Source
from jianying_ai_mcp.series_scene_review import source_report


def clip(role, *lines, breaks=()):
    src = Source(source_id="m001", source="private.mp4", transcript_srt_path="private.srt")
    return Clip(role, src, 1, len(lines), "".join(lines), 0, 180, [{"text": s} for s in lines], subtopics=breaks)


def candidate(num, title, kind="video", **changes):
    result = {"candidate_id": f"{num:032x}", "resource_key": str(100000+num),
              "title": title, "display_seconds": {"video": 9, "music": 95, "sound": 1}[kind],
              "commercial_marked": True}
    if kind == "video":
        result.update(acquisition="official_download", business_scope=["剪映"])
    else:
        result.update(acquisition="official_audio_cdn", commercial_scope=2)
    return {**result, **changes}


class CurrentLibrary(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = SimpleNamespace(work_root=Path(tmp.name).resolve())
        self.root = self.settings.work_root/"stock_web"
        for d in ("downloads", "candidates"):
            (self.root/d).mkdir(parents=True)
        self.job = Intake(series="栏目", episode="本期", subject="咖啡", title="保密项目的咖啡研磨",
                          source_subtitles=[clip("claim", "本期").source], overrides=Overrides(sound="voice"))
        self.audit = {"source_policy": {"source_scope": "workflow", "library": "search"},
                      "modules": {"picture": "camera", "motion": "still", "card": "none", "sound": "voice"},
                      "notes": [], "timeline": [{"frames": [0, 1200]}], "recipe": "goal_first"}
        self.spec = {"broll": []}
        self.coffee = clip("step", "保密项目中用磨豆机研磨咖啡豆", "观察颗粒大小")
        self.candidates, self.results = {}, {}
        self.lookup = self.enterContext(patch.object(search, "search_web_stock", side_effect=self.find))
        self.get = self.enterContext(patch.object(search, "get_web_stock", side_effect=self.get_file))
        self.range = self.enterContext(patch.object(search, "scene_range", return_value={
            "start_ms": 300, "end_ms": 8100, "subject_box": [.2, .22, .78, .83]}))

    def add(self, query, row, kind="video", *, receipt=None, result=None):
        self.candidates.setdefault(query, []).append(row)
        cid = row["candidate_id"]
        rec = {**row, "query": query, "asset_type": kind, "collection": "keyword", **(receipt or {})}
        (self.root/"candidates"/(cid+".json")).write_text(json.dumps(rec), encoding="utf8")
        name = self.root/"downloads"/(cid+(".mp4" if kind == "video" else ".wav"))
        name.write_bytes(cid.encode())
        origin = ({"origin": "jianying_web_stock_export"} if kind == "video"
                  else {"origin": "jianying_official_audio", "retrieval": "official_audio_cdn"})
        self.results[cid] = {**rec, **origin, "status": "downloaded", "source": str(name),
                             "media_info": {"type": "video", "display_width": 1920, "display_height": 1080},
                             **(result or {})}

    def find(self, settings, query, **kw):
        self.assertFalse(kw["open_login_if_needed"])
        return {"status": "listed", "candidates": self.candidates.get(query, [])}

    def get_file(self, settings, cid, **kwargs):
        self.assertFalse(kwargs["open_login_if_needed"])
        return self.results[cid]

    def edit(self, *clips):
        return search.enrich(self.settings, self.job, list(clips) or [self.coffee], self.audit, self.spec)

    def test_generic_actions_are_derived_from_selected_lines_never_title_or_path(self):
        self.assertFalse(plan_groups(self.job, [clip("step", "介绍本期内容")]))
        samples = (("咖啡研磨", "研磨咖啡豆"), ("城市骑行", "骑自行车上班"),
                   ("打包发货", "用纸箱打包发货"), ("植物浇水", "给盆栽浇水"),
                   ("切蔬菜", "西红柿切丁"), ("安装三脚架", "在窗边安装三脚架"),
                   ("键盘打字", "在电脑键盘上打字"))
        for query, line in samples:
            with self.subTest(line=line):
                group, = plan_groups(self.job, [clip("evidence", "保密项目"+line)])
                self.assertEqual(group.summary(), {"purpose": "detail", "items": [query]})
                self.assertNotIn("保密", str(group.shots[0].subject.queries))
                self.assertIn(group.shots[0].anchor, line)
        self.assertFalse(plan_groups(self.job, [clip("evidence", "不要研磨咖啡豆"),
                                                clip("result", "骑自行车"), clip("operation", "安装三脚架"),
                                                clip("question", "打包发货吗？")]))

    def test_same_setting_motion_can_cover_distinct_actions_in_another_topic(self):
        steps = clip("evidence", "准备的时候", "先研磨咖啡豆", "冲泡的时候", "手冲咖啡需要注水", breaks=(3,))
        group, = plan_groups(self.job, [steps])
        self.assertEqual(group.summary(), {"purpose": "setting", "items": ["咖啡研磨", "手冲咖啡"]})
        self.assertEqual([s.cue for s in group.shots], [1, 3])
        self.assertEqual([s.anchor for s in group.shots], ["准备", "冲泡"])
        self.assertNotEqual(plan_groups(self.job, [replace(steps, subtopics=())])[0].purpose, "setting")

    def test_negated_actions_do_not_become_instructions_to_find_a_shot(self):
        for lines in (("雨天我不骑自行车",), ("别骑自行车",), ("没研磨咖啡豆",), ("禁止安装三脚架",),
                      ("先不要", "在电脑键盘上打字"), ("这次不", "收拾行李")):
            with self.subTest(lines=lines):
                self.assertFalse(plan_groups(self.job, [clip("step", *lines)]))
        self.assertTrue(plan_groups(self.job, [clip("step", "特别适合骑自行车")]))

    def test_changed_download_scope_or_origin_does_not_enter_the_draft(self):
        self.job.overrides.sound = None
        self.add("咖啡研磨", candidate(22, "手工研磨咖啡豆"), result={"business_scope": []})
        self.add("轻快 纯音乐", candidate(23, "轻快吉他", "music"), "music", result={"commercial_scope": 0})
        self.add("轻快 纯音乐", candidate(24, "轻快钢琴", "music"), "music", result={"origin": "local_synthesized"})
        result = self.edit()
        self.assertIsNone(result.music)
        self.assertFalse(result.illustrations)
        self.range.assert_not_called()

    def test_download_permission_failure_stops_remaining_candidates(self):
        self.add("咖啡研磨", candidate(91, "手工研磨咖啡豆"), result={"status": "authorization_required"})
        self.add("咖啡研磨", candidate(92, "研磨咖啡豆"))
        self.assertFalse(self.edit().illustrations)
        self.get.assert_called_once()
        self.lookup.assert_called_once()

    def test_new_ids_rank_by_action_and_never_leak_the_sentence(self):
        for i, title in enumerate(("冲泡咖啡", "研磨咖啡豆的卡通动画", "咖啡店的灯光", "手工研磨咖啡豆"), 1):
            self.add("咖啡研磨", candidate(i, title))
        got = self.edit()
        self.assertEqual(got.illustrations[0].resource_key, "100004")
        self.assertEqual(got.illustrations[0].explains.detail, "手工研磨咖啡豆")
        self.assertEqual(self.audit["modules"]["motion"], "speaker")
        self.lookup.assert_called_once_with(self.settings, "咖啡研磨", asset_type="video", limit=20,
                                            open_login_if_needed=False)
        self.assertEqual(self.get.call_count, 1)
        self.assertNotIn("保密", str(self.lookup.call_args))
        self.assertNotIn("private", str(self.audit["stock"]))

    def test_mixed_action_is_not_a_match_and_a_late_moving_subject_beats_an_empty_road(self):
        self.add("打包发货", candidate(41, "女工在发票上写了字，将包裹打包邮寄"))
        self.assertFalse(self.edit(clip("step", "给包裹打包发货")).illustrations)
        self.get.assert_not_called()
        blank = np.zeros((15, 20, 3), np.uint8)
        active = [np.roll(np.pad(blank+80, ((0, 0), (0, 6), (0, 0))), i, axis=1)[:, :20] for i in range(12)]
        index, window = _active_window([blank]*10+active, 250, 2000)
        self.assertGreaterEqual(index, 9)
        self.assertEqual(len(window), 8)
        with self.assertRaises(ValueError):
            _active_window([blank]*10+[blank+255]+[blank]*10, 250, 2000)

    def test_fail_closed_for_missing_receipt_and_unusable_or_changed_candidate(self):
        for update in ({"commercial_marked": False}, {"business_scope": ["其它"]}, {"acquisition": "preview_only"},
                       {"resource_key": "other"}, {"candidate_id": "../bad"}, {"display_seconds": 1},
                       {"stock_provider": "other"}):
            self.candidates["咖啡研磨"] = [candidate(11, "研磨咖啡豆", **update)]
            self.assertFalse(self.edit().illustrations)
        self.get.assert_not_called()
        self.candidates.clear()
        self.add("咖啡研磨", candidate(11, "手工研磨咖啡豆"), receipt={"query": "别的"})
        self.add("咖啡研磨", candidate(12, "研磨咖啡豆"), result={"resource_key": "100013"})
        self.assertFalse(self.edit().illustrations)
        self.assertEqual(self.get.call_count, 1)
        self.range.assert_not_called()

    def test_disappearing_candidate_or_bad_crop_tries_another_before_accepting(self):
        self.add("咖啡研磨", candidate(101, "手工研磨咖啡豆"), result={"status": "candidate_changed"})
        self.add("咖啡研磨", candidate(102, "咖啡豆研磨特写"))
        got = self.edit()
        self.assertEqual(got.illustrations[0].resource_key, "100102")
        self.assertEqual(self.audit["stock"]["assets"][0]["attempts"][0]["reason"], "candidate_changed")
        path = Path(got.illustrations[0].source)
        path.write_bytes(b"replaced")
        self.assertFalse(self.edit().illustrations)
        self.assertIn("变化", self.audit["stock"]["assets"][0]["attempts"][1]["reason"])

    def test_reject_clipped_portrait_then_keep_both_halves_or_neither(self):
        self.job = self.job.model_copy(update={"required_terms": {"claim": ["团队定标准", "个人做图"]}})
        claim = clip("claim", "设计师团队定标准", "个人做图", "边界清楚")
        self.add("设计团队", candidate(1, "设计团队在会议桌前讨论品牌草案"),
                 result={"media_info": {"display_width": 720, "display_height": 1280}})
        self.add("设计团队", candidate(2, "设计团队讨论色板"))
        self.assertFalse(self.edit(claim).illustrations)
        self.assertEqual(self.audit["modules"]["motion"], "still")
        self.add("平板绘图", candidate(3, "数位板绘图"))
        result = self.edit(claim)
        self.assertEqual([x.resource_key for x in result.illustrations], ["100002", "100003"])
        self.assertIn("裁掉", self.audit["stock"]["assets"][0]["attempts"][0]["reason"])
        self.assertEqual(self.audit["library_groups"][0]["purpose"], "division")

    def test_offline_reuses_only_a_verified_local_file_under_the_same_permission(self):
        self.add("咖啡研磨", candidate(21, "手工研磨咖啡豆"))
        path = Path(self.edit().illustrations[0].source)
        self.get.reset_mock()
        self.lookup.reset_mock()
        with patch.dict(os.environ, JIANYING_STOCK_OFFLINE="1"), patch.object(
                search, "parse_media_info", return_value={"media_info": {"display_width": 1920, "display_height": 1080}}):
            self.assertEqual(self.edit().illustrations[0].source, str(path))
            self.assertEqual(self.audit["stock"]["assets"][0]["via"], "cache")
            self.audit["source_policy"] = {"source_scope": "provided_only", "library": "disabled"}
            self.assertFalse(self.edit().illustrations)
            self.audit["source_policy"] = {"source_scope": "workflow", "library": "search"}
            path.write_bytes(b"altered")
            self.assertFalse(self.edit().illustrations)
        self.get.assert_not_called()
        self.lookup.assert_not_called()

    def test_incomplete_pair_releases_reservation_and_reuses_the_checked_download(self):
        self.job = self.job.model_copy(update={"required_terms": {"claim": ["团队定标准", "个人做图"]}})
        claim = clip("claim", "设计师团队定标准", "个人做图", "边界清楚")
        self.add("设计团队", candidate(2, "设计团队讨论色板"))
        group = plan_groups(self.job, [claim])[0]
        library = search.Library(self.settings, self.audit)
        self.assertFalse(library.group(group))
        self.assertFalse(library.used)
        self.assertFalse(library.group(group))
        self.assertEqual(self.get.call_count, 1)

    def test_only_current_authorized_scope_can_search_and_no_operations_are_covered(self):
        self.audit["source_policy"] = {"source_scope": "provided_only", "library": "disabled"}
        self.assertEqual(self.edit(), self.job)
        self.audit["source_policy"] = {"source_scope": "workflow", "library": "pinned"}
        self.assertEqual(self.edit(), self.job)
        self.audit["source_policy"]["library"] = "search"
        self.audit["modules"]["picture"] = "operation"
        self.assertEqual(self.edit(), self.job)
        self.audit["modules"]["picture"] = "camera"
        self.job.overrides.motion = "still"
        self.assertEqual(self.edit(), self.job)
        self.lookup.assert_not_called()
        self.get.assert_not_called()

    def test_session_block_stops_calls_and_temporary_error_is_retried_once(self):
        self.job.overrides.sound = None
        self.lookup.side_effect = [{"status": "web_editor_unavailable"}, {"status": "authorization_required"}]
        self.assertEqual(self.edit(), self.job)
        self.assertEqual(self.lookup.call_count, 2)
        self.get.assert_not_called()
        self.assertEqual(self.audit["stock"]["assets"][-1]["item"], "music")
        self.assertIn("music_notice", source_report(self.audit, {}, True))

    @patch.object(search, "music_window", return_value={"probes_lufs": [-15.5]*3})
    def test_bgm_is_independent_of_visual_matches_and_retries_failed_acquisition(self, check):
        self.job.overrides.sound = None
        self.add("轻快 纯音乐", candidate(7, "轻快放松吉他", "music"), "music",
                 result={"status": "official_audio_host_unavailable"})
        self.add("轻快 纯音乐", candidate(8, "轻快综艺", "music"), "music")
        self.add("轻快 纯音乐", candidate(9, "清新放松", "music"), "music")
        self.add("轻快 纯音乐", candidate(10, "轻快吉他", "music", commercial_scope=0), "music")
        result = self.edit(clip("claim", "原话没有可补充的实景"))
        self.assertEqual(result.music.resource_key, "100009")
        self.assertEqual(self.get.call_count, 2)
        self.assertEqual(self.spec["bgm"]["source"], result.music.source)
        self.assertFalse(self.spec["bgm"]["loop"])
        report = source_report(self.audit, {}, True)
        self.assertTrue(report["music"])
        self.assertEqual(report["library_selections"][0]["skipped_candidates"], 1)
        self.assertTrue(report["library_selections"][0]["used"])
        before = report["edit_signature"]
        self.audit["stock"]["assets"][0]["sha256"] = "2"*64
        self.assertNotEqual(source_report(self.audit, {}, True)["edit_signature"], before)

    def test_music_probes_reject_silent_intro_and_a_too_short_song(self):
        with patch("jianying_ai_mcp.series_media.dialogue_levels", return_value={"integrated_lufs": None}) as measure:
            for seconds in (40., 120.):
                with self.assertRaises(ValueError):
                    music_window(self.settings, Path("track.wav"), {"type": "audio", "duration": seconds}, 60.)
            self.assertEqual(measure.call_count, 1)

    @patch.object(search, "parse_media_info", return_value={"media_info": {"type": "audio", "duration": 95}})
    @patch.object(search, "music_window", return_value={"probes_lufs": [-15.5]*3})
    def test_unavailable_session_keeps_only_previously_verified_local_music(self, check, probe):
        self.job.overrides.sound = None
        self.add("轻快 纯音乐", candidate(14, "轻快放松吉他", "music"), "music")
        first = self.edit(clip("claim", "一次本机检索"))
        self.get.reset_mock()
        self.lookup.side_effect = None
        self.lookup.return_value = {"status": "browser_unavailable"}
        self.assertEqual(self.edit().music, first.music)
        self.assertEqual(self.audit["stock"]["assets"][-1]["via"], "cache")
        self.lookup.return_value = {"status": "authorization_required"}
        self.assertIsNone(self.edit().music)
        self.lookup.return_value = {"status": "browser_unavailable"}
        Path(first.music.source).write_bytes(b"tampered")
        self.assertIsNone(self.edit().music)
        self.get.assert_not_called()
        self.assertEqual(probe.call_count, 1)

    def test_contact_comes_from_source_samples_and_colour_dots_need_three_real_patches(self):
        path = self.root/"asset.wav"
        audio = np.zeros(8000, dtype="<i2")
        audio[3840:3880] = 12000
        with wave.open(str(path), "wb") as stream:
            stream.setparams((1, 2, 8000, len(audio), "NONE", "NONE"))
            stream.writeframes(audio.tobytes())
        sample = sound_window(path, "b"*64, "fold")
        self.assertAlmostEqual(sample.impact_ms, 480, delta=5)
        self.assertLess(sample.start_ms, sample.impact_ms)
        self.assertGreater(sample.end_ms, sample.impact_ms)
        img = np.zeros((320, 550, 3), np.uint8)
        with self.assertRaises(ValueError):
            _swatches(img, [.28, .08, .72, .92])
        for color, block in zip(((120, 160, 190), (170, 120, 60), (80, 65, 190)), np.array_split(img, 3)):
            block[:] = color
        dots = _swatches(img, [.28, .08, .72, .92])
        self.assertEqual(len(dots), 3)
        self.assertTrue(all(.28 < x < .72 and .08 < y < .92 for x, y in dots))
