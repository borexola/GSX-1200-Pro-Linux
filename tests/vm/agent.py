#!/usr/bin/python3
# SPDX-License-Identifier: GPL-2.0-only
"""Inside the test VM: run the commands that arrive on the virtio port.

One JSON object per line: {"id", "cmd", "user", "timeout"} in,
{"id", "rc", "out"} back.  Each command gets its own thread.
"""
import json
import os
import subprocess
import threading

PORT = "/dev/virtio-ports/gsx.test"
lock = threading.Lock()


def run(job, port):
    cmd = ["bash", "-c", job["cmd"]]
    if job.get("user"):
        cmd = ["runuser", "-u", job["user"], "--", "env", "XDG_RUNTIME_DIR=/run/user/1000",
               "HOME=/home/" + job["user"], "DBUS_SESSION_BUS_ADDRESS=unix:path=/run/user/1000/bus"] + cmd
    try:
        p = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                           timeout=job.get("timeout", 60), cwd="/")
        rc, out = p.returncode, p.stdout
    except subprocess.TimeoutExpired as e:
        rc, out = 124, e.stdout or b""
    answer = json.dumps({"id": job["id"], "rc": rc, "out": out.decode("utf-8", "replace")}) + "\n"
    with lock:
        data = answer.encode()
        while data:
            data = data[os.write(port, data):]


def main():
    port = os.open(PORT, os.O_RDWR)
    os.write(port, b'{"hello": 1}\n')
    buf = b""
    while True:
        chunk = os.read(port, 65536)
        if not chunk:           # nobody connected outside
            threading.Event().wait(0.1)
            continue
        buf += chunk
        while b"\n" in buf:
            line, buf = buf.split(b"\n", 1)
            if line.strip():
                threading.Thread(target=run, args=(json.loads(line), port), daemon=True).start()


main()
