"""Provision Scout's direct Orbic Wi-Fi link over USB; secrets never enter argv or logs."""
import argparse
import getpass
import json
import os
import select
import subprocess
import time
import scout_pull


def credentials(device):
    result = subprocess.run(['adb', '-s', device, 'shell', 'cat', '/data/misc/wifi/hostapd.conf'],
                            capture_output=True, text=True, timeout=10)
    if result.returncode:
        raise ValueError('Cannot read hotspot configuration through authorized Orbic ADB')
    fields = dict(line.strip().split('=', 1) for line in result.stdout.splitlines()
                  if '=' in line and not line.lstrip().startswith('#'))
    ssid, password = fields.get('ssid', ''), fields.get('wpa_passphrase', '')
    if not ssid or not password:
        raise ValueError('Hotspot SSID or passphrase unavailable; use interactive setup')
    return {'ssid': ssid, 'password': password}


def configure(port, settings):
    wire = b'@orbic ' + json.dumps(settings, ensure_ascii=True, separators=(',', ':')).encode() + b'\n'
    if len(wire) > 511:
        raise ValueError('Provisioning message exceeds Scout limit')
    handle = scout_pull.open_port(port)
    try:
        scout_pull.drain(handle)
        pending = memoryview(wire)
        while pending:
            sent = os.write(handle, pending)
            if not sent:
                raise OSError('Scout write made no progress')
            pending = pending[sent:]
        deadline = time.monotonic() + 20
        data = b''
        while time.monotonic() < deadline:
            if not select.select([handle], [], [], max(0, deadline - time.monotonic()))[0]:
                break
            part = os.read(handle, 4096)
            if not part:
                break
            data += part
            while b'\n' in data:
                line, data = data.split(b'\n', 1)
                start = line.rfind(b'{"k":"orbic_config"')
                if start < 0:
                    continue
                try:
                    row = json.loads(line[start:])
                except ValueError:
                    continue
                if row.get('ok') is not True:
                    raise ValueError('Scout rejected the configuration')
                return
        raise ValueError('Scout configuration receipt missing; inspect status before retrying')
    finally:
        os.close(handle)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', default=scout_pull.PORT)
    group = parser.add_mutually_exclusive_group()
    group.add_argument('--from-orbic', metavar='ADB_SERIAL', help='use existing authorized USB Orbic credentials')
    group.add_argument('--disable', action='store_true', help='remove only Scout Orbic Wi-Fi settings and reboot')
    args = parser.parse_args()
    settings = {'enabled': False} if args.disable else credentials(args.from_orbic) if args.from_orbic else {
        'ssid': input('Orbic hotspot SSID: '), 'password': getpass.getpass('Hotspot password: ')}
    configure(args.port, settings)
    print('Scout configuration accepted; rebooting. No credentials were printed or saved on this host.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, subprocess.TimeoutExpired) as error:
        raise SystemExit(str(error))
