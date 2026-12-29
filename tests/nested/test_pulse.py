# SPDX-License-Identifier: GPL-2.0-only
"""Run through session.py: private PipeWire with a single null sink and generated PCM."""
import faulthandler
import gc
import json
import os
from pathlib import Path
import subprocess
import time
import unittest

from gi.repository import GLib

from gsxcontrol.model import Device, NORMAL
from gsxcontrol.pulse import Pulse


def until(predicate, seconds=5):
    loop = GLib.MainLoop()
    end = time.monotonic() + seconds

    def check():
        if predicate() or time.monotonic() >= end:
            loop.quit()
            return GLib.SOURCE_REMOVE
        return GLib.SOURCE_CONTINUE

    GLib.timeout_add(5, check)
    loop.run()
    return predicate()


class StreamLifetime(unittest.TestCase):
    def setUp(self):
        run = Path(os.environ["XDG_RUNTIME_DIR"])
        self.assertTrue(run.parent.name.startswith("gsxnested-"))
        socket = run / "test-pulse"
        os.environ.update(PIPEWIRE_RUNTIME_DIR=str(run), PULSE_SERVER=f"unix:{socket}")
        core = run / "pw.conf"
        core.write_text("""
context.properties = { core.daemon = true  core.name = pipewire-0 }
context.spa-libs = { audio.convert.* = audioconvert/libspa-audioconvert support.* = support/libspa-support }
context.modules = [
 { name = libpipewire-module-protocol-native }
 { name = libpipewire-module-metadata }
 { name = libpipewire-module-spa-node-factory }
 { name = libpipewire-module-client-node }
 { name = libpipewire-module-access }
 { name = libpipewire-module-adapter }
 { name = libpipewire-module-link-factory }
 { name = libpipewire-module-session-manager }
]
context.objects = [
 { factory = spa-node-factory args = { factory.name = support.node.driver node.name = Dummy-Driver
   node.group = pipewire.dummy priority.driver = 20000 } }
 { factory = adapter args = { factory.name = support.null-audio-sink node.name = gsx-test
   media.class = Audio/Sink object.linger = true audio.position = [ FL FR FC LFE RL RR SL SR ] } }
]
""")
        server = run / "pulse.conf"
        server.write_text("""
context.spa-libs = { audio.convert.* = audioconvert/libspa-audioconvert support.* = support/libspa-support }
context.modules = [
 { name = libpipewire-module-protocol-native }
 { name = libpipewire-module-client-node }
 { name = libpipewire-module-adapter }
 { name = libpipewire-module-metadata }
 { name = libpipewire-module-protocol-pulse }
]
""" + f'pulse.properties = {{ server.address = [ "unix:{socket}" ] }}\n')
        self.launch("pipewire", "-c", str(core))
        self.assertTrue(until((run / "pipewire-0").exists))
        self.launch("wireplumber", "-p", "policy")
        self.launch("pipewire-pulse", "-c", str(server))
        self.assertTrue(until(socket.exists))
        self.snapshots = []
        self.pulse = Pulse(self.snapshots.append)
        self.addCleanup(self.pulse.stop)
        self.pulse.start()
        self.assertTrue(until(lambda: any(s.sinks for s in self.snapshots)))
        self.device = Device(0, "gsx-test", "Test", 0, 8, NORMAL, False)
        self.data = (b"\x00\x01" + bytes(14) + b"\x00\xff" + bytes(14)) * 9600

    def launch(self, *args):
        proc = subprocess.Popen(args)
        self.addCleanup(proc.wait, 5)
        self.addCleanup(proc.terminate)

    def test_stop_after_queuing_drain(self):
        for count in range(100):
            ended = []
            self.pulse.play(self.device, self.data, ended.append)
            self.assertTrue(until(lambda: self.pulse.sound and self.pulse.sound.at >= len(self.data)), count)
            until(lambda: False, 0.02)
            self.pulse.stop_sound()
            gc.collect()
            self.assertEqual(ended, [False], count)
            until(lambda: False, 0.02)
        ended = []
        self.pulse.play(self.device, self.data, ended.append)
        self.assertTrue(until(ended.__len__))
        self.assertEqual(ended, [True])

    def test_stop_before_stream_is_ready(self):
        for _ in range(8):
            self.pulse.play(self.device, self.data, lambda _: None)
            self.pulse.stop_sound()
            gc.collect()
        until(lambda: False, 0.5)
        objects = json.loads(subprocess.check_output(["pw-dump"], text=True, timeout=5))
        inputs = [obj["id"] for obj in objects if obj.get("info", {}).get("props", {}).get("media.name") == "Speaker test"]
        self.assertEqual(inputs, [])


class RejectedRequest(unittest.TestCase):
    def test_rejected_async_request_finishes_once_even_if_callback_returns_true(self):
        pulse = Pulse(lambda _: None)
        self.addCleanup(pulse.stop)
        replies = []

        def report(worked):
            replies.append(worked)
            return True  # The window no longer has an amp and suppresses the message.

        pulse.set_default(Device(0, "gone", "Gone", 0, 2, NORMAL, False), False, report)
        until(lambda: len(replies) > 1, 0.05)
        self.assertEqual(replies[:2], [False])


if __name__ == "__main__":
    faulthandler.enable()
    unittest.main()
