// Inject a compute pipeline error at the Metal device, then drive the actual NVN dispatch path.
#import <objc/runtime.h>
#include "../nvn/nvn_mtl.m"

void *front_metal_layer(void) { return NULL; }
module_t *module_of(const void *p) { (void)p; return NULL; }
module_t *g_mod; int g_nmod;
void svc_thread_dump(void) {}
uint64_t now_ns(void) { return bp_now(); }

static int checks, failed, compile_attempts;
static NSString *compile_error;
#define CHECK(c, label) do { checks++; if (!(c)) { failed++; fprintf(stderr, "FAIL: %s\n", label); } } while (0)

static id fail_compute_pipeline(id self, SEL sel, id<MTLFunction> f, NSError **error) __attribute__((ns_returns_retained));
static id fail_compute_pipeline(id self, SEL sel, id<MTLFunction> f, NSError **error) {
    compile_attempts++;
    if (error) *error = [NSError errorWithDomain:@"TestMetalCompiler" code:2 userInfo:@{NSLocalizedDescriptionKey: compile_error}];
    return nil;
}

@interface FailingSpecLibrary : NSObject { @public id<MTLLibrary> lib; int fail_left, calls; } @end
@implementation FailingSpecLibrary
- (id)forwardingTargetForSelector:(SEL)selector { return lib; }
- (id<MTLFunction>)newFunctionWithName:(NSString *)name constantValues:(MTLFunctionConstantValues *)cv error:(NSError **)error {
    calls++;
    if (fail_left > 0) {
        fail_left--;
        if (error) *error = [NSError errorWithDomain:@"TestMetalCompiler" code:2 userInfo:@{NSLocalizedDescriptionKey: @"Compilation failed: XPC_ERROR_CONNECTION_INTERRUPTED"}];
        return nil;
    }
    return [lib newFunctionWithName:name constantValues:cv error:error];
}
@end

static NvShader *shader(id<MTLFunction> function, const char *key) {
    NvShader *cs = [NvShader new];
    snprintf(cs->key, sizeof cs->key, "%s", key);
    cs->stage = 5;
    cs->fn = function;
    cs->ae = [function newArgumentEncoderWithBufferIndex:0];
    cs->rf.tg[0] = cs->rf.tg[1] = cs->rf.tg[2] = 1;
    cs->rf.nb = 1;
    cs->rf.b[0] = (nvn_rbind){.kind=NVN_RB_SBUFP, .rw=1, .reg=0, .aid=0};
    return cs;
}

