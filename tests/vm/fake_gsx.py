# SPDX-License-Identifier: GPL-2.0-only
"""An imitation GSX 1200 Pro for the test VM.

It speaks the usbredir protocol over a unix socket, so QEMU shows it to the VM as
a real full speed USB device (its descriptors are those of the real amp, without
the serial number).  Nothing here opens a device of this computer.

What it imitates comes from the third-party captures in github.com/Aladex/epos-gsx
(PROTOCOL.md and issue 1).  It has never been compared with the real amp by us.

The ring: a detent moves the ring position by 2 %.  How the amp then asks the
host for a correction is not fully known, so there are four models:

  measured  one event per detent at once, and 80 ms after things calm down one
            correction event at a time until the host's value matches
  strict    one event at a time; the amp waits for the answer and asks again
            at once until the value matches exactly
  display   as measured, but satisfied when the number on the display is right
  burst     it looks at the ring every 100 ms and sends all missing steps at once,
            2 ms apart.  From captures/04-ring-fast.pcap of the epos-gsx project
            (a GSX 1000 on Windows, 2 to 5 presses every 93 to 107 ms); for 60 -> 4
            Windows went to 2 and the amp sent it back to 4.
"""
import array
import os
import select
import socket
import struct
import threading
import time

DESCRIPTORS = bytes.fromhex(
    "12010002000000409513a1004508010203010902a80106010480fa0904000000010100080a240100014e000201020c2402"
    "0101010002030000000a24060201010102020009240303060300020b092403040101000500072405050106000924060607"
    "010300000c24020701020002010000000904010000010200000904010101010200000724010403"
    "01000b24020101021001803e0009058109220001000007250100010400090402000001020000090402010101020000"
    "072401010301000b24020101021001803e00090501094000010000072501000104000904030000010100000924010001"
    "280001040c24020b010100083f0600000a24060c0b01010202000924030d0103000c0a09040400000102000009040401"
    "01010200000724010b0301000e2402010202100244ac0080bb0009050209400201000007250100010400090404020101"
    "0200000724010b030100112402010203180344ac0080bb00007701090502094002010000072501000104000904040301"
    "010200000724010b0301000e2402010802100244ac0080bb000905020900030100000725010001040009040500010300"
    "000009211101000122360007058203400001")
HID_REPORT = bytes.fromhex(
    "050c0901a1018501150026ff000900750895" "3d91020900810285021500250109e909ea75019502810209e2950181060900950581"
    "03c0")
STRINGS = {1: "Sennheiser", 2: "GSX 1200 Pro Main Audio", 3: "A000000000000000",
           8: "GSX 1200 Pro Communication Audio"}

# The Windows scale, percent -> 1/256 dB (captured from Windows by the epos-gsx project)
TABLE = [
    -18944, -15718, -13978, -12781, -11866, -11126, -10505, -9969, -9498, -9078,
    -8699, -8354, -8037, -7743, -7471, -7216, -6977, -6751, -6538, -6336,
    -6144, -5961, -5787, -5620, -5459, -5305, -5157, -5014, -4877, -4744,
    -4615, -4491, -4370, -4253, -4140, -4029, -3922, -3818, -3716, -3617,
    -3520, -3426, -3334, -3244, -3156, -3070, -2986, -2904, -2823, -2744,
    -2667, -2591, -2517, -2444, -2372, -2301, -2232, -2164, -2098, -2032,
    -1967, -1904, -1841, -1780, -1719, -1660, -1601, -1543, -1486, -1430,
    -1375, -1320, -1266, -1213, -1161, -1109, -1058, -1008, -958, -909,
    -860, -812, -765, -718, -672, -627, -582, -537, -493, -449,
    -406, -364, -321, -280, -238, -198, -157, -117, -78, -38, 0]

VOL_UP, VOL_DOWN = 1, 2
SET_CUR, GET_CUR, GET_MIN, GET_MAX, GET_RES = 0x01, 0x81, 0x82, 0x83, 0x84
MUTE, VOLUME = 1, 2


def nearest_percent(raw):
    return min(range(101), key=lambda p: abs(TABLE[p] - raw))


