"""Scout release checks and the gated USB release for standalone Scout.

check builds and tests; preflight saves the complete board log privately;
verify checks the new serial receipt and confirms the old log remains intact.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import re
import select
import struct
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'tools'))
import scout_pull


def dump(handle, timeout=180):
    """Read exactly the byte count advertised by the board, including old markers."""
    scout_pull.drain(handle)
    os.write(handle, b'd')
    deadline = time.monotonic() + timeout
    pending = b''
    header = None
    payload = None
    while True:
        remaining = deadline - time.monotonic()
        if remaining <= 0 or not select.select([handle], [], [], remaining)[0]:
            raise ValueError('Scout log dump timed out; nothing may be erased')
        chunk = os.read(handle, 8192)
        if not chunk:
            raise ValueError('Scout disconnected during log dump')
        pending += chunk
        if header is not None and payload is None:
            if len(pending) < header['bytes']:
                continue
            payload, pending = pending[:header['bytes']], pending[header['bytes']:]
        while b'\n' in pending:
            line, pending = pending.split(b'\n', 1)
            # CP2102/macOS can replay truncated header prefixes without a
            # newline. Resynchronize only control lines; never touch the exact
            # advertised payload or collapse repeated records inside it.
            if header is None:
                start = line.rfind(b'{"k":"log"')
                if start >= 0:
                    line = line[start:]
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if not isinstance(row, dict):
                continue
            if header is None and row.get('k') == 'log':
                if type(row.get('bytes')) is not int or not 0 <= row['bytes'] <= 0x1f0000:
                    raise ValueError('Invalid Scout log size')
                header = row
                # The rest of this chunk is raw file data, not control lines.
                if len(pending) >= header['bytes']:
                    payload, pending = pending[:header['bytes']], pending[header['bytes']:]
                else:
                    break
            elif payload is not None and row.get('k') == 'logend':
                if row.get('sent') != len(payload):
                    raise ValueError('Incomplete Scout log dump')
                return payload


def status(handle, timeout=20):
    os.write(handle, b's')
    pending = b''
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if not select.select([handle], [], [], max(0, deadline - time.monotonic()))[0]:
            break
        chunk = os.read(handle, 4096)
        if not chunk:
            break
        pending += chunk
        while b'\n' in pending:
            line, pending = pending.split(b'\n', 1)
            start = line.rfind(b'{"k":"status"')
            if start >= 0:
                line = line[start:]
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and row.get('k') == 'status':
                return row
    raise ValueError('No Scout status receipt (legacy firmware may not support s)')


def validate(receipt, expected, mac):
    if receipt.get('mac', '').lower() != mac.lower():
        raise ValueError('Scout board MAC changed')
    for field in ('source', 'built'):
        if receipt.get(field) != expected[field]:
            raise ValueError('Scout running firmware identity mismatch')
    if type(receipt.get('total')) is not int or receipt['total'] <= 0 \
            or receipt.get('passed') != receipt['total']:
        raise ValueError('Scout boot self-test failed')
    if receipt.get('passive_ble') is not True or receipt.get('logging') is not True:
        raise ValueError('Scout passive radio/logging check failed')


def source_id():
    root = ROOT
    paths = [root / name for name in ('platformio.ini', 'partitions.csv', 'scripts/build_info.py')]
    paths += sorted((root / 'src').rglob('*.cpp'))
    paths += sorted((root / 'src').rglob('*.h'))
    paths += sorted((root / 'lib').rglob('*.h'))
    digest = sha256()
    for path in paths:
        digest.update(str(path.relative_to(root)).encode() + b'\0' + path.read_bytes())
    return digest.hexdigest()[:16]


def metadata():
    build = ROOT / '.pio/build/esp32dev'
    fields = dict(re.findall(r'#define SCOUT_(\w+) "([^"]+)"',
                             (build / 'ScoutBuildInfo.h').read_text()))
    if fields.get('SOURCE') != source_id():
        raise ValueError('Scout image is stale; rebuild the current source first')
    image = (build / 'firmware.bin').read_bytes()
    expected = {'source': fields['SOURCE'], 'built': fields['BUILT_AT']}
    if not 0 < len(image) <= 0x200000 or image[0] != 0xe9 \
            or any(value.encode() not in image for value in expected.values()):
        raise ValueError('Scout image size/header/identity check failed')
    return dict(expected, sha256=sha256(image).hexdigest(), bytes=len(image))


APP_OFFSET = 0x10000
APP_SIZE = 0x200000
FLASH_SIZE = 0x400000


def layout(snapshot):
    """Require the exact installed layout before an application-only release."""
    if len(snapshot) != FLASH_SIZE:
        raise ValueError('Scout backup is not a complete 4 MB flash image')
    entries = []
    for at in range(0x8000, 0x9000, 32):
        if snapshot[at:at + 2] != b'\xaa\x50':
            break
        magic, kind, subtype, offset, size, label, flags = struct.unpack_from('<HBBII16sI', snapshot, at)
        entries.append((label.rstrip(b'\0').decode('ascii'), kind, subtype, offset, size))
    expected = [('nvs', 1, 2, 0x9000, 0x4000), ('otadata', 1, 0, 0xd000, 0x2000),
                ('app0', 0, 0x10, APP_OFFSET, APP_SIZE), ('spiffs', 1, 0x82, 0x210000, 0x1f0000)]
    if entries != expected:
        raise ValueError('Installed Scout partition layout differs; application-only flash refused')
    if snapshot[APP_OFFSET] != 0xe9:
        raise ValueError('Scout recovery application header is invalid')


def plan_id(info):
    return sha256(json.dumps(info, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def tool(port, *arguments, after='no-reset'):
    executable = Path.home() / '.platformio/packages/tool-esptool/esptool'
    command = [str(executable), '--chip', 'esp32', '--port', port, '--baud', '115200',
               '--after', after, *map(str, arguments)]
    result = subprocess.run(command, capture_output=True, text=True, timeout=900)
    if result.returncode:
        # Bootloader diagnostics contain no radio capture payloads.
        raise ValueError('Scout bootloader command failed: ' + result.stdout[-1500:] + result.stderr[-1500:])
    return result.stdout


def board_mac(port, expected):
    output = tool(port, 'read-mac')
    found = re.findall(r'MAC:\s*([0-9a-fA-F:]{17})', output)
    if not found or found[-1].lower() != expected.lower():
        raise ValueError('Physical Scout bootloader MAC does not match the release target')


def checked_plan(folder, args):
    info = json.loads((folder / 'plan.json').read_text())
    if plan_id(info) != args.apply or info['commit'] != args.commit \
            or info['mac'] != args.mac.lower() or info['port'] != args.port:
        raise ValueError('Scout plan, commit, port or MAC changed')
    for name, digest in info['files'].items():
        if sha256((folder / name).read_bytes()).hexdigest() != digest:
            raise ValueError('Scout release or recovery file changed: ' + name)
    layout((folder / 'flash-before.bin').read_bytes())
    expected = info['expected']
    image = (folder / 'application.bin').read_bytes()
    if expected['source'] != source_id() or sha256(image).hexdigest() != expected['sha256'] \
            or len(image) != expected['bytes'] or not 0 < len(image) <= APP_SIZE \
            or image[0] != 0xe9 or any(expected[key].encode() not in image for key in ('source', 'built')):
        raise ValueError('Scout source or archived image no longer matches the tested plan')
    return info


def release(args, log, before_write=None):
    """Application-only release primitive; requires a caller-supplied clean-source gate."""
    if not re.fullmatch(r'(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}', args.mac):
        raise ValueError('Use the full physical Scout MAC')
    folder = Path(args.backup).expanduser().resolve()
    if not args.apply:
        folder.mkdir(mode=0o700)
        executable = shutil.which('pio') or str(Path.home() / '.platformio/penv/bin/pio')
        subprocess.run([executable, 'test', '-e', 'native'], cwd=ROOT, check=True, timeout=600)
        subprocess.run([executable, 'run'], cwd=ROOT, check=True, timeout=900)
        expected = metadata()
        image = ROOT / '.pio/build/esp32dev/firmware.bin'
        (folder / 'application.bin').write_bytes(image.read_bytes())
        handle = scout_pull.open_port(args.port)
        try:
            payload = dump(handle)
        finally:
            os.close(handle)
        (folder / 'drive.jsonl').write_bytes(payload)
        board_mac(args.port, args.mac)
        log.say('   Backing up all 4 MB at 115200 baud; the Scout is paused in its bootloader.')
        tool(args.port, 'read-flash', '--no-progress', '0', hex(FLASH_SIZE), folder / 'flash-before.bin')
        snapshot = (folder / 'flash-before.bin').read_bytes()
        layout(snapshot)
        (folder / 'application-before.bin').write_bytes(snapshot[APP_OFFSET:APP_OFFSET + APP_SIZE])
        files = {name: sha256((folder / name).read_bytes()).hexdigest() for name in
                 ('application.bin', 'application-before.bin', 'drive.jsonl', 'flash-before.bin')}
        info = {'commit': args.commit, 'mac': args.mac.lower(), 'port': args.port,
                'expected': expected, 'files': files}
        (folder / 'plan.json').write_text(json.dumps(info, indent=2) + '\n')
        tool(args.port, 'read-mac', after='hard-reset')
        log.say('   Scout plan ' + plan_id(info))
        return False
    info = checked_plan(folder, args)
    board_mac(args.port, args.mac)
    # Re-read installed partitions and verify the old app immediately before
    # writing. A preview is never permission to overwrite a changed board.
    table = folder / 'partitions-now.bin'
    tool(args.port, 'read-flash', '--no-progress', '0x8000', '0x1000', table)
    snapshot = (folder / 'flash-before.bin').read_bytes()
    if table.read_bytes() != snapshot[0x8000:0x9000]:
        raise ValueError('Scout partition table changed since preview')
    tool(args.port, 'verify-flash', hex(APP_OFFSET), folder / 'application-before.bin')
    if before_write is None:
        raise ValueError('Scout apply requires the frozen clean-main release gate')
    before_write()
    log.say('   Writing only the Scout application at 0x10000. NVS and LittleFS are retained.')
    tool(args.port, 'write-flash', hex(APP_OFFSET), folder / 'application.bin', after='hard-reset')
    # Never retry an uncertain write or auto-restore an old application.
    handle = scout_pull.open_port(args.port)
    try:
        time.sleep(7)  # allow the startup border and detection test to finish
        scout_pull.drain(handle)
        receipt = status(handle)
        validate(receipt, info['expected'], args.mac)
        current = dump(handle)
        if not current.startswith((folder / 'drive.jsonl').read_bytes()):
            raise ValueError('Scout pre-flash log prefix missing after upload')
    finally:
        os.close(handle)
    (folder / 'verified.json').write_text(json.dumps(receipt, indent=2) + '\n')
    log.say('   Scout source/build, all self-tests, passive BLE, logging and saved log prefix verified.')
    return True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('check', 'preflight', 'verify'))
    parser.add_argument('--port', default=scout_pull.PORT)
    parser.add_argument('--mac', help='expected physical Scout Wi-Fi MAC')
    parser.add_argument('--backup', type=Path, help='private backup directory; required for pre/post checks')
    args = parser.parse_args()
    if args.action == 'check':
        tool = shutil.which('pio') or str(Path.home() / '.platformio/penv/bin/pio')
        subprocess.run([tool, 'run'], cwd=ROOT, check=True)
        print(json.dumps(metadata(), sort_keys=True))
        subprocess.run([sys.executable, '-B', '-m', 'unittest', 'discover', '-s', 'tests'], cwd=ROOT, check=True)
        subprocess.run([tool, 'test', '-e', 'native'], cwd=ROOT, check=True)
        return
    if not args.backup or not args.mac:
        parser.error('--backup and --mac are required')
    if not re.fullmatch(r'(?:[0-9a-fA-F]{2}:){5}[0-9a-fA-F]{2}', args.mac):
        parser.error('--mac must be a complete MAC address')
    handle = scout_pull.open_port(args.port)
    try:
        if args.action == 'preflight':
            # mkdir refuses reuse: a second run must never overwrite a backup.
            args.backup.mkdir(mode=0o700)
            payload = dump(handle)
            boots = []
            for line in payload.splitlines():
                try:
                    row = json.loads(line)
                except ValueError:
                    continue
                if isinstance(row, dict) and row.get('k') == 'boot':
                    boots.append(row)
            if not boots or boots[-1].get('mac', '').lower() != args.mac.lower():
                raise ValueError('Saved log does not identify the expected Scout; stop before flashing')
            with (args.backup / 'drive.jsonl').open('xb') as saved:
                saved.write(payload)
                saved.flush()
                os.fsync(saved.fileno())
            info = {'mac': args.mac.lower(), 'log_sha256': sha256(payload).hexdigest(),
                    'log_bytes': len(payload), 'expected': metadata()}
            (args.backup / 'receipt.json').write_text(json.dumps(info, indent=2) + '\n')
            print('Scout log backed up. This is not flash authorization; release checks must pass.')
        else:
            info = json.loads((args.backup / 'receipt.json').read_text())
            old = (args.backup / 'drive.jsonl').read_bytes()
            if info['mac'] != args.mac.lower() or sha256(old).hexdigest() != info['log_sha256']:
                raise ValueError('Preflight backup identity/hash mismatch')
            scout_pull.drain(handle)
            receipt = status(handle)
            validate(receipt, info['expected'], args.mac)
            if not dump(handle).startswith(old):
                raise ValueError('The pre-flash log prefix is missing or changed')
            (args.backup / 'verified.json').write_text(json.dumps(receipt, indent=2) + '\n')
            print('Scout firmware, self-tests, passive BLE and preserved log verified.')
    finally:
        os.close(handle)


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))
