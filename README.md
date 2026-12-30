# Scout

ESP32 firmware for a 128×64 I²C OLED radio monitor. Scout listens for Wi-Fi and
Bluetooth advertisements, identifies camera signatures, decodes drone Remote ID,
and records JSON lines to LittleFS and USB serial. An optional direct connection
to an Orbic hotspot running Rayhunter supplies cell counts and analyzer warnings.
No Raspberry Pi is required.

## Hardware

- Classic ESP32 development board with 4 MB flash.
- SSD1306 or SH1106 128×64 I²C OLED at address `0x3C`.
- SDA GPIO 21, SCL GPIO 22; connect power according to your OLED module rating.
- USB serial at 115200 baud. Specify your board's port explicitly when uploading.

## Build and test

Install Python 3, PlatformIO Core and a C++ compiler. On macOS, install the Xcode
command line tools. Run from this repository's root:

```sh
python3 -B -m unittest discover -s tests
pio test -e native
pio run -e esp32dev
```

`python3 ci/scout_release.py check` runs the build and both test suites. GitHub
Actions runs these checks on pushes and pull requests. No CI job flashes hardware.

The firmware embeds a source fingerprint and build timestamp; boot self-tests
exercise synthetic camera and Remote ID payloads. Tests do not establish live
radio detection performance or validate a particular hotspot deployment.

## Radio behavior

Without hotspot configuration, Wi-Fi listens unassociated and hops channels
1, 6 and 11 every 250 ms. BLE scanning is passive and sends no scan requests.
Camera matches are heuristics, not proof of ownership or purpose. High-confidence
matches take the screen; medium-confidence matches remain in the log.

Remote ID decoding accepts BLE service UUID `0xFFFA`, Wi-Fi beacon vendor tags
`FA:0B:BC 0D` and Wi-Fi Aware/NAN frames. Aircraft updates are merged by address.
Scout does not receive cellular RF: cell and warning panels require an Orbic
Rayhunter recording or an external USB count feed. `--` means unknown, while `0`
means a valid feed reported zero. Rayhunter warnings are unconfirmed indications,
not proof of a cellular interception device.

## Direct Orbic operation

The Orbic must already run Rayhunter and expose its recording/report HTTP API on
port 8080. Scout joins its 2.4 GHz hotspot and uses the DHCP gateway as the API
address. Provision without putting a password in command history:

```sh
python3 tools/scout_orbic.py --help
python3 tools/scout_orbic.py --port /dev/YOUR_PORT
```

The helper prompts for hotspot credentials and stores configuration in ESP32 NVS.
Its optional `--from-orbic SERIAL` mode reads an explicitly selected, authorized
ADB device. Use the helper's `--disable` option to clear direct-mode configuration.
Credentials are not intentionally printed or included in capture JSON. They are
stored on the board; physical access and flash backups can expose them.

Direct mode enables Wi-Fi association and HTTP traffic. Wi-Fi channel hopping
stops so Scout can stay on the hotspot channel; BLE remains passive. Downloads
and parsers have size and time bounds. Setup, joining, reading, offline, missing
recording and data-limit states appear on the OLED. A lost feed returns to unknown
rather than reporting a false zero. The public repository does not include Orbic
installation, DNS tunnel or relay services.

## Logs and host tools

```sh
python3 tools/scout_pull.py --help
python3 tools/scout_report.py --help
```

Logs may contain nearby device addresses, network names, aircraft identities and
locations. Keep them private unless you have reviewed what they contain. The
firmware does not upload captured identifiers to an external service. Direct
Orbic mode only requests the local hotspot API.

The repeat table holds 512 keys for 60 seconds with separate radio namespaces.
BLE observations wait 300 ms for nearby advertisement fragments; passive scanning
does not solicit scan responses. Unique counters and emitted-record counters have
different meanings; reboot resets run counters. Storage is bounded and a full
filesystem stops accepting new records rather than deleting earlier ones.

USB `s` requests a firmware/self-test status receipt and `d` dumps the log. The
`e` command erases the log: do not send it as part of routine checks. External USB
feeds can send `@cells N`, `@cell ARFCN ECI`, `@stingrays N` and `@stingray LEVEL`.

## Firmware updates

Back up logs and the complete flash privately before updating an existing board.
Do not erase flash, upload a filesystem image, or change partition layouts during
an application update. `ci/scout_release.py preflight` and `verify` provide log
backup and post-update receipt checks; see `--help`. They do not themselves flash
the board. The library release primitive requires an explicit source gate and is
not exposed as an automatic upload command. First-time installation and recovery
require a board-specific procedure. This extraction did not flash any hardware.

## Origin and license

Extracted without Git history from the Scout component of
[kernelpanic0x11/feather](https://github.com/kernelpanic0x11/feather), commit
`29c3628f1fccda37100b8658741ab3d8eddee9bb`. The bundled font header originated in
Feather's PixelPulse component. This repository builds independently of Feather.
Original project code is available under the MIT license; dependencies retain
their own licenses. See [THIRD_PARTY.md](THIRD_PARTY.md).
