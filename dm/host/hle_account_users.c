// Local profiles belong to this app's save store. A tiny registry beside DM_SAVE
// survives process restarts without becoming part of any user's save transaction.
// Plain POSIX/C so both the host and the Mac/iOS launchers share one implementation.
#include "account_users.h"
#include <errno.h>
#include <fcntl.h>
#include <pthread.h>
#include <stdio.h>
#include <stdlib.h>
#include <sys/stat.h>
#include <unistd.h>

#define ALOG(...) do { fprintf(stderr, "[dm] " __VA_ARGS__); fputc('\n', stderr); } while (0)

static pthread_mutex_t g_users_lock = PTHREAD_MUTEX_INITIALIZER;
static char g_users_path[1024];
static unsigned g_users_mask;
static char g_users_nick[DM_USERS][DM_NICK_MAX + 1];
static int g_users_loaded;
static char g_bad_user_logged[64];

int dm_account_nick_valid(const char *nick) {
    if (!nick || !*nick) return 0;
    size_t len = strlen(nick);
    if (len > DM_NICK_MAX) return 0;
    if (nick[0] == ' ' || nick[len - 1] == ' ') return 0;
    const unsigned char *s = (const unsigned char *)nick;
    for (size_t i = 0; i < len; ) {
        unsigned char c = s[i];
        if (c < 0x80) {
            if (c < 0x20 || c == 0x7f) return 0;
            i++;
        } else if ((c & 0xe0) == 0xc0) {
            if (i + 1 >= len || (s[i + 1] & 0xc0) != 0x80) return 0;
            uint32_t cp = ((uint32_t)(c & 0x1f) << 6) | (s[i + 1] & 0x3f);
            if (cp < 0x80) return 0;   // overlong
            i += 2;
        } else if ((c & 0xf0) == 0xe0) {
            if (i + 2 >= len || (s[i + 1] & 0xc0) != 0x80 || (s[i + 2] & 0xc0) != 0x80) return 0;
            uint32_t cp = ((uint32_t)(c & 0x0f) << 12) | ((uint32_t)(s[i + 1] & 0x3f) << 6) | (s[i + 2] & 0x3f);
            if (cp < 0x800 || (cp >= 0xd800 && cp <= 0xdfff)) return 0;   // overlong or surrogate
            i += 3;
        } else if ((c & 0xf8) == 0xf0) {
            if (i + 3 >= len || (s[i + 1] & 0xc0) != 0x80 || (s[i + 2] & 0xc0) != 0x80 || (s[i + 3] & 0xc0) != 0x80) return 0;
            uint32_t cp = ((uint32_t)(c & 0x07) << 18) | ((uint32_t)(s[i + 1] & 0x3f) << 12) |
                          ((uint32_t)(s[i + 2] & 0x3f) << 6) | (s[i + 3] & 0x3f);
            if (cp < 0x10000 || cp > 0x10ffff) return 0;
            i += 4;
        } else {
            return 0;
        }
    }
    return 1;
}

static int write_all_fd(int fd, const char *buf, size_t len) {
    while (len) {
        ssize_t n = write(fd, buf, len);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return -1;
        buf += n;
        len -= (size_t)n;
    }
    return 0;
}