class Amp:
    """The amp itself, without USB.  Time is passed in, so it can be unit tested."""

    # The volume an amp has right after power-on.  The captures show -1 dB for a GSX 1000,
    # which is very loud.  Whoever drives the amp must not count on a quiet start.
    own_volume = -256
    # Whether a USB reset (restarting the computer, waking up) is like power-on.  Not known for the real amp.
    forgets = True

    def __init__(self, model="measured"):
        self.model = model
        self.log = []               # (time, text, tuple)
        self.power_on()

    def power_on(self):
        self.volume = [self.own_volume] * 2     # FU 12, channels 1 and 2
        self.mute = 0
        self.chat = {(2, MUTE, 0): 0, (2, VOLUME, 1): -25, (2, VOLUME, 2): 0,
                     (6, MUTE, 0): 0, (6, VOLUME, 0): -256}
        self.position = self.shown_index()      # ring, 0..50
        self.turning = False
        self.waiting = False
        self.deadline = None
        self.presses, self.direction, self.look = 0, VOL_UP, 0.0        # burst
        self.corrections = 0

    # -- display -------------------------------------------------------------
    def shown_index(self):
        return (nearest_percent(self.volume[0]) + 1) // 2

    def display(self):
        return "--" if self.mute else str(min(99, 2 * self.shown_index()))

    def matches(self):
        if self.model == "display":
            return self.shown_index() == self.position
        return self.volume[0] == self.volume[1] == TABLE[2 * self.position]

    # -- ring ----------------------------------------------------------------
    def _ask(self, now):
        """The event that brings the host closer to the ring."""
        self.waiting = True
        self.deadline = now + (0.1 if self.model == "strict" else 0.08)
        return VOL_UP if TABLE[2 * self.position] > self.volume[0] else VOL_DOWN

    def detent(self, step, now):
        """One detent; returns the HID event to send, or None."""
        new = max(0, min(50, self.position + step))
        self.log.append((now, "detent", (step, new * 2)))
        if new == self.position and self.matches():
            return None
        self.position = new
        self.turning = True
        if self.model == "strict":
            return None if self.waiting or self.matches() else self._ask(now)
        if self.model == "burst":
            if self.deadline is None:
                self.deadline = now + 0.1 - now % 0.1
            return None
        self.deadline = now + 0.08
        return VOL_UP if step > 0 else VOL_DOWN

    def tick(self, now):
        """Called when time passes; returns a HID event or None."""
        if not self.turning or self.deadline is None or now < self.deadline:
            return None
        if self.presses:
            return self._press(now)
        if self.matches():
            self.turning = self.waiting = False
            self.deadline = None
            return None
        self.corrections += 1
        if self.model == "burst":
            self.presses = max(1, min(5, abs(self.position - self.shown_index())))
            self.direction = VOL_UP if TABLE[2 * self.position] > self.volume[0] else VOL_DOWN
            self.look = now + 0.1
            return self._press(now)
        return self._ask(now)

    def _press(self, now):
        self.presses -= 1
        self.deadline = now + 0.002 if self.presses else self.look
        return self.direction

    def loudness(self):
        """What the listener gets, in 1/256 dB; muted is -32768."""
        return -32768 if self.mute else max(self.volume)

    # -- controls --------------------------------------------------------------
    def set_volume(self, channel, raw, now):
        """A write to FU 12; returns a HID event or None."""
        self.volume[channel - 1] = raw
        self.log.append((now, "vol%d" % channel, (raw,)))
        if channel != 2:
            return None
        if not self.turning:
            self.position = self.shown_index()      # the host moved the volume
            return None
        if self.model == "strict":
            self.waiting = False
            if self.matches():
                self.turning, self.deadline = False, None
                return None
            self.corrections += 1
            return self._ask(now)
        if self.model != "burst":
            self.deadline = now + 0.08
        return None

    def set_mute(self, value, now):
        self.mute = value
        self.log.append((now, "mute", (value,)))

    def writes(self):
        """What the host wrote to FU 12, in order: ("vol1", raw), ("mute", 0/1)..."""
        return [(what, data[0]) for _, what, data in self.log if what in ("vol1", "vol2", "mute")]


