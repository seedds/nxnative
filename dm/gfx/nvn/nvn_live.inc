// Asynchronous on-demand Mac shader JIT for missing NVN1 and NVN2 stages (all stages:
// vs, ps, cs, gs, hs, ds, ts, ms). At nvnProgramSetShaders time, raw control and code bytes
// are stashed in memory (zero compilation until actually drawn or dispatched). When the submit
// thread encounters a missing stage, it queues an async micro-batched translation to a
// persistent dmsh_live.py --daemon process, persists the resulting .metallib/.runtime.metal
// and reflection JSON in DM_TEMP/nvn-shaders, loads the NvShader on a background queue, and
// hot-swaps it into the live NvProg on the next frame with zero frame stutter.
#if TARGET_OS_OSX
#include <mach/mach.h>
#include <mach/mach_vm.h>
#include <spawn.h>
#include <sys/wait.h>

static int msl_has_packaged(NSString *key);
static int builtin_has(const char *ctl);
static void live_bg_load_and_enqueue(NSString *key, int st, int zero);

static _Atomic uint32_t g_live_ready_gen;
static NSMutableDictionary<NSString *, id> *g_live_shaders;
static os_unfair_lock g_live_index = OS_UNFAIR_LOCK_INIT;
static pthread_mutex_t g_live_build = PTHREAD_MUTEX_INITIALIZER;
static NSString *g_live_python, *g_live_compiler, *g_live_cache, *g_live_profile_env;

@interface LiveStash : NSObject { @public NSData *ctl, *code; NSString *stage; } @end
@implementation LiveStash @end
@interface LiveReq : NSObject { @public NSString *key; int st, zero; } @end
@implementation LiveReq @end

enum {
    LIVE_STASH_MAX_COUNT = 8192,
    LIVE_STASH_MAX_BYTES = 64u << 20,
    LIVE_BATCH_MAX       = 32,
    LIVE_BATCH_FLUSH_AT  = 16,
    LIVE_BATCH_WAIT_NS   = 15000000ull, // 15 ms micro-batch window
};

static os_unfair_lock g_live_stash_lock = OS_UNFAIR_LOCK_INIT;
static NSMutableDictionary<NSString *, LiveStash *> *g_live_stash;
static NSMutableArray<NSString *> *g_live_stash_order;
static NSMutableDictionary<NSString *, NSMutableSet<NSString *> *> *g_live_pairs;
static size_t g_live_stash_bytes;

static os_unfair_lock g_live_req_lock = OS_UNFAIR_LOCK_INIT;
static NSMutableArray<LiveReq *> *g_live_pending;
static NSMutableSet<NSString *> *g_live_inflight;
static int g_live_sched;
static dispatch_queue_t g_live_q;

static pid_t g_live_daemon_pid;
static int g_live_daemon_in = -1;
static FILE *g_live_daemon_out;

static NSString *live_stage_from_short(NSString *s) {
    if (!s.length) return nil;
    if ([s isEqualToString:@"vs"] || [s isEqualToString:@"vertex"]) return @"vertex";
    if ([s isEqualToString:@"ps"] || [s isEqualToString:@"pixel"]) return @"pixel";
    if ([s isEqualToString:@"cs"] || [s isEqualToString:@"compute"]) return @"compute";
    if ([s isEqualToString:@"gs"] || [s isEqualToString:@"geometry"]) return @"geometry";
    if ([s isEqualToString:@"hs"] || [s isEqualToString:@"hull"]) return @"hull";
    if ([s isEqualToString:@"ds"] || [s isEqualToString:@"domain"]) return @"domain";
    if ([s isEqualToString:@"ts"] || [s isEqualToString:@"task"]) return @"task";
    if ([s isEqualToString:@"ms"] || [s isEqualToString:@"mesh"]) return @"mesh";
    return nil;
}

static int live_is_hex16(NSString *s) {
    if (s.length != 16) return 0;
    for (NSUInteger i = 0; i < 16; i++) {
        unichar c = [s characterAtIndex:i];
        if (!((c >= '0' && c <= '9') || (c >= 'a' && c <= 'f'))) return 0;
    }
    return 1;
}

