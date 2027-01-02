// Shader reflection json → fixed-length C arrays (A: PC chain reflection; B: reflection produced by translating the original Switch shaders, route = "B", output of tools/dmsh_build.py).
// Kinds added by B: SBUFP = storage buffer device pointer (NVN storage buffer slot); SUPPORT = Ryujinx auxiliary constants; C1 = the shader's own constant segment (c[1]);
//            DRV0 / DRV2 = NVN driver constant segments c[0] (storage buffer address table) / c[2] (texture and sampler handle table)
// The json names a binding's kind with a string, DMSH_KIND_* in dmsh_abi.h (one definition for the build and the host); nvn_refl.m maps each to one of the NVN_RB_* codes below, which only the host uses
// PC shader reflection json → fixed-length C arrays (converted once when the shader is fetched; each draw only walks the arrays and does not touch NSDictionary / NSString).
// Unit test tests/t_refl.m computes the expectations by hand from real reflection.
#pragma once
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

enum { NVN_RB_CBUF = 1, NVN_RB_SAMP, NVN_RB_TEX, NVN_RB_IMG, NVN_RB_TBUF,
       NVN_RB_SBUFP, NVN_RB_SUPPORT, NVN_RB_C1, NVN_RB_DRV0, NVN_RB_DRV2, NVN_RB_SAMPT, NVN_RB_UBOP, NVN_RB_TEXU, NVN_RB_SAMPU, NVN_RB_SAMPI, NVN_RB_SBUFU, NVN_RB_TEXD, NVN_RB_SAMPD, NVN_RB_TEXA, NVN_RB_SAMPA, NVN_RB_GEOMETRY, NVN_RB_TEXP, NVN_RB_SAMPP, NVN_RB_TEXH, NVN_RB_SAMPH, NVN_RB_BORDER, NVN_RB_PUSH, NVN_RB_GMEM, NVN_RB_GMEML, NVN_RB_IMGU, NVN_RB_TBUFU, NVN_RB_CBSIZE, NVN_RB_SBUFQ, NVN_RB_TBIAS, NVN_RB_SBLEN,
       NVN_RB_RT_SCENE, NVN_RB_RT_PARAMETERS, NVN_RB_RT_ERRORS, NVN_RB_RT_INSTANCE_SBT, NVN_RB_RT_BANK0, NVN_RB_RT_BANK3, NVN_RB_RT_VFT, NVN_RB_IMGP, NVN_RB_TEXQUERY, NVN_RB_IMGQ, NVN_RB_AS, NVN_RB_TEXMETA,
       NVN_RB_END };   // one past the last kind: dm/gfx/tests/t_binding_lists.m stops building when a kind is added, until the per-draw binding lists (sh_lists_make) decide on it
