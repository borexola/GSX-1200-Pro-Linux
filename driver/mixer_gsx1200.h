/* SPDX-License-Identifier: GPL-2.0-only */
#ifndef __USB_MIXER_GSX1200_H
#define __USB_MIXER_GSX1200_H

struct attribute_group;
struct snd_usb_endpoint;
struct snd_usb_substream;
struct usb_mixer_interface;

int snd_gsx1200_controls_create(struct usb_mixer_interface *mixer);
int snd_gsx1200_start(struct snd_usb_substream *subs);
bool snd_gsx1200_silent(struct snd_usb_endpoint *ep);

extern const struct attribute_group *snd_gsx1200_groups[];

#endif /* __USB_MIXER_GSX1200_H */
