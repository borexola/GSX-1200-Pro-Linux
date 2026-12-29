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

#include <linux/input.h>
#include <linux/module.h>
#include <linux/refcount.h>
#include <linux/slab.h>
#include <linux/usb.h>
#include <linux/usb/audio.h>
#include <linux/workqueue.h>

#include <sound/control.h>
#include <sound/core.h>

#include "usbaudio.h"
#include "mixer.h"
#include "helper.h"
#include "mixer_gsx1200.h"

#define GSX_CTRL_IFNUM		3
#define GSX_FU_ID		12
#define GSX_VOL_MAX		100
#define GSX_RING_STEP		2	/* one ring detent, as on Windows */
/*
 * -20.1 dB: where this amp itself starts after power-on.  PipeWire restores
 * the saved volume a moment later, so start quiet rather than loud.
 */
#define GSX_VOL_DEFAULT		26

#define GSX_RETRY_MS		250
#define GSX_RETRIES		8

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

struct gsx {
	struct usb_mixer_elem_list vol;		/* volume control */
	struct usb_mixer_elem_list sw;		/* mute switch */
	struct snd_usb_audio *chip;
	refcount_t refs;			/* the mixer and each control */

	struct mutex lock;			/* everything below, and the writes */
	unsigned int value;			/* 0..GSX_VOL_MAX */
	bool muted;				/* what the user asked for */
	bool vol_synced;			/* the amp holds value */
	bool mute_synced;			/* the amp holds mute_sent */
	bool mute_sent;
	unsigned int retries;

	struct delayed_work work;
	atomic_t ring_delta;
	atomic_t ring_events;

	struct input_handler ih;
	struct input_device_id id_table[2];
	bool ih_registered;
};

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
	return err < 0 ? err : 0;
}

/*
 * Bring the amp in line with value and muted.  The order is that of Windows:
 * the volume first, channel 1 then 2 (never the master channel), then the mute
 * if it changes.  At 0 % the amp is muted as well, because the lowest volume
 * is still audible, and the display then shows "--".
 *
 * The caller keeps the device awake.  Lock order: that reference first, then
 * gsx->lock, because waking the device ends up in gsx_resume().
 */
static int gsx_sync(struct gsx *gsx)
{
	bool mute = gsx->muted || !gsx->value;
	int ch, err;

	lockdep_assert_held(&gsx->lock);

	if (!gsx->vol_synced) {
		__le16 vol = cpu_to_le16((u16)gsx_vol_table[gsx->value]);

		for (ch = 1; ch <= 2; ch++) {
			err = gsx_write(gsx, UAC_FU_VOLUME, ch, &vol, sizeof(vol));
			if (err < 0)
				goto failed;
		}
		gsx->vol_synced = true;
	}

	if (!gsx->mute_synced || gsx->mute_sent != mute) {
		u8 val = mute;

		/* after a failed write the amp may hold either state */
		gsx->mute_synced = false;
		err = gsx_write(gsx, UAC_FU_MUTE, 0, &val, sizeof(val));
		if (err < 0)
			goto failed;
		gsx->mute_sent = mute;
		gsx->mute_synced = true;
	}

	gsx->retries = GSX_RETRIES;
	return 0;

failed:
	/* right after waking up the amp may not be ready yet: try again soon */
	if (err != -ENODEV && err != -ESHUTDOWN && gsx->retries) {
		gsx->retries--;
		mod_delayed_work(system_freezable_wq, &gsx->work,
				 msecs_to_jiffies(GSX_RETRY_MS));
	}
	return err;
}

/* Answers the ring, and repeats a write that failed */
static void gsx_work(struct work_struct *work)
{
	struct gsx *gsx = container_of(to_delayed_work(work), struct gsx, work);
	struct snd_usb_audio *chip = gsx->chip;
	bool vol_changed = false, sw_changed = false;
	struct usb_interface *intf;
	int delta, value;

	if (atomic_read(&chip->shutdown))
		return;

	/*
	 * Not snd_usb_lock: this work is not synchronized with probe and resume,
	 * which raise chip->active without taking runtime PM references, so
	 * snd_usb_autoresume() could pair with a put it never got.  Removal
	 * cancels the work before the mixer goes away.
	 */
	intf = usb_ifnum_to_if(chip->dev, GSX_CTRL_IFNUM);
	if (!intf || usb_autopm_get_interface(intf) < 0)
		return;

	scoped_guard(mutex, &gsx->lock) {
		if (atomic_xchg(&gsx->ring_events, 0)) {
			delta = atomic_xchg(&gsx->ring_delta, 0);
			value = gsx->value;
			/*
			 * The display only has even numbers and rounds odd ones
			 * up.  Step from the number the user sees.
			 */
			if (delta)
				value = clamp(value + (value & 1) + delta * GSX_RING_STEP,
					      0, GSX_VOL_MAX);
			vol_changed = value != gsx->value;
			WRITE_ONCE(gsx->value, value);
			/* turning up ends mute, turning down does not (Windows) */
			if (delta > 0 && gsx->muted) {
				WRITE_ONCE(gsx->muted, false);
				sw_changed = true;
			}
			/* the ring waits for an answer: write even if unchanged */
			gsx->vol_synced = false;
			gsx->retries = GSX_RETRIES;
		}
		gsx_sync(gsx);
	}

	usb_autopm_put_interface(intf);

	if (vol_changed)
		snd_ctl_notify(chip->card, SNDRV_CTL_EVENT_MASK_VALUE,
			       &gsx->vol.kctl->id);
	if (sw_changed)
		snd_ctl_notify(chip->card, SNDRV_CTL_EVENT_MASK_VALUE,
			       &gsx->sw.kctl->id);
}

