import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import remote_id

ADDRESS = 'c8:f0:19:34:88:a4'
CAPTURE = '''\
      LE Extended Advertising Report (0x0d)
        Num reports: 1
        Entry 0
          Event type: 0x0013
          Address type: Random (0x01)
          Address: C8:F0:19:34:88:A4 (Static)
          Primary PHY: LE 1M
          RSSI: -82 dBm (0xae)
          Data length: 0x06
        02 01 04 02 0a f8                                ......          \n\
@ MGMT Event: Device Found (0x0012) plen 31  {0x0001} [hci1]
        LE Address: C8:F0:19:34:88:A4 (Static)
        RSSI: -82 dBm (0xae)
        Data length: 17
        Flags: 0x04
'''


def ad(kind, value):
    """One advertising structure, with its own length byte."""
    return bytes((len(value) + 1, kind)) + value


def rid(message, counter=0):
    """One payload carrying a single Remote ID message."""
    return ad(0x16, remote_id.RID_UUID + bytes((0x0D, counter)) + message)


def basic(serial='1581F5BKD225F00A0A1', ua=2, identity=1):
    body = bytes((0x02 | 0 << 4, identity << 4 | ua))
    body += serial.encode().ljust(20, b'\x00')
    return body + b'\x00' * 3


def location(lat=40.2971, lon=-111.7443, baro=2200, height=2200, direction=90,
             speed=40, vertical=4, flags=0):
    body = bytes((0x12, flags, direction, speed, vertical))
    body += round(lat * 1e7).to_bytes(4, 'little', signed=True)
    body += round(lon * 1e7).to_bytes(4, 'little', signed=True)
    body += baro.to_bytes(2, 'little') + baro.to_bytes(2, 'little')
    body += height.to_bytes(2, 'little')
    return body + b'\x00' * 6


def system(lat=40.2975, lon=-111.7440):
    body = bytes((0x42, 0))
    body += round(lat * 1e7).to_bytes(4, 'little', signed=True)
    body += round(lon * 1e7).to_bytes(4, 'little', signed=True)
    return body + b'\x00' * 15


def pack(*messages):
    body = bytes((0xF2, 25, len(messages)))
    return body + b''.join(message for message in messages)


class Capture(unittest.TestCase):
    def test_the_address_signal_and_bytes_come_out_of_the_dump(self):
        rows = list(remote_id.reports(CAPTURE))
        self.assertEqual(len(rows), 1)
        address, level, data = rows[0]
        self.assertEqual(address, ADDRESS)
        self.assertEqual(level, -82)
        self.assertEqual(data.hex(), '020104020af8')

    def test_a_management_event_after_a_report_is_not_a_second_report(self):
        # The device-found event repeats the address and a length of its own,
        # and it has no hex dump, so a naive reader invents a payload.
        self.assertEqual(len(list(remote_id.reports(CAPTURE * 2))), 2)

    def test_a_hex_dump_longer_than_one_line_is_joined(self):
        line = '        11 22 33 44 55 66 77 88 99 aa bb cc dd ee ff 00    ' \
               '............... \n'
        self.assertEqual(len(remote_id.hexbytes(line)), 16)

    def test_a_line_that_is_not_a_dump_yields_nothing(self):
        self.assertEqual(remote_id.hexbytes('        Flags: 0x04'), b'')


class Parsing(unittest.TestCase):
    def test_a_basic_id_names_the_drone(self):
        found = remote_id.messages(rid(basic()))
        self.assertEqual(len(found), 1)
        entry = remote_id.read(found[0])
        self.assertEqual(entry['kind'], 'basic')
        self.assertEqual(entry['uas_id'], '1581F5BKD225F00A0A1')
        self.assertEqual(entry['ua_type'], 'multirotor')
        self.assertEqual(entry['id_type'], 'serial')

    def test_a_location_is_metres_and_degrees(self):
        message = remote_id.messages(rid(location()))[0]
        entry = remote_id.read(message)
        self.assertAlmostEqual(entry['lat'], 40.2971, places=5)
        self.assertAlmostEqual(entry['lon'], -111.7443, places=5)
        self.assertAlmostEqual(entry['alt_m'], 100.0)
        self.assertAlmostEqual(entry['height_m'], 100.0)
        self.assertEqual(entry['heading'], 90)
        self.assertAlmostEqual(entry['speed_mps'], 10.0)
        self.assertAlmostEqual(entry['vertical_mps'], 2.0)

    def test_a_multiplier_flag_moves_the_speed_scale(self):
        message = remote_id.messages(rid(location(speed=40, flags=0x01)))[0]
        self.assertAlmostEqual(remote_id.read(message)['speed_mps'], 93.75)

    def test_a_system_message_gives_the_pilot_position(self):
        message = remote_id.messages(rid(system()))[0]
        entry = remote_id.read(message)
        self.assertAlmostEqual(entry['operator_lat'], 40.2975, places=5)
        self.assertAlmostEqual(entry['operator_lon'], -111.7440, places=5)

    def test_an_empty_altitude_is_not_minus_one_thousand_metres(self):
        message = remote_id.messages(rid(location(baro=0, height=0)))[0]
        entry = remote_id.read(message)
        self.assertIsNone(entry['alt_m'])
        self.assertIsNone(entry['height_m'])

    def test_a_message_pack_carries_several_messages(self):
        found = remote_id.messages(rid(pack(basic(), location(), system())))
        self.assertEqual([remote_id.read(item)['kind'] for item in found],
                         ['basic', 'location', 'system'])

    def test_a_bare_pack_is_unpacked_without_the_ble_header(self):
        found = remote_id.unpack(pack(basic(), location()))
        self.assertEqual(len(found), 2)
        self.assertEqual(remote_id.read(found[0])['uas_id'], '1581F5BKD225F00A0A1')

    def test_an_empty_pack_is_empty(self):
        self.assertEqual(remote_id.unpack(b''), [])
        self.assertEqual(remote_id.unpack(bytes((0xF2, 25, 0))), [])

    def test_advertising_that_is_not_remote_id_is_ignored(self):
        other = ad(0xFF, b'\x4c\x00' + b'\x00' * 20)
        self.assertEqual(remote_id.messages(other), [])

    def test_the_application_code_and_counter_are_skipped(self):
        # Every payload starts with 0x0D and a counter, and reading the counter
        # as part of the message shifts the serial by two characters.
        found = remote_id.messages(rid(basic(), counter=0x2a))
        self.assertEqual(remote_id.read(found[0])['uas_id'], '1581F5BKD225F00A0A1')

    def test_a_service_data_block_without_a_full_message_is_ignored(self):
        self.assertEqual(remote_id.messages(rid(b'\x02\x01\x04')), [])


