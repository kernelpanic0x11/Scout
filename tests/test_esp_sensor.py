import contextlib
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import esp_sensor

BOOT = ('{"k":"boot","chip":"ESP32-D0WD-V3","mac":"f4:2d:c9:8a:c3:ac",'
        '"channels":"1,6,11","heap":198000}')
BEAT = '{"k":"beat","t":90000,"ch":11,"heap":180000}'
PROBE = ('{"k":"wifi","t":1234,"ch":6,"rssi":-71,"ft":"probe",'
         '"mac":"AA:BB:CC:DD:EE:FF","ssid":"Flock-A1B2C3"}')
BATTERY = '{"k":"ble","t":1234,"addr":"58:8e:81:00:11:22","rssi":-64,"co":"09c8"}'
SPEAKER = '{"k":"ble","t":1240,"addr":"aa:bb:cc:dd:ee:ff","rssi":-88}'
DRONE = ('{"k":"drone","t":1250,"src":"ble","mac":"C8:F0:19:34:88:A4","rssi":-62,'
         '"uas_id":"1581F5BKD225F00A0A1","lat":40.2971,"lon":-73.9857,"alt_m":500.0,'
         '"operator_lat":40.3,"operator_lon":-74.0}')
CELL = '{"k":"cell","t":1260,"arfcn":675,"eci":"d816a0d0"}'
STINGRAY = '{"k":"stingray","t":1270,"level":"high"}'


class Reading(unittest.TestCase):
    def test_a_probe_request_keeps_its_ssid_channel_and_frame(self):
        record = esp_sensor.sighting(PROBE)
        self.assertEqual(record['kind'], 'wifi')
        self.assertEqual(record['ssid'], 'Flock-A1B2C3')
        self.assertEqual(record['mac'], 'aa:bb:cc:dd:ee:ff')
        self.assertEqual((record['channel'], record['frame'], record['rssi']),
                         (6, 'probe', -71))

    def test_the_company_id_is_read_as_hex(self):
        record = esp_sensor.sighting(BATTERY)
        self.assertEqual(record['kind'], 'ble')
        self.assertEqual(record['company'], 0x09c8)
        self.assertEqual(record['name'], '')

    def test_a_bluetooth_device_without_a_name_or_id_is_still_a_sighting(self):
        record = esp_sensor.sighting(SPEAKER)
        self.assertEqual(record['kind'], 'ble')
        self.assertIsNone(record['company'])

    def test_a_drone_line_keeps_its_serial_and_position(self):
        record = esp_sensor.sighting(DRONE)
        self.assertEqual(record['kind'], 'drone')
        self.assertEqual(record['mac'], 'c8:f0:19:34:88:a4')
        self.assertEqual(record['name'], '1581F5BKD225F00A0A1')
        self.assertEqual((record['lat'], record['lon'], record['alt_m']), (40.2971, -73.9857, 500.0))
        self.assertEqual((record['operator_lat'], record['operator_lon']), (40.3, -74.0))
        self.assertTrue(esp_sensor.describe(record).startswith('DRONE ble'))

    def test_a_cell_line_keeps_its_channel_and_cell_identity(self):
        record = esp_sensor.sighting(CELL)
        self.assertEqual(record['kind'], 'cell')
        self.assertEqual((record['channel'], record['frame']), (675, 'd816a0d0'))
        self.assertEqual(record['seen'], 1260)
        self.assertIn('675', esp_sensor.describe(record))
        self.assertIn('d816a0d0', esp_sensor.describe(record))

    def test_a_cell_line_without_identity_is_dropped(self):
        self.assertIsNone(esp_sensor.sighting('{"k":"cell","arfcn":675}'))

    def test_a_stingray_line_keeps_its_level(self):
        record = esp_sensor.sighting(STINGRAY)
        self.assertEqual(record['kind'], 'stingray')
        self.assertEqual(record['level'], 'high')
        self.assertEqual(record['seen'], 1270)
        self.assertIn('high', esp_sensor.describe(record))

    def test_a_stingray_line_without_a_level_is_dropped(self):
        self.assertIsNone(esp_sensor.sighting('{"k":"stingray","t":1270}'))

    def test_a_boot_and_a_heartbeat_are_kept_apart_from_sightings(self):
        self.assertEqual(esp_sensor.sighting(BOOT)['kind'], 'boot')
        self.assertEqual(esp_sensor.sighting(BOOT)['mac'], 'f4:2d:c9:8a:c3:ac')
        self.assertEqual(esp_sensor.sighting(BEAT)['kind'], 'beat')
        self.assertEqual(esp_sensor.sighting(BEAT)['channel'], 11)

    def test_a_line_that_is_not_json_or_not_a_record_is_dropped(self):
        for line in ('', 'boot', '[1,2]', '{"k":"other"}', '{"k":"wifi"}',
                     '{"k":"ble","rssi":-70}'):
            self.assertIsNone(esp_sensor.sighting(line), line)

    def test_a_wildcard_probe_with_no_ssid_is_still_a_sighting(self):
        # Phones send these all day; the sender is the only thing to report.
        record = esp_sensor.sighting('{"k":"wifi","mac":"aa:bb:cc:dd:ee:ff",'
                                     '"ch":6,"rssi":-70,"ft":"probe"}')
        self.assertEqual((record['mac'], record['ssid']), ('aa:bb:cc:dd:ee:ff', ''))
        self.assertFalse(esp_sensor.named(record))

    def test_a_company_id_that_is_not_hex_is_no_id(self):
        self.assertIsNone(esp_sensor.company('nonsense'))
        self.assertIsNone(esp_sensor.company(None))
        self.assertEqual(esp_sensor.company('0x09c8'), 0x09c8)


