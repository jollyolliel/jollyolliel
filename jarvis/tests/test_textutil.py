import unittest
from helpers import ROOT  # noqa: F401
from jarvisd.textutil import clean_for_speech, extract_links


class TextTests(unittest.TestCase):
    def test_speech_cleanup(self):
        t = clean_for_speech("## Plan\n- **Buy** milk\n- see [docs](https://x.io/a)\n```py\nprint(1)\n```\nDone: https://claude.ai/artifact/abc.")
        self.assertNotIn("http", t)
        self.assertNotIn("**", t)
        self.assertIn("Buy milk", t)
        self.assertIn("code omitted", t)

    def test_underscores_in_names_survive(self):
        self.assertIn("dice_roll.py", clean_for_speech("see dice_roll.py now"))

    def test_truncates_on_sentence(self):
        t = clean_for_speech("One. " * 400, limit=100)
        self.assertLess(len(t), 160)
        self.assertTrue(t.endswith("short version."))

    def test_links(self):
        self.assertEqual(extract_links("a https://a.io/x. and (https://b.io/y) https://a.io/x"),
                         ["https://a.io/x", "https://b.io/y"])
