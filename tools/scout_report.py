"""Read a drive back and say what the board heard.

A Scout drive is a JSONL file of everything the two radios saw, in the same
shape the cable prints, so the naming here is `camera_signatures`, the same
table the live reader uses. The clock in the file counts milliseconds since the
board booted, so a session is the run between two boots and every time below is
minutes and seconds into that run.

    python3 scout_report.py ~/drive.jsonl
    python3 scout_report.py ~/drive.jsonl --around 60

`--around` adds the sightings either side of each named hit, which is what says
whether the hit stood alone or sat in a crowd of the same vendor's radios.
"""

import argparse
import collections
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import camera_signatures
import esp_sensor

# The company ids the table knows, so a report can print Xuntong instead of a
# bare hex number. Anything else stays a number, which is still worth ranking.
NAMES = {value: vendor for value, vendor, _, _ in camera_signatures.COMPANY}

# Labels only, not vendor rules: enough of the common Bluetooth SIG ids to make
# the ranking readable. The table stays the one place that decides what is a
# camera.
LABELS = {
    0x004c: 'Apple',
    0x0006: 'Microsoft',
    0x0075: 'Samsung',
    0x00e0: 'Google',
    0x01a9: 'Canon',
    0x02e3: 'beacon',
}


def label(value):
    if value in NAMES:
        return NAMES[value]
    return LABELS.get(value, 'unknown')


# The pack's serial in the manufacturer payload, which is the documented way to
# say that a Xuntong advertisement is a Flock battery and not some other module.
SERIAL = re.compile(r'TN\d{8,}')
# After a 2025 firmware change the pack names itself with the serial alone, so a
# ten digit name is a hint and never a verdict: phones use such names too.
TEN_DIGITS = re.compile(r'^\d{10}$')


def payload(text):
    """The manufacturer bytes as printable text, or empty when there are none."""
    try:
        raw = bytes.fromhex(text or '')
    except (TypeError, ValueError):
        return ''
    return ''.join(chr(byte) if 0x20 <= byte < 0x7f else '.' for byte in raw)


def serial_of(row):
    """The `TN` serial a battery pack put in its manufacturer data, if any."""
    found = SERIAL.search(payload(row.get('md')))
    return found.group(0) if found else None


def sessions(rows):
    """The sightings split at each boot, since the clock restarts there."""
    out = []
    current = []
    for row in rows:
        if row.get('kind') == 'boot':
            if current:
                out.append(current)
            current = []
        if row.get('kind') in ('boot', 'beat'):
            continue
        current.append(row)
    if current:
        out.append(current)
    return out


