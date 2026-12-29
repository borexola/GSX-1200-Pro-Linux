# SPDX-License-Identifier: GPL-2.0-only
"""The window with a made-up sound system: what it sends, what it shows, keyboard and screen reader.

    python3 -B tests/nested/session.py tests/nested/test_window.py [name of a test ...]
"""
import json
import gc
import subprocess
import sys
import tempfile
import time
import unittest
import weakref
from dataclasses import replace
from pathlib import Path
from unittest.mock import patch

from tests.nested.session import Shell

shell = Shell()

from gsxcontrol import APP_ID, driver                 # noqa: E402
from gsxcontrol.app import Application                          # noqa: E402
from gsxcontrol.model import Snapshot                           # noqa: E402
from gsxcontrol.window import Window                            # noqa: E402
from gi.repository import Adw, GLib, Gtk                        # noqa: E402
from tests import fake                                          # noqa: E402

IN_USE = fake.status(driver.IN_USE)
GLib.set_prgname(APP_ID)
application = Application()

# What a screen reader is told, asked from another program over the accessibility bus
READER = """
import gi, json, sys
gi.require_version("Atspi", "2.0")
from gi.repository import Atspi
Atspi.init()
found = []
def walk(node, deep=0):
    if node is None or deep > 40:
        return
    states = node.get_state_set()
    if states.contains(Atspi.StateType.SHOWING):
        found.append((node.get_role_name(), node.get_name(), states.contains(Atspi.StateType.FOCUSABLE),
                      states.contains(Atspi.StateType.FOCUSED)))
    for i in range(node.get_child_count()):
        walk(node.get_child_at_index(i), deep + 1)
desktop = Atspi.get_desktop(0)
for i in range(desktop.get_child_count()):
    app = desktop.get_child_at_index(i)
    if app and "gsx" in (app.get_name() or "").lower():
        walk(app)
print(json.dumps(found))
"""


def wait(milliseconds):
    loop = GLib.MainLoop()
    GLib.timeout_add(milliseconds, loop.quit)
    loop.run()


def wait_for(check, seconds=5):
    end = time.monotonic() + seconds
    while not check() and time.monotonic() < end:
        wait(25)


