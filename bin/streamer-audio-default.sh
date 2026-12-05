#!/bin/bash
# Manage the default ALSA output: prefer a USB sound card (the amp).
#
# Two modes, chosen with AUDIO_MODE in /etc/default/streamer-audio:
#  shared     (default) dmix soft-mixer, so multiple players (MPD + Soloist via
#             PulseAudio) can share the card at once. It runs at a fixed rate
#             (AUDIO_RATE) in the best format the card offers (S32_LE first).
#  exclusive  bit-perfect: no dmix, MPD and PulseAudio open the card's hw
#             device directly and follow the rate of each track. Only one
#             player can hold the card; streamer-source-event hands it over.
# Rate and format are clamped to what the card can do, read at runtime
# (/proc/asound/cardN/stream0 for USB, aplay --dump-hw-params otherwise), so
# the setup is DAC-neutral.
# Each card/rate/format gets its own dmix ipc_key, so a change never joins a
# shared-memory segment left by the previous configuration's players.
#
# Besides /etc/asound.conf the script generates the player configs that depend
# on the mode, rate and format: MPD's audio output (/etc/mpd_local.conf,
# included by /etc/mpd.conf), PulseAudio's sample spec
# (/etc/pulse/daemon.conf.d/streamer.conf) and its sink (/etc/pulse/streamer-sink.pa,
# included by system.pa).
#
# udev fires one event per sound subdevice (cardN, pcmC*DN*, controlCN), in no
# guaranteed order, and the card event can fire long before the USB audio
# driver has registered its PCM devices; udev then takes a few more seconds to
# set /dev/snd permissions from root:root 600 to root:audio 660. So every
# event recomputes the desired default from what is actually present: the
# files are updated when they change, and the players are restarted once the
# mpd user can actually open the target's playback and control devices
# (whichever event gets there first does it; a marker file in /run, which also
# records mode, rate and format, prevents repeat restarts). Modes
# add/remove/scan all do the same thing, except that add/remove (udev) never
# wait for the device: udev runs a card's child events only after the card's
# own event has finished, so any wait there is a wait for itself.
#
# The lock is only held for the short read/write sections, never while waiting
# for the device to become ready, so parallel udev workers don't queue up
# behind each other (which at boot can stall everything for minutes).
#
# Read-only helpers (no lock, nothing written; used by streamer-config and tests):
#   streamer-audio-default.sh caps <cardnum>     supported "FORMAT rate rate ..." lines
#   streamer-audio-default.sh effective <cardnum> "FORMAT RATE" after clamping (RATE=native in exclusive)
#   streamer-audio-default.sh mixer <cardnum>    the playback volume control that would be used
#   streamer-audio-default.sh render <cardnum>   print every generated file instead of writing it
# Mode reload (streamer-config, EQ bypass or engine switch): rewrite the files and restart the players.
ACTION="$1"; CARD="${2:-}"; CARD="${CARD#card}"

# Paths can be redirected for tests (fixtures instead of the real /proc and /sys).
SND_SYS="${STREAMER_SND_SYS:-/sys/class/sound}"
SND_PROC="${STREAMER_SND_PROC:-/proc/asound}"
DEFAULTS="${STREAMER_AUDIO_DEFAULTS:-/etc/default/streamer-audio}"
CAPS_CACHE="${STREAMER_CAPS_CACHE:-/var/lib/streamer/audio-caps}"
ASOUND_CONF=/etc/asound.conf
MPD_CONF=/etc/mpd_local.conf
PULSE_DAEMON_CONF=/etc/pulse/daemon.conf.d/streamer.conf
PULSE_SINK_PA=/etc/pulse/streamer-sink.pa
marker_file=/run/streamer-audio-active
# Written just before the players are restarted (new and old output card), so
# streamer-source-event can resume what was playing once they are back.
restart_file="${STREAMER_PLAYERS_RESTART:-/run/streamer-players-restart}"

# The PCM the players use in shared mode (the equalizer plan points this at its chain).
SHARED_PCM=streamer_out
# Rates offered in the setup UI and matched against continuous ranges.
STD_RATES="44100 48000 88200 96000 176400 192000 352800 384000"
# Preferred formats, best first: 32-bit container keeps software volume and
# EQ at full resolution; real content is at most 24 bit.
FORMAT_PREF="S32_LE S24_LE S24_3LE S16_LE"

