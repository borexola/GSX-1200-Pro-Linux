# SPDX-License-Identifier: GPL-2.0-only
"""The kernel module in a VM with Ubuntu's kernel, against the imitation amp.

    python3 -B tests/vm/test_driver.py [-v] [Class[.test]]

GSX_VM_KERNEL, GSX_VM_KO and GSX_VM_MODULES select another kernel, module and /lib/modules (see run-debug.sh).
"""
import os
import random
import subprocess
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from fake_gsx import TABLE, FakeGsx     # noqa: E402
from vm import KREL, NEED_GIB, ROOT, VM, available_gib  # noqa: E402

KERNEL = os.environ.get("GSX_VM_KERNEL")
KO = os.environ.get("GSX_VM_KO")
MODULES = os.environ.get("GSX_VM_MODULES")
APPEND = os.environ.get("GSX_VM_APPEND", "")
SLOW = 4 if KERNEL else 1           # the debug kernel is slower
RUN = os.path.join(ROOT, "build", "run")
CTL = "amixer -q -D hw:%s cset iface=MIXER,name='PCM Playback %s',index=1 %s"


def build_module():
    if available_gib() < NEED_GIB:
        raise RuntimeError("less than %d GiB of memory available, not building a module" % NEED_GIB)
    stage = os.path.join(RUN, "stage")
    subprocess.run(["rm", "-rf", stage], check=True)
    os.makedirs(RUN, exist_ok=True)
    subprocess.run([os.path.join(ROOT, "scripts", "stage.sh"), stage], check=True)
    subprocess.run(["nice", "-n", "19", "ionice", "-c3", os.path.join(stage, "build.sh"), KREL, os.path.join(RUN, "state")], check=True,
                   stdout=subprocess.DEVNULL)
    return os.path.join(stage, "work", "snd-usb-gsx1200.ko")


def prepared_disk():
    """A disk with the module and its modprobe file in place, as install.sh leaves them."""
    disk = os.path.join(RUN, "driver.qcow2")
    if os.path.exists(disk):
        os.unlink(disk)
    vm = VM(disk="base.qcow2", kernel=KERNEL)
    try:
        vm.start()
        krel = vm.out("uname -r")
        if MODULES:
            vm.put(MODULES, "/lib/modules/" + krel)
        vm.put(KO or build_module(), "/lib/modules/%s/updates/dkms/snd-usb-gsx1200.ko" % krel)
        vm.put(os.path.join(ROOT, "system", "gsx1200-modprobe.conf"), "/etc/modprobe.d/gsx1200.conf")
        vm.put(os.path.join(ROOT, "system", "91-gsx1200-pro.rules"), "/etc/udev/rules.d/91-gsx1200-pro.rules")
        vm.run("depmod -a")
        # these tests are about the kernel; PipeWire has its own
        vm.run("systemctl --global mask pipewire.socket pipewire.service pipewire-pulse.socket "
               "pipewire-pulse.service wireplumber.service; sync")
        vm.later("poweroff")
        vm.proc.wait(30)
        subprocess.run(["qemu-img", "convert", "-O", "qcow2", vm.disk, disk], check=True)
    finally:
        vm.cleanup()
    return disk


DISK = None


def V(percent):
    return [("vol1", TABLE[percent]), ("vol2", TABLE[percent])]


class Base(unittest.TestCase):
    model = "measured"
    append = ""
    allow_trouble = False

    @classmethod
    def setUpClass(cls):
        global DISK
        if DISK is None:
            subprocess.run(["mkdir", "-p", "/tmp/opencode"])
            DISK = prepared_disk()
        cls.gsx = FakeGsx("/tmp/opencode/gsx-%d.sock" % os.getpid(), cls.model)
        cls.gsx.start()
        cls.vm = VM(cls.gsx.path, snapshot_of=DISK, append=cls.append + " " + APPEND, kernel=KERNEL)
        try:
            cls.vm.start()
            cls.wait_card()
        except Exception:
            cls.tearDownClass()
            raise

    @classmethod
    def tearDownClass(cls):
        cls.vm.cleanup()
        cls.gsx.stop()

    def tearDown(self):
        self.assertIsNone(self.gsx.error)
        self.assertEqual(self.vm.trouble(), [])

    @classmethod
    def wait_card(cls, timeout=20):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            card = cls.vm.out("grep -l 1395:00a1 /proc/asound/card*/usbid 2>/dev/null | tr -dc 0-9", check=False)
            if card and "PCM Playback Volume" in cls.vm.out("amixer -c %s controls" % card, check=False):
                cls.card = card
                cls.gsx.settled(3)
                return card
            time.sleep(0.1)
        raise AssertionError("the amp did not appear: " + cls.vm.out("dmesg | tail -30", check=False))

    def wait_gone(self, timeout=15):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            if self.vm.run("grep -l 1395:00a1 /proc/asound/card*/usbid", check=False).rc:
                return
            time.sleep(0.1)
        self.fail("the card is still there")

    def drivers(self, device="1395:00a1"):
        return self.vm.out("for d in /sys/bus/usb/devices/*; do "
                           "[ \"$(cat $d/idVendor 2>/dev/null):$(cat $d/idProduct 2>/dev/null)\" = %s ] || continue; "
                           "for i in $d:*; do basename \"$(readlink $i/driver)\"; done; done | sort | uniq -c | "
                           "awk '{print $2\"=\"$1}'" % device).split()

    def set(self, what, value):
        return self.vm.run(CTL % (self.card, what, value))

    def get(self, what="Volume"):
        out = self.vm.out("amixer -D hw:%s cget iface=MIXER,name='PCM Playback %s',index=1" % (self.card, what))
        return out.rsplit(": values=", 1)[1].split()[0]

    def start_at(self, percent, muted=False):
        self.set("Volume", percent)
        self.set("Switch", "off" if muted else "on")
        self.gsx.settled()
        self.gsx.clear()

    def check_settled(self, percent, detents):
        """The ring got what it wanted, once, and the driver agrees."""
        self.assertTrue(self.gsx.settled(8 * SLOW), "the volume keeps moving: %r" % self.gsx.amp.log[-20:])
        self.assertEqual(self.gsx.percent(), percent)
        self.assertEqual(int(self.get()), percent)
        self.assertLessEqual(self.gsx.events_sent, detents + 3)
        before = len(self.gsx.amp.log)
        time.sleep(0.7)
        self.assertEqual(len(self.gsx.amp.log), before, "something is written although nobody turns")