int main(void) { @autoreleasepool {
    mtl_init();
    NSError *error = nil;
    id<MTLLibrary> lib = [g_dev newLibraryWithSource:@"#include <metal_stdlib>\nusing namespace metal;\n"
        "struct Args { device uint *out [[id(0)]]; };\n"
        "kernel void write_value(constant Args &a [[buffer(0)]]) { a.out[0] = 42; }\n" options:nil error:&error];
    id<MTLFunction> function = [lib newFunctionWithName:@"write_value"];
    Method method = class_getInstanceMethod([(id)g_dev class], @selector(newComputePipelineStateWithFunction:error:));
    if (!function || !method) { fprintf(stderr, "Cannot set up compute test: %s\n", error.localizedDescription.UTF8String); return 1; }

    NvProg *program = [NvProg new];
    prog_t pg = {.serial=960011};
    serial_put(pg.serial, program);
    size_t page = (size_t)getpagesize();
    void *mem = NULL;
    if (posix_memalign(&mem, page, page)) return 1;
    memset(mem, 0, page);
    mtl_pool_add(mem, page);
    mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R);
    S.cprog = &pg;
    S.ssbo[5][0] = (p_bind_buf){.addr=(uint64_t)mem, .size=page};
    p_dispatch one = {.x=1, .y=1, .z=1};

    NvShader *retry = shader(function, "1111111111111111");
    program->sh[5] = retry;
    compile_error = @"Compilation failed: XPC_ERROR_CONNECTION_INTERRUPTED";
    IMP original = method_setImplementation(method, (IMP)fail_compute_pipeline);
    dispatch(&one);
    method_setImplementation(method, original);
    CHECK(compile_attempts == 1 && !retry->cps_failed, "a compiler-service interruption leaves the shader retryable");
    dispatch(&one);
    uint64_t fence = mtl_sub_commit();
    CHECK(mtl_wait(fence, 5000000000ull), "retry submission completes");
    mtl_drain();
    CHECK(!mtl_last_commit_error() && *(uint32_t *)mem == 42, "the next dispatch builds the pipeline and writes the result");

    mtl_sub_begin(); state_reset(); memset(&R, 0, sizeof R);
    S.cprog = &pg;
    S.ssbo[5][0] = (p_bind_buf){.addr=(uint64_t)mem, .size=page};
    NvShader *refused = shader(function, "2222222222222222");
    program->sh[5] = refused;
    compile_attempts = 0;
    compile_error = @"Compute pipeline refused";
    original = method_setImplementation(method, (IMP)fail_compute_pipeline);
    dispatch(&one);
    dispatch(&one);
    method_setImplementation(method, original);
    CHECK(compile_attempts == 1 && refused->cps_failed, "a permanent refusal is cached");

    NvShader *crasher = shader(function, "3333333333333333");
    program->sh[5] = crasher;
    compile_attempts = 0;
    compile_error = @"Compilation failed: XPC_ERROR_CONNECTION_INTERRUPTED";
    original = method_setImplementation(method, (IMP)fail_compute_pipeline);
    for (int i = 0; i < CPS_DIED_RETRY_MAX - 1; i++) dispatch(&one);
    int still_retryable = !crasher->cps_failed && compile_attempts == CPS_DIED_RETRY_MAX - 1;
    dispatch(&one);
    dispatch(&one);
    dispatch(&one);
    method_setImplementation(method, original);
    CHECK(still_retryable, "compiler-service deaths stay retryable below the cap");
    CHECK(compile_attempts == CPS_DIED_RETRY_MAX && crasher->cps_failed, "repeated compiler-service deaths cap retries and skip later dispatches");

    if ([(id)g_dev respondsToSelector:@selector(newCompilerWithDescriptor:error:)]) {
        NSString *fcSrc =
            @"#include <metal_stdlib>\nusing namespace metal;\n"
            @"constant bool fc_a [[function_constant(0)]];\n"
            @"kernel void k_fc(device uint *out [[buffer(0)]]) { out[0] = fc_a ? 1u : 2u; }\n"
            @"vertex float4 v_fc(uint vid [[vertex_id]]) { return float4(fc_a ? 1.0f : 0.0f, 0.0f, 0.0f, 1.0f); }\n"
            @"fragment float4 f_fc() { return float4(fc_a ? 1.0f : 0.0f, 0.0f, 0.0f, 1.0f); }\n";
        id<MTLLibrary> fcLib = [g_dev newLibraryWithSource:fcSrc options:nil error:&error];
        MTL4PipelineDataSetSerializerDescriptor *sd = [MTL4PipelineDataSetSerializerDescriptor new];
        sd.configuration = MTL4PipelineDataSetSerializerConfigurationCaptureBinaries;
        id<MTL4PipelineDataSetSerializer> ser = [g_dev newPipelineDataSetSerializerWithDescriptor:sd];
        MTL4CompilerDescriptor *cd = [MTL4CompilerDescriptor new];
        cd.pipelineDataSetSerializer = ser;
        id<MTL4Compiler> comp = [g_dev newCompilerWithDescriptor:cd error:&error];
        MTLFunctionConstantValues *cv = [MTLFunctionConstantValues new];
        bool t = true; [cv setConstantValue:&t type:MTLDataTypeBool atIndex:0];
        MTL4LibraryFunctionDescriptor *klf = [MTL4LibraryFunctionDescriptor new]; klf.library = fcLib; klf.name = @"k_fc";
        MTL4SpecializedFunctionDescriptor *ksf = [MTL4SpecializedFunctionDescriptor new]; ksf.functionDescriptor = klf; ksf.constantValues = cv;
        MTL4ComputePipelineDescriptor *cpd = [MTL4ComputePipelineDescriptor new]; cpd.computeFunctionDescriptor = ksf;
        MTL4LibraryFunctionDescriptor *vlf = [MTL4LibraryFunctionDescriptor new]; vlf.library = fcLib; vlf.name = @"v_fc";
        MTL4SpecializedFunctionDescriptor *vsf = [MTL4SpecializedFunctionDescriptor new]; vsf.functionDescriptor = vlf; vsf.constantValues = cv;
        MTL4LibraryFunctionDescriptor *flf = [MTL4LibraryFunctionDescriptor new]; flf.library = fcLib; flf.name = @"f_fc";
        MTL4SpecializedFunctionDescriptor *fsf = [MTL4SpecializedFunctionDescriptor new]; fsf.functionDescriptor = flf; fsf.constantValues = cv;
        MTL4RenderPipelineDescriptor *rpd = [MTL4RenderPipelineDescriptor new];
        rpd.vertexFunctionDescriptor = vsf; rpd.fragmentFunctionDescriptor = fsf;
        rpd.colorAttachments[0].pixelFormat = MTLPixelFormatBGRA8Unorm;
        id c_ok = comp ? [comp newComputePipelineStateWithDescriptor:cpd compilerTaskOptions:nil error:&error] : nil;
        id r_ok = comp ? [comp newRenderPipelineStateWithDescriptor:rpd compilerTaskOptions:nil error:&error] : nil;
        NSString *apath = [NSString stringWithFormat:@"/tmp/t_dispatch_arch_%d.mtl4a", getpid()];
        id<MTL4Archive> arch = (c_ok && r_ok && [ser serializeAsArchiveAndFlushToURL:[NSURL fileURLWithPath:apath] error:&error])
            ? [g_dev newArchiveWithURL:[NSURL fileURLWithPath:apath] error:&error] : nil;
        unlink(apath.fileSystemRepresentation);
        CHECK(arch != nil, "built real Metal 4 test archive for direct lookup guards");
        if (arch) {
            NSArray<id<MTL4Archive>> *savedBundles = g_arch_bundles, *savedArch4 = g_arch4, *savedArch4p = g_arch4p;
            g_arch_bundles = @[arch]; g_arch4 = @[arch]; g_arch4p = @[];
            CHECK(bundle_compute(cpd) != nil, "bundle_compute hits valid specialized compute pipeline");
            CHECK(bundle_render(rpd) != nil, "bundle_render hits valid specialized render pipeline");

            MTL4LibraryFunctionDescriptor *badK = [MTL4LibraryFunctionDescriptor new]; badK.library = fcLib; badK.name = @"no_such_kernel";
            MTL4ComputePipelineDescriptor *badCpd = [MTL4ComputePipelineDescriptor new]; badCpd.computeFunctionDescriptor = badK;
            MTL4LibraryFunctionDescriptor *badV = [MTL4LibraryFunctionDescriptor new]; badV.library = fcLib; badV.name = @"no_such_vertex";
            MTL4RenderPipelineDescriptor *badRpd = [MTL4RenderPipelineDescriptor new]; badRpd.vertexFunctionDescriptor = badV;
            CHECK(bundle_compute(badCpd) == nil && arch_lookup(badCpd, 1, NULL) == nil, "missing compute function returns nil without aborting");
            CHECK(bundle_render(badRpd) == nil && arch_lookup(badRpd, 0, NULL) == nil, "missing vertex function returns nil without aborting");

            FailingSpecLibrary *fl = [FailingSpecLibrary new]; fl->lib = fcLib; fl->fail_left = 2;
            MTL4LibraryFunctionDescriptor *dlf = [MTL4LibraryFunctionDescriptor new]; dlf.library = (id<MTLLibrary>)fl; dlf.name = @"k_fc";
            MTL4SpecializedFunctionDescriptor *dsf = [MTL4SpecializedFunctionDescriptor new]; dsf.functionDescriptor = dlf; dsf.constantValues = cv;
            MTL4ComputePipelineDescriptor *dcpd = [MTL4ComputePipelineDescriptor new]; dcpd.computeFunctionDescriptor = dsf;
            CHECK(bundle_compute(dcpd) == nil && fl->calls == 2, "bundle_compute retries once on compiler death then returns nil without aborting");

            fl->fail_left = 1; fl->calls = 0;
            CHECK(bundle_compute(dcpd) != nil && fl->calls == 2, "bundle_compute recovers on a single transient compiler death");

            // On an indexed archive with st==0 (unverified compat), a failed specialization must not poison ArchCompat state to -1
            fl->fail_left = 2; fl->calls = 0;
            uint64_t dk = arch_key(dcpd);
            ArchCompat *ac = [ArchCompat new]; atomic_store(&ac->state, 0);
            objc_setAssociatedObject(arch, &g_arch_compat_tag, ac, OBJC_ASSOCIATION_RETAIN_NONATOMIC);
            nvn_hm_put(&g_arch_ix, &dk, (__bridge void *)arch);
            CHECK(arch_lookup(dcpd, 1, NULL) == nil && atomic_load(&ac->state) == 0, "failed specialization does not mark unverified archive incompatible");
            nvn_hm_clear(&g_arch_ix, NULL);
            objc_setAssociatedObject(arch, &g_arch_compat_tag, nil, OBJC_ASSOCIATION_RETAIN_NONATOMIC);

            g_arch_bundles = savedBundles; g_arch4 = savedArch4; g_arch4p = savedArch4p;
        }
    }

    // The reported failure occurs after the first three network dispatches have been consumed. g_nd.pos counts the network's dispatches taken; the next one's key is
    // k_ndve_m[m].first past that (1 for vid_seq5), its weights g_ndve_w[m][pos].
    int offsets_ok = 1;
    for (int m = 0; m < NDVE_NM; m++) offsets_ok &= ndve_offsets(m);
    CHECK(offsets_ok, "all models' weight offsets are valid");
    g_nd.state = 2;
    g_nd.model = 0;
    g_nd.pos = 3;
    g_nd.w0 = 0x100000;
    program->sh[5] = shader(function, k_ndve_keys[4]);
    S.ssbo[5][2] = (p_bind_buf){.addr=g_nd.w0 + g_ndve_w[0][3], .size=1};
    S.ssbo[5][3] = (p_bind_buf){.addr=g_nd.w0 + g_ndve_b[0][3], .size=1};
    compile_attempts = 0;
    compile_error = @"Compilation failed: XPC_ERROR_CONNECTION_INTERRUPTED";
    original = method_setImplementation(method, (IMP)fail_compute_pipeline);
    dispatch(&one);
    method_setImplementation(method, original);
    CHECK(compile_attempts == 0 && g_nd.pos == 4, "NDVE consumes the layer without asking Metal for its fallback pipeline");

    program->sh[5] = shader(function, k_ndve_keys[5]);
    S.ssbo[5][2].addr = g_nd.w0 + g_ndve_w[0][4];
    S.ssbo[5][3].addr = g_nd.w0 + g_ndve_b[0][4];
    dispatch(&one);
    CHECK(g_nd.pos == 5 && !g_nd.off, "the following layer continues the network in order");

    // The second model, rouleau_resource-legacy (first is 0): its fourth and fifth dispatches the same way
    g_nd.model = 1;
    g_nd.pos = 3;
    program->sh[5] = shader(function, k_rl_keys[3]);
    S.ssbo[5][2].addr = g_nd.w0 + g_ndve_w[1][3];
    S.ssbo[5][3].addr = g_nd.w0 + g_ndve_b[1][3];
    compile_attempts = 0;
    original = method_setImplementation(method, (IMP)fail_compute_pipeline);
    dispatch(&one);
    method_setImplementation(method, original);
    CHECK(compile_attempts == 0 && g_nd.pos == 4 && !g_nd.off, "the second model's layer is consumed the same way");

    program->sh[5] = shader(function, k_rl_keys[4]);
    S.ssbo[5][2].addr = g_nd.w0 + g_ndve_w[1][4];
    S.ssbo[5][3].addr = g_nd.w0 + g_ndve_b[1][4];
    dispatch(&one);
    CHECK(g_nd.pos == 5 && !g_nd.off, "the second model's following layer continues in order");

    // The third model, RouleauForCinematics-vid_seq_2 (first is 0): its fourth and fifth dispatches the same way
    g_nd.model = 2;
    g_nd.pos = 3;
    program->sh[5] = shader(function, k_mp4_keys[3]);
    S.ssbo[5][2].addr = g_nd.w0 + g_ndve_w[2][3];
    S.ssbo[5][3].addr = g_nd.w0 + g_ndve_b[2][3];
    compile_attempts = 0;
    original = method_setImplementation(method, (IMP)fail_compute_pipeline);
    dispatch(&one);
    method_setImplementation(method, original);
    CHECK(compile_attempts == 0 && g_nd.pos == 4 && !g_nd.off, "the third model's layer is consumed the same way");

    program->sh[5] = shader(function, k_mp4_keys[4]);
    S.ssbo[5][2].addr = g_nd.w0 + g_ndve_w[2][4];
    S.ssbo[5][3].addr = g_nd.w0 + g_ndve_b[2][4];
    dispatch(&one);
    CHECK(g_nd.pos == 5 && !g_nd.off, "the third model's following layer continues in order");

    // A deviation right after the first dispatch was skipped (g_nd.pos == 1) must permanently disable the engine
    g_nd.model = 1;
    g_nd.pos = 1;
    g_nd.off = 0;
    program->sh[5] = shader(function, k_rl_keys[2]);   // out of order: expected k_rl_keys[1]
    dispatch(&one);
    CHECK(g_nd.off == 1 && g_nd.pos == 0, "deviation after 1 skipped dispatch turns NDVE off");
    g_nd.off = 0;

    // A cross-model dispatch mid-sequence must also fail closed
    g_nd.model = 0;
    g_nd.pos = 1;
    program->sh[5] = shader(function, k_rl_keys[1]);
    dispatch(&one);
    CHECK(g_nd.off == 1 && g_nd.pos == 0, "cross-model dispatch mid-sequence turns NDVE off");
    g_nd.off = 0;

    // A weight address below the first layer's offset fails cleanly before skipping anything (g_nd.off stays 0)
    g_nd.pos = 0;
    program->sh[5] = shader(function, k_rl_keys[0]);
    S.ssbo[5][2] = (p_bind_buf){.addr=0x100, .size=1};
    S.ssbo[5][3] = (p_bind_buf){.addr=0x100, .size=1};
    dispatch(&one);
    CHECK(!g_nd.off && g_nd.pos == 0, "layer-1 failure leaves NDVE enabled for later frames");
    fence = mtl_sub_commit();
    CHECK(mtl_wait(fence, 5000000000ull), "NDVE test submission completes");
    mtl_drain();
    mtl_pool_del(mem);
    mtl_drain();
    free(mem);
    printf("t_dispatch_pipeline: %d checks, %d failed\n", checks, failed);
    return failed != 0;
} }
