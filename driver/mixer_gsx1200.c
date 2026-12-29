// SPDX-License-Identifier: GPL-2.0-only
/*
 * Sennheiser / EPOS GSX 1200 Pro (1395:00a1): volume ring, display and mute
 *
 * Derived from the EPOS GSX 1000 v2 quirk by Andrei Aleksandrov
 * (https://github.com/Aladex/epos-gsx, commit ded62716d8b3, GPL-2.0-only,
 * and the series "ALSA: usb-audio: ... EPOS GSX 1000 v2", v4, 2026-12-11).
 * The volume table, the 2 % ring step and the idea of answering the ring in an
 * input filter are his work.  See CREDITS.md for what was changed here.
 *
 * The ring does not report a direction.  It sends HID Vol+/Vol- until the
 * volume the host writes to Feature Unit 12 matches the ring position.  The
 * display shows that same value on the Windows volume scale.  So the volume
 * is one 0..100 control on the Windows scale, and the ring is answered here,
 * in the driver, instead of by the desktop with its own step size.
 */

#include <linux/device.h>
#include <linux/input.h>
#include <linux/module.h>
#include <linux/refcount.h>
#include <linux/sched.h>
#include <linux/slab.h>
#include <linux/spinlock.h>
#include <linux/string.h>
#include <linux/sysfs.h>
#include <linux/usb.h>
#include <linux/usb/audio.h>
#include <linux/workqueue.h>

#include <sound/control.h>
#include <sound/core.h>
#include <sound/tlv.h>

#include "usbaudio.h"
#include "card.h"
#include "mixer.h"
#include "helper.h"
#include "mixer_gsx1200.h"

#define GSX_CTRL_IFNUM		3
#define GSX_STREAM_IFNUM	4	/* the main output, the one the volume is for */
#define GSX_FU_ID		12
#define GSX_VOL_MAX		100
#define GSX_RING_STEP		2	/* one ring detent, as on Windows */
/*
 * -20.1 dB: the loudest an amp may start at when nobody knows what it was set
 * to.  alsactl then restores the volume of the last shutdown a moment later.
 */
#define GSX_VOL_START		26

/* Fast retries are bounded when idle; continuing HID requests may probe slowly. */
#define GSX_RETRIES		8
#define GSX_RETRY_MS		250
#define GSX_IDLE_PROBE_MS	2000

/*
 * The amp looks at its ring about ten times a second.  Then it sends one key
 * press for every step that is missing, 2 ms apart, whether or not it has got an
 * answer to the ones before.  So presses this close together are one question,
 * and a later question must not add to one that has no answer yet.
 */
#define GSX_TURN_MS		30
#define GSX_MUTE_QUIET_MS	250	/* distinguish a later turn from old corrections */

/* Volume per percent in 1/256 dB, as written by the Windows inbox driver */
static const s16 gsx_vol_table[GSX_VOL_MAX + 1] = {
	-18944, -15718, -13978, -12781, -11866, -11126, -10505, -9969, -9498, -9078,
	-8699, -8354, -8037, -7743, -7471, -7216, -6977, -6751, -6538, -6336,
	-6144, -5961, -5787, -5620, -5459, -5305, -5157, -5014, -4877, -4744,
	-4615, -4491, -4370, -4253, -4140, -4029, -3922, -3818, -3716, -3617,
	-3520, -3426, -3334, -3244, -3156, -3070, -2986, -2904, -2823, -2744,
	-2667, -2591, -2517, -2444, -2372, -2301, -2232, -2164, -2098, -2032,
	-1967, -1904, -1841, -1780, -1719, -1660, -1601, -1543, -1486, -1430,
	-1375, -1320, -1266, -1213, -1161, -1109, -1058, -1008, -958, -909,
	-860, -812, -765, -718, -672, -627, -582, -537, -493, -449,
	-406, -364, -321, -280, -238, -198, -157, -117, -78, -38,
	0,
};

/*
 * dB scale of the table above, a piecewise fit within 0.13 dB.  alsa-lib
 * limits a DB_RANGE to 256 bytes, so it cannot have one item per step.
 *
 * PipeWire must be told to ignore it (ACP_IGNORE_DB, see system/), or it maps
 * the desktop percent through it and the display shows another number.  It is
 * still worth having: without a dB scale "alsactl init" would start the amp at
 * a loud 75 % instead of -20 dB.
 */
static const DECLARE_TLV_DB_RANGE(gsx_vol_tlv,
	0, 1, TLV_DB_SCALE_ITEM(-7400, 1260, 0),
	2, 3, TLV_DB_SCALE_ITEM(-5460, 467, 0),
	4, 6, TLV_DB_SCALE_ITEM(-4624, 266, 0),
	7, 10, TLV_DB_SCALE_ITEM(-3885, 165, 0),
	11, 16, TLV_DB_SCALE_ITEM(-3251, 107, 0),
	17, 24, TLV_DB_SCALE_ITEM(-2627, 72, 0),
	25, 36, TLV_DB_SCALE_ITEM(-2060, 49, 0),
	37, 51, TLV_DB_SCALE_ITEM(-1481, 34, 0),
	52, 73, TLV_DB_SCALE_ITEM(-971, 24, 0),
	74, 100, TLV_DB_SCALE_ITEM(-442, 17, 0),
);

/*
 * The volume of the amp that was unplugged last.  After power-on an amp has a
 * volume of its own; plugged in again it gets back what it had, before any
 * sound can play.  The serial number tells whether it is the same amp.
 */
