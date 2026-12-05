<p align="center">
  <img src="docs/img/logo.png" alt="BPi M2U Streamer" width="220">
</p>

<h1 align="center">BPi M2U Streamer</h1>

<p align="center">
  A headless network music player for the Banana Pi BPI-M2-Ultra:<br>
  Spotify Connect, a local library and Lyrion Music Server, out to a USB DAC,<br>
  with a 480x320 now-playing display.
</p>

<p align="center">
  <img src="docs/img/boot-splash.png" alt="Boot splash on the 480x320 display" width="480">
</p>

---

## Features

- **Spotify Connect** via the official Spotify Soloist client; any Premium account can play to it from the normal Spotify app.
- **Local library** (FLAC, MP3, …) from `/mnt/music_library`, served by MPD and controllable from any MPD client app or `mpc`.
- **LMS player** (optional): squeezelite makes the box a player for a Lyrion Music Server elsewhere on the LAN.
- **One name everywhere**: Spotify and LMS show the box under the same player name (`PLAYER_NAME`, default `BPi-M2U-Streamer`).
- **Last one started wins**: starting one source pauses the others; MPD resumes when the source that paused it ends.
- **Resume after power loss**: the box can simply be unplugged; whatever was playing starts again after the next boot.
- **USB DAC hotplug**: the output follows the USB DAC when it is plugged in and falls back to onboard audio when it is not; playback continues on the new card.
- **Hi-res and bit-perfect**: shared mode at a fixed rate (default 96 kHz, 32 bit) or bit-perfect mode at each track's own rate; DAC-neutral, the card's abilities are read at runtime.
- **Equalizer** for all sources (10-band, presets, bypass), live from the web UI; **room correction** with REW filters on CamillaDSP (optional).
- **Bluetooth headphones** (optional) as the output for all sources, through the equalizer, LDAC when Wi-Fi is off.
- **Now-playing display** with album art, progress, format, a boot splash, a touch play/pause button and a bouncing-picture screensaver.
- **Setup without SSH**: a PIN-protected web UI and a touch/remote menu on the display; a box without network opens its own setup hotspot.
- **IR remote control**, key map editable in the web UI.
- **Self-maintaining**: Soloist builds expire after 90 days, so a weekly timer fetches the latest one.

## Documentation

| Document | Contents |
|---|---|
| [docs/install.md](docs/install.md) | Base image, installing a fresh box, Spotify setup, the music library |
| [docs/players.md](docs/players.md) | How MPD, Spotify and LMS share the box (last one started wins, resume after power loss), LMS/squeezelite setup, Soloist updates, Qobuz |
| [docs/audio.md](docs/audio.md) | Audio routing and DAC hotplug, sound quality modes, volume, equalizer, room EQ with REW and CamillaDSP, Bluetooth headphones |
| [docs/display.md](docs/display.md) | Panel overlay, touch button, what the display shows, idle screen, boot splash |
| [docs/control.md](docs/control.md) | Setup web UI, display menu, setup hotspot, IR remote |
| [docs/power-loss-test.md](docs/power-loss-test.md) | Pull-the-plug test of the resume after power loss (script `tools/power-loss-test.sh`); still to run on the production box |
| [docs/files.md](docs/files.md) | Every file in this repository: where it is deployed and what it does |
| [docs/plans/](docs/plans/) | Feature plans with their status, open points and the decisions behind them |

## Hardware

