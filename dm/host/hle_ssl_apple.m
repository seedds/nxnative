// Network-mode nn::ssl client (ssl_backend.h). SecureTransport runs the TLS stream on a duplicate of the guest's own connected TCP socket (net_socket.h): Network.framework has
// no public API that adopts a connected BSD descriptor. SecTrust checks the server's chain and name with the SSL policy against the system's roots and the certificates the
// guest imported into its context (ImportServerPki); there is no callback that accepts a certificate the system rejects. SecureTransport ends at TLS 1.2, so a context that asks
// for TLS 1.3 only fails rather than being downgraded. Blocking calls wait in slices with the guest core released (dm_thread_native_wait), as the socket transport does.
#import <Foundation/Foundation.h>
#import <Security/Security.h>
#import <Security/SecureTransport.h>
#include "ssl_backend.h"
#include "hle.h"
#include "net_socket.h"
#include <stdatomic.h>
#include <arpa/inet.h>
#include <errno.h>
#include <poll.h>
#include <pthread.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

// These APIs remain public on the deployment targets. The existing guest's connected BSD
// descriptor cannot be adopted by Network.framework through a public API.
#pragma clang diagnostic push
#pragma clang diagnostic ignored "-Wdeprecated-declarations"


@interface DmTlsContext : NSObject
@property(nonatomic) uint64_t identifier;
@property(nonatomic) unsigned version;
@property(nonatomic) NSLock *lock;
@property(nonatomic) NSMutableDictionary<NSNumber *, NSArray *> *anchors;
@end
@implementation DmTlsContext
@end

@interface DmTlsConnection : NSObject {
@public
    _Atomic bool closed;
    _Atomic int descriptor;
    SSLContextRef tls;
    short wanted;
}
@property(nonatomic) uint64_t identifier;
@property(nonatomic) DmTlsContext *context;
@property(nonatomic) NSLock *lock;
@property(nonatomic) int guestDescriptor;
@property(nonatomic) uint64_t socketGeneration;
@property(nonatomic) NSString *hostname;
@property(nonatomic) unsigned ioMode, verifyOptions, sessionCache, timeout;
@property(nonatomic) BOOL certificateChain, enableAlpn, handshaking, established, verified, rejected;
@property(atomic) BOOL doNotClose;
@property(atomic) uint32_t lastError, verifyError;
@property(nonatomic) NSMutableData *lookahead;
@property(nonatomic) NSData *pendingWrite;
@property(nonatomic) NSArray<NSString *> *alpn;
@property(nonatomic) void *certificateBuffer;
@property(nonatomic) unsigned certificateCapacity;
@end
@implementation DmTlsConnection
- (void)dealloc {
    // No operation can still own this object at its final release. Send close_notify on the
    // still-owned descriptor, without retaining a connection already inside dealloc.
    if (tls) { atomic_store(&closed, false); SSLClose(tls); CFRelease(tls); }
    int fd = atomic_load(&descriptor); if (fd >= 0) close(fd);
}
@end

