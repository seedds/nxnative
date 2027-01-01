// Direct Horizon Bluetooth LE services (bt / btm:u / IBtmUserCore) for statically linked clients.
// Switch 1 SDKs export nn::bluetooth::* from sdk and are intercepted in hle_offline.c, but Switch 2
// Ounce SDKs (Pokémon Scarlet – Nintendo Switch 2 Edition 4.0.0, SDK 19.3.9) link nn::bluetooth and
// nn::btm statically into main: InitializeBle calls InitializeBluetoothUserInterface (connects to
// "bt") and InitializeBtmUserInterface (connects to "btm:u", cmd 0 GetCore -> moved IBtmUserCore
// session), then acquires the five BLE SystemEvents (IBtmUserCore cmds 0, 17, 21, 26, 33, each
// returning out_bool=1 and a copied readable event handle). The host has no BLE radio, so it
// provides the same offline contract as hle_offline.c: events bind and never fire, scans and
// connections fail, scan stops and GATT data-path registration succeed, and result/connection
// queries report zero entries. Unimplemented commands still log [RED].
#include "hle.h"

enum {
    BTM_OUT_OF_HANDLES = 0xce01u,
    BTM_UNIMPLEMENTED = 0xf601u,
    BT_CMD_REGISTER_BLE_EVENT = 9,
    BTM_CMD_GET_CORE = 0,
    BTM_CORE_ACQUIRE_BLE_SCAN_EVENT = 0,
    BTM_CORE_GET_BLE_SCAN_PARAM = 1,
    BTM_CORE_GET_BLE_SCAN_PARAM2 = 2,
    BTM_CORE_START_BLE_SCAN_GENERAL = 3,
    BTM_CORE_STOP_BLE_SCAN_GENERAL = 4,
    BTM_CORE_GET_BLE_SCAN_RESULTS_GENERAL = 5,
    BTM_CORE_START_BLE_SCAN_PAIRED = 6,
    BTM_CORE_STOP_BLE_SCAN_PAIRED = 7,
    BTM_CORE_START_BLE_SCAN_SMART_DEVICE = 8,
    BTM_CORE_STOP_BLE_SCAN_SMART_DEVICE = 9,
    BTM_CORE_GET_BLE_SCAN_RESULTS_SMART_DEVICE = 10,
    BTM_CORE_ACQUIRE_BLE_CONNECTION_EVENT = 17,
    BTM_CORE_BLE_CONNECT = 18,
    BTM_CORE_BLE_DISCONNECT = 19,
    BTM_CORE_BLE_GET_CONNECTION_STATE = 20,
    BTM_CORE_ACQUIRE_BLE_SERVICE_DISCOVERY_EVENT = 21,
    BTM_CORE_ACQUIRE_BLE_MTU_CONFIG_EVENT = 26,
    BTM_CORE_ACQUIRE_BLE_GATT_OPERATION_EVENT = 33,
    BTM_CORE_REGISTER_BLE_GATT_DATA_PATH = 36,
    BTM_CORE_UNREGISTER_BLE_GATT_DATA_PATH = 37,
};

static Result bt_answer(sf_req *r) {
    switch (r->cmd) {
    case BT_CMD_REGISTER_BLE_EVENT: {
        uint32_t handle = hle_new_event(NULL);
        if (!handle) return BTM_OUT_OF_HANDLES;
        r->out_copy = handle;
        return RES_OK;
    }
    default:
        LOG("[RED] bt: unimplemented command %u", r->cmd);
        return BTM_UNIMPLEMENTED;
    }
}

static Result btm_core_answer(sf_req *r) {
    switch (r->cmd) {
    case BTM_CORE_ACQUIRE_BLE_SCAN_EVENT:
    case BTM_CORE_ACQUIRE_BLE_CONNECTION_EVENT:
    case BTM_CORE_ACQUIRE_BLE_SERVICE_DISCOVERY_EVENT:
    case BTM_CORE_ACQUIRE_BLE_MTU_CONFIG_EVENT:
    case BTM_CORE_ACQUIRE_BLE_GATT_OPERATION_EVENT: {
        uint32_t handle = hle_new_event(NULL);
        if (!handle) return BTM_OUT_OF_HANDLES;
        r->out[0] = 1;
        r->out_len = 1;
        r->out_copy = handle;
        return RES_OK;
    }
    case BTM_CORE_STOP_BLE_SCAN_GENERAL:
    case BTM_CORE_STOP_BLE_SCAN_PAIRED:
    case BTM_CORE_STOP_BLE_SCAN_SMART_DEVICE:
    case BTM_CORE_REGISTER_BLE_GATT_DATA_PATH:
    case BTM_CORE_UNREGISTER_BLE_GATT_DATA_PATH:
        return RES_OK;
    case BTM_CORE_GET_BLE_SCAN_RESULTS_GENERAL:
    case BTM_CORE_GET_BLE_SCAN_RESULTS_SMART_DEVICE:
    case BTM_CORE_BLE_GET_CONNECTION_STATE:
        r->out[0] = 0;
        r->out_len = 1;
        return RES_OK;
    case BTM_CORE_GET_BLE_SCAN_PARAM:
    case BTM_CORE_GET_BLE_SCAN_PARAM2:
    case BTM_CORE_START_BLE_SCAN_GENERAL:
    case BTM_CORE_START_BLE_SCAN_PAIRED:
    case BTM_CORE_START_BLE_SCAN_SMART_DEVICE:
    case BTM_CORE_BLE_CONNECT:
    case BTM_CORE_BLE_DISCONNECT:
        return RES_FAIL;
    default:
        LOG("[RED] btm:uc: unimplemented command %u", r->cmd);
        return BTM_UNIMPLEMENTED;
    }
}

static Result btm_user_answer(sf_req *r) {
    switch (r->cmd) {
    case BTM_CMD_GET_CORE:
        r->out_move = sf_session("btm:uc", btm_core_answer, NULL, NULL);
        return RES_OK;
    default:
        LOG("[RED] btm:u: unimplemented command %u", r->cmd);
        return BTM_UNIMPLEMENTED;
    }
}

SF_SERVICE("bt", bt_answer);
SF_SERVICE("btm:u", btm_user_answer);
