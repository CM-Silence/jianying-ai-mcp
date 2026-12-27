"""No network. Test tones exercise the transport, never a speaker or a delivery."""
from pathlib import Path
import json
import shutil
import tempfile
from types import SimpleNamespace
from unittest import TestCase, skipUnless
import wave

import numpy as np

from jianying_ai_mcp.config import Settings
from jianying_ai_mcp.screen_voice import VOICE, _draft_rows, _pack_rows, _trim_slot, read_voice, request_voice


def wav(path, samples):
    with wave.open(str(path), "wb") as writer:
        writer.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
        writer.writeframes(np.asarray(samples, dtype="<i2").tobytes())


def tone(n=24000, hz=630):
    return np.int16(4600*np.sin(np.arange(n)*(2*np.pi*hz/48000)))


class VoiceTest(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory())).resolve()
        self.config = Settings(self.root/"drafts", self.root/"work", None,
                               ffmpeg_exe=Path(shutil.which("ffmpeg") or "ffmpeg"))
        self.lines = ["这是第一句。", "这是第二句。"]
        self.facts = [SimpleNamespace(line=s) for s in [self.lines[0], "", self.lines[1]]]
        self.out = self.root/"out"
        self.out.mkdir()
        self.pack = self.root/"voice.json"
        self.info = {"provider": "jianying", "speaker": VOICE, "confirmed_by_editor": True,
                     "lines": [{"text": line, "file": f"{i+1:02d}.wav"} for i, line in enumerate(self.lines)]}

    def save(self):
        self.pack.write_text(json.dumps(self.info, ensure_ascii=False), encoding="utf-8")
        return str(self.pack)

    def test_handoff_is_text_only_and_does_not_pretend_to_be_verified(self):
        response = request_voice(self.config, self.root, [f.line for f in self.facts], make_draft=True)
        self.assertEqual(response["count"], 2)
        slots = json.loads(Path(response["request_path"]).read_text(encoding="utf-8"))
        self.assertEqual(slots["speaker"], VOICE)
        self.assertNotIn("confirmed_by_editor", slots)
        self.assertEqual(slots["lines"][1]["start_ms"], 5300)
        srt = Path(response["srt_path"]).read_text(encoding="utf-8")
        self.assertIn("00:00:05,300 --> 00:00:10,300", srt)
        draft = Path(response["text_draft"])/"draft_content.json"
        data = json.loads(draft.read_text(encoding="utf-8-sig"))
        self.assertEqual([r["type"] for r in data["tracks"]], ["text"])
        self.assertFalse(data["materials"]["videos"])
        self.assertFalse(data["materials"]["audios"])
        with self.assertRaisesRegex(ValueError, "核实"):
            read_voice(self.config, self.out, response["request_path"], self.facts)

    def test_unconfirmed_provider_wrong_voice_and_filename_escape_are_rejected(self):
        for update in ({"provider": "other"}, {"speaker": "fallback"}, {"confirmed_by_editor": 1},
                       {"lines": []}, {"lines": None}):
            self.pack.write_text(json.dumps({**self.info, **update}), encoding="utf-8")
            with self.subTest(update=update), self.assertRaises(ValueError):
                list(_pack_rows(self.pack, self.lines))
        for name in ["../x.wav", "C:/audio.wav", "https://example.com/file.wav", "test.mp4"]:
            self.info["lines"][0]["file"] = name
            self.save()
            with self.subTest(name=name), self.assertRaisesRegex(ValueError, "文件名"):
                list(_pack_rows(self.pack, self.lines))

    def test_native_speaker_segment_and_order_are_all_required(self):
        def seg(i, key):
            return {"target_timerange": {"start": i*1000000}, "source_timerange": {"start": 0, "duration": 500000},
                    "material_id": key+str(i)}
        clip = self.root/"single.wav"
        clip.touch()
        data = {"materials": {"audios": [{"id": f"a{i}", "tone_speaker": VOICE, "path": str(clip)} for i in range(2)],
                              "texts": [{"id": f"t{i}", "content": json.dumps({"text": line})}
                                        for i, line in enumerate(self.lines)]},
                "tracks": [{"type": "text", "segments": [seg(0, "t"), seg(1, "t")]},
                           {"type": "audio", "segments": [seg(1, "a"), seg(0, "a")]}]}
        def parse():
            self.pack.write_text(json.dumps(data), encoding="utf-8")
            return list(_draft_rows(self.pack, self.lines))
        self.assertEqual(len(parse()), 2)
        data["materials"]["audios"][0]["tone_speaker"] = "other"
        with self.assertRaisesRegex(ValueError, "音色"):
            parse()
        data["materials"]["audios"][0]["tone_speaker"] = VOICE
        data["tracks"][1]["segments"][0]["target_timerange"]["start"] = 1200000
        with self.assertRaisesRegex(ValueError, "时码"):
            parse()
        data["tracks"][1]["segments"].pop()
        with self.assertRaisesRegex(ValueError, "缺句"):
            parse()

    def test_trim_keeps_internal_pause_and_rejects_missing_or_cut_off_ends(self):
        quiet = np.zeros(12000, dtype=np.int16)
        sample = np.concatenate([quiet, tone(), quiet, tone(), quiet])
        take = _trim_slot(sample, 1)
        self.assertGreater(len(take), 60000)
        self.assertLess(len(take), len(sample))
        with self.assertRaisesRegex(ValueError, "缺音频"):
            _trim_slot(quiet, 1)
        with self.assertRaisesRegex(ValueError, "边界"):
            _trim_slot(tone(), 1)

    @skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_single_export_uses_real_pcm_lengths_not_slot_durations(self):
        self.info["aligned_audio"] = "audio.wav"
        self.info["lines"][0].update(start_ms=0, end_ms=1000)
        self.info["lines"][1].update(start_ms=1250, end_ms=2250)
        samples = np.zeros(108000, dtype=np.int16)
        samples[4800:28800] = tone()
        samples[64800:98400] = tone(33600, 920)
        wav(self.root/"audio.wav", samples)
        out = read_voice(self.config, self.out, self.save(), self.facts)
        self.assertEqual(out["verification"], "editor_confirmed")
        first, silent, last = out["takes"]
        self.assertIsNone(silent)
        self.assertIn(first["frames"], (20, 21))
        self.assertIn(last["frames"], (26, 27))
        self.assertEqual(first["source_sha256"], last["source_sha256"])
        self.assertNotEqual(first["pcm_sha256"], last["pcm_sha256"])
        self.info["lines"][1]["start_ms"] = 900
        self.save()
        with self.assertRaisesRegex(ValueError, "重叠"):
            list(_pack_rows(self.pack, self.lines))

    @skipUnless(shutil.which("ffmpeg"), "requires FFmpeg")
    def test_silence_duplicate_pcm_and_changed_files_block(self):
        self.save()
        wav(self.root/"01.wav", tone())
        wav(self.root/"02.wav", tone())
        with self.assertRaisesRegex(ValueError, "同一段音频"):
            read_voice(self.config, self.out, str(self.pack), self.facts)
        wave_folder = self.root/"silent"
        wave_folder.mkdir()
        wav(self.root/"01.wav", np.zeros(24000, np.int16))
        with self.assertRaisesRegex(ValueError, "静音"):
            read_voice(self.config, wave_folder, str(self.pack), self.facts)
        self.info["lines"][0]["sha256"] = "deadbeef"
        with self.assertRaisesRegex(ValueError, "已改变"):
            read_voice(self.config, self.out, self.save(), self.facts)