PCM_VOLUME=60
PCM_CONTROL=""    # mixer control for PCM_VOLUME (and MPD's hardware mixer); empty = detect
AUDIO_CARD=""     # card id (from /proc/asound/cards) forced by the setup UI; empty = USB first, else onboard
AUDIO_MODE=shared # shared | exclusive
AUDIO_RATE=96000  # shared mode: the fixed dmix rate (clamped to the card)
AUDIO_MIXER=hardware  # exclusive mode: hardware (DAC volume control, if it has one; else software) | software
EQ_BYPASS=0       # set by streamer-config (eq_bypass); 1 = EQ off
EQ_BACKEND=alsaequal  # alsaequal | camilladsp (room EQ) | none
# shellcheck source=/dev/null
[ -r "$DEFAULTS" ] && . "$DEFAULTS"
case "$AUDIO_MODE" in shared|exclusive) ;; *) AUDIO_MODE=shared ;; esac
case "$AUDIO_RATE" in ''|*[!0-9]*) AUDIO_RATE=96000 ;; esac

# Bluetooth headphones (docs/plans/bluetooth.md): streamer-config bt-watch writes the
# MAC of the connected, selected headphones into BT_ACTIVE_FILE and removes the file
# when they go away. While it exists, every player's PCM (streamer_out) feeds the
# headphones through the same EQ chain instead of the DAC. A2DP is a lossy 44.1/48 kHz
# link, so bit-perfect mode and the high rates make no sense there: shared mode at 48 kHz.
BT_ACTIVE_FILE="${STREAMER_BT_ACTIVE:-/run/streamer-bt-active}"
# Marker line: "<MAC> [rate]" (the rate bluez-alsa negotiated: 44100 or 48000).
read -r BT_MAC BT_RATE < <(head -n1 "$BT_ACTIVE_FILE" 2>/dev/null | tr 'a-f' 'A-F'; echo) || true
BT_MAC="${BT_MAC:-}"
case "${BT_RATE:-}" in 44100|48000) ;; *) BT_RATE=48000 ;; esac
case "$BT_MAC" in
    [0-9A-F][0-9A-F]:[0-9A-F][0-9A-F]:[0-9A-F][0-9A-F]:[0-9A-F][0-9A-F]:[0-9A-F][0-9A-F]:[0-9A-F][0-9A-F]) ;;
    *) BT_MAC="" ;;
esac
if [ -n "${BT_MAC:-}" ]; then AUDIO_MODE=shared; AUDIO_RATE=$BT_RATE; fi

# snd-usb-audio is the only driver that creates /proc/asound/cardN/stream0.
is_usb_card() { [ -e "$SND_PROC/card$1/stream0" ] || readlink -f "$SND_SYS/card$1/device" 2>/dev/null | grep -q "usb"; }
card_id() { cat "$SND_SYS/card$1/id" 2>/dev/null || cat "$SND_PROC/card$1/id" 2>/dev/null; }

