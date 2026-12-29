# SPDX-License-Identifier: GPL-2.0-only
"""install.sh and uninstall.sh in a folder that plays the computer, with stand-ins for DKMS and the like.

Quick, and it can fail at every single step.  The real thing, with the real DKMS, is tested in the VM.
"""
import hashlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
KERNEL = "7.0.0-56-generic"
PARTS = ("driver", "system", "data", "gsxcontrol", "gnome-extension", "scripts", "install.sh", "uninstall.sh", "LICENSE", "CREDITS.md",
         "README.md", "VERSION")
# One program for all of them; its name says what it plays.  FAIL=<name>[-<word>] makes that step fail.
STAND_IN = r'''#!/bin/bash
me=$(basename "$0")
R=$GSX_TEST_ROOT K=''' + KERNEL + r''' V=$(cat "$GSX_TEST_ROOT/version")
echo "$me $*" >> "$R/calls"
[ "$FAIL" = "$me" ] || [ "$FAIL" = "$me-$1" ] && { [ -z "$SLOW" ] && exit 1; }
[ "$SLOW" = "$me-$1" ] && { : > "$R/reached"; sleep 20; }
built=$R/var/lib/dkms/gsx1200/$V/$K/x86_64/module/snd-usb-gsx1200.ko
case $me in
uname) echo $K ;;
dpkg-query) echo -n 7.0.0-56.56 ;;
modinfo) case $2 in vermagic) echo "$K SMP preempt mod_unload modversions" ;;
	alias) echo "usb:v1395p00A1d*dc*dsc*dp*ic01isc01ip*in*" ;; esac ;;
mokutil)
	[ "$1" = --sb-state ] && echo "SecureBoot enabled" || echo "x is already enrolled"
	sleep 0.05; echo "more"
	[ "$1" = --sb-state ] || exit "${MOK_TEST_STATUS:-0}" ;;
lsinitramfs) echo "$INITRAMFS"; [ -z "$INITRAMFS" ] || seq 100000 ;;   # as long as a real list
make) for a; do case $a in M=*) cp "$R/signed.ko" "${a#M=}/snd-usb-gsx1200.ko" ;; esac; done ;;
modprobe) echo "insmod $R/lib/modules/$K/updates/dkms/snd-usb-gsx1200.ko"
	echo "insmod $R/lib/modules/$K/kernel/sound/usb/snd-usb-audio.ko" ;;
dkms) case $1 in
	add) mkdir -p "$R/var/lib/dkms/gsx1200/$V" ;;
	build) mkdir -p "$(dirname "$built")"; cp "$R/${BUILT:-signed.ko}" "$built" ;;
	install) mkdir -p "$R/lib/modules/$K/updates/dkms"; cp "$built" "$R/lib/modules/$K/updates/dkms/" ;;
	remove) rm -rf "$R/var/lib/dkms/gsx1200/$V" "$R/lib/modules/$K/updates" ;;
	esac ;;
esac
'''


def sign(folder, key, name):
    """A made-up module with a real signature behind it, as kmodsign makes it."""
    module = folder / name
    module.write_bytes(b"\x7fELF made up module " + bytes(range(256)) * 20)
    signature = subprocess.run(
        ["openssl", "cms", "-sign", "-binary", "-noattr", "-nocerts", "-outform", "DER", "-md", "sha512", "-in", str(module),
         "-signer", str(folder / (key + ".pem")), "-inkey", str(folder / (key + ".key"))],
        check=True, capture_output=True).stdout
    with open(module, "ab") as f:
        f.write(signature + bytes((0, 0, 2, 0, 0, 0, 0, 0)) + len(signature).to_bytes(4, "big") +
                b"~Module signature appended~\n")


