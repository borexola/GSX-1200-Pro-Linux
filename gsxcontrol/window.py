# SPDX-License-Identifier: GPL-2.0-only
"""The window.  It only shows a State and hands wishes to the sound system; every change counts at once."""
from __future__ import annotations

import os

from gi.repository import Adw, GLib, GObject, Gtk, Pango

from . import APP_ID, APP_NAME, VERSION, driver, speakers
from .model import CHAT, MAIN, MIC, STEP, STEREO, SURROUND, Latest, Snapshot, State, clean, on_the_amp, read

MODES = ((SURROUND, "7.1", "7.1 surround"), (STEREO, "2.0 HD", "2.0 HD, stereo"))      # as the amp calls them
PATIENCE = 3        # seconds without an output before the window says so
WINDOW_HEIGHT = 840
HEARD = {SURROUND: "Surround, for games and films", STEREO: "Stereo, for music"}
IN_THE_AMP = ("Equalizer, surround preset, side tone and microphone gain are set on the amp itself. "
              "They work with every computer and are not visible to this one.")


def label(text: str, *classes, **properties) -> Gtk.Label:
    made = Gtk.Label(label=text, use_markup=False, **properties)
    for name in classes:
        made.add_css_class(name)
    return made


def name_it(widget: Gtk.Widget, name: str) -> None:
    """For screen readers."""
    widget.update_property([Gtk.AccessibleProperty.LABEL], [name])


def row(title: str, subtitle: str = "") -> Adw.ActionRow:
    # Titles of rows are markup unless told otherwise, and some of ours are names of devices.
    return Adw.ActionRow(use_markup=False, title=title, subtitle=subtitle)


class Level(Gtk.Box):
    """Mute button and slider for one volume.  While somebody moves it, news from outside waits."""

    def __init__(self, name: str, kind: str, send_volume, send_mute):
        super().__init__(spacing=6, hexpand=True, valign=Gtk.Align.CENTER)
        self.name, self.kind = name, kind
        self.muted = False
        self.held = False
        self.filling = False
        self.after = None       # what to show when our own change has arrived
        self.volume = Latest(lambda percent, done: send_volume(kind, percent, lambda: self._sent(done)))
        self.send_mute = lambda muted: send_mute(kind, muted)
        self.button = Gtk.Button(valign=Gtk.Align.CENTER)
        self.button.add_css_class("flat")
        self.button.add_css_class("circular")
        self.button.connect("clicked", lambda *_: self.send_mute(not self.muted))
        self.scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, STEP)
        self.scale.set_hexpand(True)
        self.scale.set_draw_value(False)
        self.scale.set_increments(STEP, 5 * STEP)
        self.scale.set_round_digits(0)
        self.scale.set_size_request(120, -1)
        self.scale.connect("value-changed", self._moved)
        # Observe the scale's own drag gesture. Merely adding a competing
        # gesture can lose the release when the scale claims the sequence.
        controllers = self.scale.observe_controllers()
        for controller in controllers:
            if isinstance(controller, Gtk.GestureDrag):
                controller.connect("begin", self._pressed)
                controller.connect_after("end", self._queue_release)
                controller.connect_after("cancel", self._queue_release)
        name_it(self.scale, name)
        self.append(self.button)
        self.append(self.scale)

    def _moved(self, scale) -> None:
        if not self.filling:
            self.volume.push(round(scale.get_value()))

    def _sent(self, done) -> None:
        done()
        self._show_waiting()

    def _pressed(self, *_args) -> None:
        self.held = True

    def _queue_release(self, *_args) -> None:
        GLib.idle_add(self._released)

    def _released(self) -> bool:
        self.held = False
        self._show_waiting()
        return GLib.SOURCE_REMOVE

    def _show_waiting(self) -> None:
        if not self.held and not self.volume.busy and self.after:
            device, self.after = self.after, None
            self.show_device(device)

    def show_device(self, device) -> None:
        if self.volume.busy or self.held:
            self.after = device
            return
        self.muted = device.muted
        self.filling = True
        self.scale.set_value(device.percent)
        self.filling = False
        (self.remove_css_class if not device.muted else self.add_css_class)("gsx-muted")
        self.scale.update_property([Gtk.AccessibleProperty.VALUE_TEXT],
                                   [f"{device.percent} percent" + (", muted" if device.muted else "")])
        what = "microphone" if self.kind == MIC else "audio-volume"
        icon = f"{what}-sensitivity-muted-symbolic" if self.kind == MIC else f"{what}-muted-symbolic"
        self.button.set_icon_name(icon if device.muted or not device.percent else f"{what}-sensitivity-high-symbolic"
                                  if self.kind == MIC else f"{what}-high-symbolic")
        action = "Turn on" if device.muted else "Mute"
        self.button.set_tooltip_text(action)
        name_it(self.button, f"{action}: {self.name}")