class FakeGsx(threading.Thread):
    """usbredir host side: QEMU connects to our socket."""

    HELLO, CONNECT, DISCONNECT, RESET, IF_INFO, EP_INFO, SET_CONF, GET_CONF, CONF_STATUS, SET_ALT, GET_ALT, \
        ALT_STATUS, ISO_START, ISO_STOP, ISO_STATUS, INT_START, INT_STOP, INT_STATUS = range(18)
    CANCEL, DISCONNECT_ACK, CONTROL, ISO, INTERRUPT = 21, 24, 100, 102, 103
    CAPS = 1 << 1 | 1 << 2 | 1 << 3 | 1 << 4 | 1 << 5 | 1 << 6

    def __init__(self, path, model="measured", trace=None, serial=STRINGS[3]):
        super().__init__(daemon=True)
        self.amp = Amp(model)
        self.serial = serial
        self.lock = threading.RLock()
        self.trace = open(trace, "w") if trace else None
        self.path = path
        if os.path.exists(path):
            os.unlink(path)
        self.server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        self.server.bind(path)
        self.server.listen(1)
        self.conn = None
        self.rx = b""
        self.wide_ids = False
        self.plugged = True
        self.running = True
        self.detents = []           # (time, step)
        self.wake_r, self.wake_w = os.pipe()
        self.events_sent = 0
        self.fail_writes = 0        # stall this many FU 12 writes
        self.write_delay = 0.0      # answer control writes this much later
        self.write_fault = None     # (control, channel) -> (delay, stall), or None to time out
        self.pending_controls = {}
        self.resets = 0
        self.questions = 0          # control transfers of any kind
        self.audio = {}             # alt setting -> last bytes received
        self.first_sound = None     # when something else than silence came, since forget_audio()
        self.heard = None           # the loudest the amp was while sound played, since forget_audio()
        self.chat_peak = 0          # the highest sample on the chat side, since forget_audio()
        self.rate = {}
        self.alt_history = []
        self.error = None
        # for an amp that is broken or means harm
        self.descriptors = DESCRIPTORS
        self.dead_after = None      # it stops answering after this many questions, see pull_out()
        self.dead = False
        self.lie = None             # function(request, unit, control, channel, right answer) -> answer
        self._usb_reset()

    # -- for the tests ---------------------------------------------------------
    def turn(self, detents, interval=0.25):
        """Turn the ring by that many detents; returns when the last one is due."""
        step = 1 if detents > 0 else -1
        with self.lock:
            start = max([time.monotonic()] + [t for t, _ in self.detents])
            for i in range(abs(detents)):
                self.detents.append((start + interval * i, step))
        os.write(self.wake_w, b"x")
        time.sleep(interval * abs(detents))

    def settled(self, timeout=5.0, quiet=0.3):
        """Wait until the ring is satisfied and nothing was written for a while."""
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            with self.lock:
                last = self.amp.log[-1][0] if self.amp.log else 0
                calm = not self.amp.turning and not self.detents
            if calm and time.monotonic() - last > quiet:
                return True
            time.sleep(0.02)
        return False

    def percent(self):
        """The Windows percent the amp holds, or None if the value is not on that scale."""
        with self.lock:
            a, b = self.amp.volume
        return TABLE.index(a) if a == b and a in TABLE else None

    def display(self):
        with self.lock:
            return self.amp.display()

    def clear(self):
        with self.lock:
            self.amp.log.clear()
            self.amp.corrections = 0
            self.events_sent = 0

    def writes(self):
        with self.lock:
            return self.amp.writes()

    def unplug(self):
        with self.lock:
            self.plugged = False
            self.detents.clear()
            self.pending_controls.clear()
            if self.conn:
                self._send(self.DISCONNECT, b"")

    def pull_out(self, wait_until_idle):
        """As unplug(), also while the computer is asking something.

        With real USB such a question fails at once, and a moment later the computer sees that the device is gone.
        QEMU never answers a question to a device that is not there any more; every one then takes five seconds,
        with any driver.  So here the errors come first, and the end when the computer has stopped asking."""
        with self.lock:
            self.dead = True
            self.detents.clear()
        wait_until_idle()
        self.unplug()

    def plug(self, retain=False):
        with self.lock:
            self.dead, self.dead_after = False, None
            self.amp.log.append((time.monotonic(), "plugged in", ()))
            if not retain:
                self.amp.power_on()
            self._usb_reset()
            self.plugged = True
            if self.conn and self.wide_ids:
                self._connect()

    def recorded(self, alt):
        with self.lock:
            return bytes(self.audio.get(alt, b""))

    def forget_audio(self):
        with self.lock:
            self.first_sound = self.heard = None
            self.chat_peak = 0
            self.audio.clear()

    def stop(self):
        if not self.running:
            return
        self.running = False
        os.write(self.wake_w, b"x")
        self.join(3)
        for s in (self.conn, self.server):
            if s:
                s.close()
        for fd in (self.wake_r, self.wake_w):
            os.close(fd)
        if self.trace:
            self.trace.close()
        if os.path.exists(self.path):
            os.unlink(self.path)

    # -- usb state -------------------------------------------------------------
    def _usb_reset(self):
        self.pending_controls.clear()
        self.config = 0
        self.alt = {i: 0 for i in range(6)}
        self.hid_on = False
        self.mic_on = False
        self.mic_sent = 0
        self.mic_start = 0.0

    # -- protocol ----------------------------------------------------------------
    def _send(self, kind, payload, ident=0):
        fmt = "<IIQ" if self.wide_ids else "<III"
        if self.trace and kind != self.ISO:
            self.trace.write("%.4f > %d %s\n" % (time.monotonic(), kind, payload.hex()))
        try:
            self.conn.sendall(struct.pack(fmt, kind, len(payload), ident) + payload)
        except OSError:
            self.conn = None

    def _connect(self):
        self._endpoints()
        self._send(self.CONNECT, struct.pack("<BBBBHHH", 1, 0, 0, 0, 0x1395, 0x00A1, 0x0845))

    def _endpoints(self):
        cls = [(1, 1), (1, 2), (1, 2), (1, 1), (1, 2), (3, 0)]
        pad = lambda v: bytes(v) + bytes(32 - len(v))
        self._send(self.IF_INFO, struct.pack("<I", 6) + pad(range(6)) + pad([c for c, _ in cls]) +
                   pad([s for _, s in cls]) + pad([]))
        kind, interval, intf, size = [255] * 32, [0] * 32, [0] * 32, [0] * 32
        kind[0] = kind[16] = 0
        size[0] = size[16] = 64

        # What is in use now, as the kernel reads it from the descriptors, broken ones too: QEMU stops with a failed
        # assertion when the kernel uses an endpoint it was not told about.
        interface, active, i = 0, False, 18
        while self.config and i + 2 <= len(self.descriptors) and self.descriptors[i] >= 2:
            d = self.descriptors[i:i + self.descriptors[i]]
            i += d[0]
            if d[1] == 4 and len(d) >= 9:
                interface, active = d[2], self.alt.get(d[2], 0) == d[3]
            elif d[1] == 5 and len(d) >= 7 and active:
                n = (d[2] & 0x80) >> 3 | d[2] & 0x0F
                if kind[n] == 255:
                    kind[n], interval[n], intf[n] = d[3] & 3, 1, interface & 31
                    size[n] = (d[4] | d[5] << 8) & 0x7FF
        self._send(self.EP_INFO, bytes(kind) + bytes(interval) + bytes(intf) +
                   struct.pack("<32H", *size))

    def _key(self, event):
        if event is None:
            return
        self.amp.log.append((time.monotonic(), "key", ("Vol+" if event == VOL_UP else "Vol-",)))
        self.events_sent += 1
        if self.hid_on and self.plugged:
            for data in (bytes([2, event]), bytes([2, 0])):
                self._send(self.INTERRUPT, struct.pack("<BBH", 0x82, 0, 2) + data)

    def _control(self, ident, body):
        ep, req, rtype, _, value, index, length = struct.unpack("<BBBBHHH", body[:10])
        if req == SET_CUR and rtype == 0x21 and index == (12 << 8 | 3):
            if self.write_fault is not None:
                decision = self.write_fault(value >> 8, value & 255)
                if decision is None:
                    return  # let the guest's USB request time out
                delay, stall = decision
            else:
                delay, stall = self.write_delay, False
            if delay:
                self.pending_controls[ident] = (time.monotonic() + delay, body, stall)
                return
            self._answer_control(ident, body, stall)
            return
        self._answer_control(ident, body)

    def _answer_control(self, ident, body, force_stall=False):
        ep, req, rtype, _, value, index, length = struct.unpack("<BBBBHHH", body[:10])
        self.pending_key = None
        data = body[10:]
        answer, stall = None, False
        now = time.monotonic()
        self.questions += 1
        if self.dead_after is not None:
            self.dead_after -= 1
            self.dead = self.dead or self.dead_after < 0
        if self.dead or force_stall:
            # Refused.  An I/O error would be nearer to the truth, but the kernel repeats such a question by itself,
            # and QEMU sometimes loses the repeated one.
            self._send(self.CONTROL, struct.pack("<BBBBHHH", ep, req, rtype, 4, value, index, 0), ident)
            return
        kind, recipient = rtype & 0x60, rtype & 0x1F
        if kind == 0 and req == 6:                      # GET_DESCRIPTOR
            what, n = value >> 8, value & 0xFF
            answer = {1: self.descriptors[:18], 2: self.descriptors[18:], 0x22: HID_REPORT if index == 5 else None}.get(what)
            if what == 1 and self.serial is None:
                answer = answer[:16] + b"\0" + answer[17:]
            if what == 3:
                answer = bytes([4, 3, 9, 4]) if n == 0 else None
                string = self.serial if n == 3 else STRINGS.get(n)
                if string is not None:
                    s = string.encode("utf-16le")
                    answer = bytes([len(s) + 2, 3]) + s
        elif kind == 0 and req == 0:                    # GET_STATUS
            answer = b"\0\0"
        elif kind == 0:                                 # CLEAR_FEATURE and the like
            answer = b""
        elif kind == 0x20 and recipient == 1 and index & 0xFF == 5:     # HID
            answer = b"" if not rtype & 0x80 else bytes(length)
        elif kind == 0x20 and recipient == 2:           # sampling frequency
            if req == SET_CUR:
                self.rate[index] = int.from_bytes(data[:3], "little")
                answer = b""
            else:
                answer = self.rate.get(index, 48000).to_bytes(3, "little")
        elif kind == 0x20 and recipient == 1:
            answer = self._feature(req, index >> 8, index & 0xFF, value >> 8, value & 0xFF, data, now)
            if self.lie and rtype & 0x80:
                answer = self.lie(req, index >> 8, value >> 8, value & 0xFF, answer)
        if answer is None:
            stall, answer = True, b""
        answer = answer[:length]
        sent = answer if rtype & 0x80 else b""
        self._send(self.CONTROL, struct.pack("<BBBBHHH", ep, req, rtype, 4 if stall else 0, value, index,
                                             0 if stall else (len(sent) if rtype & 0x80 else length)) + sent, ident)
        self._key(self.pending_key)

    def _feature(self, req, unit, intf, control, channel, data, now):
        amp = self.amp
        if req not in (SET_CUR, GET_CUR, GET_MIN, GET_MAX, GET_RES):
            return None         # snd-usb-audio also tries SET_RES
        if unit == 12 and intf == 3:
            if req == SET_CUR:
                if self.fail_writes:
                    self.fail_writes -= 1
                    amp.log.append((now, "stalled", (control, channel)))
                    return None
                if control == VOLUME and channel in (1, 2):
                    event = amp.set_volume(channel, struct.unpack("<h", data)[0], now)
                    self.pending_key = event
                    return b""
                if control == MUTE and channel == 0:
                    amp.set_mute(data[0], now)
                    return b""
                return None
            if control == VOLUME and channel in (1, 2):
                return struct.pack("<h", {GET_CUR: amp.volume[channel - 1], GET_MIN: -18944, GET_MAX: 0,
                                          GET_RES: 256}[req])
            if control == MUTE and channel == 0 and req == GET_CUR:
                return bytes([amp.mute])
            return None
        key = (unit, control, channel)
        if intf != 0 or key not in amp.chat:
            return None
        size = 1 if control == MUTE else 2
        if req == SET_CUR:
            amp.chat[key] = int.from_bytes(data[:size], "little", signed=size == 2)
            amp.log.append((now, "chat", key + (amp.chat[key],)))
            return b""
        ranges = {(2, VOLUME, 1): (-25, 0, 25), (2, VOLUME, 2): (-18944, 0, 256), (6, VOLUME, 0): (-7680, 1280, 256)}
        if req == GET_CUR:
            v = amp.chat[key]
        elif key in ranges:
            v = ranges[key][{GET_MIN: 0, GET_MAX: 1, GET_RES: 2}[req]]
        else:
            return None
        return v.to_bytes(size, "little", signed=size == 2)

    def _handle(self, kind, ident, body):
        if self.trace and kind != self.ISO:
            self.trace.write("%.4f < %d %s\n" % (time.monotonic(), kind, body.hex()))
        if kind == self.HELLO:
            self.wide_ids = True
            if self.plugged:
                self._connect()
        elif kind == self.RESET:
            self.resets += 1
            self.amp.log.append((time.monotonic(), "reset", ()))
            if self.amp.forgets:
                self.amp.power_on()
            self._usb_reset()
        elif kind == self.SET_CONF:
            self.config = body[0]
            self.alt = {i: 0 for i in range(6)}
            self._endpoints()
            self._send(self.CONF_STATUS, bytes([0, self.config]), ident)
        elif kind == self.GET_CONF:
            self._send(self.CONF_STATUS, bytes([0, self.config]), ident)
        elif kind == self.SET_ALT:
            self.alt[body[0]] = body[1]
            if body[0] == 4:
                self.alt_history.append(body[1])
            self._endpoints()
            self._send(self.ALT_STATUS, bytes([0, body[0], body[1]]), ident)
        elif kind == self.GET_ALT:
            self._send(self.ALT_STATUS, bytes([0, body[0], self.alt.get(body[0], 0)]), ident)
        elif kind == self.ISO_START:
            if body[0] == 0x81:
                self.mic_on, self.mic_sent, self.mic_start = True, 0, time.monotonic()
            self._send(self.ISO_STATUS, bytes([0, body[0]]), ident)
        elif kind == self.ISO_STOP:
            if body[0] == 0x81:
                self.mic_on = False
            self._send(self.ISO_STATUS, bytes([0, body[0]]), ident)
        elif kind == self.INT_START:
            self.hid_on = self.hid_on or body[0] == 0x82
            self._send(self.INT_STATUS, bytes([0, body[0]]), ident)
        elif kind == self.INT_STOP:
            self.hid_on = False
            self._send(self.INT_STATUS, bytes([0, body[0]]), ident)
        elif kind == self.CONTROL:
            self._control(ident, body)
        elif kind == self.CANCEL:
            self.pending_controls.pop(ident, None)
        elif kind == self.ISO:
            key = self.alt[4] if body[0] == 2 else "chat"
            if key != "chat" and any(body[4:]):
                if self.first_sound is None:
                    self.first_sound, self.heard = time.monotonic(), -32768
                self.heard = max(self.heard, self.amp.loudness())
            elif key == "chat" and any(body[4:]):
                self.chat_peak = max(self.chat_peak, max(map(abs, array.array("h", body[4:4 + (len(body) - 4) // 2 * 2]))))
            buf = self.audio.setdefault(key, bytearray())
            buf += body[4:]
            if len(buf) > 4_000_000:
                del buf[:2_000_000]

    def _read(self):
        data = self.conn.recv(1 << 18)
        if not data:
            self.conn, self.wide_ids, self.rx = None, False, b""
            return
        self.rx += data
        while True:
            fmt = "<IIQ" if self.wide_ids else "<III"
            size = struct.calcsize(fmt)
            if len(self.rx) < size:
                return
            kind, length, ident = struct.unpack(fmt, self.rx[:size])
            if len(self.rx) < size + length:
                return
            body, self.rx = self.rx[size:size + length], self.rx[size + length:]
            self._handle(kind, ident, body)

    def _timers(self):
        now = time.monotonic()
        while self.detents and self.detents[0][0] <= now:
            self._key(self.amp.detent(self.detents.pop(0)[1], now))
        self._key(self.amp.tick(now))
        for ident, (due, body, stall) in tuple(self.pending_controls.items()):
            if due <= now:
                del self.pending_controls[ident]
                self._answer_control(ident, body, stall)
        if self.mic_on and self.conn:
            due = int((now - self.mic_start) * 1000) + 70
            for _ in range(min(due - self.mic_sent, 100)):
                self._send(self.ISO, struct.pack("<BBH", 0x81, 0, 32) + struct.pack("<16h", *([1000, -1000] * 8)))
                self.mic_sent += 1

    def _wait(self):
        now = time.monotonic()
        t = 0.005 if self.mic_on else 0.05
        if self.detents:
            t = min(t, self.detents[0][0] - now)
        if self.amp.deadline is not None:
            t = min(t, self.amp.deadline - now)
        if self.pending_controls:
            t = min(t, min(due for due, _, _ in self.pending_controls.values()) - now)
        return max(0.0, t)

    def run(self):
        try:
            while self.running:
                watch = [self.conn or self.server, self.wake_r]
                ready, _, _ = select.select(watch, [], [], self._wait())
                with self.lock:
                    if self.wake_r in ready:
                        os.read(self.wake_r, 4096)
                    if self.conn is None:
                        if self.server in ready:
                            self.conn, _ = self.server.accept()
                            self.rx, self.wide_ids = b"", False
                            self._usb_reset()
                            self._send(self.HELLO, b"fake-gsx".ljust(64, b"\0") + struct.pack("<I", self.CAPS))
                        continue
                    if self.conn in ready:
                        self._read()
                    if self.conn:
                        self._timers()
        except Exception as e:      # a broken imitation must not look like a broken driver
            self.error = e
            raise
