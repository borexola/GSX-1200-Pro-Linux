# SPDX-License-Identifier: GPL-2.0-only
"""An amp that is broken, or a device that only pretends to be the amp and means harm.

    python3 -B tests/vm/test_hostile.py [-v] [Hostile[.test]]
    tests/vm/run-debug.sh tests/vm/test_hostile.py -v        on the kernel that finds wrong memory accesses

GSX_SEED and GSX_ROUNDS change the random part.  After every case the kernel log must be clean and the
right amp must work.
"""
import os
import random
import re
import struct
import sys
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import fake_gsx                                     # noqa: E402
import test_driver                                  # noqa: E402
from fake_gsx import DESCRIPTORS, GET_CUR, TABLE    # noqa: E402

SEED = int(os.environ.get("GSX_SEED", "1"))
ROUNDS = int(os.environ.get("GSX_ROUNDS", "60"))
DEVICE, CONFIG = DESCRIPTORS[:18], DESCRIPTORS[18:]


def pieces(config):
    """The single descriptors in it."""
    out, i = [], 0
    while i < len(config):
        out.append(config[i:i + config[i]])
        i += config[i]
    return out


def whole(parts):
    """The other way round, with the right total length."""
    config = bytearray(b"".join(parts))
    config[2:4] = struct.pack("<H", len(config))
    return DEVICE + bytes(config)


def without(test):
    return whole([p for p in pieces(CONFIG) if not test(p)])


def changed(test, change):
    parts = []
    for p in pieces(CONFIG):
        if test(p):
            p = bytearray(p)
            change(p)
            p = bytes(p)
        parts.append(p)
    return whole(parts)


def at(index, value):
    def change(p):
        p[index] = value
    return change


UNIT_12 = bytes.fromhex("0a24060c0b01010202")
assert sum(p.startswith(UNIT_12) for p in pieces(CONFIG)) == 1


def interface(number):
    """All descriptors of one interface."""
    inside = [False]

    def test(p):
        if p[1] == 4:
            inside[0] = p[2] == number
        return inside[0]
    return test


# Broken in a way that matters to our part of the driver
CASES = {
    "no volume unit": without(lambda p: p.startswith(UNIT_12)),
    "volume unit is a mixer": changed(lambda p: p.startswith(UNIT_12), at(2, 4)),
    "volume unit too short": changed(lambda p: p.startswith(UNIT_12), at(0, 6)),
    "volume unit feeds itself": changed(lambda p: p.startswith(UNIT_12), at(4, 12)),
    "volume unit without controls": changed(lambda p: p.startswith(UNIT_12), at(6, 0)),
    "volume unit with controls of 0 bytes": changed(lambda p: p.startswith(UNIT_12), at(5, 0)),
    "volume unit with controls of 255 bytes": changed(lambda p: p.startswith(UNIT_12), at(5, 255)),
    "main side missing": without(interface(3)),
    "no main output": without(interface(4)),
    "main output is something else": changed(lambda p: p[1] == 4 and p[2] == 4, at(5, 255)),
    "main output without endpoint": without(lambda p: p[1] == 5 and p[2] == 0x02),
    "main output with 0 byte packets": changed(lambda p: p[1] == 5 and p[2] == 0x02, at(5, 0)),
    "two volume units": whole([q for p in pieces(CONFIG) for q in ([p, p] if p.startswith(UNIT_12) else [p])]),
    "chat side missing": without(interface(0)),
    "no ring": without(interface(5)),
    "ring twice": whole(pieces(CONFIG) + [bytes([9, 4, 6, 0, 1, 3, 0, 0, 0]), bytes.fromhex("092111010001223600"),
                                          bytes.fromhex("07058303400001")]),
    "no interfaces": whole(pieces(CONFIG)[:1]),
    "cut off in the middle": DEVICE + CONFIG[:200],
    "says it is longer": DEVICE + CONFIG[:2] + b"\xff\x7f" + CONFIG[4:],
    "a descriptor of length 0": changed(lambda p: p.startswith(UNIT_12), at(0, 0)),
    "USB audio version 2": changed(lambda p: p[1] == 4 and p[5] == 1, at(7, 0x20)),
    "USB audio version 3": changed(lambda p: p[1] == 4 and p[5] == 1, at(7, 0x30)),
}
assert DESCRIPTORS not in CASES.values()