static DEFINE_MUTEX(gsx_kept_lock);
static struct {
	bool valid;
	bool muted;
	unsigned int value;
	char serial[64];
} gsx_kept;

static void gsx_mixer_disconnect(struct usb_mixer_interface *mixer);

/* Where the volume comes from */
enum gsx_origin {
	GSX_STARTING,		/* only a careful start, nobody has set it yet */
	GSX_FROM_ALSACTL,	/* the volume of the last shutdown */
	GSX_AMBIGUOUS,		/* may be retained or the firmware's -20 dB default */
	GSX_CHOSEN,		/* by a person, now or before it was unplugged */
};

struct gsx {
	struct usb_mixer_elem_list vol;		/* volume control */
	struct usb_mixer_elem_list sw;		/* mute switch */
	struct snd_usb_audio *chip;
	refcount_t refs;			/* the mixer and each control */

	struct mutex lock;			/* the next ones, and the writes */
	unsigned int value;			/* 0..GSX_VOL_MAX */
	unsigned int taken;			/* the last value the amp took */
	u32 ring_sequence;			/* 24-bit OSD sequence, under lock */
	bool muted;				/* what the user asked for */
	enum gsx_origin origin;
	bool vol_synced;			/* the amp holds value */
	bool mute_synced;			/* the amp holds mute_sent */
	bool mute_sent;
	unsigned int retries;
	int ring_sent;				/* what of ring_steps is in value */
	unsigned long ring_sent_since;		/* and to which question it belongs */

	struct delayed_work work;

	spinlock_t ring_lock;			/* everything below */
	bool ring_pressed;			/* since the work looked last */
	int ring_steps;				/* the question: from taken so far */
	unsigned long ring_since;		/* when it was asked, in jiffies */
	unsigned long ring_deaf;		/* ignore the ring until then */
	unsigned long ring_last;		/* most recent report or explicit mute */
	bool ring_mute_guard;			/* old corrections must not end mute */
	bool ring_osd_guard;			/* old corrections must not flash the OSD */
	unsigned long ring_osd_after;		/* quiet recovery/desktop-write boundary */
	bool ring_retry_wait;			/* corrections share the current retry budget */
	bool ring_idle;				/* fast retries exhausted without playback */
	unsigned long ring_probe_after;		/* earliest input-driven recovery probe */

	struct input_handler ih;
	struct input_device_id id_table[2];
	bool ih_registered;
};

/*
 * alsactl sets every new sound card to the volume of the last shutdown: once from
 * a udev rule, and once more from alsa-restore.service while the computer starts,
 * at a time nobody can predict.  That is right when nothing better is known.  But
 * it can be much louder than the volume the amp had a minute ago, before it was
 * unplugged or the computer crashed.  So what a person has chosen stays.  To look
 * at the name of the program is not pretty, but it does not depend on the order
 * in which udev, systemd and the login do their work.
 *
 * Returns true if this write must be left out.
 */
static bool gsx_note_origin(struct gsx *gsx, unsigned int value, bool muted)
{
	lockdep_assert_held(&gsx->lock);

	if (strcmp(current->comm, "alsactl")) {
		gsx->origin = GSX_CHOSEN;
		return false;
	}
	if (gsx->origin == GSX_CHOSEN)
		return true;
	if (gsx->origin == GSX_AMBIGUOUS)
		return value > gsx->value || (gsx->muted && !muted);
	gsx->origin = GSX_FROM_ALSACTL;
	return false;
}

static void gsx_put(struct gsx *gsx)
{
	if (!refcount_dec_and_test(&gsx->refs))
		return;
	mutex_destroy(&gsx->lock);
	kfree(gsx);
}

static int gsx_write(struct gsx *gsx, u8 selector, u8 channel, void *data, u16 size)
{
	struct usb_device *dev = gsx->chip->dev;
	int err;

	err = snd_usb_ctl_msg(dev, usb_sndctrlpipe(dev, 0), UAC_SET_CUR,
			      USB_RECIP_INTERFACE | USB_TYPE_CLASS | USB_DIR_OUT,
			      (selector << 8) | channel,
			      (GSX_FU_ID << 8) | GSX_CTRL_IFNUM, data, size);
	if (err < 0)
		return err;
	return err == size ? 0 : -EIO;
}

static int gsx_read(struct gsx *gsx, u8 selector, u8 channel, void *data, u16 size)
{
	struct usb_device *dev = gsx->chip->dev;
	int err;

	err = snd_usb_ctl_msg(dev, usb_rcvctrlpipe(dev, 0), UAC_GET_CUR,
			      USB_RECIP_INTERFACE | USB_TYPE_CLASS | USB_DIR_IN,
			      (selector << 8) | channel,
			      (GSX_FU_ID << 8) | GSX_CTRL_IFNUM, data, size);
	if (err < 0)
		return err;
	return err == size ? 0 : -EIO;
}

