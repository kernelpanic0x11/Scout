"""Execute the firmware's parser and repeat gate on the host without radios."""
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path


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


class FirmwareLogic(unittest.TestCase):
    @unittest.skipUnless(compilers(), 'requires a C++ compiler')
    def test_heading_boundaries_and_continuous_repeats(self):
        source = (Path(__file__).resolve().parents[1] / 'src/main.cpp').read_text()
        def span(start, end):
            return source[source.index(start):source.index(end, source.index(start))]
        code = '''#include <cstdint>
#include <cstddef>
#include <cassert>
#define taskENTER_CRITICAL(x) ((void)0)
#define taskEXIT_CRITICAL(x) ((void)0)
const size_t kMemory = 512;
const uint32_t kRepeatMs = 60000;
'''
        code += span('struct Remembered {', 'struct Record {')
        code += 'Remembered g_memory[kMemory];\n'
        code += span('bool fresh(', 'void push(')
        code += span('struct Drone {', 'Drone gDroneSlots')
        code += span('uint16_t le16(', 'void pushDrone(')
        code += '''int main() {
    assert(fresh(42, 100));
    for (uint32_t now = 101; now < 60100; now += 100) assert(!fresh(42, now));
    assert(fresh(42, 60100));
    assert(!fresh(42, 60101));
    assert(fresh(42, 120100));
    for (int heading : {255, 256, 300, 359}) {
        Drone drone;
        uint8_t message[25] = {};
        message[0] = 0x12;
        message[1] = 2;
        message[2] = heading - 180;
        assert(applyRidMessage(drone, message));
        assert(drone.hasHeading && drone.heading == heading);
    }
}
'''
        code = '#include <initializer_list>\n' + code
        with tempfile.TemporaryDirectory() as folder:
            cpp, exe = Path(folder) / 'scout.cpp', Path(folder) / 'scout'
            cpp.write_text(code)
            error = None
            for compiler in compilers():
                try:
                    result = subprocess.run([*compiler, '-std=c++11', str(cpp), '-o', str(exe)],
                                            capture_output=True, text=True, timeout=60)
                except subprocess.TimeoutExpired as expired:
                    error = expired
                    continue
                if result.returncode == 0:
                    break
                error = result
            else:
                raise AssertionError(error.stderr if error else 'no C++ compiler found')
            subprocess.run([str(exe)], check=True)
