#pragma once
#include <stdint.h>
struct OrbicState {
    bool configured = false, connected = false, cellsValid = false, alertsValid = false;
    uint32_t cells = 0, alerts = 0, updated = 0, generation = 0;
    uint16_t lastChannel = 0;
    uint32_t lastIdentity = 0;
    uint8_t channel = 0;
    enum Status : uint8_t { Disabled, Joining, Offline, NoRecording, Reading, Ready, Limit } status = Disabled;
};
void orbicBegin();
OrbicState orbicState();
bool orbicConfigure(const char* json); // credentials go only to NVS, never the log
const char* orbicStatusText(OrbicState::Status status);

inline OrbicState orbicExpire(OrbicState s, uint32_t now) {
    if ((s.cellsValid || s.alertsValid) && uint32_t(now - s.updated) > 90000) {
        s.cellsValid = s.alertsValid = false;
        s.status = OrbicState::Offline;
    }
    return s;
}
