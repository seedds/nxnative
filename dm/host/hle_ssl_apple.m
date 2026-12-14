// Online-mode nn::ssl client (ssl_backend.h, active under DM_NETWORK=online). SecureTransport runs the TLS stream on a duplicate of the guest's own connected TCP socket
// (net_socket.h): Network.framework has no public API that adopts a connected BSD descriptor, and its loopback-relay alternative loses TLS close_notify truncation detection.
// SecTrust checks the server's chain and name with the SSL policy against the system's roots and the certificates the guest imported into its context (ImportServerPki);
// there is no option or callback that accepts a certificate SecTrust rejects. SecureTransport ends at TLS 1.2, so a TLS 1.3-only context fails closed instead of downgrading,
// and Auto defaults to a TLS 1.2 floor (TLS 1.0/1.1 only when explicitly requested). Host mutexes use dm_host_mutex_lock and blocking waits release the guest core
// (dm_thread_native_wait), as the socket transport does.
#import <Foundation/Foundation.h>
#import <Security/Security.h>
#import <Security/SecureTransport.h>
#include "ssl_backend.h"
#include "hle.h"
#include "online.h"
#include "net_socket.h"
#include <arpa/inet.h>
#include <errno.h>
#include <limits.h>
#include <poll.h>
#include <pthread.h>
#include <stdatomic.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

// SecureTransport remains public on the macOS and iOS deployment targets; Network.framework has no public API to adopt a guest's connected BSD descriptor.
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"

@interface DmTlsContext : NSObject {
@public
    pthread_mutex_t lock;
}
@property(nonatomic) uint64_t identifier;
@property(nonatomic) unsigned version;
@property(nonatomic) NSMutableDictionary<NSNumber *, NSArray *> *anchors;
@property(nonatomic) id clientIdentity;
@property(nonatomic) uint64_t clientIdentifier;
@end
@implementation DmTlsContext
- (instancetype)init {
    self = [super init];
    if (self) { pthread_mutex_init(&lock, NULL); _anchors = [NSMutableDictionary new]; }
    return self;
}
- (void)dealloc { pthread_mutex_destroy(&lock); }
@end

@interface DmTlsConnection : NSObject {
@public
    pthread_mutex_t lock;
    _Atomic bool closed;
    _Atomic int descriptor;
    _Atomic int guestDescriptor;
    _Atomic uint64_t socketGeneration;
    _Atomic bool doNotClose;
    _Atomic uint32_t lastError;
    _Atomic uint32_t verifyError;
    SSLContextRef tls;
    bool closeSent;
    short wanted;
    _Atomic uint64_t handshakeRead, handshakeWritten;
}
@property(nonatomic) uint64_t identifier;
@property(nonatomic) DmTlsContext *context;
@property(nonatomic) NSString *hostname;
@property(nonatomic) unsigned ioMode, verifyOptions, sessionCache, timeout;
@property(nonatomic) BOOL certificateChain, enableAlpn, handshaking, established, verified, rejected;
@property(nonatomic) NSMutableData *lookahead;
@property(nonatomic) NSData *pendingWrite;
@property(nonatomic) NSArray<NSString *> *alpn;
@property(nonatomic) void *certificateBuffer;
@property(nonatomic) unsigned certificateCapacity;
@end
@implementation DmTlsConnection
- (instancetype)init {
    self = [super init];
    if (self) {
        pthread_mutex_init(&lock, NULL);
        atomic_init(&closed, false);
        atomic_init(&descriptor, -1);
        atomic_init(&guestDescriptor, -1);
        atomic_init(&socketGeneration, 0);
        atomic_init(&doNotClose, false);
        atomic_init(&lastError, 0);
        atomic_init(&verifyError, 0);
        _lookahead = [NSMutableData new];
        _ioMode = 1;
        _verifyOptions = 3;
        _timeout = 300000;
    }
    return self;
}
- (void)dealloc {
    // Normal Destroy sends close_notify before shutting down the guest socket. If Destroy raced with an in-flight operation while DoNotCloseSocket was set,
    // send close_notify once that last holder releases c so the TLS layer still ends cleanly on the caller's socket.
    if (tls) {
        if (!closeSent && _established && !_rejected && atomic_load(&doNotClose) && atomic_load(&descriptor) >= 0) {
            atomic_store(&closed, false);
            SSLClose(tls);
        }
        CFRelease(tls);
    }
    int fd = atomic_load(&descriptor);
    if (fd >= 0) close(fd);
    pthread_mutex_destroy(&lock);
}
@end

static NSMutableDictionary<NSValue *, DmTlsContext *> *contexts;
static NSMutableDictionary<NSValue *, DmTlsConnection *> *connections;
static pthread_mutex_t registry = PTHREAD_MUTEX_INITIALIZER;
static pthread_once_t once = PTHREAD_ONCE_INIT;
static uint64_t nextIdentifier;
static void initialize_registry(void) { contexts = [NSMutableDictionary new]; connections = [NSMutableDictionary new]; }
static NSValue *key(void *object) { return [NSValue valueWithPointer:object]; }
static BOOL enabled(void) { return dm_net_servers(); }
static uint64_t clock_ms(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (uint64_t)t.tv_sec * 1000 + (uint64_t)t.tv_nsec / 1000000; }

