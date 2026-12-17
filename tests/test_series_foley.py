"""A licensed local sound follows the visible gesture even when the source has pre-roll."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
import wave

import numpy as np
from pydantic import ValidationError

from jianying_ai_mcp.production_graphics import ProductionError
from jianying_ai_mcp.series import _catalog, _sources
from jianying_ai_mcp.series_foley import _shape_contact, attached_cues, events, resolve_actions, resolve_labels, set_actions
from jianying_ai_mcp.series_recipes import Intake, SeriesFacts, SoundSample
from jianying_ai_mcp.series_scene_review import report_scenes, scene_state
from jianying_ai_mcp.speaker_edit import readback


class SoundTests(TestCase):
    def setUp(self):
        self.home = Path(self.enterContext(TemporaryDirectory())).resolve()
        bank = self.home/"stock_web"
        self.source = bank/"downloads"/("a"*32+".wav")
        self.receipt = bank/"candidates"/("a"*32+".json")
        self.source.parent.mkdir(parents=True)
        self.receipt.parent.mkdir()
        with wave.open(str(self.source), "wb") as wav:
            wav.setparams((1, 2, 24000, 0, "NONE", "NONE"))
            samples = np.zeros(24000, dtype="<i2")
            samples[7200:8400] = np.int16(14000*np.cos(np.arange(1200)*.1))
            samples[17999] = 31000  # Unrelated hit beyond the registered range.
            wav.writeframes(samples.tobytes())
        self.receipt.write_text(json.dumps(dict(candidate_id=self.source.stem, resource_key="123456",
                                                asset_type="sound", acquisition="official_audio_cdn")))
        digest = hashlib.sha256(self.source.read_bytes()).hexdigest()
        self.sample = dict(sha256=digest, start_ms=100, impact_ms=300, end_ms=600)
        self.asset = dict(source=str(self.source), rights="cleared", resource_key="123456", sample=self.sample)
        self.episode = dict(series="练习", episode="二", subject="器具", title="怎么拿稳器具",
                            source_subtitles=[dict(source_id="a", source="talk.mp4", transcript_srt_path="a.srt")])
        self.spec = dict(broll=[], beats=[dict(source="talk.mp4", caption=dict(transcript_srt_path="a.srt"),
                                                 sound_cues=[dict(source="snap.wav", purpose="原话重音",
                                                                  at=1.9, duration=.30, volume=.2)])],
                         speaker_edit=[dict(frames=[30, 300], continuous_framing=True, tags=[], illustrations=[
                             dict(topic=1, frames=[90, 219], move="alternatives", style="example",
                                  event=dict(action="pour", at=56))])])
        self.scene = self.spec["speaker_edit"][0]["illustrations"][0]
        self.audit = dict(modules={"accent": "987654"}, notes=[])

    def plan(self, bank=None, **overrides):
        if bank is None:
            bank = dict(shutter=self.asset, pour=self.asset)
        job = Intake(**self.episode, overrides=overrides, action_sounds=bank)
        inputs = set()
        set_actions(job, self.spec, self.audit, self.home, inputs)
        self.spec["series_dependencies"] = sorted(inputs)
        return self.spec["beats"][0]["sound_cues"]

    def sounds(self):
        return [dict(source=c["source"], start=round((1+c["at"])*1e6), duration=round(c["duration"]*1e6),
                     volume=c["volume"]) for c in self.spec["beats"][0]["sound_cues"]]

    def test_edit_to_the_contact_and_auditioned_range_without_doubling_a_word(self):
        before = self.source.read_bytes()
        cues = self.plan()
        self.assertEqual([round((c["at"]+1)*30) for c in cues], [84, 140])
        self.assertEqual([mark["impact"] for mark in self.scene["sound_marks"]], [90, 146])
        self.assertNotIn("accent", self.audit["modules"])
        self.assertNotIn("snap.wav", _sources(self.spec))
        self.assertTrue({str(self.source), str(self.receipt), *(c["source"] for c in cues)} <= _sources(self.spec))
        for c in cues:
            with wave.open(c["source"], "rb") as f:
                data = np.frombuffer(f.readframes(f.getnframes()), "<i2")
                self.assertEqual(np.argmax(np.abs(data)), 4800)
                self.assertLessEqual(c["volume"]*float(np.max(np.abs(data)))/32768, .181)
                self.assertEqual((len(data)*30)//f.getframerate(), 15)
                self.assertEqual(data[-1], 0)
        self.assertEqual(self.source.read_bytes(), before)
        sounds = self.sounds()
        resolve_actions([self.scene], sounds, 30)
        self.assertEqual(len(sounds), 2)
        audit = report_scenes({"illustrations": [self.scene]}, 300)
        self.assertEqual(audit["watch"][0]["sounds"][-1], dict(action="pour", at_s=4.867))
        self.assertNotIn(str(self.source), str(scene_state({"illustrations": [self.scene]})))

    def test_losing_the_picture_in_an_edit_only_withdraws_its_generated_hit(self):
        def cue(action):
            source = self.home / "production" / "series" / "job-fresh" / f"action-{action}.wav"
            return dict(source=str(source), purpose=f"动作声 {action}", at=1., duration=.3)

        sample, label, paper = (cue(name) for name in ("sample", "choice", "paper"))
        user = [dict(sample, purpose="人工提示"), dict(sample, source=str(self.home/"action-sample.wav")),
                dict(name="tick", at=.1)]
        cues = [sample, label, paper, *user]
        plans = [dict(tags=[dict(sound_marks=[dict(action="choice")])],
                      illustrations=[dict(sound_marks=[dict(action="paper")])])]
        warnings = []
        self.assertEqual(attached_cues(cues, plans, 0, warnings), [label, paper, *user])
        self.assertEqual(len(warnings), 1)
        self.assertIn("sample", warnings[0])
        self.assertEqual(attached_cues(cues, None, 0, []), user)
        self.assertEqual(attached_cues(cues, plans, 1, []), user)
        self.assertEqual(len(cues), 6)

    def test_denied_changed_unknown_unregistered_silent_and_bad_receipt_do_not_sound(self):
        for change in [dict(rights="denied"), dict(rights="unknown"), dict(sample=None),
                       dict(resource_key="999999"), dict(sample=dict(self.sample, sha256="0"*64)),
                       dict(sample=dict(self.sample, impact_ms=475)), dict(sample=dict(self.sample, end_ms=1200))]:
            self.assertEqual(len(self.plan(dict(shutter=dict(self.asset, **change)))), 1)
            self.assertNotIn("sound_marks", self.scene)
        self.receipt.write_text("{}")
        self.assertEqual(len(self.plan()), 1)
        self.assertFalse(list(self.home.glob("action-*.wav")))
        self.assertTrue(self.audit["notes"])

    def test_voice_only_missing_action_and_absent_illustrations(self):
        self.assertEqual(len(self.plan(sound="voice")), 1)
        self.assertEqual(len(self.plan(illustration_policy="legacy")), 1)
        self.scene.pop("event")
        self.assertEqual(len(self.plan(dict(pour=self.asset))), 1)
        self.spec["speaker_edit"][0]["illustrations"].clear()
        self.assertEqual(len(self.plan()), 1)
        self.assertFalse(list(self.home.glob("action-*.wav")))

    def test_orphan_removal_is_exact_and_late_changes_are_rejected(self):
        self.scene.update(move="open_room", style="workroom")
        self.plan(dict(fold=self.asset))
        real = self.sounds()
        which = next(i for i, clip in enumerate(real) if "action-" in clip["source"])
        for changes in [dict(volume=0), dict(duration=1), dict(start=0), dict(source="other.wav")]:
            altered = deepcopy(real)
            altered[which].update(changes)
            with self.assertRaises(ProductionError):
                resolve_actions([self.scene], altered, 30)
        self.scene["omitted"] = True
        resolve_actions([self.scene], real, 30)
        self.assertFalse(self.scene.get("sound_marks"))
        self.assertEqual([c["source"] for c in real], ["snap.wav"])

    def test_no_phantom_title_hit_if_caption_director_removed_the_title(self):
        plan, = self.spec["speaker_edit"]
        plan["tags"] = [dict(kind="action", at=170, end=214)]
        plan["illustrations"].clear()
        self.plan(dict(stamp=self.asset))
        audio = self.sounds()
        empty = deepcopy(audio)
        resolve_labels([plan], dict(marks=[]), empty, 30)
        self.assertEqual(len(empty), 1)
        report = dict(marks=[dict(kind="action", frames=[170, 214])])
        resolve_labels([plan], report, audio, 30)
        self.assertEqual(len(audio), 2)
        self.assertEqual(report_scenes(report, 300)["label_sounds"], [dict(action="stamp", at_s=5.8)])

    def test_moving_book_without_matching_colours_keeps_only_the_inset_and_its_original_audio(self):
        self.scene.pop("event")
        self.scene.update(move="sample", style="palette", sample_frame=18, purpose="palette")
        self.plan(dict(sample=self.asset))
        self.assertIn("sound_marks", self.scene)
        self.scene.update(fallback="取样点偏移")
        audio = self.sounds()
        resolve_actions([self.scene], audio, 30)
        self.assertEqual([c["source"] for c in audio], ["snap.wav"])
        report = report_scenes({"illustrations": [self.scene]}, 300, [dict(self.scene, reason="实物取色")])
        self.assertEqual(report["illustration_frames"], 129)
        cue, = report["watch"]
        self.assertEqual(cue["treatment"], "detail_portrait")
        for key in ("sounds", "reason", "color_s"):
            self.assertNotIn(key, cue)

    def test_specific_episode_denial_wins_over_shelf_and_no_agent_audio_design(self):
        table = self.home/"shelf.json"
        table.write_text(json.dumps(dict(version=1, illustrations=[], action_sounds=dict(pour=self.asset))))
        default = dict(self.episode, illustration_catalog_path=str(table))
        full, notes = _catalog(Intake(**default))
        self.assertFalse(notes)
        self.assertEqual(full.action_sounds["pour"].sample.impact_ms, 300)
        locked, _ = _catalog(Intake(**default, action_sounds=dict(pour=dict(self.asset, rights="denied"))))
        self.assertEqual(locked.action_sounds["pour"].rights, "denied")
        with self.assertRaises(ValidationError):
            SeriesFacts(content_type="demo", facts=[], action_sounds={})
        with self.assertRaises(ValidationError):
            Intake(**default, action_sounds={"whoosh": self.asset})
        with self.assertRaises(ValidationError):
            SoundSample(**dict(self.sample, impact_ms=600))

    def test_contacts_are_sparse_and_cannot_be_derived_from_caption_frequency(self):
        start = 300
        for move, expected in (("pin", []), ("join", [("paper", 300)]), ("open_room", [("fold", 321)]),
                               ("shift_desk", [("slide", 306)]), ("sample", [("sample", 325)]), ("detail", [])):
            self.assertEqual(list(events(dict(move=move, frames=[start, 420], sample_frame=18))), expected)
        self.assertEqual(list(events(dict(kind="choice", at=0, end=78, stagger=3))), [("choice", 7)])

    def test_native_audio_readback_checks_gain_and_preserves_the_stem_count(self):
        clip = dict(source="action-fold.wav", start=0, duration=400000, source_start=0, source_duration=400000,
                    volume=.08)
        manifest = dict(tracks=[dict(type="audio", name="音效 1", segments=[clip])])
        segment = dict(material_id="snd", volume=.08, source_timerange=dict(start=0, duration=400000),
                       target_timerange=dict(start=0, duration=400000))
        content = dict(materials=dict(audios=[dict(id="snd", path=clip["source"])]),
                       tracks=[dict(name="音效 1", segments=[segment])])
        counts = readback(content, manifest)
        self.assertEqual((counts["stems"], counts["action_sounds"]), (0, 1))
        segment["volume"] = 0.
        with self.assertRaisesRegex(ValueError, "音量"):
            readback(content, manifest)

    def test_known_contacts_lift_only_the_attack_and_keep_the_late_peak_safe(self):
        for action, lift in (("choice", 1.64), ("pour", 1.84)):
            signal = np.full((24000, 2), .125, np.float32)
            signal[18000] = [.9, -.9]
            before = signal.copy()
            gain = _shape_contact(action, signal, 24000, .18)
            self.assertAlmostEqual(gain, .18*lift)
            np.testing.assert_allclose(signal[:2400], before[:2400])
            np.testing.assert_allclose(signal[12000:]*gain, before[12000:]*.18, atol=1e-7)
            self.assertLessEqual(np.abs(signal).max()*gain, .18)
            signal[1, 1] = -1.
            self.assertLessEqual(_shape_contact(action, signal, 24000, .4), .18)