// Parse <DM_SAVE>.users buffer (nxnative-users-1 or nxnative-users-2 with optional "name <1..8> <utf8>" lines).
static int users_parse_buf(const char *buf, size_t total, unsigned *mask_out, char nicks_out[DM_USERS][DM_NICK_MAX + 1]) {
    if (!total || memchr(buf, 0, total)) return 0;
    const char *p = buf, *end = buf + total;
    const char *nl = memchr(p, '\n', (size_t)(end - p));
    size_t len = nl ? (size_t)(nl - p) : (size_t)(end - p);
    if (!len || len >= 256) return 0;
    char line[256];
    memcpy(line, p, len);
    while (len && line[len - 1] == '\r') len--;
    line[len] = 0;
    unsigned mask = 0; char extra = 0;
    int version = 0;
    if (sscanf(line, "nxnative-users-1 %x %c", &mask, &extra) == 1) version = 1;
    else if (sscanf(line, "nxnative-users-2 %x %c", &mask, &extra) == 1) version = 2;
    else return 0;
    if (!mask || mask >= (1u << DM_USERS)) return 0;   // any users: a front end that removed user 1 keeps the others where they are
    memset(nicks_out, 0, DM_USERS * (DM_NICK_MAX + 1));
    unsigned seen_name = 0;
    p = nl ? nl + 1 : end;
    while (p < end) {
        nl = memchr(p, '\n', (size_t)(end - p));
        size_t l = nl ? (size_t)(nl - p) : (size_t)(end - p);
        p = nl ? nl + 1 : end;
        if (l >= sizeof line) return 0;
        memcpy(line, (nl ? nl : end) - l, l);
        while (l && line[l - 1] == '\r') l--;
        line[l] = 0;
        if (!l || version < 2) return 0;
        if (strncmp(line, "name ", 5) != 0) return 0;
        if (line[5] < '1' || line[5] > '0' + DM_USERS || line[6] != ' ') return 0;
        int slot = line[5] - '1';
        if (!(mask & (1u << slot)) || (seen_name & (1u << slot))) return 0;
        const char *nick = line + 7;
        if (!dm_account_nick_valid(nick)) return 0;
        strlcpy(nicks_out[slot], nick, DM_NICK_MAX + 1);
        seen_name |= 1u << slot;
    }
    *mask_out = mask;
    return 1;
}

static int users_resolve_path(char *path, size_t cap) {
    path[0] = 0;
    const char *save = getenv("DM_SAVE");
    if (!save || !*save) return 0;
    size_t n = strlen(save); while (n > 1 && save[n - 1] == '/') n--;
    if (n + sizeof ".users" > cap) return -1;
    memcpy(path, save, n); memcpy(path + n, ".users", sizeof ".users");
    return 0;
}

// Read and parse <path> without holding g_users_lock (keeps blocking I/O out of the critical section).
// Returns 1 on valid registry or missing file (default user 1), 0 on unreadable/corrupt file.
static int users_read_file(const char *path, unsigned *mask_out, char nicks_out[DM_USERS][DM_NICK_MAX + 1]) {
    *mask_out = 1;
    memset(nicks_out, 0, DM_USERS * (DM_NICK_MAX + 1));
    if (!*path) return 1;
    int fd = open(path, O_RDONLY);
    if (fd < 0) return errno == ENOENT;
    char buf[2048];
    size_t got = 0;
    int read_ok = 1;
    while (got < sizeof buf) {
        ssize_t r = read(fd, buf + got, sizeof buf - got);
        if (r < 0) { if (errno == EINTR) continue; read_ok = 0; break; }
        if (r == 0) break;
        got += (size_t)r;
    }
    close(fd);
    unsigned mask = 0;
    if (read_ok && got < sizeof buf && users_parse_buf(buf, got, &mask, nicks_out)) {
        *mask_out = mask;
        return 1;
    }
    *mask_out = 0;
    memset(nicks_out, 0, DM_USERS * (DM_NICK_MAX + 1));
    return 0;
}

// Ensures g_users_* is loaded for the current DM_SAVE. Releases g_users_lock around disk reads.
static void users_load_locked(int force) {
    char path[1024];
    if (users_resolve_path(path, sizeof path)) {
        g_users_path[0] = 0; g_users_mask = 0; g_users_loaded = 0; memset(g_users_nick, 0, sizeof g_users_nick);
        return;
    }
    if (!force && g_users_loaded && !strcmp(path, g_users_path)) return;
    pthread_mutex_unlock(&g_users_lock);
    unsigned mask = 0; char nicks[DM_USERS][DM_NICK_MAX + 1];
    int valid = users_read_file(path, &mask, nicks);
    pthread_mutex_lock(&g_users_lock);
    if (!force && g_users_loaded && !strcmp(path, g_users_path)) return;
    strlcpy(g_users_path, path, sizeof g_users_path);
    g_users_loaded = 1;
    if (valid) {
        g_users_mask = mask;
        memcpy(g_users_nick, nicks, sizeof g_users_nick);
    } else {
        g_users_mask = 0;
        memset(g_users_nick, 0, sizeof g_users_nick);
        ALOG("[RED] account: cannot read user registry %s; leaving it intact", path);
    }
}

