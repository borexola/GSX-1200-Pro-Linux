# SPDX-License-Identifier: GPL-2.0-only
"""The driver's own C file as a normal program, against the emulated amp, with a clock that is only a number.

Nothing here is loaded into a kernel.  What this is good for: faults and delays of seconds, in thousands of
combinations, that a VM would need days for.  What it cannot show: locks, interrupts and the real time of USB; the
tests in the VM are for that.  The idea comes from the independent review of 2026-12-29.
"""
import ctypes as c
import errno
import os
import re
import struct
import subprocess
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
sys.path.insert(0, str(ROOT / "tests" / "vm"))
from fake_gsx import GET_CUR, MUTE, TABLE, VOL_UP, VOLUME, Amp      # noqa: E402

SOURCE = Path(os.environ.get("GSX_SOURCE") or ROOT / "driver" / "mixer_gsx1200.c")     # another version, to compare
TIMEOUT = 5.0           # of a control transfer in the kernel
MODELS = ("measured", "strict", "display", "burst")
MAIN = 4                # the interface of the main output


def build(folder):
    """Compile the driver's file with stand-ins for everything it includes."""
    folder = Path(folder)
    for name in re.findall(r'^#include [<"](.*)[>"]', SOURCE.read_text(), re.M):
        path = folder / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text((SOURCE.parent / name).read_text() if name == "mixer_gsx1200.h" else "")
    (folder / "driver.c").write_text(SOURCE.read_text())
    out = folder / "sim.so"
    subprocess.run(["gcc", "-shared", "-fPIC", "-g", "-O1", "-Wall", "-Wno-unused", "-Wno-address", '-DDRIVER="driver.c"',
                    "-iquote", folder, "-I", folder, "-I", HERE, HERE / "glue.c", "-o", out], check=True)
    return c.CDLL(str(out))


