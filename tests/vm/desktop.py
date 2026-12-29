#!/usr/bin/python3 -B
# SPDX-License-Identifier: GPL-2.0-only
"""Inside the test VM: a desktop that is always there, like GNOME's volume control.

It uses the sound part of GSX Control.  What it sees goes to desktop.json in the folder given, after every
change; it does what is written to the pipe "do" there, one JSON list per line: ["volume", "main", 12],
["mute", "main", true], ["mode", "stereo"], ["default", "main"].
"""
import json
import os
import sys
import time

sys.path.insert(0, "/usr/local/lib/gsx1200")
from gi.repository import GLib                      # noqa: E402
from gsxcontrol import model                        # noqa: E402
from gsxcontrol.pulse import Pulse                  # noqa: E402

FOLDER = sys.argv[1]
state = model.State()
count = 0


def changed(snapshot):
    global state, count
    state = model.read(snapshot)
    count += 1
    seen = dict(count=count, time=time.monotonic(), connected=state.connected, mode=state.mode,
                shown=model._mode_of(state.card.active) if state.card else None, default=state.main_is_default,
                **{part: d and [d.percent, d.muted] for part, d in (("main", state.main), ("chat", state.chat),
                                                                    ("mic", state.mic))})
    with open(FOLDER + "/new.json", "w") as f:
        json.dump(seen, f)
    os.replace(FOLDER + "/new.json", FOLDER + "/desktop.json")


def do(line):
    what, *rest = json.loads(line)
    device = getattr(state, rest[0], None) if what != "mode" else None
    done = lambda ok: print(what, rest, "done" if ok else "FAILED", flush=True)
    if what == "volume" and device:
        pulse.set_volume(device, rest[0] == "mic", rest[1], done)
    elif what == "mute" and device:
        pulse.set_muted(device, rest[0] == "mic", rest[1], done)
    elif what == "default" and device:
        pulse.set_default(device, False, done)
    elif what == "mode" and state.card:
        pulse.set_profile(state.card, state.modes[rest[0]], done)
    else:
        print(what, rest, "not possible now", flush=True)


def read(fd, _condition):
    for line in os.read(fd, 65536).decode().splitlines():
        do(line)
    return True


os.makedirs(FOLDER, exist_ok=True)
if not os.path.exists(FOLDER + "/do"):
    os.mkfifo(FOLDER + "/do")
GLib.unix_fd_add_full(GLib.PRIORITY_DEFAULT, os.open(FOLDER + "/do", os.O_RDWR), GLib.IOCondition.IN, read)
pulse = Pulse(changed)
pulse.start()
GLib.MainLoop().run()
