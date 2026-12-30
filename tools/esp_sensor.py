"""Read the sensor board's sightings and name what it heard.

The board prints one JSON line per new address: an SSID from a probe request or
a beacon, or a Bluetooth name and manufacturer id. It deliberately carries no
signature table, so the naming happens here against `camera_signatures`, which
stays the only copy of the vendor rules.

    python3 esp_sensor.py --port /dev/cu.usbserial-0001
    python3 esp_sensor.py --record ~/flock-sensor.jsonl --hits
    cat /dev/cu.usbserial-0001 | python3 esp_sensor.py

Only sightings the table knows are written with a vendor. Everything the radios
hear is kept in the record, because a camera whose name this table does not know
yet is still in the file and can be replayed once the table is corrected.
"""

import argparse
import fcntl
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import camera_signatures

BAUD = 115200
PORT = '/dev/cu.usbserial-0001'


def sighting(line):
    """Turn one printed line into a record, or None when it is not a sighting.

    A boot line and a heartbeat are kept as their own kinds, because a run that
    shows a heartbeat but no sightings says the radios are quiet rather than the
    cable being dead.
    """
    try:
        row = json.loads(line)
    except ValueError:
        return None
    if not isinstance(row, dict):
        return None
    kind = row.get('k')
    if kind == 'wifi':
        mac = row.get('mac')
        if not mac:
            return None
        return {'kind': 'wifi', 'mac': str(mac).lower(), 'ssid': row.get('ssid') or '',
                'name': '', 'company': None, 'rssi': row.get('rssi'),
                'channel': row.get('ch'), 'frame': row.get('ft'), 'seen': row.get('t')}
    if kind == 'ble':
        address = row.get('addr')
        if not address:
            return None
        return {'kind': 'ble', 'mac': str(address), 'ssid': '', 'name': row.get('name') or '',
                'company': company(row.get('co')), 'rssi': row.get('rssi'),
                'channel': None, 'frame': None, 'seen': row.get('t'), 'md': row.get('md')}
    if kind == 'drone':
        address = row.get('mac')
        if not address:
            return None
        return {'kind': 'drone', 'mac': str(address).lower(), 'ssid': '',
                'name': row.get('uas_id') or '', 'company': None, 'rssi': row.get('rssi'),
                'channel': None, 'frame': row.get('src'), 'seen': row.get('t'),
                'uas_id': row.get('uas_id'), 'lat': row.get('lat'), 'lon': row.get('lon'),
                'alt_m': row.get('alt_m'), 'height_m': row.get('height_m'),
                'speed_mps': row.get('speed_mps'), 'heading': row.get('heading'),
                'operator_lat': row.get('operator_lat'), 'operator_lon': row.get('operator_lon'),
                'operator_id': row.get('operator_id')}
    if kind == 'cell':
        arfcn, eci = row.get('arfcn'), row.get('eci')
        if arfcn is None or eci in (None, ''):
            return None
        return {'kind': 'cell', 'mac': '', 'ssid': '', 'name': '', 'company': None,
                'rssi': None, 'channel': arfcn, 'frame': str(eci), 'seen': row.get('t'),
                'arfcn': arfcn, 'eci': str(eci)}
    if kind == 'stingray':
        level = row.get('level')
        if not level:
            return None
        return {'kind': 'stingray', 'mac': '', 'ssid': '', 'name': '', 'company': None,
                'rssi': None, 'channel': None, 'frame': None, 'seen': row.get('t'),
                'level': str(level)}
    if kind in ('boot', 'beat'):
        return {'kind': kind, 'mac': row.get('mac') or '', 'ssid': '', 'name': '',
                'company': None, 'rssi': None, 'channel': row.get('ch'), 'frame': None,
                'seen': row.get('t'), 'heap': row.get('heap'),
                'cells': row.get('cells'), 'stingrays': row.get('stingrays')}
    return None


def company(text):
    """A printed company id as a number, or None when it is not hex."""
    if text is None:
        return None
    try:
        return int(str(text), 16)
    except (TypeError, ValueError):
        return None


def match(record):
    """Return (confidence, vendor, reason) for a record, or Nones."""
    return camera_signatures.classify(ssid=record.get('ssid') or '',
                                      name=record.get('name') or '',
                                      mac=record.get('mac') or '',
                                      company=record.get('company'))


