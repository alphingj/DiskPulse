#!/bin/sh
# Build diskpulse-pro_<version>_all.deb without debhelper/dh-python.
set -eu

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
VERSION=$(sed -n 's/^version = "\(.*\)"/\1/p' "$ROOT/pyproject.toml" | head -1)
[ -n "$VERSION" ] || { echo "Could not read version from pyproject.toml" >&2; exit 1; }
PKG=diskpulse-pro
ARCH=all
OUT=${1:-"$ROOT/dist"}
STAGE=$(mktemp -d)
trap 'rm -rf "$STAGE"' EXIT

install -d -m 0755 "$STAGE/DEBIAN" \
    "$STAGE/usr/bin" \
    "$STAGE/usr/lib/python3/dist-packages" \
    "$STAGE/usr/libexec/diskpulse" \
    "$STAGE/usr/share/polkit-1/actions" \
    "$STAGE/usr/share/applications" \
    "$STAGE/usr/share/icons/hicolor/scalable/apps" \
    "$STAGE/usr/share/doc/$PKG"

cp -R "$ROOT/src/diskpulse" "$STAGE/usr/lib/python3/dist-packages/diskpulse"
find "$STAGE/usr/lib/python3/dist-packages/diskpulse" -type d -name '__pycache__' -prune -exec rm -rf {} +
find "$STAGE/usr/lib/python3/dist-packages/diskpulse" -type f -name '*.py[co]' -delete
find "$STAGE/usr/lib/python3/dist-packages/diskpulse" -type f -exec chmod 0644 {} +

install -m 0755 "$ROOT/packaging/diskpulse-pro" "$STAGE/usr/bin/diskpulse-pro"
install -m 0755 "$ROOT/packaging/worker" "$STAGE/usr/libexec/diskpulse/worker"
install -m 0644 "$ROOT/polkit/com.diskpulse.worker.policy" \
    "$STAGE/usr/share/polkit-1/actions/com.diskpulse.worker.policy"
install -m 0644 "$ROOT/packaging/diskpulse-pro.desktop" \
    "$STAGE/usr/share/applications/diskpulse-pro.desktop"
install -m 0644 "$ROOT/src/diskpulse/ui/icon.svg" \
    "$STAGE/usr/share/icons/hicolor/scalable/apps/diskpulse-pro.svg"
install -m 0644 "$ROOT/README.md" "$STAGE/usr/share/doc/$PKG/README.md"
install -m 0644 "$ROOT/LICENSE" "$STAGE/usr/share/doc/$PKG/copyright"

cat > "$STAGE/DEBIAN/postinst" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q /usr/share/icons/hicolor || true
fi
exit 0
EOF
cat > "$STAGE/DEBIAN/postrm" <<'EOF'
#!/bin/sh
set -e
if command -v update-desktop-database >/dev/null 2>&1; then
    update-desktop-database -q /usr/share/applications || true
fi
if command -v gtk-update-icon-cache >/dev/null 2>&1; then
    gtk-update-icon-cache -q /usr/share/icons/hicolor || true
fi
exit 0
EOF
chmod 0755 "$STAGE/DEBIAN/postinst" "$STAGE/DEBIAN/postrm"
find "$STAGE" -type d -exec chmod 0755 {} +

SIZE=$(du -sk "$STAGE/usr" | cut -f1)
cat > "$STAGE/DEBIAN/control" <<EOF
Package: $PKG
Version: $VERSION
Section: utils
Priority: optional
Architecture: $ARCH
Maintainer: Alphin GJ <alphingj@gmail.com>
Installed-Size: $SIZE
Depends: python3 (>= 3.10), python3-pyqt6, python3-pyqtgraph, python3-matplotlib, python3-jinja2, fio, smartmontools, util-linux, usbutils, pkexec | policykit-1, libxcb-cursor0, libegl1, libgl1
Recommends: python3-pyudev, weasyprint
Homepage: https://github.com/alphingj/DiskPulse
Description: safe Linux storage discovery, fio benchmarks and SMART diagnostics
 DiskPulse Pro is a PyQt6 desktop application for Linux that inventories
 block devices, benchmarks mounted data partitions with fio direct I/O,
 scores SMART/NVMe health, and exports PDF, JSON and CSV reports.
 .
 Privileged operations go through a closed-verb polkit helper invoked by
 pkexec; the GUI itself must never run as root.
EOF

(cd "$STAGE" && find usr -type f -print0 | sort -z | xargs -0 md5sum > DEBIAN/md5sums)
chmod 0644 "$STAGE/DEBIAN/control" "$STAGE/DEBIAN/md5sums"

mkdir -p "$OUT"
DEB="$OUT/${PKG}_${VERSION}_${ARCH}.deb"
dpkg-deb --root-owner-group --build "$STAGE" "$DEB" >/dev/null
echo "$DEB"
