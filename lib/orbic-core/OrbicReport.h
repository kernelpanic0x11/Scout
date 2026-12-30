#pragma once
#include <ArduinoJson.h>
#include <stdint.h>
#include <string.h>
namespace orbic {
class Report {
    char line[4097] = {};
    size_t used = 0;
    uint32_t count_ = 0, rows = 0;
    bool finished = false;
    void parse() {
        if (!used) return;
        line[used] = 0;
        StaticJsonDocument<192> filter;
        filter["events"] = true;
        filter["report_version"] = true;
        StaticJsonDocument<2048> doc;
        if (deserializeJson(doc, line, DeserializationOption::Filter(filter), DeserializationOption::NestingLimit(12)) || !doc.is<JsonObject>()) {
            valid = false; return;
        }
        if (doc.containsKey("report_version")) {
            // Rayhunter emits one metadata row before its packet rows.
            if (rows || !doc["report_version"].is<unsigned>() ||
                doc["report_version"].as<unsigned>() < 1 || doc["report_version"].as<unsigned>() > 2) {
                valid = false; return;
            }
        } else {
            if (!doc.containsKey("events") || (!doc["events"].isNull() && !doc["events"].is<JsonArray>())) {
                valid = false; return;
            }
            for (JsonObject event : doc["events"].as<JsonArray>()) {
                const char* kind = event["event_type"] | "";
                if (!strcmp(kind, "Low") || !strcmp(kind, "Medium") || !strcmp(kind, "High")) {
                    if (count_ == UINT32_MAX) { valid = false; return; }
                    ++count_;
                }
            }
        }
        ++rows; used = 0;
    }
public:
    bool valid = true;
    void put(uint8_t b) {
        if (!valid || finished) return;
        if (b == '\n') parse();
        else if (b != '\r') {
            if (used == sizeof line - 1) { valid = false; return; }
            line[used++] = char(b);
        }
    }
    void finish() { if (valid) parse(); finished = true; }
    bool complete() const { return valid && finished && rows && !used; }
    uint32_t count() const { return count_; }
};
}
