#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Build the disk and kernel of the test VM in build/vm (about 3 GB, no root needed).
# Docker is only used to unpack Ubuntu packages; the container itself is never started.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
OUT=$HERE/../../build/vm
mkdir -p "$OUT"; OUT=$(cd "$OUT" && pwd)
nice -n 19 docker build -q -t gsx-test-vm "$HERE"
nice -n 19 docker build -q -t gsx-test-shellcheck - <<'IMAGE'
FROM ubuntu:26.04
RUN apt-get update && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends shellcheck && apt-get clean
IMAGE
id=$(docker create gsx-test-vm)
trap 'docker rm -f "$id" >/dev/null; rm -rf "$OUT/root.tar" "$OUT/tree"' EXIT
docker export "$id" -o "$OUT/root.tar"
rm -rf "$OUT/tree"; mkdir "$OUT/tree"
rm -f "$OUT/base.img" "$OUT/base.qcow2"
# fakeroot keeps the owners and modes of the files inside the image
fakeroot -- bash -euc '
	tar -C "$1/tree" -xpf "$1/root.tar" --exclude="dev/*"
	cp "$1/tree/boot/vmlinuz-7.0.0-56-generic" "$1/vmlinuz"; chmod 644 "$1/vmlinuz"
	rm -f "$1/tree/.dockerenv"; echo gsxtest > "$1/tree/etc/hostname"
	printf "127.0.0.1 localhost gsxtest\n" > "$1/tree/etc/hosts"
	mke2fs -q -t ext4 -L gsxroot -d "$1/tree" "$1/base.img" 6G
' _ "$OUT"
qemu-img convert -O qcow2 "$OUT/base.img" "$OUT/base.qcow2"
rm -f "$OUT/base.img"
chmod -R u+w "$OUT/tree"
ls -la "$OUT"