static void live_scan_disk_cache(void) {
    if (!g_live_cache.length) return;
    const char *src_env = getenv("DM_NVN_RUNTIME_SOURCE");
    int want_src = src_env && !strcmp(src_env, "1");
    NSArray<NSString *> *modes = want_src ? @[@"source", @"library"] : @[@"library", @"source"];
    NSFileManager *fm = NSFileManager.defaultManager;
    unsigned loaded = 0;
    for (NSString *mode in modes) {
        NSString *chainDir = [[g_live_cache stringByAppendingPathComponent:mode]
                              stringByAppendingPathComponent:@DMSH_CHAIN];
        NSArray<NSString *> *inputsDirs = [fm contentsOfDirectoryAtPath:chainDir error:nil];
        if (!inputsDirs.count) continue;
        NSString *prodExt = [mode isEqualToString:@"source"] ? @".runtime.metal" : @".metallib";
        for (NSString *inp in inputsDirs) {
            NSString *inpDir = [chainDir stringByAppendingPathComponent:inp];
            NSArray<NSString *> *keys = [fm contentsOfDirectoryAtPath:inpDir error:nil];
            for (NSString *k in keys) {
                if (!live_is_hex16(k) || g_live_shaders[k]) continue;
                NSString *kDir = [inpDir stringByAppendingPathComponent:k];
                NSString *reflPath = [kDir stringByAppendingPathComponent:[k stringByAppendingString:@"_b.json"]];
                if (access(reflPath.fileSystemRepresentation, F_OK)) continue;
                NSString *prodPath = [kDir stringByAppendingPathComponent:[NSString stringWithFormat:@"%@_b%@", k, prodExt]];
                NSString *stage = nil;
                NSData *metaData = [NSData dataWithContentsOfFile:[kDir stringByAppendingPathComponent:@"meta.json"]];
                if (metaData) {
                    id mj = [NSJSONSerialization JSONObjectWithData:metaData options:0 error:nil];
                    if ([mj isKindOfClass:NSDictionary.class] && [mj[@"stage"] isKindOfClass:NSString.class])
                        stage = live_stage_from_short(mj[@"stage"]);
                }
                int is_gs_slice = 0;
                if (!stage || access(prodPath.fileSystemRepresentation, F_OK) != 0) {
                    NSData *rd = [NSData dataWithContentsOfFile:reflPath];
                    id rj = rd ? [NSJSONSerialization JSONObjectWithData:rd options:0 error:nil] : nil;
                    if ([rj isKindOfClass:NSDictionary.class]) {
                        if (!stage && [rj[@"stage"] isKindOfClass:NSString.class])
                            stage = live_stage_from_short(rj[@"stage"]);
                        is_gs_slice = [rj[@"gs_slice"] isKindOfClass:NSDictionary.class];
                    }
                }
                if (!stage) continue;
                if (!is_gs_slice && access(prodPath.fileSystemRepresentation, F_OK) != 0) continue;
                g_live_shaders[k] = @{@"stage": stage, @"directory": kDir};
                loaded++;
            }
        }
    }
    if (loaded)
        MLOG("live shader cache: loaded %u cached shaders for chain %s", loaded, DMSH_CHAIN);
}

static void live_configure(void) {
    static dispatch_once_t once;
    dispatch_once(&once, ^{
        const char *python = getenv("DM_NVN_RUNTIME_PYTHON");
        const char *compiler = getenv("DM_NVN_RUNTIME_COMPILER");
        const char *temp = getenv("DM_TEMP");
        const char *prof = getenv("DM_NVN_LIVE_PROFILE");
        if (python && *python && compiler && *compiler && temp && *temp) {
            g_live_python = @(python);
            g_live_compiler = @(compiler);
            g_live_cache = [@(temp) stringByAppendingPathComponent:@"nvn-shaders"];
            if (prof && *prof) g_live_profile_env = @(prof);
            g_live_shaders = [NSMutableDictionary dictionary];
            g_live_stash = [NSMutableDictionary dictionary];
            g_live_stash_order = [NSMutableArray array];
            g_live_pairs = [NSMutableDictionary dictionary];
            g_live_pending = [NSMutableArray array];
            g_live_inflight = [NSMutableSet set];
            g_live_q = dispatch_queue_create("dm.nvn.live-jit",
                dispatch_queue_attr_make_with_qos_class(DISPATCH_QUEUE_SERIAL, QOS_CLASS_USER_INITIATED, 0));
            live_scan_disk_cache();
        }
    });
}

static NSDictionary<NSString *, NSString *> *live_lookup(NSString *key) {
    live_configure();
    if (!g_live_shaders || !key) return nil;
    os_unfair_lock_lock(&g_live_index);
    id entry = g_live_shaders[key];
    os_unfair_lock_unlock(&g_live_index);
    return entry == NSNull.null ? nil : entry;
}

static int live_failed(NSString *key) {
    if (!g_live_shaders || !key) return 0;
    os_unfair_lock_lock(&g_live_index);
    int fail = g_live_shaders[key] == NSNull.null;
    os_unfair_lock_unlock(&g_live_index);
    return fail;
}

