// Opt-in NDJSON session lifecycle events (DM_EVENTS; docs/frontends.md).
// One JSON object per line appended to the file named by DM_EVENTS:
//   start: {"schema":1,"ev":"start","t":<unix s>,"pid":<pid>,"title_id":...,"version":...,"commit":...,"chain":...}
//   frame: {"schema":1,"ev":"frame","t":<unix s>,"pid":<pid>}: the first frame on screen
//   commit: {"schema":1,"ev":"commit","t":<unix s>,"pid":<pid>,"user":<1..8>,"n":<commit count>}: a save commit
//   end:   {"schema":1,"ev":"end","t":<unix s>,"pid":<pid>,"outcome":"quit"|"crash"|"gpu_lost"|"boot_failed",...}
// Async-signal-safety: init pre-opens the descriptor and pre-formats the escaped metadata suffix once;
// start and all end paths format into a fixed stack buffer using integer arithmetic and emit via write(2).
#include "session_events.h"
#include "session_end.h"
#include <CoreFoundation/CoreFoundation.h>
#include <dlfcn.h>
#include <errno.h>
#include <fcntl.h>
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static pthread_mutex_t g_init_mu = PTHREAD_MUTEX_INITIALIZER;
static _Atomic int g_inited;
static _Atomic int g_fd = -1;
static _Atomic int g_started;
static _Atomic int g_ended;
static pid_t g_pid;
// Worst-case escaped metadata: 4 fields x (16 bytes key/syntax + 63*6 bytes escaped) = 1576 < 2048.
static char g_meta[2048];
static size_t g_meta_len;

typedef struct { char *p; size_t n, cap; } sbuf;

static void sb_bytes(sbuf *b, const char *s, size_t len) {
    if (b->n >= b->cap) return;
    size_t room = b->cap - b->n;
    if (len > room) len = room;
    memcpy(b->p + b->n, s, len);
    b->n += len;
}
static void sb_str(sbuf *b, const char *s) { sb_bytes(b, s, strlen(s)); }
static void sb_ch(sbuf *b, char c) { if (b->n < b->cap) b->p[b->n++] = c; }
static void sb_u64(sbuf *b, uint64_t v) {
    char tmp[24]; size_t k = 0;
    do { tmp[k++] = (char)('0' + (v % 10)); v /= 10; } while (v);
    while (k--) sb_ch(b, tmp[k]);
}
static void sb_i64(sbuf *b, int64_t v) {
    if (v < 0) { sb_ch(b, '-'); sb_u64(b, (uint64_t)(-(v + 1)) + 1u); }
    else sb_u64(b, (uint64_t)v);
}
static void sb_u64_pad3(sbuf *b, uint64_t v) {
    char d[3] = { (char)('0' + (v / 100) % 10), (char)('0' + (v / 10) % 10), (char)('0' + v % 10) };
    sb_bytes(b, d, 3);
}
static void sb_json_str(sbuf *b, const char *s) {
    if (!s || !*s) { sb_str(b, "null"); return; }
    static const char hex[] = "0123456789abcdef";
    sb_ch(b, '"');
    for (const unsigned char *p = (const unsigned char *)s; *p; p++) {
        unsigned char c = *p;
        if (c == '"' || c == '\\') { sb_ch(b, '\\'); sb_ch(b, (char)c); }
        else if (c == '\b') sb_str(b, "\\b");
        else if (c == '\f') sb_str(b, "\\f");
        else if (c == '\n') sb_str(b, "\\n");
        else if (c == '\r') sb_str(b, "\\r");
        else if (c == '\t') sb_str(b, "\\t");
        else if (c < 0x20) { char u[6] = { '\\', 'u', '0', '0', hex[c >> 4], hex[c & 0xf] }; sb_bytes(b, u, 6); }
        else sb_ch(b, (char)c);
    }
    sb_ch(b, '"');
}
static void sb_json_field(sbuf *b, const char *key, const char *val) {
    sb_str(b, ",\""); sb_str(b, key); sb_str(b, "\":");
    sb_json_str(b, val);
}

