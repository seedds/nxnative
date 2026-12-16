"""Exercise every native vr_light network with synthetic weights in the guest's layout."""
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

GFX = Path(__file__).resolve().parents[1]
METAL = GFX / 'msl/ndsr_light.metal'

# Route one luma sample through one nonzero term of each layer. Change rows,
# columns and terms at every step so a transpose, swapped term or wrong stride
# changes the result. Use a partial last tile and check every output pixel.
RUN = r"""
#import <Foundation/Foundation.h>
#import <Metal/Metal.h>
#include <math.h>
typedef struct { const char *name; int w, h, layers; } spec;
static const spec cases[] = { CASES };
static int w1(int r, int k) { return 8*(4*(r%8) + k%8/2) + 2*(r/8 + 2*(k/8)) + k%2; }
static int w2(int k, int n) { return 256 + 8*(4*(n%8) + k%8/2) + 4*(n/8) + 2*(k/8) + k%2; }
static void weights(__fp16 *w, int layers) {
    int r = 14, c = 7;
    for (int i = 0; i < layers; i++) {
        int y = i == layers-1 ? 3 : (i*7+9)%16, x = i == layers-1 ? 2 : (i*3+12)%16;
        __fp16 *term = w + 1024*i + 512*(i%2);
        if (i%2) { term[w1(y,r)] = 1; term[w2(c,x)] = 1; }
        else { term[w1(x,c)] = 1; term[w2(r,y)] = 1; }
        r = y; c = x;
    }
}
static id<MTLTexture> image(id<MTLDevice> dev, int w, int h) {
    MTLTextureDescriptor *d = [MTLTextureDescriptor texture2DDescriptorWithPixelFormat:MTLPixelFormatRGBA16Float width:w height:h mipmapped:NO];
    d.usage = MTLTextureUsageShaderRead | MTLTextureUsageShaderWrite;
    d.storageMode = MTLStorageModeShared;
    return [dev newTextureWithDescriptor:d];
}
int main(int argc, char **argv) { @autoreleasepool {
    id<MTLDevice> d = MTLCreateSystemDefaultDevice();
    if (!d) return 77;
    NSError *e = nil;
    id<MTLLibrary> lib = [d newLibraryWithURL:[NSURL fileURLWithPath:@(argv[1])] error:&e];
    id<MTLCommandQueue> q = [d newCommandQueue];
    if (!lib || !q) return 1;
    id<MTLTexture> in = image(d, 48, 48);
    __fp16 pixels[128*128*4];
    for (int i = 0; i < 48*48*4; i++) pixels[i] = 0.5;
    [in replaceRegion:MTLRegionMake2D(0,0,48,48) mipmapLevel:0 withBytes:pixels bytesPerRow:48*8];
    for (int i = 0; i < sizeof cases / sizeof *cases; i++) {
        spec s = cases[i];
        id<MTLComputePipelineState> ps = [d newComputePipelineStateWithFunction:[lib newFunctionWithName:@(s.name)] error:&e];
        if (!ps || ps.maxTotalThreadsPerThreadgroup < 512) { NSLog(@"%s %@",s.name,e); return 2; }
        int w = s.w+7, h = s.h+5;
        id<MTLTexture> out = image(d,w,h);
        id<MTLBuffer> wt = [d newBufferWithLength:s.layers*2048 options:MTLResourceStorageModeShared];
        weights(wt.contents,s.layers);
        uint32_t p[29] = {[18]=s.w,[19]=s.h,[20]=0x3f800000,[21]=0x3f800000,[24]=w,[25]=h};
        float sx = 1.f/w, sy = 1.f/h;
        memcpy(&p[26],&sx,4); memcpy(&p[27],&sy,4);
        id<MTLCommandBuffer> cb = [q commandBuffer];
        id<MTLComputeCommandEncoder> ce = [cb computeCommandEncoder];
        [ce setComputePipelineState:ps]; [ce setBuffer:wt offset:0 atIndex:0];
        [ce setBytes:p length:sizeof p atIndex:1]; [ce setTexture:in atIndex:0]; [ce setTexture:out atIndex:1];
        [ce dispatchThreadgroups:MTLSizeMake(2,2,1) threadsPerThreadgroup:MTLSizeMake(512,1,1)];
        [ce endEncoding]; [cb commit]; [cb waitUntilCompleted];
        if (cb.error) { NSLog(@"%@",cb.error); return 3; }
        [out getBytes:pixels bytesPerRow:w*8 fromRegion:MTLRegionMake2D(0,0,w,h) mipmapLevel:0];
        int patch = s.layers == 3 ? 8 : 12, srgb = s.name[strlen(s.name)-1]=='a';
        for (int y=0; y<h; y++) for (int x=0; x<w; x++) for (int j=0; j<4; j++) {
            float expected = j==3 || (x%patch==2 && y%patch==3) ? 1 : srgb ? 0.5371f : 0.25f;
            float got = pixels[(y*w+x)*4+j];
            if (!(fabsf(got-expected)<0.002f)) { fprintf(stderr,"%s %d,%d channel %d: %g vs %g\n",s.name,x,y,j,got,expected); return 4; }
        }
    }
    return 0;
} }
"""


class Light(unittest.TestCase):
    def test_programs(self):
        specs = re.findall(r'\{"([a-f0-9]{16})", "(ndsr_light_\w+)",\s*(\d+), (\d+), (\d+)\}', (GFX/'nvn/nvn_ndsr.inc').read_text())
        self.assertEqual(len({row[0] for row in specs}), 15)
        self.assertCountEqual([row[1] for row in specs], re.findall(r'NDSR_LIGHT\("(\w+)"', METAL.read_text()))
        if not shutil.which('xcrun'):
            self.skipTest('needs Metal')
        with tempfile.TemporaryDirectory() as tmp:
            d = Path(tmp)
            args = ','.join('{"%s",%s,%s,%s}' % row[1:] for row in specs)
            (d/'test.m').write_text(RUN.replace('CASES', args))
            subprocess.run(['xcrun', '-sdk', 'macosx', 'metal', str(METAL), '-o', str(d/'lib.metallib')], check=True)
            subprocess.run(['clang', '-fobjc-arc', str(d/'test.m'), '-framework', 'Metal', '-framework', 'Foundation', '-o', str(d/'test')], check=True)
            rc = subprocess.run([str(d/'test'), str(d/'lib.metallib')]).returncode
            if rc == 77:
                self.skipTest('no Metal device')
            self.assertEqual(rc, 0)


if __name__ == '__main__':
    unittest.main()
