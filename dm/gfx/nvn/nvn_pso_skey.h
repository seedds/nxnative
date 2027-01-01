#pragma once
#include <stddef.h>
#include <stdint.h>
#include <string.h>
#include "nvn_obj.h"
#include "nvn_pso_ds.h"

typedef struct {
    const void *vs, *fs; uint32_t cfmt[8], dfmt, sfmt, samples, blend_en, chmask, a2c; blend_st blend[8];
    va_st attr[16]; vs_st stream[16];
    uint8_t lmap[8]; const void *fsfn;
    uint32_t atest, logic;   // atest: 1 = drawn with the alpha test, the fragment from the shader's side library <key>_bx (nvn_mtl.m atest_key); last, so a prewarm row written before it reads as 0
                             // logic: 1 = drawn with a logic operation, the fragment from the side library <key>_bx (lop_key); in what was padding (0 in older rows)
    va_st attr_hi[16];       // NVN2's attributes 16 to 31 (pso_key_attr); last, so a prewarm row written before them reads as 0
    uint8_t border, sb_checked, gmem_wide, icb; // border: a sampler has a twin (border_need). sb_checked: how many bounded storage bindings of the pair do not fit and keep their length-table tests (omits FN_OFF_SB; 0 = common fast path, 255 = every test kept). Only live keys count: a row says 0, because which bindings they are is not in the key. gmem_wide: enable >1 TiB 4-level radix gmem_map fallback (FN_OFF_GMEM_WIDE; 0 = common <=1 TiB L1/L2 fast path). icb: pipeline supports execution via MTLIndirectCommandBuffer (OP_MULTI_DRAW GPU ICB path). Occupies the former uint32_t border slot (little-endian: byte 0 = border, bytes 1..3 were 0), keeping sizeof(pso_key) unchanged so older prewarm rows deserialize identically.
    uint8_t early_read_only, pool_mark_off, sparse, bias_clamp; // early_read_only: a fragment with discard can test read-only depth early. pool_mark_off: bindless pool read marks compiled out (FN_OFF_POOL_MARK).
                                                               // sparse: a bounded storage/uniform binding needs the sparse page-table fallback (omits FN_OFF_SPARSE; 0 = common non-sparse fast path, else 2). Never 1: the byte's first version wrote 1 for the fast path, and prewarm rows from it are still in the lists, so pso_skey_parse reads 1 as 0.
                                                               // bias_clamp: software polygon-offset-before-clamp mode (0=off, 1=greater, 2=less, 3=any; DM_NVN_BIAS_CLAMP). Occupies former zero padding, keeping sizeof(pso_key) unchanged.
} pso_key;
static inline va_st pso_key_attr(const pso_key *k, int a) { return a < 16 ? k->attr[a] : k->attr_hi[a - 16]; }

typedef struct {
    uint8_t kind, fbmask;
    int8_t fx[32];
} pso_fz_desc;

typedef struct { char vs[24], fs[24]; uint8_t vs_stage, fs_stage, merged, fz; pso_fz_desc fz_desc; pso_key k; } pso_skey;

// Drop blend factors when blending is disabled, and blend / mask bits for absent normal-pass attachments. Merged passes index logical blend / mask state through lmap,
// so physical formats cannot decide which logical targets to drop. Depth / stencil formats stay for MTLDevice pipelines, paired for combined storage (nvn_pso_ds.h). Normalize both live keys and old prewarm rows.
// See docs/reference/shaders.md, Pipeline keys omit unused colour state; measurements belong to the linked game notes.
static inline void pso_key_norm(pso_key *k, int merged) {
    pso_ds_pair(&k->dfmt, &k->sfmt);
    for (int i = 0; i < 8; i++) {
        if (!merged && !k->cfmt[i]) { k->blend_en &= ~(1u << i); k->chmask &= ~(0xfu << (4 * i)); }
        if (!(k->blend_en >> i & 1)) memset(&k->blend[i], 0, sizeof k->blend[i]);
        else k->blend[i].pad = 0;
    }
}

static inline void pso_skey_from(const pso_key *k, NvShader *vs, NvShader *fs, int merged, const pso_fz_desc *fz, pso_skey *out) {
    memset(out, 0, sizeof *out);
    memcpy(&out->k, k, sizeof out->k);
    out->k.sb_checked = 0;   // a count of this run's bindings (sb_live), or 255 by a switch that warm_task reads itself
    out->k.vs = out->k.fs = out->k.fsfn = NULL;
    if (vs) { memcpy(out->vs, vs->key, sizeof out->vs); out->vs_stage = (uint8_t)vs->stage; }
    if (fs && !k->bias_clamp) { memcpy(out->fs, fs->key, sizeof out->fs); out->fs_stage = (uint8_t)fs->stage; }
    out->merged = merged != 0;
    out->fz = k->fsfn != NULL;
    if (fz) memcpy(&out->fz_desc, fz, sizeof out->fz_desc);
}

