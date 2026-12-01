#!/bin/bash
# Fixture tests for streamer-audio-default.sh's read-only modes (caps, effective,
# mixer, render). Runs anywhere: /proc and /sys are replaced by tests/fixtures/snd.
# Fixture cards: 0 onboard codec (S16/S24 up to 96 kHz, via aplay hw-params dump),
# 1 USB hi-res DAC (S16 to 192 kHz, S32 to 384 kHz), 2 HDMI (S16 44.1/48),
# 3 USB 16-bit DAC (8-48 kHz continuous).
set -u
here="$(cd "$(dirname "$0")" && pwd)"
script="$here/../bin/streamer-audio-default.sh"
export STREAMER_SND_SYS="$here/fixtures/snd/sys" STREAMER_SND_PROC="$here/fixtures/snd/proc" STREAMER_NO_CACHE=1
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
fail=0
run() { STREAMER_AUDIO_DEFAULTS="$tmp/defaults" bash "$script" "$@"; }
defaults() { printf '%s\n' "$@" > "$tmp/defaults"; }
check() {   # name, expected, actual
    if [ "$2" = "$3" ]; then echo "ok   $1"; else echo "FAIL $1: expected [$2], got [$3]"; fail=1; fi
}
has() {     # name, needle, haystack
    if printf '%s' "$3" | grep -qF -- "$2"; then echo "ok   $1"; else echo "FAIL $1: [$2] not found"; fail=1; fi
}

defaults ''
check "caps usb hi-res" "S16_LE 44100 48000 88200 96000 176400 192000
S32_LE 44100 48000 88200 96000 176400 192000 352800 384000" "$(run caps 1)"
check "caps usb continuous range" "S16_LE 44100 48000" "$(run caps 3)"
check "caps onboard hw-params" "S16_LE 44100 48000 88200 96000
S24_LE 44100 48000 88200 96000" "$(run caps 0)"
check "caps hdmi" "S16_LE 44100 48000" "$(run caps 2)"

check "default rate 96k, S32" "S32_LE 96000" "$(run effective 1)"
defaults AUDIO_RATE=192000;  check "192k on hi-res DAC" "S32_LE 192000" "$(run effective 1)"
defaults AUDIO_RATE=176400;  check "176.4k on hi-res DAC" "S32_LE 176400" "$(run effective 1)"
defaults AUDIO_RATE=192000;  check "192k clamped on onboard (96k S24)" "S24_LE 96000" "$(run effective 0)"
defaults AUDIO_RATE=96000;   check "96k clamped on 16-bit DAC" "S16_LE 48000" "$(run effective 3)"
defaults AUDIO_RATE=44100;   check "44.1k on 16-bit DAC" "S16_LE 44100" "$(run effective 3)"
defaults AUDIO_RATE=22050;   check "below everything -> lowest" "S16_LE 44100" "$(run effective 2)"
defaults AUDIO_RATE=junk;    check "invalid rate -> 96k default" "S32_LE 96000" "$(run effective 1)"
defaults AUDIO_MODE=exclusive; check "exclusive: best format, native" "S32_LE native" "$(run effective 1)"
defaults AUDIO_MODE=exclusive; check "exclusive on 16-bit DAC" "S16_LE native" "$(run effective 3)"
defaults AUDIO_MODE=bogus;   check "unknown mode -> shared" "S32_LE 96000" "$(run effective 1)"

defaults ''
check "mixer: PCM preferred" "PCM" "$(run mixer 3)"
check "mixer: first with playback volume" "SMSL USB Audio" "$(run mixer 1)"
check "mixer: none" "" "$(run mixer 2)"
defaults 'PCM_CONTROL="Line Out"'; check "mixer: override" "Line Out" "$(run mixer 0)"