static DmTlsContext *get_context(void *object) {
    pthread_once(&once, initialize_registry);
    dm_host_mutex_lock(&registry);
    DmTlsContext *c = contexts[key(object)];
    pthread_mutex_unlock(&registry);
    return c;
}
static DmTlsConnection *get_connection(void *object) {
    pthread_once(&once, initialize_registry);
    dm_host_mutex_lock(&registry);
    DmTlsConnection *c = connections[key(object)];
    pthread_mutex_unlock(&registry);
    return c;
}
static uint32_t error(DmTlsConnection *c, uint32_t value) {
    atomic_store(&c->lastError, value);
    return value;
}
static uint32_t status_result(DmTlsConnection *c, OSStatus status) {
    if (!status) return error(c, 0);
    if (status == errSSLWouldBlock) return error(c, DM_SSL_WOULD_BLOCK);
    return error(c, DM_SSL_FAIL);
}
static uint32_t wait_socket(DmTlsConnection *c, short events, uint64_t deadline) {
    for (;;) {
        if (atomic_load(&c->closed)) return error(c, DM_SSL_BAD_SOCKET);
        uint64_t now = clock_ms();
        if (now >= deadline) return error(c, DM_SSL_TIMEOUT);
        uint64_t left = deadline - now;
        int ms = left > 100 ? 100 : (int)left;
        struct pollfd p = {.fd = atomic_load(&c->descriptor), .events = events};
        dm_thread_native_wait(1);
        int n = poll(&p, 1, ms), e = errno;
        dm_thread_native_wait(0);
        if (n < 0 && e == EINTR) continue;
        if (n < 0 || atomic_load(&c->closed)) return error(c, DM_SSL_BAD_SOCKET);
        if (n) return 0;
    }
}
static OSStatus transport_io(SSLConnectionRef reference, void *bytes, size_t *size, bool reading) {
    __unsafe_unretained DmTlsConnection *c = (__bridge DmTlsConnection *)(void *)reference;
    size_t requested = *size, done = 0;
    *size = 0;
    while (done < requested) {
        if (atomic_load(&c->closed)) return errSSLClosedAbort;
        int fd = atomic_load(&c->descriptor);
        ssize_t n = reading ? recv(fd, (char *)bytes + done, requested - done, 0) : send(fd, (char *)bytes + done, requested - done, 0);
        if (n > 0) {
            done += (size_t)n; *size = done;
            if (!c.established) atomic_fetch_add(reading ? &c->handshakeRead : &c->handshakeWritten, (uint64_t)n);
            continue;
        }
        if (!n && reading) return errSSLClosedAbort;   // Only a TLS close_notify is orderly EOF; bare TCP EOF may truncate an authenticated record.
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) { c->wanted = reading ? POLLIN : POLLOUT; return errSSLWouldBlock; }
        return errSSLClosedAbort;
    }
    return noErr;
}
static OSStatus transport_read(SSLConnectionRef c, void *p, size_t *n) { return transport_io(c, p, n, true); }
static OSStatus transport_write(SSLConnectionRef c, const void *p, size_t *n) { return transport_io(c, (void *)p, n, false); }

// TLS to the room server is new ground for a game: say why a handshake ended, with the bytes each way (none read: the server never answered)
static void say_room_handshake(DmTlsConnection *c, const char *how, OSStatus status) {
    const char *host = c.hostname.UTF8String;
    if (!host || !dm_online_trusts(host)) return;
    LOG("[net] online: TLS with %s %s (status %d, %llu bytes sent, %llu received)", host, how, (int)status,
        (unsigned long long)atomic_load(&c->handshakeWritten), (unsigned long long)atomic_load(&c->handshakeRead));
}

static void teardown_connection(DmTlsConnection *c) {
    if (c.handshaking && !c.established) say_room_handshake(c, "ended before its handshake finished", 0);
    // If no operation is currently holding c->lock, send close_notify before closing the guest socket so the peer sees an orderly TLS shutdown.
    // Otherwise mark closed immediately and close the guest socket (unless DoNotCloseSocket) so a blocked Read wakes at once.
    if (pthread_mutex_trylock(&c->lock) == 0) {
        if (c->tls && !c->closeSent && c.established && !c.rejected && atomic_load(&c->descriptor) >= 0) {
            SSLClose(c->tls);
            c->closeSent = true;
        }
        atomic_store(&c->closed, true);
        pthread_mutex_unlock(&c->lock);
    } else {
        atomic_store(&c->closed, true);
    }
    if (atomic_load(&c->descriptor) >= 0 && !atomic_load(&c->doNotClose)) {
        int guest = atomic_load(&c->guestDescriptor);
        if (guest >= 0) (void)dm_net_close_generation(guest, atomic_load(&c->socketGeneration));
    }
}

uint32_t dm_ssl_finalize(void) { @autoreleasepool {
    pthread_once(&once, initialize_registry);
    dm_host_mutex_lock(&registry);
    NSArray *objects = connections.allValues;
    [connections removeAllObjects];
    [contexts removeAllObjects];
    pthread_mutex_unlock(&registry);
    for (DmTlsConnection *c in objects) teardown_connection(c);
    return 0;
} }

__attribute__((weak)) void dm_end_on(int stage, const char *what, void (*fn)(void)) { (void)stage; (void)what; (void)fn; }   // hle_dormant.c; t_ssl links this file alone
// The session's end (DM_END_STOP): the connections and contexts the game left are finalized as nn::ssl's Finalize does, which sends close_notify and gives back their descriptors
static void ssl_end(void) { (void)dm_ssl_finalize(); }

uint32_t dm_ssl_context_create(void *object, unsigned version) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER;
    dm_end_on(DM_END_STOP, "TLS connections", ssl_end);   // once: dm_end_on skips a function it has
    // Horizon SslVersion flags: Auto (1), TlsV10 (8), TlsV11 (16), TlsV12 (32), TlsV13 (64) in the low 16 bits; bits 16..31 carry the SDK API version tag
    // (major in 24..31 on SDK 11+, e.g. 0x02000001..0x05000001, plus minor in 16..23 on SDK 20.5+, e.g. 0x05010001). Reject unknown protocol bits and TLS 1.3-only (SecureTransport caps at TLS 1.2).
    unsigned flags = version & 0xffffu;
    if ((flags & ~(1u | 8u | 16u | 32u | 64u)) || !(flags & (1u | 8u | 16u | 32u))) return DM_SSL_FAIL;
    DmTlsContext *c = [DmTlsContext new];
    if (!c) return DM_SSL_FAIL;
    c.version = flags;
    pthread_once(&once, initialize_registry);
    dm_host_mutex_lock(&registry);
    if (contexts[key(object)] || contexts.count >= 64) { pthread_mutex_unlock(&registry); return DM_SSL_FAIL; }
    c.identifier = ++nextIdentifier;
    contexts[key(object)] = c;
    pthread_mutex_unlock(&registry);
    return 0;
} }

