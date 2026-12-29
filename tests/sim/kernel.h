/* SPDX-License-Identifier: GPL-2.0-only */
/*
 * As much of the kernel as mixer_gsx1200.c uses, for a normal program: see sim.py.  Locks only check that they are
 * not taken twice, time and USB are played by Python.
 */
#pragma once
#include <errno.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>

typedef uint8_t u8;
typedef uint16_t u16;
typedef int16_t s16;
typedef uint32_t u32;
typedef uint16_t __le16;
#define cpu_to_le16(x)		(x)
#define le16_to_cpu(x)		(x)
#define READ_ONCE(x)		(x)
#define WRITE_ONCE(x, v)	((x) = (v))
#define container_of(p, t, m)	((t *)((char *)(p) - offsetof(t, m)))
#define min(a, b)		((a) < (b) ? (a) : (b))
#define max(a, b)		((a) > (b) ? (a) : (b))
#define clamp(v, low, high)	min(max((int)(v), (int)(low)), (int)(high))
#define strscpy(to, from)	snprintf(to, sizeof(to), "%s", from)
#define GFP_KERNEL		0
#define kzalloc(size, flags)	calloc(1, size)
#define kfree			free

typedef struct { int n; } atomic_t, refcount_t;
#define atomic_read(a)		((a)->n)
#define atomic_set(a, v)	((a)->n = (v))
#define atomic_add(v, a)	((a)->n += (v))
#define atomic_inc(a)		((a)->n++)
#define atomic_inc_return(a)	(++(a)->n)
#define atomic_xchg(a, v)	({ int old_ = (a)->n; (a)->n = (v); old_; })
#define refcount_set(r, v)	((r)->n = (v))
#define refcount_inc(r)		((r)->n++)
#define refcount_dec_and_test(r) (--(r)->n == 0)

struct mutex { int held; };
typedef struct mutex spinlock_t;
#define spin_lock_init		mutex_init
#define DEFINE_MUTEX(name)	struct mutex name
#define mutex_init(m)		((m)->held = 0)
#define mutex_destroy(m)
#define lockdep_assert_held(m)	do { if (!(m)->held) abort(); } while (0)
static inline struct mutex *lock_(struct mutex *m)
{
	if (m->held) {
		fprintf(stderr, "locked twice\n");
		abort();
	}
	m->held = 1;
	return m;
}
static inline void unlock_(struct mutex **m) { (*m)->held = 0; }
#define JOIN_(a, b)		a##b
#define JOIN(a, b)		JOIN_(a, b)
#define guard(kind)		guard_
#define guard_(m)		struct mutex *JOIN(held_, __LINE__) __attribute__((cleanup(unlock_), unused)) = lock_(m)
#define scoped_guard(kind, m)	for (struct mutex *held_ __attribute__((cleanup(unlock_))) = lock_(m), *once_ = held_; once_; once_ = NULL)

