// A pipeline archive without its shader bitcode (AIR). Plain C, shared by the host (arch_trim_file) and pso_offline.py (native_c.py).
// A lookup takes a pipeline's GPU code by its functions' hashes and never reads the bitcode, which is most of a file: 84% of Ocarina of Time's 15.8 GB, as Metal's serializer stores it
// twice, in Metal library slices beside the GPU image and inside that image (metal-tt's and metal-pack's files are the bare image). In the image, __TEXT ends with __metallib: the
// Metal libraries one after the other on 16-byte bounds, named by the table of the AIR_METALLIB note. A library is its header, its function records, the header's extension, two
// metadata sections, the bitcode, then the lists the extension names (reflection, specializations). The code and every table that finds it lie before __metallib and keep their
// bytes and places; only the libraries move.
// Why 16 zero bytes: when a function is found but not for the pipeline's state, lookupArchives compiles from the archive's bitcode. Zeros give that a clean error. The start of
// real bitcode made Apple's compiler service crash, which aborts the process or fails other compiles.
// Apple documents none of this. The walk takes what Metal of macOS 27.2.1 and metal-tt 32023 write and refuses everything else: the caller then keeps the whole file.
#include "nvn_arch_trim.h"
#include <fcntl.h>
#include <libkern/OSByteOrder.h>
#include <mach-o/fat.h>
#include <mach-o/loader.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/stat.h>
#include <unistd.h>

enum { STUB = 16, ENTRY = 40 };   // ENTRY: a row of AIR_METALLIB's table: 16 bytes of UUID, the library's offset and size, 8 bytes left as they are
typedef struct { uint64_t at, size, libs, table, count, text, sect; } image_t;   // the GPU image in the file; in it: __metallib, the table and its rows, __TEXT's command, __metallib's in it
typedef struct { uint64_t off, size, row; } lib_t;
typedef struct { char magic[4]; uint16_t kind[6]; uint64_t size, fn, fn_size, pub, pub_size, priv, priv_size, air, air_size; } lib_head;
_Static_assert(sizeof(lib_head) == 88, "a Metal library's header");

static int in(uint64_t off, uint64_t len, uint64_t size) { return off <= size && len <= size - off; }
static uint64_t up16(uint64_t v) { return (v + 15) & ~15ull; }
static int zeros(const uint8_t *p, uint64_t n) { while (n) if (p[--n]) return 0; return 1; }
static int one_of(const uint8_t *tag, const char *tags) { for (; *tags; tags += 4) if (!memcmp(tag, tags, 4)) return 1; return 0; }