def clock(milliseconds):
    """Seconds into a run, as a readable duration."""
    seconds = int((milliseconds or 0) / 1000)
    return '%d:%02d' % (seconds // 60, seconds % 60)


def name_of(row):
    """The words the sighting carried, whichever radio it came from."""
    return row.get('ssid') or row.get('name') or '-'


def verdict(row):
    """The table's answer for a sighting, asked again rather than trusted.

    A file may carry its own `conf`/`vendor`, but the table is the single copy of
    the rules, so a corrected table re-reads an old drive better.
    """
    return camera_signatures.classify(ssid=row.get('ssid') or '', name=row.get('name') or '',
                                      mac=row.get('mac') or '', company=row.get('company'))


def report_session(number, rows):
    print()
    if not rows:
        print('session %d: nothing but a boot' % number)
        return
    seen = [row['seen'] for row in rows if row.get('seen') is not None]
    span = (max(seen) - min(seen)) / 1000.0 if seen else 0.0
    kinds = collections.Counter(row['kind'] for row in rows)
    print('session %d: %d sightings over %.1f min (wifi %d, ble %d, drone %d, cell %d, '
          'stingray %d)'
          % (number, len(rows), span / 60.0, kinds['wifi'], kinds['ble'], kinds['drone'],
             kinds['cell'], kinds['stingray']))

    stingrays = [row for row in rows if row['kind'] == 'stingray']
    if stingrays:
        print('  stingrays %d Rayhunter alert%s'
              % (len(stingrays), '' if len(stingrays) == 1 else 's'))
        for row in stingrays[:20]:
            print('    %8s  %s'
                  % (clock(row['seen']), (row.get('level') or '-').upper()))
        if len(stingrays) > 20:
            print('    ... %d more in the file' % (len(stingrays) - 20))

    cells = [row for row in rows if row['kind'] == 'cell']
    if cells:
        print('  cells     %d new cell%s' % (len(cells), '' if len(cells) == 1 else 's'))
        for row in cells[:20]:
            print('    %8s  CH %-5s ECI %s'
                  % (clock(row['seen']), row.get('channel') or '-', row.get('frame') or '-'))
        if len(cells) > 20:
            print('    ... %d more in the file' % (len(cells) - 20))

    drones = [row for row in rows if row['kind'] == 'drone']
    if drones:
        aircraft = len(set(row['mac'] for row in drones))
        print('  drones    %d messages from %d aircraft' % (len(drones), aircraft))
        for row in drones[:8]:
            where = ('%.5f,%.5f' % (row['lat'], row['lon'])
                     if row.get('lat') is not None and row.get('lon') is not None else '-')
            altitude = ('%s m' % row['alt_m']) if row.get('alt_m') is not None else '-'
            pilot = ('%.5f,%.5f' % (row['operator_lat'], row['operator_lon'])
                     if row.get('operator_lat') is not None
                     and row.get('operator_lon') is not None else '-')
            print('    %8s  %-18s %4s dBm  %-4s %-19s %-19s alt %-8s pilot %s'
                  % (clock(row['seen']), row['mac'], row.get('rssi') or '-',
                     row.get('frame') or '-', name_of(row), where, altitude, pilot))

    frames = collections.Counter(row['frame'] for row in rows if row['kind'] == 'wifi')
    if frames:
        print('  frames    %s' % ', '.join('%s %d' % pair for pair in frames.most_common()))
    channels = collections.Counter(row['channel'] for row in rows if row['kind'] == 'wifi')
    if channels:
        print('  channels  %s' % ', '.join('%s:%d' % pair for pair in sorted(channels.items())))

    addresses = collections.Counter(row['mac'] for row in rows if row['mac'])
    repeats = sum(1 for count in addresses.values() if count > 1)
    print('  addresses %d, %d heard more than once' % (len(addresses), repeats))

    known = []
    for row in rows:
        confidence, vendor, reason = verdict(row)
        if vendor:
            known.append((row, confidence, vendor, reason))
    hits = [entry for entry in known if entry[1] == 'high']
    if hits:
        print('  named     %d at high confidence' % len(hits))
        for row, confidence, vendor, reason in hits:
            print('    %8s  %-18s %4s dBm  %-4s %-14s %s  %s'
                  % (clock(row['seen']), row['mac'], row.get('rssi') or '-', row['kind'],
                     'ch %s' % (row['channel'] if row['kind'] == 'wifi' else '-'),
                     vendor, reason))
            if name_of(row) != '-':
                print('    %8s  carries "%s"' % ('', name_of(row)))
            serial = serial_of(row)
            if serial:
                print('    %8s  serial %s' % ('', serial))
            data = payload(row.get('md'))
            if data:
                print('    %8s  data "%s"' % ('', data))
    else:
        print('  named     none at high confidence')

    weaker = [entry for entry in known if entry[1] != 'high']
    if weaker:
        print('  possibly  %d at medium confidence' % len(weaker))
        for row, confidence, vendor, reason in weaker[:20]:
            print('    %8s  %-18s %4s dBm  %-4s %s  %s'
                  % (clock(row['seen']), row['mac'], row.get('rssi') or '-', row['kind'],
                     vendor, reason))
        if len(weaker) > 20:
            print('    ... %d more in the file' % (len(weaker) - 20))
    else:
        print('  possibly  none at medium confidence')

    serials = [row for row in rows if TEN_DIGITS.match(row.get('name') or '')]
    if serials:
        print('  serials   %d named by ten digits, the pack form after the 2025 change'
              % len(serials))
        for row in serials[:10]:
            print('    %8s  %-18s %4s dBm  0x%04x  %s'
                  % (clock(row['seen']), row['mac'], row.get('rssi') or '-',
                     row.get('company') or 0, row.get('name')))

    print('  busiest ssids')
    ssids = collections.Counter(row['ssid'] for row in rows if row.get('ssid'))
    for ssid, count in ssids.most_common(8):
        print('    %3d  %s' % (count, ssid))
    if not ssids:
        print('    none')

    print('  bluetooth manufacturers')
    companies = collections.Counter(row['company'] for row in rows
                                   if row['kind'] == 'ble' and row.get('company') is not None)
    for value, count in companies.most_common(8):
        print('    %3d  0x%04x  %s' % (count, value, label(value)))
    if not companies:
        print('    none')


def _level(entry):
    """The level the table gives a sighting, ignoring anything the file says.

    A file from an older build may carry its own verdict, but the table is the
    single copy of the rules, so it is asked again.
    """
    row = entry[0]
    confidence, _, _ = verdict(row)
    return confidence


def around(rows, seconds):
    """The sightings either side of each high-confidence hit."""
    marks = []
    for row in rows:
        confidence, vendor, reason = verdict(row)
        if confidence == 'high' and row.get('seen') is not None:
            marks.append(row['seen'])
    for mark in marks:
        print()
        print('  %s either side of the hit at %s' % (seconds, clock(mark)))
        for row in rows:
            if row.get('seen') is None or abs(row['seen'] - mark) > seconds * 1000:
                continue
            confidence, vendor, reason = verdict(row)
            where = '%+6.1f s' % ((row['seen'] - mark) / 1000.0)
            print('    %s  %-4s %-18s %4s dBm  %-14s %s'
                  % (where, row['kind'], row['mac'], row.get('rssi') or '-',
                     (row['ssid'] or row['name'] or '-')[:14],
                     ('%s %s' % (vendor, reason)) if vendor else ''))


def read(path):
    """Every sighting in the file the sensor reader understands."""
    rows = []
    for line in Path(path).read_text(errors='replace').splitlines():
        line = line.strip()
        if not line.startswith('{'):
            continue
        try:
            text = json.loads(line)
        except ValueError:
            continue
        record = esp_sensor.sighting(line)
        if record is None:
            continue
        if text.get('name') or text.get('ssid'):
            record['name'] = text.get('name') or ''
            record['ssid'] = text.get('ssid') or ''
        rows.append(record)
    return rows


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('path', help='a drive file from scout_pull.py')
    parser.add_argument('--around', type=int, default=0,
                        help='also print this many seconds either side of a hit')
    options = parser.parse_args(argv)

    rows = read(options.path)
    if not rows:
        print('%s holds no sightings' % options.path)
        return 1
    groups = sessions(rows)
    print('%s: %d sightings in %d session%s'
          % (options.path, len(rows), len(groups), '' if len(groups) == 1 else 's'))
    for number, group in enumerate(groups, 1):
        report_session(number, group)
        if options.around:
            around(group, options.around)
    return 0


if __name__ == '__main__':
    sys.exit(main())
