# Tests

Nothing here needs administrator rights, and nothing touches the sound, the driver or the settings of the computer it runs on.

GitHub Actions runs the Linux unit suite, GNOME wheel-event tests, a GTK app import, desktop-file validation, and an
unsigned module compile against installed Ubuntu 26.04 kernel headers. It also verifies the installable source archive.
The private desktop, VM, debug-kernel, endurance and physical-device checks below are separate from CI.

## From a Git checkout

Run the full unit suite and `run-all.sh` from a Git checkout. The source and privacy rules use `git ls-files`
to determine which files are eligible for publication; the release archive has no Git metadata.

```bash
tests/vm/make-image.sh                                  # once: the disk of the test machine (docker, qemu, 3 GB)
apt-get download linux-source-7.0.0                     # once: unpack it, for the kernel with error finders
tests/vm/debug-kernel.sh <folder with the unpacked source>
tests/run-all.sh                                        # everything, about three hours
```

`run-all.sh` starts clean, runs every suite one after the other and writes `build/logs/all-<date>/summary.txt`. It also
makes sure that no file changed while it ran. At least 12 GiB of memory must be free; the test machine uses 3 of them.

## The suites

| Suite | Command | What it shows |
| --- | --- | --- |
| `unit` (Git checkout) | `python3 -B -m unittest discover -s tests/unit -t .` | volume table, percent, app logic, building, installing and uninstalling with stand-ins for the system's tools |
| `window` | `python3 -B tests/nested/session.py tests/nested/test_window.py` | the real window in a private, invisible GNOME session: real key presses, visible focus, names for a screen reader, changes from outside |
| `pulse` | `python3 -B tests/nested/session.py tests/nested/test_pulse.py -v` | callback lifetime and stream cleanup with generated PCM, a private sound server and a null output |
| `pictures` | `python3 -B tests/nested/session.py tests/nested/pictures.py build/pictures [part of a name]` | 15 states, light and dark, normal and smallest width, 200 % scale, large text. Look at them: `build/pictures/all-*.png` |
| `driver` | `python3 -B -W ignore tests/vm/test_driver.py -v [Class[.test]]` | the module on Ubuntu's kernel with an emulated amp: start, slider, ring, mute, sleep, unplugging, resets, an amp that refuses or is slow, another USB sound device beside it |
| `driver-debug` | `tests/vm/run-debug.sh tests/vm/test_driver.py -v` | the same on a kernel that finds wrong memory accesses (KASAN), possible deadlocks (lockdep), undefined behaviour (UBSAN) and lost memory (kmemleak) |
| `hostile`, `hostile-debug` | `python3 -B -W ignore tests/vm/test_hostile.py -v Hostile`, `tests/vm/run-debug.sh tests/vm/test_hostile.py -v` | on both kernels, an amp that is broken or means harm: damaged descriptors, wrong answers, strange names, a flood of keys, pulled out after every single question; and, only on the second kernel, memory that runs out |
| `system` | `python3 -B -W ignore tests/vm/test_system.py -v [Class[.test]]` | real install/removal, signing, PipeWire/WirePlumber, kernel updates, personal files, gain checks and app cost; one explicit expected failure for unattended first-stock-boot gain |
| `volume` | `python3 -B -W ignore tests/vm/test_volume.py [cycles] [kind ...]` | the volume over and over: replug, switch, both, WirePlumber restart, sleep. See [docs/volume.md](../docs/volume.md) |
| `osd` | `gjs -m tests/osd/test-ring.js` | wheel-event parsing, coalescing, invalidation, hotplug, cleanup, and private file monitoring; no live OSD |

## From a release archive

Verify the download with `sha256sum -c SHA256SUMS` beside the archive. From the extracted directory,
run `./install.sh` without `apply` for a read-only preflight. To check DKMS source staging separately,
run `./scripts/stage.sh "$(mktemp -d)/dkms"`; this creates a temporary source tree without building
or installing a module.

## Integration test notes

`GSX_OLD=1 python3 -B -W ignore tests/vm/test_volume.py 20` runs the volume test with the first version of this project and **must fail**;
that shows that the test finds the mistake. `GSX_STOCK=1` leaves WirePlumber as Ubuntu ships it.

`PersonalFiles.test_unattended_first_stock_boot_does_not_raise_gain` retains the original no-rise assertion
as an **expected failure**, not a safety pass. All its functional/preservation assertions run in `setUp`;
failures there are ordinary test failures. Independent matched-boot tests captured louder nonzero PCM
after removal, and on both cards under stock name collisions. The supported uninstall procedure requires
physically silent outputs through the first stock boot; see the README. An unexpected pass requires investigation.

## The emulated amp

`vm/fake_gsx.py` is a USB device for QEMU (usbredir). It has the descriptors of a real GSX 1200 Pro and behaves as
described in https://github.com/Aladex/epos-gsx (`PROTOCOL.md`, issue 1): it forgets its volume without power, sends keys until the
volume fits the ring, and shows the number the Windows driver shows. Where it is not known how the real amp does it, for
example whether it sends one key or two for a step, or whether it keeps its volume during a USB reset, both are tested.
The burst model uses the epos-gsx `captures/04-ring-fast.pcap` recording of a GSX 1000 on Windows: groups of two to five
presses, spaced by about 2 ms, about 100 ms apart. This is timing evidence from a related amp, not a test on Windows or the GSX 1200 Pro.

What it cannot show: sound quality, the exact timing of the real amp, and anything the descriptions do not mention.

## What is measured, and how

Installed baseline: `534af873cd2735c2`, 2026-12-29. The full run was stopped at the owner's request
to use focused verification. This is **not** a completed full-suite acceptance result.

