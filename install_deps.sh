#!/bin/sh
# Debian/Kali/Ubuntu host dependencies and optional polkit helper installation.
set -eu

if [ "$(id -u)" -eq 0 ]; then
    echo "Run this script as your normal desktop user; sudo is requested only for apt/install." >&2
    exit 1
fi

sudo apt-get update
sudo apt-get install -y \
    python3 python3-venv python3-pip \
    fio smartmontools util-linux usbutils \
    libxcb-cursor0 libegl1 libgl1 \
    python3-cairo python3-gi gir1.2-pango-1.0 \
    libpango-1.0-0 libpangocairo-1.0-0 libgdk-pixbuf-2.0-0 \
    shared-mime-info desktop-file-utils

# polkit packaging was split: newer Kali/Debian/Ubuntu ship `pkexec`, older ones `policykit-1`.
if apt-cache show pkexec >/dev/null 2>&1; then
    sudo apt-get install -y pkexec
else
    sudo apt-get install -y policykit-1
fi

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
sudo rm -rf /usr/libexec/diskpulse/diskpulse
sudo install -d -m 0755 /usr/libexec/diskpulse/diskpulse/core
sudo install -m 0644 "$ROOT/src/diskpulse/__init__.py" /usr/libexec/diskpulse/diskpulse/__init__.py
for file in "$ROOT"/src/diskpulse/core/*.py; do
    sudo install -m 0644 "$file" "/usr/libexec/diskpulse/diskpulse/core/$(basename "$file")"
done
cat <<'EOF' | sudo tee /usr/libexec/diskpulse/worker >/dev/null
#!/usr/bin/python3 -I
import sys
sys.path.insert(0, "/usr/libexec/diskpulse")
from diskpulse.core.privileged_worker import main
raise SystemExit(main())
EOF
sudo chmod 0755 /usr/libexec/diskpulse/worker
sudo install -d -m 0755 /usr/share/polkit-1/actions
sudo install -m 0644 "$ROOT/polkit/com.diskpulse.worker.policy" /usr/share/polkit-1/actions/com.diskpulse.worker.policy

echo "Dependencies and polkit helper installed. Create a venv and install requirements.txt next."