static NSString *live_stage_for(NSString *key) {
    NSDictionary *entry = live_lookup(key);
    if (entry) return entry[@"stage"];
    if (!g_live_stash || !key) return nil;
    os_unfair_lock_lock(&g_live_stash_lock);
    NSString *st = g_live_stash[key] ? g_live_stash[key]->stage : nil;
    os_unfair_lock_unlock(&g_live_stash_lock);
    return st;
}

static NSString *live_artifact(NSString *name) {
    if (name.length <= 17 || [name characterAtIndex:16] != '_') return nil;
    NSString *directory = live_lookup([name substringToIndex:16])[@"directory"];
    return [directory stringByAppendingPathComponent:name];
}

static int live_vm_read(const void *src, void *dst, size_t n) {
    if (!src || !n) return 0;
    mach_vm_size_t got = 0;
    return mach_vm_read_overwrite(mach_task_self(), (mach_vm_address_t)(uintptr_t)src,
                                  (mach_vm_size_t)n, (mach_vm_address_t)(uintptr_t)dst, &got) == KERN_SUCCESS && got == n;
}

static NSString *live_sph_stage(uint32_t sph) {
    unsigned t = (sph >> 10) & 0xfu;
    if ((t == 0 && (sph & 0x1fu) == 1) || t == 1) return @"vertex";
    if (t == 2) return @"hull";
    if (t == 3) return @"domain";
    if (t == 4) return @"geometry";
    if (t == 5) return @"pixel";
    return nil;
}

// Safely copy NVN1 or NVN2 control + code bytes during nvnProgramSetShaders while the guest
// still owns the control pointer. Returns nil if the bytes are unreadable or unsupported (e.g. RT).
static LiveStash *live_extract_stash(const NVNshaderData *sd) {
    if (!sd || !sd->control || !sd->data) return nil;
    uint8_t hdr[0x48];
    if (!live_vm_read(sd->control, hdr, sizeof hdr)) return nil;
    uint32_t magic = 0, ver = 0;
    memcpy(&magic, hdr, 4);
    memcpy(&ver, hdr + 4, 4);
    if (magic != 0x98761234u) return nil;

    NSData *ctl_data = nil, *code_data = nil;
    NSString *stage = nil;

    if (ver == 0xc9u) {
        // NVN2 (Switch 2 / Ampere): code length at +0x44, stage byte at +0x56 (5=cs, 6=ts, 7=ms, 8=rt),
        // optional full length at +0x30, optional TF table (start, end) at +0xc4..+0xcc.
        uint32_t ncode = 0;
        memcpy(&ncode, hdr + 0x44, 4);
        if (ncode < 0x10 || ncode >= (1u << 24) || !mtl_addr_known(sd->data, ncode)) return nil;

        uint8_t cbuf[0xe0];
        size_t nctl = 0;
        static const size_t probes[] = {0xe0, 0xd0, 0xc0, 0x6c, 0x58, 0x48};
        for (size_t i = 0; i < sizeof probes / sizeof *probes; i++) {
            if (live_vm_read(sd->control, cbuf, probes[i])) { nctl = probes[i]; break; }
        }
        if (nctl < 0x48) return nil;

        uint32_t v30 = 0;
        memcpy(&v30, cbuf + 0x30, 4);
        size_t want_ctl = nctl;
        if (v30 > want_ctl && v30 <= 0x10000u) want_ctl = v30;
        else if (nctl >= 0xcc) {
            uint32_t tf_s = 0, tf_e = 0;
            memcpy(&tf_s, cbuf + 0xc4, 4);
            memcpy(&tf_e, cbuf + 0xc8, 4);
            if (tf_s >= 0xcc && tf_e >= tf_s + 4 && tf_e <= 0x10000u) want_ctl = tf_e;
        }
        if (want_ctl > nctl) {
            NSMutableData *big = [NSMutableData dataWithLength:want_ctl];
            if (live_vm_read(sd->control, big.mutableBytes, want_ctl)) ctl_data = big;
        }
        if (!ctl_data) ctl_data = [NSData dataWithBytes:cbuf length:nctl];

        const uint8_t *cb = ctl_data.bytes;
        if (ctl_data.length > 0x56 && cb[0x56] == 8) return nil; // RT stage8 needs RT pipeline builder
        if (ctl_data.length > 0x56 && cb[0x56] == 5) stage = @"compute";
        else if (ctl_data.length > 0x56 && cb[0x56] == 6) stage = @"task";
        else if (ctl_data.length > 0x56 && cb[0x56] == 7) stage = @"mesh";

        NSMutableData *cd = [NSMutableData dataWithLength:ncode];
        if (!live_vm_read((const void *)(uintptr_t)sd->data, cd.mutableBytes, ncode)) return nil;
        code_data = cd;

        if (!stage) {
            uint32_t sph = 0;
            memcpy(&sph, cd.bytes, 4);
            stage = live_sph_stage(sph);
        }
        if (!stage) return nil;
    } else {
        // NVN1 (Switch 1 / Maxwell)
        uint32_t nctl = 0, ncode = 0;
        nvn_ctl_lens(sd->control, &nctl, &ncode);
        if (nctl < 0x760 || nctl > 0x10000u || ncode < 0x30 || ncode >= (1u << 24) || !mtl_addr_known(sd->data, ncode))
            return nil;
        NSMutableData *ctd = [NSMutableData dataWithLength:nctl];
        NSMutableData *cd = [NSMutableData dataWithLength:ncode];
        if (!live_vm_read(sd->control, ctd.mutableBytes, nctl) ||
            !live_vm_read((const void *)(uintptr_t)sd->data, cd.mutableBytes, ncode))
            return nil;
        ctl_data = ctd;
        code_data = cd;

        const uint8_t *cb = cd.bytes;
        uint32_t cmagic = 0;
        memcpy(&cmagic, cb, 4);
        if (cmagic == 0x12345679u) {
            stage = @"compute";
        } else if (cmagic == 0x12345678u && ncode >= 0x80) {
            uint32_t sph = 0;
            memcpy(&sph, cb + 0x30, 4);
            stage = live_sph_stage(sph);
        } else if (cmagic != 0x12345678u && nctl >= 0x758) {
            uint32_t lx = 0, ly = 0, lz = 0;
            memcpy(&lx, (const uint8_t *)ctd.bytes + 0x748, 4);
            memcpy(&ly, (const uint8_t *)ctd.bytes + 0x74c, 4);
            memcpy(&lz, (const uint8_t *)ctd.bytes + 0x750, 4);
            if (lx && ly && lz) stage = @"compute";
        }
        if (!stage) return nil;
    }

    LiveStash *s = [LiveStash new];
    s->ctl = ctl_data;
    s->code = code_data;
    s->stage = stage;
    return s;
}

