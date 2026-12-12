// External-controller bus transport. No controller is fabricated by a backend
// that has no accessory. A token names one physical connection, not a pointer.
#pragma once
#include <stdint.h>
#include <stddef.h>
enum { DM_BUS_HISTORY = 9, DM_BUS_DATA = 0x30 };
typedef struct {
    uint8_t data[DM_BUS_DATA];
    uint64_t size, sampling;
} dm_bus_sample;
_Static_assert(sizeof(dm_bus_sample) == 0x40, "SDK JoyPollingReceivedData");
uint32_t dm_bus_probe(unsigned player);
int dm_bus_enable(uint32_t token, int enable);
int dm_bus_command(uint32_t token, const void *command, size_t size, void *reply, size_t capacity, size_t *received);
int dm_bus_polling(uint32_t token, int enable);
int dm_bus_samples(uint32_t token, dm_bus_sample *out, int count);
