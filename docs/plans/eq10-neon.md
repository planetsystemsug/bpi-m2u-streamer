# Plan: Eq10 built with NEON

Status: **built and verified on the test box 2026-11-30** (results below). Runs on the **test box**
only; the production box is read-only.

## Results (2026-11-30, test box)

- Profile (stock, aplay 96 kHz through `streamer_out`): `Eq10::cycle` 43 %, libasound 28 % at one
  address (dmix's integer mix loop, stalls on loads from the card's DMA buffer), float<->integer
  conversions 12 %, `libasound_module_pcm_equal.so` ~2 %.
- Flags alone are not enough: with `-mfpu=neon-vfpv4` GCC 14 fully unrolls the 10-band loop and then
  does not vectorise it ("not suitable for gather load"). A per-sample NEON loop in `process()` only
  gave ~30 %, because the coefficients are reloaded every sample (the stores to `y`/`gain` may
  alias them). The patch `tools/caps-neon/eq10-neon.patch` adds `DSP::Eq::process_block()`:
  12 lanes (3 q registers, bands 10/11 zero), coefficients pre-doubled (exact), state in registers
  for the whole block; `Eq10::cycle` uses it. `Eq10X2` is unchanged.
- Output vs. stock (noise + sweep, 96 kHz, bands alternating +5.3/-29.3 dB, incl. the first-block
  gain ramp and a fade to silence): max difference -135 dBFS, RMS -159 dBFS; silent tail clean.
- CPU of the whole chain (aplay through `streamer_out`, one core = 100 %):

  | Input | stock | NEON |
  |---|---|---|
  | 44.1 kHz (resampled to 96 k) | 33.7 % | 30.5 % |
  | 96 kHz | 12.3 % | 9.2 % |
  | 192 kHz (resampled to 96 k) | 27.8 % | 24.9 % |

  Eq10 alone at 96 kHz: ~5.3 % -> ~2.3 % (24.5 % of the chain). The biggest remaining part is
  dmix's mix loop (~38 %), and that is specific to the onboard codec: alsa-lib 1.2.14 has no ARM
  mix code, so `generic_mix_areas_32` reads every sample back from the card's DMA buffer, which
  is mapped uncached on 32-bit ARM. Same 96 kHz stream through a plain dmix: onboard codec 5.8 %
  of one core (67 % in the loop) vs. 2.9 % on snd-aloop, whose buffer is ordinary cached memory
  like a USB DAC's. With the USB DAC (production) the loop costs little; not worth patching
  alsa-lib or the kernel for the onboard fallback. Recheck once a USB DAC is on the test box.
- Controls (`00. 31 Hz` ... `09. 16 kHz`) unchanged; 40 slider moves during playback, no underruns.
- Installed on the test box: `/usr/local/lib/ladspa/caps-neon.so`, the updated
  `streamer-audio-default.sh` (prefers it), deb-src enabled, build-essential, linux-perf.

## Why

The shared-mode EQ chain (`streamer_out` -> softvol "EQ Preamp" -> S32/float conversion ->
alsaequal with caps **Eq10** -> `dmixer`) costs about **15 % of one core** at 96 kHz (aplay of a
96 kHz WAV, measured on the test box 2026-11-30). The R40's Cortex-A7 cores have NEON, but Debian
armhf is built for VFPv3-D16 without NEON, so `caps.so` runs every band in scalar code.

Eq10 runs ten independent band filters per sample, which can be computed four at a time with
NEON. GCC only uses NEON for float on 32-bit ARM with `-funsafe-math-optimizations`
(`-ffast-math`), because NEON flushes denormals to zero. For audio that is fine and even helps:
denormals in IIR filters cause CPU spikes when the music fades to silence.

The GPU (Mali-400, `lima`) is no use for this: GLES 2.0 only, no compute, fp16 fragment shaders.

## Step 1: profile first (decides whether the build is worth it)

Eq10 is only part of the 15 %. Measure its share before building:

```sh
apt-get install -y linux-perf
cd "/mnt/music_library/Test Artist/Test Tones"
aplay -q -D streamer_out "02 660 Hz 96k-24.wav" & sleep 2
perf record -g -p $(pgrep -n aplay) -- sleep 8
perf report --sort dso,symbol | head -40
```

Note the shares of `caps.so` (Eq10), `libasound_module_pcm_equal.so`, the softvol and the
format conversions in `libasound.so`. Only go on when `caps.so` is most of it.
Also compare against `EQ_BYPASS=1` (chain without alsaequal) for the baseline.

## Step 2: build on the test box

The box has no build tools and no `deb-src` yet (checked 2026-11-30: caps 0.9.26-1,
libasound2-plugin-equal 0.6-8+b4, 4.9 GB free, 2 GB RAM, 4 cores).

```sh
# deb-src: add "deb-src" to Types: in /etc/apt/sources.list.d/debian.sources
apt-get update
apt-get install -y build-essential devscripts
apt-get build-dep -y caps
mkdir -p /root/build && cd /root/build && apt-get source caps
cd caps-0.9.26
```

Build two variants and keep the stock one for A/B:

- `CXXFLAGS="-O3 -mcpu=cortex-a7 -mfpu=neon-vfpv4 -mfloat-abi=hard -ffast-math"`
  (check how the upstream Makefile takes flags; it may hardcode `OPTS`).
- Check that NEON is really used: `objdump -d caps.so | grep -c 'vmla.f32\|vmul.f32 q'` and
  `-fopt-info-vec` on `Eq.cc`. If GCC does not vectorise the band loop, it may need
  `__restrict` or a small hand-written NEON loop in `dsp/Eq.h` (keep the patch minimal).

## Step 3: install next to the stock plugin

- Install as `/usr/local/lib/ladspa/caps-neon.so`, so `apt upgrade` never overwrites it and the
  Debian `caps` package stays installed as the fallback.
- `bin/streamer-audio-default.sh` line ~251 has `EQ_LADSPA=/usr/lib/ladspa/caps.so`
  hardcoded: prefer `/usr/local/lib/ladspa/caps-neon.so` when it exists (or a key
  `EQ_LADSPA` in `/etc/default/streamer-audio`). It ends up in `/etc/asound.conf` for
  `pcm.streamer_eq` and `ctl.streamer_eq`.
- Add a build script to the repo (e.g. `tools/build-caps-neon.sh`) and a README step, so
  the build can be redone after a Debian caps update.

## Step 4: verify

- Same output: play a test tone through both plugins via the ALSA `file` PCM (as done for the
  rate converters on 2026-11-30) with all bands at e.g. +6/-6 dB; the difference must be
  below ~-120 dBFS (fast-math rounding only). Python with numpy works in a venv on the
  workstation.
- CPU: aplay of the 44.1 / 96 / 192 kHz test WAVs through `streamer_out`, stock vs NEON.
- Controls: `amixer -D streamer_eq controls` still lists `00. 31 Hz` ... `09. 16 kHz`,
  presets and the web UI sliders still work, no underruns while moving sliders.
- Silence after a fade: CPU must not climb (denormals).

## Not in scope

CamillaDSP (room EQ engine) is a separate Rust binary; whether its build uses NEON is a
separate question.
