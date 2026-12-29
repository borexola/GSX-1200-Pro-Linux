# SPDX-License-Identifier: GPL-2.0-only
"""A private, invisible GNOME session: own home, own settings, own D-Bus, no sound system at all.

    python3 -B tests/nested/session.py <script> [arguments]

Nothing of the real desktop is read, shown or changed.  The idea comes from Screenshotter's tests.
"""
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path

NEED_GIB = 12
REPO = Path(__file__).resolve().parents[2]


def available_gib():
    for line in Path("/proc/meminfo").read_text().splitlines():
        if line.startswith("MemAvailable:"):
            return int(line.split()[1]) / 1048576
    return 0


def environment(root):
    home, run = root / "home", root / "run"
    return {
        "HOME": str(home), "XDG_RUNTIME_DIR": str(run), "XDG_CONFIG_HOME": str(home / ".config"),
        "XDG_DATA_HOME": str(home / ".local/share"), "XDG_CACHE_HOME": str(home / ".cache"),
        "XDG_STATE_HOME": str(home / ".local/state"), "XDG_DATA_DIRS": "/usr/share/gnome:/usr/local/share:/usr/share",
        "XDG_CONFIG_DIRS": "/etc/xdg", "XDG_CURRENT_DESKTOP": "GNOME", "XDG_SESSION_TYPE": "wayland",
        "PATH": "/usr/bin:/bin", "LANG": "en_US.UTF-8", "USER": "tester", "LOGNAME": "tester", "SHELL": "/bin/sh",
        "TMPDIR": str(root / "tmp"), "GVFS_DISABLE_FUSE": "1", "PYTHONDONTWRITEBYTECODE": "1",
        "PYTHONPATH": str(REPO), "WAYLAND_DISPLAY": "gsx-test", "GDK_BACKEND": "wayland",
        # nobody answers at these addresses (the system bus is an empty one of our own), so neither
        # sound nor power nor login of this computer can be reached
        "PULSE_SERVER": f"unix:{run}/no-sound", "PIPEWIRE_RUNTIME_DIR": str(run / "no-pipewire"),
        "DBUS_SYSTEM_BUS_ADDRESS": f"unix:path={run}/no-system-bus",
        # software drawing: the graphics card stays free
        "__EGL_VENDOR_LIBRARY_FILENAMES": "/usr/share/glvnd/egl_vendor.d/50_mesa.json",
        "LIBGL_ALWAYS_SOFTWARE": "1", "GALLIUM_DRIVER": "llvmpipe", "LP_NUM_THREADS": "4", "GSK_RENDERER": "cairo",
    }


