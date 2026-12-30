"""The Scout firmware mirrors part of the signature table, so check it agrees.

`src/main.cpp` carries its own copy of the Flock rules because the little
board has no host to ask. A copy drifts, so the firmware keeps a table of
samples that it checks itself at boot, and this test reads that same table and
requires `camera_signatures.classify` to reach the same answer. A rule that
moves on one side and not the other fails here instead of on a drive.

The access point prefixes are checked the same way, against the OUI table.
"""

import os
import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import camera_signatures
import remote_id

SOURCE = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                      'src', 'main.cpp')

LEVELS = {'Quiet': 0, 'Medium': 1, 'High': 2}
CONFIDENCE = {'medium': 1, 'high': 2}

SAMPLE = re.compile(r'\{\s*"((?:[^"\\]|\\.)*)",\s*"((?:[^"\\]|\\.)*)",\s*(-?(?:0x[0-9a-fA-F]+|\d+)),\s*'
                    r'"([^"]*)",\s*k(Quiet|Medium|High)\s*\}')
OUI = re.compile(r'\{\s*"([0-9a-f]{2}:[0-9a-f]{2}:[0-9a-f]{2})",\s*k(Quiet|Medium|High),\s*"([^"]*)"\s*\}')
RID = re.compile(r'\{\s*"([0-9a-f]+)",\s*"([^"]*)",\s*"([^"]*)",\s*"([^"]*)",\s*'
                 r'(-?\d+),\s*(-?\d+),\s*(-?\d+),\s*(-?\d+),\s*(-?\d+),\s*(-?\d+),\s*'
                 r'(-?\d+),\s*(-?\d+),\s*(-?\d+)\s*\}', re.S)


def region(text, opener):
    start = text.index(opener)
    return text[start:text.index('};', start)]


def samples():
    with open(SOURCE) as handle:
        text = handle.read()
    found = []
    for ssid, name, company, mac, level in SAMPLE.findall(region(text, 'const Sample kSamples[] = {')):
        found.append((ssid.replace('\\"', '"'), name.replace('\\"', '"'),
                      None if int(company, 0) < 0 else int(company, 0), mac, LEVELS[level]))
    return found


def prefixes():
    with open(SOURCE) as handle:
        text = handle.read()
    return [(prefix, LEVELS[level], why)
            for prefix, level, why in OUI.findall(region(text, 'const Oui kOuis[] = {'))]


def rid_samples():
    with open(SOURCE) as handle:
        text = handle.read()
    return [(payload, uas, description, operator_id, *map(int, numbers))
            for payload, uas, description, operator_id, *numbers in
            RID.findall(region(text, 'const RidSample kRidSamples[] = {'))]


class Samples(unittest.TestCase):
    def test_the_firmware_still_has_a_sample_table_to_read(self):
        self.assertGreaterEqual(len(samples()), 15)

    def test_the_firmware_and_the_table_reach_the_same_answer(self):
        for ssid, name, company, mac, level in samples():
            with self.subTest(ssid=ssid, name=name, mac=mac, company=company):
                confidence, vendor, _ = camera_signatures.classify(ssid=ssid, name=name, mac=mac,
                                                                   company=company)
                self.assertEqual(LEVELS.get('Quiet', 0) if confidence is None else CONFIDENCE[confidence],
                                 level)
                if level:
                    self.assertEqual(vendor, 'Flock')

    def test_a_plain_network_stays_quiet(self):
        # The sample table is only useful if it also carries networks that are
        # not cameras, or a rule that matched everything would still pass.
        self.assertTrue(any(level == 0 for _, _, _, _, level in samples()))

    def test_medium_is_kept_apart_from_high(self):
        # A network that mentions the vendor must not take the screen, which is
        # the difference between the two tiers and the reason both are listed.
        self.assertTrue(any(level == 1 for _, _, _, _, level in samples()))


class Prefixes(unittest.TestCase):
    def test_every_prefix_the_firmware_knows_is_in_the_table(self):
        table = {entry: (vendor, LEVELS['High' if confidence == 'high' else 'Medium'])
                 for entry, vendor, _, confidence in camera_signatures.OUI}
        found = prefixes()
        self.assertGreaterEqual(len(found), 30)
        for prefix, level, why in found:
            with self.subTest(prefix=prefix):
                self.assertIn(prefix, table)
                vendor, known = table[prefix]
                self.assertEqual(vendor, 'Flock')
                self.assertEqual(known, level)

    def test_the_camera_prefix_alone_is_high(self):
        # Flock's own IEEE registration is the one prefix that names a camera,
        # so it is the one the firmware is allowed to light up for.
        high = [prefix for prefix, level, _ in prefixes() if level == 2]
        self.assertEqual(high, ['b4:1e:52'])


class RemoteId(unittest.TestCase):
    def test_the_firmware_rid_samples_are_a_pack_and_a_single_message(self):
        samples = rid_samples()
        self.assertGreaterEqual(len(samples), 2)
        self.assertEqual([len(item[0]) // 2 for item in samples], [153, 25, 25, 25, 25, 25])
        self.assertEqual(len(remote_id.unpack(bytes.fromhex(samples[0][0]))), 6)
        self.assertEqual(len(remote_id.unpack(bytes.fromhex(samples[1][0]))), 1)

    def test_the_firmware_rid_expectations_match_the_python_parser(self):
        for payload, uas, description, operator_id, lat, lon, operator_lat, \
                operator_lon, alt, height, speed, heading, vertical in rid_samples():
            with self.subTest(uas=uas):
                messages = remote_id.unpack(bytes.fromhex(payload))
                merged = {}
                for message in messages:
                    entry = remote_id.read(message)
                    self.assertIsNotNone(entry)
                    for key, value in entry.items():
                        if key != 'kind' and value is not None:
                            merged[key] = value
                if uas:
                    self.assertEqual(merged.get('uas_id'), uas)
                    self.assertEqual((merged.get('ua_type'), merged.get('id_type')),
                                     ('multirotor', 'serial'))
                if description:
                    self.assertEqual(merged.get('description'), description)
                if operator_id:
                    self.assertEqual(merged.get('operator_id'), operator_id)
                if lat != -2147483648:
                    self.assertEqual(round(merged['lat'] * 1e7), lat)
                    self.assertEqual(round(merged['lon'] * 1e7), lon)
                if alt >= 0:
                    self.assertEqual(merged.get('alt_m'), alt * 0.5 - 1000)
                    self.assertEqual(merged.get('height_m'), height * 0.5 - 1000)
                if speed >= 0:
                    self.assertAlmostEqual(merged.get('speed_mps'), speed * 0.25)
                    self.assertEqual(merged.get('heading'), heading)
                    self.assertAlmostEqual(merged.get('vertical_mps'), vertical * 0.5)
                if operator_lat != -2147483648:
                    self.assertEqual(round(merged['operator_lat'] * 1e7), operator_lat)
                    self.assertEqual(round(merged['operator_lon'] * 1e7), operator_lon)


if __name__ == '__main__':
    unittest.main()
