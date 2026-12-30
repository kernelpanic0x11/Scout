import json
import os
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'tools'))
import scout_pull

HEADER = '{"k":"log","bytes":120,"free":2019328,"full":0,"dropped":0}'
PROBE = ('{"k":"wifi","t":1234,"ch":6,"rssi":-71,"ft":"probe",'
         '"mac":"aa:bb:cc:dd:ee:ff","ssid":"Flock-A1B2C3"}')
BEACON = ('{"k":"wifi","t":1300,"ch":1,"rssi":-80,"ft":"beacon",'
          '"mac":"b0:19:21:e2:91:6b","ssid":"TP-Link_916C"}')
END = '{"k":"logend","lines":2,"sent":120}'

# What the port hands back after it opens: the tail of the line that was in
# flight, repeated and run together, with no newlines between the copies.
BURST = '{"k":"beat","t":90' * 12 + '000,"heap":180000}\n'


def dump_body():
    return (HEADER + '\n' + PROBE + '\n' + BEACON + '\n' + END + '\n').encode()


class Reading(unittest.TestCase):
    def collect(self, master, slave, timeout=8.0):
        """Everything pull() hands back, with a writer standing in for the board."""
        ready = threading.Event()

        def board():
            os.write(master, BURST.encode())     # the replay, before any command
            time.sleep(0.2)
            # The board answers 'd' only once it has been read.
            while not ready.is_set():
                time.sleep(0.02)
            os.write(master, dump_body())

        thread = threading.Thread(target=board, daemon=True)
        thread.start()
        lines = []
        # pull() reads the slave, so the command has to be picked up and turned
        # into a dump by the stand-in above.
        watcher = threading.Thread(target=self.watch, args=(master, ready), daemon=True)
        watcher.start()
        for line in scout_pull.pull(slave, timeout=timeout):
            lines.append(line)
        return lines

    @staticmethod
    def watch(master, ready):
        """Notice the 'd' the reader writes, since a pty echoes it back."""
        end = time.time() + 5.0
        seen = b''
        while time.time() < end and not ready.is_set():
            try:
                seen += os.read(master, 64)
            except BlockingIOError:
                time.sleep(0.02)
                continue
            if b'd' in seen:
                ready.set()

    def test_the_burst_is_skipped_and_the_file_is_exactly_what_came_back(self):
        master, slave = os.openpty()
        try:
            lines = self.collect(master, slave)
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(lines, [HEADER, PROBE, BEACON, END])
        for line in lines:
            json.loads(line)

    def test_the_reader_does_not_stop_at_an_old_end_marker_inside_the_file(self):
        master, slave = os.openpty()
        old = '{"k":"logend","lines":9}'
        try:
            ready = threading.Event()

            def board():
                os.write(master, BURST.encode())
                while not ready.is_set():
                    time.sleep(0.02)
                os.write(master, (HEADER + '\n' + PROBE + '\n' + old + '\n' + BEACON + '\n'
                                  + END + '\n').encode())

            thread = threading.Thread(target=board, daemon=True)
            thread.start()
            watcher = threading.Thread(target=self.watch, args=(master, ready), daemon=True)
            watcher.start()
            lines = list(scout_pull.pull(slave, timeout=8.0))
        finally:
            os.close(master)
            os.close(slave)
        self.assertEqual(lines[-1], END)
        self.assertIn(old, lines)
        self.assertIn(BEACON, lines)


class Summarising(unittest.TestCase):
    def test_counts_and_high_confidence_hits(self):
        lines = [HEADER, PROBE, BEACON, END,
                 '{"k":"ble","t":1400,"addr":"58:8e:81:00:11:22","rssi":-64,'
                 '"co":"09c8","vendor":"Flock","conf":"high","why":"company"}']
        kinds, hits = scout_pull.summary(lines)
        self.assertEqual(kinds['wifi'], 2)
        self.assertEqual(kinds['ble'], 1)
        self.assertEqual(len(hits), 1)
        self.assertEqual(hits[0]['co'], '09c8')

    def test_a_named_medium_sighting_is_not_a_hit(self):
        kinds, hits = scout_pull.summary(
            ['{"k":"wifi","t":1,"conf":"medium","vendor":"Flock"}'])
        self.assertEqual(kinds['wifi'], 1)
        self.assertEqual(hits, [])


if __name__ == '__main__':
    unittest.main()


class SilentPort(unittest.TestCase):
    def test_timeout_while_board_keeps_port_open(self):
        from unittest.mock import patch
        import tty
        master, slave = os.openpty()
        try:
            tty.setraw(slave)
            started = time.monotonic()
            with patch.object(scout_pull, 'drain'):
                self.assertEqual(list(scout_pull.pull(slave, timeout=0.05)), [])
            self.assertLess(time.monotonic() - started, 1.0)
        finally:
            os.close(master)
            os.close(slave)


class ExclusivePort(unittest.TestCase):
    def test_another_reader_cannot_open_the_locked_port(self):
        import tempfile
        from unittest.mock import Mock, patch
        with tempfile.NamedTemporaryFile() as file, \
                patch.object(scout_pull.subprocess, 'run', return_value=Mock(returncode=0)):
            first = scout_pull.open_port(file.name)
            try:
                with self.assertRaises(BlockingIOError):
                    scout_pull.open_port(file.name)
            finally:
                os.close(first)
            second = scout_pull.open_port(file.name)
            os.close(second)
