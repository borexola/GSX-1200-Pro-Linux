#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Installs the GSX 1200 Pro driver, its sound settings and the GSX Control app.
#
#   ./install.sh               only looks and says what it would do; changes nothing
#   sudo ./install.sh apply    installs; nothing changes for the running sound until the next restart
#
# The kernel's own driver (snd-usb-audio) is never replaced.  Ours is a module of its own next to
# it, for this amp only.  Whatever goes wrong with ours, all other USB sound stays as it is, and
# the amp falls back to the kernel's driver.

# Everything is inside functions, so that bash has read the whole file before it does anything.
set -Eeuo pipefail
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH LC_ALL=C HOME=/root
unset BASH_ENV ENV CDPATH IFS PYTHONPATH PYTHONHOME MAKEFLAGS CC KBUILD_EXTRA_SYMBOLS || true
umask 022

NAME=gsx1200
MODULE=snd-usb-gsx1200
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd -P)
R=                                      # another root directory, for the tests only
if [ "$EUID" -ne 0 ] && [ -n "${GSX_TEST_ROOT:-}" ]; then
	R=$GSX_TEST_ROOT
	PATH=$R/bin:$PATH
fi
STATE=$R/var/lib/$NAME                  # list of installed files, backups, build results
MOK=$R/var/lib/shim-signed/mok
STAGE=
CHANGED=
REPLACING=
TEMP_TARGET=

say() { printf '%s\n' "$*"; }
good() { printf '  ok       %s\n' "$*"; }
note() { printf '  note     %s\n' "$*"; }
problem() { printf '  PROBLEM  %s\n' "$*"; PROBLEMS=$((PROBLEMS + 1)); }
stop() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }
# DKMS leaves helpers behind for a few seconds; they must not hold our lock (9)
run_dkms() { dkms "$@" > "$STAGE/dkms.log" 2>&1 9>&-; }
root() { [ "$EUID" -eq 0 ] || [ -n "$R" ]; }

