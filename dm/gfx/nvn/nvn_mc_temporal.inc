// MCSM 1.0.0: 720p R32Float scene depth, per-frame camera matrices and the actual
// presented color. The game does not supply a jitter sequence. Only real frames
// enter MetalFX history. Output slots follow the snapshot ring's GPU fences.
static struct {
    id<MTLTexture> out, motion, z, source;
    uint64_t serial;
    id<MTLBuffer> camera, stats;
    int sampled;
    id<MTL4ArgumentTable> args;
    id<MTLTexture> clean, overlay, mask, shown, mid;
    int ready, valid, separated;
} mc_slots[SNAP_MAX];
static id<MTLTexture> mc_dummy;
static uint64_t mc_count, mc_hits, mc_samples, mc_moving;
static id<MTL4FXTemporalScaler> mc_sc;
static id<MTLComputePipelineState> mc_motion_ps, mc_layers_ps, mc_restore_ps;
static uint64_t mc_seq, mc_last_depth, mc_last_frame;
static int mc_failed, mc_active, mc_reset, mc_fi_failed;
static id<MTL4FXFrameInterpolator> mc_fi;

// Depth and motion stay on the render grid. Both colors and the interpolated
// picture use the temporal scaler's output grid. Never mix fallback frames in.
static id<MTL4FXFrameInterpolator> mc_interpolator(int k, int pk) {
    if (!mc_slots[k].valid || mc_reset || !mc_slots[pk].valid || mc_fi_failed) return nil;
    id<MTLTexture> col = mc_temporal() ? mc_slots[k].out : mc_slots[k].clean;
    if (!mc_fi) {
        MTLFXFrameInterpolatorDescriptor *d = [MTLFXFrameInterpolatorDescriptor new];
        d.inputWidth = mc_slots[k].motion.width; d.inputHeight = mc_slots[k].motion.height;
        d.outputWidth = col.width; d.outputHeight = col.height;
        d.colorTextureFormat = d.outputTextureFormat = col.pixelFormat;
        d.depthTextureFormat = mc_slots[k].z.pixelFormat; d.motionTextureFormat = mc_slots[k].motion.pixelFormat;
        mc_fi = [d newFrameInterpolatorWithDevice:g_dev compiler:g_fi_comp];
        if (!mc_fi || (mc_fi.colorTextureUsage & ~col.usage) ||
            (mc_fi.motionTextureUsage & ~mc_slots[k].motion.usage) || (mc_fi.depthTextureUsage & ~mc_slots[k].z.usage)) {
            mc_fi_failed = 1; mc_fi = nil;
            MLOG("[RED] MCSM: Apple interpolation unavailable, keeping real frames");
            return nil;
        }
        MLOG("MCSM: MTL4FXFrameInterpolator camera reprojection, colors/output %lux%lu, depth/motion %lux%lu",
             (unsigned long)d.outputWidth, (unsigned long)d.outputHeight, (unsigned long)d.inputWidth, (unsigned long)d.inputHeight);
    }
    if (!mc_slots[k].mid) {
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:col.pixelFormat
            width:col.width height:col.height mipmapped:NO];
        d.storageMode = MTLStorageModePrivate;
        d.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
        mc_slots[k].mid = [g_dev newTextureWithDescriptor:d];
        if (!mc_slots[k].mid) return nil;
        snap_res_add(mc_slots[k].mid);
    }
    if (!g_snap[k].gen) {
        MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:col.pixelFormat width:col.width height:col.height mipmapped:NO];
        d.storageMode = MTLStorageModePrivate;
        d.usage = mc_fi.outputTextureUsage | MTLTextureUsageShaderRead;
        id<MTLTexture> gen = [g_dev newTextureWithDescriptor:d];
        if (!gen) { MLOG("[RED] MCSM: no Apple interpolation output"); mc_fi_failed = 1; return nil; }
        snap_res_add(gen);
        g_snap[k].gen_serial = (1ull << 61) | (1ull << 41) | (1ull << 40) | (k + 1);
        serial_put(g_snap[k].gen_serial, gen); g_snap[k].gen = gen;
    }
    return mc_fi;
}
static int mc_has_depth(id<MTLTexture> c) {
    if (!mc_camera_valid || !mc_depth || mc_depth_frame != atomic_load(&g_cur_frame) ||
        c.pixelFormat != MTLPixelFormatRGBA8Unorm || c.width != 1280 || c.height != 720 ||
        mc_depth.width != c.width || mc_depth.height != c.height ||
        mc_depth.pixelFormat != MTLPixelFormatR32Float || !(mc_depth.usage & MTLTextureUsageShaderRead)) return 0;
    for (int i=0; i<=34; ++i) for (int j=0; j<4; ++j) if (!isfinite(mc_camera[i][j])) return 0;
    if (mc_camera[5][2] <= 0 || mc_camera[5][3] <= mc_camera[5][2] ||
        mc_camera[10][0] <= 0 || mc_camera[11][1] <= 0 || fabsf(mc_camera[13][2]+1)>0.001f ||
        mc_camera[34][1]>=0 || fabsf(mc_camera[34][0]+mc_camera[34][1]-1)>0.001f) return 0;
    if (!mc_temporal()) return 1;
    CAMetalLayer *layer = (__bridge CAMetalLayer *)front_metal_layer();
    return layer.drawableSize.width > c.width && layer.drawableSize.height > c.height;
}
static int mc_prepare(int k, id<MTLTexture> c) {
    if (mc_failed) return 0;
    if (!mc_motion_ps) {
        mc_failed = 1;
        MTLTextureDescriptor *dummy=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRG16Float width:1 height:1 mipmapped:NO];
        dummy.usage=MTLTextureUsageShaderRead;
        mc_dummy=[g_dev newTextureWithDescriptor:dummy];
        if (!mc_dummy) return 0;
        snap_res_add(mc_dummy);
        if (![MTLFXTemporalScalerDescriptor supportsMetal4FX:g_dev]) return 0;
        NSError *err = nil;
        if (!g_fi_comp) g_fi_comp = [g_dev newCompilerWithDescriptor:[MTL4CompilerDescriptor new] error:&err];
        id<MTLFunction> f = [host_lib("mc_camera", &err) newFunctionWithName:@"mc_reproject"];
        if (!f || !g_fi_comp) return 0;
        mc_motion_ps = [g_dev newComputePipelineStateWithFunction:f error:&err];
        if (!mc_motion_ps) return 0;
        id<MTLLibrary> lib=host_lib("mc_camera",&err);
        id<MTLFunction> layers=[lib newFunctionWithName:@"mc_layers"], restore=[lib newFunctionWithName:@"mc_restore"];
        if (!layers || !restore) return 0;
        mc_layers_ps=[g_dev newComputePipelineStateWithFunction:layers error:&err];
        mc_restore_ps=[g_dev newComputePipelineStateWithFunction:restore error:&err];
        if (!mc_layers_ps || !mc_restore_ps) return 0;
        if (mc_temporal()) {
        MTLFXTemporalScalerDescriptor *d = [MTLFXTemporalScalerDescriptor new];
        d.inputWidth = c.width; d.inputHeight = c.height;
        d.outputWidth = c.width * 2; d.outputHeight = c.height * 2;
        d.colorTextureFormat = d.outputTextureFormat = c.pixelFormat;
        d.depthTextureFormat = MTLPixelFormatR32Float; d.motionTextureFormat = MTLPixelFormatRG16Float;
        d.requiresSynchronousInitialization = YES;
        d.reactiveMaskTextureEnabled=YES;
        d.reactiveMaskTextureFormat=MTLPixelFormatR8Unorm;
        mc_sc = [d newTemporalScalerWithDevice:g_dev compiler:g_fi_comp];
        if (!mc_sc || (mc_sc.colorTextureUsage & ~c.usage)) return 0;
        }
        mc_failed = 0;
    }
    if (!mc_slots[k].motion) {
        id<MTLTexture> t[3] = {nil,nil,nil};
        MTLPixelFormat fmt[] = {mc_sc.outputTextureFormat, MTLPixelFormatRG16Float, MTLPixelFormatR32Float};
        MTLTextureUsage usage[] = {mc_sc.outputTextureUsage, mc_sc.motionTextureUsage, mc_sc.depthTextureUsage};
        for (int i = !mc_temporal(); i < 3; ++i) {
            MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:fmt[i]
                width:i ? c.width : mc_sc.outputWidth height:i ? c.height : mc_sc.outputHeight mipmapped:NO];
            d.storageMode = MTLStorageModePrivate;
            d.usage = usage[i] | MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
            t[i] = [g_dev newTextureWithDescriptor:d];
            if (!t[i]) { mc_failed = 1; return 0; }
        }
        MTL4ArgumentTableDescriptor *ad = [MTL4ArgumentTableDescriptor new];
        ad.maxTextureBindCount = 7; ad.maxBufferBindCount = 2;
        NSError *error = nil;
        mc_slots[k].args = [g_dev newArgumentTableWithDescriptor:ad error:&error];
        mc_slots[k].camera = [g_dev newBufferWithLength:sizeof mc_camera + 16 options:MTLResourceStorageModeShared];
        mc_slots[k].stats = [g_dev newBufferWithLength:16 options:MTLResourceStorageModeShared];
        if (!mc_slots[k].args || !mc_slots[k].camera || !mc_slots[k].stats) { mc_failed=1; return 0; }
        id<MTLTexture> surfaces[4];
        for (int j=0;j<4;j++) {
            int scale=j>=3 && mc_temporal()?2:1;
            MTLTextureDescriptor *td=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:j==2?MTLPixelFormatR8Unorm:c.pixelFormat
                width:c.width*scale height:c.height*scale mipmapped:NO];
            td.storageMode=MTLStorageModePrivate;
            td.usage=MTLTextureUsageShaderRead|MTLTextureUsageShaderWrite;
            if (j==0) td.usage|=MTLTextureUsageRenderTarget|mc_sc.colorTextureUsage;
            if (j==2) { if (@available(macOS 27.0,iOS 27.0,*)) td.usage|=mc_sc.reactiveMaskTextureUsage; }
            surfaces[j]=[g_dev newTextureWithDescriptor:td];
            if (!surfaces[j]) { mc_failed=1; return 0; }
        }
        for(int j=0;j<4;j++) snap_res_add(surfaces[j]);
        mc_slots[k].clean=surfaces[0]; mc_slots[k].overlay=surfaces[1]; mc_slots[k].mask=surfaces[2];
        mc_slots[k].shown=surfaces[3];
        snap_res_add(mc_slots[k].camera); snap_res_add(mc_slots[k].stats);
        mc_slots[k].out = t[0]; mc_slots[k].motion = t[1]; mc_slots[k].z = t[2];
        for (int i = !mc_temporal(); i < 3; ++i) snap_res_add(t[i]);
        mc_slots[k].serial = (1ull << 61) + (1ull << 41) + k + 1;
        if (t[0]) serial_put(mc_slots[k].serial, t[0]);
    }
    return 1;
}