uint32_t dm_ssl_context_destroy(void *object) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER;
    pthread_once(&once, initialize_registry);
    dm_host_mutex_lock(&registry);
    DmTlsContext *c = contexts[key(object)];
    if (!c) { pthread_mutex_unlock(&registry); return DM_SSL_FAIL; }
    for (DmTlsConnection *connection in connections.allValues) if (connection.context == c) { pthread_mutex_unlock(&registry); return DM_SSL_FAIL; }
    [contexts removeObjectForKey:key(object)];
    pthread_mutex_unlock(&registry);
    return 0;
} }

uint32_t dm_ssl_context_id(void *object, uint64_t *out) { @autoreleasepool {
    if (!out || !object) return DM_SSL_BAD_POINTER;
    // The SDK getter succeeds before Create and after Destroy, with ID 0, without allocating a context.
    DmTlsContext *c = get_context(object);
    *out = c ? c.identifier : 0;
    return 0;
} }

static NSArray *parse_certificates(const void *bytes, unsigned size, int format) {
    if (!bytes || !size || size > 4 * 1024 * 1024 || (format != 1 && format != 2)) return nil;
    NSMutableArray *certificates = [NSMutableArray new];
    if (format == 2) {
        CFDataRef data = CFDataCreate(kCFAllocatorDefault, bytes, size);
        if (!data) return nil;
        SecCertificateRef certificate = SecCertificateCreateWithData(kCFAllocatorDefault, data);
        CFRelease(data);
        if (!certificate) return nil;
        [certificates addObject:CFBridgingRelease(certificate)];
    } else {
        // ISO-8859-1 maps every byte 1:1 so UTF-8 comments outside PEM blocks do not fail parsing.
        NSString *text = [[NSString alloc] initWithBytes:bytes length:size encoding:NSISOLatin1StringEncoding];
        if (!text) return nil;
        NSRange remainder = NSMakeRange(0, text.length);
        while (remainder.length) {
            NSRange start = [text rangeOfString:@"-----BEGIN CERTIFICATE-----" options:0 range:remainder];
            if (start.location == NSNotFound) break;
            NSUInteger p = NSMaxRange(start);
            NSRange end = [text rangeOfString:@"-----END CERTIFICATE-----" options:0 range:NSMakeRange(p, text.length - p)];
            if (end.location == NSNotFound) return nil;
            NSData *data = [[NSData alloc] initWithBase64EncodedString:[text substringWithRange:NSMakeRange(p, end.location - p)]
                                                               options:NSDataBase64DecodingIgnoreUnknownCharacters];
            SecCertificateRef certificate = data ? SecCertificateCreateWithData(kCFAllocatorDefault, (__bridge CFDataRef)data) : NULL;
            if (!certificate) return nil;
            [certificates addObject:CFBridgingRelease(certificate)];
            remainder = NSMakeRange(NSMaxRange(end), text.length - NSMaxRange(end));
        }
    }
    return certificates.count ? certificates : nil;
}

uint32_t dm_ssl_import_server(void *object, uint64_t *id, const void *bytes, unsigned size, int format) { @autoreleasepool {
    if (!object || !id || !bytes) return DM_SSL_BAD_POINTER;
    *id = 0;
    DmTlsContext *c = get_context(object);
    if (!c) return DM_SSL_FAIL;
    NSArray *certificates = parse_certificates(bytes, size, format);
    if (!certificates) return DM_SSL_FAIL;
    dm_host_mutex_lock(&registry);
    uint64_t identifier = ++nextIdentifier;
    pthread_mutex_unlock(&registry);
    dm_host_mutex_lock(&c->lock);
    if (c.anchors.count >= 71) { pthread_mutex_unlock(&c->lock); return DM_SSL_FAIL; }
    c.anchors[@(identifier)] = certificates;
    pthread_mutex_unlock(&c->lock);
    *id = identifier;
    return 0;
} }

uint32_t dm_ssl_remove_pki(void *object, uint64_t identifier) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER;
    DmTlsContext *c = get_context(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    BOOL found;
    if (c.clientIdentity && c.clientIdentifier == identifier) {
        c.clientIdentity = nil;
        c.clientIdentifier = 0;
        found = YES;
    } else {
        found = c.anchors[@(identifier)] != nil;
        [c.anchors removeObjectForKey:@(identifier)];
    }
    pthread_mutex_unlock(&c->lock);
    return found ? 0 : DM_SSL_FAIL;
} }

uint32_t dm_ssl_import_client(void *object, uint64_t *out, const void *bytes, unsigned size, const char *password, unsigned password_size) { @autoreleasepool {
    if (out) *out = 0;
    if (!object || !bytes || (!password && password_size)) return DM_SSL_BAD_POINTER;
    // Only offline context setup uses this identity. Client authentication is unsupported by the online transport.
    if (enabled() || !size || size > 4 * 1024 * 1024 || password_size > 4096) return DM_SSL_FAIL;
    DmTlsContext *c = get_context(object);
    if (!c) return DM_SSL_FAIL;
    NSString *passphrase = password_size ? [[NSString alloc] initWithBytes:password length:password_size encoding:NSASCIIStringEncoding] : @"";
    if (!passphrase) return DM_SSL_FAIL;
    NSData *data = [NSData dataWithBytes:bytes length:size];
    NSDictionary *options = @{(__bridge NSString *)kSecImportExportPassphrase: passphrase,
                              (__bridge NSString *)kSecImportToMemoryOnly: @YES};
    CFArrayRef imported = NULL;
    OSStatus status = SecPKCS12Import((__bridge CFDataRef)data, (__bridge CFDictionaryRef)options, &imported);
    NSArray<NSDictionary *> *items = CFBridgingRelease(imported);
    id identity = nil;
    if (!status) {
        for (NSDictionary *item in items) {
            identity = item[(__bridge NSString *)kSecImportItemIdentity];
            if (identity) break;
        }
    }
    if (!identity) return DM_SSL_FAIL;
    dm_host_mutex_lock(&registry);
    uint64_t identifier = ++nextIdentifier;
    pthread_mutex_unlock(&registry);
    dm_host_mutex_lock(&c->lock);
    if (c.clientIdentity) { pthread_mutex_unlock(&c->lock); return DM_SSL_FAIL; }
    c.clientIdentity = identity;
    c.clientIdentifier = identifier;
    pthread_mutex_unlock(&c->lock);
    if (out) *out = identifier;
    return 0;
} }