// The bundle that holds the host: the app's own, or a game framework (DmGame.framework) an app loaded, whose Info.plist names the game and the build
static CFBundleRef g_host_bundle;
static void host_bundle_find(void) {
    Dl_info i; char dir[PATH_MAX];
    if (dladdr((const void *)dm_host_bundle, &i) && i.dli_fname && snprintf(dir, sizeof dir, "%s", i.dli_fname) < (int)sizeof dir) {
        char *slash = strrchr(dir, '/'); size_t n = slash ? (size_t)(slash - dir) : 0;
        if (slash && n >= 10 && !strncmp(slash - 10, ".framework", 10)) {
            *slash = 0;
            CFURLRef u = CFURLCreateFromFileSystemRepresentation(NULL, (const UInt8 *)dir, (CFIndex)strlen(dir), true);
            if (u) { g_host_bundle = CFBundleCreate(NULL, u); CFRelease(u); }
        }
    }
    if (!g_host_bundle) g_host_bundle = CFBundleGetMainBundle();
}
CFBundleRef dm_host_bundle(void) {
    static pthread_once_t once = PTHREAD_ONCE_INIT;
    pthread_once(&once, host_bundle_find);
    return g_host_bundle;
}

static int info_str(CFBundleRef bundle, CFStringRef key, char *out, size_t cap) {
    if (!bundle || !cap) return 0;
    CFTypeRef v = CFBundleGetValueForInfoDictionaryKey(bundle, key);
    if (!v || CFGetTypeID(v) != CFStringGetTypeID()) return 0;
    if (!CFStringGetCString((CFStringRef)v, out, (CFIndex)cap, kCFStringEncodingUTF8) || !out[0]) return 0;
    return 1;
}

static void write_all(int fd, const char *buf, size_t len) {
    size_t off = 0;
    while (off < len) {
        ssize_t n = write(fd, buf + off, len - off);
        if (n > 0) off += (size_t)n;
        else if (n < 0 && errno == EINTR) continue;
        else break;
    }
}

static void sb_head(sbuf *b, const char *ev) {
    struct timespec ts;
    if (clock_gettime(CLOCK_REALTIME, &ts)) { ts.tv_sec = 0; ts.tv_nsec = 0; }
    if (ts.tv_sec < 0) { ts.tv_sec = 0; ts.tv_nsec = 0; }
    sb_str(b, "{\"schema\":1,\"ev\":\""); sb_str(b, ev);
    sb_str(b, "\",\"t\":"); sb_u64(b, (uint64_t)ts.tv_sec);
    sb_ch(b, '.'); sb_u64_pad3(b, (uint64_t)(ts.tv_nsec / 1000000));
    sb_str(b, ",\"pid\":"); sb_i64(b, (int64_t)g_pid);
}

static void emit_end(const char *outcome, int has_sig, int sig, int has_exit, int exit_code, int with_meta) {
    int fd = atomic_load_explicit(&g_fd, memory_order_acquire);
    if (fd < 0) return;
    if (atomic_exchange_explicit(&g_ended, 1, memory_order_acq_rel)) return;
    char buf[2560];
    sbuf b = { buf, 0, sizeof buf - 2 };   // reserve room for }\n
    sb_head(&b, "end");
    sb_str(&b, ",\"outcome\":\""); sb_str(&b, outcome); sb_ch(&b, '"');
    if (has_sig) { sb_str(&b, ",\"sig\":"); sb_i64(&b, sig); }
    if (has_exit) { sb_str(&b, ",\"exit_code\":"); sb_i64(&b, exit_code); }
    if (with_meta && g_meta_len) sb_bytes(&b, g_meta, g_meta_len);
    buf[b.n++] = '}';
    buf[b.n++] = '\n';
    write_all(fd, buf, b.n);
}

