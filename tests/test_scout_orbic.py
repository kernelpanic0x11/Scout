import importlib.util
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import scout_orbic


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


class Setup(unittest.TestCase):
    def test_authorized_adb_read_does_not_put_credentials_in_arguments(self):
        result = Mock(returncode=0, stdout='ssid=fixture-network\nwpa_passphrase=fixture-secret\n')
        with patch.object(scout_orbic.subprocess, 'run', return_value=result) as run:
            settings = scout_orbic.credentials('fixture-device')
        self.assertEqual(settings, {'ssid': 'fixture-network', 'password': 'fixture-secret'})
        self.assertNotIn('fixture-secret', str(run.call_args))

    def test_configuration_is_sent_only_over_serial_and_requires_receipt(self):
        reply = iter([b'{"k":"orbic_config","ok":true}\n'])
        with patch.object(scout_orbic.scout_pull, 'open_port', return_value=99), \
                patch.object(scout_orbic.scout_pull, 'drain'), patch.object(scout_orbic.os, 'close'), \
                patch.object(scout_orbic.os, 'read', side_effect=lambda *_: next(reply)), \
                patch.object(scout_orbic.select, 'select', return_value=([99], [], [])), \
                patch.object(scout_orbic.os, 'write', side_effect=lambda _, data: len(data)) as write:
            scout_orbic.configure('/fixture-port', {'ssid': 'fixture', 'password': 'fixture-secret'})
        data = bytes(write.call_args.args[1])
        self.assertTrue(data.startswith(b'@orbic '))
        self.assertEqual(json.loads(data[7:]), {'ssid': 'fixture', 'password': 'fixture-secret'})

    def test_oversized_configuration_is_rejected_before_opening_port(self):
        with patch.object(scout_orbic.scout_pull, 'open_port') as open_, self.assertRaises(ValueError):
            scout_orbic.configure('/fixture', {'ssid': 'x' * 600, 'password': 'fixture-secret'})
        open_.assert_not_called()

    @unittest.skipUnless(compilers(), 'C++ compiler required')
    def test_zero_is_valid_but_stale_zero_expires_even_across_millis_wrap(self):
        with tempfile.TemporaryDirectory() as folder:
            cpp, exe = Path(folder) / 'fresh.cpp', Path(folder) / 'fresh'
            cpp.write_text('''#include "OrbicLink.h"
#include <cassert>
int main(){OrbicState s;s.configured=true;s.cellsValid=s.alertsValid=true;s.updated=100;
assert(orbicExpire(s,1000).cellsValid);
assert(!orbicExpire(s,90200).cellsValid);
assert(orbicExpire(s,1000).cells==0);
s.updated=0xfffffff0;assert(orbicExpire(s,20).alertsValid);
assert(!orbicExpire(s,100000).alertsValid);}
''')
            error = None
            for compiler in compilers():
                try:
                    result = subprocess.run([*compiler, '-std=c++11', '-I', str(ROOT / 'src'),
                                             str(cpp), '-o', str(exe)], capture_output=True, text=True,
                                            timeout=60)
                except subprocess.TimeoutExpired as expired:
                    error = expired
                    continue
                if result.returncode == 0:
                    break
                error = result
            else:
                raise AssertionError(error.stderr if error else 'no C++ compiler found')
            subprocess.run([str(exe)], check=True)
