# Plan: Equalizer

Status: stage 1 (alsaequal) **implemented in code, not yet run on hardware**, 2026-11-29
(branch `claude/equalizer-70f183`). Steps 1, 2 (hardware part), 3 (on the box) and 5 wait for the
test box; see "Implementation notes" at the end.

> **Test environment:** everything here is built and tested on a separate **test box**. The production box is read-only and is never changed or used for tests.

## Goal

One equalizer for **all** sources (MPD, Spotify, later Squeezelite). It can be
adjusted live in the web UI (sliders, presets, bypass) without audio dropouts
or player restarts.

## Where the EQ has to sit

All players end up in ALSA `dmixer`:

```
MPD ---------------> dmixer --> hw:<DAC>
Soloist -> Pulse --> dmixer
Squeezelite -------> dmixer   (planned)
```

So the EQ goes **in the ALSA chain in front of `dmixer`**, as a new PCM
`streamer_out`. The players are switched to `streamer_out`, and a bypass only
changes that PCM definition. An EQ in Pulse (`module-equalizer-sink`) would
only affect Spotify, and MPD has no EQ of its own, so neither is an option.

## Options

| | alsaequal (`libasound2-plugin-equal` + `caps`) | LADSPA plugin in ALSA (`caps` EqFA4p / `lsp-plugins-ladspa`) | CamillaDSP |
|---|---|---|---|
| Type | 10-band graphic (31 Hz-16 kHz) | parametric (freq/gain/Q per band) | parametric, filter files, convolution, crossover |
| Package | Debian trixie | Debian trixie | not in Debian (binary from GitHub) |
| Live adjustment | ALSA mixer controls (`amixer -D equal`), immediate | control values fixed in asound.conf, so changes need the stream re-opened | websocket API, immediate, no dropout |
| Integration | ALSA plug, simple | ALSA plug, simple | needs `snd-aloop` + its own service, extra latency |
| CPU at 192 kHz | low | low | moderate |

**Recommendation: stage 1 with alsaequal** (in Debian, live controls fit the web
UI sliders, small change). Plan **CamillaDSP as stage 2** if parametric EQ /
room correction is wanted. The web UI and API are designed so the backend can
be swapped (`eq_backend: "alsaequal" | "camilladsp"`).

## Design (stage 1, alsaequal)

### ALSA chain (`streamer-audio-default.sh`, `conf_for()`)
```
pcm.streamer_eq   { type equal; slave.pcm "plug:dmixer"; library "/usr/lib/ladspa/caps.so"; module "Eq10"; }
pcm.streamer_out  { type plug; slave.pcm "streamer_eq"; }   # bypass: slave.pcm "dmixer"
ctl.streamer_eq   { type equal; library ...; module "Eq10"; }
```
- Bypass = `streamer_out` points directly at `dmixer`. Players pick this up
  the next time they open the device; MPD/Pulse only on restart, so switching
  bypass costs one short restart (acceptable, it is rare).
- The 10 controls are stored in `/var/lib/alsa/asound.state` and restored at
  boot with `alsactl` (check whether `alsa-restore.service` covers the `equal`
  ctl; otherwise add our own restore).
- **Headroom**: boosts can clip. Before the EQ, a preamp of -(max boost) dB
  (alsaequal has none; options are `softvol` in front of it or the MPD/Pulse
  volume). Simplest: the web UI computes it and sets an ALSA `softvol` stage
  "EQ Preamp".
- Users: `mpd`, `soloist`/Pulse, `squeezelite` all need read access to the
  ctl (group `audio`, already in place).

### Players
- `mpd.conf`: `device "streamer_out"`
- `pulse/system.pa`: `device=streamer_out`
- Squeezelite: `-o streamer_out`
- `aplay` readiness check in `streamer-audio-default.sh`: keep it on `dmixer`.

### Web UI (tab "Sound")
- 10 vertical sliders ±12 dB, live (`amixer -D equal cset`), debounced at
  ~150 ms.
- Presets: Flat, Bass+, Loudness, Voice, plus save your own (JSON in
  `/etc/streamer-eq.json`).
- Bypass switch, preamp display.
- Backend `eq_state()`, `eq_set(bands)`, `eq_preset(name)`, `eq_bypass(on)` in
  `bin/streamer-config`.
- Optional: display menu "Sound" with preset selection (IR keys left/right).

## Relation to the other plans
- **Hi-res**: the EQ works in float. It runs at the dmix rate (44.1 kHz today,
  later 96/192 kHz). caps Eq10 has fixed band centres and works at any rate.
  Check the CPU load at 192 kHz.