class Computer(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.template = tempfile.TemporaryDirectory()
        root = Path(cls.template.name)
        for folder in ("bin", "run", "etc/modprobe.d", "etc/udev/rules.d", "usr/src", "usr/local/bin", "usr/local/lib",
                       "usr/local/share", "var/lib/shim-signed/mok", "var/lib/dkms", "boot", "usr/share/keep",
                       f"lib/modules/{KERNEL}/build/include", f"lib/modules/{KERNEL}/kernel/sound/usb"):
            (root / folder).mkdir(parents=True)
        (root / f"boot/vmlinuz-{KERNEL}").touch()
        (root / f"boot/initrd.img-{KERNEL}").touch()
        (root / f"lib/modules/{KERNEL}/kernel/sound/usb/snd-usb-audio.ko").write_text("the kernel's own")
        (root / "usr/share/keep/file").write_text("not ours")
        (root / "etc/udev/rules.d/10-somebody.rules").write_text("not ours either")
        (root / "version").write_text((ROOT / "VERSION").read_text().strip())
        for name in ("uname", "dkms", "make", "modinfo", "modprobe", "mokutil", "lsinitramfs", "dpkg-query", "kmodsign"):
            tool = root / "bin" / name
            tool.write_text(STAND_IN)
            tool.chmod(0o755)
        for key in ("mok", "other"):
            subprocess.run(["openssl", "req", "-new", "-x509", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={key}/",
                            "-keyout", str(root / (key + ".key")), "-out", str(root / (key + ".pem"))],
                           check=True, capture_output=True)
        mok = root / "var/lib/shim-signed/mok"
        subprocess.run(["openssl", "x509", "-in", str(root / "mok.pem"), "-outform", "DER", "-out", str(mok / "MOK.der")], check=True)
        shutil.copy(root / "mok.key", mok / "MOK.priv")
        sign(root, "mok", "signed.ko")
        sign(root, "other", "foreign.ko")
        (root / "unsigned.ko").write_bytes(b"no signature here" * 100)

    @classmethod
    def tearDownClass(cls):
        cls.template.cleanup()

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name) / "root"
        shutil.copytree(self.template.name, self.root)
        self.here = Path(folder.name) / "a copy, with spaces & 'quotes'"
        self.here.mkdir()
        for part in PARTS:
            src = ROOT / part
            (shutil.copytree if src.is_dir() else shutil.copy2)(src, self.here / part)

    def environment(self, **more):
        return dict(PATH="/usr/bin:/bin", GSX_TEST_ROOT=str(self.root), HOME="/nonexistent", FAIL="", SLOW="", INITRAMFS="",
                    BUILT="", GSX_MODULES=str(self.root / "lib/modules"), GSX_USRSRC=str(self.root / "usr/src")) | more

    def run_it(self, *command, **more):
        return subprocess.run(["bash", *map(str, command)], env=self.environment(**more), text=True, cwd="/",
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)

    def install(self, **more):
        return self.run_it(self.here / "install.sh", "apply", **more)

    def uninstall(self, *arguments, **more):
        return self.run_it(self.root / "usr/local/lib/gsx1200/uninstall.sh", *(arguments or ("apply",)), **more)

    def tree(self):
        """Everything there is: name, mode, contents."""
        found = {}
        for folder, folders, files in os.walk(self.root):
            for name in folders + files:
                path = Path(folder) / name
                key = str(path.relative_to(self.root))
                if key.split("/")[0] in ("calls", "reached", "run"):
                    continue
                mode = oct(path.lstat().st_mode)
                found[key] = (mode, os.readlink(path) if path.is_symlink() else
                              hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else "")
        return found

    def calls(self):
        path = self.root / "calls"
        return path.read_text() if path.exists() else ""