class Start(Base):
    def test_binding(self):
        self.assertEqual(self.drivers(), ["snd-usb-gsx1200=5", "usbhid=1"])
        self.assertIn("snd-usb-audio", " ".join(self.drivers("46f4:0002")))
        self.assertNotIn("gsx", " ".join(self.drivers("46f4:0002")))
        self.assertIn("kernel/sound/usb/snd-usb-audio.ko", self.vm.out("modinfo -F filename snd-usb-audio"))

    def test_a_first_writes(self):
        """The amp starts at -1 dB by itself.  The first thing it is told is -20 dB.

        alsactl, started by udev, then sets every new card to -20 dB as well.
        """
        log = self.gsx.writes()
        first = next(i for i in range(len(log)) if log[i:i + 3] == V(26) + [("mute", 0)])
        self.assertEqual([e for e in log[first:] if e[0] != "mute" and e[1] not in (TABLE[26], TABLE[27])], [], log)
        self.assertIn(self.gsx.percent(), (26, 27))

    def test_controls(self):
        out = self.vm.out("amixer -c %s contents" % self.card)
        self.assertIn("name='PCM Playback Volume',index=1\n  ; type=INTEGER,access=rw---R--,values=1,min=0,max=100", out)
        self.assertIn("name='PCM Playback Switch',index=1\n  ; type=BOOLEAN,access=rw------,values=1", out)
        for name in ("name='PCM Playback Volume'\n", "name='PCM Playback Switch'\n", "name='Mic Capture Volume'",
                     "name='Mic Capture Switch'"):
            self.assertIn(name, out)
        self.assertRegex(self.vm.out("cat /proc/asound/card%s/usbmixer" % self.card), r"volume=\d+ muted=0 .*in-sync=1")

    def test_refuses_nonsense(self):
        self.vm.run("python3 - <<'E'\n"
                    "import subprocess\n"
                    "for v in ('-1','101','99999'):\n"
                    "    subprocess.run(['amixer','-q','-D','hw:%s','cset',\"iface=MIXER,name='PCM Playback Volume',index=1\",v])\n"
                    "E" % self.card, check=False)
        self.assertTrue(0 <= int(self.get()) <= 100)
        self.assertIn(self.gsx.amp.volume[0], TABLE)

    def test_dB_scale(self):
        for percent in (0, 1, 26, 50, 75, 99, 100):
            self.start_at(percent)
            out = self.vm.out("amixer -D hw:%s sget 'PCM',1" % self.card)
            self.assertAlmostEqual(float(out.split("dB]")[0].rsplit("[", 1)[1]), TABLE[percent] / 256, delta=0.14)

    def test_boots_again_and_again(self):
        """Our module must always win over snd-usb-audio, whatever udev does first."""
        for _ in range(4 if KERNEL else 12):
            self.vm.hello.clear()
            self.vm.later("systemctl reboot -ff")
            self.assertTrue(self.vm.hello.wait(60))
            self.wait_card()
            self.assertEqual(self.drivers(), ["snd-usb-gsx1200=5", "usbhid=1"])


