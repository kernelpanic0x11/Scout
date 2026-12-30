# Dependencies

PlatformIO downloads the ESP32 Arduino framework, NimBLE-Arduino, ArduinoJson,
and the Unity test framework. They are separate upstream projects; the MIT
license in this repository does not replace their licenses. Consult the license
files in the resolved PlatformIO packages before distributing compiled firmware.
No downloaded dependency sources or precompiled firmware are vendored here.

The font header in `lib/scout-font` is extracted from this project's original
PixelPulse code, retaining its comments and data.

Resolved direct libraries: NimBLE-Arduino 2.6.1 (Apache-2.0), ArduinoJson 6.21.6
(MIT), and Unity 2.6.1 (MIT). NimBLE includes additional upstream notices in its
`src/nimble` tree, including TinyCrypt. Preserve those notices when redistributing.
