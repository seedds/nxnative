"""Non-contraction arithmetic helpers in pinned SPIRV-Cross (upstream 98cbb7c0, 95fe5ad4, 300681bb; PR #3842):
SPIR-V Decoration NoContraction on OpFAdd/OpFSub/OpFMul translates to inlined Metal helpers with scoped fp pragmas
instead of [[clang::optnone]], eliminating call/spill overhead while preserving non-contraction, TwoSum/ErrFma
directed-rounding residuals, and negative zero on Metal."""
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

TOOLS = Path(__file__).resolve().parents[1] / 'tools'
IOS_TOOLS = Path(__file__).resolve().parents[2] / 'ios/tools'
sys.path.insert(0, str(TOOLS))
sys.path.insert(0, str(IOS_TOOLS))
import dmsh_chain   # noqa: E402
import ios_metal   # noqa: E402

SPV_ASM = '''
OpCapability Shader
%ext = OpExtInstImport "GLSL.std.450"
OpMemoryModel Logical GLSL450
OpEntryPoint GLCompute %main "main" %gid %in_buf %out_buf
OpExecutionMode %main LocalSize 8 1 1
OpDecorate %gid BuiltIn GlobalInvocationId
OpDecorate %arr ArrayStride 4
OpMemberDecorate %blk 0 Offset 0
OpDecorate %blk Block
OpDecorate %in_buf DescriptorSet 0
OpDecorate %in_buf Binding 0
OpDecorate %in_buf NonWritable
OpDecorate %out_buf DescriptorSet 0
OpDecorate %out_buf Binding 1
OpDecorate %out_buf NonReadable
OpDecorate %m_spv NoContraction
OpDecorate %r0 NoContraction
OpDecorate %r1 NoContraction
OpDecorate %r2 NoContraction
OpDecorate %s_fast NoContraction
OpDecorate %t_fast NoContraction
OpDecorate %err_fast NoContraction
OpDecorate %bv NoContraction
OpDecorate %av NoContraction
OpDecorate %da NoContraction
OpDecorate %db NoContraction
OpDecorate %err_knuth NoContraction
OpDecorate %u1 NoContraction
OpDecorate %alpha1 NoContraction
OpDecorate %z_bv NoContraction
OpDecorate %z_av NoContraction
OpDecorate %z_da NoContraction
OpDecorate %z_db NoContraction
OpDecorate %z NoContraction
OpDecorate %beta1 NoContraction
OpDecorate %b_bv NoContraction
OpDecorate %b_av NoContraction
OpDecorate %b_da NoContraction
OpDecorate %b_db NoContraction
OpDecorate %beta2 NoContraction
OpDecorate %g0 NoContraction
OpDecorate %gamma NoContraction
OpDecorate %err_fma NoContraction
%void = OpTypeVoid
%fn = OpTypeFunction %void
%uint = OpTypeInt 32 0
%float = OpTypeFloat 32
%uint3 = OpTypeVector %uint 3
%arr = OpTypeRuntimeArray %uint
%blk = OpTypeStruct %arr
%ptr_blk = OpTypePointer StorageBuffer %blk
%ptr_u = OpTypePointer StorageBuffer %uint
%ptr_gid = OpTypePointer Input %uint3
%in_buf = OpVariable %ptr_blk StorageBuffer
%out_buf = OpVariable %ptr_blk StorageBuffer
%gid = OpVariable %ptr_gid Input
%c0 = OpConstant %uint 0
%c1 = OpConstant %uint 1
%c2 = OpConstant %uint 2
%c3 = OpConstant %uint 3
%c4 = OpConstant %uint 4
%c5 = OpConstant %uint 5
%c6 = OpConstant %uint 6
%c7 = OpConstant %uint 7
%c8 = OpConstant %uint 8
%main = OpFunction %void None %fn
%entry = OpLabel
%xyz = OpLoad %uint3 %gid
%tid = OpCompositeExtract %uint %xyz 0
%ib = OpIMul %uint %tid %c3
%i1 = OpIAdd %uint %ib %c1
%i2 = OpIAdd %uint %ib %c2
%pa = OpAccessChain %ptr_u %in_buf %c0 %ib
%pb = OpAccessChain %ptr_u %in_buf %c0 %i1
%pc = OpAccessChain %ptr_u %in_buf %c0 %i2
%au = OpLoad %uint %pa
%bu = OpLoad %uint %pb
%cu = OpLoad %uint %pc
%a = OpBitcast %float %au
%b = OpBitcast %float %bu
%c = OpBitcast %float %cu
; 0..3: non-contraction (spv+spv, spvSub, raw*+spvAdd, spvMul+raw+)
%m_spv = OpFMul %float %a %b
%m_raw = OpFMul %float %a %b
%r0 = OpFAdd %float %m_spv %c
%r1 = OpFSub %float %m_spv %c
%r2 = OpFAdd %float %m_raw %c
%r3 = OpFAdd %float %m_spv %c
; 4: FastTwoSum (|a| >= |b|)
%s_fast = OpFAdd %float %a %b
%t_fast = OpFSub %float %s_fast %a
%err_fast = OpFSub %float %b %t_fast
; 5: Knuth TwoSum (arbitrary order)
%bv = OpFSub %float %s_fast %a
%av = OpFSub %float %s_fast %bv
%da = OpFSub %float %a %av
%db = OpFSub %float %b %bv
%err_knuth = OpFAdd %float %da %db
; 6: Boldo-Muller ErrFma residual
%r1_fma = OpExtInst %float %ext Fma %a %b %c
%u1 = OpFMul %float %a %b
%neg_u1 = OpFNegate %float %u1
%u2 = OpExtInst %float %ext Fma %a %b %neg_u1
%alpha1 = OpFAdd %float %c %u2
%z_bv = OpFSub %float %alpha1 %c
%z_av = OpFSub %float %alpha1 %z_bv
%z_da = OpFSub %float %c %z_av
%z_db = OpFSub %float %u2 %z_bv
%z = OpFAdd %float %z_da %z_db
%beta1 = OpFAdd %float %u1 %alpha1
%b_bv = OpFSub %float %beta1 %u1
%b_av = OpFSub %float %beta1 %b_bv
%b_da = OpFSub %float %u1 %b_av
%b_db = OpFSub %float %alpha1 %b_bv
%beta2 = OpFAdd %float %b_da %b_db
%g0 = OpFSub %float %beta1 %r1_fma
%gamma = OpFAdd %float %g0 %beta2
%err_fma = OpFAdd %float %gamma %z
; 7: raw spvFMul(a, b) for negative-zero check
%ob = OpIMul %uint %tid %c8
%o1 = OpIAdd %uint %ob %c1
%o2 = OpIAdd %uint %ob %c2
%o3 = OpIAdd %uint %ob %c3
%o4 = OpIAdd %uint %ob %c4
%o5 = OpIAdd %uint %ob %c5
%o6 = OpIAdd %uint %ob %c6
%o7 = OpIAdd %uint %ob %c7
%u_r0 = OpBitcast %uint %r0
%u_r1 = OpBitcast %uint %r1
%u_r2 = OpBitcast %uint %r2
%u_r3 = OpBitcast %uint %r3
%u_r4 = OpBitcast %uint %err_fast
%u_r5 = OpBitcast %uint %err_knuth
%u_r6 = OpBitcast %uint %err_fma
%u_r7 = OpBitcast %uint %m_spv
%p0 = OpAccessChain %ptr_u %out_buf %c0 %ob
%p1 = OpAccessChain %ptr_u %out_buf %c0 %o1
%p2 = OpAccessChain %ptr_u %out_buf %c0 %o2
%p3 = OpAccessChain %ptr_u %out_buf %c0 %o3
%p4 = OpAccessChain %ptr_u %out_buf %c0 %o4
%p5 = OpAccessChain %ptr_u %out_buf %c0 %o5
%p6 = OpAccessChain %ptr_u %out_buf %c0 %o6
%p7 = OpAccessChain %ptr_u %out_buf %c0 %o7
OpStore %p0 %u_r0
OpStore %p1 %u_r1
OpStore %p2 %u_r2
OpStore %p3 %u_r3
OpStore %p4 %u_r4
OpStore %p5 %u_r5
OpStore %p6 %u_r6
OpStore %p7 %u_r7
OpReturn
OpFunctionEnd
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
    id<MTLFunction> fn = lib ? [lib newFunctionWithName:@"main0"] : nil;
    id<MTLComputePipelineState> ps = fn ? [d newComputePipelineStateWithFunction:fn error:&err] : nil;
    if (!ps) { fprintf(stderr, "%s\n", err.localizedDescription.UTF8String); return 1; }
    // Thread 0: a=b=1+2^-23, c=-(1+2^-22) -> fl(a*b)+c = 0 (fused = 2^-46 = 0x28800000)
    // Thread 1: a=b=1+2^-23, c=+(1+2^-22) -> fl(a*b)-c = 0 (fused = 2^-46 = 0x28800000)
    // Thread 2: a=1.0, b=2^-24+2^-25 (0x33c00000) -> FastTwoSum/Knuth TwoSum err = -2^-25 (0xb3000000)
    // Thread 3: a=2^-24+2^-25, b=1.0 -> Knuth TwoSum err = -2^-25 (0xb3000000)
    // Thread 4: a=1.0, b=2^-25 (0x33000000) -> FastTwoSum err = +2^-25 (0x33000000)
    // Thread 5: a=b=1+2^-23, c=1.0 -> ErrFma residual = +2^-46 (0x28800000)
    // Thread 6: a=-0.0, b=1.0, c=0.0 -> spvFMul(-0.0, 1.0) preserves -0.0 (0x80000000)
    uint32_t in_bits[21] = {
        0x3f800001u, 0x3f800001u, 0xbf800002u,
        0x3f800001u, 0x3f800001u, 0x3f800002u,
        0x3f800000u, 0x33c00000u, 0x00000000u,
        0x33c00000u, 0x3f800000u, 0x00000000u,
        0x3f800000u, 0x33000000u, 0x00000000u,
        0x3f800001u, 0x3f800001u, 0x3f800000u,
        0x80000000u, 0x3f800000u, 0x00000000u,
    };
    id<MTLBuffer> inBuf = [d newBufferWithBytes:in_bits length:sizeof(in_bits) options:MTLResourceStorageModeShared];
    id<MTLBuffer> outBuf = [d newBufferWithLength:7 * 8 * sizeof(uint32_t) options:MTLResourceStorageModeShared];
    id<MTLArgumentEncoder> enc = [fn newArgumentEncoderWithBufferIndex:0];
    id<MTLBuffer> argBuf = [d newBufferWithLength:enc.encodedLength options:MTLResourceStorageModeShared];
    [enc setArgumentBuffer:argBuf offset:0];
    [enc setBuffer:inBuf offset:0 atIndex:0];
    [enc setBuffer:outBuf offset:0 atIndex:1];
    id<MTLCommandQueue> q = [d newCommandQueue];
    id<MTLCommandBuffer> cb = [q commandBuffer];
    id<MTLComputeCommandEncoder> en = [cb computeCommandEncoder];
    [en setComputePipelineState:ps];
    [en setBuffer:argBuf offset:0 atIndex:0];
    [en useResource:inBuf usage:MTLResourceUsageRead];
    [en useResource:outBuf usage:MTLResourceUsageWrite];
    [en dispatchThreads:MTLSizeMake(7,1,1) threadsPerThreadgroup:MTLSizeMake(7,1,1)];
    [en endEncoding]; [cb commit]; [cb waitUntilCompleted];
    if (cb.status == MTLCommandBufferStatusError) return 1;
    const uint32_t *o = outBuf.contents;
    if (o[0] != 0 || o[2] != 0 || o[3] != 0) { fprintf(stderr, "contracted add: %08x %08x %08x\n", o[0], o[2], o[3]); return 1; }
    if (o[8 + 1] != 0) { fprintf(stderr, "contracted sub: %08x\n", o[8 + 1]); return 1; }
    if (o[2 * 8 + 4] != 0xb3000000u || o[2 * 8 + 5] != 0xb3000000u) {
        fprintf(stderr, "twosum neg err: fast=%08x knuth=%08x\n", o[2 * 8 + 4], o[2 * 8 + 5]); return 1;
    }
    if (o[3 * 8 + 5] != 0xb3000000u) { fprintf(stderr, "knuth swap err: %08x\n", o[3 * 8 + 5]); return 1; }
    if (o[4 * 8 + 4] != 0x33000000u) { fprintf(stderr, "twosum pos err: %08x\n", o[4 * 8 + 4]); return 1; }
    if (o[5 * 8 + 6] != 0x28800000u) { fprintf(stderr, "errfma residual: %08x\n", o[5 * 8 + 6]); return 1; }
    if (o[6 * 8 + 7] != 0x80000000u) { fprintf(stderr, "spvFMul neg zero lost: %08x\n", o[6 * 8 + 7]); return 1; }
    return 0;
 }
}
'''


