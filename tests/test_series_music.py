"""Local signal and native-track checks. Test signals are never used in edits."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from jianying_ai_mcp import series_music as music


class SeriesMusic(TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.settings = SimpleNamespace(work_root=self.root, ffmpeg_exe="ffmpeg")
        self.spec = {"bgm": {"source": "song.wav", "volume": .16, "duck_volume": .08}}
        self.audit = {"timeline": [{"frames": [0, 900], "audio": {
            "integrated_lufs": -23, "single_active_channel": "left", "gain": 1.}}], "notes": []}
        self.levels = self.enterContext(patch.object(music, "dialogue_levels"))
        self.levels.return_value = {"integrated_lufs": -16., "true_peak_dbtp": -3.}

    def test_program_gain_accounts_for_mono_duplication_and_input_volume(self):
        music.balance(self.settings, self.spec, self.audit)
        report = self.audit["music_mix"]
        self.assertEqual(report["status"], "balanced")
        self.assertEqual(report["voice_lufs"], -20.)
        self.assertEqual(report["ducked_lufs"], -31.5)
        self.assertAlmostEqual(self.spec["bgm"]["duck_volume"], 10**(-15.5/20), places=3)
        self.levels.assert_called_once_with(self.settings, "song.wav", 0, 30.)
        self.audit["timeline"][0]["audio"].update(gain=2)
        music.balance(self.settings, self.spec, self.audit)
        self.assertEqual(self.audit["music_mix"]["target_lufs"], -29.)

    def test_peak_limit_and_missing_measurement(self):
        self.levels.return_value.update(integrated_lufs=-30., true_peak_dbtp=-1.)
        music.balance(self.settings, self.spec, self.audit)
        self.assertEqual(self.audit["music_mix"]["status"], "peak_limited")
        self.assertLessEqual(self.spec["bgm"]["volume"], .2)
        before = self.spec["bgm"].copy()
        self.levels.side_effect = ValueError("无响度")
        music.balance(self.settings, self.spec, self.audit)
        self.assertEqual(self.audit["music_mix"]["status"], "unmeasured")
        self.assertEqual(self.spec["bgm"], before)

    def signals(self):
        rng = np.random.default_rng(7)
        return (rng.standard_normal((music._RATE*2, 2)).astype("f")*.025,
                rng.standard_normal((music._RATE*2, 1)).astype("f")*.16)

    def test_side_channel_finds_stereo_bed_under_voice_and_rejects_silence_or_wrong_song(self):
        song, voice = self.signals()
        lagged = np.roll(song, 120, axis=0) + voice
        hit = music._match(song, lagged)
        self.assertEqual(hit["channel"], "side")
        self.assertEqual(hit["lag_ms"], 10)
        for absent in (song*0, song*0+voice, song*.01+voice, song[::-1]+voice, np.roll(song, 2000, axis=0)):
            self.assertIsNone(music._match(song, absent))
        self.assertIsNone(music._match(song[:200], lagged[:200]))
        mono = np.repeat(song[:, :1], 2, axis=1)
        self.assertEqual(music._match(mono, mono+voice)["channel"], "mid")

    def draft(self):
        path = self.root/"background-music.wav"
        path.touch()
        span = {"start": 0, "duration": 30_000_000}
        self.segment = {"volume": 1., "material_id": "bed", "source_timerange": span.copy(),
                        "target_timerange": span.copy()}
        self.doc = {"tracks": [{"type": "audio", "name": "配乐", "segments": [self.segment]}],
                    "duration": span["duration"], "materials": {"audios": [{"id": "bed", "path": str(path)}]}}
        self.levels.return_value = {"integrated_lufs": -31.}

    def check(self):
        (self.root/"draft_content.json").write_text(json.dumps(self.doc), encoding="utf8")
        return music.check_export(self.settings, self.root, "native.mp4", {"voice_lufs": -20.})

    def test_checks_three_intervals_of_this_export_and_flags_missing_tail_and_too_quiet_mix(self):
        self.draft()
        song, voice = self.signals()
        with patch.object(music, "_samples") as decode:
            decode.side_effect = [song, song+voice]*3
            result = self.check()
            self.assertEqual(result["status"], "present")
            self.assertEqual([r["at_s"] for r in result["probes"]], [0., 11.5, 23.])
            self.segment["source_timerange"]["duration"] -= 333
            self.segment["speed"] = (30_000_000-333)/30_000_000
            decode.side_effect = [song, song+voice]*3
            self.assertEqual(self.check()["status"], "present")
            decode.side_effect = [song, song+voice]*2 + [song, song*0+voice]
            self.assertEqual(self.check()["status"], "review")
            self.levels.return_value["integrated_lufs"] = -40.
            decode.side_effect = [song, song+voice]*3
            self.assertEqual(self.check()["status"], "review")

    def test_missing_muted_shortened_and_replaced_tracks_are_not_proof_of_music(self):
        with patch.object(music, "_samples", side_effect=AssertionError):
            for changes in ({"volume": 0}, {"visible": False}, {"speed": .999},
                            {"target_timerange": {"start": 0, "duration": 1000000}},
                            {"source_timerange": {"start": 1}}):
                self.draft()
                self.segment.update(changes)
                self.assertEqual(self.check()["status"], "review")
            self.draft()
            self.doc["tracks"].clear()
            self.assertEqual(self.check()["status"], "review")
            self.draft()
            self.levels.return_value["integrated_lufs"] = None
            self.assertEqual(self.check()["status"], "review")
            self.draft()
            self.doc["materials"]["audios"][0]["path"] = str(self.root.parent/"background-music.wav")
            self.assertEqual(self.check()["status"], "review")
