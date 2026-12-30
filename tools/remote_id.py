"""Read drone Remote ID out of the Bluetooth advertising the deck already hears.

Every drone flying under the FAA rule broadcasts who it is: a serial number, its
own position and altitude, and where the pilot is standing. The broadcast is
Bluetooth advertising with the ASTM Remote ID service, so the adapter the deck
already uses for cameras sees police drones, delivery drones and the neighbour's
quadcopter with no new hardware and no network.

Two halves:

* ``reports``  turns one ``btmon`` capture into address, signal and the raw
  advertising bytes. ``btmon`` is the only reader that keeps those bytes, so it
  runs with the sudo the deck already grants for a Wi-Fi rescan.
* ``companies`` reads the manufacturer id out of the same capture, which is how
  a camera's battery pack announces itself when it advertises no name.
* ``drones``   parses each payload into a Remote ID message set, which is where
  the serial and the coordinates come from. A Message Pack carries several
  messages in one payload, and a legacy advertisement carries one at a time,
  so both shapes are read and merged per address.

Nothing here transmits. A drone's own broadcast is the whole source, and a
sighting is written with the drive record rather than spoken, because a drone
overhead is a place and a time and not something to interrupt with.
"""

import argparse
import re
import subprocess
import sys
import time

# ASTM Remote ID is carried in Service Data with this 16-bit UUID, little endian.
RID_UUID = b'\xfa\xff'
# Manufacturer-specific data, the block that carries a 16-bit company id.
MANUFACTURER = 0xFF
# One encoded message is 25 bytes whichever type it is.
MESSAGE_SIZE = 25
BASIC_ID, LOCATION, AUTH, SELF_ID, SYSTEM, OPERATOR_ID = range(6)
PACKED = 0x0F

UA_TYPES = ('none', 'airplane', 'multirotor', 'gyroplane', 'hybrid lift', 'ornithopter',
            'glider', 'kite', 'balloon', 'airship', 'UAV', 'space vehicle',
            'free balloon', 'parachute', 'rocket', 'tethered')
ID_TYPES = ('none', 'serial', 'CAA registration', 'UTM UUID', 'session')

ADDRESS = re.compile(r'^\s+Address: ([0-9a-f:]{17})', re.I)
LEVEL = re.compile(r'^\s+RSSI: (-?\d+) dBm', re.I)
LEVEL_HEX = re.compile(r'^\s+RSSI: 0x[0-9a-f]{2} \((-?\d+)\)', re.I)
LENGTH = re.compile(r'^\s+Data length: 0x([0-9a-f]+)', re.I)
HEX = re.compile(r'^\s+((?:[0-9a-f]{2} ?){1,16})(?:\s{2,}.*)?$', re.I)


def hexbytes(line):
    """The bytes on one line of a btmon hex dump, or nothing if it is not one."""
    match = HEX.match(line)
    if not match:
        return b''
    return bytes.fromhex(match.group(1).replace(' ', ''))


def reports(text):
    """Every advertising report as (address, signal, bytes), in capture order.

    The dump is read rather than the decoded lines because the address, the
    signal and the payload arrive as three separate blocks and only the raw
    bytes can be handed to a parser that knows what they mean.
    """
    lines = text.splitlines()
    address, level, index = None, None, 0
    while index < len(lines):
        line = lines[index]
        match = ADDRESS.match(line)
        if match:
            address, level = match.group(1).lower(), None
        else:
            match = LEVEL.match(line) or LEVEL_HEX.match(line)
            if match:
                level = int(match.group(1))
            else:
                match = LENGTH.match(line)
        if match and match.re is LENGTH:
            wanted = int(match.group(1), 16)
            index += 1
            data = b''
            while index < len(lines) and len(data) < wanted:
                chunk = hexbytes(lines[index])
                if not chunk:
                    break
                data += chunk
                index += 1
            if address and data:
                yield address, level, data[:wanted]
            continue
        index += 1


def tags(data):
    """The (type, value) of every advertising structure, stopping at a bad one."""
    found, index = [], 0
    while index + 1 < len(data):
        length = data[index]
        if length == 0 or index + 1 + length > len(data):
            break
        found.append((data[index + 1], data[index + 2:index + 2 + length]))
        index += 1 + length
    return found


