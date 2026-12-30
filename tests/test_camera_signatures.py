import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import camera_signatures


class CameraSignatures(unittest.TestCase):
    def test_flock_ssids_are_strong_and_named(self):
        for ssid in ('Flock-A1B2C3', 'Flock', 'flocknet', 'FS Ext Battery', 'test_flck'):
            confidence, vendor, reason = camera_signatures.classify(ssid=ssid)
            self.assertEqual(confidence, 'high', ssid)
            self.assertEqual(vendor, 'Flock', ssid)
            self.assertTrue(reason, ssid)

    def test_the_provisioning_name_is_six_hex(self):
        self.assertEqual(camera_signatures.classify(ssid='Flock-0f2e91'),
                         ('high', 'Flock', 'flock ssid'))

    def test_two_ordinary_networks_that_mention_flock_are_only_a_hint(self):
        # A neighbour's guest network and a trucking company both say Flock.
        for ssid in ('Flock-Guest', 'Flock Freight'):
            confidence, vendor, _ = camera_signatures.classify(ssid=ssid)
            self.assertEqual((confidence, vendor), ('medium', 'Flock'), ssid)

    def test_flocks_own_registration_stands_alone(self):
        self.assertEqual(camera_signatures.classify(mac='b4:1e:52:11:22:33'),
                         ('high', 'Flock', 'flock oui'))

    def test_captured_radios_are_medium_and_still_named(self):
        self.assertEqual(camera_signatures.classify(mac='24:b2:b9:11:22:33'),
                         ('medium', 'Flock', 'radio oui'))
        self.assertEqual(camera_signatures.classify(mac='58:8e:81:11:22:33'),
                         ('medium', 'Flock', 'battery oui'))

    def test_a_field_observed_prefix_stays_a_hint(self):
        # Most of the recorded prefixes belong to the silicon vendor, so the
        # address names a device near the camera rather than the camera.
        for mac in ('d0:39:57:11:22:33', '14:b5:cd:11:22:33', '38:5b:44:11:22:33'):
            self.assertEqual(camera_signatures.classify(mac=mac)[0], 'medium', mac)

    def test_bluetooth_names_are_strong(self):
        for name in ('Penguin-1234567890', 'FS Ext Battery', 'FS-BEC46A', 'Flock-1',
                     'Pigvision-1', 'RWLS-1234', 'FlockCam-A1'):
            self.assertEqual(camera_signatures.classify(name=name)[0], 'high', name)
        self.assertIsNone(camera_signatures.classify(name='FS-100')[0])
        self.assertIsNone(camera_signatures.classify(name='AirPods')[0])

    def test_the_battery_id_names_the_pack_without_a_name(self):
        # 0x09c8 is filed under Xuntong, the pack maker, so it says the battery
        # a camera carries is here even when the pack advertises no name.
        self.assertEqual(camera_signatures.classify(company=0x09c8),
                         ('high', 'Flock', 'battery ble company'))
        self.assertEqual(camera_signatures.classify(company='0x09c8'),
                         ('high', 'Flock', 'battery ble company'))

    def test_another_maker_is_not_a_camera(self):
        self.assertEqual(camera_signatures.classify(company=0x004c), (None, None, None))
        self.assertEqual(camera_signatures.classify(company='nonsense'), (None, None, None))

    def test_the_strongest_evidence_wins(self):
        confidence, vendor, reason = camera_signatures.classify(
            ssid='Flock-A1B2C3', mac='24:b2:b9:11:22:33')
        self.assertEqual((confidence, reason), ('high', 'flock ssid'))
        self.assertEqual(camera_signatures.classify(ssid='Flock-A1B2C3',
                                                    company=0x09c8)[2], 'flock ssid')

    def test_another_vendor_is_logged_by_name(self):
        self.assertEqual(camera_signatures.classify(ssid='WATCHGUARD-12'),
                         ('medium', 'WatchGuard', 'watchguard ssid'))
        self.assertEqual(camera_signatures.classify(ssid='AutoVu-AP'),
                         ('medium', 'Genetec', 'autovu ssid'))
        self.assertEqual(camera_signatures.classify(name='Axon-1234'),
                         ('medium', 'Axon', 'axon bluetooth'))

    def test_an_unrelated_radio_has_no_vendor(self):
        self.assertEqual(camera_signatures.classify(ssid='CoffeeShop', mac='aa:bb:cc:dd:ee:ff'),
                         (None, None, None))

    def test_addresses_are_read_with_or_without_separators(self):
        self.assertEqual(camera_signatures.classify(mac='B41E52112233')[0], 'high')

    def test_a_phrase_never_carries_an_identifier(self):
        self.assertEqual(camera_signatures.phrase('Flock'), 'Flock camera detected.')
        self.assertEqual(camera_signatures.phrase('WatchGuard'), 'WatchGuard camera detected.')
        self.assertEqual(camera_signatures.phrase(None), 'Camera detected.')
        self.assertEqual(camera_signatures.phrase(''), 'Camera detected.')

    def test_every_reason_is_short_and_lower_case(self):
        for table in (camera_signatures.SSID, camera_signatures.BLE,
                      camera_signatures.COMPANY, camera_signatures.OUI):
            for _, vendor, reason, confidence in table:
                self.assertIn(confidence, ('high', 'medium'))
                self.assertTrue(reason and reason == reason.lower(), reason)
                self.assertTrue(vendor[0].isupper(), vendor)


if __name__ == '__main__':
    unittest.main()