class Idle(Base):
    """What the driver costs while nobody touches anything."""

    def watch(self, seconds):
        """How often the driver's work ran, and how many control transfers there were."""
        trace = "/sys/kernel/tracing/"
        self.vm.run("cd %s; echo > trace; echo 1 > events/workqueue/workqueue_execute_start/enable; echo 1 > tracing_on" % trace)
        before = self.gsx.questions
        time.sleep(seconds)
        asked = self.gsx.questions - before
        ran = int(self.vm.out("cd %s; echo 0 > events/workqueue/workqueue_execute_start/enable; grep -c gsx_work trace; :" % trace))
        return ran, asked

    def test_nothing_happens(self):
        """A minute without sound, and a minute with music."""
        self.start_at(40)
        self.assertEqual(self.watch(60), (0, 0))
        self.assertEqual(self.vm.out("grep -c 'gsx\\|snd_usb' /proc/timer_list; :"), "0")     # nor is anything planned
        job = self.vm.begin("timeout 70 aplay -q -D hw:%s,1 -f S16_LE -c 8 -r 48000 -d 66 /dev/zero; true" % self.card, timeout=90)
        time.sleep(3)
        self.assertEqual(self.watch(60), (0, 0))
        self.vm.end(job)

    def test_the_measurement_works(self):
        self.start_at(40)
        self.gsx.turn(1)
        self.gsx.settled()
        def turn():
            time.sleep(1)
            self.gsx.turn(3, 0.2)
        import threading
        threading.Thread(target=turn).start()
        ran, asked = self.watch(4)
        self.assertGreaterEqual(ran, 3)
        self.assertGreaterEqual(asked, 6)               # three steps of two channels
        self.assertLess(asked, 20)

    def test_size(self):
        text = self.vm.out("awk '$1 ~ /^snd_usb_(gsx1200|audio)$/ {print $1, $2}' /proc/modules")
        size = {name: int(n) for name, n in (line.split() for line in text.splitlines())}
        print("\n    in memory: %s" % size, end=" ")
        self.assertLess(size["snd_usb_gsx1200"], size["snd_usb_audio"])


class Slider(Base):
    def test_every_percent(self):
        self.start_at(50)
        order = list(range(51, 101)) + list(range(99, -1, -1)) + list(range(1, 51))
        want = []
        for before, p in zip([50] + order, order):
            want += V(p)
            if p == 0:
                want.append(("mute", 1))
            if before == 0:
                want.append(("mute", 0))
        self.vm.run("for p in %s; do %s; done" % (" ".join(map(str, order)), CTL % (self.card, "Volume", "$p")),
                    timeout=120)
        self.gsx.settled()
        self.assertEqual(self.gsx.writes(), want)

    def test_same_value_is_not_written(self):
        self.start_at(40)
        self.set("Volume", 40)
        self.set("Switch", "on")
        self.assertEqual(self.gsx.writes(), [])

    def test_mute(self):
        self.start_at(40)
        self.set("Switch", "off")
        self.assertEqual((self.gsx.writes(), self.gsx.display()), ([("mute", 1)], "--"))
        self.set("Volume", 44)
        self.set("Switch", "on")
        self.assertEqual(self.gsx.writes(), [("mute", 1)] + V(44) + [("mute", 0)])
        self.assertEqual(self.gsx.display(), "44")

    def test_mute_and_zero(self):
        """0 % mutes the amp, but it is not the user's mute."""
        self.start_at(40)
        self.set("Volume", 0)
        self.assertEqual((self.get("Switch"), self.gsx.display()), ("on", "--"))
        self.set("Switch", "off")
        self.set("Volume", 10)
        self.assertEqual(self.gsx.display(), "--")      # still muted by the user
        self.set("Volume", 0)
        self.set("Switch", "on")
        self.assertEqual(self.gsx.display(), "--")      # still at 0 %
        self.assertEqual(self.gsx.writes(), V(0) + [("mute", 1)] + V(10) + V(0))

    def test_other_controls_stay_away(self):
        """The volume never touches the chat side, nor the master channel."""
        self.start_at(30)
        for p in (31, 0, 60):
            self.set("Volume", p)
        self.assertEqual([e for e in self.gsx.amp.log if e[1] == "chat"], [])


