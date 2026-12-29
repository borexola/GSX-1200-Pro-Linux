# SPDX-License-Identifier: GPL-2.0-only
"""Pictures of every state of the window, with made-up data.  One command, from the repository:

    python3 -B tests/nested/session.py tests/nested/pictures.py [folder] [part of a name]

The pictures go to build/pictures: light and dark, normal and smallest width, 100 % and 200 %, large text.
"""
import sys
from dataclasses import replace
from pathlib import Path

from tests.nested.session import Shell

folder = Path(sys.argv[1] if len(sys.argv) > 1 else "build/pictures").resolve()
only = sys.argv[2] if len(sys.argv) > 2 else ""
shell = Shell()

from gsxcontrol import driver  # noqa: E402
from gsxcontrol.app import Application  # noqa: E402
from gsxcontrol.window import WINDOW_HEIGHT, Window  # noqa: E402
from gi.repository import Adw, GLib  # noqa: E402
from tests import fake  # noqa: E402

WITHOUT = "Sound works, but the ring, the display and this computer can show different volumes."
KERNEL = "7.0.0-61-generic"
IN_USE = fake.status(driver.IN_USE)
STOCK = driver.Status(driver.NOT_FOR_KERNEL, "The GSX driver is not in use",
                      f"No driver was installed for this system update ({KERNEL}). {WITHOUT} "
                      f"See “After a system update” in {driver.GUIDE}.")
MISSING = driver.Status(driver.NOT_INSTALLED, "The driver is not installed",
                        f"{WITHOUT} Open the GSX 1200 Pro Linux Driver README and see “Install”.")
RESTART = driver.Status(driver.RESTART, "Restart the computer to use the driver",
                        f"It is installed but is not active yet. {WITHOUT}")
stock = dict(driver_name="snd_usb_audio")


def fail(window):
    window.sound.works = False
    window.levels["main"].scale.set_value(70)


def test(window):
    window.open_test()
    window.test.play("FC")

def wait_for_missing_server(_window):
    wait(4200)


def hang(window):
    window.sound.tell(replace(fake.snapshot(), sinks=()))
    wait(3300)          # it waits three seconds before it says so


STATES = {
    "surround": (fake.snapshot(), IN_USE, None),
    "stereo": (fake.snapshot(mode=fake.STEREO, percent=34), IN_USE, None),
    "muted": (fake.snapshot(muted=True, mic_muted=True), IN_USE, None),
    "not-default": (fake.snapshot(default=False), IN_USE, None),
    "long-names": (fake.snapshot(default=False, other=fake.LONG), IN_USE, None),
    "older-source": (fake.snapshot(), fake.status(driver.IN_USE, outdated=True), None),
    "unplugged": (fake.snapshot(amp=False), fake.status(driver.UNPLUGGED), None),
    "driver-missing": (fake.snapshot(**stock), MISSING, None),
    "kernel-update": (fake.snapshot(**stock), STOCK, None),
    "restart": (fake.snapshot(**stock), RESTART, None),
    "no-sound-system": (None, IN_USE, wait_for_missing_server),
    "sound-hangs": (fake.snapshot(), IN_USE, hang),
    "error": (fake.snapshot(), IN_USE, fail),
    "speaker-test": (fake.snapshot(), IN_USE, test),
    "speaker-test-stereo": (fake.snapshot(mode=fake.STEREO), IN_USE, lambda w: w.open_test()),
}
# name, monitor scale, width, height, text scale
LOOKS = (("normal", 1, 560, WINDOW_HEIGHT, 1.0), ("narrow", 1, 360, 960, 1.0), ("200", 2, 560, 900, 1.0),
         ("narrow-200", 2, 360, 900, 1.0), ("large-text", 1, 560, 1300, 1.5))


def wait(milliseconds):
    loop = GLib.MainLoop()
    GLib.timeout_add(milliseconds, loop.quit)
    loop.run()


def sheets():
    """All states of one look side by side, for a quick view."""
    try:
        from PIL import Image
    except ImportError:
        return
    for look, scale, *_ in LOOKS:
        for theme in ("light", "dark"):
            files = [folder / f"{state}-{look}-{theme}.png" for state in STATES]
            pictures = [Image.open(f).convert("RGBA") for f in files if f.exists()]
            if len(pictures) < 2:
                continue
            pictures = [p.resize((p.width // (2 * scale), p.height // (2 * scale)), Image.LANCZOS) for p in pictures]
            wide, high = max(p.width for p in pictures), max(p.height for p in pictures)
            sheet = Image.new("RGB", (7 * wide, -(-len(pictures) // 7) * high), "#8a8a92")
            for i, p in enumerate(pictures):
                sheet.paste(p, (i % 7 * wide, i // 7 * high), p)
            sheet.save(folder / f"all-{look}-{theme}.png")


def run(application):
    from gsxcontrol.model import Snapshot
    folder.mkdir(parents=True, exist_ok=True)
    count = 0
    for look, scale, width, height, text in LOOKS:
        shell.scale(scale)
        shell.set("org.gnome.desktop.interface", "text-scaling-factor", text)
        for theme in ("light", "dark"):
            Adw.StyleManager.get_default().set_color_scheme(
                Adw.ColorScheme.FORCE_DARK if theme == "dark" else Adw.ColorScheme.FORCE_LIGHT)
            for state, (data, status, action) in STATES.items():
                name = f"{state}-{look}-{theme}"
                if only not in name:
                    continue
                window = Window(application, lambda changed: fake.FakeSound(changed, data or Snapshot()), lambda: status)
                window.set_default_size(width, height)
                window.start()
                window.present()
                wait(350)
                if action:
                    action(window)
                    wait(500)
                shell.picture(folder / f"{name}.png")
                window.destroy()
                count += 1
    sheets()
    print(f"{count} pictures in {folder}")
    application.quit()


application = Application()
application.connect("activate", lambda app: GLib.idle_add(run, app))
application.do_activate = lambda *_: None
application.run([])
shell.process.terminate()
