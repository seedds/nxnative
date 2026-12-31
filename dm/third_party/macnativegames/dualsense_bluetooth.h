/* MacNativeGames, shared/runtime at 70aa537d2. MIT, see LICENSE.
   At 3 kHz each report holds 64 left/right pairs. Both sound masks leave bit 0 clear:
   asking for microphone data on Bluetooth produces phantom input on Mac. */
#pragma once
#include <stdint.h>
#include <string.h>

enum { BT_PAIRS = 64, BT_RATE = 3000, BT_STEP = 8, BT_FIRST_SIZE = 206, BT_NEXT_SIZE = 142, BT_CONTROL_SIZE = 78, BT_TAIL_MS = 150,
       BT_SLOW_MS = 14, BT_RETRY_S = 10, BT_RETRY_MAX_S = 60, BT_FAILS = 3 };
static const uint64_t BT_BLOCK_NS = 1000000000ull * BT_PAIRS / BT_RATE;

static inline uint32_t bt_crc(const uint8_t *p, size_t n) {
    uint32_t c = ~0u;
    for (size_t i = 0; i <= n; i++) { c ^= i ? p[i - 1] : 0xa2; for (int b = 0; b < 8; b++) c = c >> 1 ^ (c & 1 ? 0xedb88320u : 0); }
    return ~c;
}
static inline int bt_seal(uint8_t *r, int size) {
    uint32_t c = bt_crc(r, (size_t)size - 4);
    for (int i = 0; i < 4; i++) r[size - 4 + i] = (uint8_t)(c >> 8 * i);
    return size;
}
/* index: 0 for a rumble's first report. Returns the size. */
static inline int bt_sound_report(uint8_t r[BT_FIRST_SIZE], unsigned index, unsigned seq, const int8_t pcm[BT_PAIRS * 2]) {
    int at = index ? 9 : 13;
    memset(r, 0, BT_FIRST_SIZE);
    r[0] = index ? 0x32 : 0x33; r[1] = (uint8_t)(seq << 4); r[2] = 0x91;
    if (index) { r[3] = 3; r[4] = 0x62; r[5] = 48; r[6] = (uint8_t)(index * 2); }
    else { r[3] = 7; r[4] = 0xfe; memset(r + 5, 48, 5); }
    r[at - 2] = 0xd2; r[at - 1] = BT_PAIRS; memcpy(r + at, pcm, BT_PAIRS * 2);
    return bt_seal(r, index ? BT_NEXT_SIZE : BT_FIRST_SIZE);
}
static inline int bt_control_report(uint8_t r[BT_FIRST_SIZE], unsigned seq) {   /* every "set this" bit off */
    memset(r, 0, BT_FIRST_SIZE); r[0] = 0x31; r[1] = (uint8_t)(seq << 4); r[2] = 0x10;
    return bt_seal(r, BT_CONTROL_SIZE);
}