// Persist mask and nicks atomically under g_users_lock. Uses v1 when no custom nicknames are stored.
static int users_persist_locked(unsigned mask, const char nicks[DM_USERS][DM_NICK_MAX + 1]) {
    if (!g_users_mask || !g_users_path[0]) return -1;
    char tmp[1100] = "";
    if (snprintf(tmp, sizeof tmp, "%s.XXXXXX", g_users_path) >= (int)sizeof tmp) return -1;
    int fd = mkstemp(tmp);
    if (fd < 0) return -1;
    int has_names = 0;
    for (int i = 0; i < DM_USERS; i++) if ((mask & (1u << i)) && nicks[i][0]) { has_names = 1; break; }
    char data[1024];
    int n = snprintf(data, sizeof data, "nxnative-users-%d %02x\n", has_names ? 2 : 1, mask);
    if (n <= 0 || n >= (int)sizeof data) goto fail;
    for (int i = 0; i < DM_USERS; i++) {
        if (!((mask & (1u << i)) && nicks[i][0])) continue;
        int w = snprintf(data + n, sizeof data - (size_t)n, "name %d %s\n", i + 1, nicks[i]);
        if (w <= 0 || w >= (int)(sizeof data - (size_t)n)) goto fail;
        n += w;
    }
    if (write_all_fd(fd, data, (size_t)n) || fsync(fd)) goto fail;
    if (close(fd)) { fd = -1; goto fail; }
    fd = -1;
    if (rename(tmp, g_users_path)) goto fail;
    g_users_mask = mask;
    memcpy(g_users_nick, nicks, sizeof g_users_nick);
    return 0;
fail:
    if (fd >= 0) close(fd);
    if (tmp[0]) unlink(tmp);
    return -1;
}

unsigned dm_account_users(void) {
    pthread_mutex_lock(&g_users_lock); users_load_locked(0);
    unsigned mask = g_users_mask;
    pthread_mutex_unlock(&g_users_lock); return mask;
}

unsigned dm_account_users_reload(void) {
    pthread_mutex_lock(&g_users_lock); users_load_locked(1);
    unsigned mask = g_users_mask;
    pthread_mutex_unlock(&g_users_lock); return mask;
}

int dm_account_user(const void *uid) {
    int i = dm_uid_user(uid);
    return i >= 0 && (dm_account_users() & (1u << i)) ? i : -1;
}

int dm_account_create_user(int user) {
    if (user < 0 || user >= DM_USERS) return -1;
    pthread_mutex_lock(&g_users_lock); users_load_locked(0);
    int result = -1;
    if (g_users_mask && g_users_path[0] && !(g_users_mask & (1u << user))) {
        char nicks[DM_USERS][DM_NICK_MAX + 1];
        memcpy(nicks, g_users_nick, sizeof nicks);
        nicks[user][0] = 0;
        result = users_persist_locked(g_users_mask | (1u << user), nicks);
    }
    if (result) ALOG("[RED] account: could not persist user %d in %s", user + 1, g_users_path[0] ? g_users_path : "an unset DM_SAVE");
    pthread_mutex_unlock(&g_users_lock); return result;
}

int dm_account_add_user(const char *nick) {
    if (nick && *nick && !dm_account_nick_valid(nick)) return -1;
    pthread_mutex_lock(&g_users_lock); users_load_locked(1);
    int slot = -1;
    if (g_users_mask && g_users_path[0]) {
        for (int i = 0; i < DM_USERS; i++) if (!(g_users_mask & (1u << i))) { slot = i; break; }
        if (slot >= 0) {
            char nicks[DM_USERS][DM_NICK_MAX + 1];
            memcpy(nicks, g_users_nick, sizeof nicks);
            if (nick && *nick) strlcpy(nicks[slot], nick, DM_NICK_MAX + 1);
            else nicks[slot][0] = 0;
            if (users_persist_locked(g_users_mask | (1u << slot), nicks)) {
                ALOG("[RED] account: could not persist user %d in %s", slot + 1, g_users_path);
                slot = -1;
            }
        }
    }
    pthread_mutex_unlock(&g_users_lock);
    return slot;
}