def reader():
    p = subprocess.Popen([sys.executable, "-c", READER], stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    while p.poll() is None:
        wait(50)
    out, errors = p.communicate()
    if p.returncode:
        raise RuntimeError(errors)
    return [tuple(x) for x in json.loads(out)]


class Case(unittest.TestCase):
    def open(self, data=None, status=IN_USE, **more):
        self.sound = None

        def make(changed):
            self.sound = fake.FakeSound(changed, data or fake.snapshot(), **more)
            return self.sound
        w = Window(application, make, lambda: self.status)
        self.status = status
        w.set_default_size(560, 900)
        w.start()
        w.present()
        wait(400)
        self.addCleanup(lambda: (w.destroy(), wait(50)))
        self.w = w
        return w

    def page(self):
        return self.w.stack.get_visible_child_name()


class Volume(Case):
    def test_motionless_drag_does_not_write_back_an_external_change(self):
        w = self.open(fake.snapshot(30))
        level = w.levels["main"]
        level.held = True
        self.sound.tell(fake.snapshot(82))
        self.assertEqual(level.scale.get_value(), 30)
        self.assertEqual(self.sound.asked, [])
        level._released()
        self.assertEqual(level.scale.get_value(), 82)
        self.assertEqual(self.sound.asked, [])
        level.scale.set_value(60)
        self.assertEqual(self.sound.asked, [("volume", 11, False, 60)])

    def test_turning_main_up_can_end_mute_but_turning_down_does_not(self):
        w = self.open(fake.snapshot(30, muted=True))
        scale = w.levels["main"].scale
        scale.set_value(26)
        self.assertTrue(w.state.main.muted)
        scale.set_value(32)
        self.assertFalse(w.state.main.muted)
        self.assertEqual(self.sound.asked, [("volume", 11, False, 26), ("volume", 11, False, 32),
                                            ("mute", 11, False, False)])

    def test_moving_the_slider_sends_only_the_newest(self):
        w = self.open()
        self.sound.hold = True
        for value in (40, 38, 36, 30, 12):
            w.levels["main"].scale.set_value(value)
        self.assertEqual(self.sound.asked, [("volume", 11, False, 40)])
        while self.sound.waiting:
            self.sound.waiting.pop(0)()
        self.assertEqual([a[3] for a in self.sound.asked], [40, 12])
        self.assertEqual((w.levels["main"].scale.get_value(), w.display.get_label()), (12, "12"))

    def test_changes_from_outside_are_shown_and_not_sent_back(self):
        w = self.open()
        for percent in (54, 56, 100, 0, 1):
            self.sound.tell(fake.snapshot(percent))
            self.assertEqual(w.levels["main"].scale.get_value(), percent)
        self.sound.tell(fake.snapshot(1, muted=True))
        self.assertEqual(w.display.get_label(), "--")
        self.assertEqual(self.sound.asked, [])

    def test_nothing_is_sent_by_opening(self):
        """Opening the window must never change a volume."""
        for data in (fake.snapshot(7), fake.snapshot(0), fake.snapshot(33, muted=True, chat=3, mic=1)):
            self.open(data)
            self.assertEqual(self.sound.asked, [])

    def test_a_refused_change_goes_back(self):
        w = self.open(works=False)
        w.levels["main"].scale.set_value(70)
        self.assertEqual(w.levels["main"].scale.get_value(), 52)

    def test_chat_and_microphone(self):
        w = self.open()
        w.levels["chat"].scale.set_value(20)
        w.levels["mic"].scale.set_value(30)
        w.levels["mic"].button.emit("clicked")
        self.assertEqual(self.sound.asked, [("volume", 12, False, 20), ("volume", 21, True, 30), ("mute", 21, True, True)])


class Mode(Case):
    def test_acknowledged_request_does_not_override_the_actual_route(self):
        w = self.open()
        replies = []

        def switch(card, profile, done):
            self.sound.asked.append(("profile", card.index, profile))
            replies.append(done)

        self.sound.set_profile = switch
        w.modes.set_active_name("stereo")
        replies.pop()(True)
        self.sound.tell(fake.snapshot())
        self.assertFalse(w.mode_changes.busy)
        self.assertIsNone(w.wanted_mode)
        self.assertEqual(w.modes.get_active_name(), "surround")
        self.sound.tell(fake.snapshot(mode=fake.STEREO, default=False))
        self.assertEqual(w.modes.get_active_name(), "stereo")
        self.assertTrue(w.state.main_is_default)
        self.assertEqual([a[0] for a in self.sound.asked], ["profile", "default"])

    def test_last_choice_wins_while_the_first_change_is_pending(self):
        w = self.open()
        self.sound.hold = True
        w.modes.set_active_name("stereo")
        w.modes.set_active_name("surround")
        self.sound.waiting.pop(0)()
        self.sound.waiting.pop(0)()
        self.assertEqual(w.state.mode, "surround")
        self.assertEqual(w.modes.get_active_name(), "surround")
        self.assertEqual(self.sound.asked, [("profile", 1, fake.STEREO), ("profile", 1, fake.SURROUND)])

    def test_switch_keeps_the_amp_as_default(self):
        """The output has another name in the other mode; without this the sound would move to another device."""
        w = self.open()

        def switch(card, profile, done):        # as the real sound system: another default for a moment
            self.sound.asked.append(("profile", card.index, profile))
            self.sound.tell(fake.snapshot(mode=profile, default=False))
            done(True)
        self.sound.set_profile = switch
        w.modes.set_active_name("stereo")
        self.assertEqual([a[0] for a in self.sound.asked], ["profile", "default"])
        self.assertIn("stereo-output", self.sound.asked[1][1])
        self.assertTrue(w.state.main_is_default)
        self.sound.tell(fake.snapshot(mode=fake.STEREO, default=False))     # the person chose another one: leave it
        self.assertEqual(len(self.sound.asked), 2)

    def test_switch_leaves_another_default_alone(self):
        w = self.open(fake.snapshot(default=False))
        w.modes.set_active_name("stereo")
        self.assertEqual([a[0] for a in self.sound.asked], ["profile"])

    def test_refused_switch(self):
        w = self.open(works=False)
        w.modes.set_active_name("stereo")
        self.assertEqual(w.modes.get_active_name(), "surround")

    def test_no_flicker_while_switching(self):
        w = self.open()
        between = fake.snapshot()
        between = replace(between, sinks=between.sinks[:1])
        self.sound.tell(between)
        wait(200)
        self.assertEqual(self.page(), "amp")
        self.sound.tell(fake.snapshot(mode=fake.STEREO))
        wait(3500)
        self.assertEqual((self.page(), w.no_output), ("amp", None))


class Pages(Case):
    def test_initial_grace_shows_waiting_and_usb_state_updates_without_pulse(self):
        w = self.open(Snapshot(), fake.status(driver.UNPLUGGED))
        self.assertEqual(w.nothing.get_title(), "Getting the amp ready…")
        self.status = IN_USE
        wait(5500)
        self.assertEqual(w.nothing.get_title(), "The sound system does not answer")
        self.status = fake.status(driver.UNPLUGGED)
        wait(3000)
        self.assertEqual(w.nothing.get_title(), "The amp is not connected")

    def test_sound_system_that_hangs(self):
        w = self.open()
        between = replace(fake.snapshot(), sinks=())
        self.sound.tell(between)
        wait_for(lambda: self.page() == "nothing")
        self.assertEqual((self.page(), w.nothing.get_title()), ("nothing", "The sound system is stuck"))
        self.sound.tell(fake.snapshot())
        self.assertEqual(self.page(), "amp")

    def test_every_reason_is_explained(self):
        off = fake.snapshot()
        off = replace(off, cards=(replace(off.cards[0], active="off"),), sinks=(), sources=())
        for data, status, words in (
                (fake.snapshot(amp=False), fake.status(driver.UNPLUGGED), "not connected"),
                (Snapshot(), IN_USE, "does not answer"),
                (off, IN_USE, "switched off in the sound settings"),
                (fake.snapshot(amp=False), IN_USE, "does not see the amp")):
            w = self.open(data, status)
            if not data.connected:
                wait(4200)  # Allow startup grace to expire before testing the problem text.
            self.assertEqual(self.page(), "nothing")
            self.assertIn(words, w.nothing.get_title())

    def test_plugged_in_while_open(self):
        w = self.open(fake.snapshot(amp=False), fake.status(driver.UNPLUGGED))
        self.status = IN_USE
        self.sound.tell(fake.snapshot(34))
        self.assertEqual((self.page(), w.display.get_label(), w.status_title.get_label()), ("amp", "34", "Driver in use"))
        self.status = fake.status(driver.UNPLUGGED)
        self.sound.tell(fake.snapshot(amp=False))
        self.assertEqual(self.page(), "nothing")

    def test_names_are_never_markup(self):
        w = self.open(fake.snapshot(default=False, other=fake.LONG))
        self.assertIn("<b>markup</b>", w.output_row.get_subtitle())
        self.assertFalse(w.output_row.get_use_markup())
        self.assertNotIn("\u202e", w.output_row.get_subtitle())
        self.assertLessEqual(len(w.output_row.get_subtitle()), 90)

    def test_closing_ends_everything(self):
        w = self.open()
        self.sound.tell(replace(fake.snapshot(), sinks=()))
        self.assertIsNotNone(w.no_output)
        w.close()
        wait(100)
        self.assertEqual((self.sound.running, w.no_output), (False, None))


class SpeakerTest(Case):
    def test_failed_and_muted_playback_explain_what_to_do(self):
        w = self.open()
        w.set_default_size(360, 700)
        w.open_test()
        wait(300)
        w.test.play("RL")
        self.sound.playing(False)
        self.assertIsNone(w.test.playing)
        self.assertTrue(w.test.feedback.get_mapped())
        self.assertIn("No test sound played", w.test.feedback.get_label())
        self.sound.tell(fake.snapshot(muted=True))
        w.test.play("RL")
        self.assertIn("turn up Main volume", w.test.feedback.get_label())
        self.assertEqual(len([a for a in self.sound.asked if a[0] == "play"]), 1)
        self.sound.tell(fake.snapshot())
        w.test.play("RL")
        self.assertFalse(w.test.feedback.get_visible())

    def test_driver_transition_during_watch_setup_is_displayed(self):
        w = self.open()
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "ready"
            path.write_text("1\n")
            calls = []

            def status():
                calls.append(True)
                return driver.Status(driver.NOT_READY, "The amp did not accept the volume",
                                     "Waiting for the amp.", ready_path=path) if len(calls) > 1 else \
                    replace(IN_USE, ready_path=path)

            w.status = status
            with patch("gsxcontrol.window.GLib.io_add_watch", return_value=0):
                w.show_driver()
            self.assertEqual(w.found.state, driver.NOT_READY)
            self.assertEqual(w.status_title.get_label(), w.found.title)
            w._watch_ready(None)

    def test_watch_follows_a_path_replaced_while_arming(self):
        w = self.open()
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / name for name in ("old", "new")]
            for path in paths:
                path.write_text("1\n")
            reads = iter([replace(IN_USE, ready_path=p) for p in (paths[0], paths[1], paths[1])])
            w.status = lambda: next(reads)
            with patch("gsxcontrol.window.GLib.io_add_watch", return_value=0):
                w.show_driver()
            self.assertEqual(w.ready_path, paths[1])
            self.assertEqual(w.ready_retry, 0)
            w._watch_ready(None)

    def test_changing_watch_paths_defers_and_stops_on_close(self):
        w = self.open()
        with tempfile.TemporaryDirectory() as folder:
            paths = [Path(folder) / str(i) for i in range(4)]
            for path in paths:
                path.write_text("1\n")
            reads = iter([replace(IN_USE, ready_path=p) for p in paths])
            w.status = lambda: next(reads)
            with patch("gsxcontrol.window.GLib.io_add_watch", return_value=0):
                w.show_driver()
            self.assertNotEqual(w.ready_retry, 0)
            w.close()
            self.assertEqual(w.ready_retry, 0)
            self.assertIsNone(w.ready_fd)

    def test_dialogs_are_released_after_closing(self):
        w = self.open()
        opened = []

        def close_button(widget):
            if isinstance(widget, Gtk.Button) and widget.has_css_class("close"):
                return widget
            child = widget.get_first_child()
            while child:
                found = close_button(child)
                if found:
                    return found
                child = child.get_next_sibling()
            return None

        for number in range(32):
            w.open_test()
            wait(30)
            opened.append(weakref.ref(w.test))
            if number % 2:
                button = close_button(w.test)
                self.assertIsNotNone(button, "the dialog must have a real close button")
                button.emit("clicked")
                del button
            else:
                w.test.force_close()
            wait(150)
            self.assertIsNone(w.test)
        gc.collect()
        self.assertEqual(sum(ref() is not None for ref in opened), 0)

    def test_only_when_pressed_and_one_at_a_time(self):
        w = self.open()
        w.open_test()
        self.assertEqual([a for a in self.sound.asked if a[0] == "play"], [])
        w.test.play("RL")
        w.test.play("SR")
        self.assertEqual([a[1] for a in self.sound.asked if a[0] == "play"], [11, 11])
        self.assertEqual(w.test.playing, "SR")
        self.sound.tell(fake.snapshot(amp=False))
        wait(400)
        self.assertIsNone(w.test)


