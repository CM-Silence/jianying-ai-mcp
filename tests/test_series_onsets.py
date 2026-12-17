from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

import numpy as np

from jianying_ai_mcp.series_onsets import _quiet_window, apply_onsets, question_onsets


class FollowupTiming(TestCase):
    def setUp(self):
        self.cues = [
            dict(text="列出几种方式。", start_ms=300, end_ms=1800),
            dict(text="那什么时候适合合租呢？", start_ms=1800, end_ms=3820,
                 words=[dict(text="那", start_ms=1800, end_ms=2460),
                        dict(text="什么", start_ms=2460, end_ms=2800)]),
        ]
        self.samples = np.concatenate([np.full(4*320, .1), np.zeros(26*320), np.full(65*320, .15)])
        self.decode = self.enterContext(patch("jianying_ai_mcp.series_onsets._decode_audio", return_value=self.samples))
        self.model = self.enterContext(patch("jianying_ai_mcp.series_onsets._load_model"))
        self.enterContext(patch("jianying_ai_mcp.series_onsets.model_options",
                                return_value={"model": "local", "model_revision": (), "beam_size": 5}))
        self.result = SimpleNamespace(text="那什么时候适合合租呢", avg_logprob=-.2, no_speech_prob=.02, words=[
            SimpleNamespace(word="那", start=0.), SimpleNamespace(word="什么", start=.21)])
        self.model.return_value.transcribe.return_value = ([self.result], None)

    def run_check(self):
        return question_onsets(Path("ffmpeg"), "clip.mp4", self.cues)

    def test_requires_a_real_quiet_edit_and_independent_full_reading(self):
        original = deepcopy(self.cues)
        changes = self.run_check()
        self.assertEqual(self.cues, original)
        self.assertEqual(len(changes), 1)
        self.model.assert_called_once_with("local", (), False)
        options = self.model.return_value.transcribe.call_args.kwargs
        self.assertFalse(options["condition_on_previous_text"])
        self.assertNotIn("initial_prompt", options)
        self.assertEqual((changes[0]["original_ms"], changes[0]["start_ms"]), (1800, 2260))
        apply_onsets(self.cues, changes)
        self.assertEqual(self.cues[1]["words"][0]["start_ms"], 2260)
        self.assertEqual(self.cues[1]["asr_start_ms"], 1800)
        self.assertEqual(self.cues[1]["end_ms"], original[1]["end_ms"])
        self.assertEqual(self.cues[0], original[0])
        self.assertEqual(self.cues[1]["words"][1:], original[1]["words"][1:])
        original[1]["text"] += "更正"
        with self.assertRaises(ValueError):
            apply_onsets(original, changes)

    def test_no_movement_on_a_missing_syllable_low_confidence_or_shifted_second_word(self):
        self.result.text = "什么时候适合合租呢"
        self.assertFalse(self.run_check())
        self.result.text = self.cues[1]["text"]
        self.result.avg_logprob = -.85
        self.assertFalse(self.run_check())
        self.result.avg_logprob = -.2
        self.result.words[1].start = .4
        self.assertFalse(self.run_check())
        self.model.side_effect = RuntimeError("model unavailable")
        self.assertFalse(self.run_check())

    def test_do_not_decode_an_ordinary_pause_or_an_untimed_syllable(self):
        self.cues[0]["end_ms"] -= 250
        self.assertFalse(self.run_check())
        self.cues[0]["end_ms"] += 250
        self.cues[1]["words"][0]["end_ms"] -= 400
        self.assertFalse(self.run_check())
        self.decode.assert_not_called()

    def test_music_impulse_and_no_signal_are_not_safe_windows(self):
        for raw in [np.full(16000, .1), np.zeros(16000), np.full(16000, np.nan)]:
            self.assertIsNone(_quiet_window(raw, 1800, 2460))
        self.samples[31*320:] = 0
        self.assertIsNone(_quiet_window(self.samples, 1800, 2460))