static float mc_last_vp[4][4];
static BOOL mc_same_vp(const float lhs[4][4], const float rhs[4][4]) {
    for (int row = 0; row < 4; row++)
        for (int column = 0; column < 4; column++)
            if (lhs[row][column] != rhs[row][column]) return NO;
    return YES;
}

static float mc_prev_camera[48][4];
static int mc_cut(const float now[48][4],const float old[48][4]) {
    float dot=0, dist=0;
    for (int i=0;i<3;i++) {
        dot+=now[16][i]*old[16][i];
        float d=now[18+i][3]-old[18+i][3]; dist+=d*d;
    }
    float zoom=now[11][1]/old[11][1];
    return dot<0.8660254f || dist>4.f || zoom>1.25f || zoom<0.8f;
}
static void mc_encode(id<MTL4CommandBuffer> cb, int k, int pk, id<MTLTexture> col) {
    if (!mc_prepare(k,col)) {
        static int warned; if (!warned++) MLOG("[RED] MCSM: MetalFX Temporal unavailable, using spatial scaling");
        return;
    }
    mc_slots[k].source = mc_depth;
    id<MTL4ComputeCommandEncoder> en = [cb computeCommandEncoder];
    [en barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
    [en setComputePipelineState:mc_motion_ps];
    // A repeated picture can retain the camera from before a loading pause.
    // In that case the previous presented camera is identical to the current one.
    if (mc_active && mc_same_vp(mc_last_vp, mc_camera))
        memcpy(mc_camera+26,mc_last_vp,sizeof mc_last_vp);
    memcpy(mc_slots[k].camera.contents,mc_camera,sizeof mc_camera);
    id<MTL4ArgumentTable> args = mc_slots[k].args;
    [args setAddress:mc_slots[k].camera.gpuAddress atIndex:0];
    id<MTLTexture> tex[] = {mc_depth, mc_slots[k].motion, mc_slots[k].z};
    for (int i = 0; i < 3; i++) [args setTexture:tex[i].gpuResourceID atIndex:i];
    // snap_take already checked completion of this slot's last GPU command buffer.
    uint32_t *stats = mc_slots[k].stats.contents;
    if (mc_slots[k].sampled) { mc_samples+=stats[0]; mc_moving+=stats[1]; }
    if (mc_count && !(mc_count%120)) MLOG("MCSM: previous slot HUD pixels %u/14400 reactive %u/14400",stats[2],stats[3]);
    memset(stats,0,16);
    int native = mc_velocity && mc_vframe==mc_depth_frame;
    mc_slots[k].sampled=native;
    [args setAddress:mc_slots[k].stats.gpuAddress atIndex:1];
    [args setTexture:(native ? mc_velocity : mc_dummy).gpuResourceID atIndex:3];
    mc_count++; mc_hits+=native;
    if (mc_count==1 || !(mc_count%120) || (native && mc_hits==1))
        MLOG("MCSM: native velocity %llu/%llu scene frames, %llu valid samples, %llu moving, frame %llu",
            (unsigned long long)mc_hits,(unsigned long long)mc_count,(unsigned long long)mc_samples,
            (unsigned long long)mc_moving,(unsigned long long)mc_depth_frame);
    [en setArgumentTable:args];
    [en dispatchThreads:MTLSizeMake(col.width,col.height,1) threadsPerThreadgroup:MTLSizeMake(16,8,1)];
    int separate=mc_scene && mc_scene_frame==mc_depth_frame && mc_final_frame==mc_depth_frame &&
        isfinite(mc_tone[1]) && isfinite(mc_tone[2]) && mc_tone[3]>0 && mc_tone[3]<8;
    int cut=mc_active && mc_cut(mc_camera,mc_prev_camera);
    BOOL reset = !mc_active || mc_seq + 1 != g_snap[k].seq || mc_last_depth != mc_depth_serial ||
        mc_last_frame + 1 != mc_depth_frame || cut || !mc_slots[pk].valid || mc_slots[pk].separated!=separate;
    if (cut) MLOG("MCSM: camera cut at frame %llu, reset both histories",(unsigned long long)mc_depth_frame);
    if (!reset && !mc_same_vp(mc_last_vp, mc_camera + 26)) reset=YES;
    memcpy(mc_last_vp,mc_camera,sizeof mc_last_vp);
    memcpy(mc_prev_camera,mc_camera,sizeof mc_prev_camera);
    mc_reset=reset;
    mc_slots[k].separated=separate;
    float params[4]={reset, separate?mc_tone[1]:1, separate?mc_tone[2]:0, separate?mc_tone[3]:1};
    memcpy((char *)mc_slots[k].camera.contents+sizeof mc_camera,params,sizeof params);
    [en barrierAfterEncoderStages:MTLStageDispatch beforeEncoderStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
    [en setComputePipelineState:mc_layers_ps];
    id<MTLTexture> inputs[]={separate?mc_scene:col,col,mc_slots[k].motion,reset?col:mc_slots[pk].clean,
        mc_slots[k].clean,mc_slots[k].mask,mc_slots[k].overlay};
    for(int i=0;i<7;i++) [args setTexture:inputs[i].gpuResourceID atIndex:i];
    [en setArgumentTable:args];
    [en dispatchThreads:MTLSizeMake(col.width,col.height,1) threadsPerThreadgroup:MTLSizeMake(16,8,1)];
    [en barrierAfterStages:MTLStageDispatch beforeQueueStages:MTLStageAll visibilityOptions:MTL4VisibilityOptionDevice];
    [en endEncoding];
    if (mc_count==1 || !(mc_count%120)) MLOG("MCSM: HUD separation=%d reactive mask=%d frame=%llu",separate,mc_temporal(),(unsigned long long)mc_depth_frame);
    if (mc_temporal()) {
    mc_sc.colorTexture = mc_slots[k].clean; mc_sc.reactiveMaskTexture=mc_slots[k].mask; mc_sc.depthTexture = mc_slots[k].z;
    mc_sc.motionTexture = mc_slots[k].motion; mc_sc.outputTexture = mc_slots[k].out;
    mc_sc.inputContentWidth = col.width; mc_sc.inputContentHeight = col.height;
    mc_sc.motionVectorScaleX = mc_sc.motionVectorScaleY = 1;
    mc_sc.jitterOffsetX = mc_sc.jitterOffsetY = 0;
    mc_sc.preExposure = 1; mc_sc.depthReversed = NO; mc_sc.reset = reset;

    [mc_sc encodeToCommandBuffer:cb];
    mc_slots[k].ready = 1;
    }
    mc_slots[k].valid = 1; mc_active = 1;
    mc_seq = g_snap[k].seq; mc_last_depth = mc_depth_serial; mc_last_frame = mc_depth_frame;
    if (reset || !(mc_seq % 600)) MLOG("MCSM: camera reprojection, temporal=%d, scene depth %llu frame %llu, reset %d", mc_temporal(),
        (unsigned long long)mc_depth_serial, (unsigned long long)mc_depth_frame, (int)reset);
}

static void mc_render(id<MTL4CommandBuffer> cb,int k,int pk,double period,int synth) {
    mc_slots[k].valid=0;
    if (!mc_has_depth(g_snap[k].tex)) {
        if (mc_active) MLOG("MCSM: missing camera/depth, real frames only");
        mc_active=0; g_fg_warm=0; return;
    }
    mc_encode(cb,k,pk,g_snap[k].tex);
    if (!synth || !g_fg_apple || !mc_slots[k].valid) { g_fg_warm=0; return; }
    id<MTL4FXFrameInterpolator> fi=mc_interpolator(k,pk);
    if (!fi) { g_fg_warm=0; return; }
    if (g_fi_seq+1!=g_snap[k].seq || period!=g_fi_period) g_fg_warm=0;
    g_fi_seq=g_snap[k].seq; g_fi_period=period;
    if (!g_fg_heap) fg_ensure_heap();
    id<MTL4ComputeCommandEncoder> ce=[cb computeCommandEncoder];
    [ce barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageBlit visibilityOptions:MTL4VisibilityOptionDevice];
    if (g_fg_heap) {
        [ce copyFromBuffer:g_fg_tsbuf sourceOffset:0 toBuffer:g_fg_tsbuf destinationOffset:4 size:4];
        [ce writeTimestampWithGranularity:MTL4TimestampGranularityPrecise intoHeap:g_fg_heap atIndex:2*k];
    }
    [ce barrierAfterStages:MTLStageBlit beforeQueueStages:MTLStageAll visibilityOptions:MTL4VisibilityOptionDevice];
    [ce endEncoding];
    g_fi_pin[k]=fi;
    fi.colorTexture=mc_temporal() ? mc_slots[k].out : mc_slots[k].clean;
    fi.prevColorTexture=mc_temporal() ? mc_slots[pk].out : mc_slots[pk].clean;
    fi.outputTexture=g_snap[k].gen;
    fi.depthTexture=mc_slots[k].z; fi.motionTexture=mc_slots[k].motion;
    fi.motionVectorScaleX=(float)fi.outputWidth/fi.inputWidth;
    fi.motionVectorScaleY=(float)fi.outputHeight/fi.inputHeight;
    fi.nearPlane=mc_camera[5][2]; fi.farPlane=mc_camera[5][3];
    fi.fieldOfView=2.f*atanf(1.f/mc_camera[11][1])*57.2957795f; fi.aspectRatio=(float)fi.outputWidth/fi.outputHeight;
    fi.deltaTime=period; fi.depthReversed=NO; fi.jitterOffsetX=0; fi.jitterOffsetY=0;
    fi.shouldResetHistory=!g_fg_warm;
    [fi encodeToCommandBuffer:cb];
    if (g_fg_heap) {
        ce=[cb computeCommandEncoder];
        [ce barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageBlit visibilityOptions:MTL4VisibilityOptionDevice];
        [ce copyFromBuffer:g_fg_tsbuf sourceOffset:4 toBuffer:g_fg_tsbuf destinationOffset:0 size:4];
        [ce writeTimestampWithGranularity:MTL4TimestampGranularityPrecise intoHeap:g_fg_heap atIndex:2*k+1];
        [ce endEncoding];
    }
    if (++g_fg_warm>=3) { g_snap[k].gen_ok=1; ++g_fg_made; }
}

static void mc_composite(id<MTL4CommandBuffer> cb,int k) {
    if (!mc_slots[k].separated || !mc_slots[k].valid) return;
    id<MTL4ComputeCommandEncoder> en=[cb computeCommandEncoder];
    [en barrierAfterQueueStages:MTLStageAll beforeStages:MTLStageDispatch visibilityOptions:MTL4VisibilityOptionDevice];
    [en setComputePipelineState:mc_restore_ps];
    id<MTL4ArgumentTable> args=mc_slots[k].args;
    for(int i=0;i<=g_snap[k].gen_ok;i++) {
        if (!i && !mc_temporal()) continue;
        id<MTLTexture> src=i?g_snap[k].gen:mc_slots[k].out;
        id<MTLTexture> dst=i?mc_slots[k].mid:mc_slots[k].shown;
        [args setTexture:src.gpuResourceID atIndex:0];
        [args setTexture:mc_slots[k].overlay.gpuResourceID atIndex:1];
        [args setTexture:dst.gpuResourceID atIndex:2];
        [en setArgumentTable:args];
        [en dispatchThreads:MTLSizeMake(dst.width,dst.height,1) threadsPerThreadgroup:MTLSizeMake(16,8,1)];
    }
    [en barrierAfterStages:MTLStageDispatch beforeQueueStages:MTLStageAll visibilityOptions:MTL4VisibilityOptionDevice];
    [en endEncoding];
}
