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


class CodecPolicyTest(unittest.TestCase):
    """LDAC only while the shared 2.4 GHz radio is free of Wi-Fi; Wi-Fi off is remembered."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.m = load(self.tmp)
        self.m.log = lambda *a, **k: None
        self.cmds = []
        self.offered = 'SBC LDAC'

        def sh(args, input=None, timeout=20, mutate=False):
            self.cmds.append(args)
            if args[:2] == ['bluealsa-cli', 'status']:
                return 0, f'Profiles:\n  A2DP-source : {self.offered}'
            return 0, ''
        self.m.sh = sh

    def test_flags_follow_wifi(self):
        self.m.wifi_radio_busy = lambda: True
        self.assertNotIn('LDAC', self.m.bluealsa_flags())
        self.m.wifi_radio_busy = lambda: False
        f = self.m.bluealsa_flags()
        self.assertEqual(f[f.index('-c') + 1], 'LDAC')
        self.assertIn('a2dp-source', f)

    def test_restart_wanted_only_on_mismatch(self):
        self.m.DRY = False
        self.m.wifi_radio_busy = lambda: True          # Wi-Fi up, LDAC still offered
        self.assertTrue(self.m.bt_codec_policy_wanted())
        self.offered = 'SBC'
        self.assertFalse(self.m.bt_codec_policy_wanted())
        self.m.wifi_radio_busy = lambda: False         # Wi-Fi off, SBC only
        self.assertTrue(self.m.bt_codec_policy_wanted())
        self.offered = 'SBC LDAC'
        self.assertFalse(self.m.bt_codec_policy_wanted())

    def test_wifi_off_needs_ethernet_and_is_remembered(self):
        self.m.DRY = False
        self.m.wifi_iface = lambda: 'wlan0'
        self.m.hotspot_active = lambda: False
        self.m.net_info = lambda: [{'kind': 'wifi', 'addresses': ['10.0.0.2/24'], 'hotspot': False}]
        with self.assertRaises(self.m.UserError):
            self.m.wifi_set(False)
        self.assertFalse(self.m.wifi_disabled())
        self.m.net_info = lambda: [{'kind': 'ethernet', 'addresses': ['10.0.0.3/24'], 'hotspot': False}]
        self.m.wifi_set(False)
        self.assertTrue(self.m.wifi_disabled())
        self.assertIn(['ip', 'link', 'set', 'wlan0', 'down'], self.cmds)
        self.m.wifi_set(True)
        self.assertFalse(self.m.wifi_disabled())

    def test_bt_off_is_remembered(self):
        self.m.DRY = False
        self.m.bt_check = lambda: None
        self.m.BT_OFF_FLAG = Path(self.tmp) / 'bt-off'
        self.m.bt_power(False)
        self.assertTrue(self.m.bt_disabled())
        self.assertIn(['bluetoothctl', 'power', 'off'], self.cmds)
        with self.assertRaises(self.m.UserError):
            self.m.bt_scan()
        self.m.bt_power(True)
        self.assertFalse(self.m.bt_disabled())