uint32_t dm_ssl_connection_create(void *object, void *context) { @autoreleasepool {
    if (!object || !context) return DM_SSL_BAD_POINTER;
    if (!enabled()) return DM_SSL_FAIL;
    DmTlsContext *parent = get_context(context);
    if (!parent) return DM_SSL_FAIL;
    DmTlsConnection *c = [DmTlsConnection new];
    if (!c) return DM_SSL_FAIL;
    c.context = parent;
    dm_host_mutex_lock(&registry);
    if (contexts[key(context)] != parent || connections[key(object)] || connections.count >= 512) { pthread_mutex_unlock(&registry); return DM_SSL_FAIL; }
    unsigned count = 0;
    for (DmTlsConnection *other in connections.allValues) if (other.context == parent) count++;
    if (count >= 8) { pthread_mutex_unlock(&registry); return DM_SSL_FAIL; }
    c.identifier = ++nextIdentifier;
    connections[key(object)] = c;
    pthread_mutex_unlock(&registry);
    return 0;
} }

uint32_t dm_ssl_connection_destroy(void *object) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER;
    pthread_once(&once, initialize_registry);
    dm_host_mutex_lock(&registry);
    DmTlsConnection *c = connections[key(object)];
    if (c) [connections removeObjectForKey:key(object)];
    pthread_mutex_unlock(&registry);
    if (!c) return DM_SSL_FAIL;
    teardown_connection(c);
    return 0;
} }

uint32_t dm_ssl_connection_id(void *object, uint64_t *out, bool context) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER;
    DmTlsConnection *c = get_connection(object);
    *out = c ? (context ? c.context.identifier : c.identifier) : 0;
    return 0;
} }

uint32_t dm_ssl_set_socket(void *object, int guest) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    if (atomic_load(&c->closed) || atomic_load(&c->descriptor) >= 0) { pthread_mutex_unlock(&c->lock); return error(c, DM_SSL_FAIL); }
    uint64_t generation = 0;
    int fd = dm_net_dup_native(guest, &generation);
    struct sockaddr_storage address;
    socklen_t size = sizeof address;
    int type = 0;
    socklen_t type_size = sizeof type;
    if (fd < 0 || getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &type_size) || type != SOCK_STREAM || getpeername(fd, (struct sockaddr *)&address, &size)) {
        if (fd >= 0) close(fd);
        pthread_mutex_unlock(&c->lock);
        return error(c, DM_SSL_BAD_SOCKET);
    }
    atomic_store(&c->guestDescriptor, guest);
    atomic_store(&c->socketGeneration, generation);
    atomic_store(&c->descriptor, fd);
    if (atomic_load(&c->closed)) {
        if (!atomic_load(&c->doNotClose)) (void)dm_net_close_generation(guest, generation);
        pthread_mutex_unlock(&c->lock);
        return error(c, DM_SSL_BAD_SOCKET);
    }
    pthread_mutex_unlock(&c->lock);
    return 0;
} }

uint32_t dm_ssl_get_socket(void *object, int *out) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    if (atomic_load(&c->descriptor) < 0) return error(c, DM_SSL_NO_SOCKET);
    *out = atomic_load(&c->guestDescriptor);
    return 0;
} }

uint32_t dm_ssl_set_hostname(void *object, const char *name, unsigned size) { @autoreleasepool {
    if (!object || !name) return DM_SSL_BAD_POINTER;
    if (!size || size > 255) return DM_SSL_FAIL;
    if (!name[size - 1]) size--;
    if (!size) return DM_SSL_FAIL;
    for (unsigned i = 0; i < size; i++) {
        unsigned char ch = (unsigned char)name[i];
        if (ch < 0x20 || ch >= 0x7f) return DM_SSL_FAIL;
    }
    // In a room the game names its server with nsd's "%" placeholder, as for name resolution; the SNI needs the real name
    char raw[256], expanded[256];
    memcpy(raw, name, size);
    raw[size] = 0;
    const char *fqdn = dm_online_fqdn(raw, expanded, sizeof expanded);
    NSString *host = [[NSString alloc] initWithBytes:fqdn length:strlen(fqdn) encoding:NSASCIIStringEncoding];
    if (!host) return DM_SSL_FAIL;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    if (c.handshaking) { pthread_mutex_unlock(&c->lock); return error(c, DM_SSL_FAIL); }
    c.hostname = host;
    pthread_mutex_unlock(&c->lock);
    return 0;
} }

uint32_t dm_ssl_get_hostname(void *object, char *out, unsigned *size, unsigned capacity) { @autoreleasepool {
    if (!object || !out || !size) return DM_SSL_BAD_POINTER;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    const char *name = c.hostname.UTF8String ?: "";
    size_t length = strlen(name);
    *size = (unsigned)length;
    if (capacity <= length) { pthread_mutex_unlock(&c->lock); return DM_SSL_FAIL; }
    dm_guest_write_prepare(out, length + 1);
    memcpy(out, name, length + 1);
    pthread_mutex_unlock(&c->lock);
    return 0;
} }

