// Crash address formatting (preserving image+offset+raw PC for redacted/unnamed symbols) and VM census formatting.
#import <Foundation/Foundation.h>
#include <dlfcn.h>
#include <fcntl.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>
#include "../dm.h"
#include "t_dyld_cache.h"

int crash_fmt_addr(char *buf, size_t cap, const char *tag, uint64_t a, const module_t *m, const Dl_info *di);
void crash_dump_stack(FILE *f, uint64_t fp, uint64_t sp);
void crash_install(void);
void crash_set_dump_hook(void (*fn)(void));
void dm_backtrace_to(FILE *f, uint64_t fp);
void dm_vm_census(FILE *f);

static void t_tail_dump_hook(void) {
    for (int i = 0; i < 60; i++)
        fprintf(stderr, "[dm] host thread 0x%x: __workq_kernreturn+0x8\n", 0x1000 + i);
}

__attribute__((noinline)) void t_trigger_abort_for_tail(void) {
    __asm__ volatile("" ::: "memory");
    abort();
}

// Adjacent global functions in .text: a return address from a noreturn bl at the end of t_bt_caller equals t_bt_next.
__asm__(
    ".text\n.p2align 2\n"
    ".globl _t_bt_caller\n_t_bt_caller:\n"
    "    nop\n"
    "    nop\n"
    ".globl _t_bt_next\n_t_bt_next:\n"
    "    ret\n"
);
extern void t_bt_caller(void);
extern void t_bt_next(void);

void svc_guest_range(uint8_t **base, size_t *size) { *base = NULL; *size = 0; }
int thr_name_of(pthread_t pt, char *b, size_t n) { (void)pt; (void)b; (void)n; return 0; }
uint64_t now_ns(void) { struct timespec ts; clock_gettime(CLOCK_MONOTONIC, &ts); return (uint64_t)ts.tv_sec * 1000000000ull + (uint64_t)ts.tv_nsec; }

static int checks, failed;
static void expect_str(const char *name, const char *want, const char *got) {
    checks++;
    if (strcmp(want, got) != 0) {
        failed++;
        fprintf(stderr, "%s: expected '%s', got '%s'\n", name, want, got);
    }
}
static void expect_has(const char *name, const char *haystack, const char *needle) {
    checks++;
    if (!strstr(haystack, needle)) {
        failed++;
        fprintf(stderr, "%s: missing '%s' in:\n%s\n", name, needle, haystack);
    }
}

static char *read_tmpfile(FILE *tf) {
    long sz = fseek(tf, 0, SEEK_END) == 0 ? ftell(tf) : -1;
    char *out = NULL;
    if (sz > 0 && fseek(tf, 0, SEEK_SET) == 0) {
        out = calloc(1, (size_t)sz + 1);
        if (out && fread(out, 1, (size_t)sz, tf) != (size_t)sz) {
            free(out);
            out = NULL;
        }
    }
    fclose(tf);
    return out;
}

static char *run_stack_dump(uint64_t fp, uint64_t sp) {
    FILE *tf = tmpfile();
    if (!tf) return NULL;
    crash_dump_stack(tf, fp, sp);
    return read_tmpfile(tf);
}

static char *run_backtrace(uint64_t fp) {
    FILE *tf = tmpfile();
    if (!tf) return NULL;
    dm_backtrace_to(tf, fp);
    return read_tmpfile(tf);
}