class Keyboard(Case):
    """Real key presses through the compositor."""

    def keyboard(self):
        """press(key): returns when the window has got it, which takes a moment here."""
        got = []
        keys = Gtk.EventControllerKey(propagation_phase=Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", lambda _c, value, *_: got.append(value) or False)
        self.w.add_controller(keys)
        send = shell.keyboard()

        def press(name, patience=4000):
            got.clear()
            send(name)
            for _ in range(patience // 20):
                wait(20)
                if got:
                    wait(20)
                    return True
            return False
        # the session needs a moment until the first key arrives
        self.assertTrue(any(press("Tab", 600) for _ in range(25)), "no key arrives")
        wait(1000)
        return press

    def focused(self):
        widget = self.w.get_focus()
        names = []
        for name, thing in (("about", None), ("main slider", self.w.levels["main"].scale),
                            ("main mute", self.w.levels["main"].button), ("chat slider", self.w.levels["chat"].scale),
                            ("chat mute", self.w.levels["chat"].button), ("mic slider", self.w.levels["mic"].scale),
                            ("mic mute", self.w.levels["mic"].button), ("modes", self.w.modes)):
            if thing and widget and (widget is thing or widget.is_ancestor(thing)):
                names.append(name)
        return names[0] if names else type(widget).__name__

    def test_everything_without_a_mouse(self):
        w = self.open()
        press = self.keyboard()
        seen = []
        for _ in range(24):
            press("Tab")
            wait(60)
            seen.append(self.focused())
            self.assertTrue(w.get_focus_visible(), "the focus is not visible at: " + seen[-1])
        for name in ("main slider", "main mute", "chat slider", "chat mute", "mic slider", "mic mute", "modes"):
            self.assertIn(name, seen)
        # to the main slider, and one step with an arrow key is one step of the ring
        for _ in range(30):
            press("Tab")
            wait(40)
            if self.focused() == "main slider":
                break
        press("Right")
        wait(150)
        self.assertEqual(self.sound.asked[-1], ("volume", 11, False, 54))
        press("Left")
        press("Left")
        wait(150)
        self.assertEqual((self.sound.asked[-1][3], w.display.get_label()), (50, "50"))
        for _ in range(30):
            press("Tab")
            wait(40)
            if self.focused() == "main mute":
                break
        press("space")
        wait(150)
        self.assertEqual((self.sound.asked[-1], w.display.get_label()), (("mute", 11, False, True), "--"))
        for _ in range(30):
            press("Tab")
            wait(40)
            if self.focused() == "modes":
                break
        for key in ("Right", "space"):
            press(key)
            wait(100)
        self.assertEqual(self.sound.asked[-1][:1] + self.sound.asked[-1][2:], ("profile", fake.STEREO))

    def test_test_window_closes_with_escape(self):
        w = self.open()
        press = self.keyboard()
        w.open_test()
        wait(400)
        press("Escape")
        wait(500)
        self.assertIsNone(w.test)


class ScreenReader(Case):
    def test_everything_has_a_name(self):
        for data, action in ((fake.snapshot(), None), (fake.snapshot(muted=True), None),
                             (fake.snapshot(), lambda w: w.open_test())):
            w = self.open(data)
            if action:
                action(w)
                wait(400)
            told = reader()
            controls = [(role, name) for role, name, focusable, _ in told if focusable and role in (
                "button", "push button", "slider", "toggle button", "radio button", "list item")]
            self.assertGreater(len(controls), 7, told)
            self.assertEqual([c for c in controls if not c[1]], [], controls)
            w.close()
            wait(100)

    def test_the_important_names(self):
        self.open()
        names = " | ".join(name for _, name, _, _ in reader())
        for words in ("The display on the amp: 52", "Main volume", "Chat volume", "Microphone", "Mute", "7.1", "2.0 HD"):
            self.assertIn(words.lower(), names.lower())


def run(app):
    program = unittest.main(argv=["test_window"] + sys.argv[1:], exit=False, verbosity=2, testRunner=unittest.TextTestRunner(
        stream=sys.stdout, verbosity=2))
    app.worked = program.result.wasSuccessful()
    app.quit()


application.worked = False
application.do_activate = lambda *_: None
application.connect("activate", lambda app: GLib.idle_add(run, app))
application.run([])
shell.process.terminate()
raise SystemExit(0 if application.worked else 1)
