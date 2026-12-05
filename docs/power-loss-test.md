# Power-loss resume test

Checks that the box, simply unplugged while playing, comes back playing the same source after the next boot (MPD on the same song near the same position). Background: [players.md, Resume after power loss](players.md#last-one-started-wins).

**Status:**
- Passed on the test box on 2026-12-05 for MPD (from the SD-card library, also with this script) and LMS.
- Spotify could not be tested there: the test box has no Soloist API key.
- **Still to do on the production box once it runs this version**: MPD, LMS and Spotify.

The test is run on the box as root with `tools/power-loss-test.sh` (installed as `/usr/local/bin/power-loss-test.sh`, or run from the checkout). `arm --reset` cuts the power in software (`sysrq b`: no shutdown, no sync), which is what pulling the plug does. A real pull of the plug is a fine alternative: run `arm` without `--reset`, then unplug.

## Before you start

- The box runs the version from `main` with commit `28f4fb9` or later (stale pause flags dropped, MPD's state file flushed). Check with `grep -c sync_mpd_state /usr/local/bin/streamer-source-event` (must be 1 or more).
- **Wait two minutes after installing files or changing settings** (or run `sync`). Armbian writes changed data back only every 120 s, so a cut right after an install can leave the new files empty. The test is about the resume, not about that.
- Use a playlist or album with a few minutes left, so the song is still the same after the reboot.

## Per source

Do one source per run. Between runs, let the box boot and settle.

| Source | Start it | Expected after the reboot |
|---|---|---|
| MPD | `mpc clear; mpc add "<Artist>/<Album>"; mpc play 2; mpc seek 60` (or any MPD app) | MPD playing the same file, position near where it was (up to ~30 s back) |
| LMS | play something on this player from your LMS app | LMS playing again (LMS itself usually resumes the player when squeezelite reconnects) |
| Spotify | play something on this player from the Spotify app | Spotify playing again (`soloist ctl play` once Soloist is logged in); **untested so far** |

Then, still on the box:

```sh
sleep 25                         # MPD: let the 15 s state save and the flush happen
power-loss-test.sh arm           # shows what will be expected; fix what it complains about
power-loss-test.sh arm --reset   # same check, then the power goes
# ... box reboots (about 30 s) ...
power-loss-test.sh check         # timeline + PASS / FAIL
```

`check` prints the boot timeline (players restarted, watcher started, start-up resume) and the result. On the test box a pass looked like this:

```
expected          : mpd
last-playing.json : mpd
players ready at  : 18.164859 s
playing again at  : 30.941517 s (watcher saw it)
MPD now           : Daft Punk/Discovery/Digital Love.flac [playing] #3/23   2:21/5:01 (46%)
position saved    : 63 s into the song (MPD resumes there; up to ~30 s behind the cut)
PASS
```

## Also try

- **Paused before the cut**: pause, wait 10 s, cut. Nothing must start after the reboot (`last-playing.json` says `""`). `arm` refuses in this case, so pull the plug by hand or run `echo b > /proc/sysrq-trigger`.
- **MPD had paused LMS**: play LMS, start MPD (LMS pauses), cut. MPD must come back, not LMS (the bug fixed in `28f4fb9`).
- **Music disk missing** at boot (MPD source): MPD starts about 10 s later and has nothing to play; the watcher gives up after 2 minutes, nothing else starts.

## Troubleshooting

- `journalctl -b -u streamer-source-event` shows `last playing before start-up`, `start-up resume: ...` and `dropping pause flag ...` lines.
- MPD came back with an empty queue: the state file was not on disk. Check that the running watcher has `sync_mpd_state` (see above) and that `/var/lib/mpd/state` exists after a clean boot.
- Another source won: look for a `*-paused-by-*` flag in `/var/lib/streamer` that is older than the boot (it should have been dropped).
- `streamer-source-event` fails with "Exec format error" or a unit file is empty: the files were installed less than two minutes before the cut. Reinstall, `sync`, test again.
