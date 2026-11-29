#!/bin/bash
# Manage the default ALSA output: prefer a USB sound card (the amp).
# The default is a dmix soft-mixer so multiple players (MPD + Soloist via
# PulseAudio) can share the card at once; plug handles per-client rate/format
# conversion.
# Each card gets its own dmix ipc_key, so switching cards never collides with
# a shared-memory segment left by the previous card's players.
#
# udev fires one event per sound subdevice (cardN, pcmC*DN*, controlCN), in no
# guaranteed order, and the card event can fire long before the USB audio
# driver has registered its PCM devices; udev then takes a few more seconds to
# set /dev/snd permissions from root:root 600 to root:audio 660. So every
# event recomputes the desired default from what is actually present:
# /etc/asound.conf is updated when it changes, and the players are restarted
# once the mpd user can actually open the target's playback and control
# devices (whichever event gets there first does it; a marker file in /run
# prevents repeat restarts). Modes add/remove/scan all do the same thing.
#
# The lock is only held for the short read/write sections, never while waiting
# for the device to become ready, so parallel udev workers don't queue up
# behind each other (which at boot can stall everything for minutes).
ACTION="$1"; CARD="${2:-}"; CARD="${CARD#card}"

PCM_VOLUME=60
AUDIO_CARD=""     # card id (from /proc/asound/cards) forced by the setup UI; empty = USB first, else onboard
[ -r /etc/default/streamer-audio ] && . /etc/default/streamer-audio

exec 9>/run/streamer-audio.lock || exit 0

is_usb_card() { readlink -f "/sys/class/sound/card$1/device" 2>/dev/null | grep -q "usb"; }
# dmix runs at 44100 Hz S16_LE: the DAC supports 44.1/48 kHz 16-bit only, and
# 44.1 kHz is native for CD material and Spotify, so neither gets resampled.
# MPD (pcm "dmixer", ctl "streamer") and PulseAudio (pcm "dmixer") talk to the
# dmix directly; hi-res files are converted once, by MPD's soxr resampler.
# "default" (plug + a good rate converter) is only for incidental ALSA clients.
conf_for() { printf 'defaults.pcm.rate_converter "samplerate_best"\npcm.dmixer {\n    type dmix\n    ipc_key %d\n    ipc_perm 0660\n    ipc_gid audio\n    slave {\n        pcm "hw:%s"\n        rate 44100\n        channels 2\n        format S16_LE\n    }\n}\npcm.!default {\n    type plug\n    slave.pcm "dmixer"\n}\nctl.streamer {\n    type hw\n    card %s\n}\nctl.!default {\n    type hw\n    card %s\n}\n' $((5678293 + $1)) "$1" "$1" "$1"; }
# Without a USB card, fall back to the first (onboard) card so "dmixer" still exists.
first_card() { for c in /sys/class/sound/card*; do [ -e "$c" ] && { n="${c##*/}"; echo "${n#card}"; return; }; done; }
usb_card() { for c in /sys/class/sound/card*; do n="${c##*/}"; n="${n#card}"; is_usb_card "$n" && { echo "$n"; return; }; done; }
# A card chosen in the setup UI wins while it is present; otherwise the USB card, else onboard.
forced_card() { [ -n "$AUDIO_CARD" ] || return 0; for c in /sys/class/sound/card*; do [ -e "$c/id" ] && [ "$(cat "$c/id")" = "$AUDIO_CARD" ] && { n="${c##*/}"; echo "${n#card}"; return; }; done; }
pick_card() { local f; f="$(forced_card)"; if [ -n "$f" ]; then echo "$f"; else usb_card; fi; }
# Only cards with a PCM mixer control can be set/probed; onboard and HDMI cards may not have one.
has_pcm_ctl() { amixer -c "$1" sget PCM >/dev/null 2>&1; }

marker_file=/run/streamer-audio-active

flock -x 9
logger -t streamer-audio "event: action=$ACTION card=${CARD:-none}"
target="$(pick_card)"
marker="$(cat "$marker_file" 2>/dev/null)"

cur="$(cat /etc/asound.conf 2>/dev/null)"
fb="$(first_card)"
if [ -n "$target" ]; then want="$(conf_for "$target")"; elif [ -n "$fb" ]; then want="$(conf_for "$fb")"; else want=""; fi
if [ "$cur" != "$want" ]; then
    logger -t streamer-audio "asound.conf: switching to ${target:-onboard}"
    if [ -n "$want" ]; then printf '%s\n' "$want" > /etc/asound.conf; else rm -f /etc/asound.conf; fi
fi

need=0
[ "$marker" != "${target:-onboard}" ] && need=1
flock -u 9

# Players hold open ALSA handles, so they must be restarted when the default
# card changes. Wait (up to ~30 s) until the mpd user can actually play a few
# frames and read the mixer on the target; if that never happens this run, a
# later event will retry.
[ "$need" = 1 ] || exit 0
ready=1
i=0
has_pcm=false; [ -n "$target" ] && has_pcm_ctl "$target" && has_pcm=true
while [ -n "$target" ] && ! runuser -u mpd -- bash -c "dd if=/dev/zero bs=96 count=2 2>/dev/null | aplay -q -D dmixer -f S16_LE -r 44100 -c 2 && { ! $has_pcm || amixer -c $target sget PCM >/dev/null; }" 2>/dev/null; do
    ready=0
    i=$((i+1))
    [ $i -ge 60 ] && break
    sleep 0.5
done
[ "$ready" = 1 ] || exit 0

flock -x 9
target="$(pick_card)"
marker="$(cat "$marker_file" 2>/dev/null)"
if [ "$marker" != "${target:-onboard}" ]; then
    logger -t streamer-audio "restarting players for ${target:-onboard}"
    if [ -n "$target" ] && has_pcm_ctl "$target"; then
        amixer -c "$target" sset PCM "${PCM_VOLUME}%" >/dev/null 2>&1 || true
    fi
    systemctl try-restart streamer-pulseaudio 2>/dev/null || true
    systemctl try-restart mpd soloist squeezelite 2>/dev/null || true
    echo "${target:-onboard}" > "$marker_file"
fi
flock -u 9