uint32_t dm_ssl_set_value(void *object, int property, unsigned value) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    uint32_t result = 0;
    if (property == DM_SSL_IO_MODE && (value == 1 || value == 2)) c.ioMode = value;
    else if (property == DM_SSL_VERIFY_OPTIONS && !c.handshaking && (value & 3) == 3 && !(value & ~7u)) c.verifyOptions = value;
    else if (property == DM_SSL_SESSION_CACHE && !c.handshaking && value <= 2) c.sessionCache = value;
    else if (property == DM_SSL_IO_TIMEOUT && value) c.timeout = value;
    else result = error(c, DM_SSL_FAIL);
    pthread_mutex_unlock(&c->lock);
    return result;
} }

uint32_t dm_ssl_get_value(void *object, int property, unsigned *out) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    uint32_t result = 0;
    switch (property) {
        case DM_SSL_IO_MODE: *out = c.ioMode; break;
        case DM_SSL_VERIFY_OPTIONS: *out = c.verifyOptions; break;
        case DM_SSL_SESSION_CACHE: *out = c.sessionCache; break;
        case DM_SSL_IO_TIMEOUT: *out = c.timeout; break;
        default: result = DM_SSL_FAIL;
    }
    pthread_mutex_unlock(&c->lock);
    return result;
} }

uint32_t dm_ssl_set_option(void *object, int option, unsigned value) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    value &= 1;
    dm_host_mutex_lock(&c->lock);
    uint32_t result = 0;
    if (option == 0 && atomic_load(&c->descriptor) < 0) atomic_store(&c->doNotClose, value != 0);
    else if (option == 1) c.certificateChain = value;
    else if (option == 2 && !value) { /* Verification stays enabled. */ }
    else if (option == 3 && !c.handshaking) c.enableAlpn = value;
    else result = DM_SSL_FAIL;
    pthread_mutex_unlock(&c->lock);
    return result;
} }

uint32_t dm_ssl_get_option(void *object, void *out, int option) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    uint8_t value = 0;
    switch (option) {
        case 0: value = atomic_load(&c->doNotClose) ? 1 : 0; break;
        case 1: value = c.certificateChain ? 1 : 0; break;
        case 2: value = 0; break;
        case 3: value = c.enableAlpn ? 1 : 0; break;
        default: pthread_mutex_unlock(&c->lock); return DM_SSL_FAIL;
    }
    memcpy(out, &value, 1);
    pthread_mutex_unlock(&c->lock);
    return 0;
} }

static bool is_ip_literal(const char *host) {
    struct in_addr v4;
    struct in6_addr v6;
    return inet_pton(AF_INET, host, &v4) == 1 || inet_pton(AF_INET6, host, &v6) == 1;
}

static uint32_t prepare(DmTlsConnection *c) {
    if (atomic_load(&c->closed)) return error(c, DM_SSL_BAD_SOCKET);
    if (c.rejected) return error(c, DM_SSL_FAIL);
    if (atomic_load(&c->descriptor) < 0) return error(c, DM_SSL_NO_SOCKET);
    if (!c.hostname.length) return error(c, DM_SSL_FAIL);
    if (c->tls) return 0;
    SSLContextRef tls = SSLCreateContext(kCFAllocatorDefault, kSSLClientSide, kSSLStreamType);
    if (!tls) return error(c, DM_SSL_FAIL);
    // Auto defaults to TLS 1.2 (no silent downgrade to deprecated TLS 1.0/1.1). Explicit version bits select the requested range up to TLS 1.2.
    SSLProtocol min = kTLSProtocol12, max = kTLSProtocol12;
    unsigned v = c.context.version;
    if (!(v & 1)) {
        min = (v & 8) ? kTLSProtocol1 : (v & 16) ? kTLSProtocol11 : kTLSProtocol12;
        max = (v & (32 | 64)) ? kTLSProtocol12 : (v & 16) ? kTLSProtocol11 : kTLSProtocol1;
    }
    OSStatus s = SSLSetProtocolVersionMin(tls, min);
    if (!s) s = SSLSetProtocolVersionMax(tls, max);
    if (!s && min == kTLSProtocol1) s = SSLSetSessionOption(tls, kSSLSessionOptionSendOneByteRecord, false);   // keep SSLWrite 1:1 with one pending record
    if (!s) s = SSLSetIOFuncs(tls, transport_read, transport_write);
    if (!s) s = SSLSetConnection(tls, (__bridge SSLConnectionRef)c);
    const char *host = c.hostname.UTF8String;
    if (!s && !is_ip_literal(host)) s = SSLSetPeerDomainName(tls, host, strlen(host));   // RFC 6066: no IP literals in SNI; SecPolicy still checks IP SANs
    if (!s) s = SSLSetSessionOption(tls, kSSLSessionOptionBreakOnServerAuth, true);
    if (!s) s = SSLSetSessionOption(tls, kSSLSessionOptionEnableSessionTickets, c.sessionCache == 2);
    NSString *peerID = [NSString stringWithFormat:@"nxnative:%llu:%@:%llu", c.context.identifier, c.hostname, c.sessionCache ? 0ull : c.identifier];
    if (!s) s = SSLSetPeerID(tls, peerID.UTF8String, strlen(peerID.UTF8String));
    if (!s && c.enableAlpn && c.alpn.count) s = SSLSetALPNProtocols(tls, (__bridge CFArrayRef)c.alpn);
    if (s) { CFRelease(tls); return status_result(c, s); }
    c->tls = tls;
    c.handshaking = YES;
    return error(c, 0);
}

