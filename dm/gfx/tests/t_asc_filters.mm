// Tiny offscreen GPU regression harness. Build: clang++ -std=c++17 -O1 -fobjc-arc -framework Foundation -framework Metal dm/gfx/tests/t_asc_filters.mm -o check
// Run from the source checkout with dm/gfx/msl/{copy,present}.metal as arguments.
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <array>
#include <algorithm>
#include <cstdio>
#include <vector>
#include <cmath>
#include <cstring>
using namespace std;
using Pixel=array<float,4>;
using Row=vector<Pixel>;
static id<MTLDevice> gpu;
static id<MTLCommandQueue> queue;
static const int W=100,H=64, X=7,Y=5,TW=116,TH=76;
static int failures=0, draws=0;
static void check(bool ok,const char *s) { if (!ok) { printf("FAIL: %s\n",s); failures++; } }
static id<MTLLibrary> load(const char *path) {
    NSError *err = nil;
    NSString *src = [NSString stringWithContentsOfFile:@(path) encoding:NSUTF8StringEncoding error:&err];
    if(!src) {fprintf(stderr,"load %s: %s\n", path,err.description.UTF8String);exit(2);}
    MTLCompileOptions *opt = [MTLCompileOptions new];
    opt.languageVersion=MTLLanguageVersion4_0;
    id<MTLLibrary> lib=[gpu newLibraryWithSource:src options:opt error:&err];
    if (!lib) {fprintf(stderr,"metal %s: %s\n",path,err.description.UTF8String);exit(2);}
    return lib;
}
static id<MTLRenderPipelineState> pipeline(id<MTLLibrary> lib, const char *name){
    MTLRenderPipelineDescriptor *d = [MTLRenderPipelineDescriptor new];
    d.vertexFunction=[lib newFunctionWithName:@"vs"];d.fragmentFunction=[lib newFunctionWithName:@(name)];
    if (!d.fragmentFunction) {fprintf(stderr,"missing %s\n",name); exit(2);}
    d.colorAttachments[0].pixelFormat=MTLPixelFormatRGBA32Float;
    NSError *err=nil; auto ps=[gpu newRenderPipelineStateWithDescriptor:d error:&err];
    if (!ps) {fprintf(stderr,"pipeline %s: %s\n",name,err.description.UTF8String);exit(2);}
    return ps;
}
static id<MTLTexture> tex(int w,int h,bool input) {
    MTLTextureDescriptor *d=[MTLTextureDescriptor texture2DDescriptorWithPixelFormat:input ? MTLPixelFormatRGBA16Float : MTLPixelFormatRGBA32Float width:w height:h mipmapped:NO];
    d.storageMode=MTLStorageModeShared;
    d.usage=input?MTLTextureUsageShaderRead:MTLTextureUsageRenderTarget;
    return [gpu newTextureWithDescriptor:d];
}
static bool edge(int p,float x,float y) {
    return p==1?x>=W/2:p==2?y>=H/2:p==3?y>=.5f*x+7.f:y>=.37f*x+9.4f;
}
static Pixel sample(int p,int x,int y,bool copy) {
    float a=(x+2*y)%8*.125f;
    if (!p) return copy?Pixel{{-.5f,.25f,1.5f,a}}:Pixel{{.34f,.36f,.39f,a}};
    float f=edge(p,x+.5f,y+.5f) ? .75f : .25f;
    if(p==5)f=((x^y)&1) ? .54f : .47f;
    if(p==6)f=.48f+0.04f*sinf(x*.45f)+0.03f*cosf(y*.6f);
    if(copy && p==7)return Pixel{{-.5f*f, 1.5f*f, 2.f*f, a}};
    return Pixel{{f,f,f,a}};
}
static Row draw(id<MTLRenderPipelineState> ps, int p, bool copy, int w,int h,float amount,int poison){
    @autoreleasepool {
        int tw=poison?TW:W, th=poison?TH:H, ox=poison?X:0, oy=poison?Y:0;
        vector<_Float16> data(tw*th*4);
        for(int y=0;y<th;y++)for(int x=0;x<tw;x++){
            Pixel px;
            if(x>=ox && y>=oy && x<ox+W && y<oy+H)px=sample(p,x-ox,y-oy,copy);
            else px=poison==1 ? Pixel{{1.f,0.f,1.f,.125f}}:Pixel{{0.f,1.f,0.f,.875f}};
            for(int i=0;i<4;i++)data[(y*tw+x)*4+i]=px[i];
        }
        auto t=tex(tw,th,true);auto out=tex(w,h,false);
        [t replaceRegion:MTLRegionMake2D(0,0,tw,th) mipmapLevel:0 withBytes:data.data() bytesPerRow:tw*8];
        auto sd=[MTLSamplerDescriptor new];
        sd.minFilter=sd.magFilter=copy?MTLSamplerMinMagFilterNearest:MTLSamplerMinMagFilterLinear;
        sd.sAddressMode=sd.tAddressMode=MTLSamplerAddressModeClampToEdge;
        auto sm=[gpu newSamplerStateWithDescriptor:sd];
        float ip[]={float(ox),float(oy),float(W)/w,float(H)/h,0,0,float(tw),float(th),ox+.5f,oy+.5f,ox+W-.5f,oy+H-.5f};
        float pp[]={float(ox)/tw,float(oy)/th,float(W)/tw,float(H)/th,(ox+.5f)/tw,(oy+.5f)/th,(ox+W-.5f)/tw,(oy+H-.5f)/th,1000,13,3.70f,1.f/12.f,203,0,0,amount};
        auto cb=[queue commandBuffer];auto rp=[MTLRenderPassDescriptor renderPassDescriptor];
        rp.colorAttachments[0].texture=out;
        rp.colorAttachments[0].loadAction=MTLLoadActionDontCare;rp.colorAttachments[0].storeAction=MTLStoreActionStore;
        auto enc=[cb renderCommandEncoderWithDescriptor:rp];
        [enc setRenderPipelineState:ps]; [enc setFragmentTexture:t atIndex:0];
        [enc setFragmentSamplerState:sm atIndex:0];
        [enc setFragmentBytes:copy?ip:pp length:copy?sizeof(ip):sizeof(pp) atIndex:0];
        [enc drawPrimitives:MTLPrimitiveTypeTriangle vertexStart:0 vertexCount:3];[enc endEncoding];
        [cb commit];[cb waitUntilCompleted];
        if (cb.status!=MTLCommandBufferStatusCompleted){fprintf(stderr,"draw error %s\n",cb.error.description.UTF8String);exit(3);}
        Row outpx(w*h);[out getBytes:outpx.data() bytesPerRow:w*sizeof(Pixel) fromRegion:MTLRegionMake2D(0,0,w,h) mipmapLevel:0];
        for(auto px:outpx) for(float v:px) if(!isfinite(v)){fprintf(stderr,"nonfinite (pattern %d)\n",p);exit(4);}
        ++draws;return outpx;
    }
}
static float delta(const Row&a,const Row&b,int start=0,int last=4) {
    float d=0; for(size_t i=0;i<a.size();++i)for(int ch=start;ch<last;ch++) d=max(d,fabs(a[i][ch]-b[i][ch]));return d;
}
static float rmse(const Row&a,int p) {
    double e=0;int n=0;
    for(int y=1;y<H-1;y++)for(int x=1;x<W-1;x++){
        if(!edge(p,x+2,y+2) && !edge(p,x-1,y+2))continue;
        if(edge(p,x+2,y-1) && edge(p,x-1,y-1))continue;
        int hit=0;for(int i=0;i<16;i++)for(int j=0;j<16;j++)hit+=edge(p,x+(i+.5f)/16,y+(j+.5f)/16);
        float linear=(.0625f+.5f*hit/256);float diff=a[y*W+x][0]-linear;
        e+=diff*diff;n++;
    }
    return sqrt(e/max(1,n));
}
static float grad(const Row &a,int w,int h) {
    double s=0;
    for(int y=1;y<h;y++)for(int x=1;x<w;x++){float a0=a[y*w+x][0],a1=a[y*w+x-1][0],a2=a[(y-1)*w+x][0];s+=(a0-a1)*(a0-a1)+(a0-a2)*(a0-a2);}
    return sqrt(s/((h-1)*(w-1)));
}
int main(int argc,char **argv){@autoreleasepool{
    if(argc<3)return 2;
    gpu=MTLCreateSystemDefaultDevice();if(!gpu)return 3;
    printf("%s, RGBA16f→RGBA32f, active area %dx%d, offset (%d,%d)\n",gpu.name.UTF8String,W,H,X,Y);
    queue=[gpu newCommandQueue];
    auto copy=load(argv[1]), present=load(argv[2]);
    auto plain=pipeline(copy,"fsq"),aa=pipeline(copy,argc>3?"fsq":"fsq_asc");
    for(int p=0;p<=7;p++){
        Row a=draw(plain,p,true,W,H,0,1),b=draw(aa,p,true,W,H,0,1),c=draw(aa,p,true,W,H,0,2);
        float d=delta(a,b),leak=delta(b,c),alpha=delta(a,b,3,4);int changed=0;
        for(int i=0;i<W*H;i++)if(fabs(a[i][0]-b[i][0])>1e-5)changed++;
        printf("copy pattern=%d max_delta=%.6g changed=%d alpha=%.6g crop=%.6g",p,d,changed,alpha,leak);
        if(p==3 || p==4)printf(" diagonal_RMSE=%.6g→%.6g",rmse(a,p),rmse(b,p));
        puts("");check(alpha==0,"copy alpha");check(leak<1e-6,"copy crop");
        if(!p)check(b[0][0]==-.25f && b[0][1]==.0625f && b[0][2]==2.25f && d<1e-6,"flat signed HDR square");
        if(p==1 || p==2)check(d<1e-5,"axis-aligned edge");
        if((p==3 || p==4) && argc==3)check(changed>0 && rmse(b,p)<rmse(a,p),"diagonal smoothing");
        if(p==7)for(auto v:b)if(v[0]>=0 || v[1]<=0 || v[2]<=0){check(false,"HDR sign");break;}
    }
    for(auto name:{"fs","fs_pq_linear"}){
        auto ps=pipeline(present,name);
        for(int w:{118,100,60}){
            int h=round(double(w)*H/W);
            float D=0,L=0,Z=0,E=0,A=0;float gr1=0,gr2=0;
            for(int p:{0,1,2,3,4,5,6}){
                Row a=draw(ps,p,false,w,h,0,1),b=draw(ps,p,false,w,h,.3f,1),c=draw(ps,p,false,w,h,.3f,2);
                D=max(D,delta(a,b));L=max(L,delta(b,c));
                if(!p)Z=delta(a,b);
                if(p==6){gr1=grad(a,w,h);gr2=grad(b,w,h);}
                if(p==1||p==2){float lo=a.front()[0],hi=a.back()[0];for(auto v:b)E=max(E,max(lo-v[0],v[0]-hi));}
                for(auto v:b)A=max(A,fabs(v[3]-1.f));
            }
            printf("%s %dx%d max_delta=%.7g flat=%.7g crop=%.7g overshoot=%.7g alpha_err=%.7g texture_gradient=%.6g→%.6g (%.2f%%)\n",name,w,h,D,Z,L,E,A,gr1,gr2,(gr2/gr1-1)*100);
            check(A==0,"present alpha");check(Z<1e-5,"flat field unchanged"); check(L<1e-5,"present crop");check(E<.0001,"step edge bounded");
            if(w<=W)check(D<1e-5,"1:1 and minification unmodified");
            if(w>W && argc==3)check(D>0,"fractional output filter active");
        }
    }
    printf("%d draws, %d failure(s)\n",draws,failures);return failures?1:0;
}}
