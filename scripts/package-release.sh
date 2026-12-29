#!/bin/bash
# SPDX-License-Identifier: GPL-2.0-only
# Package committed, installable source. Pass a tag such as v1.0.0 to enforce it.
set -euo pipefail
export LC_ALL=C

output=${1:?usage: package-release.sh NEW_OUTPUT_DIRECTORY [vX.Y.Z]}
[[ "$output" = /* ]] || output="$PWD/$output"
cd "$(dirname "${BASH_SOURCE[0]}")/.."
revision=$(git rev-parse --verify HEAD)
version=$(git show "$revision:VERSION")
[[ "$version" =~ ^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)$ ]] ||
    { echo "VERSION must be X.Y.Z" >&2; exit 1; }
app_version=$(git show "$revision:gsxcontrol/__init__.py" | sed -n '/^VERSION[[:space:]]*=/p')
if [[ "$app_version" != "VERSION = \"$version\"" ]]; then
    echo "Committed GSX Control version in gsxcontrol/__init__.py must match VERSION ($version)." >&2
    exit 1
fi
if [[ $# -ge 2 && "$2" != "v$version" ]]; then
    echo "Release tag $2 does not match committed VERSION ($version)." >&2
    exit 1
fi
git show "$revision:CHANGELOG.md" | grep -Fx "## $version" >/dev/null

name=GSX-1200-Pro-Linux-$version
mkdir -- "$output"
git archive --format=tar --prefix="$name/" "$revision" -- \
    VERSION LICENSE CREDITS.md CHANGELOG.md README.md install.sh uninstall.sh \
    data docs driver gnome-extension gsxcontrol licenses scripts system tests |
    gzip -n > "$output/$name.tar.gz"
(
    cd "$output"
    sha256sum -- "$name.tar.gz" > SHA256SUMS
)
