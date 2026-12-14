from __future__ import annotations

import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import IsolatedAsyncioTestCase

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from jianying_ai_mcp.config import Settings


class SeriesTransportTest(IsolatedAsyncioTestCase):
    async def test_local_client_batch_and_locked_replay(self):
        cfg = Settings.from_env()
        if not cfg.ffmpeg_exe or not cfg.ffprobe_exe:
            self.skipTest("需要 FFmpeg")
        repo = Path(__file__).resolve().parents[1]
        root = Path(self.enterContext(TemporaryDirectory())).resolve()
        drafts = root / "drafts"
        drafts.mkdir()
        srt = root / "source.srt"
        srt.write_text("1\n00:00:00,200 --> 00:00:02,300\n库存怎么查？\n\n"
                       "2\n00:00:02,800 --> 00:00:04,800\n库存先核对日期。\n\n"
                       "3\n00:00:05,300 --> 00:00:07,600\n入库记录里有日期。\n", encoding="utf8")
        path = root / "intake.json"
        path.write_text(json.dumps({
            "series": "模拟输入", "episode": "01", "title": "库存怎么查", "subject": "库存",
            "source_subtitles": [{"source_id": "A", "source": str(repo / "test_assets/compat_test_video.mp4"),
                                  "transcript_srt_path": str(srt), "rights": "cleared"}],
        }), encoding="utf8")
        form = {"content_type": "decision", "facts": [
            {"source_id": "A", "role": r, "first": i} for i, r in enumerate(("question", "claim", "evidence"), 1)
        ]}
        job = {"intake_path": str(path), "form": form}
        params = StdioServerParameters(command=sys.executable, args=["-B", "-m", "jianying_ai_mcp"], cwd=root,
                                       env={"PYTHONPATH": os.pathsep.join(sys.path), "JIANYING_MCP_WORK_ROOT": str(root),
                                            "JIANYING_DRAFT_ROOT": str(drafts), "JIANYING_FFMPEG": str(cfg.ffmpeg_exe),
                                            "JIANYING_FFPROBE": str(cfg.ffprobe_exe)})
        async with stdio_client(params) as streams, ClientSession(*streams) as client:
            await client.initialize()
            wrong = await client.call_tool("assemble_series_episode", {**job, "form": {**form, "html": "x"}})
            self.assertTrue(wrong.isError)
            batch = await client.call_tool("assemble_series_batch", {
                "jobs": [{**job, "form": {**form, "facts": []}}, job],
            })
            self.assertFalse(batch.isError)
            self.assertFalse(batch.structuredContent["success"])
            failed, good = batch.structuredContent["results"]
            self.assertFalse(failed["success"])
            self.assertTrue(good["success"], good)
            self.assertTrue(good["dry_run"])
            self.assertFalse(list(drafts.iterdir()))
            response = await client.call_tool("assemble_series_episode", {**job, "dry_run": False})
            self.assertFalse(response.isError)
            receipt = response.structuredContent
            self.assertTrue(receipt["success"], receipt)
            self.assertGreater(receipt["assembly_s"], 0)
            self.assertTrue(Path(receipt["draft_path"]).is_relative_to(drafts))
            self.assertEqual(receipt["caption_count"], 3)
            replay = await client.call_tool("replay_series_episode", {"lock_path": receipt["lock_path"]})
            self.assertTrue(replay.structuredContent["success"])
            self.assertEqual(replay.structuredContent["recipe"], receipt["recipe"])
            self.assertEqual(len([d for d in drafts.iterdir() if (d / "draft_content.json").exists()]), 1)