/* Channel 1, then 2, as Windows does, and never the master channel */
static int gsx_write_volume(struct gsx *gsx)
{
	__le16 vol = cpu_to_le16((u16)gsx_vol_table[gsx->value]);
	unsigned long start = jiffies;
	int ch, err;

	for (ch = 1; ch <= 2; ch++) {
		err = gsx_write(gsx, UAC_FU_VOLUME, ch, &vol, sizeof(vol));
		if (err < 0)
			return err;
	}
	gsx->vol_synced = true;
	gsx->taken = gsx->value;

	/* the ring has its answer, but the hand on it may have gone on */
	guard(spinlock_irq)(&gsx->ring_lock);
	if (gsx->ring_since == gsx->ring_sent_since)
		gsx->ring_steps -= gsx->ring_sent;
	else
		gsx->ring_steps = 0;
	if (!gsx->ring_steps)
		gsx->ring_pressed = false;
	gsx->ring_since = start;
	/* a late answer: it may be asking again just now, with the old volume in mind */
	if (time_after(jiffies, gsx->ring_sent_since + msecs_to_jiffies(GSX_TURN_MS)))
		gsx->ring_deaf = jiffies + msecs_to_jiffies(GSX_TURN_MS);
	gsx->ring_sent = 0;
	return 0;
}

/* Has a program opened the main output? */
static bool gsx_in_use(struct snd_usb_audio *chip)
{
	const struct audioformat *fmt;
	struct snd_usb_stream *as;

	list_for_each_entry(as, &chip->pcm_list, list) {
		fmt = READ_ONCE(as->substream[SNDRV_PCM_STREAM_PLAYBACK].cur_audiofmt);
		if (fmt && fmt->iface == GSX_STREAM_IFNUM)
			return true;
	}
	return false;
}

/*
 * One atomic, chip-owned snapshot: sequence[31:8], mute[7], percent[6:0].
 * Readers may outlive the mixer. Sequence 0 cancels a pending display; no
 * deferred publication survives a desktop write, fault, suspend or unplug.
 */
static void gsx_ring_event(struct gsx *gsx, bool publish)
{
	struct snd_usb_audio *chip = gsx->chip;
	struct usb_interface *intf;
	u32 event = 0;

	if (publish) {
		gsx->ring_sequence = (gsx->ring_sequence % 0xffffff) + 1;
		event = (gsx->ring_sequence << 8) |
			((gsx->muted || !gsx->value) ? 0x80 : 0) | gsx->value;
	} else {
		scoped_guard(spinlock_irq, &gsx->ring_lock) {
			gsx->ring_osd_guard = true;
			gsx->ring_osd_after = jiffies + msecs_to_jiffies(GSX_MUTE_QUIET_MS);
		}
	}
	if (event == READ_ONCE(chip->gsx1200_ring_event))
		return;
	WRITE_ONCE(chip->gsx1200_ring_event, event);
	intf = usb_ifnum_to_if(chip->dev, GSX_CTRL_IFNUM);
	if (intf)
		sysfs_notify(&intf->dev.kobj, NULL, "gsx1200_ring_event");
}

/* For everybody who wants to know why there is no sound, see gsx1200_ready */
static void gsx_tell(struct gsx *gsx, int err)
{
	struct snd_usb_audio *chip = gsx->chip;
	struct usb_interface *intf = usb_ifnum_to_if(chip->dev, GSX_CTRL_IFNUM);

	if (err)
		usb_audio_err_ratelimited(chip, "GSX 1200: no sound, the amp does not take the volume: %d\n",
					  err);
	WRITE_ONCE(chip->gsx1200_refused, err != 0);
	if (intf)
		sysfs_notify(&intf->dev.kobj, NULL, "gsx1200_ready");
}

static int gsx_write_mute(struct gsx *gsx, bool mute)
{
	u8 value = mute;
	int err;

	/* After a failed write the amp may hold either state. */
	gsx->mute_synced = false;
	err = gsx_write(gsx, UAC_FU_MUTE, 0, &value, sizeof(value));
	if (!err) {
		gsx->mute_sent = mute;
		gsx->mute_synced = true;
	}
	return err;
}

/*
 * Bring the amp in line with value and muted: the volume first, then the mute
 * if it changes, as Windows does.  At 0 % the amp is muted as well, because the
 * lowest volume is still audible, and the display then shows "--".
 *
 * Startup, mute transitions and recovery stay silent until both controls are
 * confirmed. An already-playing, confirmed-unmuted amp keeps its PCM during
 * ordinary gain changes, otherwise every ring step inserts a gap. The two
 * channels can briefly hold the old or requested gain while USB is pending.
 * Any failed transfer closes the gate before mute handling or retry; packets
 * already submitted to USB cannot be recalled.
 *
 * The caller keeps the device awake.  Lock order: that reference first, then
 * gsx->lock, because waking the device ends up in gsx_resume().
 */