int dm_account_set_nickname(int user, const char *nick) {
    if (user < 0 || user >= DM_USERS) return -1;
    if (nick && *nick && !dm_account_nick_valid(nick)) return -1;
    pthread_mutex_lock(&g_users_lock); users_load_locked(1);
    int result = -1;
    if (g_users_mask && g_users_path[0] && (g_users_mask & (1u << user))) {
        char nicks[DM_USERS][DM_NICK_MAX + 1];
        memcpy(nicks, g_users_nick, sizeof nicks);
        if (nick && *nick) strlcpy(nicks[user], nick, DM_NICK_MAX + 1);
        else nicks[user][0] = 0;
        result = users_persist_locked(g_users_mask, nicks);
    }
    if (result) ALOG("[RED] account: could not update nickname for user %d in %s", user + 1, g_users_path[0] ? g_users_path : "an unset DM_SAVE");
    pthread_mutex_unlock(&g_users_lock);
    return result;
}

void dm_account_nickname(int user, char *out, size_t cap) {
    if (!out || !cap) return;
    memset(out, 0, cap);
    if (user < 0 || user >= DM_USERS) return;
    if (user == 0) {
        const char *e = getenv("DM_NICK");
        if (e && *e) { strlcpy(out, e, cap); return; }
    }
    pthread_mutex_lock(&g_users_lock); users_load_locked(0);
    char custom[DM_NICK_MAX + 1];
    strlcpy(custom, g_users_nick[user], sizeof custom);
    pthread_mutex_unlock(&g_users_lock);
    if (custom[0]) strlcpy(out, custom, cap);
    else if (user == 0) strlcpy(out, "Player", cap);
    else snprintf(out, cap, "Player %d", user + 1);
}

int dm_account_custom_nickname(int user, char *out, size_t cap) {
    if (out && cap) out[0] = 0;
    if (user < 0 || user >= DM_USERS) return 0;
    pthread_mutex_lock(&g_users_lock); users_load_locked(0);
    int has = g_users_nick[user][0] != 0;
    if (out && cap) strlcpy(out, g_users_nick[user], cap);
    pthread_mutex_unlock(&g_users_lock);
    return has;
}

int dm_account_parse_user_env(const char *value) {
    if (!value || !*value) return -1;
    if (value[0] < '1' || value[0] > '0' + DM_USERS || value[1] != '\0') return -1;
    return value[0] - '1';
}

int dm_account_preselected_user(void) {
    const char *env = getenv("DM_USER");
    unsigned mask = dm_account_users();
    int first = mask ? __builtin_ctz(mask) : 0;
    if (!env || !*env) return first;
    int slot = dm_account_parse_user_env(env);
    if (slot >= 0 && (mask & (1u << slot))) return slot;
    pthread_mutex_lock(&g_users_lock);
    if (strcmp(g_bad_user_logged, env) != 0) {
        strlcpy(g_bad_user_logged, env, sizeof g_bad_user_logged);
        ALOG("account: DM_USER=%s is %s; using user %d", env, slot < 0 ? "invalid (expected 1..8)" : "not registered", first + 1);
    }
    pthread_mutex_unlock(&g_users_lock);
    return first;
}

int dm_account_save_dir(char *out, size_t cap, const char *save, int user) {
    if (!out || !cap || !save || !*save || user < 0 || user >= DM_USERS) return -1;
    size_t n = strlen(save); while (n > 1 && save[n - 1] == '/') n--;
    if (!n || n >= cap) return -1;
    memcpy(out, save, n); out[n] = 0;
    if (user > 0) {
        int len = snprintf(out + n, cap - n, "_user%d", user + 1);
        if (len < 0 || (size_t)len >= cap - n) return -1;
    }
    return 0;
}

static uint64_t user_uids[DM_USERS][2];

static uint64_t parse_uid_hi(const char *s) {
    char *end = NULL;
    uint64_t v = s && *s ? strtoull(s, &end, 16) : 0;
    while (end && (*end == '\n' || *end == ' ')) end++;
    return v && end && !*end ? v : 0;
}
static uint64_t device_uid_file(void) {
    const char *home = getenv("HOME");
    if (!home || !*home) return 0;
    char dir[1024], path[1100], tmp[1200], text[32] = "";
    snprintf(dir, sizeof dir, "%s/Library/Application Support/nxnative", home);
    snprintf(path, sizeof path, "%s/device-uid", dir);
    FILE *f = fopen(path, "r");
    if (f) { size_t n = fread(text, 1, sizeof text - 1, f); text[n] = 0; fclose(f); uint64_t v = parse_uid_hi(text); if (v) return v; }
    uint64_t v = 0;
    while (!v) { arc4random_buf(&v, sizeof v); }
    char made[1024]; snprintf(made, sizeof made, "%s/Library", home); mkdir(made, 0755);
    snprintf(made, sizeof made, "%s/Library/Application Support", home); mkdir(made, 0755);
    mkdir(dir, 0755);
    snprintf(tmp, sizeof tmp, "%s.%d", path, (int)getpid());
    f = fopen(tmp, "w");
    if (!f) return v;
    fprintf(f, "%016llx\n", (unsigned long long)v);
    fclose(f);
    if (link(tmp, path)) {   // another game made it first: use theirs
        unlink(tmp);
        f = fopen(path, "r");
        if (f) { size_t n = fread(text, 1, sizeof text - 1, f); text[n] = 0; fclose(f); uint64_t theirs = parse_uid_hi(text); if (theirs) return theirs; }
        return v;
    }
    unlink(tmp);
    return v;
}
uint64_t dm_account_identity(void) {
    const char *s = getenv("DM_NSA_ID");
    char *end = NULL;
    uint64_t id = s && *s ? strtoull(s, &end, 16) : 0;
    return end && !*end ? id : 0;
}

