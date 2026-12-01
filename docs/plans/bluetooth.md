# Plan: Bluetooth headphones

Status: **built and verified on the test box 2026-12-01** (Moondrop Golden Ages 2). The production
box has none of it; it stays read-only.

## Goal

Connect Bluetooth headphones to the streamer and play every source (MPD, Spotify, LMS) to them
through the same 10-band equalizer as the DAC.

## Design

The streamer is the A2DP *source*. bluez pairs, bluez-alsa (`bluealsa.service`, started with
`-p a2dp-source --a2dp-volume`) exposes the link as ALSA PCM `bluealsa:DEV=<mac>,PROFILE=a2dp`.
Because all players already write to `streamer_out`, only the end of the EQ chain changes:

```
streamer_out -> preamp -> alsaequal -> streamer_bt (plug, S16 stereo, negotiated rate) -> bluealsa
```

`streamer-config bt-watch` (`streamer-bt.service`) polls the selected headphones (`BT_DEVICE`).
Connected and stream present for two polls: write `/run/streamer-bt-active` (`<MAC> <rate>`) and
run `streamer-audio-default.sh reload`. Three bad polls: remove it and reload. The audio script
reads the file: shared mode at the negotiated rate (44.1 or 48 kHz), bit-perfect parked, the user EQ
always in ALSA (room EQ / CamillaDSP skipped: it corrects loudspeakers).

Control: web UI (Audio tab: search, pair, use, connect/disconnect, forget), `streamer-config bt-*`,
display menu row, remote action `headphones` (`bt-toggle`), headphone icon on the display.
Disconnect sets `BT_HOLD=1`: the watcher stops reconnecting until Connect or until the headphones
are seen off and on again.

## Problems found and fixed on the way

- **squeezelite crashed** (alsa-lib assertion `!snd_interval_empty` in pcm_params.c) when the
  bluealsa PCM left format/rate open under the EQ plugs. Fix: `streamer_bt` pins S16_LE, 2 channels
  and the negotiated rate. MPD and Pulse were fine.
- **Volume too low**: bluealsa scaled in software and left the headphones at their own level.
  `--a2dp-volume` hands the volume to the headphones (AVRCP absolute volume), full level like a phone.
  Separately the EQ preamp lowers the level by the largest band boost (Bass+ = -6 dB); flat = 0 dB.
- **No sound after connecting**: the readiness probe in `streamer-audio-default.sh` opened the DAC's
  dmix at the Bluetooth rate while an old player still held the card at its old rate, so the
  players were never restarted. The probe is skipped while headphones are active.
- Restarting bluealsa drops the connection; the watcher reconnects (nudge every 45 s) unless on hold.

## Open

- Reconnect after the headphones are power-cycled by themselves (not tried).
- Spotify and the remote key over Bluetooth; display menu row on the panel.
- Codecs beyond SBC (AAC/aptX/LDAC need bluez-alsa built with them and headphone support).
- A2DP delay is about 350 ms: video sync is not a goal here.