static void live_stash_put(NSString *key, LiveStash *s) {
    if (!key || !s) return;
    size_t sz = s->ctl.length + s->code.length;
    os_unfair_lock_lock(&g_live_stash_lock);
    if (!g_live_stash[key]) {
        g_live_stash[key] = s;
        [g_live_stash_order addObject:key];
        g_live_stash_bytes += sz;
        while (g_live_stash_order.count > 1 &&
               (g_live_stash.count > LIVE_STASH_MAX_COUNT || g_live_stash_bytes > LIVE_STASH_MAX_BYTES)) {
            NSString *oldk = g_live_stash_order[0];
            [g_live_stash_order removeObjectAtIndex:0];
            LiveStash *olds = g_live_stash[oldk];
            if (olds) {
                g_live_stash_bytes -= (olds->ctl.length + olds->code.length);
                [g_live_stash removeObjectForKey:oldk];
                [g_live_pairs removeObjectForKey:oldk];
            }
        }
    }
    os_unfair_lock_unlock(&g_live_stash_lock);
}

static void live_stash_program(const prog_t *p, NSString *const keys[6], unsigned nstage) {
    if (!g_live_shaders || !nstage) return;
    int need_pair_ps = 0;
    int missing[6] = {0};
    int any_missing = 0;
    NSString *vs_or_ms_key = nil;
    for (unsigned i = 0; i < nstage && i < 6; i++) {
        NSString *k = keys[i];
        if (!k || builtin_has(k.UTF8String)) continue;
        if (msl_has_packaged(k) || live_lookup(k) || live_failed(k)) continue;
        missing[i] = 1;
        any_missing = 1;
    }
    if (!any_missing) return;

    NSString *ps_key = nil;
    int ps_idx = -1;
    for (unsigned i = 0; i < nstage && i < 6; i++) {
        NSString *k = keys[i];
        if (!k) continue;
        if (missing[i]) {
            os_unfair_lock_lock(&g_live_stash_lock);
            LiveStash *have = g_live_stash[k];
            os_unfair_lock_unlock(&g_live_stash_lock);
            if (!have) {
                have = live_extract_stash(&p->sd[i]);
                if (have) live_stash_put(k, have);
            }
            if (have && ([have->stage isEqualToString:@"vertex"] || [have->stage isEqualToString:@"mesh"])) {
                need_pair_ps = 1;
                vs_or_ms_key = k;
            }
        } else {
            NSString *st = g_shmap[k] ?: live_lookup(k)[@"stage"];
            if ([st isEqualToString:@"pixel"]) { ps_key = k; ps_idx = (int)i; }
        }
    }
    // Also detect a missing pixel stage in the same program so a missing VS/MS pairs with it
    if (need_pair_ps && !ps_key) {
        for (unsigned i = 0; i < nstage && i < 6; i++) {
            if (!missing[i] || !keys[i]) continue;
            os_unfair_lock_lock(&g_live_stash_lock);
            LiveStash *s = g_live_stash[keys[i]];
            os_unfair_lock_unlock(&g_live_stash_lock);
            if (s && [s->stage isEqualToString:@"pixel"]) { ps_key = keys[i]; ps_idx = (int)i; break; }
        }
    }
    if (need_pair_ps && vs_or_ms_key && ps_key && ps_idx >= 0) {
        os_unfair_lock_lock(&g_live_stash_lock);
        int has_ps = g_live_stash[ps_key] != nil;
        os_unfair_lock_unlock(&g_live_stash_lock);
        if (!has_ps) {
            LiveStash *pss = live_extract_stash(&p->sd[ps_idx]);
            if (pss) live_stash_put(ps_key, pss);
        }
        os_unfair_lock_lock(&g_live_stash_lock);
        NSMutableSet *set = g_live_pairs[vs_or_ms_key];
        if (!set) { set = [NSMutableSet set]; g_live_pairs[vs_or_ms_key] = set; }
        [set addObject:ps_key];
        os_unfair_lock_unlock(&g_live_stash_lock);
    }
}

