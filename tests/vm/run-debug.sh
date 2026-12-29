#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# The driver tests on the kernel of debug-kernel.sh, which finds wrong memory accesses, possible deadlocks,
# memory that is lost, and lets memory run out on purpose.
#
#   tests/vm/run-debug.sh [names of tests]      (default: test_driver.py and test_hostile.py, all)
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)
KERNEL=$ROOT/build/debug-kernel
RUN=$ROOT/build/run/debug
[ -f "$KERNEL/arch/x86/boot/bzImage" ] || { echo "first: tests/vm/debug-kernel.sh" >&2; exit 1; }
SRC=$(cat "$KERNEL/source.path")

rm -rf "$RUN"; mkdir -p "$(dirname "$RUN")"
"$ROOT/scripts/stage.sh" "$RUN" > /dev/null
"$RUN/build.sh" 7.0.0-56-generic "$RUN/state" > /dev/null		# puts the patched source into work/
make -s -C "/lib/modules/7.0.0-56-generic/build" M="$RUN/work" clean
nice -n 19 docker run --rm --network none --user "$(id -u):$(id -g)" --cpus 8 --memory 8g \
	-v "$SRC:/src:ro" -v "$KERNEL:/out" -v "$RUN/work:/work" gsx-test-kernel \
	make -C /out M=/work -j8 modules > "$RUN/make.log" 2>&1 || { tail -n 30 "$RUN/make.log" >&2; exit 1; }
! grep -i 'warning:' "$RUN/make.log" || exit 1

export GSX_VM_KERNEL=$KERNEL/arch/x86/boot/bzImage GSX_VM_KO=$RUN/work/snd-usb-gsx1200.ko
GSX_VM_MODULES=$(echo "$KERNEL"/tree/lib/modules/*-gsxdebug)
export GSX_VM_MODULES
cd "$ROOT"
if [ $# -gt 0 ]; then
	exec nice -n 19 python3 -B -W ignore "$@"
fi
failed=0
nice -n 19 python3 -B -W ignore tests/vm/test_driver.py -v || failed=1
nice -n 19 python3 -B -W ignore tests/vm/test_hostile.py -v || failed=1
exit $failed