static BOOL verify_peer(DmTlsConnection *c) {
    // In a room, Nintendo's names go to the room server, whose certificate is its own: the room's links already
    // authenticate every member (hle_online.c)
    if (dm_online_trusts(c.hostname.UTF8String)) return YES;
    SecTrustRef trust = NULL;
    if (SSLCopyPeerTrust(c->tls, &trust) || !trust) return NO;
    SecPolicyRef policy = SecPolicyCreateSSL(true, (__bridge CFStringRef)c.hostname);
    OSStatus status = policy ? SecTrustSetPolicies(trust, policy) : errSecParam;
    if (policy) CFRelease(policy);
    if (!status) status = SecTrustSetNetworkFetchAllowed(trust, false);   // Nonblocking TLS must not start hidden AIA/OCSP network work.
    // Certificates imported into this context are additive anchors beside system roots (AnchorCertificatesOnly false), scoped to this context only.
    NSMutableArray *anchors = [NSMutableArray new];
    dm_host_mutex_lock(&c.context->lock);
    for (NSArray *list in c.context.anchors.allValues) [anchors addObjectsFromArray:list];
    pthread_mutex_unlock(&c.context->lock);
    if (!status && anchors.count) {
        status = SecTrustSetAnchorCertificates(trust, (__bridge CFArrayRef)anchors);
        if (!status) status = SecTrustSetAnchorCertificatesOnly(trust, false);
    }
    CFErrorRef failure = NULL;
    dm_thread_native_wait(1);
    BOOL valid = !status && SecTrustEvaluateWithError(trust, &failure);
    dm_thread_native_wait(0);
    if (failure) CFRelease(failure);
    CFRelease(trust);
    return valid;
}

static uint32_t handshake_locked(DmTlsConnection *c) {
    if (c.established) return 0;
    uint32_t result = prepare(c);
    if (result) return result;
    uint64_t deadline = clock_ms() + c.timeout;
    for (;;) {
        if (atomic_load(&c->closed)) return error(c, DM_SSL_BAD_SOCKET);
        c->wanted = POLLIN;
        OSStatus status = SSLHandshake(c->tls);
        if (status == errSSLServerAuthCompleted) {
            if (!verify_peer(c)) {
                c.rejected = YES;
                atomic_store(&c->verifyError, DM_SSL_FAIL);
                SSLSetError(c->tls, errSSLXCertChainInvalid);
                return error(c, DM_SSL_FAIL);
            }
            c.verified = YES;
            continue;
        }
        if (!status) {
            // Resumed sessions return noErr directly without errSSLServerAuthCompleted; re-verify the cached SecTrust against this context's current anchors.
            if (!c.verified && !verify_peer(c)) {
                c.rejected = YES;
                atomic_store(&c->verifyError, DM_SSL_FAIL);
                SSLSetError(c->tls, errSSLXCertChainInvalid);
                return error(c, DM_SSL_FAIL);
            }
            c.verified = YES;
            c.established = YES;
            say_room_handshake(c, "is up", 0);
            return error(c, 0);
        }
        if (status != errSSLWouldBlock) say_room_handshake(c, "failed", status);
        if (status != errSSLWouldBlock || c.ioMode == 2) return status_result(c, status);
        result = wait_socket(c, c->wanted, deadline);
        if (result) { say_room_handshake(c, "timed out", errSSLWouldBlock); return result; }
    }
}

uint32_t dm_ssl_handshake(void *object) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    uint32_t result = handshake_locked(c);
    pthread_mutex_unlock(&c->lock);
    return result;
} }

static NSArray<NSData *> *peer_certificates(DmTlsConnection *c) {
    SecTrustRef trust = NULL;
    if (!c->tls || SSLCopyPeerTrust(c->tls, &trust) || !trust) return nil;
    NSMutableArray *out = [NSMutableArray new];
    CFIndex count = SecTrustGetCertificateCount(trust);
    if (!c.certificateChain && count > 1) count = 1;
    for (CFIndex i = 0; i < count; i++) {
        SecCertificateRef certificate = SecTrustGetCertificateAtIndex(trust, i);
        CFDataRef data = certificate ? SecCertificateCopyData(certificate) : NULL;
        if (data) [out addObject:CFBridgingRelease(data)];
    }
    CFRelease(trust);
    return out;
}

static uint32_t copy_certificates(DmTlsConnection *c, unsigned *size, unsigned *count, void *buffer, unsigned capacity) {
    NSArray<NSData *> *certificates = peer_certificates(c);
    if (!certificates.count) return DM_SSL_FAIL;
    size_t needed = c.certificateChain ? 16 + 8 * certificates.count : 0;
    for (NSData *data in certificates) needed += data.length;
    if (needed > UINT32_MAX) return DM_SSL_FAIL;
    *size = (unsigned)needed;
    *count = (unsigned)certificates.count;
    if (!buffer || capacity < needed) return DM_SSL_FAIL;
    dm_guest_write_prepare(buffer, needed);
    if (!c.certificateChain) {
        memcpy(buffer, certificates[0].bytes, needed);
    } else {
        uint64_t magic = 0x4e4d684374726543ull;   // "CertChMN"
        uint32_t total = *count;
        memset(buffer, 0, 16);
        memcpy(buffer, &magic, 8);
        memcpy((char *)buffer + 8, &total, 4);
        size_t offset = 16 + 8 * certificates.count;
        for (NSUInteger i = 0; i < certificates.count; i++) {
            NSData *data = certificates[i];
            uint32_t entry[2] = {(uint32_t)data.length, (uint32_t)offset};
            memcpy((char *)buffer + 16 + i * 8, entry, 8);
            memcpy((char *)buffer + offset, data.bytes, data.length);
            offset += data.length;
        }
    }
    return 0;
}

uint32_t dm_ssl_handshake_certs(void *object, unsigned *size, unsigned *count, void *buffer, unsigned capacity, bool registered_buffer) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER;
    unsigned ignored_size = 0, ignored_count = 0;
    if (!size) size = &ignored_size;
    if (!count) count = &ignored_count;
    *size = *count = 0;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    uint32_t result = handshake_locked(c);
    void *output = registered_buffer ? c.certificateBuffer : buffer;
    unsigned available = registered_buffer ? c.certificateCapacity : capacity;
    // The SDK overload delegates to ordinary DoHandshake when either the certificate buffer or its capacity is zero; peer verification remains mandatory.
    if (!result && output && available) result = copy_certificates(c, size, count, output, available);
    pthread_mutex_unlock(&c->lock);
    return error(c, result);
} }

