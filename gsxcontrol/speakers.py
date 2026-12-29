# SPDX-License-Identifier: GPL-2.0-only
"""The sound for the speaker test: a voice that says the name of the speaker, on that speaker only."""
from __future__ import annotations

import array
import math
import sys
import wave
from pathlib import Path

RATE = 48000
VOICES = Path("/usr/share/sounds/alsa")         # from the package alsa-utils
LONGEST = 5 * RATE

# key: name, file with the voice, channel number of the sound system
SPEAKERS = {
    "FL": ("Front left", "Front_Left.wav", 1),
    "FC": ("Center", "Front_Center.wav", 3),
    "FR": ("Front right", "Front_Right.wav", 2),
    "SL": ("Side left", "Side_Left.wav", 10),
    "LFE": ("Bass", None, 7),
    "SR": ("Side right", "Side_Right.wav", 11),
    "RL": ("Rear left", "Rear_Left.wav", 5),
    "RR": ("Rear right", "Rear_Right.wav", 6),
}
LAYOUT = {8: ("FL", "FR", "FC", "LFE", "RL", "RR", "SL", "SR"), 2: ("FL", "FR")}


def tone(hertz: float, seconds: float = 1.2, level: float = 0.25) -> array.array:
    """A soft hum, for the bass channel and when there is no voice."""
    count = int(seconds * RATE)
    ramp = RATE // 10
    return array.array("h", (int(32767 * level * min(1.0, i / ramp, (count - i) / ramp) *
                                 math.sin(2 * math.pi * hertz * i / RATE)) for i in range(count)))


def voice(key: str, folder: Path = VOICES) -> array.array:
    name = SPEAKERS[key][1]
    if name is None:
        return tone(60, level=0.4)
    try:
        with wave.open(str(folder / name), "rb") as file:
            if (file.getnchannels(), file.getsampwidth(), file.getframerate()) == (1, 2, RATE):
                samples = array.array("h")
                samples.frombytes(file.readframes(LONGEST))
                if sys.byteorder == "big":
                    samples.byteswap()
                if samples:
                    return samples
    except (OSError, EOFError, wave.Error, ValueError):
        pass
    return tone(330 if key.endswith("L") else 440)


def on_speaker(key: str, channels: int, folder: Path = VOICES) -> bytes:
    """The sound for one speaker as 16 bit samples for all channels of the output."""
    layout = LAYOUT[channels]
    samples = voice(key, folder)
    out = array.array("h", bytes(2 * channels * len(samples)))
    out[layout.index(key)::channels] = samples
    if sys.byteorder == "big":
        out.byteswap()
    return out.tobytes()
