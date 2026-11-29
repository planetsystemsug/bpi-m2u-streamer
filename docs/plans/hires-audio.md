# Plan: Hi-res audio (MPD + Squeezelite up to 192 kHz)

Status: **code done for mode A and mode B, 2026-11-29** (branch `claude/hires-audio-09f7df`).
Checked locally with fixtures only; nothing has run on hardware yet. Open: step 1
(measurements) and every on-hardware check, see "Implementation status" at the end.

> **Test environment:** everything here is built and tested on a separate **test box**. The production box is read-only and is never changed or used for tests.

## Current state (from the repo)

- The DAC on the new build is not decided yet; the production box's DAC plays
  no role. So everything is **DAC-neutral**: the supported formats/rates are read
  at runtime (`/proc/asound/cardN/stream0` for USB, `aplay --dump-hw-params`
  otherwise), and the chosen rate/format is clamped to what the card offers.
  Typical USB hi-res DACs accept S32_LE (24 bit in a 32-bit container) up to
  192 kHz or more; some also S24_3LE or S16_LE.
- Everything is pinned to 44.1 kHz / 16 bit:
  - `conf_for()` in `bin/streamer-audio-default.sh`: dmix `rate 44100`, `format S16_LE`
  - `mpd/mpd.conf`: `format "44100:16:2"` -> MPD resamples **everything**
    to 44.1/16 (with soxr very high)
  - `pulse/daemon.conf` and `system.pa`: s16le / 44100
- Pulse keeps the sink open all the time (no `module-suspend-on-idle`), so the
  hardware device never closes. This matters for the exclusive mode.
- `PCM_VOLUME` in `/etc/default/streamer-audio` only works when the card has a
  mixer control called `PCM`. Many USB DACs name it differently, so detect the
  control at runtime.

## On "192/24 or 192/32"
- Real content is at most **24 bit** (studio masters at 32-bit float are
  practically never distributed). A 32-bit **container** is still right,
  because most USB DACs take S32_LE anyway, and software volume / EQ
  (equalizer plan) keep their full resolution at 32 bit instead of cutting
  bits at 16.
- So the target is **S32_LE at 96 or 192 kHz**. "192/32" then comes for free;
  it just sounds no different from 192/24.
- Spotify: Soloist delivers 44.1 kHz (Ogg 320). That stays as it is, and in
  the shared mode it is resampled cleanly.

## Two modes (selectable in the web UI)

### Mode A: "Shared, high rate" (stage 1, recommended)
dmix stays, but at **S32_LE and a selectable fixed rate** (44.1 / 88.2 / 96 /
176.4 / 192 kHz).
- All sources keep playing at the same time / switch over without device
  conflicts, and the EQ works.
- MPD: `format "<rate>:32:2"`, keep the soxr resampler. Content at exactly
  that rate passes through unchanged (only padded from 24 to 32 bit).
- Pulse: `default-sample-format = s32le`, `default-sample-rate = <rate>`,
  sink `rate=<rate> format=s32le`. Spotify gets resampled 44.1 -> rate.
- Squeezelite: `-r <rate>` (fixed), resampling by squeezelite itself (`-R`) or
  through plug.
- Downside: not bit-perfect. 44.1-family content gets converted when the rate
  is 96/192 (and vice versa). With soxr VHQ that is inaudible, but CPU cost is
  the question, see the measurements.
- Recommended default: **96 kHz** (most hi-res releases, moderate CPU), 192
  as an option.

### Mode B: "Bit-perfect / native rate" (stage 2, wanted)
No dmix; MPD and squeezelite open `hw:<DAC>` directly and switch the rate per
track (squeezelite can do that natively, MPD with `auto_resample "no"`,
`auto_format "yes"`, `format "*:32:2"` so only the bit depth is adapted).
- **Exclusive**: only one player can hold the device. That is the tricky
  part:
  - Pulse has to release the device when Spotify is idle:
    `module-suspend-on-idle timeout=1`.
  - Squeezelite: `-C 1` (close after 1 s idle).
  - MPD: when paused, MPD keeps the ALSA device open. On a source change the
    arbiter has to `mpc stop` (remember the position, `seek` on resume)
    instead of `pause`, or the output has to be switched off temporarily
    (`mpc disable/enable`). **Check on the test box** which works more cleanly.
  - Race: the new player starts before the arbiter has stopped the old one
    -> "device busy". Mitigation: Spotify goes through Pulse, which retries on
    its own; squeezelite retries too. For MPD, the arbiter restarts playback
    once the device is free. Accept a short gap.
- Volume: software volume (MPD/LMS) breaks bit-perfect in the strict sense,
  but at 32 bit it is harmless. Optionally the DAC's hardware volume control as
  the mixer (`mixer_type "hardware"`, `mixer_control` detected at runtime), so the
  digital path stays bit-identical at 100 %.
- No EQ in this mode (see the equalizer plan).

## Implementation

1. **Measure first** (test box, mode A by hand):
   - Pulse soxr-vhq 44.1 -> 96 and -> 192: CPU per process (`top`/`pidstat`).
     If it is too high: `resample-method = soxr-hq`.
   - MPD 44.1 -> 192 for a FLAC, plus 192 native.
   - Check USB bandwidth/stability at 192 k/S32 (1.5 MB/s, no problem for USB 2.0
     high speed) and watch for xruns in `journalctl`.
2. `/etc/default/streamer-audio`: new keys `AUDIO_MODE=shared|exclusive`,
   `AUDIO_RATE=96000`. `conf_for()` gets rate/format from them. The marker
   logic (`/run/streamer-audio-active`) also includes mode+rate, so a change
   restarts the players.
