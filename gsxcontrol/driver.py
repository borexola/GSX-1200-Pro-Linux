# SPDX-License-Identifier: GPL-2.0-only
"""Which driver has the amp, and why.  Reads a few small files; needs no rights and starts nothing."""
from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from .model import clean

OURS, STOCK = "snd-usb-gsx1200", "snd-usb-audio"
LIMIT = 4096        # none of these files is longer
GUIDE = "/usr/local/lib/gsx1200/README.md"

# states of the amp
UNPLUGGED, IN_USE, RESTART, NOT_INSTALLED, NOT_FOR_KERNEL, NATIVE, NO_DRIVER, NOT_READY = (
    "unplugged", "in use", "restart", "not installed", "not for this kernel", "native", "no driver", "not ready")


@dataclass(frozen=True)
class Status:
    state: str
    title: str
    text: str
    version: str = ""
    source: str = ""
    outdated: bool = False      # built from sources of another kernel version than the running one
    ready_path: Path | None = None


def _read(path: Path) -> str:
    try:
        with open(path, "rb") as file:
            return file.read(LIMIT).decode("utf-8", "replace").strip()
    except OSError:
        return ""


def _amp(root: Path) -> tuple[Path | None, str]:
    """Is the amp on the USB, and which driver has its first interface?"""
    try:
        devices = sorted((root / "sys/bus/usb/devices").iterdir())
    except OSError:
        return None, ""
    for device in devices:
        if _read(device / "idVendor") == "1395" and _read(device / "idProduct") == "00a1":
            try:
                main = device / f"{device.name}:1.3"
                interface = main if (main / "driver").is_symlink() else device / f"{device.name}:1.0"
                return main, os.path.basename(os.readlink(interface / "driver"))
            except OSError:
                return main, ""
    return None, ""


def build_result(release: str, root: Path = Path("/")) -> dict:
    """What build.sh wrote down for this kernel."""
    result = {}
    if "/" not in release:
        for line in _read(root / "var/lib/gsx1200" / f"{release}.status").splitlines():
            key, _, value = line.partition("=")
            result[clean(key, 20)] = clean(value, 200)
    return result


def status(root: Path = Path("/"), release: str | None = None) -> Status:
    release = release or os.uname().release
    interface, driver = _amp(root)
    built = build_result(release, root)
    about = dict(version=built.get("version", ""), source=built.get("source", ""),
                 outdated=built.get("exact") == "no" and built.get("state") == "built")
    if interface is None:
        return Status(UNPLUGGED, "The amp is not connected", "", **about)
    if driver == OURS:
        ready = interface / "gsx1200_ready"
        ready_path = ready if ready.is_file() else None
        if ready_path and _read(ready_path) == "0":
            return Status(NOT_READY, "The amp is not accepting the volume",
                          "Main sound is paused for safety. It will return when the amp answers. "
                          "If it stays silent, unplug the amp, wait a moment and plug it back in.",
                          ready_path=ready_path, **about)
        return Status(IN_USE, "Driver in use", "The ring, the display and this computer always show the same volume.",
                      ready_path=ready_path, **about)
    if not driver:
        return Status(NO_DRIVER, "No driver has the amp", "Unplug it, wait a moment and plug it in again. "
                      "If that does not help, restart the computer.", **about)
    without = "Sound works, but the ring, the display and this computer can show different volumes."
    modules = root / "lib/modules" / release / "updates/dkms"
    installed = "/" not in release and any((modules / (OURS + ".ko" + suffix)).is_file()
                                           for suffix in ("", ".zst", ".xz", ".gz"))
    if built.get("state") == "built" and installed:
        return Status(RESTART, "Restart the computer to use the driver",
                      "It is installed but is not active yet. " + without, **about)
    if built.get("reason") == "native":
        return Status(NATIVE, "Linux supports the amp directly", "You can remove the separate driver. "
                      f"See “Uninstall” in {GUIDE}.", **about)
    if built or (root / "usr/local/lib/gsx1200").is_dir():
        return Status(NOT_FOR_KERNEL, "The GSX driver is not in use",
                      f"No driver was installed for this system update ({clean(release, 40)}). {without} "
                      f"See “After a system update” in {GUIDE}.", **about)
    return Status(NOT_INSTALLED, "The driver is not installed",
                  f"{without} Open the GSX 1200 Pro Linux Driver README and see “Install”.", **about)