# --- capabilities -------------------------------------------------------------
# Output: one line per format, "FORMAT rate rate ...", stereo playback only.
# USB: every playback altset in stream0 ("Format:" ... "Channels:" ... "Rates:").
caps_from_stream0() {
    awk -v std="$STD_RATES" '
        function emit(   n, r, i, a, lo, hi, out) {
            if (fmt == "" || rates == "" || (ch != "" && ch != 2)) return
            out = ""
            if (rates ~ /-/) {                      # "8000 - 192000 (continuous)"
                gsub(/[^0-9 -]/, "", rates); split(rates, a, /[ -]+/)
                lo = a[1]; hi = a[2]; if (lo == "") { lo = a[2]; hi = a[3] }
                n = split(std, r, " ")
                for (i = 1; i <= n; i++) if (r[i] + 0 >= lo + 0 && r[i] + 0 <= hi + 0) out = out " " r[i]
            } else {
                gsub(/,/, " ", rates); n = split(rates, r, " ")
                for (i = 1; i <= n; i++) out = out " " r[i]
            }
            nf = split(fmt, f, " ")
            for (i = 1; i <= nf; i++) if (out != "") print f[i] out
        }
        /^Playback:/ { pb = 1; next }
        /^Capture:/  { if (pb) emit(); pb = 0; fmt = ""; next }
        !pb { next }
        /^[ \t]*Altset/ || /^[ \t]*Interface/ { emit(); fmt = ""; rates = ""; ch = ""; next }
        /^[ \t]*Format:/   { sub(/^[ \t]*Format:[ \t]*/, ""); fmt = $0; next }
        /^[ \t]*Channels:/ { ch = $2; next }
        /^[ \t]*Rates:/    { sub(/^[ \t]*Rates:[ \t]*/, ""); rates = $0; next }
        END { if (pb) emit() }
    ' "$1"
}
# Non-USB: "FORMAT: S16_LE S24_LE" and "RATE: [8000 192000]" (or a single value).
caps_from_hwparams() {
    awk -v std="$STD_RATES" '
        /^FORMAT:/   { $1 = ""; fmts = $0 }
        /^CHANNELS:/ { c = $0; gsub(/[^0-9 ]/, " ", c); split(c, cc, " "); clo = cc[1]; chi = (cc[2] == "" ? cc[1] : cc[2]) }
        /^RATE:/     { r = $0; gsub(/[^0-9 ]/, " ", r); split(r, rr, " "); lo = rr[1]; hi = (rr[2] == "" ? rr[1] : rr[2]) }
        END {
            if (fmts == "" || lo == "") exit
            if (clo != "" && (clo + 0 > 2 || chi + 0 < 2)) exit
            n = split(std, s, " "); out = ""
            for (i = 1; i <= n; i++) if (s[i] + 0 >= lo + 0 && s[i] + 0 <= hi + 0) out = out " " s[i]
            if (out == "") out = " " lo
            nf = split(fmts, f, " ")
            for (i = 1; i <= nf; i++) print f[i] out
        }
    ' "$1"
}
# Probing a non-USB card needs the device to be free; the result is cached per
# card id so a busy card (players running) still gets its last known caps.
card_caps() {
    local n="$1" out="" id tmp
    if [ -r "$SND_PROC/card$n/stream0" ]; then
        out="$(caps_from_stream0 "$SND_PROC/card$n/stream0")"
    elif [ -r "$SND_PROC/card$n/hwparams" ]; then         # test fixture
        out="$(caps_from_hwparams "$SND_PROC/card$n/hwparams")"
    else
        tmp="$(mktemp)"
        timeout 3 aplay -q -D "hw:$n" --dump-hw-params -t raw -f S16_LE -c 2 -r 48000 /dev/null >"$tmp" 2>&1
        out="$(caps_from_hwparams "$tmp")"; rm -f "$tmp"
    fi
    id="$(card_id "$n")"; id="${id:-card$n}"
    if [ -n "$out" ]; then
        if [ -z "${STREAMER_NO_CACHE:-}" ] && mkdir -p "$CAPS_CACHE" 2>/dev/null; then
            [ "$(cat "$CAPS_CACHE/$id" 2>/dev/null)" = "$out" ] || printf '%s\n' "$out" > "$CAPS_CACHE/$id" 2>/dev/null
        fi
        printf '%s\n' "$out"
    elif [ -r "$CAPS_CACHE/$id" ]; then
        cat "$CAPS_CACHE/$id"
    else
        echo "S16_LE 44100 48000"       # unknown: what every card does
    fi
}
# Clamp: rate first (the requested one, else the highest supported below it,
# else the lowest supported), then the best format that supports that rate.
# Prints "FORMAT RATE".
pick_format_rate() {
    local want="$1"
    awk -v want="$want" -v pref="$FORMAT_PREF" '
        { for (i = 2; i <= NF; i++) { ok[$1, $i] = 1; rates[$i] = 1 } fmts[$1] = 1 }
        END {
            best = ""; low = ""
            for (r in rates) {
                if (r + 0 == want + 0) { best = r; break }
                if (r + 0 < want + 0 && (best == "" || r + 0 > best + 0)) best = r
                if (low == "" || r + 0 < low + 0) low = r
            }
            if (best == "") best = low
            if (best == "") { print "S16_LE 44100"; exit }
            n = split(pref, p, " ")
            for (i = 1; i <= n; i++) if (ok[p[i], best]) { print p[i], best; exit }
            for (f in fmts) if (ok[f, best]) { print f, best; exit }
        }
    '
}
# The same, for exclusive mode: the best format across all rates (MPD and
# PulseAudio pick the rate per stream). Prints "FORMAT native".
pick_format_native() {
    awk -v pref="$FORMAT_PREF" '
        { fmts[$1] = 1 }
        END {
            n = split(pref, p, " ")
            for (i = 1; i <= n; i++) if (p[i] in fmts) { print p[i], "native"; exit }
            for (f in fmts) { print f, "native"; exit }
            print "S16_LE native"
        }
    '
}
effective_for() {
    if [ "$AUDIO_MODE" = exclusive ]; then card_caps "$1" | pick_format_native
    else card_caps "$1" | pick_format_rate "$AUDIO_RATE"; fi
}

