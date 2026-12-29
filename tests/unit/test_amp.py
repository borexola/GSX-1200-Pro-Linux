# SPDX-License-Identifier: GPL-2.0-only
"""The imitation amp, compared with what was recorded from real amps (github.com/Aladex/epos-gsx, issue 1)."""
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests" / "vm")]
from fake_gsx import DESCRIPTORS, TABLE, VOL_DOWN, VOL_UP, Amp      # noqa: E402


class Ring(unittest.TestCase):
    def answer(self, amp, percent, now):
        return [amp.set_volume(ch, TABLE[percent], now) for ch in (1, 2)][-1]

    def test_one_detent_is_two_percent(self):
        for model in ("measured", "strict", "display"):
            amp = Amp(model)
            self.answer(amp, 50, 0)
            self.assertEqual(amp.detent(1, 1.0), VOL_UP)
            self.assertIsNone(self.answer(amp, 52, 1.01))
            self.assertIsNone(amp.tick(2.0))
            self.assertEqual((amp.display(), amp.turning), ("52", False))

    def test_a_wrong_answer_is_corrected(self):
        """The reason for all this: with other steps than its own the ring asks again and again."""
        amp = Amp("measured")
        self.answer(amp, 50, 0)
        amp.detent(-1, 1.0)
        self.answer(amp, 45, 1.01)              # GNOME's step of 5 %
        self.assertEqual(amp.tick(1.2), VOL_UP)

    def test_display(self):
        amp = Amp()
        for percent, shown in ((100, "99"), (99, "99"), (51, "52"), (2, "2"), (1, "2")):
            self.answer(amp, percent, 0)
            self.assertEqual(amp.display(), shown)
        amp.set_mute(1, 0)
        self.assertEqual(amp.display(), "--")

    def test_starts_loud(self):
        amp = Amp()
        self.assertGreater(amp.loudness(), -512)

    def test_descriptors(self):
        self.assertEqual(DESCRIPTORS[8:12].hex(), "9513a100")
        total = int.from_bytes(DESCRIPTORS[20:22], "little")
        self.assertEqual(len(DESCRIPTORS), 18 + total)
        at = 18
        while at < len(DESCRIPTORS):
            self.assertGreater(DESCRIPTORS[at], 1)
            at += DESCRIPTORS[at]
        self.assertEqual(at, len(DESCRIPTORS))


if __name__ == "__main__":
    unittest.main()