// IMGP: the image pool as one array indexed by the handle's image ID, for an image handle traced to no slot (dmsh_reflect.py pool_arrays, nvn_mtl.m img_pool_gpu)
// IMGU / TBUFU: an image / a buffer texture whose handle the game keeps in uniform slot reg at byte off, as TEXU (Unreal Engine 5.4 on the Switch 2 keeps every image in c[3]). Read at encode time
// IMGQ: an image whose handle the game pushed into NVN2 push constants (c[24] at byte off, as SBUFQ). Read at encode time
// GMEM: the host's memory pool table for global memory the translator traced to no storage buffer (dmsh_abi.h DMSH_GMEM_MAP_*, nvn_mtl.m gmem_map_gpu): the shader may read, and with rw
// write, anything in any pool. GMEML: the write log of those stores (dmsh_abi.h DMSH_GMEM_LOG_*, nvn_mtl.m gml_take)
// TEXP / SAMPP: the texture / sampler pool as one array indexed by the handle's ID, for a handle the translator traced to no slot (dmsh_reflect.py pool_arrays): one argument buffer entry,
// the address of the buffer the replay keeps for the element type dtt / dpf and the pool bound at the draw (nvn_mtl.m pool_gpu). Mario Party Superstars' characters
// TEXA / SAMPA: an array of n handles in the driver table c2 that the shader indexes at run time (dmsh_reflect.py c2_array): element k = the texture / sampler of the slot whose c2 word lies
// at byte off + 8k (combined, else separate); words outside both tables give the dummy. Luigi's Mansion 3's shadow cascades
// TEXD / SAMPD: dynamic slot array (DMSH_KIND_TEX_C2D / DMSH_KIND_SAMP_C2D, proven by BindlessElimination.IsC2SlotHandle to read only c2 slots 0..31): an array of n textures / samplers indexed by
// the handle's texture / sampler ID (capped at n - 1); the replay binds slot k at element k and puts slot indices in c2 (Octopath Traveler 0, DRAGON QUEST MONSTERS: The Withered World)
// BORDER: the shader's border colour block (dmsh_abi.h DMSH_BORDER_*), filled from its twin samplers (a sampler binding with bw set) by nvn_mtl.m encode_args
// SAMPI: the sampler ID is a constant in the shader (reg = the ID; Ryujinx's SeparateConstantSamplerHandle: the handle ORs a constant sampler into a bound texture, Monster Hunter Rise)
// UBOP: device pointer of compute-stage uniform slot r (the Maxwell compute stage reads uniforms via the c0 address table + global memory)   // SAMPT: the sampler is taken from the combined handle of texture slot r (high bits = sampler ID)   // Binding kind (type in the json); IMG = writable texture (D3D u_r, NVN image slot r); TBUF = typed buffer (D3D t_r Buffer<T>, buffer texture in NVN texture slot r)
enum { NVN_DPF_FLOAT = 0, NVN_DPF_UINT, NVN_DPF_SINT, NVN_DPF_DEPTH };            // Dummy texture pixel class (determined by msl_type)
enum { NVN_CT_FLOAT = 0, NVN_CT_UINT, NVN_CT_INT };                               // Vertex input component type
// The replay's binding lists use byte counts and indices. The paired texture and border binding
// use one-based byte indices with zero reserved. Use their full range for reflected bindings:
// SnowRunner's pixel shaders reach 164 with uniform-sourced textures and border sampler twins.
#define NVN_REFL_MAXB UINT8_MAX
#define NVN_REFL_MAXV 32

enum { NVN_PE_CONST = 1, NVN_PE_ATTR, NVN_PE_UBO, NVN_PE_NEG, NVN_PE_ADD, NVN_PE_SUB, NVN_PE_MUL, NVN_PE_FMA };
enum { NVN_PE_MAX_OPS = 16 };
typedef struct {
    uint8_t op;       // NVN_PE_*
    uint8_t reg;      // ATTR: component 0..3; UBO: vertex uniform slot 0..15
    uint16_t off;     // UBO: byte offset (multiple of 4)
    float val;        // CONST: literal float
} nvn_pe_op;
typedef struct {
    uint8_t attr;     // NVN vertex attribute number (0..15)
    uint8_t z_remap;  // 1 if main0 applies fma(z, 0.5, w * 0.5) (skipped when vs->depth_zero)
    uint8_t nops[4];  // RPN op count for x, y, z, w (1..NVN_PE_MAX_OPS)
    nvn_pe_op ops[4][NVN_PE_MAX_OPS];
} nvn_pos_expr;

