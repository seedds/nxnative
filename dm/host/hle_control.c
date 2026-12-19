// Commands to a running game from the front end that started it, as lines of text: one entry (dm_control) that an app
// holding the engine in its own process calls, and the same lines over a Unix socket for a front end in another process
// (the Mac, where a game is a process of its own). docs/frontends.md, "Commands to a running game", is the contract.
// A request is one line of words separated by spaces; the answer is one or more lines, the first "ok …" or "err <why>".
//   hello              ok <DM_CONTROL_API> <the main module's build ID, 16 hex digits>
//   cheats reload      the cheat file is read again (a front end added or changed a cheat while the game runs)
//   amiibo scan <path> the amiibo dump at path goes on the virtual reader (hle_sdk16.c); the path is the rest of the line, spaces kept
//   scan … read … write … hold … release … holds    the value search (hle_memscan.c)
// DM_CONTROL=<path> (Mac): the host listens on a Unix stream socket at that path, made for this user only, from after the
// modules are loaded until the process ends (the file stays behind a process that ended without exit(): the front end
// that named it removes it). One connection is served at a time; each request line is answered by its
// lines and then an empty line. A path longer than a socket address holds (103 bytes) is refused with a [RED] line.
#include "dm.h"
#include <dispatch/dispatch.h>
#include <errno.h>
#include <string.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/un.h>
#include <unistd.h>
#include <TargetConditionals.h>

#define DM_CONTROL_API 1
#define WORDS_MAX 8

__attribute__((weak)) void dm_cheats_reload(void) {}   // hle_cheats.c; a test links this file without it

// The cheat list is rebuilt on the main thread only (hle_cheats.c: the Mac window's menu reads it there without a lock)
static void cheats_reload(void) {
    if (pthread_main_np()) dm_cheats_reload();
    else dispatch_async(dispatch_get_main_queue(), ^{ if (!dm_dormant()) dm_cheats_reload(); });
}

// The one request whose last word is a path, which may hold spaces: "ok", "err busy" (another amiibo is still active on the reader) or "err not-amiibo"
static int amiibo_scan(char *path, char *reply, size_t cap) {
    size_t n = strlen(path);
    while (n && (path[n - 1] == '\n' || path[n - 1] == '\r')) path[--n] = 0;
    if (!n) return snprintf(reply, cap, "err usage\n");
    int rc = dm_amiibo_scan(path);
    return snprintf(reply, cap, rc > 0 ? "ok\n" : rc < 0 ? "err busy\n" : "err not-amiibo\n");
}

// Answer one request line. Returns the answer's length, or -1 when cap is too small for it (reply then holds "err
// reply-too-small" when that fits). Any thread; a search of all memory takes as long as reading it does
int dm_control(const char *request, char *reply, size_t cap) {
    static const char scan_amiibo[] = "amiibo scan";
    if (!request || !reply || !cap) return -1;
    char line[512]; char *argv[WORDS_MAX]; int argc = 0;
    reply[0] = 0;
    if (strlen(request) >= sizeof line) return snprintf(reply, cap, "err usage\n");
    strcpy(line, request);
    char *after = line + sizeof scan_amiibo - 1;
    if (!strncmp(line, scan_amiibo, sizeof scan_amiibo - 1) && strchr(" \r\n", *after)) {
        int n = amiibo_scan(*after == ' ' ? after + 1 : after, reply, cap);
        return n > 0 && (size_t)n < cap ? n : -1;
    }
    for (char *s = strtok(line, " \r\n"); s; s = strtok(NULL, " \r\n")) {
        if (argc == WORDS_MAX) return snprintf(reply, cap, "err usage\n");
        argv[argc++] = s;
    }
    int n;
    if (!argc) n = snprintf(reply, cap, "err usage\n");
    else if (argc == 1 && !strcmp(argv[0], "hello")) {
        char build[17]; snprintf(build, sizeof build, "%s", dm_main_build());
        n = snprintf(reply, cap, "ok %d %s\n", DM_CONTROL_API, build[0] ? build : "-");
    } else if (argc == 2 && !strcmp(argv[0], "cheats") && !strcmp(argv[1], "reload")) {
        cheats_reload();
        n = snprintf(reply, cap, "ok\n");
    } else {
        int k = dm_memscan_command(argc, argv, reply, cap);
        if (k > 0) return (int)strlen(reply);
        if (k < 0) { snprintf(reply, cap, "err reply-too-small\n"); return -1; }
        n = snprintf(reply, cap, "err unknown\n");
    }
    return n > 0 && (size_t)n < cap ? n : -1;
}

