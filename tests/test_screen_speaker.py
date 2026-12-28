from __future__ import annotations

import asyncio
from collections import Counter
from contextlib import closing
import json
import os
from pathlib import Path
import sqlite3
import tempfile
from unittest import TestCase
from unittest.mock import AsyncMock, patch

from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.narration import list_narration_voices, synthesize_narration

from jianying_ai_mcp.screen_speaker import (
    DEFAULT, LEGACY_VOICE, MANBO, PRESETS, VC_RESOURCE, draft_speaker, narrator_status, resolve_voice, voice_menu,
)
from jianying_ai_mcp.screen_voice import _pack_rows, request_voice


def item(tone, *, converter=False, expired=False):
    pro = tone.access == "pro"
    policy = {"paid_mode": "subscribe", "subscribe_package": "Pro"} if pro else {"paid_mode": "free"}
    billing = {"paid_type": policy["paid_mode"], "is_vip": pro, "is_expired": expired,
               "commercial_strategy": {"resource_export": {"paid_strategy_list": [policy]}}}
    common = {"title": tone.name, "effect_id": VC_RESOURCE if converter else tone.resource_id,
              "extra": json.dumps({"is_vip": pro, "is_voice_conversion": converter}),
              "url": "sensitive-link", "business_info": {"json_str": json.dumps(billing)}}
    return {"common_attr": common, "timbre": {"voice_type": tone.speaker}}


