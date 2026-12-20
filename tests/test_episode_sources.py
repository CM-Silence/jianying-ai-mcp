"""Only the machine owner grants defaults. The input directory cannot grant itself access."""
from __future__ import annotations

import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from jianying_ai_mcp.asset_batch import analyze_media_batch
from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.episode_sources import checked_policy, configure, source_policy
from jianying_ai_mcp.series_scene_review import source_report


class SourcePolicyTest(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory())).resolve()
        self.home = self.root / "attached"
        self.enterContext(patch.dict("os.environ", {"JIANYING_RUNTIME_HOME": str(self.home)}))
        self.film = self.root / "原片"
        self.other = self.root / "原片-其他"
        for d in (self.film, self.other):
            d.mkdir()
        self.one = self.film / "01.mp4"
        self.two = self.film / "more" / "02.mp4"
        self.two.parent.mkdir()
        for file in (self.one, self.two, self.other / "01.mp4"):
            file.touch()

    def test_owner_scope_needs_one_directory_no_name_based_inference(self):
        (self.film / "episode-sources.json").write_text(
            json.dumps({"version": 1, "projects": {str(self.film): None}}), encoding="utf8")
        self.assertEqual(source_policy([self.one], None)["library"], "disabled")
        configure(["allow", str(self.film)])
        self.assertEqual(source_policy([self.two, self.one], None),
                         {"origin": "project", "source_scope": "workflow", "library": "search"})
        for mix in ([], [self.other / "01.mp4"], [self.one, self.other / "01.mp4"]):
            self.assertEqual(source_policy(mix, None)["source_scope"], "provided_only")
        self.assertIn("provided_only", source_policy([self.one], False)["notice"])
        self.assertEqual(source_policy([self.one], False)["library"], "disabled")
        self.assertEqual(source_policy([self.other / "01.mp4"], True)["origin"], "request")
        self.assertEqual(configure(["forget", str(self.film)])["projects"], {})
        self.assertEqual(source_policy([self.one], None)["origin"], "default")

    def test_reject_relative_or_entire_drive_defaults_and_invalid_registry(self):
        for name in (".", str(self.film.anchor), str(self.one), str(self.root / "missing"), "//share/ext"):
            with self.subTest(name=name), self.assertRaises(ValueError):
                configure(["allow", name])
        self.home.mkdir()
        (self.home / "episode-sources.json").write_text(
            json.dumps({"version": 1, "projects": {str(self.film): "../images"}}), encoding="utf8")
        with self.assertRaisesRegex(ValueError, "素材包"):
            source_policy([self.one], None)

    def test_revocation_and_changed_snapshot_cannot_open_a_network_fallback(self):
        with patch("jianying_ai_mcp.series_stock.pin_library", return_value="a"*64):
            configure(["allow", str(self.film), "--pin-from", str(self.other)])
        p = source_policy([self.one], None)
        self.assertEqual(p["library"], "pinned")
        self.assertEqual(source_policy([self.one], True)["snapshot"], "a"*64)
        self.assertNotIn("snapshot", source_policy([self.one], False))
        saved = {"local_edit": {"include_jianying": True}, "source_policy": p,
                 "sources": [{"media_path": str(self.one)}]}
        self.assertEqual(checked_policy(saved), p)
        for changed in ({**saved, "local_edit": {"include_jianying": False}},
                        {**saved, "sources": [{"media_path": str(self.other / "01.mp4")}]},
                        {**saved, "source_policy": {**p, "snapshot": "b"*64}}):
            with self.assertRaises(ValueError):
                checked_policy(changed)
        configure(["forget", str(self.film)])
        with self.assertRaisesRegex(ValueError, "重新进料"):
            checked_policy(saved)
        configure(["allow", str(self.film)])
        with self.assertRaisesRegex(ValueError, "重新进料"):
            checked_policy(saved)
        self.assertEqual(checked_policy({"local_edit": {"include_jianying": False}})["library"], "disabled")

    def test_nested_or_mixed_directories_do_not_expand_offline_access(self):
        configure(["allow", str(self.film)])
        with patch("jianying_ai_mcp.series_stock.pin_library", return_value="b"*64):
            configure(["allow", str(self.two.parent), "--pin-from", str(self.other)])
        self.assertEqual(source_policy([self.two], None)["library"], "pinned")
        self.assertEqual(source_policy([self.one], None)["library"], "search")
        for allowed in (None, False, True):
            for unrelated in (self.one, self.other / "01.mp4"):
                mixed = source_policy([self.two, unrelated], allowed)
                self.assertEqual(mixed["library"], "disabled")
                self.assertNotIn("snapshot", mixed)

    def test_batch_gate_handles_legacy_restriction_and_stable_file_order(self):
        configure(["allow", str(self.film)])
        settings = Settings(self.root/"drafts", self.root/"work", None)
        info = {"type": "video", "has_audio": False}
        with (patch("jianying_ai_mcp.asset_batch.parse_media_info", return_value={"media_info": info}),
              patch("jianying_ai_mcp.series_search.search_web_stock", side_effect=AssertionError)):
            def analyze(paths, **kwargs):
                return analyze_media_batch(settings, list(map(str, paths)), max_preview_frames=0, **kwargs)
            inventory = analyze([self.two, self.one])
            self.assertNotIn("episode", inventory)
            self.assertNotIn("source_policy", json.loads(Path(inventory["catalog_path"]).read_bytes()))
            for options, allowed in (({}, True), ({"include_jianying": False}, False),
                                     ({"source_scope": "provided_only"}, False), ({"source_scope": "workflow"}, True)):
                result = analyze([self.two, self.one], episode_title="单次委托", **options)
                catalog = json.loads(Path(result["catalog_path"]).read_bytes())
                self.assertEqual([s["media_path"] for s in catalog["sources"]], [str(self.one), str(self.two)])
                self.assertEqual(result["episode"]["include_jianying"], allowed)
                self.assertEqual(checked_policy(catalog), result["episode"]["source_policy"])
                self.assertEqual(result["episode"]["status"], "review_required")


