# SPDX-License-Identifier: GPL-2.0-only
"""The sound system, through libpulse, the way GNOME's own volume control does it.

PipeWire answers this interface.  Changes arrive as events in GTK's main loop; there is no
polling, no thread and no other program.  All text that comes in is only ever treated as data.
"""
from __future__ import annotations

import ctypes as c

from gi.repository import GLib

from .model import NORMAL, Card, Device, Snapshot
from .speakers import LAYOUT, RATE, SPEAKERS

LONGEST_NAME = 1024
MOST = 512          # devices or profiles that are read at most
RETRY = (1, 2, 5, 10)       # seconds between attempts while the sound system is away
WANTED = ("device.vendor.id", "device.product.id", "alsa.driver_name")


class SampleSpec(c.Structure):
    _fields_ = [("format", c.c_int), ("rate", c.c_uint32), ("channels", c.c_uint8)]


class ChannelMap(c.Structure):
    _fields_ = [("channels", c.c_uint8), ("map", c.c_int * 32)]


class CVolume(c.Structure):
    _fields_ = [("channels", c.c_uint8), ("values", c.c_uint32 * 32)]


class DeviceInfo(c.Structure):
    """pa_sink_info and pa_source_info; they only differ in the meaning of `monitor`."""
    _fields_ = [("name", c.c_char_p), ("index", c.c_uint32), ("description", c.c_char_p),
                ("sample_spec", SampleSpec), ("channel_map", ChannelMap), ("owner_module", c.c_uint32),
                ("volume", CVolume), ("mute", c.c_int), ("monitor", c.c_uint32), ("monitor_name", c.c_char_p),
                ("latency", c.c_uint64), ("driver", c.c_char_p), ("flags", c.c_int), ("proplist", c.c_void_p),
                ("configured_latency", c.c_uint64), ("base_volume", c.c_uint32), ("state", c.c_int),
                ("n_volume_steps", c.c_uint32), ("card", c.c_uint32), ("n_ports", c.c_uint32),
                ("ports", c.c_void_p), ("active_port", c.c_void_p), ("n_formats", c.c_uint8), ("formats", c.c_void_p)]


class ProfileInfo(c.Structure):
    _fields_ = [("name", c.c_char_p), ("description", c.c_char_p), ("n_sinks", c.c_uint32),
                ("n_sources", c.c_uint32), ("priority", c.c_uint32), ("available", c.c_int)]


class CardInfo(c.Structure):
    _fields_ = [("index", c.c_uint32), ("name", c.c_char_p), ("owner_module", c.c_uint32), ("driver", c.c_char_p),
                ("n_profiles", c.c_uint32), ("profiles", c.c_void_p), ("active_profile", c.c_void_p),
                ("proplist", c.c_void_p), ("n_ports", c.c_uint32), ("ports", c.c_void_p),
                ("profiles2", c.POINTER(c.POINTER(ProfileInfo))), ("active_profile2", c.POINTER(ProfileInfo))]


class ServerInfo(c.Structure):
    _fields_ = [("user_name", c.c_char_p), ("host_name", c.c_char_p), ("server_version", c.c_char_p),
                ("server_name", c.c_char_p), ("sample_spec", SampleSpec), ("default_sink_name", c.c_char_p),
                ("default_source_name", c.c_char_p), ("cookie", c.c_uint32), ("channel_map", ChannelMap)]


NOTIFY = c.CFUNCTYPE(None, c.c_void_p, c.c_void_p)                              # context or stream state
EVENT = c.CFUNCTYPE(None, c.c_void_p, c.c_int, c.c_uint32, c.c_void_p)
DONE = c.CFUNCTYPE(None, c.c_void_p, c.c_int, c.c_void_p)
ON_DEVICE = c.CFUNCTYPE(None, c.c_void_p, c.POINTER(DeviceInfo), c.c_int, c.c_void_p)
ON_CARD = c.CFUNCTYPE(None, c.c_void_p, c.POINTER(CardInfo), c.c_int, c.c_void_p)
ON_SERVER = c.CFUNCTYPE(None, c.c_void_p, c.POINTER(ServerInfo), c.c_void_p)
WRITE = c.CFUNCTYPE(None, c.c_void_p, c.c_size_t, c.c_void_p)

