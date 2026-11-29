"""Unit tests for the equalizer part of bin/streamer-config (dry run, nothing on the system changes).

Run: python3 -m unittest discover -s tests
"""
import importlib.machinery
import importlib.util
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def load(tmp, defaults=''):
    os.environ.update({
        'STREAMER_CONFIG_DRYRUN': '1',
        'STREAMER_EQ_FILE': str(Path(tmp) / 'eq.json'),
        'STREAMER_AUDIO_DEFAULTS': str(Path(tmp) / 'streamer-audio'),
        'STREAMER_CONFIG_STATE': str(Path(tmp) / 'state'),
    })
    (Path(tmp) / 'streamer-audio').write_text(defaults)
    loader = importlib.machinery.SourceFileLoader('streamer_config', str(ROOT / 'bin' / 'streamer-config'))
    spec = importlib.util.spec_from_loader('streamer_config', loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    calls = []
    mod.sh = lambda args, input=None, timeout=20, mutate=False: (calls.append((args, input)) or (0, ''))
    mod.subprocess_detached = lambda args: calls.append((args, None))
    mod.calls = calls
    return mod


class EqTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.m = load(self.tmp)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_default_state(self):
        st = self.m.eq_state()
        self.assertEqual(st['backend'], 'alsaequal')
        self.assertEqual([b['freq'] for b in st['bands']], self.m.EQ_FREQS)
        self.assertTrue(st['active'])
        self.assertEqual(st['preset'], 'Flat')
        self.assertEqual(st['preamp_db'], 0)
        self.assertEqual({p['name'] for p in st['presets']}, {'Flat', 'Bass+', 'Loudness', 'Voice'})

    def test_raw_mapping_never_boosts_more_than_asked(self):
        be = self.m.AlsaEqualBackend()
        for db in [x / 2 for x in range(-24, 25)]:
            raw = be.raw(db)
            self.assertTrue(0 <= raw <= 100)
            self.assertLessEqual(be.raw_db(raw), db + 1e-6)
            self.assertGreater(be.raw_db(raw), db - 0.73)       # one Eq10 step is 0.72 dB
        self.assertEqual(be.raw(6), 75)                          # -48 + 75 * 0.72 = +6.0

    def test_set_applies_bands_and_preamp(self):
        msg = self.m.eq_preset('Bass+')
        self.assertIn('Bass+', msg)
        amixer = [c for c in self.m.calls if c[0][:2] == ['amixer', '-q']]
        script = next(c[1] for c in amixer if '-s' in c[0])
        self.assertEqual(len(script.strip().splitlines()), 10)
        self.assertIn("sset '00. 31 Hz' 75", script)
        pre = next(c[0] for c in amixer if 'EQ Preamp' in c[0])
        self.assertEqual(pre[-1], '13')                          # -12.5 + 13 * 0.5 = -6 dB
        saved = json.loads(Path(self.tmp, 'eq.json').read_text())
        self.assertEqual(saved['preset'], 'Bass+')
        self.assertEqual(self.m.eq_state()['preamp_db'], -6.0)

    def test_custom_bands_detect_preset_and_validate(self):
        self.m.eq_set([0] * 10)
        self.assertEqual(self.m.eq_state()['preset'], 'Flat')
        self.m.eq_set([1, 0, 0, 0, 0, 0, 0, 0, 0, 0.3])
        st = self.m.eq_state()
        self.assertIsNone(st['preset'])
        self.assertEqual(st['bands'][9]['db'], 0.5)              # rounded to 0.5 dB
        for bad in ([0] * 9, [13] + [0] * 9, ['x'] + [0] * 9, 'flat', [float('nan')] + [0] * 9):
            with self.assertRaises(self.m.UserError):
                self.m.eq_set(bad)

    def test_user_presets(self):
        self.m.eq_set([2] * 10)
        self.m.eq_preset_save('My room')
        self.assertEqual(self.m.eq_state()['preset'], 'My room')
        self.m.eq_preset('Flat')
        self.m.eq_preset('My room')
        self.assertEqual([b['db'] for b in self.m.eq_state()['bands']], [2] * 10)
        with self.assertRaises(self.m.UserError):
            self.m.eq_preset_save('Flat')                        # built-in name
        with self.assertRaises(self.m.UserError):
            self.m.eq_preset_save('bad/name')
        self.m.eq_preset_delete('My room')
        self.assertNotIn('My room', [p['name'] for p in self.m.eq_state()['presets']])
        with self.assertRaises(self.m.UserError):
            self.m.eq_preset('My room')

    def test_bypass_reloads_chain(self):
        msg = self.m.eq_bypass(True)
        self.assertIn('bypassed', msg)
        self.assertIn(('streamer-audio-default.sh', 'reload'),
                      [(os.path.basename(c[0][0]), c[0][-1]) for c in self.m.calls])

    def test_bit_perfect_blocks_eq(self):
        m = load(self.tmp, 'AUDIO_MODE=exclusive\n')
        st = m.eq_state()
        self.assertTrue(st['bit_perfect'])
        self.assertFalse(st['active'])
        for f, a in ((m.eq_set, [0] * 10), (m.eq_preset, 'Flat'), (m.eq_bypass, False)):
            with self.assertRaises(m.UserError):
                f(a)
        self.assertIn('bit-perfect', m.eq_restore())

    def test_bands_can_be_set_while_bypassed_without_preamp(self):
        m = load(self.tmp, 'EQ_BYPASS=1\n')
        self.assertTrue(m.eq_state()['bypass'])
        m.eq_preset('Voice')
        self.assertFalse(any('EQ Preamp' in c[0] for c in m.calls))
        self.assertTrue(any('-s' in c[0] for c in m.calls))

    def test_backend_comes_from_streamer_audio(self):
        Path(self.tmp, 'eq.json').write_text('{"eq_backend": "camilladsp"}')   # old key: ignored
        self.assertEqual(self.m.eq_state()['backend'], 'alsaequal')
        m = load(self.tmp, 'EQ_BACKEND=bogus\n')
        self.assertEqual(m.eq_state()['backend'], 'alsaequal')                # unknown: default
        m = load(self.tmp, 'EQ_BACKEND=camilladsp\n')
        self.assertEqual(m.eq_state()['backend'], 'camilladsp')
        self.assertEqual(sorted(m.eq_state()['backends']), ['alsaequal', 'camilladsp', 'none'])

    def test_room_eq_toggle_for_display_and_remote(self):
        m = load(self.tmp)                                     # alsaequal engine: room EQ unusable
        self.assertFalse(m.room_short_state()['usable'])
        with self.assertRaises(m.UserError):
            m.room_toggle('on')
        m = load(self.tmp, 'EQ_BACKEND=camilladsp\n')
        m.room_import((ROOT / 'tests' / 'data' / 'rew_eapo.txt').read_text())
        st = m.room_short_state()
        self.assertTrue(st['usable'] and st['has_filters'])
        enabled = st['enabled']
        m.room_toggle('toggle')
        self.assertEqual(m.room_short_state()['enabled'], not enabled)
        m.room_toggle('off')
        self.assertFalse(m.room_short_state()['enabled'])
        self.assertIn('room_eq', m.IR_ACTIONS)
        m = load(self.tmp, 'EQ_BACKEND=camilladsp\nAUDIO_MODE=exclusive\n')
        with self.assertRaises(m.UserError):
            m.room_toggle('on')

    def test_engine_off_blocks_changes(self):
        m = load(self.tmp, 'EQ_BACKEND=none\n')
        st = m.eq_state()
        self.assertFalse(st['available'])
        self.assertIn('off', st['reason'])
        with self.assertRaises(m.UserError):
            m.eq_set([0] * 10)

    def test_camilladsp_backend_regenerates_config(self):
        m = load(self.tmp, 'EQ_BACKEND=camilladsp\n')
        m.eq_set([3, 0, 0, 0, 0, 0, 0, 0, 0, -2])
        cfg = (Path(m.CDSP_CONFIG)).read_text()
        self.assertIn('description: "user EQ"', cfg)
        self.assertIn('gain: 3.0', cfg)
        self.assertEqual(json.loads(Path(self.tmp, 'eq.json').read_text())['bands'][0], 3)

    def test_restore(self):
        self.m.eq_preset('Loudness')
        self.m.calls.clear()
        out = self.m.eq_restore()
        self.assertTrue(out.startswith('Equalizer restored'))
        self.assertTrue(any('-s' in c[0] for c in self.m.calls))


if __name__ == '__main__':
    unittest.main()
