"""Unit tests for the Bluetooth part of bin/streamer-config (parsers, marker, watch decisions).

Run: python3 -m unittest discover -s tests
"""
import shutil
import tempfile
import unittest
from pathlib import Path

from test_eq import load

INFO_HEADPHONES = """Device AA:BB:CC:00:11:22 (public)
\tName: WH-1000XM4
\tAlias: WH-1000XM4
\tClass: 0x00240404 (2360324)
\tIcon: audio-headphones
\tPaired: yes
\tBonded: yes
\tTrusted: yes
\tBlocked: no
\tConnected: yes
\tUUID: Audio Sink                (0000110b-0000-1000-8000-00805f9b34fb)
"""
INFO_BEACON = """Device 11:22:33:44:55:66 (random)
\tName: 11-22-33-44-55-66
\tAlias: 11-22-33-44-55-66
\tPaired: no
\tConnected: no
"""


class BluetoothTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.m = load(self.tmp)
        self.m.BT_ACTIVE = Path(self.tmp) / 'bt-active'

    def test_parse_devices(self):
        text = 'Device aa:bb:cc:00:11:22 My Phones\nDevice 11:22:33:44:55:66 11-22-33-44-55-66\nnoise\n'
        self.assertEqual(self.m.parse_bt_devices(text),
                         [('AA:BB:CC:00:11:22', 'My Phones'), ('11:22:33:44:55:66', '11-22-33-44-55-66')])

    def test_parse_info(self):
        i = self.m.parse_bt_info(INFO_HEADPHONES)
        self.assertEqual((i['name'], i['paired'], i['trusted'], i['connected'], i['audio']),
                         ('WH-1000XM4', True, True, True, True))
        b = self.m.parse_bt_info(INFO_BEACON)
        self.assertFalse(b['audio'])
        self.assertFalse(b['paired'])

    def test_mac_validation(self):
        self.assertEqual(self.m.bt_mac('aa:bb:cc:00:11:22'), 'AA:BB:CC:00:11:22')
        for bad in ('', None, 'aa:bb', 'zz:bb:cc:00:11:22', 'AA:BB:CC:00:11:22; reboot'):
            with self.assertRaises(self.m.UserError):
                self.m.bt_mac(bad)

    def test_marker(self):
        self.assertFalse(self.m.bt_active())
        self.assertTrue(self.m.bt_set_marker('AA:BB:CC:00:11:22'))
        self.assertFalse(self.m.bt_set_marker('AA:BB:CC:00:11:22'))
        self.assertTrue(self.m.bt_active())
        self.assertTrue(self.m.bt_set_marker(None))
        self.assertFalse(self.m.bt_active())
        self.assertFalse(self.m.bt_set_marker(None))

    def test_eq_uses_alsaequal_with_headphones(self):
        m = load(self.tmp, 'EQ_BACKEND=camilladsp\nAUDIO_MODE=exclusive\n')
        m.BT_ACTIVE = Path(self.tmp) / 'bt-active2'
        self.assertEqual(m.eq_backend().name, 'camilladsp')
        self.assertTrue(m.eq_state()['bit_perfect'])
        m.BT_ACTIVE.write_text('AA:BB:CC:00:11:22\n')
        self.assertEqual(m.eq_backend().name, 'alsaequal')
        st = m.eq_state()
        self.assertTrue(st['bluetooth'])
        self.assertFalse(st['bit_perfect'])

    def test_disconnect_holds_and_connect_releases(self):
        m = self.m
        d = Path(self.tmp) / 'streamer-audio'
        d.write_text('BT_DEVICE=AA:BB:CC:00:11:22\n')
        m.DRY = False
        m.write_audio_default = lambda k, v: d.write_text(
            ''.join(l + '\n' for l in d.read_text().splitlines() if not l.startswith(k + '=')) + f'{k}={v}\n')
        self.assertFalse(m.bt_hold())
        m.bt_connect(False)
        self.assertTrue(m.bt_hold())
        m.bt_connect(True)
        self.assertFalse(m.bt_hold())


if __name__ == '__main__':
    unittest.main()
