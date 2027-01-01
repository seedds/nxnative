// Network-mode nn::socket transport (hle_net_backend.c): real Darwin IPv4 TCP/UDP sockets behind the guest's BSD ABI.
// Off by default. DM_NETWORK=lan turns on on-link LAN-isolated IPv4 sockets (+ optional LAN peer discovery/fanout); DM_NETWORK=online turns on unrestricted IPv4 sockets.
// With DM_NETWORK off/unset, hle_net.c's offline local UDP/EventFd service answers every call unchanged.
// The guest's descriptors start above nnmusl's stdio and low file-descriptor range (0..63): offline local UDP/EventFd descriptors use DM_LOCAL_FD_BASE..DM_NET_FD_BASE-1 (64..127),
// and network-mode descriptors use DM_NET_FD_BASE..DM_NET_FD_END-1 (128..1023), so both stay disjoint from regular POSIX files while fitting one 1024-bit fd_set. In network mode
// the event descriptors are this table's too (dm_net_eventfd), so one host poll waits on sockets and event descriptors together.
#pragma once
#include <stddef.h>
#include <stdint.h>

enum { DM_LOCAL_FD_BASE = 64, DM_NET_FD_BASE = 128, DM_NET_FD_END = 1024, DM_NET_LAN_PEER_CAP = 16 };   // fd_set holds 1024 descriptors
typedef enum { DM_NET_OFF = 0, DM_NET_LAN = 1, DM_NET_ONLINE = 2 } dm_net_mode_t;
dm_net_mode_t dm_net_mode(void);            // DM_NETWORK: "lan", "online", else off (read once)
int dm_net_enabled(void);                   // dm_net_mode() != DM_NET_OFF (kept as a function so offline tests can stub it)
static inline int dm_net_lan_isolated(void) { return dm_net_mode() == DM_NET_LAN; }
static inline int dm_net_online_enabled(void) { return dm_net_mode() == DM_NET_ONLINE; }
static inline int dm_net_owns(int fd) { return fd >= DM_NET_FD_BASE && fd < DM_NET_FD_END; }

// Optional LAN discovery hooks registered by lan_discovery.m (or a test fixture). Points to static/process-lifetime storage, or NULL to clear.
// With no hooks registered, hle_net_backend.c stays pure C and uses getifaddrs() for on-link checks and nifm.
typedef struct {
    void (*start)(void);
    unsigned (*peer_interface)(uint32_t network_order_addr);
    size_t (*peer_addresses)(uint32_t *out, size_t capacity);
    int (*wifi_ipconfig)(uint32_t *address, uint32_t *mask);
} dm_lan_hooks_t;
void dm_net_set_lan_hooks(const dm_lan_hooks_t *hooks);
// Optional callback supplied by hle_ldn.c returning connected LDN room peer IPv4s (network byte order) for LAN broadcast fanout.
typedef size_t (*dm_ldn_peers_fn)(uint32_t *out, size_t capacity);
void dm_net_set_ldn_peers(dm_ldn_peers_fn fn);
// On-link peer admission and discovered/manual LAN peer roster (network byte order), shared with hle_ldn.c in DM_NETWORK=lan.
unsigned dm_net_lan_peer_interface(uint32_t network_order_addr);
size_t dm_net_lan_peer_addresses(uint32_t *out, size_t capacity);

// Each call sets the guest's last socket error (Horizon's Linux errno numbers) through dm_sk_set_errno on failure.
int dm_net_socket(int family, int type, int protocol);
int dm_net_close(int fd);
int dm_net_bind(int fd, const void *addr, unsigned len);
int dm_net_connect(int fd, const void *addr, unsigned len);
int dm_net_listen(int fd, int backlog);
int dm_net_accept(int fd, void *addr, unsigned *len);
int dm_net_name(int fd, void *addr, unsigned *len, int peer);
int dm_net_shutdown(int fd, int how);
int dm_net_fcntl(int fd, int cmd, int value);
int dm_net_sockopt(int fd, int level, int option, void *value, unsigned *len, int set);
long dm_net_recv(int fd, void *buf, unsigned long len, int flags, void *addr, unsigned *addrlen);
long dm_net_send(int fd, const void *buf, unsigned long len, int flags, const void *addr, unsigned addrlen);
// Event descriptors in network mode: Horizon's EventFd flags (bit 0 semaphore, bits 1 and 2 never block); a socket call on one fails with ENOTSOCK 88
int dm_net_eventfd(uint64_t initial, int flags);
int dm_net_eventfd_read(int fd, uint64_t *value);
int dm_net_eventfd_write(int fd, uint64_t value);
int dm_net_is_event(int fd);   // sets no errno
int dm_net_is_open(int fd);    // sets no errno: true iff fd is an open network-mode socket or event descriptor
// Readiness of network descriptors only: entries outside this transport's range are left untouched (revents 0)
int dm_net_poll(void *fds, uint64_t count, int timeout_ms);
// TLS (hle_ssl_apple.m): a duplicate of a network socket's native descriptor that the caller closes, and the slot's generation; -1 for a descriptor not open as a socket here.
// dm_net_close_generation closes the guest's socket only while its slot still holds that same socket generation. Neither helper touches socket errno.
int dm_net_dup_native(int fd, uint64_t *generation);
int dm_net_close_generation(int fd, uint64_t generation);
// nifm: the IPv4 address and mask of the default-route eligible interface (or first eligible if none matches). 0 on success; with DM_NETWORK off returns -1 without opening anything
int dm_net_ipconfig(uint32_t *address, uint32_t *mask);
// Name resolution in network mode (hle_net_resolve.c): DM_NETWORK=online enables cancellable IPv4 DNS via DNSServiceGetAddrInfo;
// DM_NETWORK=lan resolves numeric literals and null-host loopback/passive addresses without external DNS queries. Offline GetHostByName parses IPv4 literals locally, while GetAddrInfo returns EAI_FAIL.
enum { DM_NET_AI_MODERN = 0, DM_NET_AI_SDK4 = 1, DM_NET_AI_C = 2 };
int dm_net_getaddrinfo(const char *host, const char *service, const void *hints, void **result, int layout);
void dm_net_freeaddrinfo(void *result);
const char *dm_net_gai_strerror(int code);
void *dm_net_gethostbyname(const char *name, uint32_t cancel_id);
uint32_t dm_net_request_cancel_handle(void);
int dm_net_cancel(uint32_t id);
