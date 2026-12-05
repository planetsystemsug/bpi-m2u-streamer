# Audio

## Audio routing

`streamer-audio-default.sh` keeps `/etc/asound.conf` pointing at the USB sound card when present and at onboard audio otherwise. It sets the card's volume control to `PCM_VOLUME` percent (default 60, from `/etc/default/streamer-audio`) on activation. The control is detected at runtime (`PCM`, `Master`, `Speaker`, `Headphone`, `Digital`, else the first control with playback volume; `PCM_CONTROL` overrides it), because many USB DACs do not call it `PCM`.

Besides `/etc/asound.conf` the script generates every player config that depends on the audio mode, rate and format (see [Sound quality](#sound-quality)): MPD's audio output in `/etc/mpd_local.conf` (included by `/etc/mpd.conf`), PulseAudio's sample spec in `/etc/pulse/daemon.conf.d/streamer.conf` and its sink in `/etc/pulse/streamer-sink.pa` (included by `system.pa`). Read-only helper modes show what it would do: `streamer-audio-default.sh caps <cardnum>` (formats and rates the card supports), `effective <cardnum>` (the clamped format and rate), `mixer <cardnum>` (the volume control) and `render <cardnum>` (every generated file, nothing written).

udev fires one event per sound subdevice in no guaranteed order. The card event can arrive long before the driver has registered its PCM devices, and before udev fixes `/dev/snd` permissions from root:root 600 to root:audio 660. So every event recomputes the desired default from what is actually present:

- `/etc/asound.conf` is rewritten only when the result changes.
- `streamer-pulseaudio`, `mpd`, `soloist` and `squeezelite` (those that run) are restarted once, CamillaDSP first when it is the EQ engine, after the *mpd user* can really use the target card (shared mode: play a few frames into the new dmix; exclusive mode: the device nodes are accessible). They are all stopped first and then started again, so no player keeps the old dmix or the card open. The marker file `/run/streamer-audio-active` records card, mode, rate and format (`KEY=value` lines; the display and the web UI read it), so changing any of them restarts the players once. Just before that restart the script writes `/run/streamer-players-restart` (new and old card), and `streamer-source-event` resumes what was playing ([Resume after an output switch](players.md#last-one-started-wins)).
- The lock is held only for the short read/write sections, never while waiting for the device, so parallel udev workers do not queue up at boot.
- A udev event never waits for the device: udev runs a card's child events (`pcmC*D*p`, `controlC*`, the ones that set the permissions) only after the card's own event has finished, so waiting there waits for itself (this used to hold every player back for the full 30 s timeout at boot). The event probes once; if the device is not usable yet, a transient unit `streamer-audio-wait-<seq>` runs `scan` outside udev, and usually a later child event gets there first.
- A oneshot service runs the same logic in `scan` mode at boot (covers "amp already connected at power-on"). MPD is ordered after it via a drop-in so it never opens a stale default.

`dmixer` is a `dmix` soft-mixer (group-shared, `ipc_perm 0660`, so MPD and PulseAudio can both attach), so both players can hold the card open at once. Without it the second player fails with "Device or resource busy". Each card, rate and format gets its own dmix `ipc_key`, so a change never joins a shared-memory segment left by the previous configuration's players. `streamer_hw` is the card's plain hw device, used by the players in exclusive mode.

## Sound quality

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

The DAC's volume control is a fixed reference level: the audio script sets it to `PCM_VOLUME` (60% by default) when a card is activated. MPD uses a *software* mixer (`mixer_type "software"`), set to 85%, which sounds equal in loudness to Spotify at 100%. A drop-in (`systemd/mpd.service.d/20-volume.conf`) sets it on every MPD start, because MPD saves it only on a clean shutdown; it lets MPD sit below Spotify, which plays at 100% and is otherwise quieter than normally mastered music. Some DACs report their control as 0 to +16 dB, so high settings may clip digitally; keep it moderate and set loudness on the amplifier. Re-check this value when the DAC or amplifier changes.

Measured on the test box (2026-11-30): soxr "very high" in MPD costs about 60 % of one core for 192 kHz tracks. Still open: soxr in PulseAudio and MPD at the same time, USB stability at 192 kHz/S32, and the exclusive hand-over in every direction. See [plans/hires-audio.md](plans/hires-audio.md).

## Equalizer

One EQ for every source sits in the ALSA chain in front of the dmix, so MPD, Spotify and Squeezelite all go through it. Stage 1 uses **alsaequal** (`libasound2-plugin-equal`) with the **caps Eq10** LADSPA plugin, both Debian packages: a 10-band graphic EQ at 31, 63, 125, 250, 500 Hz, 1, 2, 4, 8, 16 kHz. Plan and background: [plans/equalizer.md](plans/equalizer.md).

```
players ─▶ streamer_out (plug, S32) ─▶ streamer_preamp (softvol "EQ Preamp") ─▶ streamer_eq (Eq10, float) ─▶ dmixer
           bypassed: streamer_out ─▶ dmixer
```

- `streamer-audio-default.sh` writes these PCMs into `/etc/asound.conf` next to `dmixer` (function `eq_conf_for`). The readiness check before restarting the players still opens `dmixer`.
- **Live changes**: the 10 band values live in `/var/lib/streamer-eq/alsaequal.bin`, a file every player maps into memory, so moving a slider is heard at once without a restart. The file must be writable by group `audio` (mpd, pulse, squeezelite); `streamer-eq-restore.service` creates it that way at boot.
- **Headroom**: an `EQ Preamp` softvol stage (on the card's mixer, 0.5 dB steps, 0 to -12 dB) lowers the level by the largest boost, so boosted bands cannot clip. A fixed value can be forced with `"preamp_db": -6` in `/etc/streamer-eq.json`.
- **Bypass** (`EQ_BYPASS=1` in `/etc/default/streamer-audio`) makes `streamer_out` a plain plug on `dmixer`, so the signal is not touched. Switching it rewrites `asound.conf` and restarts the players once (`streamer-audio-default.sh reload`). The EQ is also bypassed automatically when the plugins are not installed and in bit-perfect mode (`AUDIO_MODE=exclusive`); the web UI then greys the EQ out.
- **Settings** (`/etc/streamer-eq.json`): bands in dB, the current preset, own presets, the backend. They are re-applied at boot and after a card switch by `streamer-config eq-restore` (`streamer-eq-restore.service`).
- **Steps**: Eq10's mixer controls map 0..100 onto -48..+24 dB, so a band moves in 0.72 dB steps. Values are rounded down (never more boost than asked), so "flat" is really -0.48 dB on every band, a tiny level drop and no colouring. The real values are shown in the API (`applied_db`).
- **NEON build** (optional, recommended): Debian's `caps.so` runs the ten bands in scalar code. `tools/build-caps-neon.sh` (run as root on the box, about 2 minutes plus build dependencies; needs `deb-src` in `/etc/apt/sources.list.d/debian.sources`) rebuilds caps from the Debian source with `-mfpu=neon-vfpv4` and a NEON band loop (`tools/caps-neon/eq10-neon.patch`) and installs `/usr/local/lib/ladspa/caps-neon.so`. `streamer-audio-default.sh` uses it when it exists; run `streamer-audio-default.sh scan` afterwards. The Debian package stays installed as the fallback (delete the file to go back). Eq10 then costs about 2.3 % instead of 5.3 % of one core at 96 kHz; the output differs from the stock plugin by less than -130 dBFS. Re-run after a Debian `caps` update. Background: [plans/eq10-neon.md](plans/eq10-neon.md).
- **Backends**: `streamer-config` talks to the EQ through an `eq_backend` interface (`alsaequal`, `camilladsp` for room correction, or `none`; chosen by `EQ_BACKEND` in `/etc/default/streamer-audio`, web UI: Room EQ, engine); the contract is documented above `class EqBackend` in `bin/streamer-config`.

CLI (also used by the display menu):

```sh
streamer-config eq-state                      # JSON
streamer-config eq-preset Loudness            # Flat, Bass+, Loudness, Voice or an own preset
streamer-config eq-set 3 2 1 0 0 0 0 1 2 3    # dB at 31 Hz .. 16 kHz, -12..+12
streamer-config eq-bypass on|off|toggle
amixer -D streamer_eq                         # the raw Eq10 controls (0..100)
```

CPU load of the EQ is measured at 96 kHz only (see the NEON build above); 44.1 and 192 kHz are not.

## Room EQ (REW) and CamillaDSP

Room correction with filters calculated by REW on a laptop (variant 1 of [plans/room-eq.md](plans/room-eq.md)). The box plays the measurement signal, REW measures with the UMIK-1 and calculates the filters, and the web UI imports them. This is not verified on hardware yet: build and test it on the test box, never on the production box.

**Signal path with the CamillaDSP engine**

```
MPD ──────────────┐
Soloist ─▶ Pulse ─┴─▶ streamer_out ─▶ dmix "streamer_loop" ─▶ hw:Loopback,0,0
                                                                    │ (snd-aloop)
           hw:Loopback,1,0 ─▶ CamillaDSP: preamp ─▶ room EQ ─▶ user EQ ─▶ plug:dmixer ─▶ DAC
```

CamillaDSP sits in front of the existing `dmixer`, so the DAC handling, card switching and the readiness check stay as they are. The loopback runs at `AUDIO_RATE` (default 96000) in S32_LE; CamillaDSP computes in 64-bit float and corrects the drift between the loopback clock and the DAC (`enable_rate_adjust`). The loopback card (`Loopback`, index 7) is never offered as an output.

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
- **Bit-perfect mode** (`AUDIO_MODE=exclusive`): room EQ and the user EQ are bypassed.

The room filters are stored in `/var/lib/streamer-config/room-eq.json`, the user EQ bands in `/etc/streamer-eq.json` (shared with the alsaequal engine of the equalizer plan). CLI: `streamer-config room-import <file> [auto|both|left|right]`, `streamer-config room on|off`.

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

How it works: `streamer-bt.service` polls the selected headphones. When they are connected and bluez-alsa has their stream, it writes the MAC to `/run/streamer-bt-active` and runs `streamer-audio-default.sh reload`. With that file present the script ends the chain in the headphones: `streamer_out` -> preamp -> alsaequal -> `streamer_bt` (`bluealsa:DEV=<mac>,PROFILE=a2dp`) instead of `dmixer`, shared mode at 48 kHz, so MPD, Spotify and LMS all go through the EQ and the live sliders work. When the headphones leave (three bad polls, about 6 s) the file is removed and the chain returns to the DAC. The display shows a headphone icon in its header while they are the output; the display menu has a "Connect <name>" / "Headphones off" row, and the remote action `headphones` (`streamer-config bt-toggle`, map it to a key in the Remote tab) flips between headphones and DAC. **Disconnect** (web UI, or `streamer-config bt-connect off`) sets `BT_HOLD=1`: the sound goes back to the DAC and the watcher stops reconnecting until you press Connect or switch the headphones off and on again. While connected: bit-perfect mode is parked (A2DP is lossy), and with the CamillaDSP engine the room EQ is skipped (it corrects the loudspeakers) while the 10-band user EQ runs in ALSA. The players restart on every switch; what was playing resumes afterwards.

Verified on the test box 2026-12-01 with Moondrop Golden Ages 2 (SBC, 48 kHz): pairing from the web UI, connecting, sound from LMS/MPD through the EQ, switching to the DAC and back, Disconnect hold, `bt-toggle`. LDAC (high quality, S32_LE 48 kHz) negotiated and playing with the same headphones on 2026-12-02. Not verified: reconnect after the headphones power-cycle on their own, Spotify over Bluetooth, the remote key, the display menu row on a panel. Details and the problems met on the way: [plans/bluetooth.md](plans/bluetooth.md).
