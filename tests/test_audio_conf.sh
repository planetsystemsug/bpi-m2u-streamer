#!/bin/bash
# Checks the asound.conf that streamer-audio-default.sh writes, without touching
# the system: conf_for (and fmt_index) and the "eq chain" block are extracted from the
# script, run with fake plugin paths, and the result is parsed by alsa-lib
# (aplay -L with HOME pointing at a temporary .asoundrc).
# Run: bash tests/test_audio_conf.sh
# shellcheck disable=SC2015,SC2034,SC2086,SC2317  # test idioms: A && ok || bad, vars used by sourced code
set -euo pipefail
here="$(cd "$(dirname "$0")/.." && pwd)"
script="$here/bin/streamer-audio-default.sh"
tmp="$(mktemp -d)"; trap 'rm -rf "$tmp"' EXIT
fail=0
ok() { echo "ok   $1"; }
bad() { echo "FAIL $1"; fail=1; }

{
    grep '^fmt_index()' "$script"
    sed -n '/^conf_for() {/,/^}/p' "$script"
    sed -n '/^# --- eq chain begin/,/^# --- eq chain end/p' "$script" | grep -v '^\[ -r /etc/default/streamer-audio \]'
} > "$tmp/lib.sh"
grep -q '^asound_conf_for()' "$tmp/lib.sh" || { echo "FAIL eq chain block not found"; exit 1; }

gen() {   # gen <EQ_BYPASS> <AUDIO_MODE> <plugins present: 1|0> [EQ_BACKEND] [BT_MAC]
    (
        # shellcheck disable=SC1091
        . "$tmp/lib.sh"
        EQ_BYPASS=$1; AUDIO_MODE=$2; EQ_BACKEND=${4:-alsaequal}; BT_MAC=${5:-}
        if [ "$3" = 1 ]; then eq_plugins_present() { true; }; else eq_plugins_present() { false; }; fi
        loopback_present() { true; }
        asound_conf_for 1 S32_LE 96000
    )
}
parse() {  # alsa-lib must accept the file and list the PCMs
    mkdir -p "$tmp/home"; cp "$1" "$tmp/home/.asoundrc"
    HOME="$tmp/home" aplay -L 2>"$tmp/err" >"$tmp/list" && [ ! -s "$tmp/err" ]   # alsa-lib only warns on stderr
}

gen 0 shared 1 > "$tmp/on.conf"
parse "$tmp/on.conf" && ok "EQ on: alsa-lib parses it" || { bad "EQ on: parse"; cat "$tmp/err"; }
for p in streamer_out streamer_preamp streamer_eq dmixer; do
    grep -qx "$p" "$tmp/list" && ok "EQ on: pcm $p listed" || bad "EQ on: pcm $p missing"
done
grep -A4 '^pcm.streamer_out' "$tmp/on.conf" | grep -q 'pcm "streamer_preamp"' && ok "EQ on: streamer_out -> preamp" || bad "EQ on: streamer_out target"
grep -A6 '^pcm.streamer_out' "$tmp/on.conf" | grep -q 'rate 96000' && ok "EQ on: streamer_out pinned to the dmix rate" || bad "EQ on: streamer_out rate not pinned"
grep -q 'name "EQ Preamp"' "$tmp/on.conf" && grep -q 'card 1' "$tmp/on.conf" && ok "EQ on: preamp control on card 1" || bad "EQ on: preamp control"
grep -q '^ctl.streamer_eq' "$tmp/on.conf" && ok "EQ on: ctl.streamer_eq" || bad "EQ on: ctl missing"
grep -q 'controls "/var/lib/streamer-eq/alsaequal.bin"' "$tmp/on.conf" && ok "EQ on: shared controls file" || bad "EQ on: controls file"

