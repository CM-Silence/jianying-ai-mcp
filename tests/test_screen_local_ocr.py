from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch, MagicMock

import numpy as np

from jianying_ai_mcp import screen_local_ocr as local
from jianying_ai_mcp.screen_evidence import _verify_words
from jianying_ai_mcp.setup_runtime import _screen_ocr


class LocalTextTest(TestCase):
    def test_no_model_means_no_download_and_no_implicit_success(self):
        with TemporaryDirectory() as tmp, patch.object(local, "model_dir", return_value=Path(tmp)/"models"), \
                patch.object(local, "urlopen") as fetch:
            self.assertFalse(local.confirms(np.zeros((16, 20, 3), np.uint8), "按钮"))
            self.assertFalse(_screen_ocr(False)["ready"])
            fetch.assert_not_called()
            fetch.return_value.__enter__.return_value.read.return_value = b"broken"
            self.assertFalse(_screen_ocr(True)["ready"])
            self.assertFalse(local.model_dir().exists())
            self.assertFalse(local.available())

    def test_ctc_keeps_repeated_digits_and_rejects_low_confidence(self):
        alphabet = ["", "0", ":", "8"]
        out = np.eye(len(alphabet))[[1, 1, 0, 1, 2, 1, 0, 1]]
        self.assertEqual(local._decode(out, alphabet), "00:00")
        self.assertEqual(local._decode(out*.7, alphabet), "")
        self.assertEqual(local._decode(out*0, alphabet), "")

    def test_only_the_selected_crop_is_eligible_and_no_ocr_content_is_returned(self):
        image = np.zeros((80, 180, 3), dtype=np.uint8)
        image[:, :70] = 137
        data = {"genre": "software", "blockers": []}
        with TemporaryDirectory() as tmp, patch("jianying_ai_mcp.screen_evidence.recognized", return_value=None), \
                patch("jianying_ai_mcp.screen_evidence.confirms", return_value=True) as check:
            _verify_words(Path(tmp), data, {4: ("保存", [image], (.5, .1, .4, .6))})
            self.assertEqual(check.call_args.args[0].max(), 0)
            self.assertEqual(check.call_args.args[1], "保存")
        self.assertEqual(data["ocr_fallback_hits"], [4])
        self.assertEqual(data["word_checks"]["4"], "hit")
        self.assertNotIn("保存", str(data))

    def test_query_must_occur_literally_and_no_edited_subtitle_can_confirm(self):
        with patch.object(local, "_models", return_value=MagicMock()), \
                patch.object(local, "_labels", return_value=["08:08"]):
            image = np.zeros((10, 80, 3), dtype=np.uint8)
            self.assertFalse(local.confirms(image, "00:00"))
            self.assertTrue(local.confirms(image, "08:08"))
