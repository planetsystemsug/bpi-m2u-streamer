#!/usr/bin/env bash
# Build the caps LADSPA plugins (Eq10 is the alsaequal EQ) with NEON for the
# BPi's Cortex-A7 and install them as /usr/local/lib/ladspa/caps-neon.so.
# Runs on the streamer itself (armhf, Debian). docs/plans/eq10-neon.md.
#
#   tools/build-caps-neon.sh [--no-install]   (--no-install: leave ./caps-neon.so)
#
# Debian's caps.so is built for plain VFPv3-D16, so the ten Eq10 bands run in
# scalar code. This build adds -mfpu=neon-vfpv4 and a small NEON band loop
# (caps-neon/eq10-neon.patch: GCC fully unrolls the 10-band loop and then
# does not vectorise it). The Debian package stays installed as the fallback;
# streamer-audio-default.sh uses caps-neon.so when it exists. Re-run after a
# Debian caps update. Needs deb-src in /etc/apt/sources.list.d/debian.sources.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
start=$PWD
patch_file=$here/caps-neon/eq10-neon.patch
dest=/usr/local/lib/ladspa/caps-neon.so
install=1
[ "${1:-}" = --no-install ] && install=0

[ "$(dpkg --print-architecture)" = armhf ] || { echo "armhf only" >&2; exit 2; }
grep -q neon /proc/cpuinfo || { echo "this CPU has no NEON" >&2; exit 2; }

export DEBIAN_FRONTEND=noninteractive
if ! command -v g++ >/dev/null || ! command -v dpkg-source >/dev/null; then
  apt-get install -y --no-install-recommends build-essential dpkg-dev
fi
apt-get build-dep -y caps

work=$(mktemp -d /root/caps-neon.XXXXXX)
trap 'rm -rf "$work"' EXIT
cd "$work"
apt-get source caps
src=$(find . -maxdepth 1 -type d -name 'caps-*' | head -1)
cd "$src"
patch -p1 < "$patch_file"

opts="-O3 -mcpu=cortex-a7 -mfpu=neon-vfpv4 -mfloat-abi=hard -ffast-math -funroll-loops -Wall -fPIC -DPIC"
make -j"$(nproc)" caps.so OPTS="$opts"

# The patched loop must have produced NEON multiply-accumulates.
n=$(objdump -d --no-show-raw-insn caps.so | grep -cE 'vml[as]\.f32\s+q' || true)
[ "$n" -gt 0 ] || { echo "no NEON code in caps.so" >&2; exit 1; }
echo "NEON vmla/vmls.f32 q instructions: $n"

if [ $install = 1 ]; then
  install -D -m 644 caps.so "$dest"
  echo "installed $dest ($(dpkg-query -W -f='${Version}' caps 2>/dev/null || echo '?') + NEON)"
  echo "then run streamer-audio-default.sh scan (rewrites /etc/asound.conf)"
else
  cp caps.so "$start/caps-neon.so"
  echo "built $start/caps-neon.so"
fi
