# Players: MPD, Spotify, LMS

## Last one started wins

`streamer-source-event` (it replaces `streamer-soloist-event`; the old unit name stays as an alias) polls every source every 2 s: `mpc status`, `soloist ctl now --json` and, when squeezelite runs, the LMS JSON-RPC `status` of this player. When a source starts playing it pauses every other source that plays; if several start in the same tick, Spotify beats LMS beats MPD. MPD is resumed when the source that paused it ends its session (Spotify session closed, LMS stopped or offline), unless something else plays by then; a flag file `/var/lib/streamer/mpd-paused-by-<source>` remembers this. LMS gets the same auto-resume only with `LMS_AUTO_RESUME="1"` (web UI: LMS, Advanced). Spotify is never resumed automatically. MPD counts as playing only once its position moves: without its music library it reports "playing" at 0:00 while it skips through the queue, and that must not pause LMS or Spotify. If another source starts meanwhile, such an MPD is stopped, not paused (a pause only lasts until it skips to the next track). The watcher also writes the display state files `spotify.json` and `lms.json`.

**Resume after power loss.** The source that plays is recorded in `/var/lib/streamer/last-playing.json` (only when it changes, fsynced, so a box that is simply unplugged keeps it). "Nothing plays" is recorded only after 6 s, so a clean shutdown or reboot and the gap between two tracks do not clear it; pausing or stopping does. At start-up the watcher resumes the recorded source as soon as it can take the command (MPD answers, LMS sees the player, Soloist is logged in), unless something plays already; it gives up after 2 minutes. MPD starts paused at its saved song and position (`restore_paused "yes"`, state saved every 15 s with `state_file_interval "15"`, only while something changes), so the watcher alone decides whether it plays. MPD never fsyncs that file, and Armbian writes data back only after 120 s, so a power cut left it empty; the watcher therefore fsyncs `/var/lib/mpd/state` whenever MPD has rewritten it (at most every 15 s). After a power loss the position is up to about 30 s old. Pause flags (`<victim>-paused-by-<winner>`) from before the boot are dropped at start-up, so an LMS that MPD had paused is not resumed on top of MPD. LMS usually resumes the player by itself when squeezelite reconnects; the watcher then has nothing to do. Verified with hard resets on the test box: MPD back at its song and position 31 s after power-on, LMS 33 s. Spotify resume (`soloist ctl play`) depends on Soloist keeping the session and is not verified. `STREAMER_RESUME_ON_BOOT=0` in `/etc/default/streamer-source` turns it off. The watcher is not ordered after MPD, so a slow MPD (a missing music disk costs it 10 s) does not delay LMS or Spotify.