# --- mixer control ------------------------------------------------------------
# PCM_VOLUME only works on a playback volume control. Names differ per DAC
# (PCM, Master, Speaker, "<name> USB Audio", ...), so prefer the usual names
# and fall back to the first control with playback volume.
mixer_control() {
    local n="$1" c names caps
    if [ -n "$PCM_CONTROL" ]; then echo "$PCM_CONTROL"; return; fi
    if [ -r "$SND_PROC/card$n/mixer" ]; then     # test fixture: "Name|capabilities" lines
        names="$(cut -d'|' -f1 "$SND_PROC/card$n/mixer")"
    else
        names="$(amixer -c "$n" scontrols 2>/dev/null | sed -n "s/^Simple mixer control '\(.*\)',[0-9]*$/\1/p")"
    fi
    [ -n "$names" ] || return 0
    has_pvolume() {
        if [ -r "$SND_PROC/card$n/mixer" ]; then caps="$(grep -F "$1|" "$SND_PROC/card$n/mixer" | head -n1)"
        else caps="$(amixer -c "$n" sget "$1" 2>/dev/null | grep -m1 'Capabilities:')"; fi
        case "$caps" in *pvolume*) return 0 ;; esac; return 1
    }
    for c in PCM Master Speaker Headphone Digital; do
        printf '%s\n' "$names" | grep -qxF "$c" && has_pvolume "$c" && { echo "$c"; return; }
    done
    while IFS= read -r c; do
        has_pvolume "$c" && { echo "$c"; return; }
    done <<< "$names"
}

# --- generated files ----------------------------------------------------------
fmt_index() { case "$1" in S16_LE) echo 0 ;; S24_3LE) echo 1 ;; S24_LE) echo 2 ;; S32_LE) echo 3 ;; *) echo 4 ;; esac; }
mpd_bits()  { case "$1" in S16_LE) echo 16 ;; S24_LE|S24_3LE) echo 24 ;; *) echo 32 ;; esac; }
pulse_fmt() { case "$1" in S16_LE) echo s16le ;; S24_LE) echo s24-32le ;; S24_3LE) echo s24le ;; *) echo s32le ;; esac; }

# asound.conf for card $1, format $2, rate $3 (dmix rate; 48000 in exclusive mode).
# "dmixer" (shared) and "streamer_hw" (exclusive, the card's hw device) both
# always exist, so tools and scripts can refer to either; only the one that
# fits the mode is used by the players. "default" (plug + a good rate
# converter) is only for incidental ALSA clients; in exclusive mode it opens the
# card directly (briefly), so it cannot hold the card the way a dmix would.
conf_for() {
    local card="$1" fmt="$2" rate="$3" def_slave=dmixer key
    [ "$AUDIO_MODE" = exclusive ] && def_slave=streamer_hw
    key=$((5678293 + card + 32 * ($(fmt_index "$fmt") + 8 * (rate / 100))))
    printf 'defaults.pcm.rate_converter "speexrate_medium"\npcm.dmixer {\n    type dmix\n    ipc_key %d\n    ipc_perm 0660\n    ipc_gid audio\n    slave {\n        pcm "hw:%s"\n        rate %s\n        channels 2\n        format %s\n    }\n}\npcm.streamer_hw {\n    type hw\n    card %s\n}\npcm.!default {\n    type plug\n    slave.pcm "%s"\n}\nctl.streamer {\n    type hw\n    card %s\n}\nctl.!default {\n    type hw\n    card %s\n}\n' \
        "$key" "$card" "$rate" "$fmt" "$card" "$def_slave" "$card" "$card"
}

