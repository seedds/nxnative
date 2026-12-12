// nn::hidbus's public SDK boundary, backed by the front end's actual accessory.
// SDK 9.3 returns a Result (not a sample count), with size/sampling at 0x30/0x38.
#include "hle.h"
#include "hidbus_device.h"
#include <stdbool.h>
#include <stdatomic.h>
#include <string.h>

#ifndef DM_BUS_TEST
__attribute__((weak)) uint32_t dm_bus_probe(unsigned player) { (void)player; return 0; }
__attribute__((weak)) int dm_bus_enable(uint32_t token, int enable) { (void)token; (void)enable; return 0; }
__attribute__((weak)) int dm_bus_command(uint32_t t, const void *c, size_t n, void *r, size_t cap, size_t *got) {
    (void)t; (void)c; (void)n; (void)r; (void)cap; (void)got; return 0;
}
__attribute__((weak)) int dm_bus_polling(uint32_t t, int on) { (void)t; (void)on; return 0; }
__attribute__((weak)) int dm_bus_samples(uint32_t t, dm_bus_sample *out, int n) { (void)t; (void)out; (void)n; return 0; }
#endif

typedef struct { uint32_t token; uint8_t index, player, bus, valid; } bus_handle;
_Static_assert(sizeof(bus_handle) == 8, "BusHandle");
// Ring-Con's SDK reports module 218, description 7 for an invalid accessory reply.
enum { BUS_IO_ERROR = 218 | (7 << 9) };
static int bus_valid(const bus_handle *h) { return h && h->valid == 1 && h->bus == 1 && h->index == h->player && h->player < 8 && h->token; }

bool dm_hidbus_lookup(void *out, const uint32_t *id, uint32_t bus) {
    if (!out || !id || *id >= 8 || bus != 1) return false;
    uint32_t token = dm_bus_probe(*id);
    if (!token) return false;
    bus_handle h = {token, (uint8_t)*id, (uint8_t)*id, 1, 1};
    memcpy(out, &h, sizeof h); return true;
}
HLE_FORCE("_ZN2nn6hidbus10InitializeERKNS0_9BusHandleE", "physical controller bus", uint32_t,
          h_hidbus_Initialize, const bus_handle *h) { return bus_valid(h) ? 0 : BUS_IO_ERROR; }
HLE_FORCE("_ZN2nn6hidbus8FinalizeERKNS0_9BusHandleE", "close physical controller bus", uint32_t,
          h_hidbus_Finalize, const bus_handle *h) {
    if (!bus_valid(h)) return BUS_IO_ERROR;
    dm_bus_enable(h->token, 0); return 0;
}
HLE_FORCE("_ZN2nn6hidbus20EnableExternalDeviceEbjRKNS0_9BusHandleE", "enable an attached controller accessory", uint32_t,
          h_hidbus_Enable, bool enable, uint32_t device_id, const bus_handle *h) {
    if (!bus_valid(h) || device_id != 0x20) return BUS_IO_ERROR;
    int ok = dm_bus_enable(h->token, enable);
    LOG("hidbus: external device 0x%x %s: %s", device_id, enable ? "enable" : "disable", ok ? "ok" : "failed");
    return ok ? 0 : BUS_IO_ERROR;
}
HLE_FORCE("_ZN2nn6hidbus14SendAndReceiveEPmPvmRKNS0_9BusHandleEPKvm", "actual accessory command and reply", uint32_t,
          h_hidbus_Send, uint64_t *received, void *reply, size_t capacity, const bus_handle *h, const void *command, size_t size) {
    if (!bus_valid(h) || !received || !reply || !command || !capacity || !size || size > 37) return BUS_IO_ERROR;
    uint8_t buf[DM_BUS_DATA]; size_t n = 0;
    if (!dm_bus_command(h->token, command, size, buf, sizeof buf, &n) || n > capacity) return BUS_IO_ERROR;
    memcpy(reply, buf, n); *received = n;
    uint32_t cmd = 0; memcpy(&cmd, command, size < 4 ? size : 4);
    LOG("hidbus: command 0x%08x -> %zu bytes", cmd, n);
    return 0;
}
HLE_FORCE("_ZN2nn6hidbus27EnableJoyPollingReceiveModeERKNS0_9BusHandleEPKvmPvmNS0_14JoyPollingModeE", "poll actual accessory samples", uint32_t,
          h_hidbus_PollOn, const bus_handle *h, const void *command, size_t size, void *work, size_t work_size, uint32_t mode) {
    static const uint8_t force_cmd[4] = {1,1,2,0};
    int valid = bus_valid(h) && command && size == 4 && !memcmp(command, force_cmd, 4) && work && work_size >= 0x1000 && mode == 1;
    int ok = valid && dm_bus_polling(h->token, 1);
    uint32_t cmd = 0; if (command && size) memcpy(&cmd, command, size < 4 ? size : 4);
    LOG("hidbus: polling start command 0x%08x size %zu work %zu mode %u: %s", cmd, size, work_size, mode, ok ? "ok" : valid ? "device failed" : "invalid arguments");
    return ok ? 0 : BUS_IO_ERROR;
}
HLE_FORCE("_ZN2nn6hidbus28DisableJoyPollingReceiveModeERKNS0_9BusHandleE", "stop accessory sampling", uint32_t,
          h_hidbus_PollOff, const bus_handle *h) {
    return bus_valid(h) && dm_bus_polling(h->token, 0) ? 0 : BUS_IO_ERROR;
}
static uint32_t bus_read(dm_bus_sample *out, int count, const bus_handle *h) {
    if (!bus_valid(h) || !out || count < 1 || count > DM_BUS_HISTORY) return BUS_IO_ERROR;
    dm_bus_sample tmp[DM_BUS_HISTORY] = {0};
    int ok = dm_bus_samples(h->token, tmp, count);
    static _Atomic unsigned calls;
    unsigned call = atomic_fetch_add(&calls, 1);
    if (getenv("DM_HIDBUS_LOG") && (call < 4 || call % 300 == 0))
        LOG("hidbus: sampling read %u count %d: %s size %llu sample %llu force %d", call, count, ok ? "ok" : "failed",
            (unsigned long long)tmp[0].size, (unsigned long long)tmp[0].sampling, (int16_t)(tmp[0].data[4] | tmp[0].data[5] << 8));
    if (!ok) return BUS_IO_ERROR;
    memcpy(out, tmp, sizeof *out * (size_t)count); return 0;
}
HLE_FORCE("_ZN2nn6hidbus25GetJoyPollingReceivedDataEPNS0_22JoyPollingReceivedDataERKNS0_9BusHandleE", "newest actual accessory sample", uint32_t,
          h_hidbus_ReadOne, dm_bus_sample *out, const bus_handle *h) { return bus_read(out, 1, h); }
HLE_FORCE("_ZN2nn6hidbus25GetJoyPollingReceivedDataEPNS0_22JoyPollingReceivedDataEiRKNS0_9BusHandleE", "actual accessory sampling history", uint32_t,
          h_hidbus_Read, dm_bus_sample *out, int count, const bus_handle *h) { return bus_read(out, count, h); }