uint32_t dm_ssl_set_cert_buffer(void *object, void *buffer, unsigned capacity) { @autoreleasepool {
    if (!object || (!buffer && capacity)) return DM_SSL_BAD_POINTER;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    c.certificateBuffer = buffer;
    c.certificateCapacity = capacity;
    pthread_mutex_unlock(&c->lock);
    return 0;
} }

uint32_t dm_ssl_needed_cert_size(void *object, unsigned *out) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER;
    *out = 0;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    unsigned count = 0;
    dm_host_mutex_lock(&c->lock);
    copy_certificates(c, out, &count, NULL, 0);
    pthread_mutex_unlock(&c->lock);
    return *out ? 0 : DM_SSL_FAIL;
} }

uint32_t dm_ssl_cipher_info(void *object, void *out) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    SSLCipherSuite cipher = 0;
    SSLProtocol version = kSSLProtocolUnknown;
    OSStatus status = !c.established ? errSSLBadConfiguration : SSLGetNegotiatedCipher(c->tls, &cipher);
    if (!status) status = SSLGetNegotiatedProtocolVersion(c->tls, &version);
    if (!status) {
        struct { char cipher[64], protocol[8]; } info = {0};
        snprintf(info.cipher, sizeof info.cipher, "0x%04x", cipher);
        snprintf(info.protocol, sizeof info.protocol, "%s", version == kTLSProtocol12 ? "TLSv1.2" : version == kTLSProtocol11 ? "TLSv1.1" : "TLSv1.0");
        dm_guest_write_prepare(out, sizeof info);
        memcpy(out, &info, sizeof info);
    }
    pthread_mutex_unlock(&c->lock);
    return status_result(c, status);
} }

uint32_t dm_ssl_read(void *object, void *buffer, int *out, unsigned capacity, bool peek) { @autoreleasepool {
    if (!object || !out || (!buffer && capacity)) return DM_SSL_BAD_POINTER;
    *out = 0;
    if (capacity > INT_MAX) return DM_SSL_FAIL;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    uint32_t result = !c.established ? DM_SSL_FAIL : 0;
    if (!result && c.lookahead.length) {
        NSUInteger n = MIN(c.lookahead.length, capacity);
        if (n) {
            dm_guest_write_prepare(buffer, n);
            memcpy(buffer, c.lookahead.bytes, n);
        }
        *out = (int)n;
        if (!peek && n) [c.lookahead replaceBytesInRange:NSMakeRange(0, n) withBytes:NULL length:0];
    } else if (!result && capacity) {
        unsigned request = peek ? MIN(capacity, 16384u) : capacity;   // A peek may return one record; never allocate an arbitrarily large capacity.
        NSMutableData *temporary = peek ? [NSMutableData dataWithLength:request] : nil;
        void *destination = peek ? temporary.mutableBytes : buffer;
        if (peek && !temporary) { pthread_mutex_unlock(&c->lock); return error(c, DM_SSL_FAIL); }
        uint64_t deadline = clock_ms() + c.timeout;
        for (;;) {
            if (atomic_load(&c->closed)) { result = DM_SSL_BAD_SOCKET; break; }
            if (!peek) dm_guest_write_prepare(buffer, request);
            c->wanted = POLLIN;
            size_t n = 0;
            OSStatus status = SSLRead(c->tls, destination, request, &n);
            if (n || !status || status == errSSLClosedGraceful) {
                *out = (int)n;
                if (peek && n) {
                    [c.lookahead appendBytes:destination length:n];
                    dm_guest_write_prepare(buffer, n);
                    memcpy(buffer, destination, n);
                }
                break;
            }
            if (status != errSSLWouldBlock || c.ioMode == 2) { result = status_result(c, status); break; }
            result = wait_socket(c, c->wanted, deadline);
            if (result) break;
        }
    }
    error(c, result);
    pthread_mutex_unlock(&c->lock);
    return result;
} }

uint32_t dm_ssl_write(void *object, const void *buffer, int *out, unsigned size) { @autoreleasepool {
    if (!object || !out || (!buffer && size)) return DM_SSL_BAD_POINTER;
    *out = 0;
    if (size > INT_MAX) return DM_SSL_FAIL;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    uint32_t result = !c.established ? DM_SSL_FAIL : 0;
    uint64_t deadline = clock_ms() + c.timeout;
    NSData *pending = c.pendingWrite;
    NSUInteger pendingSize = pending.length;
    if (!result && pendingSize && (size < pendingSize || !buffer || memcmp(buffer, pending.bytes, pendingSize))) result = DM_SSL_FAIL;
    while (!result && size) {
        if (atomic_load(&c->closed)) { result = DM_SSL_BAD_SOCKET; break; }
        // SSLWrite encrypts a bounded single record (<= 16 KiB, with TLS 1.0 1/n-1 splitting off) into its internal write queue; on WouldBlock,
        // keep that record in pendingWrite (even across a timeout) and flush it with NULL/0 on retry so plaintext is never sent twice.
        bool flushing = c.pendingWrite != nil;
        unsigned request = flushing ? (unsigned)c.pendingWrite.length : MIN(size, 16384u);
        c->wanted = POLLOUT;
        size_t n = 0;
        OSStatus status = SSLWrite(c->tls, flushing ? NULL : buffer, flushing ? 0 : request, &n);
        if (!status) { *out = flushing ? (int)request : (int)n; c.pendingWrite = nil; break; }
        if (status != errSSLWouldBlock) { c.pendingWrite = nil; result = status_result(c, status); break; }
        if (!flushing) {
            c.pendingWrite = [NSData dataWithBytes:buffer length:request];
            if (!c.pendingWrite) { result = DM_SSL_FAIL; break; }
        }
        if (c.ioMode == 2) { result = DM_SSL_WOULD_BLOCK; break; }
        result = wait_socket(c, c->wanted, deadline);
    }
    error(c, result);
    pthread_mutex_unlock(&c->lock);
    return result;
} }

