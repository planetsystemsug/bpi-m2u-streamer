# Plan: Squeezelite as a third player (Lyrion Music Server)

Status: code done, 2026-11-29 (branch `claude/squeezelite-087068`), tested offline only.
Steps 3-5 are built and pass the fixture/DRYRUN tests (`python3 -m unittest discover -s tests`).
Steps 1, 2 and 6 wait for the test box. Nothing was deployed anywhere.

| Step | State |
|---|---|
| 1. Install squeezelite on the test box, CPU check | **open** (test box) |
| 2. Capture real JSON-RPC answers as fixtures | **open**: `tests/fixtures/lms/` are hand-made stand-ins, replace them |
| 3. Watcher + arbiter, DRYRUN tests | done: `bin/streamer-source-event`, `systemd/streamer-source-event.service` (alias `streamer-soloist-event`) |
| 4. Display + IR | done: `deploy/deploy_music_display.sh`, `bin/streamer-ir` |
| 5. Web UI tab + backend | done: tab "LMS" in `web/index.html`, `lms_state`/`lms_set`/`lms-init` in `bin/streamer-config` |
| 6. Test on the test box (6 directions, radio cover, LMS offline, DAC replug) | **open** (test box) |

Decisions taken while building (until the user decides otherwise): player name
`ClairesStreamer` (same as Soloist), LMS auto-resume off, output `dmixer`
(switch to `streamer_out` once the EQ branch is merged: `SL_SOUNDCARD`). The
Debian unit's `ExecStart` is replaced by a drop-in that runs
`bin/streamer-squeezelite`, because "-s only when set" needs a conditional.

Found on the test box 2026-11-30: squeezelite sends each track at its own rate, so ALSA's plug
converter in `streamer_out` had to resample it, and `samplerate_best` underruns on the R40 (70-90 %
CPU). Squeezelite now resamples itself with soxr in shared mode (`-r <dmix rate> -R vX`,
`SL_RESAMPLE` in `/etc/default/squeezelite`), like MPD. The ALSA default converter is now
`speexrate_medium` (flat to 20 kHz, about 35 % CPU, but only 16-bit resolution), used only by incidental ALSA clients.

> **Test environment:** everything here is built and tested on a separate **test box**. The production box is read-only and is never changed or used for tests.

## Goal

The box shows up as a player in Lyrion Music Server (LMS). It plays next to
MPD and Spotify (Soloist) under the same rule as today: **last one started
wins**. The TFT display shows title, artist, album, progress and cover for LMS
too. Touch play/pause and the IR remote control LMS while it is the active
source. Settings live in the web UI.

## Current state (read from the production box 2026-11-29, read-only)

- Debian trixie ships `squeezelite 2.0.0` (not installed yet). It comes with
  `squeezelite.service` and `/etc/default/squeezelite` (`SL_NAME`,
  `SL_SOUNDCARD`, `SB_SERVER_IP`, `SB_EXTRA_ARGS`) and runs as user
  `squeezelite`, group `audio`.
- All players write to ALSA `dmixer` (44.1 kHz; hw runs S32_LE). Squeezelite can
  use it too, so it needs no change to the audio chain.
- `streamer-soloist-event` is the arbiter (Spotify <-> MPD) and also writes
  `/var/lib/music-display/spotify.json`. The display's `select_snapshot()` picks
  between MPD and that file.
- Hardware: 4x Cortex-A7 at 1.2 GHz, 2 GB RAM (1.7 GB free). Squeezelite is
  light. Decoding FLAC/MP3 is no problem.

## Design

### 1. Player service
- `apt install squeezelite`. Use the Debian unit and drive it through
  `/etc/default/squeezelite`, which the web UI writes (repo:
  `default/squeezelite` as a template).
- Arguments: `-o dmixer`, `-n <name>`, `-m <fixed MAC>` (generated once and
  stored; the MAC is the player ID in LMS, and the arbiter and metadata depend
  on it), `-C 5` (close the device after 5 s idle, which also helps the hi-res
  plan), `-s <server>` only when it is set (empty = autodiscovery), plus
  `-a`/`-b` buffer sizes if needed.
- Add `squeezelite` to `try-restart` in `streamer-audio-default.sh` so a DAC
  change re-opens it like mpd and soloist.
- Disabled by default; the web UI switches it on (`systemctl enable --now`).

### 2. Metadata and artwork (the tricky part)
Squeezelite itself has no metadata. Everything comes from LMS:
- **JSON-RPC** `POST http://<lms>:9000/jsonrpc.js` with
  `["<mac>", ["status", "-", "1", "tags:aAlcKdtJ"]]` returns `mode`
  (play/pause/stop), `time`, `duration`, title, artist, album, `coverid` /
  `artwork_url`, plus `remote` for radio/streaming services.
