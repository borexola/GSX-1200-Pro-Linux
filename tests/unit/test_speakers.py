# SPDX-License-Identifier: GPL-2.0-only
import array
import sys
import tempfile
import unittest
import wave
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from gsxcontrol import speakers         # noqa: E402


class Speakers(unittest.TestCase):
    def channels(self, data, count):
        samples = array.array("h", data)
        return [any(samples[i::count]) for i in range(count)]

    def test_each_speaker_is_alone(self):
        for count, layout in speakers.LAYOUT.items():
            for place, key in enumerate(layout):
                data = speakers.on_speaker(key, count)
                self.assertEqual(self.channels(data, count), [i == place for i in range(count)], key)
                self.assertLess(len(data), 5.1 * speakers.RATE * 2 * count)

    def test_order_is_that_of_the_amp(self):
        """The same order as in the sound settings that are installed."""
        text = (ROOT / "system" / "gsx1200-pro.conf").read_text()
        names = {"front-left": "FL", "front-right": "FR", "front-center": "FC", "lfe": "LFE", "rear-left": "RL",
                 "rear-right": "RR", "side-left": "SL", "side-right": "SR"}
        line = next(x for x in text.split("[Mapping analog-output-surround71]")[1].splitlines() if x.startswith("channel-map"))
        self.assertEqual(tuple(names[n.strip()] for n in line.split("=")[1].split(",")), speakers.LAYOUT[8])

    def test_without_voices_there_is_a_tone(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            self.assertEqual(self.channels(speakers.on_speaker("FR", 2, folder), 2), [False, True])
            (folder / "Front_Left.wav").write_bytes(b"RIFF" + bytes(range(256)) * 9)
            (folder / "Front_Center.wav").write_bytes(b"")
            with wave.open(str(folder / "Rear_Left.wav"), "wb") as odd:       # stereo, 8 bit
                odd.setparams((2, 1, 8000, 0, "NONE", ""))
                odd.writeframes(bytes(1000))
            for key in ("FL", "FC", "RL"):
                self.assertEqual(sum(self.channels(speakers.on_speaker(key, 8, folder), 8)), 1)

    def test_not_too_loud(self):
        for key in speakers.SPEAKERS:
            with tempfile.TemporaryDirectory() as folder:
                peak = max(map(abs, speakers.voice(key, Path(folder))))
            self.assertLess(peak, 32767 * 0.45)


if __name__ == "__main__":
    unittest.main()
