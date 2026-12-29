# SPDX-License-Identifier: GPL-2.0-only
"""The driver against an amp that is slow, refuses or does not answer.  See tests/sim/sim.py for how.

  GSX_SOURCE=<another mixer_gsx1200.c> python3 -m unittest tests.unit.test_faults      to compare
  GSX_ROUNDS=20000 ...                                                                 more random days
"""
import os
import errno
import random
import tempfile
import unittest

from tests.sim.sim import MODELS, MUTE, TABLE, VOLUME, Sim, build, lose, refuse, slow

START = 1000.0
ROUNDS = int(os.environ.get("GSX_ROUNDS", 1500))


class GateProbe(Sim):
    """Observe the actual C gate at both ends of each emulated USB transaction."""
    def _told(self, what):
        if what == 3 and hasattr(self, "ring_events"):
            self.ring_events.append(self.c.sim_ring() & 0xffffffff)
        super()._told(what)

    def _transfer(self, request, value, size, data):
        before = self.silent
        result = super()._transfer(request, value, size, data)
        if hasattr(self, "gates") and request == 1:
            self.gates.append((value >> 8, value & 255, before, self.silent, result))
        return result


class Faults(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory()
        cls.addClassCleanup(folder.cleanup)
        cls.library = build(folder.name)

    def amp(self, percent=20, **more):
        sim = Sim(self.library, **more)
        sim.set(percent)
        sim.run(1)
        sim.written.clear()
        return sim

    # -- finding 1 of the review: the amp repeats its question every 80 to 100 ms until it has an answer --------------
    def turned(self, steps, make_trouble=None, late=0.0, gap=0.05, percent=20, rest=30):
        """In all models: never louder than one step more than the ring asks for, and exact in the end."""
        for model in MODELS:
            with self.subTest(model):
                sim = self.amp(percent, model=model)
                self.assertIsNotNone(sim.play())
                if make_trouble:
                    sim.trouble = make_trouble(sim.now)
                sim.busy_until = sim.now + late
                sim.turn(steps, gap)
                sim.run(rest)
                wants = max(0, min(100, percent + percent % 2 + 2 * steps))
                loudest = max((w[1] for w in sim.written), default=None)
                self.assertEqual(sim.too_loud(), [], f"up to {loudest} %, the ring asks for {wants} %")
                self.assertEqual((sim.has(), sim.volume, sim.shown[0], sim.silent, sim.ready), (wants, wants, wants, 0, 1))
                self.assertEqual(sim.wrong, [])

    def test_ring(self):
        """Includes the burst timing from epos-gsx captures/04-ring-fast.pcap (GSX 1000 on Windows)."""
        for steps, gap, percent in ((1, 0, 20), (10, 0.25, 20), (25, 0.02, 20), (25, 0.001, 20), (-22, 0.001, 70),
                                    (-60, 0.01, 100), (1, 0, 51), (-1, 0, 51), (60, 0.005, 3)):
            with self.subTest(steps=steps, gap=gap, percent=percent):
                self.turned(steps, gap=gap, percent=percent)

    def test_explicit_mute_wins_over_pending_ring_and_corrections(self):
        for model in MODELS:
            for failed in (False, True):
                with self.subTest(model=model, failed=failed):
                    sim = self.amp(model=model)
                    sim.play()
                    sim.busy_until = sim.now + 0.2
                    sim.turn(1)
                    sim.run(0.12)
                    if failed:
                        sim.trouble = refuse(sim.now + 1, VOLUME)
                    sim.switch(0)
                    sim.run(3)
                    self.assertEqual((sim.on, sim.amp.mute, sim.has()), (0, 1, 22))
                    # A later, separate upward turn still has the Windows behavior.
                    sim.turn(1)
                    sim.run(1)
                    self.assertEqual((sim.on, sim.amp.mute, sim.has()), (1, 0, 24))

    def test_idle_ring_corrections_only_probe_slowly_after_exhaustion(self):
        for model in MODELS:
            with self.subTest(model=model):
                sim = self.amp(model=model)
                sim.trouble = refuse()
                sim.turn(1)
                sim.run(60)
                sim.written.clear()
                sim.run(10)
                times = [write[0] for write in sim.written]
                self.assertGreater(len(times), 0)
                self.assertLessEqual(len(times), 5)
                self.assertTrue(all(b - a >= 2 for a, b in zip(times, times[1:])), times)
                sim.trouble = refuse(0)
                sim.play()
                sim.run(3)
                self.assertEqual((sim.has(), sim.ready), (22, 1))

    def test_ring_recovers_from_an_idle_fault_without_a_player(self):
        for model in MODELS:
            with self.subTest(model=model):
                sim = self.amp(model=model)
                sim.trouble = refuse(sim.now + 4)
                sim.turn(1)
                sim.run(6)
                sim.turn(3)
                sim.run(5)
                self.assertEqual((sim.has(), sim.volume, sim.ready), (28, 28, 1))
                self.assertEqual(sim.too_loud(by_presses=model in ("measured", "display")), [])

    def test_idle_ring_probe_recovers_after_a_runtime_pm_refusal(self):
        for model in MODELS:
            with self.subTest(model=model):
                sim = self.amp(model=model)
                sim.trouble = refuse(sim.now + 4)
                sim.turn(1)
                sim.run(3)
                sim.c.sim_fail_pm(1)
                sim.run(3)
                sim.turn(3)
                sim.run(6)
                self.assertEqual((sim.has(), sim.ready), (28, 1))

    def test_ring_fault_replies_observe_retry_backoff(self):
        for model in MODELS:
            with self.subTest(model=model):
                sim = self.amp(model=model)
                sim.trouble = refuse()
                sim.play()
                sim.turn(1)
                sim.run(5)
                times = [write[0] for write in sim.written]
                self.assertGreater(len(times), 5)
                self.assertTrue(all(b - a >= 0.249 for a, b in zip(times, times[1:])), times)

    def test_ring_while_the_amp_refuses(self):
        for seconds in (0.1, 0.5, 2, 5, 12):
            for steps in (1, 5, -5):
                with self.subTest(seconds=seconds, steps=steps):
                    self.turned(steps, lambda now: refuse(now + seconds))

    def test_ring_while_a_transfer_gets_no_answer(self):
        for taken in (False, True):
            for steps in (1, 5):
                with self.subTest(taken=taken, steps=steps):
                    self.turned(steps, lambda now: lose(now + 0.1, taken))

    def test_ring_while_the_first_answer_takes_long(self):
        for seconds in (0.03, 0.06, 0.1, 0.3, 1, 3, 4.9):
            for steps in (1, 4):
                with self.subTest(seconds=seconds, steps=steps):
                    self.turned(steps, lambda now: slow(seconds, now + 0.05))

    def test_ring_while_every_answer_takes_long(self):
        for seconds in (0.005, 0.01, 0.02, 0.05, 0.1, 0.5):
            for steps in (1, 6):
                with self.subTest(seconds=seconds, steps=steps):
                    self.turned(steps, lambda now: slow(seconds), rest=60)

    def test_ring_while_the_computer_is_busy(self):
        for seconds in (0.05, 0.1, 0.3, 1, 5):
            for steps in (1, 10, -5):
                with self.subTest(seconds=seconds, steps=steps):
                    self.turned(steps, late=seconds)

    def test_turned_back_while_the_amp_refuses(self):
        """What was asked at first must not come seconds later."""
        for model in MODELS:
            with self.subTest(model):
                sim = self.amp(model=model)
                sim.play()
                sim.trouble = refuse(sim.now + 2)
                sim.turn(8, 0.003)
                sim.run(0.5)
                sim.turn(-9)
                sim.run(20)
                self.assertEqual((sim.too_loud(), sim.has(), sim.volume), ([], 18, 18))
                self.assertEqual([w for w in sim.written if w[0] > START + 3 and w[1] > 20], [])

    # -- 2: a restart -----------------------------------------------------------------------------------------------
    def test_amp_that_keeps_its_volume_over_a_restart(self):
        for percent in (0, 1, 12, 26, 27, 32, 44, 70, 99, 100):
            with self.subTest(percent):
                sim = Sim(self.library, has=TABLE[percent], muted=int(not percent))
                self.assertLessEqual(max((w[1] for w in sim.written), default=0), percent)     # nothing louder at first
                sim.set(percent, b"alsactl")
                sim.run(1)
                self.assertEqual((sim.has(), sim.volume), (percent, percent))

    def test_a_volume_somebody_chose_is_better_than_a_saved_one(self):
        sim = Sim(self.library, has=TABLE[32])
        sim.set(80, b"alsactl")
        sim.run(1)
        self.assertEqual(sim.has(), 32)

    def test_stock_volume_is_rounded_down_and_not_overwritten_by_alsa_init(self):
        sim = Sim(self.library, has=-35 * 256)
        expected = max(p for p, level in enumerate(TABLE) if level <= -35 * 256)
        self.assertEqual(sim.has(), expected)
        sim.set(26, b"alsactl")
        self.assertEqual(sim.has(), expected)

    def test_loud_amp_of_unknown_volume(self):
        for raw in (-256, 0):       # just switched on; the kernel's own driver at 100 %
            sim = Sim(self.library, has=raw)
            self.assertEqual(sim.has(), 26)
            sim.set(44, b"alsactl")
            self.assertEqual(sim.has(), 44)

    def test_ambiguous_minus_twenty_start_accepts_only_quieter_restore(self):
        for muted in (False, True):
            with self.subTest(muted=muted):
                sim = Sim(self.library, has=-20 * 256, muted=int(muted))
                sim.set(80, b"alsactl")
                self.assertEqual(sim.has(), 26)
                sim.switch(1, b"alsactl")
                self.assertEqual(sim.on, int(not muted))
                sim.set(12, b"alsactl")
                self.assertEqual(sim.has(), 12)
                sim.set(26, b"alsactl")  # generic init must not raise it again
                self.assertEqual(sim.has(), 12)
                sim.set(40)  # a live user's choice wins over every restore
                sim.set(6, b"alsactl")
                self.assertEqual(sim.has(), 40)

    # -- 4, 5: what is heard while the amp refuses ---------------------------------------------------------------------
    def test_wheel_osd_only_reports_fresh_confirmed_changes(self):
        sim = GateProbe(self.library, has=TABLE[4])
        sim.run(0.3)
        sim.ring_events = []
        self.assertEqual(sim.c.sim_ring(), 0)
        sim.turn(1)
        sim.run(0.2)
        self.assertEqual(sim.ring_events, [(1 << 8) | 6])
        sim.turn(-3)
        sim.run(1)
        self.assertEqual(sim.ring_events[-1], (4 << 8) | 0x80)
        self.assertEqual((sim.has(), sim.amp.mute), (0, 1))
        sim.turn(-1)  # unchanged lower limit
        sim.run(0.2)
        self.assertEqual(len(sim.ring_events), 4)
        sim.set(40)  # a desktop change invalidates, never publishes
        self.assertEqual(sim.ring_events[-1], 0)
        sim.switch(1)
        sim.set(100)
        sim.turn(1)  # unchanged upper limit
        sim.run(0.2)
        self.assertEqual(sim.c.sim_ring(), 0)

    def test_wheel_osd_fault_retry_resume_and_unplug_are_silent(self):
        sim = GateProbe(self.library, has=TABLE[40])
        sim.run(0.3)
        sim.ring_events = []
        sim.turn(1)
        sim.run(0.2)
        self.assertTrue(sim.c.sim_ring())
        sim.trouble = refuse(sim.now + 0.1)
        sim.c.sim_key(1)
        sim.c.sim_work()
        self.assertEqual(sim.c.sim_ring(), 0)
        sim.ring_events.clear()
        sim.trouble = slow(0.004)
        sim.run(1)
        self.assertEqual(sim.ring_events, [])
        sim.turn(-1)
        sim.run(0.2)
        self.assertTrue(sim.c.sim_ring())
        sim.c.sim_suspend()
        self.assertEqual(sim.c.sim_ring(), 0)
        sim.ring_events.clear()
        sim.c.sim_resume()
        self.assertEqual(sim.ring_events, [])
        sim.run(0.3)
        sim.turn(-1)
        sim.run(0.2)
        self.assertTrue(sim.c.sim_ring())
        sim.c.sim_unplug()
        self.assertEqual(sim.c.sim_ring(), 0)  # reader outlives mixer

    def test_wheel_osd_desktop_mute_cancels_pending_display(self):
        sim = GateProbe(self.library, has=TABLE[40])
        sim.run(0.3)
        sim.turn(1)
        sim.run(0.2)
        self.assertTrue(sim.c.sim_ring())
        sim.switch(0)
        self.assertEqual(sim.c.sim_ring(), 0)

    def test_wheel_osd_queued_report_cannot_follow_desktop_invalidation(self):
        for desktop in ("mute", "same", "different"):
            with self.subTest(desktop=desktop):
                sim = GateProbe(self.library, has=TABLE[40])
                sim.run(0.3)
                sim.turn(1)
                sim.run(0.2)
                self.assertTrue(sim.c.sim_ring())
                sim.c.sim_key(1)  # work has not run when the desktop writes
                if desktop == "mute":
                    sim.switch(0)
                else:
                    sim.set(42 if desktop == "same" else 50)
                sim.ring_events = []
                sim.run(0.2)
                self.assertEqual(sim.ring_events, [])
                self.assertEqual(sim.c.sim_ring(), 0)

    def test_wheel_osd_waits_for_quiet_after_fault_recovery(self):
        sim = GateProbe(self.library, has=TABLE[38])
        sim.run(0.3)
        sim.ring_events = []
        sim.play()
        sim.trouble = refuse(sim.now + 0.3, VOLUME, 2)
        sim.turn(1)  # all following input is the amp's correction, not another detent
        sim.run(2)
        self.assertEqual(sim.ring_events, [])
        self.assertEqual((sim.has(), sim.c.sim_ring()), (40, 0))
        sim.turn(-1)  # new physical turn after a quiet recovery interval
        sim.run(0.2)
        self.assertEqual(sim.ring_events, [(1 << 8) | 38])

    def test_healthy_wheel_never_cuts_pcm(self):
        for steps in (3, -3):
            with self.subTest(steps=steps):
                sim = GateProbe(self.library, has=TABLE[40])
                sim.play()
                sim.gates = []
                sim.trouble = slow(0.004)
                sim.turn(steps)
                sim.run(1)
                writes = [g for g in sim.gates if g[0] == VOLUME]
                self.assertTrue(writes)
                self.assertTrue(all(g[2:4] == (0, 0) for g in writes), writes)
                self.assertEqual((sim.volume, sim.has(), sim.silent, sim.wrong),
                                 (40 + 2 * steps, 40 + 2 * steps, 0, []))

    def test_gain_failure_closes_before_mute_or_retry(self):
        for error in (errno.EIO, errno.ETIMEDOUT, errno.ENODEV, errno.ESHUTDOWN):
            with self.subTest(error=error):
                sim = GateProbe(self.library, has=TABLE[40])
                sim.play()
                sim.gates = []
                sim.trouble = lambda ctl, ch, now: (0.04, error if ctl == VOLUME and ch == 2 else 0, ch != 2)
                sim.set(20)
                self.assertEqual(sim.silent, 1)
                sim.run(0.3)
                # The first pair may run continuously; all subsequent transfers
                # (including fallback mute) must enter with the gate closed.
                self.assertTrue(all(g[2] == 1 for g in sim.gates[2:]), sim.gates)
                self.assertEqual(sim.wrong, [])
                sim.trouble = slow(0.004)
                sim.gates = []
                sim.set(18)
                self.assertTrue(sim.gates)
                self.assertTrue(all(g[2:4] == (1, 1) for g in sim.gates), sim.gates)
                self.assertEqual((sim.has(), sim.silent), (18, 0))

    def test_muted_and_resume_writes_stay_gated(self):
        sim = GateProbe(self.library, has=TABLE[40])
        sim.play()
        sim.switch(0)
        sim.gates = []
        sim.trouble = slow(0.004)
        sim.set(20)
        sim.switch(1)
        self.assertTrue(sim.gates)
        self.assertTrue(all(g[2:4] == (1, 1) for g in sim.gates), sim.gates)
        sim.c.sim_suspend()
        sim.gates = []
        sim.c.sim_resume()
        self.assertTrue(all(g[2:4] == (1, 1) for g in sim.gates), sim.gates)
        self.assertEqual((sim.has(), sim.silent), (20, 0))

    def heard(self, sim, seconds):
        """Would anything of the sound be heard at the end?"""
        sim.run(seconds)
        return bool(sim.playing and not sim.silent and not sim.amp.mute)

    def test_mute_while_the_amp_refuses_the_volume(self):
        sim = self.amp(80)
        sim.play()
        sim.trouble = refuse(control=VOLUME)
        sim.set(70)
        sim.switch(0)
        self.assertFalse(self.heard(sim, 4))
        self.assertEqual(sim.amp.mute, 1)
        sim.trouble = refuse(0)
        sim.set(60)
        sim.run(1)
        self.assertEqual((sim.has(), sim.amp.mute), (60, 1))

    def test_one_side_refuses(self):
        for channel in (1, 2):
            for percent in (10, 90):
                with self.subTest(channel=channel, percent=percent):
                    sim = self.amp(80)
                    sim.play()
                    sim.trouble = refuse(sim.now + 60, VOLUME, channel)
                    sim.set(percent)
                    self.assertFalse(self.heard(sim, 10))
                    self.assertEqual(sim.amp.mute, 1)
                    self.assertEqual((sim.ready, sim.wrong), (0, []))
                    sim.run(51)                 # nobody does anything, the sound comes back by itself
                    self.assertTrue(self.heard(sim, 0.5))
                    self.assertEqual((sim.has(), sim.ready, sim.told_ready, sim.wrong), (percent, 1, [0, 1], []))

    def test_mute_refused(self):
        sim = self.amp(80)
        sim.play()
        sim.trouble = refuse(sim.now + 30, MUTE)
        sim.switch(0)
        self.assertFalse(self.heard(sim, 5))
        sim.switch(1)
        self.assertFalse(self.heard(sim, 5))       # the amp may be muted or not
        self.assertTrue(self.heard(sim, 25))

    def test_a_short_fault_recovers(self):
        """A refusal gates the sound immediately and a successful retry reopens it."""
        sim = self.amp(40)
        sim.play()
        sim.trouble = refuse(sim.now + 0.1)
        sim.set(42)
        self.assertFalse(self.heard(sim, 0.01))
        self.assertTrue(self.heard(sim, 1))
        self.assertEqual((sim.has(), sim.told_ready), (42, [0, 1]))

    def test_answer_that_never_comes(self):
        """A pending healthy gain write can play old/target gain; its timeout closes the gate."""
        sim = self.amp(80)
        sim.play()
        sim.trouble = lose(sim.now + 0.1)
        sim.set(10)
        sim.run(20)
        self.assertEqual((sim.has(), sim.wrong), (10, []))

    # -- 6: programs hear about it ---------------------------------------------------------------------------------
    def test_programs_are_told(self):
        for control in (0, 1):
            with self.subTest(control):
                sim = self.amp(30)
                sim.trouble = refuse(sim.now + 1)
                sim.set(50) if control == 0 else sim.switch(0)
                sim.run(5)
                self.assertEqual((sim.has(), sim.amp.mute), (50, 0) if control == 0 else (30, 1))
                self.assertEqual(sim.shown, [sim.volume, sim.on])

    # -- 7: which amp is it --------------------------------------------------------------------------------------------
    def test_two_amps(self):
        for first, second, gets in ((b"A1", b"A1", 80), (b"A1", b"A2", 26), (None, None, 26), (b"", b"", 26),
                                    (b"", None, 26), (b"A1", None, 26), (None, b"A1", 26)):
            with self.subTest(first=first, second=second):
                self.amp(80, serial=first).c.sim_unplug()
                sim = Sim(self.library, serial=second, new=False)
                self.assertEqual(sim.has(), gets)

    # -- 8, 9: starting ----------------------------------------------------------------------------------------------
    def test_sound_that_starts_while_the_amp_refuses(self):
        """It starts at once, with silence, and is heard as soon as the amp takes the volume."""
        for name, trouble in (("refuses", lambda until: refuse(until)), ("does not answer", lambda until: lose(until))):
            with self.subTest(name):
                sim = Sim(self.library, trouble=trouble(START + 30))
                waited = sim.play()
                self.assertIsNotNone(waited, "the sound got an error")
                self.assertLess(waited, 0.01)
                self.assertFalse(self.heard(sim, 5))
                self.assertEqual(sim.ready, 0)
                sim.run(30)
                self.assertTrue(self.heard(sim, 6))
                self.assertEqual((sim.has(), sim.ready, sim.wrong), (26, 1, []))

    def test_gives_up_when_nobody_listens(self):
        sim = Sim(self.library, trouble=refuse())
        sim.play()
        sim.run(60)
        self.assertGreater(len(sim.written), 100)
        sim.stop()
        sim.run(5)
        sim.written.clear()
        sim.run(3600)
        self.assertEqual((len(sim.written), sim.due), (0, None))
        sim.trouble = refuse(0)
        self.assertIsNotNone(sim.play())
        self.assertTrue(self.heard(sim, 0.1))

    def test_sleep(self):
        """While the amp sleeps, nobody knows its volume."""
        sim = self.amp(30)
        self.assertEqual((self.library.sim_synced(), sim.silent), (1, 0))
        self.library.sim_suspend()
        self.assertEqual((self.library.sim_synced(), sim.silent), (0, 1))
        sim.amp.power_on()
        self.library.sim_resume()
        self.assertEqual((sim.has(), self.library.sim_synced(), sim.silent), (30, 1, 0))

    # -- everything at once ---------------------------------------------------------------------------------------------
    def test_random_days(self):
        """Any mix of people, faults and delays.  What must hold does so at every moment, and all is well in the end."""
        for seed in range(ROUNDS):
            r = random.Random(seed)
            model = r.choice(MODELS)
            sim = self.amp(r.randrange(101), model=model)
            only_ring, story, last = r.random() < 0.6, [], "ring"
            sim.play()
            for _ in range(r.randint(1, 6)):
                what = r.choice(("ring", "ring", "ring", "fault", "fault", "busy", "set", "mute", "stop"))
                if what == "fault":
                    seconds = r.choice((0.05, 0.3, 1, 4, 9))
                    make = r.choice((lambda t: refuse(t), lambda t: refuse(t, VOLUME), lambda t: refuse(t, MUTE),
                                     lambda t: refuse(t, VOLUME, 1), lambda t: refuse(t, VOLUME, 2), lambda t: lose(t),
                                     lambda t: lose(t, True), lambda t: slow(r.choice((0.01, 0.04, 0.2, 2)), t)))
                    sim.trouble = make(sim.now + seconds)
                elif what == "busy":
                    sim.busy_until = sim.now + r.choice((0.02, 0.2, 2))
                elif what == "ring":
                    steps = r.choice((1, 2, 5, 20)) * r.choice((1, -1))
                    sim.turn(steps, r.choice((0.001, 0.01, 0.04, 0.3)))
                    last = "ring"
                    story.append(steps)
                elif not only_ring and what == "set":
                    sim.set(r.randrange(101))
                    last = "set"
                elif not only_ring and what == "mute":
                    sim.switch(r.randrange(2))
                elif not only_ring and what == "stop":
                    sim.stop()
                    sim.run(0.1)
                    self.assertIsNotNone(sim.play(), f"seed {seed}")
                story.append(what)
                sim.run(r.choice((0.0, 0.03, 0.3, 1.5)))
            sim.run(60)
            message = f"seed {seed}, {model}: {story}"
            if only_ring:
                self.assertEqual(sim.too_loud(by_presses=model in ("measured", "display")), [], message)
                self.assertEqual(sim.has(), sim.volume, message)
                if model != "display" and "ring" in story:
                    self.assertEqual(sim.has(), 2 * sim.amp.position, message)
            self.assertEqual(sim.wrong[:1], [], message)
            self.assertEqual((sim.has(), sim.amp.mute, sim.shown, sim.silent, sim.ready),
                             (sim.volume, int(not sim.on or not sim.volume), [sim.volume, sim.on], 0, 1), message)


if __name__ == "__main__":
    unittest.main()