static NSMutableDictionary<NSValue *, DmTlsContext *> *contexts;
static NSMutableDictionary<NSValue *, DmTlsConnection *> *connections;
static pthread_mutex_t registry = PTHREAD_MUTEX_INITIALIZER;
static pthread_once_t once = PTHREAD_ONCE_INIT;
static uint64_t nextIdentifier;
static void initialize_registry(void) { contexts = [NSMutableDictionary new]; connections = [NSMutableDictionary new]; }
static NSValue *key(void *object) { return [NSValue valueWithPointer:object]; }
static BOOL enabled(void) { return dm_net_enabled(); }
static uint64_t clock_ms(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (uint64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000; }
static DmTlsContext *get_context(void *object) {
    pthread_once(&once, initialize_registry); pthread_mutex_lock(&registry);
    DmTlsContext *c = contexts[key(object)]; pthread_mutex_unlock(&registry); return c;
}
static DmTlsConnection *get_connection(void *object) {
    pthread_once(&once, initialize_registry); pthread_mutex_lock(&registry);
    DmTlsConnection *c = connections[key(object)]; pthread_mutex_unlock(&registry); return c;
}
static uint32_t error(DmTlsConnection *c, uint32_t value) { c.lastError = value; return value; }
static uint32_t status_result(DmTlsConnection *c, OSStatus status) {
    if (!status) return error(c, 0);
    if (status == errSSLWouldBlock) return error(c, DM_SSL_WOULD_BLOCK);
    return error(c, DM_SSL_FAIL);
}
static uint32_t wait_socket(DmTlsConnection *c, short events, uint64_t deadline) {
    for (;;) {
        if (atomic_load(&c->closed)) return error(c, DM_SSL_BAD_SOCKET);
        uint64_t now = clock_ms(); if (now >= deadline) return error(c, DM_SSL_TIMEOUT);
        uint64_t left = deadline - now; int ms = left > 100 ? 100 : (int)left;
        struct pollfd p = {.fd = atomic_load(&c->descriptor), .events = events};
        dm_thread_native_wait(1); int n = poll(&p, 1, ms), e = errno; dm_thread_native_wait(0);
        if (n < 0 && e == EINTR) continue;
        if (n < 0 || atomic_load(&c->closed)) return error(c, DM_SSL_BAD_SOCKET);
        if (n) return 0;
    }
}
static OSStatus transport_io(SSLConnectionRef reference, void *bytes, size_t *size, bool reading) {
    __unsafe_unretained DmTlsConnection *c = (__bridge DmTlsConnection *)(void *)reference;
    size_t requested = *size, done = 0; *size = 0;
    while (done < requested) {
        if (atomic_load(&c->closed)) return errSSLClosedAbort;
        int fd = atomic_load(&c->descriptor);
        ssize_t n = reading ? recv(fd, (char *)bytes + done, requested - done, 0) : send(fd, (char *)bytes + done, requested - done, 0);
        if (n > 0) { done += (size_t)n; *size = done; continue; }
        if (!n && reading) return errSSLClosedAbort; // Only a TLS close_notify is orderly EOF; bare TCP EOF may truncate an authenticated record.
        if (n < 0 && errno == EINTR) continue;
        if (n < 0 && (errno == EAGAIN || errno == EWOULDBLOCK)) { c->wanted = reading ? POLLIN : POLLOUT; return errSSLWouldBlock; }
        return errSSLClosedAbort;
    }
    return noErr;
}
static OSStatus transport_read(SSLConnectionRef c, void *p, size_t *n) { return transport_io(c, p, n, true); }
static OSStatus transport_write(SSLConnectionRef c, const void *p, size_t *n) { return transport_io(c, (void *)p, n, false); }

uint32_t dm_ssl_finalize(void) { @autoreleasepool {
    pthread_once(&once, initialize_registry); pthread_mutex_lock(&registry);
    NSArray *objects = connections.allValues; [connections removeAllObjects]; [contexts removeAllObjects]; pthread_mutex_unlock(&registry);
    for (DmTlsConnection *c in objects) { atomic_store(&c->closed, true); if (atomic_load(&c->descriptor) >= 0 && !c.doNotClose && c.guestDescriptor >= 0) dm_net_close_generation(c.guestDescriptor, c.socketGeneration); }
    return 0;
} }
uint32_t dm_ssl_context_create(void *object, unsigned version) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER; if (!enabled()) return DM_SSL_FAIL;
    unsigned protocols = version & 0xff; if (!(protocols & (1 | 8 | 16 | 32)) || (protocols & ~(1u | 8u | 16u | 32u | 64u))) return DM_SSL_FAIL;
    DmTlsContext *c = [DmTlsContext new]; if (!c) return DM_SSL_FAIL; c.version = version; c.lock = [NSLock new]; c.anchors = [NSMutableDictionary new];
    pthread_once(&once, initialize_registry); pthread_mutex_lock(&registry);
    if (contexts[key(object)] || contexts.count >= 64) { pthread_mutex_unlock(&registry); return DM_SSL_FAIL; }
    c.identifier = ++nextIdentifier; contexts[key(object)] = c; pthread_mutex_unlock(&registry); return 0;
} }
uint32_t dm_ssl_context_destroy(void *object) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER;
    pthread_once(&once, initialize_registry); pthread_mutex_lock(&registry); DmTlsContext *c = contexts[key(object)];
    if (!c) { pthread_mutex_unlock(&registry); return DM_SSL_FAIL; }
    for (DmTlsConnection *connection in connections.allValues) if (connection.context == c) { pthread_mutex_unlock(&registry); return DM_SSL_FAIL; }
    [contexts removeObjectForKey:key(object)]; pthread_mutex_unlock(&registry); return 0;
} }
uint32_t dm_ssl_context_id(void *object, uint64_t *out) { @autoreleasepool {
    if (!out || !object) return DM_SSL_BAD_POINTER;
    // The SDK getter also succeeds before Create and after Destroy, with ID 0.
    // This query must not allocate a context or imply a usable TLS session.
    DmTlsContext *c = get_context(object); *out = c ? c.identifier : 0; return 0;
} }
static NSArray *parse_certificates(const void *bytes, unsigned size, int format) {
    if (!bytes || !size || size > 4 * 1024 * 1024 || (format != 1 && format != 2)) return nil;
    NSMutableArray *certificates = [NSMutableArray new];
    if (format == 2) {
        CFDataRef data = CFDataCreate(kCFAllocatorDefault, bytes, size); SecCertificateRef certificate = SecCertificateCreateWithData(kCFAllocatorDefault, data); CFRelease(data);
        if (!certificate) return nil; [certificates addObject:CFBridgingRelease(certificate)];
    } else {
        NSString *text = [[NSString alloc] initWithBytes:bytes length:size encoding:NSASCIIStringEncoding]; if (!text) return nil;
        NSRange remainder = NSMakeRange(0, text.length);
        while (remainder.length) {
            NSRange start = [text rangeOfString:@"-----BEGIN CERTIFICATE-----" options:0 range:remainder]; if (start.location == NSNotFound) break;
            NSUInteger p = NSMaxRange(start); NSRange end = [text rangeOfString:@"-----END CERTIFICATE-----" options:0 range:NSMakeRange(p, text.length - p)]; if (end.location == NSNotFound) return nil;
            NSData *data = [[NSData alloc] initWithBase64EncodedString:[text substringWithRange:NSMakeRange(p, end.location - p)] options:NSDataBase64DecodingIgnoreUnknownCharacters];
            SecCertificateRef certificate = data ? SecCertificateCreateWithData(kCFAllocatorDefault, (__bridge CFDataRef)data) : NULL;
            if (!certificate) return nil; [certificates addObject:CFBridgingRelease(certificate)];
            remainder = NSMakeRange(NSMaxRange(end), text.length - NSMaxRange(end));
        }
    }
    return certificates.count ? certificates : nil;
}
uint32_t dm_ssl_import_server(void *object, uint64_t *id, const void *bytes, unsigned size, int format) { @autoreleasepool {
    if (!object || !id || !bytes) return DM_SSL_BAD_POINTER; *id = 0; DmTlsContext *c = get_context(object); if (!c) return DM_SSL_FAIL;
    NSArray *certificates = parse_certificates(bytes, size, format); if (!certificates) return DM_SSL_FAIL;
    pthread_mutex_lock(&registry); uint64_t identifier = ++nextIdentifier; pthread_mutex_unlock(&registry);
    [c.lock lock]; if (c.anchors.count >= 71) { [c.lock unlock]; return DM_SSL_FAIL; } c.anchors[@(identifier)] = certificates; [c.lock unlock]; if (id) *id = identifier; return 0;
} }
uint32_t dm_ssl_remove_pki(void *object, uint64_t identifier) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER; DmTlsContext *c = get_context(object); if (!c) return DM_SSL_FAIL;
    [c.lock lock]; BOOL found = c.anchors[@(identifier)] != nil; [c.anchors removeObjectForKey:@(identifier)]; [c.lock unlock]; return found ? 0 : DM_SSL_FAIL;
} }
uint32_t dm_ssl_connection_create(void *object, void *context) { @autoreleasepool {
    if (!object || !context) return DM_SSL_BAD_POINTER; if (!enabled()) return DM_SSL_FAIL;
    DmTlsContext *parent = get_context(context); if (!parent) return DM_SSL_FAIL;
    DmTlsConnection *c = [DmTlsConnection new]; if (!c) return DM_SSL_FAIL; c.context = parent; c.lock = [NSLock new]; c.lookahead = [NSMutableData new]; c.guestDescriptor = -1;
    c.ioMode = 1; c.verifyOptions = 3; c.timeout = 300000; atomic_init(&c->closed, false); atomic_init(&c->descriptor, -1);
    pthread_mutex_lock(&registry);
    if (contexts[key(context)] != parent || connections[key(object)] || connections.count >= 512) { pthread_mutex_unlock(&registry); return DM_SSL_FAIL; }
    unsigned count = 0; for (DmTlsConnection *other in connections.allValues) if (other.context == parent) count++;
    if (count >= 8) { pthread_mutex_unlock(&registry); return DM_SSL_FAIL; }
    c.identifier = ++nextIdentifier; connections[key(object)] = c; pthread_mutex_unlock(&registry); return 0;
} }
uint32_t dm_ssl_connection_destroy(void *object) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER; pthread_once(&once, initialize_registry); pthread_mutex_lock(&registry);
    DmTlsConnection *c = connections[key(object)]; if (c) { atomic_store(&c->closed, true); [connections removeObjectForKey:key(object)]; } pthread_mutex_unlock(&registry);
    if (!c) return DM_SSL_FAIL;
    if (atomic_load(&c->descriptor) >= 0 && !c.doNotClose && c.guestDescriptor >= 0) dm_net_close_generation(c.guestDescriptor, c.socketGeneration);
    return 0; // A running operation retains c and its owned dup until it observes closed at its next readiness boundary.
} }
uint32_t dm_ssl_connection_id(void *object, uint64_t *out, bool context) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER;
    DmTlsConnection *c = get_connection(object);
    *out = c ? (context ? c.context.identifier : c.identifier) : 0; return 0;
} }
uint32_t dm_ssl_set_socket(void *object, int guest) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL;
    [c.lock lock]; if (atomic_load(&c->closed) || atomic_load(&c->descriptor) >= 0) { [c.lock unlock]; return error(c, DM_SSL_FAIL); }
    uint64_t generation; int fd = dm_net_dup_native(guest, &generation);
    struct sockaddr_storage address; socklen_t size = sizeof address; int type = 0; socklen_t type_size = sizeof type;
    if (fd < 0 || getsockopt(fd, SOL_SOCKET, SO_TYPE, &type, &type_size) || type != SOCK_STREAM || getpeername(fd, (struct sockaddr *)&address, &size)) { if (fd >= 0) close(fd); [c.lock unlock]; return error(c, DM_SSL_BAD_SOCKET); }
    c.guestDescriptor = guest; c.socketGeneration = generation; atomic_store(&c->descriptor, fd);
    if (atomic_load(&c->closed)) { if (!c.doNotClose) dm_net_close_generation(guest, generation); [c.lock unlock]; return error(c, DM_SSL_BAD_SOCKET); } [c.lock unlock]; return 0;
} }
uint32_t dm_ssl_get_socket(void *object, int *out) { @autoreleasepool { if (!object || !out) return DM_SSL_BAD_POINTER; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL; if (atomic_load(&c->descriptor) < 0) return error(c, DM_SSL_NO_SOCKET); *out = c.guestDescriptor; return 0; } }
uint32_t dm_ssl_set_hostname(void *object, const char *name, unsigned size) { @autoreleasepool {
    if (!object || !name) return DM_SSL_BAD_POINTER; if (!size || size > 255) return DM_SSL_FAIL;
    if (!name[size - 1]) size--; if (!size || memchr(name, 0, size)) return DM_SSL_FAIL;
    NSString *host = [[NSString alloc] initWithBytes:name length:size encoding:NSASCIIStringEncoding]; if (!host) return DM_SSL_FAIL;
    DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL;
    [c.lock lock]; if (c.handshaking) { [c.lock unlock]; return error(c, DM_SSL_FAIL); }
    c.hostname = host; [c.lock unlock]; return 0;
} }
uint32_t dm_ssl_get_hostname(void *object, char *out, unsigned *size, unsigned capacity) { @autoreleasepool {
    if (!object || !out || !size) return DM_SSL_BAD_POINTER; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL;
    [c.lock lock]; const char *name = c.hostname.UTF8String ?: ""; size_t length = strlen(name); *size = (unsigned)length;
    if (capacity <= length) { [c.lock unlock]; return DM_SSL_FAIL; } memcpy(out, name, length + 1); [c.lock unlock]; return 0;
} }
uint32_t dm_ssl_set_value(void *object, int property, unsigned value) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL;
    [c.lock lock]; uint32_t result = 0;
    if (property == DM_SSL_IO_MODE && (value == 1 || value == 2)) c.ioMode = value;
    else if (property == DM_SSL_VERIFY_OPTIONS && !c.handshaking && (value & 3) == 3 && !(value & ~7u)) c.verifyOptions = value;
    else if (property == DM_SSL_SESSION_CACHE && !c.handshaking && value <= 2) c.sessionCache = value;
    else if (property == DM_SSL_IO_TIMEOUT && value) c.timeout = value;
    else result = error(c, DM_SSL_FAIL);
    [c.lock unlock]; return result;
} }
uint32_t dm_ssl_get_value(void *object, int property, unsigned *out) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL;
    [c.lock lock]; uint32_t result = 0;
    switch (property) { case DM_SSL_IO_MODE: *out = c.ioMode; break; case DM_SSL_VERIFY_OPTIONS: *out = c.verifyOptions; break; case DM_SSL_SESSION_CACHE: *out = c.sessionCache; break; case DM_SSL_IO_TIMEOUT: *out = c.timeout; break; default: result = DM_SSL_FAIL; }
    [c.lock unlock]; return result;
} }
uint32_t dm_ssl_set_option(void *object, int option, unsigned value) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL; value &= 1;
    [c.lock lock]; uint32_t result = 0;
    if (option == 0 && atomic_load(&c->descriptor) < 0) c.doNotClose = value;
    else if (option == 1) c.certificateChain = value;
    else if (option == 2 && !value) { /* Verification stays enabled. */ }
    else if (option == 3 && !c.handshaking) c.enableAlpn = value;
    else result = DM_SSL_FAIL;
    [c.lock unlock]; return result;
} }
uint32_t dm_ssl_get_option(void *object, void *out, int option) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL;
    [c.lock lock]; uint8_t value;
    switch (option) { case 0: value = c.doNotClose; break; case 1: value = c.certificateChain; break; case 2: value = 0; break; case 3: value = c.enableAlpn; break; default: [c.lock unlock]; return DM_SSL_FAIL; }
    memcpy(out, &value, 1); [c.lock unlock]; return 0;
} }