def describe(record):
    """One console line for a record, with the vendor appended when it is known.

    The columns line up so a corrected table can be compared against an older
    capture by eye, and the record's own words are never reformatted.
    """
    confidence, vendor, reason = match(record)
    if record['kind'] == 'boot':
        return 'BOOT  %s  channels %s  heap %s' % (record['mac'], record.get('channel') or '-',
                                                   record.get('heap') or '-')
    if record['kind'] == 'beat':
        return 'BEAT  channel %s  heap %s' % (record.get('channel') or '-',
                                              record.get('heap') or '-')
    if record['kind'] == 'cell':
        return 'CELL  CH %-5s ECI %s' % (record.get('channel') or '-',
                                         record.get('frame') or '-')
    if record['kind'] == 'stingray':
        return 'STINGRAY %s' % (record.get('level') or '-')
    if record['kind'] == 'wifi':
        subject = '%s on ch %s %s' % (record['ssid'] or '-', record.get('channel') or '-',
                                      record.get('frame') or 'frame')
    elif record['kind'] == 'drone':
        subject = record['name'] or '-'
    else:
        subject = record['name'] or '-'
    strength = record['rssi'] if record.get('rssi') is not None else '-'
    verdict = '%s/%s/%s' % (vendor, reason, confidence) if vendor else '-'
    if record['kind'] == 'drone':
        return 'DRONE %-4s %-24s %-17s %5s dBm' % (record.get('frame') or '-', subject,
                                                   record['mac'], strength)
    return 'SEEN  %-4s %-24s %-17s %5s dBm  %s' % (record['kind'], subject, record['mac'],
                                                   strength, verdict)


def named(record):
    """True when the table names a vendor for this record."""
    return match(record)[1] is not None


def sightings(lines):
    """Every parseable line in a stream, with the noise dropped."""
    for line in lines:
        record = sighting(line.strip())
        if record is not None:
            yield record


def configure(path, baud=BAUD):
    """Put the port in raw mode so the board's lines arrive whole.

    This runs after the device is open, because macOS re-initialises a serial
    port's settings when it is opened, so a `stty` that ran first is thrown away
    and the reader sits in cooked mode waiting for a line that never ends.
    macOS and Linux spell the flag differently and nothing else on the host is
    guaranteed to have a serial module installed, so both are tried.
    """
    for flag in ('-f', '-F'):
        done = subprocess.run(['stty', flag, path, str(baud), 'raw', '-echo'],
                              capture_output=True, text=True)
        if done.returncode == 0:
            return True
    return False


def read_lines(path=None, baud=BAUD):
    """Lines from the sensor, or from standard input when no port is named.

    The port is opened non-blocking and then made blocking. On macOS an open of
    a `cu` device waits for carrier detect, and a bridge that re-enumerated in a
    car can leave that wait hanging with no error and no bytes, which is a run
    that records nothing and looks like a quiet neighbourhood.
    """
    if not path:
        for line in sys.stdin:
            yield line
        return
    handle = os.open(path, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        fcntl.fcntl(handle, fcntl.F_SETFL, fcntl.fcntl(handle, fcntl.F_GETFL) & ~os.O_NONBLOCK)
        configure(path, baud)
        pending = b''
        while True:
            pending += os.read(handle, 4096)
            while b'\n' in pending:
                line, pending = pending.split(b'\n', 1)
                yield line.decode('utf-8', 'replace')
    finally:
        os.close(handle)


def follow(path, baud=BAUD, pause=1.0, sleep=time.sleep):
    """Lines from the port, reopening it when the cable blips.

    A bump in a car can drop the USB device for a moment, and the board keeps
    scanning while it does. The reader waits for the port to come back instead
    of ending the run with half a drive recorded.
    """
    while True:
        try:
            for line in read_lines(path, baud):
                yield line
        except OSError:
            print('port %s went away, waiting' % path, file=sys.stderr)
            sleep(pause)


def append(path, record):
    """Add one record to the file, with the naming that was used for it."""
    confidence, vendor, reason = match(record)
    line = dict(record, time=round(time.time(), 3), vendor=vendor,
                confidence=confidence, reason=reason)
    with open(path, 'a') as handle:
        handle.write(json.dumps(line, sort_keys=True) + '\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--port', default=PORT, help='serial device, or - for stdin')
    parser.add_argument('--baud', type=int, default=BAUD, help='the board prints at 115200')
    parser.add_argument('--record', help='append every sighting to this JSONL file')
    parser.add_argument('--hits', action='store_true', help='print only named sightings')
    parser.add_argument('--seconds', type=float, help='stop after this many seconds')
    options = parser.parse_args(argv)
    port = None if options.port == '-' else options.port
    lines = follow(port, options.baud) if port else read_lines(None)
    if options.seconds:
        # An alarm makes the deadline exact even when the air is quiet and the
        # read is blocked, which is the whole point of timing a short probe.
        signal.signal(signal.SIGALRM, signal.default_int_handler)
        signal.setitimer(signal.ITIMER_REAL, options.seconds)
    try:
        for record in sightings(lines):
            if options.record:
                append(options.record, record)
            if options.hits and not named(record):
                continue
            print(describe(record), flush=True)
    except KeyboardInterrupt:
        pass
    except OSError as problem:
        print('cannot read %s: %s' % (options.port, problem), file=sys.stderr)
        return 1
    return 0


if __name__ == '__main__':
    sys.exit(main())