typedef struct {
    uint8_t kind, rw;        // rw: storage buffer access is read_write / write / device
    uint8_t dtt, dpf;        // Dummy texture when the texture slot is unbound: MTLTextureType value, pixel class
    uint16_t reg, aid;       // D3D register number, index within the argument buffer
    uint16_t off;            // TEXU / SAMPU: byte offset of the handle within the uniform buffer; SBUFU: of the 64-bit storage buffer address
    uint16_t n;              // TEXD / SAMPD, TEXA / SAMPA, and TEXU / SAMPU arrays (element k = the handle at byte 8k of the uniform buffer): array length (argument buffer entries aid .. aid + n - 1)
    uint16_t soff;           // TEXA / SAMPA: c2 byte of a separate sampler word ORed into every element's handle (handle type 1), 0 = none; TEXU / SAMPU / TBUFU: byte of the other word ORed into the handle (handle type 1) + 1, in uniform slot sreg (DMSH_SREG_C2: SAMPU's sampler is the word at that c2 byte), 0 = none
    uint8_t sreg;
    uint8_t f1d;             // Wrapped 1D fetches ("fetch1d"): slot binds use 2D rows (tbuf_as_2d), TEXP binds paired tables of 2D and native buffer textures.
    uint8_t atom;            // IMG, IMGU or IMGP: the shader runs atomics (reflection "atomic"); 2: 64-bit (texture2d<ulong>, an RG32Uint texture: pf_atomic)
    uint16_t fixw;           // CBUF: the slot's words the shader reads at fixed offsets, from its start to the end of the highest (dmsh_reflect.py "fixed"): a binding shorter than that is encoded with zeros up to there (nvn_mtl.m ub_padded)
    uint8_t bw;              // SAMP / SAMPT / SAMPU / SAMPI: a twin sampler for border colours (dmsh_rewrite.py border_emu), its bit in the BORDER block + 1; 0 = an ordinary sampler binding
    uint8_t raw_id;          // SeparateSamplerId: SAMPU's first word or TEXU/TBUFU's second word holds the sampler ID before the shift into the handle's high 12 bits
    uint16_t tbx;            // IMG / IMGU / TBUF / TBUFU: a buffer image's or buffer texture's index in the shader's offset table (TBIAS, dmsh_abi.h DMSH_TBIAS_BANK) + 1, whose coordinates the shader moves by it
                             // TEX / TEXU / TEXD / TEXA with f1d: row-fetch leads, followed by the logical widths (one of each per element)
                             // (nvn_mtl.m tbuf_lead); TEXD / TEXA of buffer textures: element 0's, element k's at tbx - 1 + k; 0 = none
    uint8_t sbx;             // SBUFU / SBUFQ: the binding's slot in the shader's length table (SBLEN, dmsh_abi.h DMSH_SBLEN_BANK) + 1, whose words bound its accesses (nvn_mtl.m sblen_put); 0 = unbounded
    uint8_t img_rd;          // IMG / IMGU / IMGP: 1 when the shader reads as well as writes the image (access::read_write)
    uint8_t ptex;            // SAMP / SAMPU / SAMPI (including border twins): the TEX / TEXU / single-element TEXA binding it samples with (SPIRV-Cross names the pair <texture> and <texture>Smplr) + 1; 0 = not known. SAMPT takes the texture of its own slot
} nvn_rbind;

