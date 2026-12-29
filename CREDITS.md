# Credits

**Volume ring and display.** `driver/mixer_gsx1200.c` is derived from the EPOS GSX 1000 v2 quirk by
**Andrei Aleksandrov**: https://github.com/Aladex/epos-gsx, commit `ded62716d8b3`, and the patch series
"ALSA: usb-audio: ... EPOS GSX 1000 v2", version 4 of 2026-12-11. GPL-2.0-only. From that work come the
table with the Windows volume scale, the ring step of 2 %, the idea of answering the ring in an input filter,
and nearly everything known about how the amp talks (`PROTOCOL.md` and issue 1 there).

Changed here: only the GSX 1200 Pro (1395:00a1); a module of its own beside `snd-usb-audio`; mute at 0 % and the
order volume, then mute; every turn of the ring gets an answer; a failed write is repeated a few times;
a failure while waking up never fails the whole sound card; the life time of the data was redone.

**Sound driver.** `driver/source/` is `sound/usb` of the Linux kernel, unmodified, from Ubuntu's package
`linux-source-7.0.0`: Takashi Iwai, Clemens Ladisch, Daniel Mack and many others in the ALSA project. Every file names
its authors. GPL-2.0-or-later or GPL-2.0-only, as each file says. `driver/gsx1200.patch` is applied when it is built.

**Sound settings.** `system/gsx1200-pro.conf` and `system/virtual-surround-7.conf` are derived from
`sennheiser-gsx.conf` and `virtual-surround-7.1.conf` of PipeWire, which come from PulseAudio. LGPL-2.1-or-later.
`system/gsx1200-volume.lua` and `system/gsx1200-refresh.lua` work with the event hooks of WirePlumber (Collabora Ltd., MIT) and
are MIT as well.

Everything else is new and GPL-2.0-only. Sennheiser, EPOS and GSX are names of their owners, who have nothing to do with
this project.
