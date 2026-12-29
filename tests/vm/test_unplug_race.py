# SPDX-License-Identifier: GPL-2.0-only
"""Compare WirePlumber setup hangs across configurations in one disposable VM at a time."""
import argparse
import time

import test_system as system


def run(variant, cycles):
    machine = system.Machine(system.installed_disk())
    conf = "/etc/wireplumber/wireplumber.conf.d/50-gsx1200-pro.conf"
    try:
        machine.wait_sound()
        if variant in ("no-auto-port", "first-settings"):
            machine.vm.run(f"sed -i '/api[.]acp[.]auto-port = true/d' {conf}")
        if variant in ("no-refresh", "first-settings"):
            machine.vm.run("rm /usr/local/share/wireplumber/scripts/gsx1200-refresh.lua")
        elif variant == "stock":
            machine.vm.run(f"rm {conf}")
        if variant != "current":
            machine.user("systemctl --user restart wireplumber")
        machine.wait_sound()
        machine.user("wpctl set-default %d" % machine.main()["id"])
        machine.vm.run("cat > /tmp/tone.py <<'E'\n%sE" % system.TONE)
        machine.user("systemd-run --user -q --unit=race-tone sh -c "
                     "'python3 /tmp/tone.py 2 | pw-cat -p -a --channels 2 --format s16 --rate 48000 -'")
        hangs, other = 0, 0
        for i in range(cycles):
            card = machine.card()
            node = machine.main()
            mode = system.SURROUND if node["name"].endswith("stereo-output") else system.STEREO
            index = next(profile["index"] for profile in card["params"]["EnumProfile"] if profile["name"] == mode)
            machine.user("wpctl set-profile %d %d" % (card["id"], index))
            time.sleep((0, 0.01, 0.05)[i % 3])
            machine.gsx.unplug()
            try:
                for _ in range(40):
                    result = machine.vm.run("grep -q GSX /proc/asound/cards", check=False)
                    if result.rc != 0:
                        break
                    time.sleep(0.05)
                else:
                    raise RuntimeError("the ALSA card did not disappear")
            finally:
                machine.gsx.plug()
            try:
                machine.wait_sound(timeout=3, settle=0)
            except AssertionError:
                # Use both signs to distinguish this hang from a slow reprobe.
                diagnosis = machine.vm.out(
                    "p=$(pgrep -xo wireplumber); a=$(awk '{print $14+$15}' /proc/$p/stat); sleep 1; "
                    "b=$(awk '{print $14+$15}' /proc/$p/stat); echo $((b-a)); "
                    "ls -l /proc/$p/fd | grep -c 'controlC.*deleted'; grep -c GSX /proc/asound/cards",
                    check=False).split()
                hang = len(diagnosis) == 3 and int(diagnosis[0]) >= 35 and int(diagnosis[1]) and int(diagnosis[2])
                hangs += bool(hang)
                other += not hang
                print(f"{variant} {i + 1}: {'hang' if hang else 'slow or unclassified'} {diagnosis}", flush=True)
                machine.user("systemctl --user restart wireplumber")
                machine.wait_sound()
            if (i + 1) % 5 == 0:
                print(f"{variant}: {i + 1}/{cycles}, {hangs} hangs, {other} other", flush=True)
        print(f"{variant}: {hangs}/{cycles} hangs, {other} other", flush=True)
    finally:
        machine.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--cycles", type=int, default=30)
    parser.add_argument("variants", nargs="+", choices=("current", "no-auto-port", "no-refresh", "first-settings", "stock"))
    options = parser.parse_args()
    for requested in options.variants:
        run(requested, options.cycles)
