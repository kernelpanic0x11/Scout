/*
 * Flock Scout.
 *
 * A standalone ESP32 with a 128x64 I2C OLED, doing what the deck sensor does
 * but naming the result on the glass: Wi-Fi is left unassociated and hops the
 * three non-overlapping channels reading beacons and probe requests, while
 * Bluetooth scans advertisements. A high confidence Flock signature takes over
 * the screen for eight seconds, and every sighting still goes out on USB as the
 * same JSON line the sensor prints, so the host readers work unchanged.
 *
 * The signature table lives in tools/camera_signatures.py and is mirrored here for
 * two reasons: this board has no host to ask, and a regex engine is more flash
 * than the rules are worth. Only the vendors' own signals are mirrored, the
 * full table's weaker tiers included so the log reads the same. The samples at
 * the bottom of this file are the guard: the Python tests read them and require
 * camera_signatures.classify to agree, so a rule cannot drift on one side only.
 */

#include <Arduino.h>
#include <ScoutBuildInfo.h>
#include "OrbicLink.h"
#include <FontGlyphs.h>
#include <LittleFS.h>
#include <NimBLEDevice.h>
#include <WiFi.h>
#include <Wire.h>
#include <ctype.h>
#include <esp_coexist.h>
#include <esp_mac.h>
#include <esp_wifi.h>
#include <string.h>