class Ring(Base):
    up_from_99 = 100

    def test_one_detent(self):
        self.start_at(50)
        self.gsx.turn(1)
        self.check_settled(52, 1)
        self.assertEqual(self.gsx.writes(), V(52))
        self.gsx.turn(-1)
        self.check_settled(50, 2)
        self.assertEqual(self.gsx.writes(), V(52) + V(50))

    def test_slow(self):
        self.start_at(50)
        self.gsx.turn(10, 0.3)
        self.check_settled(70, 10)
        self.assertEqual(self.gsx.writes(), sum((V(p) for p in range(52, 71, 2)), []))
        self.gsx.clear()
        self.gsx.turn(-20, 0.2)
        self.check_settled(30, 20)
        self.assertEqual(self.gsx.writes(), sum((V(p) for p in range(68, 29, -2)), []))

    def test_fast(self):
        for gap in (0.02, 0.005, 0.001):
            with self.subTest(gap=gap):
                self.start_at(20)
                self.gsx.turn(25, gap)
                self.check_settled(70, 25)
                self.gsx.clear()
                self.gsx.turn(-22, gap)
                self.check_settled(26, 22)
                self.assertTrue(all(raw in TABLE for what, raw in self.gsx.writes() if what != "mute"))

    def test_to_the_ends(self):
        self.start_at(90)
        self.gsx.turn(12, 0.01)
        self.check_settled(100, 12)
        self.assertEqual(self.gsx.display(), "99")
        self.gsx.turn(-60, 0.01)
        self.check_settled(0, 75)
        self.assertEqual(self.gsx.display(), "--")
        self.assertEqual(self.gsx.writes()[-3:], V(0) + [("mute", 1)])
        self.gsx.clear()
        self.gsx.turn(1)
        self.check_settled(2, 1)
        self.assertEqual(self.gsx.writes(), V(2) + [("mute", 0)])
        self.assertEqual(self.gsx.display(), "2")

    def test_from_odd_numbers(self):
        """The display shows odd values rounded up; a detent moves that number by 2."""
        for start, step, end in ((51, 1, 54), (51, -1, 50), (1, -1, 0), (1, 1, 4), (99, 1, self.up_from_99), (99, -1, 98)):
            with self.subTest(start=start, step=step):
                self.start_at(start)
                self.gsx.turn(step)
                self.check_settled(end, 1)

    def test_back_and_forth(self):
        self.start_at(50)
        rnd = random.Random(1200)
        position, detents = 25, 0
        for _ in range(40):
            step = rnd.choice((-3, -2, -1, 1, 2, 3))
            self.gsx.turn(step, rnd.choice((0.002, 0.01, 0.05)))
            position = max(0, min(50, position + step))
            detents += abs(step)
        self.check_settled(2 * position, 2 * detents)

    def test_while_muted(self):
        """As on Windows: turning up ends mute (volume first), turning down does not."""
        self.start_at(40, muted=True)
        self.gsx.turn(-1)
        self.check_settled(38, 1)
        self.assertEqual((self.gsx.writes(), self.get("Switch")), (V(38), "off"))
        self.gsx.turn(1)
        self.check_settled(40, 2)
        self.assertEqual((self.gsx.writes(), self.get("Switch")), (V(38) + V(40) + [("mute", 0)], "on"))

    def test_slider_while_turning(self):
        self.start_at(50)
        job = self.vm.begin("for i in $(seq 30); do %s; done" % (CTL % (self.card, "Volume", "$((20 + i * 2))")))
        self.gsx.turn(30, 0.02)
        self.vm.end(job)
        self.assertTrue(self.gsx.settled(8 * SLOW))
        self.assertEqual(self.gsx.percent(), int(self.get()))

    def test_keys_do_not_reach_the_desktop(self):
        self.start_at(50)
        job = self.vm.begin(r"""python3 - <<'E'
import glob, os, select, struct, time
dev = [d for d in glob.glob('/sys/class/input/event*') if 'GSX' in open(d + '/device/name').read()]
fd = os.open('/dev/input/' + os.path.basename(dev[0]), os.O_RDONLY)
end, keys = time.time() + 3, 0
while time.time() < end:
    if select.select([fd], [], [], 0.1)[0]:
        data = os.read(fd, 4096)
        for i in range(0, len(data), 24):
            kind, code, value = struct.unpack('<HHi', data[i + 16:i + 24])
            keys += kind == 1
print('devices', len(dev), 'keys', keys)
E""")
        time.sleep(0.8)
        self.gsx.turn(5, 0.1)
        self.assertEqual(self.vm.end(job).out.strip(), "devices 1 keys 0")
        self.check_settled(60, 5)

    def test_programs_are_told(self):
        """The ring's changes arrive as ALSA events (that is how PipeWire follows)."""
        self.start_at(50)
        job = self.vm.begin("timeout 3 stdbuf -oL amixer -c %s events; true" % self.card)
        time.sleep(0.8)
        self.gsx.turn(3, 0.3)
        out = self.vm.end(job).out
        self.assertEqual(out.count("event value: numid=9,iface=MIXER,name='PCM Playback Volume',index=1"), 3, out)


class RingStrict(Ring):
    """An amp that asks again at once until the value matches to 1/256 dB."""
    model = "strict"

    def check_settled(self, percent, detents):
        super().check_settled(percent, max(detents, 100))


class RingDisplay(Ring):
    model = "display"
    up_from_99 = 99      # it shows 99 already, so it does not ask for more