- **Bit-perfect mode** (hi-res plan, stage 2): EQ and bit-perfect rule each
  other out. With bit-perfect on, the web UI greys out the EQ (or shows "EQ is
  bypassed").
- Order: do the hi-res stage 1 (dmix S32/high rate) **first**, then insert the
  EQ, so the chain only changes once.

## Steps
Status per step: [code] = written and checked locally, [box] = still needs the test box.

1. [box] Install `libasound2-plugin-equal caps` on the test box, test the chain by hand
   with `aplay -D streamer_out`, check `amixer -D equal`.
2. [code] [box] Extend `conf_for()`, switch the players to `streamer_out`, test on the test box
   (all sources, DAC replug).
3. [code] [box] Preamp/headroom, restore at boot.
4. [code] Web UI tab + backend + presets (checked in a dry run in the browser).
5. [box] Measure CPU on the test box at 44.1/96/192 kHz (`top`, `perf stat` on mpd/pulseaudio).

## Open questions
- Is a graphic 10-band EQ enough, or should it be parametric right away
  (that means CamillaDSP)?
- Should presets be selectable from the display/remote, or only in the web UI?

## Implementation notes (stage 1, 2026-11-29)

What was built, and where it differs from the design above:

- **Chain**: `streamer_out` (plug, forced S32) -> `streamer_preamp` (softvol "EQ Preamp" on the card,
  -12.5..0 dB in 0.5 dB steps, step 0 unused) -> `plug:streamer_eq` (alsaequal, Eq10, float) ->
  `plug:dmixer`. alsaequal only takes float and softvol only integer formats, hence the plugs; the
  S32 in front keeps the preamp attenuation free of extra 16-bit rounding. Written by
  `eq_conf_for()` in `streamer-audio-default.sh`; `conf_for()` itself is unchanged (it is called by
  the new `asound_conf_for()`), to keep the merge with the hi-res branch small.
- **Shared controls file** `/var/lib/streamer-eq/alsaequal.bin` (alsaequal's `controls` option) for
  the pcm and the ctl: without it every user would get its own `~/.alsaequal.bin` and the web UI
  could not reach the players' EQ. Group `audio`, mode 664, created by `streamer-eq-restore.service`
  before the players start.
- **Restore** is our own (`streamer-config eq-restore`), not `alsactl`: the band values persist in the
  controls file anyway, and the preamp is per card and only exists after the softvol was opened once,
  so the restore opens it with a few frames of silence as user mpd. It also runs after every card
  switch (started by `streamer-audio-default.sh`).
- **Bypass** = `EQ_BYPASS=1` in `/etc/default/streamer-audio`; `streamer-audio-default.sh reload`
  rewrites `asound.conf` and restarts the players. Also bypassed automatically when the plugins are
  missing (safe to deploy before `apt-get install`) and when `BIT_PERFECT=1`. The ctl stays defined
  while bypassed, so bands can still be edited.
- **Quantization**: Eq10's controls are 0..100 over -48..+24 dB (assumed from the caps docs, to verify;
  overridable with `"alsaequal_range_db"` in `/etc/streamer-eq.json`) = 0.72 dB steps, rounded down.
- **Backend interface** (`EqBackend` in `bin/streamer-config`): `available`, `bypassed`, `apply`,
  `quantize`, `quantize_preamp`, `set_bypass`, `prepare`; registered in `EQ_BACKENDS`. The CamillaDSP
  backend plugs in there.
- **Display menu**: "Sound (EQ preset)" lists the presets and a bypass row (up/down + OK, not
  left/right as first sketched, to match the rest of the menu).
- **Presets** (dB, 31 Hz..16 kHz): Flat 0; Bass+ 6 5 4 2 0...; Loudness 6 4 2 0 -1 -1 0 2 4 5;
  Voice -4 -3 -2 0 2 3 3 2 0 -2. At most 20 own presets.

To verify on the test box: chain plays (`aplay -D streamer_out`), `amixer -D streamer_eq` shows ten
controls named `00. 31 Hz` ...; the real Eq10 range; the softvol step-0 behaviour; PulseAudio's
sink on a plug/extplug chain (may need `tsched=0`); permissions of the controls file for mpd,
pulse and squeezelite; preamp after a USB DAC replug; no dropout while moving sliders; CPU at
44.1/96/192 kHz.

## Answers from the user (2026-11-29, after the build)
- The **10-band graphic EQ is enough** (alsaequal stays the default engine; CamillaDSP is used for room EQ).
- Presets Flat / Bass+ / Loudness / Voice **stay as they are**; tune by ear on the test box later.
- A short player restart when switching bypass is **acceptable**.