static uint32_t prepare(DmTlsConnection *c) {
    if (atomic_load(&c->closed)) return error(c, DM_SSL_BAD_SOCKET);
    if (c.rejected) return error(c, DM_SSL_FAIL);
    if (atomic_load(&c->descriptor) < 0) return error(c, DM_SSL_NO_SOCKET);
    if (!c.hostname.length) return error(c, DM_SSL_FAIL);
    if (c->tls) return 0;
    c->tls = SSLCreateContext(kCFAllocatorDefault, kSSLClientSide, kSSLStreamType); if (!c->tls) return error(c, DM_SSL_FAIL);
    SSLProtocol min = kTLSProtocol1, max = kTLSProtocol12; unsigned v = c.context.version & 0xff;
    if (!(v & 1)) { min = v & 8 ? kTLSProtocol1 : v & 16 ? kTLSProtocol11 : kTLSProtocol12; max = v & (32 | 64) ? kTLSProtocol12 : v & 16 ? kTLSProtocol11 : kTLSProtocol1; }
    OSStatus s = SSLSetProtocolVersionMin(c->tls, min); if (!s) s = SSLSetProtocolVersionMax(c->tls, max);
    if (!s) s = SSLSetIOFuncs(c->tls, transport_read, transport_write);
    if (!s) s = SSLSetConnection(c->tls, (__bridge SSLConnectionRef)c);
    if (!s) s = SSLSetPeerDomainName(c->tls, c.hostname.UTF8String, strlen(c.hostname.UTF8String));
    if (!s) s = SSLSetSessionOption(c->tls, kSSLSessionOptionBreakOnServerAuth, true);
    if (!s) s = SSLSetSessionOption(c->tls, kSSLSessionOptionEnableSessionTickets, c.sessionCache == 2);
    NSString *peerID = [NSString stringWithFormat:@"nxnative:%llu:%@:%llu", c.context.identifier, c.hostname, c.sessionCache ? 0ull : c.identifier];
    if (!s) s = SSLSetPeerID(c->tls, peerID.UTF8String, strlen(peerID.UTF8String));
    if (!s && c.enableAlpn && c.alpn.count) s = SSLSetALPNProtocols(c->tls, (__bridge CFArrayRef)c.alpn);
    c.handshaking = YES; uint32_t result = status_result(c, s); return result;
}
static BOOL verify_peer(DmTlsConnection *c) {
    SecTrustRef trust = NULL; if (SSLCopyPeerTrust(c->tls, &trust) || !trust) return NO;
    SecPolicyRef policy = SecPolicyCreateSSL(true, (__bridge CFStringRef)c.hostname);
    OSStatus status = policy ? SecTrustSetPolicies(trust, policy) : errSecParam; if (policy) CFRelease(policy);
    if (!status) status = SecTrustSetNetworkFetchAllowed(trust, false); // Nonblocking TLS must not start hidden AIA/OCSP network work.
    // The certificates the guest imported into this context are anchors beside the system's own (AnchorCertificatesOnly false), for this context's connections only
    NSMutableArray *anchors = [NSMutableArray new]; [c.context.lock lock]; for (NSArray *list in c.context.anchors.allValues) [anchors addObjectsFromArray:list]; [c.context.lock unlock];
    if (!status && anchors.count) { status = SecTrustSetAnchorCertificates(trust, (__bridge CFArrayRef)anchors); if (!status) status = SecTrustSetAnchorCertificatesOnly(trust, false); }
    CFErrorRef failure = NULL; dm_thread_native_wait(1); BOOL valid = !status && SecTrustEvaluateWithError(trust, &failure); dm_thread_native_wait(0);
    if (failure) CFRelease(failure); CFRelease(trust); return valid;
}
static uint32_t handshake_locked(DmTlsConnection *c) {
    if (c.established) return 0;
    uint32_t result = prepare(c); if (result) return result;
    uint64_t deadline = clock_ms() + c.timeout;
    for (;;) {
        if (atomic_load(&c->closed)) return error(c, DM_SSL_BAD_SOCKET);
        c->wanted = POLLIN; OSStatus status = SSLHandshake(c->tls);
        if (status == errSSLServerAuthCompleted) {
            BOOL valid = verify_peer(c);
            if (!valid) { c.rejected = YES; c.verifyError = DM_SSL_FAIL; SSLSetError(c->tls, errSSLXCertChainInvalid); return error(c, DM_SSL_FAIL); }
            c.verified = YES;
            continue;
        }
        if (!status) {
            if (!c.verified) {
                BOOL valid = verify_peer(c);
                if (!valid) { c.rejected = YES; c.verifyError = DM_SSL_FAIL; SSLSetError(c->tls, errSSLXCertChainInvalid); return error(c, DM_SSL_FAIL); }
            }
            c.verified = YES; c.established = YES; return error(c, 0);
        }
        if (status != errSSLWouldBlock || c.ioMode == 2) { uint32_t r = status_result(c, status); return r; }
        result = wait_socket(c, c->wanted, deadline); if (result) return result;
    }
}
uint32_t dm_ssl_handshake(void *object) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL;
    [c.lock lock]; uint32_t result = handshake_locked(c); [c.lock unlock]; return result;
} }
static NSArray<NSData *> *peer_certificates(DmTlsConnection *c) {
    SecTrustRef trust = NULL; if (!c->tls || SSLCopyPeerTrust(c->tls, &trust) || !trust) return nil;
    NSMutableArray *out = [NSMutableArray new]; CFIndex count = SecTrustGetCertificateCount(trust);
    if (!c.certificateChain && count > 1) count = 1;
    for (CFIndex i = 0; i < count; i++) { SecCertificateRef certificate = SecTrustGetCertificateAtIndex(trust, i); CFDataRef data = certificate ? SecCertificateCopyData(certificate) : NULL; if (data) [out addObject:CFBridgingRelease(data)]; }
    CFRelease(trust); return out;
}
static uint32_t copy_certificates(DmTlsConnection *c, unsigned *size, unsigned *count, void *buffer, unsigned capacity) {
    NSArray<NSData *> *certificates = peer_certificates(c); if (!certificates.count) return DM_SSL_FAIL;
    size_t needed = c.certificateChain ? 16 + 8 * certificates.count : 0; for (NSData *data in certificates) needed += data.length;
    if (needed > UINT32_MAX) return DM_SSL_FAIL; *size = (unsigned)needed; *count = (unsigned)certificates.count;
    if (!buffer || capacity < needed) return DM_SSL_FAIL;
    if (!c.certificateChain) memcpy(buffer, certificates[0].bytes, needed);
    else {
        uint64_t magic = 0x4e4d684374726543ull; uint32_t total = *count; memset(buffer, 0, 16); memcpy(buffer, &magic, 8); memcpy((char *)buffer + 8, &total, 4);
        size_t offset = 16 + 8 * certificates.count;
        for (NSUInteger i = 0; i < certificates.count; i++) { NSData *data = certificates[i]; uint32_t entry[2] = {(uint32_t)data.length, (uint32_t)offset}; memcpy((char *)buffer + 16 + i * 8, entry, 8); memcpy((char *)buffer + offset, data.bytes, data.length); offset += data.length; }
    }
    return 0;
}
uint32_t dm_ssl_handshake_certs(void *object, unsigned *size, unsigned *count, void *buffer, unsigned capacity, bool registered_buffer) { @autoreleasepool {
    if (!object) return DM_SSL_BAD_POINTER;
    unsigned ignored_size = 0, ignored_count = 0;
    if (!size) size = &ignored_size;
    if (!count) count = &ignored_count;
    *size = *count = 0;
    DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL;
    [c.lock lock]; uint32_t result = handshake_locked(c);
    void *output = registered_buffer ? c.certificateBuffer : buffer;
    unsigned available = registered_buffer ? c.certificateCapacity : capacity;
    // The SDK overload delegates to ordinary DoHandshake when either the
    // certificate buffer or its capacity is zero. Export is optional; peer
    // verification in handshake_locked remains mandatory in both branches.
    if (!result && output && available) result = copy_certificates(c, size, count, output, available);
    [c.lock unlock]; return error(c, result);
} }
uint32_t dm_ssl_set_cert_buffer(void *object, void *buffer, unsigned capacity) { @autoreleasepool {
    if (!object || (!buffer && capacity)) return DM_SSL_BAD_POINTER; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL;
    [c.lock lock]; c.certificateBuffer = buffer; c.certificateCapacity = capacity; [c.lock unlock]; return 0;
} }
uint32_t dm_ssl_needed_cert_size(void *object, unsigned *out) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER; *out = 0; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL;
    unsigned count = 0; [c.lock lock]; copy_certificates(c, out, &count, NULL, 0); [c.lock unlock]; return *out ? 0 : DM_SSL_FAIL;
} }
uint32_t dm_ssl_cipher_info(void *object, void *out) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL;
    [c.lock lock]; SSLCipherSuite cipher = 0; SSLProtocol version = kSSLProtocolUnknown;
    OSStatus status = !c.established ? errSSLBadConfiguration : SSLGetNegotiatedCipher(c->tls, &cipher); if (!status) status = SSLGetNegotiatedProtocolVersion(c->tls, &version);
    if (!status) { struct { char cipher[64], protocol[8]; } info = {0}; snprintf(info.cipher, sizeof info.cipher, "0x%04x", cipher); snprintf(info.protocol, sizeof info.protocol, "%s", version == kTLSProtocol12 ? "TLSv1.2" : version == kTLSProtocol11 ? "TLSv1.1" : "TLSv1.0"); memcpy(out, &info, sizeof info); }
    [c.lock unlock]; return status_result(c, status);
} }
uint32_t dm_ssl_read(void *object, void *buffer, int *out, unsigned capacity, bool peek) { @autoreleasepool {
    if (!object || !out || (!buffer && capacity)) return DM_SSL_BAD_POINTER; *out = 0; if (capacity > INT_MAX) return DM_SSL_FAIL;
    DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL; [c.lock lock];
    uint32_t result = !c.established ? DM_SSL_FAIL : 0;
    if (!result && c.lookahead.length) {
        NSUInteger n = MIN(c.lookahead.length, capacity); if (n) memcpy(buffer, c.lookahead.bytes, n); *out = (int)n;
        if (!peek && n) [c.lookahead replaceBytesInRange:NSMakeRange(0, n) withBytes:NULL length:0];
    } else if (!result && capacity) {
        unsigned request = peek ? MIN(capacity, 16384u) : capacity; // A peek may return one record; never allocate the caller's arbitrarily large capacity.
        NSMutableData *temporary = peek ? [NSMutableData dataWithLength:request] : nil; void *destination = peek ? temporary.mutableBytes : buffer;
        if (peek && !temporary) { [c.lock unlock]; return error(c, DM_SSL_FAIL); }
        uint64_t deadline = clock_ms() + c.timeout;
        for (;;) {
            if (atomic_load(&c->closed)) { result = DM_SSL_BAD_SOCKET; break; }
            c->wanted = POLLIN; size_t n = 0; OSStatus status = SSLRead(c->tls, destination, request, &n);
            if (n || !status || status == errSSLClosedGraceful) { *out = (int)n; if (peek && n) { [c.lookahead appendBytes:destination length:n]; memcpy(buffer, destination, n); } break; }
            if (status != errSSLWouldBlock || c.ioMode == 2) { result = status_result(c, status); break; }
            result = wait_socket(c, c->wanted, deadline); if (result) break;
        }
    }
    error(c, result); [c.lock unlock]; return result;
} }
uint32_t dm_ssl_write(void *object, const void *buffer, int *out, unsigned size) { @autoreleasepool {
    if (!object || !out || (!buffer && size)) return DM_SSL_BAD_POINTER; *out = 0; if (size > INT_MAX) return DM_SSL_FAIL;
    DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL; [c.lock lock];
    uint32_t result = !c.established ? DM_SSL_FAIL : 0; uint64_t deadline = clock_ms() + c.timeout;
    NSData *pending = c.pendingWrite; NSUInteger pendingSize = pending.length;
    if (!result && pendingSize && (size < pendingSize || !buffer || memcmp(buffer, pending.bytes, pendingSize))) result = DM_SSL_FAIL;
    while (!result && size) {
        if (atomic_load(&c->closed)) { result = DM_SSL_BAD_SOCKET; break; }
        // SSLWrite's processed count can describe its encrypted cache rather than the
        // native socket. Flush that cache with no new data before acknowledging this
        // bounded record; retrying the plaintext would duplicate it on a blocking path.
        bool flushing = c.pendingWrite != nil; unsigned request = flushing ? (unsigned)c.pendingWrite.length : MIN(size, 16384u);
        c->wanted = POLLOUT; size_t n = 0; OSStatus status = SSLWrite(c->tls, flushing ? NULL : buffer, flushing ? 0 : request, &n);
        if (!status) { *out = flushing ? (int)request : (int)n; c.pendingWrite = nil; break; }
        if (status != errSSLWouldBlock) { result = status_result(c, status); break; }
        if (!flushing) { c.pendingWrite = [NSData dataWithBytes:buffer length:request]; if (!c.pendingWrite) { result = DM_SSL_FAIL; break; } }
        if (c.ioMode == 2) { result = DM_SSL_WOULD_BLOCK; break; }
        result = wait_socket(c, c->wanted, deadline);
    }
    error(c, result); [c.lock unlock]; return result;
} }
uint32_t dm_ssl_pending(void *object, int *out) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER; *out = 0; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL;
    [c.lock lock]; size_t pending = 0; OSStatus status = c->tls ? SSLGetBufferedReadSize(c->tls, &pending) : noErr;
    if (!status) *out = (int)MIN((size_t)INT_MAX, pending + c.lookahead.length); [c.lock unlock]; return status_result(c, status);
} }
uint32_t dm_ssl_poll(void *object, unsigned *out, const unsigned *events, unsigned timeout_ms) { @autoreleasepool {
    if (!object || !out || !events) return DM_SSL_BAD_POINTER; *out = 0; unsigned requested = *events;
    if (requested & ~7u) return DM_SSL_FAIL; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL; [c.lock lock];
    if (atomic_load(&c->descriptor) < 0) { [c.lock unlock]; return error(c, DM_SSL_NO_SOCKET); }
    size_t pending = 0; if (c->tls) SSLGetBufferedReadSize(c->tls, &pending);
    if ((requested & 1) && (pending || c.lookahead.length)) *out |= 1;
    uint64_t deadline = clock_ms() + timeout_ms; uint32_t result = 0;
    for (;;) {
        if (atomic_load(&c->closed)) { result = DM_SSL_BAD_SOCKET; break; }
        uint64_t now = clock_ms(), remaining = deadline > now ? deadline - now : 0; int ms = *out ? 0 : (int)MIN(remaining, 100);
        struct pollfd p = {.fd = atomic_load(&c->descriptor), .events = ((requested & 1) ? POLLIN : 0) | ((requested & 2) ? POLLOUT : 0) | ((requested & 4) ? POLLPRI : 0)};
        dm_thread_native_wait(1); int n = poll(&p, 1, ms), e = errno; dm_thread_native_wait(0);
        if (n < 0 && e == EINTR) continue; if (n < 0) { result = DM_SSL_BAD_SOCKET; break; }
        if ((requested & 1) && (p.revents & (POLLIN | POLLHUP))) *out |= 1;
        if ((requested & 2) && (p.revents & POLLOUT)) *out |= 2;
        if (p.revents & (POLLERR | POLLNVAL | POLLPRI)) *out |= 4;
        if (*out || clock_ms() >= deadline) break;
    }
    [c.lock unlock]; return error(c, result);
} }
uint32_t dm_ssl_last_error(void *object, uint32_t *out, bool verify) { @autoreleasepool {
    if (!object || !out) return DM_SSL_BAD_POINTER; DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL;
    [c.lock lock]; *out = verify ? c.verifyError : c.lastError; if (verify) c.verifyError = 0; [c.lock unlock]; return 0;
} }
uint32_t dm_ssl_set_alpn(void *object, const uint8_t *data, unsigned size) { @autoreleasepool {
    if (!object || !data) return DM_SSL_BAD_POINTER; if (size < 2 || size > 4096) return DM_SSL_FAIL;
    DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL; NSMutableArray *protocols = [NSMutableArray new];
    for (unsigned pos = 0; pos < size;) { unsigned n = data[pos++]; if (!n || n > size - pos) return DM_SSL_FAIL; NSString *p = [[NSString alloc] initWithBytes:data + pos length:n encoding:NSASCIIStringEncoding]; if (!p) return DM_SSL_FAIL; [protocols addObject:p]; pos += n; }
    [c.lock lock]; if (c.handshaking || atomic_load(&c->descriptor) < 0) { [c.lock unlock]; return DM_SSL_FAIL; } c.alpn = protocols; [c.lock unlock]; return 0;
} }
uint32_t dm_ssl_get_alpn(void *object, unsigned *state, uint8_t *buffer, unsigned *size, unsigned capacity) { @autoreleasepool {
    if (!object || !state || !size || (!buffer && capacity)) return DM_SSL_BAD_POINTER; *state = *size = 0;
    DmTlsConnection *c = get_connection(object); if (!c) return DM_SSL_FAIL; [c.lock lock];
    CFArrayRef protocols = NULL; OSStatus status = c->tls ? SSLCopyALPNProtocols(c->tls, &protocols) : noErr;
    if (!status && protocols && CFArrayGetCount(protocols)) {
        NSString *selected = (__bridge NSString *)CFArrayGetValueAtIndex(protocols, 0); NSData *data = [selected dataUsingEncoding:NSASCIIStringEncoding]; *size = (unsigned)data.length; *state = 1;
        NSUInteger length = data.length;
        if (capacity < length || (length && !buffer)) status = errSecParam; else if (length) memcpy(buffer, data.bytes, length);
    }
    if (protocols) CFRelease(protocols); [c.lock unlock]; return status_result(c, status);
} }
uint32_t dm_ssl_cert_detail(void *out, const void *buffer, unsigned index) {
    if (!out || !buffer) return DM_SSL_BAD_POINTER;
    uint64_t magic; uint32_t count; memcpy(&magic, buffer, 8); memcpy(&count, (const char *)buffer + 8, 4);
    if (magic != 0x4e4d684374726543ull || index >= count || count > 64) return DM_SSL_FAIL;
    uint32_t entry[2]; memcpy(entry, (const char *)buffer + 16 + index * 8, 8);
    if (entry[1] < 16 + count * 8 || entry[1] > UINT32_MAX - entry[0]) return DM_SSL_FAIL;
    struct { uint32_t size, pad; const void *data; } detail = {entry[0], 0, (const char *)buffer + entry[1]}; memcpy(out, &detail, sizeof detail); return 0;
}
#pragma clang diagnostic pop