class Trouble(Base):
    def one_step_only(self):
        self.assertTrue(self.gsx.settled(16 * SLOW))
        told = [TABLE.index(v) for what, v in self.gsx.writes() if what in ("vol1", "vol2")]
        self.assertTrue(told)
        self.assertLessEqual(max(told), 24, told)
        self.assertEqual((self.gsx.percent(), int(self.get())), (22, 22))

    def test_ring_while_the_amp_refuses_for_long(self):
        self.start_at(20)
        self.gsx.fail_writes = 10000
        try:
            self.gsx.turn(1)
            time.sleep(3)
        finally:
            self.gsx.fail_writes = 0
        self.one_step_only()

    def test_ring_while_transfer_is_slow_or_times_out(self):
        for decision in ((3, False), None):
            with self.subTest(decision=decision):
                self.start_at(20)
                fault = iter([decision])
                self.gsx.write_fault = lambda _control, _channel: next(fault, (0, False))
                try:
                    self.gsx.turn(1)
                    self.one_step_only()
                finally:
                    self.gsx.write_fault = None

    def test_ring_while_the_guest_workqueue_is_starved(self):
        self.start_at(20)
        job = self.vm.begin(
            "old=$(cat /proc/sys/kernel/sched_rt_runtime_us); "
            "trap 'echo \"$old\" >/proc/sys/kernel/sched_rt_runtime_us' EXIT; "
            "echo -1 >/proc/sys/kernel/sched_rt_runtime_us; "
            "for cpu in $(seq 0 $(( $(nproc) - 1 ))); do "
            "timeout -k 1 1.2 taskset -c \"$cpu\" chrt -f 50 sh -c 'while :; do :; done' & done; wait",
            timeout=10)
        time.sleep(0.25)
        self.gsx.turn(1)
        self.assertEqual(self.vm.end(job).rc, 0)
        self.one_step_only()

    def test_amp_refuses_for_a_moment(self):
        self.start_at(50)
        self.gsx.fail_writes = 3
        self.vm.run(CTL % (self.card, "Volume", 64), check=False)
        self.assertTrue(self.gsx.settled(5, quiet=1.0))
        self.assertEqual((self.gsx.percent(), int(self.get())), (64, 64))

    def test_amp_refuses_the_ring(self):
        self.start_at(50)
        self.gsx.fail_writes = 2
        self.gsx.turn(2, 0.05)
        self.assertTrue(self.gsx.settled(5, quiet=1.0))
        self.assertEqual((self.gsx.percent(), int(self.get())), (54, 54))

    def test_gives_up_at_last(self):
        """An amp that never answers must not keep the driver busy for ever."""
        self.start_at(50)
        self.gsx.fail_writes = 10000
        self.vm.run(CTL % (self.card, "Volume", 64), check=False)
        time.sleep(4)
        before = self.gsx.fail_writes
        time.sleep(1.5)
        self.assertEqual(self.gsx.fail_writes, before)
        self.gsx.fail_writes = 0
        self.gsx.turn(1)
        self.assertTrue(self.gsx.settled(5))
        self.assertEqual(self.gsx.percent(), int(self.get()))

    def test_slow_amp(self):
        self.start_at(20)
        self.gsx.write_delay = 0.03
        try:
            self.gsx.turn(20, 0.004)
            self.assertTrue(self.gsx.settled(15))
            self.assertEqual((self.gsx.percent(), int(self.get())), (60, 60))
        finally:
            self.gsx.write_delay = 0


class Sleep(Base):
    def sleep(self, how="mem"):
        resets = self.gsx.resets
        self.gsx.clear()
        if how == "mem":
            job = self.vm.begin("sleep 0.3; echo mem > /sys/power/state", timeout=60)
            end = time.monotonic() + 20
            # From the second time on QEMU wakes up again at once, with or without an amp.
            while self.vm.qmp("query-status")["return"]["status"] != "suspended" and not self.vm.answered(job):
                if time.monotonic() > end:
                    self.fail("does not go to sleep: " + self.vm.console_text()[-1500:])
                time.sleep(0.05)
            time.sleep(0.5)
            self.vm.qmp("system_wakeup")
        else:
            job = self.vm.begin(how, timeout=60)
        r = self.vm.end(job)
        self.assertEqual(r.rc, 0, r.out)
        self.gsx.settled(5, quiet=0.6)
        return self.gsx.resets - resets

    def check_after(self, percent):
        """Same card, volume back on the amp although it forgot it, ring works."""
        self.assertEqual((self.gsx.percent(), int(self.get())), (percent, percent))
        self.assertEqual(self.drivers(), ["snd-usb-gsx1200=5", "usbhid=1"])
        self.gsx.clear()
        self.gsx.turn(2, 0.1)
        self.check_settled(percent + 4, 2)

    def test_suspend_to_ram(self):
        self.vm.run("grep -q deep /sys/power/mem_sleep && echo deep > /sys/power/mem_sleep")
        for percent in (44, 70):
            self.start_at(percent)
            self.assertGreater(self.sleep(), 0, "the amp was not reset; this test proves nothing")
            self.assertEqual(self.gsx.writes()[-3:], V(percent) + [("mute", 0)])
            self.check_after(percent)
        self.assertRegex(self.vm.out("dmesg"), r"reset full-speed USB device")

    def test_suspend_muted_and_at_zero(self):
        self.vm.run("grep -q deep /sys/power/mem_sleep && echo deep > /sys/power/mem_sleep")
        self.start_at(44, muted=True)
        self.sleep()
        self.assertEqual((self.gsx.percent(), self.gsx.display(), self.get("Switch")), (44, "--", "off"))
        self.start_at(0)
        self.sleep()
        self.assertEqual((self.gsx.percent(), self.gsx.display(), self.get("Switch")), (0, "--", "on"))

    def test_suspend_while_playing_and_turning(self):
        self.vm.run("grep -q deep /sys/power/mem_sleep && echo deep > /sys/power/mem_sleep")
        self.start_at(30)
        play = self.vm.begin("timeout 14 aplay -q -D hw:%s,1 -f S16_LE -c 8 -r 48000 /dev/zero" % self.card, timeout=40)
        time.sleep(0.5)
        self.gsx.turn(20, 0.04)
        self.sleep()
        self.vm.end(play)
        self.assertTrue(self.gsx.settled(8))
        self.assertEqual(self.gsx.percent(), int(self.get()))

    def test_amp_not_ready_after_waking(self):
        self.vm.run("grep -q deep /sys/power/mem_sleep && echo deep > /sys/power/mem_sleep")
        self.start_at(58)
        # the amp stalls the first writes after its reset
        self.gsx.fail_writes = 4
        self.sleep()
        self.assertTrue(self.gsx.settled(8, quiet=1.2))
        self.assertEqual((self.gsx.fail_writes, self.gsx.percent(), self.gsx.display()), (0, 58, "58"))

    def test_kernel_self_test_of_suspend(self):
        self.start_at(36)
        self.sleep("echo devices > /sys/power/pm_test && echo freeze > /sys/power/state; r=$?; "
                   "echo none > /sys/power/pm_test; exit $r")
        self.check_after(36)


