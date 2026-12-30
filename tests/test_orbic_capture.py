"""Bounded Scout PCAPNG/LTE SIB1 reader; no hardware or captured identifiers."""
import os
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]


def compilers():
    override = os.environ.get('CXX')
    if override:
        return [[override]]
    candidates = []
    xcrun = shutil.which('xcrun')
    if xcrun:
        candidates.append([xcrun, '--sdk', 'macosx', 'clang++'])
    for path in ('c++', 'g++', 'clang++'):
        found = shutil.which(path)
        if found:
            candidates.append([found])
    return candidates


def block(kind, data, endian='>'):
    data += b'\0' * (-len(data) % 4)
    size = len(data) + 12
    return struct.pack(endian + 'II', kind, size) + data + struct.pack(endian + 'I', size)


def capture(*packets, endian='>'):
    shb = block(0x0a0d0d0a, struct.pack(endian + 'IHHq', 0x1a2b3c4d, 1, 0, -1), endian)
    idb = block(1, struct.pack(endian + 'HHI', 228, 0, 65535), endian)
    return shb + idb + b''.join(block(6, struct.pack(endian + 'IIIII', 0, 0, 0, len(p), len(p)) + p, endian) for p in packets)


def packet(cell=0x1234567, channel=675, mnc='260', mcc='310'):
    # TS 36.331: c1/SIB1, optional mask, CSG presence, one PLMN,
    # MCC present, MCC digits, MNC length and digits, reserved, TAC, ECI.
    bits = '01' + '000' + '0' + '000' + '1'
    bits += ''.join(f'{int(d):04b}' for d in mcc)
    bits += ('1' if len(mnc) == 3 else '0') + ''.join(f'{int(d):04b}' for d in mnc)
    bits += '1' + f'{0x1234:016b}' + f'{cell:028b}'
    bits += '0' * (-len(bits) % 8)
    rrc = int(bits, 2).to_bytes(len(bits) // 8, 'big')
    gsm = bytes((2, 4, 0x0d, 0)) + struct.pack('>H', channel) + b'\0' * 6 + bytes((5, 0, 0, 0)) + rrc
    udp = struct.pack('>HHHH', 13337, 4729, 8 + len(gsm), 0) + gsm
    ip = bytes((0x45, 0)) + struct.pack('>H', 20 + len(udp)) + b'\0' * 4 + bytes((64, 17)) + b'\0' * 10
    return ip + udp


@unittest.skipUnless(compilers(), 'C++ compiler required')
class CaptureReader(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.temp = tempfile.TemporaryDirectory()
        folder = Path(cls.temp.name)
        cpp = folder / 'capture.cpp'
        cpp.write_text('''#include <cstdio>
#include <OrbicCapture.h>
int main(){orbic::Capture p;int c;while((c=getchar())!=EOF)p.put(c);
printf("%d %u",p.complete(),p.count());}
''')
        cls.exe = folder / 'capture'
        error = None
        for compiler in compilers():
            try:
                result = subprocess.run([*compiler, '-std=c++11', '-I', str(ROOT / 'lib/orbic-core'),
                                         str(cpp), '-o', str(cls.exe)], capture_output=True, text=True,
                                        timeout=60)
            except subprocess.TimeoutExpired as expired:
                error = expired
                continue
            if result.returncode == 0:
                break
            error = result
        else:
            raise AssertionError(error.stderr if error else 'no C++ compiler found')

    @classmethod
    def tearDownClass(cls):
        cls.temp.cleanup()

    def read(self, data):
        return tuple(map(int, subprocess.check_output([str(self.exe)], input=data).split()))

    def test_each_channel_and_cell_is_unique_in_both_endiannesses(self):
        for endian in ('>', '<'):
            self.assertEqual(self.read(capture(packet(), packet(), packet(cell=2), packet(channel=100), endian=endian)), (1, 3))

    def test_two_digit_mnc_and_empty_recording_are_valid(self):
        self.assertEqual(self.read(capture(packet(mnc='26'))), (1, 1))
        self.assertEqual(self.read(capture()), (1, 0))

    def test_truncated_and_invalid_blocks_cannot_be_published_as_zero(self):
        data = capture(packet())
        for cut in (0, 1, 7, 11, 27, len(data) - 1, len(data) - 4):
            self.assertEqual(self.read(data[:cut])[0], 0)
        broken = bytearray(data)
        broken[-1] ^= 1
        self.assertEqual(self.read(broken)[0], 0)
        self.assertEqual(self.read(b'not a capture')[0], 0)

    def test_capacity_overflow_is_explicit_instead_of_undercounting(self):
        self.assertEqual(self.read(capture(*(packet(cell=i) for i in range(257))))[0], 0)

    def test_non_sib1_is_not_mistaken_for_a_cell(self):
        p = bytearray(packet())
        p[44] = 0  # systemInformation choice instead of SIB1
        self.assertEqual(self.read(capture(bytes(p))), (1, 0))
