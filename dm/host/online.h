#pragma once
#include <stddef.h>
#include <stdint.h>

// In-game online in a room (hle_online.c). Weak no-ops without it, so a build without online play links.
#ifdef DM_ONLINE_IMPL
#define DM_ONLINE_FN(ret, name, args, body) ret name args;
#else
#define DM_ONLINE_FN(ret, name, args, body) __attribute__((weak)) ret name args body
#endif

DM_ONLINE_FN(int, dm_online_enabled, (void), { return 0; })
DM_ONLINE_FN(const char *, dm_online_route, (const char *name, char *buf, size_t cap), { (void)buf; (void)cap; return name; })
DM_ONLINE_FN(int, dm_online_trusts, (const char *host), { (void)host; return 0; })
DM_ONLINE_FN(uint32_t, dm_online_friends, (int *count, void *out, int offset, int max, const void *filter, int ids), { (void)out; (void)offset; (void)max; (void)filter; (void)ids; if (count) *count = 0; return 1; })
DM_ONLINE_FN(uint32_t, dm_online_profiles, (void *out, const uint64_t *ids, int count), { (void)out; (void)ids; (void)count; return 1; })
DM_ONLINE_FN(int, dm_online_owns, (const char *name), { (void)name; return 0; })
DM_ONLINE_FN(const char *, dm_online_fqdn, (const char *name, char *buf, size_t cap), { (void)buf; (void)cap; return name; })
DM_ONLINE_FN(size_t, dm_online_ca_der, (const uint8_t **der), { if (der) *der = NULL; return 0; })
DM_ONLINE_FN(uint32_t, dm_online_builtin_size, (uint32_t *out, unsigned count), { (void)count; if (out) *out = 0; return 1; })
DM_ONLINE_FN(uint32_t, dm_online_builtin_certs, (void **out, uint8_t *buf, unsigned cap, const void *ids, unsigned count), { (void)out; (void)buf; (void)cap; (void)ids; (void)count; return 1; })
DM_ONLINE_FN(uint32_t, dm_online_id_token, (uint64_t id, uint64_t device, uint64_t *n, char *buf, uint64_t cap), { (void)id; (void)device; (void)buf; (void)cap; if (n) *n = 0; return 1; })

#include "net_socket.h"
// Servers the game may reach (TLS, name resolution): every one in online mode, Nintendo's names in a room with a room server
static inline int dm_net_servers(void) { return dm_net_online_enabled() || dm_online_enabled(); }