def _metal_cmd(base, mode, emit_llvm=False):
    cmd = [f'-fmetal-math-mode={mode}' if f.startswith('-fmetal-math-mode=') else f for f in base]
    if emit_llvm:
        i = cmd.index('-c')
        cmd[i:i + 1] = ['-S', '-emit-llvm']
    return cmd


@unittest.skipUnless(shutil.which('spirv-as') and shutil.which('spirv-val'), 'needs spirv-as and spirv-val')
class NoContraction(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(prefix='dmsh_no_contraction_')
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.work = Path(cls.tmp.name)
        spvasm = cls.work / 'check.spvasm'
        cls.spv = cls.work / 'check.spv'
        spvasm.write_text(SPV_ASM)
        subprocess.run(['spirv-as', '--target-env', 'vulkan1.2', str(spvasm), '-o', str(cls.spv)], check=True, capture_output=True)
        subprocess.run(['spirv-val', '--target-env', 'vulkan1.2', str(cls.spv)], check=True, capture_output=True)
        cls.msl32 = subprocess.check_output([dmsh_chain.SPIRV_CROSS, *dmsh_chain.CROSS_MSL, str(cls.spv)], text=True)
        cls.msl23 = subprocess.check_output([dmsh_chain.SPIRV_CROSS, '--msl', '--msl-version', '20300', str(cls.spv)], text=True)

    def test_spirv_cross_emits_inlined_precise_helpers(self):
        # SPVFuncImplFAdd (1), SPVFuncImplFSub (1), SPVFuncImplFMul (4: scalar/vec + 3 matrix helpers)
        self.assertNotIn('[[clang::optnone]]', self.msl32)
        self.assertEqual(self.msl32.count('#pragma metal fp math_mode(safe)'), 6)
        self.assertEqual(self.msl32.count('#pragma metal fp contract(off)'), 6)
        self.assertIn('return fma(l, r, T(-0.0));', self.msl32)
        self.assertIn('return fma(T(1), l, r);', self.msl32)
        self.assertIn('return fma(T(-1), r, l);', self.msl32)
        self.assertNotIn('[[clang::optnone]]', self.msl23)
        self.assertEqual(self.msl23.count('static inline __attribute__((always_inline)) '), 6)
        self.assertEqual(self.msl23.count('#pragma clang fp contract(off)'), 6)

    @unittest.skipUnless(shutil.which('xcrun'), 'needs Xcode and Metal')
    def test_inlined_in_llvm_ir_for_macos_and_ios(self):
        src = self.work / 'test.metal'
        src.write_text(self.msl32)
        for name, base in (('macosx', dmsh_chain.MAC_METAL), ('iphoneos', ios_metal.METAL)):
            ll_path = self.work / f'{name}.ll'
            subprocess.run(_metal_cmd(base, 'relaxed', emit_llvm=True) + [str(src), '-o', str(ll_path)],
                           check=True, capture_output=True)
            ll = ll_path.read_text()
            body = ll[ll.index('@main0('):]
            body = body[:body.index('\n}\n')]
            self.assertEqual(re.findall(r'call [^@]*@(\S*spvF(?:Add|Sub|Mul)\S*)\(', body), [], name)
            fma_calls = [ln for ln in body.splitlines() if '@air.fma.f32' in ln]
            self.assertGreaterEqual(len(fma_calls), 10, name)
            for ln in fma_calls:
                self.assertNotIn('contract', ln, f'{name}: {ln}')
                self.assertNotIn('reassoc', ln, f'{name}: {ln}')

    @unittest.skipUnless(shutil.which('xcrun') and shutil.which('clang'), 'needs Xcode and Metal')
    def test_gpu_preserves_non_contraction_twosum_and_neg_zero(self):
        src = self.work / 'test.metal'
        src.write_text(self.msl32)
        runner = self.work / 'run'
        (self.work / 'run.m').write_text(RUNNER)
        subprocess.run(['clang', '-fobjc-arc', '-O1', str(self.work / 'run.m'),
                        '-framework', 'Metal', '-framework', 'Foundation', '-o', str(runner)], check=True, capture_output=True)
        for mode in ('relaxed', 'fast'):
            air = self.work / f'{mode}.air'
            lib = self.work / f'{mode}.metallib'
            subprocess.run(_metal_cmd(dmsh_chain.MAC_METAL, mode) + [str(src), '-o', str(air)], check=True, capture_output=True)
            subprocess.run(['xcrun', '-sdk', 'macosx', 'metallib', str(air), '-o', str(lib)], check=True, capture_output=True)
            r = subprocess.run([str(runner), str(lib)], capture_output=True, text=True)
            if r.returncode == 2: self.skipTest('no Metal device')
            self.assertEqual(r.returncode, 0, f'{mode}: {r.stdout}{r.stderr}')


if __name__ == '__main__':
    unittest.main()