- **Cover**: local library -> `http://<lms>:9000/music/<coverid>/cover_300x300.jpg`.
  Streams/plugins (radio, Qobuz/Tidal plugin) return `artwork_url`. It is
  either absolute or relative (`/imageproxy/...`, `html/images/...`), so prefix
  relative URLs with the server address. Radio: title/artist often come
  together in `title` ("Artist - Title"), so split carefully and fall back to
  the station name and logo.
- **Server address**: when it isn't configured, find it via UDP discovery on
  port 3483 (same as squeezelite) or read the connected server from
  `ss -tnp` of the squeezelite process (port 3483). That way the watcher always
  talks to the same server as the player.
- Polling every 2 s is enough (same as Soloist). Later option: CLI port 9090
  with `subscribe playlist,pause,mixer` for instant track changes.

### 3. Arbiter: one watcher for all sources
Rename and extend `streamer-soloist-event` to `streamer-source-event` (keep the
old unit name as an alias/transition):
- Per source: `playing()`, `pause()`, `resume()`, `snapshot()`.
  LMS: `pause` = `["<mac>",["pause","1"]]`, `resume` = `["pause","0"]`.
- Rule as before: a source's *start edge* pauses all others. If several are
  playing in one tick, the one that started most recently wins.
- Auto-resume (flag file) stays MPD-only, as today. Whether LMS gets it too
  is configurable (default off, since LMS is often used from another room/app).
- Writes `/var/lib/music-display/lms.json` in the same schema as `spotify.json`
  (`source: "LMS"`, `state`, `title`, `artist`, `album`, `duration`,
  `position`, `art_urls`, `track_id`).
- LMS unreachable: treat LMS as "not playing"; if squeezelite still outputs
  audio (stream running), only log it, take no action.

### 4. Display
- `select_snapshot()`: generalise to a list of state files
  (`spotify_state`, `lms_state`) plus MPD. Priority: play > pause > stop; on a
  tie, the most recent `updated` wins.
- `toggle_playback()`: `source == 'lms'` -> JSON-RPC pause toggle.
- Source badge: "LMS" (or the server name).
- Art: works via `art_urls` + `download_art()`. Note that the cache key is the
  `track_key`; for radio, use the station + title so the cover changes.

### 5. IR remote
`streamer-ir`: when LMS is active, play/pause/next/prev go through JSON-RPC
(`["button","jump_fwd"]` or `["playlist","index","+1"]`), and volume through
`["mixer","volume","+5"]`. Squeezelite applies the LMS volume digitally
(software), the same way MPD does today.

### 6. Web UI (new tab "LMS")
- Switch: Squeezelite on/off
- Player name (default: the Soloist name `ClairesStreamer`, see the open questions)
- Server: "automatic" or host[:port]
- Status: connected server, player MAC, current track, last error
- Advanced (collapsed): buffer sizes, idle close time, auto-resume after other sources
- Backend in `bin/streamer-config`: `lms_state()`, `lms_set()` along the lines
  of `spotify_set_name()`. Writes `/etc/default/squeezelite`, restarts the
  service. "Services" in the status tab gets `squeezelite`.

### 7. Repo / deploy
- New: `default/squeezelite`, `bin/streamer-source-event` (replaces the
  soloist event watcher), `systemd/streamer-source-event.service`, display
  patch in `deploy/deploy_music_display.sh`, web UI tab, README section.
- Do not write the LMS address into the repo (it belongs in the box config).

## Steps
1. On the test box: install squeezelite, start it by hand against `dmixer`, check in LMS that it
   plays, and check the CPU.
2. Use `curl` against JSON-RPC to collect real `status` answers for: local
   album, internet radio, one streaming plugin. Save them as test fixtures
   (with addresses removed).
3. Build the watcher and arbiter, test against fixtures (`DRYRUN`, like
   `streamer-config`).
4. Display + IR.
5. Web UI tab + backend.
6. Test on the test box: switching in all 6 directions (MPD/Spotify/LMS), radio
   cover, LMS offline, DAC unplug/replug.

## Open questions
- ~~Where does LMS run?~~ Answered 2026-11-29: an existing server on the LAN.
  The box only runs squeezelite; LMS on the box is out of scope.
- Player name: same as Soloist (`ClairesStreamer`) or a separate name?
- Should LMS also get auto-resume after Spotify?

## Answers from the user (2026-11-29, after the build)
- Player name: **one shared name** for Spotify and LMS, configurable in the web UI. Implemented as `PLAYER_NAME` in `/etc/default/streamer-player` (default `ClairesStreamer`), read by `soloist.service` and `streamer-squeezelite`; web UI: System, Player name. `SL_NAME` is gone. (2026-12-05: the default is now `BPi-M2U-Streamer`; a box keeps the name it already has.)
- LMS auto-resume: **off** (default kept, checkbox under Advanced).
- "Last one started wins" also when LMS is started from another room: **yes**.
