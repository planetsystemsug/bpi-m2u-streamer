"""Unit tests for lib/streamer_dsp.py.   Run: python3 -m unittest discover -s tests"""
import json
import math
import os
import socket
import sys
import tempfile
import threading
import unittest
import wave
import base64
import hashlib
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent / 'lib'))
import streamer_dsp as dsp  # noqa: E402

DATA = HERE / 'data'


def load(name):
    return (DATA / name).read_text()


class ParseGeneric(unittest.TestCase):
    def setUp(self):
        self.r = dsp.parse_rew(load('rew_generic.txt'))

    def test_filters(self):
        f = self.r['left']
        self.assertEqual(len(f), 4)                     # 2 "None" slots dropped
        self.assertEqual(f[0], {'type': 'PK', 'on': True, 'fc': 45.0, 'gain': -6.5, 'q': 4.2})
        self.assertEqual(f[1]['fc'], 63.2)              # decimal comma
        self.assertFalse(f[3]['on'])                    # OFF kept, but disabled

    def test_both_channels(self):
        self.assertEqual(self.r['left'], self.r['right'])
        self.assertFalse(self.r['per_channel'])
        self.assertIsNone(self.r['preamp_db'])
        self.assertEqual(self.r['warnings'], [])


class ParseEqualizerAPO(unittest.TestCase):
    def setUp(self):
        self.r = dsp.parse_rew(load('rew_eapo.txt'))
        self.f = self.r['left']

    def test_preamp(self):
        self.assertEqual(self.r['preamp_db'], -2.4)

    def test_types(self):
        self.assertEqual([x['type'] for x in self.f], ['PK', 'LS', 'HS', 'LS1', 'HP', 'LP', 'PK', 'NO'])
        self.assertEqual(self.f[1]['q'], 0.71)
        self.assertEqual(self.f[2]['slope'], 12.0)
        self.assertNotIn('q', self.f[2])
        self.assertEqual(self.f[3]['gain'], 1.5)
        self.assertNotIn('gain', self.f[4])
        self.assertEqual(self.f[5]['fc'], 18000.0)      # kHz
        self.assertEqual(self.f[5]['q'], 0.6)
        self.assertAlmostEqual(self.f[6]['q'], 2.8710, places=3)   # BW 0.5 oct

    def test_unknown_type_warns(self):
        self.assertEqual(len(self.r['warnings']), 1)
        self.assertIn('XYZ', self.r['warnings'][0])


class ParsePerChannel(unittest.TestCase):
    def test_lr(self):
        r = dsp.parse_rew(load('rew_eapo_lr.txt'))
        self.assertTrue(r['per_channel'])
        self.assertEqual([x['fc'] for x in r['left']], [45.0, 90.0, 10000.0])
        self.assertEqual([x['fc'] for x in r['right']], [52.0, 10000.0])

    def test_camilla_yaml(self):
        r = dsp.parse_rew(load('rew_camilla.yml'))
        self.assertEqual([x['type'] for x in r['left']], ['PK', 'LS'])
        self.assertEqual(r['left'][1]['slope'], 6.0)
        self.assertEqual(len(r['right']), 1)
        self.assertTrue(r['per_channel'])


class ParseErrors(unittest.TestCase):
    def test_empty(self):
        with self.assertRaises(dsp.ParseError):
            dsp.parse_rew('hello\nworld\n')

    def test_ranges(self):
        r = dsp.parse_rew('Filter 1: ON PK Fc 45 Hz Gain -6 dB Q 4\n'
                          'Filter 2: ON PK Fc 45 Hz Gain 25 dB Q 4\n'
                          'Filter 3: ON PK Fc 2 Hz Gain -3 dB Q 4\n'
                          'Filter 4: ON PK Fc 45 Hz Gain -3 dB Q 400\n'
                          'Filter 5: ON PK Fc 45 Hz Gain -3 dB\n')
        self.assertEqual(len(r['left']), 1)
        self.assertEqual(len(r['warnings']), 4)

    def test_too_many(self):
        text = ''.join(f'Filter {i}: ON PK Fc {30 + i} Hz Gain -1 dB Q 5\n' for i in range(40))
        r = dsp.parse_rew(text)
        self.assertEqual(len(r['left']), dsp.MAX_FILTERS)

    def test_roundtrip_export(self):
        r = dsp.parse_rew(load('rew_eapo_lr.txt'))
        r2 = dsp.parse_rew(dsp.export_text(r['left'], r['right'], -1))
        self.assertEqual(r2['left'], r['left'])
        self.assertEqual(r2['right'], r['right'])


