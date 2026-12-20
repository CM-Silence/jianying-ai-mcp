"""The optional shelf can illustrate a fact but cannot supply or change that fact."""
from dataclasses import replace
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from jianying_ai_mcp.series_recipes import Clip, Intake, Overrides, Source
from jianying_ai_mcp.series_stock import SHELF, _cached, _eligible, _matches, _pinned, enrich, pin_library


def clip(role, *lines, breaks=()):
    source = Source(source_id="s1", source="private.mp4", transcript_srt_path="private.srt")
    return Clip(role, source, 1, len(lines), "".join(lines), 0, 180,
                [{"text": line} for line in lines], subtopics=breaks)


def candidate(key):
    item = SHELF[key]
    return {"candidate_id": "a"*32, "resource_key": item.key, "asset_type": item.kind,
            "collection": "keyword", "commercial_marked": True, "query": item.query,
            **({"acquisition": "official_download", "business_scope": ["剪映"]} if item.kind == "video"
               else {"acquisition": "official_audio_cdn", "commercial_scope": 2})}


class SeriesStockTest(unittest.TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.settings = SimpleNamespace(work_root=Path(tmp.name))
        self.job = Intake(series="本期", episode="试编", title="内部标题", subject="设计师", batch_id="0"*32,
                          batch_rights="local_edit", include_jianying=True,
                          required_terms={"claim": ["甲方定方案", "团队做图"]})
        self.claim = clip("claim", "设计师建议甲方定方案", "团队做图", "返工少一些")
        self.context = clip("evidence", "忙季的时候", "几个设计师一起赶工", "平时的时候", "日常维护",
                            breaks=(3,))
        self.audit = {"modules": {"picture": "camera", "motion": "speaker", "sound": "voice"},
                      "notes": [], "timeline": [{"frames": [0, 900]}]}
        self.spec = {}
        self.audit["source_policy"] = {"library": "pinned", "snapshot": "a"*64}

    def test_permission_and_identity_require_positive_evidence(self):
        for name in ("drawing", "music", "tap"):
            row, asset = candidate(name), SHELF[name]
            self.assertTrue(_eligible(row, asset))
            for update in ({"commercial_marked": False}, {"resource_key": "wrong"}, {"candidate_id": "../sample"},
                           {"acquisition": "preview_only"}, {"business_scope": "非剪映", "commercial_scope": None}):
                self.assertFalse(_eligible({**row, **update}, asset))
            self.assertFalse(_eligible(None, asset))

    def fixture(self, key, number):
        root = self.settings.work_root / "stock_web"
        for folder in ("downloads", "candidates", "episode_shelf"):
            (root/folder).mkdir(parents=True, exist_ok=True)
        row = dict(candidate(key), candidate_id=f"{number:032x}", preview_frame="private-path",
                   other_data="never-copy", url="sensitive-address")
        cid = row["candidate_id"]
        content = f"fixture-{key}".encode()
        asset = replace(SHELF[key], digest=sha256(content).hexdigest())
        ext = ".mp4" if asset.kind == "video" else ".wav"
        (root/"downloads"/(cid+ext)).write_bytes(content)
        for name in ("candidates/"+cid, "episode_shelf/"+asset.key):
            (root/(name+".json")).write_text(json.dumps(row), encoding="utf8")
        return asset

    @patch("jianying_ai_mcp.series_search.get_web_stock", side_effect=AssertionError)
    @patch("jianying_ai_mcp.series_search.search_web_stock", side_effect=AssertionError)
    def test_frozen_media_cross_workspaces_without_projects_or_browser(self, search, download):
        home = self.settings.work_root/"runtime"
        self.enterContext(patch.dict("os.environ", {"JIANYING_RUNTIME_HOME": str(home)}))
        media = {key: self.fixture(key, i) for i, key in enumerate(("brief", "drawing", "paper", "music"))}
        self.enterContext(patch.dict(SHELF, media))
        root = self.settings.work_root/"stock_web"
        (root/"downloads"/"raw-footage.mp4").write_bytes(b"private")
        identity = pin_library(root)
        self.assertEqual(identity, pin_library(root))
        cache = _pinned(identity, media["brief"]).parents[2]
        self.assertEqual(len(list((cache/"stock_web"/"downloads").iterdir())), 4)
        for file in cache.rglob("*.json"):
            self.assertNotRegex(file.read_text(encoding="utf8"), "private|sensitive|never-copy")
        self.audit["source_policy"] = {"library": "pinned", "snapshot": identity}
        # A different, empty work root must be sufficient.
        other = SimpleNamespace(work_root=self.settings.work_root/"empty")
        got = enrich(other, self.job, [self.claim], self.audit, self.spec)
        self.assertEqual(len(got.illustrations), 2)
        self.assertIn("paper", got.action_sounds)
        self.assertTrue(got.music)
        self.assertTrue(all(Path(i.source).is_relative_to(cache) for i in got.illustrations))
        with self.assertRaisesRegex(ValueError, "未包含"):
            _pinned(identity, SHELF["tap"])
        # A corrupt half retires the whole pair, not the rest of the mix.
        _pinned(identity, media["drawing"]).write_bytes(b"changed")
        got = enrich(other, self.job, [self.claim], self.audit, self.spec)
        self.assertFalse(got.illustrations)
        self.assertFalse(got.action_sounds)
        self.assertTrue(got.music)
        (cache/"manifest.json").write_text("{}", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "清单已变更"):
            _pinned(identity, media["brief"])
        search.assert_not_called()
        download.assert_not_called()

    def test_invalid_library_never_pins_unknown_media_or_changed_content(self):
        root = self.settings.work_root/"stock_web"
        with self.assertRaises(ValueError):
            pin_library(root)
        self.fixture("brief", 1)
        with self.assertRaisesRegex(ValueError, "指纹"):
            pin_library(root)

    def test_unpinned_jobs_cannot_fall_back_to_fixed_media(self):
        for policy in ({}, {"library": "search"}, {"library": "disabled"}, {"library": "pinned"}):
            self.audit["source_policy"] = policy
            self.assertIs(enrich(self.settings, self.job, [self.claim], self.audit, self.spec), self.job)
            self.assertNotIn("stock", self.audit)

    def test_legacy_cache_is_read_only_and_rechecks_permissions_queries_and_content(self):
        item = self.fixture("drawing", 4)
        root = self.settings.work_root/"stock_web"
        path, _ = _cached(root, item)
        receipt = root/"candidates"/(path.stem+".json")
        row = json.loads(receipt.read_text(encoding="utf8"))
        for change in ({"query": "other"}, {"collection": "favorites"}, {"asset_type": "audio"},
                       {"commercial_marked": False}, {"candidate_id": "b"*32}):
            receipt.write_text(json.dumps({**row, **change}), encoding="utf8")
            with self.assertRaises(ValueError):
                _cached(root, item)
        receipt.write_text(json.dumps(row), encoding="utf8")
        path.write_bytes(b"changed")
        with self.assertRaises(ValueError):
            _cached(root, item)

    @patch("jianying_ai_mcp.series_stock._pinned")
    def test_only_complete_sets_and_explicit_sound_choices(self, acquire):
        acquire.side_effect = lambda _, item: Path(item.key)
        got = enrich(self.settings, self.job, [self.claim, self.context, clip("condition", "配色要统一")],
                     self.audit, self.spec)
        self.assertEqual([a.explains.kind for a in got.illustrations],
                         ["division", "division", "setting", "setting", "palette"])
        self.assertEqual(list(got.action_sounds), ["paper", "fold", "slide", "sample"])
        self.assertEqual(self.spec["bgm"]["source"], SHELF["music"].key)
        self.assertLess(self.spec["bgm"]["duck_volume"], self.spec["bgm"]["volume"])
        self.assertEqual(self.job.illustrations, [])
        self.job.overrides = Overrides(sound="voice")
        acquire.side_effect = [Path("brief.mp4"), ValueError("unavailable")]
        got = enrich(self.settings, self.job, [self.claim], self.audit, {})
        self.assertEqual(got, self.job)
        self.assertTrue(self.audit["notes"])

    @patch("jianying_ai_mcp.series_stock._pinned", side_effect=AssertionError)
    def test_never_replace_editor_or_protected_demo(self, acquire):
        for update in ({"overrides": Overrides(picture="camera")}, {"illustration_catalog_path": "manual.json"},
                       {"overrides": Overrides(illustration_policy="legacy")}):
            job = self.job.model_copy(update=update)
            self.assertIs(enrich(self.settings, job, [self.claim], self.audit, self.spec), job)
        self.audit["modules"]["picture"] = "operation"
        self.assertIs(enrich(self.settings, self.job, [self.claim], self.audit, self.spec), self.job)
        acquire.assert_not_called()

    def test_require_actual_speech_not_only_title_or_negated_keywords(self):
        for wrong in (clip("condition", "配色要统一"), clip("condition", "设计师不需要统一配色"),
                      clip("claim", "设计师定方向", "团队做图", "返工少一些"),
                      clip("evidence", "忙季的时候", "几个设计师不能一起赶工", "平时的时候", "日常维护",
                           breaks=(3,)),
                      clip("evidence", "忙季的时候", "几个设计师一起赶工", "平时的时候", "日常维护")):
            self.assertEqual(list(_matches(self.job, [wrong])), [])
