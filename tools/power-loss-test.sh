#!/bin/bash
# Power-loss resume test, run as root ON THE BOX (procedure: docs/power-loss-test.md).
#
#   power-loss-test.sh arm            check what plays and that the resume state is on disk
#   power-loss-test.sh arm --reset    the same, then cut the power in software (sysrq b:
#                                     no shutdown, no sync, like pulling the plug)
#   power-loss-test.sh check          after the reboot: timeline and verdict
#
# Start the source to test first (MPD: mpc; LMS: your LMS app; Spotify: the
# Spotify app) and let it play. "arm" saves what it saw in
# /var/lib/streamer/power-loss-test.json (fsynced) for "check".
#
# --reset loses whatever was written in the last two minutes and not flushed
# (Armbian: commit=120). Do not use it right after installing files or changing
# settings; wait two minutes or run sync first.
set -u
STATE=/var/lib/streamer/power-loss-test.json
LAST=/var/lib/streamer/last-playing.json
MPD_STATE=/var/lib/mpd/state
LMS_JSON=/var/lib/music-display/lms.json
SPOTIFY_JSON=/var/lib/music-display/spotify.json

[ "$(id -u)" = 0 ] || { echo "run as root" >&2; exit 2; }

jget() {  # file key
    python3 -c 'import json,sys
try: print(json.load(open(sys.argv[1])).get(sys.argv[2], ""))
except Exception: print("")' "$1" "$2"
}
mpd_line() { mpc -f '%file%' status 2>/dev/null | sed -n '1p;2p' | tr '\n' ' '; }

arm() {
    local src mpd_state mpd_time mpd_file age now
    src="$(jget "$LAST" source)"
    echo "last-playing.json : ${src:-nothing}"
    case "$src" in
        mpd)
            mpd_file="$(mpc -f '%file%' current 2>/dev/null)"
            echo "MPD               : $(mpd_line)"
            ;;
        lms)     echo "LMS               : $(jget "$LMS_JSON" state) $(jget "$LMS_JSON" title)" ;;
        spotify) echo "Spotify           : $(jget "$SPOTIFY_JSON" state) $(jget "$SPOTIFY_JSON" title)" ;;
        *) echo "FAIL: nothing is recorded as playing; start a source and wait 10 s" >&2; return 1 ;;
    esac
    mpd_state="$(sed -n 's/^state: //p' "$MPD_STATE" 2>/dev/null)"
    mpd_time="$(sed -n 's/^time: //p' "$MPD_STATE" 2>/dev/null)"
    now=$(date +%s)
    age=$(( now - $(stat -c %Y "$MPD_STATE" 2>/dev/null || echo "$now") ))
    echo "MPD state file    : state=${mpd_state:-?} time=${mpd_time:-?} (written ${age}s ago)"
    if [ "$src" = mpd ]; then
        [ "$mpd_state" = play ] || { echo "FAIL: MPD plays but its state file does not say play yet; wait 20 s" >&2; return 1; }
        # The watcher fsyncs the state file at most 15 s after MPD rewrote it.
        [ "$age" -ge 3 ] || { echo "wait a few seconds: the state file was just rewritten and may not be flushed yet" >&2; return 1; }
    fi
    python3 - "$STATE" "$src" "${mpd_file:-}" "${mpd_time:-0}" <<'EOF'
import json, os, sys, time
path, src, mfile, mtime = sys.argv[1:5]
d = {'source': src, 'mpd_file': mfile, 'mpd_time': float(mtime or 0), 'armed': int(time.time())}
tmp = path + '.tmp'
with open(tmp, 'w') as f:
    json.dump(d, f); f.flush(); os.fsync(f.fileno())
os.replace(tmp, path)
fd = os.open(os.path.dirname(path), os.O_RDONLY); os.fsync(fd); os.close(fd)
EOF
    echo "armed: expect $src to play again after the reboot"
}

check() {
    local want got mfile mtime up t_resume t_players ok=1
    [ -r "$STATE" ] || { echo "not armed ($STATE missing)" >&2; exit 2; }
    want="$(jget "$STATE" source)"; mfile="$(jget "$STATE" mpd_file)"; mtime="$(jget "$STATE" mpd_time)"
    up="$(cut -d' ' -f1 /proc/uptime)"
    echo "== boot ($(systemd-analyze 2>/dev/null | head -1))"
    journalctl -b -o short-monotonic --no-pager 2>/dev/null \
        | grep -E 'restarting players|start-up resume|last playing before|dropping pause flag|Started (mpd|squeezelite|soloist|streamer-source-event)\.service' \
        | sed 's/ BPi-M2U-Streamer / /'
    t_players="$(journalctl -b -o short-monotonic --no-pager | grep -m1 'restarting players' | sed 's/^\[ *\([0-9.]*\)\].*/\1/')"
    t_resume="$(journalctl -b -o short-monotonic --no-pager -u streamer-source-event | grep -m1 -E 'start-up resume: .*(playing|already)' | sed 's/^\[ *\([0-9.]*\)\].*/\1/')"
    echo "== result (uptime ${up%.*} s)"
    echo "expected          : $want"
    got="$(jget "$LAST" source)"
    echo "last-playing.json : ${got:-nothing}"
    echo "players ready at  : ${t_players:-?} s"
    echo "playing again at  : ${t_resume:-?} s (watcher saw it)"
    case "$want" in
        mpd)
            echo "MPD now           : $(mpd_line)"
            mpc status 2>/dev/null | grep -q '^\[playing\]' || { echo "FAIL: MPD is not playing"; ok=0; }
            [ "$(mpc -f '%file%' current 2>/dev/null)" = "$mfile" ] || { echo "FAIL: MPD is on another song (expected $mfile)"; ok=0; }
            echo "position saved    : ${mtime%.*} s into the song (MPD resumes there; up to ~30 s behind the cut)"
            ;;
        lms)
            echo "LMS now           : $(jget "$LMS_JSON" state) $(jget "$LMS_JSON" title)"
            [ "$(jget "$LMS_JSON" state)" = play ] || { echo "FAIL: LMS is not playing"; ok=0; }
            ;;
        spotify)
            echo "Spotify now       : $(jget "$SPOTIFY_JSON" state) $(jget "$SPOTIFY_JSON" title)"
            [ "$(jget "$SPOTIFY_JSON" state)" = play ] || { echo "FAIL: Spotify is not playing"; ok=0; }
            ;;
    esac
    [ "$got" = "$want" ] || { echo "FAIL: another source is recorded as playing"; ok=0; }
    grep -q '^state: RUNNING' /proc/asound/card*/pcm0p/sub0/status 2>/dev/null \
        || { echo "FAIL: no sound card is playing"; ok=0; }
    if [ "$ok" = 1 ]; then echo "PASS"; else echo "see docs/power-loss-test.md, Troubleshooting"; fi
    [ "$ok" = 1 ]
}

case "${1:-}" in
    arm)
        arm || exit 1
        if [ "${2:-}" = --reset ]; then
            echo "cutting the power in 3 s (sysrq b, no sync) ..."
            sleep 3
            echo 1 > /proc/sys/kernel/sysrq
            echo b > /proc/sysrq-trigger
        fi
        ;;
    check) check ;;
    *) sed -n '2,15p' "$0"; exit 2 ;;
esac