static void gsx_sync(struct gsx *gsx)
{
	bool mute = gsx->muted || !gsx->value;
	struct snd_usb_audio *chip = gsx->chip;
	bool was_ready = READ_ONCE(chip->gsx1200_ready);
	int err = 0, mute_err = 0;

	lockdep_assert_held(&gsx->lock);

	if (mute || !gsx->mute_synced || gsx->mute_sent)
		WRITE_ONCE(chip->gsx1200_ready, false);

	if (!gsx->vol_synced) {
		err = gsx_write_volume(gsx);
		if (err)
			WRITE_ONCE(chip->gsx1200_ready, false);
	}

	/* a mute does not wait for the volume, but it never ends without it */
	if ((mute || !err) && (!gsx->mute_synced || gsx->mute_sent != mute))
		mute_err = gsx_write_mute(gsx, mute);

	err = err ?: mute_err;
	if (!err) {
		scoped_guard(spinlock_irq, &gsx->ring_lock) {
			/* Confirmation can follow a long timeout. Measure the quiet
			 * boundary from recovery, not from the original failure. */
			if (!was_ready && gsx->ring_osd_guard)
				gsx->ring_osd_after = jiffies + msecs_to_jiffies(GSX_MUTE_QUIET_MS);
			gsx->ring_retry_wait = false;
			gsx->ring_idle = false;
		}
		WRITE_ONCE(chip->gsx1200_ready, true);
		if (chip->gsx1200_refused)
			gsx_tell(gsx, 0);
		return;
	}
	gsx_ring_event(gsx, false);
	if (err == -ENODEV || err == -ESHUTDOWN)
		return;

	if (!chip->gsx1200_refused)
		gsx_tell(gsx, err);
	scoped_guard(spinlock_irq, &gsx->ring_lock)
		gsx->ring_retry_wait = true;

	/* In addition to sending silence, try hardware mute on exhaustion.
	 * Recovery writes both channels before removing this temporary mute. */
	if (gsx->retries == 1 && !mute)
		gsx_write_mute(gsx, true);

	/* right after waking up the amp may not be ready yet: try again soon */
	if (gsx->retries)
		gsx->retries--;
	else if (!gsx_in_use(chip)) {
		scoped_guard(spinlock_irq, &gsx->ring_lock) {
			gsx->ring_idle = true;
			gsx->ring_probe_after = jiffies + msecs_to_jiffies(GSX_IDLE_PROBE_MS);
		}
		return;
	}
	mod_delayed_work(system_freezable_wq, &gsx->work, msecs_to_jiffies(GSX_RETRY_MS));
}

/* Somebody or something wants a volume now */
static void gsx_sync_new(struct gsx *gsx)
{
	gsx->retries = GSX_RETRIES;
	scoped_guard(spinlock_irq, &gsx->ring_lock) {
		gsx->ring_retry_wait = false;
		gsx->ring_idle = false;
	}
	gsx_sync(gsx);
}

/* A new amp, or one that falls asleep: it may have any volume, so silence at once */
static void gsx_unknown(struct gsx *gsx)
{
	gsx_ring_event(gsx, false);
	WRITE_ONCE(gsx->chip->gsx1200_ready, false);
	gsx->vol_synced = false;
	gsx->mute_synced = false;
}

/* Takes over what the ring asked.  Returns true if there was something new. */
static bool gsx_take_ring_steps(struct gsx *gsx)
{
	int value = gsx->taken;
	int steps;
	bool may_unmute, stale;

	lockdep_assert_held(&gsx->lock);

	scoped_guard(spinlock_irq, &gsx->ring_lock) {
		if (!gsx->ring_pressed)
			return false;
		gsx->ring_pressed = false;
		steps = gsx->ring_steps;
		/* Backoff can outlive the burst that requested a louder level.
		 * Answer with the confirmed level until a fresh correction arrives. */
		stale = gsx->ring_retry_wait && steps > 0 &&
			time_after(jiffies, gsx->ring_since + msecs_to_jiffies(GSX_TURN_MS));
		gsx->ring_sent = steps;
		gsx->ring_sent_since = gsx->ring_since;
		may_unmute = !gsx->ring_mute_guard;
	}

	/* the display only has even numbers and rounds odd ones up */
	if (steps)
		value = clamp(value + (value & 1) + steps * GSX_RING_STEP,
			      0, GSX_VOL_MAX);
	if (stale) {
		__le16 left, right;
		unsigned int ceiling = gsx->taken, i;

		/* A timed-out transfer may have applied on one side. Do not
		 * raise either side above the louder hardware level on stale
		 * evidence, but do not undo a level the amp already accepted. */
		if (!gsx_read(gsx, UAC_FU_VOLUME, 1, &left, sizeof(left)) &&
		    !gsx_read(gsx, UAC_FU_VOLUME, 2, &right, sizeof(right))) {
			s16 now = max((s16)le16_to_cpu(left), (s16)le16_to_cpu(right));

			ceiling = 0;
			for (i = 0; i <= GSX_VOL_MAX; i++)
				if (gsx_vol_table[i] <= now)
					ceiling = i;
		}
		value = min(value, (int)ceiling);
	}
	WRITE_ONCE(gsx->value, value);
	/* turning up ends mute, turning down does not (Windows) */
	if (steps > 0 && may_unmute)
		WRITE_ONCE(gsx->muted, false);
	gsx->origin = GSX_CHOSEN;
	/* the ring waits for an answer: write even if unchanged */
	gsx->vol_synced = false;
	return true;
}

/* Somebody has set another volume, so what the ring asked before is over */
static void gsx_drop_ring_steps(struct gsx *gsx)
{
	lockdep_assert_held(&gsx->lock);

	guard(spinlock_irq)(&gsx->ring_lock);
	gsx->ring_pressed = false;
	gsx->ring_steps = 0;
	gsx->ring_sent = 0;
	gsx->ring_sent_since = jiffies;
}

