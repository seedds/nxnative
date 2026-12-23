#import <Metal/Metal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include "../nvn/include/nvn.h"
#include "../nvn/nvn_tex.h"
#include "../tex/nvn_deswizzle.h"
#include "../tex/nvn_deswizzle_gpu.h"

typedef struct { const char *name; nvn_texdesc d; } test_case;
typedef struct { size_t off, pitch, bytes; unsigned level, layer, slices, rows; } record;

static uint64_t now_ns(void) { struct timespec t; clock_gettime(CLOCK_MONOTONIC, &t); return (uint64_t)t.tv_sec * 1000000000ull + t.tv_nsec; }
static void fill_bytes(unsigned char *p, size_t n, uint32_t seed) { for (size_t i = 0; i < n; i++) p[i] = (unsigned char)(seed + i * 37u + (i >> 7)); }

static int run_case(id<MTLDevice> dev, id<MTLCommandQueue> queue, const test_case *tc, int special) {
    nvn_texlayout layout; nvn_tex_layout(&tc->d, &layout);
    size_t source_off = special ? 4 : 0;
    unsigned levels = tc->d.levels ? tc->d.levels : 1;
    unsigned count = 0; size_t dst_size = 32;
    for (unsigned l = 0; l < levels; l++) {
        uint32_t rb, rows, slices, bpb; uint64_t base; unsigned th, td;
        if (nvn_deswizzle_geom(&tc->d, l, 0, &rb, &rows, &slices, &base, &th, &td, &bpb)) return 1;
        unsigned layers = layout.layers;
        for (unsigned layer = 0; layer < layers; layer++) {
            size_t pitch = rb + ((special && !count) ? 3 : 0);
            size_t bytes = (size_t)slices * rows * pitch;
            count++; dst_size += bytes + 7;
        }
    }
    record *records = calloc(count, sizeof(*records));
    unsigned char *expected = calloc(1, dst_size + 32), *source = calloc(1, source_off + layout.size + 32);
    if (!records || !expected || !source) return 1;
    size_t cursor = 4;
    unsigned ri = 0;
    for (unsigned l = 0; l < levels; l++) {
        uint32_t rb, rows, slices, bpb; uint64_t base; unsigned th, td;
        nvn_deswizzle_geom(&tc->d, l, 0, &rb, &rows, &slices, &base, &th, &td, &bpb);
        for (unsigned layer = 0; layer < layout.layers; layer++) {
            size_t pitch = rb + ((special && ri == 0) ? 3 : 0), bytes = (size_t)slices * rows * pitch;
            cursor = (cursor + 3) & ~3ull;
            records[ri] = (record){cursor, pitch, (size_t)slices * rows * rb, l, layer, slices, rows};
            fill_bytes(expected + cursor, bytes, 17u + ri * 29u);
            if (nvn_swizzle(&tc->d, l, layer, expected + cursor, pitch, source + source_off)) return 1;
            cursor += bytes + 7; ri++;
        }
    }
    id<MTLBuffer> src = [dev newBufferWithBytes:source length:source_off + layout.size + 32 options:MTLResourceStorageModeShared];
    id<MTLBuffer> dst = [dev newBufferWithLength:dst_size + 32 options:MTLResourceStorageModeShared];
    memset(dst.contents, 0xCD, dst.length);
    id<MTLCommandBuffer> cb = [queue commandBuffer]; id<MTLComputeCommandEncoder> enc = [cb computeCommandEncoder];
    int fail = 0;
    for (unsigned i = 0; i < count; i++)
        fail |= nvn_deswz_gpu_encode(enc, src, source_off, &tc->d, records[i].level, records[i].layer, dst, records[i].off, records[i].pitch) != 0;
    [enc endEncoding]; [cb commit]; [cb waitUntilCompleted];
    for (unsigned i = 0; i < count; i++) {
        size_t row_bytes = records[i].bytes / (records[i].slices * records[i].rows);
        int ok = 1;
        for (unsigned z = 0; z < records[i].slices; z++)
            for (unsigned y = 0; y < records[i].rows; y++)
                ok &= !memcmp((unsigned char *)dst.contents + records[i].off + ((size_t)z * records[i].rows + y) * records[i].pitch,
                              expected + records[i].off + ((size_t)z * records[i].rows + y) * records[i].pitch, row_bytes);
        printf("%s L%u layer%u: %s %zu bytes\n", tc->name, records[i].level, records[i].layer, ok ? "OK" : "BAD", records[i].bytes);
        fail |= !ok;
    }
    free(records); free(expected); free(source);
    return fail;
}