class ReportTest(TestCase):
    def test_permission_match_asset_and_actual_screen_are_different_decisions(self):
        lock = {"recipe": "choice_first", "source_policy": {"library": "disabled"},
                "timeline": [{"frames": [1, 20]}], "modules": {"sound": "voice"}}
        def status(art=None):
            return source_report(lock, art or {}, True)["status"]
        self.assertEqual(status(), "provided_only")
        lock["source_policy"]["library"] = "search"
        self.assertEqual(status(), "unsupported")
        lock["library_groups"] = []
        self.assertEqual(status(), "editor_choice")
        lock["stock"] = {"assets": []}
        self.assertEqual(status(), "no_match")
        lock["library_groups"].append({"purpose": "division", "items": ["brief", "drawing"]})
        lock["stock"]["assets"].append({"item": "brief", "status": "unavailable"})
        self.assertEqual(status(), "unavailable")
        lock["stock"]["assets"][0]["status"] = "verified_file"
        self.assertEqual(status({"illustrations": [{"omitted": True}]}), "not_used")
        frame = {"frames": [1, 10], "sound_marks": [{"action": "fold", "impact": 5}]}
        self.assertEqual(status({"illustrations": [frame]}), "partial")
        report = {"illustrations": [frame, {"frames": [10, 20]}], "marks": [{"kind": "choice"}]}
        result = source_report(lock, report, True)
        self.assertEqual((result["status"], result["action_sounds"]), ("applied", ["fold"]))
        self.assertNotIn("edit_signature", source_report(lock, report, False))
        lock["timeline"][0].update(source_path="different-machine.mp4")
        self.assertEqual(result["edit_signature"], source_report(lock, report, True)["edit_signature"])
        lock["timeline"][0]["frames"][1] += 1
        self.assertNotEqual(result["edit_signature"], source_report(lock, report, True)["edit_signature"])