__attribute__((weak)) int dm_dormant(void) { return 0; }   // hle_dormant.c; t_session_events links this file without it
__attribute__((weak)) void dm_end_on(int stage, const char *what, void (*fn)(void)) { (void)stage; (void)what; (void)fn; }
// atexit of an app that outlives the session: the end line is written already (dm_host_end), and the image does nothing more
static void events_atexit(void) { if (!dm_dormant()) dm_session_events_end_quit(); }
// The session's end (DM_END_STOP): the descriptor goes back; a later emit finds none
static void events_close(void) {
    int fd = atomic_exchange_explicit(&g_fd, -1, memory_order_acq_rel);
    if (fd >= 0) close(fd);
}

void dm_session_events_init(const char *base_dir, const char *fallback_title_id, int register_atexit) {
    if (atomic_load_explicit(&g_inited, memory_order_acquire)) return;
    pthread_mutex_lock(&g_init_mu);
    if (atomic_load_explicit(&g_inited, memory_order_relaxed)) { pthread_mutex_unlock(&g_init_mu); return; }
    const char *raw = getenv("DM_EVENTS");
    if (!raw || !*raw) {
        atomic_store_explicit(&g_inited, 1, memory_order_release);
        pthread_mutex_unlock(&g_init_mu);
        return;
    }
    char path[PATH_MAX];
    if (raw[0] != '/' && base_dir && *base_dir) {
        int n = snprintf(path, sizeof path, "%s/%s", base_dir, raw);
        if (n < 0 || (size_t)n >= sizeof path) {
            fprintf(stderr, "[RED] events: DM_EVENTS path too long\n");
            atomic_store_explicit(&g_inited, 1, memory_order_release);
            pthread_mutex_unlock(&g_init_mu);
            return;
        }
    } else {
        int n = snprintf(path, sizeof path, "%s", raw);
        if (n < 0 || (size_t)n >= sizeof path) {
            fprintf(stderr, "[RED] events: DM_EVENTS path too long\n");
            atomic_store_explicit(&g_inited, 1, memory_order_release);
            pthread_mutex_unlock(&g_init_mu);
            return;
        }
    }
    char title_id[64] = "", version[64] = "", commit[64] = "", chain[64] = "";
    CFBundleRef bundle = dm_host_bundle();
    if (!info_str(bundle, CFSTR("DMTitleID"), title_id, sizeof title_id) && fallback_title_id && *fallback_title_id)
        snprintf(title_id, sizeof title_id, "%s", fallback_title_id);
    info_str(bundle, CFSTR("CFBundleShortVersionString"), version, sizeof version);
    info_str(bundle, CFSTR("DMCommit"), commit, sizeof commit);
    info_str(bundle, CFSTR("DMChain"), chain, sizeof chain);
    sbuf m = { g_meta, 0, sizeof g_meta };
    sb_json_field(&m, "title_id", title_id);
    sb_json_field(&m, "version", version);
    sb_json_field(&m, "commit", commit);
    sb_json_field(&m, "chain", chain);
    g_meta_len = m.n;
    g_pid = getpid();
    int fd = open(path, O_WRONLY | O_CREAT | O_APPEND | O_CLOEXEC, 0644);
    if (fd < 0) {
        fprintf(stderr, "[RED] events: cannot open %s: %s\n", path, strerror(errno));
        atomic_store_explicit(&g_inited, 1, memory_order_release);
        pthread_mutex_unlock(&g_init_mu);
        return;
    }
    if (register_atexit) atexit(events_atexit);
    atomic_store_explicit(&g_fd, fd, memory_order_release);
    dm_end_on(DM_END_STOP, "the events file", events_close);
    atomic_store_explicit(&g_inited, 1, memory_order_release);
    pthread_mutex_unlock(&g_init_mu);
}