defaults ''
out="$(run render 1)"
has "shared: dmix rate"   "        rate 96000" "$out"
has "shared: dmix format" "        format S32_LE" "$out"
has "shared: mpd format"  'format          "96000:32:2"' "$out"
has "shared: mpd device"  'device          "streamer_out"' "$out"
has "shared: pulse rate"  "default-sample-rate = 96000" "$out"
has "shared: pulse fmt"   "default-sample-format = s32le" "$out"
has "shared: pulse sink"  "device=streamer_out sink_name=soloist-sink rate=96000 format=s32le" "$out"
has "shared: default->dmix" 'slave.pcm "dmixer"' "$out"
has "marker" "MODE=shared
RATE=96000
FORMAT=S32_LE" "$out"
k96="$(printf '%s' "$out" | sed -n 's/ *ipc_key //p')"
defaults AUDIO_RATE=192000
k192="$(run render 1 | sed -n 's/ *ipc_key //p')"
if [ "$k96" != "$k192" ]; then echo "ok   dmix ipc_key differs per rate"; else echo "FAIL ipc_key same for 96k and 192k"; fail=1; fi
check "ipc_key fits int32" "1" "$([ "$k192" -lt 2147483647 ] && echo 1)"

defaults AUDIO_RATE=96000
out="$(run render 3)"
has "16-bit DAC: mpd 16-bit" 'format          "48000:16:2"' "$out"
has "16-bit DAC: pulse s16le" "default-sample-format = s16le" "$out"
out="$(run render 0)"
has "S24 card: mpd 24-bit" 'format          "96000:24:2"' "$out"
has "S24 card: pulse s24-32le" "default-sample-format = s24-32le" "$out"

defaults AUDIO_MODE=exclusive
out="$(run render 1)"
has "exclusive: mpd hw device" 'device          "streamer_hw"' "$out"
has "exclusive: mpd native rate" 'format          "*:32:2"' "$out"
has "exclusive: auto_format" 'auto_format     "yes"' "$out"
has "exclusive: hardware mixer (DAC control)" 'mixer_type      "hardware"' "$out"
has "exclusive: pulse avoid-resampling" "avoid-resampling = yes" "$out"
has "exclusive: pulse 44.1" "default-sample-rate = 44100" "$out"
has "exclusive: pulse hw sink" "device=streamer_hw sink_name=soloist-sink" "$out"
has "exclusive: pulse suspends" "module-suspend-on-idle timeout=1" "$out"
has "exclusive: default->hw" 'slave.pcm "streamer_hw"' "$out"
has "exclusive: marker" "MODE=exclusive
RATE=native" "$out"
defaults AUDIO_MODE=exclusive
out="$(run render 1)"
has "exclusive: hardware mixer by default" 'mixer_type      "hardware"' "$out"
defaults AUDIO_MODE=exclusive AUDIO_MIXER=hardware
out="$(run render 1)"
has "exclusive: hardware mixer" 'mixer_control   "SMSL USB Audio"' "$out"
out="$(run render 2)"
has "exclusive: no control -> software" 'mixer_type      "software"' "$out"

defaults AUDIO_MODE=exclusive AUDIO_MIXER=software
m1="$(run render 1 | grep '^CONF=')"
defaults AUDIO_MODE=exclusive AUDIO_MIXER=hardware
m2="$(run render 1 | grep '^CONF=')"
if [ -n "$m1" ] && [ "$m1" != "$m2" ]; then echo "ok   marker changes with AUDIO_MIXER"; else echo "FAIL marker ignores AUDIO_MIXER"; fail=1; fi

# Bluetooth headphones connected (marker file): shared mode at 48 kHz whatever the settings say.
echo "AA:BB:CC:00:11:22" > "$tmp/btactive"
defaults AUDIO_MODE=exclusive AUDIO_RATE=192000
out="$(STREAMER_BT_ACTIVE="$tmp/btactive" run render 1)"
has "bt: shared even if bit-perfect is set" "MODE=shared" "$out"
has "bt: 48 kHz dmix" "        rate 48000" "$out"
has "bt: mpd at 48k" 'format          "48000:32:2"' "$out"
has "bt: sink is bluealsa" "bluealsa:DEV=AA:BB:CC:00:11:22,PROFILE=a2dp" "$out"
has "bt: pinned format/rate" "        rate 48000" "$out"
echo "AA:BB:CC:00:11:22 44100" > "$tmp/btactive"
has "bt: negotiated 44.1k" "S32_LE 44100" "$(STREAMER_BT_ACTIVE="$tmp/btactive" run effective 1)"
echo "garbage" > "$tmp/btactive"
out="$(STREAMER_BT_ACTIVE="$tmp/btactive" run render 1)"
has "bt: invalid marker ignored" "MODE=exclusive" "$out"

check "usage without card" "2" "$(run caps >/dev/null 2>&1; echo $?)"
exit $fail
