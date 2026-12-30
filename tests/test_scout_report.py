import contextlib
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import scout_report

BOOT = '{"k":"boot","chip":"ESP32-D0WD-V3","mac":"70:4b:ca:27:1e:30","selftest":"15/15"}'
BEAT = '{"k":"beat","t":15000,"ch":6,"heap":115000,"hits":0,"wifi":4,"ble":3,"free":2000000}'
PROBE = ('{"k":"wifi","t":2000,"ch":1,"rssi":-70,"ft":"probe","mac":"aa:bb:cc:dd:ee:ff",'
         '"ssid":"HomeSweetHome"}')
FLOCK_WIFI = ('{"k":"wifi","t":3000,"ch":6,"rssi":-60,"ft":"beacon","mac":"b4:1e:52:11:22:33",'
              '"ssid":"Flock-1A2B3C"}')
BATTERY = ('{"k":"ble","t":690263,"addr":"89:c9:5a:30:3a:e9","rssi":-97,"co":"09c8",'
           '"name":"3970059068","vendor":"Flock","conf":"high"}')
CROWD = '{"k":"ble","t":691000,"addr":"45:69:e1:e3:fb:26","rssi":-95,"co":"004c"}'
DRONE = ('{"k":"drone","t":4000,"src":"ble","mac":"c8:f0:19:34:88:a4","rssi":-62,'
         '"uas_id":"1581F5BKD225F00A0A1","lat":40.2971,"lon":-73.9857,"alt_m":500.0,'
         '"operator_lat":40.3,"operator_lon":-74.0}')
CELL = '{"k":"cell","t":5000,"arfcn":675,"eci":"d816a0d0"}'
STINGRAY = '{"k":"stingray","t":5100,"level":"high"}'


def drive(*lines):
    handle = tempfile.NamedTemporaryFile('w', suffix='.jsonl', delete=False)
    handle.write('\n'.join(lines) + '\n')
    handle.close()
    return handle.name


class Reading(unittest.TestCase):
    def test_a_boot_starts_a_new_session_because_the_clock_restarts(self):
        rows = scout_report.read(drive(BOOT, PROBE, BATTERY, BOOT, CROWD))
        groups = scout_report.sessions(rows)
        self.assertEqual(len(groups), 2)
        self.assertEqual([row['mac'] for row in groups[1]], ['45:69:e1:e3:fb:26'])

    def test_a_beat_is_not_a_sighting_but_it_does_not_split_the_session(self):
        rows = scout_report.read(drive(BOOT, PROBE, BEAT, BATTERY))
        groups = scout_report.sessions(rows)
        self.assertEqual(len(groups), 1)
        self.assertEqual(len(groups[0]), 2)

    def test_a_truncated_line_is_skipped_without_losing_the_rest(self):
        path = drive(BOOT, PROBE, '{"k":"wifi","t":9,"mac":"aa', BATTERY)
        rows = scout_report.read(path)
        self.assertEqual([row['kind'] for row in rows], ['boot', 'wifi', 'ble'])

    def test_the_address_a_hit_was_heard_on_is_the_one_reported(self):
        rows = scout_report.read(drive(BOOT, PROBE, BATTERY))
        confidence, vendor, reason = scout_report.verdict(rows[2])
        self.assertEqual((confidence, vendor, reason), ('high', 'Flock', 'battery ble company'))


class Printing(unittest.TestCase):
    def run_report(self, path, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            scout_report.main([path, *extra])
        return out.getvalue()

    def test_a_drone_line_is_kept_and_printed_with_its_pilot_position(self):
        rows = scout_report.read(drive(BOOT, PROBE, DRONE))
        self.assertEqual([row['kind'] for row in rows], ['boot', 'wifi', 'drone'])
        text = self.run_report(drive(BOOT, DRONE))
        self.assertIn('1 messages from 1 aircraft', text)
        self.assertIn('1581F5BKD225F00A0A1', text)
        self.assertIn('40.29710,-73.98570', text)
        self.assertIn('alt 500.0 m', text)
        self.assertIn('pilot 40.30000,-74.00000', text)

    def test_a_cell_line_is_listed_with_channel_and_cell_identity(self):
        rows = scout_report.read(drive(BOOT, PROBE, CELL))
        self.assertEqual([row['kind'] for row in rows], ['boot', 'wifi', 'cell'])
        text = self.run_report(drive(BOOT, PROBE, CELL))
        self.assertIn('cells     1 new cell', text)
        self.assertIn('CH 675', text)
        self.assertIn('ECI d816a0d0', text)
        self.assertIn('0:05', text)

    def test_a_stingray_line_is_listed_with_its_level(self):
        rows = scout_report.read(drive(BOOT, PROBE, STINGRAY))
        self.assertEqual([row['kind'] for row in rows], ['boot', 'wifi', 'stingray'])
        text = self.run_report(drive(BOOT, PROBE, STINGRAY))
        self.assertIn('stingrays 1 Rayhunter alert', text)
        self.assertIn('HIGH', text)
        self.assertIn('0:05', text)

    def test_a_hit_is_printed_with_its_time_rssi_and_name(self):
        path = drive(BOOT, PROBE, BATTERY, CROWD)
        text = self.run_report(path)
        self.assertIn('11:30', text)
        self.assertIn('-97 dBm', text)
        self.assertIn('3970059068', text)
        self.assertIn('battery ble company', text)

    def test_a_flock_ssid_is_named_at_high_confidence(self):
        text = self.run_report(drive(BOOT, FLOCK_WIFI))
        self.assertIn('flock ssid', text)
        self.assertIn('high confidence', text)

    def test_nothing_named_says_so_rather_than_printing_an_empty_table(self):
        text = self.run_report(drive(BOOT, PROBE))
        self.assertIn('none at high confidence', text)

    def test_around_prints_the_neighbours_of_a_hit(self):
        text = self.run_report(drive(BOOT, PROBE, BATTERY, CROWD), '--around', '60')
        self.assertIn('either side of the hit', text)
        self.assertIn('45:69:e1:e3:fb:26', text)

    def test_the_pack_serial_is_read_out_of_the_manufacturer_data(self):
        row = {'md': 'd8a0d89f4a5e2030502a' + 'TN72023022000771'.encode().hex()}
        self.assertEqual(scout_report.serial_of(row), 'TN72023022000771')

    def test_a_serial_is_printed_next_to_the_hit_that_carried_it(self):
        with_serial = BATTERY.replace('"conf":"high"}', '"conf":"high",'
                                     '"md":"d8a0d89f4a5e2030502a' +
                                     'TN72023022000771'.encode().hex() + '"}')
        text = self.run_report(drive(BOOT, with_serial))
        self.assertIn('serial TN72023022000771', text)

    def test_a_bare_ten_digit_name_is_listed_as_a_candidate_not_a_verdict(self):
        unnamed = ('{"k":"ble","t":5000,"addr":"11:22:33:44:55:66","rssi":-80,'
                   '"co":"004c","name":"0102000000"}')
        text = self.run_report(drive(BOOT, unnamed))
        self.assertIn('named by ten digits', text)
        self.assertIn('0102000000', text)
        self.assertIn('none at high confidence', text)

    def test_an_empty_file_says_so(self):
        path = drive()
        text = self.run_report(path)
        self.assertIn('holds no sightings', text)


if __name__ == '__main__':
    unittest.main()