class Sim:
    """One amp at one computer.  trouble(control, channel, time) -> (seconds, error, taken) says how a write goes."""

    def __init__(self, library, model="measured", serial=b"A1", has=None, muted=0, new=True, trouble=None):
        self.c, self.amp, self.now = library, Amp(model), 1000.0
        if has is not None:
            self.amp.volume = [has, has]
            self.amp.mute = muted
        self.due = None             # when the driver's work runs
        self.detents = []           # (time, step)
        self.busy_until = 0.0       # the work gets no processor before
        self.trouble = trouble or (lambda control, channel, now: (0.001, 0, True))
        self.written = []           # (time, percent, percent the ring asks for, loudest percent before), also refused ones
        self.louder = []            # when the amp asked for that
        self.playing = False
        self.wrong = []             # sound that should not have been heard
        self.told_ready = []
        kinds = ((c.CFUNCTYPE(c.c_int, c.c_int, c.c_int, c.c_int, c.POINTER(c.c_ubyte)), self._transfer),
                 (c.CFUNCTYPE(None, c.c_long), self._queue), (c.CFUNCTYPE(None), self._cancel),
                 (c.CFUNCTYPE(None, c.c_int), lambda ms: self._pass(ms / 1000)),
                 (c.CFUNCTYPE(c.c_long), lambda: round(self.now * 1000)), (c.CFUNCTYPE(None, c.c_int), self._told))
        self.callbacks = [kind(function) for kind, function in kinds]
        self.c.sim_init(*self.callbacks)
        if new:
            self.c.sim_forget()
        self.shown = [None, None]   # volume and switch, for a program that only trusts events
        self.c.sim_plug(serial)
        self.shown = [self.volume, self.on]

    volume = property(lambda self: self.c.sim_get(0))
    on = property(lambda self: self.c.sim_get(1))
    ready = property(lambda self: self.c.sim_ready())
    silent = property(lambda self: self.c.sim_silent())

    # -- what the driver calls -------------------------------------------------------------------
    def _queue(self, ms):
        self.due = self.now + ms / 1000

    def _cancel(self):
        self.due = None

    def _told(self, what):
        if what == 3:
            return
        if what == 2:
            self.told_ready.append(self.ready)
        else:
            self.shown[what] = self.c.sim_get(what)

    def _transfer(self, request, value, size, data):
        control, channel = value >> 8, value & 255
        if request == GET_CUR:
            self._pass(0.001)
            answer = struct.pack("<h", self.amp.volume[channel - 1]) if control == VOLUME else bytes([self.amp.mute])
            c.memmove(data, answer, len(answer))
            return len(answer)
        raw = bytes(data[:size])
        seconds, error, taken = self.trouble(control, channel, self.now)
        if control == VOLUME:
            self.written.append((self.now, TABLE.index(struct.unpack("<h", raw)[0]), 2 * self.amp.position, self.loudest()))
        # Healthy, unmuted gain writes are sequential: during the transfer only,
        # either side may still hold the old gain or already hold the target.
        # Never relax the settled-state, mute, or closed-gate checks.
        self.inflight_gain = None
        if control == VOLUME and channel in (1, 2) and not self.silent and self.on and not self.amp.mute:
            target = struct.unpack("<h", raw)[0]
            old = self.amp.volume[channel - 1]
            if target == TABLE[self.volume] and (
                channel == 1 and self.amp.volume[0] == self.amp.volume[1]
                or channel == 2 and self.amp.volume[0] == target
            ):
                self.inflight_gain = (old, target)
        try:
            self._pass(seconds)
            if taken and control == VOLUME:
                self._key(self.amp.set_volume(channel, struct.unpack("<h", raw)[0], self.now))
            elif taken:
                self.amp.set_mute(raw[0], self.now)
        finally:
            self.inflight_gain = None
        return -error if error else size

    # -- time --------------------------------------------------------------------------------------
    def _key(self, event):
        if event is not None:
            self.louder += [self.now] * (event == VOL_UP)
            self.c.sim_key(event == VOL_UP)

    def _listen(self):
        """Settled gains must agree; only eligible in-flight writes allow old/target."""
        amp = self.amp
        if not self.playing or self.silent or amp.mute:
            return
        percent = self.volume
        inflight = getattr(self, "inflight_gain", None)
        if inflight and self.on and percent and all(v in inflight for v in amp.volume):
            return
        if not self.on or not percent or self.has() != percent:
            self.wrong.append((self.now, self.loudest(), percent))

    def _pass(self, seconds, until_work=False):
        """The amp and the hand on the ring go on, whatever the driver is waiting for."""
        end = self.now + seconds
        while True:
            soon = [end]
            if self.playing:
                soon.append(self.now + 0.02)
            if self.detents:
                soon.append(self.detents[0][0])
            if self.amp.turning and self.amp.deadline is not None:
                soon.append(self.amp.deadline)
            if until_work and self.due is not None:
                soon.append(max(self.due, self.busy_until))
            self.now = max(self.now, min(soon))
            if self.detents and self.detents[0][0] <= self.now:
                self._key(self.amp.detent(self.detents.pop(0)[1], self.now))
            self._key(self.amp.tick(self.now))
            self._listen()
            if self.now >= end or until_work and self.due is not None and max(self.due, self.busy_until) <= self.now:
                return

    def run(self, seconds):
        end = self.now + seconds
        while self.now < end:
            if self.due is not None and max(self.due, self.busy_until) <= self.now:
                self.due = None
                self.c.sim_work()
            else:
                self._pass(end - self.now, until_work=True)

    # -- people --------------------------------------------------------------------------------------
    def turn(self, steps, gap=0.05):
        start = max([self.now + 0.01] + [t + gap for t, _ in self.detents[-1:]])
        self.detents += [(start + gap * i, 1 if steps > 0 else -1) for i in range(abs(steps))]

    def set(self, percent, program=b"wireplumber"):
        return self.c.sim_put(0, percent, program)

    def switch(self, on, program=b"wireplumber"):
        return self.c.sim_put(1, on, program)

    def play(self):
        """Returns how long the player had to wait, or None if it got an error."""
        before = self.now
        self.playing = self.c.sim_start(MAIN) == 0
        return self.now - before if self.playing else None

    def stop(self):
        self.playing = False
        self.c.sim_stop()

    # -- the amp --------------------------------------------------------------------------------------
    def loudest(self):
        """The louder side, in percent of the table, muted or not."""
        return max((p for p in range(101) if TABLE[p] <= max(self.amp.volume)), default=0)

    def has(self):
        """What the amp has on both sides, None if they differ."""
        a, b = self.amp.volume
        return TABLE.index(a) if a == b and a in TABLE else None

    def too_loud(self, by_presses=False):
        """Writes that are louder than what the ring asks for and one step, and also louder than what the amp had.

        by_presses: also right is one step for every "louder" of the amp in one turn of the ring (35 ms).  Two of the
        models report a turn to the right as "louder" even when the volume is still above the ring."""
        found = []
        for write in self.written:
            now, percent, wants, had = write
            if by_presses:
                asked = [t for t in self.louder if now - 5 < t <= now]
                had += 2 * max((sum(first <= t < first + 0.035 for t in asked) for first in asked), default=0)
            if percent > max(wants + 2, had):
                found.append(write)
        return found


def refuse(until=float("inf"), control=None, channel=None):
    """The amp says no, at once."""
    def trouble(c, ch, now):
        hit = now < until and control in (None, c) and channel in (None, ch)
        return (0.001, errno.EPIPE, False) if hit else (0.001, 0, True)
    return trouble


def slow(seconds, until=float("inf")):
    return lambda c, ch, now: (seconds if now < until else 0.001, 0, True)


def lose(until, taken=False):
    """No answer at all: the kernel waits five seconds.  The amp may have taken it all the same."""
    return lambda c, ch, now: (TIMEOUT, errno.ETIMEDOUT, taken) if now < until else (0.001, 0, True)
