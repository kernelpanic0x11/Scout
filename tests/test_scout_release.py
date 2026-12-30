"""Scout's release receipts and byte-exact log backup protocol."""
import importlib.util
import json
import os
from pathlib import Path
import sys
import threading
import tty
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
spec = importlib.util.spec_from_file_location('scout_release', ROOT / 'ci/scout_release.py')
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)
MAC = 'aa:bb:cc:dd:ee:ff'
EXPECTED = {'source': '1234567890abcdef', 'built': '2026-12-29T00:00:00Z'}


class Receipts(unittest.TestCase):
    def test_only_matching_healthy_firmware_passes(self):
        receipt = dict(EXPECTED, mac=MAC, total=20, passed=20,
                       passive_ble=True, logging=True)
        release.validate(receipt, EXPECTED, MAC)
        for field, bad in (('source', 'old'), ('built', 'old'), ('mac', 'other'),
                           ('passed', 19), ('total', 0), ('passive_ble', False),
                           ('logging', False)):
            with self.subTest(field=field), self.assertRaises(ValueError):
                release.validate(dict(receipt, **{field: bad}), EXPECTED, MAC)

    def test_dump_preserves_embedded_markers_and_repeated_lines(self):
        master, slave = os.openpty()
        tty.setraw(slave)
        payload = b'{"k":"logend","sent":1}\n\nsame\nsame\n'
        header = json.dumps({'k': 'log', 'bytes': len(payload)}).encode() + b'\n'
        end = json.dumps({'k': 'logend', 'sent': len(payload)}).encode() + b'\n'
        def board():
            self.assertEqual(os.read(master, 1), b'd')
            for byte in header + payload + end:
                os.write(master, bytes([byte]))
        worker = threading.Thread(target=board, daemon=True)
        worker.start()
        try:
            with patch.object(release.scout_pull, 'drain'):
                self.assertEqual(release.dump(slave, timeout=2), payload)
        finally:
            worker.join(timeout=2)
            os.close(master)
            os.close(slave)

    def test_replayed_partial_header_resynchronizes_before_exact_payload(self):
        payload = b'{"k":"logend","sent":0}\nrepeat\nrepeat\n'
        header = json.dumps({'k': 'log', 'bytes': len(payload), 'free': 1966080, 'full': 0, 'dropped': 0}, separators=(',', ':')).encode() + b'\n'
        end = json.dumps({'k': 'logend', 'sent': len(payload)}, separators=(',', ':')).encode() + b'\n'
        stream = header[:32] * 28 + header + payload + end
        chunks = iter([stream[at:at + 64] for at in range(0, len(stream), 64)] + [b''])
        with patch.object(release.scout_pull, 'drain'), patch.object(release.os, 'write'), \
                patch.object(release.os, 'read', side_effect=lambda *_: next(chunks)), \
                patch.object(release.select, 'select', return_value=([99], [], [])):
            self.assertEqual(release.dump(99), payload)

    def test_replayed_status_prefix_resynchronizes(self):
        receipt = dict(k='status', **EXPECTED, mac=MAC, passed=21, total=21,
                       passive_ble=True, logging=True)
        line = json.dumps(receipt, separators=(',', ':')).encode() + b'\n'
        chunks = iter([line[:32] * 3 + line, b''])
        with patch.object(release.os, 'write'), \
                patch.object(release.os, 'read', side_effect=lambda *_: next(chunks)), \
                patch.object(release.select, 'select', return_value=([99], [], [])):
            self.assertEqual(release.status(99), receipt)

    def test_silent_board_fails_closed(self):
        master, slave = os.openpty()
        tty.setraw(slave)
        try:
            with patch.object(release.scout_pull, 'drain'), self.assertRaises(ValueError):
                release.dump(slave, timeout=0.02)
        finally:
            os.close(master)
            os.close(slave)

    def test_firmware_is_passive_and_does_not_format_on_mount_failure(self):
        source = (ROOT / 'src/main.cpp').read_text()
        self.assertIn('g_scan->setActiveScan(false)', source)
        self.assertIn('LittleFS.begin(false)', source)
        callback = source[source.index('void noteRidMessage('):source.index('size_t ridMessages(')]
        self.assertNotIn('markDrone(snapshot)', callback)