class SpeakerTest(Adw.Dialog):
    """One button per speaker, where the speaker would stand."""
    PLACES = {"FL": (0, 0), "FC": (1, 0), "FR": (2, 0), "SL": (0, 1), "LFE": (1, 1), "SR": (2, 1), "RL": (0, 2), "RR": (2, 2)}

    def __init__(self, window, channels: int):
        super().__init__(title="Speaker test", content_width=420, follows_content_size=False)
        self.window = window
        self.playing = None
        self.play_id = 0
        grid = Gtk.Grid(column_spacing=10, row_spacing=10, column_homogeneous=True)
        self.buttons = {}
        for key, place in self.PLACES.items():
            if key not in speakers.LAYOUT[channels]:
                continue
            text = label(speakers.SPEAKERS[key][0], wrap=True, justify=Gtk.Justification.CENTER)
            button = Gtk.Button(child=text)
            button.add_css_class("gsx-speaker")
            button.connect("clicked", lambda _b, k=key: self.play(k))
            name_it(button, f"Play on: {speakers.SPEAKERS[key][0]}")
            grid.attach(button, *place, 1, 1)
            self.buttons[key] = button
        hint = label("Choose a speaker to hear its name." +
                     (" Bass plays a low hum." if "LFE" in self.buttons else ""), "dim-label", wrap=True, xalign=0)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16, margin_top=6, margin_bottom=18,
                      margin_start=18, margin_end=18)
        self.feedback = label("", wrap=True, xalign=0, visible=False,
                              margin_start=18, margin_end=18, margin_top=6, margin_bottom=12)
        self.feedback.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        box.append(hint)
        box.append(grid)
        self.viewport = Gtk.Viewport(child=box, scroll_to_focus=True)
        scroller = Gtk.ScrolledWindow(child=self.viewport, hscrollbar_policy=Gtk.PolicyType.NEVER,
                                     overlay_scrolling=False, propagate_natural_height=True)
        self.scroll_adjustment = scroller.get_vadjustment()
        self.resize_handler = self.scroll_adjustment.connect("notify::page-size", self._reveal_focus)
        view = Adw.ToolbarView(content=scroller)
        view.add_top_bar(Adw.HeaderBar())
        view.add_top_bar(self.feedback)
        self.set_child(view)
        self.closed_handler = self.connect("closed", self._closed)

    def _closed(self, *_args) -> None:
        window, self.window = self.window, None
        if window.test is self:
            window.test = None
        window.sound.stop_sound()
        self.scroll_adjustment.disconnect(self.resize_handler)
        self.viewport.set_child(None)
        self.set_child(None)
        self.buttons.clear()
        self.disconnect(self.closed_handler)

    def play(self, key: str) -> None:
        device = self.window.state.main
        if not device or device.channels not in speakers.LAYOUT or key not in speakers.LAYOUT[device.channels]:
            self.say("The sound mode changed. Open the speaker test again.")
            return
        if device.muted or not device.percent:
            self.say("Close the test and turn up Main volume.")
            return
        if self.window.found.state == driver.NOT_READY:
            self.say("The amp is not accepting the volume. Wait for sound to return, then try again.")
            return
        self.say("")
        data = speakers.on_speaker(key, device.channels)
        self.play_id += 1
        play_id = self.play_id
        self.playing = key
        self._mark()
        self.window.sound.play(device, data, lambda finished: self._over(play_id, finished))

    def _over(self, play_id: int, finished: bool) -> None:
        if self.window and self.play_id == play_id:
            self.playing = None
            self._mark()
            if not finished:
                self.say("No test sound played. Check Main sound and try again.")

    def say(self, text: str) -> None:
        self.feedback.set_label(text)
        self.feedback.set_visible(bool(text))
        if text:
            self.announce(text, Gtk.AccessibleAnnouncementPriority.MEDIUM)

    def _reveal_focus(self, *_args) -> None:
        focus = self.get_focus()
        if focus and focus.is_ancestor(self.viewport):
            self.viewport.scroll_to(focus, None)

    def _mark(self) -> None:
        for key, button in self.buttons.items():
            (button.add_css_class if key == self.playing else button.remove_css_class)("playing")