P, S, I, U = c.c_void_p, c.c_char_p, c.c_int, c.c_uint32
FUNCTIONS = {
    "context_new": (P, P, S), "context_connect": (I, P, S, I, P), "context_disconnect": (None, P),
    "context_unref": (None, P), "context_get_state": (I, P),
    "context_set_state_callback": (None, P, NOTIFY, P), "context_set_subscribe_callback": (None, P, EVENT, P),
    "context_subscribe": (P, P, I, DONE, P), "operation_unref": (None, P), "operation_cancel": (None, P),
    "proplist_gets": (S, P, S),
    "context_get_server_info": (P, P, ON_SERVER, P), "context_get_card_info_list": (P, P, ON_CARD, P),
    "context_get_sink_info_list": (P, P, ON_DEVICE, P), "context_get_source_info_list": (P, P, ON_DEVICE, P),
    "context_set_sink_volume_by_index": (P, P, U, c.POINTER(CVolume), DONE, P),
    "context_set_source_volume_by_index": (P, P, U, c.POINTER(CVolume), DONE, P),
    "context_set_sink_mute_by_index": (P, P, U, I, DONE, P),
    "context_set_source_mute_by_index": (P, P, U, I, DONE, P),
    "context_set_card_profile_by_index": (P, P, U, S, DONE, P),
    "context_set_default_sink": (P, P, S, DONE, P), "context_set_default_source": (P, P, S, DONE, P),
    "stream_new": (P, P, S, c.POINTER(SampleSpec), c.POINTER(ChannelMap)),
    "stream_set_state_callback": (None, P, NOTIFY, P), "stream_set_write_callback": (None, P, WRITE, P),
    "stream_connect_playback": (I, P, S, P, I, P, P), "stream_get_state": (I, P),
    "stream_write": (I, P, S, c.c_size_t, P, c.c_int64, I), "stream_drain": (P, P, DONE, P),
    "stream_disconnect": (I, P), "stream_unref": (None, P),
}
CONTEXT_READY, CONTEXT_FAILED, CONTEXT_TERMINATED = 4, 5, 6
STREAM_CREATING, STREAM_READY, STREAM_FAILED, STREAM_TERMINATED = 1, 2, 3, 4
SINKS_SOURCES_SERVER_CARDS = 0x1 | 0x2 | 0x80 | 0x200
NO_AUTOSPAWN, NO_REMIX, DONT_MOVE, S16LE, NOTHING = 1, 32, 512, 3, 0xFFFFFFFF


def text(value) -> str:
    return (value or b"")[:LONGEST_NAME].decode("utf-8", "replace")


class Library:
    def __init__(self):
        self.glib = c.CDLL("libpulse-mainloop-glib.so.0")
        self.glib.pa_glib_mainloop_new.restype = P
        self.glib.pa_glib_mainloop_new.argtypes = [P]
        self.glib.pa_glib_mainloop_get_api.restype = P
        self.glib.pa_glib_mainloop_get_api.argtypes = [P]
        self.glib.pa_glib_mainloop_free.argtypes = [P]
        library = c.CDLL("libpulse.so.0")
        for name, (result, *arguments) in FUNCTIONS.items():
            function = getattr(library, "pa_" + name)
            function.restype, function.argtypes = result, arguments
            setattr(self, name, function)