class FilterMaths(unittest.TestCase):
    fs = 44100

    def test_peaking_gain_at_fc(self):
        f = {'type': 'PK', 'fc': 100.0, 'gain': -6.0, 'q': 4.0}
        self.assertAlmostEqual(dsp.filter_db(f, 100.0, self.fs), -6.0, places=3)
        self.assertAlmostEqual(dsp.filter_db(f, 5000.0, self.fs), 0.0, places=2)

    def test_shelves(self):
        ls = {'type': 'LS', 'fc': 100.0, 'gain': 6.0, 'q': 0.707}
        self.assertAlmostEqual(dsp.filter_db(ls, 10.0, self.fs), 6.0, delta=0.1)
        self.assertAlmostEqual(dsp.filter_db(ls, 100.0, self.fs), 3.0, delta=0.1)
        hs = {'type': 'HS', 'fc': 1000.0, 'gain': -4.0, 'slope': 12.0}
        self.assertAlmostEqual(dsp.filter_db(hs, 18000.0, self.fs), -4.0, delta=0.15)
        for t in ('LS1', 'HS1'):
            f = {'type': t, 'fc': 300.0, 'gain': 6.0}
            lo, mid, hi = (dsp.filter_db(f, x, self.fs) for x in (10.0, 300.0, 15000.0))
            self.assertAlmostEqual(mid, 3.0, delta=0.15)
            self.assertAlmostEqual(lo if t == 'LS1' else hi, 6.0, delta=0.3)
            self.assertAlmostEqual(hi if t == 'LS1' else lo, 0.0, delta=0.3)

    def test_pass_filters(self):
        hp = {'type': 'HP', 'fc': 100.0, 'q': 0.7071}
        self.assertAlmostEqual(dsp.filter_db(hp, 100.0, self.fs), -3.01, delta=0.05)
        self.assertLess(dsp.filter_db(hp, 25.0, self.fs), -20)
        lp1 = {'type': 'LP1', 'fc': 1000.0}
        self.assertAlmostEqual(dsp.filter_db(lp1, 1000.0, self.fs), -3.01, delta=0.05)

    def test_off_filter_is_flat(self):
        self.assertEqual(dsp.filter_db({'type': 'PK', 'fc': 100.0, 'gain': 6, 'q': 1, 'on': False}, 100, self.fs), 0.0)


class Preamp(unittest.TestCase):
    fs = 44100

    def test_cut_only(self):
        r = dsp.parse_rew(load('rew_generic.txt'))
        self.assertEqual(dsp.auto_preamp_db([r['left'], r['right']], self.fs), 0.0)

    def test_single_boost(self):
        f = [{'type': 'PK', 'fc': 60.0, 'gain': 3.0, 'q': 5.0}]
        self.assertEqual(dsp.auto_preamp_db([f], self.fs), -3.0)

    def test_overlapping_boosts_add_up(self):
        f = [{'type': 'PK', 'fc': 60.0, 'gain': 3.0, 'q': 1.0}, {'type': 'PK', 'fc': 70.0, 'gain': 3.0, 'q': 1.0}]
        self.assertLess(dsp.auto_preamp_db([f], self.fs), -5.5)

    def test_worst_channel_wins(self):
        a = [{'type': 'PK', 'fc': 60.0, 'gain': 2.0, 'q': 5.0}]
        b = [{'type': 'LS', 'fc': 80.0, 'gain': 4.5, 'q': 0.7}]
        self.assertEqual(dsp.auto_preamp_db([a, b], self.fs), -4.5)


