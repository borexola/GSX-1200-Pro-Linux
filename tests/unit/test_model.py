# SPDX-License-Identifier: GPL-2.0-only
"""What the window shows, without a window; and the volume table in its three places."""
import re
import sys
import unittest
from dataclasses import replace
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path[:0] = [str(ROOT), str(ROOT / "tests" / "vm")]

import fake_gsx                                         # noqa: E402
from gsxcontrol import model                            # noqa: E402
from gsxcontrol.model import Latest, clean, on_the_amp, read    # noqa: E402
from tests import fake                                  # noqa: E402


class Table(unittest.TestCase):
    code = (ROOT / "driver" / "mixer_gsx1200.c").read_text()

    def test_driver_and_imitation_have_the_same_table(self):
        body = re.search(r"gsx_vol_table\[.*?\{(.*?)\}", self.code, re.S).group(1)
        self.assertEqual([int(n) for n in re.findall(r"-?\d+", body)], fake_gsx.TABLE)

    def test_table_rises_from_the_lowest_volume_to_0_db(self):
        table = fake_gsx.TABLE
        self.assertEqual((len(table), table[0], table[100]), (101, -18944, 0))
        self.assertEqual(sorted(set(table)), table)

    def test_db_scale_for_other_programs_is_right(self):
        """What alsamixer shows: within 0.13 dB, never falling, and small enough for alsa-lib."""
        items = [tuple(map(int, m)) for m in re.findall(
            r"^\t(\d+), (\d+), TLV_DB_SCALE_ITEM\((-?\d+), (\d+), 0\)", self.code, re.M)]
        self.assertEqual([i[0] for i in items], [0] + [i[1] + 1 for i in items[:-1]])
        self.assertEqual(items[-1][1], 100)
        self.assertLessEqual(len(items) * 6 * 4, 256)
        shown = [low + step * (p - first) for first, last, low, step in items for p in range(first, last + 1)]
        self.assertEqual(sorted(shown), shown)
        self.assertLess(max(abs(s / 100 - raw / 256) for s, raw in zip(shown, fake_gsx.TABLE)), 0.13)

    def test_start_volume(self):
        start = int(re.search(r"#define GSX_VOL_START\s+(\d+)", self.code).group(1))
        self.assertLess(fake_gsx.TABLE[start] / 256, -20)


class Display(unittest.TestCase):
    def test_the_window_shows_what_the_amp_shows(self):
        for percent in range(101):
            for muted in (False, True):
                amp = fake_gsx.Amp()
                amp.set_volume(1, fake_gsx.TABLE[percent], 0)
                amp.set_volume(2, fake_gsx.TABLE[percent], 0)
                amp.set_mute(int(muted or percent == 0), 0)
                shown = on_the_amp(read(fake.snapshot(percent, muted=muted)).main)
                self.assertEqual(shown, amp.display(), (percent, muted))

    def test_percent_and_back(self):
        """Every percent survives the way through the sound system's own numbers."""
        for percent in range(101):
            self.assertEqual(read(fake.snapshot(percent)).main.percent, percent)


class Reading(unittest.TestCase):
    def test_both_modes(self):
        for profile, mode, channels in ((fake.SURROUND, "surround", 8), (fake.STEREO, "stereo", 2)):
            state = read(fake.snapshot(mode=profile))
            self.assertEqual((state.mode, state.main.channels, state.chat.percent, state.mic.percent),
                             (mode, channels, 80, 64))
            self.assertEqual(state.modes, {"surround": fake.SURROUND, "stereo": fake.STEREO})
            self.assertTrue(state.main_is_default and state.mic_is_default and state.shared)

    def test_mode_comes_from_the_output_that_is_there(self):
        """PipeWire can report the profile from before a switch."""
        now = fake.snapshot(mode=fake.STEREO)
        late = replace(now, cards=(replace(now.cards[0], active=fake.SURROUND),))
        self.assertEqual(read(late).mode, "stereo")

    def test_no_amp_and_no_sound_system(self):
        state = read(fake.snapshot(amp=False))
        self.assertEqual((state.card, state.main, state.chat, state.mic, state.mode), (None,) * 5)
        self.assertEqual(state.default_output, "Built-in Audio Analog Stereo")
        self.assertFalse(read(model.Snapshot()).connected)

    def test_only_the_right_device_counts(self):
        now = fake.snapshot()
        for vendor, product in (("0x1395", "0x00a0"), ("0x046d", "0x00a1"), ("", ""), ("zz", "0x"), (None, None)):
            card = replace(now.cards[0], props={"device.vendor.id": vendor, "device.product.id": product})
            self.assertIsNone(read(replace(now, cards=(card,))).card)

    def test_kernels_own_driver(self):
        self.assertFalse(read(fake.snapshot(driver_name="snd_usb_audio")).shared)


class Text(unittest.TestCase):
    def test_names_from_outside_are_made_harmless(self):
        self.assertEqual(clean("a\nb\tc\0d\u2028e"), "a b c d e")
        self.assertEqual(clean("\u202egnp.\u202c\ufeffx"), "gnp.x")
        self.assertEqual(clean("  <b>x</b>  &amp; "), "<b>x</b> &amp;")      # shown as it is, never as markup
        self.assertEqual(clean("x" * 10**6), "x" * 79 + "…")
        self.assertEqual(clean("\ud800\ue000ok"), "ok")
        self.assertEqual([clean(v) for v in (None, 5, b"x")], ["", "", ""])


class OneAtATime(unittest.TestCase):
    def test_a_dragged_slider_makes_no_queue(self):
        sent, answers = [], []
        latest = Latest(lambda value, done: (sent.append(value), answers.append(done)))
        for value in range(50):
            latest.push(value)
        self.assertEqual(sent, [0])
        answers.pop()()
        self.assertEqual(sent, [0, 49])         # only the newest one
        answers.pop()()
        self.assertEqual((sent, latest.busy), ([0, 49], False))
        latest.push(7)
        self.assertEqual(sent, [0, 49, 7])

    def test_answer_that_comes_at_once(self):
        sent = []
        latest = Latest(lambda value, done: (sent.append(value), done()))
        latest.push(1)
        latest.push(2)
        self.assertEqual((sent, latest.busy), ([1, 2], False))


if __name__ == "__main__":
    unittest.main()