class Install(Computer):
    def test_check_changes_nothing(self):
        before = self.tree()
        r = self.run_it(self.here / "install.sh")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertIn("nothing was changed", r.stdout)
        self.assertEqual(self.tree(), before)
        self.assertNotIn("dkms", self.calls())
        self.assertNotIn("PROBLEM", r.stdout)

    def test_there_and_back(self):
        before = self.tree()
        r = self.install()
        self.assertEqual(r.returncode, 0, r.stdout)
        now = self.tree()
        self.assertEqual({p: v for p, v in before.items() if now.get(p) != v}, {})      # nothing was changed
        self.assertIn(f"lib/modules/{KERNEL}/updates/dkms/snd-usb-gsx1200.ko", now)
        for path, (mode, _) in now.items():
            if path not in before and not int(mode, 8) & 0o170000 == 0o120000:
                self.assertFalse(int(mode, 8) & 0o022, path + " can be changed by others")
        self.assertNotIn("MOK.priv", r.stdout)
        again = self.install()
        self.assertEqual(again.returncode, 0, again.stdout)
        # A reinstall acquires new unique staging names in the two journals.
        journals = {"var/lib/gsx1200/installed", "var/lib/gsx1200/installed.recovery"}
        self.assertEqual({p: v for p, v in self.tree().items() if p not in journals},
                         {p: v for p, v in now.items() if p not in journals})
        now = self.tree()
        self.assertIn("nothing was changed", self.uninstall("").stdout + self.run_it(
            self.root / "usr/local/lib/gsx1200/uninstall.sh").stdout)
        self.assertEqual(self.tree(), now)
        r = self.uninstall()
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.tree(), before)

    def test_every_step_can_fail(self):
        """Whatever fails, the computer is as it was before."""
        before = self.tree()
        for step in ("make", "dkms-add", "dkms-build", "dkms-install", "modprobe", "modinfo"):
            with self.subTest(step):
                r = self.install(FAIL=step)
                self.assertNotEqual(r.returncode, 0, r.stdout)
                self.assertEqual(self.tree(), before)
        for module, words in (("unsigned.ko", "not signed"), ("foreign.ko", "does not belong")):
            with self.subTest(module):
                r = self.install(BUILT=module)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn(words, r.stdout)
                self.assertEqual(self.tree(), before)

    def test_update_that_does_not_build_keeps_the_old_one(self):
        self.assertEqual(self.install().returncode, 0)
        now = self.tree()
        r = self.install(FAIL="make")
        self.assertIn("Nothing was changed", r.stdout)
        self.assertEqual(self.tree(), now)

    def test_interrupted(self):
        before = self.tree()
        for step in ("dkms-add", "dkms-build", "dkms-install"):
            with self.subTest(step):
                (self.root / "reached").unlink(missing_ok=True)
                p = subprocess.Popen(["bash", str(self.here / "install.sh"), "apply"], env=self.environment(SLOW=step), cwd="/",
                                     stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
                end = time.monotonic() + 40
                while not (self.root / "reached").exists() and time.monotonic() < end:
                    time.sleep(0.05)
                os.killpg(p.pid, signal.SIGINT)
                time.sleep(0.2)
                os.killpg(p.pid, signal.SIGTERM)
                p.communicate(timeout=40)
                self.assertNotEqual(p.returncode, 0)
                self.assertEqual(self.tree(), before)

    def test_interrupted_uninstall_can_be_repeated(self):
        before = self.tree()
        self.assertEqual(self.install().returncode, 0)
        script = self.root / "usr/local/lib/gsx1200/uninstall.sh"
        kept = script.read_bytes()
        p = subprocess.Popen(["bash", str(script), "apply"], env=self.environment(SLOW="dkms-remove"), cwd="/",
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, start_new_session=True)
        end = time.monotonic() + 40
        while not (self.root / "reached").exists() and time.monotonic() < end:
            time.sleep(0.05)
        os.killpg(p.pid, signal.SIGINT)
        p.communicate(timeout=40)
        again = self.here / "uninstall.sh"          # the installed one is gone by then, this one is the same
        self.assertEqual(again.read_bytes(), kept)
        r = self.run_it(again, "apply")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertEqual(self.tree(), before)

    def test_only_one_at_a_time(self):
        lock = self.root / "run/gsx1200-install.lock"
        holder = subprocess.Popen(["flock", str(lock), "sleep", "5"])
        self.addCleanup(lambda: (holder.kill(), holder.wait()))
        time.sleep(0.3)
        self.assertIn("another installation is running", self.install().stdout)

    def test_files_that_were_there(self):
        mine = self.root / "etc/modprobe.d/gsx1200.conf"
        mine.write_text("# mine\n")
        self.assertIn("a copy is kept", self.run_it(self.here / "install.sh").stdout)
        self.assertEqual(self.install().returncode, 0)
        self.assertIn("softdep", mine.read_text())
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual(mine.read_text(), "# mine\n")

    def test_links_are_refused(self):
        outside = self.root / "somebody"
        outside.mkdir()
        (self.root / "etc/wireplumber").symlink_to(outside)
        before = self.tree()
        r = self.install()
        self.assertIn("is a symbolic link", r.stdout)
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.tree(), before)

    def test_link_in_the_source(self):
        (self.here / "driver" / "extra.c").symlink_to("/etc/hostname")
        before = self.tree()
        self.assertIn("links or special files", self.install().stdout)
        self.assertEqual(self.tree(), before)

    def test_uninstalling_never_follows_the_list_elsewhere(self):
        self.assertEqual(self.install().returncode, 0)
        listing = self.root / "var/lib/gsx1200/installed"
        good = listing.read_text()
        for line in ("file 0 /usr/share/keep/file", "file 0 /etc/udev/rules.d/../../../usr/share/keep/file",
                     "dir /usr/share", "dkms other 1.0.0", "backup ../../x /etc/modprobe.d/gsx1200.conf", "nonsense"):
            with self.subTest(line):
                listing.write_text(good + line + "\n")
                self.assertIn("unexpected entry", self.uninstall().stdout)
                self.assertEqual((self.root / "usr/share/keep/file").read_text(), "not ours")
        listing.write_text(good)
        self.assertEqual(self.uninstall().returncode, 0)

    def test_no_key(self):
        (self.root / "var/lib/shim-signed/mok/MOK.priv").unlink()
        before = self.tree()
        self.assertIn("no key to sign", self.install().stdout)
        self.assertEqual(self.tree(), before)

    def test_module_in_the_initramfs(self):
        r = self.run_it(self.here / "install.sh", INITRAMFS="usr/lib/modules/x/kernel/sound/usb/snd-usb-audio.ko")
        self.assertIn("update-initramfs -u", r.stdout)

    def test_a_program_that_goes_on_talking(self):
        """The answer counts although mokutil says more after it."""
        r = self.run_it(self.here / "install.sh")
        self.assertIn("Secure Boot is on, and the computer trusts the key", r.stdout)

    def test_wrong_word(self):
        before = self.tree()
        self.assertEqual(self.run_it(self.here / "install.sh", "aply").returncode, 2)
        self.assertEqual(self.run_it(self.here / "uninstall.sh", "aply").returncode, 2)
        self.assertEqual(self.tree(), before)

    def test_mokutil_reports_enrolled_with_exit_one(self):
        result = self.run_it(self.here / "install.sh", MOK_TEST_STATUS="1")
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("Secure Boot is on, and the computer trusts the key", result.stdout)

    def test_extra_modules_directory(self):
        (self.root / "lib/modules/kernel").mkdir()
        checked = self.run_it(self.here / "install.sh")
        self.assertEqual(checked.returncode, 0, checked.stdout)
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout)

    def test_missing_backup_does_not_block_uninstall(self):
        target = self.root / "etc/modprobe.d/gsx1200.conf"
        target.write_text("# previous settings\n")
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout)
        backup, = (self.root / "var/lib/gsx1200/backup").rglob("gsx1200.conf")
        backup.unlink()
        result = self.uninstall()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("backup is missing", result.stdout)
        self.assertFalse(target.exists())
        self.assertFalse((self.root / "var/lib/dkms/gsx1200").exists())

    def test_empty_manifest_does_not_claim_removal(self):
        result = self.install()
        self.assertEqual(result.returncode, 0, result.stdout)
        manifest = self.root / "var/lib/gsx1200/installed"
        manifest.write_text("")
        manifest.with_name("installed.recovery").unlink(missing_ok=True)
        result = self.uninstall()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("installation list", result.stdout)
        self.assertNotIn("Removed.", result.stdout)

    def test_empty_manifest_recovers_without_backup_files(self):
        before = self.tree()
        installed = self.install()
        self.assertEqual(installed.returncode, 0, installed.stdout)
        (self.root / "var/lib/gsx1200/installed").write_text("")
        result = self.uninstall()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertIn("using the recovery installation list", result.stdout)
        self.assertEqual(self.tree(), before)

    def test_preexisting_staging_file_is_never_removed(self):
        foreign = self.root / "etc/modprobe.d/.gsx1200.installing"
        foreign.write_bytes(b"unrelated file, keep byte for byte\n")
        before = self.tree()
        result = self.install(FAIL="dkms-build")
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.tree(), before)

    def test_legacy_preacquisition_journal_does_not_own_the_old_temp(self):
        foreign = self.root / "etc/modprobe.d/.gsx1200.installing"
        foreign.write_bytes(b"unrelated pre-existing file\n")
        self.assertEqual(self.install().returncode, 0)
        state = self.root / "var/lib/gsx1200"
        for name in ("installed", "installed.recovery"):
            with (state / name).open("a") as journal:
                journal.write("temp /etc/modprobe.d/.gsx1200.installing /etc/modprobe.d/gsx1200.conf\n")
        result = self.uninstall()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(foreign.read_bytes(), b"unrelated pre-existing file\n")
        self.assertIn("ownership unproven", result.stdout)

    def test_nonempty_truncated_manifest_uses_complete_recovery(self):
        before = self.tree()
        self.assertEqual(self.install().returncode, 0)
        manifest = self.root / "var/lib/gsx1200/installed"
        manifest.write_text(manifest.read_text().splitlines()[0] + "\n")
        result = self.uninstall()
        self.assertEqual(result.returncode, 0, result.stdout)
        self.assertEqual(self.tree(), before)

    def test_conflicting_manifests_are_preserved_without_changes(self):
        self.assertEqual(self.install().returncode, 0)
        recovery = self.root / "var/lib/gsx1200/installed.recovery"
        recovery.write_text(recovery.read_text().replace("dkms gsx1200 1.0.0", "dkms gsx1200 2.0.0"))
        before = self.tree()
        result = self.uninstall()
        self.assertNotEqual(result.returncode, 0, result.stdout)
        self.assertIn("conflict", result.stdout)
        self.assertEqual(self.tree(), before)


