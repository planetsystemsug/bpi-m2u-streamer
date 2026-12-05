# Web UI, display menu and remote

## Setup web UI and display menu

`streamer-config` (port 80, `systemd/streamer-config.service`) is a dependency-free Python web server for everything a new or running box needs without SSH. Open the address shown on the display (Menu, Info; also as a QR code) or `http://<hostname>.local`, and log in with the 6-digit PIN from the same screen. The PIN is stored in `/var/lib/streamer-config/pin` (`streamer-config pin new` or the System tab makes a new one). It is plain HTTP for the local network: the PIN and the Spotify key are not encrypted in transit, so do not forward the port to the internet.

| Tab | What it does |
|---|---|
| Status | Interfaces and addresses, service states |
| Network | Scan and join Wi-Fi (saved networks, forget), DHCP or fixed address for Wi-Fi and Ethernet, setup hotspot on/off |
| Audio | Output card (automatic = USB first, or one card forced), DAC volume, left/right test sound, shortcut to the room measurement; sound quality: shared mode with its rate (rates the DAC cannot do are marked) or bit-perfect mode with its volume control, plus what is running now |
| Sound | Equalizer: 10 sliders (±12 dB, heard at once), presets Flat / Bass+ / Loudness / Voice plus own presets, bypass, preamp display; greyed out in bit-perfect mode |
| Room EQ | EQ engine (alsaequal / CamillaDSP / off), REW filter import, room EQ on/off and A/B, response plot, per-filter on/off, room measurement signals (see [Room EQ](audio.md#room-eq-rew-and-camilladsp)) |
| Spotify | Store the Soloist API key (starts the service; without a key `soloist.service` is skipped at boot), rename the Connect device |
| LMS | Squeezelite on/off, player name, server (automatic or host[:port]), status (server, player MAC, current track, last error); advanced: idle close time, buffer sizes, LMS auto-resume |
| Display | Rotate the picture 180° (the touch panel follows), idle animation time |
| Remote | Keys seen by the IR receiver, map them to actions (so a new remote can be set up from the browser) |
| System | Host name, time zone, library rescan, Soloist update, restart a service and read its log, reboot, power off |

How it changes things: Wi-Fi and fixed addresses go to `/etc/netplan/50-streamer.yaml` (mode 600, validated with `netplan generate` before `netplan apply`; the system's own netplan files are never edited). The audio choice is `AUDIO_CARD`, the sound quality `AUDIO_MODE`, `AUDIO_RATE` and `AUDIO_MIXER`, all in `/etc/default/streamer-audio`, read by `streamer-audio-default.sh`. The player name (Spotify and LMS) is `PLAYER_NAME` in `/etc/default/streamer-player`. Display flip is `flip` in `/etc/music-display/config.json`.

**Setup hotspot.** If the box has no usable address for 90 s (no Wi-Fi saved, wrong password, no cable) and `hostapd` is installed, it opens the Wi-Fi network `BPi-M2U-Setup` (WPA2, random password shown on the display) with the page at `http://192.168.4.1`; systemd-networkd's built-in DHCP server hands out addresses. The hotspot closes when Wi-Fi settings are saved; after 10 minutes without use it is dropped to retry the normal network. It can be started by hand (Network tab or display menu) and disabled with `"auto_hotspot": false` in `/etc/streamer-config.json`. Whether the Wi-Fi chip can run as an access point is not verified on this hardware.

**Display menu.** Tap the centre of the header (the ≡ icon) or press the remote's `menu` key (`fn` in the shipped map). With the remote, up/down (`prev_artist`/`next_artist`) move, play/pause or next confirms, prev goes back, source closes; on the touch panel tap a row (a second tap confirms) or use the BACK / ▲ / ▼ / OK buttons. The menu offers Info (address, PIN, QR code), audio output, Sound (EQ preset and bypass, plus Room EQ on/off when REW filters are loaded on the CamillaDSP engine), display flip, hotspot, reboot and power off, and closes after 90 s without input. It calls the `streamer-config` CLI, so the display and the web UI share one code path.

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