static void live_daemon_close(void) {
    if (g_live_daemon_in >= 0) { close(g_live_daemon_in); g_live_daemon_in = -1; }
    if (g_live_daemon_out) { fclose(g_live_daemon_out); g_live_daemon_out = NULL; }
    if (g_live_daemon_pid > 0) {
        int status = 0;
        waitpid(g_live_daemon_pid, &status, WNOHANG);
        g_live_daemon_pid = 0;
    }
}

static int live_daemon_start(void) {
    if (g_live_daemon_in >= 0 && g_live_daemon_out) return 1;
    live_daemon_close();
    NSString *profile = g_live_profile_env.length ? g_live_profile_env : [g_shmap_path stringByDeletingLastPathComponent];
    if (!profile.length) return 0;

    int p_in[2] = {-1, -1}, p_out[2] = {-1, -1};
    if (pipe(p_in) || pipe(p_out)) {
        if (p_in[0] >= 0) close(p_in[0]);
        if (p_in[1] >= 0) close(p_in[1]);
        return 0;
    }
    fcntl(p_in[1], F_SETFD, FD_CLOEXEC);
    fcntl(p_out[0], F_SETFD, FD_CLOEXEC);
    fcntl(p_in[1], F_SETNOSIGPIPE, 1);

    posix_spawn_file_actions_t fa;
    posix_spawn_file_actions_init(&fa);
    posix_spawn_file_actions_adddup2(&fa, p_in[0], STDIN_FILENO);
    posix_spawn_file_actions_adddup2(&fa, p_out[1], STDOUT_FILENO);
    posix_spawn_file_actions_addclose(&fa, p_in[0]);
    posix_spawn_file_actions_addclose(&fa, p_in[1]);
    posix_spawn_file_actions_addclose(&fa, p_out[0]);
    posix_spawn_file_actions_addclose(&fa, p_out[1]);

    const char *argv[] = {
        g_live_python.fileSystemRepresentation, "-B",
        g_live_compiler.fileSystemRepresentation, "--daemon",
        profile.fileSystemRepresentation,
        g_live_cache.fileSystemRepresentation,
        DMSH_CHAIN, NULL
    };
    extern char **environ;
    pid_t pid = 0;
    int err = posix_spawn(&pid, argv[0], &fa, NULL, (char *const *)argv, environ);
    posix_spawn_file_actions_destroy(&fa);
    close(p_in[0]);
    close(p_out[1]);
    if (err) {
        close(p_in[1]);
        close(p_out[0]);
        MLOG("[RED] live shader JIT daemon spawn failed: %s", strerror(err));
        return 0;
    }
    g_live_daemon_pid = pid;
    g_live_daemon_in = p_in[1];
    g_live_daemon_out = fdopen(p_out[0], "r");
    if (!g_live_daemon_out) {
        close(p_out[0]);
        live_daemon_close();
        return 0;
    }
    return 1;
}