def unpack(body):
    """Every message inside an Open Drone ID payload, pack or single message."""
    if not body:
        return []
    if body[0] >> 4 == PACKED:
        if len(body) < 3:
            return []
        size, count = body[1], body[2]
        if size >= MESSAGE_SIZE and count and len(body) >= 3 + size * count:
            return [body[3 + index * size:3 + (index + 1) * size]
                    for index in range(count)]
        return []
    return [body]


def messages(data):
    """Every Remote ID message in one advertising payload, already unpacked.

    The service data is the UUID, a one-byte application code (0x0D for Open
    Drone ID), a message counter, then either one message or a message pack.
    Both of those leading bytes are skipped, because a parser that reads the
    counter as a message type decodes the whole payload as nonsense.
    """
    found = []
    for kind, value in tags(data):
        if kind != 0x16 or not value.startswith(RID_UUID):
            continue
        found.extend(unpack(value[len(RID_UUID) + 2:]))
    return [message for message in found if len(message) >= MESSAGE_SIZE]


def text(raw):
    """A fixed-width identifier from the wire, without its padding."""
    return raw.rstrip(b'\x00 ').decode('utf-8', 'replace')


def altitude(raw):
    """A 16-bit altitude, in metres, or None when the field carries no value."""
    return None if raw == 0 else raw * 0.5 - 1000


def read(message):
    """One Remote ID message as a dict of what it carries, or None if unusable."""
    kind = message[0] >> 4
    if kind == BASIC_ID:
        ua, identity = message[1] & 0x0F, message[1] >> 4
        return {'kind': 'basic', 'uas_id': text(message[2:22]),
                'ua_type': UA_TYPES[ua] if ua < len(UA_TYPES) else str(ua),
                'id_type': ID_TYPES[identity] if identity < len(ID_TYPES) else str(identity)}
    if kind == LOCATION:
        flags = message[1]
        speed = message[3]
        heading = message[2]
        if flags & 0x02:
            heading = heading + 180 if heading <= 179 else None
        elif heading == 255:
            heading = None
        vertical = int.from_bytes(message[4:5], 'little', signed=True)
        return {'kind': 'location',
                'lat': int.from_bytes(message[5:9], 'little', signed=True) / 1e7,
                'lon': int.from_bytes(message[9:13], 'little', signed=True) / 1e7,
                'alt_m': altitude(int.from_bytes(message[15:17], 'little')),
                'height_m': altitude(int.from_bytes(message[17:19], 'little')),
                # A multiplier flag moves the speed scale up, which is how a
                # drone above 254 m/s still fits in one byte.
                'speed_mps': (None if speed == 255 else
                              round(speed * (0.75 if flags & 0x01 else 0.25)
                                    + (63.75 if flags & 0x01 else 0), 2)),
                'heading': heading,
                'vertical_mps': None if vertical == 63 else round(vertical * 0.5, 2)}
    if kind == SYSTEM:
        return {'kind': 'system',
                'operator_lat': int.from_bytes(message[2:6], 'little', signed=True) / 1e7,
                'operator_lon': int.from_bytes(message[6:10], 'little', signed=True) / 1e7}
    if kind == OPERATOR_ID:
        return {'kind': 'operator', 'operator_id': text(message[2:22])}
    if kind == SELF_ID:
        return {'kind': 'self', 'description': text(message[2:25])}
    if kind == AUTH:
        return {'kind': 'auth'}
    return None


def sightings(heard):
    """One row per address from (address, signal, message) triples.

    A drone alternates its messages, so a sighting is merged across everything
    heard in the window rather than reported message by message.
    """
    found = {}
    for address, level, message in heard:
        entry = read(message)
        if not entry:
            continue
        row = found.setdefault(address.lower(), {'mac': address.lower(), 'seen': []})
        if level is not None:
            row['signal'] = level
        if entry['kind'] not in row['seen']:
            row['seen'].append(entry['kind'])
        for key, value in entry.items():
            if key != 'kind' and value is not None:
                row[key] = value
    return [row for row in found.values() if row.get('uas_id') or row.get('lat') is not None]