/* Answers the ring, and repeats a write that failed */
static void gsx_work(struct work_struct *work)
{
	struct gsx *gsx = container_of(to_delayed_work(work), struct gsx, work);
	struct snd_usb_audio *chip = gsx->chip;
	bool vol_changed, sw_changed;
	struct usb_interface *intf;

	if (atomic_read(&chip->shutdown))
		return;

	/*
	 * Not snd_usb_lock: this work is not synchronized with probe and resume,
	 * which raise chip->active without taking runtime PM references, so
	 * snd_usb_autoresume() could pair with a put it never got.  Removal
	 * cancels the work before the mixer goes away.
	 */
	intf = usb_ifnum_to_if(chip->dev, GSX_CTRL_IFNUM);
	if (!intf)
		return;
	if (usb_autopm_get_interface(intf) < 0) {
		/* Input consumed idle eligibility when it queued this probe.
		 * A passing PM failure must not strand every later ring report. */
		scoped_guard(spinlock_irq, &gsx->ring_lock) {
			if (gsx->ring_retry_wait) {
				gsx->ring_idle = true;
				gsx->ring_probe_after = jiffies + msecs_to_jiffies(GSX_IDLE_PROBE_MS);
			}
		}
		return;
	}

	scoped_guard(mutex, &gsx->lock) {
		unsigned int value = gsx->value;
		bool muted = gsx->muted;
		bool fresh = gsx->vol_synced && gsx->mute_synced &&
			     !READ_ONCE(gsx->ring_retry_wait) &&
			     !READ_ONCE(gsx->ring_osd_guard);
		bool ring = gsx_take_ring_steps(gsx);

		if (ring && !READ_ONCE(gsx->ring_retry_wait))
			gsx_sync_new(gsx);
		else
			gsx_sync(gsx);
		vol_changed = value != gsx->value;
		sw_changed = muted != gsx->muted;
		if (ring && fresh && (vol_changed || sw_changed) &&
		    gsx->vol_synced && gsx->mute_synced &&
		    !atomic_read(&chip->shutdown))
			gsx_ring_event(gsx, true);
	}

	usb_autopm_put_interface(intf);

	if (vol_changed)
		snd_ctl_notify(chip->card, SNDRV_CTL_EVENT_MASK_VALUE,
			       &gsx->vol.kctl->id);
	if (sw_changed)
		snd_ctl_notify(chip->card, SNDRV_CTL_EVENT_MASK_VALUE,
			       &gsx->sw.kctl->id);
}

static void gsx_suspend(struct usb_mixer_interface *mixer)
{
	struct gsx *gsx = mixer->private_data;

	guard(mutex)(&gsx->lock);
	gsx_unknown(gsx);
}

/* Called by usb_audio_resume(), also after a reset */
static int gsx_resume(struct usb_mixer_elem_list *list)
{
	struct gsx *gsx = container_of(list, struct gsx, vol);

	/* resume holds chip->active, so this does not wake the device again */
	CLASS(snd_usb_lock, pm)(gsx->chip);
	if (pm.err < 0)
		return 0;

	guard(mutex)(&gsx->lock);
	gsx_sync_new(gsx);
	return 0;
}

static void gsx_dump(struct snd_info_buffer *buffer, struct usb_mixer_elem_list *list)
{
	struct gsx *gsx = container_of(list, struct gsx, vol);

	guard(mutex)(&gsx->lock);
	snd_iprintf(buffer, "    GSX 1200: volume=%u muted=%d amp-muted=%d in-sync=%d silent=%d\n",
		    gsx->value, gsx->muted, gsx->mute_sent,
		    gsx->vol_synced && gsx->mute_synced, !READ_ONCE(gsx->chip->gsx1200_ready));
}

static int gsx_vol_info(struct snd_kcontrol *kctl, struct snd_ctl_elem_info *uinfo)
{
	uinfo->type = SNDRV_CTL_ELEM_TYPE_INTEGER;
	uinfo->count = 1;
	uinfo->value.integer.min = 0;
	uinfo->value.integer.max = GSX_VOL_MAX;
	uinfo->value.integer.step = 1;
	return 0;
}

static int gsx_vol_get(struct snd_kcontrol *kctl, struct snd_ctl_elem_value *uval)
{
	struct gsx *gsx = snd_kcontrol_chip(kctl);

	uval->value.integer.value[0] = READ_ONCE(gsx->value);
	return 0;
}

static int gsx_sw_get(struct snd_kcontrol *kctl, struct snd_ctl_elem_value *uval)
{
	struct gsx *gsx = snd_kcontrol_chip(kctl);

	uval->value.integer.value[0] = !READ_ONCE(gsx->muted);
	return 0;
}

static int gsx_vol_put(struct snd_kcontrol *kctl, struct snd_ctl_elem_value *uval)
{
	struct gsx *gsx = snd_kcontrol_chip(kctl);
	long value = uval->value.integer.value[0];
	bool changed;

	if (value < 0 || value > GSX_VOL_MAX)
		return -EINVAL;

	CLASS(snd_usb_lock, pm)(gsx->chip);
	if (pm.err < 0)
		return pm.err;

	guard(mutex)(&gsx->lock);
	if (gsx_note_origin(gsx, value, gsx->muted))
		return 0;
	gsx_ring_event(gsx, false);
	changed = value != gsx->value;
	if (changed) {
		WRITE_ONCE(gsx->value, value);
		gsx->vol_synced = false;
		gsx_drop_ring_steps(gsx);
	}
	/* no error if the amp is not ready: it is tried again, and everybody is told now */
	gsx_sync_new(gsx);
	return changed;
}