for case in "1 shared 1 bypass" "0 exclusive 1 bit-perfect" "0 shared 0 no-plugins"; do
    set -- $case
    gen "$1" "$2" "$3" > "$tmp/off.conf"
    parse "$tmp/off.conf" && ok "$4: parses" || { bad "$4: parse"; cat "$tmp/err"; }
    grep -A3 '^pcm.streamer_out' "$tmp/off.conf" | grep -q 'slave.pcm "dmixer"' && ok "$4: streamer_out -> dmixer" || bad "$4: not bypassed"
    ! grep -q '^pcm.streamer_eq\|^pcm.streamer_preamp' "$tmp/off.conf" && ok "$4: no EQ pcms" || bad "$4: EQ pcms present"
    if [ "$3" = 1 ]; then
        grep -q '^ctl.streamer_eq' "$tmp/off.conf" && ok "$4: ctl kept for editing" || bad "$4: ctl missing"
    else
        ! grep -q '^ctl.streamer_eq' "$tmp/off.conf" && ok "$4: no ctl without plugins" || bad "$4: ctl without plugins"
    fi
done

# Room EQ engine: streamer_out -> dmix on the loopback at the dmix rate; no alsaequal PCMs.
gen 0 shared 1 camilladsp > "$tmp/cdsp.conf"
grep -A3 '^pcm.streamer_out' "$tmp/cdsp.conf" | grep -q 'slave.pcm "streamer_loop"' && ok "camilladsp: streamer_out -> loopback" || bad "camilladsp: streamer_out target"
grep -A8 '^pcm.streamer_loop' "$tmp/cdsp.conf" | grep -q 'rate 96000' && ok "camilladsp: loopback at the dmix rate" || bad "camilladsp: loopback rate"
! grep -q '^pcm.streamer_eq\|^pcm.streamer_preamp' "$tmp/cdsp.conf" && ok "camilladsp: no alsaequal pcms" || bad "camilladsp: alsaequal pcms present"
gen 0 exclusive 1 camilladsp > "$tmp/cdsp-x.conf"
grep -A3 '^pcm.streamer_out' "$tmp/cdsp-x.conf" | grep -q 'slave.pcm "dmixer"' && ok "camilladsp + bit-perfect: plain" || bad "camilladsp + bit-perfect: not bypassed"

# Bluetooth headphones: the same chain, ending in bluez-alsa instead of the dmix.
# (Rate 48000: streamer-audio-default.sh passes the A2DP rate as the dmix rate.)
mac=AA:BB:CC:00:11:22
gen 0 shared 1 alsaequal $mac > "$tmp/bt.conf"
parse "$tmp/bt.conf" && ok "bt + EQ: alsa-lib parses it" || { bad "bt + EQ: parse"; cat "$tmp/err"; }
grep -A3 '^pcm.streamer_bt' "$tmp/bt.conf" | grep -q "slave.pcm \"bluealsa:DEV=$mac,PROFILE=a2dp\"" && ok "bt + EQ: streamer_bt -> bluealsa" || bad "bt + EQ: streamer_bt"
grep -A6 '^pcm.streamer_eq' "$tmp/bt.conf" | grep -q 'slave.pcm "plug:streamer_bt"' && ok "bt + EQ: EQ feeds the headphones" || bad "bt + EQ: EQ target"
grep -A4 '^pcm.streamer_out' "$tmp/bt.conf" | grep -q 'pcm "streamer_preamp"' && ok "bt + EQ: streamer_out -> preamp" || bad "bt + EQ: streamer_out"
gen 0 shared 1 camilladsp $mac > "$tmp/bt-c.conf"
grep -A6 '^pcm.streamer_eq' "$tmp/bt-c.conf" | grep -q 'plug:streamer_bt' && ok "bt + camilladsp engine: user EQ in ALSA, no room EQ" || bad "bt + camilladsp engine"
! grep -q 'streamer_loop' "$tmp/bt-c.conf" && ok "bt + camilladsp engine: loopback not used" || bad "bt + camilladsp engine: loopback used"
gen 1 shared 1 alsaequal $mac > "$tmp/bt-b.conf"
grep -A3 '^pcm.streamer_out' "$tmp/bt-b.conf" | grep -q 'slave.pcm "streamer_bt"' && ok "bt + bypass: streamer_out -> streamer_bt" || bad "bt + bypass"
! grep -q '^pcm.streamer_eq' "$tmp/bt-b.conf" && ok "bt + bypass: no EQ pcms" || bad "bt + bypass: EQ pcms"
exit $fail
