// Run the translated test fragment against a 256 x 256 triangle. See test_dmsh_depth_varyings.py.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>

int main(int argc, char **argv) {
    @autoreleasepool {
        if (argc != 2) return 2;
        id<MTLDevice> dev = MTLCreateSystemDefaultDevice();
        NSError *err = nil;
        id<MTLLibrary> lib = [dev newLibraryWithURL:[NSURL fileURLWithPath:@(argv[1])] error:&err];
        if (!lib) { NSLog(@"%@", err); return 2; }
        MTLRenderPipelineDescriptor *p = [MTLRenderPipelineDescriptor new];
        p.vertexFunction = [lib newFunctionWithName:@"vs"];
        p.fragmentFunction = [lib newFunctionWithName:@"main0"];
        p.depthAttachmentPixelFormat = p.stencilAttachmentPixelFormat = MTLPixelFormatDepth32Float_Stencil8;
        id<MTLRenderPipelineState> ps = [dev newRenderPipelineStateWithDescriptor:p error:&err];
        if (!ps) { NSLog(@"%@", err); return 2; }
        MTLDepthStencilDescriptor *ds = [MTLDepthStencilDescriptor new];
        ds.depthWriteEnabled = YES;
        ds.depthCompareFunction = MTLCompareFunctionLessEqual;
        id<MTLDepthStencilState> state = [dev newDepthStencilStateWithDescriptor:ds];
        MTLTextureDescriptor *t = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:p.depthAttachmentPixelFormat width:256 height:256 mipmapped:NO];
        t.storageMode = MTLStorageModePrivate;
        t.usage = MTLTextureUsageRenderTarget;
        MTLRenderPassDescriptor *rp = [MTLRenderPassDescriptor renderPassDescriptor];
        rp.depthAttachment.texture = rp.stencilAttachment.texture = [dev newTextureWithDescriptor:t];
        rp.depthAttachment.loadAction = MTLLoadActionClear;
        rp.depthAttachment.clearDepth = 1;
        rp.depthAttachment.storeAction = MTLStoreActionStore;
        id<MTLCommandQueue> q = [dev newCommandQueue];
        id<MTLBuffer> result = [dev newBufferWithLength:256 * 1024 options:MTLResourceStorageModeShared];
        if (!q || !result || !rp.depthAttachment.texture || !state) return 2;
        for (int k = 0; k < 16; ++k) for (int c = 0; c < 4; ++c) @autoreleasepool {
            int args[] = {k, c};
            id<MTLCommandBuffer> cb = [q commandBuffer];
            id<MTLRenderCommandEncoder> en = [cb renderCommandEncoderWithDescriptor:rp];
            [en setRenderPipelineState:ps];
            [en setDepthStencilState:state];
            [en setFragmentBytes:args length:sizeof args atIndex:0];
            [en drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];
            [en endEncoding];
            id<MTLBlitCommandEncoder> bl = [cb blitCommandEncoder];
            [bl copyFromTexture:rp.depthAttachment.texture sourceSlice:0 sourceLevel:0 sourceOrigin:MTLOriginMake(0,0,0)
                     sourceSize:MTLSizeMake(256,256,1) toBuffer:result destinationOffset:0 destinationBytesPerRow:1024
         destinationBytesPerImage:256*1024 options:MTLBlitOptionDepthFromDepthStencil];
            [bl endEncoding];
            [cb commit];
            [cb waitUntilCompleted];
            if (cb.status != MTLCommandBufferStatusCompleted) { NSLog(@"%@", cb.error); return 2; }
            // At pixel centre x: (x + .5) / 256 + k / 32 + c / 256.
            for (int i = 0; i < 256*256; ++i) {
                float expected = i % 256 >= 128 - 8*k - c ? .5f : 1.f;
                float actual = ((float *)result.contents)[i];
                if (actual != expected) {
                    fprintf(stderr, "location %d component %d pixel %d expected %g got %g\n", k, c, i, expected, actual);
                    return 1;
                }
            }
        }
    }
    return 0;
}
