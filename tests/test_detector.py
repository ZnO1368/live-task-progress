import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))

import tw


class DetectorTests(unittest.TestCase):
    def make(self, text):
        d = tw.Detector()
        d.feed(text.encode("utf-8"))
        return d.snapshot()

    def test_percent(self):
        s = self.make("Downloading... 62% done")
        self.assertAlmostEqual(s["frac"], 0.62)
        self.assertEqual(s["detail"], "62%")

    def test_percent_over_100_ignored(self):
        s = self.make("CPU 200% usage")
        self.assertIsNone(s["frac"])

    def test_bytes_ratio_and_speed(self):
        s = self.make("140 MB / 400 MB  at 8.0 MB/s")
        self.assertAlmostEqual(s["frac"], 0.35, places=3)
        self.assertIsNotNone(s["speed"])

    def test_items_ratio(self):
        s = self.make("Processed 3/10 条已处理")
        self.assertAlmostEqual(s["frac"], 0.3)

    def test_of_ratio(self):
        s = self.make("step 3 of 10")
        self.assertAlmostEqual(s["frac"], 0.3)

    def test_bare_ratio_requires_denominator_10(self):
        self.assertIsNone(self.make("version 1/2")["frac"])
        self.assertAlmostEqual(self.make("5/20 files")["frac"], 0.25)

    def test_last_candidate_wins(self):
        s = self.make("10%\n50%\n")
        self.assertAlmostEqual(s["frac"], 0.5)

    def test_speed_only(self):
        s = self.make("12.5 KB/s")
        self.assertIsNone(s["frac"])
        self.assertIsNotNone(s["speed"])


if __name__ == "__main__":
    unittest.main()