static NSDictionary *live_daemon_roundtrip(NSData *reqLine) {
    for (int attempt = 0; attempt < 2; attempt++) {
        if (!live_daemon_start()) return nil;
        const uint8_t *ptr = reqLine.bytes;
        size_t rem = reqLine.length;
        int write_ok = 1;
        while (rem > 0) {
            ssize_t w = write(g_live_daemon_in, ptr, rem);
            if (w <= 0) {
                if (w < 0 && errno == EINTR) continue;
                write_ok = 0;
                break;
            }
            ptr += (size_t)w;
            rem -= (size_t)w;
        }
        if (!write_ok) { live_daemon_close(); continue; }
        char *line = NULL;
        size_t cap = 0;
        ssize_t nread = getline(&line, &cap, g_live_daemon_out);
        if (nread <= 0) {
            free(line);
            live_daemon_close();
            continue;
        }
        NSData *respData = [NSData dataWithBytesNoCopy:line length:(NSUInteger)nread freeWhenDone:YES];
        id json = [NSJSONSerialization JSONObjectWithData:respData options:0 error:nil];
        if ([json isKindOfClass:NSDictionary.class]) return json;
        live_daemon_close();
    }
    return nil;
}

static void live_drain_batch(void);

static void live_drain_batch(void) { @autoreleasepool {
    NSMutableArray<LiveReq *> *batch = [NSMutableArray array];
    int more = 0;
    os_unfair_lock_lock(&g_live_req_lock);
    g_live_sched = 0;
    while (g_live_pending.count && batch.count < LIVE_BATCH_MAX) {
        [batch addObject:g_live_pending[0]];
        [g_live_pending removeObjectAtIndex:0];
    }
    if (g_live_pending.count) { g_live_sched = 1; more = 1; }
    os_unfair_lock_unlock(&g_live_req_lock);
    if (more) dispatch_async(g_live_q, ^{ live_drain_batch(); });
    if (!batch.count) return;

    uint64_t t0 = clock_gettime_nsec_np(CLOCK_UPTIME_RAW);
    NSString *pattern = [NSTemporaryDirectory() stringByAppendingPathComponent:@"nxnative-nvn-batch.XXXXXX"];
    char dirbuf[PATH_MAX];
    if (![pattern getFileSystemRepresentation:dirbuf maxLength:sizeof dirbuf] || !mkdtemp(dirbuf)) {
        os_unfair_lock_lock(&g_live_req_lock);
        for (LiveReq *r in batch) [g_live_inflight removeObject:r->key];
        os_unfair_lock_unlock(&g_live_req_lock);
        return;
    }
    NSString *reqDir = @(dirbuf);

    NSMutableArray<NSDictionary *> *items = [NSMutableArray array];
    NSMutableArray<NSArray<NSString *> *> *pairs = [NSMutableArray array];
    NSMutableSet<NSString *> *written = [NSMutableSet set];

    os_unfair_lock_lock(&g_live_stash_lock);
    NSMutableDictionary<NSString *, LiveStash *> *snap = [NSMutableDictionary dictionary];
    NSMutableSet<NSString *> *partnerKeys = [NSMutableSet set];
    for (LiveReq *r in batch) {
        LiveStash *s = g_live_stash[r->key];
        if (!s) continue;
        snap[r->key] = s;
        NSSet<NSString *> *psSet = g_live_pairs[r->key];
        for (NSString *pk in psSet) {
            LiveStash *ps = g_live_stash[pk];
            if (ps) {
                snap[pk] = ps;
                [partnerKeys addObject:pk];
                [pairs addObject:@[r->key, pk]];
            }
        }
    }
    os_unfair_lock_unlock(&g_live_stash_lock);

    for (LiveReq *r in batch) {
        LiveStash *s = snap[r->key];
        if (!s || [written containsObject:r->key]) continue;
        NSString *cp = [reqDir stringByAppendingPathComponent:[r->key stringByAppendingString:@".ctl"]];
        NSString *kp = [reqDir stringByAppendingPathComponent:[r->key stringByAppendingString:@".code"]];
        if ([s->ctl writeToFile:cp atomically:NO] && [s->code writeToFile:kp atomically:NO]) {
            [written addObject:r->key];
            [items addObject:@{@"key": r->key, @"want": @YES}];
        }
    }
    for (NSString *pk in partnerKeys) {
        if ([written containsObject:pk]) continue;
        LiveStash *s = snap[pk];
        if (!s) continue;
        NSString *cp = [reqDir stringByAppendingPathComponent:[pk stringByAppendingString:@".ctl"]];
        NSString *kp = [reqDir stringByAppendingPathComponent:[pk stringByAppendingString:@".code"]];
        if ([s->ctl writeToFile:cp atomically:NO] && [s->code writeToFile:kp atomically:NO]) {
            [written addObject:pk];
            [items addObject:@{@"key": pk, @"want": @NO}];
        }
    }

    NSDictionary *resp = nil;
    if (items.count) {
        NSDictionary *payload = @{@"dir": reqDir, @"items": items, @"pairs": pairs};
        NSData *json = [NSJSONSerialization dataWithJSONObject:payload options:0 error:nil];
        if (json) {
            NSMutableData *line = [json mutableCopy];
            [line appendBytes:"\n" length:1];
            resp = live_daemon_roundtrip(line);
        }
    }
    [NSFileManager.defaultManager removeItemAtPath:reqDir error:nil];

    NSDictionary *okMap = [resp[@"ok"] isKindOfClass:NSDictionary.class] ? resp[@"ok"] : nil;
    NSDictionary *errMap = [resp[@"err"] isKindOfClass:NSDictionary.class] ? resp[@"err"] : nil;
    NSMutableArray<LiveReq *> *readyReqs = [NSMutableArray array];
    unsigned ok_n = 0, err_n = 0;

    os_unfair_lock_lock(&g_live_index);
    for (LiveReq *r in batch) {
        id ent = okMap[r->key];
        if ([ent isKindOfClass:NSDictionary.class] &&
            [ent[@"stage"] isKindOfClass:NSString.class] &&
            [ent[@"directory"] isKindOfClass:NSString.class]) {
            g_live_shaders[r->key] = ent;
            [readyReqs addObject:r];
            ok_n++;
        } else {
            g_live_shaders[r->key] = NSNull.null;
            err_n++;
            NSString *why = [errMap[r->key] isKindOfClass:NSString.class] ? errMap[r->key]
                          : [errMap[@"_batch"] isKindOfClass:NSString.class] ? errMap[@"_batch"]
                          : @"live translation failed";
            MLOG("[RED] live shader JIT %s failed: %s", r->key.UTF8String, why.UTF8String);
            shader_missing_note(r->key.UTF8String);
        }
    }
    NSUInteger totalCached = g_live_shaders.count;
    os_unfair_lock_unlock(&g_live_index);

    // Free stashed raw bytes for finished shaders
    os_unfair_lock_lock(&g_live_stash_lock);
    for (LiveReq *r in batch) {
        LiveStash *olds = g_live_stash[r->key];
        if (olds) {
            g_live_stash_bytes -= (olds->ctl.length + olds->code.length);
            [g_live_stash removeObjectForKey:r->key];
            [g_live_pairs removeObjectForKey:r->key];
        }
    }
    os_unfair_lock_unlock(&g_live_stash_lock);

    // Load compiled MTLLibraries & reflections off the submit thread and enqueue into warm_claim
    if (readyReqs.count == 1) {
        LiveReq *r = readyReqs[0];
        live_bg_load_and_enqueue(r->key, r->st, r->zero);
    } else if (readyReqs.count > 1) {
        dispatch_apply(readyReqs.count, dispatch_get_global_queue(QOS_CLASS_USER_INITIATED, 0), ^(size_t i) {
            @autoreleasepool {
                LiveReq *r = readyReqs[i];
                live_bg_load_and_enqueue(r->key, r->st, r->zero);
            }
        });
    }

    os_unfair_lock_lock(&g_live_req_lock);
    for (LiveReq *r in batch) [g_live_inflight removeObject:r->key];
    os_unfair_lock_unlock(&g_live_req_lock);

    atomic_fetch_add_explicit(&g_live_ready_gen, 1, memory_order_release);
    double ms = (double)(clock_gettime_nsec_np(CLOCK_UPTIME_RAW) - t0) / 1e6;
    MLOG("live shader JIT: +%u ready (%u failed) in %.0f ms (cache entries %lu)",
         ok_n, err_n, ms, (unsigned long)totalCached);
} }