void dm_session_events_start(void) {
    int fd = atomic_load_explicit(&g_fd, memory_order_acquire);
    if (fd < 0 || atomic_load_explicit(&g_ended, memory_order_acquire)) return;
    if (atomic_exchange_explicit(&g_started, 1, memory_order_acq_rel)) return;
    char buf[2560];
    sbuf b = { buf, 0, sizeof buf - 2 };
    sb_head(&b, "start");
    if (g_meta_len) sb_bytes(&b, g_meta, g_meta_len);
    buf[b.n++] = '}';
    buf[b.n++] = '\n';
    write_all(fd, buf, b.n);
}

// The game's first frame on screen: the session is playable (docs/frontends.md, Session events). Once, after start, before any end
void dm_session_events_frame(void) {
    static _Atomic int framed;
    int fd = atomic_load_explicit(&g_fd, memory_order_acquire);
    if (fd < 0 || !atomic_load_explicit(&g_started, memory_order_acquire) || atomic_load_explicit(&g_ended, memory_order_acquire)) return;
    if (atomic_exchange_explicit(&framed, 1, memory_order_acq_rel)) return;
    char buf[256];
    sbuf b = { buf, 0, sizeof buf - 2 };
    sb_head(&b, "frame");
    buf[b.n++] = '}';
    buf[b.n++] = '\n';
    write_all(fd, buf, b.n);
}

// A save commit went through (hle_fs.c): user is the 0-based slot whose cloud archive holds it (the device save counts as user 0's), n the process's commit count
void dm_session_events_commit(int user, int n) {
    int fd = atomic_load_explicit(&g_fd, memory_order_acquire);
    if (fd < 0 || atomic_load_explicit(&g_ended, memory_order_acquire)) return;
    char buf[256];
    sbuf b = { buf, 0, sizeof buf - 2 };
    sb_head(&b, "commit");
    sb_str(&b, ",\"user\":"); sb_i64(&b, user + 1);
    sb_str(&b, ",\"n\":"); sb_i64(&b, n);
    buf[b.n++] = '}';
    buf[b.n++] = '\n';
    write_all(fd, buf, b.n);
}

// A commit's copy is in place (DM_SAVE_SNAPSHOTS, save_sync.c): user and n as in its commit line, hash its save's (ss_scan), name its folder in DM_SAVE_SNAPSHOTS
void dm_session_events_snapshot(int user, int n, const char *hash, const char *name) {
    int fd = atomic_load_explicit(&g_fd, memory_order_acquire);
    if (fd < 0 || atomic_load_explicit(&g_ended, memory_order_acquire)) return;
    char buf[384];
    sbuf b = { buf, 0, sizeof buf - 2 };
    sb_head(&b, "snapshot");
    sb_str(&b, ",\"user\":"); sb_i64(&b, user + 1);
    sb_str(&b, ",\"n\":"); sb_i64(&b, n);
    sb_str(&b, ",\"hash\":\""); sb_str(&b, hash); sb_str(&b, "\",\"dir\":\""); sb_str(&b, name); sb_str(&b, "\"");
    buf[b.n++] = '}';
    buf[b.n++] = '\n';
    write_all(fd, buf, b.n);
}

void dm_session_events_end_quit(void) {
    if (!atomic_load_explicit(&g_started, memory_order_acquire)) return;
    emit_end("quit", 0, 0, 0, 0, 0);
}

void dm_session_events_end_crash_sig(int sig) {
    int with_meta = !atomic_load_explicit(&g_started, memory_order_acquire);
    emit_end("crash", 1, sig, 0, 0, with_meta);
}

void dm_session_events_end_crash_exit(int exit_code) {
    int with_meta = !atomic_load_explicit(&g_started, memory_order_acquire);
    emit_end("crash", 0, 0, 1, exit_code, with_meta);
}

void dm_session_events_end_gpu_lost(void) {
    int with_meta = !atomic_load_explicit(&g_started, memory_order_acquire);
    emit_end("gpu_lost", 0, 0, 0, 0, with_meta);
}

void dm_session_events_end_boot_failed(void) {
    int with_meta = !atomic_load_explicit(&g_started, memory_order_acquire);
    emit_end("boot_failed", 0, 0, 0, 0, with_meta);
}