# --- eq chain begin (docs/plans/equalizer.md; tests/test_audio_conf.sh extracts this block) ---
# In shared mode all players write to "streamer_out". With the EQ on:
#   streamer_out (plug, S32) -> streamer_preamp (softvol "EQ Preamp", headroom)
#     -> plug -> streamer_eq (alsaequal + caps Eq10, float) -> plug -> dmixer
# With the EQ bypassed (EQ_BYPASS=1, AUDIO_MODE=exclusive, or the plugins not
# installed) streamer_out is a plain plug on dmixer, so nothing is processed.
# (In exclusive mode the players use streamer_hw anyway.)
# Live changes (bands, preamp) need no restart: the 10 band values live in the
# mmap'ed file EQ_CONTROLS, shared by every process that has the PCM open, and
# the preamp is a softvol control on the card. Only switching bypass rewrites
# this file, and the players are then restarted (mode "reload").
EQ_CONTROLS=/var/lib/streamer-eq/alsaequal.bin
# caps.so with NEON (tools/build-caps-neon.sh) when built, else the Debian package's.
EQ_LADSPA=/usr/lib/ladspa/caps.so
[ -e /usr/local/lib/ladspa/caps-neon.so ] && EQ_LADSPA=/usr/local/lib/ladspa/caps-neon.so
eq_plugins_present() { [ -e "$EQ_LADSPA" ] && compgen -G '/usr/lib/*/alsa-lib/libasound_module_pcm_equal.so' >/dev/null; }
# With headphones connected the user EQ always runs here in ALSA, whatever EQ_BACKEND
# says: the room EQ (CamillaDSP) corrects the loudspeakers in the room, not headphones.
eq_active() { { [ "$EQ_BACKEND" = alsaequal ] || [ -n "${BT_MAC:-}" ]; } && [ "$EQ_BYPASS" != 1 ] && [ "$AUDIO_MODE" != exclusive ] && eq_plugins_present; }
# EQ_BACKEND=camilladsp (room EQ, docs/plans/room-eq.md): streamer_out feeds a dmix on
# the snd-aloop card at the dmix rate; CamillaDSP (camilladsp.service) captures the
# other end, applies room EQ + user EQ and plays to plug:dmixer, so dmixer, the
# readiness check and DAC handling stay unchanged. Only in shared mode and only
# while the loopback card exists (it may appear after the DAC at boot; its udev
# event then re-runs this script, and the changed chain restarts the players).
is_loopback() { [ "$(card_id "$1")" = Loopback ]; }
loopback_present() { grep -q '\[Loopback' "$SND_PROC/cards" 2>/dev/null; }
chain_name() {
    if [ -z "${BT_MAC:-}" ] && [ "$EQ_BACKEND" = camilladsp ] && [ "$AUDIO_MODE" != exclusive ] && loopback_present; then echo camilladsp
    elif eq_active; then echo alsaequal; else echo none; fi
}
eq_conf_for() {   # card, dmix format, dmix rate
    # The ctl exists whenever the plugins do, so bands can be set while bypassed.
    if eq_plugins_present; then
        printf 'ctl.streamer_eq {\n    type equal\n    library "%s"\n    module "Eq10"\n    controls "%s"\n}\n' "$EQ_LADSPA" "$EQ_CONTROLS"
    fi
    if [ "$(chain_name)" = camilladsp ]; then
        printf 'pcm.streamer_loop {\n    type dmix\n    ipc_key %d\n    ipc_perm 0660\n    ipc_gid audio\n    slave {\n        pcm "hw:Loopback,0,0"\n        rate %s\n        channels 2\n        format S32_LE\n    }\n}\n' \
            $((5679001 + ${3:-44100} / 100)) "${3:-44100}"
        printf 'pcm.streamer_out {\n    type plug\n    slave.pcm "streamer_loop"\n}\n'
        return
    fi
    # The end of the chain: the DAC's dmix, or the headphones (bluez-alsa; plug converts
    # to the S16 stereo the A2DP codec wants, and to whatever rate it negotiated).
    local sink=dmixer
    if [ -n "${BT_MAC:-}" ]; then
        sink=streamer_bt
        printf 'pcm.streamer_bt {\n    type plug\n    slave {\n        pcm "bluealsa:DEV=%s,PROFILE=a2dp"\n        format S16_LE\n        channels 2\n        rate %s\n    }\n}\n' "$BT_MAC" "${BT_RATE:-48000}"
    fi
    if ! eq_active; then
        printf 'pcm.streamer_out {\n    type plug\n    slave.pcm "%s"\n}\n' "$sink"
        return
    fi
    # min_dB -12.5 with 26 steps = 0.5 dB per step; step 0 (possibly mute) is never used.
    # The rate is pinned to the dmix rate: with it left open, alsa-lib cannot
    # negotiate plug -> softvol -> plug -> equal and aborts (pcm_params.c assertion,
    # seen on the test box 2026-11-29), so every player converts once, here.
    printf 'pcm.streamer_out {\n    type plug\n    slave {\n        pcm "streamer_preamp"\n        format S32_LE\n        rate %s\n    }\n}\n' "${3:-48000}"
    printf 'pcm.streamer_preamp {\n    type softvol\n    slave.pcm "plug:streamer_eq"\n    control {\n        name "EQ Preamp"\n        card %s\n    }\n    min_dB -12.5\n    max_dB 0.0\n    resolution 26\n}\n' "$1"
    printf 'pcm.streamer_eq {\n    type equal\n    slave.pcm "plug:%s"\n    library "%s"\n    module "Eq10"\n    controls "%s"\n}\n' "$sink" "$EQ_LADSPA" "$EQ_CONTROLS"
}
# The whole asound.conf: base PCMs (card, format, dmix rate) plus the EQ chain.
asound_conf_for() { conf_for "$@"; eq_conf_for "$@"; }
# --- eq chain end ---

