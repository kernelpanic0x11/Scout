"""Pull a drive out of the Scout board.

The board keeps its own log in flash, so it can leave the laptop. This asks it
for that log over the cable and writes it to a JSONL file, then says what came
back, because the first question after a drive is whether the board heard
anything at all.

    python3 tools/scout_pull.py --out ~/scout-drive.jsonl
    python3 tools/scout_pull.py --erase

`--erase` empties the board after a successful pull, and only after the file is
on disk, so a cable that dies halfway costs nothing.

The lines are the sensor's own shape, so `esp_sensor` and `flock_watch` read the
file unchanged.
"""

import argparse
import collections
import fcntl
import json
import os
import select
import subprocess
import sys
import time

PORT = '/dev/cu.usbserial-0001'
BAUD = 115200


def open_port(path, baud=BAUD):
    """Open the port for both directions, in raw mode.

    The board prints at 115200 and the CP2102 on it corrupts at 460800, so the
    speed is not a choice. A `cu` device can block on carrier detect when the
    bridge has just enumerated, which is why the open is non-blocking and then
    made blocking, the same way esp_sensor does it.
    """
    handle = os.open(path, os.O_RDWR | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        # Match pyserial/esptool's advisory lock: never steal bytes from an
        # in-progress flash, backup, or another cooperating log reader.
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        os.set_blocking(handle, True)
        for flag in ('-f', '-F'):
            if subprocess.run(['stty', flag, path, str(baud), 'raw', '-echo'],
                              capture_output=True).returncode == 0:
                break
        return handle
    except BaseException:
        os.close(handle)
        raise


def drain(handle, seconds=1.5, chunk=4096):
    """Throw away what the bridge replays when the port opens.

    macOS hands back a burst of the bytes it was holding, run together and
    partly truncated, which is not worth putting back together. Reading past it
    costs a second and leaves the dump itself clean.
    """
    flags = fcntl.fcntl(handle, fcntl.F_GETFL)
    fcntl.fcntl(handle, fcntl.F_SETFL, flags | os.O_NONBLOCK)
    end = time.time() + seconds
    try:
        while time.time() < end:
            try:
                if not os.read(handle, chunk):
                    break
            except BlockingIOError:
                time.sleep(0.02)
    finally:
        fcntl.fcntl(handle, fcntl.F_SETFL, flags)


def pull(handle, timeout=120.0):
    """Every line the board sends after a dump command, up to its own end marker.

    Nothing is read until the header, so the file holds exactly what the board
    kept and not a few sightings that were already in flight. The end marker is
    the live one, the one that says how many bytes it sent: a log written before
    the header stopped being folded into the file carries an older `logend`
    inside it, and stopping at that would cut a drive down to its first
    kilobyte.
    """
    drain(handle)
    os.write(handle, b'd')
    pending = b''
    previous = None
    started = False
    deadline = time.monotonic() + timeout
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([handle], [], [], remaining)[0]:
            return
        chunk = os.read(handle, 8192)
        if not chunk:
            return
        pending += chunk
        while b'\n' in pending:
            line, pending = pending.split(b'\n', 1)
            text = line.decode('utf-8', 'replace')
            if not started:
                if not text.startswith('{"k":"log"'):
                    continue
                started = True
            if text == previous:
                continue
            previous = text
            yield text
            if '"logend"' in text and '"sent"' in text:
                return


def summary(lines):
    """What came back, in the terms a first look at a drive uses."""
    kinds = collections.Counter()
    hits = []
    for line in lines:
        try:
            row = json.loads(line)
        except ValueError:
            continue
        kinds[row.get('k')] += 1
        if row.get('conf') == 'high':
            hits.append(row)
    return kinds, hits


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument('--port', default=PORT)
    parser.add_argument('--out', help='write the log to this JSONL file')
    parser.add_argument('--erase', action='store_true', help='empty the board afterwards')
    parser.add_argument('--timeout', type=float, default=120.0)
    options = parser.parse_args(argv)

    handle = open_port(options.port)
    try:
        lines = []
        ended = False
        for line in pull(handle, options.timeout):
            lines.append(line)
            ended = ended or '"logend"' in line
            if line.startswith('{"k":"log"'):
                print(line, file=sys.stderr)
        if options.out:
            with open(options.out, 'w') as saved:
                for line in lines:
                    if line.startswith('{'):
                        saved.write(line + '\n')
        kinds, hits = summary(lines)
        names = sorted({row.get('ssid') or row.get('name') or '' for row in hits})
        print('lines   %d' % len(lines))
        print('kinds   %s' % dict(kinds))
        print('named   %d  %s' % (len(hits), ', '.join(names)[:70] or '-'))
        if options.out:
            print('saved   %s' % options.out)
        # Only empty the board once the file is on disk.
        if options.erase and ended and options.out:
            os.write(handle, b'e')
            time.sleep(0.5)
            print('erased')
        elif options.erase:
            print('not erased, the pull did not reach its end marker')
    finally:
        os.close(handle)
    return 0


if __name__ == '__main__':
    sys.exit(main())