typedef struct {
    int nb, abi, nv;         // Binding count, argument buffer slot, vertex input count
    nvn_rbind *b;            // nb bindings (allocated to b_cap by nvn_refl_from_json / NvShader init, or borrowed in tests when b_cap == 0)
    uint16_t b_cap;          // heap capacity of b (0 = borrowed/unowned; freed by nvn_refl_free)
    struct { uint8_t loc, ct, nvn, sh[3]; } v[NVN_REFL_MAXV];   // loc: Metal vertex attribute slot (DXBC input register); nvn: NVN vertex attribute number (the n of HLSL semantic ATTRn);
                                                                // sh[ct]: Metal attribute index of the input's shadow of that component type in the <key>_bv library (0xff = none; dmsh_vin.py)
    uint8_t has_vin;         // has a shadow-input library <key>_bv (nvn_mtl.m vin_fn)
    uint16_t tg[3];          // Compute thread group size (none = 0)
    uint32_t tg_spill;       // Compute: threadgroup memory bytes per workgroup the shader takes from a device buffer at DMSH_TG_SLOT (dmsh_rewrite.py tg_spill; 0 = none)
    uint32_t loop_sites;     // Compute: number of contained loop sites, including helpers (dmsh_rewrite.py compute_loops); 0: no containment state to bind
    uint8_t mesh_spill;      // Mesh: the stage array is a device slice of a scratch buffer bound at DMSH_MESH_SCRATCH_SLOT (dmsh_meshstage.py to_stage; nvn_geometry.inc mesh_scratch)
    struct { uint8_t reg; uint16_t word; uint32_t value; } first[4]; uint8_t nfirst;   // Stores to storage buffer words the host makes before each dispatch (dmsh_rewrite.py first_store)
    uint8_t route_b, has_c1; // Route B; has a c1 constant segment
    uint8_t bindless;        // Has TEXU / SAMPU bindings (which texture is read is known only at replay time)
    uint8_t border;          // index in b of the BORDER binding + 1, 0 = none
    uint8_t dyn;             // Has TEXD / SAMPD bindings: c2's texture and sampler tables hold slot indices for this shader
    uint16_t tbias_n;        // The offset table's length in entries (its TBIAS binding; dmsh_abi.h DMSH_TBIAS_BANK), 0 = none
    uint8_t sblen;           // Has the length table of its bounded storage buffers (an SBLEN binding; dmsh_abi.h DMSH_SBLEN_BANK)
    uint8_t has_as;          // Has stage acceleration structure bindings (NVN_RB_AS; Ampere TTU inline RayQuery)
    uint8_t sblen_fits;      // Shader has bounded storage bindings (sbx != 0) gated behind dm_sb_fits (DMSH_SB_FITS_FC); host verifies fit/ordinary whole pool at bind time
    uint16_t sbx_ubo_mask;   // Precomputed bitmask of UBO slots (reg < 16) with sbx != 0 (NVN_RB_UBOP)
    uint16_t sbx_ssbo_mask;  // Precomputed bitmask of SSBO slots (reg < 16) with sbx != 0 (NVN_RB_SBUFP)
    uint8_t pool, tex_pool, img_pool_rw;  // Has TEXP / SAMPP / IMGP bindings (pool), a marked texture pool TEXP (tex_pool), or a marked writable non-buffer image pool IMGP (img_pool_rw; dm_pool_mark)
    uint8_t htab;            // Has TEXH / SAMPH bindings (tables of a uniform buffer's handles, nvn_mtl.m htab_gpu; it also sets bindless): likewise
    uint8_t drv_read[3];     // B: reads driver segments c0 / c2 at runtime (indices 0, 2; gathered statically from the MSL at packaging time, tools/dmsh_reflect.py drv_reads)
    uint16_t c1_len;         // Length of the c1 constant segment (B; 0 / 256 / 512 / 768 across the whole library)
    // For the fully-covering-first-draw proof (dmsh_reflect.py raster_facts; missing field = not provable): vertex - position xyz taken as-is from attribute pos_attr (-1 = no), w is the constant 1 (pos_w1) or taken from the same attribute's .w;
    // fragment - may discard, writes sample_mask, bitmap of the color numbers written
    int8_t pos_attr; uint8_t pos_w1, may_discard, writes_smask, color_mask, color_known;   // color_known: the color list was recorded at packaging (color_mask can be trusted)
    uint8_t fcols, ucols, scols, fcols_known;   // fragment: bitmaps of the colour outputs main0 declares float, unsigned and signed (dmsh_reflect.py raster_facts float_colors, uint_colors, sint_colors); a target of another class takes the typed-output entry point (nvn_mtl.m pso_cls)
    uint8_t reads_prim_id;   // fragment: reads the primitive ID, so its pipelines are built whole (nvn_mtl.m pso_build_ex)
    uint8_t early_z, writes_depth;   // fragment: main0 carries [[early_fragment_tests]] (early_z) or writes [[depth(...)]] (writes_depth) (dmsh_reflect.py raster_facts)
    uint8_t pos_far;         // vertex: gl_Position z = w (dmsh_reflect.py far_plane): drawn with a depth bias past the far value and depth clamping (nvn_mtl.m draw)
    uint8_t fs_tri;          // vertex: static fullscreen triangle from vertex_id 0..2 (dmsh_reflect.py fullscreen_tri): bit 0 = proven, bit 1 = CCW in NDC, bit 2 = z in [0,w] for main0, bit 3 = z in [0,w] for main0_z
    uint8_t fs_tri_z_ubo;    // bit 0: z read from vertex UBO slot fs_tri_z_slot at byte fs_tri_z_off (constant w = fs_tri_z_w); bit 1: main0 applies GL z remap
    uint8_t fs_tri_z_slot;
    uint16_t fs_tri_z_off;
    float fs_tri_z_w;
    nvn_pos_expr *pos_expr;  // vertex: symbolic RPN for gl_Position from one float stage_in attribute + UBOs (dmsh_reflect.py pos_expr; NULL when unprovable)
    uint8_t pos_expr_owned;
    // fragment: the SPH's output map (word 18, dmsh_build.py ps_omap): 4 bits per colour output, R G B A from the low bit; the GPU writes only these components of the target.
    // omap_known: recorded at packaging (libraries of an older chain have none and get no component mask)
    uint32_t omap; uint8_t omap_known;
    // Merge B step 2 (readable-tile version <key>_bf, dmsh_fetch.py): fragment - nfc redirectable samples (the i-th: texture slot fc_reg, interpolated output fc_locn),
    // bitmap fc_mixed of texture slots with mixed use (these slots must not be redirected to read the tile), nfo outputs (each with color number fo_color); vertex - .xy of interpolated output locn is taken as-is from attribute uv_attr[locn] (-1 = no)
    uint8_t nfc, nfo;
    uint32_t fc_proj, scr_locn, fc_fpos, fc_tiled;
    // Out-of-line Merge-B fetch/affine arrays (~928 B), allocated only when needed.
    struct nvn_refl_bf {
        uint8_t fc_reg[32], fc_locn[32], fo_color[8];
        uint64_t fc_mixed[4];
        int8_t uv_attr[32], uv_aff_attr[32];
        uint32_t uv_aff[32][4];   // [sx, ox, sy, oy]
        uint32_t fc_scale[32][2];
    } *bf;
    uint8_t bf_owned;
    // gmem_map's fixed pointer sources, read before argument-block reuse as well as a fresh encode (nvn_mtl.m gmem_discover).
    uint8_t ngptr, gptr_cap;
    struct nvn_gptr { uint8_t reg; uint16_t off; } *gptr;   // up to DMSH_GPTR_MAX entries when ngptr > 0
    // Ampere LDTRAM per-vertex attributes (dmsh_rewrite.py / dmsh_pvm.py): fragment - bitmask of attribute locations L read per-vertex (pv_mask), and whether <key>_bpv exists (pv_lib);
    // vertex - pre-Apple10 mesh wrapper <key>_bm covering pvm_mask locations, pvm_prims triangles per mesh threadgroup, pvm_pull (1 = reads vertex streams via dmsh_pull slot 16).
    uint32_t pv_mask, pvm_mask; uint8_t pv_lib, pvm_prims, pvm_pull;
    uint8_t *c1;             // c1 constant segment as-is (B): c1_len bytes, malloc'd by nvn_refl_from_json (NULL without one). It was a 4 KB array; Hyrule Warriors: Age of Calamity has 6 KB segments (its soldiers' vertex shaders)
} nvn_refl;