// Returns: 0 = cannot live-compile (not enabled / no stashed bytes / already failed),
//          1 = queued or already in-flight asynchronously,
//          2 = already finished and ready in g_live_shaders (caller should retry load now).
static int live_request_async(NSString *key, int st, int zero) {
    live_configure();
    if (!g_live_shaders || !key || st < 0 || st >= 6) return 0;
    os_unfair_lock_lock(&g_live_index);
    id saved = g_live_shaders[key];
    os_unfair_lock_unlock(&g_live_index);
    if (saved == NSNull.null) return 0;
    if (saved) return 2;

    os_unfair_lock_lock(&g_live_stash_lock);
    int has_stash = g_live_stash[key] != nil;
    os_unfair_lock_unlock(&g_live_stash_lock);
    if (!has_stash) return 0;

    int flush_now = 0, schedule = 0;
    os_unfair_lock_lock(&g_live_req_lock);
    if (![g_live_inflight containsObject:key]) {
        [g_live_inflight addObject:key];
        LiveReq *r = [LiveReq new];
        r->key = key; r->st = st; r->zero = zero;
        [g_live_pending addObject:r];
        if (g_live_pending.count >= LIVE_BATCH_FLUSH_AT) {
            g_live_sched = 1;
            flush_now = 1;
        } else if (!g_live_sched) {
            g_live_sched = 1;
            schedule = 1;
        }
    }
    os_unfair_lock_unlock(&g_live_req_lock);

    if (flush_now) dispatch_async(g_live_q, ^{ live_drain_batch(); });
    else if (schedule) dispatch_after(dispatch_time(DISPATCH_TIME_NOW, (int64_t)LIVE_BATCH_WAIT_NS), g_live_q, ^{ live_drain_batch(); });
    return 1;
}

