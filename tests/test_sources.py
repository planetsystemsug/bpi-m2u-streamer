#!/usr/bin/env python3
"""Offline tests for the LMS/squeezelite work: arbiter (DRYRUN against fixtures),
LMS status parsing, display snapshot selection, IR routing, web UI backend,
and the squeezelite wrapper. Nothing here talks to a real box or server.

    python3 -m unittest discover -s tests -v
"""
import ast
import importlib.machinery
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
FIX = ROOT / 'tests' / 'fixtures'
MAC = '02:5a:11:00:00:01'


def load_module(name, path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class Env:
    """Temp dirs + environment for one DRYRUN arbiter instance."""

    def __init__(self, auto_resume=False, last_playing=None):
        self.tmp = Path(tempfile.mkdtemp(prefix='srcev-'))
        self.fix = self.tmp / 'fixtures'
        self.display = self.tmp / 'display'
        self.flags = self.tmp / 'flags'
        self.conf = self.tmp / 'squeezelite'
        for d in (self.fix, self.display, self.flags):
            d.mkdir()
        self.write_conf(auto_resume)
        os.environ.update({
            'STREAMER_SOURCE_DRYRUN': '1', 'STREAMER_SOURCE_FIXTURES': str(self.fix),
            'STREAMER_SOURCE_DISPLAY_DIR': str(self.display), 'STREAMER_SOURCE_FLAG_DIR': str(self.flags),
            'STREAMER_SQUEEZELITE_CONF': str(self.conf), 'STREAMER_SOURCE_PREEMPT': 'pause',
            'STREAMER_LAST_PLAYING': str(self.tmp / 'last-playing.json'),
            'STREAMER_MPD_STATE': str(self.tmp / 'mpd-state'),
            'STREAMER_PLAYERS_RESTART': str(self.tmp / 'players-restart'),
        })
        if last_playing is not None:
            (self.tmp / 'last-playing.json').write_text(json.dumps({'source': last_playing}))
        self.mod = load_module('streamer_source_event', ROOT / 'bin' / 'streamer-source-event')
        self.mod.CMD_GAP = 0.0
        self.logs = []
        self.mod.log = self.logs.append
        self.arb = self.mod.Arbiter(self.mod.make_sources())

    def write_conf(self, auto_resume):
        self.conf.write_text(f'SL_NAME="ClairesStreamer"\nSL_MAC="{MAC}"\nSB_SERVER_IP=""\n'
                             f'LMS_AUTO_RESUME="{1 if auto_resume else 0}"\n')
        t = time.time() + (getattr(self, '_bump', 0))
        self._bump = getattr(self, '_bump', 0) + 1
        os.utime(self.conf, (t, t))

    def set(self, mpd=None, spotify=None, lms=None):
        """mpd: playing/paused/stopped; spotify: playing/paused/idle/None(off); lms: fixture name/None."""
        def put(name, src):
            dst = self.fix / name
            if src is None:
                dst.unlink(missing_ok=True)
            else:
                shutil.copy(src, dst)
        put('mpc-status.txt', FIX / 'mpd' / f'{mpd or "stopped"}.txt')
        put('soloist-now.json', FIX / 'soloist' / f'{spotify}.json' if spotify else None)
        put('lms-status.json', FIX / 'lms' / f'status-{lms}.json' if lms else None)

    def tick(self):
        self.logs.clear()
        return self.arb.tick()

    def commands(self):
        return [l[len('dry-run: '):] for l in self.logs if l.startswith('dry-run: ')]

    def flag_names(self):
        return sorted(p.name for p in self.flags.iterdir())

    def state(self, name):
        return json.loads((self.display / name).read_text())

    def close(self):
        shutil.rmtree(self.tmp, ignore_errors=True)


MPD_PAUSE = 'mpc -q pause'
MPD_PLAY = 'mpc -q play'
SP_PAUSE = 'soloist ctl -D /var/lib/soloist pause'
LMS_PAUSE = 'lms ' + json.dumps([MAC, ['pause', '1']])
LMS_RESUME = 'lms ' + json.dumps([MAC, ['pause', '0']])


class ArbiterTest(unittest.TestCase):
    def setUp(self):
        self.env = Env()

    def tearDown(self):
        self.env.close()

    def switch(self, first, second, expect):
        """first plays alone, then second starts: expect `expect` and nothing else."""
        e = self.env
        states = {'mpd': {'mpd': 'playing'}, 'spotify': {'spotify': 'playing'},
                  'lms': {'lms': 'local-album'}}
        e.set(**states[first])
        e.tick()
        self.assertEqual(e.commands(), [], f'{first} alone must not be touched')
        e.set(**{**states[first], **states[second]})
        playing = e.tick()
        self.assertTrue(playing[first] and playing[second])
        self.assertEqual(e.commands(), [expect], f'{first} -> {second}')

    # The six directions of "last one started wins".
    def test_mpd_then_spotify(self):
        self.switch('mpd', 'spotify', MPD_PAUSE)
        self.assertEqual(self.env.flag_names(), ['mpd-paused-by-spotify'])   # old flag name kept

    def test_spotify_then_mpd(self):
        self.switch('spotify', 'mpd', SP_PAUSE)
        self.assertEqual(self.env.flag_names(), [])

    def test_mpd_then_lms(self):
        self.switch('mpd', 'lms', MPD_PAUSE)
        self.assertEqual(self.env.flag_names(), ['mpd-paused-by-lms'])

    def test_lms_then_mpd(self):
        self.switch('lms', 'mpd', LMS_PAUSE)
        self.assertEqual(self.env.flag_names(), [])                          # LMS auto-resume is off

    def test_spotify_then_lms(self):
        self.switch('spotify', 'lms', SP_PAUSE)

    def test_lms_then_spotify(self):
        self.switch('lms', 'spotify', LMS_PAUSE)

    def test_same_tick_start_order(self):
        e = self.env
        e.set(mpd='playing', spotify='playing', lms='local-album')
        e.tick()
        self.assertCountEqual(e.commands(), [MPD_PAUSE, LMS_PAUSE])        # Spotify wins at start-up

    def test_mpd_resumes_after_spotify_session_ends(self):
        e = self.env
        self.switch('mpd', 'spotify', MPD_PAUSE)
        e.set(mpd='paused', spotify='paused')
        e.tick()
        self.assertEqual(e.commands(), [])                                   # Spotify only paused: wait
        e.set(mpd='paused', spotify='idle')
        e.tick()
        self.assertEqual(e.commands(), [MPD_PLAY])
        self.assertEqual(e.flag_names(), [])

    def test_mpd_resumes_after_lms_stops(self):
        e = self.env
        self.switch('mpd', 'lms', MPD_PAUSE)
        e.set(mpd='paused', lms='stopped')
        e.tick()
        self.assertEqual(e.commands(), [MPD_PLAY])

    def test_mpd_resumes_when_lms_goes_offline(self):
        e = self.env
        self.switch('mpd', 'lms', MPD_PAUSE)
        e.set(mpd='paused', lms=None)
        (e.fix / 'squeezelite-up').write_text('')
        e.tick()
        self.assertEqual(e.commands(), [MPD_PLAY])

    # MPD without its music library: "playing" at 0:00, skipping from track to track.
    def test_stalled_mpd_does_not_pause_lms(self):
        e = self.env
        e.set(lms='local-album')
        e.tick()
        for mpd in ('stalled', 'paused', 'stalled'):
            e.set(mpd=mpd, lms='local-album')
            playing = e.tick()
            self.assertFalse(playing['mpd'])
            self.assertEqual(e.commands(), [])
        e.set(mpd='playing', lms='local-album')       # the disk is there after all: MPD wins
        e.tick()
        self.assertEqual(e.commands(), [LMS_PAUSE])

    def test_stalled_mpd_is_stopped_when_lms_starts(self):
        e = self.env
        e.set(mpd='stalled')
        e.tick()
        self.assertEqual(e.commands(), [])
        e.set(mpd='stalled', lms='local-album')
        e.tick()
        self.assertEqual(e.commands(), ['mpc -q stop'])
        self.assertEqual(e.flag_names(), [])          # nothing to resume later

    def test_mpd_track_change_is_not_a_stall(self):
        e = self.env
        e.set(mpd='playing')
        e.tick()
        e.set(mpd='stalled')
        self.assertTrue(e.tick()['mpd'])
        e.set(mpd='playing')
        e.tick()
        self.assertFalse(any('started' in l for l in e.logs), e.logs)
        e.mod.MPD_STALL_SECS = -1                     # 0:00 for too long: the disk went away
        e.set(mpd='stalled')
        self.assertFalse(e.tick()['mpd'])

    def test_unreadable_file_is_not_a_device_error(self):
        err = self.env.mod.is_device_error
        self.assertFalse(err('Failed to decode "/m/a.flac"; Failed to open "/m/a.flac": No such device'))
        self.assertTrue(err('Failed to open "DAC" (alsa); snd_pcm_open() failed: Device or resource busy'))

    def test_manual_restart_drops_flag(self):
        e = self.env
        self.switch('mpd', 'spotify', MPD_PAUSE)
        e.set(mpd='paused', spotify='playing')
        e.tick()
        e.set(mpd='playing', spotify='playing')       # user starts MPD again while Spotify plays
        e.tick()
        self.assertEqual(e.commands(), [SP_PAUSE])
        self.assertEqual(e.flag_names(), [])

    def test_no_resume_while_something_else_plays(self):
        e = self.env
        self.switch('mpd', 'spotify', MPD_PAUSE)
        e.set(mpd='paused', spotify='playing', lms='local-album')       # LMS starts -> Spotify paused
        e.tick()
        self.assertEqual(e.commands(), [SP_PAUSE])
        e.set(mpd='paused', spotify='idle', lms='local-album')          # Spotify ends, LMS still plays
        e.tick()
        self.assertEqual(e.commands(), [])
        self.assertEqual(e.flag_names(), [])

    def test_lms_auto_resume_option(self):
        e = self.env
        e.write_conf(auto_resume=True)
        self.switch('lms', 'mpd', LMS_PAUSE)
        self.assertEqual(e.flag_names(), ['lms-paused-by-mpd'])
        e.set(mpd='stopped', lms='paused')
        e.tick()
        self.assertEqual(e.commands(), [LMS_RESUME])

    def test_preempt_stop_mode(self):
        e = self.env
        e.arb.preempt_action = 'stop'
        e.set(lms='local-album')
        e.tick()
        e.set(lms='local-album', mpd='playing')
        e.tick()
        self.assertEqual(e.commands(), ['lms ' + json.dumps([MAC, ['stop']])])

    def test_lms_offline_with_audio_open_only_logs(self):
        e = self.env
        e.set(mpd='playing', lms=None)
        (e.fix / 'squeezelite-up').write_text('')
        (e.fix / 'squeezelite-pcm-open').write_text('')
        e.tick()
        self.assertEqual(e.commands(), [])
        self.assertTrue(any('unreachable' in l for l in e.logs), e.logs)
        st = e.state('lms.json')
        self.assertEqual(st['state'], 'stop')
        self.assertIn('not reachable', st['error'])
        e.tick()
        self.assertFalse(any('unreachable' in l for l in e.logs), 'logged only once')

    def test_squeezelite_off(self):
        e = self.env
        e.set(mpd='playing')
        e.tick()
        self.assertEqual(e.state('lms.json')['error'], 'squeezelite is not running')

    def test_lms_state_file(self):
        e = self.env
        e.set(lms='local-album')
        e.tick()
        st = e.state('lms.json')
        self.assertEqual((st['source'], st['state'], st['title'], st['artist'], st['album']),
                         ('LMS', 'play', 'Teardrop', 'Massive Attack', 'Mezzanine'))
        self.assertAlmostEqual(st['position'], 63.418)
        self.assertEqual(st['duration'], 330.77)
        self.assertEqual(st['player_id'], MAC)
        self.assertTrue(st['connected'])
        self.assertEqual(st['tracks'], 11)
        for key in ('updated', 'track_id', 'art_urls', 'server'):
            self.assertIn(key, st)

    def test_disconnected_player(self):
        e = self.env
        e.set(lms='disconnected')
        playing = e.tick()
        self.assertFalse(playing['lms'])
        st = e.state('lms.json')
        self.assertEqual(st['state'], 'stop')
        self.assertFalse(st['connected'])

    def test_spotify_state_file_unchanged_schema(self):
        e = self.env
        e.set(spotify='playing')
        e.tick()
        st = e.state('spotify.json')
        self.assertEqual((st['source'], st['state'], st['title'], st['artist'], st['album']),
                         ('Spotify', 'play', 'Song A', 'Artist A', 'Album A'))
        self.assertEqual(st['track_id'], 'spotify:track:4uLU6hMCjMI75M1A2tKUQC')
        self.assertEqual(st['art_urls'], ['https://i.scdn.co/image/ab67616d0000b273aaaa'])

    def test_cli_once(self):
        e = self.env
        e.set(mpd='playing', lms='radio')
        r = subprocess.run([sys.executable, str(ROOT / 'bin' / 'streamer-source-event'), '--once'],
                           capture_output=True, text=True, env=os.environ.copy(), timeout=20)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = r.stdout.strip().splitlines()
        self.assertIn('dry-run: mpc -q pause', lines)          # both new: LMS is before MPD
        summary = json.loads(lines[-1])
        self.assertEqual(summary['flags'], ['mpd-paused-by-lms'])
        self.assertEqual(e.state('lms.json')['title'], 'Says')


class BootResumeTest(unittest.TestCase):
    """Resume after power loss: LAST_PLAYING is kept and replayed at start-up."""

    def make(self, last):
        self.env = Env(last_playing=last)
        self.addCleanup(self.env.close)
        return self.env

    def last(self, e):
        return json.loads((e.tmp / 'last-playing.json').read_text())['source']

    def test_records_the_playing_source(self):
        e = self.make(None)
        e.set(mpd='playing')
        e.tick()
        self.assertEqual(self.last(e), 'mpd')
        e.set(mpd='paused', lms='local-album')       # LMS started: it is the one playing now
        e.tick()
        self.assertEqual(self.last(e), 'lms')

    def test_nothing_recorded_only_after_idle_delay(self):
        e = self.make(None)
        e.set(lms='local-album')
        e.tick()
        e.set(lms='stopped')
        e.tick()                                       # a clean shutdown looks like this
        self.assertEqual(self.last(e), 'lms')
        e.arb.idle_since -= e.mod.IDLE_RECORD_SECS
        e.tick()
        self.assertEqual(self.last(e), '')

    def test_resumes_mpd(self):
        e = self.make('mpd')
        e.set(mpd='paused')                            # restore_paused: MPD waits at its position
        e.tick()
        self.assertEqual(e.commands(), [MPD_PLAY])
        e.set(mpd='playing')
        e.tick()
        self.assertEqual(e.commands(), [])
        self.assertEqual(e.arb.boot_resume, '')

    def test_waits_for_lms_player(self):
        e = self.make('lms')
        e.set(lms='disconnected')
        e.tick()
        self.assertEqual(e.commands(), [])             # not connected yet: keep waiting
        self.assertEqual(self.last(e), 'lms')          # and keep the record meanwhile
        e.set(lms='stopped')
        e.tick()
        self.assertEqual(e.commands(), ['lms ' + json.dumps([MAC, ['play']])])

    def test_lms_paused_is_unpaused(self):
        e = self.make('lms')
        e.set(lms='paused')
        e.tick()
        self.assertEqual(e.commands(), [LMS_RESUME])

    def test_not_when_something_already_plays(self):
        e = self.make('lms')
        e.set(mpd='playing')
        e.tick()
        self.assertEqual(e.commands(), [])
        self.assertEqual(e.arb.boot_resume, '')
        self.assertEqual(self.last(e), 'mpd')

    def test_nothing_recorded_no_resume(self):
        e = self.make('')
        e.set(mpd='paused')
        e.tick()
        self.assertEqual(e.commands(), [])

    def test_gives_up(self):
        e = self.make('spotify')
        e.set(spotify=None)                            # Soloist never logs in
        e.arb.boot_deadline = 0
        e.tick()
        self.assertEqual(e.commands(), [])
        self.assertEqual(e.arb.boot_resume, '')

    def test_switched_off(self):
        os.environ['STREAMER_RESUME_ON_BOOT'] = '0'
        self.addCleanup(os.environ.pop, 'STREAMER_RESUME_ON_BOOT')
        e = self.make('mpd')
        e.set(mpd='paused')
        e.tick()
        self.assertEqual(e.commands(), [])

    def test_flags_from_before_boot_are_dropped(self):
        # Power lost while MPD had paused LMS (auto-resume on): after boot MPD looks
        # "ended" at first, which must not resume LMS over the start-up resume of MPD.
        e = Env(auto_resume=True, last_playing='mpd')
        self.addCleanup(e.close)
        old = e.flags / 'lms-paused-by-mpd'
        old.write_text('')
        os.utime(old, (1, 1))                          # long before this boot
        new = e.flags / 'mpd-paused-by-spotify'
        new.write_text('')                             # this boot: kept
        e.arb = e.mod.Arbiter(e.mod.make_sources())
        self.assertEqual(e.flag_names(), ['mpd-paused-by-spotify'])
        new.unlink()
        e.set(mpd='paused', lms='paused')
        e.tick()
        self.assertEqual(e.commands(), [MPD_PLAY])

    def test_mpd_state_file_flushed_when_rewritten(self):
        e = self.make(None)
        synced = []
        e.mod.fsync_path = synced.append
        st = e.tmp / 'mpd-state'
        e.set(mpd='playing')
        e.tick()
        self.assertEqual(synced, [])                   # no state file yet
        st.write_text('state: play\n')
        e.tick()
        self.assertEqual(synced, [str(st)])
        e.tick()
        self.assertEqual(len(synced), 1)               # unchanged: no flush
        st.write_text('state: pause\n')
        os.utime(st, ns=(1, 2))
        e.tick()
        self.assertEqual(len(synced), 1)               # rate limit
        e.arb.mpd_state_next = 0
        e.tick()
        self.assertEqual(len(synced), 2)

    def test_mpd_conf_restores_paused(self):
        conf = (ROOT / 'mpd' / 'mpd.conf').read_text()
        self.assertRegex(conf, r'(?m)^restore_paused\s+"yes"')
        self.assertRegex(conf, r'(?m)^state_file_interval\s+"\d+"')


class LmsFieldsTest(unittest.TestCase):
    BASE = 'http://lms.invalid:9000'

    @classmethod
    def setUpClass(cls):
        cls.env = Env()
        cls.mod = cls.env.mod

    @classmethod
    def tearDownClass(cls):
        cls.env.close()

    def fields(self, name):
        doc = json.loads((FIX / 'lms' / f'status-{name}.json').read_text())
        return self.mod.lms_fields(doc['result'], self.BASE)

    def test_local_album(self):
        f = self.fields('local-album')
        self.assertEqual(f['art_urls'], [self.BASE + '/music/8f2e1c7a/cover_300x300.jpg'])
        self.assertEqual(f['track_id'], '18423')
        self.assertFalse(f['remote'])

    def test_radio(self):
        f = self.fields('radio')
        self.assertEqual((f['artist'], f['title'], f['album']), ('Nils Frahm', 'Says', 'Radio Swiss Classic'))
        self.assertEqual(f['art_urls'][0], self.BASE + '/imageproxy/http%3A%2F%2Fcdn-profiles.tunein.com'
                                                       '%2Fs24896%2Fimages%2Flogoq.png/image.png')
        self.assertEqual(f['art_urls'][-1], self.BASE + '/music/-140738762/cover_300x300.jpg')
        self.assertEqual(f['track_id'], 'radio:Radio Swiss Classic|Says')
        self.assertEqual(f['duration'], 0)

    def test_radio_without_metadata(self):
        f = self.fields('radio-nometa')
        self.assertEqual((f['artist'], f['title']), ('', 'Radio Swiss Classic'))
        self.assertEqual(f['art_urls'][0], self.BASE + '/html/images/radio.png')
        self.assertNotEqual(f['track_id'], self.fields('radio')['track_id'],
                            'cover cache key must change with the stream title')

    def test_streaming_plugin(self):
        f = self.fields('qobuz')
        self.assertEqual((f['artist'], f['title'], f['album']),
                         ('Antony and the Johnsons', "Hope There's Someone", 'I Am a Bird Now'))
        self.assertTrue(f['art_urls'][0].startswith('https://static.qobuz.com/'))
        self.assertEqual(f['duration'], 259)
        self.assertEqual(f['track_id'], '-96524184')

    def test_split_stream_title(self):
        s = self.mod.split_stream_title
        self.assertEqual(s('A - B - C'), ('A', 'B - C'))
        self.assertEqual(s('Just a station'), ('', 'Just a station'))
        self.assertEqual(s(' - B'), ('', '- B'))

    def test_discovery_reply(self):
        self.assertEqual(self.mod.parse_discovery(b'ENAME\x05MyLMSJSON\x049000'), 9000)
        self.assertIsNone(self.mod.parse_discovery(b'xJSON\x049000'))

    def test_absolute_url(self):
        a = self.mod.absolute_url
        self.assertEqual(a('https://x/y.jpg', self.BASE), 'https://x/y.jpg')
        self.assertEqual(a('/imageproxy/z', self.BASE), self.BASE + '/imageproxy/z')
        self.assertEqual(a('html/images/radio.png', ''), '')

    def test_config_host_port(self):
        p = self.env.tmp / 'conf2'
        p.write_text('SB_SERVER_IP="lms.invalid:3483"\nLMS_HTTP_PORT="9002"\nSL_MAC="bad"\n')
        c = self.mod.lms_config(str(p))
        self.assertEqual((c['server'], c['http_port']), ('lms.invalid', 9002))
        self.assertRegex(c['mac'], r'^02(:[0-9a-f]{2}){5}$')


def display_namespace(tmp):
    """The display's snapshot functions, taken from the deploy script's embedded app."""
    text = (ROOT / 'deploy' / 'deploy_music_display.sh').read_text()
    app = re.search(r"cat > \"\$APP\" <<'PYAPP'\n(.*?)\nPYAPP\n", text, re.S).group(1)
    compile(app, 'music_display.py', 'exec')                       # whole app: syntax check
    tree = ast.parse(app)
    want = {'STATE_FILE_SOURCES', 'STATE_RANK', 'read_state_file', 'read_spotify_state', 'file_snapshots',
            'best_file_snapshot', 'select_snapshot', 'idle_snapshot',
            'SPOTIFY_FORMAT', 'khz', 'format_label', 'audio_output', 'output_suffix', 'changed_rows'}
    keep = []
    for node in tree.body:
        names = {node.name} if isinstance(node, (ast.FunctionDef, ast.ClassDef)) else \
            {t.id for t in getattr(node, 'targets', []) if isinstance(t, ast.Name)}
        if names & want:
            keep.append(node)
    ns = {'json': json, 'time': time, 'Path': Path, 'STATE_PATH': tmp / 'spotify.json',
          'LMS_STATE_PATH': tmp / 'lms.json', 'mpd_snapshot': lambda cfg: ns['_mpd'],
          'AUDIO_MARKER': tmp / 'no-marker'}
    exec(compile(ast.Module(body=keep, type_ignores=[]), 'display', 'exec'), ns)
    return ns


class DisplayTest(unittest.TestCase):
    def test_changed_rows(self):
        cr, stride = self.ns['changed_rows'], 960
        old = bytes(stride * 320)
        self.assertEqual(cr(None, old, stride), (0, 319))               # first frame: everything
        self.assertEqual(cr(old[:-stride], old, stride), (0, 319))      # size change: everything
        self.assertIsNone(cr(old, bytes(old), stride))                  # identical: nothing
        new = bytearray(old)
        new[20 * stride + 5] = 1                                        # progress bar rows (after 180 rotation)
        new[44 * stride + stride - 1] = 1                               # last byte of a row
        self.assertEqual(cr(old, new, stride), (20, 44))
        new = bytearray(old)
        new[0] = new[-1] = 7
        self.assertEqual(cr(old, new, stride), (0, 319))

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='disp-'))
        self.ns = display_namespace(self.tmp)
        self.cfg = {'source': 'auto', 'spotify_state': str(self.tmp / 'spotify.json'),
                    'lms_state': str(self.tmp / 'lms.json')}
        self.ns['_mpd'] = None

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, name, state, age=0, **kw):
        d = {'source': 'LMS' if name == 'lms' else 'Spotify', 'state': state, 'updated': time.time() - age,
             'title': name + '-title', 'track_id': name + '-id', 'position': 1.0, 'duration': 100}
        d.update(kw)
        (self.tmp / f'{name}.json').write_text(json.dumps(d))

    def pick(self):
        return self.ns['select_snapshot'](self.cfg)

    def test_lms_playing_beats_paused_spotify(self):
        self.put('spotify', 'pause')
        self.put('lms', 'play', age=10)
        s = self.pick()
        self.assertEqual(s['source'], 'LMS')
        self.assertEqual(s['track_key'], 'lms:lms-id')

    def test_tie_newest_wins(self):
        self.put('spotify', 'pause', age=20)
        self.put('lms', 'pause', age=5)
        self.assertEqual(self.pick()['source'], 'LMS')
        self.put('spotify', 'pause', age=1)
        self.assertEqual(self.pick()['source'], 'Spotify')

    def test_mpd_play_beats_paused_lms(self):
        self.ns['_mpd'] = {'source': 'MPD', 'state': 'play', 'track_key': 'mpd:x'}
        self.put('lms', 'pause')
        self.assertEqual(self.pick()['source'], 'MPD')

    def test_spotify_track_key_unchanged(self):
        self.put('spotify', 'play')
        self.assertEqual(self.pick()['track_key'], 'spotify:spotify-id')

    def test_format_labels(self):
        self.put('spotify', 'play')
        self.assertEqual(self.pick()['format'], '44.1/16')
        (self.tmp / 'spotify.json').unlink()
        self.put('lms', 'play', audio='96000:24:2', codec='flc')
        self.assertEqual(self.pick()['format'], 'FLAC 96/24')

    def test_forced_source_and_stale_file(self):
        self.put('spotify', 'play')
        self.put('lms', 'pause', age=7 * 3600)                  # stale: ignored
        self.cfg['source'] = 'lms'
        self.assertEqual(self.pick()['track_key'], 'idle')
        self.cfg['source'] = 'spotify'
        self.assertEqual(self.pick()['source'], 'Spotify')

    def test_toggle_handles_lms(self):
        text = (ROOT / 'deploy' / 'deploy_music_display.sh').read_text()
        self.assertIn("elif source == 'lms':", text)
        self.assertIn('"lms_state": "/var/lib/music-display/lms.json"', text)


class IrTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='ir-'))
        self.ir = load_module('streamer_ir', ROOT / 'bin' / 'streamer-ir')

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def put(self, name, state, updated):
        p = self.tmp / f'{name}.json'
        p.write_text(json.dumps({'state': state, 'updated': updated}))
        return str(p)

    def test_active_source(self):
        now = time.time()
        sp = self.put('spotify', 'pause', now - 5)
        lm = self.put('lms', 'play', now - 30)
        self.assertEqual(self.ir.active_source(sp, lm), 'lms')
        sp = self.put('spotify', 'play', now)
        self.assertEqual(self.ir.active_source(sp, lm), 'spotify')
        sp = self.put('spotify', 'stop', now)
        lm = self.put('lms', 'stop', now)
        self.assertEqual(self.ir.active_source(sp, lm), 'mpd')

    def test_lms_commands(self):
        c = self.ir.lms_command
        self.assertEqual(c('play_pause', state={'state': 'play'}), ['pause', '1'])
        self.assertEqual(c('play_pause', state={'state': 'pause'}), ['pause', '0'])
        self.assertEqual(c('play_pause', state={'state': 'stop'}), ['play'])
        self.assertEqual(c('next'), ['playlist', 'index', '+1'])
        self.assertEqual(c('prev_artist'), ['playlist', 'index', '-1'])
        self.assertEqual(c('vol_up', 5), ['mixer', 'volume', '+5'])
        self.assertEqual(c('vol_down', 3), ['mixer', 'volume', '-3'])
        self.assertEqual(c('mute'), ['mixer', 'muting', 'toggle'])
        self.assertIsNone(c('menu'))

    def test_source_starts_stopped_lms_with_old_state_file(self):
        lm = self.tmp / 'lms.json'
        lm.write_text(json.dumps({'state': 'stop', 'connected': True, 'tracks': 60,
                                  'server': 'lms.invalid:9000', 'player_id': 'aa:bb'}))
        old = time.time() - 3600
        os.utime(lm, (old, old))
        self.ir.LMS_STATE = str(lm)
        self.ir.SPOTIFY_STATE = str(self.tmp / 'missing.json')
        ran, rpc = [], []
        self.ir.run = lambda args: ran.append(args) or subprocess.CompletedProcess(args, 2)
        self.ir.lms_rpc = lambda cmd, state=None: rpc.append((cmd, state['player_id'])) or {}
        self.ir.do_action('source', {'volume_step': 5})
        self.assertEqual(rpc, [(['play'], 'aa:bb')])          # Spotify failed, LMS started
        self.assertIn(['mpc', '-q', 'pause'], ran)            # and MPD was paused
        self.assertEqual(self.ir.active_source(), 'mpd')      # old file still does not count as active

    def test_room_eq_key_works_for_every_source(self):
        ran = []
        self.ir.run = lambda args: ran.append(args)
        self.ir.active_source = lambda *a: 'lms'
        self.ir.do_action('room_eq', {'volume_step': 5})
        self.assertEqual(ran, [[self.ir.STREAMER_CONFIG, 'room-eq', 'toggle']])

    def test_headphones_key(self):
        ran = []
        self.ir.run = lambda args: ran.append(args)
        self.ir.active_source = lambda *a: 'mpd'
        self.ir.do_action('headphones', {'volume_step': 5})
        self.assertEqual(ran, [[self.ir.STREAMER_CONFIG, 'bt-toggle']])


class ConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix='cfg-'))
        self.conf = self.tmp / 'squeezelite'
        shutil.copy(ROOT / 'default' / 'squeezelite', self.conf)
        self.mid = self.tmp / 'machine-id'
        self.mid.write_text('0123456789abcdef0123456789abcdef\n')
        self.env = {**os.environ, 'STREAMER_SQUEEZELITE_CONF': str(self.conf),
                    'STREAMER_MACHINE_ID_FILE': str(self.mid), 'STREAMER_LMS_STATE': str(self.tmp / 'lms.json'),
                    'STREAMER_CONFIG_STATE': str(self.tmp / 'state'),
                    'STREAMER_PLAYER_ENV': str(self.tmp / 'streamer-player'),
                    'STREAMER_SOLOIST_ENV': str(self.tmp / 'streamer-soloist'),
                    'STREAMER_SOLOIST_UNIT': str(self.tmp / 'soloist.service')}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def cli(self, *args, dry=True):
        env = {**self.env, 'STREAMER_CONFIG_DRYRUN': '1' if dry else '0'}
        return subprocess.run([sys.executable, str(ROOT / 'bin' / 'streamer-config'), *args],
                              capture_output=True, text=True, env=env, timeout=30)

    def module(self):
        # Real file writes into the temp dir, but no command ever runs (sh is replaced).
        os.environ.update({**self.env, 'STREAMER_CONFIG_DRYRUN': '0'})
        m = load_module('streamer_config', ROOT / 'bin' / 'streamer-config')
        self.ran = []
        m.sh = lambda args, **kw: (self.ran.append(args) or (0, 'inactive'))
        return m

    def test_template_defaults(self):
        r = self.cli('lms-state')
        self.assertEqual(r.returncode, 0, r.stderr)
        st = json.loads(r.stdout)
        self.assertEqual(st['name'], 'BPi-M2U-Streamer')
        self.assertEqual(st['server'], '')
        self.assertEqual(st['idle_close'], '5')
        self.assertFalse(st['auto_resume'])

    def test_mac_matches_wrapper_and_watcher(self):
        r = self.cli('lms-init', dry=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        mac = r.stdout.strip()
        self.assertIn(f'SL_MAC="{mac}"', self.conf.read_text())
        self.assertEqual(self.cli('lms-init', dry=False).stdout.strip(), mac)     # stored once, stable
        # wrapper derives the same MAC when the file has none
        conf2 = self.tmp / 'empty'
        conf2.write_text('')
        w = subprocess.run(['bash', str(ROOT / 'bin' / 'streamer-squeezelite')], capture_output=True, text=True,
                           env={**self.env, 'STREAMER_SQUEEZELITE_CONF': str(conf2),
                                'STREAMER_SQUEEZELITE_DRYRUN': '1'})
        self.assertIn(f'-m {mac}', w.stdout)
        os.environ['STREAMER_MACHINE_ID_FILE'] = str(self.mid)
        ev = load_module('sev_mac', ROOT / 'bin' / 'streamer-source-event')
        self.assertEqual(ev.derived_mac(str(self.mid)), mac)

    def test_lms_set_writes_file(self):
        m = self.module()
        msg = m.lms_set({'server': 'lms.invalid:9002', 'idle_close': '10',
                         'buffer': '2048:3400', 'auto_resume': True})
        self.assertIn('saved', msg)
        self.assertEqual(self.ran, [['systemctl', 'try-restart', 'squeezelite']])
        env = m.lms_defaults()
        self.assertEqual((env['SB_SERVER_IP'], env['LMS_HTTP_PORT'], env['SL_IDLE_CLOSE'],
                          env['SL_BUFFER'], env['LMS_AUTO_RESUME']),
                         ('lms.invalid', '9002', '10', '2048:3400', '1'))
        self.assertRegex(env['SL_MAC'], r'^02(:[0-9a-f]{2}){5}$')
        self.assertIn('# The player name shown in LMS', self.conf.read_text())              # comments kept
        self.assertEqual(m.lms_state()['server'], 'lms.invalid:9002')
        m.lms_set({'server': 'auto'})
        self.assertEqual(m.lms_defaults()['SB_SERVER_IP'], '')
        w = subprocess.run(['bash', str(ROOT / 'bin' / 'streamer-squeezelite')], capture_output=True, text=True,
                           env={**self.env, 'STREAMER_SQUEEZELITE_DRYRUN': '1'})
        self.assertNotIn(' -s ', w.stdout)
        self.assertIn('-n BPi-M2U-Streamer', w.stdout)
        self.assertIn('-C 10', w.stdout)

    def test_wrapper_resamples_to_dmix_rate_in_shared_mode(self):
        audio = self.tmp / 'streamer-audio'
        marker = self.tmp / 'marker'

        def wrapper():
            env = {**self.env, 'STREAMER_SQUEEZELITE_DRYRUN': '1', 'STREAMER_AUDIO_DEFAULTS': str(audio),
                   'STREAMER_AUDIO_MARKER': str(marker)}
            return subprocess.run(['bash', str(ROOT / 'bin' / 'streamer-squeezelite')], capture_output=True,
                                  text=True, env=env).stdout
        audio.write_text('AUDIO_MODE=shared\nAUDIO_RATE=96000\n')
        self.assertIn('-r 96000 -R vX', wrapper())                         # no marker yet: AUDIO_RATE
        marker.write_text('CARD=onboard\nMODE=shared\nRATE=48000\nFORMAT=S32_LE\n')
        self.assertIn('-r 48000 -R vX', wrapper())                         # clamped rate from the marker wins
        audio.write_text('AUDIO_MODE=exclusive\n')
        out = wrapper()
        self.assertNotIn(' -R ', out)                                       # bit-perfect: never resample
        self.assertIn('-o streamer_hw', out)
        audio.write_text('AUDIO_MODE=shared\n')
        with open(self.conf, 'a') as f:
            f.write('SL_RESAMPLE=""\n')
        self.assertNotIn(' -R ', wrapper())                                 # switched off by hand

    def test_alsa_rate_converter_is_cheap_enough_for_the_r40(self):
        # samplerate_best underruns on the R40 (70-90 % CPU for one stream, measured 2026-11-30).
        sh = (ROOT / 'bin' / 'streamer-audio-default.sh').read_text()
        self.assertIn('defaults.pcm.rate_converter "speexrate_medium"', sh)

    def test_lms_set_rejects_bad_input(self):
        m = self.module()
        for bad in ({'server': 'http://x'}, {'server': 'x:99999'}, {'idle_close': 'x'}, {'buffer': '12'}):
            with self.assertRaises(m.UserError, msg=str(bad)):
                m.lms_set(bad)

    def test_player_name_shared_by_soloist_and_squeezelite(self):
        m = self.module()
        player = self.tmp / 'streamer-player'
        # Before the shared file exists, the old Soloist name is taken over once.
        (self.tmp / 'streamer-soloist').write_text('SOLOIST_NAME=OldName\n')
        self.assertEqual(m.player_name(), 'OldName')
        self.assertIn('created: OldName', m.player_init())
        self.assertIn('PLAYER_NAME="OldName"', player.read_text())
        msg = m.player_set_name('Kitchen_2')
        self.assertIn('Kitchen_2', msg)
        self.assertEqual(self.ran, [['systemctl', 'try-restart', 'soloist', 'squeezelite']])
        self.assertEqual((m.player_name(), m.spotify_state()['name'], m.lms_state()['name']), ('Kitchen_2',) * 3)
        for bad in ('a;rm -rf', '', 'x"y', 'with space', 'x' * 41):
            with self.assertRaises(m.UserError, msg=bad):
                m.player_set_name(bad)
        w = subprocess.run(['bash', str(ROOT / 'bin' / 'streamer-squeezelite')], capture_output=True, text=True,
                           env={**self.env, 'STREAMER_SQUEEZELITE_DRYRUN': '1'})
        self.assertIn('-n Kitchen_2', w.stdout)
        os.environ['STREAMER_PLAYER_ENV'] = str(player)
        self.addCleanup(os.environ.pop, 'STREAMER_PLAYER_ENV', None)
        ev = load_module('sev_name', ROOT / 'bin' / 'streamer-source-event')
        self.assertEqual(ev.lms_config(str(self.conf))['name'], 'Kitchen_2')
        unit = (ROOT / 'systemd' / 'soloist.service').read_text()
        self.assertIn('EnvironmentFile=-/etc/default/streamer-player', unit)
        self.assertIn('-n ${PLAYER_NAME}', unit)

    def test_player_name_from_installed_unit(self):
        # No name file yet: the name in the soloist unit still installed from an older
        # version survives the update; with no unit at all the default applies.
        m = self.module()
        self.assertEqual(m.player_name(), 'BPi-M2U-Streamer')
        unit = self.tmp / 'soloist.service'
        unit.write_text('[Service]\nExecStart=/usr/local/bin/soloist -n HandSet -D /var/lib/soloist\n')
        self.assertEqual(m.player_name(), 'HandSet')
        unit.write_text('[Service]\nEnvironment=SOLOIST_NAME=UnitName\n'
                        'ExecStart=/usr/local/bin/soloist -n ${SOLOIST_NAME} -D /var/lib/soloist\n')
        self.assertEqual(m.player_name(), 'UnitName')
        dropin = self.tmp / 'soloist.service.d'
        dropin.mkdir()
        (dropin / '50-name.conf').write_text('[Service]\nEnvironment=SOLOIST_NAME=DropIn\n')
        self.assertEqual(m.player_name(), 'DropIn')
        self.assertIn('created: DropIn', m.player_init())
        # The name files still win over the unit.
        (self.tmp / 'streamer-player').write_text('PLAYER_NAME="FromFile"\n')
        self.assertEqual(m.player_name(), 'FromFile')

    def test_status_from_state_file(self):
        (self.tmp / 'lms.json').write_text(json.dumps({'updated': time.time(), 'state': 'play', 'title': 'T',
                                                       'artist': 'A', 'connected': True,
                                                       'server': 'lms.invalid:9000', 'error': ''}))
        st = json.loads(self.cli('lms-state').stdout)['status']
        self.assertEqual((st['connected'], st['title'], st['connected_server']), (True, 'T', 'lms.invalid:9000'))

    def test_services_listed(self):
        m = self.module()
        self.assertIn('squeezelite', m.SERVICES)
        self.assertIn('streamer-source-event', m.SERVICES)



class SwitchResumeTest(unittest.TestCase):
    """A DAC switch restarts the players: what played must come back."""

    SP_PLAY = 'soloist ctl -D /var/lib/soloist play'

    def setUp(self):
        self.env = Env()
        self.addCleanup(self.env.close)
        self.bump = 0

    def restart(self, target, prev):
        """streamer-audio-default.sh restarting the players (a new note each time)."""
        e = self.env
        note = e.tmp / 'players-restart'
        note.write_text(f'TARGET={target}\nPREV={prev}\n')
        self.bump += 1
        t = time.time() + self.bump
        os.utime(note, (t, t))

    def last(self):
        return json.loads((self.env.tmp / 'last-playing.json').read_text())['source']

    def test_spotify_resumed_after_dac_switch(self):
        e = self.env
        e.set(spotify='playing')
        e.tick()
        self.restart('2', 'onboard')                     # a DAC came: players restarted
        e.set(spotify='idle')                            # Soloist back, logged in, stopped
        e.tick()
        self.assertEqual(e.commands(), [self.SP_PLAY])
        e.set(spotify='playing')
        e.tick()
        self.assertEqual(e.arb.boot_resume, '')
        self.assertEqual(self.last(), 'spotify')

    def test_waits_while_players_come_back(self):
        e = self.env
        e.set(mpd='playing')
        e.tick()
        self.restart('1', '1')                           # mode change on the same card
        e.set(mpd=None)                                  # MPD not up yet (stopped fixture = up)
        (e.fix / 'mpc-status.txt').unlink()
        e.arb.idle_since = time.monotonic() - 60         # long silence: still kept
        e.tick()
        self.assertEqual(e.commands(), [])
        self.assertEqual(self.last(), 'mpd')
        e.set(mpd='paused')                              # restore_paused
        e.tick()
        self.assertEqual(e.commands(), [MPD_PLAY])

    def test_dac_gone_holds_until_it_returns(self):
        e = self.env
        e.set(spotify='playing')
        e.tick()
        self.restart('onboard', '2')                     # DAC switched off
        e.set(spotify='idle')
        e.tick()
        self.assertEqual(e.commands(), [])               # no music into the onboard codec
        self.assertEqual(e.arb.held, 'spotify')
        e.arb.idle_since = time.monotonic() - 60
        e.tick()
        self.assertEqual(self.last(), 'spotify')         # kept while waiting
        self.restart('2', 'onboard')                     # DAC back
        e.tick()
        self.assertEqual(e.commands(), [self.SP_PLAY])
        self.assertEqual(e.arb.held, '')

    def test_hold_ends_when_something_is_started(self):
        e = self.env
        e.set(spotify='playing')
        e.tick()
        self.restart('onboard', '2')
        e.set(spotify='idle')
        e.tick()
        e.set(spotify='idle', mpd='playing')             # the user plays MPD meanwhile
        e.tick()
        self.assertEqual(e.arb.held, '')
        self.assertEqual(self.last(), 'mpd')

    def test_held_lms_stays_paused_when_its_server_resumes_it(self):
        e = self.env
        e.set(lms='local-album')
        e.tick()
        self.restart('onboard', '1')                     # DAC switched off
        e.set(lms='disconnected')                        # squeezelite restarting
        e.tick()
        self.assertEqual(e.commands(), [LMS_PAUSE])      # paused on the server at once
        self.assertEqual(e.arb.held, 'lms')
        e.set(lms='local-album')                         # LMS plays on after the reconnect
        e.tick()
        self.assertEqual(e.commands(), [LMS_PAUSE])      # not the user: paused again
        self.assertEqual(e.arb.held, 'lms')
        e.set(lms='paused')
        e.arb.idle_since = time.monotonic() - 60
        e.tick()
        self.assertEqual(e.commands(), [])
        self.assertEqual(self.last(), 'lms')             # still recorded
        self.restart('1', 'onboard')                     # DAC back
        e.tick()
        self.assertEqual(e.commands(), [LMS_RESUME])
        self.assertEqual(e.arb.held, '')

    def test_held_lms_started_later_ends_the_wait(self):
        e = self.env
        e.set(lms='local-album')
        e.tick()
        self.restart('onboard', '1')
        e.set(lms='paused')
        e.tick()
        e.arb.held_since -= e.mod.SERVER_RESUME_SECS + 1   # long after the switch: the user
        e.set(lms='local-album')
        e.tick()
        self.assertEqual(e.commands(), [])
        self.assertEqual(e.arb.held, '')

    def test_held_mpd_gets_no_pause(self):
        e = self.env
        e.set(mpd='playing')
        e.tick()
        self.restart('onboard', '1')
        e.set(mpd='paused')
        e.tick()
        self.assertEqual(e.commands(), [])               # MPD does not resume by itself
        self.assertEqual(e.arb.held, 'mpd')

    def test_hold_gives_up(self):
        e = self.env
        e.set(spotify='playing')
        e.tick()
        self.restart('onboard', '2')
        e.set(spotify='idle')
        e.tick()
        e.arb.held_until = 0
        e.tick()
        self.assertEqual(e.arb.held, '')
        self.restart('2', 'onboard')                     # DAC back much later: silence
        e.arb.idle_since = time.monotonic() - 60
        e.tick()
        self.assertEqual(e.commands(), [])

    def test_nothing_playing_nothing_resumed(self):
        e = self.env
        e.set(mpd='paused')
        e.tick()
        self.restart('2', 'onboard')
        e.tick()
        self.assertEqual(e.commands(), [])

    def test_note_from_before_the_watcher_is_ignored(self):
        e = self.env
        self.restart('2', 'onboard')
        e.arb = e.mod.Arbiter(e.mod.make_sources())     # watcher (re)started after the note
        (e.tmp / 'last-playing.json').write_text(json.dumps({'source': 'mpd'}))
        e.set(mpd='paused')
        e.tick()
        self.assertEqual(e.commands(), [])

    def test_pause_flag_waits_for_the_resume(self):
        # MPD was paused by Spotify (auto-resume flag). The restart ends Spotify's
        # session: Spotify must come back, MPD must stay paused.
        e = self.env
        e.set(mpd='playing')
        e.tick()
        e.set(mpd='playing', spotify='playing')
        e.tick()
        e.set(mpd='paused', spotify='playing')
        e.tick()
        self.assertIn('mpd-paused-by-spotify', e.flag_names())
        self.restart('2', 'onboard')
        e.set(mpd='paused', spotify='idle')
        e.tick()
        self.assertEqual(e.commands(), [self.SP_PLAY])

    def test_switched_off(self):
        e = self.env
        e.mod.RESUME_AFTER_SWITCH = False
        e.set(spotify='playing')
        e.tick()
        self.restart('2', 'onboard')
        e.set(spotify='idle')
        e.tick()
        self.assertEqual(e.commands(), [])


if __name__ == '__main__':
    unittest.main()
