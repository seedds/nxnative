// Local LAN peers for DM_NETWORK=lan (launcher setting, off unless the value is "lan").
//
// The game process calls dm_lan_discovery_start() when it launches with DM_NETWORK=lan
// (front_mac.m, front_ios.m, and the transport). That call browses and advertises.
// The Mac launcher process must not: it stays alive beside the game, and a second
// advertisement would be another console. It calls dm_lan_request_access() instead,
// which only asks for local network permission: no listener, no browser, no advertisement.
// iOS is one process: its launcher calls start, and the game's start finds that session running.
// With any other value, or unset, these return without a socket, a thread, a queue, a timer
// or a read of the saved peer list. Stop cancels all network work and clears the cached state.
// dm_lan_peer_addresses copies the cached list. It does not walk interfaces or start a session.
//
// Peers are IPv4 addresses in network byte order, never this device's own addresses, loopback, multicast,
// broadcast, cellular or a VPN. Two sources are merged, duplicates dropped, at most DM_LAN_PEER_CAP (16):
//   HTTP discovery on Wi-Fi (lan_discovery.m). Every game process with LAN on serves GET DM_LAN_HTTP_PATH, which
//   answers this protocol's capabilities as JSON, and advertises it as DM_LAN_SERVICE (_http._tcp, local.) with TXT
//   nxproto, nxver, nxid (a random 16-hex-digit ID for the process), nxtitle (the application's title ID,
//   DM_GAME_APP_TITLE_ID, which the app's DMTitleID repeats; so a bare dmhost on the Mac has it too), nxlcid (the
//   LocalCommunicationIds nn::ldn can use: those of the game's control data but 0 and -1, each once, the first replaced
//   by the program ID when it is 0 or there is no control data, as hle_ldn.c resolves AutoLocalCommunicationId; 16
//   uppercase hex digits each, comma separated) and path. Without a title ID the game neither advertises nor browses. It browses the same type. A service is
//   contacted only when its TXT names this protocol and version, this title or another whose nxlcid lists an ID this
//   game's control data lists (on Horizon two games meet over nn::ldn only on a LocalCommunicationId both list), an
//   ID its service name carries, and not this process.
//   DNS-SD then resolves the service on the Wi-Fi interface, checks its current TXT again, and looks up its IPv4
//   address there; only an address on the Wi-Fi subnet that is not this device's goes on to TCP, as that numeric
//   endpoint on that interface. Its address enters the list only after its HTTP/1.1 answer (200, JSON, Content-Length
//   or close) repeats the protocol, version, ID and the TXT's title. The listener, the browser and every HTTP connection are
//   bound to the Wi-Fi interface (no Ethernet, no peer-to-peer links, no USB networking). A peer leaves the list when
//   its service's last registration goes away, or after LAN_FAILS rechecks in a row fail (its record is then
//   reconfirmed, which flushes a game that left without a goodbye). At most 2 * DM_LAN_PEER_CAP matching services
//   are tracked; one that does not fit waits for a short replay of the browse, and may take the place of a service
//   that keeps failing. Connections, request and response sizes and timeouts are bounded, and a settled browse
//   has no timer wakeups (lan_discovery.m).
//   DM_LAN_PEERS: comma, semicolon or space separated IPv4s. The launchers store the field
//   as launcher.DM_LAN_PEERS and copy it into the environment at launch (dm_lan_apply_saved_peers).
//   A typed address is kept only when it falls in a current Wi-Fi or Ethernet subnet.
//
// Apple's local network privacy (TN3179) enforces the running host app's NSBonjourServices; a guest plist is not that
// list. Standalone nxnative declares _http._tcp, and so does stock LiveContainer. Turning LAN on also sends one connected
// UDP datagram to a discard port on the local subnet, which asks for local network access; that connection, the probe,
// stays waiting while access is denied and becomes ready once it is allowed. A browser or listener that waits for access
// is left to Network.framework, which resumes it after the grant. One that fails with an authorization error (NoAuth,
// PolicyDenied, NotPermitted) stops HTTP discovery until the probe sees access go from denied to allowed, or the Wi-Fi
// interface changes; then discovery starts once more. NoAuth also means a missing NSBonjourServices entry, which the host
// cannot rule out (under LiveContainer the main bundle can present the guest's Info.plist), so no refusal ends discovery
// for the session; a declaration that is really missing costs one attempt per grant or Wi-Fi change and arms no timer.
// After such a refusal a new probe runs if the last one has ended. A refusal of a session that started before the latest
// grant starts discovery again at once. Other failures start it again after a delay. Typed addresses merge throughout.
// When the probe, a browser or a listener becomes ready after a wait, services that failed are asked again at once.
// The player's DM_NETWORK choice is left as it is.
//
// Log lines (stderr), each once per change: "lan: discovery http" (the game process starts discovery);
// "lan: explicit peers N[: a.b.c.d ...]"; "lan: on-link IFACE A.B.C.D/PREFIX wifi" (the interface discovery uses);
// "lan: http peer A.B.C.D instance=ID title=TITLE iface=IFACE" (after a validated answer); "lan: http removed A.B.C.D reason=R"
// (gone: last registration lost; txt: its TXT stopped matching; resolve / off-subnet / unreachable / timeout / invalid /
// oversized / access: rechecks failed; interface: Wi-Fi changed); "lan: http discovery refused (not authorized)";
// "lan: local network access allowed" (the probe saw the grant).
#pragma once
#include <stddef.h>
#include <stdint.h>
#include "net_socket.h"