uint32_t dm_ssl_pending(void *object, int *out) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER;
    *out = 0;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    size_t pending = 0;
    OSStatus status = c->tls ? SSLGetBufferedReadSize(c->tls, &pending) : noErr;
    if (!status) *out = (int)MIN((size_t)INT_MAX, pending + c.lookahead.length);
    pthread_mutex_unlock(&c->lock);
    return status_result(c, status);
} }

uint32_t dm_ssl_poll(void *object, unsigned *out, const unsigned *events, unsigned timeout_ms) { @autoreleasepool {
    if (!object || !out || !events) return DM_SSL_BAD_POINTER;
    *out = 0;
    unsigned requested = *events;
    if (requested & ~7u) return DM_SSL_FAIL;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    if (atomic_load(&c->descriptor) < 0) { pthread_mutex_unlock(&c->lock); return error(c, DM_SSL_NO_SOCKET); }
    size_t pending = 0;
    if (c->tls) SSLGetBufferedReadSize(c->tls, &pending);
    if ((requested & 1) && (pending || c.lookahead.length)) *out |= 1;
    uint64_t deadline = clock_ms() + timeout_ms;
    uint32_t result = 0;
    for (;;) {
        if (atomic_load(&c->closed)) { result = DM_SSL_BAD_SOCKET; break; }
        uint64_t now = clock_ms(), remaining = deadline > now ? deadline - now : 0;
        int ms = *out ? 0 : (int)MIN(remaining, 100);
        // Do not ask Darwin poll() for POLLPRI: Darwin sets POLLPRI on every TCP EOF, which would falsely report Except on an orderly TLS close.
        struct pollfd p = {.fd = atomic_load(&c->descriptor), .events = (short)(((requested & 1) ? POLLIN : 0) | ((requested & 2) ? POLLOUT : 0))};
        dm_thread_native_wait(1);
        int n = poll(&p, 1, ms), e = errno;
        dm_thread_native_wait(0);
        if (n < 0 && e == EINTR) continue;
        if (n < 0) { result = DM_SSL_BAD_SOCKET; break; }
        if ((requested & 1) && (p.revents & (POLLIN | POLLHUP))) *out |= 1;
        if ((requested & 2) && (p.revents & POLLOUT)) *out |= 2;
        if (p.revents & (POLLERR | POLLNVAL)) *out |= 4;
        if (*out || clock_ms() >= deadline) break;
    }
    pthread_mutex_unlock(&c->lock);
    return error(c, result);
} }

uint32_t dm_ssl_last_error(void *object, uint32_t *out, bool verify) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    *out = verify ? atomic_exchange(&c->verifyError, 0) : atomic_load(&c->lastError);
    return 0;
} }

uint32_t dm_ssl_set_alpn(void *object, const uint8_t *data, unsigned size) { @autoreleasepool {
    if (!object || !data) return DM_SSL_BAD_POINTER;
    if (size < 2 || size > 4096) return DM_SSL_FAIL;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    NSMutableArray *protocols = [NSMutableArray new];
    for (unsigned pos = 0; pos < size;) {
        unsigned n = data[pos++];
        if (!n || n > size - pos) return DM_SSL_FAIL;
        NSString *p = [[NSString alloc] initWithBytes:data + pos length:n encoding:NSASCIIStringEncoding];
        if (!p) return DM_SSL_FAIL;
        [protocols addObject:p];
        pos += n;
    }
    dm_host_mutex_lock(&c->lock);
    if (c.handshaking || atomic_load(&c->descriptor) < 0) { pthread_mutex_unlock(&c->lock); return DM_SSL_FAIL; }
    c.alpn = protocols;
    pthread_mutex_unlock(&c->lock);
    return 0;
} }

uint32_t dm_ssl_get_alpn(void *object, unsigned *state, uint8_t *buffer, unsigned *size, unsigned capacity) { @autoreleasepool {
    if (!object || !state || !size || (!buffer && capacity)) return DM_SSL_BAD_POINTER;
    *state = *size = 0;
    DmTlsConnection *c = get_connection(object);
    if (!c) return DM_SSL_FAIL;
    dm_host_mutex_lock(&c->lock);
    CFArrayRef protocols = NULL;
    OSStatus status = c->tls ? SSLCopyALPNProtocols(c->tls, &protocols) : noErr;
    if (!status && protocols && CFArrayGetCount(protocols)) {
        NSString *selected = (__bridge NSString *)CFArrayGetValueAtIndex(protocols, 0);
        NSData *data = [selected dataUsingEncoding:NSASCIIStringEncoding];
        NSUInteger length = data.length;
        *size = (unsigned)length;
        *state = 1;
        if (capacity < length || (length && !buffer)) status = errSecParam;
        else if (length) { dm_guest_write_prepare(buffer, length); memcpy(buffer, data.bytes, length); }
    }
    if (protocols) CFRelease(protocols);
    pthread_mutex_unlock(&c->lock);
    return status_result(c, status);
} }

uint32_t dm_ssl_cert_detail(void *out, const void *buffer, unsigned index) {
    if (!out || !buffer) return DM_SSL_BAD_POINTER;
    uint64_t magic;
    uint32_t count;
    memcpy(&magic, buffer, 8);
    memcpy(&count, (const char *)buffer + 8, 4);
    if (magic != 0x4e4d684374726543ull || index >= count || count > 64) return DM_SSL_FAIL;
    uint32_t entry[2];
    memcpy(entry, (const char *)buffer + 16 + index * 8, 8);
    if (entry[1] < 16 + count * 8 || entry[1] > UINT32_MAX - entry[0]) return DM_SSL_FAIL;
    struct { uint32_t size, pad; const void *data; } detail = {entry[0], 0, (const char *)buffer + entry[1]};
    dm_guest_write_prepare(out, sizeof detail);
    memcpy(out, &detail, sizeof detail);
    return 0;
}
#pragma clang diagnostic pop