class Plugging(Base):
    def test_unplug_and_plug(self):
        for _ in range(8):
            self.gsx.unplug()
            self.wait_gone()
            self.gsx.plug()
            self.wait_card()
            self.assertEqual(self.drivers(), ["snd-usb-gsx1200=5", "usbhid=1"])
        self.start_at(50)
        self.gsx.turn(1)
        self.check_settled(52, 1)

    def played_through(self, percent, muted, act):
        """What the amp was told, and how loud it was, while a program wants to play all the time."""
        self.start_at(percent, muted)
        job = self.vm.begin("end=$((SECONDS + 9)); while [ $SECONDS -lt $end ]; do c=$(grep -l 1395:00a1 /proc/asound/card*/usbid | "
                            "tr -dc 0-9); [ -n \"$c\" ] && timeout 9 aplay -q -D hw:$c,1 -f S16_LE -c 8 -r 48000 /dev/urandom "
                            "2>/dev/null; sleep 0.01; done; true")
        time.sleep(1.5)
        self.gsx.forget_audio()
        self.gsx.clear()
        act()
        self.wait_card()
        time.sleep(1.5)
        heard = self.gsx.heard
        self.vm.run("pkill aplay; true")
        self.vm.end(job)
        self.assertIsNotNone(heard, "no sound arrived")
        return self.gsx.writes(), heard

    VOLUMES = ((12, False), (62, False), (0, False), (100, False), (40, True))

    def test_the_volume_survives(self):
        """Unplugged, reset or loaded again: the same volume at once, and never another one in between.

        When the module is unloaded by hand nobody remembers more than the amp itself: then it is the same
        volume up to 26 %, and 26 % for everything above."""
        def plug():
            self.gsx.unplug()
            self.wait_gone()
            self.gsx.plug()

        def reload():       # not possible while something plays
            self.vm.run("for i in $(seq 100); do pkill aplay; modprobe -r snd-usb-gsx1200 2>/dev/null && exit; done; exit 1")
            self.wait_gone()
            self.load_again()

        # what alsactl kept from the last shutdown, when it was loud; or nothing, then it wants -20 dB
        self.start_at(90)
        self.vm.run("alsactl store")
        for act in (plug, self.usb_reset, reload, plug):
            if act is reload:
                self.vm.run("rm -f /var/lib/alsa/asound.state")
            for percent, muted in self.VOLUMES:
                with self.subTest(act.__name__, percent=percent, muted=muted):
                    writes, heard = self.played_through(percent, muted, act)
                    # as loud as before, never louder (heard since just before it happened)
                    self.assertEqual(heard, -32768 if muted or not percent else TABLE[percent])
                    if act is reload:       # nothing remembers it then, and an amp's own start can be loud
                        percent = min(percent, 26)
                    self.assertEqual({v for what, v in writes if what != "mute"}, {TABLE[percent]}, writes)
                    self.assertEqual({v for what, v in writes if what == "mute"}, {int(muted or not percent)}, writes)
                    self.assertEqual((self.get(), self.get("Switch")), (str(percent), "off" if muted else "on"))

    def test_alsactl_after_a_person(self):
        """alsactl runs at times nobody can predict, so it never replaces a volume that was chosen.  Others can,
        from the first moment on."""
        self.start_at(60)
        self.vm.run("alsactl store")
        self.start_at(20)
        for command in ("alsactl restore", "alsactl init", "systemctl restart alsa-restore.service; "
                        "alsactl restore"):
            self.vm.run(command, check=False)
            self.gsx.settled()
            self.assertEqual((self.get(), self.gsx.writes()), ("20", []), command)
        self.set("Switch", 0)
        self.vm.run("alsactl restore")
        self.assertEqual((self.get("Switch"), self.gsx.amp.mute), ("off", 1))
        self.set("Switch", 1)
        self.gsx.unplug()
        self.wait_gone()
        self.gsx.plug()
        self.wait_card()
        self.set("Volume", 44)
        self.vm.run("alsactl restore; udevadm settle")
        self.gsx.settled()
        self.assertEqual((self.get(), self.gsx.percent()), ("44", 44))

    def test_alsactl_for_an_amp_nobody_knows(self):
        """After starting the computer it is all there is.  It may write more than once, until a person does."""
        self.start_at(40)
        self.vm.run("alsactl store; cp /var/lib/alsa/asound.state /root/40")
        self.start_at(30)
        self.vm.run("alsactl store; cp /var/lib/alsa/asound.state /root/30")
        self.gsx.unplug()
        self.wait_gone()
        mine = self.gsx.serial
        self.gsx.serial = "C" + mine[1:]
        try:
            self.gsx.plug()
            self.wait_card()
            self.vm.run("udevadm settle")
            self.gsx.settled()
            self.assertEqual((self.get(), self.gsx.percent()), ("30", 30))
            self.vm.run("alsactl -f /root/40 restore")
            self.gsx.settled()
            self.assertEqual((self.get(), self.gsx.percent()), ("40", 40))
            self.vm.run("alsactl -f /root/30 restore")
            # what alsactl has set is kept like any other volume
            self.vm.run("cp /root/40 /var/lib/alsa/asound.state")
            self.gsx.unplug()
            self.wait_gone()
            self.gsx.plug()
            self.wait_card()
            self.vm.run("udevadm settle; alsactl -f /root/40 restore")
            self.gsx.settled()
            self.assertEqual((self.get(), self.gsx.percent()), ("30", 30))
        finally:
            self.gsx.unplug()
            self.wait_gone()
            self.gsx.serial = mine
            self.gsx.plug()
            self.wait_card()

    def test_udev_again(self):
        """Programs that install drivers make udev look at everything once more."""
        self.start_at(60)
        self.vm.run("alsactl store")
        self.start_at(20)
        self.vm.run("udevadm trigger --action=add --subsystem-match=sound; udevadm settle")
        self.gsx.settled()
        self.assertEqual((self.get(), self.gsx.writes()), ("20", []))

    def test_another_amp(self):
        """The volume belongs to one amp.  A second one starts quiet, and takes what alsactl kept for the card."""
        self.start_at(90)
        self.vm.run("rm -f /var/lib/alsa/asound.state")
        self.gsx.unplug()
        self.wait_gone()
        mine = self.gsx.serial
        self.gsx.serial = "B" + mine[1:]
        self.gsx.clear()
        try:
            self.gsx.plug()
            self.wait_card()
        finally:
            self.gsx.serial = mine
        self.assertLessEqual(max(v for what, v in self.gsx.writes() if what != "mute"), TABLE[27])
        self.assertIn(self.gsx.percent(), (26, 27))
        self.gsx.unplug()
        self.wait_gone()
        self.gsx.plug()
        self.wait_card()

    def test_amp_slow_to_get_ready(self):
        """No sound before the volume is set, even if the amp refuses at first."""
        for refusals in (1, 7, 15):
            with self.subTest(refusals):
                def plug():
                    self.gsx.unplug()
                    self.wait_gone()
                    self.gsx.fail_writes = refusals
                    self.gsx.plug()
                writes, heard = self.played_through(12, False, plug)
                self.assertEqual({v for what, v in writes if what != "mute"}, {TABLE[12]})
                self.assertEqual(heard, TABLE[12])
                self.assertEqual(self.gsx.fail_writes, 0)

    def test_amp_refuses_the_volume(self):
        """The main output starts with silence while the amp refuses, then recovers."""
        play = "timeout 3 aplay -q -D hw:%s,1 -f S16_LE -c 8 -r 48000 -d 1 /dev/urandom 2>&1"
        self.start_at(12)
        for act in ("plug", "sleep"):
            with self.subTest(act):
                self.gsx.fail_writes = 100000
                try:
                    if act == "plug":
                        self.gsx.unplug()
                        self.wait_gone()
                        self.gsx.plug()
                        self.wait_card()
                    else:
                        self.vm.run("echo devices > /sys/power/pm_test; echo mem > /sys/power/state; "
                                    "echo none > /sys/power/pm_test", timeout=60)
                    self.assertEqual(self.gsx.amp.volume, [-256, -256])     # loud, by itself
                    self.gsx.forget_audio()
                    self.gsx.clear()
                    self.assertEqual(self.vm.run(play % self.card, check=False).rc, 0)
                    self.assertEqual(self.vm.out("cat /sys/bus/usb/devices/*:1.3/gsx1200_ready").strip(), "0")
                    self.assertIsNone(self.gsx.first_sound)
                    tries = [w for w in self.gsx.writes() if w[0] != "stalled"]
                    self.assertEqual(tries, [])
                    time.sleep(4)                               # and it does not keep trying for ever
                    self.gsx.clear()
                    time.sleep(3)
                    self.assertEqual(self.gsx.amp.log, [])
                    # the chat side has nothing to do with it
                    self.vm.run("timeout 3 aplay -q -D hw:%s,0 -f S16_LE -c 1 -r 16000 -d 1 /dev/zero" % self.card)
                finally:
                    self.gsx.fail_writes = 0
                self.vm.run(play % self.card)
                self.assertEqual((self.gsx.heard, self.gsx.percent(), self.get()), (TABLE[12], 12, "12"))

    def test_unplug_while_playing(self):
        for _ in range(4):
            jobs = [self.vm.begin("timeout 8 aplay -q -D hw:%s,1 -f S16_LE -c 8 -r 48000 /dev/zero; true" % self.card),
                    self.vm.begin("timeout 8 aplay -q -D hw:%s,0 -f S16_LE -c 1 -r 16000 /dev/zero; true" % self.card),
                    self.vm.begin("timeout 8 arecord -q -D hw:%s,0 -f S16_LE -c 1 -r 16000 /dev/null; true" % self.card)]
            time.sleep(0.8)
            self.gsx.unplug()
            self.wait_gone()
            for j in jobs:
                self.vm.end(j)
            self.gsx.plug()
            self.wait_card()

    def test_unplug_while_turning(self):
        for i in range(12):
            self.start_at(20)
            self.gsx.write_delay = 0.004 * (i % 3)
            t = 0.03 + 0.02 * i
            import threading
            timer = threading.Timer(t, self.gsx.unplug)
            timer.start()
            self.gsx.turn(30, 0.004)
            timer.join()
            self.gsx.write_delay = 0
            self.wait_gone()
            self.gsx.plug()
            self.wait_card()

    def test_unplug_with_the_mixer_open(self):
        """The controls outlive the amp while a program holds the card."""
        job = self.vm.begin(r"""python3 - <<'E'
import ctypes, os, time
c = os.open('/dev/snd/controlC%s', os.O_RDWR)
a = ctypes.CDLL('libasound.so.2')
print('open', flush=True)
time.sleep(4)
try:
    os.read(c, 1)
except OSError as e:
    print('gone', e.errno)
os.close(c)
E""" % self.card)
        time.sleep(1)
        self.gsx.turn(5, 0.01)
        self.gsx.unplug()
        time.sleep(1)
        self.gsx.plug()
        self.vm.end(job)
        self.wait_card()

    def test_slider_and_ring_and_unplug_at_once(self):
        for _ in range(5):
            self.wait_card()
            job = self.vm.begin("for i in $(seq 200); do amixer -q -D hw:%s cset iface=MIXER,name='PCM Playback Volume',"
                                "index=1 $((i %% 101)) || break; amixer -q -D hw:%s cset iface=MIXER,"
                                "name='PCM Playback Switch',index=1 $((i %% 2)) || break; done; true" %
                                (self.card, self.card))
            self.gsx.turn(40, 0.01)
            self.gsx.unplug()
            self.vm.end(job)
            self.wait_gone()
            self.gsx.plug()
        self.wait_card()

    def usb_reset(self):
        self.vm.run(r"""python3 - <<'E'
import fcntl, glob
for d in glob.glob('/sys/bus/usb/devices/*/idProduct'):
    if open(d).read().strip() == '00a1':
        base = d.rsplit('/', 1)[0]
        path = '/dev/bus/usb/%03d/%03d' % (int(open(base + '/busnum').read()), int(open(base + '/devnum').read()))
        with open(path, 'wb') as f:
            fcntl.ioctl(f, 0x5514, 0)
E""")

    def test_usb_reset(self):
        """A reset by a program: the card is set up again."""
        self.start_at(50)
        self.usb_reset()
        self.wait_card()
        self.assertEqual(self.drivers(), ["snd-usb-gsx1200=5", "usbhid=1"])
        self.start_at(50)
        self.gsx.turn(1)
        self.check_settled(52, 1)

    def load_again(self):
        """In the right order: whoever comes first gets the amp."""
        self.vm.run("modprobe -r snd-usb-audio snd-usb-gsx1200; modprobe snd-usb-audio")
        self.wait_card()
        self.assertEqual(self.drivers(), ["snd-usb-gsx1200=5", "usbhid=1"])

    def test_module_unload_and_load(self):
        for _ in range(5):
            self.vm.run("modprobe -r snd-usb-gsx1200")
            self.wait_gone()
            self.load_again()
        self.start_at(50)
        self.gsx.turn(1)
        self.check_settled(52, 1)

    def test_unload_while_turning(self):
        for _ in range(6):
            self.start_at(20)
            job = self.vm.begin("sleep 0.1; modprobe -r snd-usb-gsx1200")
            self.gsx.turn(40, 0.008)
            self.vm.end(job)
            self.wait_gone()
            self.load_again()

    def test_other_sound_device_does_not_notice(self):
        other = self.vm.out("grep -l 46f4:0002 /proc/asound/card*/usbid | tr -dc 0-9")
        play = self.vm.begin("timeout 6 aplay -D hw:%s,0 -f S16_LE -c 2 -r 48000 /dev/zero 2>&1; echo rc=$?" % other)
        time.sleep(0.5)
        self.gsx.turn(20, 0.02)
        self.gsx.unplug()
        time.sleep(1.5)
        self.gsx.plug()
        out = self.vm.end(play).out
        self.assertIn("rc=124", out)
        self.assertNotIn("underrun", out)
        self.assertIn("snd-usb-audio", " ".join(self.drivers("46f4:0002")))
        self.assertNotIn("gsx", " ".join(self.drivers("46f4:0002")))
        self.wait_card()


class WithoutModule(Base):
    """A kernel for which our module could not be built: only the modprobe file is there."""

    def test_stock_driver_takes_over(self):
        self.vm.run("rm /lib/modules/$(uname -r)/updates/dkms/snd-usb-gsx1200.ko && depmod -a && sync")
        self.vm.hello.clear()
        self.vm.later("systemctl reboot")
        self.assertTrue(self.vm.hello.wait(60))
        self.wait_card()
        self.assertEqual(self.drivers(), ["snd-usb-audio=5", "usbhid=1"])
        self.assertIn("snd-usb-audio", " ".join(self.drivers("46f4:0002")))
        self.assertNotIn("gsx", " ".join(self.drivers("46f4:0002")))
        self.assertIn("max=74", self.vm.out("amixer -c %s contents" % self.card))
        self.vm.run("timeout 2 aplay -q -D hw:%s,1 -f S16_LE -c 8 -r 48000 /dev/zero; [ $? = 124 ]" % self.card)


if __name__ == "__main__":
    unittest.main(warnings="ignore")
