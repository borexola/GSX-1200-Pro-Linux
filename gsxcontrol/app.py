# SPDX-License-Identifier: GPL-2.0-only
"""The program: one window.  When it is closed, nothing of it runs any more."""
from __future__ import annotations

import os

# This window has no animation to speak of.  Drawing it without the graphics card saves the memory
# of a whole OpenGL or Vulkan driver.  Set GSK_RENDERER to choose another way.
os.environ.setdefault("GSK_RENDERER", "cairo")

import gi  # noqa: E402

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib  # noqa: E402

from . import APP_ID, APP_NAME, style  # noqa: E402
from .window import Window  # noqa: E402


class Application(Adw.Application):
    def __init__(self, make_sound=None):
        super().__init__(application_id=APP_ID, flags=Gio.ApplicationFlags.DEFAULT_FLAGS)
        self.make_sound = make_sound

    def do_startup(self) -> None:
        Adw.Application.do_startup(self)
        style.load()
        close = Gio.SimpleAction.new("close", None)
        close.connect("activate", self._close_window)
        self.add_action(close)
        self.set_accels_for_action("app.close", ["<Control>w", "<Control>q"])

    def _close_window(self, *_args):
        window = self.get_active_window()
        if window is not None:
            window.close()

    def do_activate(self) -> None:
        window = self.get_active_window()
        if window is None:
            make = self.make_sound
            if make is None:
                from .pulse import Pulse as make
            window = Window(self, make)
            window.start()
        window.present()


def main(arguments) -> int:
    GLib.set_prgname(APP_ID)
    GLib.set_application_name(APP_NAME)
    return Application().run(arguments[:1])
