# Display

The panel is the common 3.5" TFT touch display made for the Raspberry Pi: 480x320, resistive touch, sold as "3.5inch RPi LCD (A)" (Waveshare), MPI3501 / "3.5 inch RPi Display" and many clones. Controller ILI9486 on spi0 (`/dev/fb0`, 16 bpp RGB565), touch controller XPT2046 (ADS7846-compatible). It plugs into the BPi-M2 Ultra's Raspberry-Pi-compatible 40-pin header. The Pi drivers and install scripts that come with these panels do not apply; this board needs the overlay below.

```sh
bash deploy/deploy_music_display.sh   # app, converter, config, service
bash deploy/install_bootsplash.sh     # quiet boot + splash; reboot afterwards
```

`deploy_music_display.sh` expects a working `fb_ili9486` framebuffer at exactly 480x320 @ 16 bpp and refuses to install otherwise. It never touches the device tree, SPI, GPIO, overlays or kernel modules. If the new service does not stay active it restores the previous installation from `/var/backups/music-display-<timestamp>`.

## Panel overlay and colours

The panel is described by `overlay/bpi-m2u-ili9486.dts` (install steps above; the deploy scripts never touch it). The `bgr;` property is required: this panel is wired BGR, and without it red and blue are swapped (a pure-red frame, `0xF800` in RGB565, shows blue). The framebuffer reports standard RGB565, so the app and the C converter need no channel swap. After changing the overlay, recompile the `.dtbo` and reboot.

**Kernel 6.18 and newer: blacklist the DRM driver.** These kernels also ship the DRM driver `ili9486` (`drivers/gpu/drm/tiny`). It binds to the same `ilitek,ili9486` node before `fb_ili9486`, gives `/dev/fb0` the name `ili9486drmfb`, fails with SPI timeouts (`error -110`) and leaves the panel plain white. Keep it out so that the `fbtft` driver binds:

```sh
echo 'blacklist ili9486' > /etc/modprobe.d/blacklist-ili9486-drm.conf
reboot
```

Check with `cat /sys/class/graphics/fb0/name`: it must read `fb_ili9486`, which `deploy_music_display.sh` also requires.

## Touch play/pause button

The panel shield's XPT2046/ADS7846 touch controller is used from the display app, not from the kernel's `ads7846` driver: its pen interrupt is on PI20 (header pin 11), which has no interrupt function on this SoC, and its natural chip select (SPI0 CS1 = PC24) belongs to the eMMC. Instead the overlay declares a plain `spidev` device at CS1 (`/dev/spidev0.1`, module loaded via `modules-load.d/spidev.conf`), and `music_display.py` switches PH24 (header pin 26, the shield's CE1) as chip select, polls PI20 for finger-down and reads the chip over SPI.

A round play/pause button is drawn at the right, above the timeline. Tapping it pauses/resumes MPD (`pause`/`play`), Spotify (`soloist ctl pause|play`, which needs Soloist running) or LMS (JSON-RPC `pause 1|0`), depending on the active source; each tap is logged in the journal. Calibration is under `touch` in `/etc/music-display/config.json`: `swap_xy`, `invert_x`, `invert_y`, `x_min`/`x_max`/`y_min`/`y_max` (raw chip values at the screen edges; with `swap_xy` the raw y range maps to screen x), `enabled`, and `debug` (logs every tap's raw reading and mapped position, for recalibrating with a stylus on the four corners). Overlay or module changes need a reboot.

## What it shows

`/opt/music-display/music_display.py` (service `music-display.service`) renders now-playing info from three sources:

- **MPD**: polled over its TCP protocol (127.0.0.1:6600), including embedded album art.
- **Spotify/Soloist**: `streamer-source-event` writes track metadata to `/var/lib/music-display/spotify.json`, with the position interpolated and refreshed every 2 s while playing. No Spotify Web API is needed.
- **LMS**: the same watcher writes `/var/lib/music-display/lms.json` (same schema, plus the server and player ID that the touch button and the remote use for JSON-RPC commands).

In `auto` mode (state files are listed under `spotify_state` and `lms_state` in the config):

1. A *playing* Spotify or LMS session wins over everything (if both claim to play, the more recently updated file wins).
2. A *paused* Spotify or LMS session stays on screen until playback is stopped.
3. MPD is shown only while it is actually playing, or when there is no active Spotify/LMS session (then its paused or last-track snapshot is shown).

The watcher rewrites the state file every 30 s while a session is playing or paused, so long pauses do not age out of the display's staleness window.

## Idle screen

After `idle_clear_seconds` (default **180 s**) in a *paused or stopped* state, the display switches from the track view to an idle screen: the screensaver picture (`deploy/screensaver.png`, an astronaut with a lotus, 103x127 px, installed to `/opt/music-display/screensaver.png`; source in `docs/img/screensaver.jpg`) bouncing around on a black background (the screen is not simply blanked). If the picture is missing it falls back to the 96x96 circular BPi M2U logo, then to a dot. It animates at about 2.5 FPS (one frame every 0.4 s), moving at roughly 18 px/s horizontally and 13 px/s vertically, and reflects off the screen edges. To change the picture: crop it to its content, scale to about 130 px tall, make the background pure black (it is pasted onto a black frame), save as `deploy/screensaver.png`, re-run `deploy_music_display.sh`.

- The timer starts when the state becomes paused or stopped. Switching between the two does not restart it.
- A tap anywhere on the touch panel leaves the idle screen, shows the track view (with the play/pause button) again and restarts the idle timer. The waking tap does not toggle playback.
- Any change back to *playing* leaves the idle screen and forces a full redraw of the track view.
- Setting `idle_clear_seconds` to `0` starts the animation immediately on any pause or stop.
- Edit `/etc/music-display/config.json` and `systemctl restart music-display` to change it. Re-running `deploy_music_display.sh` keeps an existing config and only adds missing keys.

Default config:

```json
{
  "source": "auto",
  "poll_seconds": 2.0,
  "idle_clear_seconds": 180,
  "flip": false,
  "mpd": { "host": "127.0.0.1", "port": 6600, "password": "" },
  "spotify_state": "/var/lib/music-display/spotify.json",
  "lms_state": "/var/lib/music-display/lms.json"
}
```

## Performance and boot behavior

- RGB888 to RGB565 conversion runs in a small C shared library (`libfbconvert.so`, built from `rgb565.c` at install time) instead of pure Python.
- Frames are rotated 180° to match the panel mounting.
- Redraws happen only when something visible changes (position bucketed per second).
- `music-display-boot-splash.service` shows the splash (the picture at the top of the [README](../README.md)) while the box boots. `install_bootsplash.sh` also sets a serial-only console, `quiet`, `systemd.show_status=false` and `udev.log_level=0` in `/boot/armbianEnv.txt`, so nothing but the splash appears on the panel.
- A drop-in disables the console cursor blink on fbcon.
- Header: the ≡ menu icon sits in the centre (tap area x 180..300, top 44 px), the format and source pill on the right; a headphone icon left of the menu icon shows while `/run/streamer-bt-active` exists.