| Check | Result |
| --- | --- |
| Unit tests, including real module compilation | 129 passed |
| Private GTK window tests | 29 passed |
| Private Pulse callback/stream tests | 3 passed |
| Uninstrumented profile switches | 40 passed; no gain increases, hangs, Lua errors or kernel warnings; one actual stale-profile recovery |
| Independent code review | Final cached-profile and concurrent-switch fixes verified with native Lua regressions |
| Independent UI review | Mode acknowledgement, delayed route/default restoration and latest-choice behavior verified |
| Marker persistence and custom microphone latency | 2 passed, including device recreation and service restart |
| Replug, switch/replug, service restart and suspend | 8 passed; no gain increases or Lua/kernel errors; one immediate-unplug PipeWire hang recovered by the harness |
| Desktop installation preflight | Passed; administrator-only boot-image inspection remains part of installation |
| Complete 500-cycle endurance, full driver/hostile/debug suites on this revision | Not completed |
| Physical GSX 1200 Pro and actual Windows comparison | Not tested |

The 40-switch evidence is `build/logs/review/astra-profile-epoch-volume.txt` and
`build/logs/volume-20261229-122120.jsonl`. Core suite evidence is
`build/logs/review/astra-acceptance-epoch-console.txt`. Earlier failed endurance runs remain failure evidence;
they are not included as passing results.
Focused integration evidence: `build/logs/review/astra-fast-system.txt`, `astra-fast-volume.txt`,
and `astra-final-install-check.txt` in the same directory. The final source fingerprint still matched
`534af873cd2735c2` after these checks.

### Physical-wheel follow-up

The owner reported distortion and loud/quiet changes when turning the physical wheel. Read-only inspection
confirmed the custom driver active. Native tests reproduced PCM gating across every successful gain write.
The follow-up keeps an already-open gate open during confirmed-unmuted gain changes; pending transfers can
play old/target channel gains, and any failure closes the gate before mute handling or retry.

Direct final checks: 137 unit tests passed (including actual warning-free module compilation and installer tests);
13 OSD tests passed. Logs: `build/logs/review/astra-wheel-final-{unit,osd}.txt`.
Independent review also injected actual short completions, timeouts and disconnect errors on both channels.
The driver adds a read-only atomic confirmed-wheel event for the optional GNOME extension.
Private GNOME 50.1 visual review passed: bottom-center percent/icon/mute display, no orange in the tested themes,
and no idle event callbacks/timers. A direct file watch now retains the sysfs inode alongside its parent watch.
Guest notification delivery and normal/fault PCM behavior passed individual assertions, but the first guest run
failed its unplug-notification expectation and exposed stale OSD events during recovery. New native regressions
reproduced those stale events; an OSD-only quiet-interval guard fixes them.
The final guest rerun passed: 265,728 healthy PCM bytes had no zeros; all 192,000 bytes during the fault
were silent; correction reports after recovery produced no OSD, and a fresh turn did. Gio and held-file
polling delivered the events; unplug returned `ENODEV`. Evidence: `build/test-tmp/sol-wheel-fresh.Ygmpl3/`.
Read-only installation preflight passed. After installation, the owner reported the distortion gone and
the indicator working on the physical amp. This is a listening/visual report, not instrumented hardware
measurement. These are Linux-only features; no actual Windows comparison is claimed.

Automatic first-login setup follow-up: 145 unit tests passed, including eight new preference/discovery
checks and installer/removal coverage (`build/logs/review/astra-osd-auto-unit.txt`). The final settings-notification
timing fix passed eight targeted tests and independent validation in two fresh private GNOME profiles:
delayed startup enabled the system extension and wrote the `0600` completion marker; manual disable survived
the next helper run. No-Shell timeout was 15.05 seconds with no marker. The private fixture used a no-op system
extension and changed only the helper's expected path. The audio driver and indicator renderer are unchanged.

Independent app measurements on an earlier reviewed revision: 30.4 MiB proportional memory,
176 ms median first frame, and 0.017% of one CPU core while idle. The final mode-state change has
not had a separate performance measurement. A closed speaker-dialog probe retained 0 of 16 dialogs.

Set `GSX_FAIL_FAST=1` to stop endurance at its first failed cycle, or the full runner at its first failed suite.
Normal reporting still records the endurance failure; stopping early is never a pass.

## Mistakes that are not ours

Found on the way, each one also without this project. Nothing was reported anywhere yet.

| Where | What | How it shows |
| --- | --- | --- |
| PipeWire 1.6.2, `src/pipewire/impl-device.c`, `resource_destroy()` | an old answer counts as new when a program leaves too early | [docs/volume.md](../docs/volume.md); worked around |
| PipeWire 1.6.2, `spa/plugins/alsa/alsa-acp-device.c`, `handle_acp_poll()` | does not notice that the sound card is gone; WirePlumber then uses a whole processor core and answers nobody | column "WirePlumber hung" of the volume test, also with `GSX_STOCK=1`; cannot be worked around from here |
| Linux 7.0, `sound/core/init.c`, `snd_card_init()` | when memory runs out in the wrong place, one of the 32 places for sound cards is lost until a restart | `test_the_kernels_own_driver` in `vm/test_hostile.py` |
| Linux 7.0, `sound/core/pcm.c`, `snd_pcm_dev_register()` | when memory runs out between output and input, the output stays behind and the next card does not start | the same test |
| Linux 7.0, xHCI, `xhci_alloc_command()` in the interrupt | when that gets no memory, the USB port hangs | left out of the test on purpose, see `STARVE` in `vm/test_hostile.py` |
