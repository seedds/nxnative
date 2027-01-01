// Reflection conversion unit tests: B reflection json (dmsh_build.py's <key>_b.json, the translation of the original Switch shaders) → C arrays. Every case is written here: the two
// real-shader cases are cut down from Super Mario Bros. Wonder's translation (chain f0f7a7b25de7), their field values copied from the json text, so the test needs no game files
// Dummy texture type MTLTextureType: 1D=0 1DArray=1 2D=2 2DArray=3 Cube=5 CubeArray=6 3D=7
#import "../nvn/nvn_refl.h"
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <stdio.h>
#include <string.h>
#include "../nvn/dmsh_abi.h"

enum { C = NVN_RB_CBUF, S = NVN_RB_SAMP, T = NVN_RB_TEX, I = NVN_RB_IMG, TB = NVN_RB_TBUF };
enum { F = NVN_DPF_FLOAT, U = NVN_DPF_UINT, D = NVN_DPF_DEPTH };
static int fail, n;
static void check(const char *what, long want, long got) {
    n++; int ok = want == got; fail += !ok;
    if (!ok) printf("  %-40s expected %ld → got %ld ✗\n", what, want, got);
}

int main(void) { @autoreleasepool {
    nvn_refl r; char err[160] = "";
    {
        NSMutableArray *bindings = [NSMutableArray array];
        [bindings addObject:@{@"kind": @"samp", @"reg": @0, @"arg_id": @0, @"msl_name": @"lateTexSmplr", @"msl_type": @"sampler"}];
        for (int i = 1; i < NVN_REFL_MAXB - 1; i++)
            [bindings addObject:@{@"kind": @"support", @"arg_id": @(i)}];
        [bindings addObject:@{@"kind": @"tex", @"reg": @0, @"arg_id": @(NVN_REFL_MAXB - 1), @"msl_name": @"lateTex", @"msl_type": @"texture2d<float>"}];
        NSDictionary *j = @{@"route": @"B", @"bindings": bindings};
        check("binding capacity: conversion", 0, nvn_refl_from_json(j, &r, err, sizeof err));
        check("binding capacity: count", 255, r.nb);
        check("binding capacity: one-based texture index", 255, r.b[0].ptex);
        [bindings addObject:@{@"kind": @"support", @"arg_id": @(NVN_REFL_MAXB)}];
        check("binding capacity: excess rejected", 1, nvn_refl_from_json(j, &r, err, sizeof err) != 0);
    }
    {   // Pointer discovery is metadata on the existing pool-table binding; there is no new GPU argument.
        NSMutableDictionary *b = [@{@"kind": @"gmem_map", @"arg_id": @0, @"msl_name": @"cp_s0", @"pointers": @[@[@1, @8], @[@0, @0]]} mutableCopy];
        NSDictionary *j = @{@"route": @"B", @"bindings": @[b]};
        check("raw pointers: conversion", 0, nvn_refl_from_json(j, &r, err, sizeof err));
        check("raw pointers: existing table kind", NVN_RB_GMEM, r.b[0].kind); check("raw pointers: count", 2, r.ngptr);
        check("raw pointers: slot", 1, r.gptr[0].reg); check("raw pointers: byte", 8, r.gptr[0].off);
        for (id invalid in @[@[@[@16, @0]], @[@[@0, @65529]], @[@[@0]], @[@[@"bad", @0]], @"bad"]) {
            b[@"pointers"] = invalid; check("raw pointers: malformed source rejected", 1, nvn_refl_from_json(j, &r, err, sizeof err) != 0);
        }
        NSMutableArray *many = [NSMutableArray array]; for (int i = 0; i <= DMSH_GPTR_MAX; i++) [many addObject:@[@0, @(8 * i)]];
        b[@"pointers"] = many; check("raw pointers: too many rejected", 1, nvn_refl_from_json(j, &r, err, sizeof err) != 0);
    }
    {   // A direct texture handle in the sampler table binds one argument.
        NSMutableDictionary *b = [@{@"kind": @"tex_c2a", @"off": @(DMSH_C2_SAMP + DMSH_C2_ROW),
            @"msl_name": @"fp_t_tcb_15C", @"msl_type": @"texture2d<float>"} mutableCopy];
        NSDictionary *j = @{@"route": @"B", @"bindings": @[b]};
        check("sampler-table texture: conversion", 0, nvn_refl_from_json(j, &r, err, sizeof err));
        check("sampler-table texture: replay kind", NVN_RB_TEXA, r.b[0].kind);
        check("sampler-table texture: one element", 1, r.b[0].n);
        check("sampler-table texture: c2 offset", DMSH_C2_SAMP + DMSH_C2_ROW, r.b[0].off);
        check("sampler-table texture: Metal type", MTLTextureType2D, r.b[0].dtt);
        for (NSNumber *offset in @[@(DMSH_C2_SAMP - DMSH_C2_ROW), @(DMSH_C2_SAMP + 1), @(DMSH_C2_SAMP + DMSH_C2_ROW * DMSH_C2_SEP_SLOTS)]) {
            b[@"off"] = offset;
            check("sampler-table texture: invalid offset", 1, nvn_refl_from_json(j, &r, err, sizeof err) != 0);
        }
    }
    {   // A row-wrapped BUFFER binding has a lead group followed by logical widths.
        NSArray *forms = @[
            @{@"kind": @"tex", @"reg": @0, @"msl_name": @"cp_t_tcb_8", @"msl_type": @"texture2d<uint>"},
            @{@"kind": @"tex_ubo", @"reg": @0, @"msl_name": @"cp_t_cb3_A", @"msl_type": @"texture2d<uint>"},
            @{@"kind": @"tex_ubo", @"reg": @0, @"msl_name": @"cp_t_cb3_A", @"msl_type": @"array<texture2d<uint>, 2>"},
            @{@"kind": @DMSH_KIND_TEX_C2D, @"msl_name": @"cp_t_cb0_40000000", @"msl_type": @"array<texture2d<uint>, 2>"},
            @{@"kind": @"tex_c2a", @"off": @0, @"soff": @0, @"msl_name": @"cp_t_cb2_0", @"msl_type": @"array<texture2d<uint>, 2>"}];
        for (NSDictionary *form in forms) {
            NSMutableDictionary *binding = [form mutableCopy]; binding[@"fetch1d"] = @YES; binding[@"tbx"] = @0;
            NSMutableDictionary *table = [@{@"kind": @"tbias", @"n": @4, @"msl_name": @"cp_c17"} mutableCopy];
            NSDictionary *j = @{@"route": @"B", @"bindings": @[table, binding]};
            check("row binding: conversion succeeds", 0, nvn_refl_from_json(j, &r, err, sizeof err));
            check("row binding: fetch1d preserved", 1, r.b[1].f1d);
            check("row binding: lead index", 1, r.b[1].tbx);
            binding[@"tbx"] = @3;
            check("row binding: width past declared table rejected", 1, nvn_refl_from_json(j, &r, err, sizeof err) != 0);
            binding[@"tbx"] = @511; table[@"n"] = @512;
            check("row binding: width past capacity rejected", 1, nvn_refl_from_json(j, &r, err, sizeof err) != 0);
            binding[@"tbx"] = @0; [binding removeObjectForKey:@"fetch1d"];
            check("ordinary 2D offset metadata rejected", 1, nvn_refl_from_json(j, &r, err, sizeof err) != 0);
        }
    }
    {   // proven dynamic c2 slot arrays (tex_c2d / samp_c2d): accepted without profile key; unproven cb0_40000000 and pool-conflicting shaders rejected
        NSDictionary *ok = @{@"route": @"B", @"bindings": @[
            @{@"kind": @DMSH_KIND_TBIAS, @"n": @32, @"arg_id": @0, @"msl_name": @"vp_c26"},
            @{@"kind": @DMSH_KIND_TEX_C2D, @"arg_id": @1, @"msl_name": @"vp_tb_cb0_40000000", @"msl_type": @"array<texture_buffer<float>, 32>", @"tbx": @0},
            @{@"kind": @DMSH_KIND_SAMP_C2D, @"arg_id": @33, @"msl_name": @"vp_s_cb0_40000000", @"msl_type": @"array<sampler, 32>"}]};
        check("c2d slot array: conversion succeeds", 0, nvn_refl_from_json(ok, &r, err, sizeof err));
        check("c2d slot array: dyn flag set", 1, r.dyn);
        check("c2d slot array: texture kind", NVN_RB_TEXD, r.b[1].kind);
        check("c2d slot array: texture type", MTLTextureTypeTextureBuffer, r.b[1].dtt);
        check("c2d slot array: texture len", 32, r.b[1].n);
        check("c2d slot array: texture tbx", 1, r.b[1].tbx);
        check("c2d slot array: sampler kind", NVN_RB_SAMPD, r.b[2].kind);
        check("c2d slot array: sampler len", 32, r.b[2].n);

        NSDictionary *unproven = @{@"route": @"B", @"bindings": @[
            @{@"kind": @DMSH_KIND_TBUF, @"arg_id": @0, @"msl_name": @"vp_tb_cb0_40000000", @"msl_type": @"array<texture_buffer<float>, 32>"}]};
        check("unproven cb0_40000000 rejected", 1, nvn_refl_from_json(unproven, &r, err, sizeof err) != 0);

        NSDictionary *conflict_tex = @{@"route": @"B", @"bindings": @[
            @{@"kind": @DMSH_KIND_TEX_C2D, @"arg_id": @0, @"msl_name": @"vp_tb_cb0_40000000", @"msl_type": @"array<texture_buffer<float>, 32>"},
            @{@"kind": @DMSH_KIND_TEX_POOL, @"arg_id": @32, @"msl_name": @"vp_t2d_cb0_40000000", @"msl_type": @"constant spvPool_vp_t2d_cb0_40000000*", @"elem": @"texture2d<float>"}]};
        check("c2d + tex_pool rejected", 1, nvn_refl_from_json(conflict_tex, &r, err, sizeof err) != 0);

        NSDictionary *conflict_samp = @{@"route": @"B", @"bindings": @[
            @{@"kind": @DMSH_KIND_TEX_C2D, @"arg_id": @0, @"msl_name": @"vp_tb_cb0_40000000", @"msl_type": @"array<texture_buffer<float>, 32>"},
            @{@"kind": @DMSH_KIND_SAMP_POOL, @"arg_id": @32, @"msl_name": @"vp_s_cb0_40000000", @"msl_type": @"constant spvPool_vp_s_cb0_40000000*", @"elem": @"sampler"}]};
        check("c2d + samp_pool rejected", 1, nvn_refl_from_json(conflict_samp, &r, err, sizeof err) != 0);

        NSDictionary *img_ok = @{@"route": @"B", @"bindings": @[
            @{@"kind": @DMSH_KIND_TEX_C2D, @"arg_id": @0, @"msl_name": @"cp_tb_cb0_40000000", @"msl_type": @"array<texture_buffer<float>, 32>"},
            @{@"kind": @DMSH_KIND_IMG_POOL, @"arg_id": @32, @"msl_name": @"cp_i3d_cb0_40000000_", @"msl_type": @"constant spvPool_cp_i3d_cb0_40000000_*", @"elem": @"texture3d<float, access::write>"}]};
        check("c2d + img_pool accepted", 0, nvn_refl_from_json(img_ok, &r, err, sizeof err));
    }
    {   // native image atomics (dmsh_atomic.py): one read_write image, marked atomic by the build; an image the shader only stores to is not
        NSDictionary *j = @{@"route": @"B", @"bindings": @[
            @{@"kind": @"img", @"reg": @2, @"arg_id": @0, @"msl_name": @"cp_i_cb2_4C_r32ui", @"msl_type": @"texture_buffer<uint, access::read_write>", @"atomic": @YES},
            @{@"kind": @"img", @"reg": @3, @"arg_id": @1, @"msl_name": @"cp_i_cb2_4E_r32ui", @"msl_type": @"texture3d<uint, access::write>"}]};
        check("atomic image: conversion succeeds", 0, nvn_refl_from_json(j, &r, err, sizeof err));
        check("atomic image: IMG kind", NVN_RB_IMG, r.b[0].kind);
        check("atomic image: texture type", MTLTextureTypeTextureBuffer, r.b[0].dtt);
        check("atomic image: unsigned format", NVN_DPF_UINT, r.b[0].dpf);
        check("atomic image: written", 1, r.b[0].rw);
        check("atomic image: atomic flag", 1, r.b[0].atom);
        check("stored image: 3D texture type", MTLTextureType3D, r.b[1].dtt);
        check("stored image: no atomic flag", 0, r.b[1].atom);
    }
    {   // per-slot descriptor metadata (nvn_texq_<slot>, DMSH_KIND_TEX_META): valid c[2] slot accepted, out-of-range rejected
        NSDictionary *ok = @{@"route": @"B", @"bindings": @[
            @{@"kind": @DMSH_KIND_TEX_META, @"reg": @131, @"arg_id": @0, @"msl_name": @"nvn_texq_131", @"msl_type": @"const device nvn_texq_131*"}]};
        check("tex_meta: conversion succeeds", 0, nvn_refl_from_json(ok, &r, err, sizeof err));
        check("tex_meta: kind", NVN_RB_TEXMETA, r.b[0].kind);
        check("tex_meta: reg", 131, r.b[0].reg);
        for (NSNumber *badReg in @[@(-1), @(DMSH_SEPTEX_SLOT0 + DMSH_C2_SEP_SLOTS)]) {
            NSDictionary *bad = @{@"route": @"B", @"bindings": @[
                @{@"kind": @DMSH_KIND_TEX_META, @"reg": badReg, @"arg_id": @0, @"msl_name": @"nvn_texq_bad", @"msl_type": @"const device nvn_texq_bad*"}]};
            check("tex_meta: out-of-range slot rejected", 1, nvn_refl_from_json(bad, &r, err, sizeof err) != 0);
        }
    }
    {   // readable-tile calls (dmsh_fetch.py): one at an interpolated output, one projective, one at the pixel position times c[6].xy (frag_pos, Splatoon Raiders' ink stamps)
        NSDictionary *j = @{@"route": @"B", @"stage": @"ps", @"bindings": @[], @"fetch": @{@"calls": @[@{@"fc": @0, @"tex_reg": @1, @"varying_locn": @3},
            @{@"fc": @1, @"tex_reg": @2, @"varying_locn": @4, @"proj": @1}, @{@"fc": @2, @"tex_reg": @3, @"frag_pos": @[@[@0, @6, @0], @[@0, @6, @1]]}]}};
        check("fetch calls: conversion succeeds", 0, nvn_refl_from_json(j, &r, err, sizeof err));
        check("fetch calls: three", 3, r.nfc);
        check("fetch calls: projective bit", 2, r.fc_proj);
        check("fetch calls: pixel-position bit", 4, r.fc_fpos);
        check("fetch calls: pixel-position has no interpolated output", 0xff, r.bf->fc_locn[2]);
        check("fetch calls: x scale c[6].x", 6 << 2, r.bf->fc_scale[2][0]);
        check("fetch calls: y scale c[6].y", 6 << 2 | 1, r.bf->fc_scale[2][1]);
        nvn_refl_free(&r);
        NSDictionary *far = @{@"route": @"B", @"stage": @"ps", @"bindings": @[], @"fetch": @{@"calls": @[@{@"fc": @0, @"tex_reg": @6, @"frag_pos": @[@[@6, @989, @0], @[@6, @989, @1]]}]}};
        check("fetch calls: a vector past c[x][63] converts (Mario Kart World's c6[989])", 0, nvn_refl_from_json(far, &r, err, sizeof err));
        check("fetch calls: slot 6, vector 989, x", 6 << 16 | 989 << 2, r.bf->fc_scale[0][0]);
        nvn_refl_free(&r);
        NSDictionary *bad = @{@"route": @"B", @"stage": @"ps", @"bindings": @[], @"fetch": @{@"calls": @[@{@"fc": @0, @"tex_reg": @3, @"frag_pos": @[@[@16, @6, @0], @[@0, @6, @1]]}]}};
        check("fetch calls: a uniform slot out of range is refused", 1, nvn_refl_from_json(bad, &r, err, sizeof err) != 0);
        // Tiled-barrier calls and up to 8 fetch outputs (Xenoblade Chronicles DE's 5-target G-buffer decals)
        NSDictionary *tiled = @{@"route": @"B", @"stage": @"ps", @"bindings": @[], @"fetch": @{
            @"calls": @[@{@"fc": @0, @"tex_reg": @5, @"tiled": @1}],
            @"outputs": @[@{@"color": @0}, @{@"color": @1}, @{@"color": @2}, @{@"color": @3}, @{@"color": @4}, @{@"color": @5}, @{@"color": @6}, @{@"color": @7}]}};
        check("fetch calls: tiled + 8 outputs succeeds", 0, nvn_refl_from_json(tiled, &r, err, sizeof err));
        check("fetch calls: tiled bit", 1, r.fc_tiled);
        check("fetch calls: tiled sentinel locn", 0xfe, r.bf->fc_locn[0]);
        check("fetch calls: 8 outputs", 8, r.nfo);
        check("fetch calls: 5th output color 4", 4, r.bf->fo_color[4]);
        check("fetch calls: 8th output color 7", 7, r.bf->fo_color[7]);
        nvn_refl_free(&r);
        // Empty uv_affine / uv_from_attr dicts do not allocate bf, and nvn_refl_reset respects exact b_cap / gptr_cap.
        NSDictionary *compact = @{@"route": @"B", @"stage": @"vs",
            @"bindings": @[@{@"kind": @"gmem_map", @"arg_id": @0, @"msl_name": @"vp_s0", @"pointers": @[@[@1, @8]]}],
            @"raster": @{@"uv_affine": @{}, @"uv_from_attr": @{}}};
        check("compact refl: conversion succeeds", 0, nvn_refl_from_json(compact, &r, err, sizeof err));
        check("compact refl: exact b_cap", 1, r.b_cap);
        check("compact refl: exact gptr_cap", 1, r.gptr_cap);
        check("compact refl: empty uv dicts skip bf alloc", 1, r.bf == NULL);
        nvn_refl_reset(&r);
        check("compact refl: reset preserves exact capacities", 1, r.b_cap == 1 && r.gptr_cap == 1 && r.b != NULL && r.gptr != NULL && r.nb == 0 && r.ngptr == 0);
        nvn_refl_free(&r);
        check("compact refl: free clears pointers and caps", 1, r.b == NULL && r.b_cap == 0 && r.gptr == NULL && r.gptr_cap == 0);
        NSDictionary *too_many = @{@"route": @"B", @"stage": @"ps", @"bindings": @[], @"fetch": @{
            @"calls": @[],
            @"outputs": @[@{@"color": @0}, @{@"color": @1}, @{@"color": @2}, @{@"color": @3}, @{@"color": @4}, @{@"color": @5}, @{@"color": @6}, @{@"color": @7}, @{@"color": @0}]}};
        check("fetch calls: more than 8 outputs refused", 1, nvn_refl_from_json(too_many, &r, err, sizeof err) != 0);
    }
    {   int f0 = fail;   // Route A is retired: PC-chain reflection (no route = B) must be rejected
        NSDictionary *pc = @{@"arg_buffer_index": @0, @"bindings": @[@{@"type": @"cbuffer", @"reg": @10, @"arg_id": @0, @"access": @"constant", @"msl_type": @"constant cb1_struct*"}], @"vertex_inputs": @[]};
        check("PC chain reflection (no route = B) fails", 1, nvn_refl_from_json(pc, &r, err, sizeof err) != 0);
        printf("%-60s %s\n", "negative control: PC chain reflection rejected (route A retired)", fail == f0 ? "✓" : "✗");
    }

    // Real shaders of Super Mario Bros. Wonder, cut down: ps_models_p#0 (5c1ca4e7c3e4657c_b, 12 of its 44 bindings: one of each kind and texture type, their argument IDs as the build wrote them)
    {   int f1 = fail;
        NSString *c1hex = [@"71c49cbf0000803f6f12833a83f9a23e818080bb8180803c0ad7233dcdcccc3dacc52737f343be3dcdcc4c3e800080b79a99993e9a99193fabaa2a3e" stringByPaddingToLength:512 withString:@"0" startingAtIndex:0];   // 256 bytes, 15 words of constants then zeros
        NSDictionary *j = @{@"route": @"B", @"stage": @"ps", @"c1": c1hex, @"vertex_inputs": @[], @"drv_unfillable": @[],
            @"drv_reads": @{@"0": @{@"vec4_offsets": @[@1376], @"dynamic": @NO}, @"2": @{@"vec4_offsets": @[@592, @1392], @"dynamic": @NO}},
            @"bindings": @[
                @{@"kind": @"support", @"arg_id": @0, @"msl_name": @"support_buffer", @"msl_type": @"constant _10*"},
                @{@"kind": @"cbuf", @"reg": @10, @"arg_id": @1, @"msl_name": @"fp_c13", @"msl_type": @"constant _16*"},
                @{@"kind": @"c1", @"bank": @1, @"arg_id": @4, @"msl_name": @"fp_c1", @"msl_type": @"constant _16*"},
                @{@"kind": @"drvcb", @"bank": @0, @"arg_id": @7, @"msl_name": @"fp_c0", @"msl_type": @"constant _16*"},
                @{@"kind": @"drvcb", @"bank": @2, @"arg_id": @8, @"msl_name": @"fp_c2", @"msl_type": @"constant _16*"},
                @{@"kind": @"sbuf", @"index": @0, @"reg": @4, @"rw": @NO, @"arg_id": @11, @"msl_name": @"fp_s0", @"msl_type": @"const device _39*"},
                @{@"kind": @"tbuf", @"reg": @8, @"arg_id": @13, @"msl_name": @"fp_t_tcb_6A", @"msl_type": @"texture_buffer<float>"},
                @{@"kind": @"tex", @"reg": @41, @"arg_id": @14, @"msl_name": @"fp_t_cb196610_105800AC", @"msl_type": @"texture2d<float>"},
                @{@"kind": @"samp", @"reg": @3, @"arg_id": @15, @"msl_name": @"fp_t_cb196610_105800ACSmplr", @"msl_type": @"sampler"},
                @{@"kind": @"tex", @"reg": @39, @"arg_id": @28, @"msl_name": @"fp_t_cb196610_105980A8", @"msl_type": @"depth2d_array<float>"},
                @{@"kind": @"tex", @"reg": @33, @"arg_id": @34, @"msl_name": @"fp_t_cb196610_105A009C", @"msl_type": @"depthcube<float>"},
                @{@"kind": @"tex", @"reg": @46, @"arg_id": @36, @"msl_name": @"fp_t_cb196610_105880B6", @"msl_type": @"texture3d<float>"}]};
        check("B fragment: conversion succeeds", 0, nvn_refl_from_json(j, &r, err, sizeof err));
        check("B fragment: B flag", 1, r.route_b); check("B fragment: argument buffer slot", 0, r.abi); check("B fragment: binding count", 12, r.nb); check("B fragment: vertex input count", 0, r.nv);
        check("B fragment: has c1", 1, r.has_c1); check("B fragment: c1 length 256 (control section field)", 256, r.c1_len);
        uint32_t c1w; memcpy(&c1w, r.c1, 4); check("B fragment: first c1 word = −√1.5 (0xbf9cc471)", 0xbf9cc471u, c1w);
        memcpy(&c1w, r.c1 + 252, 4); check("B fragment: last c1 word zero", 0, c1w);
        check("B fragment: reads driver bank c0", 1, r.drv_read[0]); check("B fragment: reads driver bank c2", 1, r.drv_read[2]);
        check("B fragment: SAMP pairs with TEX", 8, r.b[8].ptex);
        struct { int i, kind, reg, aid, rw, dtt, dpf; } w[] = {
            {0, NVN_RB_SUPPORT, 0, 0, 0, -1, -1}, {1, C, 10, 1, 0, -1, -1}, {2, NVN_RB_C1, 0, 4, 0, -1, -1}, {3, NVN_RB_DRV0, 0, 7, 0, -1, -1},
            {4, NVN_RB_DRV2, 0, 8, 0, -1, -1}, {5, NVN_RB_SBUFP, 4, 11, 0, -1, -1}, {6, TB, 8, 13, 0, -1, -1}, {7, T, 41, 14, 0, 2, F},
            {8, S, 3, 15, 0, -1, -1}, {9, T, 39, 28, 0, 3, D}, {10, T, 33, 34, 0, 5, D}, {11, T, 46, 36, 0, 7, F}};
        for (unsigned k = 0; k < sizeof w / sizeof *w; k++) {
            const nvn_rbind *g = &r.b[w[k].i]; char m[64];
            snprintf(m, sizeof m, "B binding[%d] kind", w[k].i); check(m, w[k].kind, g->kind);
            snprintf(m, sizeof m, "B binding[%d] slot", w[k].i); check(m, w[k].reg, g->reg);
            snprintf(m, sizeof m, "B binding[%d] argument index", w[k].i); check(m, w[k].aid, g->aid);
            snprintf(m, sizeof m, "B binding[%d] read-write", w[k].i); check(m, w[k].rw, g->rw);
            if (w[k].dtt >= 0) { snprintf(m, sizeof m, "B binding[%d] dummy texture type", w[k].i); check(m, w[k].dtt, g->dtt);
                                 snprintf(m, sizeof m, "B binding[%d] dummy texture pixel class", w[k].i); check(m, w[k].dpf, g->dpf); }
        }
        printf("%-60s %s\n", "B fragment ps_models_p#0: support / c1 / driver banks / storage pointer / textures", fail == f1 ? "✓" : "✗");
    }
    {   int f1 = fail;   // vs_models_v#0 (54f730a6c0efc118_b), whole: two uniform buffers, four float4 attributes, no c1
        NSDictionary *j = @{@"route": @"B", @"stage": @"vs", @"c1": @"", @"drv_reads": @{}, @"drv_unfillable": @[],
            @"bindings": @[@{@"kind": @"cbuf", @"reg": @0, @"arg_id": @0, @"msl_name": @"vp_c3", @"msl_type": @"constant _16*"},
                           @{@"kind": @"cbuf", @"reg": @3, @"arg_id": @1, @"msl_name": @"vp_c6", @"msl_type": @"constant _16*"}],
            @"vertex_inputs": @[@{@"location": @0, @"msl_type": @"float4"}, @{@"location": @1, @"msl_type": @"float4"},
                                @{@"location": @2, @"msl_type": @"float4"}, @{@"location": @3, @"msl_type": @"float4"}],
            @"raster": @{@"pos_attr": @-1}};
        check("B vertex: conversion succeeds", 0, nvn_refl_from_json(j, &r, err, sizeof err));
        check("B vertex: binding count", 2, r.nb); check("B vertex: input count", 4, r.nv); check("B vertex: c1 length 0 (control section +0x704 − +0x700) → no c1", 0, r.has_c1);
        check("B vertex: reads no driver bank", 0, r.drv_read[0] | r.drv_read[2]);
        for (int i = 0; i < 4 && i < r.nv; i++) { char m[48]; snprintf(m, sizeof m, "B vertex input[%d] attribute = location", i); check(m, i, r.v[i].nvn); check(m, i, r.v[i].loc); check("B vertex component float", NVN_CT_FLOAT, r.v[i].ct); }
        check("B vertex: binding[0] uniform slot 0", 0, r.b[0].reg); check("B vertex: binding[1] uniform slot 3", 3, r.b[1].reg);
        printf("%-60s %s\n", "B vertex vs_models_v#0: 4 attributes (attribute = MSL attribute)", fail == f1 ? "✓" : "✗");
    }
    {   int f1 = fail;   // an array of handles in a uniform buffer (Paper Mario: The Thousand-Year Door b352f7af1c86e9fa_b, its last four bindings): array<…, 32> takes 32 argument entries each
        NSDictionary *j = @{@"route": @"B", @"bindings": @[
            @{@"kind": @"tex_ubo", @"reg": @11, @"off": @16, @"arg_id": @14, @"msl_name": @"fp_t_cb14_4", @"msl_type": @"texture2d<float>"},
            @{@"kind": @"samp_ubo", @"reg": @11, @"off": @16, @"arg_id": @15, @"msl_name": @"fp_t_cb14_4Smplr", @"msl_type": @"sampler"},
            @{@"kind": @"tex_ubo", @"reg": @11, @"off": @0, @"arg_id": @16, @"msl_name": @"fp_t2d_cb14_0", @"msl_type": @"array<texture2d<float>, 32>"},
            @{@"kind": @"samp_ubo", @"reg": @11, @"off": @0, @"arg_id": @48, @"msl_name": @"fp_t2d_cb14_0Smplr", @"msl_type": @"array<sampler, 32>"}]};
        check("B handle array: conversion succeeds", 0, nvn_refl_from_json(j, &r, err, sizeof err));
        check("B handle array: single texture n", 0, r.b[0].n); check("B handle array: single texture offset", 16, r.b[0].off); check("B handle array: single sampler n", 0, r.b[1].n);
        check("B handle array: texture kind", NVN_RB_TEXU, r.b[2].kind); check("B handle array: texture n", 32, r.b[2].n); check("B handle array: texture dummy type 2D", 2, r.b[2].dtt); check("B handle array: texture slot", 11, r.b[2].reg);
        check("B handle array: sampler kind", NVN_RB_SAMPU, r.b[3].kind); check("B handle array: sampler n", 32, r.b[3].n); check("B handle array: bindless", 1, r.bindless);
        check("B handle array: single SAMPU pairs with single TEXU", 1, r.b[1].ptex);
        check("B handle array: array SAMPU pairs with array TEXU", 3, r.b[3].ptex);
        printf("%-60s %s\n", "B array of 32 handles in uniform slot 11 (texture + sampler)", fail == f1 ? "✓" : "✗");
    }
    {   int f1 = fail;   // a SeparateSamplerId (handle type 2, The Witcher 3): the texture from c2, the sampler ID itself in word 0 of uniform slot 7
        NSDictionary *j = @{@"route": @"B", @"bindings": @[
            @{@"kind": @"tex", @"reg": @128, @"arg_id": @0, @"msl_name": @"fp_t_cb720898_2000005A", @"msl_type": @"texture2d<float>"},
            @{@"kind": @"samp_ubo", @"reg": @7, @"off": @0, @"raw_id": @YES, @"arg_id": @1, @"msl_name": @"fp_t_cb720898_2000005ASmplr", @"msl_type": @"sampler"},
            @{@"kind": @"samp_ubo", @"reg": @11, @"off": @16, @"arg_id": @2, @"msl_name": @"fp_t_cb14_4Smplr", @"msl_type": @"sampler"}]};
        check("B sampler ID: conversion succeeds", 0, nvn_refl_from_json(j, &r, err, sizeof err));
        check("B sampler ID: kind", NVN_RB_SAMPU, r.b[1].kind); check("B sampler ID: uniform slot", 7, r.b[1].reg); check("B sampler ID: raw_id", 1, r.b[1].raw_id);
        check("B sampler ID: raw_id SAMPU pairs with TEX", 1, r.b[1].ptex);
        check("B sampler ID: unpaired SAMPU has ptex 0", 0, r.b[2].ptex);
        check("B sampler ID: a handle's sampler has no raw_id", 0, r.b[2].raw_id);
        printf("%-60s %s\n", "B separate sampler ID in uniform slot 7 (raw_id)", fail == f1 ? "✓" : "✗");
    }
    {   int f1 = fail;   // sampler-to-texture pairing across border twins, constant sampler IDs (SAMPI), and single-element sampler-table textures (Frostpunk)
        NSDictionary *j = @{@"route": @"B", @"bindings": @[
            @{@"kind": @"tex", @"reg": @128, @"arg_id": @0, @"msl_name": @"fp_t_cb196610_105800AC", @"msl_type": @"texture2d<float>"},
            @{@"kind": @"samp", @"reg": @2, @"arg_id": @1, @"msl_name": @"fp_t_cb196610_105800ACSmplr", @"msl_type": @"sampler"},
            @{@"kind": @"samp", @"reg": @2, @"arg_id": @2, @"border_bit": @0, @"msl_name": @"fp_t_cb196610_105800ACSmplr_w", @"msl_type": @"sampler"},
            @{@"kind": @"tex_ubo", @"reg": @2, @"off": @32, @"arg_id": @3, @"msl_name": @"fp_t_cb5_8", @"msl_type": @"texture2d<float>"},
            @{@"kind": @"samp_id", @"reg": @260, @"arg_id": @4, @"msl_name": @"fp_t_cb5_8Smplr", @"msl_type": @"sampler"},
            @{@"kind": @"samp_id", @"reg": @260, @"arg_id": @5, @"border_bit": @1, @"msl_name": @"fp_t_cb5_8Smplr_w", @"msl_type": @"sampler"},
            @{@"kind": @"tex_c2a", @"off": @(DMSH_C2_SAMP + DMSH_C2_ROW), @"arg_id": @6, @"msl_name": @"fp_t_tcb_15C", @"msl_type": @"texture2d<float>"},
            @{@"kind": @"samp", @"reg": @1, @"arg_id": @7, @"msl_name": @"fp_t_tcb_15CSmplr", @"msl_type": @"sampler"},
            @{@"kind": @"samp", @"reg": @1, @"arg_id": @8, @"border_bit": @2, @"msl_name": @"fp_t_tcb_15CSmplr_w", @"msl_type": @"sampler"}]};
        check("B sampler pairing: conversion succeeds", 0, nvn_refl_from_json(j, &r, err, sizeof err));
        check("B sampler pairing: SAMP -> TEX", 1, r.b[1].ptex);
        check("B sampler pairing: SAMP border twin -> TEX", 1, r.b[2].ptex);
        check("B sampler pairing: SAMPI -> TEXU", 4, r.b[4].ptex);
        check("B sampler pairing: SAMPI border twin -> TEXU", 4, r.b[5].ptex);
        check("B sampler pairing: SAMP -> single TEXA", 7, r.b[7].ptex);
        check("B sampler pairing: SAMP border twin -> single TEXA", 7, r.b[8].ptex);
        printf("%-60s %s\n", "B sampler-texture pairing (SAMP/SAMPI/TEXA + border twins)", fail == f1 ? "✓" : "✗");
    }
    {   int f1 = fail;   // handles in a uniform buffer beyond textures: Unreal Engine 5.4 on the Switch 2 keeps images and buffer textures there, and ORs a texture and a sampler word in either order
        NSDictionary *j = @{@"route": @"B", @"bindings": @[
            @{@"kind": @"img_ubo", @"reg": @0, @"off": @8, @"arg_id": @0, @"msl_name": @"cp_i_cb3_2_", @"msl_type": @"texture_buffer<float, access::write>", @"atomic": @YES},
            @{@"kind": @"tbuf_ubo", @"reg": @1, @"off": @16, @"soff": @0, @"sreg": @2, @"arg_id": @1, @"msl_name": @"cp_tb_cb4_4", @"msl_type": @"texture_buffer<uint>"},
            @{@"kind": @"tex_ubo", @"reg": @0, @"off": @88, @"soff": @0, @"sreg": @2, @"arg_id": @2, @"msl_name": @"fp_t_cb262147_10000016", @"msl_type": @"texture2d<float>"},
            @{@"kind": @"tex_ubo", @"reg": @0, @"off": @24, @"arg_id": @3, @"msl_name": @"fp_t_cb3_6", @"msl_type": @"texture2d<float>"}]};
        check("B uniform handles: conversion succeeds", 0, nvn_refl_from_json(j, &r, err, sizeof err));
        check("B uniform handles: image kind", NVN_RB_IMGU, r.b[0].kind); check("B uniform handles: image offset", 8, r.b[0].off); check("B uniform handles: image written", 1, r.b[0].rw); check("B uniform handles: image atomic", 1, r.b[0].atom);
        check("B uniform handles: buffer texture kind", NVN_RB_TBUFU, r.b[1].kind); check("B uniform handles: buffer texture slot", 1, r.b[1].reg); check("B uniform handles: bindless", 1, r.bindless);
        check("B uniform handles: buffer texture's other word at byte 0", 1, r.b[1].soff); check("B uniform handles: buffer texture's other slot", 2, r.b[1].sreg);
        check("B uniform handles: other word at byte 0 of slot 2", 1, r.b[2].soff); check("B uniform handles: its slot", 2, r.b[2].sreg); check("B uniform handles: one word has no other", 0, r.b[3].soff);
        printf("%-60s %s\n", "B images, buffer textures and two-word handles in uniform slots", fail == f1 ? "✓" : "✗");
    }
    {   int f1 = fail;   // NVN2 push-constant image handles (c[24] at byte off): no reg, rw/img_rd/atomic/tbx and bounds check
        NSDictionary *j = @{@"route": @"B", @"bindings": @[
            @{@"kind": @"tbias", @"n": @4, @"arg_id": @0, @"msl_name": @"cp_c26", @"msl_type": @"constant _17*"},
            @{@"kind": @"img_push", @"off": @0x110, @"arg_id": @1, @"msl_name": @"cp_i_cb24_44_", @"msl_type": @"texture2d<float, access::write>"},
            @{@"kind": @"img_push", @"off": @0x120, @"arg_id": @2, @"msl_name": @"cp_i_cb24_48_r32ui", @"msl_type": @"texture_buffer<uint, access::read_write>", @"atomic": @YES, @"tbx": @2}]};
        check("B push image: conversion succeeds", 0, nvn_refl_from_json(j, &r, err, sizeof err));
        check("B push image[1]: kind", NVN_RB_IMGQ, r.b[1].kind); check("B push image[1]: offset", 0x110, r.b[1].off);
        check("B push image[1]: 2D", MTLTextureType2D, r.b[1].dtt); check("B push image[1]: rw", 1, r.b[1].rw); check("B push image[1]: img_rd 0", 0, r.b[1].img_rd); check("B push image[1]: bindless", 1, r.bindless);
        check("B push image[2]: kind", NVN_RB_IMGQ, r.b[2].kind); check("B push image[2]: offset", 0x120, r.b[2].off);
        check("B push image[2]: img_rd", 1, r.b[2].img_rd); check("B push image[2]: atomic", 1, r.b[2].atom); check("B push image[2]: tbx", 3, r.b[2].tbx);
        NSDictionary *oob = @{@"route": @"B", @"bindings": @[
            @{@"kind": @"img_push", @"off": @(DMSH_PUSH_BLOCKS * DMSH_PUSH_SIZE), @"arg_id": @0, @"msl_name": @"cp_i_cb24_200_", @"msl_type": @"texture2d<float, access::write>"}]};
        check("B push image past push blocks fails", 1, nvn_refl_from_json(oob, &r, err, sizeof err) != 0);
        printf("%-60s %s\n", "B push-constant image handles (img_push / NVN_RB_IMGQ)", fail == f1 ? "✓" : "✗");
    }
    {   int f1 = fail;   // image pools (NVN_RB_IMGP): 3D read_write, 2D read-only, buffer writes and native atomics
        NSDictionary *j = @{@"route": @"B", @"bindings": @[
            @{@"kind": @"img_pool", @"arg_id": @0, @"msl_name": @"cp_i3d_cb0_40000000_", @"msl_type": @"constant spvPool_cp_i3d_cb0_40000000_*", @"elem": @"texture3d<float, access::read_write>"},
            @{@"kind": @"img_pool", @"arg_id": @1, @"msl_name": @"cp_i2d_cb0_40000000_r32ui", @"msl_type": @"constant spvPool_cp_i2d_cb0_40000000_r32ui*", @"elem": @"texture2d<uint, access::read>"},
            @{@"kind": @"img_pool", @"arg_id": @2, @"msl_name": @"cp_ib_cb0_40000000_", @"msl_type": @"constant spvPool_cp_ib_cb0_40000000_*", @"elem": @"texture_buffer<int, access::write>"},
            @{@"kind": @"img_pool", @"arg_id": @3, @"msl_name": @"cp_ib_cb0_40000000_r32ui", @"msl_type": @"constant spvPool_cp_ib_cb0_40000000_r32ui*", @"elem": @"texture_buffer<uint, access::read_write>", @"atomic": @YES}]};
        check("B image pool: conversion succeeds", 0, nvn_refl_from_json(j, &r, err, sizeof err));
        check("B image pool: pool flag", 1, r.pool); check("B image pool: tex_pool stays 0", 0, r.tex_pool); check("B image pool: bindless flag", 1, r.bindless); check("B image pool: dyn stays 0", 0, r.dyn);
        check("B image pool[0]: kind", NVN_RB_IMGP, r.b[0].kind); check("B image pool[0]: 3D", MTLTextureType3D, r.b[0].dtt); check("B image pool[0]: float", NVN_DPF_FLOAT, r.b[0].dpf); check("B image pool[0]: rw", 1, r.b[0].rw);
        check("B image pool[1]: kind", NVN_RB_IMGP, r.b[1].kind); check("B image pool[1]: 2D", MTLTextureType2D, r.b[1].dtt); check("B image pool[1]: uint", NVN_DPF_UINT, r.b[1].dpf); check("B image pool[1]: read-only", 0, r.b[1].rw);
        check("B image pool[2]: kind", NVN_RB_IMGP, r.b[2].kind); check("B image pool[2]: buffer", MTLTextureTypeTextureBuffer, r.b[2].dtt); check("B image pool[2]: sint", NVN_DPF_SINT, r.b[2].dpf); check("B image pool[2]: rw", 1, r.b[2].rw);
        check("B image pool[2]: plain write", 0, r.b[2].atom); check("B image pool[3]: atomic", 1, r.b[3].atom); check("B image pool[3]: rw", 1, r.b[3].rw);
        printf("%-60s %s\n", "B image pools: 3D rw, 2D read-only, buffer writes and atomics", fail == f1 ? "✓" : "✗");
    }
    {   int f1 = fail;   // tex_pool vs samp_pool, plus raster early_z / writes_depth flags
        NSDictionary *tp = @{@"route": @"B", @"stage": @"ps",
            @"bindings": @[@{@"kind": @"tex_pool", @"arg_id": @0, @"msl_name": @"fp_t2d_cb0_40000000", @"msl_type": @"constant spvPool_fp_t2d_cb0_40000000*", @"elem": @"texture2d<float>"}],
            @"raster": @{@"early_z": @1, @"writes_depth": @0}};
        check("tex_pool + early_z: conversion succeeds", 0, nvn_refl_from_json(tp, &r, err, sizeof err));
        check("tex_pool + early_z: pool flag", 1, r.pool); check("tex_pool + early_z: tex_pool flag", 1, r.tex_pool);
        check("tex_pool + early_z: early_z flag", 1, r.early_z); check("tex_pool + early_z: writes_depth 0", 0, r.writes_depth);
        NSDictionary *sp = @{@"route": @"B", @"stage": @"ps",
            @"bindings": @[@{@"kind": @"samp_pool", @"arg_id": @0, @"msl_name": @"fp_s_cb0_40000000", @"msl_type": @"constant spvPool_fp_s_cb0_40000000*", @"elem": @"sampler"}],
            @"raster": @{@"early_z": @0, @"writes_depth": @1}};
        check("samp_pool + writes_depth: conversion succeeds", 0, nvn_refl_from_json(sp, &r, err, sizeof err));
        check("samp_pool + writes_depth: pool flag", 1, r.pool); check("samp_pool + writes_depth: tex_pool stays 0", 0, r.tex_pool);
        check("samp_pool + writes_depth: early_z 0", 0, r.early_z); check("samp_pool + writes_depth: writes_depth 1", 1, r.writes_depth);
        printf("%-60s %s\n", "B tex_pool / samp_pool and raster early_z / writes_depth", fail == f1 ? "✓" : "✗");
    }
    {   int f1 = fail;   // shadow inputs (vin): base input at attr 16 + shadow slots in 16..30 and unused 0..15 (including slot 0), plus collision, loc 31 & empty-shadow checks
        NSDictionary *ok = @{@"route": @"B", @"bindings": @[],
            @"vertex_inputs": @[@{@"location": @1, @"msl_type": @"float4"}, @{@"location": @2, @"msl_type": @"uint4"}, @{@"location": @16, @"msl_type": @"int4"}],
            @"vin": @{@"shadow": @[@{@"location": @2, @"float": @17, @"sint": @0}, @{@"location": @16, @"float": @18, @"uint": @3}]}};
        check("B vin attr16 + low shadow slots (incl. 0): succeeds", 0, nvn_refl_from_json(ok, &r, err, sizeof err));
        check("B vin attr16 + low shadow slots: has_vin", 1, r.has_vin);
        check("B vin loc 2 float shadow", 17, r.v[1].sh[NVN_CT_FLOAT]); check("B vin loc 2 sint shadow at 0", 0, r.v[1].sh[NVN_CT_INT]);
        check("B vin loc 16 float shadow", 18, r.v[2].sh[NVN_CT_FLOAT]); check("B vin loc 16 uint shadow", 3, r.v[2].sh[NVN_CT_UINT]);
        NSDictionary *col_base = @{@"route": @"B", @"bindings": @[],
            @"vertex_inputs": @[@{@"location": @0, @"msl_type": @"float4"}, @{@"location": @16, @"msl_type": @"uint4"}],
            @"vin": @{@"shadow": @[@{@"location": @16, @"float": @0}]}};
        NSDictionary *col_hi = @{@"route": @"B", @"bindings": @[],
            @"vertex_inputs": @[@{@"location": @0, @"msl_type": @"uint4"}, @{@"location": @16, @"msl_type": @"float4"}],
            @"vin": @{@"shadow": @[@{@"location": @0, @"float": @16}]}};
        NSDictionary *oob = @{@"route": @"B", @"bindings": @[],
            @"vertex_inputs": @[@{@"location": @0, @"msl_type": @"uint4"}],
            @"vin": @{@"shadow": @[@{@"location": @0, @"float": @31}]}};
        NSDictionary *loc31 = @{@"route": @"B", @"bindings": @[],
            @"vertex_inputs": @[@{@"location": @31, @"msl_type": @"uint4"}],
            @"vin": @{@"shadow": @[@{@"location": @31, @"float": @0}]}};
        NSDictionary *empty = @{@"route": @"B", @"bindings": @[],
            @"vertex_inputs": @[@{@"location": @0, @"msl_type": @"uint4"}],
            @"vin": @{@"shadow": @[]}};
        check("B vin shadow colliding with low base input fails", 1, nvn_refl_from_json(col_base, &r, err, sizeof err) != 0);
        check("B vin shadow colliding with attr 16 base input fails", 1, nvn_refl_from_json(col_hi, &r, err, sizeof err) != 0);
        check("B vin shadow at attribute 31 fails", 1, nvn_refl_from_json(oob, &r, err, sizeof err) != 0);
        check("B vin shadow for base location 31 fails", 1, nvn_refl_from_json(loc31, &r, err, sizeof err) != 0);
        check("B vin empty shadow array succeeds", 0, nvn_refl_from_json(empty, &r, err, sizeof err));
        check("B vin empty shadow array leaves has_vin 0", 0, r.has_vin);
        NSDictionary *flt_ok = @{@"route": @"B", @"bindings": @[],
            @"vertex_inputs": @[@{@"location": @3, @"msl_type": @"float4"}],
            @"vin": @{@"shadow": @[@{@"location": @3, @"uint": @16, @"sint": @17}]}};
        NSDictionary *flt_same = @{@"route": @"B", @"bindings": @[],
            @"vertex_inputs": @[@{@"location": @3, @"msl_type": @"float4"}],
            @"vin": @{@"shadow": @[@{@"location": @3, @"float": @16}]}};
        check("B vin float4 input with uint/sint shadows succeeds", 0, nvn_refl_from_json(flt_ok, &r, err, sizeof err));
        check("B vin float4 input sets has_vin", 1, r.has_vin);
        check("B vin float4 uint shadow", 16, r.v[0].sh[NVN_CT_UINT]);
        check("B vin float4 sint shadow", 17, r.v[0].sh[NVN_CT_INT]);
        check("B vin float4 float shadow stays 0xff", 0xff, r.v[0].sh[NVN_CT_FLOAT]);
        check("B vin float4 input with float shadow fails", 1, nvn_refl_from_json(flt_same, &r, err, sizeof err) != 0);
        printf("%-60s %s\n", "B vin shadow inputs (attr 16, low fallback, float4 shadows, collision checks)", fail == f1 ? "✓" : "✗");
    }
    {   int f1 = fail;
        NSDictionary *b1 = @{@"route": @"B", @"bindings": @[@{@"kind": @"foo", @"arg_id": @0, @"msl_name": @"x", @"msl_type": @"constant _16*"}]};
        NSDictionary *b2 = @{@"route": @"B", @"bindings": @[@{@"kind": @"tex", @"reg": [NSNull null], @"arg_id": @0, @"msl_name": @"fp_t_x", @"msl_type": @"texture2d<float>"}]};
        NSDictionary *b3 = @{@"route": @"B", @"bindings": @[@{@"kind": @"samp", @"reg": [NSNull null], @"arg_id": @0, @"msl_name": @"fp_s_x", @"msl_type": @"sampler"}]};
        check("B unknown kind fails", 1, nvn_refl_from_json(b1, &r, err, sizeof err) != 0);
        check("B texture without a resolved slot fails", 1, nvn_refl_from_json(b2, &r, err, sizeof err) != 0);
        check("B sampler without a resolved slot fails", 1, nvn_refl_from_json(b3, &r, err, sizeof err) != 0);
        printf("%-60s %s\n", "B negative control: unknown kind / missing slot", fail == f1 ? "✓" : "✗");
    }
    printf("== %d checks, %d failed ==\n", n, fail);
    return fail != 0;
} }