# What goes where: <mode> <file here> <target>
files() {
	cat <<-LIST
	644 system/gsx1200-modprobe.conf /etc/modprobe.d/gsx1200.conf
	644 system/91-gsx1200-pro.rules /etc/udev/rules.d/91-gsx1200-pro.rules
	644 system/gsx1200-pro.conf /etc/alsa-card-profile/mixer/profile-sets/gsx1200-pro.conf
	644 system/virtual-surround-7.conf /etc/alsa-card-profile/mixer/paths/virtual-surround-7.conf
	644 system/50-gsx1200-pro.conf /etc/wireplumber/wireplumber.conf.d/50-gsx1200-pro.conf
	644 system/gsx1200-volume.lua /usr/local/share/wireplumber/scripts/gsx1200-volume.lua
	644 system/gsx1200-refresh.lua /usr/local/share/wireplumber/scripts/gsx1200-refresh.lua
	644 LICENSE /usr/local/lib/gsx1200/LICENSE
	644 CREDITS.md /usr/local/lib/gsx1200/CREDITS.md
	644 README.md /usr/local/lib/gsx1200/README.md
	755 uninstall.sh /usr/local/lib/gsx1200/uninstall.sh
	755 data/gsx-control /usr/local/bin/gsx-control
	755 data/gsx-osd-setup /usr/local/lib/gsx1200/gsx-osd-setup
	644 data/local.gsxcontrol.OsdSetup.desktop /etc/xdg/autostart/local.gsxcontrol.OsdSetup.desktop
	644 data/local.gsxcontrol.GsxControl.desktop /usr/local/share/applications/local.gsxcontrol.GsxControl.desktop
	644 data/local.gsxcontrol.GsxControl.svg /usr/local/share/icons/hicolor/scalable/apps/local.gsxcontrol.GsxControl.svg
	644 gnome-extension/gsx1200-osd@local/metadata.json /usr/local/share/gnome-shell/extensions/gsx1200-osd@local/metadata.json
	644 gnome-extension/gsx1200-osd@local/extension.js /usr/local/share/gnome-shell/extensions/gsx1200-osd@local/extension.js
	644 gnome-extension/gsx1200-osd@local/ringEvents.js /usr/local/share/gnome-shell/extensions/gsx1200-osd@local/ringEvents.js
	644 gnome-extension/gsx1200-osd@local/ringSource.js /usr/local/share/gnome-shell/extensions/gsx1200-osd@local/ringSource.js
	LIST
	(cd "${STAGE:-$HERE}" && for f in gsxcontrol/*.py; do
		echo "644 $f /usr/local/lib/gsx1200/$f"
	done)
}

kernels() { # installed kernels that modules can be built for
	local d
	for d in "$R"/lib/modules/*/; do
		d=$(basename "$d")
		if [ -e "$R/boot/vmlinuz-$d" ] && [ -d "$R/lib/modules/$d/build/include" ]; then
			echo "$d"
		fi
	done | sort -V
}

# A target is only used when nobody but root could have prepared it: no symbolic links on the way,
# and no directory that others may write to.
check_target() {
	local path=$1 part=$R name
	while IFS= read -r -d / name; do
		part=$part/$name
		if [ -L "$part" ]; then
			echo "$part is a symbolic link"
			return 1
		fi
		[ -e "$part" ] || return 0
		if [ -z "$R" ] && [ -n "$(find "$part" -maxdepth 0 \( ! -user 0 -o -perm /022 \))" ]; then
			echo "$part can be changed by others than root"
			return 1
		fi
	done < <(printf '%s/' "${path#/}")
	if [ -e "$R$path" ] && [ ! -f "$R$path" ]; then
		echo "$R$path is not a file"
		return 1
	fi
}

# Settings of the person who runs this, in their own ~/.config.  They win over ours in /etc.  Only
# their names are looked at; nothing there is ever read, changed or removed.
look_personal() {
	local home f
	home=$R/home
	[ -n "$R" ] || home=$(getent passwd "${SUDO_USER:-$(id -un)}" | cut -d: -f6)
	[ -n "$home" ] && [ -d "$home/.config" ] || return 0
	f=$home/.config/alsa-card-profile/mixer/profile-sets/sennheiser-gsx.conf
	[ ! -e "$f" ] || note "$f stays as it is, but is not used while this driver is installed"
	for f in "$home"/.config/wireplumber/wireplumber.conf.d/*[gG][sS][xX]*.conf; do
		[ ! -e "$f" ] || note "$f stays as it is and still counts; the channel order is right without it too"
	done
	for f in profile-sets/gsx1200-pro.conf paths/virtual-surround-7.conf; do
		f=$home/.config/alsa-card-profile/mixer/$f
		[ ! -e "$f" ] || problem "$f hides the file of the same name that belongs to this driver.  Move it away."
	done
}

look() {
	local krel k available tool package missing='' why sb mode from to
	PROBLEMS=0
	krel=$(uname -r)
	say "This computer"
	while read -r tool package; do
		command -v "$tool" > /dev/null || missing="$missing $package"
	done <<-LIST
	dkms dkms
	make make
	gcc gcc
	patch patch
	zstd zstd
	openssl openssl
	mokutil mokutil
	kmodsign sbsigntool
	python3 python3
	LIST
	[ -d "$R/lib/modules/$krel/build/include" ] || missing="$missing linux-headers-$krel"
	if [ -n "$missing" ]; then
		problem "packages are missing.  Install them first:  sudo apt install$missing"
	else
		good "everything needed to build a module is here"
	fi
	if /usr/bin/python3 -I -c 'import gi; gi.require_version("Gtk", "4.0"); gi.require_version("Adw", "1")
import ctypes; ctypes.CDLL("libpulse-mainloop-glib.so.0")' 2> /dev/null; then
		good "GTK 4 and libadwaita for the app are here"
	else
		problem "the app needs packages.  Install them first:  sudo apt install python3-gi gir1.2-gtk-4.0 gir1.2-adw-1 libpulse-mainloop-glib0"
	fi
	[ -e /usr/share/doc/alsa-utils ] || note "the speaker test needs the package alsa-utils for its voices"
	available=$(kernels) || stop "could not list the installed Linux versions"
	if ! grep -Fxq "$krel" <<< "$available"; then
		problem "the running Linux version ($krel) has no boot image or build headers"
	fi
	for k in $available; do
		if [ -d "$HERE/driver/source/${k%%-*}" ]; then
			good "kernel $k: the driver fits"
		else
			note "kernel $k: unknown to this driver, it will use the kernel's own"
		fi
	done

	# DKMS would make a new key when there is none, and that needs a visit to the blue MOK screen.
	sb=off
	mokutil --sb-state 2> /dev/null | grep -i 'secureboot enabled' > /dev/null && sb=on
	if [ ! -f "$MOK/MOK.der" ] || [ ! -f "$MOK/MOK.priv" ]; then
		problem "there is no key to sign modules with in $MOK.  This script does not make one."
	elif [ $sb = off ]; then
		good "Secure Boot is off; the module is signed all the same"
	# Some mokutil versions exit 1 even when they report the key is enrolled.
	elif [[ $(mokutil --test-key "$MOK/MOK.der" 2>/dev/null || true) == *'is already enrolled'* ]]; then
		good "Secure Boot is on, and the computer trusts the key the module is signed with"
	else
		problem "Secure Boot is on, but the computer does not trust the key in $MOK"
	fi
	if [ -e "$R/boot/initrd.img-$krel" ] && [ ! -r "$R/boot/initrd.img-$krel" ]; then
		note "the boot image is not readable here; the administrator's install check will look for an early USB audio driver"
	elif [ -r "$R/boot/initrd.img-$krel" ] && command -v lsinitramfs > /dev/null &&
		lsinitramfs "$R/boot/initrd.img-$krel" 2> /dev/null | grep '/snd-usb-audio\.ko' > /dev/null; then
		note "snd-usb-audio starts from the initramfs here, before our driver.  After installing, also run:  sudo update-initramfs -u"
	fi

	look_personal
	note "stock fallback/removal requires physically silent outputs through the first stock boot; see README"
	note "before custom microphone latency, disable gsx1200.refresh in WirePlumber; see README"
	note "the GNOME 50 wheel indicator is enabled once at next login, preserving an earlier disable choice"
	if ! /usr/bin/python3 -I -c 'import gi; gi.require_version("GUdev", "1.0"); from gi.repository import GUdev' 2>/dev/null; then
		note "only the optional GNOME wheel indicator needs this missing package: gir1.2-gudev-1.0"
	fi
	if compgen -G "$R/usr/src/$NAME-*" >/dev/null &&
	   [ ! -s "$STATE/installed" ] && [ ! -s "$STATE/installed.recovery" ]; then
		problem "the earlier driver's installation lists are missing or empty in $STATE"
	fi

	say
	say "What installing does"
	say "  builds $MODULE.ko with DKMS, now and for every new kernel, and signs it with the existing key"
	say "  leaves the kernel's snd-usb-audio alone; it keeps driving all other USB sound devices"
	say "  writes these files:"
	while read -r mode from to; do
		[ -f "$HERE/$from" ] || problem "$from is missing in $HERE"
		if ! why=$(check_target "$to"); then
			problem "$why"
		elif [ -e "$R$to" ] && ! ours "$to"; then
			say "    $R$to  (exists; a copy is kept in $STATE/backup)"
		else
			say "    $R$to"
		fi
	done < <(files)
	say "    $R/usr/src/$NAME-$VERSION/ and $STATE/"
}

ours() { # <target>: installed by us and unchanged since
	local sum
	[ -f "$STATE/installed" ] && [ -f "$R$1" ] || return 1
	sum=$(sha256sum < "$R$1") && grep -qxF "file ${sum%% *} $1" "$STATE/installed"
}

# From here on nothing is read from the folder this script is in, because its owner can write there.
stage() {
	mkdir -p "$STATE"
	why=$(check_target "/var/lib/$NAME/installed") || stop "$why"
	why=$(check_target "/var/lib/$NAME/installed.recovery") || stop "$why"
	STAGE=$(mktemp -d "$STATE/stage.XXXXXX")
	cp -R -P --no-preserve=all -- "$HERE"/{driver,system,data,gsxcontrol,gnome-extension,scripts,LICENSE,CREDITS.md,README.md,VERSION,uninstall.sh} "$STAGE/"
	[ -z "$(find "$STAGE" ! -type f ! -type d -print -quit)" ] || stop "there are links or special files in $HERE"
	find "$STAGE" -name __pycache__ -prune -exec rm -rf {} +
	find "$STAGE" -type d -exec chmod 755 {} +
	find "$STAGE" -type f -exec chmod 644 {} +
	chmod 755 "$STAGE"/scripts/stage.sh "$STAGE"/driver/build.sh "$STAGE"/uninstall.sh
	read_version "$STAGE/VERSION"
	"$STAGE/scripts/stage.sh" "$STAGE/dkms"
}

read_version() {
	VERSION=$(head -c 40 "$1")
	[[ $VERSION =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || stop "$1 is damaged"
}

make_dirs() { # <directory>: remember the ones we make, so that uninstalling takes them away again
	local dir=$1
	[ -d "$R$dir" ] && return
	make_dirs "$(dirname "$dir")"
	record "dir $dir"
	mkdir -m 755 "$R$dir"
}

record() {
	printf '%s\n' "$1" >> "$STATE/installed.recovery"
	printf '%s\n' "$1" >> "$STATE/installed"
	sync -f "$STATE"
}

put() { # <mode> <staged file> <target>
	local mode=$1 from=$STAGE/$2 to=$3 why sum keep temporary
	why=$(check_target "$to") || stop "$why"
	make_dirs "$(dirname "$to")"
	if [ -e "$R$to" ]; then
		keep=backup/$STAMP$to
		mkdir -p "$STATE/$(dirname "$keep")"
		cp -p "$R$to" "$STATE/$keep"
		record "backup $keep $to"
	fi
	sum=$(sha256sum < "$from")
	# Acquire a unique file before recording ownership. A pre-existing reserved
	# name is not ours and must never become a rollback deletion target.
	TEMP_TARGET=$(mktemp "$R$(dirname "$to")/.gsx1200.XXXXXXXXXX")
	temporary=${TEMP_TARGET#"$R"}
	record "temp $temporary $to"
	cat "$from" > "$TEMP_TARGET"
	chmod "$mode" "$TEMP_TARGET"
	# listed before it is there, so that a failure in between is cleaned up as well
	record "file ${sum%% *} $to"
	mv -fT "$TEMP_TARGET" "$R$to"
	TEMP_TARGET=
}

# The module must be signed with the key the computer knows, belong to this kernel and claim
# nothing but this amp.  Only then may DKMS put it in place.
check_module() { # <module> <kernel>
	local file=$1 k=$2 dir size siglen want
	dir=$(mktemp -d "$STAGE/check.XXXXXX")
	case $file in
	*.zst) zstd -dcq "$file" > "$dir/m.ko" ;;
	*.xz) xz -dc "$file" > "$dir/m.ko" ;;
	*.gz) gzip -dc "$file" > "$dir/m.ko" ;;
	*) cat "$file" > "$dir/m.ko" ;;
	esac
	want=$(modinfo -F vermagic "$(stock_module "$k")")
	[ "$(modinfo -F vermagic "$dir/m.ko")" = "$want" ] || stop "the module was not built for kernel $k"
	[ "$(modinfo -F alias "$dir/m.ko")" = "usb:v1395p00A1d*dc*dsc*dp*ic01isc01ip*in*" ] ||
		stop "the module claims other devices than the GSX 1200 Pro"
	size=$(stat -c %s "$dir/m.ko")
	[ "$(tail -c 28 "$dir/m.ko" | tr -d '\0')" = "~Module signature appended~" ] || stop "the module is not signed"
	siglen=$((16#$(tail -c 32 "$dir/m.ko" | head -c 4 | od -An -tx1 | tr -d ' \n')))
	[ "$siglen" -gt 0 ] && [ "$siglen" -lt 65536 ] || stop "the module's signature is damaged"
	tail -c $((siglen + 40)) "$dir/m.ko" | head -c "$siglen" > "$dir/signature"
	head -c $((size - siglen - 40)) "$dir/m.ko" > "$dir/signed"
	openssl x509 -inform DER -in "$MOK/MOK.der" -out "$dir/key.pem"
	openssl cms -verify -binary -inform DER -in "$dir/signature" -content "$dir/signed" \
		-certfile "$dir/key.pem" -nointern -noverify -out /dev/null 2> "$dir/openssl.log" ||
		stop "the module's signature does not belong to $MOK/MOK.der"
	rm -rf "$dir"
}

stock_module() {
	local f
	for f in "$R/lib/modules/$1"/kernel/sound/usb/snd-usb-audio.ko{.zst,.xz,.gz,}; do
		[ -f "$f" ] && echo "$f" && return
	done
	stop "kernel $1 has no snd-usb-audio"
}

# Our module first, then the kernel's own from its usual place
check_order() { # <kernel>
	local order
	order=$(modprobe -d "${R:-/}" -S "$1" --show-depends snd-usb-audio | awk '{print $2}')
	grep -q "/updates/dkms/$MODULE\.ko" <<< "$order" && grep -q '/kernel/sound/usb/snd-usb-audio\.ko' <<< "$order" &&
		[ "$(grep -n "/$MODULE\.ko" <<< "$order" | cut -d: -f1)" -lt \
		  "$(grep -n '/snd-usb-audio\.ko' <<< "$order" | cut -d: -f1)" ] ||
		stop "kernel $1 would not load the driver first:
$order"
}

undo() { # after an error: back to how it was
	local code=$?
	trap - ERR EXIT
	trap '' INT TERM HUP		# a second Ctrl-C must not stop this half way
	set +e
	[ -z "$TEMP_TARGET" ] || rm -f -- "$TEMP_TARGET"
	if [ "$code" -ne 0 ] && [ -n "$CHANGED" ]; then
		say
		say "Something went wrong.  Taking back what was installed; the kernel's own driver is untouched."
		[ -z "$REPLACING" ] || say "The earlier GSX driver was removed and will not be restored by this rollback."
		bash "$STAGE/uninstall.sh" apply quiet 9>&-
	fi
	[ -z "$STAGE" ] || rm -rf "$STAGE"
	rmdir "$STATE" 2> /dev/null		# only when it is empty
	exit "$code"
}

apply() {
	local k available mode from to built='' module reason krel
	krel=$(uname -r)
	exec 9> "$R/run/gsx1200-install.lock"
	flock -n 9 || stop "another installation is running"
	available=$(kernels) || stop "could not list the installed Linux versions"
	grep -Fxq "$krel" <<< "$available" || stop "the running Linux version is no longer available for builds"
	trap undo ERR EXIT
	trap 'exit 130' INT TERM HUP
	stage
	STAMP=$(date +%Y-%m-%d-%H%M%S)

	# a trial build first: when that fails, an older version of ours stays installed
	say
	say "Trying to build the driver for $krel"
	"$STAGE/dkms/build.sh" "$krel" "$STAGE/trial" > "$STAGE/trial.log" 2>&1 || {
		cat "$STAGE/trial.log" >&2
		stop "the driver cannot be built for the running kernel.  Nothing was changed."
	}
	rm -rf "$STAGE/dkms/work" "$STAGE/dkms/build.log"

	if [ -f "$STATE/installed" ] || [ -f "$STATE/installed.recovery" ]; then
		say "Taking away the version installed before"
		bash "$STAGE/uninstall.sh" apply quiet 9>&-
		REPLACING=yes
	fi
	CHANGED=yes
	why=$(check_target "/usr/src/$NAME-$VERSION") || true	# a directory is fine, a link is not
	case $why in *"symbolic link"*|*"can be changed"*) stop "$why" ;; esac
	[ ! -e "$R/usr/src/$NAME-$VERSION" ] || stop "$R/usr/src/$NAME-$VERSION exists already and is not ours"
	record "dkms $NAME $VERSION"
	chmod 644 "$STATE/installed"
	cp -R "$STAGE/dkms" "$R/usr/src/$NAME-$VERSION"
	run_dkms add -m "$NAME" -v "$VERSION" || { cat "$STAGE/dkms.log" >&2; stop "dkms add failed"; }

	while read -r mode from to; do
		put "$mode" "$from" "$to"
	done < <(files)

	for k in $available; do
		say "Building for kernel $k"
		if run_dkms build -m "$NAME" -v "$VERSION" -k "$k"; then
			module=$(find "$R/var/lib/dkms/$NAME/$VERSION/$k" -name "$MODULE.ko*" -type f | head -n 1)
			[ -n "$module" ] || stop "DKMS left no module for kernel $k"
			check_module "$module" "$k"
			run_dkms install -m "$NAME" -v "$VERSION" -k "$k" ||
				{ cat "$STAGE/dkms.log" >&2; stop "dkms install failed"; }
			check_order "$k"
			good "built, signature and kernel checked, loads before snd-usb-audio"
			built="$built $k"
		else
			reason=$(sed -n 's/^text=//p' "$STATE/$k.status" 2> /dev/null || true)
			if [ "$k" = "$krel" ]; then
				tail -n 30 "$STAGE/dkms.log" >&2
				stop "not built for the running kernel. $reason"
			fi
			note "not built: ${reason:-see dkms status}  That kernel uses its own driver."
		fi
	done
	[ -n "$built" ] || stop "there is no kernel to build for"
	CHANGED=
	say
	say "Installed: GSX 1200 Pro driver $VERSION for kernel$built."
	say "The sound that is running now was not touched.  RESTART THE COMPUTER to use the driver,"
	say "then open \"GSX Control\" from the applications.  It should say \"Driver in use\"."
	say "The GNOME 50 wheel indicator sets itself up at login; no extra command is needed."
	say "An earlier choice to disable it or all extensions is respected."
	say
	say "To undo:  sudo /usr/local/lib/gsx1200/uninstall.sh apply    and restart"
}

main() {
	read_version "$HERE/VERSION"
	case ${1:-} in
	'') ;;
	apply) root || stop "installing needs administrator rights:  sudo ./install.sh apply" ;;
	*) sed -n '3,7s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"; exit 2 ;;
	esac
	say "GSX 1200 Pro driver $VERSION"
	say
	look
	say
	if [ "$PROBLEMS" -gt 0 ]; then
		stop "$PROBLEMS problem(s), see above.  Nothing was changed."
	fi
	if [ "${1:-}" = apply ]; then
		apply
	else
		say "No problems found.  This was only a check, nothing was changed."
		say "To install:  sudo ./install.sh apply"
	fi
}

main "$@"; exit
