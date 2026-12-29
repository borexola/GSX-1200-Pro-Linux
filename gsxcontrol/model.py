# SPDX-License-Identifier: GPL-2.0-only
"""What the window shows, worked out from what the sound system reports.  No GTK, no input or output."""
from __future__ import annotations

import unicodedata
from dataclasses import dataclass, field

VENDOR, PRODUCT = 0x1395, 0x00A1
NORMAL = 0x10000            # 100 % in the sound system
SURROUND, STEREO = "surround", "stereo"
MAIN, CHAT, MIC = "main", "chat", "mic"
STEP = 2                    # one step of the ring


def clean(text, limit: int = 80) -> str:
    """Names come from devices and other programs: one line, no control or direction characters, not endless."""
    if not isinstance(text, str):
        return ""
    kept = "".join(" " if unicodedata.category(c) in ("Zs", "Zl", "Zp", "Cc") else c for c in text[:4 * limit]
                   if unicodedata.category(c) not in ("Cf", "Cs", "Co", "Cn"))
    kept = " ".join(kept.split())
    return kept if len(kept) <= limit else kept[:limit - 1].rstrip() + "…"


def number(text) -> int | None:
    """0x1395, 1395 or 5013 from a property; the sound system writes ids as hexadecimal."""
    try:
        return int(str(text)[:12], 16)
    except (TypeError, ValueError):
        return None


@dataclass(frozen=True)
class Card:
    index: int
    name: str
    props: dict = field(default_factory=dict)
    profiles: tuple = ()    # names
    active: str = ""

    @property
    def is_amp(self) -> bool:
        return (number(self.props.get("device.vendor.id")) == VENDOR and
                number(self.props.get("device.product.id")) == PRODUCT)


@dataclass(frozen=True)
class Device:
    """An output (sink) or input (source)."""
    index: int
    name: str
    description: str
    card: int
    channels: int
    volume: int             # raw, NORMAL is 100 %
    muted: bool

    @property
    def percent(self) -> int:
        return max(0, min(100, round(self.volume * 100 / NORMAL)))


@dataclass(frozen=True)
class Snapshot:
    """All that was read from the sound system at one moment."""
    connected: bool = False
    cards: tuple = ()
    sinks: tuple = ()
    sources: tuple = ()
    default_sink: str = ""
    default_source: str = ""


@dataclass(frozen=True)
class State:
    connected: bool = False         # to the sound system
    card: Card | None = None
    main: Device | None = None
    chat: Device | None = None
    mic: Device | None = None
    mode: str | None = None
    modes: dict = field(default_factory=dict)       # mode -> profile name
    main_is_default: bool = False
    mic_is_default: bool = False
    default_output: str = ""        # what plays now, for people
    default_input: str = ""

    @property
    def shared(self) -> bool:
        """Ours or the kernel's driver?  The sound system says which one has the card."""
        return self.card is not None and self.card.props.get("alsa.driver_name", "") == "snd_usb_gsx1200"


def _mode_of(profile: str) -> str | None:
    if "stereo-output" in profile:
        return STEREO
    if "surround71" in profile:
        return SURROUND
    return None


def read(snapshot: Snapshot) -> State:
    card = next((c for c in snapshot.cards if c.is_amp), None)

    def called(devices, name):
        return next((clean(d.description) for d in devices if d.name == name), "")
    state = dict(connected=snapshot.connected, card=card,
                 default_output=called(snapshot.sinks, snapshot.default_sink),
                 default_input=called(snapshot.sources, snapshot.default_source))
    if card:
        sinks = [s for s in snapshot.sinks if s.card == card.index]
        chat = next((s for s in sinks if "chat" in s.name.rsplit(".", 1)[-1]), None)
        main = next((s for s in sinks if s is not chat), None)
        mic = next((s for s in snapshot.sources if s.card == card.index), None)
        modes = {}
        for profile in card.profiles:
            mode = _mode_of(profile)
            if mode:
                modes.setdefault(mode, profile)
        state.update(main=main, chat=chat, mic=mic, modes=modes,
                     # the output that is there; the profile PipeWire reports can be the one before
                     mode=_mode_of(main.name if main else "") or _mode_of(card.active),
                     main_is_default=bool(main and main.name == snapshot.default_sink),
                     mic_is_default=bool(mic and mic.name == snapshot.default_source))
    return State(**state)


def on_the_amp(device: Device) -> str:
    """What the display of the amp shows: even numbers, 99 at most, and "--" when it is silent."""
    if device.muted or device.percent == 0:
        return "--"
    return str(min(99, device.percent + device.percent % 2))


class Latest:
    """Sends one value at a time, and after each answer only the newest one that came in meanwhile.

    So a dragged slider never makes a queue, however slow the other side is.
    """

    def __init__(self, send):
        self._send = send           # send(value, done)
        self._waiting = None
        self.busy = False

    def push(self, value) -> None:
        if self.busy:
            self._waiting = (value,)
        else:
            self.busy = True
            self._send(value, self._answered)

    def _answered(self) -> None:
        self.busy = False
        if self._waiting:
            (value,), self._waiting = self._waiting, None
            self.push(value)