namespace {

// --------------------------------------------------------------------------
// The panel, as found by the probe: GND VCC SCL SDA is I2C, and this one sits
// on the ESP32's default pair at the SSD1306 address.
// --------------------------------------------------------------------------

const uint8_t kSda = 21;
const uint8_t kScl = 22;
const uint8_t kAddress = 0x3C;

// An SH1106 has 132 columns of memory behind a 128 pixel panel, so the glass
// starts at column 2; an SSD1306 starts at 0. A 0.96 inch module is usually the
// second and an 1.3 inch one the first, but both answer at 0x3C and look the
// same from outside, so the offset is read from the controller instead of
// assumed. Getting it wrong shifts everything two columns and leaves two
// columns of power-on noise at the right edge.
uint8_t g_offset = 0;
const char* g_chip = "ssd1306";
uint8_t g_status = 0xff;

// How far the content stays from the glass edge. Two columns of margin means a
// controller that is detected wrongly still has everything on screen, which is
// worth more than the two pixels it costs on a panel this size.
const int kInset = 2;
const int kLeft = kInset;
const int kRight = 127 - kInset;
const int kUsable = kRight - kLeft + 1;

uint8_t readStatus() {
    for (int attempt = 0; attempt < 2; ++attempt) {
        Wire.beginTransmission(kAddress);
        Wire.write(0x00);
        if (Wire.endTransmission(false) != 0) {
            return 0xff;
        }
        if (Wire.requestFrom((int)kAddress, 1) != 1) {
            continue;
        }
        const uint8_t value = Wire.read() & 0x0f;
        if (value) {
            return value;
        }
    }
    return 0xff;
}

uint8_t g_frame[128 * 64 / 8];

void pixel(int x, int y) {
    if (x < 0 || x > 127 || y < 0 || y > 63) {
        return;
    }
    g_frame[(y / 8) * 128 + x] |= (uint8_t)(1 << (y & 7));
}

// Both fonts are ASCII 32 to 95. A scale of two draws every lit pixel as a two
// by two block, which is how the numbers get to be the biggest thing on a panel
// this size.
void text(int x, int y, const char* message, bool big, uint8_t scale = 1) {
    const int width = big ? 6 : 4;
    const int height = big ? 8 : 6;
    for (const char* at = message; *at; ++at) {
        char letter = *at;
        if (letter >= 'a' && letter <= 'z') {
            letter = (char)(letter - 32);
        }
        int index = letter - 32;
        if (index < 0 || index > 63) {
            index = 0;
        }
        const uint8_t* glyph = big ? FONT_6x8_DATA[index] : FONT_4x6_DATA[index];
        for (int row = 0; row < height; ++row) {
            for (int col = 0; col < width; ++col) {
                if (!(glyph[row] & (0x80 >> col))) {
                    continue;
                }
                for (int dy = 0; dy < scale; ++dy) {
                    for (int dx = 0; dx < scale; ++dx) {
                        pixel(x + col * scale + dx, y + row * scale + dy);
                    }
                }
            }
        }
        x += (width + 1) * scale;
    }
}

int widthOf(const char* message, bool big, uint8_t scale = 1) {
    const size_t length = strlen(message);
    if (length == 0) {
        return 0;
    }
    return (int)(length * (big ? 7 : 5) * scale) - scale;
}

void centered(int y, const char* message, bool big, uint8_t scale = 1) {
    int x = kLeft + (kUsable - widthOf(message, big, scale)) / 2;
    if (x < kLeft) {
        x = kLeft;
    }
    text(x, y, message, big, scale);
}

void rule(int y) {
    for (int x = kLeft + 2; x <= kRight - 2; ++x) {
        pixel(x, y);
    }
}

void wipe() { memset(g_frame, 0, sizeof g_frame); }

void show() {
    for (uint8_t page = 0; page < 8; ++page) {
        Wire.beginTransmission(kAddress);
        Wire.write(0x00);
        Wire.write(0xB0 | page);
        Wire.write((uint8_t)(g_offset & 0x0f));
        Wire.write((uint8_t)(0x10 | (g_offset >> 4)));
        Wire.endTransmission();
        Wire.beginTransmission(kAddress);
        Wire.write(0x40);
        for (uint8_t x = 0; x < 128; ++x) {
            Wire.write(g_frame[x + page * 128]);
        }
        Wire.endTransmission();
    }
}

// The same bytes that went to the panel, as text, once per boot. It is the only
// way to read the glass back over a cable, and a clipped number shows up here
// as a character that ran off the right edge.
void dumpFrame(const char* label) {
    Serial.printf("frame %s\n", label);
    for (int y = 0; y < 64; ++y) {
        for (int x = 0; x < 128; ++x) {
            Serial.print((g_frame[(y / 8) * 128 + x] >> (y & 7)) & 1 ? '#' : '.');
        }
        Serial.println();
    }
}

void panelBegin() {
    static const uint8_t sequence[] = {
        0xAE, 0xD5, 0x80, 0xA8, 0x3F, 0xD3, 0x00, 0x40, 0x8D, 0x14, 0x20, 0x00, 0xA1,
        0xC8, 0xDA, 0x12, 0x81, 0xCF, 0xD9, 0xF1, 0xDB, 0x40, 0xA4, 0xA6, 0x2E, 0xAF};
    Wire.begin(kSda, kScl, 400000);
    Wire.setTimeOut(25);

    // The status register names the controller, which is the only thing on this
    // bus that can. 0x08 is an SH1106, 0x07 and 0x0f an SH1107, 0x06 and 0x03
    // an SSD1306. A module that will not answer is treated as an SSD1306,
    // because that is what a 0.96 inch one almost always is.
    g_status = readStatus();
    if (g_status == 0x08) {
        g_offset = 2;
        g_chip = "sh1106";
    } else if (g_status == 0x07 || g_status == 0x0f) {
        g_offset = 2;
        g_chip = "sh1107";
    }

    Wire.beginTransmission(kAddress);
    Wire.write(0x00);
    for (uint8_t value : sequence) {
        Wire.write(value);
    }
    // Both charge pump commands go out, because each controller ignores the
    // other's: 0x8D 0x14 on an SSD1306, 0xAD 0x8B on an SH1106.
    Wire.write(0xAD);
    Wire.write(0x8B);
    Wire.endTransmission();
    delay(20);
}

// --------------------------------------------------------------------------
// Signatures. Every rule below is a literal from tools/camera_signatures.py that
// yields Flock at high confidence, plus the weaker prefixes so the log says the
// same thing the deck's log would.
// --------------------------------------------------------------------------

const uint8_t kQuiet = 0;
const uint8_t kMedium = 1;
const uint8_t kHigh = 2;

struct Verdict {
    uint8_t level = kQuiet;
    const char* why = nullptr;
};

struct Oui {
    const char* prefix;
    uint8_t level;
    const char* why;
};

const Oui kOuis[] = {
    {"b4:1e:52", kHigh, "flock oui"},
    {"24:b2:b9", kMedium, "radio oui"},
    {"f4:6a:dd", kMedium, "radio oui"},
    {"d8:f3:bc", kMedium, "radio oui"},
    {"c0:35:32", kMedium, "radio oui"},
    {"70:c9:4e", kMedium, "radio oui"},
    {"3c:91:80", kMedium, "radio oui"},
    {"08:3a:88", kMedium, "radio oui"},
    {"14:5a:fc", kMedium, "radio oui"},
    {"80:30:49", kMedium, "radio oui"},
    {"9c:2f:9d", kMedium, "radio oui"},
    {"e0:0a:f6", kMedium, "radio oui"},
    {"e4:aa:ea", kMedium, "radio oui"},
    {"00:f4:8d", kMedium, "radio oui"},
    {"b8:35:32", kMedium, "radio oui"},
    {"94:08:53", kMedium, "radio oui"},
    {"74:4c:a1", kMedium, "radio oui"},
    {"f8:a2:d6", kMedium, "radio oui"},
    {"e8:d0:fc", kMedium, "radio oui"},
    {"e0:4f:43", kMedium, "radio oui"},
    {"b8:1e:a4", kMedium, "radio oui"},
    {"70:08:94", kMedium, "radio oui"},
    {"3c:71:bf", kMedium, "radio oui"},
    {"64:6e:69", kMedium, "radio oui"},
    {"48:27:ea", kMedium, "radio oui"},
    {"a4:cf:12", kMedium, "radio oui"},
    {"58:8e:81", kMedium, "battery oui"},
    {"ec:1b:bd", kMedium, "battery oui"},
    {"90:35:ea", kMedium, "battery oui"},
    {"94:34:69", kMedium, "battery oui"},
    {"f0:82:c0", kMedium, "battery oui"},
    {"d0:39:57", kMedium, "radio oui"},
    {"58:00:e3", kMedium, "radio oui"},
    {"5c:93:a2", kMedium, "radio oui"},
    {"38:5b:44", kMedium, "radio oui"},
    {"14:b5:cd", kMedium, "radio oui"},
};

const unsigned kCompany = 0x09c8;

char fold(char letter) { return (letter >= 'A' && letter <= 'Z') ? (char)(letter + 32) : letter; }

bool starts(const uint8_t* text, size_t length, const char* prefix) {
    size_t at = 0;
    for (; prefix[at]; ++at) {
        if (at >= length || fold((char)text[at]) != fold(prefix[at])) {
            return false;
        }
    }
    return true;
}

bool holds(const uint8_t* text, size_t length, const char* needle) {
    const size_t size = strlen(needle);
    for (size_t at = 0; at + size <= length; ++at) {
        size_t step = 0;
        for (; step < size; ++step) {
            if (fold((char)text[at + step]) != fold(needle[step])) {
                break;
            }
        }
        if (step == size) {
            return true;
        }
    }
    return false;
}

// The rest of the name has to be hex, so "fs-9f21" is a camera and "fs-weekly"
// is somebody's file server.
bool hexTail(const uint8_t* text, size_t length, size_t from, size_t least) {
    if (length < from + least) {
        return false;
    }
    for (size_t at = from; at < length; ++at) {
        if (!isxdigit(text[at])) {
            return false;
        }
    }
    return true;
}

// "Flock Guest" and "Flock Freight" are ordinary networks that mention the
// vendor, which is why they stay at medium instead of lighting the screen.
bool merelyMentions(const uint8_t* text, size_t length) {
    size_t at = 5;
    while (at < length && (text[at] == '-' || text[at] == ' ' || text[at] == '_')) {
        ++at;
    }
    static const char* words[] = {"guest", "freight"};
    for (const char* word : words) {
        size_t step = 0;
        for (; word[step]; ++step) {
            if (at + step >= length || fold((char)text[at + step]) != word[step]) {
                break;
            }
        }
        if (!word[step]) {
            return true;
        }
    }
    return false;
}

Verdict classifySsid(const uint8_t* text, size_t length) {
    if (starts(text, length, "flock")) {
        if (merelyMentions(text, length)) {
            return {kMedium, "flock mention"};
        }
        return {kHigh, "flock ssid"};
    }
    if (holds(text, length, "flck")) {
        return {kHigh, "test_flck ssid"};
    }
    if (holds(text, length, "fs ext battery")) {
        return {kHigh, "battery pack ssid"};
    }
    if (starts(text, length, "pigvision")) {
        return {kHigh, "pigvision ssid"};
    }
    if (starts(text, length, "fs-") && hexTail(text, length, 3, 4)) {
        return {kHigh, "flock ssid"};
    }
    return {};
}

Verdict classifyName(const uint8_t* text, size_t length) {
    if (starts(text, length, "penguin")) {
        return {kHigh, "penguin"};
    }
    if (starts(text, length, "fs ext battery")) {
        return {kHigh, "battery pack"};
    }
    if (starts(text, length, "fs-") && hexTail(text, length, 3, 4)) {
        return {kHigh, "flock bluetooth"};
    }
    if (starts(text, length, "flock")) {
        return {kHigh, "flock bluetooth"};
    }
    if (starts(text, length, "pigvision")) {
        return {kHigh, "pigvision bluetooth"};
    }
    if (starts(text, length, "rwls-")) {
        return {kHigh, "rwls bluetooth"};
    }
    return {};
}

Verdict classifyOui(const uint8_t* mac) {
    char prefix[9];
    snprintf(prefix, sizeof prefix, "%02x:%02x:%02x", mac[0], mac[1], mac[2]);
    for (const Oui& entry : kOuis) {
        if (strcmp(entry.prefix, prefix) == 0) {
            return {entry.level, entry.why};
        }
    }
    return {};
}

Verdict classify(const uint8_t* ssid, size_t ssidLength, const uint8_t* name, size_t nameLength,
                 int company, const uint8_t* mac) {
    Verdict best = classifySsid(ssid, ssidLength);
    Verdict byName = classifyName(name, nameLength);
    if (byName.level > best.level) {
        best = byName;
    }
    if (company == (int)kCompany) {
        best = {kHigh, "battery ble company"};
    }
    if (mac) {
        Verdict byOui = classifyOui(mac);
        if (byOui.level > best.level) {
            best = byOui;
        }
    }
    return best;
}

// --------------------------------------------------------------------------
// Radios. Both share one antenna, so Bluetooth is given half the air and the
// preference is set to balance rather than to starve either side.
// --------------------------------------------------------------------------

const uint8_t kChannels[] = {1, 6, 11};
const size_t kChannelCount = sizeof kChannels;
const uint32_t kHopMs = 250;
const uint32_t kRepeatMs = 60000;
const size_t kMemory = 512;
const size_t kQueue = 32;

struct Remembered {
    bool used = false;
    uint32_t key = 0;
    uint32_t stamp = 0;
};

struct Record {
    bool ble = false;
    uint8_t level = kQuiet;
    const char* why = nullptr;
    const char* frame = "";
    uint8_t mac[6] = {0};
    uint8_t textLength = 0;
    uint8_t text[32] = {0};
    // The manufacturer-specific payload, without the two company id bytes. It
    // is where the battery pack carries its serial, so it is the one part of an
    // advertisement a host cannot reconstruct later.
    uint8_t maker[26] = {0};
    uint8_t makerLength = 0;
    int8_t rssi = 0;
    uint8_t channel = 0;
    bool hasCompany = false;
    uint16_t company = 0;
    // True the first time this key is seen, so the panel counts devices rather
    // than the sixty second repeats the log keeps for a moving drive.
    bool newKey = false;
};

Remembered g_memory[kMemory];
portMUX_TYPE g_memoryMux = portMUX_INITIALIZER_UNLOCKED;

Record g_queue[kQueue];
size_t g_queueHead = 0;
size_t g_queueTail = 0;
portMUX_TYPE g_queueMux = portMUX_INITIALIZER_UNLOCKED;

const size_t kPendingBle = 32;
const uint32_t kMergeMs = 300;

struct PendingBle {
    bool used = false;
    uint32_t stamp = 0;
    Record record;
};

PendingBle g_pendingBle[kPendingBle];
portMUX_TYPE g_pendingBleMux = portMUX_INITIALIZER_UNLOCKED;

uint32_t g_channels = 0;
uint32_t g_lastHop = 0;
uint32_t g_lastBeat = 0;
uint32_t g_wifiCount = 0;
uint32_t g_bleCount = 0;
uint32_t g_wifiDevices = 0;
uint32_t g_bleDevices = 0;
uint32_t g_hits = 0;

// Cells come in on the cable from the host that reads Rayhunter, because this
// board has no receiver for the LTE modem's own recording. The host keeps the
// six hour memory and tells the board how many cells are known and when a new
// one appears, so the glass and the flash log show the same number.
uint32_t g_cells = 0;
bool g_cellsKnown = false;

// Rayhunter analyzer alerts come from the same host feed. The board does not
// repeat the analyzer text; the level is enough for the glass and the log.
uint32_t g_stingrays = 0;
bool g_stingraysKnown = false;

uint32_t fnv(uint32_t hash, const uint8_t* data, size_t length) {
    for (size_t at = 0; at < length; ++at) {
        hash ^= data[at];
        hash *= 16777619u;
    }
    return hash;
}

bool fresh(uint32_t key, uint32_t now, bool* added = nullptr) {
    bool send = true;
    taskENTER_CRITICAL(&g_memoryMux);
    Remembered* oldest = &g_memory[0];
    for (size_t at = 0; at < kMemory; ++at) {
        Remembered& slot = g_memory[at];
        if (slot.used && slot.key == key) {
            send = now - slot.stamp >= kRepeatMs;
            if (send) slot.stamp = now;
            if (added) *added = false;
            taskEXIT_CRITICAL(&g_memoryMux);
            return send;
        }
        if (!slot.used) {
            slot.used = true;
            slot.key = key;
            slot.stamp = now;
            if (added) *added = true;
            taskEXIT_CRITICAL(&g_memoryMux);
            return true;
        }
        if (slot.stamp < oldest->stamp) {
            oldest = &slot;
        }
    }
    oldest->key = key;
    oldest->stamp = now;
    if (added) *added = true;
    taskEXIT_CRITICAL(&g_memoryMux);
    return true;
}

void push(const Record& record) {
    taskENTER_CRITICAL(&g_queueMux);
    const size_t next = (g_queueHead + 1) % kQueue;
    if (next != g_queueTail) {
        g_queue[g_queueHead] = record;
        g_queueHead = next;
    }
    taskEXIT_CRITICAL(&g_queueMux);
}

bool pop(Record& out) {
    bool got = false;
    taskENTER_CRITICAL(&g_queueMux);
    if (g_queueTail != g_queueHead) {
        out = g_queue[g_queueTail];
        g_queueTail = (g_queueTail + 1) % kQueue;
        got = true;
    }
    taskEXIT_CRITICAL(&g_queueMux);
    return got;
}

// --------------------------------------------------------------------------
// Drone Remote ID. A compliant aircraft broadcasts who it is, where it is and
// where its pilot stands, either in Bluetooth service data with the ASTM UUID
// 0xFFFA or in a Wi-Fi beacon vendor tag / Wi-Fi Aware action frame. The parse
// mirrors tools/remote_id.py and the original Feather frame-capture parser, because the board has no
// host to ask while it is out on a drive.
// --------------------------------------------------------------------------

const uint8_t kRidSourceBle = 1;
const uint8_t kRidSourceWifi = 2;
const uint32_t kRidEmitMs = 1000;
const uint32_t kRidStaleMs = 45000;
const size_t kDroneSlots = 8;
const size_t kDroneQueue = 8;
const size_t kDroneMessage = 25;
const uint8_t kRidTag[] = {0xfa, 0x0b, 0xbc, 0x0d};
const uint8_t kNanOui[] = {0x50, 0x6f, 0x9a};
const uint8_t kNanService[] = {0x88, 0x69, 0x19, 0x9d, 0x92, 0x09};

const char* const kUaTypes[] = {"none",      "airplane",  "multirotor", "gyroplane",
                                "hybrid lift", "ornithopter", "glider",  "kite",
                                "balloon",   "airship",   "UAV",        "space vehicle",
                                "free balloon", "parachute", "rocket",  "tethered"};
const char* const kIdTypes[] = {"none", "serial", "CAA registration", "UTM UUID", "session"};

struct Drone {
    bool used = false;
    uint8_t mac[6] = {0};
    uint8_t source = 0;
    uint32_t first = 0;
    uint32_t last = 0;
    uint32_t emitted = 0;
    bool emittedOnce = false;
    uint8_t announced = 0;
    bool displayNotify = false;
    int8_t rssi = 0;
    uint8_t seenKinds = 0;
    char uasId[22] = {0};
    uint8_t uasLength = 0;
    bool hasIdentity = false;
    uint8_t uaType = 0;
    uint8_t idType = 0;
    bool hasPosition = false;
    int32_t lat = 0;
    int32_t lon = 0;
    bool hasAlt = false;
    uint16_t alt = 0;
    bool hasHeight = false;
    uint16_t height = 0;
    bool hasSpeed = false;
    uint8_t speed = 0;
    uint8_t flags = 0;
    bool hasHeading = false;
    uint16_t heading = 0;
    bool hasVertical = false;
    int8_t vertical = 0;
    bool hasSystem = false;
    int32_t operatorLat = 0;
    int32_t operatorLon = 0;
    bool hasOperator = false;
    char operatorId[22] = {0};
    uint8_t operatorLength = 0;
    bool hasSelf = false;
    char description[25] = {0};
    uint8_t descriptionLength = 0;
    bool hasAuth = false;
};

Drone gDroneSlots[kDroneSlots];
portMUX_TYPE gDroneMux = portMUX_INITIALIZER_UNLOCKED;
Drone gDroneQueue[kDroneQueue];
size_t gDroneHead = 0;
size_t gDroneTail = 0;
portMUX_TYPE gDroneQueueMux = portMUX_INITIALIZER_UNLOCKED;
uint32_t gDroneSeen = 0;

void markDrone(const Drone& drone);

uint16_t le16(const uint8_t* at) {
    return (uint16_t)at[0] | ((uint16_t)at[1] << 8);
}

int32_t le32(const uint8_t* at) {
    const uint32_t raw = (uint32_t)at[0] | ((uint32_t)at[1] << 8) | ((uint32_t)at[2] << 16) |
                         ((uint32_t)at[3] << 24);
    return (int32_t)raw;
}

void ridText(const uint8_t* raw, size_t size, char* out, size_t room, uint8_t& length) {
    while (size > 0 && (raw[size - 1] == 0 || raw[size - 1] == ' ')) {
        --size;
    }
    if (size >= room) {
        size = room - 1;
    }
    for (size_t at = 0; at < size; ++at) {
        const uint8_t value = raw[at];
        out[at] = (value >= 0x20 && value < 0x7f) ? (char)value : '?';
    }
    out[size] = 0;
    length = (uint8_t)size;
}

// Apply one 25-byte message to a drone, the same fields remote_id.read returns.
// A message whose field carries "no value" leaves what an earlier message set,
// because the aircraft alternates its messages and only some carry each field.
bool applyRidMessage(Drone& drone, const uint8_t* message) {
    const uint8_t kind = message[0] >> 4;
    if (kind > 5) {
        return false;
    }
    drone.seenKinds |= (uint8_t)(1u << kind);
    if (kind == 0) {
        drone.uaType = message[1] & 0x0f;
        drone.idType = message[1] >> 4;
        ridText(message + 2, 20, drone.uasId, sizeof drone.uasId, drone.uasLength);
        drone.hasIdentity = true;
    } else if (kind == 1) {
        const uint8_t flags = message[1];
        const uint8_t direction = message[2];
        const uint8_t speed = message[3];
        const int8_t vertical = (int8_t)message[4];
        drone.hasPosition = true;
        drone.flags = flags;
        drone.lat = le32(message + 5);
        drone.lon = le32(message + 9);
        const uint16_t alt = le16(message + 15);
        const uint16_t height = le16(message + 17);
        if (alt) {
            drone.hasAlt = true;
            drone.alt = alt;
        }
        if (height) {
            drone.hasHeight = true;
            drone.height = height;
        }
        if (speed != 255) {
            drone.hasSpeed = true;
            drone.speed = speed;
        }
        if (flags & 0x02) {
            if (direction <= 179) {
                drone.hasHeading = true;
                drone.heading = direction + 180;
            }
        } else if (direction != 255) {
            drone.hasHeading = true;
            drone.heading = direction;
        }
        if (vertical != 63) {
            drone.hasVertical = true;
            drone.vertical = vertical;
        }
    } else if (kind == 2) {
        drone.hasAuth = true;
    } else if (kind == 3) {
        drone.hasSelf = true;
        ridText(message + 2, 23, drone.description, sizeof drone.description,
                drone.descriptionLength);
    } else if (kind == 4) {
        drone.hasSystem = true;
        drone.operatorLat = le32(message + 2);
        drone.operatorLon = le32(message + 6);
    } else if (kind == 5) {
        ridText(message + 2, 20, drone.operatorId, sizeof drone.operatorId,
                drone.operatorLength);
    }
    return true;
}

void pushDrone(const Drone& drone) {
    taskENTER_CRITICAL(&gDroneQueueMux);
    const size_t next = (gDroneHead + 1) % kDroneQueue;
    if (next != gDroneTail) {
        gDroneQueue[gDroneHead] = drone;
        gDroneHead = next;
    }
    taskEXIT_CRITICAL(&gDroneQueueMux);
}

bool popDrone(Drone& out) {
    bool got = false;
    taskENTER_CRITICAL(&gDroneQueueMux);
    if (gDroneTail != gDroneHead) {
        out = gDroneQueue[gDroneTail];
        gDroneTail = (gDroneTail + 1) % kDroneQueue;
        got = true;
    }
    taskEXIT_CRITICAL(&gDroneQueueMux);
    return got;
}

void noteRidMessage(const uint8_t* mac, int8_t rssi, uint8_t source, const uint8_t* message) {
    const uint8_t kind = message[0] >> 4;
    if (kind > 5) {
        return;
    }
    const uint32_t now = millis();
    Drone snapshot;
    bool due = false;
    bool notify = false;
    taskENTER_CRITICAL(&gDroneMux);
    Drone* slot = nullptr;
    Drone* spare = nullptr;
    Drone* oldest = nullptr;
    for (Drone& entry : gDroneSlots) {
        if (entry.used && memcmp(entry.mac, mac, 6) == 0) {
            slot = &entry;
            break;
        }
        if (!entry.used && !spare) {
            spare = &entry;
        }
        if (entry.used && (!oldest || entry.last < oldest->last)) {
            oldest = &entry;
        }
    }
    bool created = false;
    if (slot && now - slot->last > kRidStaleMs) {
        memset(slot, 0, sizeof *slot);
        slot->used = true;
        memcpy(slot->mac, mac, 6);
        slot->first = now;
        created = true;
    }
    if (!slot) {
        slot = spare ? spare : oldest;
        memset(slot, 0, sizeof *slot);
        slot->used = true;
        memcpy(slot->mac, mac, 6);
        slot->first = now;
        created = true;
    }
    if (created) {
        ++gDroneSeen;
    }
    applyRidMessage(*slot, message);
    slot->last = now;
    slot->rssi = rssi;
    slot->source = source;
    const bool identity = slot->hasIdentity || slot->hasPosition;
    // Bit 1 says the screen has been told about this aircraft at all, bit 2
    // that it was told with the serial. A location-only advertisement can be
    // heard before the basic id, so the screen is refreshed once the serial
    // arrives instead of staying on the address.
    if (identity) {
        const bool firstAny = !(slot->announced & 1);
        const bool firstNamed = slot->uasLength && !(slot->announced & 2);
        if (firstAny || firstNamed) {
            slot->announced |= 1;
            if (slot->uasLength) {
                slot->announced |= 2;
            }
            notify = true;
        }
        if (notify || !slot->emittedOnce || now - slot->emitted >= kRidEmitMs) {
            slot->emittedOnce = true;
            slot->emitted = now;
            snapshot = *slot;
            due = true;
        }
    }
    taskEXIT_CRITICAL(&gDroneMux);
    if (due) {
        snapshot.displayNotify = notify;
        pushDrone(snapshot);
    }
}

// A pack says how many messages follow and how wide each one is; a single
// advertisement carries one message directly. This mirrors remote_id.unpack.
size_t ridMessages(const uint8_t* body, size_t length, const uint8_t* out[], size_t room) {
    if (!body || length < kDroneMessage || !room) {
        return 0;
    }
    size_t found = 0;
    if ((body[0] >> 4) == 0x0f) {
        if (length < 3) {
            return 0;
        }
        const uint8_t size = body[1];
        const uint8_t count = body[2];
        if (size < kDroneMessage || !count) {
            return 0;
        }
        for (size_t at = 0; at < count && found < room; ++at) {
            const size_t offset = 3 + at * size;
            if (offset + kDroneMessage > length) {
                break;
            }
            out[found++] = body + offset;
        }
        return found;
    }
    out[found++] = body;
    return found;
}

void noteRidPayload(const uint8_t* mac, int8_t rssi, uint8_t source, const uint8_t* body,
                    size_t length) {
    const uint8_t* messages[16];
    const size_t count = ridMessages(body, length, messages, sizeof messages / sizeof messages[0]);
    for (size_t at = 0; at < count; ++at) {
        noteRidMessage(mac, rssi, source, messages[at]);
    }
}

void noteRidBle(const NimBLEAdvertisedDevice* device) {
    if (!device->haveServiceData()) {
        return;
    }
    const NimBLEUUID wanted((uint16_t)0xfffa);
    const NimBLEAddress address = device->getAddress();
    const uint8_t count = device->getServiceDataCount();
    for (uint8_t at = 0; at < count; ++at) {
        if (!(device->getServiceDataUUID(at) == wanted)) {
            continue;
        }
        const std::string service = device->getServiceData(at);
        if (service.size() <= 2) {
            continue;
        }
        // NimBLE returns the bytes after the UUID: application code, counter,
        // then the message or pack.
        noteRidPayload(address.getVal(), (int8_t)device->getRSSI(), kRidSourceBle,
                      (const uint8_t*)service.data() + 2, service.size() - 2);
    }
}

void noteRidTag(const uint8_t* frame, size_t length, size_t offset, const uint8_t* address,
                int8_t rssi) {
    if (length <= offset) {
        return;
    }
    size_t at = offset;
    while (at + 2 <= length) {
        const uint8_t id = frame[at];
        const uint8_t size = frame[at + 1];
        if (at + 2 + size > length) {
            return;
        }
        if (id == 221 && size > (uint8_t)(sizeof kRidTag) &&
            memcmp(frame + at + 2, kRidTag, sizeof kRidTag) == 0) {
            // The vendor tag header is followed by one message counter byte.
            noteRidPayload(address, rssi, kRidSourceWifi, frame + at + 2 + sizeof kRidTag + 1,
                           (size_t)size - sizeof kRidTag - 1);
        }
        at += 2 + size;
    }
}

void noteNan(const uint8_t* frame, size_t length, int8_t rssi) {
    if (length < 30 || frame[24] != 0x04 || frame[25] != 0x09 ||
        memcmp(frame + 26, kNanOui, sizeof kNanOui) != 0 || frame[29] != 0x13) {
        return;
    }
    const uint8_t* address = frame + 10;
    size_t at = 30;
    while (at + 3 <= length) {
        const uint8_t attribute = frame[at];
        const uint16_t size = le16(frame + at + 1);
        if (at + 3 + size > length) {
            break;
        }
        const uint8_t* value = frame + at + 3;
        if (attribute == 3 && size >= 10 && memcmp(value, kNanService, sizeof kNanService) == 0) {
            size_t available = value[9];
            if (available > size - 10) {
                available = size - 10;
            }
            if (available > 1) {
                noteRidPayload(address, rssi, kRidSourceWifi, value + 11, available - 1);
            }
        }
        at += 3 + size;
    }
}

// Tagged parameters start at 24 on a probe request and 36 on a beacon, and only
// the SSID element is read. A hidden network reports by address only.
void noteSsid(const uint8_t* frame, size_t length, size_t offset, const uint8_t* address, int8_t rssi,
              const char* kind) {
    if (length <= offset) {
        return;
    }
    const uint32_t now = millis();
    size_t at = offset;
    while (at + 2 <= length) {
        const uint8_t id = frame[at];
        const uint8_t size = frame[at + 1];
        if (at + 2 + size > length) {
            return;
        }
        if (id == 0 && size > 0 && size <= 32) {
            const uint8_t salt = 0;
            uint32_t key = fnv(2166136261u, &salt, 1);
            key = fnv(key, address, 6);
            key = fnv(key, frame + at + 2, size);
            bool added = false;
            if (fresh(key, now, &added)) {
                Record record;
                record.newKey = added;
                record.frame = kind;
                record.rssi = rssi;
                record.channel = (uint8_t)WiFi.channel();
                memcpy(record.mac, address, 6);
                memcpy(record.text, frame + at + 2, size);
                record.textLength = size;
                const Verdict verdict = classify(record.text, size, nullptr, 0, -1, record.mac);
                record.level = verdict.level;
                record.why = verdict.why;
                push(record);
            }
        }
        at += 2 + size;
    }
}

void sniff(void* buffer, wifi_promiscuous_pkt_type_t type) {
    if (type != WIFI_PKT_MGMT) {
        return;
    }
    const wifi_promiscuous_pkt_t* packet = (wifi_promiscuous_pkt_t*)buffer;
    size_t length = packet->rx_ctrl.sig_len;
    if (length > 4) {
        length -= 4;  // the capture keeps the checksum, the frame does not
    }
    if (length < 24) {
        return;
    }
    const uint8_t* frame = packet->payload;
    const uint8_t subtype = (frame[0] >> 4) & 0x0f;
    if (subtype == 4) {
        noteSsid(frame, length, 24, frame + 10, packet->rx_ctrl.rssi, "probe");
    } else if (subtype == 8) {
        noteSsid(frame, length, 36, frame + 16, packet->rx_ctrl.rssi, "beacon");
        noteRidTag(frame, length, 36, frame + 16, packet->rx_ctrl.rssi);
    } else if (subtype == 5) {
        noteSsid(frame, length, 36, frame + 16, packet->rx_ctrl.rssi, "answer");
        noteRidTag(frame, length, 36, frame + 16, packet->rx_ctrl.rssi);
    } else if (subtype == 13) {
        noteNan(frame, length, packet->rx_ctrl.rssi);
    }
}

// A camera's battery pack often advertises with no name at all, so the company
// id is read before the name is looked at. Remote ID lives in service data, so
// it is checked before the name/company early return.
void noteDevice(const NimBLEAdvertisedDevice* device) {
    if (device->haveServiceData()) {
        noteRidBle(device);
    }
    const std::string name = device->getName();
    const std::string maker = device->getManufacturerData();
    int company = -1;
    if (maker.size() >= 2) {
        company = (int)((uint8_t)maker[0] | ((uint8_t)maker[1] << 8));
    }
    if (name.empty() && company < 0) {
        return;
    }
    const NimBLEAddress address = device->getAddress();
    const uint32_t now = millis();

    Record record;
    record.ble = true;
    record.frame = "ble";
    record.rssi = (int8_t)device->getRSSI();
    record.channel = (uint8_t)WiFi.channel();
    memcpy(record.mac, address.getVal(), 6);
    const size_t fits = name.size() < sizeof record.text ? name.size() : sizeof record.text;
    record.textLength = (uint8_t)fits;
    memcpy(record.text, name.data(), record.textLength);
    if (company >= 0) {
        record.hasCompany = true;
        record.company = (uint16_t)company;
    }
    // The company id is two bytes of the manufacturer data; what follows it is
    // kept, because a pack hides its serial there. Active scanning reports an
    // advertisement and its scan response separately, so the partial views are
    // merged for a moment before one line is written.
    if (maker.size() > 2) {
        const size_t keep = maker.size() - 2 < sizeof record.maker ? maker.size() - 2
                                                                    : sizeof record.maker;
        memcpy(record.maker, maker.data() + 2, keep);
        record.makerLength = (uint8_t)keep;
    }

    taskENTER_CRITICAL(&g_pendingBleMux);
    PendingBle* target = nullptr;
    PendingBle* spare = nullptr;
    PendingBle* oldest = nullptr;
    for (PendingBle& entry : g_pendingBle) {
        if (entry.used && memcmp(entry.record.mac, record.mac, 6) == 0) {
            target = &entry;
            break;
        }
        if (!entry.used && !spare) {
            spare = &entry;
        }
        if (entry.used && (!oldest || entry.stamp < oldest->stamp)) {
            oldest = &entry;
        }
    }
    if (target) {
        Record& held = target->record;
        if (record.textLength && (!held.textLength || record.textLength > held.textLength)) {
            memcpy(held.text, record.text, record.textLength);
            held.textLength = record.textLength;
        }
        if (record.hasCompany && !held.hasCompany) {
            held.hasCompany = true;
            held.company = record.company;
        }
        if (record.makerLength && record.makerLength > held.makerLength) {
            memcpy(held.maker, record.maker, record.makerLength);
            held.makerLength = record.makerLength;
        }
        if (record.rssi > held.rssi) {
            held.rssi = record.rssi;
        }
        held.channel = record.channel;
        target->stamp = now;
    } else {
        PendingBle* slot = spare ? spare : oldest;
        slot->used = true;
        slot->stamp = now;
        slot->record = record;
    }
    taskEXIT_CRITICAL(&g_pendingBleMux);
}

void flushPendingBle(uint32_t now) {
    while (true) {
        Record ready;
        bool found = false;
        taskENTER_CRITICAL(&g_pendingBleMux);
        for (PendingBle& entry : g_pendingBle) {
            if (entry.used && now - entry.stamp >= kMergeMs) {
                ready = entry.record;
                entry.used = false;
                found = true;
                break;
            }
        }
        taskEXIT_CRITICAL(&g_pendingBleMux);
        if (!found) {
            return;
        }
        const uint8_t salt = 1;
        uint32_t key = fnv(2166136261u, &salt, 1);
        key = fnv(key, ready.mac, 6);
        bool added = false;
        if (fresh(key, now, &added)) {
            ready.newKey = added;
            const Verdict verdict = classify(nullptr, 0, ready.text, ready.textLength,
                                             ready.hasCompany ? (int)ready.company : -1, ready.mac);
            ready.level = verdict.level;
            ready.why = verdict.why;
            push(ready);
        }
    }
}

class Advertisements : public NimBLEScanCallbacks {
    void onResult(const NimBLEAdvertisedDevice* device) override { noteDevice(device); }
};

wifi_promiscuous_filter_t g_filter = {
    .filter_mask = WIFI_PROMIS_FILTER_MASK_MGMT,
};

// NimBLE keeps every advertiser it has met in a list of its own, whether or not
// a callback took a copy, and a scan started with no duration and `is_continue`
// never empties that list: it cost 37 KB of heap in an 18 minute drive. A scan
// that ends by itself, restarted from the loop, clears the list on every start.
// `clearResults()` cannot do it directly, because it refuses while a scan is
// running, and a continuous one always is.
const uint32_t kScanMs = 10000;
NimBLEScan* g_scan = nullptr;

void keepScanning() {
    if (g_scan != nullptr && !g_scan->isScanning()) {
        g_scan->start(kScanMs, false);
    }
}

void startRadios() {
    // Bluetooth first. On this core, starting Wi-Fi first leaves the shared
    // controller in a state that makes NimBLE's init fail and reset the board.
    NimBLEDevice::init("flock-scout");
    g_scan = NimBLEDevice::getScan();
    g_scan->setScanCallbacks(new Advertisements(), false);
    g_scan->setActiveScan(false);  // receive only: never send BLE scan requests
    g_scan->setInterval(100);
    g_scan->setWindow(50);
    g_scan->start(kScanMs, false);
    WiFi.mode(WIFI_STA);
    WiFi.disconnect();
    esp_wifi_set_promiscuous_filter(&g_filter);
    esp_wifi_set_promiscuous_rx_cb(&sniff);
    esp_wifi_set_promiscuous(true);
    esp_wifi_set_channel(kChannels[0], WIFI_SECOND_CHAN_NONE);

    esp_coex_preference_set(ESP_COEX_PREFER_BALANCE);
}

// --------------------------------------------------------------------------
// The drive log. A board that leaves the laptop has to keep its own record, so
// every JSON line that goes out on the cable also goes into a file here, and
// one command on the cable reads it back. The lines are the same shape either
// way, so the host readers cannot tell a live drive from a pulled one.
// --------------------------------------------------------------------------

const char* kLogPath = "/scout.jsonl";
const size_t kBufferSize = 1024;
const size_t kReserve = 16 * 1024;

char g_buffer[kBufferSize];
size_t g_pending = 0;
bool g_logging = false;
bool g_logFull = false;
uint32_t g_dropped = 0;

bool logBegin() {
    if (!LittleFS.begin(false)) {  // never format an existing drive log on mount failure
        return false;
    }
    g_logging = true;
    return true;
}

void logFlush() {
    if (g_pending == 0) {
        return;
    }
    if (!g_logging) {
        g_pending = 0;
        return;
    }
    if (LittleFS.totalBytes() - LittleFS.usedBytes() < kReserve) {
        g_logFull = true;
        ++g_dropped;
        g_pending = 0;
        return;
    }
    File file = LittleFS.open(kLogPath, "a");
    if (!file) {
        g_logFull = true;
        ++g_dropped;
        g_pending = 0;
        return;
    }
    file.write((const uint8_t*)g_buffer, g_pending);
    file.close();
    g_pending = 0;
}

// One write path for the cable and the file, so a line cannot get into one and
// not the other.
class Tee : public Print {
   public:
    size_t write(uint8_t value) override {
        Serial.write(value);
        if (g_logging) {
            if (g_pending < kBufferSize) {
                g_buffer[g_pending++] = (char)value;
            } else {
                ++g_dropped;
            }
        }
        return 1;
    }
};

Tee g_out;

// The header and the end marker go out on the cable only, never into the file.
// Writing them through the tee appended a `log` line to the log every time it
// was read back, and the first one of those ended the next read early.
void logDump() {
    logFlush();
    File file = LittleFS.open(kLogPath, "r");
    const uint32_t bytes = file ? (uint32_t)file.size() : 0;
    Serial.printf("{\"k\":\"log\",\"bytes\":%lu,\"free\":%lu,\"full\":%u,\"dropped\":%lu}\n",
                  (unsigned long)bytes,
                  (unsigned long)(LittleFS.totalBytes() - LittleFS.usedBytes()), g_logFull ? 1 : 0,
                  (unsigned long)g_dropped);
    uint32_t lines = 0;
    uint32_t sent = 0;
    if (file) {
        while (sent < bytes) {
            const int value = file.read();
            if (value < 0) {
                break;
            }
            if (value == '\n') {
                ++lines;
            }
            Serial.write((uint8_t)value);
            ++sent;
        }
        file.close();
    }
    Serial.printf("{\"k\":\"logend\",\"lines\":%lu,\"sent\":%lu}\n", (unsigned long)lines,
                  (unsigned long)sent);
}

int g_selfTestPassed = 0;
int g_selfTestTotal = 0;

void printStatus() {
    logFlush();
    const OrbicState orbic = orbicState();
    uint8_t mac[6];
    esp_read_mac(mac, ESP_MAC_WIFI_STA);
    File file = LittleFS.open(kLogPath, "r");
    const uint32_t bytes = file ? (uint32_t)file.size() : 0;
    if (file) file.close();
    Serial.printf("{\"k\":\"status\",\"source\":\"%s\",\"built\":\"%s\","
                  "\"mac\":\"%02x:%02x:%02x:%02x:%02x:%02x\","
                  "\"passed\":%d,\"total\":%d,\"passive_ble\":true,"
                  "\"logging\":%s,\"bytes\":%lu,\"uptime\":%lu,"
                  "\"orbic_configured\":%s,\"orbic_connected\":%s,\"orbic_state\":\"%s\","
                  "\"cells_valid\":%s,\"alerts_valid\":%s,\"cells\":%lu,\"alerts\":%lu,\"wifi_channel\":%u}\n",
                  SCOUT_SOURCE, SCOUT_BUILT_AT, mac[0], mac[1], mac[2], mac[3], mac[4], mac[5],
                  g_selfTestPassed, g_selfTestTotal, g_logging ? "true" : "false",
                  (unsigned long)bytes, (unsigned long)millis(),
                  orbic.configured ? "true" : "false", orbic.connected ? "true" : "false", orbicStatusText(orbic.status),
                  orbic.cellsValid ? "true" : "false", orbic.alertsValid ? "true" : "false",
                  (unsigned long)orbic.cells, (unsigned long)orbic.alerts, (unsigned)orbic.channel);
}

void markCell(uint32_t arfcn, uint32_t eci);
void printCell(uint32_t arfcn, uint32_t eci);
void markStingray(const char* level);
void printStingray(const char* level);

const size_t kCommandSize = 512;
char g_command[kCommandSize];
size_t g_commandLength = 0;
bool g_commandOpen = false;

// Lines from the host start with @ so a plain 'd' or 'e' in a line can never
// be mistaken for the dump or erase command. The same parser still accepts
// those two single characters on their own, which is what the puller sends.
void handleCommand(const char* line) {
    if (strncmp(line, "@orbic ", 7) == 0) {
        const bool ok = orbicConfigure(line + 7);
        Serial.printf("{\"k\":\"orbic_config\",\"ok\":%s}\n", ok ? "true" : "false");
        if (ok) { Serial.flush(); delay(100); ESP.restart(); }
        return;
    }
    if (strncmp(line, "@cells ", 7) == 0) {
        char* end = nullptr;
        const unsigned long count = strtoul(line + 7, &end, 10);
        if (end == line + 7) {
            return;
        }
        while (*end == ' ' || *end == '\t') {
            ++end;
        }
        if (*end && *end != '\r') {
            return;
        }
        g_cells = count > 999999UL ? 999999UL : count;
        g_cellsKnown = true;
        return;
    }
    if (strncmp(line, "@cell ", 6) == 0) {
        char* end = nullptr;
        const unsigned long arfcn = strtoul(line + 6, &end, 10);
        if (end == line + 6 || arfcn > 65535UL) {
            return;
        }
        while (*end == ' ' || *end == '\t') {
            ++end;
        }
        if (!*end) {
            return;
        }
        char* stop = nullptr;
        const unsigned long eci = strtoul(end, &stop, 16);
        // tshark prints the cell identity as eight hex digits even though the
        // LTE field is 28 bits, so the check is width, not a 28-bit mask.
        if (stop == end || stop - end > 8) {
            return;
        }
        while (*stop == ' ' || *stop == '\t') {
            ++stop;
        }
        if (*stop && *stop != '\r') {
            return;
        }
        if (!g_cellsKnown) {
            g_cells = 1;
            g_cellsKnown = true;
        }
        printCell((uint32_t)arfcn, (uint32_t)eci);
        markCell((uint32_t)arfcn, (uint32_t)eci);
        return;
    }
    if (strncmp(line, "@stingrays ", 11) == 0) {
        char* end = nullptr;
        const unsigned long count = strtoul(line + 11, &end, 10);
        if (end == line + 11) {
            return;
        }
        while (*end == ' ' || *end == '\t') {
            ++end;
        }
        if (*end && *end != '\r') {
            return;
        }
        g_stingrays = count > 999999UL ? 999999UL : count;
        g_stingraysKnown = true;
        return;
    }
    if (strncmp(line, "@stingray", 9) == 0 && (line[9] == ' ' || line[9] == 0)) {
        const char* level = line + 9;
        while (*level == ' ' || *level == '\t') {
            ++level;
        }
        char clean[8] = {0};
        size_t length = 0;
        while (*level && *level != ' ' && *level != '\t' && *level != '\r' &&
               length < sizeof clean - 1) {
            char value = *level++;
            if (value >= 'A' && value <= 'Z') {
                value = (char)(value - 'A' + 'a');
            }
            if (value < 'a' || value > 'z') {
                return;
            }
            clean[length++] = value;
        }
        if (length == 0) {
            snprintf(clean, sizeof clean, "alert");
        }
        while (*level == ' ' || *level == '\t') {
            ++level;
        }
        if (*level && *level != '\r') {
            return;
        }
        if (!g_stingraysKnown) {
            g_stingrays = 1;
            g_stingraysKnown = true;
        }
        printStingray(clean);
        markStingray(clean);
    }
}

// Serial controls: d reads the log, s reports firmware health, and only e
// erases the log. Read/status replies never go into the saved drive.
void readCommand() {
    while (Serial.available()) {
        const int value = Serial.read();
        if (g_commandOpen) {
            if (value == '\r' || value == '\n') {
                g_command[g_commandLength] = 0;
                handleCommand(g_command);
                g_commandLength = 0;
                g_commandOpen = false;
            } else if (g_commandLength < kCommandSize - 1) {
                g_command[g_commandLength++] = (char)value;
            }
        } else if (value == '@') {
            g_command[0] = '@';
            g_commandLength = 1;
            g_commandOpen = true;
        } else if (value == 'd' || value == 'D') {
            logDump();
        } else if (value == 's' || value == 'S') {
            printStatus();
        } else if (value == 'e' || value == 'E') {
            logFlush();
            LittleFS.remove(kLogPath);
            g_logFull = false;
            g_dropped = 0;
            // Straight to the cable, like the header, so emptying the board
            // leaves an empty file rather than one that starts with a marker.
            Serial.println("{\"k\":\"erase\"}");
        }
    }
}

// --------------------------------------------------------------------------
// What goes out on the cable. Same keys as the sensor's lines, with the naming
// this board had to do itself added on the end.
// --------------------------------------------------------------------------

void printText(const uint8_t* data, size_t length) {
    g_out.print('"');
    for (size_t at = 0; at < length; ++at) {
        const uint8_t byte = data[at];
        if (byte == '"' || byte == '\\') {
            g_out.print('\\');
            g_out.print(char(byte));
        } else if (byte >= 0x20 && byte < 0x7f) {
            g_out.print(char(byte));
        } else {
            g_out.print('?');
        }
    }
    g_out.print('"');
}

void printRecord(const Record& record) {
    const uint32_t now = millis();
    if (record.ble) {
        g_out.printf("{\"k\":\"ble\",\"t\":%lu,\"addr\":\"%02x:%02x:%02x:%02x:%02x:%02x\","
                     "\"rssi\":%d",
                     (unsigned long)now, record.mac[0], record.mac[1], record.mac[2], record.mac[3],
                     record.mac[4], record.mac[5], record.rssi);
        if (record.hasCompany) {
            g_out.printf(",\"co\":\"%04x\"", (unsigned)record.company);
        }
        if (record.textLength) {
            g_out.print(",\"name\":");
            printText(record.text, record.textLength);
        }
        if (record.makerLength) {
            g_out.print(",\"md\":\"");
            for (uint8_t at = 0; at < record.makerLength; ++at) {
                g_out.printf("%02x", record.maker[at]);
            }
            g_out.print('"');
        }
    } else {
        g_out.printf("{\"k\":\"wifi\",\"t\":%lu,\"ch\":%u,\"rssi\":%d,\"ft\":\"%s\",\"mac\":",
                     (unsigned long)now, record.channel, record.rssi, record.frame);
        g_out.printf("\"%02x:%02x:%02x:%02x:%02x:%02x\",\"ssid\":", record.mac[0], record.mac[1],
                     record.mac[2], record.mac[3], record.mac[4], record.mac[5]);
        printText(record.text, record.textLength);
    }
    if (record.level) {
        g_out.printf(",\"vendor\":\"Flock\",\"conf\":\"%s\",\"why\":\"%s\"",
                     record.level == kHigh ? "high" : "medium", record.why);
    }
    g_out.println('}');
    logFlush();
}

void printCoord(int32_t value) {
    const bool negative = value < 0;
    const uint64_t magnitude = negative ? (uint64_t)(-(int64_t)value) : (uint64_t)value;
    g_out.printf("%s%lu.%07lu", negative ? "-" : "", (unsigned long)(magnitude / 10000000),
                 (unsigned long)(magnitude % 10000000));
}

void printRidName(const char* const* names, size_t count, uint8_t value) {
    if (value < count) {
        g_out.printf("\"%s\"", names[value]);
    } else {
        g_out.printf("\"%u\"", (unsigned)value);
    }
}

void printDrone(const Drone& drone) {
    const uint32_t now = millis();
    g_out.printf("{\"k\":\"drone\",\"t\":%lu,\"src\":\"%s\",\"mac\":\"%02x:%02x:%02x:%02x:%02x:%02x\","
                 "\"rssi\":%d",
                 (unsigned long)now, drone.source == kRidSourceBle ? "ble" : "wifi", drone.mac[0],
                 drone.mac[1], drone.mac[2], drone.mac[3], drone.mac[4], drone.mac[5], drone.rssi);
    if (drone.hasIdentity) {
        g_out.print(",\"uas_id\":");
        printText((const uint8_t*)drone.uasId, drone.uasLength);
        g_out.print(",\"ua_type\":");
        printRidName(kUaTypes, sizeof kUaTypes / sizeof kUaTypes[0], drone.uaType);
        g_out.print(",\"id_type\":");
        printRidName(kIdTypes, sizeof kIdTypes / sizeof kIdTypes[0], drone.idType);
    }
    if (drone.hasPosition) {
        g_out.print(",\"lat\":");
        printCoord(drone.lat);
        g_out.print(",\"lon\":");
        printCoord(drone.lon);
        if (drone.hasAlt) {
            g_out.printf(",\"alt_m\":%.1f", drone.alt * 0.5 - 1000.0);
        }
        if (drone.hasHeight) {
            g_out.printf(",\"height_m\":%.1f", drone.height * 0.5 - 1000.0);
        }
        if (drone.hasSpeed) {
            const double speed = drone.speed * ((drone.flags & 0x01) ? 0.75 : 0.25) +
                                 ((drone.flags & 0x01) ? 63.75 : 0.0);
            g_out.printf(",\"speed_mps\":%.2f", speed);
        }
        if (drone.hasHeading) {
            g_out.printf(",\"heading\":%u", (unsigned)drone.heading);
        }
        if (drone.hasVertical) {
            g_out.printf(",\"vertical_mps\":%.2f", drone.vertical * 0.5);
        }
    }
    if (drone.hasSystem) {
        g_out.print(",\"operator_lat\":");
        printCoord(drone.operatorLat);
        g_out.print(",\"operator_lon\":");
        printCoord(drone.operatorLon);
    }
    if (drone.operatorLength) {
        g_out.print(",\"operator_id\":");
        printText((const uint8_t*)drone.operatorId, drone.operatorLength);
    }
    if (drone.descriptionLength) {
        g_out.print(",\"description\":");
        printText((const uint8_t*)drone.description, drone.descriptionLength);
    }
    g_out.println('}');
    logFlush();
}

void printCell(uint32_t arfcn, uint32_t eci) {
    const uint32_t now = millis();
    g_out.printf("{\"k\":\"cell\",\"t\":%lu,\"arfcn\":%lu,\"eci\":\"%lx\"}\n",
                 (unsigned long)now, (unsigned long)arfcn, (unsigned long)eci);
    logFlush();
}

void printStingray(const char* level) {
    const uint32_t now = millis();
    g_out.printf("{\"k\":\"stingray\",\"t\":%lu,\"level\":\"%s\"}\n",
                 (unsigned long)now, level);
    logFlush();
}

// --------------------------------------------------------------------------
// The glass. Scanning is the resting state; a high confidence hit holds the
// detected screen for eight seconds so a drive-by can be read afterwards.
// --------------------------------------------------------------------------

const uint32_t kHoldMs = 8000;
const uint32_t kPageMs = 3000;
const uint32_t kHeadlineMs = 6000;
const size_t kHeadlines = 4;
const size_t kPages = 6;

bool g_detected = false;
uint32_t g_detectedUntil = 0;
char g_detectedText[19] = {0};
int8_t g_detectedRssi = 0;
uint8_t g_detectedChannel = 0;
const char* g_detectedFrame = "";
const char* g_detectedWhy = "";

bool g_droneDetected = false;
uint32_t g_droneUntil = 0;
char g_droneText[19] = {0};
char g_droneDetail[17] = {0};

bool g_cellDetected = false;
uint32_t g_cellUntil = 0;
uint32_t g_cellArfcn = 0;
uint32_t g_cellEci = 0;

bool g_stingrayDetected = false;
uint32_t g_stingrayUntil = 0;
char g_stingrayLevel[8] = "alert";

void markCell(uint32_t arfcn, uint32_t eci) {
    g_cellDetected = true;
    g_cellUntil = millis() + kHoldMs;
    g_cellArfcn = arfcn;
    g_cellEci = eci;
}

void markStingray(const char* level) {
    g_stingrayDetected = true;
    g_stingrayUntil = millis() + kHoldMs;
    snprintf(g_stingrayLevel, sizeof g_stingrayLevel, "%s", level);
}

void markDetected(const Record& record) {
    g_detected = true;
    g_detectedUntil = millis() + kHoldMs;
    g_detectedRssi = record.rssi;
    g_detectedChannel = record.channel;
    g_detectedFrame = record.frame;
    g_detectedWhy = record.why;
    // Eighteen characters is what one 6x8 line holds, and the name is the
    // shortest useful part of a sighting, so it is what stays.
    size_t length = record.textLength;
    if (length == 0) {
        snprintf(g_detectedText, sizeof g_detectedText, "no name %02x:%02x", record.mac[0],
                 record.mac[1]);
        return;
    }
    if (length > sizeof g_detectedText - 1) {
        length = sizeof g_detectedText - 1;
    }
    for (size_t at = 0; at < length; ++at) {
        const uint8_t byte = record.text[at];
        g_detectedText[at] = (byte >= 0x20 && byte < 0x7f) ? (char)byte : '?';
    }
    g_detectedText[length] = 0;
}

void markDrone(const Drone& drone) {
    g_droneDetected = true;
    g_droneUntil = millis() + kHoldMs;
    if (drone.uasLength) {
        size_t length = drone.uasLength;
        const char* start = drone.uasId;
        if (length > sizeof g_droneText - 1) {
            start += length - (sizeof g_droneText - 1);
            length = sizeof g_droneText - 1;
        }
        memcpy(g_droneText, start, length);
        g_droneText[length] = 0;
    } else {
        snprintf(g_droneText, sizeof g_droneText, "%02x:%02x:%02x:%02x:%02x:%02x", drone.mac[0],
                 drone.mac[1], drone.mac[2], drone.mac[3], drone.mac[4], drone.mac[5]);
    }
    const char* source = drone.source == kRidSourceBle ? "BLE" : "WIFI";
    if (drone.hasAlt) {
        const int altitude = (int)(drone.alt * 0.5 - 1000.0);
        snprintf(g_droneDetail, sizeof g_droneDetail, "ALT %dM %s", altitude, source);
    } else if (drone.hasHeight) {
        const int height = (int)(drone.height * 0.5 - 1000.0);
        snprintf(g_droneDetail, sizeof g_droneDetail, "HGT %dM %s", height, source);
    } else {
        snprintf(g_droneDetail, sizeof g_droneDetail, "RID %s", source);
    }
}

void clockText(char* out, size_t size) {
    const uint32_t seconds = millis() / 1000;
    snprintf(out, size, "%02lu:%02lu", (unsigned long)(seconds / 60), (unsigned long)(seconds % 60));
}

// A count that outgrows a line is shortened, because a value that is clipped at
// the edge reads as a different number.
void countText(char* out, size_t size, uint32_t count) {
    if (count < 1000) {
        snprintf(out, size, "%lu SEEN", (unsigned long)count);
    } else if (count < 10000) {
        snprintf(out, size, "%.1fK SEEN", count / 1000.0);
    } else {
        snprintf(out, size, "%luK SEEN", (unsigned long)(count / 1000));
    }
}

// The lower half is one fact at a time, three seconds each. Everything is 6x8
// and the value is twice that, because a number read from a moving car has to
// be the biggest thing on the glass.
void renderPage(size_t page) {
    char label[16] = {0};
    char value[16] = {0};
    switch (page) {
        case 0:
            snprintf(label, sizeof label, orbicState().configured ? "HOTSPOT CH" : "CHANNELS");
            if (orbicState().configured) snprintf(value, sizeof value, "%u", (unsigned)orbicState().channel);
            else snprintf(value, sizeof value, "%u [%u] %u", (unsigned)kChannels[0],
                          (unsigned)kChannels[g_channels], (unsigned)kChannels[2]);
            break;
        case 1:
            snprintf(label, sizeof label, "WI-FI");
            countText(value, sizeof value, g_wifiDevices);
            break;
        case 2:
            snprintf(label, sizeof label, "BLUETOOTH");
            countText(value, sizeof value, g_bleDevices);
            break;
        case 3:
            snprintf(label, sizeof label, "HITS");
            snprintf(value, sizeof value, "%lu", (unsigned long)g_hits);
            break;
        case 4:
            snprintf(label, sizeof label, "LOG");
            if (g_logFull) {
                snprintf(value, sizeof value, "FULL");
            } else {
                snprintf(value, sizeof value, "%.1fM FREE",
                         (LittleFS.totalBytes() - LittleFS.usedBytes()) / (1024.0 * 1024.0));
            }
            break;
        default:
            snprintf(label, sizeof label, "UPTIME");
            clockText(value, sizeof value);
            break;
    }
    centered(28, label, true);
    centered(40, value, true, 2);
}

void renderScanning(uint32_t now) {
    wipe();
    centered(2, "SCANNING FOR", true);

    // The dots are drawn where they will sit rather than by growing the string,
    // so the words do not shuffle sideways every 400 ms on a panel this small.
    // Each watched thing gets its own turn, so Remote ID, cell towers and
    // stingray alerts are scanning states rather than numbers hidden on a page.
    const char* const kHeadlineNames[] = {"FLOCK CAMERAS", "DRONES", "CELL TOWERS", "STINGRAYS"};
    const char* const kHeadlineReserved[] = {"FLOCK CAMERAS...", "DRONES...", "CELL TOWERS...",
                                             "STINGRAYS..."};
    const size_t turn = (now / kHeadlineMs) % kHeadlines;
    const char* headline = kHeadlineNames[turn];
    const int slot = widthOf(kHeadlineReserved[turn], true);
    const int left = kLeft + (kUsable - slot) / 2;
    text(left, 13, headline, true);
    const uint32_t dots = (now / 400) % 4;
    for (uint32_t dot = 0; dot < dots; ++dot) {
        text(left + (int)strlen(headline) * 7 + (int)dot * 7, 13, ".", true);
    }

    rule(23);

    if (turn == 1) {
        centered(28, "DRONES", true);
        char value[16] = {0};
        countText(value, sizeof value, gDroneSeen);
        centered(40, value, true, 2);
    } else if (turn == 2) {
        centered(28, "CELL TOWERS", true);
        char value[16] = {0};
        if (g_cellsKnown) {
            countText(value, sizeof value, g_cells);
        } else {
            snprintf(value, sizeof value, "--");
        }
        centered(40, value, true, 2);
        centered(55, orbicStatusText(orbicState().status), false);
    } else if (turn == 3) {
        centered(28, "STINGRAYS", true);
        char value[16] = {0};
        if (g_stingraysKnown) {
            countText(value, sizeof value, g_stingrays);
        } else {
            snprintf(value, sizeof value, "--");
        }
        centered(40, value, true, 2);
        centered(55, orbicStatusText(orbicState().status), false);
    } else {
        const size_t page = (now / kPageMs) % kPages;
        renderPage(page);

        // Which page is showing, so the bottom half is not mistaken for the only
        // number the board has.
        const int width = (int)(kPages * 3 + (kPages - 1) * 3);
        int x = (128 - width) / 2;
        for (size_t dot = 0; dot < kPages; ++dot) {
            const int tall = dot == page ? 4 : 2;
            for (int dy = 0; dy < tall; ++dy) {
                for (int dx = 0; dx < 3; ++dx) {
                    pixel(x + dx, 60 - (tall - 2) + dy);
                }
            }
            x += 6;
        }
    }
}

void renderDetected() {
    wipe();
    for (int x = 0; x < 128; ++x) {
        for (int y = 0; y < 2; ++y) {
            pixel(x, y);
        }
    }
    centered(4, "FLOCK CAMERAS", true);
    centered(15, "DETECTED", true);
    rule(29);

    centered(35, g_detectedText, true);
    char detail[20];
    snprintf(detail, sizeof detail, "%s CH %u %d", g_detectedFrame, (unsigned)g_detectedChannel,
             g_detectedRssi);
    centered(47, detail, true);
}

void renderDroneDetected() {
    wipe();
    for (int x = 0; x < 128; ++x) {
        for (int y = 0; y < 2; ++y) {
            pixel(x, y);
        }
    }
    centered(4, "DRONES", true);
    centered(15, "DETECTED", true);
    rule(29);
    centered(35, g_droneText, true);
    centered(47, g_droneDetail, true);
}

void renderCellDetected() {
    wipe();
    for (int x = 0; x < 128; ++x) {
        for (int y = 0; y < 2; ++y) {
            pixel(x, y);
        }
    }
    centered(4, "CELL TOWERS", true);
    centered(15, "DETECTED", true);
    rule(29);
    char line[20];
    snprintf(line, sizeof line, "CH %lu", (unsigned long)g_cellArfcn);
    centered(35, line, true);
    snprintf(line, sizeof line, "ECI %08lX", (unsigned long)g_cellEci);
    centered(47, line, true);
}

void renderStingrayDetected() {
    wipe();
    for (int x = 0; x < 128; ++x) {
        for (int y = 0; y < 2; ++y) {
            pixel(x, y);
        }
    }
    centered(4, "STINGRAYS", true);
    centered(15, "DETECTED", true);
    rule(29);
    char line[8] = {0};
    for (size_t at = 0; g_stingrayLevel[at] && at + 1 < sizeof line; ++at) {
        const char value = g_stingrayLevel[at];
        line[at] = (value >= 'a' && value <= 'z') ? (char)(value - 'a' + 'A') : value;
    }
    char detail[24];
    snprintf(detail, sizeof detail, "RAYHUNTER %s", line);
    centered(35, detail, true);
    centered(47, "UNCONFIRMED", true);
}

// The outermost pixels, one row and one column, drawn exactly on the glass edge
// rather than inside the margin. It is the only honest test of the column
// offset: with the right one, all four sides are visible.
void renderBorder() {
    wipe();
    for (int x = 0; x < 128; ++x) {
        pixel(x, 0);
        pixel(x, 63);
    }
    for (int y = 0; y < 64; ++y) {
        pixel(0, y);
        pixel(127, y);
    }
}

void leaveFlock(uint32_t now) {
    if (g_detected) {
        g_detected = false;
        g_out.printf("{\"k\":\"clear\",\"t\":%lu,\"why\":\"%s\"}\n", (unsigned long)now,
                     g_detectedWhy);
        logFlush();
    }
}

// --------------------------------------------------------------------------
// The samples the Python tests read. Each one is a shape a camera or its
// battery has actually announced, plus two ordinary networks so a false
// positive has somewhere to show up.
// --------------------------------------------------------------------------

struct Sample {
    const char* ssid;
    const char* name;
    int company;
    const char* mac;
    uint8_t level;
};

const Sample kSamples[] = {
    {"Flock-1a2b3c", "", -1, "", kHigh},
    {"Flock Guest", "", -1, "", kMedium},
    {"Flock Freight 12", "", -1, "", kMedium},
    {"flockcam-7", "", -1, "", kHigh},
    {"pigvision", "", -1, "", kHigh},
    {"fs-9f21", "", -1, "", kHigh},
    {"test_flck", "", -1, "", kHigh},
    {"FS Ext Battery", "", -1, "", kHigh},
    {"", "penguin-3", -1, "", kHigh},
    {"", "RWLS-1234", -1, "", kHigh},
    {"", "", 0x09c8, "", kHigh},
    {"", "", -1, "b4:1e:52:00:00:01", kHigh},
    {"", "", -1, "24:b2:b9:11:22:33", kMedium},
    {"FRITZ!Box 7590", "", -1, "", kQuiet},
    {"Neighbour-5G", "Watch-3", -1, "", kQuiet},
};

void readMac(const char* text, uint8_t* out) {
    unsigned values[6] = {0};
    if (text && strlen(text) >= 17) {
        sscanf(text, "%x:%x:%x:%x:%x:%x", &values[0], &values[1], &values[2], &values[3], &values[4],
               &values[5]);
    }
    for (int at = 0; at < 6; ++at) {
        out[at] = (uint8_t)values[at];
    }
}

// A full six-message pack and one single location message, both generated
// by the Python tests with remote_id helpers. The boot self test parses them
// with the same code the radios use, and tests/test_scout_signatures.py reads
// this table back through remote_id, so the two parsers cannot drift apart.
struct RidSample {
    const char* payload;
    const char* uas;
    const char* description;
    const char* operatorId;
    int32_t lat;
    int32_t lon;
    int32_t operatorLat;
    int32_t operatorLon;
    int16_t alt;
    int16_t height;
    int8_t speed;
    int16_t heading;
    int8_t vertical;
};

const int32_t kNoCoord = INT32_MIN;

const RidSample kRidSamples[] = {
    {"f219060212313538314635424b44323235463030413041310000000011005a280578d9041898ade6d30000b80bf00a00000000000020010101010101010101010101010101010101010101010101300073757276657920666c69676874000000000000000000004000c04a0518007fe4d3000000000000000000000000000000500070696c6f742d3432000000000000000000000000000000",
     "1581F5BKD225F00A0A1", "survey flight", "pilot-42", 402971000, -739857000, 403000000,
     -740000000, 3000, 2800, 40, 90, 5},
    {"11005a280578d9041898ade6d30000b80bf00a000000000000", "", "", "", 402971000,
     -739857000, -2147483648, -2147483648, 3000, 2800, 40, 90, 5},
    {"11024b280578d9041898ade6d30000b80bf00a000000000000", "", "", "", 402971000, -739857000,
     -2147483648, -2147483648, 3000, 2800, 40, 255, 5},
    {"11024c280578d9041898ade6d30000b80bf00a000000000000", "", "", "", 402971000, -739857000,
     -2147483648, -2147483648, 3000, 2800, 40, 256, 5},
    {"110278280578d9041898ade6d30000b80bf00a000000000000", "", "", "", 402971000, -739857000,
     -2147483648, -2147483648, 3000, 2800, 40, 300, 5},
    {"1102b3280578d9041898ade6d30000b80bf00a000000000000", "", "", "", 402971000, -739857000,
     -2147483648, -2147483648, 3000, 2800, 40, 359, 5},

};

uint8_t hexDigit(char value) {
    if (value >= '0' && value <= '9') {
        return (uint8_t)(value - '0');
    }
    if (value >= 'a' && value <= 'f') {
        return (uint8_t)(value - 'a' + 10);
    }
    if (value >= 'A' && value <= 'F') {
        return (uint8_t)(value - 'A' + 10);
    }
    return 0;
}

size_t fromHex(const char* text, uint8_t* out, size_t room) {
    const size_t digits = strlen(text);
    size_t length = 0;
    for (size_t at = 0; at + 1 < digits && length < room; at += 2) {
        out[length++] = (uint8_t)((hexDigit(text[at]) << 4) | hexDigit(text[at + 1]));
    }
    return length;
}

bool ridMatches(const Drone& drone, const RidSample& sample) {
    if (sample.uas[0] &&
        (!drone.hasIdentity || strcmp(drone.uasId, sample.uas) != 0 || drone.uaType != 2 ||
         drone.idType != 1)) {
        return false;
    }
    if (sample.description[0] &&
        (!drone.hasSelf || strcmp(drone.description, sample.description) != 0)) {
        return false;
    }
    if (sample.operatorId[0] &&
        (strcmp(drone.operatorId, sample.operatorId) != 0 || drone.operatorLength == 0)) {
        return false;
    }
    if (sample.lat != kNoCoord &&
        (!drone.hasPosition || drone.lat != sample.lat || drone.lon != sample.lon)) {
        return false;
    }
    if (sample.alt >= 0 && (!drone.hasAlt || drone.alt != (uint16_t)sample.alt)) {
        return false;
    }
    if (sample.height >= 0 && (!drone.hasHeight || drone.height != (uint16_t)sample.height)) {
        return false;
    }
    if (sample.speed >= 0 && (!drone.hasSpeed || drone.speed != (uint8_t)sample.speed)) {
        return false;
    }
    if (sample.heading >= 0 && (!drone.hasHeading || drone.heading != (uint16_t)sample.heading)) {
        return false;
    }
    if (sample.vertical >= 0 &&
        (!drone.hasVertical || drone.vertical != (int8_t)sample.vertical)) {
        return false;
    }
    if (sample.operatorLat != kNoCoord &&
        (!drone.hasSystem || drone.operatorLat != sample.operatorLat ||
         drone.operatorLon != sample.operatorLon)) {
        return false;
    }
    return true;
}

int selfTest() {
    int passed = 0;
    for (const Sample& sample : kSamples) {
        uint8_t mac[6];
        readMac(sample.mac, mac);
        const Verdict verdict =
            classify((const uint8_t*)sample.ssid, strlen(sample.ssid), (const uint8_t*)sample.name,
                     strlen(sample.name), sample.company, sample.mac[0] ? mac : nullptr);
        if (verdict.level == sample.level) {
            ++passed;
        } else {
            g_out.printf("{\"k\":\"selftest\",\"ssid\":\"%s\",\"name\":\"%s\",\"want\":%u,"
                         "\"got\":%u}\n",
                         sample.ssid, sample.name, (unsigned)sample.level, (unsigned)verdict.level);
        }
    }
    for (const RidSample& sample : kRidSamples) {
        uint8_t body[200];
        const size_t size = fromHex(sample.payload, body, sizeof body);
        const uint8_t* messages[16];
        const size_t count =
            ridMessages(body, size, messages, sizeof messages / sizeof messages[0]);
        Drone drone;
        for (size_t at = 0; at < count; ++at) {
            applyRidMessage(drone, messages[at]);
        }
        if (ridMatches(drone, sample)) {
            ++passed;
        } else {
            g_out.printf("{\"k\":\"selftest\",\"rid\":\"%u\",\"want\":\"%s\",\"got\":\"%s\"}\n",
                         (unsigned)(&sample - kRidSamples), sample.uas, drone.uasId);
        }
    }
    return passed;
}

}  // namespace