**Resume after an output switch.** When the DAC comes or goes, Bluetooth headphones connect or leave, or the audio mode, rate or EQ engine changes, `streamer-audio-default.sh` restarts all players ([Audio routing](audio.md#audio-routing)). That stops Spotify and leaves MPD paused. Before the restart the script writes `/run/streamer-players-restart` (`TARGET=` the new output card, `PREV=` the old one); the watcher then resumes the recorded source the same way as at start-up (`switch resume: ...` in its log). If the output went from a USB card to the onboard codec, the DAC was switched off or unplugged: nothing is resumed into the onboard codec, the source waits for the DAC to come back (up to 15 minutes, `STREAMER_DAC_RESUME_SECS`) and plays again then. Starting something by hand ends the wait; after it the record is cleared, so a DAC switched on the next day starts nothing. Headphones that leave are treated like any other switch: the music moves on to the DAC. `STREAMER_RESUME_AFTER_SWITCH=0` in `/etc/default/streamer-source` turns this off (before, the music simply stopped at every switch). While a resume is pending, pause flags wait, so an MPD that Spotify had paused is not started next to the resumed Spotify. Verified on the production box on 2026-12-05 with Spotify and the HD-AMP1 switched off for 40 s: Spotify waited, then played again 9 s after the amp was back on. On the test box on 2026-12-07 (USB DAC removed in software for 70 s): MPD stayed paused on the onboard codec, then played on at the same song and position 3 s after the DAC was back. The LMS server plays on by itself as soon as squeezelite reconnects (here: on the onboard codec, a few seconds after the switch), so a waiting LMS is paused on the server, and an LMS start within 60 s of the switch is taken for the server's and paused again (`switch resume: lms restarted by its server ...` in the log) instead of ending the wait; a start after that counts as yours. Test box, same 70 s: LMS stayed paused (at most a second or two of sound from the onboard codec before the watcher's next poll), then played on the DAC 5 s after it was back. A squeezelite that is playing when its card disappears ignores SIGTERM, so its unit kills it after 5 s (`TimeoutStopSec=5`) instead of holding the player restart for 90 s. Not yet tried with headphones.

With `STREAMER_SOURCE_PREEMPT=stop` in `/etc/default/streamer-source`, pre-empted players are always stopped instead of paused (bit-perfect mode does this by itself, since only one player can hold the DAC). `STREAMER_SOURCE_DRYRUN=1 STREAMER_SOURCE_FIXTURES=<dir> streamer-source-event --once` runs one tick against fixture files and only logs commands; `python3 -m unittest discover -s tests` runs the offline tests.

## Soloist updates

Soloist builds expire 90 days after their build date (exit code 10). `streamer-soloist-update.timer` re-downloads the latest arm32 build weekly, replaces `/opt/soloist` if it changed, and restarts `soloist`.

## LMS / Squeezelite (optional)

The box can be a player for a Lyrion Music Server (LMS, formerly Logitech Media Server) that runs elsewhere on the LAN; LMS itself is not installed on the box. `squeezelite` plays into the same `dmixer` as MPD and Soloist, so nothing in the audio chain changes, and it follows the same "last one started wins" rule. The display shows title, artist, album, progress and cover with an "LMS" badge; the touch button and the remote control LMS while it is the active source.

Install (disabled until switched on in the web UI):

```sh
apt-get install -y squeezelite
install -m644 default/squeezelite /etc/default/squeezelite
# Debian's package only has a SysV init script, which starts a root player on the
# default device right away: stop it; our native unit replaces it.
/etc/init.d/squeezelite stop; update-rc.d squeezelite disable
id squeezelite >/dev/null 2>&1 || useradd -r -g audio -s /usr/sbin/nologin -d /nonexistent squeezelite
install -m644 systemd/squeezelite.service /etc/systemd/system/
install -m755 bin/streamer-squeezelite /usr/local/bin/
streamer-config lms-init        # stores the fixed player MAC (the player ID in LMS)
systemctl daemon-reload
```

Then open the web UI, tab LMS: switch the player on and set the server (empty = autodiscovery; or `host` / `host:web-port`). The player name is the one shared with Spotify (`PLAYER_NAME` in `/etc/default/streamer-player`, web UI: System, Player name). Settings live in `/etc/default/squeezelite` and are passed by `streamer-squeezelite` as `-o streamer_out -n <name> -m <mac> -C 5 -r <dmix rate> -R vX` (bit-perfect mode: `-o streamer_hw -C 1`, no resampling) plus `-s <server>` only when one is set. `-C 5` releases the DAC after 5 s idle. `-R vX` makes squeezelite resample every track to the dmix rate with soxr, as MPD does: ALSA's own converter is either too slow for the R40 (`samplerate_best` underruns) or limited to 16 bit (`speexrate_medium`, the default for incidental ALSA clients). `SL_RESAMPLE=""` turns it off. The server address is kept only on the box, never in this repo.

Metadata comes from the server, not from squeezelite: `streamer-source-event` asks LMS's JSON-RPC API (`http://<lms>:9000/jsonrpc.js`, `status - 1`) every 2 s, using the configured server, else the one squeezelite is connected to (`ss`, port 3483), else UDP discovery. Covers are `/music/<coverid>/cover_300x300.jpg` for the local library and the track's `artwork_url` for radio and streaming plugins (relative URLs get the server prefixed). Internet radio titles of the form "Artist - Title" are split, with the station name as album; the cover cache key includes the title so per-track artwork can follow. If LMS is unreachable, LMS counts as "not playing"; if squeezelite still holds the audio device then, this is only logged.

Updating an older box that still has `streamer-soloist-event`:

```sh
systemctl disable --now streamer-soloist-event
rm -f /etc/systemd/system/streamer-soloist-event.service /usr/local/bin/streamer-soloist-event
install -m755 bin/streamer-source-event bin/streamer-squeezelite /usr/local/bin/
cp systemd/streamer-source-event.service /etc/systemd/system/
systemctl daemon-reload && systemctl enable --now streamer-source-event   # also links the old name
```

Then re-run `deploy/deploy_music_display.sh` (LMS state file, badge, touch toggle) and reinstall `bin/streamer-ir`, `bin/streamer-config`, `web/index.html` and `bin/streamer-audio-default.sh` (restarts squeezelite on a DAC change).

## Qobuz (optional, experimental)

Not part of the default install and not enabled on the reference box. MPD 0.24 has no Qobuz plugin and Qobuz has no Connect client for Linux, so the only route found is **upmpdcli**: a UPnP/OpenHome renderer in front of MPD plus a Qobuz browser. Limits to know before trying it:

- The **official Qobuz app cannot see the streamer** (it only lists licensed Qobuz Connect devices). You need a third-party UPnP control app (BubbleUPnP, Linn Kazoo, mConnect) as a second app next to Spotify and your MPD client.
- Qobuz plays through MPD, so "last one started wins" with Spotify applies as for local files, but a Qobuz queue replaces MPD's queue. Display metadata and the touch button with Qobuz were not tested.
- Tested only as far as installing, logging in and discovery on the LAN; no track was played.

`deploy/install_upmpdcli.sh` adds the upmpdcli apt repo, builds libnpupnp, libupnpp and upmpdcli from source (the repo has no armhf build of the core packages for trixie; about an hour on the A7), installs them with the Qobuz plugin and `upmpdcli/upmpdcli.conf` (FLAC 16/44.1, UPnP bound to `wlan0`; change `upnpiface` for Ethernet). The script as a whole was not run end to end. Log in once with OAuth, so no password is stored on the box:

```bash
python3 /usr/share/upmpdcli/cdplugins/qobuz/qobuz-init-oauth.py
```

Open the printed URL that contains the box's LAN address in a browser on the same network.
