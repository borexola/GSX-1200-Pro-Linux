#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Every test there is, from a clean start, one after the other.  About three hours.
#
#   tests/run-all.sh [cycles of the volume test, default 100]
#
# Needs no administrator rights and does not touch the sound of this computer: all of it happens in one VM at a
# time (3 GB of memory, 4 processors) and in windows nobody sees.  Prepare once with tests/vm/make-image.sh and
# tests/vm/debug-kernel.sh.  The logs go to build/logs/all-<date>/; summary.txt there says what ran and how it ended.
set -uo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.." || exit 1
CYCLES=${1:-100}
unset GSX_OLD GSX_STOCK GSX_SEED GSX_KEEP_DISKS GSX_VM_KERNEL GSX_VM_KO GSX_VM_MODULES
OUT=build/logs/all-$(date +%Y%m%d-%H%M%S)
# Repository copies and fake kernel packages must not fill the shared /tmp RAM
# disk/user quota while other projects are testing.
export TMPDIR=${TMPDIR:-"$PWD/build/test-tmp"}
mkdir -p "$OUT" build/run /tmp/opencode "$TMPDIR" || exit 1
FAILED=0

say() { echo "$*" | tee -a "$OUT/summary.txt"; }
code() { # one number for all files that count
	find VERSION LICENSE CREDITS.md install.sh uninstall.sh data driver gsxcontrol scripts system tests \
		-type f ! -name '*.pyc' ! -name '*.md' -print0 | sort -z | xargs -0 sha256sum | sha256sum | cut -c1-16
}
suite() { # <name> <command ...>
	local name=$1 log=$OUT/$1.txt start=$SECONDS end
	shift
	if [ "$(awk '/^MemAvailable/ {print int($2 / 1048576)}' /proc/meminfo)" -lt 12 ]; then
		say "$(printf '%-15s NOT RUN: less than 12 GiB of memory available' "$name")"
		FAILED=1
		return
	fi
	GSX_KEEP_LOGS=$PWD/$OUT/$name nice -n 19 "$@" > "$log" 2>&1
	end=$?
	[ $end -eq 0 ] || FAILED=1
	say "$(printf '%-15s %-6s %4d s  %s' "$name" "$([ $end -eq 0 ] && echo ok || echo FAILED)" $((SECONDS - start)) \
		"$(grep -E '^(Ran [0-9]+ test|OK|FAILED|[0-9]+ pictures)' "$log" | tr '\n' ' ')")"
	grep -E "\.\.\. (skipped|FAIL|ERROR)|^(FAIL|ERROR):" "$log" | sed 's/^/                /' | tee -a "$OUT/summary.txt"
	if [ "$end" -ne 0 ] && [ "${GSX_FAIL_FAST:-0}" = 1 ]; then
		say "Stopped after $name failed."
		exit 1
	fi
}

rm -rf build/run
mkdir -p build/run
before=$(code)
say "$(date '+%F %H:%M')  code $before  kernel of this computer $(uname -r)"
suite unit python3 -B -m unittest discover -v -s tests/unit -t .
suite window python3 -B tests/nested/session.py tests/nested/test_window.py -v
suite pulse python3 -B tests/nested/session.py tests/nested/test_pulse.py -v
suite pictures python3 -B tests/nested/session.py tests/nested/pictures.py build/pictures
suite system python3 -B -W ignore tests/vm/test_system.py -v
suite volume python3 -B -W ignore tests/vm/test_volume.py "$CYCLES"
sed -n '/^ *cycles /,$p' "$OUT/volume.txt" | tee -a "$OUT/summary.txt"
suite driver python3 -B -W ignore tests/vm/test_driver.py -v
suite hostile python3 -B -W ignore tests/vm/test_hostile.py -v Hostile
suite driver-debug tests/vm/run-debug.sh tests/vm/test_driver.py -v
suite hostile-debug tests/vm/run-debug.sh tests/vm/test_hostile.py -v
after=$(code)
if [ "$before" != "$after" ]; then
	say "The code changed while the tests ran ($after): this run does not count."
	FAILED=1
fi
say "$(date '+%F %H:%M')  $([ $FAILED -eq 0 ] && echo "everything ok" || echo "NOT everything ok")"
exit $FAILED