void setup() {
    Serial.begin(115200);
    delay(400);

    uint8_t base[6];
    esp_read_mac(base, ESP_MAC_WIFI_STA);

    panelBegin();
    const bool logging = logBegin();
    const int passed = selfTest();
    g_selfTestPassed = passed;
    g_selfTestTotal = sizeof kSamples / sizeof kSamples[0] + sizeof kRidSamples / sizeof kRidSamples[0];
    g_out.printf("{\"k\":\"boot\",\"chip\":\"%s\",\"mac\":\"%02x:%02x:%02x:%02x:%02x:%02x\","
                 "\"channels\":\"1,6,11\",\"display\":\"%s@0x%02x\",\"selftest\":\"%d/%d\","
                 "\"logging\":%u,\"heap\":%lu}\n",
                 ESP.getChipModel(), base[0], base[1], base[2], base[3], base[4], base[5], g_chip,
                 kAddress, passed,
                 (int)(sizeof kSamples / sizeof kSamples[0] +
                       sizeof kRidSamples / sizeof kRidSamples[0]),
                 logging ? 1 : 0, (unsigned long)ESP.getFreeHeap());
    g_out.printf("{\"k\":\"panel\",\"controller\":\"%s\",\"offset\":%u,\"status\":\"0x%02x\","
                 "\"margin\":%d}\n",
                 g_chip, (unsigned)g_offset, (unsigned)g_status, kInset);
    logFlush();
    startRadios();
    orbicBegin();

    // A border on the glass edge first, so the column offset can be confirmed
    // by eye, then both named states, labelled as a test. The radios are already
    // listening, so nothing is missed while the splash is up.
    renderBorder();
    show();
    dumpFrame("border");
    delay(1200);

    g_detected = true;
    snprintf(g_detectedText, sizeof g_detectedText, "FLOCK-1A2B3C");
    g_detectedRssi = -61;
    g_detectedChannel = 6;
    g_detectedFrame = "self test";
    renderDetected();
    show();
    dumpFrame("detected");
    delay(4000);

    g_detected = false;
    renderScanning(millis());
    show();
    dumpFrame("scanning");
}

