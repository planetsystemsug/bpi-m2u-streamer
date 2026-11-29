#!/bin/bash
# Install CamillaDSP (equalizer stage 2 / room EQ) on the streamer. Run as root ON THE TEST BOX.
#
#  - downloads the pinned CamillaDSP release binary from GitHub and checks its SHA-256
#    (armv7 for the armhf userland the BPi M2 Ultra runs; aarch64 if the userland is arm64),
#  - installs it as /usr/local/bin/camilladsp, creates the "camilladsp" system user (group audio),
#  - loads snd-aloop (card id "Loopback") now and at boot,
#  - installs camilladsp.service. It does NOT switch the audio chain: do that in the web UI
#    (Room EQ tab, "DSP engine: CamillaDSP") or with   streamer-config eq-backend camilladsp
#
# Re-running is safe; an existing binary of the pinned version is kept.
set -Eeuo pipefail
trap 'echo "ERROR: failed at line $LINENO" >&2' ERR
[[ $EUID -eq 0 ]] || { echo "ERROR: run as root" >&2; exit 1; }

VERSION=v4.1.3
# sha256 from the GitHub release metadata of $VERSION
declare -A SHA256=(
    [armv7]=dd1af57129e078383e2a1d5dc28cc13f3f02a78dce9247eb7d9232731b8f7609
    [aarch64]=d9a17092923ebfe5d20a770c6b6a7eb2268f9700f999bf604b9db09f518aca5a
)
REPO_DIR="$(cd "$(dirname "$0")/.." && pwd)"

case "$(dpkg --print-architecture)" in
    armhf) ARCH=armv7 ;;
    arm64) ARCH=aarch64 ;;
    *) echo "ERROR: unsupported userland $(dpkg --print-architecture) (expected armhf or arm64)" >&2; exit 1 ;;
esac

if [[ -x /usr/local/bin/camilladsp ]] && /usr/local/bin/camilladsp --version 2>/dev/null | grep -Eq " ${VERSION#v}( |\$)"; then
    echo "CamillaDSP $VERSION already installed."
else
    tmp=$(mktemp -d); trap 'rm -rf "$tmp"' EXIT
    url="https://github.com/HEnquist/camilladsp/releases/download/$VERSION/camilladsp-linux-$ARCH.tar.gz"
    echo "Downloading $url"
    curl -fsSL --retry 3 -o "$tmp/cdsp.tar.gz" "$url"
    echo "${SHA256[$ARCH]}  $tmp/cdsp.tar.gz" | sha256sum -c - \
        || { echo "ERROR: checksum mismatch, not installing" >&2; exit 1; }
    mkdir "$tmp/x"; tar -xzf "$tmp/cdsp.tar.gz" -C "$tmp/x"
    bin=$(find "$tmp/x" -type f -name camilladsp | head -1)
    [[ -n $bin ]] || { echo "ERROR: no camilladsp binary in the archive" >&2; exit 1; }
    install -m 0755 "$bin" /usr/local/bin/camilladsp
    /usr/local/bin/camilladsp --version
fi

id camilladsp >/dev/null 2>&1 || useradd --system --no-create-home --home-dir /var/lib/camilladsp \
    --shell /usr/sbin/nologin --gid audio camilladsp
install -d -o root -g audio -m 0755 /var/lib/camilladsp

install -m 0644 "$REPO_DIR/modules-load.d/snd-aloop.conf" /etc/modules-load.d/snd-aloop.conf
install -m 0644 "$REPO_DIR/modprobe.d/snd-aloop.conf" /etc/modprobe.d/snd-aloop.conf
grep -q '\[Loopback' /proc/asound/cards || modprobe snd-aloop
grep -q '\[Loopback' /proc/asound/cards || { echo "ERROR: snd-aloop did not create the Loopback card" >&2; exit 1; }

install -m 0644 "$REPO_DIR/systemd/camilladsp.service" /etc/systemd/system/camilladsp.service
systemctl daemon-reload
# Validate a generated config with the real binary (needs streamer-config from this repo installed).
if [[ -x /usr/local/bin/streamer-config ]]; then
    /usr/local/bin/streamer-config camilladsp-config
    /usr/local/bin/camilladsp --check /var/lib/camilladsp/camilladsp.yml
fi
echo "Done. Switch the chain with:  streamer-config eq-backend camilladsp   (or in the web UI)."
