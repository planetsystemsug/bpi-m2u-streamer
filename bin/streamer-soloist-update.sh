#!/bin/bash
# Re-download the latest Soloist arm32 build and replace the installed one if
# it changed. Soloist builds expire 90 days after their build date (exit code
# 10), so this keeps the box on a fresh build via streamer-soloist-update.timer.
set -euo pipefail

URL=https://soloist-builds.spotifycdn.com/soloist_release_arm32.tar.gz
DEST=/opt/soloist
LINK=/usr/local/bin/soloist

STAGE="$(mktemp -d)"
trap 'rm -rf "$STAGE"' EXIT
# Unpack into a subdir: mktemp -d is mode 0700 and `cp -a STAGE/.` would copy
# that mode onto $DEST, locking the soloist user out (203/EXEC Permission denied).
mkdir -m 0755 "$STAGE/x"

curl -fsSL --retry 3 -m 180 -o "$STAGE/soloist.tar.gz" "$URL"
tar xzf "$STAGE/soloist.tar.gz" -C "$STAGE/x" --no-same-owner
[ -x "$STAGE/x/soloist" ] || { logger -t streamer-soloist "downloaded archive has no executable"; exit 1; }

NEW_VER="$("$STAGE/x/soloist" -V | head -n1)"
OLD_VER="$( "$LINK" -V 2>/dev/null | head -n1 || true )"

if [ "$NEW_VER" = "$OLD_VER" ]; then
    logger -t streamer-soloist "up to date: $NEW_VER"
    exit 0
fi

# Swap whole directories by rename: the running binary can't be overwritten
# in place (cp fails with "Text file busy"), but it can be renamed away.
rm -rf "$DEST.new" "$DEST.old"
cp -a "$STAGE/x" "$DEST.new"
chmod 0755 "$DEST.new" "$DEST.new/soloist"
[ -e "$DEST" ] && mv "$DEST" "$DEST.old"
mv "$DEST.new" "$DEST"
rm -rf "$DEST.old"
ln -sf "$DEST/soloist" "$LINK"
logger -t streamer-soloist "updated: ${OLD_VER:-none} -> $NEW_VER"
systemctl try-restart soloist 2>/dev/null || true