#if !TARGET_OS_IPHONE
#define REPLY_MAX ((size_t)1 << 18)
static char g_path[sizeof ((struct sockaddr_un *)0)->sun_path];

static int send_all(int fd, const char *p, size_t n) {
    while (n) {
        ssize_t k = write(fd, p, n);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) return -1;
        p += k; n -= (size_t)k;
    }
    return 0;
}

// One front end at a time: its request lines are answered in order until it closes the connection
static void serve(int fd, char *reply) {
    char line[512]; size_t have = 0;
    for (;;) {
        ssize_t k = read(fd, line + have, sizeof line - 1 - have);
        if (k < 0 && errno == EINTR) continue;
        if (k <= 0) return;
        have += (size_t)k; line[have] = 0;
        char *nl;
        while ((nl = memchr(line, '\n', have))) {
            *nl = 0;
            dm_control(line, reply, REPLY_MAX);
            if (send_all(fd, reply, strlen(reply)) || send_all(fd, "\n", 1)) return;
            have -= (size_t)(nl + 1 - line);
            memmove(line, nl + 1, have);
        }
        if (have == sizeof line - 1) return;   // a line longer than any request: not a front end of ours
    }
}

static void *control_thread(void *arg) {
    int ls = (int)(intptr_t)arg;
    pthread_setname_np("dm.control");
    char *reply = malloc(REPLY_MAX);
    while (reply) {
        int fd = accept(ls, NULL, NULL);
        if (fd < 0) { if (errno == EINTR) continue; break; }
        int one = 1; setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE, &one, sizeof one);
        serve(fd, reply);
        close(fd);
    }
    free(reply);
    return NULL;
}

static void control_unlink(void) { if (g_path[0]) unlink(g_path); }
#endif

// After the modules are loaded (main.c): the value search gets its game, and on the Mac DM_CONTROL's socket opens
void dm_control_init(void) {
    dm_memscan_init();
#if !TARGET_OS_IPHONE
    const char *e = getenv("DM_CONTROL");
    if (!e || !*e) return;
    struct sockaddr_un sa = {.sun_family = AF_UNIX};
    if (strlen(e) >= sizeof sa.sun_path) { LOG("[RED] DM_CONTROL: the path is longer than a socket address holds (%zu bytes): %s", sizeof sa.sun_path - 1, e); return; }
    strcpy(sa.sun_path, e);
    int ls = socket(AF_UNIX, SOCK_STREAM, 0);
    unlink(e);   // a socket a run that crashed left behind
    int bad = ls < 0 || bind(ls, (struct sockaddr *)&sa, sizeof sa) || chmod(e, 0600) || listen(ls, 1);
    if (bad) { LOG("[RED] DM_CONTROL: cannot listen at %s: %s", e, strerror(errno)); if (ls >= 0) close(ls); return; }
    strcpy(g_path, e);
    atexit(control_unlink);
    pthread_t t;
    if (pthread_create(&t, NULL, control_thread, (void *)(intptr_t)ls)) { LOG("[RED] DM_CONTROL: no thread"); close(ls); control_unlink(); return; }
    pthread_detach(t);
    LOG("DM_CONTROL: commands at %s", e);
#endif
}