3. Generate the MPD, Pulse and squeezelite configs from these values (Pulse:
   `/etc/pulse/daemon.conf.d/streamer.conf`; MPD: `mpd_local.conf`, which is
   already included). Today they are fixed in the repo.
4. Fix `PCM_VOLUME` -> detect the mixer control dynamically (`amixer scontrols`,
   first playback volume control).
5. Web UI tab "Audio": mode (Shared / Bit-perfect), rate (shared only), note on
   what each costs. Backend `audio_set_quality(mode, rate)`.
6. Display: show the format in the header, e.g. "FLAC 96/24" (MPD `status`
   -> `audio`, LMS `samplerate`/`samplesize` tags, Spotify fixed "44.1/16").
   Optional in shared mode: show "-> 96k".
7. Stage 2: exclusive mode incl. arbiter changes (stop instead of pause,
   wait for the device to be free), tests with every switch direction.

## Risks
- CPU: A7 at 1.2 GHz. soxr VHQ at 192 kHz in Pulse *and* MPD at the same time
  is the worst case. Measure it.
- The onboard codec (H3 card 0) and HDMI can't do 192/S32. `conf_for()` has
  to clamp rate/format to what the card can actually do
  (`/proc/asound/cardN/stream0` or `hw_params` test with `aplay --dump-hw-params`).
- DSD (native/DoP): out of scope (`hybrid_dsd` is
  switched off in MPD). Possible as its own plan.

## Order with the other plans
1. Hi-res mode A (changes the chain to S32 + rate)
2. Equalizer (inserts into the new chain)
3. Squeezelite (uses `streamer_out`, `-r` from `AUDIO_RATE`)
4. Hi-res mode B (exclusive) last, because it needs the extended arbiter from
   the squeezelite plan.

## Open questions
- Default rate 96 kHz or straight to 192 kHz?
- ~~Is bit-perfect wanted?~~ **Decided 2026-11-29: yes, bit-perfect if possible.** Mode B is a
  goal, not optional; mode A stays as the fallback and as the mode with EQ.

## Implementation status (2026-11-29)

| Step | Status |
|---|---|
| 1. Measure first | **Open**: needs the test box (CPU of soxr at 96/192 kHz, USB stability, xruns) |
| 2. `AUDIO_MODE` / `AUDIO_RATE`, `conf_for()` clamped, marker with mode+rate | Done. Marker `/run/streamer-audio-active` is now `KEY=value` lines (`CARD HW MODE RATE FORMAT CONF`, CONF = checksum of the generated files) |
| 3. Generated MPD + Pulse configs | Done: `/etc/mpd_local.conf`, `/etc/pulse/daemon.conf.d/streamer.conf`, `/etc/pulse/streamer-sink.pa`. Squeezelite is left to the squeezelite branch (it can read `AUDIO_RATE`, or `streamer-audio-default.sh effective <card>` for the clamped value) |
| 4. Mixer control detected | Done (`PCM_CONTROL` overrides) |
| 5. Web UI | Done, as a "Sound quality" card in the existing Audio tab; backend `audio_set_quality(mode, rate, mixer)`, route `POST /api/audio/quality`, CLI `streamer-config audio-quality` |
| 6. Display format | Done: MPD `FLAC 96/24`, Spotify `44.1/16`, shared mode `> 96k` when converted. LMS tags left to the squeezelite branch |
| 7. Exclusive mode + arbiter | Done in code (stop instead of pause, position saved and restored with `seek`, wait for `/proc/asound/cardN/pcm0p/sub0/status` = closed, retry MPD on "busy"). **Untested on hardware** |

Decisions taken while building (no user input was available):
- Default rate stays **96 kHz**.
- Clamping: rate first (requested, else highest supported below it, else lowest), then the best format at that rate (S32_LE > S24_LE > S24_3LE > S16_LE).
- The dmix `ipc_key` now includes rate and format, and the players are stopped all together before they are started again, so a rate change never re-joins the old dmix segment.
- Exclusive mode: MPD `stop` (not `disable`) to free the card; MPD's output `format "*:<bits>:2"` with the card's best bit depth; PulseAudio `avoid-resampling = yes` at 44.1 kHz; `AUDIO_MIXER=software` by default, `hardware` optional.
- Non-USB cards are probed with `aplay --dump-hw-params`; when the card is busy the last result (cached in `/var/lib/streamer/audio-caps/`) is used, else S16_LE 44.1/48 kHz.
- `/etc/default/streamer-audio` is no longer overwritten on install (the web UI writes to it); missing keys fall back to the defaults.

Checks for the test box:
- Step 1 measurements in both shared rates (96k, 192k), Spotify and MPD playing at once.
- `cat /proc/asound/cardN/pcm0p/sub0/hw_params` while playing: shared = dmix rate/S32_LE; exclusive = the track's own rate.
- Exclusive hand-over in every direction: MPD -> Spotify, Spotify -> MPD (app and remote `source` key), Spotify pause -> MPD, Spotify session end -> MPD resumes at the saved position. Check that PulseAudio really reopens the card after `pactl suspend-sink soloist-sink 0` and that MPD closes the card on `stop`.
- Mode/rate switch from the web UI while playing; card hotplug in both modes.
- Bit-perfect proof: play a test file at 100 % volume (or with `AUDIO_MIXER=hardware`) and compare with a DAC that reports its input format, or loop back over S/PDIF.

## Answers from the user (2026-11-29, after the build)
- Default rate: **96 kHz** (192 stays an option).
- Bit-perfect volume: **the DAC's own volume control** (`AUDIO_MIXER=hardware` is now the default; a DAC without one falls back to MPD's software volume).
- A gap of about a second at each hand-over in bit-perfect mode is **acceptable**.
