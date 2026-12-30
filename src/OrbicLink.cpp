#include "OrbicLink.h"
#include <ArduinoJson.h>
#include <HTTPClient.h>
#include <Preferences.h>
#include <WiFi.h>
#include <OrbicCapture.h>
#include <OrbicReport.h>
#include <new>

namespace {
portMUX_TYPE mux = portMUX_INITIALIZER_UNLOCKED;
OrbicState shared;
char ssid[33] = {}, password[65] = {};
const uint32_t kPollMs = 30000;
void publish(OrbicState s) {
    taskENTER_CRITICAL(&mux); shared = s; taskEXIT_CRITICAL(&mux);
}
class Sink : public Stream {
public:
    bool ok = true;
    size_t bytes = 0;
    uint32_t started = millis();
    virtual void take(uint8_t) = 0;
    size_t write(uint8_t b) override { return write(&b, 1); }
    size_t write(const uint8_t* p, size_t n) override {
        if (!ok || n > 8 * 1024 * 1024 - bytes || millis() - started > 30000) { ok = false; return 0; }
        bytes += n;
        for (size_t i = 0; i < n; ++i) take(p[i]);
        return ok ? n : 0;
    }
    int available() override { return 0; }
    int read() override { return -1; }
    int peek() override { return -1; }
    void flush() override {}
};
class TextSink : public Sink {
public:
    char data[16385] = {};
    void take(uint8_t b) override {
        if (used >= sizeof data - 1) { ok = false; return; }
        data[used++] = char(b); data[used] = 0;
    }
    size_t used = 0;
};
class CaptureSink : public Sink {
public:
    orbic::Capture parser;
    void take(uint8_t b) override { parser.put(b); if (!parser.valid) ok = false; }
};
class ReportSink : public Sink {
public:
    orbic::Report parser;
    void take(uint8_t b) override { parser.put(b); if (!parser.valid) ok = false; }
    void finish() { parser.finish(); ok &= parser.complete(); }
};

bool get(const String& url, Sink& sink) {
    WiFiClient client;
    HTTPClient http;
    http.setConnectTimeout(4000); http.setTimeout(8000); http.setReuse(false);
    if (!http.begin(client, url)) return false;
    int code = http.GET();
    int sent = code == 200 ? http.writeToStream(&sink) : -1;
    http.end();
    return code == 200 && sent >= 0 && sink.ok;
}
void worker(void*) {
    OrbicState state; state.configured = true;
    WiFi.setAutoReconnect(true);
    WiFi.begin(ssid, password);
    uint32_t lastAttempt = millis();
    String previousRecording;
    while (true) {
        if (WiFi.status() != WL_CONNECTED) {
            state.connected = state.cellsValid = state.alertsValid = false;
            state.status = OrbicState::Joining; publish(state);
            if (millis() - lastAttempt >= 20000) {
                WiFi.reconnect(); lastAttempt = millis();
            }
            vTaskDelay(pdMS_TO_TICKS(1000)); continue;
        }
        state.connected = true; state.channel = WiFi.channel();
        state.status = OrbicState::Reading; publish(state);
        state.cellsValid = state.alertsValid = false;
        String base = "http://" + WiFi.gatewayIP().toString() + ":8080";
        String recording;
        // Allocate the bounded manifest buffer on the heap, not the task stack.
        auto* manifest = new (std::nothrow) TextSink;
        bool got = manifest && get(base + "/api/qmdl-manifest", *manifest);
        if (got) {
            StaticJsonDocument<96> filter; filter["current_entry"]["name"] = true;
            StaticJsonDocument<256> doc;
            if (!deserializeJson(doc, manifest->data, DeserializationOption::Filter(filter)) && doc.is<JsonObject>() && doc.containsKey("current_entry")) {
                JsonVariant entry = doc["current_entry"];
                if (entry.isNull()) recording = "";
                else if (entry.is<JsonObject>() && entry["name"].is<const char*>()) recording = entry["name"].as<String>();
                else got = false;
            } else got = false;
        }
        bool limited = manifest && !manifest->ok;
        delete manifest;
        if (got && recording.length()) {
            bool safe = recording.length() <= 32;
            for (size_t i = 0; i < recording.length(); ++i) safe &= isDigit(recording[i]);
            if (!safe) got = false;
            else {
                if (recording != previousRecording) { ++state.generation; previousRecording = recording; }
                auto* capture = new (std::nothrow) CaptureSink;
                state.cellsValid = capture && get(base + "/api/pcap/" + recording, *capture) && capture->parser.complete();
                if (state.cellsValid) {
                    state.cells = capture->parser.count();
                    if (state.cells) {
                        const auto& last = capture->parser.cell(state.cells - 1);
                        state.lastChannel = last.channel; state.lastIdentity = last.identity;
                    }
                }
                limited |= capture && !capture->ok;
                delete capture;
                auto* report = new (std::nothrow) ReportSink;
                bool reportGot = report && get(base + "/api/analysis-report/" + recording, *report);
                if (report) report->finish();
                state.alertsValid = reportGot && report->ok;
                if (state.alertsValid) state.alerts = report->parser.count();
                limited |= report && !report->ok;
                delete report;
            }
        }
        state.updated = millis();
        state.status = limited ? OrbicState::Limit : !got ? OrbicState::Offline : !recording.length() ? OrbicState::NoRecording :
            (state.cellsValid && state.alertsValid) ? OrbicState::Ready : OrbicState::Offline;
        publish(state);
        vTaskDelay(pdMS_TO_TICKS(kPollMs));
    }
}
}
OrbicState orbicState() {
    taskENTER_CRITICAL(&mux); OrbicState s = shared; taskEXIT_CRITICAL(&mux);
    if (s.configured && WiFi.status() != WL_CONNECTED) {
        s.connected = s.cellsValid = s.alertsValid = false; s.status = OrbicState::Joining;
    }
    return orbicExpire(s, millis());
}
const char* orbicStatusText(OrbicState::Status s) {
    switch(s) {
    case OrbicState::Disabled: return "SETUP";
    case OrbicState::Joining: return "WIFI JOIN";
    case OrbicState::NoRecording: return "NO RECORD";
    case OrbicState::Reading: return "READING";
    case OrbicState::Ready: return "ORBIC LIVE";
    case OrbicState::Limit: return "DATA LIMIT";
    default: return "API OFFLINE";
    }
}
void orbicBegin() {
    Preferences prefs;
    if (!prefs.begin("scout-orbic", true)) return;
    String config = prefs.getString("config", "");
    prefs.end();
    StaticJsonDocument<512> doc;
    if (deserializeJson(doc, config)) return;
    const char* name = doc["ssid"] | "", *pass = doc["password"] | "";
    if (!strlen(name) || strlen(name) > 32 || strlen(pass) > 63) return;
    strlcpy(ssid, name, sizeof ssid); strlcpy(password, pass, sizeof password);
    OrbicState s; s.configured = true; s.status = OrbicState::Joining; publish(s);
    if (xTaskCreate(worker, "orbic", 10240, nullptr, 1, nullptr) != pdPASS) {
        s.status = OrbicState::Offline; publish(s);
    }
}
bool orbicConfigure(const char* json) {
    StaticJsonDocument<512> doc;
    if (deserializeJson(doc, json)) return false;
    if (doc["enabled"].is<bool>() && !doc["enabled"].as<bool>()) {
        Preferences prefs;
        if (!prefs.begin("scout-orbic", false)) return false;
        bool ok = prefs.clear(); prefs.end(); return ok;
    }
    if (!doc["ssid"].is<const char*>() || !doc["password"].is<const char*>()) return false;
    const char* name = doc["ssid"], *pass = doc["password"];
    size_t n = strlen(name), p = strlen(pass);
    if (!n || n > 32 || (p && (p < 8 || p > 63))) return false;
    Preferences prefs;
    if (!prefs.begin("scout-orbic", false)) return false;
    // One NVS value keeps SSID and password from being torn across updates.
    bool ok = prefs.putString("config", json) == strlen(json);
    prefs.end(); return ok;
}