static inline void pso_skey_hex(const pso_skey *key, char *out) {
    static const char hex[] = "0123456789abcdef";
    const uint8_t *p = (const uint8_t *)key;
    for (size_t i = 0; i < sizeof *key; i++) { out[i * 2] = hex[p[i] >> 4]; out[i * 2 + 1] = hex[p[i] & 15]; }
    out[sizeof *key * 2] = 0;
}

static inline int pso_skey_parse(const char *hex, pso_skey *out) {
    size_t n = sizeof *out * 2, old2 = n - 2 * (sizeof out->k.border + sizeof out->k.sb_checked + sizeof out->k.gmem_wide + sizeof out->k.icb + sizeof out->k.early_read_only + sizeof out->k.pool_mark_off + sizeof out->k.sparse + sizeof out->k.bias_clamp), old1 = old2 - 2 * sizeof out->k.attr_hi, old = old1 - 2 * (sizeof out->k.atest + sizeof out->k.logic);   // a row from before the border field, before the high attributes, or also before the alpha test field: the key without them
    if (!hex || (strlen(hex) != n && strlen(hex) != old2 && strlen(hex) != old1 && strlen(hex) != old)) return -1;
    if (strlen(hex) != n) { n = strlen(hex); memset(out, 0, sizeof *out); }
    uint8_t *p = (uint8_t *)out;
    for (size_t i = 0; i < n; i += 2) {
        int a = hex[i] >= '0' && hex[i] <= '9' ? hex[i] - '0' : hex[i] >= 'a' && hex[i] <= 'f' ? hex[i] - 'a' + 10 : hex[i] >= 'A' && hex[i] <= 'F' ? hex[i] - 'A' + 10 : -1;
        int b = hex[i + 1] >= '0' && hex[i + 1] <= '9' ? hex[i + 1] - '0' : hex[i + 1] >= 'a' && hex[i + 1] <= 'f' ? hex[i + 1] - 'a' + 10 : hex[i + 1] >= 'A' && hex[i + 1] <= 'F' ? hex[i + 1] - 'A' + 10 : -1;
        if (a < 0 || b < 0) return -1;
        p[i / 2] = (uint8_t)(a << 4 | b);
    }
    // Reject non-zero struct padding and unknown flag values:
    // keeping them would prewarm pipelines under keys live draws can never match.
    for (size_t i = offsetof(pso_skey, fz_desc) + sizeof out->fz_desc; i < offsetof(pso_skey, k); i++) if (p[i]) return -1;
    if (out->merged > 1 || out->fz > 1 || out->k.a2c > 1 || out->k.atest > 1 || out->k.logic > 1 || out->k.border > 1 ||
        out->k.sb_checked > 1 || out->k.gmem_wide > 1 || out->k.icb > 1 ||
        out->k.early_read_only > 1 || out->k.pool_mark_off > 1 || out->k.sparse > 2 || out->k.bias_clamp > 3) return -1;
    if (out->k.sparse == 1) out->k.sparse = 0;
    out->k.sb_checked = 0;   // 1 in older rows: all tests kept, or one binding that did not fit, unknown which
    pso_key_norm(&out->k, out->merged);
    return 0;
}

// The readable-tile entry point (<key>_bf / main0_f) declares every framebuffer-fetch input as float4 [[color(q)]].
// Reading an integer attachment as float violates Metal's type-matching contract and crashes Apple's MTLCompilerService
// (unable to legalize instruction in agc.read_framebuffer.Uint32...v4f32, #3741).
static inline int pso_fz_valid(const pso_skey *sk) {
    if (!sk->fz || sk->fz_desc.kind != 1) return 1;
    for (int q = 0; q < 8; q++)
        if ((sk->fz_desc.fbmask >> q & 1) && pso_color_int_kind(sk->k.cfmt[q])) return 0;
    return 1;
}

// M rows carry their optional object shader separately. They never use a tile-specialized fragment or a vertex layout.
static inline int pso_mesh_skey_parse(const char *hex, pso_skey *out) {
    if (pso_skey_parse(hex, out) || !out->vs[0] || (out->vs_stage != 4 && out->vs_stage != 7) ||
        (out->fs[0] && out->fs_stage != 1) || out->merged || out->fz || out->k.bias_clamp || out->k.icb ||
        out->k.vs || out->k.fs || out->k.fsfn || !pso_formats_valid(out->k.cfmt, out->k.dfmt, out->k.sfmt)) return -1;
    out->vs_stage = 4;   // An older prewarm S row could load this mesh with NVN2's stage 7; warm_parse also checks the shader map.
    memset(out->k.attr, 0, sizeof out->k.attr);
    memset(out->k.attr_hi, 0, sizeof out->k.attr_hi);
    memset(out->k.stream, 0, sizeof out->k.stream);
    return 0;
}
