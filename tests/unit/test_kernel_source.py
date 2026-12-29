# SPDX-License-Identifier: GPL-2.0-only
"""scripts/kernel-source.sh with a small made-up linux-source package; no network."""
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUNDLE = ROOT / "driver" / "source" / "7.0.0"


class Source(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.tree = self.root / "linux-source-7.0.0/sound/usb"
        shutil.copytree(BUNDLE, self.tree, ignore=shutil.ignore_patterns("PROVENANCE", "SHA256SUMS"))
        (self.tree / "midi.c").write_text("/* belongs to snd-usbmidi-lib */\n")
        (self.tree / "line6").mkdir()
        (self.tree / "line6/driver.c").write_text("/* another driver */\n")
        self.bundle = self.root / "bundle"
        shutil.copytree(BUNDLE, self.bundle / "7.0.0")
        self.tools = self.root / "bin"
        self.tools.mkdir()
        self.tool("dpkg-query", 'case ${@: -1} in linux-headers-*) echo -n 7.0.0-60.60 ;; *) exit 1 ;; esac')

    def tool(self, name, body):
        path = self.tools / name
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)

    def pack(self):
        """apt-get download, but from here."""
        package = self.root / "package"
        place = package / "usr/src/linux-source-7.0.0"
        place.mkdir(parents=True)
        with tarfile.open(place / "linux-source-7.0.0.tar.bz2", "w:bz2") as t:
            t.add(self.root / "linux-source-7.0.0", "linux-source-7.0.0")
        (package / "DEBIAN").mkdir()
        (package / "DEBIAN/control").write_text("Package: linux-source-7.0.0\nVersion: 7.0.0-60.60\nArchitecture: all\n"
                                                "Maintainer: nobody <nobody@example.org>\nDescription: made up\n")
        (package / "DEBIAN/postinst").write_text("#!/bin/sh\ntouch /tmp/never\n")
        (package / "DEBIAN/postinst").chmod(0o755)
        subprocess.run(["dpkg-deb", "-Znone", "-b", package, self.root / "made.deb"], check=True, capture_output=True)
        self.tool("apt-get", f'[ "$*" = "-qq download linux-source-7.0.0=7.0.0-60.60" ] && cp {self.root}/made.deb '
                             './linux-source-7.0.0_7.0.0-60.60_all.deb')

    def run_it(self, action="check", release="7.0.0-60-generic", **more):
        env = dict(PATH=f"{self.tools}:/usr/bin:/bin:/usr/sbin", GSX_USRSRC=str(self.root / "none"),
                   GSX_BUNDLE=str(self.bundle)) | more
        r = subprocess.run([ROOT / "scripts/kernel-source.sh", action, release], env=env, capture_output=True, text=True)
        return r.returncode, r.stdout + r.stderr

    def files(self):
        return {p.name: p.read_bytes() for p in (self.bundle / "7.0.0").iterdir()}

    def test_same(self):
        self.pack()
        code, out = self.run_it()
        self.assertEqual(code, 0, out)
        self.assertIn("The bundled copy fits this kernel", out)

    def test_newer_source_is_noticed_and_nothing_changed(self):
        with open(self.tree / "mixer.c", "a") as f:
            f.write("/* a fix */\n")
        self.pack()
        before = self.files()
        code, out = self.run_it()
        self.assertEqual(code, 1, out)
        self.assertIn("mixer.c", out)
        self.assertIn("still fits", out)
        self.assertEqual(self.files(), before)

    def test_change_does_not_fit_any_more(self):
        path = self.tree / "mixer_quirks.c"
        path.write_text(path.read_text().replace("snd_us16x08_controls_create", "snd_renamed"))
        path = self.tree / "card.c"
        path.write_text(path.read_text().replace("usb_audio_ids", "renamed_ids"))
        self.pack()
        before = self.files()
        code, out = self.run_it()
        self.assertEqual(code, 1, out)
        self.assertIn("does NOT fit", out)
        code, out = self.run_it("refresh")
        self.assertEqual(code, 2, out)
        self.assertEqual(self.files(), before)

    def test_refresh(self):
        """Renewed, and the test build is made from the renewed files."""
        with open(self.tree / "mixer.c", "a") as f:
            f.write("/* a fix */\n")
        self.pack()
        copy = self.root / "repository"
        shutil.copytree(ROOT, copy, ignore=shutil.ignore_patterns("build", "third-party", ".git", "__pycache__"))
        (copy / "driver/build.sh").write_text('#!/bin/bash\nhere=$(dirname "$0")\ntail -n 1 "$here/source/7.0.0/mixer.c"\n')
        env = dict(PATH=f"{self.tools}:/usr/bin:/bin:/usr/sbin", GSX_USRSRC=str(self.root / "none"))
        r = subprocess.run([copy / "scripts/kernel-source.sh", "refresh", "7.0.0-60-generic"], env=env, capture_output=True,
                           text=True)
        out = r.stdout + r.stderr
        self.assertEqual(r.returncode, 0, out)
        self.assertIn("/* a fix */", out)
        new = copy / "driver/source/7.0.0"
        self.assertIn("version=7.0.0-60.60", (new / "PROVENANCE").read_text())
        self.assertIn("deb-sha256=", (new / "PROVENANCE").read_text())
        subprocess.run(["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=new, check=True)
        self.assertFalse((new / "midi.c").exists() or (new / "line6").exists())
        self.assertFalse(Path("/tmp/never").exists())

    def test_link_in_the_package(self):
        (self.tree / "evil.c").symlink_to("/etc/passwd")
        self.pack()
        code, out = self.run_it()
        self.assertEqual(code, 2, out)
        self.assertIn("links", out)

    def test_no_network_and_odd_names(self):
        self.tool("apt-get", "exit 100")
        self.assertEqual(self.run_it()[0], 2)
        for release in ("../../etc", "7.0.0", "7.0.0-1;id", "-x"):
            self.assertEqual(self.run_it(release=release)[0], 2)


class Bundle(unittest.TestCase):
    def test_the_bundled_files_are_unchanged(self):
        subprocess.run(["sha256sum", "--quiet", "-c", "SHA256SUMS"], cwd=BUNDLE, check=True)
        listed = {line.split()[1] for line in (BUNDLE / "SHA256SUMS").read_text().splitlines()}
        self.assertEqual({p.name for p in BUNDLE.iterdir()} - {"PROVENANCE", "SHA256SUMS"}, listed)


if __name__ == "__main__":
    unittest.main()