static inline void nvn_refl_free(nvn_refl *r) {
    if (!r) return;
    if (r->b_cap) { free(r->b); r->b = NULL; r->b_cap = 0; }
    if (r->bf_owned) { free(r->bf); r->bf = NULL; r->bf_owned = 0; }
    if (r->gptr_cap) { free(r->gptr); r->gptr = NULL; r->gptr_cap = 0; }
    if (r->pos_expr_owned) { free(r->pos_expr); r->pos_expr = NULL; r->pos_expr_owned = 0; }
    free(r->c1); r->c1 = NULL;
}
static inline void nvn_refl_reset(nvn_refl *r) {
    if (!r) return;
    nvn_rbind *b = r->b; uint16_t b_cap = r->b_cap;
    struct nvn_refl_bf *bf = r->bf; uint8_t bf_owned = r->bf_owned;
    struct nvn_gptr *gptr = r->gptr; uint8_t gptr_cap = r->gptr_cap;
    if (r->pos_expr_owned) free(r->pos_expr);
    free(r->c1);
    memset(r, 0, sizeof *r);
    if (b_cap && b) memset(b, 0, (size_t)b_cap * sizeof *b);
    if (bf_owned && bf) {
        memset(bf, 0, sizeof *bf);
        memset(bf->uv_attr, -1, sizeof bf->uv_attr);
        memset(bf->uv_aff_attr, -1, sizeof bf->uv_aff_attr);
    }
    if (gptr_cap && gptr) memset(gptr, 0, (size_t)gptr_cap * sizeof *gptr);
    r->b = b; r->b_cap = b_cap;
    r->bf = bf; r->bf_owned = bf_owned;
    r->gptr = gptr; r->gptr_cap = gptr_cap;
}

#ifdef __OBJC__
#import <Foundation/Foundation.h>
// 0 on success; on failure returns non-0 and writes the reason into err (unknown binding type, fixed-length limit exceeded, missing field)
int nvn_refl_from_json(NSDictionary *j, nvn_refl *out, char *err, int errlen);
#endif