int main(void) { @autoreleasepool {
    char buf[256];

    // 1. Guest module offset
    module_t mod;
    memset(&mod, 0, sizeof mod);
    snprintf(mod.name, sizeof mod.name, "main");
    mod.base = (uint8_t *)0x115800000ull;
    crash_fmt_addr(buf, sizeof buf, "pc", 0x115801234ull, &mod, NULL);
    expect_str("guest module", " pc=main+0x1234", buf);

    // 2. Named host symbol
    Dl_info di = {0};
    di.dli_fname = "/private/var/containers/Bundle/DmIOS.app/DmIOS";
    di.dli_fbase = (void *)0x100998000ull;
    di.dli_sname = "pkg_edges_take";
    di.dli_saddr = (void *)0x100a425bcull;
    crash_fmt_addr(buf, sizeof buf, "lr", 0x100a42728ull, NULL, &di);
    expect_str("named symbol", " lr=pkg_edges_take+0x16c", buf);

    // 3. Redacted iOS framework symbol preserves image basename, image-relative offset, and raw PC
    memset(&di, 0, sizeof di);
    di.dli_fname = "/System/Library/Frameworks/Metal.framework/Metal";
    di.dli_fbase = (void *)0x1f8000000ull;
    di.dli_sname = "<redacted>";
    di.dli_saddr = (void *)0x1f8012000ull;
    crash_fmt_addr(buf, sizeof buf, "", 0x1f8012340ull, NULL, &di);
    expect_str("redacted framework", " Metal+0x12340(0x1f8012340)", buf);

    // 4. Missing symbol name with image filename
    di.dli_sname = NULL;
    di.dli_fname = "/usr/lib/system/libdispatch.dylib";
    di.dli_fbase = (void *)0x19d000000ull;
    crash_fmt_addr(buf, sizeof buf, "pc", 0x19d0040e4ull, NULL, &di);
    expect_str("unnamed dylib", " pc=libdispatch.dylib+0x40e4(0x19d0040e4)", buf);

    // 5. Redacted with no image filename falls back to raw hex
    memset(&di, 0, sizeof di);
    di.dli_sname = "<redacted>";
    crash_fmt_addr(buf, sizeof buf, "", 0x123456780ull, NULL, &di);
    expect_str("redacted without image", " 0x123456780", buf);

    // 6. No dladdr hit
    crash_fmt_addr(buf, sizeof buf, "addr", 0xdeadbeef0ull, NULL, NULL);
    expect_str("no dladdr", " addr=0xdeadbeef0", buf);

    // 7. VM census emits sub-GB/GB formatted free gaps, classifies dyld shared-cache submaps as system, and surfaces real file mappings in top file
    FILE *tf = tmpfile();
    if (!tf) return 2;
    void *anon = mmap(NULL, 4 << 20, PROT_NONE, MAP_PRIVATE | MAP_ANON, -1, 0);
    const size_t fmap_sz = 40u << 20;
    void *fmap = MAP_FAILED;
    FILE *backing = tmpfile();
    if (backing && ftruncate(fileno(backing), (off_t)fmap_sz) == 0)
        fmap = mmap(NULL, fmap_sz, PROT_READ, MAP_SHARED, fileno(backing), 0);
    dm_vm_census(tf);
    long sz = fseek(tf, 0, SEEK_END) == 0 ? ftell(tf) : -1;
    char *out = NULL;
    if (sz > 0 && fseek(tf, 0, SEEK_SET) == 0) {
        out = calloc(1, (size_t)sz + 1);
        if (out && fread(out, 1, (size_t)sz, tf) != (size_t)sz) {
            free(out);
            out = NULL;
        }
    }
    fclose(tf);
    if (fmap != MAP_FAILED) munmap(fmap, fmap_sz);
    if (backing) fclose(backing);
    if (anon != MAP_FAILED) munmap(anon, 4 << 20);
    if (!out) {
        fputs("could not read VM census output\n", stderr);
        return 2;
    }

    expect_has("census header", out, "[dm] address space:");
    expect_has("census largest free", out, "largest free ");
    expect_has("census class line", out, "[dm] address space by class (GB):");
    expect_has("census top regions line", out, "[dm] address space regions:");
    expect_has("census top file", out, "top file:");
    expect_has("census top other", out, "top other(!31):");
    {
        double fgb = -1.0, sgb = -1.0;
        const char *fp = strstr(out, " file ");
        const char *sp = strstr(out, " system ");
        if (fp) sscanf(fp, " file %lf", &fgb);
        if (sp) sscanf(sp, " system %lf", &sgb);
        t_dyld_cache_t dc = t_dyld_cache();   // the cache as the kernel maps it here: its size depends on the OS (t_dyld_cache.h)
        checks++;
        if (!dc.base_in) { failed++; fprintf(stderr, "dyld shared cache base is not in a submap (submaps %.2f GB)\n", dc.bytes / 1073741824.0); }
        checks++;   // the census prints two decimals
        if (sgb < dc.bytes / 1073741824.0 - 0.01) { failed++; fprintf(stderr, "census dyld shared cache classified as system: got %.2f GB, its submaps are %.2f GB\n", sgb, dc.bytes / 1073741824.0); }
        checks++;
        if (fgb < 0.0 || fgb >= 2.0) { failed++; fprintf(stderr, "census file not inflated by dyld shared cache: got %.2f GB\n", fgb); }
    }
    if (fmap != MAP_FAILED) {
        char want[64];
        snprintf(want, sizeof want, "%#llx+40.00 MB(r--)", (unsigned long long)(uintptr_t)fmap);
        const char *tfp = strstr(out, "top file:");
        const char *top = tfp ? strstr(tfp, "; top other") : NULL;
        checks++;
        if (!tfp || !top || !strstr(tfp, want) || strstr(tfp, want) > top) {
            failed++;
            fprintf(stderr, "census top file missing real 40 MB mapping '%s' in:\n%s\n", want, out);
        }
    }
    free(out);

    // 8. Stack dump and scan stop cleanly at unmapped/guard boundaries above and below sp (issue #3482)
    {
        size_t pg = (size_t)getpagesize();
        uint8_t *blk = mmap(NULL, pg * 3, PROT_READ | PROT_WRITE, MAP_PRIVATE | MAP_ANON, -1, 0);
        if (blk == MAP_FAILED) {
            fputs("mmap stack test block failed\n", stderr);
            return 2;
        }
        if (mprotect(blk, pg, PROT_NONE) != 0 || mprotect(blk + pg * 2, pg, PROT_NONE) != 0) {
            munmap(blk, pg * 3);
            fputs("mprotect stack test guards failed\n", stderr);
            return 2;
        }
        uint8_t *rw_lo = blk + pg;
        uint8_t *rw_hi = blk + pg * 2;
        mod.size = 0x1000000;
        g_mod = &mod;
        g_nmod = 1;

        // 8a. Top of big stack (sp = top - 16): scan hits upper guard at +16 without faulting
        uint64_t sp_top = (uint64_t)(uintptr_t)(rw_hi - 16);
        *(uint64_t *)(rw_hi - 32) = (uint64_t)(uintptr_t)mod.base + 0x1234;
        *(uint64_t *)(rw_hi - 8) = (uint64_t)(uintptr_t)mod.base + 0x8e51ec;
        char *s_top = run_stack_dump(sp_top, sp_top);
        if (!s_top) { g_mod = NULL; g_nmod = 0; munmap(blk, pg * 3); return 2; }
        expect_has("stack top [-16]", s_top, "[-16]main+0x1234");
        expect_has("stack top [+8]", s_top, "[+8]main+0x8e51ec\n");
        free(s_top);

        // 8b. Near bottom guard (sp = lo + 16): words below sp in lower guard print '?' instead of faulting
        memset(rw_lo, 0, pg);
        uint64_t sp_bot = (uint64_t)(uintptr_t)(rw_lo + 16);
        *(uint64_t *)(rw_lo + 8) = (uint64_t)(uintptr_t)mod.base + 0x2000;
        *(uint64_t *)(rw_lo + 40) = (uint64_t)(uintptr_t)mod.base + 0x3000;
        char *s_bot = run_stack_dump(sp_bot, sp_bot);
        if (!s_bot) { g_mod = NULL; g_nmod = 0; munmap(blk, pg * 3); return 2; }
        expect_has("stack bottom guard ?", s_bot, "\n[dm]   ? ? ? ?");
        expect_has("stack bottom [-8]", s_bot, "[-8]main+0x2000");
        expect_has("stack bottom [+24]", s_bot, "[+24]main+0x3000\n");
        free(s_bot);

        // 8c. Stack overflow inside lower guard (sp = lo - 32): skips guard words and still scans live stack above
        memset(rw_lo, 0, pg);
        uint64_t sp_ovf = (uint64_t)(uintptr_t)(rw_lo - 32);
        *(uint64_t *)(rw_lo + 16) = (uint64_t)(uintptr_t)mod.base + 0x4000;
        char *s_ovf = run_stack_dump(sp_ovf, sp_ovf);
        if (!s_ovf) { g_mod = NULL; g_nmod = 0; munmap(blk, pg * 3); return 2; }
        expect_has("stack overflow guard ?", s_ovf, "\n[dm]   ? ? ? ?");
        expect_has("stack overflow [+48]", s_ovf, "[+48]main+0x4000\n");
        free(s_ovf);

        // 8d. Tiny sp (< 0x100): no unsigned address underflow
        char *s_tiny = run_stack_dump(0, 0x20);
        if (!s_tiny) { g_mod = NULL; g_nmod = 0; munmap(blk, pg * 3); return 2; }
        expect_has("tiny sp header", s_tiny, "[dm] stack scan sp=0x20:\n");
        free(s_tiny);

        g_mod = NULL;
        g_nmod = 0;
        munmap(blk, pg * 3);
    }

    // 9. Return addresses at the end of a function (noreturn bl) resolve to the caller, not +0 of the next symbol (issue #3766)
    {
        uint64_t caller = (uint64_t)(uintptr_t)t_bt_caller;
        uint64_t next = (uint64_t)(uintptr_t)t_bt_next;
        checks++;
        if (next != caller + 8) {
            failed++;
            fprintf(stderr, "adjacent test symbols separated: caller=%#llx next=%#llx\n",
                    (unsigned long long)caller, (unsigned long long)next);
        }

        mod.size = 0x1000000;
        g_mod = &mod;
        g_nmod = 1;

        uint64_t frames[3][2];
        frames[2][0] = 0;
        frames[2][1] = (uint64_t)(uintptr_t)mod.base + 0x1234;   // guest return address stays exact
        frames[1][0] = (uint64_t)(uintptr_t)frames[2];
        frames[1][1] = caller + 4;                               // mid-function return address stays exact
        frames[0][0] = (uint64_t)(uintptr_t)frames[1];
        frames[0][1] = next;                                     // return address after noreturn bl at end of t_bt_caller

        char *bt = run_backtrace((uint64_t)(uintptr_t)frames[0]);
        g_mod = NULL;
        g_nmod = 0;
        if (!bt) {
            fputs("could not read backtrace output\n", stderr);
            return 2;
        }
        expect_str("noreturn backtrace", "[dm] bt: t_bt_caller+0x8 t_bt_caller+0x4 main+0x1234\n", bt);
        free(bt);

        // Non-return-address lookup (e.g. pc) at t_bt_next still resolves to t_bt_next+0
        Dl_info next_di = {0};
        checks++;
        if (!dladdr((void *)next, &next_di) || !next_di.dli_sname || strcmp(next_di.dli_sname, "t_bt_next") != 0) {
            failed++;
            fprintf(stderr, "exact lookup for t_bt_next failed: got %s\n", next_di.dli_sname ? next_di.dli_sname : "(null)");
        }
    }

    // 10. Full crash dump keeps the fault location and backtrace in the tail after g_dump_hook (issues #4760, #4719)
    {
        FILE *logf = tmpfile();
        if (!logf) {
            fputs("tmpfile for crash tail test failed\n", stderr);
            return 2;
        }
        fflush(stdout);
        fflush(stderr);
        pid_t pid = fork();
        if (pid < 0) {
            fclose(logf);
            fputs("fork for crash tail test failed\n", stderr);
            return 2;
        }
        if (pid == 0) {
            dup2(fileno(logf), STDERR_FILENO);
            fclose(logf);
            crash_set_dump_hook(t_tail_dump_hook);
            crash_install();
            t_trigger_abort_for_tail();
            _exit(0);
        }
        int status = 0;
        while (waitpid(pid, &status, 0) < 0) {}
        checks++;
        if (!WIFEXITED(status) || WEXITSTATUS(status) != 128 + SIGABRT) {
            failed++;
            fprintf(stderr, "crash tail child exited unexpectedly: status=%#x\n", status);
        }
        char *dump = read_tmpfile(logf);
        if (!dump) {
            fputs("could not read crash tail output\n", stderr);
            return 2;
        }
        const char *hdr = strstr(dump, "[dm] CRASH sig=6");
        const char *last_thread = strstr(dump, "[dm] host thread 0x103b: __workq_kernreturn+0x8\n");
        const char *tail_hdr = strstr(dump, "[dm] end of crash dump: sig=6");
        const char *tail_bt = strstr(dump, "[dm] crash bt:");
        checks++;
        if (!hdr || !last_thread || !tail_hdr || !tail_bt) {
            failed++;
            fprintf(stderr, "crash tail missing expected sections (hdr=%d thread=%d tail=%d bt=%d)\n",
                    hdr != NULL, last_thread != NULL, tail_hdr != NULL, tail_bt != NULL);
        } else {
            checks++;
            if (!(hdr < last_thread && last_thread < tail_hdr && tail_hdr < tail_bt)) {
                failed++;
                fprintf(stderr, "crash tail ordering wrong: hdr=%td thread=%td tail=%td bt=%td\n",
                        hdr - dump, last_thread - dump, tail_hdr - dump, tail_bt - dump);
            }
            // Header still appears once so log parsers matching "CRASH sig=" see only the header.
            const char *hdr_nl = strchr(hdr, '\n');
            checks++;
            if (!hdr_nl || strstr(hdr_nl, "CRASH sig=") != NULL) {
                failed++;
                fputs("CRASH sig= appeared more than once\n", stderr);
            }
            // Tail fields match the header's addr/pc/lr fields verbatim.
            const char *hdr_addr = strstr(hdr, " addr=");
            const char *hdr_sp = hdr_addr ? strstr(hdr_addr, " sp=") : NULL;
            const char *tail_addr = strstr(tail_hdr, " addr=");
            const char *tail_nl = tail_addr ? strchr(tail_addr, '\n') : NULL;
            checks++;
            if (!hdr_addr || !hdr_sp || !tail_addr || !tail_nl ||
                (size_t)(hdr_sp - hdr_addr) != (size_t)(tail_nl - tail_addr) ||
                memcmp(hdr_addr, tail_addr, (size_t)(hdr_sp - hdr_addr)) != 0) {
                failed++;
                fprintf(stderr, "crash tail fields do not match header:\nhdr:  %.*s\ntail: %.*s\n",
                        hdr_addr && hdr_sp ? (int)(hdr_sp - hdr_addr) : 0, hdr_addr ? hdr_addr : "",
                        tail_addr && tail_nl ? (int)(tail_nl - tail_addr) : 0, tail_addr ? tail_addr : "");
            }
            // Tail backtrace identifies the aborting caller (not only __pthread_kill).
            const char *bt_nl = strchr(tail_bt, '\n');
            const char *caller = strstr(tail_bt, "t_trigger_abort_for_tail");
            checks++;
            if (!bt_nl || !caller || caller > bt_nl) {
                failed++;
                fprintf(stderr, "crash tail bt missing t_trigger_abort_for_tail:\n%s\n", tail_bt);
            }
        }
        free(dump);
    }

    printf("t_crash_diag: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
