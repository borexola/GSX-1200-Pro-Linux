# The volume that came back wrong: causes, fixes and limits

With the first version of this project the amp could come back louder after a replug, or show one volume on the
desktop and play another: 30 % instead of 12 % after a change between 7.1 and 2.0 HD followed by a replug; 100 % on
the desktop with the amp at 30 %. This page says what the cause was, with the log, and what was changed.

## Two causes, both outside the amp

**1. WirePlumber sends a volume of its own.** For every output it keeps a volume in a file and sends it when the
output appears (`scripts/device/state-routes.lua`). It only saves what was set on the desktop, not what was
turned at the ring, so what it sends can be from long ago, and louder.

**2. PipeWire sometimes answers with an old copy.** To stop WirePlumber, the first version had a script that sent
the "last known" volume instead. It asked PipeWire for that volume, and PipeWire 1.6.2 sometimes gives an old one.

PipeWire keeps a copy of what a sound card said about its profile and its volumes. When something changes, the copy
is marked as old, and the next program that asks gets a fresh answer, which becomes the new copy. The mistake is in
`src/pipewire/impl-device.c`:

```c
static void remove_busy_resource(struct resource_data *d)        /* line 256 */
        ...
        if (d->pi && d->data.cache) {
                pw_param_update(&impl->param_list, &impl->pending_list, 0, NULL);
                d->pi->user = 1;                                  /* "the copy is good" */
        ...
static void resource_destroy(void *data)                          /* line 273 */
        ...
        remove_busy_resource(d);
```

`remove_busy_resource()` is right when the answer has arrived. But `resource_destroy()` calls it too, when a program
leaves *before* its answer has arrived. Then the old copy is marked as good, and everybody gets it from then on, until
the next change. Programs that do one thing and exit, as `wpctl` and `pactl`, do exactly this. Whether it happens is
a matter of a few milliseconds, so it depends on how busy the computer is.

There is a setting with the name `device.cache-params` (`src/pipewire/keys.h`, line 308), but nothing in PipeWire
1.6.2 reads it, so the copy cannot be switched off.

## The log

From the test machine, shortened to the lines that matter; the time is in seconds. `wpctl set-profile` has just
changed the amp from 2.0 HD to 7.1 and is about to exit. `cached:0` means "ask the card", `cached:1` "use the copy".

```
8.462472  pipewire     device 0x…5ad0: bound to 14                         a program connects
8.468415  pipewire     device 0x…5ad0: missing factory name (3 times)      the three outputs of 7.1 appear
8.470492  pipewire     device 0x…5ad0: update param 9                      "the profile changed": the copy is old now
8.471940  pipewire     device 0x…5ad0: update param 13                     "the volumes changed": the same
8.476553  wireplumber  enum id 9 (Profile), seq 1073742952                 WirePlumber asks for the profile
8.476770  pipewire     params id:9 (Profile) cached:0                      but another question was first: "ask the card".
                                                                           No answer to it follows: who asked has gone
8.478733  pipewire     params id:9 (Profile) cached:1                      WirePlumber's turn: the copy "is good" again
8.478878  pipewire     1073742952 param 0                                  … and is what WirePlumber gets
8.482800  wireplumber  update stored profile to 'output:stereo-output+…'   it still sees 2.0 HD, although 7.1 is in use
8.482818  wireplumber   ... profile is already stored
```

The same happens with the volumes (`params id:13 (Route)`). The first version then took the old volume for the last
one and sent it to the amp.

## What changed

The userspace scripts no longer write a cached main volume back to the amp. The driver handles the ring and explicit
volume operations. Three parts:

1. **The driver keeps the volume.** The amp may forget it when it is unplugged; the driver remembers the volume of the
   last amp with a serial number and restores it for that same amp. Startup, mute transitions and recovery carry silence
   until volume and mute are confirmed. Healthy unmuted gain changes keep audio flowing during the sequential writes,
   with old or requested gain on each channel. A write error closes the gate when it returns.
   Playback starts without waiting for USB control-transfer retries and recovers in place.
2. **WirePlumber sends nothing.** `system/gsx1200-volume.lua` takes the main output out of the list of what
   WirePlumber is about to set. There is no volume in that script, so it cannot have an old one.
3. **Refresh the desktop's copy.** `system/gsx1200-refresh.lua` notices when a program has left too early and
   makes PipeWire ask the card again. It never touches a volume either. Without it only the number would be old.

These fixes remove the stale-main-volume writeback path. They are not an absolute loudness guarantee:
startup saved state, packets already queued before a fault, firmware behavior and stock-driver fallback have
separate limits. See the [README](../README.md), including the required physically-silent first stock boot.
The cache workaround uses a microphone latency marker; custom latency needs the documented opt-out.

## Regression evidence

`tests/vm/test_volume.py` replugs, switches, restarts and suspends over and over in a test machine that is short of
processor time, with an amp that answers late, while music plays. It reads the complete log of what the amp was told:
one value louder than before, for one millisecond, is a failure. With the first version (`tests/vm/old/`) it fails in 30
of 100 cycles, 24 of them louder. The numbers for the present version are in [tests/README.md](../tests/README.md).