static const char *image_slice(const uint8_t *m, uint64_t size, image_t *g) {
    struct fat_header h; uint32_t magic;
    if (size < sizeof(struct mach_header_64)) return "too short";
    memcpy(&magic, m, sizeof magic); memcpy(&h, m, sizeof h);
    if (magic == MH_MAGIC_64) { g->size = size; return NULL; }
    uint32_t n = OSSwapBigToHostInt32(h.nfat_arch);
    if (h.magic != OSSwapHostToBigInt32(0xcbfebabe) || n > (size - sizeof h) / sizeof(struct fat_arch)) return "another container";
    for (uint32_t i = 0; i < n; i++) {
        struct fat_arch a; memcpy(&a, m + sizeof h + i * sizeof a, sizeof a);
        uint64_t off = OSSwapBigToHostInt32(a.offset), len = OSSwapBigToHostInt32(a.size);
        if (!in(off, len, size) || len < sizeof(struct mach_header_64)) return "a slice out of bounds";
        memcpy(&magic, m + off, sizeof magic);
        if (magic == MH_MAGIC_64 && !g->size) { g->at = off; g->size = len; }
        else if (memcmp(m + off, "MTLB", 4)) return "another slice";
    }
    return g->size ? NULL : "no GPU image";
}
static const char *image_walk(const uint8_t *b, image_t *g) {
    static const char *const notes[] = {"AIR_METALLIB", "AIR_MODULE", "AIR_DESCRIPTOR", "AIR_OBJECT", "AIR_OBJECT_INDEX", "AIR_PIPELINE", "AIR_HASHES", "AIR_STRTABLE"};
    struct mach_header_64 h; memcpy(&h, b, sizeof h);
    if (h.filetype != MH_GPU_EXECUTE || h.sizeofcmds > g->size - sizeof h) return "another image header";
    uint64_t pos = sizeof h, end = pos + h.sizeofcmds, before = end;   // before: where what is not __metallib ends
    for (uint32_t i = 0; i < h.ncmds; i++) {
        struct load_command lc;
        if (end - pos < sizeof lc) return "a load command out of bounds";
        memcpy(&lc, b + pos, sizeof lc);
        if (lc.cmdsize < sizeof lc || lc.cmdsize > end - pos) return "a load command out of bounds";
        if (lc.cmd == LC_SEGMENT_64) {
            struct segment_command_64 s;
            if (lc.cmdsize < sizeof s) return "a load command out of bounds";
            memcpy(&s, b + pos, sizeof s);
            if (lc.cmdsize != sizeof s + (uint64_t)s.nsects * sizeof(struct section_64) || s.vmaddr != s.fileoff || s.vmsize != s.filesize || !in(s.fileoff, s.filesize, g->size)) return "another segment layout";
            if (!strncmp(s.segname, "__AIR_DATA", sizeof s.segname) && !s.nsects) { if (before < s.fileoff + s.filesize) before = s.fileoff + s.filesize; }
            else if (!strncmp(s.segname, "__TEXT", sizeof s.segname) && s.nsects && !g->text) {
                struct section_64 c; uint64_t at = s.fileoff;
                for (uint32_t j = 0; j < s.nsects; j++) {
                    memcpy(&c, b + (g->sect = pos + sizeof s + j * sizeof c), sizeof c);
                    if (c.offset < at || c.addr != c.offset || !in(c.offset, c.size, g->size) || (j + 1 < s.nsects) != !!strncmp(c.sectname, "__metallib", sizeof c.sectname)) return "another section layout";
                    at = c.offset + c.size;
                }
                if (at != s.fileoff + s.filesize || at != g->size) return "something after the libraries";
                g->text = pos; g->libs = c.offset;
            } else return "another segment";
        } else if (lc.cmd == LC_NOTE) {
            struct note_command n; uint64_t table[2]; int known = 0;
            if (lc.cmdsize != sizeof n) return "another note";
            memcpy(&n, b + pos, sizeof n);
            for (size_t j = 0; j < sizeof notes / sizeof *notes; j++) if (!strncmp(n.data_owner, notes[j], sizeof n.data_owner)) known = 1 + (int)j;
            if (!known || n.size != sizeof table || !in(n.offset, n.size, g->size)) return "another note";
            memcpy(table, b + n.offset, sizeof table);
            if (known == 1) { if (g->count) return "another note"; g->table = table[0]; g->count = table[1]; }
            if (before < n.offset + n.size) before = n.offset + n.size;
            if (before < table[0]) before = table[0];
        } else if (lc.cmd != LC_BUILD_VERSION && lc.cmd != LC_UUID) return "another load command";
        pos += lc.cmdsize;
    }
    if (pos != end || !g->text || !g->count || before > g->libs || g->count > g->libs / ENTRY || !in(g->table, g->count * ENTRY, g->libs)) return "another image layout";
    return NULL;
}
// The tags of a function record (lists NULL) or of a header's extension from at up to end, ENDT last: four letters, a 16-bit length, that many bytes. They are made to fit the
// stub: a record's module is the stub, a list lies nearer by what the bitcode lost. LAYR (one byte) is in the record of a vertex function that writes render_target_array_index.
// *lists: where the next list starts, as they follow each other (bounded by limit)
static int tags_fit(uint8_t *b, uint64_t at, uint64_t end, uint64_t air_size, uint64_t *lists, uint64_t limit) {
    uint64_t v[3], module = 0, off = 0, stub = STUB, zero = 0; int nmod = 0, noff = 0;
    while (end - at >= 6) {
        const uint8_t *tag = b + at; uint8_t *body = b + at + 6; uint16_t n; memcpy(&n, b + at + 4, sizeof n);
        if (n > end - at - 6) return 0;
        if (lists && n == 16 && one_of(tag, "HSRPHDYNRLSTSLST")) {
            memcpy(v, body, 16); if (v[0] != *lists || v[1] > limit - *lists) return 0;
            *lists += v[1]; v[0] -= air_size - STUB; memcpy(body, v, 8);
        } else if (!lists && n == 24 && one_of(tag, "OFFT")) { memcpy(v, body, 24); off = v[2]; noff++; memcpy(body + 16, &zero, 8); }
        else if (!lists && n == 8 && one_of(tag, "MDSZ")) { memcpy(&module, body, 8); nmod++; memcpy(body, &stub, 8); }
        else if (!one_of(tag, lists ? "UUID" : "NAMEALISTYPEHASHVERSRFLTSPCILAYR")) return 0;
        at += 6 + n;
    }
    return end - at == 4 && one_of(b + at, "ENDT") && (lists || (noff == 1 && nmod == 1 && in(off, module, air_size)));
}
// A library's part before its bitcode, b, made to fit the stub. h: its header, as it was
static const char *lib_fit(uint8_t *b, const lib_head *h) {
    uint32_t n; memcpy(&n, b + h->fn, sizeof n);
    uint64_t at = h->fn + sizeof n, end = at + h->fn_size, lists = h->air + h->air_size;
    for (; n; n--) {
        uint32_t len; if (end - at < sizeof len) return "a function record out of bounds";
        memcpy(&len, b + at, sizeof len);
        if (len < 8 || len > end - at || !tags_fit(b, at + 4, at + len, h->air_size, NULL, h->size)) return "another function record";
        at += len;
    }
    if (at != end || !tags_fit(b, end, h->pub, h->air_size, &lists, h->size) || lists != h->size) return "another library extension";
    lib_head t = *h; t.size -= h->air_size - STUB; t.air_size = STUB; memcpy(b, &t, sizeof t);
    return NULL;
}
static const char *lib_check(const uint8_t *p, uint64_t size, lib_head *h) {
    uint64_t at[9];   // the header's nine sizes and offsets
    if (size < sizeof *h) return "another library header";
    memcpy(h, p, sizeof *h); memcpy(at, p + sizeof *h - sizeof at, sizeof at);
    if (memcmp(h->magic, "MTLB\1\x80\2\0\11\0", 10) || h->size != size) return "another library header";   // format 2.9, in the Mac's files and an iPhone's alike
    for (int i = 0; i < 9; i++) if (at[i] > size) return "a library section out of bounds";
    if (h->fn != sizeof *h || h->pub < h->fn + 4 + h->fn_size || h->priv != h->pub + h->pub_size || h->air != h->priv + h->priv_size || h->air_size < STUB || !in(h->air, h->air_size, size)) return "another library layout";
    return NULL;
}
static int by_off(const void *a, const void *b) { uint64_t x = ((const lib_t *)a)->off, y = ((const lib_t *)b)->off; return (x > y) - (x < y); }
static const char *image_write(const uint8_t *b, const image_t *g, lib_t *libs, uint8_t *table, FILE *f) {
    static const uint8_t zero[STUB];
    memcpy(table, b + g->table, g->count * ENTRY);
    for (uint64_t i = 0; i < g->count; i++) { memcpy(&libs[i], table + i * ENTRY + 16, 16); libs[i].row = i; }
    qsort(libs, g->count, sizeof *libs, by_off);
    fwrite(b, 1, g->libs, f);
    uint64_t at = g->libs, out = g->libs;   // where the last library ended in the image, and in dst
    for (uint64_t i = 0; i < g->count; i++) {
        lib_t l = libs[i]; lib_head h; const char *why;
        if (l.off != up16(at) || !in(l.off, l.size, g->size) || !zeros(b + at, l.off - at)) return "libraries out of order";
        if ((why = lib_check(b + l.off, l.size, &h))) return why;
        uint8_t *head = malloc(h.air); if (!head) return "no memory";
        memcpy(head, b + l.off, h.air); why = lib_fit(head, &h);
        if (why) { free(head); return why; }
        fwrite(zero, 1, up16(out) - out, f); fwrite(head, 1, h.air, f); free(head);
        uint64_t rest = h.air + h.air_size, to[2] = {up16(out), l.size - h.air_size + STUB};
        fwrite(zero, 1, STUB, f); fwrite(b + l.off + rest, 1, l.size - rest, f);
        memcpy(table + l.row * ENTRY + 16, to, sizeof to);
        at = l.off + l.size; out = to[0] + to[1];
    }
    if (up16(at) != g->size || !zeros(b + at, g->size - at)) return "something after the libraries";
    fwrite(zero, 1, up16(out) - out, f); out = up16(out);
    struct segment_command_64 s; struct section_64 c; memcpy(&s, b + g->text, sizeof s); memcpy(&c, b + g->sect, sizeof c);
    s.vmsize = s.filesize = out - s.fileoff; c.size = out - g->libs;
    if (fseeko(f, (off_t)g->table, SEEK_SET) || fwrite(table, ENTRY, g->count, f) != g->count ||
        fseeko(f, (off_t)g->text, SEEK_SET) || fwrite(&s, sizeof s, 1, f) != 1 ||
        fseeko(f, (off_t)g->sect, SEEK_SET) || fwrite(&c, sizeof c, 1, f) != 1 || ferror(f))
        return "the copy could not be written";
    return NULL;
}
const char *arch_trim(const char *src, const char *dst) {
    struct stat st; image_t g = {0}; int fd = open(src, O_RDONLY | O_CLOEXEC);
    if (fd < 0) return "not readable";
    uint8_t *m = !fstat(fd, &st) && st.st_size > 0 ? mmap(NULL, (size_t)st.st_size, PROT_READ, MAP_PRIVATE, fd, 0) : MAP_FAILED;
    close(fd); if (m == MAP_FAILED) return "not readable";
    const char *why = image_slice(m, (uint64_t)st.st_size, &g);
    if (!why) why = image_walk(m + g.at, &g);
    if (!why) {
        lib_t *libs = calloc(g.count, sizeof *libs); uint8_t *table = malloc(g.count * ENTRY); FILE *f = libs && table ? fopen(dst, "wb") : NULL;
        why = f ? image_write(m + g.at, &g, libs, table, f) : "the copy could not be written";
        if (f && fclose(f) && !why) why = "the copy could not be written";
        if (f && why) unlink(dst);
        free(libs); free(table);
    }
    munmap(m, (size_t)st.st_size);
    return why;
}
