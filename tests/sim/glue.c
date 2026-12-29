/* SPDX-License-Identifier: GPL-2.0-only */
/* The driver's own file between two halves of a play: sim.py is the amp, the clock and the people. */
#include "kernel.h"
#include DRIVER

struct task sim_task = { "wireplumber" };
struct device_attribute *sim_ready_file;	/* the driver before 2026-12-29 has none */
struct device_attribute *sim_ring_file;
static int pm_failures;
int sim_pm_get(void) { return pm_failures > 0 ? (pm_failures--, -EAGAIN) : 0; }
void sim_fail_pm(int count) { pm_failures = count; }
bool __attribute__((weak)) snd_gsx1200_silent(struct snd_usb_endpoint *ep);

static struct {
	int (*transfer)(int request, int value, int size, u8 *data);
	void (*queue)(long ms);
	void (*cancel)(void);
	void (*sleep)(int ms);
	long (*now)(void);
	void (*told)(int what);		/* 0 the volume, 1 the switch, 2 the ready file */
} play;

static struct usb_device dev;
static struct snd_card card;
static struct snd_usb_audio chip;
static struct usb_host_interface host;
struct usb_interface the_interface = { &host };
static struct snd_usb_stream stream;
static struct audioformat format;
static struct usb_mixer_interface mixer;
static struct delayed_work *work;

static struct gsx *gsx(void) { return mixer.private_data; }

void sim_queue(struct delayed_work *w, unsigned long ms) { work = w; play.queue(ms); }
void sim_cancel(void) { play.cancel(); }
void sim_sleep(int ms) { play.sleep(ms); }
unsigned long sim_now(void) { return play.now(); }

int snd_usb_ctl_msg(struct usb_device *d, unsigned int pipe, u8 request, u8 type, u16 value, u16 index, void *data, u16 size)
{
	if (index != (12 << 8 | 3))
		abort();
	return play.transfer(request, value, size, data);
}

void snd_ctl_notify(struct snd_card *c, unsigned int mask, struct snd_ctl_elem_id *id)
{
	play.told(id == &gsx()->sw.kctl->id);
}

void sysfs_notify(struct kobject *kobj, const char *folder, const char *name)
{
	play.told(!strcmp(name, "gsx1200_ring_event") ? 3 : 2);
}

struct snd_kcontrol *snd_ctl_new1(const struct snd_kcontrol_new *from, void *data)
{
	struct snd_kcontrol *kctl = calloc(1, sizeof(*kctl));

	kctl->made_from = from;
	kctl->private_data = data;
	return kctl;
}

int snd_usb_mixer_add_list(struct usb_mixer_elem_list *list, struct snd_kcontrol *kctl, bool is_std_info)
{
	list->kctl = kctl;
	return 0;
}

void sim_init(void *transfer, void *queue, void *cancel, void *sleep, void *now, void *told)
{
	play.transfer = transfer;
	play.queue = queue;
	play.cancel = cancel;
	play.sleep = sleep;
	play.now = now;
	play.told = told;
	pm_failures = 0;
}

int sim_plug(const char *serial)
{
	dev.serial = serial;
	chip = (struct snd_usb_audio){ .dev = &dev, .card = &card, .usb_id = 0x139500a1, .mixer_list = &mixer,
				       .pcm_list = &stream };
	stream = (struct snd_usb_stream){ .chip = &chip };
	stream.substream[0].stream = &stream;
	the_interface.dev.driver_data = &chip;
	host.desc.bInterfaceNumber = 3;
	mixer = (struct usb_mixer_interface){ .chip = &chip, .hostif = &host };
	return snd_gsx1200_controls_create(&mixer);
}

void sim_unplug(void)
{
	struct snd_kcontrol *vol = gsx()->vol.kctl, *sw = gsx()->sw.kctl;

	chip.shutdown.n = 1;
	mixer.private_free(&mixer);
	vol->private_free(vol);
	sw->private_free(sw);
	free(vol);
	free(sw);
}

void sim_forget(void) { gsx_kept.valid = false; }	/* as if the module was loaded anew */
void sim_work(void) { work->work.function(&work->work); }

void sim_key(int up)
{
	struct input_handle handle = { .handler = &gsx()->ih };

	gsx()->ih.filter(&handle, EV_KEY, up ? KEY_VOLUMEUP : KEY_VOLUMEDOWN, 1);
	gsx()->ih.filter(&handle, EV_KEY, up ? KEY_VOLUMEUP : KEY_VOLUMEDOWN, 0);
}

int sim_put(int is_switch, long value, const char *program)
{
	struct snd_ctl_elem_value v = { 0 };
	struct snd_kcontrol *kctl = is_switch ? gsx()->sw.kctl : gsx()->vol.kctl;
	int res;

	snprintf(sim_task.comm, sizeof(sim_task.comm), "%s", program);
	v.value.integer.value[0] = value;
	res = kctl->made_from->put(kctl, &v);
	if (res > 0)		/* what the core does */
		play.told(is_switch);
	return res;
}

int sim_get(int is_switch)
{
	struct snd_ctl_elem_value v = { 0 };
	struct snd_kcontrol *kctl = is_switch ? gsx()->sw.kctl : gsx()->vol.kctl;

	kctl->made_from->get(kctl, &v);
	return v.value.integer.value[0];
}

int sim_synced(void) { return gsx()->vol_synced && gsx()->mute_synced; }

void sim_suspend(void)
{
	if (mixer.private_suspend)
		mixer.private_suspend(&mixer);
}

int sim_resume(void) { return gsx()->vol.resume(&gsx()->vol); }

int sim_start(int iface)
{
	format.iface = iface;
	stream.substream[0].cur_audiofmt = &format;
	return snd_gsx1200_start(&stream.substream[0]);
}

void sim_stop(void) { stream.substream[0].cur_audiofmt = NULL; }

/* Would sound that plays now be silence? */
int sim_silent(void)
{
	struct snd_usb_endpoint ep = { &chip, 4 };

	return snd_gsx1200_silent && snd_gsx1200_silent(&ep);
}

int sim_ready(void)
{
	char answer[8] = "-";

	if (sim_ready_file)
		sim_ready_file->show(&the_interface.dev, sim_ready_file, answer);
	return answer[0] == '1';
}

unsigned int sim_ring(void)
{
	unsigned int sequence = 0, percent = 0, muted = 0;
	char answer[64] = "";

	if (sim_ring_file)
		sim_ring_file->show(&the_interface.dev, sim_ring_file, answer);
	sscanf(answer, "%u %u %u", &sequence, &percent, &muted);
	return (sequence << 8) | (muted << 7) | percent;
}