class Sightings(unittest.TestCase):
    def dump(self, *payloads, level=-70):
        data = b''.join(payloads)
        lines = ['          Address: C8:F0:19:34:88:A4 (Static)',
                 '          RSSI: %d dBm (0xae)' % level,
                 '          Data length: 0x%02x' % len(data)]
        for start in range(0, len(data), 16):
            chunk = data[start:start + 16]
            lines.append('        ' + ' '.join('%02x' % byte for byte in chunk).ljust(47))
        return '\n'.join(lines) + '\n'

    def test_two_advertisements_merge_into_one_drone(self):
        rows = remote_id.drones(self.dump(rid(basic()), rid(location())))
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['mac'], ADDRESS)
        self.assertEqual(rows[0]['uas_id'], '1581F5BKD225F00A0A1')
        self.assertAlmostEqual(rows[0]['lat'], 40.2971, places=5)
        self.assertEqual(rows[0]['signal'], -70)
        self.assertEqual(rows[0]['seen'], ['basic', 'location'])

    def test_a_capture_without_a_drone_is_empty(self):
        self.assertEqual(remote_id.drones(CAPTURE), [])

    def test_bluetooth_and_wifi_sightings_merge_on_the_address(self):
        # The same drone can broadcast on both radios. The stronger report sets
        # the signal and the message only one radio heard is still kept.
        ble = [{'mac': 'C8:F0:19:34:88:A4', 'signal': -80, 'uas_id': '1581F5BKD225F00A0A1',
                'seen': ['basic']}]
        wifi = [{'mac': 'c8:f0:19:34:88:a4', 'signal': -55,
                 'lat': 40.2971, 'lon': -111.7443, 'seen': ['location']},
                {'mac': 'aa:bb:cc:dd:ee:ff', 'signal': -70}]
        rows = remote_id.combine(ble, wifi)
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]['uas_id'], '1581F5BKD225F00A0A1')
        self.assertEqual(rows[0]['signal'], -55)
        self.assertAlmostEqual(rows[0]['lat'], 40.2971)
        self.assertEqual(rows[0]['seen'], ['basic', 'location'])


def dump(data, level=-61):
    """One advertising report holding the given bytes, as btmon prints it."""
    return ('      LE Advertising Report (0x02)\n'
            '          Address: C8:F0:19:34:88:A4 (Static)\n'
            '          RSSI: %d dBm (0xc3)\n'
            '          Data length: 0x%02x\n'
            '        %s\n' % (level, len(data), ' '.join('%02x' % byte for byte in data)))


class Manufacturer(unittest.TestCase):
    def test_the_company_id_comes_out_of_the_payload(self):
        report = dump(ad(0x01, b'\x06') + ad(0xFF, b'\xc8\x09' + b'\xaa\xbb'))
        self.assertEqual(list(remote_id.companies(report)), [(ADDRESS, -61, 0x09c8)])

    def test_the_id_is_read_little_endian(self):
        report = dump(ad(0xFF, b'\x4c\x00'))
        self.assertEqual(list(remote_id.companies(report))[0][2], 0x004c)

    def test_advertising_without_a_manufacturer_block_yields_nothing(self):
        self.assertEqual(list(remote_id.companies(dump(ad(0x09, b'Test')))), [])

    def test_a_block_too_short_for_an_id_is_not_a_maker(self):
        self.assertEqual(list(remote_id.companies(dump(ad(0xFF, b'\xc8')))), [])

    def test_one_report_gives_the_id_of_its_first_block(self):
        report = dump(ad(0xFF, b'\xc8\x09') + ad(0xFF, b'\x4c\x00'))
        self.assertEqual([row[2] for row in remote_id.companies(report)], [0x09c8])


if __name__ == '__main__':
    unittest.main()


class MalformedPacks(unittest.TestCase):
    def test_incomplete_headers_and_bodies_are_rejected(self):
        for payload in (b'\xf0', b'\xf0\x19', b'\xf0\x19\x01',
                        b'\xf0\x19\x02' + basic()):
            with self.subTest(payload=payload):
                self.assertEqual(remote_id.unpack(payload), [])
                self.assertEqual(remote_id.messages(rid(payload)), [])