class CamillaConfig(unittest.TestCase):
    def test_stereo(self):
        r = dsp.parse_rew(load('rew_generic.txt'))
        cfg, pre = dsp.camilla_config(44100, {'enabled': True, 'left': r['left'], 'right': r['right']},
                                      {'enabled': True, 'bands': [0, 0, 0, 0, 0, 3, 0, 0, 0, -2]})
        self.assertEqual(cfg['devices']['samplerate'], 44100)
        self.assertEqual(cfg['devices']['capture']['device'], 'hw:Loopback,1,0')
        steps = cfg['pipeline']
        self.assertEqual(steps[0]['names'], ['preamp'])
        self.assertEqual(steps[1]['channels'], [0, 1])
        self.assertEqual(len(steps[1]['names']), 3)     # the OFF filter is left out
        self.assertEqual(len(steps[2]['names']), 2)     # user EQ: two non-zero bands
        self.assertEqual(pre, -3.0)                     # +3 dB at 1 kHz, untouched by the room EQ
        self.assertEqual(cfg['filters']['preamp']['parameters']['gain'], pre)
        self.assertEqual(cfg['filters']['room_01']['parameters'],
                         {'type': 'Peaking', 'freq': 45.0, 'gain': -6.5, 'q': 4.2})

    def test_per_channel_and_off(self):
        r = dsp.parse_rew(load('rew_eapo_lr.txt'))
        room = {'enabled': True, 'left': r['left'], 'right': r['right']}
        cfg, pre_on = dsp.camilla_config(48000, room)
        self.assertEqual([s.get('channels') for s in cfg['pipeline']], [None, [0], [1]])
        self.assertTrue(all(n.startswith('room_l_') for n in cfg['pipeline'][1]['names']))
        room['enabled'] = False
        cfg2, pre_off = dsp.camilla_config(48000, room)
        self.assertEqual(len(cfg2['pipeline']), 1)
        self.assertEqual(pre_on, pre_off)               # A/B at the same level
        self.assertLess(pre_on, 0)

    def test_high_rate(self):
        f = [{'type': 'HS', 'fc': 24000.0, 'gain': -2.0, 'on': True}]
        cfg, _ = dsp.camilla_config(44100, {'enabled': True, 'left': f, 'right': f})
        self.assertLess(cfg['filters']['room_01']['parameters']['freq'], 22050)
        self.assertEqual(dsp.camilla_config(192000)[0]['devices']['chunksize'], 4096)

    def test_yaml(self):
        r = dsp.parse_rew(load('rew_eapo_lr.txt'))
        cfg, _ = dsp.camilla_config(44100, {'enabled': True, 'left': r['left'], 'right': r['right']},
                                    {'enabled': True, 'bands': [1] * 10})
        text = dsp.to_yaml(cfg)
        self.assertIn('  capture:\n    type: Alsa\n    channels: 2\n    device: "hw:Loopback,1,0"\n    format: S32_LE', text)
        self.assertIn('  - type: Filter\n    description: "room EQ left"\n    channels: [0]', text)
        self.assertNotIn('\t', text)
        try:
            import yaml
        except ImportError:
            self.skipTest('python3-yaml not installed; structure checked by string only')
        self.assertEqual(yaml.safe_load(text), json.loads(json.dumps(cfg)))

    def test_yaml_round_trip_through_own_parser(self):
        # REW's YAML filter export and our emitter share the format: read our own output back
        r = dsp.parse_rew(load('rew_eapo_lr.txt'))
        cfg, _ = dsp.camilla_config(44100, {'enabled': True, 'left': r['left'], 'right': r['right']})
        back = dsp.parse_rew(dsp.to_yaml(cfg))
        self.assertEqual([f['fc'] for f in back['left']], [f['fc'] for f in r['left']])
        self.assertEqual([f['fc'] for f in back['right']], [f['fc'] for f in r['right']])


