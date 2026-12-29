# SPDX-License-Identifier: GPL-2.0-only
"""Rules for the code itself: what the app, the driver and the scripts must never contain."""
import ast
import os
import re
import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
APP = sorted((ROOT / "gsxcontrol").glob("*.py")) + [ROOT / "data" / "gsx-control"]
SCRIPTS = [ROOT / p for p in ("install.sh", "uninstall.sh", "driver/build.sh", "scripts/stage.sh", "scripts/kernel-source.sh",
                                  "tests/run-all.sh", "tests/vm/make-image.sh", "tests/vm/run-debug.sh", "tests/vm/debug-kernel.sh")]


def tracked():
    """What would be committed."""
    out = subprocess.run(["git", "-C", ROOT, "ls-files", "-co", "--exclude-standard", "-z"], capture_output=True, check=True).stdout
    return [ROOT / name.decode() for name in out.split(b"\0") if name]


class App(unittest.TestCase):
    def test_starts_no_program_or_connection_outside_the_sound_api(self):
        allowed = {"__future__", "array", "ctypes", "dataclasses", "gi", "gi.repository", "math", "os", "pathlib", "sys",
                   "unicodedata", "wave", "gsxcontrol.app", None, "model", "speakers", "window", "pulse"}
        for path in APP:
            tree = ast.parse(path.read_text())
            for node in ast.walk(tree):
                names = [a.name for a in node.names] if isinstance(node, ast.Import) else \
                    [node.module] if isinstance(node, ast.ImportFrom) else []
                self.assertLessEqual(set(names), allowed, path.name)
                if isinstance(node, ast.Call):
                    f = node.func
                    name = f.id if isinstance(f, ast.Name) else f.attr if isinstance(f, ast.Attribute) else ""
                    self.assertNotIn(name, ("eval", "exec", "compile", "__import__", "system", "popen", "spawn", "fork",
                                            "execv", "loads", "set_markup", "bus_own_name", "register_object"),
                                     f"{path.name}:{node.lineno}")
            text = path.read_text()
            self.assertNotRegex(text, r"use_markup\s*=\s*True|shell\s*=\s*True|https?://|pkexec|sudo")

    def test_only_reads_files(self):
        for path in APP:
            for node in ast.walk(ast.parse(path.read_text())):
                if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "open":
                    self.assertEqual(node.args[1].value, "rb", f"{path.name}:{node.lineno}")
                if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
                    self.assertNotIn(node.func.attr, ("write_text", "write_bytes", "unlink", "rename", "mkdir"))

    def test_no_regular_timer(self):
        """Timers exist only for recovery when an output or the sound server is missing."""
        found = [(p.name, m) for p in APP for m in re.findall(r"timeout_add\w*\(\w+", p.read_text())]
        self.assertEqual(found, [("pulse.py", "timeout_add_seconds(wait"), ("window.py", "timeout_add_seconds(2"),
                                 ("window.py", "timeout_add_seconds(PATIENCE"), ("window.py", "timeout_add_seconds(2")])

    def test_launcher_is_isolated(self):
        self.assertEqual((ROOT / "data/gsx-control").read_text().splitlines()[0], "#!/usr/bin/python3 -I")


class Driver(unittest.TestCase):
    code = (ROOT / "driver/mixer_gsx1200.c").read_text()

    def test_no_new_door(self):
        self.assertNotRegex(self.code, r"module_param|ioctl|misc_register|debugfs|proc_create|EXPORT_SYMBOL|copy_from_user")
        self.assertEqual(re.findall(r"(DEVICE_ATTR\w*)\(([^)]*)\)", self.code),
                         [("DEVICE_ATTR_RO", "gsx1200_ready"), ("DEVICE_ATTR_RO", "gsx1200_ring_event")])
        self.assertNotRegex(self.code, r"sysfs_(create|add)|__ATTR|sysfs_bin")

    def test_no_timer(self):
        self.assertNotRegex(self.code, r"timer_setup|mod_timer|hrtimer|kthread|schedule_timeout")

    def test_credits(self):
        for path in ("driver/mixer_gsx1200.c", "CREDITS.md"):
            text = (ROOT / path).read_text()
            self.assertIn("Aleksandrov", text)
            self.assertIn("ded62716d8b3", text)


class Scripts(unittest.TestCase):
    def test_syntax(self):
        for path in SCRIPTS:
            subprocess.run(["bash", "-n", path], check=True)
            self.assertTrue(os.access(path, os.X_OK), path)

    def test_shellcheck(self):
        """With the program itself, or in the container of tests/vm/make-image.sh."""
        command, image = ["shellcheck"], "gsx-test-shellcheck"
        if not shutil.which("shellcheck"):
            if not shutil.which("docker") or subprocess.run(["docker", "image", "inspect", image], capture_output=True).returncode:
                self.skipTest("shellcheck is not installed")
            command = ["docker", "run", "--rm", "--network", "none", "--cap-drop", "ALL", "--user", "65534:65534",
                       "-v", "%s:%s:ro" % (ROOT, ROOT), "-w", str(ROOT), image, "shellcheck"]
        r = subprocess.run([*command, "-S", "warning", *SCRIPTS], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_installer_never_touches_the_running_sound(self):
        text = "".join(p.read_text() for p in SCRIPTS[:3])
        text = re.sub(r"^\s*#.*$|^\s*(note|say|problem|good|stop) .*$", "", text, flags=re.M)
        self.assertNotRegex(text, r"systemctl|rmmod|modprobe -r|insmod|udevadm|alsactl|wpctl|pactl|curl|wget|apt|mokutil --import")
        self.assertEqual(re.findall(r"modprobe .*", text), ['modprobe -d "${R:-/}" -S "$1" --show-depends snd-usb-audio | awk \'{print $2}\')'])
        self.assertNotIn("MOK.priv", "".join(re.findall(r"^.*(?:cat|cp|openssl|echo).*$", text, flags=re.M)))

    def test_licence_in_every_file(self):
        for path in tracked():
            if path.parent == ROOT / "licenses":
                continue  # unmodified third-party licence texts, with their own notices
            if "source" in path.parts or path.suffix in (".md", ".png", ".svg", ".desktop", ".patch", ".service", ".conf") or \
                    path.name in ("LICENSE", "VERSION", ".gitignore", "Dockerfile", "PROVENANCE", "SHA256SUMS", "__init__.py"):
                continue
            head = path.read_text().split("\n\n")[0] + path.read_text()[:600]
            self.assertRegex(head, r"SPDX-License-Identifier|Sennheiser/EPOS GSX 1200 Pro", str(path))


class Private(unittest.TestCase):
    def test_nothing_personal_would_be_committed(self):
        user = os.environ.get("USER") or os.path.basename(os.path.expanduser("~"))
        bad = re.compile(r"/home/(?!tester\b)[a-z]\w+|\bA0019\w+|" + (r"\b%s\b" % re.escape(user) if len(user) > 3 else "$^"), re.I)
        mail = re.compile(r"[\w.+-]+@(?!example\.org)[\w-]+\.[a-z]{2,}", re.I)
        for path in tracked():
            if "source" in path.parts or path.parent == ROOT / "licenses":
                continue
            text = path.read_text(errors="replace")
            self.assertEqual(bad.findall(text), [], str(path))
            if path.name not in ("CREDITS.md", "LICENSE", "gsx1200.patch"):
                self.assertEqual(mail.findall(text), [], str(path))


if __name__ == "__main__":
    unittest.main()
