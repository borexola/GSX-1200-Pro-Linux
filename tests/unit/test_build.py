# SPDX-License-Identifier: GPL-2.0-only
"""driver/build.sh: when it builds, and when it steps back and leaves the amp to the kernel's own driver."""
import os
import random
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUILD_KERNEL = os.environ.get("GSX_BUILD_KERNEL", os.uname().release)
HEADERS = Path("/lib/modules") / BUILD_KERNEL / "build"


class Build(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.stage = self.root / "stage"
        subprocess.run([ROOT / "scripts/stage.sh", self.stage], check=True)
        self.tools = self.root / "bin"
        self.tools.mkdir()
        self.tool("make", 'for a; do case $a in M=*) echo "$*" > "${a#M=}/snd-usb-gsx1200.ko" ;; esac; done')
        self.tool("modinfo", 'case $2 in vermagic) echo "${3##*/}" > /dev/null; echo "MAGIC";; '
                             'alias) echo "usb:v1395p00A1d*dc*dsc*dp*ic01isc01ip*in*";; esac')
        self.tool("dpkg-query", 'case ${@: -1} in linux-headers-*) echo -n 7.0.0-60.60 ;; *) exit 1 ;; esac')

    def tool(self, name, body):
        path = self.tools / name
        path.write_text("#!/bin/bash\n" + body + "\n")
        path.chmod(0o755)

    def kernel(self, name, module=b"nothing special"):
        folder = self.root / "modules" / name
        (folder / "build/include").mkdir(parents=True)
        (folder / "kernel/sound/usb").mkdir(parents=True)
        (folder / "kernel/sound/usb/snd-usb-audio.ko").write_bytes(module)

    def build(self, kernel, tools=True):
        env = dict(PATH=(str(self.tools) + ":" if tools else "") + "/usr/bin:/bin", GSX_MODULES=str(self.root / "modules"),
                   GSX_USRSRC=str(self.root / "src"))
        r = subprocess.run([self.stage / "build.sh", kernel, self.root / "state"], env=env, capture_output=True, text=True)
        path = self.root / "state" / (kernel + ".status")
        found = dict(line.split("=", 1) for line in path.read_text().splitlines()) if path.exists() else {}
        return r.returncode, found, r.stdout + r.stderr

    def skipped(self, kernel, reason):
        code, status, out = self.build(kernel)
        self.assertEqual((code, status.get("state"), status.get("reason")), (77, "skipped", reason), out)

    def test_built(self):
        self.kernel("7.0.0-60-generic")
        code, status, out = self.build("7.0.0-60-generic")
        self.assertEqual((code, status["state"], status["exact"], status["source"]), (0, "built", "no", "7.0.0-56.56"), out)

    def test_exact_source(self):
        self.tool("dpkg-query", "echo -n 7.0.0-56.56")
        self.kernel("7.0.0-56-generic")
        self.assertEqual(self.build("7.0.0-56-generic")[1]["exact"], "yes")

    def test_unknown_kernel(self):
        self.kernel("7.4.0-3-generic")
        self.skipped("7.4.0-3-generic", "no-source")

    def test_no_headers(self):
        self.skipped("7.0.0-60-generic", "no-headers")

    def test_kernel_that_knows_the_amp(self):
        self.kernel("7.0.0-60-generic", b"..gsx1000-ring\0...\xa1\x00\x95\x13..")
        self.skipped("7.0.0-60-generic", "native")

    def test_real_size_kernel_module_that_knows_the_amp(self):
        """As large as a real one and compressed as Ubuntu does it: more than fits into a pipe at once."""
        self.kernel("7.0.0-60-generic")
        module = self.root / "modules/7.0.0-60-generic/kernel/sound/usb/snd-usb-audio.ko"
        noise = random.Random(1200).randbytes(2 << 20)
        module.write_bytes(b"snd-usb-gsx1000-ring\0 \xa1\x00\x95\x13" + noise)
        subprocess.run(["zstd", "-q", "--rm", module], check=True)
        self.assertGreater(module.with_name("snd-usb-audio.ko.zst").stat().st_size, 1 << 20)
        self.skipped("7.0.0-60-generic", "native")

    def test_kernel_that_knows_only_the_gsx_1000(self):
        self.kernel("7.0.0-60-generic", b"..gsx1000-ring\0...\xa0\x00\x95\x13..")
        self.assertEqual(self.build("7.0.0-60-generic")[0], 0)

    def test_damaged_source(self):
        with open(self.stage / "source/7.0.0/mixer.c", "a") as f:
            f.write("/* oops */\n")
        self.kernel("7.0.0-60-generic")
        self.skipped("7.0.0-60-generic", "damaged")

    def test_patch_does_not_fit(self):
        patch = self.stage / "gsx1200.patch"
        patch.write_text(patch.read_text().replace(" MODULE_AUTHOR", " SOMETHING_ELSE").replace("usb_audio_ids", "other_ids"))
        self.kernel("7.0.0-60-generic")
        self.skipped("7.0.0-60-generic", "patch")

    def test_does_not_compile(self):
        self.tool("make", "echo error; exit 2")
        self.kernel("7.0.0-60-generic")
        self.skipped("7.0.0-60-generic", "compile")

    def test_module_that_wants_too_much(self):
        self.tool("modinfo", 'case $2 in vermagic) echo MAGIC;; alias) echo "usb:v*p*d*dc*dsc*dp*ic01isc01ip*in*";; esac')
        self.kernel("7.0.0-60-generic")
        self.skipped("7.0.0-60-generic", "alias")

    def test_module_for_another_kernel(self):
        self.tool("modinfo", 'case $2 in vermagic) case $3 in *gsx1200*) echo ONE;; *) echo TWO;; esac;; alias) echo x;; esac')
        self.kernel("7.0.0-60-generic")
        self.skipped("7.0.0-60-generic", "vermagic")

    @unittest.skipUnless(os.environ.get("GSX_BUILD_KERNEL") or
                         ((HEADERS / "include").is_dir() and BUILD_KERNEL.startswith("7.0.0-")),
                         "needs the headers of a 7.0.0 kernel")
    def test_really_compiled_without_any_warning(self):
        """Build against installed headers without loading the module."""
        self.assertTrue((HEADERS / "include").is_dir(), f"Missing headers: {HEADERS}")
        shutil.rmtree(self.stage / "work", ignore_errors=True)
        r = subprocess.run([self.stage / "build.sh", BUILD_KERNEL, self.root / "state"], capture_output=True, text=True,
                           env=dict(PATH="/usr/bin:/bin:/usr/sbin:/sbin"))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        log = (self.stage / "build.log").read_text()
        self.assertNotRegex(re.sub(r"warning: (the compiler|pahole version) differs", "", log), r"(?i)warning:|offset|fuzz")
        module = self.stage / "work/snd-usb-gsx1200.ko"
        info = subprocess.run(["/usr/sbin/modinfo", module], capture_output=True, text=True).stdout
        self.assertEqual([line.split()[1] for line in info.splitlines() if line.startswith("alias:")],
                         ["usb:v1395p00A1d*dc*dsc*dp*ic01isc01ip*in*"])
        # nothing that snd-usb-audio exports is exported a second time
        self.assertNotIn("__ksymtab_", subprocess.run(["nm", module], capture_output=True, text=True).stdout)


if __name__ == "__main__":
    unittest.main()
