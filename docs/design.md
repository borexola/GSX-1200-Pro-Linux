# How it works, and why like this

## The amp

The ring does not say which way it was turned. The amp sends the keys "louder" or "quieter" until the volume the
computer writes back fits the position of the ring, and its display shows what was written, on the scale of the Windows driver.
Linux's own driver uses another scale and lets the desktop answer the ring with its own step, so the three
never agree. `driver/mixer_gsx1200.c` answers the ring itself: one step is 2 %, written in the 101 values that Windows uses.

| | |
| --- | --- |
| 0 % | the lowest value, then mute; the display shows `--` |
| leaving 0 % | the new value first, then the end of the mute |
| display | the percent, odd numbers rounded up, 99 at most |

## A module of its own

`snd-usb-gsx1200.ko` is Linux's `snd-usb-audio` with that one file added, another name, and a device table with one line:
`1395:00a1`. Both can be loaded at the same time.

- Replacing `snd-usb-audio` instead would put every USB sound device at risk. DKMS also moves the original out of
  the way when a module has the same name, so there would be nothing left to fall back to.
- **Who gets the amp?** Whoever is loaded first. `/etc/modprobe.d/gsx1200.conf` says that our module comes before the
  kernel's own (`softdep`). If ours does not exist for a kernel, that line does nothing and the kernel's own takes the amp.
- **ALSA identity.** `id=GSX1200` keeps the replacement driver's saved ALSA controls under a separate name from other
  USB audio cards that would otherwise compete for `Audio`. The installer does not rewrite the existing ALSA state.
- **From the initramfs?** Normally USB sound is not in there. If it is, the kernel's own driver
  is first until `sudo update-initramfs -u` was run; `install.sh` looks for that and says it. Nothing breaks, and the app
  says *Restart to use the driver*.
- The volume control still tells how many dB a value has, although PipeWire is told to ignore it (udev rule 91). Without that,
  `alsactl init` would start the amp at 75 %.

## Which sources it is built from

`driver/build.sh` runs for every new kernel, without the internet, and takes

1. the package `linux-source-X.Y.Z`, if it is installed in exactly the version of the kernel;
2. else the copy in `driver/source/X.Y.Z`, unchanged from Ubuntu's package, with checksums;
3. else nothing: it *skips* that kernel, which is not an error for DKMS or `apt`.

It also skips when the kernel's own driver supports this amp, when the change does not fit, when it does not compile, or when
the result does not belong to the kernel or claims any other device. The reason goes to
`/var/lib/gsx1200/<kernel>.status`, where the app reads it.

`scripts/kernel-source.sh check` compares the copy with the source of the running kernel; the app's information page says when the driver
was built from the sources of another version of the kernel. Between two updates of the same kernel series that is normally
harmless: the module only loads when all the kernel's interfaces it uses are the same (`modversions`).

## The volume belongs to the amp

See [volume.md](volume.md) for the mistake this comes from.

- The driver remembers volume and mute for the serial number that was unplugged last. An amp without a serial
  number does not get another amp's remembered settings. Exact retained levels from the Windows scale are used,
  except ambiguous 0/−1 dB startup values. A possible factory −20 dB value accepts only a quieter saved restore.
- Startup, mute transitions and fault recovery send silence until both channels and mute are confirmed.
  Healthy, already-unmuted volume changes keep PCM flowing: during the two USB writes a channel may use its
  old or requested gain. Any gain-write error closes the gate before mute handling or retries.
  Playback can start without waiting on control transfers; retries bring sound back to the same stream.
  The read-only `gsx1200_ready` attribute reports latched write health, not instantaneous PCM readiness.
- Unknown 0/−1 dB starts use 26%; unambiguous retained levels are kept and rounded down to the Windows table.
- At the start of the computer, `alsactl` brings the volume of the last shutdown. It runs at an unpredictable time, so the driver
  accepts its value only as long as no person or program has set one.
- After sleep and after a USB reset the volume is written again before the sound goes on.
- WirePlumber sends no volume to the main output (`system/gsx1200-volume.lua`), only with our driver. It still remembers
  it for the stock driver's desktop session. This cannot protect early stock ALSA playback: removal must follow
  the physically-silent first-boot procedure in the README.
- Chat and microphone have no volume in the amp. PipeWire does that in software, as before.

## PipeWire

`system/gsx1200-pro.conf` describes the two modes: 7.1 (8 channels in the order the amp has: front, center, bass, rear,
side) and 2.0 HD, each with chat and microphone. PipeWire has a file for the GSX family too, but it gives this amp the wrong
channel order and a volume that only works on the first two channels. Nothing in `/usr/share` or `/usr/lib` is changed. The names
of the outputs are the ones PipeWire uses by itself, so what was saved for them stays right.

Files of your own are left alone:

| | |
| --- | --- |
| `~/.config/alsa-card-profile/mixer/profile-sets/sennheiser-gsx.conf` | not used while this driver is installed, because ours has another name. Used again after uninstalling |
| `~/.config/wireplumber/wireplumber.conf.d/*gsx*.conf` | still counts, together with ours. A rule that only sets the channel order does no harm |
| `~/.config/alsa-card-profile/mixer/…/gsx1200-pro.conf` or `virtual-surround-7.conf` | would hide ours: `install.sh` stops and says so |

## GSX Control

Python and GTK 4. It talks to the sound system through `libpulse`, the way every volume control does, and is told about changes;
it never polls the sound system. A slow USB check while the amp has no sound card covers plug events the sound
system misses. The app reads the state of the driver from `/sys` and `/var/lib/gsx1200`. All text that comes from
outside (names of devices and programs) is shortened and shown as plain text. It runs with `python3 -I`, so a file in the folder where it is started, or in the
user's Python folders, cannot change it.
If a sysfs path changes while its watch is being armed, three immediate attempts are followed by a two-second
recovery retry. The retry stops once the path agrees or the window closes; stable connected operation has no timer.

## Installing

The installer also journals a GNOME-only XDG autostart entry and `gsx-osd-setup`. At the next login the helper
runs as the user, waits at most 15 seconds for Shell discovery, and enables only the installed system GSX
extension through Shell's D-Bus API. Explicit disable choices, global disable and locked settings win.
It checks the saved preference before writing a per-user completion marker. Subsequent logins exit after
checking that marker. No root-side user settings, permanent helper process, or main-app autostart is involved.

`install.sh` copies the project to a folder that only root can write to, and builds and installs from that copy. It
builds once for a try before it changes anything, checks the signature, the kernel and the device table of every module before DKMS puts it in
place, and checks that the order of loading is right. Every file it writes is in the list `/var/lib/gsx1200/installed`, with
its checksum; `uninstall.sh` works from that list. A file that was changed since is kept as a backup, not deleted.
