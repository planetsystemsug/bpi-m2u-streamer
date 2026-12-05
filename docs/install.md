# Installation

## Base image

The box runs an Armbian *community* nightly for the BPI-M2-Ultra. Nightly builds are pruned from the Armbian servers after a short time, so the exact build is pinned here:

| | |
|---|---|
| File | `Armbian_community_26.11.0-trunk.130_Bananapim2ultra_trixie_current_6.18.63_minimal.img.xz` |
| SHA-256 | `31881790f7cb1b126371c9aca8770648788eb7a044479fedb9ee6c6f917c71d9` |
| Size | 350 MB |

Where to get it:

- [Armbian board page](https://www.armbian.com/boards/bananapim2ultra) (current builds)
- [Armbian archive](https://archive.armbian.com/bananapim2ultra/) (older releases)
- [Copy of this exact file](https://github.com/planetsystemsug/bpi-m2u-streamer/releases/tag/base-image-26.11.0-trunk.130) in this repo's releases

Verify with `sha256sum`. Any later Armbian trixie image for this board should also work, but this stack has only been tested on the build above.

Run as root on the box, from a checkout of this repo.

```sh
# packages
apt-get install -y mpd mpc alsa-utils avahi-daemon python3-pil python3-qrcode pulseaudio \
    hostapd iw python3-yaml libasound2-plugin-equal libasound2-plugins caps
systemctl disable --now hostapd 2>/dev/null; systemctl mask hostapd   # only started on demand by streamer-config

# Soloist (official arm32 build; streamer-soloist-update.timer keeps it fresh)
mkdir -p /opt/soloist
curl -fsSL https://soloist-builds.spotifycdn.com/soloist_release_arm32.tar.gz \
    | tar xz -C /opt/soloist
ln -sf /opt/soloist/soloist /usr/local/bin/soloist

# soloist user + dirs (pulse-access group gives access to the system-mode socket)
useradd -r -s /usr/sbin/nologin soloist
usermod -aG audio,pulse-access soloist
mkdir -p /var/lib/soloist /var/cache/soloist \
    && chown -R soloist:audio /var/lib/soloist /var/cache/soloist

# services, udev rule, audio script, watcher + update scripts
install -m755 bin/streamer-audio-default.sh /usr/local/bin/
install -m755 bin/streamer-source-event bin/streamer-squeezelite /usr/local/bin/
install -m755 bin/streamer-soloist-update.sh /usr/local/bin/
install -m755 bin/streamer-soloist-mdns /usr/local/bin/
install -m755 bin/streamer-ir bin/streamer-config /usr/local/bin/
install -Dm644 web/index.html /usr/local/share/streamer-config/index.html
install -Dm644 lib/streamer_dsp.py /usr/local/lib/streamer/streamer_dsp.py
[ -e /etc/streamer-ir.json ] || install -m644 default/streamer-ir.json /etc/streamer-ir.json
install -Dm644 systemd/soloist.service.d/10-mdns-lan.conf \
    /etc/systemd/system/soloist.service.d/10-mdns-lan.conf
install -d -o soloist -g audio /var/lib/streamer
cp pulse/system.pa pulse/daemon.conf /etc/pulse/
cp mpd/mpd.conf /etc/mpd.conf
[ -e /etc/default/streamer-audio ] || cp default/streamer-audio /etc/default/streamer-audio
# one player name for Spotify and LMS; takes over an old SOLOIST_NAME from /etc/default/streamer-soloist
[ -e /etc/default/streamer-player ] || /usr/local/bin/streamer-config player-init
cp systemd/*.service systemd/*.timer /etc/systemd/system/
install -Dm644 systemd/mnt-music_library.mount.d/10-rescan.conf \
    /etc/systemd/system/mnt-music_library.mount.d/10-rescan.conf
install -Dm644 systemd/mpd.service.d/10-after-audio-default.conf \
    /etc/systemd/system/mpd.service.d/10-after-audio-default.conf
install -Dm644 systemd/mpd.service.d/20-volume.conf /etc/systemd/system/mpd.service.d/20-volume.conf
cp udev/99-usb-audio.rules /etc/udev/rules.d/
systemctl daemon-reload
# generates /etc/asound.conf, /etc/mpd_local.conf and the PulseAudio sample spec/sink
/usr/local/bin/streamer-audio-default.sh scan
systemctl enable --now mpd avahi-daemon streamer-audio-default \
    streamer-pulseaudio streamer-source-event streamer-soloist-update.timer streamer-ir streamer-config \
    streamer-eq-restore soloist

# music dir (must be world-readable)
mkdir -p /mnt/music_library

# display overlay (see docs/display.md), then reboot before the next two steps
install -d /boot/overlay-user
cp overlay/bpi-m2u-ili9486.dts /boot/overlay-user/
dtc -@ -I dts -O dtb -o /boot/overlay-user/bpi-m2u-ili9486.dtbo \
    /boot/overlay-user/bpi-m2u-ili9486.dts
grep -q '^user_overlays=' /boot/armbianEnv.txt \
    || echo 'user_overlays=bpi-m2u-ili9486' >> /boot/armbianEnv.txt

# display + boot splash (see docs/display.md)
bash deploy/deploy_music_display.sh
bash deploy/install_bootsplash.sh
```

`soloist.service` is enabled but does not start until an API key is stored (next section): it has `ConditionPathExists=/var/lib/soloist/credentials/api_key`, so without the key systemd skips it at boot instead of restarting a failing Soloist every 5 s.

Optional parts, each with its own install steps: [LMS / Squeezelite](players.md#lms--squeezelite-optional), [Bluetooth headphones](audio.md#bluetooth-headphones), [Room EQ with CamillaDSP](audio.md#room-eq-rew-and-camilladsp), the [NEON build of the equalizer](audio.md#equalizer) and [Qobuz](players.md#qobuz-optional-experimental).

## Spotify setup (one-time, per controlling account)

1. Generate a Soloist API key at <https://developer.spotify.com/dashboard/soloist>. The generating account must be Premium.
2. Store it on the box and start the service:

   ```sh
   echo '<API_KEY>' | runuser -u soloist -- /usr/local/bin/soloist \
       setup-api-key -D /var/lib/soloist
   systemctl enable --now soloist
   ```

3. On a phone on the same LAN, open Spotify and pick the player name (`PLAYER_NAME` in `/etc/default/streamer-player`, default `BPi-M2U-Streamer`) in the device picker. The session is stored in `/var/lib/soloist` and restored across reboots.

To pair a different account later: stop `soloist`, run `. /etc/default/streamer-player; runuser -u soloist -- /usr/local/bin/soloist -n "$PLAYER_NAME" -D /var/lib/soloist --pair`, pick the device in the app, then start the service again.

Notes:
- Only the paired account can control the device (Connect is per-account), and other accounts will not see it in their device picker.
- Spotify Free accounts see the device greyed out and cannot play to it.

## Local music

The music library is mounted at `/mnt/music_library`. Use `nofail,x-systemd.automount,x-systemd.device-timeout=5s` in its fstab entry so a missing disk does not block boot. Without the device timeout, any access to the mount point waits for the disk indefinitely, and MPD hangs in its start job until systemd kills it after 90 s, over and over.

The files carry no tags of their own. Artist and album come from the folder structure (`<Artist>/<Album>/track.flac`) via a tagging pass:

```sh
python3 deploy/tag_from_folders.py /mnt/music_library   # needs python3-mutagen
mpc update
```

Re-run it after copying new music into the library. Album art is picked up from `cover.jpg` in each album folder (MPD's default `album_art_names`).

When the library is mounted, the drop-in in `systemd/mnt-music_library.mount.d/` starts `streamer-library-rescan.service`, which runs `mpc update`, so new music shows up without manual rescans. With `x-systemd.automount` the mount activates on first access, which MPD's periodic scan of its music dir triggers.
