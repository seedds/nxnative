#define _POSIX_C_SOURCE 200809L
#include <stddef.h>
#include <stdint.h>
#include <string.h>

// The parser needs only pso_skey. This is the part of NvShader used by the writer in the same header.
typedef struct { int stage; char key[24]; } NvShader;
#include "nvn_pso_skey.h"

typedef struct {
    char vs[24];
    char fs[24];
    uint8_t valid;
    uint8_t vs_stage;
    uint8_t fs_stage;
    uint8_t pad;
    uint8_t norm[sizeof(pso_skey)];
} prewarm_parsed_t;

static inline int is_lower_hex(unsigned char c) {
    return (c >= '0' && c <= '9') || (c >= 'a' && c <= 'f');
}

static inline int is_hex16(const unsigned char *p) {
    for (int i = 0; i < 16; i++)
        if (!is_lower_hex(p[i])) return 0;
    return 1;
}

static inline int is_lib18(const unsigned char *p) {
    return is_hex16(p) && p[16] == '_' && p[17] == 'b';
}

static int is_valid_row(const unsigned char *r, size_t rlen) {
    if (rlen >= 3 && r[0] == 'R' && r[1] == '\t') {
        for (size_t i = 2; i < rlen; i++)
            if (!is_lower_hex(r[i])) return 0;
        return 1;
    }
    if (rlen == 20 && r[0] == 'C' && r[1] == '\t')
        return is_lib18(r + 2);
    if (rlen == 22 && r[0] == 'S' && r[1] == '\t')
        return is_lib18(r + 2) && r[20] == '\t' && r[21] >= '0' && r[21] <= '7';
    if (rlen == 35 && r[0] == 'G' && r[1] == '\t')
        return is_hex16(r + 2) && r[18] == '\t' && is_hex16(r + 19);
    if (rlen >= 5 && r[0] == 'M' && r[1] == '\t') {
        size_t hex_off = 0;
        if (r[2] == '-' && r[3] == '\t')
            hex_off = 4;
        else if (rlen >= 22 && is_lib18(r + 2) && r[20] == '\t')
            hex_off = 21;
        if (!hex_off || hex_off >= rlen) return 0;
        for (size_t i = hex_off; i < rlen; i++)
            if (!is_lower_hex(r[i])) return 0;
        return 1;
    }
    return 0;
}

static int library_name(const char key[24], int allow_bgv) {
    return strspn(key, "0123456789abcdef") == 16 &&
        (!strcmp(key + 16, "_b") || (allow_bgv && !strcmp(key + 16, "_bgv")));
}

size_t prewarm_skey_size(void) { return sizeof(pso_skey); }
size_t prewarm_parsed_size(void) { return sizeof(prewarm_parsed_t); }
size_t prewarm_sparse_offset(void) { return offsetof(pso_skey, k) + offsetof(pso_key, sparse); }
size_t prewarm_sb_checked_offset(void) { return offsetof(pso_skey, k) + offsetof(pso_key, sb_checked); }

// Validate rows in buf[offset..len). Returns 0 if every checked row matches ROW, else the failing line number.
size_t prewarm_validate_rows(const unsigned char *buf, size_t offset, size_t len,
                             int allow_comments, size_t start_line) {
    size_t pos = offset, line_no = start_line;
    while (pos < len) {
        const unsigned char *nl = memchr(buf + pos, '\n', len - pos);
        if (!nl && !allow_comments) return line_no;
        size_t rlen = nl ? (size_t)(nl - (buf + pos)) : (len - pos);
        const unsigned char *r = buf + pos;
        if (allow_comments && (rlen == 0 || r[0] == '#')) {
            // Fall back to Python splitlines() if a comment contains CR, other control chars, or non-ASCII linebreaks.
            for (size_t i = 0; i < rlen; i++)
                if (r[i] >= 0x80 || (r[i] < 0x20 && r[i] != '\t')) return line_no;
        } else if (!is_valid_row(r, rlen)) {
            return line_no;
        }
        pos = nl ? (size_t)(nl - buf) + 1 : len;
        line_no++;
    }
    return 0;
}

// Parse newline-delimited "<R|M>\t<hex>" queries into out[0..max_out).
size_t prewarm_parse_batch(const char *buf, size_t len, prewarm_parsed_t *out, size_t max_out) {
    size_t pos = 0, count = 0;
    char tmp[sizeof(pso_skey) * 2 + 16];
    while (pos < len && count < max_out) {
        const char *nl = memchr(buf + pos, '\n', len - pos);
        size_t rlen = nl ? (size_t)(nl - (buf + pos)) : (len - pos);
        const char *r = buf + pos;
        prewarm_parsed_t *dst = &out[count];
        pso_skey key;
        if (rlen > 2 && r[1] == '\t' && (r[0] == 'R' || r[0] == 'M') &&
            rlen - 2 < sizeof(tmp) && !memchr(r + 2, '\0', rlen - 2)) {
            memcpy(tmp, r + 2, rlen - 2);
            tmp[rlen - 2] = '\0';
            if (!(r[0] == 'R' ? pso_skey_parse(tmp, &key) : pso_mesh_skey_parse(tmp, &key)) &&
                memchr(key.vs, 0, sizeof key.vs) && memchr(key.fs, 0, sizeof key.fs) &&
                library_name(key.vs, r[0] == 'R' && key.vs_stage == 0) &&
                (!key.fs[0] || library_name(key.fs, 0)) &&
                !key.k.vs && !key.k.fs && !key.k.fsfn &&
                pso_formats_valid(key.k.cfmt, key.k.dfmt, key.k.sfmt) && pso_fz_valid(&key)) {
                memcpy(dst->vs, key.vs, sizeof key.vs);
                memcpy(dst->fs, key.fs, sizeof key.fs);
                dst->valid = 1;
                dst->vs_stage = key.vs_stage;
                dst->fs_stage = key.fs_stage;
                dst->pad = 0;
                memcpy(dst->norm, &key, sizeof key);
            } else {
                dst->valid = 0;
            }
        } else {
            dst->valid = 0;
        }
        count++;
        pos = nl ? (size_t)(nl - buf) + 1 : len;
    }
    return count;
}