class FakeCamilla(threading.Thread):
    """A one-shot websocket server that answers like CamillaDSP."""

    def __init__(self):
        super().__init__(daemon=True)
        self.srv = socket.socket()
        self.srv.bind(('127.0.0.1', 0))
        self.srv.listen(1)
        self.port = self.srv.getsockname()[1]
        self.got = None

    def run(self):
        c, _ = self.srv.accept()
        req = b''
        while b'\r\n\r\n' not in req:
            req += c.recv(1024)
        key = [l.split(b': ')[1] for l in req.split(b'\r\n') if l.lower().startswith(b'sec-websocket-key')][0]
        acc = base64.b64encode(hashlib.sha1(key + b'258EAFA5-E914-47DA-95CA-C5AB0DC85B11').digest())
        c.sendall(b'HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                  b'Sec-WebSocket-Accept: ' + acc + b'\r\n\r\n')
        hdr = c.recv(2)
        n = hdr[1] & 0x7f
        mask = c.recv(4)
        data = b''
        while len(data) < n:
            data += c.recv(n - len(data))
        self.got = json.loads(bytes(b ^ mask[i % 4] for i, b in enumerate(data)))
        reply = json.dumps({self.got if isinstance(self.got, str) else list(self.got)[0]: {'result': 'Ok'}}).encode()
        c.sendall(bytes([0x81, len(reply)]) + reply)
        c.close()
        self.srv.close()


class Websocket(unittest.TestCase):
    def test_reload(self):
        srv = FakeCamilla()
        srv.start()
        reply = dsp.ws_command('Reload', port=srv.port)
        srv.join(2)
        self.assertEqual(srv.got, 'Reload')
        self.assertTrue(dsp.ws_ok(reply, 'Reload'))

    def test_no_server(self):
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
        s.close()
        with self.assertRaises(OSError):
            dsp.ws_command('Reload', port=port, timeout=0.5)


class Signals(unittest.TestCase):
    def test_sweep_and_noise(self):
        with tempfile.TemporaryDirectory() as d:
            for kind in ('sweep', 'pink'):
                p = os.path.join(d, kind + '.wav')
                dsp.write_signal(p, kind, 'left', 8000, 0.5, -12.0)
                info = dsp.wav_info(p)
                self.assertEqual((info['channels'], info['rate'], info['seconds']), (2, 8000, 0.5))
                with wave.open(p) as w:
                    data = w.readframes(w.getnframes())
                right = [int.from_bytes(data[i:i + 2], 'little', signed=True) for i in range(2, len(data), 4)]
                left = [int.from_bytes(data[i:i + 2], 'little', signed=True) for i in range(0, len(data), 4)]
                self.assertEqual(max(map(abs, right)), 0)
                self.assertGreater(max(map(abs, left)), 3000)
                self.assertLess(max(map(abs, left)), 32767)

    def test_sweep_level(self):
        s = dsp.log_sweep(8000, 1.0, level_db=-6.0)
        self.assertAlmostEqual(max(map(abs, s)), 10 ** (-6 / 20), places=2)

    def test_route_mono_wav(self):
        with tempfile.TemporaryDirectory() as d:
            src, dst = os.path.join(d, 'm.wav'), os.path.join(d, 's.wav')
            with wave.open(src, 'wb') as w:
                w.setnchannels(1)
                w.setsampwidth(3)
                w.setframerate(48000)
                w.writeframes(bytes([1, 2, 3]) * 10)
            dsp.route_wav(src, dst, 'right')
            with wave.open(dst) as w:
                self.assertEqual((w.getnchannels(), w.getsampwidth(), w.getnframes()), (2, 3, 10))
                self.assertEqual(w.readframes(1), bytes([0, 0, 0, 1, 2, 3]))


class UserEq(unittest.TestCase):
    def test_bands(self):
        f = dsp.eq10_filters([0, 2, 0, 0, 0, 0, 0, 0, 0, 'x'])
        self.assertEqual(len(f), 1)
        self.assertEqual((f[0]['fc'], f[0]['gain']), (62.5, 2.0))


if __name__ == '__main__':
    unittest.main()