static int gsx_sw_put(struct snd_kcontrol *kctl, struct snd_ctl_elem_value *uval)
{
	struct gsx *gsx = snd_kcontrol_chip(kctl);
	bool muted = !uval->value.integer.value[0];
	bool changed;

	CLASS(snd_usb_lock, pm)(gsx->chip);
	if (pm.err < 0)
		return pm.err;

	guard(mutex)(&gsx->lock);
	if (gsx_note_origin(gsx, gsx->value, muted))
		return 0;
	gsx_ring_event(gsx, false);
	scoped_guard(spinlock_irq, &gsx->ring_lock) {
		gsx->ring_mute_guard = muted;
		gsx->ring_last = jiffies;
	}
	changed = muted != gsx->muted;
	WRITE_ONCE(gsx->muted, muted);
	gsx_sync_new(gsx);
	return changed;
}

static const struct snd_kcontrol_new gsx_vol_control = {
	.iface = SNDRV_CTL_ELEM_IFACE_MIXER,
	.name = "PCM Playback Volume",
	.access = SNDRV_CTL_ELEM_ACCESS_READWRITE | SNDRV_CTL_ELEM_ACCESS_TLV_READ,
	.info = gsx_vol_info,
	.get = gsx_vol_get,
	.put = gsx_vol_put,
	.tlv = { .p = gsx_vol_tlv },
};

static const struct snd_kcontrol_new gsx_sw_control = {
	.iface = SNDRV_CTL_ELEM_IFACE_MIXER,
	.name = "PCM Playback Switch",
	.info = snd_ctl_boolean_mono_info,
	.get = gsx_sw_get,
	.put = gsx_sw_put,
};

/*
 * The volume to start with.  In no case louder than what the amp has now, unless
 * this very amp was louder before it was unplugged.
 */
static void gsx_first_value(struct gsx *gsx)
{
	const char *serial = gsx->chip->dev->serial;
	unsigned int i, value = 0;
	__le16 left, right;
	u8 mute = 0;
	s16 now;

	scoped_guard(mutex, &gsx_kept_lock) {
		if (gsx_kept.valid && serial && !strcmp(gsx_kept.serial, serial)) {
			gsx->value = gsx_kept.value;
			gsx->muted = gsx_kept.muted;
			gsx->origin = GSX_CHOSEN;
			return;
		}
	}

	if (!gsx_read(gsx, UAC_FU_VOLUME, 1, &left, sizeof(left)) &&
	    !gsx_read(gsx, UAC_FU_VOLUME, 2, &right, sizeof(right)) &&
	    !gsx_read(gsx, UAC_FU_MUTE, 0, &mute, sizeof(mute))) {
		now = min((s16)le16_to_cpu(left), (s16)le16_to_cpu(right));
		/*
		 * Keep a retained level, rounding down if the stock driver set
		 * it in whole dB. ALSA init must not raise it when the new card
		 * name has no saved state. At power-on the amp can report -1 dB;
		 * 0 dB may come from the stock driver's probe. Neither proves a
		 * chosen value, so allow restore from this driver's saved state.
		 */
		if (now == -20 * 256)
			gsx->origin = GSX_AMBIGUOUS;
		else if (now < 0 && now != -256)
			gsx->origin = GSX_CHOSEN;
		for (i = 0; i <= (gsx->origin == GSX_CHOSEN ? GSX_VOL_MAX : GSX_VOL_START); i++) {
			if (gsx_vol_table[i] <= now)
				value = i;
		}
	}
	gsx->value = value;
	gsx->muted = mute && value;		/* at 0 % it is muted anyway */
}

static void gsx_keep_value(struct gsx *gsx)
{
	const char *serial = gsx->chip->dev->serial;

	/* without a serial number the next amp could be any other one */
	if (gsx->origin == GSX_STARTING || !serial || !*serial ||
	    strlen(serial) >= sizeof(gsx_kept.serial))
		return;
	guard(mutex)(&gsx_kept_lock);
	gsx_kept.value = gsx->value;
	gsx_kept.muted = gsx->muted;
	strscpy(gsx_kept.serial, serial);
	gsx_kept.valid = true;
}

static struct gsx *gsx_of(struct snd_usb_audio *chip)
{
	struct usb_mixer_interface *mixer;

	list_for_each_entry(mixer, &chip->mixer_list, list) {
		if (mixer->private_free == gsx_mixer_disconnect)
			return mixer->private_data;
	}
	return NULL;
}

/*
 * Called for every sound that is about to start.  While the amp does not take
 * the volume, the sound starts with silence and has it as soon as the amp has
 * the volume.  An error would be no help: after one nobody starts the sound
 * again.  The caller holds snd_usb_lock, so the mixer stays.
 */
int snd_gsx1200_start(struct snd_usb_substream *subs)
{
	struct snd_usb_audio *chip = subs->stream->chip;
	struct gsx *gsx;

	if (subs->cur_audiofmt->iface != GSX_STREAM_IFNUM)
		return 0;

	gsx = gsx_of(chip);
	if (!gsx)
		return -EIO;

	/* not here, a control transfer can take five seconds */
	if (!READ_ONCE(chip->gsx1200_ready))
		mod_delayed_work(system_freezable_wq, &gsx->work, 0);
	return 0;
}

/* Called for every packet of sound, in any context: must it be silence? */
bool snd_gsx1200_silent(struct snd_usb_endpoint *ep)
{
	return ep->iface == GSX_STREAM_IFNUM && !READ_ONCE(ep->chip->gsx1200_ready);
}

/*
 * /sys/bus/usb/devices/.../gsx1200_ready: latched volume-write health, not the
 * instantaneous PCM gate.  0 means a refused write or disconnected ALSA card.
 * A change wakes up poll().
 */
