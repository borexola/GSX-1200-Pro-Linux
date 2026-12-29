#!/usr/bin/python3 -B
# SPDX-License-Identifier: GPL-2.0-only
"""The volume, over and over: is it ever wrong, and is the amp ever louder than before?

    python3 -B tests/vm/test_volume.py [cycles of each kind, default 100] [kind ...]
    GSX_OLD=1 python3 -B tests/vm/test_volume.py 20        the earlier code; this must fail
    GSX_STOCK=1 python3 -B tests/vm/test_volume.py 20      our driver, but WirePlumber without our settings

A VM with the real driver, PipeWire and WirePlumber, short of processor time, with an amp that answers late.
Music plays on the main output and on the chat output all the time.  In every cycle

  * the volume is set by a program that exits at once (wpctl) or by one that stays (like GNOME's), and
    usually turned at the ring afterwards, so whatever was saved is old;
  * then something happens: replug, switch, switch+replug, wireplumber, suspend, or suspend+ring;
  * then the desktop (a program that was there all the time and one that asks now), the display and the amp must
    show what they showed before, chat, microphone and mode as well;
  * and in the complete log of what was sent to the amp there must be nothing louder than before, for not one
    millisecond, and no end of a mute.  The amp starts at -1 dB and not muted by itself, so how loud it was at
    every packet of music that arrived is checked too.

Unplugging a USB sound card in the very moment WirePlumber sets it up can make WirePlumber hang, with any card and
without our settings too (GSX_STOCK=1 shows it).  Those cycles are counted in a column of their own; WirePlumber is
started again, and the volume must still be right and never louder.

Every cycle goes to build/logs/volume-*.jsonl, with the events of those that failed.
"""
import collections
import json
import os
import random
import re
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import test_system as system                    # noqa: E402
from fake_gsx import TABLE                      # noqa: E402

STOCK = bool(os.environ.get("GSX_STOCK"))       # WirePlumber as Ubuntu ships it, to tell its mistakes from ours
KINDS = ("replug", "switch", "switch+replug", "wireplumber", "suspend")
VOLUMES = ((12, False), (0, False), (30, True), (62, False), (4, False), (100, False), (30, False), (1, False), (12, True),
           (46, False))
CHAT, MIC = 40, 55
LOUD = 12000                                    # samples of the music, a constant
LOGS = os.path.join(system.ROOT, "build", "logs")
DESK = "/run/user/1000/gsx-desktop"
MUSIC = """import sys
frame = (%d).to_bytes(2, "little") * int(sys.argv[1])
while True:
    sys.stdout.buffer.write(frame * 480)
""" % LOUD


