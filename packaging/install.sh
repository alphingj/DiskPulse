#!/bin/sh
# Install the latest DiskPulse Pro .deb from GitHub Releases.
# Usage: curl -fsSL https://raw.githubusercontent.com/alphingj/DiskPulse/main/packaging/install.sh | sudo bash
set -eu

if [ "$(id -u)" -ne 0 ]; then
    echo "Run as root: curl -fsSL https://raw.githubusercontent.com/alphingj/DiskPulse/main/packaging/install.sh | sudo bash" >&2
    exit 1
fi

REPO=${DISKPULSE_REPO:-alphingj/DiskPulse}
API="https://api.github.com/repos/$REPO/releases/latest"
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT

if command -v curl >/dev/null 2>&1; then
    FETCH="curl -fsSL"
elif command -v wget >/dev/null 2>&1; then
    FETCH="wget -qO-"
else
    echo "curl or wget is required" >&2
    exit 1
fi

URL=$($FETCH "$API" | grep -o 'https://[^"]*\.deb' | head -1 || true)
if [ -z "$URL" ]; then
    BASE="https://github.com/$REPO/releases/latest/download"
    URL="$BASE/diskpulse-pro_1.0.1_all.deb"
fi

echo "Downloading $URL"
$FETCH "$URL" > "$TMP/diskpulse-pro.deb"
if command -v apt-get >/dev/null 2>&1; then
    apt-get update
    apt-get install -y "$TMP/diskpulse-pro.deb"
else
    dpkg -i "$TMP/diskpulse-pro.deb"
fi
echo "DiskPulse Pro installed. Launch 'diskpulse-pro' as your desktop user (never with sudo)."