class Pulse:
    """Calls changed(Snapshot) whenever something the window shows may be different."""

    def __init__(self, changed):
        self.changed = changed
        self.lib = Library()
        self.loop = self.lib.glib.pa_glib_mainloop_new(None)
        self.api = self.lib.glib.pa_glib_mainloop_get_api(self.loop)
        self.context = None
        self.attempt = 0
        self.timer = 0
        self.reading = self.again = False
        self.waiting = {}       # number of a request -> what to call with the result
        self.last = 0
        self.sound = None       # the speaker test that is playing
        self.stopping = set()   # stopped while libpulse is still creating the stream
        # kept here because C code holds on to them
        self._state = NOTIFY(self._on_state)
        self._event = EVENT(self._on_event)
        self._server = ON_SERVER(self._on_server)
        self._card = ON_CARD(self._on_card)
        self._sink = ON_DEVICE(lambda _c, info, end, _u: self._on_device(self.sinks, info, end))
        self._source = ON_DEVICE(lambda _c, info, end, _u: self._on_device(self.sources, info, end))
        self._done = DONE(self._on_done)

    # -- connection ----------------------------------------------------------------------------
    def start(self) -> None:
        self.timer = 0
        self.context = self.lib.context_new(self.api, b"GSX Control")
        self.lib.context_set_state_callback(self.context, self._state, None)
        if self.lib.context_connect(self.context, None, NO_AUTOSPAWN, None) < 0:
            self._lost()

    def stop(self) -> None:
        if self.timer:
            GLib.source_remove(self.timer)
            self.timer = 0
        self.stop_sound()
        self._drop()
        if self.loop:
            self.lib.glib.pa_glib_mainloop_free(self.loop)
            self.loop = None

    def _drop(self) -> None:
        context, self.context = self.context, None
        self.reading = self.again = False
        if context:
            self.lib.context_set_state_callback(context, NOTIFY(), None)
            self.lib.context_set_subscribe_callback(context, EVENT(), None)
            self.lib.context_disconnect(context)
            self.lib.context_unref(context)
        for sound in tuple(self.stopping):
            sound.release()
        waiting, self.waiting = self.waiting, {}
        for done in waiting.values():
            done(False)

    def _lost(self) -> None:
        """The only timer here, and only while there is no sound system to send events."""
        self.stop_sound()
        self._drop()
        self.changed(Snapshot())
        if not self.timer:
            wait = RETRY[min(self.attempt, len(RETRY) - 1)]
            self.attempt += 1
            self.timer = GLib.timeout_add_seconds(wait, lambda: self.start() or GLib.SOURCE_REMOVE)

    def _on_state(self, context, _data) -> None:
        if context != self.context:
            return
        state = self.lib.context_get_state(context)
        if state == CONTEXT_READY:
            self.attempt = 0
            self.lib.context_set_subscribe_callback(context, self._event, None)
            self._free(self.lib.context_subscribe(context, SINKS_SOURCES_SERVER_CARDS, DONE(), None))
            self.read()
        elif state in (CONTEXT_FAILED, CONTEXT_TERMINATED):
            GLib.idle_add(lambda: context == self.context and self._lost() or GLib.SOURCE_REMOVE)

    def _free(self, operation) -> bool:
        if operation:
            self.lib.operation_unref(operation)
        return bool(operation)

    # -- reading -------------------------------------------------------------------------------
    def _on_event(self, _context, _event, _index, _data) -> None:
        self.read()

    def read(self) -> None:
        """Read everything once; events that arrive meanwhile lead to one more round, not one each."""
        if self.context is None:
            return
        if self.reading:
            self.again = True
            return
        self.reading, self.again = True, False
        self.cards, self.sinks, self.sources, self.defaults = [], [], [], ("", "")
        # the answers come in this order, the sources last
        self._free(self.lib.context_get_server_info(self.context, self._server, None))
        self._free(self.lib.context_get_card_info_list(self.context, self._card, None))
        self._free(self.lib.context_get_sink_info_list(self.context, self._sink, None))
        if not self._free(self.lib.context_get_source_info_list(self.context, self._source, None)):
            self.reading = False

    def _on_server(self, _context, info, _data) -> None:
        if info:
            self.defaults = text(info.contents.default_sink_name), text(info.contents.default_source_name)

    def _on_card(self, _context, info, end, _data) -> None:
        if end or not info or len(self.cards) >= MOST:
            return
        info = info.contents
        profiles = []
        for i in range(min(info.n_profiles, MOST)):
            if info.profiles2 and info.profiles2[i] and info.profiles2[i].contents.available:
                profiles.append(text(info.profiles2[i].contents.name))
        active = text(info.active_profile2.contents.name) if info.active_profile2 else ""
        props = {key: text(self.lib.proplist_gets(info.proplist, key.encode())) for key in WANTED}
        self.cards.append(Card(info.index, text(info.name), props, tuple(profiles), active))

    def _on_device(self, devices, info, end) -> None:
        if not end and info and len(devices) < MOST:
            info = info.contents
            channels = min(info.volume.channels, 32)
            devices.append((info.monitor != NOTHING and devices is self.sources, Device(
                info.index, text(info.name), text(info.description), info.card, channels,
                max(info.volume.values[:channels], default=0), bool(info.mute))))
        elif end and devices is self.sources and self.reading:
            self.reading = False
            self.changed(Snapshot(True, tuple(self.cards), tuple(d for _, d in self.sinks),
                                  tuple(d for monitor, d in self.sources if not monitor), *self.defaults))
            if self.again:
                self.read()

    # -- changing ------------------------------------------------------------------------------
    def _ask(self, function, *arguments, done) -> None:
        self.last += 1
        number = self.last
        self.waiting[number] = done
        if self.context is None or not self._free(getattr(self.lib, "context_" + function)(
                self.context, *arguments, self._done, number)):
            self.waiting.pop(number)
            def failed():
                done(False)
                return GLib.SOURCE_REMOVE
            GLib.idle_add(failed)

    def _on_done(self, _context, success, number) -> None:
        done = self.waiting.pop(number, None)
        if done:
            done(bool(success))

    def set_volume(self, device: Device, source: bool, percent: int, done) -> None:
        volume = CVolume(channels=max(1, min(device.channels, 32)))
        for i in range(volume.channels):
            volume.values[i] = round(max(0, min(100, percent)) * NORMAL / 100)
        self._ask("set_source_volume_by_index" if source else "set_sink_volume_by_index", device.index,
                  c.byref(volume), done=done)

    def set_muted(self, device: Device, source: bool, muted: bool, done) -> None:
        self._ask("set_source_mute_by_index" if source else "set_sink_mute_by_index", device.index, int(muted), done=done)

    def set_profile(self, card: Card, profile: str, done) -> None:
        self._ask("set_card_profile_by_index", card.index, profile.encode(), done=done)

    def set_default(self, device: Device, source: bool, done) -> None:
        self._ask("set_default_source" if source else "set_default_sink", device.name.encode(), done=done)

    # -- the speaker test ----------------------------------------------------------------------
    def play(self, device: Device, data: bytes, done) -> None:
        """Play once on this output, channel by channel as it is.  A sound that still runs ends first."""
        self.stop_sound()
        if self.context is None:
            done(False)
            return
        self.sound = Sound(self, device, data, done)

    def stop_sound(self) -> None:
        if self.sound:
            self.sound.end(False)