void loop() {
    const uint32_t now = millis();

    keepScanning();

    const OrbicState orbic = orbicState();
    if (!orbic.configured && now - g_lastHop >= kHopMs) {
        g_lastHop = now;
        g_channels = (g_channels + 1) % kChannelCount;
        esp_wifi_set_channel(kChannels[g_channels], WIFI_SECOND_CHAN_NONE);
    }

    static uint32_t orbicGeneration = 0, previousCells = 0, previousAlerts = 0;
    static bool cellBaseline = false, alertBaseline = false;
    if (orbic.configured) {
        if (orbicGeneration != orbic.generation) {
            cellBaseline = alertBaseline = false;
            orbicGeneration = orbic.generation;
        }
        if (orbic.cellsValid) {
            if (cellBaseline && orbic.cells > previousCells) {
                markCell(orbic.lastChannel, orbic.lastIdentity);
                printCell(orbic.lastChannel, orbic.lastIdentity);
            }
            previousCells = orbic.cells; cellBaseline = true;
        }
        if (orbic.alertsValid) {
            if (alertBaseline && orbic.alerts > previousAlerts) {
                markStingray("alert"); printStingray("alert");
            }
            previousAlerts = orbic.alerts; alertBaseline = true;
        }
        g_cellsKnown = orbic.cellsValid;
        g_stingraysKnown = orbic.alertsValid;
        if (orbic.cellsValid) g_cells = orbic.cells;
        if (orbic.alertsValid) g_stingrays = orbic.alerts;
    }
    flushPendingBle(now);

    Record record;
    size_t drained = 0;
    while (drained++ < 8 && pop(record)) {
        printRecord(record);
        if (record.ble) {
            ++g_bleCount;
            if (record.newKey) {
                ++g_bleDevices;
            }
        } else {
            ++g_wifiCount;
            if (record.newKey) {
                ++g_wifiDevices;
            }
        }
        if (record.level == kHigh) {
            ++g_hits;
            markDetected(record);
        }
    }

    Drone drone;
    size_t droneDrained = 0;
    while (droneDrained++ < 8 && popDrone(drone)) {
        if (drone.displayNotify) markDrone(drone);
        printDrone(drone);
    }

    if (now - g_lastBeat >= 15000) {
        g_lastBeat = now;
        g_out.printf("{\"k\":\"beat\",\"t\":%lu,\"ch\":%u,\"heap\":%lu,\"hits\":%lu,\"wifi\":%lu,"
                     "\"ble\":%lu,\"cells\":%lu,\"cellfeed\":%u,\"stingrays\":%lu,"
                     "\"stingrayfeed\":%u,\"free\":%lu,\"full\":%u,\"dropped\":%lu}\n",
                     (unsigned long)now, (unsigned)(orbic.configured ? orbic.channel : kChannels[g_channels]),
                     (unsigned long)ESP.getFreeHeap(), (unsigned long)g_hits,
                     (unsigned long)g_wifiCount, (unsigned long)g_bleCount,
                     (unsigned long)g_cells, g_cellsKnown ? 1 : 0,
                     (unsigned long)g_stingrays, g_stingraysKnown ? 1 : 0,
                     (unsigned long)(LittleFS.totalBytes() - LittleFS.usedBytes()),
                     g_logFull ? 1 : 0, (unsigned long)g_dropped);
        logFlush();
    }

    readCommand();

    if (g_stingrayDetected && now >= g_stingrayUntil) {
        g_stingrayDetected = false;
    }
    if (g_droneDetected && now >= g_droneUntil) {
        g_droneDetected = false;
    }
    if (g_cellDetected && now >= g_cellUntil) {
        g_cellDetected = false;
    }

    if (g_stingrayDetected) {
        leaveFlock(now);
        renderStingrayDetected();
    } else if (g_detected && now < g_detectedUntil) {
        renderDetected();
    } else if (g_droneDetected) {
        leaveFlock(now);
        renderDroneDetected();
    } else if (g_cellDetected) {
        leaveFlock(now);
        renderCellDetected();
    } else {
        leaveFlock(now);
        renderScanning(now);
    }
    show();
    delay(60);
}
