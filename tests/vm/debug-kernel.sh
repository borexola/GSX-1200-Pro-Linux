#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# A kernel that watches itself, for the test VM: KASAN (wrong memory access), lockdep (deadlocks), UBSAN,
# kmemleak, checks of timers and work items, and failing memory on demand.  Same source as Ubuntu's kernel.
#
#   tests/vm/debug-kernel.sh <folder with linux-source-7.0.0 unpacked>
#
# Compiles in a container without rights, 8 jobs at the lowest priority, about 15 minutes and 4 GB in
# build/debug-kernel.  Then:  tests/vm/run-debug.sh  runs the driver tests on it.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
SRC=$(cd "${1:?usage: debug-kernel.sh <unpacked linux-source>}" && pwd)
OUT=$HERE/../../build/debug-kernel
mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd)
echo "$SRC" > "$OUT/source.path"
[ "$(awk '/^MemAvailable/ {print int($2 / 1048576)}' /proc/meminfo)" -ge 12 ] || { echo "less than 12 GiB of memory available" >&2; exit 1; }

docker build -q -t gsx-test-kernel - <<'IMAGE'
FROM ubuntu:26.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
    gcc make flex bison bc libelf-dev libssl-dev cpio kmod rsync python3 perl xz-utils zstd && apt-get clean
IMAGE

cat > "$OUT/make.sh" <<'MAKE'
set -euo pipefail
m() { make -C /src O=/out -j8 "$@"; }
c() { /src/scripts/config --file /out/.config "$@"; }
if [ ! -f /out/.config ]; then
	m defconfig kvm_guest.config
	c --set-str LOCALVERSION -gsxdebug -d LOCALVERSION_AUTO -e DEBUG_INFO_NONE -d DEBUG_INFO_DWARF_TOOLCHAIN_DEFAULT \
	  -e DEBUG_KERNEL -e KASAN -e KASAN_GENERIC -e KASAN_INLINE -e KASAN_VMALLOC -e PROVE_LOCKING -e DEBUG_ATOMIC_SLEEP \
	  -e DEBUG_LIST -e DEBUG_OBJECTS -e DEBUG_OBJECTS_FREE -e DEBUG_OBJECTS_TIMERS -e DEBUG_OBJECTS_WORK \
	  -e DEBUG_KMEMLEAK -d DEBUG_KMEMLEAK_AUTO_SCAN --set-val DEBUG_KMEMLEAK_MEM_POOL_SIZE 40000 -e UBSAN -e UBSAN_BOUNDS -d UBSAN_ALIGNMENT \
	  -e DETECT_HUNG_TASK -e DEBUG_FS -e DYNAMIC_DEBUG -e PM_DEBUG -e PM_ADVANCED_DEBUG -e SUSPEND \
	  -e FAULT_INJECTION -e FAILSLAB -e FAULT_INJECTION_DEBUG_FS -e FAULT_INJECTION_STACKTRACE_FILTER -e STACKTRACE \
	  -e VIRTIO_BLK -e VIRTIO_CONSOLE -e EXT4_FS -e TMPFS -e AUTOFS_FS -e CGROUPS -e FANOTIFY -e FHANDLE \
	  -e USB -e USB_XHCI_HCD -e USB_HID -e HID_GENERIC -e HIDRAW -e INPUT_EVDEV \
	  -m SOUND -m SND -m SND_USB_AUDIO -m SND_SEQUENCER -e SND_DYNAMIC_MINORS -e SND_HWDEP -e SND_USB_AUDIO_MIDI_V2 \
	  -m MEDIA_SUPPORT -e MEDIA_CONTROLLER -e MEDIA_USB_SUPPORT -e MEDIA_CONTROLLER_DVB -m VIDEO_DEV \
	  -e SND_USB_AUDIO_USE_MEDIA_CONTROLLER -d DRM -d WLAN -d WIRELESS -d ETHERNET -d MODULE_SIG -d SYSTEM_TRUSTED_KEYRING \
	  --set-str SYSTEM_TRUSTED_KEYS "" --set-str SYSTEM_REVOCATION_KEYS "" -d DEBUG_INFO_BTF -d WERROR -d RUST
	m olddefconfig
fi
m bzImage modules
rm -rf /out/tree
m INSTALL_MOD_PATH=/out/tree INSTALL_MOD_STRIP=1 modules_install
rm -f /out/tree/lib/modules/*/build
MAKE

nice -n 19 ionice -c3 docker run --rm --network none --user "$(id -u):$(id -g)" --cpus 8 --memory 12g \
	-v "$SRC:/src:ro" -v "$OUT:/out" gsx-test-kernel bash /out/make.sh > "$OUT/make.log" 2>&1 ||
	{ tail -n 40 "$OUT/make.log" >&2; exit 1; }
grep -c '^CONFIG_\(KASAN\|PROVE_LOCKING\|DEBUG_KMEMLEAK\|FAILSLAB\|UBSAN\|DEBUG_OBJECTS_WORK\|SND_USB_AUDIO\)=' "$OUT/.config"
ls -la "$OUT/arch/x86/boot/bzImage" "$OUT/tree/lib/modules"
