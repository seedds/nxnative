// Run with the two locally compiled MCSM motion libraries (vs, ps).
#import <Metal/Metal.h>
#include <assert.h>
#include <stdio.h>
int main(int argc,char **argv) { @autoreleasepool {
    assert(argc==3);
    id<MTLDevice> dev=MTLCreateSystemDefaultDevice();
    NSError *err=nil;
    id<MTLFunction> shaders[2];
    for(int i=0;i<2;i++) {
        id<MTLLibrary> lib=[dev newLibraryWithURL:[NSURL fileURLWithPath:@(argv[i+1])] error:&err];
        shaders[i]=[lib newFunctionWithName:i?@"main0":@"mc_skin" constantValues:[MTLFunctionConstantValues new] error:&err];
        if(!shaders[i]) {NSLog(@"%@",err);return 1;}
    }
    MTLRenderPipelineDescriptor *pd=[MTLRenderPipelineDescriptor new];
    pd.vertexFunction=shaders[0]; pd.fragmentFunction=shaders[1];
    MTLVertexDescriptor *vd=[MTLVertexDescriptor vertexDescriptor];
    vd.attributes[0].format=MTLVertexFormatFloat3; vd.attributes[0].bufferIndex=16;
    vd.layouts[16].stride=20; pd.vertexDescriptor=vd;
    MTLRenderPassDescriptor *rp=[MTLRenderPassDescriptor renderPassDescriptor];
    for(int i=0;i<2;i++) {
        MTLPixelFormat fmt=i?MTLPixelFormatRG16Float:MTLPixelFormatRGBA8Unorm;
        pd.colorAttachments[i].pixelFormat=fmt;
        MTLTextureDescriptor *td=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:fmt width:64 height:32 mipmapped:NO];
        td.usage=MTLTextureUsageRenderTarget; td.storageMode=MTLStorageModeShared;
        rp.colorAttachments[i].texture=[dev newTextureWithDescriptor:td];
        rp.colorAttachments[i].loadAction=MTLLoadActionClear; rp.colorAttachments[i].storeAction=MTLStoreActionStore;
    }
    id<MTLRenderPipelineState> ps=[dev newRenderPipelineStateWithDescriptor:pd error:&err];
    if(!ps) { NSLog(@"%@",err);return 2; }
    id<MTLBuffer> obj=[dev newBufferWithLength:65536 options:0],cam=[dev newBufferWithLength:65536 options:0];
    for(int i=0;i<4;i++) {
        float *c=cam.contents; c[5*i]=c[26*4+5*i]=1;
        if(i<3){float *o=obj.contents;o[5*i]=o[12+5*i]=1;}
    }
    uint64_t va[]={obj.gpuAddress,cam.gpuAddress},fa[]={cam.gpuAddress,obj.gpuAddress},zero=0;
    float verts[6][5]={{-1,-1},{0,-1},{-.5,1},{0,-1},{1,-1},{.5,1}};
    struct {uint32_t n,pad[3]; float v[6][3];} history={0};
    for(int i=0;i<6;i++) {
        history.v[i][0]=verts[i][0]+(i<3?8.f/640.f:0);
        history.v[i][1]=verts[i][1]+(i<3?-9.f/360.f:0);
    }
    id<MTLCommandQueue> q=[dev newCommandQueue];
    unsigned char colors[2][64*32*4];
    for(int pass=0;pass<2;pass++) {
        history.n=pass?6:0;
        id<MTLCommandBuffer> cb=[q commandBuffer];
        id<MTLRenderCommandEncoder> e=[cb renderCommandEncoderWithDescriptor:rp];
        [e setRenderPipelineState:ps];
        [e useResource:obj usage:MTLResourceUsageRead stages:MTLRenderStageVertex|MTLRenderStageFragment]; [e useResource:cam usage:MTLResourceUsageRead stages:MTLRenderStageVertex|MTLRenderStageFragment];
        [e setVertexBytes:verts length:sizeof verts atIndex:16];
        [e setVertexBytes:va length:sizeof va atIndex:0];
        [e setVertexBytes:&history length:sizeof history atIndex:12];
        [e setFragmentBytes:fa length:sizeof fa atIndex:0];
        [e setFragmentBytes:&zero length:sizeof zero atIndex:28];
        [e drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:6];
        [e endEncoding]; [cb commit]; [cb waitUntilCompleted];
        if(cb.error) {NSLog(@"%@",cb.error); return 3;}
        __fp16 velocity[32][64][2];
        [rp.colorAttachments[1].texture getBytes:velocity bytesPerRow:256 fromRegion:MTLRegionMake2D(0,0,64,32) mipmapLevel:0];
        [rp.colorAttachments[0].texture getBytes:colors[pass] bytesPerRow:256 fromRegion:MTLRegionMake2D(0,0,64,32) mipmapLevel:0];
        printf("history=%u left %.3f %.3f right %.3f %.3f\n",history.n,velocity[16][16][0],velocity[16][16][1],velocity[16][48][0],velocity[16][48][1]);
        assert(fabs(velocity[16][16][0]-8*pass)<.02 && fabs(velocity[16][16][1]+9*pass)<.02);
        assert(fabs(velocity[16][48][0])<.02 && fabs(velocity[16][48][1])<.02);
    }
    assert(!memcmp(colors[0],colors[1],sizeof colors[0])); puts("original blur output unchanged");
    return 0;
} }
