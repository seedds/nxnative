// Bluetooth LE services with no radio: bt (IBluetoothUser) and btm:u (IBtmUser → IBtmUserCore), served over IPC so a game's own nn::bluetooth code runs unchanged. The host's
// take-overs by name (hle_offline.c, "Bluetooth LE at boot") cover a game whose SDK is the sdk module or names its functions; Pokémon Scarlet's Switch 2 program links that code
// into main without names, so InitializeBle reached both services (sm refused them: abort at boot), and with zeroed answers GetCore returned no object (abort at main+0xc798cc).
// Answers are a Switch with no Pokémon GO Plus + in range: every Acquire…Event gives a real event that never fires, scans start and find nothing, nothing is paired or
// connected, and a connect or disconnect fails, as the take-overs answer. Command numbers are the method order the game's proxies call (vtable slots), which libnx's lists match
#include "hle.h"

static void bt_once(const char *svc, unsigned cmd, const char *what) {
    static pthread_mutex_t mu = PTHREAD_MUTEX_INITIALIZER; static uint64_t seen[2];   // bit cmd of bt (0) / the btm:u core (1), cmd < 64
    int k = svc[1] == 't' && svc[2] == 'm'; if (cmd >= 64) { LOG("%s: command %u: %s", svc, cmd, what); return; }
    pthread_mutex_lock(&mu); int first = !(seen[k] >> cmd & 1); seen[k] |= 1ull << cmd; pthread_mutex_unlock(&mu);
    if (first) LOG("%s: command %u: %s", svc, cmd, what);
}
// An Acquire…Event answer: the event's read end copied to the client, with u8 1 ("acquired"), which the SDK checks before it attaches the handle
static Result bt_event(sf_req *q, const char *svc, const char *what) {
    q->out_copy = hle_new_event(NULL); q->out[0] = 1; q->out_len = 1;
    bt_once(svc, q->cmd, what); return RES_OK;
}

// IBtmUserCore
static Result btm_core(sf_req *q) {
    const char *s = "btm:u core";
    switch (q->cmd) {
    case 0: return bt_event(q, s, "AcquireBleScanEvent: an event that never fires");
    case 17: return bt_event(q, s, "AcquireBleConnectionEvent: an event that never fires");
    case 21: return bt_event(q, s, "AcquireBlePairingEvent: an event that never fires");
    case 26: return bt_event(q, s, "AcquireBleServiceDiscoveryEvent: an event that never fires");
    case 33: return bt_event(q, s, "AcquireBleMtuConfigEvent: an event that never fires");
    case 1: case 2: bt_once(s, q->cmd, "GetBleScanFilterParameter: none (as the take-over)"); return RES_FAIL;
    case 3: case 6: case 8: bt_once(s, q->cmd, "StartBleScan: started, nothing in range"); return RES_OK;
    case 4: case 7: case 9: bt_once(s, q->cmd, "StopBleScan"); return RES_OK;
    case 5: case 10: bt_once(s, q->cmd, "GetBleScanResults: 0 found"); q->out_len = 1; return RES_OK;
    case 18: bt_once(s, q->cmd, "BleConnect: fails (no device)"); return RES_FAIL;
    case 19: bt_once(s, q->cmd, "BleDisconnect: fails (no connection)"); return RES_FAIL;
    case 20: case 25: bt_once(s, q->cmd, "connection state / paired devices: none"); q->out_len = 1; return RES_OK;
    case 35: bt_once(s, q->cmd, "GetBleMtu: 23 (the BLE default)"); q->out[0] = 23; q->out_len = 4; return RES_OK;
    case 36: case 37: bt_once(s, q->cmd, "(Un)RegisterBleGattDataPath: done, nothing ever arrives"); return RES_OK;
    default: bt_once(s, q->cmd, "answered with success and zeroed output"); return RES_OK;
    }
}
// IBtmUser
static Result btm_user(sf_req *q) {
    if (q->cmd == 0) { q->out_move = sf_session("btm:u core", btm_core, NULL, NULL); LOG("btm:u: GetCore → host session (no radio)"); return RES_OK; }
    LOG("[RED] btm:u: command %u answered with success and no output", q->cmd); return RES_OK;
}
// IBluetoothUser
static Result bt_user(sf_req *q) {
    if (q->cmd == 9) { q->out_copy = hle_new_event(NULL); bt_once("bt", q->cmd, "RegisterBleEvent: an event that never fires"); return RES_OK; }   // the handle alone, no u8
    if (q->cmd == 8) { bt_once("bt", q->cmd, "GetLeEventInfo: no event"); return RES_OK; }
    bt_once("bt", q->cmd, "a GATT operation with no connection: fails"); return RES_FAIL;
}
SF_SERVICE("bt", bt_user);
SF_SERVICE("btm:u", btm_user);