uint64_t dm_uid_hi(void) {
    static _Atomic uint64_t hi;
    uint64_t v = hi;
    if (v) return v;
    v = parse_uid_hi(getenv("DM_DEVICE_UID"));
    if (!v) v = device_uid_file();
    if (!v) v = DM_UID1_DEFAULT;
    hi = v;
    return v;
}

// DM_USER_UIDS: one entry per user 1..8, comma-separated: 32 hex digits (the upper half, as DM_DEVICE_UID, then the lower) for a UID the front end keeps the same on every
// device the person plays (games that tie data to the user, as Animal Crossing's residents), or empty or '-' for this device's own (DM_UID0 + slot, dm_uid_hi()). An entry that is
// not 32 hex digits, has a zero half, or is another user's UID is told and not used: the user keeps this device's
static int uid_entry(const char *p, size_t len, uint64_t uid[2]) {
    char half[17] = {0};
    if (len != 32 || strspn(p, "0123456789abcdefABCDEF") < 32) return 0;
    memcpy(half, p, 16); uid[1] = strtoull(half, NULL, 16);
    memcpy(half, p + 16, 16); uid[0] = strtoull(half, NULL, 16);
    return uid[0] && uid[1];
}
static void user_uids_fill_locked(void) {
    uint64_t own[DM_USERS][2], given[DM_USERS][2]; int has[DM_USERS] = {0}, bad = 0;
    for (int i = 0; i < DM_USERS; i++) { own[i][0] = DM_UID0 + (uint64_t)i; own[i][1] = dm_uid_hi(); }
    const char *list = getenv("DM_USER_UIDS"), *p = list;
    for (int i = 0; p && *p && i < DM_USERS; i++) {
        size_t len = strcspn(p, ",");
        if (len && !(len == 1 && *p == '-') && !(has[i] = uid_entry(p, len, given[i]))) bad = 1;
        p = p[len] ? p + len + 1 : NULL;
    }
    if (p && *p) bad = 1;
    for (int i = 0; i < DM_USERS; i++) {
        int clash = 0;
        for (int j = 0; has[i] && j < DM_USERS; j++)
            if (j != i && !memcmp(given[i], has[j] ? given[j] : own[j], sizeof given[i])) clash = 1;
        if (clash) bad = 1;
        memcpy(user_uids[i], has[i] && !clash ? given[i] : own[i], sizeof user_uids[i]);
    }
    if (bad) ALOG("[RED] account: DM_USER_UIDS=%s: an entry that is not 32 hex digits, has a zero half, or is another user's UID; those users keep this device's UID", list);
}
void dm_user_uid(int user, uint64_t uid[2]) {
    static int filled;
    if (user < 0 || user >= DM_USERS) { uid[0] = uid[1] = 0; return; }
    pthread_mutex_lock(&g_users_lock);
    if (!filled) { user_uids_fill_locked(); filled = 1; }
    memcpy(uid, user_uids[user], sizeof user_uids[user]);
    pthread_mutex_unlock(&g_users_lock);
}

int dm_uid_user(const void *uid) {
    if (!uid) return -1;
    for (int i = 0; i < DM_USERS; i++) {
        uint64_t candidate[2];
        dm_user_uid(i, candidate);
        if (!memcmp(uid, candidate, sizeof candidate)) return i;
    }
    return -1;
}