static ssize_t gsx1200_ready_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct snd_usb_audio *chip = dev_get_drvdata(dev);

	/* The other interface can tear down the mixer while this file is open. */
	return sysfs_emit(buf, "%d\n", !atomic_read(&chip->shutdown) &&
			  !READ_ONCE(chip->gsx1200_refused));
}
static DEVICE_ATTR_RO(gsx1200_ready);

/* "sequence percent muted\n"; zero sequence is a baseline/invalidation only. */
static ssize_t gsx1200_ring_event_show(struct device *dev, struct device_attribute *attr, char *buf)
{
	struct snd_usb_audio *chip = dev_get_drvdata(dev);
	u32 event = READ_ONCE(chip->gsx1200_ring_event);

	if (atomic_read(&chip->shutdown))
		event = 0;
	return sysfs_emit(buf, "%u %u %u\n", event >> 8, event & 0x7f, (event >> 7) & 1);
}
static DEVICE_ATTR_RO(gsx1200_ring_event);

static umode_t gsx_attr_visible(struct kobject *kobj, struct attribute *attr, int n)
{
	struct device *dev = kobj_to_dev(kobj);

	if (to_usb_interface(dev)->cur_altsetting->desc.bInterfaceNumber != GSX_CTRL_IFNUM ||
	    dev_get_drvdata(dev) == USB_AUDIO_IFACE_UNUSED)
		return 0;
	return attr->mode;
}

static struct attribute *gsx_attrs[] = {
	&dev_attr_gsx1200_ready.attr,
	&dev_attr_gsx1200_ring_event.attr,
	NULL
};

static const struct attribute_group gsx_group = {
	.attrs = gsx_attrs,
	.is_visible = gsx_attr_visible,
};

/* The USB core adds them after probe() and takes them away before disconnect() */
const struct attribute_group *snd_gsx1200_groups[] = {
	&gsx_group,
	NULL
};

/*
 * A key press of the ring.  Returns true if there is something to answer.  To
 * ignore one is always safe, because the amp asks again until the volume fits.
 */
static bool gsx_ring_press(struct gsx *gsx, int step)
{
	bool probe = false;

	guard(spinlock_irqsave)(&gsx->ring_lock);
	/* Corrections and new detents are indistinguishable during a fault.
	 * Continuing input gets one probe per two seconds after idle exhaustion,
	 * not another fast retry budget. No input means no wakeups. */
	if (gsx->ring_idle && !time_before(jiffies, gsx->ring_probe_after)) {
		gsx->ring_idle = false;
		probe = true;
	}
	if (gsx->ring_mute_guard && !gsx->ring_retry_wait &&
	    time_after(jiffies, gsx->ring_last + msecs_to_jiffies(GSX_MUTE_QUIET_MS)))
		gsx->ring_mute_guard = false;
	/* OSD eligibility is separate from gain handling. A fault's corrective
	 * reports or input queued before a desktop write must stay invisible.
	 * No timer: the first later press after a quiet interval clears this. */
	if (gsx->ring_osd_guard && !gsx->ring_retry_wait &&
	    READ_ONCE(gsx->chip->gsx1200_ready) &&
	    !gsx->ring_pressed && !gsx->ring_steps &&
	    time_after(jiffies, gsx->ring_osd_after) &&
	    time_after(jiffies, gsx->ring_last + msecs_to_jiffies(GSX_MUTE_QUIET_MS)))
		gsx->ring_osd_guard = false;
	gsx->ring_last = jiffies;
	if (time_before(jiffies, gsx->ring_deaf))
		return false;
	gsx->ring_pressed = true;
	/*
	 * Later: the same question once more, or has the ring been turned on?
	 * That cannot be told, so "louder" starts anew and "quieter" just stays.
	 */
	if (time_after(jiffies, gsx->ring_since + msecs_to_jiffies(GSX_TURN_MS))) {
		if (gsx->ring_steps < 0)
			return probe || !gsx->ring_retry_wait;
		gsx->ring_steps = 0;
		gsx->ring_since = jiffies;
	}
	gsx->ring_steps = clamp(gsx->ring_steps + step, -GSX_VOL_MAX / GSX_RING_STEP,
				GSX_VOL_MAX / GSX_RING_STEP);
	return probe || !gsx->ring_retry_wait;
}

/* Runs in atomic context; the USB writes need process context */
static bool gsx_ih_filter(struct input_handle *handle, unsigned int type,
			  unsigned int code, int value)
{
	struct gsx *gsx = container_of(handle->handler, struct gsx, ih);

	if (type != EV_KEY || (code != KEY_VOLUMEUP && code != KEY_VOLUMEDOWN))
		return false;

	/* act on presses only; swallow releases as well */
	if (value == 1 && gsx_ring_press(gsx, code == KEY_VOLUMEUP ? 1 : -1))
		/* freezable, so it does not run across system suspend/resume */
		mod_delayed_work(system_freezable_wq, &gsx->work, 0);
	return true;
}

/* Only the ring of this very amp, not another keyboard or a second amp */
static bool gsx_ih_match(struct input_handler *handler, struct input_dev *dev)
{
	struct gsx *gsx = container_of(handler, struct gsx, ih);
	struct device *parent;

	for (parent = dev->dev.parent; parent; parent = parent->parent) {
		if (parent == &gsx->chip->dev->dev)
			return true;
	}
	return false;
}