# Runs in the VM: <module or function> <percent>
STARVE = """import sys
what, percent = sys.argv[1:]
kernel = sorted((int(l.split()[0], 16), l.split()[2]) for l in open("/proc/kallsyms"))
names = [name for _, name in kernel]
for line in open("/proc/modules"):
    if line.split()[0] == what:
        start = int(line.split()[5], 16)
        end = start + int(line.split()[1])
        break
else:
    i = names.index(what)
    start, end = kernel[i][0], next(address for address, _ in kernel[i:] if address > kernel[i][0])
i = names.index("xhci_alloc_command")
for name, value in (("require-start", hex(start)), ("require-end", hex(end)),
                    ("reject-start", hex(kernel[i][0])), ("reject-end", hex(kernel[i + 1][0])),
                    ("stacktrace-depth", 32), ("ignore-gfp-wait", "N"), ("verbose", 1), ("interval", 1), ("times", -1),
                    ("probability", percent)):
    with open("/sys/kernel/debug/failslab/" + name, "w") as f:
        f.write(str(value))
"""


class Hostile(test_driver.Base):
    def pull_out(self):
        """The kernel holds the lock of the root hub while it sets up a device, and this file needs that lock."""
        def wait_until_idle():
            for _ in range(2):
                time.sleep(0.05)
                self.vm.run("cat /sys/bus/usb/devices/usb1/bConfigurationValue > /dev/null", timeout=90)
        self.gsx.pull_out(wait_until_idle)
        self.wait_gone()

    def attack(self):
        """Plug it in like this, use it if there is anything to use, pull it out.  Did it become a sound card?"""
        if not self.gsx.plugged:
            self.gsx.plug()
        # as long as it takes, at most three seconds: some of these never become a card
        card = not self.vm.run("for i in $(seq 30); do grep -qs 1395:00a1 /proc/asound/card*/usbid && exit; sleep 0.1; done; "
                               "exit 1", check=False).rc
        self.gsx.turn(2, 0.01)
        self.vm.run("for c in $(grep -l 1395:00a1 /proc/asound/card*/usbid | tr -dc '0-9\\n'); do "
                    "amixer -c $c contents > /dev/null; amixer -q -c $c sset PCM,1 30%; amixer -q -c $c sset PCM 30%; "
                    "for d in 0 1; do for n in 1 2 8; do timeout 1 aplay -q -D hw:$c,$d -c $n -r 48000 -f S16_LE -d 1 /dev/zero; "
                    "done; timeout 1 arecord -q -D hw:$c,$d -f S16_LE -r 16000 -d 1 /dev/null; done; cat /proc/asound/card$c/usbmixer "
                    "/proc/asound/card$c/stream* > /dev/null; done 2> /dev/null; true")
        self.pull_out()
        return card

    def setUp(self):
        self.gsx.unplug()
        self.wait_gone()

    def tearDown(self):
        """The right amp again: works, with its volume, and nothing was damaged on the way."""
        self.gsx.descriptors, self.gsx.lie = DESCRIPTORS, None
        self.gsx.unplug()
        self.wait_gone()
        self.gsx.plug()
        self.wait_card()
        self.start_at(40)
        self.gsx.turn(2)
        self.check_settled(44, 2)
        super().tearDown()

    def test_broken_descriptors(self):
        for name, data in CASES.items():
            with self.subTest(name):
                self.gsx.descriptors = data
                self.attack()
                self.assertEqual(self.vm.trouble(), [])

    def test_random_descriptors(self):
        dice = random.Random(SEED)
        cards = 0
        for i in range(ROUNDS):
            data = bytearray(DESCRIPTORS)
            where = [dice.randrange(18 + 9, len(data)) for _ in range(dice.choice((1, 1, 2, 3, 6)))]
            for n in where:
                data[n] = dice.choice((0, 1, 2, 3, 0x24, 0x7F, 0x80, 0xFF, dice.randrange(256)))
            with self.subTest(seed=SEED, round=i, where=where):
                self.gsx.descriptors = bytes(data)
                cards += self.attack()
                self.assertEqual(self.vm.trouble(), [])
        print("\n    %d of %d still became a sound card" % (cards, ROUNDS), end=" ")
        self.assertGreater(cards, ROUNDS // 5)          # otherwise the test only reaches the USB core

    def test_lies(self):
        """Wrong answers to what the driver asks: too short, none, or impossible values."""
        def only_cur(value):
            return lambda req, unit, control, channel, right: value if req == GET_CUR else right
        for name, lie in (("one byte", only_cur(b"\x01")), ("nothing", only_cur(b"")), ("refused", only_cur(None)),
                          ("silent", only_cur(b"\x00\x80")), ("louder than possible", only_cur(b"\xff\x7f")),
                          ("everything refused", lambda *_: None),
                          ("random", lambda *_: os.urandom(random.randrange(4)))):
            with self.subTest(name):
                # as an amp nobody knows, otherwise its volume is not asked for
                mine = fake_gsx.STRINGS[3]
                fake_gsx.STRINGS[3] = "D" + name
                self.gsx.lie = lie
                self.gsx.clear()
                try:
                    self.gsx.plug()
                    self.wait_card()
                    told = [v for what, v in self.gsx.writes() if what in ("vol1", "vol2")]
                    self.assertTrue(told)
                    self.assertLessEqual(max(told), TABLE[27])      # whatever it says, it starts quiet
                    self.attack()
                finally:
                    fake_gsx.STRINGS[3] = mine
                self.assertEqual(self.vm.trouble(), [])

    def test_names(self):
        """Serial numbers that are long, strange or missing, and two amps that say they are the same."""
        mine = fake_gsx.STRINGS[3]
        try:
            for name in ("X" * 126, "", "../../etc/passwd", "%s%n%x", "\n\0\x1b[2J\"'$(reboot)", "\ud7ff\u202e" * 30, None):
                with self.subTest(repr(name)):
                    if name is None:
                        fake_gsx.STRINGS.pop(3, None)
                    else:
                        fake_gsx.STRINGS[3] = name
                    for _ in range(2):
                        self.gsx.plug()
                        self.wait_card()
                        self.gsx.unplug()
                        self.wait_gone()
                    self.assertEqual(self.vm.trouble(), [])
        finally:
            fake_gsx.STRINGS[3] = mine

    def test_pulled_out_while_it_is_set_up(self):
        """After every single question the kernel asks a new amp."""
        n = 0
        while True:
            self.gsx.plug()
            self.gsx.dead_after = n
            end = time.monotonic() + 1.5 * test_driver.SLOW
            while not self.gsx.dead and time.monotonic() < end:
                time.sleep(0.01)
            if not self.gsx.dead:           # there are not that many questions
                break
            self.pull_out()
            n += 1
        print("\n    pulled out after question 0 to %d" % (n - 1), end=" ")
        self.assertGreater(n, 40)

    def test_pulled_out_at_any_moment(self):
        dice = random.Random(SEED)
        for _ in range(ROUNDS):
            self.gsx.plug()
            time.sleep(dice.random())
            self.pull_out()
            time.sleep(dice.choice((0, 0, 0.1)))

    def test_flood_of_keys(self):
        """A ring that never stops: the computer stays usable and the volume in its range."""
        self.gsx.plug()
        self.wait_card()
        self.start_at(50)
        stop = time.monotonic() + 5
        n = 0
        while time.monotonic() < stop:
            for _ in range(50):
                self.gsx._send(self.gsx.INTERRUPT, struct.pack("<BBH", 0x82, 0, 2) + bytes([2, random.randrange(256)]))
                n += 1
            time.sleep(0.005)
        begin = time.monotonic()
        self.assertIn(int(self.get()), range(101))
        self.assertLess(time.monotonic() - begin, 2 * test_driver.SLOW)
        print("\n    %d reports in 5 s" % n, end=" ")

    def test_z_nothing_lost(self):
        """No memory of the driver is left without an owner after all that."""
        if self.vm.run("[ -f /sys/kernel/debug/kmemleak ]", check=False).rc:
            self.skipTest("only with the kernel of debug-kernel.sh")
        self.assertEqual(self.vm.trouble(), [])
        self.assertEqual(self.lost_memory(), [])

    def lost_memory(self, words=("gsx", "snd")):
        """What the kernel lost, if one of the functions that asked for it has such a name.  It takes two looks, some
        seconds apart, because what is just being handed over seems to be lost as well."""
        self.vm.run("sleep 6; echo scan > /sys/kernel/debug/kmemleak; sleep 6; echo scan > /sys/kernel/debug/kmemleak", timeout=200)
        text = self.vm.out("cat /sys/kernel/debug/kmemleak")
        self.vm.run("dmesg -C")         # it says there how many it found; the names decide, below
        with open(os.path.join(test_driver.ROOT, "build", "logs", "kmemleak.txt"), "a") as f:
            f.write("== %s, looking for %s\n%s\n" % (self.id(), words, text))
        lost = text.split("unreferenced object")[1:]
        return [r for r in lost if any(w in r for w in words)]


class OutOfMemory(Hostile):
    """Requests for memory fail while the amp is plugged in and used.  In a VM of its own, because the kernel itself
    does not always survive that in good health:

      * snd_card_init() (sound/core/init.c) loses one of the 32 places for sound cards;
      * snd_pcm_dev_register() (sound/core/pcm.c) leaves the output behind when registering the input fails, and the
        next card with that number does not start.

    Both happen with the kernel's own driver as well, which the second test shows, and are over after a restart."""
    KNOWN = ("cannot find the slot", "cannot create duplicate filename '/class/sound/pcm")

    def setUp(self):
        if self.vm.run("[ -d /sys/kernel/debug/failslab ]", check=False).rc:
            self.skipTest("only with the kernel of debug-kernel.sh")
        super().setUp()

    def tearDown(self):
        self.restart()              # ends with checking that the amp works
        super().tearDown()

    def restart(self):
        self.gsx.unplug()
        self.vm.hello.clear()
        self.vm.later("reboot -f")
        self.assertTrue(self.vm.hello.wait(120))
        self.vm.run("dmesg -n 1")       # each failure prints something, and the console is slow

    def starve(self, what, percent):
        """From now on so many percent of the requests for memory fail that are made while this module or function is at work,
        also by the kernel functions it calls.  0 ends it.

        Left out is xhci_alloc_command().  The driver of the USB controller calls it in an interrupt that can come
        at that moment; when it gets no memory, that USB port hangs, with every driver."""
        self.vm.run("python3 - %s %d <<'E'\n%sE" % (what, percent, STARVE))

    def shortage(self, module, rounds):
        failed = restarts = lived = 0
        for percent in (2, 5, 10, 20, 50, 100) * rounds:
            self.vm.run("modprobe %s; dmesg -C" % module)       # after a restart it may not be there yet
            self.starve(module, percent)
            try:
                self.attack()
            finally:
                self.starve(module, 0)
            # and now the same amp with enough memory
            self.gsx.plug()
            end = time.monotonic() + 15
            while True:
                log = self.vm.out("dmesg")
                works = not self.vm.run("c=$(grep -l 1395:00a1 /proc/asound/card*/usbid | tr -dc 0-9); "
                                        "amixer -q -c $c sset PCM,1 30%", check=False).rc
                known = any(w in log for w in self.KNOWN)
                if works or known:
                    break
                self.assertLess(time.monotonic(), end, "the amp does not come back:\n" + log[-3000:])
                time.sleep(0.2)
            failed += log.count("FAULT_INJECTION: forcing a failure")
            lived += works
            bad = [line for line in log.splitlines() if any(w in line for w in (
                "WARNING:", "BUG:", "Oops", "general protection", "refcount_t", "KASAN", "possible circular"))]
            self.assertEqual(bad, [])
            self.pull_out()
            if known:
                # what our own part of the driver asked for must not be lost even then
                self.assertEqual(self.lost_memory(("gsx_", "snd_gsx1200")), [])
                restarts += 1
                self.restart()
        print("\n    %s: %d requests failed; the amp worked again after %d of %d shortages, and %d times only after a restart "
              "because of the kernel's mistakes" % (module, failed, lived, 6 * rounds, restarts), end=" ")
        self.assertGreater(failed, 50)

    def test_out_of_memory(self):
        self.shortage("snd_usb_gsx1200", max(1, ROUNDS // 5))
        self.assertEqual(self.lost_memory(("gsx_", "snd_gsx1200")), [])

    def number(self):
        """The number of the amp's sound card, None if it does not become one."""
        out = self.vm.run("for i in $(seq 50); do grep -l 1395:00a1 /proc/asound/card*/usbid 2> /dev/null && exit; sleep 0.1; done; "
                          "exit 1", check=False).out
        return int(re.search(r"card(\d+)", out).group(1)) if out else None

    def test_the_kernels_own_driver(self):
        """The two mistakes named above, without our module.  If this fails, the kernel was repaired, and the exceptions
        here can go."""
        self.vm.run("mv /etc/modprobe.d/gsx1200.conf /root/; echo 'install snd-usb-gsx1200 /bin/false' > /etc/modprobe.d/no.conf; sync")
        try:
            self.restart()
            self.gsx.plug()
            first = self.number()
            self.assertIn("snd-usb-audio", self.vm.out("ls /sys/bus/usb/drivers"))
            self.assertEqual(self.vm.run("grep -q snd_usb_gsx1200 /proc/modules", check=False).rc, 1)
            self.pull_out()
            self.gsx.plug()
            self.assertEqual(self.number(), first)      # the same number again, as it should be
            self.pull_out()

            self.starve("snd_card_init", 100)
            self.gsx.plug()
            self.assertIsNone(self.number())
            self.starve("snd_card_init", 0)
            self.pull_out()
            self.gsx.plug()
            lost = self.number() - first    # there is enough memory again, but the places are gone, one for each try
            self.assertGreater(lost, 0)
            self.pull_out()

            self.vm.run("dmesg -C")
            for n in range(1, 61):
                self.starve("snd_pcm_dev_register", 5)
                self.gsx.plug()
                time.sleep(0.4 * test_driver.SLOW)
                self.starve("snd_pcm_dev_register", 0)
                self.pull_out()
                self.gsx.plug()
                there = self.number()
                self.pull_out()
                if there is None:
                    break
            self.assertIsNone(there)
            self.assertIn(self.KNOWN[1], self.vm.out("dmesg"))
            print("\n    snd_usb_audio: %d places for sound cards lost at once; an output left behind after %d shortages" %
                  (lost, n), end=" ")
        finally:
            self.vm.run("rm /etc/modprobe.d/no.conf; mv /root/gsx1200.conf /etc/modprobe.d/; sync")


# only the tests of its own, not the ones of Hostile once more
for name in dir(Hostile):
    if name.startswith("test_"):
        setattr(OutOfMemory, name, None)


if __name__ == "__main__":
    os.makedirs("/tmp/opencode", exist_ok=True)
    unittest.main()
