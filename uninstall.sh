#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Removes what install.sh installed, exactly that, and puts back what it replaced.
#
#   uninstall.sh               only says what it would do; changes nothing
#   sudo uninstall.sh apply    does it; restart the computer afterwards
#
# The kernel's own driver was never touched, so there is nothing to repair: after the restart it
# drives the amp again.

set -Eeuo pipefail
PATH=/usr/sbin:/usr/bin:/sbin:/bin
export PATH LC_ALL=C HOME=/root
unset BASH_ENV ENV CDPATH IFS || true
umask 022

NAME=gsx1200
R=                                      # another root directory, for the tests only
if [ "$EUID" -ne 0 ] && [ -n "${GSX_TEST_ROOT:-}" ]; then
	R=$GSX_TEST_ROOT
	PATH=$R/bin:$PATH
fi
STATE=$R/var/lib/$NAME
LIST=$STATE/installed

say() { [ -n "$QUIET" ] || printf '%s\n' "$*"; }
stop() { printf '\nStopped: %s\n' "$*" >&2; exit 1; }

# Only root can write the list; still, never follow it to a place we do not use.
allowed() {
	case $1 in
	*/../*|*/..|*//*) return 1 ;;
	/etc/modprobe.d/gsx1200.conf|/etc/udev/rules.d/91-gsx1200-pro.rules) ;;
	/etc/xdg/autostart/local.gsxcontrol.OsdSetup.desktop) ;;
	/etc/xdg|/etc/xdg/autostart) [ "${2:-}" = dir ] || return 1 ;;
	/etc/alsa-card-profile|/etc/alsa-card-profile/*|/etc/wireplumber|/etc/wireplumber/*) ;;
	/usr/local/lib/gsx1200|/usr/local/lib/gsx1200/*|/usr/local/bin/gsx-control) ;;
	/usr/local/share/*|/usr/local/bin|/usr/local/lib|/usr/local/share|/etc/modprobe.d|/etc/udev/rules.d) ;;
	*) return 1 ;;
	esac
}

through_link() { # <path>: is one of the directories on the way a symbolic link?
	local dir
	dir=$(dirname "$1")
	while [ "$dir" != / ] && [ "$dir" != . ]; do
		[ -L "$R$dir" ] && return 0
		dir=$(dirname "$dir")
	done
	return 1
}

clear_stages() {
	local stage
	# When called by the installer, its new stage must stay available.
	[ -n "$APPLY" ] && [ -z "$QUIET" ] && [ ! -L "$STATE" ] || return 0
	for stage in "$STATE"/stage.??????; do
		[ -d "$stage" ] && [ ! -L "$stage" ] || continue
		rm -rf -- "$stage"
	done
}

remove_file() { # <sha256> <path>
	local now keep
	allowed "$2" || stop "unexpected entry in $LIST: $2"
	if through_link "$2" || [ -L "$R$2" ]; then
		echo "  left alone, it is a link now: $R$2" >&2
		return
	fi
	[ -e "$R$2" ] || return 0
	now=$(sha256sum < "$R$2")
	if [ "${now%% *}" = "$1" ]; then
		say "  remove $R$2"
	else
		keep=$STATE/backup/changed-$STAMP$2
		say "  remove $R$2  (changed since; a copy is kept in $keep)"
		if [ -n "$APPLY" ]; then
			mkdir -p "$(dirname "$keep")"
			cp -p "$R$2" "$keep"
		fi
	fi
	[ -z "$APPLY" ] || rm -f "$R$2"
}

select_list() {
	local primary=$LIST recovery=$LIST.recovery one size_a size_b shorter
	for one in "$primary" "$recovery"; do
		if [ -e "$one" ] || [ -L "$one" ]; then
			[ -f "$one" ] && [ ! -L "$one" ] && [ -r "$one" ] ||
				stop "installation list is not a readable regular file: $one"
		fi
	done
	if [ -s "$primary" ] && [ -s "$recovery" ]; then
		size_a=$(stat -c %s "$primary")
		size_b=$(stat -c %s "$recovery")
		shorter=$((size_a < size_b ? size_a : size_b))
		cmp -s -n "$shorter" "$primary" "$recovery" ||
			stop "installation lists conflict; both copies were kept without changes"
		[ "$size_b" -le "$size_a" ] || LIST=$recovery
	elif [ -s "$recovery" ]; then
		LIST=$recovery
	fi
	[ "$LIST" = "$primary" ] || say "  using the recovery installation list"
}

validate_list() {
	local kind a b extra
	[ "$(tail -c 1 "$LIST"; printf x)" = $'\nx' ] ||
		stop "installation list ends with an incomplete entry: $LIST"
	while read -r kind a b extra; do
		[ -z "$extra" ] || stop "unexpected entry in $LIST: $kind"
		case $kind in
		file) [[ $a =~ ^[[:xdigit:]]{64}$ ]] && allowed "$b" ;;
		temp) allowed "$b" && [ "$(dirname "$a")" = "$(dirname "$b")" ] &&
			[[ ${a##*/} =~ ^\.gsx1200\.[[:alnum:]]{10}$ ]] ;;
		backup) allowed "$b" && [[ $a == backup/* ]] && [[ $a != *..* ]] ;;
		dir) [ -z "$b" ] && allowed "$a" dir ;;
		dkms) [ "$a" = "$NAME" ] && [[ $b =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] ;;
		*) false ;;
		esac || stop "unexpected entry in $LIST: $kind $a $b"
	done < "$LIST"
}

main() {
	local kind a b source reversed left=
	APPLY='' QUIET=''
	STAMP=$(date +%Y-%m-%d-%H%M%S)
	case ${1:-} in
	'') ;;
	apply) APPLY=yes; QUIET=${2:+yes} ;;
	*) sed -n '3,9s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"; exit 2 ;;
	esac
	if [ -n "$APPLY" ] && [ "$EUID" -ne 0 ] && [ -z "$R" ]; then
		stop "this needs administrator rights:  sudo $0 apply"
	fi
	if [ -n "$APPLY" ] && [ -z "$QUIET" ]; then	# the installer has the lock already when it calls this
		exec 9> "$R/run/gsx1200-install.lock"
		flock -n 9 || stop "an installation is running"
	fi
	select_list
	if [ ! -s "$LIST" ]; then
		if compgen -G "$R/usr/src/$NAME-*" >/dev/null ||
		   [ -e "$R/etc/modprobe.d/gsx1200.conf" ]; then
			stop "the installation list ($LIST) is missing or empty. Restore it from a system backup before retrying; without it this script cannot tell which files to remove or put back."
		fi
		clear_stages
		say "The GSX 1200 Pro driver is not installed."
		return
	fi
	validate_list
	reversed=$(tac "$LIST") || stop "could not read installation list: $LIST"

	if [ -n "$APPLY" ]; then
		say "Removing the GSX 1200 Pro driver"
	else
		say "What uninstalling the GSX 1200 Pro driver does"
	fi
	if [ -z "$QUIET" ]; then
		say "Before the first stock-driver boot, physically silence headphones/speakers on ALL sound cards."
		say "Stock ALSA can restore older or mismatched volumes before the desktop starts."
		say "Keep outputs physically silent until the desktop settles; check each device, volume and mute."
		say "Only then reconnect outputs or allow playback. Software mute alone is not sufficient."
	fi
	# last in, first out: files, then what they replaced, then the directories, DKMS at the end
	while read -r kind a b; do
		case $kind in
		file) remove_file "$a" "$b" ;;
		temp)
			allowed "$b" && [ "$(dirname "$a")" = "$(dirname "$b")" ] &&
				[[ ${a##*/} =~ ^\.gsx1200\.[[:alnum:]]{10}$ ]] ||
				stop "unexpected temporary path in $LIST: $a"
			if [ "${a##*/}" = .gsx1200.installing ]; then
				say "  kept legacy temporary path (ownership unproven): $R$a"
				continue
			fi
			[ -z "$APPLY" ] || through_link "$a" || rm -f -- "$R$a"
			;;
		backup)
			allowed "$b" && [[ $a == backup/* ]] && [[ $a != *..* ]] || stop "unexpected entry in $LIST: $b"
			source=$STATE/$a
			if [ ! -f "$source" ] || [ -L "$source" ]; then
				printf '  warning: backup is missing or unusable; cannot put back %s\n' "$R$b" >&2
				continue
			fi
			say "  put back $R$b"
			if [ -n "$APPLY" ] && ! through_link "$b" && [ ! -L "$R$b" ]; then
				cp -p "$source" "$R$b"
			fi
			;;
		dir)
			allowed "$a" dir || stop "unexpected entry in $LIST: $a"
			# only when nothing of somebody else is in it
			[ -z "$APPLY" ] || through_link "$a" || rmdir "$R$a" 2> /dev/null || true
			;;
		dkms)
			[ "$a" = "$NAME" ] && [[ $b =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || stop "unexpected entry in $LIST: $a $b"
			say "  remove the module snd-usb-gsx1200 from DKMS and from every kernel"
			if [ -n "$APPLY" ]; then
				dkms remove -m "$NAME" -v "$b" --all > "$STATE/uninstall.log" 2>&1 9>&- ||
					{ [ ! -d "$R/var/lib/dkms/$NAME/$b" ] || left=$b; }
				[ -n "$left" ] || rm -rf "$R/usr/src/$NAME-$b" "$R/var/lib/dkms/$NAME/$b"
				rmdir "$R/var/lib/dkms/$NAME" 2> /dev/null || true
			fi
			;;
		*) stop "unexpected entry in $LIST: $kind" ;;
		esac
	done <<< "$reversed"
	[ -z "$left" ] || { tail -n 20 "$STATE/uninstall.log" >&2; stop "DKMS could not remove the module"; }

	if [ -z "$APPLY" ]; then
		say
		say "This was only a check, nothing was changed."
		say "To uninstall:  sudo $0 apply"
		return
	fi
	rm -f "$STATE/installed" "$STATE/installed.recovery" "$STATE"/*.status "$STATE"/*.log
	clear_stages
	rmdir "$STATE" 2> /dev/null || [ -n "$QUIET" ] || say "  kept: $STATE (copies of files that were replaced)"
	say
	say "Removed.  RESTART THE COMPUTER; then the kernel's own driver has the amp again."
}

main "$@"; exit
