#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Build snd-usb-gsx1200.ko for one kernel into ./work.
#
#   build.sh <kernel release> [folder for the result, instead of /var/lib/gsx1200]
#
# Called by DKMS for every new kernel, offline.  Exits with 0 (built) or with 77
# (skipped).  When it skips, nothing is lost: the kernel's own snd-usb-audio
# keeps driving the amp and every other USB sound device.  The reason is written
# to /var/lib/gsx1200/<kernel release>.status, where GSX Control and install.sh read it.
#
# Where the sources come from, in this order:
#   1. the linux-source-X.Y.Z package, if installed in exactly the kernel's version
#   2. source/X.Y.Z here: the same files from Ubuntu's package, bundled
set -u -o pipefail
export LC_ALL=C
umask 022

KREL=${1:?usage: build.sh <kernel release>}
# The GSX_ variables are for tests.  Root, that is DKMS, never listens to them.
if [ "$EUID" -eq 0 ]; then
	PATH=/usr/sbin:/usr/bin:/sbin:/bin
	unset GSX_MODULES GSX_KBUILD GSX_USRSRC
fi
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
MODULES=${GSX_MODULES:-/lib/modules}/$KREL
KBUILD=${GSX_KBUILD:-$MODULES/build}
USRSRC=${GSX_USRSRC:-/usr/src}
STATE=${2:-/var/lib/gsx1200}
WORK=$HERE/work
LOG=$HERE/build.log
NAME=snd-usb-gsx1200
BASE=$(grep -oE '^[0-9]+\.[0-9]+\.[0-9]+' <<< "$KREL")
VERSION=$(sed -n 's/^PACKAGE_VERSION="\(.*\)"$/\1/p' "$HERE/dkms.conf")
USED=
EXACT=                          # yes: built from the very sources of this kernel

status() { # <state> <reason> <text>
	mkdir -p "$STATE" 2>/dev/null &&
		printf 'state=%s\nreason=%s\nversion=%s\nsource=%s\nexact=%s\ntext=%s\n' \
			"$1" "$2" "$VERSION" "$USED" "$EXACT" "$3" > "$STATE/$KREL.status"
	return 0
}

skip() { # <reason> <text>
	echo "gsx1200: not built for $KREL: $2" >&2
	if [ -s "$LOG" ]; then
		tail -n 15 "$LOG" >&2
		cp -f "$LOG" "$STATE/$KREL.log" 2>/dev/null
	fi
	status skipped "$1" "$2"
	exit 77
}

show() { # print a module, whatever its compression
	case $1 in
	*.zst) zstd -dcq "$1" ;;
	*.xz) xz -dc "$1" ;;
	*.gz) gzip -dc "$1" ;;
	*) cat "$1" ;;
	esac
}

stock_module() {
	local f
	for f in "$MODULES"/kernel/sound/usb/snd-usb-audio.ko{.zst,.xz,.gz,}; do
		[ -f "$f" ] && echo "$f" && return 0
	done
	return 1
}

# The upstream quirk of the GSX 1000 family is recognised by the name of its
# input handler together with the USB id 1395:00a1 (stored as a1 00 95 13).
# Not grep -q: it stops reading at the first hit, and then "show" has failed.
native_support() {
	local f=$1
	show "$f" | grep -ai 'gsx1[02]00-ring' > /dev/null &&
		show "$f" | grep -aP '\xa1\x00\x95\x13' > /dev/null
}

package_version() { dpkg-query -W -f '${Version}' "$1" 2>/dev/null; }

