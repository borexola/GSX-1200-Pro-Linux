#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Is the bundled copy of the kernel's sound/usb the same as the source of a kernel, and if not, renew it.
#
#   scripts/kernel-source.sh check [kernel release]      compare; changes nothing
#   scripts/kernel-source.sh refresh [kernel release]    copy that source to driver/source, then test-build
#
# Without a release, the running kernel is meant.  Needs no administrator rights.  The source comes from
# Ubuntu's package linux-source-X.Y.Z: the installed one if the version fits, else apt-get downloads it
# (about 180 MB) and checks its signature.  Nothing of the package is run or installed.
# check ends with 0 (same), 1 (different) or 2 (could not compare).
set -euo pipefail
export LC_ALL=C
umask 022
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
SRC=${GSX_USRSRC:-/usr/src}                     # both for the tests
BUNDLE=${GSX_BUNDLE:-$ROOT/driver/source}

stop() { echo "$*" >&2; exit 2; }
usage() { sed -n '3,12s/^# \{0,1\}//p' "${BASH_SOURCE[0]}"; exit 2; }

[ $# -ge 1 ] && [ $# -le 2 ] || usage
action=$1 release=${2:-$(uname -r)}
case $action in check|refresh) ;; *) usage ;; esac
[[ $release =~ ^([0-9]+\.[0-9]+\.[0-9]+)-[0-9A-Za-z.+~-]+$ ]] || stop "Not a kernel release: $release"
base=${BASH_REMATCH[1]}
package=linux-source-$base

version=${GSX_KERNEL_VERSION:-$(dpkg-query -W -f '${Version}' "linux-headers-$release" 2>/dev/null)} ||
	stop "The package linux-headers-$release is not installed, so its version is unknown."
[[ $version =~ ^[0-9A-Za-z.+~:-]+$ ]] || stop "Strange package version: $version"

tmp=$(mktemp -d "${TMPDIR:-/tmp}/gsx-source.XXXXXX")
trap 'rm -rf "$tmp"' EXIT
checksum=
tar=$SRC/$package/$package.tar.bz2
if [ ! -f "$tar" ] || [ "$(dpkg-query -W -f '${Version}' "$package" 2>/dev/null || true)" != "$version" ]; then
	echo "Getting $package $version from Ubuntu"
	(cd "$tmp" && apt-get -qq download "$package=$version") ||
		stop "Ubuntu has no $package in version $version (any more), or there is no network."
	deb=$(find "$tmp" -maxdepth 1 -name '*.deb' -type f)
	dpkg-deb --fsys-tarfile "$deb" | tar -C "$tmp" --no-same-owner -xf - "./usr/src/$package/$package.tar.bz2"
	checksum=$(sha256sum < "$deb")
	rm -f "$deb"
	tar=$tmp/usr/src/$package/$package.tar.bz2
fi
mkdir "$tmp/new"
tar -C "$tmp/new" --strip-components=3 --no-same-owner --wildcards --no-wildcards-match-slash -xjf "$tar" \
	"$package/sound/usb/*.[ch]" "$package/sound/usb/Makefile"
rm -f "$tmp/new/midi.c"         # belongs to another module, snd-usbmidi-lib
[ -s "$tmp/new/mixer_quirks.c" ] || stop "The package has another layout than expected."
[ -z "$(find "$tmp/new" ! -type f ! -path "$tmp/new" -print -quit)" ] || stop "The package has links in sound/usb."

old=$BUNDLE/$base
mkdir "$tmp/old"
if [ -d "$old" ]; then
	cp "$old"/*.[ch] "$old/Makefile" "$tmp/old/"
	echo "bundled:  $(sed -n 's/^version=//p' "$old/PROVENANCE")"
else
	echo "bundled:  nothing for kernel $base"
fi
echo "kernel:   $version ($release)"
if changes=$(cd "$tmp" && diff -rqN old new); then
	same=yes
	echo "Same sources.  The bundled copy fits this kernel."
else
	same=
	echo "Different:"
	sed 's/^/  /' <<< "$changes"
	(cd "$tmp" && diff -ruN old new) | diffstat 2>/dev/null | tail -n 1 || true
fi
if patch -d "$tmp/new" -p3 --dry-run -F1 < "$ROOT/driver/gsx1200.patch" > "$tmp/patch.log" 2>&1; then
	echo "The change for the GSX 1200 Pro still fits."
	fits=yes
else
	echo "The change for the GSX 1200 Pro does NOT fit; driver/gsx1200.patch needs work:"
	sed 's/^/  /' "$tmp/patch.log"
	fits=
fi
if [ "$action" = check ]; then
	[ -n "$same" ] && exit 0
	echo "To renew the copy:  scripts/kernel-source.sh refresh $release"
	exit 1
fi

[ -n "$fits" ] || stop "Not renewed."
rm -rf "$old"
mkdir -p "$old"
cp "$tmp/new"/* "$old/"
chmod 644 "$old"/*
{
	printf 'package=%s\nversion=%s\n' "$package" "$version"
	[ -z "$checksum" ] || echo "deb-sha256=${checksum%% *}"
	echo "path=sound/usb (unmodified; midi.c and the subdirectories are left out, they belong to other modules)"
} > "$old/PROVENANCE"
(cd "$old" && sha256sum -- *.[ch] Makefile > SHA256SUMS)
echo "Renewed driver/source/$base.  Test build:"
"$ROOT/scripts/stage.sh" "$tmp/stage"
"$tmp/stage/build.sh" "$release" "$tmp/state" || stop "It does not build.  Look at the messages above before you install this."
echo "Now run the tests (tests/README.md), then install again:  sudo ./install.sh apply"
