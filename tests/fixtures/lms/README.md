Hand-made LMS JSON-RPC answers for `["<mac>", ["status", "-", "1", "tags:aAlcKdtJNx"]]`,
modelled on Lyrion 9.x replies. No real LMS was reachable when they were written
(2026-11-29); replace them with captured replies from the test box (plan step 2),
with addresses removed. Player IDs are made up; `player_ip` is left out.

- `status-local-album.json`  local library track (coverid, no artwork_url)
- `status-radio.json`        internet radio (TuneIn), "Artist - Title" in current_title, relative imageproxy logo
- `status-radio-nometa.json` the same station before any stream title arrived
- `status-qobuz.json`        streaming plugin track (remote, absolute artwork_url, real duration)
- `status-paused.json`       local track, paused
- `status-stopped.json`      player connected, playlist ended
- `status-disconnected.json` player known to LMS but not connected