#define DM_LAN_SERVICE "_http._tcp"
#define DM_LAN_PROTO "nxnative-lan"
#define DM_LAN_VERSION 1
#define DM_LAN_HTTP_PATH "/nxnative/lan"
// Addresses held at once. 16 covers a 12-player LAN room plus a few address changes.
#define DM_LAN_PEER_CAP DM_NET_LAN_PEER_CAP

void dm_lan_discovery_start(void);   // serve, advertise, browse, and ask for local network access
void dm_lan_request_access(void);   // ask only; no listener, browser or advertisement (the Mac launcher)
void dm_lan_discovery_stop(void);
// The IPv4 address and mask of the discovery interface, in network order. -1 if unavailable.
int dm_lan_wifi_ipconfig(uint32_t *address, uint32_t *mask);

// The directly attached interface for a unicast IPv4 address in network byte order: one whose subnet holds it among the
// Wi-Fi and wired interfaces the current path offers (never cellular, a VPN, loopback or a point-to-point link).
// Where subnets overlap, discovery's Wi-Fi wins, then another Wi-Fi, then the longest wired prefix. 0 with LAN off,
// before the first path update, and for this device's own addresses, multicast, and a subnet's network or broadcast
// address. Reads the snapshot of the last path update under a lock: any thread, any packet, no interface walk.
unsigned dm_lan_peer_interface(uint32_t networkOrderAddr);

// Writes min(count, capacity) addresses. Returns that number.
// capacity 0 returns the count and writes nothing (out may be NULL).
// A NULL out with a non-zero capacity writes nothing and returns 0.
size_t dm_lan_peer_addresses(uint32_t *out, size_t capacity);

// Copy a saved launcher.DM_LAN_PEERS into the environment when DM_NETWORK=lan and DM_LAN_PEERS is unset.
// DM_SAVED_CHOICES=0 leaves it unset. A value already in the environment wins.
// Any other DM_NETWORK returns without reading preferences or creating a queue.
void dm_lan_apply_saved_peers(void);

// Static callback table for dm_net_set_lan_hooks() in the host process (keeps hle_net_backend.c pure C
// and lets the standalone launchers link lan_discovery.m without hle_net_backend.c).
const dm_lan_hooks_t *dm_lan_hooks(void);
