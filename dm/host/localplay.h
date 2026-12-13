// The local play answer table (DM_LOCALPLAY_TABLE, DM_LOCALPLAY_OVERRIDE): what a service call answers in a room, read from JSON at start, so an answer changes without
// building the engine or the game again. hle_nettrace.c binds an import with an entry for the network mode to one of its slots (assembled at build time, so on iOS as on
// the Mac), which writes the entry's outputs with lp_apply and returns its result instead of calling the host's implementation.
//
// File: {"version": "...", "entries": [{"symbol": "<mangled name>", "modes": ["vlan", "lan", "off", "online"], "result": <x0>,
//        "out": [{"arg": <index>, "type": "<shape>", "value": <number>, "bytes": <n>, "from": <index>}], "why": "..."}]}
// Shapes (what a new answer can use without code): u8 (also bool), i32, u32, u64 write value to the pointer in argument arg (0-7, or 8 for x8: where a function that
// returns a large struct writes it); zero writes bytes zero bytes there;
// uid_id writes a stable 64-bit id made from the 16-byte Uid or UserHandle that argument from points to (different users, different ids). An entry whose
// out names another shape fails the load. The override file's entries replace the table's by symbol.
// "trace": ["<mangled prefix>", "-<mangled prefix>", ...] (optional) is the set of imports hle_nettrace.c wraps and logs: an import is traced when a prefix
// matches and no "-" prefix does. The override's list, when it has one, replaces the table's. Without a list the built-in network services are traced.
#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>

enum { LP_OUT_U8, LP_OUT_I32, LP_OUT_U32, LP_OUT_U64, LP_OUT_ZERO, LP_OUT_UID_ID };
enum { LP_MAX_OUT = 8, LP_MODE_OFF = 1, LP_MODE_LAN = 2, LP_MODE_ONLINE = 4, LP_MODE_VLAN = 8 };

typedef struct { int arg, type, from; uint64_t value; uint32_t bytes; } lp_out;
typedef struct {
    char *symbol;
    unsigned modes;
    uint64_t result;
    int nout;
    lp_out out[LP_MAX_OUT];
} lp_entry;

typedef struct {
    char version[64];
    lp_entry *entries;
    int count;
    char **trace;
    int ntrace, has_trace;
} lp_table;

int lp_parse(const char *text, size_t n, lp_table *t, char *err, size_t errn);
void lp_free(lp_table *t);
void lp_merge(lp_table *base, lp_table *over);
int lp_traced(const lp_table *t, const char *symbol);
const lp_entry *lp_lookup(const lp_table *t, const char *symbol, unsigned mode);
void lp_apply(const lp_entry *e, const uint64_t *args);   // args: the call's x0-x8
uint64_t lp_uid_id(const void *uid16);
unsigned lp_mode_of(const char *dm_network);

// Whether a call's x0 reads as a failed nn::Result, for the "unanswered" report: module in bits 0-8 and description in bits 9-21, both set, nothing above.
// A state (ldn::GetState -> 4), a descriptor or an errno has no description and is not a failure; nn::socket's BSD calls return descriptors and errno, so
// only its Initialize / Finalize are judged.
static inline int lp_failed_result(const char *symbol, uint32_t res) {
    if (!strncmp(symbol, "_ZN2nn6socket", 13) && !strstr(symbol, "Initialize") && !strstr(symbol, "Finalize")) return 0;
    return res < (1u << 22) && (res & 0x1ff) && (res >> 9);
}