get_source() {
	local tar kernel_version f
	kernel_version=$(package_version "linux-headers-$KREL")
	for f in "$USRSRC/linux-source-$BASE/linux-source-$BASE.tar.bz2" "$USRSRC/linux-source-$BASE.tar.bz2"; do
		[ -f "$f" ] && tar=$f && break
	done
	if [ -n "${tar:-}" ] && [ -n "$kernel_version" ] &&
		[ "$(package_version "linux-source-$BASE")" = "$kernel_version" ]; then
		if tar -C "$WORK" --strip-components=3 --no-same-owner --wildcards --no-wildcards-match-slash \
			-xjf "$tar" "linux-source-$BASE/sound/usb/*.[ch]" "linux-source-$BASE/sound/usb/Makefile" >> "$LOG" 2>&1; then
			USED=$kernel_version EXACT=yes
			return 0
		fi
		rm -rf "$WORK"; mkdir "$WORK"
	fi
	if [ -d "$HERE/source/$BASE" ]; then
		(cd "$HERE/source/$BASE" && sha256sum --quiet -c SHA256SUMS) >> "$LOG" 2>&1 ||
			skip damaged "The driver's source files are damaged. Install the driver again."
		cp "$HERE/source/$BASE"/*.[ch] "$HERE/source/$BASE/Makefile" "$WORK/"
		USED=$(sed -n 's/^version=//p' "$HERE/source/$BASE/PROVENANCE")
		EXACT=no
		[ "$USED" != "$kernel_version" ] || EXACT=yes
		return 0
	fi
	return 1
}

# Same object files as the kernel's own snd-usb-audio, under our name
write_kbuild() {
	{
		echo "obj-m := $NAME.o"
		awk '/^snd-usb-audio-/ {on=1} on {print} on && !/\\$/ {on=0}' "$WORK/Makefile" |
			sed "s/^snd-usb-audio-/$NAME-/"
		echo "$NAME-y += mixer_gsx1200.o"
		# another copy of these functions is exported by snd-usb-audio
		echo "ccflags-y += -D__DISABLE_EXPORTS -DGSX1200_VERSION='\"$VERSION\"'"
	} > "$WORK/Kbuild"
	rm -f "$WORK/Makefile"
}

rm -rf "$WORK" "$LOG"
mkdir "$WORK" || exit 77
: > "$LOG"

[ -n "$BASE" ] || skip unsupported "Unknown kernel version $KREL."
[ -d "$KBUILD/include" ] || skip no-headers "The package linux-headers-$KREL is missing."
stock=$(stock_module) || stock=
if [ -n "$stock" ] && native_support "$stock"; then
	skip native "This kernel supports the GSX 1200 Pro by itself."
fi
get_source || skip no-source "This driver does not know kernel $BASE yet. Installing the package linux-source-$BASE may be enough."

patch -d "$WORK" -p3 --no-backup-if-mismatch -F1 < "$HERE/gsx1200.patch" >> "$LOG" 2>&1 ||
	skip patch "The driver does not fit the sources of kernel $BASE."
cp "$HERE/mixer_gsx1200.c" "$HERE/mixer_gsx1200.h" "$WORK/"
write_kbuild

jobs=$(nproc); [ "$jobs" -le 8 ] || jobs=8
nice -n 19 ionice -c3 make -C "$KBUILD" M="$WORK" -j"$jobs" modules >> "$LOG" 2>&1 ||
	skip compile "The driver could not be compiled for this kernel."

# Never hand over a module that would not load or that claims other devices
ko=$WORK/$NAME.ko
[ -f "$ko" ] || skip compile "The driver could not be compiled for this kernel."
if [ -n "$stock" ]; then
	want=$(modinfo -F vermagic "$stock")
else
	want=$KREL
fi
have=$(modinfo -F vermagic "$ko")
case $have in "$want"*) ;; *) skip vermagic "The driver was built for '$have', not for '$want'." ;; esac
[ "$(modinfo -F alias "$ko")" = "usb:v1395p00A1d*dc*dsc*dp*ic01isc01ip*in*" ] ||
	skip alias "The driver claims other devices than the GSX 1200 Pro."

status built ok "Built for this kernel."
echo "gsx1200: built $NAME.ko $VERSION for $KREL from $USED" || :
exit 0