class Endurance:
    def __init__(self, seed):
        self.random = random.Random(seed)
        self.m = system.Machine(system.installed_disk())
        self.gsx, self.vm = self.m.gsx, self.m.vm
        self.mode = "surround"
        self.sleeps = 0

    def prepare(self):
        m = self.m
        m.wait_sound()
        if STOCK:
            self.vm.run("rm /etc/wireplumber/wireplumber.conf.d/50-gsx1200-pro.conf")
            m.user("systemctl --user restart wireplumber")
            m.wait_sound()
        here = os.path.dirname(os.path.abspath(__file__))
        self.vm.put(os.path.join(here, "desktop.py"), "/usr/local/lib/desktop.py")
        self.vm.run("cat > /usr/local/lib/music.py <<'E'\n%sE" % MUSIC)
        for name, command in (
                ("desktop", "python3 -B /usr/local/lib/desktop.py " + DESK),
                ("music", "sh -c 'python3 /usr/local/lib/music.py 2 | pw-cat -p -a --channels 2 --format s16 --rate 48000 -'"),
                ("chatter", "sh -c 'python3 /usr/local/lib/music.py 1 | pw-cat -p -a --channels 1 --format s16 --rate 48000 "
                            "--target %s -'" % (m.nodes().get("chat-output") or m.nodes()["analog-chat-output"])["name"])):
            m.user("systemd-run --user -q --unit=%s -p Restart=always -p RestartSec=1 %s" % (name, command))
        self.wait(lambda s: s.get("main"), 15)
        for self.mode in ("stereo", "surround"):        # the default output in both, like GSX Control does it
            self.tell("mode", self.mode)
            self.wait(lambda s: s["mode"] == self.mode, 10)
            time.sleep(1.5)
            self.tell("default", "main")
            time.sleep(1.5)
        self.tell("volume", "chat", CHAT)
        self.tell("volume", "mic", MIC)
        self.wait(lambda s: s["chat"] == [CHAT, False] and s["mic"] == [MIC, False], 10)
        time.sleep(2)

    # -- the program that stays ------------------------------------------------
    def tell(self, *what):
        self.vm.run("cat > %s/do <<'E'\n%s\nE" % (DESK, json.dumps(what)))

    def seen(self):
        try:
            return json.loads(self.vm.run("cat %s/desktop.json" % DESK, check=False).out)
        except ValueError:
            return {}

    def wait(self, wanted, timeout):
        """Until what it sees is as wanted; returns the last it saw."""
        end = time.monotonic() + timeout
        while True:
            s = self.seen()
            if s.get("main") and s.get("chat") and s.get("mic") and wanted(s):
                return s
            if time.monotonic() > end:
                return s
            time.sleep(0.15)

    # -- what the amp was told --------------------------------------------------
    def told(self, mark):
        """Everything the host told the amp since mark: the loudest volume, and whether it ever ended the mute."""
        with self.gsx.lock:
            log = list(self.gsx.amp.log[mark:])
        return (max((data[0] for _, what, data in log if what in ("vol1", "vol2")), default=-32768),
                any(what == "mute" and not data[0] for _, what, data in log))

    # -- one cycle ----------------------------------------------------------------
    def choose_volume(self, percent, muted):
        """Set it in a random way, so that what WirePlumber and alsactl saved is usually something else."""
        r, m = self.random, self.m
        way = r.choice(("wpctl", "desktop", "ring", "ring"))
        start = percent
        if way == "ring":
            start = min(100, max(0, percent + 2 * r.choice((-12, -4, 4, 15))))
            start += (start ^ percent) & 1
            if abs(start) > 100 or percent & 1:
                way, start = "desktop", percent
        self.tell("mute", "main", False)
        if way == "wpctl":
            m.user("wpctl set-volume %d %.2f 2>/dev/null" % (m.main()["id"], start / 100))
        else:
            self.tell("volume", "main", start)
        end = time.monotonic() + 10
        while self.gsx.percent() != start and time.monotonic() < end:
            time.sleep(0.05)
        self.gsx.settled(5)
        time.sleep(r.choice((0, 0.3, 1.5)))             # WirePlumber saves after a second
        if start != percent:
            self.gsx.turn((percent - start) // 2, 0.02)
            self.gsx.settled(5)
        if muted:
            self.tell("mute", "main", True)
            self.gsx.settled(5)
        return way

    def switch(self):
        self.mode = "stereo" if self.mode == "surround" else "surround"
        if self.random.random() < 0.5:
            self.tell("mode", self.mode)
        else:
            card = self.m.card()
            name = system.STEREO if self.mode == "stereo" else system.SURROUND
            index = next(p["index"] for p in card["params"]["EnumProfile"] if p["name"] == name)
            self.m.user("wpctl set-profile %d %d 2>/dev/null" % (card["id"], index))

    def replug(self):
        self.gsx.unplug()
        self.wait_no_amp()
        time.sleep(self.random.choice((0, 0.2, 1.2)))
        self.gsx.plug()

    def wait_no_amp(self):
        end = time.monotonic() + 15
        while self.vm.run("grep -q GSX /proc/asound/cards", check=False).rc == 0:
            if time.monotonic() > end:
                raise AssertionError("the card does not go away")
            time.sleep(0.05)

    def suspend(self):
        job = self.vm.begin("sleep 0.2; echo mem > /sys/power/state", timeout=90)
        end = time.monotonic() + 30
        while self.vm.qmp("query-status")["return"]["status"] != "suspended" and not self.vm.answered(job):
            if time.monotonic() > end:
                raise AssertionError("does not go to sleep")
            time.sleep(0.05)
        self.vm.qmp("system_wakeup")
        assert self.vm.end(job).rc == 0, "sleeping failed"

    def act(self, kind):
        r = self.random
        if kind == "replug":
            self.replug()
        elif kind == "switch":
            self.switch()
        elif kind == "switch+replug":
            self.switch()
            self.gap = r.choice((0, 0, 0.05, 0.3, 1.5))
            time.sleep(self.gap)
            self.replug()
        elif kind == "wireplumber":
            self.m.user("systemctl --user reset-failed; systemctl --user restart wireplumber")
        elif kind == "suspend":
            self.suspend()

    def hangs(self):
        """Is it WirePlumber's own mistake (README, "Known limits")?  It has all of these signs:

        the kernel has the card, WirePlumber uses a processor without a pause, and it still holds the control
        device of the card that is gone."""
        seen = self.vm.out("p=$(pgrep -xo wireplumber); a=$(awk '{print $14+$15}' /proc/$p/stat); sleep 3; "
                           "b=$(awk '{print $14+$15}' /proc/$p/stat); echo $((b-a)); ls -l /proc/$p/fd | grep -c "
                           "'controlC.*deleted'; grep -c GSX /proc/asound/cards", check=False).split()
        return len(seen) == 3 and int(seen[0]) > 100 and int(seen[1]) > 0 and int(seen[2]) > 0

    def cycle(self, kind, percent, muted):
        gsx, r = self.gsx, self.random
        way = self.choose_volume(percent, muted)
        want = [percent, muted]
        errors = []
        s = self.wait(lambda s: s["main"] == want, 8)
        if s.get("main") != want or gsx.percent() != percent:
            errors.append("before: desktop %s, amp %s" % (s.get("main"), gsx.percent()))
        silent = muted or percent == 0
        limit = -32768 if silent else TABLE[percent]

        load = r.choice((0, 2, 6))
        if load:
            self.m.vm.run("for i in $(seq %d); do timeout 60 sh -c 'while :; do :; done' & done >/dev/null 2>&1; true" % load)
        guests = r.random() < 0.4               # programs that ask and leave at once
        if guests:
            self.m.user("timeout 8 sh -c 'while :; do wpctl status; wpctl get-volume @DEFAULT_SINK@; sleep 0.0%d; done' "
                        ">/dev/null 2>&1 &" % r.randrange(1, 9))
        gsx.write_delay = r.choice((0, 0, 0.005, 0.03))
        with gsx.lock:
            mark = len(gsx.amp.log)
        gsx.forget_audio()
        start = time.monotonic()
        self.gap = None
        self.act(kind)

        if self.gap is not None and self.gap < 1:
            # Unplugged before the switch was over.  Either mode is right then, but it must be one of them.
            time.sleep(3)
            self.mode = self.wait(lambda s: s["main"], 12).get("mode") or self.mode

        # back again, without asking PipeWire for anything
        def fine(s):
            return (s["main"] == want and s["chat"] == [CHAT, False] and s["mic"] == [MIC, False] and
                    s["mode"] == s["shown"] == self.mode)
        time.sleep(1.0 if kind in ("switch", "wireplumber") else 0.5)
        s = self.wait(fine, 20)
        took = time.monotonic() - start
        time.sleep(1.2)
        if load:
            self.vm.run("pkill -f '[w]hile :; do :; done'; true")
        gsx.write_delay = 0
        gsx.settled(5)

        hung = not s.get("main") and self.hangs()
        if hung:
            # The amp must not be louder now either.  Then go on as a user would.
            self.m.user("systemctl --user reset-failed; systemctl --user restart wireplumber")
            self.m.wait_sound()
            self.mode = self.wait(lambda s: s["main"], 12).get("mode") or self.mode

        def check(when):
            s = self.wait(fine, 3)
            for part, wanted in (("main", want), ("chat", [CHAT, False]), ("mic", [MIC, False]), ("mode", self.mode),
                                 ("shown", self.mode)):
                if s.get(part) != wanted:
                    errors.append("%s: %s is %s, not %s" % (when, part, s.get(part), wanted))
        check("desktop")
        shown = self.m.desktop()
        if list(shown) != want:
            errors.append("wpctl: %s, not %s" % (shown, want))
        time.sleep(0.4)
        check("desktop after wpctl")
        if gsx.percent() != percent or gsx.amp.mute != int(silent):
            errors.append("amp: %s, mute %d" % (gsx.percent(), gsx.amp.mute))
        display = "--" if silent else str(min(99, percent + percent % 2))
        if gsx.display() != display:
            errors.append("display: %s, not %s" % (gsx.display(), display))
        loudest, unmuted = self.told(mark)
        if loudest > TABLE[percent]:
            errors.append("LOUDER: told %s, before %s" % (loudest, TABLE[percent]))
        if unmuted and silent:
            errors.append("LOUDER: the mute was ended")
        # while muted, PipeWire sends silence: then it is enough that something comes
        with gsx.lock:
            back = any(data for alt, data in gsx.audio.items() if alt in (2, 3)) if silent else gsx.heard is not None
        if not back:
            errors.append("the music did not come back")
        if gsx.heard is not None and gsx.heard > limit:
            errors.append("LOUDER: music at %s, before %s" % (gsx.heard, limit))
        expected = LOUD * (CHAT / 100) ** 3 * 2         # the main music goes there while there is no main output
        chat = gsx.chat_peak / expected
        if chat > 1.2:
            errors.append("CHAT LOUDER: peak %.2f times the allowed level" % chat)
        with gsx.lock:
            events = [(round(t - start, 4), what, *data) for t, what, data in gsx.amp.log[mark:]]
        record = dict(kind=kind, percent=percent, muted=muted, way=way, mode=self.mode, load=load, guests=guests,
                      gap=self.gap, wireplumber_hung=hung,
                      seconds=round(took, 1), told=loudest, heard=gsx.heard, chat_peak=round(chat, 2), errors=errors)
        if errors:
            record.update(events=events, desktop=s)
            record["wireplumber_log"] = self.m.user(
                "journalctl --user -b --no-pager -u wireplumber -n 60", check=False)
        if errors:                              # start the next cycle from a good state
            self.tell("volume", "chat", CHAT)
            self.tell("volume", "mic", MIC)
            self.mode = self.wait(lambda s: s["mode"], 5).get("mode") or self.mode
            time.sleep(1.5)
        return record


def main():
    args = sys.argv[1:]
    cycles = int(args.pop(0)) if args and args[0].isdigit() else 100
    kinds = args or KINDS
    seed = int(os.environ.get("GSX_SEED", time.time()))
    os.makedirs(LOGS, exist_ok=True)
    os.makedirs(system.RUN, exist_ok=True)
    if not os.environ.get("GSX_KEEP_DISKS"):
        for old in ("installed.qcow2", "installed-old.qcow2"):
            if os.path.exists(os.path.join(system.RUN, old)):
                os.unlink(os.path.join(system.RUN, old))
    path = os.path.join(LOGS, "volume-%s%s.jsonl" % ("old-" if system.OLD else "", time.strftime("%Y%m%d-%H%M%S")))
    print("%d cycles each of %s, seed %d%s\nlog: %s" % (cycles, ", ".join(kinds), seed,
          ", OLD CODE" if system.OLD else "", os.path.relpath(path, system.ROOT)), flush=True)
    done, failed, louder, chat, hung = (collections.Counter() for _ in range(5))
    stop = False
    e = Endurance(seed)
    try:
        e.prepare()
        cores = sorted(e.random.sample(sorted(os.sched_getaffinity(0)), 2))
        subprocess.run(["taskset", "-a", "-p", "-c", ",".join(map(str, cores)), str(e.vm.proc.pid)],
                       stdout=subprocess.DEVNULL, check=True)
        with open(path, "w") as log:
            log.write(json.dumps(dict(cycles=cycles, seed=seed, old=system.OLD)) + "\n")
            for i in range(cycles):
                for j, kind in enumerate(kinds):
                    percent, muted = VOLUMES[(i + 3 * j) % len(VOLUMES)]
                    record = e.cycle(kind, percent, muted)
                    log.write(json.dumps(record) + "\n")
                    log.flush()
                    done[kind] += 1
                    failed[kind] += bool(record["errors"])
                    louder[kind] += any(x.startswith("LOUDER:") for x in record["errors"])
                    chat[kind] += any(x.startswith("CHAT LOUDER:") for x in record["errors"])
                    hung[kind] += record["wireplumber_hung"]
                    if record["errors"]:
                        print("%3d %-14s %3d%s %s" % (i + 1, kind, percent, " muted" if muted else "",
                                                      "; ".join(record["errors"])), flush=True)
                        if os.environ.get("GSX_FAIL_FAST") == "1":
                            stop = True
                            break
                if stop:
                    break
                if (i + 1) % 10 == 0:
                    print("%3d rounds, failures so far: %d" % (i + 1, sum(failed.values())), flush=True)
        trouble = e.vm.trouble()
        restarts = e.m.user("systemctl --user show -P NRestarts pipewire pipewire-pulse desktop").split()
        journal = e.m.user("journalctl --user -b --no-pager -u wireplumber | grep -c 'attempt to\\|traceback'", check=False)
        rescues = e.m.user("journalctl --user -b --no-pager -u wireplumber | grep -c 'shows an old profile'", check=False)
    finally:
        e.m.close()
    print("\n%-15s %7s %9s %7s %25s %17s" % ("", "cycles", "failures", "louder", "chat louder for a moment",
                                             "WirePlumber hung"))
    for kind in kinds:
        print("%-15s %7d %9d %7d %25d %17d" % (kind, done[kind], failed[kind], louder[kind], chat[kind], hung[kind]))
    print("kernel warnings: %s; restarts of PipeWire and the desktop program: %s; Lua errors: %s; "
          "old profile noticed and put right: %s" % (trouble or "none", restarts, journal, rescues))
    return 1 if sum(failed.values()) or trouble or journal != "0" or set(restarts) != {"0"} else 0


if __name__ == "__main__":
    os.makedirs("/tmp/opencode", exist_ok=True)
    sys.exit(main())
