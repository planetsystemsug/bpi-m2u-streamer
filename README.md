<p align="center">
  <img src="docs/img/logo.png" alt="BPi M2U Streamer" width="220">
</p>

<h1 align="center">BPi M2U Streamer</h1>

<p align="center">
  A headless network music player for the Banana Pi BPI-M2-Ultra:<br>
  Spotify Connect and a local library, out to a USB amplifier,<br>
  with a 480x320 now-playing display.
</p>

<p align="center">
  <img src="docs/img/boot-splash.png" alt="Boot splash on the 480x320 display" width="480">
</p>

---

## Contents

- [Features](#features)
- [Hardware](#hardware)
- [Architecture](#architecture)
- [Repository layout](#repository-layout)
- [Installation (fresh box)](#installation-fresh-box)
- [Spotify setup](#spotify-setup-one-time-per-controlling-account)
- [Local music](#local-music)
- [Qobuz](#qobuz)
- [LMS / Squeezelite](#lms--squeezelite-optional)
- [Bluetooth headphones](#bluetooth-headphones)
- [Setup web UI and display menu](#setup-web-ui-and-display-menu)
- [Room EQ (REW) and CamillaDSP](#room-eq-rew-and-camilladsp)
- [Display](#display)
- [Remote control](#remote-control-ir)
- [Power-off](#power-off)
- [Operations cheat sheet](#operations-cheat-sheet)
- [Verified working](#verified-working)

## Features

- **Spotify Connect** device ("BPi-M2U-Streamer") via the official Spotify Soloist client. Any Premium account can control it from the normal Spotify app.
- **Local library** (mp3/flac) from `/mnt/music_library`, served by MPD and controllable from any MPD client app or `mpc`.
- **USB amp hotplug**: the audio output follows the USB amplifier when it is plugged in and falls back to onboard audio when it is not. Playback resumes on the new card without manual steps.
- **Last one started wins**: starting Spotify pauses MPD (resumed when the Spotify session ends); starting MPD pauses Spotify.
- **Equalizer** for all sources (10-band graphic, presets, bypass), adjusted live in the web UI; presets also from the display menu.
- **Now-playing display** with album art, progress, a boot splash and a bouncing-picture screensaver; a headphone icon shows while Bluetooth headphones are the output, with the codec (LDAC in green, SBC in grey) beside it.
- **Bluetooth headphones** (optional): connected headphones become the output for all sources, through the equalizer; see [Bluetooth headphones](#bluetooth-headphones).
- **Setup without SSH**: a small web UI (Wi-Fi, Ethernet, audio output, equalizer, Spotify key, display flip, remote key map, host name, time zone) and a touch/remote menu on the display; a fresh box with no network opens its own setup hotspot.
- **Self-maintaining**: Soloist builds expire after 90 days, so a weekly timer fetches the latest build.

## Hardware

| | |
|---|---|
| Board | Banana Pi BPI-M2-Ultra (Allwinner sun8i-r40, quad Cortex-A7 @ 1.2 GHz, armhf) |
| OS | [Armbian](https://www.armbian.com/boards/bananapim2ultra) 26.11 (Debian trixie), hostname `BPi-M2U-Streamer` |
| RAM / storage | 2 GB + zram swap; 7 GB eMMC |
| Audio out | USB power amplifier (ALSA card, auto-detected); test unit: SMSL USB audio |
| Music library | mounted at `/mnt/music_library` |
| Display | 480x320 ILI9486 SPI LCD on spi0 (`/dev/fb0`, 16 bpp RGB565, driver `fb_ili9486`) |
| Network | Ethernet or Wi-Fi (LAN) |

## Architecture

```
 Spotify app ──LAN──▶ Soloist ──▶ PulseAudio (system mode) ─┐
                         │                                   ├─▶ "streamer_out" (EQ) ─▶ "dmixer" (dmix, AUDIO_RATE, S32) ─▶ USB DAC
 MPD client ──:6600─▶ MPD ───────────────────────────────────┘        (onboard as fallback)
                         ▲
        streamer-source-event (polls MPD, Soloist and LMS every 2 s: last one started
                               wins, writes display state) ─▶ music-display ─▶ /dev/fb0
```

Two independent players share one ALSA card via `dmix`:

- **MPD** (Debian package) serves `/mnt/music_library`, bound to `0.0.0.0:6600`, and writes to the `streamer_out` PCM (the equalizer in front of `dmixer`, see [Equalizer](#equalizer)) directly (not through PulseAudio, which Debian's ALSA config would otherwise route `default` to).
- **Spotify Soloist** (official headless client, arm32 build from the Spotify CDN) makes the box a Spotify Connect device. It runs as user `soloist` and plays through a system-mode PulseAudio server (`streamer-pulseaudio.service`) whose single ALSA sink is the same `streamer_out` PCM that MPD uses.

Both players actually open `streamer_out`, which is a plain `plug` onto `dmixer` unless an EQ engine is chosen. With the CamillaDSP engine it is the loopback path described in [Room EQ (REW) and CamillaDSP](#room-eq-rew-and-camilladsp).

### Audio routing

`streamer-audio-default.sh` keeps `/etc/asound.conf` pointing at the USB sound card when present and at onboard audio otherwise. It sets the card's volume control to `PCM_VOLUME` percent (default 60, from `/etc/default/streamer-audio`) on activation. The control is detected at runtime (`PCM`, `Master`, `Speaker`, `Headphone`, `Digital`, else the first control with playback volume; `PCM_CONTROL` overrides it), because many USB DACs do not call it `PCM`.

Besides `/etc/asound.conf` the script generates every player config that depends on the audio mode, rate and format (see [Sound quality](#sound-quality)): MPD's audio output in `/etc/mpd_local.conf` (included by `/etc/mpd.conf`), PulseAudio's sample spec in `/etc/pulse/daemon.conf.d/streamer.conf` and its sink in `/etc/pulse/streamer-sink.pa` (included by `system.pa`). Read-only helper modes show what it would do: `streamer-audio-default.sh caps <cardnum>` (formats and rates the card supports), `effective <cardnum>` (the clamped format and rate), `mixer <cardnum>` (the volume control) and `render <cardnum>` (every generated file, nothing written).

udev fires one event per sound subdevice in no guaranteed order. The card event can arrive long before the driver has registered its PCM devices, and before udev fixes `/dev/snd` permissions from root:root 600 to root:audio 660. So every event recomputes the desired default from what is actually present:

- `/etc/asound.conf` is rewritten only when the result changes.
- `streamer-pulseaudio`, `mpd` and `soloist` are restarted once, after the *mpd user* can really use the target card (shared mode: play a few frames into the new dmix; exclusive mode: the device nodes are accessible). They are all stopped first and then started again, so no player keeps the old dmix or the card open. The marker file `/run/streamer-audio-active` records card, mode, rate and format (`KEY=value` lines; the display and the web UI read it), so changing any of them restarts the players once.
- The lock is held only for the short read/write sections, never while waiting for the device, so parallel udev workers do not queue up at boot.
- A udev event never waits for the device: udev runs a card's child events (`pcmC*D*p`, `controlC*`, the ones that set the permissions) only after the card's own event has finished, so waiting there waits for itself (this used to hold every player back for the full 30 s timeout at boot). The event probes once; if the device is not usable yet, a transient unit `streamer-audio-wait-<seq>` runs `scan` outside udev, and usually a later child event gets there first.
- A oneshot service runs the same logic in `scan` mode at boot (covers "amp already connected at power-on"). MPD is ordered after it via a drop-in so it never opens a stale default.

`dmixer` is a `dmix` soft-mixer (group-shared, `ipc_perm 0660`, so MPD and PulseAudio can both attach), so both players can hold the card open at once. Without it the second player fails with "Device or resource busy". Each card, rate and format gets its own dmix `ipc_key`, so a change never joins a shared-memory segment left by the previous configuration's players. `streamer_hw` is the card's plain hw device, used by the players in exclusive mode.

### Sound quality

Two modes, chosen in the web UI (Audio tab, *Sound quality*) or with `streamer-config audio-quality shared <rate>` / `audio-quality exclusive`. They are stored as `AUDIO_MODE` and `AUDIO_RATE` in `/etc/default/streamer-audio`. Everything is **DAC-neutral**: the formats and rates the active card supports are read at runtime (`/proc/asound/cardN/stream0` for USB cards, `aplay --dump-hw-params` otherwise, cached in `/var/lib/streamer/audio-caps/` for cards that are busy), and the choice is clamped to them. The rate is the requested one if the card has it, else the highest it has below it; the format is the best one at that rate, in the order S32_LE, S24_LE, S24_3LE, S16_LE. Real content is at most 24 bit; the 32-bit container keeps software volume (and the equalizer) at full resolution.

**Shared, fixed rate** (`AUDIO_MODE=shared`, default; recommended):

- dmix runs at `AUDIO_RATE` (default **96 kHz**; 44.1, 48, 88.2, 96, 176.4 or 192 kHz) in the card's best format, S32_LE on typical USB hi-res DACs.
- MPD writes into it at exactly that rate and format (`format "<rate>:32:2"`). Content at that rate passes through unchanged (only padded from 24 to 32 bit); everything else is converted once by MPD's `soxr` "very high" resampler.
- PulseAudio uses the same sample spec, so its sink never converts; Spotify (44.1 kHz) is resampled once with `soxr-vhq`.
- All players can play at the same time and switching is seamless. Not bit-perfect when the content rate differs from the dmix rate (inaudible with soxr VHQ, but it costs CPU; 192 kHz costs the most).

**Bit-perfect, native rate** (`AUDIO_MODE=exclusive`):

- No dmix: MPD and PulseAudio open the card's hw device (`streamer_hw`) directly. MPD follows each track's rate (`format "*:32:2"`, `auto_resample "no"`, `auto_format "yes"`: only the bit depth is adapted to the card). PulseAudio starts at 44.1 kHz with `avoid-resampling = yes`, so Spotify reaches the DAC untouched, and suspends the sink 1 s after Spotify goes idle (`module-suspend-on-idle timeout=1`), so MPD can open the card.
- Only one player can hold the card. `streamer-source-event` hands it over: a pre-empted player is **stopped** instead of paused (MPD: song and position are saved in `/var/lib/streamer/mpd-resume.json`; LMS: `stop`; Spotify: pause, PulseAudio suspends the sink after 1 s), a paused MPD is stopped too when another source starts (it would keep the device open), and PulseAudio is asked to retry the card once it is free. When the source that pre-empted MPD ends, MPD resumes at the saved position. When MPD is started while another player holds the card, MPD fails with "Device or resource busy"; the watcher sees that error, stops the other players, waits for the card and starts MPD again. Squeezelite plays to `streamer_hw` with `-C 1` in this mode. Expect a gap of about a second at each hand-over.
- Volume: the DAC's own volume control by default (`AUDIO_MIXER=hardware`, detected at runtime), so the digital path stays bit-identical; MPD's 85 % start volume from `20-volume.conf` then applies to the DAC. A DAC without a volume control falls back to MPD's software volume (harmless at 32 bit, but not bit-identical below 100 %), and `AUDIO_MIXER=software` forces that. No equalizer in this mode.
- The left/right test sound in the web UI only works while no player holds the card.

The display header shows the format of what is playing: e.g. `FLAC 96/24` (MPD's decoder format), `44.1/16` for Spotify, and in shared mode the dmix rate when the content is converted (`FLAC 44.1/16 > 96k`).

The DAC's volume control is a fixed reference level: the audio script sets it to `PCM_VOLUME` (60% by default) when a card is activated. MPD uses a *software* mixer (`mixer_type "software"`), set to 85%, which sounds equal in loudness to Spotify at 100%. MPD keeps the value in its state file, so on a fresh install run `mpc volume 85` once so that it can be set below Spotify, which plays at 100% and is otherwise quieter than normally mastered music. Some DACs report their control as 0 to +16 dB, so high settings may clip digitally; keep it moderate and set loudness on the amplifier. Re-check this value when the DAC or amplifier changes.

Not yet measured on hardware (needs the test box): CPU of soxr VHQ at 96/192 kHz in PulseAudio and MPD at the same time, USB stability at 192 kHz/S32, and the exclusive hand-over in every direction. See `docs/plans/hires-audio.md`.

### Equalizer

One EQ for every source sits in the ALSA chain in front of the dmix, so MPD and Spotify (and Squeezelite, once added) all go through it. Stage 1 uses **alsaequal** (`libasound2-plugin-equal`) with the **caps Eq10** LADSPA plugin, both Debian packages: a 10-band graphic EQ at 31, 63, 125, 250, 500 Hz, 1, 2, 4, 8, 16 kHz. Plan and background: [docs/plans/equalizer.md](docs/plans/equalizer.md).

```
players ─▶ streamer_out (plug, S32) ─▶ streamer_preamp (softvol "EQ Preamp") ─▶ streamer_eq (Eq10, float) ─▶ dmixer
           bypassed: streamer_out ─▶ dmixer
```

- `streamer-audio-default.sh` writes these PCMs into `/etc/asound.conf` next to `dmixer` (function `eq_conf_for`). The readiness check before restarting the players still opens `dmixer`.
- **Live changes**: the 10 band values live in `/var/lib/streamer-eq/alsaequal.bin`, a file every player maps into memory, so moving a slider is heard at once without a restart. The file must be writable by group `audio` (mpd, pulse, squeezelite); `streamer-eq-restore.service` creates it that way at boot.
- **Headroom**: an `EQ Preamp` softvol stage (on the card's mixer, 0.5 dB steps, 0 to -12 dB) lowers the level by the largest boost, so boosted bands cannot clip. A fixed value can be forced with `"preamp_db": -6` in `/etc/streamer-eq.json`.
- **Bypass** (`EQ_BYPASS=1` in `/etc/default/streamer-audio`) makes `streamer_out` a plain plug on `dmixer`, so the signal is not touched. Switching it rewrites `asound.conf` and restarts the players once (`streamer-audio-default.sh reload`). The EQ is also bypassed automatically when the plugins are not installed and when bit-perfect mode (`BIT_PERFECT=1`, hi-res plan) is on; the web UI then greys the EQ out.
- **Settings** (`/etc/streamer-eq.json`): bands in dB, the current preset, own presets, the backend. They are re-applied at boot and after a card switch by `streamer-config eq-restore` (`streamer-eq-restore.service`).
- **Steps**: Eq10's mixer controls map 0..100 onto -48..+24 dB, so a band moves in 0.72 dB steps. Values are rounded down (never more boost than asked), so "flat" is really -0.48 dB on every band, a tiny level drop and no colouring. The real values are shown in the API (`applied_db`).
- **NEON build** (optional, recommended): Debian's `caps.so` runs the ten bands in scalar code. `tools/build-caps-neon.sh` (run as root on the box, about 2 minutes plus build dependencies; needs `deb-src` in `/etc/apt/sources.list.d/debian.sources`) rebuilds caps from the Debian source with `-mfpu=neon-vfpv4` and a NEON band loop (`tools/caps-neon/eq10-neon.patch`) and installs `/usr/local/lib/ladspa/caps-neon.so`. `streamer-audio-default.sh` uses it when it exists; run `streamer-audio-default.sh scan` afterwards. The Debian package stays installed as the fallback (delete the file to go back). Eq10 then costs about 2.3 % instead of 5.3 % of one core at 96 kHz; the output differs from the stock plugin by less than -130 dBFS. Re-run after a Debian `caps` update. Background: [docs/plans/eq10-neon.md](docs/plans/eq10-neon.md).
- **Backends**: `streamer-config` talks to the EQ through an `eq_backend` interface (`alsaequal`, `camilladsp` for room correction, or `none`; chosen by `EQ_BACKEND` in `/etc/default/streamer-audio`, web UI: Room EQ, engine); the contract is documented above `class EqBackend` in `bin/streamer-config`.

CLI (also used by the display menu):

```sh
streamer-config eq-state                      # JSON
streamer-config eq-preset Loudness            # Flat, Bass+, Loudness, Voice or an own preset
streamer-config eq-set 3 2 1 0 0 0 0 1 2 3    # dB at 31 Hz .. 16 kHz, -12..+12
streamer-config eq-bypass on|off|toggle
amixer -D streamer_eq                         # the raw Eq10 controls (0..100)
```

Not yet measured on the box: CPU load of the EQ at 44.1/96/192 kHz.

### MPD, Spotify and LMS: last one started wins

`streamer-source-event` (it replaces `streamer-soloist-event`; the old unit name stays as an alias) polls every source every 2 s: `mpc status`, `soloist ctl now --json` and, when squeezelite runs, the LMS JSON-RPC `status` of this player. When a source starts playing it pauses every other source that plays; if several start in the same tick, Spotify beats LMS beats MPD. MPD is resumed when the source that paused it ends its session (Spotify session closed, LMS stopped or offline), unless something else plays by then; a flag file `/var/lib/streamer/mpd-paused-by-<source>` remembers this. LMS gets the same auto-resume only with `LMS_AUTO_RESUME="1"` (web UI: LMS, Advanced). Spotify is never resumed automatically. The watcher also writes the display state files `spotify.json` and `lms.json`.

**Resume after power loss.** The source that plays is recorded in `/var/lib/streamer/last-playing.json` (only when it changes, fsynced, so a box that is simply unplugged keeps it). "Nothing plays" is recorded only after 6 s, so a clean shutdown or reboot and the gap between two tracks do not clear it; pausing or stopping does. At start-up the watcher resumes the recorded source as soon as it can take the command (MPD answers, LMS sees the player, Soloist is logged in), unless something plays already; it gives up after 2 minutes. MPD starts paused at its saved song and position (`restore_paused "yes"`, state saved every 15 s with `state_file_interval "15"`, only while something changes), so the watcher alone decides whether it plays; after a power loss the position is up to 15 s old. LMS usually resumes the player by itself when squeezelite reconnects; the watcher then has nothing to do. Spotify resume (`soloist ctl play`) depends on Soloist keeping the session and is not verified. `STREAMER_RESUME_ON_BOOT=0` in `/etc/default/streamer-source` turns it off. The watcher is not ordered after MPD, so a slow MPD (a missing music disk costs it 10 s) does not delay LMS or Spotify.

With `STREAMER_SOURCE_PREEMPT=stop` in `/etc/default/streamer-source`, pre-empted players are stopped instead of paused (for a future bit-perfect mode that needs the device released). `STREAMER_SOURCE_DRYRUN=1 STREAMER_SOURCE_FIXTURES=<dir> streamer-source-event --once` runs one tick against fixture files and only logs commands; `python3 -m unittest discover -s tests` runs the offline tests.

### Soloist updates

Soloist builds expire 90 days after their build date (exit code 10). `streamer-soloist-update.timer` re-downloads the latest arm32 build weekly, replaces `/opt/soloist` if it changed, and restarts `soloist`.

## Bluetooth headphones

Optional. The streamer sends audio to Bluetooth headphones (A2DP source) through the same equalizer as the DAC. Hardware: the onboard AP6212 controller (`hci0`); no dongle needed.

```sh
apt-get install -y bluez bluez-alsa-utils libasound2-plugin-bluez
systemctl disable --now bluealsa-aplay        # plays incoming audio; not wanted
install -Dm644 systemd/bluealsa.service.d/10-source-only.conf /etc/systemd/system/bluealsa.service.d/10-source-only.conf
cp systemd/streamer-bt.service /etc/systemd/system/
systemctl daemon-reload && systemctl restart bluealsa && systemctl enable --now streamer-bt
```

**LDAC.** bluealsa is started by `streamer-config bluealsa-exec` (via `10-source-only.conf`) with `-c LDAC --ldac-quality=high` only while the Wi-Fi radio is idle. The AP6212 shares one 2.4 GHz radio between Wi-Fi and Bluetooth, and LDAC at about 990 kbit/s stutters (1 s sound, 1 s silence) next to an active Wi-Fi link even when Ethernet carries the traffic; SBC (about 330 kbit/s) does not. So with Wi-Fi up the box offers SBC only, and after Wi-Fi goes down (steady for 15 s) `streamer-bt` restarts bluealsa with SBC + LDAC; the headphones reconnect by themselves and negotiate per device (those without LDAC keep SBC). Switch Wi-Fi off in the display menu ("Wi-Fi off (needs Ethernet)"), the web UI (Network tab) or with `streamer-config wifi off|on`; it is refused while Ethernet has no address, remembered across reboots, and turns itself back on if the box has no network for 90 s. `bluealsa-cli status` shows the offered codecs (`A2DP-source : SBC LDAC`), `bluealsa-cli info <pcm>` the selected one during playback. **Known limit (2026-12-02):** on the BPi-M2 Ultra's AP6212 Bluetooth does not work reliably while Wi-Fi is up, even with SBC only (reported by the user, cause not investigated); use Ethernet with Wi-Fi switched off for headphones. Unknown whether a newer board with a better combo chip or a USB Bluetooth dongle is fine. The codec is not switched on a live link: BlueZ refused that with these headphones and dropped the connection.

Pair in the web UI (Audio tab, "Bluetooth headphones": put the headphones in pairing mode, Search, Pair) or on the CLI: `streamer-config bt-scan`, `streamer-config bt-pair <mac>`. The newest pairing becomes `BT_DEVICE` in `/etc/default/streamer-audio`; `bt-select`, `bt-connect on|off` and `bt-forget` manage the rest. Bluetooth as a whole is switched off and on with the display menu row "Bluetooth: On/Off" or `streamer-config bt-power on|off`; off is remembered across reboots.

How it works: `streamer-bt.service` polls the selected headphones. When they are connected and bluez-alsa has their stream, it writes the MAC to `/run/streamer-bt-active` and runs `streamer-audio-default.sh reload`. With that file present the script ends the chain in the headphones: `streamer_out` -> preamp -> alsaequal -> `streamer_bt` (`bluealsa:DEV=<mac>,PROFILE=a2dp`) instead of `dmixer`, shared mode at 48 kHz, so MPD, Spotify and LMS all go through the EQ and the live sliders work. When the headphones leave (three bad polls, about 6 s) the file is removed and the chain returns to the DAC. The display shows a headphone icon in its header while they are the output; the display menu has a "Connect <name>" / "Headphones off" row, and the remote action `headphones` (`streamer-config bt-toggle`, map it to a key in the Remote tab) flips between headphones and DAC. **Disconnect** (web UI, or `streamer-config bt-connect off`) sets `BT_HOLD=1`: the sound goes back to the DAC and the watcher stops reconnecting until you press Connect or switch the headphones off and on again. While connected: bit-perfect mode is parked (A2DP is lossy), and with the CamillaDSP engine the room EQ is skipped (it corrects the loudspeakers) while the 10-band user EQ runs in ALSA. The players restart on every switch.

Verified on the test box 2026-12-01 with Moondrop Golden Ages 2 (SBC, 48 kHz): pairing from the web UI, connecting, sound from LMS/MPD through the EQ, switching to the DAC and back, Disconnect hold, `bt-toggle`. LDAC (high quality, S32_LE 48 kHz) negotiated and playing with the same headphones on 2026-12-02. Not verified: reconnect after the headphones power-cycle on their own, Spotify over Bluetooth, the remote key, the display menu row on a panel. Details and the problems met on the way: [docs/plans/bluetooth.md](docs/plans/bluetooth.md).

## Repository layout

| Path | Deployed to | Purpose |
|---|---|---|
| `tools/build-caps-neon.sh`<br>`tools/caps-neon/eq10-neon.patch` | `/usr/local/lib/ladspa/caps-neon.so` (built on the box) | caps LADSPA plugins rebuilt with NEON for the equalizer, see [Equalizer](#equalizer) |
| `pulse/system.pa` | `/etc/pulse/system.pa` | PulseAudio system-mode config: one ALSA sink (`soloist-sink`) from the generated `/etc/pulse/streamer-sink.pa` (shared: `streamer_out` = EQ, then `dmixer`, at its rate/format; exclusive: `streamer_hw` with suspend-on-idle), plus a local unix socket with anonymous auth |
| `pulse/daemon.conf` | `/etc/pulse/daemon.conf` | `soxr-vhq` resampler; sample format/rate come from the generated `/etc/pulse/daemon.conf.d/streamer.conf` |
| `systemd/streamer-pulseaudio.service` | `/etc/systemd/system/` | Runs PulseAudio in system mode (root, group audio) after the audio-default scan; restarted on card switch |
| `systemd/soloist.service` | `/etc/systemd/system/` | Runs Soloist as user `soloist`, name `PLAYER_NAME` from `/etc/default/streamer-player`, data dir `/var/lib/soloist`, 1 GB cache, initial volume 100% (brings Spotify closer to MPD in loudness), WebSocket API on 127.0.0.1:8934; clears the MPD-paused flag on start |
| `bin/streamer-source-event`<br>`systemd/streamer-source-event.service` | `/usr/local/bin/`<br>`/etc/systemd/system/` | Source arbiter for MPD, Spotify and LMS (last one started wins, MPD auto-resume) and display state files `/var/lib/music-display/spotify.json` and `lms.json`. Alias `streamer-soloist-event.service` |
| `default/squeezelite`<br>`bin/streamer-squeezelite`<br>`systemd/squeezelite.service` | `/etc/default/squeezelite`<br>`/usr/local/bin/`<br>`/etc/systemd/system/` | Optional LMS player: settings (written by the web UI), wrapper that builds the squeezelite command line, native unit that replaces Debian's SysV init script (user `squeezelite`, group `audio`) |
| `bin/streamer-soloist-mdns`<br>`systemd/soloist.service.d/10-mdns-lan.conf` | `/usr/local/bin/`<br>`/etc/systemd/system/soloist.service.d/` | Publishes Soloist's Spotify Connect service via avahi with the LAN addresses (Soloist itself advertises the WireGuard address, so phones could not find it for pairing); rewritten on every Soloist start |
| `bin/streamer-soloist-update.sh`<br>`systemd/streamer-soloist-update.{service,timer}` | `/usr/local/bin/`<br>`/etc/systemd/system/` | Weekly Soloist re-download from soloist-builds.spotifycdn.com |
| `default/streamer-player` | `/etc/default/streamer-player` (kept if present) | `PLAYER_NAME` (default `ClairesStreamer`): the one name of the box in Spotify Connect and LMS, read by `soloist.service` and `streamer-squeezelite`; web UI: System, Player name |
| `default/streamer-audio` | `/etc/default/streamer-audio` | `PCM_VOLUME` (DAC volume applied on card activation, default 60), `PCM_CONTROL` (empty = detect), `AUDIO_CARD` (force one card by id; empty = USB first), `AUDIO_MODE` (`shared` / `exclusive`), `AUDIO_RATE` (shared mode, default 96000), `AUDIO_MIXER` (exclusive mode, `hardware` default / `software`), `EQ_BYPASS` (1 = equalizer out of the chain), `EQ_BACKEND` (`alsaequal` default / `camilladsp` / `none`, set by the web UI) |
| `bin/streamer-audio-default.sh` | `/usr/local/bin/` | Event-driven (`add <card>` / `remove` / `scan` all do the same): recompute the default card, detect its formats/rates, update `/etc/asound.conf`, `/etc/mpd_local.conf` and the PulseAudio sample spec and sink, restart players once the target is usable. Mode `reload` rewrites and restarts the players (EQ bypass switch). Read-only modes `caps`, `effective`, `mixer`, `render` |
| `systemd/streamer-audio-default.service` | `/etc/systemd/system/` | Oneshot at boot, runs the script in `scan` mode after `sound.target` |
| `systemd/streamer-bt.service`<br>`systemd/bluealsa.service.d/10-source-only.conf` | `/etc/systemd/system/`<br>`/etc/systemd/system/bluealsa.service.d/` | Optional Bluetooth headphones: `streamer-config bt-watch` follows the selected headphones and switches the audio chain; bluealsa runs as A2DP source only (see [Bluetooth headphones](#bluetooth-headphones)) |
| `systemd/streamer-eq-restore.service` | `/etc/systemd/system/` | Oneshot at boot (and after a card switch): creates the shared EQ controls file and re-applies `/etc/streamer-eq.json` (bands, preamp) |
| `udev/99-usb-audio.rules` | `/etc/udev/rules.d/` | Runs the script on sound-card add/remove events |
| `mpd/mpd.conf` | `/etc/mpd.conf` | Music dir `/mnt/music_library`, bound to 0.0.0.0; includes the generated `/etc/mpd_local.conf` (`soxr` resampler, ALSA output: shared = `streamer_out` (alsaequal EQ or the CamillaDSP loopback, then `dmixer`) at `AUDIO_RATE`, exclusive = `streamer_hw` at the track's rate) |
| `systemd/mnt-music_library.mount.d/10-rescan.conf`<br>`systemd/streamer-library-rescan.service` | `/etc/systemd/system/mnt-music_library.mount.d/`<br>`/etc/systemd/system/` | Every mount of the music library pulls in the oneshot, which runs `mpc update` (a mount unit cannot run commands itself) |
| `systemd/mpd.service.d/10-after-audio-default.conf` | `/etc/systemd/system/mpd.service.d/` | Orders MPD after the audio-default scan |
| `systemd/mpd.service.d/20-volume.conf` | `/etc/systemd/system/mpd.service.d/` | Sets MPD's software volume to 85% on every start (MPD only saves it on a clean shutdown, so it came back at 100% after a power-off) |
| `overlay/bpi-m2u-ili9486.dts` | `/boot/overlay-user/` (compiled to `.dtbo`) | Device tree overlay for the ILI9486 SPI panel (spi0, rotate 90, `bgr`) and its touch controller (spidev at CS1); enabled with `user_overlays=bpi-m2u-ili9486` in `/boot/armbianEnv.txt` |
| `bin/streamer-ir`<br>`systemd/streamer-ir.service`<br>`default/streamer-ir.json` | `/usr/local/bin/`<br>`/etc/systemd/system/`<br>`/etc/streamer-ir.json` (kept if present) | IR remote control: scancodes from the SoC's IR receiver to MPD / Spotify actions |
| `bin/streamer-config`<br>`web/index.html`<br>`systemd/streamer-config.service` | `/usr/local/bin/`<br>`/usr/local/share/streamer-config/`<br>`/etc/systemd/system/` | Setup web server on port 80, PIN-protected, plus the offline hotspot watchdog; also the CLI behind the display menu (see [Setup web UI](#setup-web-ui-and-display-menu)) |
| `lib/streamer_dsp.py` | `/usr/local/lib/streamer/` | Used by `streamer-config`: REW filter import, filter maths and automatic preamp, CamillaDSP config and websocket, measurement signals. Standard library only |
| `tests/` | not deployed | Unit tests for `lib/streamer_dsp.py` with sample REW exports: `python3 -m unittest discover -s tests` |
| `deploy/install_camilladsp.sh`<br>`systemd/camilladsp.service`<br>`modules-load.d/snd-aloop.conf`<br>`modprobe.d/snd-aloop.conf` | run on the box<br>`/etc/systemd/system/`<br>`/etc/modules-load.d/`<br>`/etc/modprobe.d/` | Optional EQ engine for room EQ: downloads the pinned CamillaDSP release (checksum-verified), loads `snd-aloop` as card `Loopback`, installs the service (see [Room EQ](#room-eq-rew-and-camilladsp)) |
| `modules-load.d/spidev.conf` | `/etc/modules-load.d/` | Loads `spidev` at boot for the touch controller |
| `upmpdcli/upmpdcli.conf` | `/etc/upmpdcli.conf` | UPnP/OpenHome renderer in front of MPD, Qobuz plugin enabled (FLAC 16/44.1), UPnP bound to `wlan0`; no credentials |
| `deploy/install_upmpdcli.sh` | run on the box | Adds the upmpdcli apt repo, builds upmpdcli for armhf, installs it with the Qobuz plugin and the config |
| `deploy/deploy_music_display.sh` | run on the box | Installs the now-playing display: Pillow framebuffer app, C RGB565 converter, config, systemd unit, cursor-blink drop-in. Backs up the old install and rolls back if the service does not stay up |
| `deploy/install_bootsplash.sh` | run on the box after the display is deployed | Quiet boot (serial console only), boot splash and its systemd service |
| `deploy/tag_from_folders.py` | run on the box | Tags audio files with artist/album from `<Artist>/<Album>/file` folders |
| `tests/run.sh`<br>`tests/fixtures/snd/` | not deployed | Local checks (`bash tests/run.sh`): shell syntax and shellcheck, fixture tests for capability detection, clamping and the generated configs (`test_audio_default.sh`), the exclusive-mode hand-over, the display format label and `streamer-config` in dry-run mode (`test_hires_python.py`), the generated `asound.conf` with the EQ on/bypassed (`test_audio_conf.sh`) the EQ backend (`test_eq.py`), and the source arbiter, LMS parsing, display, IR and LMS backend against hand-made LMS JSON-RPC fixtures (`test_sources.py`). Runs on any Linux machine; nothing touches the system |
| `docs/plans/` | not deployed | Feature plans with their status |
| `docs/img/` | not deployed | README images (boot splash, logo), rendered from the same drawing code the box uses |

## Installation (fresh box)

### Base image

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

# display overlay (see "Display"), then reboot before the next two steps
install -d /boot/overlay-user
cp overlay/bpi-m2u-ili9486.dts /boot/overlay-user/
dtc -@ -I dts -O dtb -o /boot/overlay-user/bpi-m2u-ili9486.dtbo \
    /boot/overlay-user/bpi-m2u-ili9486.dts
grep -q '^user_overlays=' /boot/armbianEnv.txt \
    || echo 'user_overlays=bpi-m2u-ili9486' >> /boot/armbianEnv.txt

# display + boot splash (see "Display")
bash deploy/deploy_music_display.sh
bash deploy/install_bootsplash.sh
```

`soloist.service` is enabled but does not start until an API key is stored (next section): it has `ConditionPathExists=/var/lib/soloist/credentials/api_key`, so without the key systemd skips it at boot instead of restarting a failing Soloist every 5 s.

## Spotify setup (one-time, per controlling account)

1. Generate a Soloist API key at <https://developer.spotify.com/dashboard/soloist>. The generating account must be Premium.
2. Store it on the box and start the service:

   ```sh
   echo '<API_KEY>' | runuser -u soloist -- /usr/local/bin/soloist \
       setup-api-key -D /var/lib/soloist
   systemctl enable --now soloist
   ```

3. On a phone on the same LAN, open Spotify and pick the player name (`PLAYER_NAME` in `/etc/default/streamer-player`, default `ClairesStreamer`) in the device picker. The session is stored in `/var/lib/soloist` and restored across reboots.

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

## Qobuz (optional, experimental)

Not part of the default install and not enabled on the reference box. MPD 0.24 has no Qobuz plugin and Qobuz has no Connect client for Linux, so the only route found is **upmpdcli**: a UPnP/OpenHome renderer in front of MPD plus a Qobuz browser. Limits to know before trying it:

- The **official Qobuz app cannot see the streamer** (it only lists licensed Qobuz Connect devices). You need a third-party UPnP control app (BubbleUPnP, Linn Kazoo, mConnect) as a second app next to Spotify and your MPD client.
- Qobuz plays through MPD, so "last one started wins" with Spotify applies as for local files, but a Qobuz queue replaces MPD's queue. Display metadata and the touch button with Qobuz were not tested.
- Tested only as far as installing, logging in and discovery on the LAN; no track was played.

`deploy/install_upmpdcli.sh` adds the upmpdcli apt repo, builds libnpupnp, libupnpp and upmpdcli from source (the repo has no armhf build of the core packages for trixie; about an hour on the A7), installs them with the Qobuz plugin and `upmpdcli/upmpdcli.conf` (FLAC 16/44.1, UPnP bound to `wlan0`; change `upnpiface` for Ethernet). The script as a whole was not run end to end. Log in once with OAuth, so no password is stored on the box:

```bash
python3 /usr/share/upmpdcli/cdplugins/qobuz/qobuz-init-oauth.py
```

Open the printed URL that contains the box's LAN address in a browser on the same network.

## LMS / Squeezelite (optional)

The box can be a player for a Lyrion Music Server (LMS, formerly Logitech Media Server) that runs elsewhere on the LAN; LMS itself is not installed on the box. `squeezelite` plays into the same `dmixer` as MPD and Soloist, so nothing in the audio chain changes, and it follows the same "last one started wins" rule. The display shows title, artist, album, progress and cover with an "LMS" badge; the touch button and the remote control LMS while it is the active source.

Install (disabled until switched on in the web UI):

```sh
apt-get install -y squeezelite
install -m644 default/squeezelite /etc/default/squeezelite
# Debian's package only has a SysV init script, which starts a root player on the
# default device right away: stop it; our native unit replaces it.
/etc/init.d/squeezelite stop; update-rc.d squeezelite disable
id squeezelite >/dev/null 2>&1 || useradd -r -g audio -s /usr/sbin/nologin -d /nonexistent squeezelite
install -m644 systemd/squeezelite.service /etc/systemd/system/
install -m755 bin/streamer-squeezelite /usr/local/bin/
streamer-config lms-init        # stores the fixed player MAC (the player ID in LMS)
systemctl daemon-reload
```

Then open the web UI, tab LMS: switch the player on and set the server (empty = autodiscovery; or `host` / `host:web-port`). The player name is the one shared with Spotify (`PLAYER_NAME` in `/etc/default/streamer-player`, web UI: System, Player name). Settings live in `/etc/default/squeezelite` and are passed by `streamer-squeezelite` as `-o streamer_out -n <name> -m <mac> -C 5 -r <dmix rate> -R vX` (bit-perfect mode: `-o streamer_hw -C 1`, no resampling) plus `-s <server>` only when one is set. `-C 5` releases the DAC after 5 s idle. `-R vX` makes squeezelite resample every track to the dmix rate with soxr, as MPD does: ALSA's own converter is either too slow for the R40 (`samplerate_best` underruns) or limited to 16 bit (`speexrate_medium`, the default for incidental ALSA clients). `SL_RESAMPLE=""` turns it off. The server address is kept only on the box, never in this repo.

Metadata comes from the server, not from squeezelite: `streamer-source-event` asks LMS's JSON-RPC API (`http://<lms>:9000/jsonrpc.js`, `status - 1`) every 2 s, using the configured server, else the one squeezelite is connected to (`ss`, port 3483), else UDP discovery. Covers are `/music/<coverid>/cover_300x300.jpg` for the local library and the track's `artwork_url` for radio and streaming plugins (relative URLs get the server prefixed). Internet radio titles of the form "Artist - Title" are split, with the station name as album; the cover cache key includes the title so per-track artwork can follow. If LMS is unreachable, LMS counts as "not playing"; if squeezelite still holds the audio device then, this is only logged.

Updating a box that has `streamer-soloist-event`:

```sh
systemctl disable --now streamer-soloist-event
rm -f /etc/systemd/system/streamer-soloist-event.service /usr/local/bin/streamer-soloist-event
install -m755 bin/streamer-source-event bin/streamer-squeezelite /usr/local/bin/
cp systemd/streamer-source-event.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now streamer-source-event   # also links the old name
```

Then re-run `deploy/deploy_music_display.sh` (LMS state file, badge, touch toggle) and reinstall `bin/streamer-ir`, `bin/streamer-config`, `web/index.html` and `bin/streamer-audio-default.sh` (restarts squeezelite on a DAC change).

## Setup web UI and display menu

`streamer-config` (port 80, `systemd/streamer-config.service`) is a dependency-free Python web server for everything a new or running box needs without SSH. Open the address shown on the display (Menu, Info; also as a QR code) or `http://<hostname>.local`, and log in with the 6-digit PIN from the same screen. The PIN is stored in `/var/lib/streamer-config/pin` (`streamer-config pin new` or the System tab makes a new one). It is plain HTTP for the local network: the PIN and the Spotify key are not encrypted in transit, so do not forward the port to the internet.

| Tab | What it does |
|---|---|
| Status | Interfaces and addresses, service states |
| Network | Scan and join Wi-Fi (saved networks, forget), DHCP or fixed address for Wi-Fi and Ethernet, setup hotspot on/off |
| Audio | Output card (automatic = USB first, or one card forced), DAC volume, left/right test sound, shortcut to the room measurement; sound quality: shared mode with its rate (rates the DAC cannot do are marked) or bit-perfect mode with its volume control, plus what is running now |
| Sound | Equalizer: 10 sliders (±12 dB, heard at once), presets Flat / Bass+ / Loudness / Voice plus own presets, bypass, preamp display; greyed out in bit-perfect mode |
| Room EQ | EQ engine (alsaequal / CamillaDSP / off), REW filter import, room EQ on/off and A/B, response plot, per-filter on/off, room measurement signals (see [Room EQ](#room-eq-rew-and-camilladsp)) |
| Spotify | Store the Soloist API key (starts the service), rename the Connect device |
| LMS | Squeezelite on/off, player name, server (automatic or host[:port]), status (server, player MAC, current track, last error); advanced: idle close time, buffer sizes, LMS auto-resume |
| Display | Rotate the picture 180° (the touch panel follows), idle animation time |
| Remote | Keys seen by the IR receiver, map them to actions (so a new remote can be set up from the browser) |
| System | Host name, time zone, library rescan, Soloist update, restart a service and read its log, reboot, power off |

How it changes things: Wi-Fi and fixed addresses go to `/etc/netplan/50-streamer.yaml` (mode 600, validated with `netplan generate` before `netplan apply`; the system's own netplan files are never edited). The audio choice is `AUDIO_CARD`, the sound quality `AUDIO_MODE`, `AUDIO_RATE` and `AUDIO_MIXER`, all in `/etc/default/streamer-audio`, read by `streamer-audio-default.sh`. The player name (Spotify and LMS) is `PLAYER_NAME` in `/etc/default/streamer-player`. Display flip is `flip` in `/etc/music-display/config.json`.

**Setup hotspot.** If the box has no usable address for 90 s (no Wi-Fi saved, wrong password, no cable) and `hostapd` is installed, it opens the Wi-Fi network `BPi-M2U-Setup` (WPA2, random password shown on the display) with the page at `http://192.168.4.1`; systemd-networkd's built-in DHCP server hands out addresses. The hotspot closes when Wi-Fi settings are saved; after 10 minutes without use it is dropped to retry the normal network. It can be started by hand (Network tab or display menu) and disabled with `"auto_hotspot": false` in `/etc/streamer-config.json`. Whether the Wi-Fi chip can run as an access point is not verified on this hardware.

**Display menu.** Tap the centre of the header (the ≡ icon) or press the remote's `menu` key (`fn` in the shipped map). With the remote, up/down (`prev_artist`/`next_artist`) move, play/pause or next confirms, prev goes back, source closes; on the touch panel tap a row (a second tap confirms) or use the BACK / ▲ / ▼ / OK buttons. The menu offers Info (address, PIN, QR code), audio output, Sound (EQ preset and bypass, plus Room EQ on/off when REW filters are loaded on the CamillaDSP engine), display flip, hotspot, reboot and power off, and closes after 90 s without input. It calls the `streamer-config` CLI, so the display and the web UI share one code path.

## Room EQ (REW) and CamillaDSP

Room correction with filters calculated by REW on a laptop (variant 1 of `docs/plans/room-eq.md`). The box plays the measurement signal, REW measures with the UMIK-1 and calculates the filters, and the web UI imports them. This is not verified on hardware yet: build and test it on the test box, never on the production box.

**Signal path with the CamillaDSP engine**

```
MPD ──────────────┐
Soloist ─▶ Pulse ─┴─▶ streamer_out ─▶ dmix "streamer_loop" ─▶ hw:Loopback,0,0
                                                                    │ (snd-aloop)
           hw:Loopback,1,0 ─▶ CamillaDSP: preamp ─▶ room EQ ─▶ user EQ ─▶ plug:dmixer ─▶ DAC
```

CamillaDSP sits in front of the existing `dmixer`, so the DAC handling, card switching and the readiness check stay as they are. The loopback runs at `AUDIO_RATE` (default 44100) in S32_LE; CamillaDSP computes in 64-bit float and corrects the drift between the loopback clock and the DAC (`enable_rate_adjust`). The loopback card (`Loopback`, index 7) is never offered as an output.

**Install** (once, on the box, from a checkout):

```sh
bash deploy/install_camilladsp.sh      # CamillaDSP v4.1.3 armv7 (aarch64 on an arm64 userland), snd-aloop, service
streamer-config eq-backend camilladsp  # or the Room EQ tab: switches streamer_out, restarts the players once
```

`streamer-config eq-backend none` goes back to the plain path. `camilladsp.service` runs as user `camilladsp` (group `audio`). Before each start it writes `/var/lib/camilladsp/camilladsp.yml` from the settings with `streamer-config camilladsp-config`. The websocket listens on 127.0.0.1:1234 only.

**Measure** (Room EQ tab, "Room measurement"). The box plays a log sweep (20 Hz to 20 kHz), pink noise, or a sweep WAV uploaded from REW, on the left, right or both speakers. The signal goes straight into `dmixer`, so it passes *behind* both EQs: the measurement is always of the uncorrected system, and the EQ settings are not touched. MPD and Spotify are paused, and the DAC is set to `PCM_VOLUME`, the reference level. The level is the signal's RMS in dBFS (default -15; a sweep peaks 3 dB higher). Keep the amplifier volume the same for every measurement. In REW, measure each speaker at the listening position (several positions with MMM or averaging are better). Without REW's loopback timing reference REW uses acoustic timing, which is enough for frequency response.

**Calculate and import.** In REW's EQ window, use a target curve with cut-mostly filters (limit boost to about +3 dB, range about 20-300 Hz). Then use "Export filter settings as text", with Equaliser *Generic* or *Equalizer APO*. REW's CamillaDSP YAML export also works. Paste the file or pick it in the Room EQ tab. Supported filter types are PK, LS/HS (with Q, `6dB`/`12dB` slope, or plain), LSC/HSC, LP/HP/LPQ/HPQ, NO, BP and AP. `BW Oct` widths are converted to Q, decimal commas are accepted, and `None`/`OFF` slots and unsupported lines are reported, not imported.

- **Per channel:** `Channel: L` / `Channel: R` lines in the file give separate left/right sets. Alternatively, import one export per speaker with "Apply to: Left/Right speaker only".
- **Preamp:** computed automatically from the largest boost of the combined response (room EQ + user EQ, worst channel), rounded up to 0.1 dB. The file's own `Preamp:` line is shown for reference but not used.
- **On/off and A/B:** both are applied live over the CamillaDSP websocket (`Reload`, SIGHUP as fallback), without a dropout or a player restart. The preamp includes the room filters even while room EQ is off, so A/B compares at the same level.
- **Single filters:** can be switched off in the list. "Export" downloads the active set in Equalizer APO format.
- **Bit-perfect mode** (hi-res plan): room EQ and the user EQ are bypassed.

The room filters are stored in `/var/lib/streamer-config/room-eq.json`, the user EQ bands in `/etc/streamer-eq.json` (shared with the alsaequal engine of the equalizer plan). CLI: `streamer-config room-import <file> [auto|both|left|right]`, `streamer-config room on|off`.

## Display

480x320 ILI9486 SPI panel on spi0 (`/dev/fb0`, 16 bpp RGB565).

```sh
bash deploy/deploy_music_display.sh   # app, converter, config, service
bash deploy/install_bootsplash.sh     # quiet boot + splash; reboot afterwards
```

`deploy_music_display.sh` expects a working `fb_ili9486` framebuffer at exactly 480x320 @ 16 bpp and refuses to install otherwise. It never touches the device tree, SPI, GPIO, overlays or kernel modules. If the new service does not stay active it restores the previous installation from `/var/backups/music-display-<timestamp>`.

### Panel overlay and colours

The panel is described by `overlay/bpi-m2u-ili9486.dts` (install steps above; the deploy scripts never touch it). The `bgr;` property is required: this panel is wired BGR, and without it red and blue are swapped (a pure-red frame, `0xF800` in RGB565, shows blue). The framebuffer reports standard RGB565, so the app and the C converter need no channel swap. After changing the overlay, recompile the `.dtbo` and reboot.

**Kernel 6.18 and newer: blacklist the DRM driver.** These kernels also ship the DRM driver `ili9486` (`drivers/gpu/drm/tiny`). It binds to the same `ilitek,ili9486` node before `fb_ili9486`, gives `/dev/fb0` the name `ili9486drmfb`, fails with SPI timeouts (`error -110`) and leaves the panel plain white. Keep it out so that the `fbtft` driver binds:

```sh
echo 'blacklist ili9486' > /etc/modprobe.d/blacklist-ili9486-drm.conf
reboot
```

Check with `cat /sys/class/graphics/fb0/name`: it must read `fb_ili9486`, which `deploy_music_display.sh` also requires.

### Touch play/pause button

The panel shield's XPT2046/ADS7846 touch controller is used from the display app, not from the kernel's `ads7846` driver: its pen interrupt is on PI20 (header pin 11), which has no interrupt function on this SoC, and its natural chip select (SPI0 CS1 = PC24) belongs to the eMMC. Instead the overlay declares a plain `spidev` device at CS1 (`/dev/spidev0.1`, module loaded via `modules-load.d/spidev.conf`), and `music_display.py` switches PH24 (header pin 26, the shield's CE1) as chip select, polls PI20 for finger-down and reads the chip over SPI.

A round play/pause button is drawn at the right, above the timeline. Tapping it pauses/resumes MPD (`pause`/`play`), Spotify (`soloist ctl pause|play`, which needs Soloist running) or LMS (JSON-RPC `pause 1|0`), depending on the active source; each tap is logged in the journal. Calibration is under `touch` in `/etc/music-display/config.json`: `swap_xy`, `invert_x`, `invert_y`, `x_min`/`x_max`/`y_min`/`y_max` (raw chip values at the screen edges; with `swap_xy` the raw y range maps to screen x), `enabled`, and `debug` (logs every tap's raw reading and mapped position, for recalibrating with a stylus on the four corners). Overlay or module changes need a reboot.

### What it shows

`/opt/music-display/music_display.py` (service `music-display.service`) renders now-playing info from three sources:

- **MPD**: polled over its TCP protocol (127.0.0.1:6600), including embedded album art.
- **Spotify/Soloist**: `streamer-source-event` writes track metadata to `/var/lib/music-display/spotify.json`, with the position interpolated and refreshed every 2 s while playing. No Spotify Web API is needed.
- **LMS**: the same watcher writes `/var/lib/music-display/lms.json` (same schema, plus the server and player ID that the touch button and the remote use for JSON-RPC commands).

In `auto` mode (state files are listed under `spotify_state` and `lms_state` in the config):

1. A *playing* Spotify or LMS session wins over everything (if both claim to play, the more recently updated file wins).
2. A *paused* Spotify or LMS session stays on screen until playback is stopped.
3. MPD is shown only while it is actually playing, or when there is no active Spotify/LMS session (then its paused or last-track snapshot is shown).

The watcher rewrites the state file every 30 s while a session is playing or paused, so long pauses do not age out of the display's staleness window.

### Idle screen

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
  "spotify_state": "/var/lib/music-display/spotify.json"
}
```

### Performance and boot behavior

- RGB888 to RGB565 conversion runs in a small C shared library (`libfbconvert.so`, built from `rgb565.c` at install time) instead of pure Python.
- Frames are rotated 180° to match the panel mounting.
- Redraws happen only when something visible changes (position bucketed per second).
- `music-display-boot-splash.service` shows the splash (top of this page) while the box boots. `install_bootsplash.sh` also sets a serial-only console, `quiet`, `systemd.show_status=false` and `udev.log_level=0` in `/boot/armbianEnv.txt`, so nothing but the splash appears on the panel.
- A drop-in disables the console cursor blink on fbcon.
- Header: the ≡ menu icon sits in the centre (tap area x 180..300, top 44 px), the format and source pill on the right; a headphone icon left of the menu icon shows while `/run/streamer-bt-active` exists.

## Remote control (IR)

The SoC's IR receiver (`sunxi-ir`, `/dev/lirc0`) is read by `streamer-ir`. It enables the kernel decoders listed under `protocols`, reads scancodes from the receiver's input device (found by sysfs, not by event number) and maps them to actions through `/etc/streamer-ir.json`:

```json
{ "protocols": ["nec"], "volume_step": 5,
  "keys": { "0x45": "play_pause", "0x46": "next" } }
```

Actions: `play_pause`, `play`, `pause`, `stop`, `next`, `prev`, `next_artist`, `prev_artist`, `vol_up`, `vol_down`, `mute`, `source`, `menu`, `room_eq`, `headphones`. `headphones` switches between Bluetooth headphones and the DAC. `room_eq` switches the room EQ on/off whatever plays (`streamer-config room-eq toggle`); the shipped 10-key remote has no free key for it, so map it to a key of your remote in the web UI (Remote tab). The others go to Spotify or LMS while that session is playing or paused (same rule as the display), otherwise to MPD. Volume and mute change MPD's software volume, or the LMS player volume while LMS is active (squeezelite applies it in software); holding a volume key repeats. `next_artist` / `prev_artist` jump to the first track of the next / previous artist in MPD's queue (plain next / prev on Spotify and LMS); `source` cycles MPD → Spotify → LMS, skipping a source that cannot start (LMS needs a connected player with something in its playlist). A scancode that is not in the map is logged as `unmapped scancode 0x...`, so a new remote is set up by pressing each key and reading `journalctl -fu streamer-ir`. Restart the service after editing the map.

The shipped map (`default/streamer-ir.json`) is for the 10-key remote in use:

| Key | Scancode | Action |
|---|---|---|
| left / right | `0x123403` / `0x123405` | `prev` / `next` |
| up / down | `0x123402` / `0x123406` | `prev_artist` / `next_artist` |
| play/pause | `0x123404` | `play_pause` |
| source | `0x123407` | `source` (only leaves MPD if Spotify actually starts) |
| mute | `0x123409` | `mute` (press again to restore) |
| volume up / down | `0x12340a` / `0x12340b` | `vol_up` / `vol_down` |
| fn | `0x123408` | `menu` (opens the setup menu on the display) |
| power | `0x123401` | unmapped on purpose: IR cannot power the box back on |

On a box that already has `/etc/streamer-ir.json` the installer keeps it, so copy the new default over it by hand when the map changes.

## Power-off

The box can simply be unplugged. The root filesystem is journaled ext4 (`/etc/fstab`: `commit=15`, so at most ~15 s of writes are at risk, and the journal is replayed on the next boot). `/var/log` lives in RAM (zram), so logs cost no eMMC writes. The music partition (vfat, no journal) is only written when the library database is updated or files are changed. Do not unplug during such a change. Playback and normal operation never write there.

Whatever was playing at the moment the power went starts again after the next boot (see "Resume after power loss" under *MPD, Spotify and LMS*). Measured on the test box (USB DAC, LMS playing, hard reset): the watcher saw LMS playing 33 s after power-on, before the change 70 s (players restarted at 19 s instead of 51 s).

A clean shutdown is still available: a short press of the board's power button (axp20x-pek, systemd-logind default `HandlePowerKey=poweroff`) or `sudo poweroff`.

## Operations cheat sheet

```sh
systemctl status mpd soloist squeezelite streamer-pulseaudio streamer-source-event music-display
journalctl -fu music-display            # display logs (idle start / resume messages)
cat /etc/asound.conf                    # which card is the current default
cat /run/streamer-audio-active          # card, mode, rate and format the players run with
streamer-audio-default.sh caps 1        # formats/rates card 1 supports
mpc status                              # MPD state
soloist ctl now --json                  # Soloist state
cat /var/lib/music-display/lms.json     # LMS state as seen by the watcher (server, player, track, error)
```

## Verified working

As of 2026-12-01 (test box, not production): Bluetooth headphones as described in [Bluetooth headphones](#bluetooth-headphones); screensaver picture on the panel (also patched into the production display app, the only production change).


As of 2026-11-20:

- MPD plays a test tone through the SMSL USB amp via ALSA (heard at 80% volume, before the default became 60%).
- udev hotplug and the boot scan set the amp card as default output. Unplugging while playing falls back to onboard; plugging in while playing switches to the amp and MPD resumes on it.
- PulseAudio system mode serves `soloist-sink` on the active card; a 440 Hz tone played through the amp as user `soloist` via `/run/pulse/native`.
- Spotify Connect end to end: paired "BPi-M2U-Streamer" from the phone app and streamed through the amp (Soloist v1.4.0.2 arm32). The update timer keeps the build fresh.