# MPD's audio output. Shared: into the dmix at its exact rate/format, MPD's
# soxr resamples everything else once. Exclusive: the hw device at the track's
# own rate; only the bit depth is adapted (MPD pads/converts to the card's format).
mpd_conf_for() {
    local card="$1" fmt="$2" rate="$3" bits ctl mixer
    bits="$(mpd_bits "$fmt")"
    printf '# Generated by streamer-audio-default.sh from /etc/default/streamer-audio. Do not edit:\n# it is rewritten whenever the card, AUDIO_MODE or AUDIO_RATE changes.\n'
    printf 'resampler {\n    plugin          "soxr"\n    quality         "very high"\n}\n'
    if [ "$AUDIO_MODE" = exclusive ]; then
        mixer='    mixer_type      "software"\n'
        if [ "$AUDIO_MIXER" = hardware ]; then
            ctl="$(mixer_control "$card")"
            [ -n "$ctl" ] && mixer="    mixer_type      \"hardware\"\n    mixer_device    \"hw:$card\"\n    mixer_control   \"$ctl\"\n"
        fi
        # shellcheck disable=SC2059
        printf "audio_output {\n    type            \"alsa\"\n    name            \"DAC (bit-perfect, exclusive)\"\n    device          \"streamer_hw\"\n    format          \"*:%s:2\"\n    auto_resample   \"no\"\n    auto_channels   \"no\"\n    auto_format     \"yes\"\n    dop             \"no\"\n$mixer}\n" "$bits"
    else
        # auto_format must stay "yes": MPD's "no" opens the PCM with
        # SND_PCM_NO_AUTO_FORMAT, which also stops the plugs inside the EQ chain
        # from converting to float (EINVAL, seen on the test box). The rate still
        # matches the dmix exactly, so nothing but MPD's soxr resamples.
        printf 'audio_output {\n    type            "alsa"\n    name            "DAC (shared, %s Hz)"\n    device          "%s"\n    format          "%s:%s:2"\n    auto_resample   "no"\n    auto_channels   "no"\n    auto_format     "yes"\n    mixer_type      "software"\n}\n' \
            "$rate" "$SHARED_PCM" "$rate" "$bits"
    fi
}

# PulseAudio sample spec. Shared: exactly the dmix's, so the sink never
# converts; Spotify (44.1 kHz) is resampled once with soxr-vhq. Exclusive:
# start at 44.1 kHz (Spotify's rate) and follow the stream rate where the card
# can, so a 44.1 kHz stream reaches the DAC untouched.
pulse_conf_for() {
    local fmt="$2" rate="$3" pf
    pf="$(pulse_fmt "$fmt")"
    printf '# Generated by streamer-audio-default.sh, do not edit.\n'
    if [ "$AUDIO_MODE" = exclusive ]; then
        printf 'default-sample-format = %s\ndefault-sample-rate = 44100\nalternate-sample-rate = 48000\navoid-resampling = yes\n' "$pf"
    else
        printf 'default-sample-format = %s\ndefault-sample-rate = %s\nalternate-sample-rate = %s\navoid-resampling = no\n' "$pf" "$rate" "$rate"
    fi
}
# PulseAudio sink (included by /etc/pulse/system.pa). In exclusive mode Pulse
# must let go of the card as soon as Spotify is idle, so MPD can open it.
pulse_sink_for() {
    printf '# Generated by streamer-audio-default.sh, do not edit.\n'
    if [ "$AUDIO_MODE" = exclusive ]; then
        printf 'load-module module-alsa-sink device=streamer_hw sink_name=soloist-sink channels=2\nload-module module-suspend-on-idle timeout=1\n'
    else
        printf 'load-module module-alsa-sink device=%s sink_name=soloist-sink rate=%s format=%s channels=2\n' \
            "$SHARED_PCM" "$3" "$(pulse_fmt "$2")"
        # A Bluetooth stream (bluealsa) takes one client only: Pulse must close it when idle,
        # or MPD and squeezelite get "Device or resource busy". dmix needs no such care.
        [ -n "$BT_MAC" ] && printf 'load-module module-suspend-on-idle timeout=1\n'
    fi
}

