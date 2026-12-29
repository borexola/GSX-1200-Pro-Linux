# SPDX-License-Identifier: GPL-2.0-only
"""Starts the test VM and runs commands in it.  No root, no network, no host devices."""
import ctypes
import fcntl
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
IMAGES = os.path.join(ROOT, "build", "vm")
KREL = "7.0.0-56-generic"
NEED_GIB = 12
# anything a kernel prints when something went wrong inside it
TROUBLE = re.compile(r"WARNING:|BUG:|Oops|general protection|KASAN|UBSAN|possible (circular|recursive) locking|"
                     r"inconsistent lock|suspicious RCU|refcount_t|hung task|blocked for more than|"
                     r"sleeping function called|Call Trace:|Kernel panic|slab-use-after-free|suspected memory leak")


def available_gib():
    with open("/proc/meminfo") as f:
        for line in f:
            if line.startswith("MemAvailable"):
                return int(line.split()[1]) / 1048576
    return 0


class Result:
    def __init__(self, rc, out):
        self.rc, self.out = rc, out


class VM:
    def __init__(self, gsx_socket=None, kernel=None, disk="base.qcow2", append="", memory=3072, other_audio=True,
                 snapshot_of=None):
        if available_gib() < NEED_GIB:
            raise RuntimeError("less than %d GiB of memory available, not starting a VM" % NEED_GIB)
        # sockets need short paths; the disk goes to the real disk, not to the RAM disk
        self.run_dir = tempfile.mkdtemp(prefix="gsxvm-", dir="/tmp/opencode")
        os.makedirs(os.path.join(ROOT, "build", "run"), exist_ok=True)
        self.disk = tempfile.mktemp(prefix="disk-", suffix=".qcow2", dir=os.path.join(ROOT, "build", "run"))
        base = snapshot_of or os.path.join(IMAGES, disk)
        subprocess.run(["qemu-img", "create", "-q", "-f", "qcow2", "-b", base, "-F", "qcow2", self.disk], check=True)
        self.logs = tempfile.mkdtemp(prefix="vm-logs-", dir=os.path.join(ROOT, "build", "run"))
        self.console = os.path.join(self.logs, "console.log")
        self.gsx_socket, self.append = gsx_socket, append
        self.kernel = kernel or os.path.join(IMAGES, "vmlinuz")
        self.memory, self.other_audio = memory, other_audio
        self.proc = None
        self.vm_lock = None

    def start(self, timeout=90):
        if available_gib() < NEED_GIB:
            raise RuntimeError("less than %d GiB of memory available, not starting a VM" % NEED_GIB)
        self.vm_lock = open("/tmp/opencode/gsx-test-vm.lock", "a")
        try:
            fcntl.flock(self.vm_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as err:
            self.vm_lock.close()
            self.vm_lock = None
            raise RuntimeError("another GSX test VM is running") from err
        d = self.run_dir
        args = ["nice", "-n", "19", "ionice", "-c3", "qemu-system-x86_64", "-machine", "q35,accel=kvm", "-cpu", "host", "-smp", "4",
                "-m", str(self.memory), "-display", "none", "-nic", "none", "-no-user-config",
                "-global", "ICH9-LPC.disable_s3=0",
                "-kernel", self.kernel,
                "-append", "root=/dev/vda rw console=ttyS0 panic=-1 no_console_suspend " + self.append,
                "-no-reboot" if "noreboot" in self.append else "-nodefaults",
                "-drive", "file=%s,if=virtio,format=qcow2,cache=unsafe" % self.disk,
                "-serial", "file:" + self.console,
                "-qmp", "unix:%s/qmp,server=on,wait=off" % d,
                "-device", "virtio-serial-pci",
                "-chardev", "socket,id=agent,path=%s/agent,server=on,wait=off" % d,
                "-device", "virtserialport,chardev=agent,name=gsx.test",
                "-device", "qemu-xhci,id=xhci,p2=8,p3=8"]
        if self.gsx_socket:
            args += ["-chardev", "socket,id=gsx,path=" + self.gsx_socket,
                     "-device", "usb-redir,chardev=gsx,id=gsx,bus=xhci.0,port=1,debug=2"]
        if self.other_audio:
            args += ["-audiodev", "none,id=nul", "-device", "usb-audio,audiodev=nul,bus=xhci.0,port=2,id=other"]
        self.log = open(os.path.join(self.logs, "qemu.log"), "w")

        def die_with_parent():
            ctypes.CDLL(None).prctl(1, signal.SIGKILL)
        self.proc = subprocess.Popen(args, stdout=self.log, stderr=self.log, preexec_fn=die_with_parent)
        self.answers, self.cond, self.next_id = {}, threading.Condition(), 0
        self._attach_agent(timeout)
        self.qmp_sock = self._dial("qmp", 10)
        self.qmp_file = self.qmp_sock.makefile("rw")
        self.qmp_file.readline()
        self.qmp("qmp_capabilities")
        return self

    def _dial(self, name, timeout):
        end = time.monotonic() + timeout
        while True:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            try:
                s.connect(os.path.join(self.run_dir, name))
                return s
            except OSError:
                s.close()
                if self.proc.poll() is not None or time.monotonic() > end:
                    raise RuntimeError("QEMU did not start:\n" + open(self.log.name).read())
                time.sleep(0.05)

    def _attach_agent(self, timeout):
        self.agent = self._dial("agent", 10)
        self.hello = threading.Event()
        threading.Thread(target=self._reader, args=(self.agent,), daemon=True).start()
        if not self.hello.wait(timeout):
            raise RuntimeError("the VM did not come up:\n" + self.console_text()[-3000:])

    def _reader(self, sock):
        buf = b""
        while True:
            try:
                chunk = sock.recv(1 << 16)
            except OSError:
                return
            if not chunk:
                return
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "hello" in msg:
                    self.hello.set()
                    continue
                with self.cond:
                    self.answers[msg["id"]] = msg
                    self.cond.notify_all()

    def begin(self, cmd, user=None, timeout=60):
        self.next_id += 1
        job = {"id": self.next_id, "cmd": cmd, "user": user, "timeout": timeout}
        self.agent.sendall(json.dumps(job).encode() + b"\n")
        return self.next_id, timeout, cmd

    def end(self, job):
        ident, timeout, cmd = job
        with self.cond:
            if not self.cond.wait_for(lambda: ident in self.answers, timeout + 15):
                raise RuntimeError("no answer from the VM for: %s\n%s" % (cmd, self.console_text()[-2500:]))
            m = self.answers.pop(ident)
        return Result(m["rc"], m["out"])

    def answered(self, job):
        with self.cond:
            return job[0] in self.answers

    def run(self, cmd, user=None, timeout=60, check=True):
        r = self.end(self.begin(cmd, user, timeout))
        if check and r.rc:
            raise RuntimeError("in the VM: %s\nexit %d\n%s" % (cmd, r.rc, r.out))
        return r

    def later(self, cmd):
        """For poweroff and reboot: the answer must be out before they start."""
        self.run("setsid sh -c 'sleep 0.3; %s' < /dev/null > /dev/null 2>&1 &" % cmd)

    def out(self, cmd, **kw):
        return self.run(cmd, **kw).out.strip()

    def put(self, src, dst):
        """Copy a file or directory into the VM."""
        import base64
        import io
        import tarfile
        raw = io.BytesIO()
        with tarfile.open(fileobj=raw, mode="w:gz") as t:
            t.add(src, arcname=".")
        data = base64.b64encode(raw.getvalue()).decode()
        self.run("rm -f /tmp/put.b64")
        for i in range(0, len(data), 90000):
            self.run("printf %s '" + data[i:i + 90000] + "' >> /tmp/put.b64")
        if os.path.isdir(src):
            self.run("mkdir -p '%s' && base64 -d /tmp/put.b64 | tar -C '%s' --no-same-owner -xzf -" % (dst, dst))
        else:
            self.run("mkdir -p '%s' && base64 -d /tmp/put.b64 | tar --no-same-owner -xzOf - > '%s'" %
                     (os.path.dirname(dst), dst))

    def get(self, path):
        import base64
        return base64.b64decode(self.out("base64 -w0 '%s'" % path))

    def qmp(self, command, **arguments):
        self.qmp_file.write(json.dumps({"execute": command, "arguments": arguments}) + "\n")
        self.qmp_file.flush()
        while True:
            m = json.loads(self.qmp_file.readline())
            if "return" in m or "error" in m:
                return m

    def console_text(self):
        try:
            return open(self.console, errors="replace").read()
        except OSError:
            return ""

    def trouble(self):
        """Lines of the kernel log that mean something went wrong."""
        return [line for line in self.run("dmesg", check=False).out.splitlines() if TROUBLE.search(line)]

    def stop(self):
        if self.proc and self.proc.poll() is None:
            try:
                self.qmp("quit")
                self.proc.wait(10)
            except Exception:
                self.proc.kill()
                self.proc.wait(10)
        for name in ("agent", "qmp_file", "qmp_sock", "log", "vm_lock"):
            thing = getattr(self, name, None)
            if thing is not None:
                try:
                    thing.close()
                except OSError:
                    pass

    def cleanup(self):
        self.stop()
        if os.path.exists(self.disk):
            os.unlink(self.disk)
        keep = os.environ.get("GSX_KEEP_LOGS")
        if keep and os.path.isdir(self.logs):        # not when it was cleaned up already
            os.makedirs(keep, exist_ok=True)
            for n in ("console.log", "qemu.log"):
                source = os.path.join(self.logs, n)
                if os.path.isfile(source):
                    shutil.copy(source, os.path.join(keep, os.path.basename(self.run_dir) + "-" + n))
        shutil.rmtree(self.logs, ignore_errors=True)
        shutil.rmtree(self.run_dir, ignore_errors=True)

    def __enter__(self):
        return self.start()

    def __exit__(self, *exc):
        self.cleanup()
