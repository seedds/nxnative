"""Non-contraction arithmetic helpers (dmsh_rewrite.py no_contraction): replaces spirv-cross's [[clang::optnone]] on spvFAdd/spvFSub/spvFMul with always_inline +
#pragma clang fp contract(off) while preserving the explicit fma(...) body, eliminating call/spill overhead without contracting into fused FMA on Metal."""
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
sys.path.insert(0, str(TOOLS))
from dmsh_rewrite import no_contraction   # noqa: E402

HEAD = '''#include <metal_stdlib>
using namespace metal;

template<typename T>
[[clang::optnone]] T spvFMul(T l, T r)
{
    return fma(l, r, T(0));
}

template<typename T>
[[clang::optnone]] T spvFAdd(T l, T r)
{
    return fma(T(1), l, r);
}

template<typename T>
[[clang::optnone]] T spvFSub(T l, T r)
{
    return fma(T(-1), r, l);
}

'''

KERNEL = '''kernel void check(device const uint* in [[buffer(0)]], device uint* out [[buffer(1)]], uint tid [[thread_position_in_grid]])
{
    float a = as_type<float>(in[tid * 3 + 0]);
    float b = as_type<float>(in[tid * 3 + 1]);
    float c = as_type<float>(in[tid * 3 + 2]);
    float m_spv = spvFMul(a, b);
    float m_raw = a * b;
    out[tid * 4 + 0] = as_type<uint>(spvFAdd(m_spv, c));
    out[tid * 4 + 1] = as_type<uint>(spvFSub(m_spv, c));
    out[tid * 4 + 2] = as_type<uint>(spvFAdd(m_raw, c));
    out[tid * 4 + 3] = as_type<uint>(m_spv + c);
}
'''

RUNNER = r'''#import <Metal/Metal.h>
#include <stdint.h>
#include <stdio.h>
int main(int argc, char **argv) {
 @autoreleasepool {
    id<MTLDevice> d = MTLCreateSystemDefaultDevice();
    if (!d) return 2;
    NSError *err = nil;
    id<MTLLibrary> lib = [d newLibraryWithURL:[NSURL fileURLWithPath:@(argv[1])] error:&err];
    id<MTLComputePipelineState> ps = lib ? [d newComputePipelineStateWithFunction:[lib newFunctionWithName:@"check"] error:&err] : nil;
    if (!ps) { fprintf(stderr, "%s\n", err.localizedDescription.UTF8String); return 1; }
    // a = 1 + 2^-23, b = 1 + 2^-23 -> fl(a*b) = 1 + 2^-22 (0x3f800002); fused fma(a,b,-(1+2^-22)) = 2^-46 (0x28800000) != 0
    uint32_t in_bits[6] = {
        0x3f800001u, 0x3f800001u, 0xbf800002u,
        0x3f800001u, 0x3f800001u, 0x3f800002u,
    };
    id<MTLBuffer> inBuf = [d newBufferWithBytes:in_bits length:sizeof(in_bits) options:MTLResourceStorageModeShared];
    id<MTLBuffer> outBuf = [d newBufferWithLength:8 * sizeof(uint32_t) options:MTLResourceStorageModeShared];
    id<MTLCommandQueue> q = [d newCommandQueue];
    id<MTLCommandBuffer> cb = [q commandBuffer];
    id<MTLComputeCommandEncoder> en = [cb computeCommandEncoder];
    [en setComputePipelineState:ps]; [en setBuffer:inBuf offset:0 atIndex:0]; [en setBuffer:outBuf offset:0 atIndex:1];
    [en dispatchThreads:MTLSizeMake(2,1,1) threadsPerThreadgroup:MTLSizeMake(2,1,1)];
    [en endEncoding]; [cb commit]; [cb waitUntilCompleted];
    if (cb.status == MTLCommandBufferStatusError) return 1;
    const uint32_t *o = outBuf.contents;
    // Thread 0: spvFAdd(spvFMul), spvFAdd(raw mul), spvFMul + raw add must all be 0.0 (no contraction)
    if (o[0] != 0 || o[2] != 0 || o[3] != 0) { fprintf(stderr, "contracted add: %08x %08x %08x\n", o[0], o[2], o[3]); return 1; }
    // Thread 1: spvFSub(spvFMul) must be 0.0
    if (o[5] != 0) { fprintf(stderr, "contracted sub: %08x\n", o[5]); return 1; }
    return 0;
 }
}
'''


class NoContraction(unittest.TestCase):
    def test_rewrites_helpers_and_is_idempotent(self):
        out = no_contraction(HEAD + KERNEL)
        self.assertNotIn('[[clang::optnone]]', out)
        self.assertEqual(out.count('static inline __attribute__((always_inline)) T spvF'), 3)
        self.assertEqual(out.count('#pragma clang fp contract(off)'), 3)
        self.assertIn('return fma(T(1), l, r);', out)
        self.assertIn('return fma(T(-1), r, l);', out)
        self.assertIn('return fma(l, r, T(0));', out)
        self.assertTrue(out.endswith(KERNEL))
        self.assertEqual(no_contraction(out), out)

    def test_unrelated_optnone_untouched(self):
        other = 'template<typename T>\n[[clang::optnone]] T spvReflect(T i, T n)\n{\n    return i;\n}\n'
        self.assertEqual(no_contraction(other), other)
        self.assertEqual(no_contraction(KERNEL), KERNEL)

    @unittest.skipUnless(shutil.which('xcrun') and shutil.which('clang'), 'needs Xcode and Metal')
    def test_gpu_preserves_non_contraction(self):
        metal = subprocess.check_output(['xcrun', '-f', 'metal'], text=True).strip()
        metallib = subprocess.check_output(['xcrun', '-f', 'metallib'], text=True).strip()
        sdk = subprocess.check_output(['xcrun', '--show-sdk-path'], text=True).strip()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'test.metal').write_text(no_contraction(HEAD + KERNEL))
            (root / 'run.m').write_text(RUNNER)
            subprocess.run(['clang', '-fobjc-arc', '-O1', str(root / 'run.m'), '-framework', 'Metal', '-framework', 'Foundation', '-o', str(root / 'run')], check=True, capture_output=True)
            for mode in ('relaxed', 'fast'):
                air = root / f'{mode}.air'
                lib = root / f'{mode}.metallib'
                subprocess.run([metal, '-isysroot', sdk, '-c', '-O1', '-mmacosx-version-min=15.0', '-fpreserve-invariance', '-fwrapv', f'-fmetal-math-mode={mode}', str(root / 'test.metal'), '-o', str(air)], check=True, capture_output=True)
                subprocess.run([metallib, str(air), '-o', str(lib)], check=True, capture_output=True)
                r = subprocess.run([str(root / 'run'), str(lib)], capture_output=True, text=True)
                if r.returncode == 2: self.skipTest('no Metal device')
                self.assertEqual(r.returncode, 0, f'{mode}: {r.stdout}{r.stderr}')


if __name__ == '__main__':
    unittest.main()