int main(void) {
    @autoreleasepool {
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        if (!dev) { printf("BAD: no Metal device\n"); return 1; }
        if (nvn_deswz_gpu_init(dev)) { printf("BAD: GPU deswizzle pipeline init failed\n"); return 1; }
        id<MTLCommandQueue> queue = [dev newCommandQueue];
        test_case cases[] = {
            {"RGBA8 1x1", {1, NVN_FORMAT_RGBA8, 0, 0, 1, 1, 1, 1, 0}},
            {"RGBA8 3x5", {1, NVN_FORMAT_RGBA8, 0, 0, 3, 5, 1, 1, 0}},
            {"RGBA8 64x64", {1, NVN_FORMAT_RGBA8, 0, 0, 64, 64, 1, 1, 0}},
            {"RGBA8 1000x700", {1, NVN_FORMAT_RGBA8, 0, 0, 1000, 700, 1, 1, 0}},
            {"RGBA8 2048x2048 mip", {1, NVN_FORMAT_RGBA8, 0, 0, 2048, 2048, 1, 12, 0}},
            {"R8 3", {1, NVN_FORMAT_R8, 0, 0, 3, 1, 1, 1, 0}},
            {"R8 17", {1, NVN_FORMAT_R8, 0, 0, 17, 1, 1, 1, 0}},
            {"RGBA16F", {1, NVN_FORMAT_RGBA16F, 0, 0, 17, 9, 1, 2, 0}},
            {"RGBA32F", {1, NVN_FORMAT_RGBA32F, 0, 0, 17, 9, 1, 2, 0}},
            {"BC1 30x18 mip", {1, NVN_FORMAT_RGBA_DXT1, 0, 0, 30, 18, 1, 4, 0}},
            {"BC3 30x18 mip", {1, NVN_FORMAT_RGBA_DXT3, 0, 0, 30, 18, 1, 4, 0}},
            {"BC7 30x18 mip", {1, NVN_FORMAT_BPTC_UNORM, 0, 0, 30, 18, 1, 4, 0}},
            {"2D array 5", {4, NVN_FORMAT_RGBA8, 0, 0, 17, 9, 5, 2, 0}},
            {"cube", {8, NVN_FORMAT_RGBA8, 0, 0, 17, 9, 1, 2, 0}},
            {"3D 64x64x16 mip", {2, NVN_FORMAT_RGBA8, 0, 0, 64, 64, 16, 7, 0}},
            {"packaged 3D byte 0x00 mip", {2, NVN_FORMAT_RGBA8, 0, 0, 32, 32, 32, 6, 0, 1}},
            {"packaged 3D byte 0x12 mip", {2, NVN_FORMAT_RGBA8, 0, 0, 32, 32, 32, 6, 0, 0x13}},
            {"minimal RGB5A1 320x320", {1, NVN_FORMAT_RGB5A1, NVN_TEXTURE_FLAGS_MINIMAL_LAYOUT, 0, 320, 320, 1, 1, 0}},
            {"minimal 2D array 64x64x3 mip", {4, NVN_FORMAT_RGBA8, NVN_TEXTURE_FLAGS_MINIMAL_LAYOUT, 0, 64, 64, 3, 7, 0}},
        };
        int fail = 0; unsigned n = 0;
        for (int order = 0; order < 2; order++) {
            printf("captured GOB order %d\n", order);
            for (unsigned i = 0; i < sizeof(cases) / sizeof(*cases); i++) {
                test_case c = cases[i]; c.d.gob_order = (uint16_t)order;
                fail |= run_case(dev, queue, &c, !order && i == 1); n++;
            }
        }

        test_case neg = {"negative control", {1, NVN_FORMAT_RGBA8, 0, 0, 64, 64, 1, 2, 0}};
        nvn_texlayout nl; nvn_tex_layout(&neg.d, &nl);
        size_t rb, expected_bytes = 64 * 64 * 4; rb = 64 * 4;
        unsigned char *lin = malloc(expected_bytes), *srcmem = calloc(1, nl.size + 32);
        fill_bytes(lin, expected_bytes, 91); nvn_swizzle(&neg.d, 0, 0, lin, rb, srcmem);
        id<MTLBuffer> sb = [dev newBufferWithBytes:srcmem length:nl.size + 32 options:MTLResourceStorageModeShared];
        id<MTLBuffer> db = [dev newBufferWithLength:expected_bytes options:MTLResourceStorageModeShared]; memset(db.contents, 0xCD, db.length);
        id<MTLCommandBuffer> ncb = [queue commandBuffer]; id<MTLComputeCommandEncoder> ne = [ncb computeCommandEncoder];
        int enc_bad = nvn_deswz_gpu_encode(ne, sb, 0, &neg.d, 1, 0, db, 0, rb); [ne endEncoding]; [ncb commit]; [ncb waitUntilCompleted];
        int mismatch = enc_bad || memcmp(db.contents, lin, expected_bytes) != 0; printf("negative control (wrong level): %s %zu bytes\n", mismatch ? "OK (flagged)" : "BAD (not flagged)", expected_bytes); fail |= !mismatch;
        free(lin); free(srcmem);

        test_case perf = {"performance reference", {1, NVN_FORMAT_RGBA8, 0, 0, 2048, 2048, 1, 12, 0}};
        nvn_texlayout pl; nvn_tex_layout(&perf.d, &pl); size_t perf_size = 0;
        for (unsigned l = 0; l < perf.d.levels; l++) { uint32_t pr, py, pz, pb; uint64_t pbase; unsigned pth, ptd; nvn_deswizzle_geom(&perf.d, l, 0, &pr, &py, &pz, &pbase, &pth, &ptd, &pb); perf_size += (size_t)pr * py; }
        unsigned char *ps = calloc(1, pl.size), *pd = calloc(1, perf_size); size_t perf_cursor = 0;
        for (unsigned l = 0; l < perf.d.levels; l++) { uint32_t pr, py, pz, pb; uint64_t pbase; unsigned pth, ptd; nvn_deswizzle_geom(&perf.d, l, 0, &pr, &py, &pz, &pbase, &pth, &ptd, &pb); fill_bytes(pd + perf_cursor, (size_t)pr * py, 7 + l); nvn_swizzle(&perf.d, l, 0, pd + perf_cursor, pr, ps); perf_cursor += (size_t)pr * py; }
        uint64_t c0 = now_ns(); perf_cursor = 0; for (unsigned l = 0; l < perf.d.levels; l++) { uint32_t pr, py, pz, pb; uint64_t pbase; unsigned pth, ptd; nvn_deswizzle_geom(&perf.d, l, 0, &pr, &py, &pz, &pbase, &pth, &ptd, &pb); nvn_deswizzle(&perf.d, l, 0, ps, pd + perf_cursor, pr); perf_cursor += (size_t)pr * py; } uint64_t cpu_ns = now_ns() - c0;
        id<MTLBuffer> psrc = [dev newBufferWithBytes:ps length:pl.size options:MTLResourceStorageModeShared];
        id<MTLBuffer> pdst = [dev newBufferWithLength:perf_size options:MTLResourceStorageModeShared];
        c0 = now_ns(); id<MTLCommandBuffer> pcb = [queue commandBuffer]; id<MTLComputeCommandEncoder> pe = [pcb computeCommandEncoder]; perf_cursor = 0; for (unsigned l = 0; l < perf.d.levels; l++) { uint32_t pr, py, pz, pb; uint64_t pbase; unsigned pth, ptd; nvn_deswizzle_geom(&perf.d, l, 0, &pr, &py, &pz, &pbase, &pth, &ptd, &pb); nvn_deswz_gpu_encode(pe, psrc, 0, &perf.d, l, 0, pdst, perf_cursor, pr); perf_cursor += (size_t)pr * py; } [pe endEncoding]; uint64_t encode_ns = now_ns() - c0; [pcb commit]; [pcb waitUntilCompleted]; uint64_t gpu_ns = now_ns() - c0;
        printf("performance reference: 2048x2048 RGBA8 with mips (about 22 MB), CPU nvn_deswizzle %.3f ms; GPU encode %.3f ms + waitUntilCompleted, total %.3f ms\n", cpu_ns / 1e6, encode_ns / 1e6, gpu_ns / 1e6); free(ps); free(pd);

        // Metal 4 multi-layer batching (nvn_deswz_gpu_encode_layers_m4) and 64 KiB sparse tile deswizzle (nvn_deswz_gpu_tile_m4)
        id<MTL4CommandQueue> q4 = [dev newMTL4CommandQueue];
        id<MTL4CommandAllocator> alloc4 = [dev newCommandAllocator];
        id<MTL4CommandBuffer> cb4 = [dev newCommandBuffer];
        MTL4ArgumentTableDescriptor *atd = [MTL4ArgumentTableDescriptor new];
        atd.maxBufferBindCount = 8;
        NSError *err4 = nil;
        id<MTL4ArgumentTable> tbl4 = [dev newArgumentTableWithDescriptor:atd error:&err4];
        id<MTLSharedEvent> ev4 = [dev newSharedEvent];
        id<MTLBuffer> params4 = [dev newBufferWithLength:65536 options:MTLResourceStorageModeShared];
        MTLResidencySetDescriptor *rsd = [MTLResidencySetDescriptor new];
        rsd.initialCapacity = 16;
        id<MTLResidencySet> rset4 = [dev newResidencySetWithDescriptor:rsd error:&err4];
        if (!q4 || !alloc4 || !cb4 || !tbl4 || !ev4 || !params4 || !rset4) { printf("BAD: Metal 4 setup failed\n"); return 1; }
        [rset4 addAllocation:params4];
        [rset4 commit];
        [q4 addResidencySet:rset4];
        uint64_t ev4_val = 0;

        // 1. Multi-layer 2D array & cubemap in one dispatch per mip (both GOB orders, contiguous + sparse page table)
        test_case m4_layers[] = {
            {"M4 2D array 5 RGBA8", {4, NVN_FORMAT_RGBA8, 0, 0, 17, 9, 5, 2, 0}},
            {"M4 cube BC7", {8, NVN_FORMAT_BPTC_UNORM, 0, 0, 30, 18, 1, 3, 0}},
            {"M4 2D array R8 odd pitch", {4, NVN_FORMAT_R8, 0, 0, 19, 11, 4, 2, 0}},
        };
        for (int order = 0; order < 2; order++) {
            for (int sparse = 0; sparse < 2; sparse++) {
                if (sparse && !nvn_deswz_gpu_sparse_supported()) continue;
                for (unsigned ci = 0; ci < sizeof(m4_layers) / sizeof(*m4_layers); ci++) {
                    test_case tc = m4_layers[ci]; tc.d.gob_order = (uint16_t)order;
                    nvn_texlayout lyt; nvn_tex_layout(&tc.d, &lyt);
                    unsigned levels = tc.d.levels ? tc.d.levels : 1;
                    unsigned char *src_raw = calloc(1, lyt.size + 4096);
                    size_t total_dst = 0;
                    for (unsigned l = 0; l < levels; l++) {
                        uint32_t rb, rows, slices, bpb; uint64_t base; unsigned th, td;
                        nvn_deswizzle_geom(&tc.d, l, 0, &rb, &rows, &slices, &base, &th, &td, &bpb);
                        size_t pitch = (rb + 3u) & ~3ull;
                        size_t img = (size_t)rows * pitch;
                        total_dst += img * lyt.layers;
                    }
                    unsigned char *exp_buf = calloc(1, total_dst + 64);
                    size_t cur = 0;
                    for (unsigned l = 0; l < levels; l++) {
                        uint32_t rb, rows, slices, bpb; uint64_t base; unsigned th, td;
                        nvn_deswizzle_geom(&tc.d, l, 0, &rb, &rows, &slices, &base, &th, &td, &bpb);
                        size_t pitch = (rb + 3u) & ~3ull;
                        size_t img = (size_t)rows * pitch;
                        for (unsigned layer = 0; layer < lyt.layers; layer++) {
                            fill_bytes(exp_buf + cur + layer * img, img, 101u + l * 31u + layer * 13u + (unsigned)order * 7u);
                            if (nvn_swizzle(&tc.d, l, layer, exp_buf + cur + layer * img, pitch, src_raw)) { fail = 1; }
                        }
                        cur += img * lyt.layers;
                    }
                    id<MTLBuffer> sbuf = nil;
                    id<MTLBuffer> shuf = nil;
                    size_t npages = (lyt.size + 4095u) >> 12;
                    if (sparse) {
                        shuf = [dev newBufferWithLength:npages * 4096 options:MTLResourceStorageModeShared];
                        sbuf = [dev newBufferWithLength:npages * sizeof(uint64_t) options:MTLResourceStorageModeShared];
                        uint64_t *pt = (uint64_t *)sbuf.contents;
                        for (size_t p = 0; p < npages; p++) {
                            size_t dst_p = npages - 1 - p;
                            memcpy((unsigned char *)shuf.contents + dst_p * 4096, src_raw + p * 4096, 4096);
                            pt[p] = shuf.gpuAddress + dst_p * 4096;
                        }
                    } else {
                        sbuf = [dev newBufferWithBytes:src_raw length:lyt.size + 64 options:MTLResourceStorageModeShared];
                    }
                    id<MTLBuffer> dbuf = [dev newBufferWithLength:total_dst + 64 options:MTLResourceStorageModeShared];
                    memset(dbuf.contents, 0xCC, dbuf.length);
                    [rset4 addAllocation:sbuf];
                    [rset4 addAllocation:dbuf];
                    if (shuf) [rset4 addAllocation:shuf];
                    [rset4 commit];

                    [alloc4 reset];
                    [cb4 beginCommandBufferWithAllocator:alloc4];
                    id<MTL4ComputeCommandEncoder> ce4 = [cb4 computeCommandEncoder];
                    size_t poff = 0; cur = 0;
                    for (unsigned l = 0; l < levels; l++) {
                        uint32_t rb, rows, slices, bpb; uint64_t base; unsigned th, td;
                        nvn_deswizzle_geom(&tc.d, l, 0, &rb, &rows, &slices, &base, &th, &td, &bpb);
                        size_t pitch = (rb + 3u) & ~3ull;
                        size_t img = (size_t)rows * pitch;
                        int rc = nvn_deswz_gpu_encode_layers_m4(ce4, tbl4, params4, poff, sbuf, 0, 0, sparse, &tc.d, l, 0, lyt.layers, dbuf, cur, pitch, img);
                        if (rc) { printf("BAD: %s ord=%d sp=%d L%u rc=%d\n", tc.name, order, sparse, l, rc); fail = 1; }
                        poff += 128; cur += img * lyt.layers;
                    }
                    [ce4 endEncoding];
                    [cb4 endCommandBuffer];
                    [q4 commit:&cb4 count:1];
                    [q4 signalEvent:ev4 value:++ev4_val];
                    while (ev4.signaledValue < ev4_val) { usleep(100); }

                    cur = 0; int ok = 1;
                    for (unsigned l = 0; l < levels; l++) {
                        uint32_t rb, rows, slices, bpb; uint64_t base; unsigned th, td;
                        nvn_deswizzle_geom(&tc.d, l, 0, &rb, &rows, &slices, &base, &th, &td, &bpb);
                        size_t pitch = (rb + 3u) & ~3ull;
                        size_t img = (size_t)rows * pitch;
                        for (unsigned layer = 0; layer < lyt.layers; layer++)
                            for (unsigned y = 0; y < rows; y++)
                                ok &= !memcmp((unsigned char *)dbuf.contents + cur + layer * img + (size_t)y * pitch,
                                              exp_buf + cur + layer * img + (size_t)y * pitch, rb);
                        cur += img * lyt.layers;
                    }
                    printf("%s ord=%d sparse=%d: %s\n", tc.name, order, sparse, ok ? "OK" : "BAD");
                    fail |= !ok; n++;
                    free(src_raw); free(exp_buf);
                }
            }
        }

        // 2. 64 KiB placement sparse tile GPU deswizzle (2D + 3D, clipped edge tiles, both GOB orders, contiguous + sparse page table)
        if (!nvn_deswz_gpu_tile_supported() || !nvn_deswz_gpu_tile_sparse_supported()) {
            printf("BAD: tile GPU deswizzle pipelines unavailable\n"); fail = 1;
        } else {
            struct { const char *name; nvn_texdesc d; uint32_t level, tx, ty, tz; int is3d; } tcases[] = {
                {"Tile2D RGBA8 full", {1, NVN_FORMAT_RGBA8, NVN_TEXTURE_FLAGS_SPARSE, 0, 256, 256, 1, 1, 0}, 0, 1, 0, 0, 0},
                {"Tile2D BC7 clipped", {1, NVN_FORMAT_BPTC_UNORM, NVN_TEXTURE_FLAGS_SPARSE, 0, 1000, 700, 1, 1, 0}, 0, 3, 2, 0, 0},
                {"Tile3D RGBA8 full", {2, NVN_FORMAT_RGBA8, NVN_TEXTURE_FLAGS_SPARSE, 0, 128, 128, 32, 1, 0}, 0, 1, 1, 0, 1},
                {"Tile3D RGBA8 clipped", {2, NVN_FORMAT_RGBA8, NVN_TEXTURE_FLAGS_SPARSE, 0, 100, 90, 20, 1, 0}, 0, 3, 2, 1, 1},
            };
            unsigned char *tile_src = malloc(65536), *cpu_out = malloc(65536);
            id<MTLBuffer> tile_dst = [dev newBufferWithLength:65536 options:MTLResourceStorageModeShared];
            for (int order = 0; order < 2; order++) {
                for (int sparse = 0; sparse < 2; sparse++) {
                    for (unsigned ci = 0; ci < sizeof(tcases) / sizeof(*tcases); ci++) {
                        nvn_texdesc td = tcases[ci].d; td.gob_order = (uint16_t)order;
                        fill_bytes(tile_src, 65536, 53u + ci * 19u + (unsigned)order * 11u + (unsigned)sparse * 3u);
                        uint32_t cwb = 0, crows = 0, cslices = 1;
                        size_t pitch = 2048, img = 0;
                        memset(cpu_out, 0x55, 65536);
                        int crc;
                        int bw = 1, bh = 1, bpb = nvn_fmt_bpb(td.format, &bw, &bh);
                        uint32_t tw = 0, th = 0, td_d = 0;
                        nvn_tex_sparse_tiles(&td, &tw, &th, &td_d);
                        (void)td_d;
                        pitch = (size_t)((tw + (uint32_t)bw - 1u) / (uint32_t)bw) * (size_t)bpb;
                        if (tcases[ci].is3d) {
                            img = pitch * ((th + (uint32_t)bh - 1u) / (uint32_t)bh);
                            crc = nvn_deswizzle_tile_3d(&td, tcases[ci].level, tcases[ci].tx, tcases[ci].ty, tcases[ci].tz, tile_src, cpu_out, pitch, img, &cwb, &crows, &cslices);
                        } else {
                            img = 0;
                            crc = nvn_deswizzle_tile(&td, tcases[ci].level, tcases[ci].tx, tcases[ci].ty, tile_src, cpu_out, pitch, &cwb, &crows);
                        }
                        if (crc) { printf("BAD: CPU tile %s rc=%d\n", tcases[ci].name, crc); fail = 1; continue; }
                        id<MTLBuffer> sbuf = nil, shuf = nil;
                        size_t sboff = 0;
                        if (sparse) {
                            shuf = [dev newBufferWithLength:65536 options:MTLResourceStorageModeShared];
                            sbuf = [dev newBufferWithLength:16 * sizeof(uint64_t) options:MTLResourceStorageModeShared];
                            uint64_t *pt = (uint64_t *)sbuf.contents;
                            for (size_t p = 0; p < 16; p++) {
                                size_t dp = (p * 7 + 3) & 15;
                                memcpy((unsigned char *)shuf.contents + dp * 4096, tile_src + p * 4096, 4096);
                                pt[p] = shuf.gpuAddress + dp * 4096;
                            }
                        } else {
                            sboff = 4096;
                            sbuf = [dev newBufferWithLength:sboff + 65536 options:MTLResourceStorageModeShared];
                            memcpy((unsigned char *)sbuf.contents + sboff, tile_src, 65536);
                        }
                        memset(tile_dst.contents, 0x55, 65536);
                        [rset4 addAllocation:sbuf];
                        [rset4 addAllocation:tile_dst];
                        if (shuf) [rset4 addAllocation:shuf];
                        [rset4 commit];
                        [alloc4 reset];
                        [cb4 beginCommandBufferWithAllocator:alloc4];
                        id<MTL4ComputeCommandEncoder> ce4 = [cb4 computeCommandEncoder];
                        uint32_t gwb = 0, grows = 0, gslices = 0;
                        int grc = nvn_deswz_gpu_tile_m4(ce4, tbl4, params4, 0, sbuf, sboff, 0, sparse, &td, tcases[ci].level,
                                                        tcases[ci].tx, tcases[ci].ty, tcases[ci].tz, tile_dst, 0, pitch, img, &gwb, &grows, &gslices);
                        [ce4 endEncoding];
                        [cb4 endCommandBuffer];
                        [q4 commit:&cb4 count:1];
                        [q4 signalEvent:ev4 value:++ev4_val];
                        while (ev4.signaledValue < ev4_val) { usleep(100); }

                        int ok = !grc && gwb == cwb && grows == crows && gslices == cslices;
                        for (uint32_t z = 0; ok && z < cslices; z++)
                            for (uint32_t y = 0; ok && y < crows; y++)
                                ok &= !memcmp((unsigned char *)tile_dst.contents + (size_t)z * img + (size_t)y * pitch,
                                              cpu_out + (size_t)z * img + (size_t)y * pitch, cwb);
                        printf("%s ord=%d sparse=%d: %s (%ux%ux%u)\n", tcases[ci].name, order, sparse, ok ? "OK" : "BAD", gwb, grows, gslices);
                        fail |= !ok; n++;
                    }
                }
            }
            free(tile_src); free(cpu_out);
        }

        printf("== all %u cases pass / negative control flagged ==\n", n);
        return fail != 0;
    }
}
