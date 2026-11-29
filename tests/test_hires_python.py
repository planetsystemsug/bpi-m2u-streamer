#!/usr/bin/env python3
"""Unit tests for the hi-res parts that are Python: the exclusive-mode hand-over
in streamer-soloist-event and the display's format label. MPD, Soloist,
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


def load_event_module():
    loader = importlib.machinery.SourceFileLoader('soloist_event', str(ROOT / 'bin' / 'streamer-soloist-event'))
    spec = importlib.util.spec_from_loader('soloist_event', loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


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


class FakeWorld:
    """MPD + Soloist + card state, wired into the module's helpers."""

    def __init__(self, mod, tmp):
        self.mod = mod
        self.mpd = {'state': 'stop', 'song': '3', 'elapsed': '61.500'}
        self.cmds = []          # MPD protocol commands
        self.ext = []           # external commands (soloist ctl, pactl, mpc)
        self.device_busy_polls = 0
        mod.FLAG = os.path.join(tmp, 'flag')
        mod.AUDIO_MARKER = os.path.join(tmp, 'marker')
        Path(mod.AUDIO_MARKER).write_text('CARD=1\nHW=1\nMODE=exclusive\nRATE=native\nFORMAT=S32_LE\n')
        mod.mpd_command = self.mpd_command
        mod.run_cmd = lambda args: self.ext.append(args)
        mod.run_cmd_env = lambda args, env: self.ext.append(args)
        mod.device_free = self.device_free
        mod.time = types.SimpleNamespace(monotonic=self.clock, sleep=self.sleep, time=lambda: 0)
        self.t = 0.0

    def clock(self):
        return self.t

    def sleep(self, s):
        self.t += s

    def device_free(self, hw=None):
        if self.device_busy_polls > 0:
            self.device_busy_polls -= 1
            return False
        return True

    def mpd_command(self, *cmds):
        out = {}
        for c in cmds:
            self.cmds.append(c)
            if c == 'status':
                out.update({k: v for k, v in self.mpd.items() if v is not None})
            elif c == 'stop':
                self.mpd['state'] = 'stop'
            elif c == 'play' or c.startswith('seek '):
                self.mpd['state'] = 'play'
            elif c == 'clearerror':
                self.mpd.pop('error', None)
        return out

    def spotify(self, status, active=True):
        self.mod.cur.update(logged_in=True, is_active=active, status=status)


class ExclusiveArbiter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.mod = load_event_module()
        self.w = FakeWorld(self.mod, self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_mode_from_marker(self):
        self.assertTrue(self.mod.exclusive())
        Path(self.mod.AUDIO_MARKER).write_text('MODE=shared\nRATE=96000\n')
        self.assertFalse(self.mod.exclusive())
        os.unlink(self.mod.AUDIO_MARKER)
        self.assertFalse(self.mod.exclusive())

    def test_spotify_start_stops_mpd_and_remembers_position(self):
        self.w.mpd['state'] = 'play'
        self.w.spotify('playing')
        self.w.device_busy_polls = 2            # MPD takes a moment to close the device
        self.mod.arbitrate_exclusive(True, False)
        self.assertIn('stop', self.w.cmds)
        self.assertNotIn('pause', self.w.cmds)  # pause would keep the device open
        self.assertEqual(json.loads(Path(self.mod.FLAG).read_text()), {'song': '3', 'elapsed': '61.500'})
        self.assertIn(['pactl', 'suspend-sink', 'soloist-sink', '0'], self.w.ext)

    def test_paused_mpd_is_stopped_but_not_resumed_later(self):
        self.w.mpd['state'] = 'pause'
        self.mod.arbitrate_exclusive(True, False)
        self.assertIn('stop', self.w.cmds)
        self.assertFalse(os.path.exists(self.mod.FLAG))

    def test_resume_after_spotify_session_ends(self):
        self.w.mpd['state'] = 'play'
        self.w.spotify('playing')
        self.mod.arbitrate_exclusive(True, False)
        self.w.mpd['state'] = 'stop'
        self.w.cmds.clear()
        self.w.spotify('paused')                # paused: Spotify may come back, MPD waits
        self.mod.arbitrate_exclusive(False, True)
        self.assertFalse(any(c.startswith('seek') or c == 'play' for c in self.w.cmds))
        self.w.spotify('idle', active=False)
        self.w.device_busy_polls = 3            # PulseAudio suspends after 1 s idle
        self.mod.arbitrate_exclusive(False, False)
        self.assertIn('seek 3 61.500', self.w.cmds)
        self.assertFalse(os.path.exists(self.mod.FLAG))

    def test_mpd_start_while_spotify_plays_hands_over(self):
        # The user presses play in an MPD client; the DAC is held by PulseAudio.
        self.w.spotify('playing')
        self.w.mpd.update(state='pause', error='Failed to open "DAC" (alsa); Device or resource busy')
        Path(self.mod.FLAG).write_text('{}')
        self.mod.arbitrate_exclusive(True, True)
        self.assertIn(['soloist', 'ctl', '-D', self.mod.DATA_DIR, 'pause'], self.w.ext)
        self.assertIn('clearerror', self.w.cmds)
        self.assertIn('play', self.w.cmds)
        self.assertEqual(self.w.mpd['state'], 'play')
        self.assertFalse(os.path.exists(self.mod.FLAG))

    def test_busy_error_without_spotify_retries_once(self):
        # Remote "source" key: Spotify was paused and MPD started immediately.
        self.w.spotify('paused')
        self.w.mpd.update(state='pause', error='Failed to open ALSA device "streamer_hw": Device or resource busy')
        self.mod.arbitrate_exclusive(False, True)
        self.assertEqual(self.w.ext, [])        # Spotify is not touched
        self.assertIn('play', self.w.cmds)

    def test_persistent_busy_is_cleared_not_looped(self):
        self.w.spotify('idle', active=False)
        self.w.mpd['error'] = 'Device or resource busy'
        orig = self.w.mpd_command

        def stubborn(*cmds):
            out = orig(*cmds)
            if 'play' in cmds:
                self.w.mpd['error'] = 'Device or resource busy'
            return out
        self.w.mpd_command = stubborn
        self.mod.mpd_command = stubborn
        self.mod.arbitrate_exclusive(False, False)
        self.assertEqual(self.w.cmds[-1], 'clearerror')
        self.assertNotIn('error', self.w.mpd)

    def test_last_started_wins_when_mpd_plays(self):
        self.w.spotify('playing')
        self.w.mpd['state'] = 'play'
        self.mod.arbitrate_exclusive(True, True)
        self.assertIn(['soloist', 'ctl', '-D', self.mod.DATA_DIR, 'pause'], self.w.ext)

    def test_shared_flag_file_is_compatible(self):
        Path(self.mod.FLAG).write_text('')      # written by the shared-mode code path
        self.assertIsNone(self.mod.read_flag())
        self.w.spotify('idle', active=False)
        self.mod.arbitrate_exclusive(False, False)
        self.assertIn('play', self.w.cmds)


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
