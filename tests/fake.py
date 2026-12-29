# SPDX-License-Identifier: GPL-2.0-only
"""A made-up sound system and made-up driver states for tests and pictures.  Never touches the real ones."""
from dataclasses import replace

from gsxcontrol import driver
from gsxcontrol.model import NORMAL, Card, Device, Snapshot

BASE = "alsa_output.usb-Sennheiser_GSX_1200_Pro_Main_Audio-00."
SURROUND = "output:analog-output-surround71+output:analog-output-chat+input:analog-input"
STEREO = "output:stereo-output+output:chat-output+input:analog-chat-input"
LONG = ("Very long name of a sound device that somebody typed in with <b>markup</b> & \u202esigns\u202c "
        "that nobody expects in a name " * 3)


def raw(percent):
    return round(percent * NORMAL / 100)


def snapshot(percent=52, muted=False, mode=SURROUND, driver_name="snd_usb_gsx1200", default=True, amp=True,
             other="Built-in Audio Analog Stereo", chat=80, mic=64, mic_muted=False):
    cards, sinks, sources = [], [], []
    sinks.append(Device(10, "alsa_output.other", other, 9, 2, raw(40), False))
    sources.append(Device(20, "alsa_input.other", other, 9, 2, raw(40), False))
    if amp:
        cards.append(Card(1, "alsa_card.usb-gsx", {"device.vendor.id": "0x1395", "device.product.id": "0x00a1",
                                                   "alsa.driver_name": driver_name},
                          ("off", SURROUND, STEREO, "pro-audio"), mode))
        name = "analog-output-surround71" if mode == SURROUND else "stereo-output"
        sinks.append(Device(11, BASE + name, "GSX 1200 Pro Main Audio " + ("7.1" if mode == SURROUND else "2.0 HD"),
                            1, 8 if mode == SURROUND else 2, raw(percent), muted))
        sinks.append(Device(12, BASE + "chat-output", "GSX 1200 Pro Main Audio Chat", 1, 1, raw(chat), False))
        sources.append(Device(21, "alsa_input.usb-gsx.analog-chat-input", "GSX 1200 Pro Main Audio Chat", 1, 1,
                              raw(mic), mic_muted))
    return Snapshot(True, tuple(cards), tuple(sinks), tuple(sources),
                    sinks[1].name if amp and default else sinks[0].name,
                    sources[1].name if amp and default else sources[0].name)


class FakeSound:
    """The interface of gsxcontrol.pulse.Pulse."""

    def __init__(self, changed, first=None, works=True):
        self.changed, self.now, self.works = changed, first or snapshot(), works
        self.asked = []
        self.waiting = []       # answers that are held back, when hold is set
        self.hold = False
        self.running = False

    def start(self):
        self.running = True
        self.changed(self.now)

    def stop(self):
        self.running = False

    def tell(self, new):
        self.now = new
        self.changed(new)

    def _answer(self, done, new=None):
        def finish():
            if self.works and new:
                self.tell(new())
            done(self.works)
        if self.hold:
            self.waiting.append(finish)
        else:
            finish()

    def _with(self, device, **changes):
        def new():
            def swap(devices):
                return tuple(replace(d, **changes) if d.index == device.index else d for d in devices)
            return replace(self.now, sinks=swap(self.now.sinks), sources=swap(self.now.sources))
        return new

    def set_volume(self, device, source, percent, done):
        self.asked.append(("volume", device.index, source, percent))
        self._answer(done, self._with(device, volume=raw(percent)))

    def set_muted(self, device, source, muted, done):
        self.asked.append(("mute", device.index, source, muted))
        self._answer(done, self._with(device, muted=muted))

    def set_profile(self, card, profile, done):
        self.asked.append(("profile", card.index, profile))
        self._answer(done, lambda: snapshot(mode=profile))

    def set_default(self, device, source, done):
        self.asked.append(("default", device.name, source))
        self._answer(done, lambda: replace(self.now, **{"default_source" if source else "default_sink": device.name}))

    def play(self, device, data, done):
        self.asked.append(("play", device.index, len(data)))
        self.playing = done

    def stop_sound(self):
        self.asked.append(("stop",))


def status(state, **more):
    """A Status as driver.status() makes it, without looking at this computer."""
    texts = {
        driver.IN_USE: ("Driver in use", "The ring, the display and this computer always show the same volume."),
        driver.UNPLUGGED: ("The amp is not connected", ""),
    }
    title, text = texts[state]
    return driver.Status(state, title, text, version="1.0.0", source="7.0.0-56.56", **more)