class PersonalFiles(Computer):
    """Files in the person's own ~/.config are only ever looked at."""

    def test_what_it_says(self):
        config = self.root / "home/.config"
        profiles = config / "alsa-card-profile/mixer/profile-sets"
        rules = config / "wireplumber/wireplumber.conf.d"
        profiles.mkdir(parents=True)
        rules.mkdir(parents=True)
        (profiles / "sennheiser-gsx.conf").write_text("[General]\n")
        (rules / "51-gsx1200-channel-fix.conf").write_text("# audio.position\n")
        before = {p: v for p, v in self.tree().items() if p.startswith("home")}
        r = self.run_it(self.here / "install.sh")
        self.assertEqual(r.returncode, 0, r.stdout)
        self.assertRegex(r.stdout, r"note .*sennheiser-gsx\.conf")
        self.assertRegex(r.stdout, r"note .*51-gsx1200-channel-fix\.conf")
        self.assertEqual(self.install().returncode, 0)
        self.assertEqual(self.uninstall().returncode, 0)
        self.assertEqual({p: v for p, v in self.tree().items() if p.startswith("home")}, before)
        (profiles / "gsx1200-pro.conf").write_text("[General]\n")
        r = self.run_it(self.here / "install.sh")
        self.assertIn("PROBLEM", r.stdout)
        self.assertIn("hides", r.stdout)


if __name__ == "__main__":
    unittest.main()