class FlashGate(unittest.TestCase):
    def snapshot(self):
        import struct
        data = bytearray(release.FLASH_SIZE)
        for index, (name, kind, subtype, offset, size) in enumerate((
                ('nvs', 1, 2, 0x9000, 0x4000), ('otadata', 1, 0, 0xd000, 0x2000),
                ('app0', 0, 0x10, 0x10000, 0x200000), ('spiffs', 1, 0x82, 0x210000, 0x1f0000))):
            struct.pack_into('<HBBII16sI', data, 0x8000 + index * 32,
                             0x50aa, kind, subtype, offset, size, name.encode(), 0)
        data[release.APP_OFFSET] = 0xe9
        return bytes(data)

    def test_different_partition_or_truncated_recovery_refuses_flash(self):
        snapshot = self.snapshot()
        release.layout(snapshot)
        for invalid in (snapshot[:-1], snapshot[:0x8004] + b'\x00' * 4 + snapshot[0x8008:]):
            with self.assertRaises(ValueError):
                release.layout(invalid)

    def test_apply_writes_only_app_and_verifies_running_receipt_and_log(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        import tempfile
        with tempfile.TemporaryDirectory() as name:
            folder = Path(name)
            snapshot = self.snapshot()
            image = b'\xe9' + EXPECTED['source'].encode() + EXPECTED['built'].encode()
            old_log = b'{"k":"boot"}\n'
            data = {'flash-before.bin': snapshot, 'application.bin': image,
                    'application-before.bin': snapshot[0x10000:0x210000], 'drive.jsonl': old_log}
            for filename, contents in data.items():
                (folder / filename).write_bytes(contents)
            info = {'commit': 'a' * 40, 'port': '/dev/scout', 'mac': MAC,
                    'expected': dict(EXPECTED, sha256=release.sha256(image).hexdigest(), bytes=len(image)),
                    'files': {filename: release.sha256(contents).hexdigest() for filename, contents in data.items()}}
            (folder / 'plan.json').write_text(json.dumps(info))
            args = SimpleNamespace(backup=name, commit=info['commit'], mac=MAC,
                                   port='/dev/scout', apply=release.plan_id(info))
            receipt = dict(EXPECTED, mac=MAC, total=21, passed=21, passive_ble=True, logging=True)
            def tool(port, *arguments, **kwargs):
                if arguments[0] == 'read-flash':
                    Path(arguments[-1]).write_bytes(snapshot[0x8000:0x9000])
            with patch.object(release, 'source_id', return_value=EXPECTED['source']), \
                    patch.object(release, 'board_mac'), patch.object(release, 'tool', side_effect=tool) as run, \
                    patch.object(release.scout_pull, 'open_port', return_value=99), \
                    patch.object(release.os, 'close'), patch.object(release.time, 'sleep'), \
                    patch.object(release.scout_pull, 'drain'), patch.object(release, 'status', return_value=receipt), \
                    patch.object(release, 'dump', return_value=old_log + b'new\n'):
                self.assertTrue(release.release(args, Mock(), before_write=Mock()))
                writes = [call for call in run.call_args_list if call.args[1] == 'write-flash']
                self.assertEqual(len(writes), 1)
                self.assertEqual(writes[0].args[2:], ('0x10000', folder.resolve() / 'application.bin'))
                self.assertTrue((folder / 'verified.json').exists())
                run.reset_mock()
                with self.assertRaises(ValueError):
                    release.release(args, Mock(), before_write=Mock(side_effect=ValueError('main moved')))
                self.assertFalse(any(call.args[1] == 'write-flash' for call in run.call_args_list))
            # Changing any archived input invalidates the exact reviewed plan.
            (folder / 'application.bin').write_bytes(b'other')
            with patch.object(release, 'tool') as run, self.assertRaises(ValueError):
                release.release(args, Mock())
            run.assert_not_called()