class Sound:
    def __init__(self, pulse: Pulse, device: Device, data: bytes, done):
        self.pulse, self.lib, self.data, self.done = pulse, pulse.lib, data, done
        self.at, self.over = 0, False
        self.drain = None
        layout = LAYOUT[device.channels]
        spec = SampleSpec(S16LE, RATE, len(layout))
        positions = ChannelMap(channels=len(layout))
        for i, key in enumerate(layout):
            positions.map[i] = SPEAKERS[key][2]
        self._state, self._write, self._drained = NOTIFY(self._on_state), WRITE(self._on_write), DONE(self._on_drained)
        self.stream = self.lib.stream_new(pulse.context, b"Speaker test", c.byref(spec), c.byref(positions))
        if self.stream:
            self.lib.stream_set_state_callback(self.stream, self._state, None)
            self.lib.stream_set_write_callback(self.stream, self._write, None)
        if not self.stream or self.lib.stream_connect_playback(
                self.stream, device.name.encode(), None, NO_REMIX | DONT_MOVE, None, None) < 0:
            GLib.idle_add(lambda: self.end(False) or GLib.SOURCE_REMOVE)

    def _on_write(self, _stream, size, _data) -> None:
        piece = self.data[self.at:self.at + size]
        if piece and not self.over:
            if self.lib.stream_write(self.stream, piece, len(piece), None, 0, 0) < 0:
                GLib.idle_add(self.end, False)
                return
            self.at += len(piece)
            if self.at >= len(self.data):
                self.drain = self.lib.stream_drain(self.stream, self._drained, None)
                if not self.drain:
                    GLib.idle_add(self.end, False)

    def _on_drained(self, _stream, success, _data) -> None:
        self.lib.operation_unref(self.drain)
        self.drain = None
        GLib.idle_add(self.end, bool(success))

    def _on_state(self, _stream, _data) -> None:
        state = self.lib.stream_get_state(self.stream)
        if self.over and state != STREAM_CREATING:
            GLib.idle_add(self.release)
        elif state in (STREAM_FAILED, STREAM_TERMINATED):
            GLib.idle_add(self.end, False)

    def end(self, finished: bool) -> None:
        if self.over:
            return
        self.over = True
        if self.pulse.sound is self:
            self.pulse.sound = None
        if self.drain:
            self.lib.operation_cancel(self.drain)
            self.lib.operation_unref(self.drain)
            self.drain = None
        if self.stream and self.lib.stream_get_state(self.stream) == STREAM_CREATING:
            self.lib.stream_set_write_callback(self.stream, WRITE(), None)
            self.pulse.stopping.add(self)
        else:
            self.release()
        done, self.done = self.done, None
        self.data = b""
        done(finished)

    def release(self) -> None:
        if self.stream:
            self.lib.stream_set_state_callback(self.stream, NOTIFY(), None)
            self.lib.stream_set_write_callback(self.stream, WRITE(), None)
            if self.lib.stream_get_state(self.stream) == STREAM_READY:
                self.lib.stream_disconnect(self.stream)
            self.lib.stream_unref(self.stream)
            self.stream = None
        self._state = self._write = self._drained = None
        self.pulse.stopping.discard(self)
