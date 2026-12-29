# Sennheiser / EPOS GSX 1200 Pro Linux Driver

Linux DKMS driver and **GSX Control** desktop app for the Sennheiser / EPOS GSX 1200 Pro USB gaming audio amplifier
(`1395:00a1`). Sync the hardware volume ring, the amplifier display and your desktop volume, and manage 7.1 surround,
2.0 HD, chat audio and the microphone.

[Installation](#install) · [Updates](#updates) · [Uninstall](#uninstall) · [Releases](https://github.com/borexola/GSX-1200-Pro-Linux/releases) · [Testing](tests/README.md)

| Dark | Light |
| --- | --- |
| ![GSX Control in dark mode](docs/main-dark.png) | ![GSX Control in light mode](docs/main-light.png) |

**Compatibility:** developed and tested on Ubuntu 26.04, Linux 7.0, PipeWire 1.6 and WirePlumber 0.5.
The optional wheel indicator requires GNOME 50. Other USB devices and GSX models are outside this driver's scope.

**Verification:** isolated tests and an emulated GSX covered the driver, app and installer; a focused run passed
40 profile switches. After the wheel fix, the hardware owner reported that distortion was gone and the GNOME
indicator worked. Automatic first-login setup was verified in private GNOME sessions. A full 500-cycle endurance
pass, full debug-kernel coverage and equivalence to Windows remain unverified.

## What you get

- **One volume.** Turn the ring or move the desktop slider to control the same level. Each ring step is 2 percentage
  points on the documented Windows-derived scale.
- **Keeps the main volume** across replugging, sleep and changes of sound mode. If the amp stops accepting the
  volume, the main output sends silence and resumes on its own as soon as the amp answers. GSX Control shows why
  the main output is silent. See the limits below for a restart after a power loss.
- **7.1 surround and 2.0 HD**, with the channels in the right order, plus the chat output and the microphone.
- **GSX Control**, an app for volume, sound mode, chat, microphone and a speaker test, that also says in plain
  words which driver is in use.
- **Optional wheel indicator for GNOME 50.** A native bottom-center volume display, including percent, works
  with GSX Control closed. It uses confirmed wheel events and has no idle polling or separate background process.
- **The custom module binds only the GSX.** Other USB audio devices keep their stock driver.
  Stock fallback/removal has the saved-state limitations described below.

## Install

Download the versioned `.tar.gz` and `SHA256SUMS` from the same [GitHub release](https://github.com/borexola/GSX-1200-Pro-Linux/releases).
In that download folder, run `sha256sum -c SHA256SUMS`. It should report `OK` for the archive. Extract it and open a
terminal in the extracted directory. A checkout of this repository also works if you are testing unreleased changes.

The archive contains source, the app, the installer and license notices. DKMS builds for your own kernel headers;
there is no prebuilt module, signing key or separate Windows package.

```bash
./install.sh                  # only looks and says what it would do; changes nothing
sudo ./install.sh apply       # installs
```

Then **restart the computer**; the sound that is running is not touched before that. Open *GSX Control* from the applications:
it should say *Driver in use*.

The script names packages that are missing. With Secure Boot on, the driver is signed with the key that Ubuntu made for DKMS
(`/var/lib/shim-signed/mok`). If there is no such key, or the computer does not trust it yet, the script says so and
stops. If installation fails, the changes from that attempt are taken back. On an update, a failed trial build
keeps the previous version; a failure after removing the previous version leaves Ubuntu's own driver in place.

### Updates

For a new project release, verify and extract the new archive, run `./install.sh` to check it, then run
`sudo ./install.sh apply` from that folder and restart. You do not need to uninstall the old version first.
See [After a system update](#after-a-system-update) for new Linux kernels.

### Bottom-screen wheel indicator

After installation and restart, the indicator enables itself at the first GNOME 50 login.
**No extra command is needed.** An earlier choice to disable this extension, disable all extensions, or a
locked administrator policy is respected. You can turn **GSX 1200 Wheel Indicator** off or on in GNOME's
Extensions app.

It shows the confirmed wheel level on the current monitor, stays quiet on login/reconnect and desktop-slider
changes, and stops watching while locked. Requires `gir1.2-gudev-1.0`.

A small, unprivileged login helper performs the one-time setup and exits. Later logins only check its marker
and exit; it does not keep running or open GSX Control. The per-user setup marker is retained across uninstall
and reinstall so a later choice to disable the indicator is not reversed.

Other desktops and GNOME major versions need their own integration. Removing the driver also removes the
extension's installed files; the running Shell releases its loaded copy at logout/restart.
After a fault, restore or desktop write, wheel feedback waits for 250 ms without reports before accepting
a fresh turn. This keeps firmware correction reports from flashing old levels; volume handling is unchanged.

## Uninstall

```bash
sudo /usr/local/lib/gsx1200/uninstall.sh apply
```

Before restarting, **physically disconnect headphones and speakers from both the GSX and other sound cards,
or silence their amplifiers independently of software**. Keep them silent through the first stock-driver boot.
Wait for the desktop sound system to settle, verify each output's device identity, volume and mute, and only then
reconnect or allow playback. A software mute alone is not enough.

Removal restores replaced files. If this was interrupted and
that script is gone already, `sudo ./uninstall.sh apply` from this folder finishes the job.

**The same percent is louder than before.** The Windows scale is another one: 52 % with the kernel's own driver is as
loud as about 32 % now when the amp retains its volume. After uninstalling, the stock driver and the desktop restore
their saved settings. The stock driver may restore an older GSX volume; cards with the same ALSA name can also
receive each other's settings. Tests captured louder non-silent PCM before the desktop settled, on both cards.
**Unattended playback on the first stock boot has no volume guarantee.** Removal deliberately leaves no permanent
compatibility hook and does not rewrite global ALSA state.

## After a system update

DKMS builds the driver for every new kernel by itself, without the internet. If that is not possible, because it is a kernel
this project does not know yet, the kernel's own driver takes over: sound works, but ring, display and desktop can
show different volumes again. *GSX Control* then says so:

![After a kernel update](docs/kernel-update-dark.png)

Installing Ubuntu's package `linux-source` makes that rarer, because the driver is then built from exactly the sources of the
kernel. Without it, a copy of the sources of kernel 7.0.0 is used, which comes with this project. To see whether that copy still
is what your kernel has, and to renew it:

```bash
scripts/kernel-source.sh check        # changes nothing
scripts/kernel-source.sh refresh
```

If a kernel one day supports the GSX 1200 Pro by itself, this driver is not built for it any more, and the app says it can go.

## Known limits

- **Equalizer, surround preset, side tone and microphone gain** are changed with the buttons on the amp. The app has no
  controls for them.
- **Wait a second after changing sound mode before unplugging.** An upstream PipeWire 1.6.2 issue can leave
  WirePlumber stuck if the amp is unplugged while it is being set up. If sound is gone, log out and back in or run
  `systemctl --user restart wireplumber`.
- **If the power fails or the computer is switched off hard**, and the amp loses its power too, it comes back with
  the volume of the last proper shutdown. That can be louder than the last volume you used. On a first install
  with no saved GSX volume, the driver starts at the volume it reads from the amp or a quiet fallback.
- **A retained or factory −20 dB level is ambiguous.** Until a live choice, only a quieter saved restore is accepted.
- **After idle write retries run out**, continuing ring reports trigger at most one recovery probe every two seconds.
  With no input and no main stream there are no probes. Playback or a volume operation retries immediately.
- **Custom microphone latency:** the PipeWire 1.6.2 cache workaround uses a 1–1000 ns microphone offset marker.
  Visible custom offsets disable it unless they match a marker recorded for this identified amp.
  A stale cache can also hide a simultaneous external adjustment. Before configuring
  microphone latency, disable this workaround using a later WirePlumber rule matching vendor `0x1395`, product
  `0x00a1`, with `actions.update-props = { gsx1200.refresh = false }`, and restart WirePlumber. With it disabled,
  old desktop volumes/profile labels and incorrect chat/mic restoration may persist until the next update;
  driver-owned main gain is unchanged.
  Marker provenance is kept in WirePlumber's user state (`gsx1200-refresh-markers`) across reconnects and restarts.
  It records marker numbers, not volumes; up to 64 identified amps and 1000 initial saves per amp, with no idle writes.
  Serial-less devices may share this history if PipeWire gives them the same name and synthesized serial.
- **During a normal unmuted volume change**, audio keeps flowing while the two channel writes complete.
  Each channel may briefly use the old or requested gain. A failed write closes the audio gate once the error
  returns, and it stays closed until recovery; pending timeouts and already-queued USB audio cannot be recalled.
  Startup, mute transitions and recovery remain gated. This removes silence inserted on every successful wheel step.
- **Left/right balance** of the desktop does nothing on the main output: the amp has one volume for all channels.
- **Chat output names:** the installed profile uses `chat-output`, matching the personal GSX profile with that name.
  If an app used Ubuntu's `analog-chat-output` name, choose the chat output again in that app.
- **`alsactl restore`** typed by hand leaves the main volume as it is.
- **If memory runs out while the amp is being plugged in**, the kernel itself can lose the place for that sound card until the
  computer restarts. The kernel's own driver has the same problem.

## Safety and cost

| | |
| --- | --- |
| Other USB sound | not claimed by this module; stock fallback/removal has the saved-state limitations above |
| Driver, while nothing happens | no timer, work or audio-control requests; USB still listens for ring events |
| App, window open and amp connected | event-driven; no polling of the sound system |
| App, window closed | nothing runs, nothing starts with the computer |
| Optional GNOME wheel indicator | runs inside Shell when enabled; USB/file events and one short coalescing timer, no idle polling |
| Indicator setup | short user-session login check; enables once, then exits; remembers opt-out |
| Rights | the app never asks for administrator rights, uses the configured session sound server and starts no other program |
| Installer | builds only from a copy that belongs to root, without the internet, and never copies or shows the signing key |

How each of these was measured: [tests/README.md](tests/README.md). How it all works: [docs/design.md](docs/design.md), and
about the volume in particular: [docs/volume.md](docs/volume.md).

## Licence

GPL-2.0-only, see [LICENSE](LICENSE); some files are under [LGPL-2.1-or-later](licenses/LGPL-2.1.txt) or
[MIT](licenses/MIT.txt). The volume ring part is
based on the work of Andrei Aleksandrov for the GSX 1000, and the sound driver itself is the one of the Linux kernel. Everything
is in [CREDITS.md](CREDITS.md). Sennheiser and EPOS have nothing to do with this project.