class Naming(unittest.TestCase):
    def test_the_named_camera_is_announced_by_its_ssid(self):
        self.assertEqual(esp_sensor.match(esp_sensor.sighting(PROBE)),
                         ('high', 'Flock', 'flock ssid'))

    def test_the_pack_names_a_camera_with_no_name_at_all(self):
        self.assertEqual(esp_sensor.match(esp_sensor.sighting(BATTERY)),
                         ('high', 'Flock', 'battery ble company'))

    def test_a_neighbour_is_not_named(self):
        unknown = esp_sensor.sighting('{"k":"wifi","mac":"aa:bb:cc:dd:ee:ff",'
                                     '"ssid":"CoffeeShop","ch":1,"rssi":-80,"ft":"beacon"}')
        self.assertEqual(esp_sensor.match(unknown), (None, None, None))
        self.assertFalse(esp_sensor.named(unknown))

    def test_a_named_sighting_counts_as_a_hit(self):
        self.assertTrue(esp_sensor.named(esp_sensor.sighting(PROBE)))
        self.assertTrue(esp_sensor.named(esp_sensor.sighting(BATTERY)))


class Console(unittest.TestCase):
    def test_a_hit_carries_its_vendor_and_confidence(self):
        line = esp_sensor.describe(esp_sensor.sighting(PROBE))
        self.assertTrue(line.startswith('SEEN  wifi'), line)
        self.assertIn('Flock-A1B2C3', line)
        self.assertIn('Flock/flock ssid/high', line)

    def test_an_unnamed_sighting_says_so_without_a_verdict(self):
        unknown = esp_sensor.sighting('{"k":"wifi","mac":"aa:bb:cc:dd:ee:ff",'
                                     '"ssid":"CoffeeShop","ch":1,"rssi":-80,"ft":"beacon"}')
        self.assertTrue(esp_sensor.describe(unknown).endswith('-'))

    def test_a_boot_line_names_the_board_and_its_channels(self):
        line = esp_sensor.describe(esp_sensor.sighting(BOOT))
        self.assertTrue(line.startswith('BOOT'), line)
        self.assertIn('f4:2d:c9:8a:c3:ac', line)
        self.assertNotIn('None', line)

    def test_a_heartbeat_shows_the_channel_it_is_sitting_on(self):
        self.assertIn('channel 11', esp_sensor.describe(esp_sensor.sighting(BEAT)))


class Stream(unittest.TestCase):
    def test_noise_between_sightings_is_skipped(self):
        stream = ['\n', 'garbage\n', PROBE + '\n', '   \n', BATTERY + '\n']
        self.assertEqual([record['kind'] for record in esp_sensor.sightings(stream)],
                         ['wifi', 'ble'])

    def test_a_record_keeps_the_naming_that_was_used_for_it(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'sensor.jsonl'
            esp_sensor.append(path, esp_sensor.sighting(PROBE))
            esp_sensor.append(path, esp_sensor.sighting(SPEAKER))
            first, second = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual(first['vendor'], 'Flock')
            self.assertEqual(first['confidence'], 'high')
            self.assertEqual(first['reason'], 'flock ssid')
            self.assertEqual(first['ssid'], 'Flock-A1B2C3')
            self.assertIsNone(second['vendor'])
            self.assertIn('time', first)

    def test_hits_quiets_the_console_but_the_record_keeps_everything(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'drive.jsonl'
            stream = io.StringIO(PROBE + '\n' + SPEAKER + '\n')
            original = esp_sensor.sys.stdin
            esp_sensor.sys.stdin = stream
            try:
                shown = io.StringIO()
                with contextlib.redirect_stdout(shown):
                    esp_sensor.main(['--port', '-', '--hits', '--record', str(path)])
            finally:
                esp_sensor.sys.stdin = original
            self.assertEqual(len(shown.getvalue().strip().splitlines()), 1)
            rows = [json.loads(line) for line in path.read_text().splitlines()]
            self.assertEqual([row['kind'] for row in rows], ['wifi', 'ble'])


class Following(unittest.TestCase):
    def test_a_dropped_port_is_reopened_instead_of_ending_the_run(self):
        attempts = []

        def fake_read_lines(path, baud=None):
            attempts.append(path)
            if len(attempts) == 1:
                raise OSError(6, 'Device not configured')
            yield PROBE

        waits = []
        original = esp_sensor.read_lines
        esp_sensor.read_lines = fake_read_lines
        try:
            got = esp_sensor.follow('/dev/fake', sleep=waits.append)
            first = next(got)
        finally:
            esp_sensor.read_lines = original
        self.assertEqual(json.loads(first)['k'], 'wifi')
        self.assertEqual(attempts, ['/dev/fake', '/dev/fake'])
        self.assertEqual(waits, [1.0])

class Port(unittest.TestCase):
    def test_lines_come_out_of_a_real_device_node(self):
        master, slave = os.openpty()
        try:
            os.write(master, (PROBE + '\r\n').encode())
            lines = esp_sensor.read_lines(os.ttyname(slave))
            try:
                first = next(lines)
            finally:
                lines.close()
        finally:
            os.close(master)
            os.close(slave)
        record = esp_sensor.sighting(first)
        self.assertEqual(record['ssid'], 'Flock-A1B2C3')
        self.assertEqual(record['channel'], 6)


if __name__ == '__main__':
    unittest.main()