class SpeakerTest(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.enterContext(patch.dict(os.environ, {"JIANYING_MEMBERSHIP": ""}))

    def catalogue(self, *items):
        db = self.root/"42"/"rp.db"
        db.parent.mkdir()
        with closing(sqlite3.connect(db)) as c:
            c.execute("CREATE TABLE http_cache (response_body BLOB, timestamp TEXT)")
            payload = json.dumps({"data": {"first": {"rows": items}}}, ensure_ascii=False)
            c.execute("INSERT INTO http_cache VALUES (?,?)", (payload.encode(), "2026-12-22 15:04:02"))
            c.commit()
        return db

    def test_menu_is_filtered_and_does_not_claim_access_from_a_listing(self):
        db = self.catalogue(*(item(v) for v in PRESETS), item(DEFAULT, converter=True))
        before = db.read_bytes()
        for tier, count in (("unknown", 6), ("free", 6), ("pro", 12)):
            menu = voice_menu(tier, root=self.root)
            self.assertEqual(len(menu["options"]), count)
            self.assertTrue(all(r["traits"] and r["source"] == "local_catalogue" for r in menu["options"]))
            groups = Counter((r["gender"], r["access"]) for r in menu["options"])
            self.assertEqual(set(groups.values()), {3})
            if tier != "pro":
                self.assertEqual({r["access"] for r in menu["options"]}, {"free"})
        status = narrator_status(self.root)
        self.assertEqual((status["name"], status["speaker"], status["export_policy"]),
                         ("解说小帅", "BV411_streaming", "free"))
        self.assertTrue(status["same_name_voice_change"])
        self.assertFalse(status["synthesis_tested"])
        self.assertIsNone(status["can_generate_free"])
        self.assertNotIn("sensitive-link", str(status))
        self.assertEqual(before, db.read_bytes())
        os.environ["JIANYING_MEMBERSHIP"] = "pro"
        self.assertEqual(len(voice_menu(root=self.root)["options"]), 12)
        self.assertEqual(len(voice_menu("free", root=self.root)["options"]), 6)

    def test_standalone_mcp_defaults_to_same_menu_and_only_prepares_local_text(self):
        from jianying_ai_mcp.mcp_tools import creator
        cfg = Settings(self.root/"drafts", self.root/"work", None)
        ctx = AsyncMock()
        with patch.object(Settings, "from_env", return_value=cfg), \
                patch("jianying_ai_mcp.screen_speaker._catalogue", return_value=([], set(), False)), \
                patch("jianying_ai_mcp.narration._sapi") as sapi, \
                patch("jianying_ai_mcp.narration._edge_module") as edge:
            free = asyncio.run(creator.list_narration_voices(ctx))
            pro = asyncio.run(creator.list_narration_voices(ctx, membership="pro"))
            self.assertEqual((free["backend"], free["total"], pro["total"]), ("jianying", 6, 12))
            for args in [dict(choose_voice=True), dict(voice="清晰主播", membership="free")]:
                result = asyncio.run(creator.synthesize_narration(["第一句"], ctx, **args))
                self.assertEqual(result["status"], "voice_selection_required")
                self.assertFalse(cfg.work_root.exists())
            for options, expected in (({}, DEFAULT), (dict(voice="随性女声"), PRESETS[4]),
                                      (dict(voice="清晰主播", membership="pro"), PRESETS[7])):
                job = asyncio.run(creator.synthesize_narration(["第一句", "第二句"], ctx,
                                  workspace=str(self.root/"episode"), **options))
                self.assertEqual(job["status"], "awaiting_jianying_audio")
                self.assertFalse(job["voice_attached"] or job["synthesis_requested"])
                self.assertNotIn("segments", job)
                path = Path(job["narration"]["request_path"])
                self.assertTrue(path.is_relative_to(self.root/"episode"))
                data = json.loads(path.read_text("utf-8"))
                self.assertEqual(data["speaker"], expected.speaker)
                self.assertEqual(len(data["lines"]), 2)
                self.assertNotIn("confirmed_by_editor", data)
            sapi.assert_not_called()
            edge.assert_not_called()
        self.assertFalse(list(self.root.rglob("*.wav")))

    def test_standalone_explicit_backend_is_not_replaced(self):
        with patch("jianying_ai_mcp.narration._sapi", return_value='[{"name":"demo","language":"zh-CN"}]'):
            self.assertEqual(list_narration_voices("sapi", "zh")["voices"][0]["name"], "demo")
        cfg = Settings(self.root/"drafts", self.root/"work", None)
        with self.assertRaisesRegex(ValueError, "edge"):
            synthesize_narration(cfg, ["文案"], backend="edge")


    def test_offline_explicit_choice_and_missing_or_expired_catalogue(self):
        self.assertEqual(resolve_voice(), DEFAULT)
        self.assertEqual(resolve_voice("曼波讲故事", root=self.root), MANBO)
        self.assertEqual(narrator_status(self.root)["status"], "unavailable")
        self.assertEqual(voice_menu(root=self.root)["options"][0]["source"], "preset")
        with self.assertRaises(ValueError):
            resolve_voice("没有的声音", root=self.root)
        self.catalogue(item(MANBO, converter=True), item(DEFAULT, expired=True))
        for name in (MANBO.name, DEFAULT.name):
            with self.assertRaises(ValueError):
                resolve_voice(name, root=self.root)
        self.assertNotIn(DEFAULT.name, [v["name"] for v in voice_menu(root=self.root)["options"]])

    def test_converter_only_never_becomes_an_offered_reader(self):
        self.catalogue(item(DEFAULT, converter=True))
        self.assertNotIn(DEFAULT.name, [v["name"] for v in voice_menu(root=self.root)["options"]])
        with self.assertRaises(ValueError):
            resolve_voice(DEFAULT.name, root=self.root)

    def test_same_name_versions_require_id_even_with_a_free_option(self):
        entries = [item(v) for v in (DEFAULT, PRESETS[-1])]
        for entry in entries:
            entry["common_attr"]["title"] = "重名"
        self.catalogue(*entries)
        self.assertEqual(narrator_status(self.root, name="重名")["status"], "ambiguous")
        with self.assertRaises(ValueError):
            resolve_voice("重名", root=self.root)
        self.assertEqual(resolve_voice("重名#"+DEFAULT.resource_id, root=self.root).speaker, DEFAULT.speaker)

    def test_matching_readback_is_required_for_every_identity(self):
        self.assertEqual(draft_speaker({"tone_name": DEFAULT.name, "tone_effect_id": DEFAULT.resource_id}),
                         DEFAULT.speaker)
        self.assertEqual(draft_speaker({"tone_speaker": LEGACY_VOICE}, MANBO), LEGACY_VOICE)
        for value in ({"tone_name": DEFAULT.name}, {"tone_speaker": LEGACY_VOICE},
                      {"tone_speaker": DEFAULT.speaker, "is_voice_conversion": True},
                      {"tone_speaker": DEFAULT.speaker, "tone_name": MANBO.name},
                      {"tone_speaker": DEFAULT.speaker, "voice_type": MANBO.speaker},
                      {"tone_speaker": DEFAULT.speaker, "resource_id": VC_RESOURCE}):
            with self.subTest(value=value), self.assertRaises(ValueError):
                draft_speaker(value)

    def test_handoff_and_reimport_keep_selected_voice_without_autoconfirmation(self):
        lines = ["为这条测试写的新文案。"]
        for tone in (DEFAULT, PRESETS[3], PRESETS[8], MANBO):
            reply = request_voice(None, self.root, lines, tone=tone)
            path = Path(reply["request_path"])
            pack = json.loads(path.read_text(encoding="utf-8"))
            self.assertNotIn("confirmed_by_editor", pack)
            self.assertEqual(pack["speaker"], tone.speaker)
            (self.root/"01.wav").touch()
            pack["confirmed_by_editor"] = True
            path.write_text(json.dumps(pack), encoding="utf-8")
            self.assertEqual(len(list(_pack_rows(path, lines, tone=tone))), 1)
            if tone != DEFAULT:
                with self.assertRaises(ValueError):
                    list(_pack_rows(path, lines))
