#!/usr/bin/env python3
"""Unit tests for the hi-res parts that are Python: the exclusive-mode hand-over
in streamer-source-event and the display's format label. MPD, Soloist,
PulseAudio and the sound card are replaced by fakes; nothing touches the system.

Run: python3 -B tests/test_hires_python.py
"""
import ast
import importlib.machinery
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load_display_functions():
    """The display app lives in a heredoc of deploy_music_display.sh and needs
    PIL; pull out just the pure helper functions."""
    text = (ROOT / 'deploy' / 'deploy_music_display.sh').read_text()
    app = text.split("<<'PYAPP'\n", 1)[1].split('\nPYAPP\n', 1)[0]
    tree = ast.parse(app)
    want = {'khz', 'format_label', 'audio_output', 'output_suffix'}
    body = [n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name in want]
    ns = {'Path': Path}
    exec(compile(ast.Module(body=body, type_ignores=[]), 'display', 'exec'), ns)
    return ns


sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_sources import Env, MAC  # noqa: E402  (DRYRUN arbiter on fixtures)

SP_PAUSE = 'soloist ctl -D /var/lib/soloist pause'


class FakeMpd:
    """MPD protocol replies for the exclusive-mode code paths of streamer-source-event."""

    def __init__(self):
        self.st = {'state': 'play', 'song': '3', 'elapsed': '61.500'}
        self.cmds = []

    def __call__(self, *cmds):
        out = {}
        for c in cmds:
            self.cmds.append(c)
            if c == 'status':
                out.update(self.st)
            elif c == 'stop':
                self.st['state'] = 'stop'
            elif c == 'play' or c.startswith('seek '):
                self.st['state'] = 'play'
            elif c == 'clearerror':
                self.st.pop('error', None)
        return out


class ExclusiveArbiter(unittest.TestCase):
    """Bit-perfect mode in the generic arbiter: stop instead of pause, saved
    position, paused MPD releases the DAC, busy-device hand-over."""

    def setUp(self):
        self.env = Env()
        self.mod = self.env.mod
        self.marker = self.env.tmp / 'marker'
        self.marker.write_text('CARD=1\nHW=1\nMODE=exclusive\nRATE=native\nFORMAT=S32_LE\n')
        self.mod.AUDIO_MARKER = str(self.marker)
        self.mpd = FakeMpd()
        self.mod.mpd_command = self.mpd
        self.busy = 0
        self.mod.device_free = self.device_free
        self.mod.time.sleep = lambda s: None
        self.mpd_obj = self.env.arb.by_name['mpd']

    def tearDown(self):
        self.env.close()

    def device_free(self, hw=None):
        if self.busy > 0:
            self.busy -= 1
            return False
        return True

    def test_mode_from_marker(self):
        self.assertTrue(self.mod.exclusive())
        self.marker.write_text('MODE=shared\nRATE=96000\n')
        self.assertFalse(self.mod.exclusive())
        self.marker.unlink()
        self.assertFalse(self.mod.exclusive())

    def test_spotify_start_stops_mpd_and_remembers_position(self):
        e = self.env
        e.set(mpd='playing'); e.tick()
        e.set(mpd='playing', spotify='playing')
        self.busy = 2                       # MPD takes a moment to close the device
        e.tick()
        self.assertIn('stop', self.mpd.cmds)
        self.assertNotIn('mpc -q pause', e.commands())     # pause would keep the device open
        self.assertEqual(self.mpd_obj.saved_position(), ('3', 61.5))
        self.assertIn('pactl suspend-sink soloist-sink 0', e.commands())
        self.assertEqual(e.flag_names(), ['mpd-paused-by-spotify', 'mpd-resume.json'])

    def test_paused_mpd_is_stopped_but_not_resumed_later(self):
        e = self.env
        e.set(mpd='paused'); e.tick()
        e.set(mpd='paused', spotify='playing'); e.tick()
        self.assertIn('stop', self.mpd.cmds)
        self.assertNotIn('mpd-paused-by-spotify', e.flag_names())

    def test_resume_after_spotify_session_ends(self):
        e = self.env
        e.set(mpd='playing'); e.tick()
        e.set(mpd='playing', spotify='playing'); e.tick()
        self.mpd.cmds.clear()
        e.set(mpd='stopped', spotify='paused'); e.tick()   # paused: Spotify may come back
        self.assertFalse(any(c.startswith('seek') or c == 'play' for c in self.mpd.cmds))
        e.set(mpd='stopped', spotify='idle')
        self.busy = 3                       # PulseAudio suspends after 1 s idle
        e.tick()
        self.assertIn('seek 3 61.500', self.mpd.cmds)
        self.assertEqual(e.flag_names(), [])

    def test_mpd_start_while_spotify_plays_hands_over(self):
        e = self.env
        e.set(spotify='playing'); e.tick()
        (e.fix / 'mpc-status.txt').write_text(
            'Artist B - Song B\n[paused]  #3/12   1:02/4:10 (24%)\n'
            'ERROR: Failed to open "DAC" (alsa); Device or resource busy\n')
        e.tick()
        self.assertIn(SP_PAUSE, e.commands())
        self.assertEqual(self.mpd.cmds[-3:-1], ['clearerror', 'play'])

    def test_persistent_busy_is_cleared_not_looped(self):
        e = self.env
        (e.fix / 'mpc-status.txt').write_text('[paused]  #3/12   1:02/4:10 (24%)\nERROR: Device or resource busy\n')
        orig = self.mpd.__call__

        def stubborn(*cmds):
            out = orig(*cmds)
            if 'status' in cmds:
                out['error'] = 'Device or resource busy'
            return out
        self.mod.mpd_command = stubborn
        e.tick()
        self.assertEqual(self.mpd.cmds[-1], 'clearerror')

    def test_lms_is_stopped_not_paused(self):
        e = self.env
        e.set(lms='local-album'); e.tick()
        e.set(lms='local-album', spotify='playing'); e.tick()
        self.assertIn('lms ' + json.dumps([MAC, ['stop']]), e.commands())

    def test_shared_mode_still_pauses(self):
        e = self.env
        self.marker.write_text('MODE=shared\nRATE=96000\n')
        e.set(mpd='playing'); e.tick()
        e.set(mpd='playing', spotify='playing'); e.tick()
        self.assertEqual(e.commands(), ['mpc -q pause'])