render_all() {     # card -> every generated file, with headers (for render and tests)
    local card="$1" fmt rate dmixrate
    read -r fmt rate < <(effective_for "$card")
    dmixrate="$rate"; [ "$rate" = native ] && dmixrate=48000
    echo "### $ASOUND_CONF"; asound_conf_for "$card" "$fmt" "$dmixrate"
    echo "### $MPD_CONF"; mpd_conf_for "$card" "$fmt" "$dmixrate"
    echo "### $PULSE_DAEMON_CONF"; pulse_conf_for "$card" "$fmt" "$dmixrate"
    echo "### $PULSE_SINK_PA"; pulse_sink_for "$card" "$fmt" "$dmixrate"
    echo "### $marker_file"; marker_for "$card" "$card" "$fmt" "$rate"
}
# The marker: what the players were last (re)started for. A change in card,
# mode, rate or format means they must restart. Other scripts (display, web UI,
# source arbiter) read it: KEY=value lines.
# CONF is a checksum of the generated files, so a change that only shows in
# them (e.g. AUDIO_MIXER) restarts the players too.
marker_for() {
    local dmixrate="$4"; [ "$dmixrate" = native ] && dmixrate=48000
    printf 'CARD=%s\nHW=%s\nMODE=%s\nRATE=%s\nFORMAT=%s\nCONF=%s\n' "$1" "$2" "$AUDIO_MODE" "$4" "$3" \
        "$( { asound_conf_for "$2" "$3" "$dmixrate"; mpd_conf_for "$2" "$3" "$dmixrate"; pulse_conf_for "$2" "$3" "$dmixrate"
              pulse_sink_for "$2" "$3" "$dmixrate"; } | cksum | cut -d' ' -f1)"
}

# Without a USB card, fall back to the first (onboard) card so "dmixer" still exists.
# The loopback (room EQ) is never an output card.
first_card() { for c in "$SND_SYS"/card*; do [ -e "$c" ] || continue; n="${c##*/}"; n="${n#card}"; is_loopback "$n" || { echo "$n"; return; }; done; }
usb_card() { for c in "$SND_SYS"/card*; do n="${c##*/}"; n="${n#card}"; is_usb_card "$n" && { echo "$n"; return; }; done; }
# A card chosen in the setup UI wins while it is present; otherwise the USB card, else onboard.
forced_card() { [ -n "$AUDIO_CARD" ] || return 0; for c in "$SND_SYS"/card*; do [ -e "$c/id" ] && [ "$(cat "$c/id")" = "$AUDIO_CARD" ] && { n="${c##*/}"; echo "${n#card}"; return; }; done; }
pick_card() { local f; f="$(forced_card)"; if [ -n "$f" ]; then echo "$f"; else usb_card; fi; }

# Write $2 to $1 only when it differs (so unchanged files keep their mtime).
update_file() {
    local path="$1" want="$2"
    [ "$(cat "$path" 2>/dev/null)" = "$want" ] && return 1
    mkdir -p "$(dirname "$path")"
    printf '%s\n' "$want" > "$path.tmp" && mv "$path.tmp" "$path"
    return 0
}

case "$ACTION" in caps|effective|mixer|render) [ -n "$CARD" ] || { echo "usage: $0 $ACTION <cardnum>" >&2; exit 2; } ;; esac
case "$ACTION" in
    caps)      card_caps "$CARD"; exit 0 ;;
    effective) effective_for "$CARD"; exit 0 ;;
    mixer)     mixer_control "$CARD"; exit 0 ;;
    render)    render_all "$CARD"; exit 0 ;;
    help|-h|--help) sed -n '2,/^ACTION=/p' "$0" | sed '$d'; exit 0 ;;
esac

exec 9>/run/streamer-audio.lock || exit 0

flock -x 9
# "reload" (EQ bypass or engine switched): forget the marker so the players restart.
[ "$ACTION" = reload ] && rm -f "$marker_file"
logger -t streamer-audio "event: action=$ACTION card=${CARD:-none} mode=$AUDIO_MODE rate=$AUDIO_RATE"
target="$(pick_card)"
fb="$(first_card)"
hw="${target:-$fb}"
want_marker=""
if [ -n "$hw" ]; then
    read -r fmt rate < <(effective_for "$hw")
    dmixrate="$rate"; [ "$rate" = native ] && dmixrate=48000
    if update_file "$ASOUND_CONF" "$(asound_conf_for "$hw" "$fmt" "$dmixrate")"; then
        logger -t streamer-audio "asound.conf: ${target:-onboard} $AUDIO_MODE $fmt $rate"
    fi
    update_file "$MPD_CONF" "$(mpd_conf_for "$hw" "$fmt" "$dmixrate")" || true
    update_file "$PULSE_DAEMON_CONF" "$(pulse_conf_for "$hw" "$fmt" "$dmixrate")" || true
    update_file "$PULSE_SINK_PA" "$(pulse_sink_for "$hw" "$fmt" "$dmixrate")" || true
    want_marker="$(marker_for "${target:-onboard}" "$hw" "$fmt" "$rate")"
else
    rm -f "$ASOUND_CONF"
fi
marker="$(cat "$marker_file" 2>/dev/null)"
need=0
[ "$marker" != "$want_marker" ] && need=1
flock -u 9

