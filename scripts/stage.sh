#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Put the DKMS source tree together:  stage.sh <new directory>
set -euo pipefail
ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
OUT=${1:?usage: stage.sh <new directory>}
[ ! -e "$OUT" ] || { echo "stage.sh: $OUT exists already" >&2; exit 1; }
mkdir -p "$OUT"
cp -r "$ROOT/driver/." "$OUT/"
cp "$ROOT/LICENSE" "$ROOT/CREDITS.md" "$OUT/"
sed -i "s/@VERSION@/$(cat "$ROOT/VERSION")/" "$OUT/dkms.conf"