| | |
|---|---|
| Board | Banana Pi BPI-M2-Ultra (Allwinner R40, quad Cortex-A7 @ 1.2 GHz, armhf) |
| OS | [Armbian](https://www.armbian.com/boards/bananapim2ultra) 26.11 (Debian trixie), hostname `BPi-M2U-Streamer` |
| RAM / storage | 2 GB + zram swap; 7 GB eMMC |
| Audio out | USB DAC or USB amplifier (any USB Audio Class card, detected at runtime); onboard codec as fallback |
| Music library | USB disk mounted at `/mnt/music_library` |
| Display | The common **3.5" TFT touch display for the Raspberry Pi** (480x320, resistive touch; sold as "3.5inch RPi LCD (A)" by Waveshare, as MPI3501 / "3.5 inch RPi Display" and as many clones). It plugs into the board's Raspberry-Pi-compatible 40-pin header (in the case via a header extension and a 90° adapter). Controller ILI9486 on SPI0 (`/dev/fb0`, RGB565, driver `fb_ili9486`), touch controller XPT2046 (ADS7846-compatible); see [docs/display.md](docs/display.md) |
| Network | Ethernet or Wi-Fi (AP6212, shared with Bluetooth) |
| Case | 3D-printed, OpenSCAD source in `case/` |

## Architecture

**Audio path.** All players write into one ALSA chain, so they can share the card:

```mermaid
flowchart LR
    spotify(["Spotify app"]) -.->|LAN| soloist["Soloist"]
    mpdc(["MPD client / mpc"]) -.->|":6600"| mpd["MPD"]
    lms(["Lyrion Music Server"]) -.->|LAN| sl["squeezelite"]

    soloist --> pulse["PulseAudio<br>system mode"]
    pulse --> out
    mpd --> out
    sl --> out

    out["streamer_out"] --> eq{{"EQ engine"}}
    eq -->|alsaequal| eq10["10-band EQ<br>caps Eq10"]
    eq -->|camilladsp| cdsp["CamillaDSP<br>room EQ + EQ<br>via snd-aloop"]
    eq -->|bypass| dmix

    eq10 --> dmix["dmixer<br>dmix, AUDIO_RATE"]
    cdsp --> dmix
    eq10 -.->|headphones connected| bt["bluealsa<br>SBC / LDAC"] -.-> phones(["Bluetooth<br>headphones"])

    dmix --> dac(["USB DAC"])
    dmix -.->|no USB DAC| onboard(["onboard codec"])
```

In bit-perfect mode (`AUDIO_MODE=exclusive`) there is no EQ and no dmix: the players open the DAC (`streamer_hw`) directly at each track's own rate, one at a time.

**Control and state.**

```mermaid
flowchart LR
    udev(["udev: DAC plugged / unplugged<br>boot scan"]) --> ad["streamer-audio-default.sh"]
    ui(["web UI / display menu / IR remote"]) --> cfg["streamer-config"]
    cfg -->|mode, rate, card, EQ| ad
    ad -->|"writes asound.conf,<br>mpd_local.conf, PulseAudio sink"| files[("generated<br>configs")]
    ad -->|restart once the DAC is usable| players["MPD / Soloist /<br>squeezelite"]

    arb["streamer-source-event<br>every 2 s"] <-->|"poll, pause, resume"| players
    arb --> last[("last-playing.json<br>resume after power loss")]
    arb --> state[("spotify.json / lms.json")]
    state --> disp["music-display"]
    players -.->|MPD status, cover art| disp
    disp --> fb(["3.5 inch panel<br>/dev/fb0"])
```

`streamer-audio-default.sh` follows the DAC and regenerates the chain and the player configs whenever the card, the mode or the rate changes. `streamer-source-event` applies "last one started wins" between the players and resumes the last source after a power loss. Details: [docs/audio.md](docs/audio.md) and [docs/players.md](docs/players.md).

## Power-off and boot

The box can simply be unplugged. The root filesystem is journaled ext4, so it stays consistent, but Armbian writes changed data back only every 120 s (`commit=120` in `/etc/fstab`, `vm.dirty_expire_centisecs = 12000` in its tuning profile): a file written in the last two minutes before the power goes can come back empty. Everything the resume needs is therefore flushed explicitly (see below); after changing settings or installing files, wait two minutes or run `sync` before pulling the plug. `/var/log` lives in RAM (zram), so logs cost no eMMC writes. The music disk is only written when the library database is updated or files are copied; do not unplug during such a change.

After the next boot, the source that was playing when the power went starts again: MPD at its song and position (up to about 30 s old), LMS and Spotify from their servers' state. Pausing or stopping before unplugging is remembered too ([details](docs/players.md#last-one-started-wins)). Measured on the test box with a hard reset (2026-12-05): players ready 19 s after power-on, LMS playing again at 33 s, MPD playing again at 31 s at the saved song and position.

A clean shutdown: a short press of the board's power button, the display menu, the web UI (System tab) or `poweroff`.

## Operations cheat sheet

```sh
systemctl status mpd soloist squeezelite streamer-pulseaudio streamer-source-event music-display
journalctl -fu streamer-source-event    # source hand-overs, start-up resume
journalctl -fu music-display            # display (idle start / resume messages)
cat /run/streamer-audio-active          # card, mode, rate and format the players run with
streamer-audio-default.sh caps 1        # formats/rates card 1 supports
cat /var/lib/streamer/last-playing.json # source to resume after a power loss
mpc status                              # MPD state
soloist ctl now --json                  # Soloist state
cat /var/lib/music-display/lms.json     # LMS state as seen by the watcher (server, player, track, error)
bash tests/run.sh                       # offline checks, on any Linux machine
```

## Status

Built and tested on a separate test box (USB DAC Topping MX3s, panel, LMS); the production box gets changes only after that. Verified on hardware:

- **2026-12-05**: boot to music after a hard reset in about 31-33 s (was 70 s); resume after power loss for MPD (song and position) and LMS; MPD from the SD-card library; Soloist skipped cleanly without an API key.
- **2026-12-03**: squeezelite playing from an LMS through the USB DAC.
- **2026-12-01/02**: Bluetooth headphones (SBC, then LDAC with Wi-Fi off); screensaver picture on the panel.
- **2026-11-30**: NEON build of the equalizer (5.3 % → 2.3 % of one core at 96 kHz).
- **2026-11-20** (production box): MPD and Spotify Connect end to end through a USB amp, DAC hotplug in both directions while playing, PulseAudio system mode.

Not yet verified on hardware: Spotify resume after power loss, room EQ, the setup hotspot from a phone, and bit-perfect hand-over in every direction. The open points of each feature are listed in its plan in [docs/plans/](docs/plans/).