class Window(Adw.ApplicationWindow):
    def __init__(self, application, make_sound, status=driver.status):
        super().__init__(application=application, title=APP_NAME, default_width=560, default_height=WINDOW_HEIGHT,
                         width_request=360, height_request=320, icon_name=APP_ID)
        self.status = status
        self.state = State()
        self.filling = False
        self.test = None
        self.no_output = None           # see _no_output_since()
        self.start_grace = True
        self.keep_default = None        # the mode in which the amp must be the default output again
        self.wanted_mode = None
        self.mode_changes = Latest(self._send_mode)
        self.usb_retry = 0
        self.ready_path = None
        self.ready_fd = None
        self.ready_watch = 0
        self.ready_retry = 0
        self._build()
        self.sound = make_sound(self.show_snapshot)
        self.connect("notify::is-active", lambda *_: self.is_active() and self.show_driver())
        self.connect("close-request", self._closing)

    def start(self) -> None:
        self.show_driver()
        self.sound.start()

    def _closing(self, *_args) -> bool:
        self._no_output_since(None)
        self._stop_usb_retry()
        self._watch_ready(None)
        if self.ready_retry:
            GLib.source_remove(self.ready_retry)
            self.ready_retry = 0
        if self.test:
            self.test.force_close()
        self.sound.stop()
        return False

    # -- building ------------------------------------------------------------------------------
    def _build(self) -> None:
        self.stack = Gtk.Stack(transition_type=Gtk.StackTransitionType.NONE)
        self.stack.add_named(self._build_page(), "amp")
        self.nothing = Adw.StatusPage(title="One moment", description="The sound system is setting up the amp.",
                                      icon_name="audio-headphones-symbolic")
        self.stack.add_named(self.nothing, "nothing")
        self.stack.set_visible_child_name("nothing")
        header = Adw.HeaderBar()
        about = Gtk.Button(icon_name="help-about-symbolic", tooltip_text="About GSX Control")
        name_it(about, "About GSX Control")
        about.connect("clicked", lambda *_: self.show_about())
        header.pack_start(about)
        view = Adw.ToolbarView(content=self.stack)
        view.add_top_bar(header)
        self.toasts = Adw.ToastOverlay(child=view)
        self.set_content(self.toasts)

    def _build_page(self) -> Gtk.Widget:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=22, margin_top=8, margin_bottom=24,
                       margin_start=12, margin_end=12)
        page.append(self._build_status())

        main = Adw.PreferencesGroup(title="Main sound")
        self.display = label("--", "gsx-display")
        self.levels = {MAIN: Level("Main volume", MAIN, self.send_volume, self.send_mute)}
        box = Gtk.Box(spacing=12, margin_top=12, margin_bottom=12, margin_start=12, margin_end=12)
        box.append(self.display)
        box.append(self.levels[MAIN])
        main.add(Adw.PreferencesRow(child=box, activatable=False, focusable=False, title="Main volume"))
        self.mode_row = row("Sound mode")
        self.modes = Adw.ToggleGroup(valign=Gtk.Align.CENTER, margin_top=9, margin_bottom=9, can_shrink=False,
                                     homogeneous=True)
        self.modes.add_css_class("gsx-choices")
        for name, title, spoken in MODES:
            self.modes.add(Adw.Toggle(name=name, label=title, tooltip=spoken))
        self.modes.connect("notify::active-name", self._mode_chosen)
        name_it(self.modes, "Sound mode")
        self.mode_row.add_suffix(self.modes)
        main.add(self.mode_row)
        self.output_row, self.output_button = self._default_row(MAIN)
        main.add(self.output_row)
        self.test_row = row("Speaker test", "Hear which speaker is which")
        test = Gtk.Button(label="Test speakers…", valign=Gtk.Align.CENTER)
        name_it(test, "Open the speaker test")
        test.connect("clicked", lambda *_: self.open_test())
        self.test_row.add_suffix(test)
        main.add(self.test_row)
        page.append(main)

        chat = Adw.PreferencesGroup(title="Chat", description="Choose “Chat” as the output in Discord, Teams or a "
                                    "game. Voices then have a volume of their own.")
        self.chat_warning = label("", "dim-label", wrap=True, xalign=0, visible=False)
        chat.add(self.chat_warning)
        self.percents = {}
        same_width = Gtk.SizeGroup(mode=Gtk.SizeGroupMode.HORIZONTAL)
        narrow = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 470sp"))
        self.add_breakpoint(narrow)
        for kind, title in ((CHAT, "Chat volume"), (MIC, "Microphone")):
            self.levels[kind] = Level(title, kind, self.send_volume, self.send_mute)
            self.percents[kind] = label("", "gsx-percent", xalign=1)
            box = Gtk.Box(spacing=8, margin_top=8, margin_bottom=8, margin_start=12, margin_end=12)
            text = label(title, xalign=0, wrap=True, max_width_chars=14)
            same_width.add_widget(text)
            box.append(text)
            controls = Gtk.Box(spacing=8, hexpand=True)
            controls.append(self.levels[kind])
            controls.append(self.percents[kind])
            box.append(controls)
            narrow.add_setter(box, "orientation", Gtk.Orientation.VERTICAL)
            chat.add(Adw.PreferencesRow(child=box, activatable=False, focusable=False, title=title))
        self.input_row, self.input_button = self._default_row(MIC)
        narrow.add_setter(self.input_button, "label", "Use as mic")
        chat.add(self.input_row)
        page.append(chat)
        page.append(label(IN_THE_AMP, "dim-label", "caption", wrap=True, xalign=0))
        clamp = Adw.Clamp(child=page, maximum_size=620)
        return Gtk.ScrolledWindow(child=clamp, hscrollbar_policy=Gtk.PolicyType.NEVER)

    def _build_status(self) -> Gtk.Widget:
        self.card = Gtk.Box(spacing=14)
        self.card.add_css_class("gsx-status")
        self.badge = Gtk.Image(pixel_size=24, valign=Gtk.Align.CENTER, accessible_role=Gtk.AccessibleRole.PRESENTATION)
        self.badge.add_css_class("gsx-badge")
        words = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2, valign=Gtk.Align.CENTER, hexpand=True)
        self.status_title = label("", "gsx-title", xalign=0, wrap=True)
        self.status_text = label("", "dim-label", xalign=0, wrap=True)
        self.status_text.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        for part in (self.status_title, self.status_text):
            words.append(part)
        self.card.append(self.badge)
        self.card.append(words)
        return self.card

    def _default_row(self, kind: str):
        made = row("Default output" if kind == MAIN else "Default microphone")
        made.set_subtitle_lines(2)
        button = Gtk.Button(label="Use for sound" if kind == MAIN else "Use for microphone", valign=Gtk.Align.CENTER)
        name_it(button, "Use the amp as " + ("default output" if kind == MAIN else "default microphone"))
        button.update_property([Gtk.AccessibleProperty.DESCRIPTION],
                               ["Sets the amp as the default output." if kind == MAIN else
                                "Sets the amp as the default microphone."])
        button.connect("clicked", lambda *_: self.use_as_default(kind))
        tick = Gtk.Image(icon_name="object-select-symbolic", accessible_role=Gtk.AccessibleRole.PRESENTATION)
        button.bind_property("visible", tick, "visible",
                             GObject.BindingFlags.INVERT_BOOLEAN | GObject.BindingFlags.SYNC_CREATE)
        made.add_suffix(button)
        made.add_suffix(tick)
        return made, button

    # -- showing -------------------------------------------------------------------------------
    def show_driver(self) -> None:
        if self.ready_retry:
            GLib.source_remove(self.ready_retry)
            self.ready_retry = 0
        self.found = found = self.status()
        for _ in range(3):
            armed = self._watch_ready(found.ready_path)
            if not armed:
                break
            # Priming a new sysfs FD acknowledges earlier notifications. Read
            # again after arming it so a transition during setup is displayed.
            self.found = found = self.status()
        if found.ready_path != self.ready_path:
            # Replug/open races must not leave an old file watched indefinitely.
            # Bound work in this callback; only a mismatched watch needs a retry.
            self.ready_retry = GLib.timeout_add_seconds(2, self._check_ready_again)
        good = found.state in (driver.IN_USE, driver.NATIVE)
        (self.card.remove_css_class if good else self.card.add_css_class)("attention")
        self.badge.set_from_icon_name("audio-headphones-symbolic" if good else "dialog-warning-symbolic")
        self.status_title.set_label(found.title)
        self.status_text.set_label(found.text)
        self._choose_page()

    def _check_ready_again(self) -> bool:
        self.ready_retry = 0
        self.show_driver()
        return GLib.SOURCE_REMOVE

    def _watch_ready(self, path) -> bool:
        if path == self.ready_path:
            return False
        if self.ready_watch:
            GLib.source_remove(self.ready_watch)
            self.ready_watch = 0
        if self.ready_fd is not None:
            os.close(self.ready_fd)
            self.ready_fd = None
        self.ready_path = None
        if path is not None:
            try:
                self.ready_fd = os.open(path, os.O_RDONLY | os.O_CLOEXEC)
                os.read(self.ready_fd, 16)
            except OSError:
                if self.ready_fd is not None:
                    os.close(self.ready_fd)
                    self.ready_fd = None
                return False
            self.ready_path = path
            self.ready_watch = GLib.io_add_watch(self.ready_fd, GLib.PRIORITY_DEFAULT,
                                                GLib.IO_PRI | GLib.IO_ERR | GLib.IO_HUP, self._ready_changed)
            return True
        return False

    def _ready_changed(self, _fd, _condition) -> bool:
        watch = self.ready_watch
        try:
            os.lseek(self.ready_fd, 0, os.SEEK_SET)
            if not os.read(self.ready_fd, 16):
                raise OSError("amp disconnected")
        except OSError:
            self.ready_watch = 0
            self._watch_ready(None)
        self.show_driver()
        return self.ready_watch == watch

    def _stop_usb_retry(self) -> None:
        if self.usb_retry:
            GLib.source_remove(self.usb_retry)
            self.usb_retry = 0

    def _check_usb_again(self) -> bool:
        self.usb_retry = 0
        self.show_driver()
        return GLib.SOURCE_REMOVE

    def _choose_page(self) -> None:
        state, found = self.state, self.found
        if state.main:
            self._stop_usb_retry()
            self._no_output_since(None)
            self.stack.set_visible_child_name("amp")
            return
        if (self.start_grace or state.card and state.card.active != "off") and self.no_output is not True:
            # normal for a moment, while the sound mode changes or the amp was just plugged in
            self._no_output_since(self.no_output or GLib.timeout_add_seconds(PATIENCE, self._no_output_yet))
            if self.stack.get_visible_child_name() != "amp":
                self.nothing.set_icon_name("audio-headphones-symbolic")
                self.nothing.set_title("Getting the amp ready…")
                self.nothing.set_description("Waiting for the sound system.")
            return
        if not state.card:
            self._no_output_since(None)
            if not self.usb_retry:
                self.usb_retry = GLib.timeout_add_seconds(2, self._check_usb_again)
        else:
            self._stop_usb_retry()
        if found.state == driver.UNPLUGGED:
            icon, title, text = ("audio-headphones-symbolic", found.title,
                                 "Plug the GSX 1200 Pro into a USB port. This window notices it by itself.")
        elif not state.connected:
            icon, title, text = ("dialog-warning-symbolic", "The sound system does not answer",
                                 "This window keeps trying. If it stays like this, log out and in again.")
        elif found.state == driver.NO_DRIVER:
            icon, title, text = "dialog-warning-symbolic", found.title, found.text
        elif state.card and state.card.active == "off":
            icon, title, text = ("dialog-warning-symbolic", "The amp is switched off in the sound settings",
                                 "Open Settings → Sound and choose a configuration for the amp, such as 7.1 Surround.")
        elif state.card:
            icon, title, text = ("dialog-warning-symbolic", "The sound system is stuck",
                                 "Log out and back in. This can happen if the amp is unplugged just after "
                                 "changing the sound mode.")
        else:
            icon, title, text = ("dialog-warning-symbolic", "The sound system does not see the amp",
                                 "Unplug it, wait a moment and plug it in again. If that does not help, "
                                 "restart the computer.")
        self.nothing.set_icon_name(icon)
        self.nothing.set_title(title)
        self.nothing.set_description(text)
        self.stack.set_visible_child_name("nothing")

    def _no_output_since(self, timer) -> None:
        """timer: None while there is an output, the waiting timer, or True when it was long enough."""
        if timer is None and self.no_output not in (None, True):
            GLib.source_remove(self.no_output)
        self.no_output = timer

    def _no_output_yet(self) -> bool:
        self.start_grace = False
        self.no_output = True
        self._choose_page()
        return GLib.SOURCE_REMOVE

    def show_snapshot(self, snapshot: Snapshot) -> None:
        before, self.state = self.state, read(snapshot)
        state = self.state
        if state.connected:
            self.start_grace = False
        if state == before and state.connected:
            return
        appeared = (state.card and state.card.index) != (before.card and before.card.index)
        if appeared or state.connected != before.connected or not state.connected:
            self.show_driver()
        else:
            self._choose_page()
        if self.test and (not state.main or not before.main or state.main.channels != before.main.channels):
            self.test.close()
        if not state.main:
            if not state.card:
                self.wanted_mode = self.keep_default = None
            return
        if self.keep_default and state.mode == self.keep_default:
            # the output has another name in the other mode, and the sound system would use another device
            self.keep_default = None
            if not state.main_is_default:
                self.use_as_default(MAIN)
        self.levels[MAIN].show_device(state.main)
        ours = state.shared
        number = on_the_amp(state.main) if ours else "--" if state.main.muted else str(state.main.percent)
        # without our driver the display may show another number, so this must not look like it
        (self.display.remove_css_class if ours else self.display.add_css_class)("plain")
        self.display.set_label(number if ours or number == "--" else number + "\u202f%")
        name_it(self.display, ("The display on the amp: " if ours else "Volume: ") +
                ("muted" if number == "--" else number))
        self.display.set_tooltip_text("What the display on the amp shows" if ours else None)
        for kind, device in ((CHAT, state.chat), (MIC, state.mic)):
            self.levels[kind].set_sensitive(device is not None)
            self.percents[kind].set_label(("Muted" if device.muted else f"{device.percent}\u202f%") if device else "–")
            if device:
                self.levels[kind].show_device(device)
        missing = {label for label, device in (("chat output", state.chat), ("microphone", state.mic)) if not device}
        self.chat_warning.set_visible(bool(missing))
        self.chat_warning.set_label("The sound system did not find the " + " or ".join(sorted(missing)) + ".")
        self.filling = True
        self.modes.set_sensitive(len(state.modes) == len(MODES))
        if not self.mode_changes.busy and state.mode == self.wanted_mode:
            self.wanted_mode = None
        self.modes.set_active_name(self.wanted_mode or state.mode)
        self.filling = False
        self.mode_row.set_subtitle(HEARD.get(state.mode, "Chosen in another program"))
        self.test_row.set_sensitive(state.main.channels in speakers.LAYOUT)
        self._show_default(self.output_row, self.output_button, state.main_is_default, state.default_output)
        self._show_default(self.input_row, self.input_button, state.mic_is_default, state.default_input)
        self.input_row.set_sensitive(state.mic is not None)

    @staticmethod
    def _show_default(line, button, is_default: bool, now: str) -> None:
        line.set_subtitle("The amp" if is_default else f"Now: {now}" if now else "Now: none")
        button.set_visible(not is_default)

    def say(self, text: str) -> None:
        self.toasts.dismiss_all()
        self.toasts.add_toast(Adw.Toast(title=text, use_markup=False, timeout=5))

    # -- wishes --------------------------------------------------------------------------------
    def _device(self, kind: str):
        return {MAIN: self.state.main, CHAT: self.state.chat, MIC: self.state.mic}[kind]

    def _answer(self, problem: str):
        return lambda worked: worked or self.state.main is None or self.say(problem)

    def send_volume(self, kind: str, percent: int, done) -> None:
        device = self._device(kind)
        if device is None:
            done()
            return
        def answered(worked: bool) -> None:
            now = self._device(kind)
            if worked and kind == MAIN and now and now.index == device.index and now.muted and percent > device.percent:
                self.send_mute(MAIN, False)
            done()
            if not worked and now:
                self.levels[kind].show_device(now)      # the slider goes back to what is true
                self.say("The volume could not be changed.")
        self.sound.set_volume(device, kind == MIC, percent, answered)

    def send_mute(self, kind: str, muted: bool) -> None:
        device = self._device(kind)
        if device:
            self.sound.set_muted(device, kind == MIC, muted, self._answer("Mute could not be changed."))

    def _mode_chosen(self, group, _property) -> None:
        mode = group.get_active_name()
        if self.filling or mode not in self.state.modes or (mode == self.state.mode and not self.wanted_mode):
            return
        self.keep_default = mode if self.keep_default or self.state.main_is_default else None
        self.wanted_mode = mode
        self.mode_changes.push((self.state.card.index, mode))

    def _send_mode(self, wish, done) -> None:
        index, mode = wish
        if not self.state.card or self.state.card.index != index or mode not in self.state.modes:
            done()
            return

        def answered(worked):
            done()
            if self.mode_changes.busy or self.wanted_mode != mode:
                return
            if not worked:
                self.keep_default = None
                self.say("The sound mode could not be changed. Check the desktop sound settings and try again.")
            self.wanted_mode = None
            self.filling = True
            self.modes.set_active_name(self.state.mode)
            self.filling = False

        self.sound.set_profile(self.state.card, self.state.modes[mode], answered)

    def use_as_default(self, kind: str) -> None:
        device = self._device(kind)
        if device:
            self.sound.set_default(device, kind == MIC, self._answer("The default could not be changed."))

    def open_test(self) -> None:
        if self.test is None and self.state.main and self.state.main.channels in speakers.LAYOUT:
            self.test = SpeakerTest(self, self.state.main.channels)
            self.test.present(self)

    def show_about(self) -> None:
        found = self.status()
        about = Adw.AboutDialog(application_name=APP_NAME, application_icon=APP_ID, version=VERSION,
                                comments="Volume, sound mode and driver of the Sennheiser/EPOS GSX 1200 Pro. "
                                "Not made by Sennheiser or EPOS.", license_type=Gtk.License.GPL_2_0_ONLY)
        about.add_credit_section("The driver builds on", ["Andrei Aleksandrov (epos-gsx)",
                                                          "Takashi Iwai and the ALSA project"])
        if found.outdated:
            source = GLib.markup_escape_text(clean(found.source, 40))
            about.set_comments(about.get_comments() +
                               f"\nBuilt from sound code for Linux {source}.")
        about.set_debug_info("\n".join((f"GSX Control {VERSION}", f"driver: {found.state}",
                                        f"version: {found.version or '-'}", f"source: {found.source or '-'}")))
        about.present(self)
