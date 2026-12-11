// Online-mode nn::ssl client (hle_ssl_apple.m): TLS over the guest's own network-mode TCP sockets (net_socket.h), with Apple SecTrust certificate validation.
// Active only under DM_NETWORK=online (matching hle_net_resolve.c): offline and DM_NETWORK=lan keep the existing offline answers in hle_ssl.c.
// The guest's Context and Connection objects are keys of a host registry: the SDK's private fields are never read or written.
#pragma once
#include <stdbool.h>
#include <stdint.h>

// nn::ssl results the backend returns (module 123): Horizon's numbers, as the SDK's callers compare them
enum { DM_SSL_OK = 0, DM_SSL_FAIL = 0x2a2, DM_SSL_BAD_POINTER = 0xe27b,
       DM_SSL_NO_SOCKET = 0xce7b, DM_SSL_BAD_SOCKET = 0xd47b,
       DM_SSL_WOULD_BLOCK = 0x1987b, DM_SSL_TIMEOUT = 0x19a7b };
uint32_t dm_ssl_finalize(void);
uint32_t dm_ssl_context_create(void *object, unsigned version);
uint32_t dm_ssl_context_destroy(void *object);
uint32_t dm_ssl_context_id(void *object, uint64_t *out);
uint32_t dm_ssl_import_server(void *object, uint64_t *id, const void *bytes, unsigned size, int format);
uint32_t dm_ssl_import_client(void *object, uint64_t *id, const void *bytes, unsigned size, const char *password, unsigned password_size);
uint32_t dm_ssl_remove_pki(void *object, uint64_t id);
uint32_t dm_ssl_connection_create(void *object, void *context);
uint32_t dm_ssl_connection_destroy(void *object);
uint32_t dm_ssl_connection_id(void *object, uint64_t *out, bool context);
uint32_t dm_ssl_set_socket(void *object, int socket);
uint32_t dm_ssl_get_socket(void *object, int *out);
uint32_t dm_ssl_set_hostname(void *object, const char *name, unsigned size);
uint32_t dm_ssl_get_hostname(void *object, char *out, unsigned *size, unsigned capacity);
enum { DM_SSL_IO_MODE, DM_SSL_VERIFY_OPTIONS, DM_SSL_SESSION_CACHE, DM_SSL_IO_TIMEOUT };
uint32_t dm_ssl_set_value(void *object, int property, unsigned value);
uint32_t dm_ssl_get_value(void *object, int property, unsigned *out);
uint32_t dm_ssl_set_option(void *object, int option, unsigned value);
uint32_t dm_ssl_get_option(void *object, void *out_bool, int option);
uint32_t dm_ssl_handshake(void *object);
uint32_t dm_ssl_handshake_certs(void *object, unsigned *size, unsigned *count, void *buffer, unsigned capacity, bool registered_buffer);
uint32_t dm_ssl_set_cert_buffer(void *object, void *buffer, unsigned capacity);
uint32_t dm_ssl_needed_cert_size(void *object, unsigned *out);
uint32_t dm_ssl_cipher_info(void *object, void *out);
uint32_t dm_ssl_read(void *object, void *buffer, int *out, unsigned capacity, bool peek);
uint32_t dm_ssl_write(void *object, const void *buffer, int *out, unsigned size);
uint32_t dm_ssl_pending(void *object, int *out);
uint32_t dm_ssl_poll(void *object, unsigned *out, const unsigned *events, unsigned timeout_ms);
uint32_t dm_ssl_last_error(void *object, uint32_t *out, bool verify);
uint32_t dm_ssl_set_alpn(void *object, const uint8_t *data, unsigned size);
uint32_t dm_ssl_get_alpn(void *object, unsigned *state, uint8_t *buffer, unsigned *size, unsigned capacity);
uint32_t dm_ssl_cert_detail(void *out, const void *buffer, unsigned index);