/*
 * Called by usb_audio_resume(), also after a reset, when the amp has forgotten
 * its settings.  A failure must not make the resume of the whole card fail;
 * gsx_sync() has scheduled another try.
 */
static int gsx_resume(struct usb_mixer_elem_list *list)
{
	struct gsx *gsx = container_of(list, struct gsx, vol);
	int err;

	/* resume holds chip->active, so this does not wake the device again */
	CLASS(snd_usb_lock, pm)(gsx->chip);
	if (pm.err < 0)
		return 0;

	guard(mutex)(&gsx->lock);
	gsx->vol_synced = false;
	gsx->mute_synced = false;
	gsx->retries = GSX_RETRIES;
	err = gsx_sync(gsx);
	if (err < 0)
		usb_audio_dbg(gsx->chip, "GSX 1200: volume not restored yet: %d\n", err);
	return 0;
}

static void gsx_dump(struct snd_info_buffer *buffer, struct usb_mixer_elem_list *list)
{
	struct gsx *gsx = container_of(list, struct gsx, vol);

	guard(mutex)(&gsx->lock);
	snd_iprintf(buffer, "    GSX 1200: volume=%u muted=%d amp-muted=%d in-sync=%d\n",
		    gsx->value, gsx->muted, gsx->mute_sent,
		    gsx->vol_synced && gsx->mute_synced);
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
	int err;

	if (value < 0 || value > GSX_VOL_MAX)
		return -EINVAL;

	CLASS(snd_usb_lock, pm)(gsx->chip);
	if (pm.err < 0)
		return pm.err;

	guard(mutex)(&gsx->lock);
	changed = value != gsx->value;
	if (changed) {
		WRITE_ONCE(gsx->value, value);
		gsx->vol_synced = false;
	}
	gsx->retries = GSX_RETRIES;
	err = gsx_sync(gsx);
	return err < 0 ? err : changed;
}

static int gsx_sw_put(struct snd_kcontrol *kctl, struct snd_ctl_elem_value *uval)
{
	struct gsx *gsx = snd_kcontrol_chip(kctl);
	bool muted = !uval->value.integer.value[0];
	bool changed;
	int err;

	CLASS(snd_usb_lock, pm)(gsx->chip);
	if (pm.err < 0)
		return pm.err;

	guard(mutex)(&gsx->lock);
	changed = muted != gsx->muted;
	WRITE_ONCE(gsx->muted, muted);
	gsx->retries = GSX_RETRIES;
	err = gsx_sync(gsx);
	return err < 0 ? err : changed;
}

/*
 * No dB scale on purpose.  With one, PipeWire maps the desktop percent through
 * it and the display shows another number than the desktop.  Without one it
 * maps the percent straight to 0..100.
 */
static const struct snd_kcontrol_new gsx_vol_control = {
	.iface = SNDRV_CTL_ELEM_IFACE_MIXER,
	.name = "PCM Playback Volume",
	.info = gsx_vol_info,
	.get = gsx_vol_get,
	.put = gsx_vol_put,
};

static const struct snd_kcontrol_new gsx_sw_control = {
	.iface = SNDRV_CTL_ELEM_IFACE_MIXER,
	.name = "PCM Playback Switch",
	.info = snd_ctl_boolean_mono_info,
	.get = gsx_sw_get,
	.put = gsx_sw_put,
};

/* Runs in atomic context; the USB writes need process context */
static bool gsx_ih_filter(struct input_handle *handle, unsigned int type,
			  unsigned int code, int value)
{
	struct gsx *gsx = container_of(handle->handler, struct gsx, ih);

	if (type != EV_KEY || (code != KEY_VOLUMEUP && code != KEY_VOLUMEDOWN))
		return false;

	/* act on presses only; swallow releases as well */
	if (value == 1) {
		atomic_add(code == KEY_VOLUMEUP ? 1 : -1, &gsx->ring_delta);
		atomic_inc(&gsx->ring_events);
		/* freezable, so it does not run across system suspend/resume */
		mod_delayed_work(system_freezable_wq, &gsx->work, 0);
	}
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
	mixer->private_data = NULL;
	if (gsx->ih_registered)
		input_unregister_handler(&gsx->ih);
	cancel_delayed_work_sync(&gsx->work);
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
	gsx->value = GSX_VOL_DEFAULT;
	gsx->vol.mixer = mixer;
	gsx->vol.id = GSX_FU_ID;
	gsx->vol.resume = gsx_resume;
	gsx->vol.dump = gsx_dump;
	gsx->sw.mixer = mixer;
	gsx->sw.id = GSX_FU_ID;
	refcount_set(&gsx->refs, 1);
	mutex_init(&gsx->lock);
	INIT_DELAYED_WORK(&gsx->work, gsx_work);

	/* from here on the mixer cleans up, also when creating it fails */
	mixer->private_data = gsx;
	mixer->private_free = gsx_mixer_disconnect;

	err = gsx_add_control(gsx, &gsx->sw, &gsx_sw_control);
	if (err < 0)
		return err;
	err = gsx_add_control(gsx, &gsx->vol, &gsx_vol_control);
	if (err < 0)
		return err;

	/* the amp has just started with its own volume; make it match */
	gsx_resume(&gsx->vol);
	gsx_ih_register(gsx);
	usb_audio_info(gsx->chip, "GSX 1200 Pro: volume ring and display handled by the driver\n");
	return 0;
}