class Shell:
    """Used by the scripts inside the session."""

    def __init__(self, width=1500, height=1900):
        from gi.repository import Gio, GLib
        self.Gio, self.GLib = Gio, GLib
        self.bus = Gio.bus_get_sync(Gio.BusType.SESSION)
        log = open(Path(os.environ["TMPDIR"]) / "shell.log", "ab")
        subprocess.Popen(["dbus-daemon", "--session", "--nofork", "--address=" + os.environ["DBUS_SYSTEM_BUS_ADDRESS"]],
                         stdout=log, stderr=log, start_new_session=True)
        self.set("org.gnome.shell", "welcome-dialog-last-shown-version", "99")
        self.set("org.gnome.desktop.notifications", "show-banners", False)
        self.set("org.gnome.desktop.session", "idle-delay", GLib.Variant("u", 0))
        self.set("org.gnome.desktop.interface", "font-name", "Ubuntu Sans 11")
        self.process = subprocess.Popen(
            ["gnome-shell", "--headless", "--wayland", "--no-x11", "--unsafe-mode", "--wayland-display=gsx-test",
             "--virtual-monitor", f"{width}x{height}"], stdout=log, stderr=log, start_new_session=True)
        self.wait(lambda: self._owned("org.gnome.Shell.Screenshot"), 40)
        self.wait(self._overview_is_there, 30)
        self.call("org.gnome.Shell", "/org/gnome/Shell", "org.freedesktop.DBus.Properties", "Set",
                  "(ssv)", ("org.gnome.Shell", "OverviewActive", GLib.Variant("b", False)))
        time.sleep(0.5)

    def _owned(self, name):
        return self.call("org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus", "NameHasOwner",
                         "(s)", (name,))[0]

    def _overview_is_there(self):
        try:
            return self.call("org.gnome.Shell", "/org/gnome/Shell", "org.freedesktop.DBus.Properties", "Get", "(ss)",
                             ("org.gnome.Shell", "ShellVersion"))
        except self.GLib.Error:
            return False

    @staticmethod
    def wait(check, seconds):
        end = time.monotonic() + seconds
        while not check():
            if time.monotonic() > end:
                raise TimeoutError(check)
            time.sleep(0.05)

    def call(self, name, path, interface, method, signature=None, arguments=None):
        parameters = self.GLib.Variant(signature, arguments) if signature else None
        return self.bus.call_sync(name, path, interface, method, parameters, None, self.Gio.DBusCallFlags.NONE,
                                  15000, None).unpack()

    def set(self, schema, key, value):
        settings = self.Gio.Settings.new(schema)
        if isinstance(value, self.GLib.Variant):
            settings.set_value(key, value)
        elif isinstance(value, bool):
            settings.set_boolean(key, value)
        elif isinstance(value, float):
            settings.set_double(key, value)
        else:
            settings.set_string(key, value)
        self.Gio.Settings.sync()

    def scale(self, factor):
        place = "org.gnome.Mutter.DisplayConfig", "/org/gnome/Mutter/DisplayConfig", "org.gnome.Mutter.DisplayConfig"
        serial, monitors, _, _ = self.call(*place, "GetCurrentState")
        (connector, *_), modes, _ = monitors[0]
        self.call(*place, "ApplyMonitorsConfig", "(uua(iiduba(ssa{sv}))a{sv})",
                  (serial, 1, [(0, 0, float(factor), 0, True, [(connector, modes[0][0], {})])], {}))
        time.sleep(0.7)

    def run(self, code):
        """JavaScript inside this private GNOME Shell, which was started with --unsafe-mode for it."""
        worked, answer = self.call("org.gnome.Shell", "/org/gnome/Shell", "org.gnome.Shell", "Eval", "(s)", (code,))
        if not worked:
            raise RuntimeError(answer)
        return answer

    def keyboard(self):
        """A keyboard for this session, which has no real one; returns press(name of a key, ...)."""
        from gi.repository import Gdk
        self.run("Main.overview.hide(); 1")         # it takes the keys while it is open
        self.wait(lambda: self.run("Main.overview.visible") == "false", 10)
        self.run("""const Clutter = imports.gi.Clutter;
            if (!global.keys) global.keys = Clutter.get_default_backend().get_default_seat().create_virtual_device(
                Clutter.InputDeviceType.KEYBOARD_DEVICE); 1""")

        def press(*keys):
            codes = [Gdk.keyval_from_name(k) for k in keys]
            for state, order in (("PRESSED", codes), ("RELEASED", codes[::-1])):
                for code in order:
                    self.run(f"global.keys.notify_keyval(imports.gi.GLib.get_monotonic_time(), {code}, "
                             f"imports.gi.Clutter.KeyState.{state}); 1")
        return press

    def picture(self, path):
        """The window in front, as the compositor shows it."""
        worked, _ = self.call("org.gnome.Shell.Screenshot", "/org/gnome/Shell/Screenshot", "org.gnome.Shell.Screenshot",
                              "ScreenshotWindow", "(bbbs)", (True, False, False, str(path)))
        if not worked:
            raise RuntimeError("no picture of " + str(path))


def main():
    if available_gib() < NEED_GIB:
        print(f"Not started: less than {NEED_GIB} GiB of memory is available.")
        return 3
    os.makedirs("/tmp/opencode", exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="gsxnested-", dir="/tmp/opencode"))
    for part in ("home/.config", "home/.local/share", "home/.cache", "run", "tmp"):
        (root / part).mkdir(parents=True)
    (root / "run").chmod(0o700)
    env = environment(root)
    env.update({k: v for k, v in os.environ.items() if k.startswith("GSX_")})
    process = subprocess.Popen(["nice", "-n", "10", "dbus-run-session", "--", sys.executable, "-B", *sys.argv[1:]],
                               env=env, start_new_session=True, cwd=str(REPO),
                               stderr=None if os.environ.get("GSX_NOISY") else open(root / "tmp/errors.log", "ab"))
    try:
        code = process.wait(float(os.environ.get("GSX_TIMEOUT", "400")))
        if code and not os.environ.get("GSX_NOISY"):
            print((root / "tmp/errors.log").read_text(errors="replace")[-3000:])
        return code
    except (subprocess.TimeoutExpired, KeyboardInterrupt):
        print("The test took too long and was stopped.")
        return 4
    finally:
        # Everything started in here carries the private runtime folder in its environment; stop only those.
        mark = f"XDG_RUNTIME_DIR={root / 'run'}".encode()
        for sig in (signal.SIGTERM, signal.SIGKILL):
            for p in Path("/proc").iterdir():
                try:
                    if p.name.isdigit() and int(p.name) != os.getpid() and mark in (p / "environ").read_bytes().split(b"\0"):
                        os.kill(int(p.name), sig)
                except OSError:
                    pass
            time.sleep(0.5)
        if os.environ.get("GSX_KEEP"):
            print("kept:", root)
        else:
            shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