# Players hold open ALSA handles, so they must be restarted when the card,
# mode, rate or format changes. Wait (scan/reload: up to ~30 s; udev: see below)
# until the mpd user can actually use the target; if that never happens this run, a later event will
# retry. Shared: play a few frames into the dmix (works while old players
# still run, because each configuration has its own dmix). Exclusive: the old
# players may hold the card right now, so only check that the device nodes are
# accessible to the mpd user.
[ "$need" = 1 ] || exit 0
[ -n "$hw" ] || exit 0
ctl="$(mixer_control "$hw")"
ready=0
i=0
if [ "$AUDIO_MODE" = exclusive ]; then
    probe="test -r /dev/snd/controlC$hw && test -w /dev/snd/pcmC${hw}D0p"
else
    # dmix does not convert: probe in the dmix's own format and rate.
    probe="dd if=/dev/zero bs=256 count=2 2>/dev/null | aplay -q -D dmixer -t raw -f $fmt -r $dmixrate -c 2"
    # Headphones: the DAC is not used. Probing its dmix at the Bluetooth rate would fail
    # while an old player still holds the card at its old rate, and the players would
    # never restart.
    [ -n "$BT_MAC" ] && probe="true"
fi
[ -n "$ctl" ] && probe="$probe && amixer -c $hw sget '$ctl' >/dev/null"
# Inside a udev event (add/remove) never wait: udev holds back the events of the
# card's child devices (pcmC*D*p, controlC*) until this one finishes, and it is
# those events that give /dev/snd/* their audio group permissions. Waiting here
# waits for ourselves; at boot that cost the full 30 s timeout before any player
# started. Probe once; if the device is not usable yet, leave the waiting to a
# transient unit outside udev (the child events usually get there first anyway).
max_tries=60
if [ "$ACTION" = add ] || [ "$ACTION" = remove ]; then
    if ! runuser -u mpd -- bash -c "$probe" 2>/dev/null; then
        systemd-run --quiet --no-block --collect --unit="streamer-audio-wait-${SEQNUM:-$$}" \
            /usr/local/bin/streamer-audio-default.sh scan 2>/dev/null || true
        exit 0
    fi
    ready=1; max_tries=0
fi
while [ $i -lt $max_tries ]; do
    runuser -u mpd -- bash -c "$probe" 2>/dev/null && { ready=1; break; }
    i=$((i+1))
    sleep 0.5
done
[ "$ready" = 1 ] || exit 0

flock -x 9
target="$(pick_card)"
hw2="${target:-$(first_card)}"
marker="$(cat "$marker_file" 2>/dev/null)"
if [ "$hw2" = "$hw" ] && [ "$marker" != "$want_marker" ]; then
    logger -t streamer-audio "restarting players for ${target:-onboard} ($AUDIO_MODE $fmt $rate)"
    # Before the stop: the watcher must not take the stopped players for "nothing plays".
    printf 'TARGET=%s\nPREV=%s\n' "${target:-onboard}" "$(sed -n 's/^CARD=//p' <<<"$marker")" > "$restart_file" || true
    if [ -n "$target" ] && [ -n "$ctl" ]; then
        amixer -c "$target" sset "$ctl" "${PCM_VOLUME}%" >/dev/null 2>&1 || true
    fi
    # Stop all players first, then start the ones that were running: a player
    # still holding the old dmix or the hw device would block the new setup
    # (in exclusive mode the card can only be opened once).
    running=()
    for u in streamer-pulseaudio mpd soloist squeezelite; do
        systemctl -q is-active "$u" 2>/dev/null && running+=("$u")
    done
    # Stop only what is running: a player that is merely queued (at boot it waits for
    # this very job) must keep its pending start, and a plain stop would cancel it.
    if [ ${#running[@]} -gt 0 ]; then systemctl stop "${running[@]}" 2>/dev/null || true; fi
    # CamillaDSP holds dmixer (the card) and the loopback open: (re)start it before
    # the players, or stop it when the chain no longer uses it.
    # Starts are queued with --no-block: this script usually runs inside the start
    # job of streamer-audio-default.service, and the players and CamillaDSP are
    # ordered After= it, so a blocking start would wait for this job forever.
    # The players are ordered After=camilladsp.service, so the queue keeps the order.
    if [ "$(chain_name)" = camilladsp ]; then
        systemctl restart --no-block camilladsp 2>/dev/null || true
    else
        systemctl stop camilladsp 2>/dev/null || true
    fi
    if [ ${#running[@]} -gt 0 ]; then systemctl start --no-block "${running[@]}" 2>/dev/null || true; fi
    # The "EQ Preamp" softvol control is per card and starts at 0 dB: set it again.
    systemctl start --no-block streamer-eq-restore.service 2>/dev/null || true
    printf '%s\n' "$want_marker" > "$marker_file"
fi
flock -u 9