static int gsx_ih_connect(struct input_handler *handler, struct input_dev *dev,
			  const struct input_device_id *id)
{
	struct input_handle *handle;
	int err;

	handle = kzalloc(sizeof(*handle), GFP_KERNEL);
	if (!handle)
		return -ENOMEM;

	handle->dev = dev;
	handle->handler = handler;
	handle->name = handler->name;

	err = input_register_handle(handle);
	if (err)
		goto err_free;

	err = input_open_device(handle);
	if (err)
		goto err_unregister;

	return 0;

err_unregister:
	input_unregister_handle(handle);
err_free:
	kfree(handle);
	return err;
}

static void gsx_ih_disconnect(struct input_handle *handle)
{
	input_close_device(handle);
	input_unregister_handle(handle);
	kfree(handle);
}

static void gsx_ih_register(struct gsx *gsx)
{
	struct input_device_id *id = &gsx->id_table[0];
	int err;

	id->flags = INPUT_DEVICE_ID_MATCH_VENDOR | INPUT_DEVICE_ID_MATCH_PRODUCT |
		    INPUT_DEVICE_ID_MATCH_EVBIT | INPUT_DEVICE_ID_MATCH_KEYBIT;
	id->vendor = USB_ID_VENDOR(gsx->chip->usb_id);
	id->product = USB_ID_PRODUCT(gsx->chip->usb_id);
	id->evbit[BIT_WORD(EV_KEY)] = BIT_MASK(EV_KEY);
	id->keybit[BIT_WORD(KEY_VOLUMEUP)] = BIT_MASK(KEY_VOLUMEUP);

	gsx->ih.filter = gsx_ih_filter;
	gsx->ih.match = gsx_ih_match;
	gsx->ih.connect = gsx_ih_connect;
	gsx->ih.disconnect = gsx_ih_disconnect;
	gsx->ih.name = "snd-usb-gsx1200-ring";
	gsx->ih.id_table = gsx->id_table;

	err = input_register_handler(&gsx->ih);
	if (err)
		usb_audio_warn(gsx->chip, "GSX 1200: cannot handle the ring: %d\n", err);
	else
		gsx->ih_registered = true;
}

/*
 * Called once by snd_usb_mixer_disconnect(), when no control access is running
 * any more.  The controls may live on while a program keeps the card open.
 */
static void gsx_mixer_disconnect(struct usb_mixer_interface *mixer)
{
	struct gsx *gsx = mixer->private_data;

	mixer->private_free = NULL;
	mixer->private_suspend = NULL;
	mixer->private_data = NULL;
	if (gsx->ih_registered)
		input_unregister_handler(&gsx->ih);
	cancel_delayed_work_sync(&gsx->work);
	gsx_ring_event(gsx, false);
	WRITE_ONCE(gsx->chip->gsx1200_ready, false);
	gsx_tell(gsx, 0); /* wake an open reader on a surviving sibling interface */
	gsx_keep_value(gsx);
	gsx_put(gsx);
}

static void gsx_ctl_free(struct snd_kcontrol *kctl)
{
	gsx_put(snd_kcontrol_chip(kctl));
}

static int gsx_add_control(struct gsx *gsx, struct usb_mixer_elem_list *list,
			   const struct snd_kcontrol_new *template)
{
	struct snd_kcontrol *kctl;

	kctl = snd_ctl_new1(template, gsx);
	if (!kctl)
		return -ENOMEM;
	refcount_inc(&gsx->refs);
	kctl->private_free = gsx_ctl_free;
	/* frees the control on failure */
	return snd_usb_mixer_add_list(list, kctl, false);
}

int snd_gsx1200_controls_create(struct usb_mixer_interface *mixer)
{
	struct gsx *gsx;
	int err;

	/* interface 0 is the chat side, which the generic code handles well */
	if (mixer->hostif->desc.bInterfaceNumber != GSX_CTRL_IFNUM)
		return 0;

	gsx = kzalloc(sizeof(*gsx), GFP_KERNEL);
	if (!gsx)
		return -ENOMEM;

	gsx->chip = mixer->chip;
	gsx->vol.mixer = mixer;
	gsx->vol.id = GSX_FU_ID;
	gsx->vol.resume = gsx_resume;
	gsx->vol.dump = gsx_dump;
	gsx->sw.mixer = mixer;
	gsx->sw.id = GSX_FU_ID;
	refcount_set(&gsx->refs, 1);
	mutex_init(&gsx->lock);
	spin_lock_init(&gsx->ring_lock);
	gsx->ring_since = jiffies;
	gsx->ring_deaf = jiffies;
	INIT_DELAYED_WORK(&gsx->work, gsx_work);

	/* from here on the mixer cleans up, also when creating it fails */
	mixer->private_data = gsx;
	mixer->private_free = gsx_mixer_disconnect;
	mixer->private_suspend = gsx_suspend;

	err = gsx_add_control(gsx, &gsx->sw, &gsx_sw_control);
	if (err < 0)
		return err;
	err = gsx_add_control(gsx, &gsx->vol, &gsx_vol_control);
	if (err < 0)
		return err;

	scoped_guard(mutex, &gsx->lock) {
		gsx_first_value(gsx);
		gsx->taken = gsx->value;
		gsx_unknown(gsx);
		gsx_sync_new(gsx);
	}
	gsx_ih_register(gsx);
	usb_audio_info(gsx->chip, "GSX 1200 Pro: volume ring and display handled by the driver\n");
	return 0;
}