def combine(*groups):
    """Merge sighting rows, such as a Bluetooth window and a Wi-Fi beacon pass.

    The same drone can broadcast on both radios, so the address decides and the
    strongest signal wins. A message only one radio heard still counts.
    """
    found = {}
    for group in groups:
        for row in group or ():
            if not isinstance(row, dict) or not row.get('mac'):
                continue
            address = str(row['mac']).lower()
            best = found.setdefault(address, {'mac': address})
            if type(row.get('signal')) is int and (
                    type(best.get('signal')) is not int or row['signal'] > best['signal']):
                best['signal'] = row['signal']
            for key, value in row.items():
                if key in ('mac', 'signal'):
                    continue
                if key == 'seen':
                    best.setdefault('seen', [])
                    for kind in value or ():
                        if kind not in best['seen']:
                            best['seen'].append(kind)
                elif value is not None and key not in best:
                    best[key] = value
    return [row for row in found.values() if row.get('uas_id') or row.get('lat') is not None]


def drones(text):
    """One row per address: serial, position, pilot position and signal.

    A drone alternates its messages, so a sighting is merged across everything
    heard in the window rather than reported message by message.
    """
    return sightings((address, level, message)
                     for address, level, data in reports(text)
                     for message in messages(data))


def listen(seconds=2, monitor='btmon', discover='bluetoothctl'):
    """Capture one window of advertising reports and keep the drones in it.

    The monitor has to bind before the radio fills the air, and it needs the
    privilege the deck grants through sudo, so a failure returns nothing rather
    than ending the pass.
    """
    return drones(capture(seconds, monitor, discover))


def capture(seconds=2, monitor='btmon', discover='bluetoothctl'):
    """The whole capture window as text, so one dump answers more than drones.

    A caller that also wants the manufacturer ids reads this once instead of
    running the monitor twice, which would listen over half the air.
    """
    try:
        starter = subprocess.Popen([discover, '--timeout', str(int(seconds) + 2), 'scan', 'on'],
                                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    except OSError:
        starter = None
    try:
        process = subprocess.Popen(['sudo', '-n', monitor], stdout=subprocess.PIPE,
                                   stderr=subprocess.DEVNULL, text=True)
    except OSError:
        if starter:
            starter.terminate()
        return ''
    try:
        time.sleep(seconds)
    finally:
        process.terminate()
        try:
            output = process.communicate(timeout=5)[0] or ''
        except subprocess.TimeoutExpired:
            process.kill()
            output = process.communicate()[0] or ''
        if starter:
            starter.terminate()
    return output


def companies(text):
    """Every manufacturer-specific report as (address, signal, company id).

    The id is the first two bytes of a ``0xff`` advertising block, little endian.
    It is read from the payload because a camera's battery pack often advertises
    without a name, and the name is the only other thing a sighting carries.
    """
    for address, level, data in reports(text):
        for kind, value in tags(data):
            if kind == MANUFACTURER and len(value) >= 2:
                yield address, level, int.from_bytes(value[:2], 'little')
                break


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--seconds', type=float, default=4.0,
                        help='length of the listening window, default %(default)s')
    parser.add_argument('--file', help='parse a saved btmon capture instead of listening')
    options = parser.parse_args(argv)
    if options.file:
        rows = drones(open(options.file, encoding='utf-8', errors='replace').read())
    else:
        rows = listen(options.seconds)
    if not rows:
        print('no remote id in %s' % ('the capture' if options.file else
                                      '%g seconds' % options.seconds))
        return 0
    for row in rows:
        print('%s %s sig=%s uas=%s lat=%s lon=%s alt=%sm pilot=%s,%s' % (
            time.strftime('%H:%M:%S'), row['mac'], row.get('signal'),
            row.get('uas_id') or '-', row.get('lat'), row.get('lon'), row.get('alt_m'),
            row.get('operator_lat'), row.get('operator_lon')))
    return 0


if __name__ == '__main__':
    sys.exit(main())