class DisplayFormat(unittest.TestCase):
    def setUp(self):
        self.ns = load_display_functions()
        self.tmp = tempfile.TemporaryDirectory()
        self.marker = Path(self.tmp.name) / 'marker'
        self.ns['AUDIO_MARKER'] = self.marker

    def tearDown(self):
        self.tmp.cleanup()

    def test_labels(self):
        f = self.ns['format_label']
        self.assertEqual(f('a/b.flac', '96000:24:2'), 'FLAC 96/24')
        self.assertEqual(f('a/b.flac', '44100:16:2'), 'FLAC 44.1/16')
        self.assertEqual(f('a/b.mp3', '44100:f:2'), 'MP3 44.1')
        self.assertEqual(f('a/b.m4a', '48000:f:2'), 'AAC 48')
        self.assertEqual(f('a/b.dsf', 'dsd64:2'), 'DSD64')
        self.assertEqual(f('http://radio/x', '48000:16:2'), 'STREAM 48/16')
        self.assertEqual(f('a/b.flac', ''), 'FLAC')
        self.assertEqual(f('', ''), '')

    def test_suffix_shared(self):
        s = self.ns['output_suffix']
        self.assertEqual(s('44100:16:2'), '')                 # no marker: nothing
        self.marker.write_text('MODE=shared\nRATE=96000\nFORMAT=S32_LE\n')
        self.assertEqual(s('44100:16:2'), ' > 96k')
        self.assertEqual(s('96000:24:2'), '')
        self.marker.write_text('MODE=shared\nRATE=176400\n')
        self.assertEqual(s('44100'), ' > 176.4k')
        self.marker.write_text('MODE=exclusive\nRATE=native\n')
        self.assertEqual(s('44100:16:2'), '')


class ConfigDryRun(unittest.TestCase):
    """streamer-config's audio quality backend with STREAMER_CONFIG_DRYRUN=1
    against the fixtures (nothing is written; the defaults file is a temp copy)."""

    def run_cli(self, *args):
        with tempfile.TemporaryDirectory() as tmp:
            defaults = Path(tmp) / 'streamer-audio'
            defaults.write_text((ROOT / 'default' / 'streamer-audio').read_text())
            env = dict(os.environ, STREAMER_CONFIG_DRYRUN='1', STREAMER_AUDIO_DEFAULTS=str(defaults),
                       STREAMER_CONFIG_STATE=tmp, STREAMER_AUDIO_MARKER=str(Path(tmp) / 'marker'),
                       STREAMER_SND_PROC=str(ROOT / 'tests/fixtures/snd/proc'),
                       STREAMER_SND_SYS=str(ROOT / 'tests/fixtures/snd/sys'), STREAMER_NO_CACHE='1')
            r = subprocess.run([sys.executable, '-B', str(ROOT / 'bin' / 'streamer-config'), *args],
                               capture_output=True, text=True, env=env, timeout=30)
            self.assertEqual(defaults.read_text(), (ROOT / 'default' / 'streamer-audio').read_text())
            return r

    def test_audio_list_has_quality(self):
        r = self.run_cli('audio-list')
        self.assertEqual(r.returncode, 0, r.stderr)
        q = json.loads(r.stdout)['quality']
        self.assertEqual((q['mode'], q['rate']), ('shared', 96000))
        self.assertEqual(q['effective'], {'format': 'S32_LE', 'rate': '96000', 'text': 'shared, 96 kHz / 32-bit'})
        self.assertIn(192000, q['supported_rates'])
        self.assertEqual(q['control'], 'SMSL USB Audio')

    def test_set_quality(self):
        r = self.run_cli('audio-quality', 'shared', '192000')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('AUDIO_RATE=192000', r.stdout)
        self.assertIn('AUDIO_MODE=shared', r.stdout)
        self.assertIn('streamer-audio-default.sh scan', r.stdout)
        r = self.run_cli('audio-quality', 'exclusive')
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('AUDIO_MODE=exclusive', r.stdout)
        self.assertNotIn('AUDIO_RATE', r.stdout)

    def test_rejects_bad_input(self):
        self.assertEqual(self.run_cli('audio-quality', 'shared', '12345').returncode, 1)
        self.assertEqual(self.run_cli('audio-quality', 'loud').returncode, 1)


if __name__ == '__main__':
    unittest.main(verbosity=2)