struct kobject { int n; };
struct device { struct device *parent; struct kobject kobj; void *driver_data; };
#define dev_get_drvdata(dev)	((dev)->driver_data)
#define kobj_to_dev(k)		container_of(k, struct device, kobj)
struct attribute { int mode; };
typedef int umode_t;
struct device_attribute { struct attribute attr; ssize_t (*show)(struct device *, struct device_attribute *, char *); };
extern struct device_attribute *sim_ready_file;
extern struct device_attribute *sim_ring_file;
#define DEVICE_ATTR_RO(name) \
	void make_##name(void); \
	static struct device_attribute dev_attr_##name = { { 0444 }, name##_show }; \
	__attribute__((constructor)) static void make_##name(void) { \
		if (!strcmp(#name, "gsx1200_ready")) sim_ready_file = &dev_attr_##name; \
		else if (!strcmp(#name, "gsx1200_ring_event")) sim_ring_file = &dev_attr_##name; }
#define sysfs_emit		sprintf
struct attribute_group {
	struct attribute **attrs;
	umode_t (*is_visible)(struct kobject *kobj, struct attribute *attr, int n);
};
void sysfs_notify(struct kobject *kobj, const char *folder, const char *name);

struct usb_device { const char *serial; struct device dev; };
struct usb_host_interface { struct { int bInterfaceNumber; } desc; };
struct usb_interface { struct usb_host_interface *cur_altsetting; struct device dev; };
#define to_usb_interface(d)	container_of(d, struct usb_interface, dev)
#define USB_AUDIO_IFACE_UNUSED	((void *)-1l)
struct snd_card { int n; };
struct usb_mixer_interface;
struct snd_usb_stream;
struct snd_usb_audio {
	struct usb_device *dev;
	struct snd_card *card;
	u32 usb_id;
	atomic_t shutdown;
	struct usb_mixer_interface *mixer_list;		/* there is only one of each */
	struct snd_usb_stream *pcm_list;
	bool gsx1200_ready;
	bool gsx1200_refused;
	u32 gsx1200_ring_event;
};
struct usb_mixer_interface {
	struct snd_usb_audio *chip;
	struct usb_host_interface *hostif;
	void *private_data;
	void (*private_free)(struct usb_mixer_interface *mixer);
	void (*private_suspend)(struct usb_mixer_interface *mixer);
};
#define list_for_each_entry(p, head, member) for (p = *(head); p; p = NULL)

struct snd_kcontrol;
struct snd_ctl_elem_id { int n; };
struct snd_ctl_elem_info { int type, count; struct { struct { long min, max, step; } integer; } value; };
struct snd_ctl_elem_value { struct { struct { long value[128]; } integer; } value; };
struct snd_kcontrol_new {
	int iface;
	const char *name;
	int access;
	int (*info)(struct snd_kcontrol *kctl, struct snd_ctl_elem_info *info);
	int (*get)(struct snd_kcontrol *kctl, struct snd_ctl_elem_value *value);
	int (*put)(struct snd_kcontrol *kctl, struct snd_ctl_elem_value *value);
	struct { const unsigned int *p; } tlv;
};
struct snd_kcontrol {
	struct snd_ctl_elem_id id;
	void *private_data;
	void (*private_free)(struct snd_kcontrol *kctl);
	const struct snd_kcontrol_new *made_from;
};
#define snd_kcontrol_chip(k)	((k)->private_data)
enum { SNDRV_CTL_ELEM_TYPE_INTEGER = 2, SNDRV_CTL_ELEM_IFACE_MIXER = 2, SNDRV_CTL_ELEM_ACCESS_READWRITE = 3,
       SNDRV_CTL_ELEM_ACCESS_TLV_READ = 16, SNDRV_CTL_EVENT_MASK_VALUE = 1 };
#define snd_ctl_boolean_mono_info NULL
#define TLV_DB_SCALE_ITEM(a, b, c) a, b, c
#define DECLARE_TLV_DB_RANGE(name, ...) unsigned int name[] = { __VA_ARGS__ }
struct snd_info_buffer { int n; };
#define snd_iprintf(buffer, ...) ((void)(buffer))
struct usb_mixer_elem_list {
	struct usb_mixer_interface *mixer;
	struct snd_kcontrol *kctl;
	int id;
	void (*dump)(struct snd_info_buffer *buffer, struct usb_mixer_elem_list *list);
	int (*resume)(struct usb_mixer_elem_list *list);
};
struct audioformat { int iface; };
enum { SNDRV_PCM_STREAM_PLAYBACK = 0 };
struct snd_usb_substream { struct snd_usb_stream *stream; struct audioformat *cur_audiofmt; };
struct snd_usb_stream { struct snd_usb_audio *chip; struct snd_usb_substream substream[2]; };
struct snd_usb_endpoint { struct snd_usb_audio *chip; int iface; };

struct work_struct { void (*function)(struct work_struct *work); };
struct delayed_work { struct work_struct work; };
#define INIT_DELAYED_WORK(w, f)	((w)->work.function = (f))
#define to_delayed_work(w)	container_of(w, struct delayed_work, work)
#define system_freezable_wq	NULL
void sim_queue(struct delayed_work *work, unsigned long ms);
void sim_cancel(void);
void sim_sleep(int ms);
unsigned long sim_now(void);
#define mod_delayed_work(q, w, t) sim_queue(w, t)
#define cancel_delayed_work_sync(w) sim_cancel()
#define msleep			sim_sleep
#define jiffies			sim_now()		/* one per millisecond, as in Ubuntu's kernel */
#define msecs_to_jiffies(ms)	(ms)
#define time_after(a, b)	((long)((b) - (a)) < 0)
#define time_before(a, b)	time_after(b, a)

enum { UAC_SET_CUR = 1, UAC_GET_CUR = 0x81, UAC_FU_MUTE = 1, UAC_FU_VOLUME = 2,
       USB_RECIP_INTERFACE = 1, USB_TYPE_CLASS = 0x20, USB_DIR_IN = 0x80, USB_DIR_OUT = 0 };
int snd_usb_ctl_msg(struct usb_device *dev, unsigned int pipe, u8 request, u8 type, u16 value, u16 index, void *data,
		    u16 size);
#define usb_sndctrlpipe(dev, ep) 0
#define usb_rcvctrlpipe(dev, ep) 1
extern struct usb_interface the_interface;
#define usb_ifnum_to_if(dev, n)	(&the_interface)
int sim_pm_get(void);
#define usb_autopm_get_interface(i) ((void)(i), sim_pm_get())
#define usb_autopm_put_interface(i) ((void)(i))
#define USB_ID_VENDOR(id)	((id) >> 16)
#define USB_ID_PRODUCT(id)	((u16)(id))
struct awake { int err; };
static inline struct awake awake_(struct snd_usb_audio *chip)
{
	return (struct awake){ atomic_read(&chip->shutdown) ? -EIO : 0 };
}
#define CLASS(kind, name)	struct awake name = awake_
#define usb_audio_dbg(chip, ...) ((void)(chip))
#define usb_audio_info(chip, ...) ((void)(chip))
#define usb_audio_warn(chip, ...) ((void)(chip))
#define usb_audio_err_ratelimited(chip, ...) ((void)(chip))

struct task { char comm[16]; };
extern struct task sim_task;
#define current			(&sim_task)
void snd_ctl_notify(struct snd_card *card, unsigned int mask, struct snd_ctl_elem_id *id);
struct snd_kcontrol *snd_ctl_new1(const struct snd_kcontrol_new *from, void *data);
int snd_usb_mixer_add_list(struct usb_mixer_elem_list *list, struct snd_kcontrol *kctl, bool is_std_info);

struct input_dev { struct device dev; };
struct input_handler;
struct input_handle { struct input_dev *dev; struct input_handler *handler; const char *name; };
struct input_device_id { unsigned long flags; u16 vendor, product; unsigned long evbit[4], keybit[16]; };
struct input_handler {
	bool (*filter)(struct input_handle *handle, unsigned int type, unsigned int code, int value);
	bool (*match)(struct input_handler *handler, struct input_dev *dev);
	int (*connect)(struct input_handler *handler, struct input_dev *dev, const struct input_device_id *id);
	void (*disconnect)(struct input_handle *handle);
	const char *name;
	const struct input_device_id *id_table;
};
enum { EV_KEY = 1, KEY_VOLUMEDOWN = 114, KEY_VOLUMEUP = 115, INPUT_DEVICE_ID_MATCH_VENDOR = 1,
       INPUT_DEVICE_ID_MATCH_PRODUCT = 2, INPUT_DEVICE_ID_MATCH_EVBIT = 4, INPUT_DEVICE_ID_MATCH_KEYBIT = 8 };
#define BIT_WORD(n)		((n) / 64)
#define BIT_MASK(n)		(1ul << ((n) % 64))
#define input_register_handle(h) ((void)(h), 0)
#define input_open_device(h)	((void)(h), 0)
#define input_unregister_handle(h)
#define input_close_device(h)
#define input_register_handler(h) ((void)(h), 0)
#define input_unregister_handler(h)