// Synchronous single-shader fallback (used only when DM_NVN_LIVE_SYNC=1 for unmapped stages).
static NSDictionary *live_build_sync(NSString *key, LiveStash *s) {
    NSString *pattern = [NSTemporaryDirectory() stringByAppendingPathComponent:@"nxnative-nvn.XXXXXX"];
    char directory[PATH_MAX];
    if (![pattern getFileSystemRepresentation:directory maxLength:sizeof directory] || !mkdtemp(directory)) return nil;
    NSString *request = @(directory);
    NSDictionary *entry = nil;
    if ([s->ctl writeToFile:[request stringByAppendingPathComponent:@"control"] atomically:NO] &&
        [s->code writeToFile:[request stringByAppendingPathComponent:@"code"] atomically:NO]) {
        NSString *profile = g_live_profile_env.length ? g_live_profile_env : [g_shmap_path stringByDeletingLastPathComponent];
        const char *argv[] = {g_live_python.fileSystemRepresentation, "-B", g_live_compiler.fileSystemRepresentation,
                              profile.fileSystemRepresentation, g_live_cache.fileSystemRepresentation,
                              DMSH_CHAIN, directory, key.UTF8String, NULL};
        extern char **environ;
        pid_t child;
        int err = posix_spawn(&child, argv[0], NULL, NULL, (char *const *)argv, environ);
        if (err) MLOG("[RED] NVN runtime translator: %s", strerror(err));
        else {
            int status; pid_t waited;
            do { waited = waitpid(child, &status, 0); } while (waited < 0 && errno == EINTR);
            if (waited == child && WIFEXITED(status) && WEXITSTATUS(status) == 0) {
                NSData *result = [NSData dataWithContentsOfFile:[request stringByAppendingPathComponent:@"result.json"]];
                id json = result ? [NSJSONSerialization JSONObjectWithData:result options:0 error:nil] : nil;
                if ([json isKindOfClass:NSDictionary.class] &&
                    live_stage_from_short(json[@"stage"]) != nil &&
                    [json[@"directory"] isKindOfClass:NSString.class]) entry = json;
            }
        }
    }
    [NSFileManager.defaultManager removeItemAtPath:request error:nil];
    return entry;
}

static void live_compile_sync(NSString *key, const NVNshaderData *sd) {
    if (!g_live_shaders || !sd->control || !sd->data) return;
    LiveStash *s = live_extract_stash(sd);
    if (!s) return;
    dm_host_mutex_lock(&g_live_build);
    os_unfair_lock_lock(&g_live_index);
    id saved = g_live_shaders[key];
    os_unfair_lock_unlock(&g_live_index);
    if (!saved) {
        dm_host_work++;
        NSDictionary *entry = live_build_sync(key, s);
        dm_host_work--;
        os_unfair_lock_lock(&g_live_index);
        g_live_shaders[key] = entry ?: NSNull.null;
        os_unfair_lock_unlock(&g_live_index);
        if (entry) MLOG("runtime shader %s (%s) ready", key.UTF8String, [entry[@"stage"] UTF8String]);
    }
    pthread_mutex_unlock(&g_live_build);
}
#else
static _Atomic uint32_t g_live_ready_gen;
static NSDictionary *live_lookup(__unused NSString *key) { return nil; }
static NSString *live_artifact(__unused NSString *name) { return nil; }
static NSString *live_stage_for(__unused NSString *key) { return nil; }
static int live_failed(__unused NSString *key) { return 0; }
static int live_request_async(__unused NSString *key, __unused int st, __unused int zero) { return 0; }
#endif
