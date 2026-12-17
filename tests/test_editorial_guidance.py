from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from PIL import Image

from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.editorial_review import motion_clip_review, recipe_check
from jianying_ai_mcp.mcp_tools.design import compile_episode as compile_episode_tool
from jianying_ai_mcp.mcp_tools.design import place_broll_shots
from jianying_ai_mcp.mcp_tools.workflow import plan_video_edit, plan_video_script
from jianying_ai_mcp.motion_library import scene_html
from jianying_ai_mcp.storyboard import compile_episode


class GuidanceRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def test_plan_from_file_resolves_relative_media_and_writes_storyboard(self):
        with tempfile.TemporaryDirectory() as work, patch.dict(os.environ, {"JIANYING_MCP_WORK_ROOT": work}):
            root = Path(work)
            video = Path(__file__).resolve().parents[1] / "test_assets/compat_test_video.mp4"
            spec = {"name": "文件分镜", "auxiliary_sources": "provided_only", "beats": [
                {"kind": "talk", "source": video.name, "start": 0, "end": 4}]}
            path = root / "spec.json"
            path.write_text(json.dumps(spec), encoding="utf-8-sig")
            result = await plan_video_script("核对相对文件", ctx=AsyncMock(), spec_path=str(path),
                                           media_root=str(video.parent))
            self.assertTrue(result["success"], result)
            self.assertEqual(Path(result["scenes"][0]["source"]), video)
            self.assertTrue(Path(result["script_table_path"]).is_file())
            rough = await plan_video_script("先听原片", ctx=AsyncMock(), spec_path=str(path),
                                            media_root=str(video.parent), rough_cut_only=True)
            self.assertEqual(rough["stage"], "rough_cut")
            self.assertEqual(rough["missing_source_timing"], [str(video)])
            self.assertEqual(rough["stock_calls"], [])
            invalid = await plan_video_script("核对", spec, ctx=AsyncMock(), spec_path=str(path))
            self.assertFalse(invalid["success"])

    async def test_direct_compile_reviews_stickers_and_audio_for_an_abstract_card(self):
        spec = {"name": "片尾总结", "beats": [{"kind": "graphic", "role": "summary", "recipe": "compare",
                "seconds": 6, "data": {"title": "两种做法", "left": {"title": "方案甲", "items": ["省时间"]},
                                       "right": {"title": "方案乙", "items": ["更灵活"]}}}]}
        work = self.enterContext(tempfile.TemporaryDirectory())
        compiled = {"episode": {"beats": [{"frames": 180}]}, "timeline_path": str(Path(work) / "timeline.json"),
                    "dialogue_cut_review": {"cuts": [], "needs_recut": False}, "caption_sync_review": [], "untimed_lines": []}
        with patch("jianying_ai_mcp.mcp_tools.design.compile_spec", return_value=compiled), patch(
            "jianying_ai_mcp.video_script._local_candidates", return_value=[]
        ), patch("jianying_ai_mcp.video_script.search_web_stock", return_value={
            "status": "listed", "candidates": [{"candidate_id": "arrow"}]
        }) as web:
            result = await compile_episode_tool(spec=spec, ctx=AsyncMock())
            review = result["auxiliary_review"]
            self.assertTrue(Path(result["script_table_path"]).is_file())
            self.assertEqual(web.call_args.kwargs["asset_type"], "sticker")
            self.assertEqual(review["motion_suggestion"]["web_stock"]["candidates"][0]["candidate_id"], "arrow")
            self.assertEqual(review["sound_candidates"][0]["id"], "swipe")
            limited = await compile_episode_tool(spec={**spec, "auxiliary_sources": "provided_only"}, ctx=AsyncMock())
            self.assertEqual(limited["auxiliary_review"]["status"], "provided_only")
            self.assertEqual(web.call_count, 1)

    async def test_direct_tools_check_an_uncut_retake_before_stock_or_rendering(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, {"JIANYING_MCP_WORK_ROOT": str(root)}))
        subtitles = root / "source.srt"
        subtitles.write_text("1\n00:00:00,100 --> 00:00:01,400\n先确认预算。\n\n"
                             "2\n00:00:01,600 --> 00:00:02,500\n再来一遍。\n\n"
                             "3\n00:00:02,800 --> 00:00:04,200\n先确认预算。\n", encoding="utf-8")
        video = Path(__file__).resolve().parents[1] / "test_assets/compat_test_video.mp4"
        spec = {"name": "预算", "beats": [{"kind": "talk", "source": str(video), "start": 0, "end": 4.5,
                "caption": {"transcript_srt_path": str(subtitles)}, "stock": {"query": "预算表"}}]}
        with patch("jianying_ai_mcp.mcp_tools.design.compile_spec") as render, patch(
            "jianying_ai_mcp.mcp_tools.design.place_selected") as place, patch(
            "jianying_ai_mcp.mcp_tools.design.plan_script") as lookup:
            compiled = await compile_episode_tool(spec=spec, ctx=AsyncMock())
            placed = await place_broll_shots([{"shot_id": "budget", "at": 0, "duration": 1}], ctx=AsyncMock(), spec=spec)
        for result in (compiled, placed):
            self.assertFalse(result["success"], result)
            self.assertEqual(result["status"], "dialogue_cleanup_required")
            self.assertEqual(result["dialogue_cut_review"]["cleanup_candidates"][0]["repeated_line"], "先确认预算。")
        render.assert_not_called()
        place.assert_not_called()
        lookup.assert_not_called()

    async def test_column_can_require_summary(self):
        spec = {"name": "最终交付", "beats": [{"kind": "talk", "start": 0, "end": 5}],
                "auxiliary_sources": "provided_only"}
        result = await plan_video_script("剪一条完整视频", {**spec, "require_summary": True}, ctx=AsyncMock())
        self.assertEqual(result["status"], "summary_required")
        self.assertFalse(result["success"])
        self.assertEqual(result["next_tool"], "plan_video_script")

    async def test_direct_compile_rejects_the_old_html_split_before_render(self):
        spec = {"name": "旧的分屏", "beats": [{"start": 0, "end": 6, "layout": {
            "kind": "stacked", "with": {"graphic": {"recipe": "list", "data": {"items": ["甲", "乙"]}}},
        }}]}
        with patch("jianying_ai_mcp.mcp_tools.design.compile_spec") as compile_spec:
            result = await compile_episode_tool(spec=spec, ctx=AsyncMock())
        self.assertFalse(result["success"])
        self.assertIn("point_overlay", result["error"])
        compile_spec.assert_not_called()

    async def test_normal_plans_suggest_only_guides_for_their_cuts(self):
        cases = [
            ([{}], 0, []),
            ([{}, {}], 0, ["get_video_workflow"]),
            ([{"panel": {"recipe": "steps"}}], 1, ["list_video_editing_modules", "list_motion_recipes"]),
        ]
        for cuts, count, expected in cases:
            with self.subTest(expected=expected), patch("jianying_ai_mcp.mcp_tools.workflow.plan_edit", return_value={
                "cuts": cuts, "caption_count": count, "next_tool": "deliver_video_edit",
            }):
                result = await plan_video_edit("定剪", [], ctx=AsyncMock())
                self.assertEqual([g["tool"] for g in result.get("optional_guide_tools", [])], expected)
                self.assertNotIn("production_guidance", result)
                self.assertEqual(result["next_tool"], "deliver_video_edit")

    async def test_discovery_and_public_results(self):
        # Use the interpreter's installed package, including when testing an isolated wheel.
        with tempfile.TemporaryDirectory() as work:
            server = StdioServerParameters(command=sys.executable, args=["-B", "-m", "jianying_ai_mcp"], cwd=work,
                                          env={"PYTHONPATH": os.pathsep.join(sys.path), "JIANYING_MCP_WORK_ROOT": work})
            async with stdio_client(server) as streams, ClientSession(*streams) as client:
                initialized = await client.initialize()
                tools = await client.list_tools()
                discovery = initialized.model_dump_json() + tools.model_dump_json()
                titles = ["分镜制作指引", "字幕动画制作指引", "HTML 动效制作指引"]
                for title in titles:
                    self.assertNotIn(title, discovery)

                async def call(name, args, *, success=True):
                    response = await client.call_tool(name, args)
                    self.assertFalse(response.isError)
                    payload = response.structuredContent
                    self.assertEqual(payload, json.loads(response.content[0].text))
                    self.assertEqual(payload["success"], success, payload.get("error"))
                    return payload

                cases = [
                    ("get_video_workflow", {"section": "edit"}, 0),
                    ("list_video_editing_modules", {"category": "caption"}, 1),
                    ("list_video_editing_modules", {"module_id": "highlights"}, 1),
                    ("list_motion_recipes", {}, 2),
                    ("get_video_workflow", {}, None),
                    ("get_video_workflow", {"detail": "full"}, None),
                    ("get_video_workflow", {"section": "review"}, None),
                    ("get_video_workflow", {"section": "prompts"}, None),
                    ("list_video_editing_modules", {}, None),
                    ("list_video_editing_modules", {"module_id": "stacked"}, None),
                    ("list_video_editing_modules", {"category": "callout"}, None),
                    ("list_sound_cues", {}, None),
                ]
                for tool, args, selected in cases:
                    with self.subTest(tool=tool, args=args):
                        payload = await call(tool, args)
                        guide = payload.get("production_guidance", "")
                        self.assertEqual([t for t in titles if t in guide], [] if selected is None else [titles[selected]])
                        self.assertEqual("production_guidance" in payload, selected is not None)
                error = await call("list_video_editing_modules", {"category": "caption", "module_id": "full"}, success=False)
                self.assertNotIn("production_guidance", error)

                project = await call("create_motion_clip", {
                    "recipe": "steps", "data": {"items": ["保存草稿", {"title": "生成预览", "at": 1.4}]}, "render": False,
                })
                self.assertNotIn("mp4_path", project)
                self.assertEqual(project["review_guidance"]["item_starts_s"], [0.1, 1.4])
                self.assertEqual(project["review_guidance"]["next_call"], {
                    "tool": "look_openfilm", "arguments": {"project_path": project["project_path"], "start": 1.6},
                })
                self.assertIn("待预览", project["review_guidance"]["status"])
                self.assertNotIn("production_guidance", project)
                stock = await call("create_video_animation", {"title": "章节", "style_preset": "broadcast", "entrance": 1.2})
                self.assertEqual(stock["review_guidance"]["effect"], "slide_right")
                self.assertIn(1.2, stock["review_guidance"]["sample_times_s"])
                self.assertEqual(stock["review_times_s"], [0, 0.6, 2.1])
                custom = await call("create_video_animation", {"scene_html": "<script>window.film={frame(t){}}</script>", "entrance": 1.2})
                self.assertEqual(custom["review_guidance"]["effect"], "custom_html")
                self.assertNotIn(1.2, custom["review_times_s"])
                self.assertEqual(custom["review_guidance"]["next_call"]["arguments"]["start"], 0.75)

                picture = Path(work) / "still.png"
                Image.new("RGB", (320, 240)).save(picture)
                spec = {"name": "单镜", "beats": [
                    {"kind": "media", "source": str(picture), "seconds": 1.0, "captions": False, "sfx": False},
                ]}
                built = await call("compile_episode", {"spec": spec})
                self.assertEqual(built["review_guidance"]["storyboard"]["end_s"], 1.0)
                self.assertNotIn("captions", built["review_guidance"])
                self.assertNotIn("graphics", built["review_guidance"])

                reviewed = Path(work) / "source.srt"
                reviewed.write_text("1\n00:00:00,000 --> 00:00:01,000\n什么时候该养人？\n\n"
                                    "2\n00:00:01,100 --> 00:00:03,000\n产品线稳定以后。\n", encoding="utf-8")
                camera = Path(__file__).resolve().parents[1] / "test_assets/compat_test_video.mp4"
                spec_file = Path(work) / "episode.json"
                spec_file.write_text(json.dumps({"name": "独立编译检查", "auxiliary_sources": "provided_only",
                    "beats": [{"kind": "talk", "source": str(camera), "start": 1.1, "end": 3,
                               "text": "什么时候该养人？产品线稳定以后。", "sfx": False,
                               "caption": {"transcript_srt_path": str(reviewed)}}]}), encoding="utf-8")
                blocked = await call("compile_episode", {"spec_path": str(spec_file)}, success=False)
                self.assertEqual(blocked["status"], "dialogue_cut_required")
                self.assertEqual(blocked["dialogue_cut_review"]["cuts"][0]["cue_text"], "什么时候该养人？")
                self.assertNotIn("manifest_path", blocked)


class EditorialTimeTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.picture = root / "still.png"
        Image.new("RGB", (320, 240)).save(self.picture)
        self.settings = Settings(root / "drafts", root / "work", None)

    def compile(self, beats):
        media = {"kind": "media", "source": str(self.picture), "seconds": 2, "sfx": False}
        return compile_episode(self.settings, {
            "name": "审片", "fps": 25, "width": 480, "height": 800, "caption_zone": "bottom",
            "beats": [{**media, **beat} for beat in beats],
        }, include_review_guidance=True)["review_guidance"]

    def test_cuts_handoffs_and_per_beat_mode_overrides(self):
        line = "先保存草稿。再生成预览。最后看结果。"
        guide = self.compile([
            {"seconds": 0.99}, {"seconds": 3, "caption": {"mode": "stack"}, "text": line},
            {"seconds": 3, "caption": {"mode": "words"}, "text": line},
        ])
        self.assertEqual([item["at_s"] for item in guide["storyboard"]["cuts"]], [1.0, 4.0])
        stack, words = guide["captions"]
        self.assertEqual([stack["mode"], words["mode"]], ["stack", "words"])
        first, last = stack["handoffs"]
        self.assertEqual((first["beat"], first["old"], first["new"]), (2, "先保存草稿", "再生成预览"))
        self.assertLess(first["at_s"], last["at_s"])
        self.assertAlmostEqual(first["start_s"], first["at_s"] - 0.12)
        self.assertAlmostEqual(first["end_s"], first["at_s"] + 0.30)
        self.assertIn("估时", first["timing"])
        self.assertNotIn("handoffs", words)

        singleton = self.compile([{"caption": {"mode": "stack"}, "text": "只读一句。"}])
        self.assertIn("只有一句", singleton["captions"][0]["focus"])
        self.assertNotIn("handoffs", singleton["captions"][0])
        plain = self.compile([{"text": "一次说完。"}, {"caption": {"mode": "blocks"}, "text": line}])
        self.assertEqual([item["mode"] for item in plain["captions"]], ["single", "blocks"])
        self.assertNotIn("堆叠", json.dumps(plain, ensure_ascii=False))

    def test_panel_cues_are_in_program_time_and_share_the_render_schedule(self):
        data = {"items": ["锁定镜头", {"title": "检查成片", "at": 2.4}, "确认结果"]}
        self.assertIn("const starts=[0.1, 2.4, 2.95]", scene_html("steps", data))
        with patch("jianying_ai_mcp.storyboard.render_motion", return_value={"mp4_path": str(self.picture)}):
            guide = self.compile([{"seconds": 5}, {"seconds": 4, "layout": {
                "kind": "stacked", "main": "top", "with": {"graphic": {"recipe": "steps", "data": data}},
            }}])
        panel = guide["graphics"][0]
        self.assertEqual(panel["placement"], "panel")
        self.assertEqual(panel["item_starts_s"], [5.1, 7.4, 7.95])
        self.assertEqual(panel["sample_times_s"][-1], 8.96)
        self.assertNotIn("timing_note", panel)

    def test_short_clips_have_only_reachable_sample_times(self):
        late = recipe_check("checklist", {"items": ["第一项", {"title": "第二项", "at": 7}]}, 0.9, 1)
        self.assertEqual(late["sample_times_s"], [0])
        self.assertIn("timing_note", late)
        result = {"recipe": "number", "duration": 1.5, "fps": 24, "mp4_path": "cached.mp4"}
        review = motion_clip_review(result, {"value": -12, "unit": "秒"})
        self.assertEqual(review["target"], "-12秒")
        self.assertIn("已渲染，待目检", review["status"])
        self.assertIn("review_export", review["inspect"])
        self.assertEqual(review["next_call"]["arguments"]["media_path"], "cached.mp4")
        self.assertLessEqual(review["next_call"]["arguments"]["end"], result["duration"])
