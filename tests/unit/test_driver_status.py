# SPDX-License-Identifier: GPL-2.0-only
"""Which driver has the amp, found out from files; here from made-up ones."""
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))
from gsxcontrol import driver           # noqa: E402

KERNEL = "7.0.0-56-generic"


class Status(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def plug(self, name=None, vendor="1395", product="00a1"):
        device = self.root / "sys/bus/usb/devices/3-1"
        (device / "3-1:1.0").mkdir(parents=True)
        (device / "idVendor").write_text(vendor + "\n")
        (device / "idProduct").write_text(product + "\n")
        if name:
            drivers = self.root / "sys/bus/usb/drivers" / name
            drivers.mkdir(parents=True)
            (device / "3-1:1.0" / "driver").symlink_to(drivers)

    def built(self, text):
        folder = self.root / "var/lib/gsx1200"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{KERNEL}.status").write_text(text)

    def state(self):
        return driver.status(self.root, KERNEL)

    def test_not_connected(self):
        self.assertEqual(self.state().state, driver.UNPLUGGED)
        self.plug("snd-usb-audio", product="00a0")
        self.assertEqual(self.state().state, driver.UNPLUGGED)

    def test_in_use(self):
        self.plug("snd-usb-gsx1200")
        self.built("state=built\nreason=ok\nversion=1.0.0\nsource=7.0.0-56.56\nexact=yes\n")
        now = self.state()
        self.assertEqual((now.state, now.version, now.source, now.outdated),
                         (driver.IN_USE, "1.0.0", "7.0.0-56.56", False))

    def test_built_from_older_source(self):
        self.plug("snd-usb-gsx1200")
        self.built("state=built\nreason=ok\nversion=1.0.0\nsource=7.0.0-56.56\nexact=no\n")
        self.assertTrue(self.state().outdated)

    def test_kernels_own_driver_and_why(self):
        self.plug("snd-usb-audio")
        self.assertEqual(self.state().state, driver.NOT_INSTALLED)
        destination = self.root / f"lib/modules/{KERNEL}/updates/dkms"
        destination.mkdir(parents=True)
        (destination / "snd-usb-gsx1200.ko.zst").touch()
        for text, state in (("state=built\nreason=ok\n", driver.RESTART),
                            ("state=skipped\nreason=no-source\n", driver.NOT_FOR_KERNEL),
                            ("state=skipped\nreason=native\n", driver.NATIVE)):
            self.built(text)
            self.assertEqual(self.state().state, state)
            if state == driver.NOT_FOR_KERNEL:
                self.assertIn(KERNEL, self.state().text)

    def test_built_but_not_installed(self):
        self.plug("snd-usb-audio")
        self.built("state=built\nreason=ok\n")
        self.assertEqual(self.state().state, driver.NOT_FOR_KERNEL)

    def test_volume_refused(self):
        self.plug("snd-usb-gsx1200")
        interface = self.root / "sys/bus/usb/devices/3-1/3-1:1.3"
        interface.mkdir()
        ready = interface / "gsx1200_ready"
        ready.write_text("0\n")
        self.assertEqual(self.state().state, driver.NOT_READY)
        self.assertEqual(self.state().ready_path, ready)
        ready.write_text("1\n")
        self.assertEqual(self.state().state, driver.IN_USE)

    def test_installed_but_never_built_for_this_kernel(self):
        self.plug("snd-usb-audio")
        (self.root / "usr/local/lib/gsx1200").mkdir(parents=True)
        self.assertEqual(self.state().state, driver.NOT_FOR_KERNEL)

    def test_no_driver_at_all(self):
        self.plug()
        self.assertEqual(self.state().state, driver.NO_DRIVER)

    def test_strange_files(self):
        self.plug("snd-usb-audio")
        self.built("\0\xff" * 100000)
        self.assertIn(self.state().state, (driver.NOT_FOR_KERNEL, driver.NOT_INSTALLED))
        self.built("state=skipped\nversion=" + "<b>\u202e" * 5000)
        self.assertLessEqual(len(self.state().version), 200)
        self.assertNotIn("\u202e", self.state().version)
        self.assertEqual(driver.build_result("../../etc/passwd", self.root), {})


if __name__ == "__main__":
    unittest.main()
