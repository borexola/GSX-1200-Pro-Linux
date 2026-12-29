# Root file system of the test VM (never run as a container service).
FROM ubuntu:26.04
ENV DEBIAN_FRONTEND=noninteractive
# keep kernel hooks quiet while the image is built
RUN printf '#!/bin/sh\nexit 101\n' > /usr/sbin/policy-rc.d && chmod +x /usr/sbin/policy-rc.d
RUN apt-get update && apt-get install -y --no-install-recommends \
    systemd systemd-sysv udev dbus dbus-user-session libpam-systemd kmod procps usbutils \
    python3 python3-gi gir1.2-adw-1 gir1.2-gtk-4.0 adwaita-icon-theme librsvg2-common fonts-ubuntu fonts-adwaita-sans \
    pipewire pipewire-bin pipewire-alsa pipewire-pulse wireplumber alsa-utils \
    dkms gcc make patch zstd openssl mokutil sbsigntool sudo desktop-file-utils \
    sway grim xwayland- foot- \
    linux-image-7.0.0-56-generic linux-headers-7.0.0-56-generic
RUN apt-get update && apt-get install -y --no-install-recommends libpulse-mainloop-glib0
RUN userdel -r ubuntu 2>/dev/null; useradd -m -u 1000 -s /bin/bash -G sudo,audio tester && echo 'tester ALL=(ALL) NOPASSWD: ALL' > /etc/sudoers.d/tester
COPY agent.py /usr/local/sbin/gsx-test-agent
COPY agent.service /etc/systemd/system/gsx-test-agent.service
RUN chmod +x /usr/local/sbin/gsx-test-agent && systemctl enable gsx-test-agent.service \
 && systemctl mask systemd-networkd-wait-online.service apt-daily.timer apt-daily-upgrade.timer \
 && mkdir -p /var/lib/systemd/linger && touch /var/lib/systemd/linger/tester \
 && echo gsxtest > /etc/hostname && printf '/dev/vda / ext4 defaults 0 1\n' > /etc/fstab \
 && rm -f /usr/sbin/policy-rc.d /boot/initrd.img* && apt-get clean
