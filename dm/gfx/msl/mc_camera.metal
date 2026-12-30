#include <metal_stdlib>
using namespace metal;

// Telltale resolves z as B/(deviceZ-A). Recover device depth and unproject
// the pixel through the inverse view, then project it into the previous camera.
// This texture is still in the game's lower-left convention; present flips later.
kernel void mc_reproject(texture2d<float,access::read> depth [[texture(0)]],
                         texture2d<float,access::write> motion [[texture(1)]],
                         texture2d<float,access::write> z [[texture(2)]],
                         texture2d<float,access::read> nativeVelocity [[texture(3)]],
                         device atomic_uint *stats [[buffer(1)]],
                         constant float4 *c [[buffer(0)]], uint2 p [[thread_position_in_grid]]) {
    if (p.x >= depth.get_width() || p.y >= depth.get_height()) return;
    float2 size = float2(depth.get_width(),depth.get_height());
    float2 uv = (float2(p)+0.5f)/size;
    float linear = depth.read(p).r;
    bool valid = isfinite(linear) && linear>0;
    float deviceZ = valid ? saturate(c[34].x + c[34].y / linear) : 1.0f;
    float distance = linear * c[5].w;
    float2 xy = (uv * 2.0f - 1.0f) / float2(c[10].x,c[11].y);
    float4 view = float4(xy * distance,-distance,1);
    float4 world = float4(dot(c[18],view),dot(c[19],view),dot(c[20],view),1);
    float w = dot(c[29],world);
    float2 prev = float2(dot(c[26],world),dot(c[27],world)) / max(w,1e-5f);
    float2 mv = ((prev * 0.5f + 0.5f) - uv) * size;
    if (!valid || w<=0 || !all(isfinite(mv)) || any(abs(mv)>size)) mv = 0;
    // Only the dedicated current-frame MRT is bound at full width. Misses use
    // a one-pixel dummy. Never interpret the game's UNorm blur texture as pixels.
    if (nativeVelocity.get_width() == depth.get_width()) {
        float2 v = nativeVelocity.read(p).xy;
        if (all(isfinite(v)) && all(abs(v) <= size)) {
            mv = v;
            if (((p.x | p.y) & 15u) == 0u) {
                atomic_fetch_add_explicit(stats,1u,memory_order_relaxed);
                if (any(abs(v) > 0.01f)) atomic_fetch_add_explicit(stats+1,1u,memory_order_relaxed);
            }
        }
    }
    motion.write(float4(mv,0,0),p);
    z.write(float4(deviceZ),p);
}

// Keep game UI outside both histories. Scene and final color are in the same
// lower-left coordinates. Apply the final copy shader's gain, bias and gamma.
kernel void mc_layers(texture2d<float,access::read> scene [[texture(0)]],
                      texture2d<float,access::read> finalColor [[texture(1)]],
                      texture2d<float,access::read> mv [[texture(2)]],
                      texture2d<float> previous [[texture(3)]],
                      texture2d<float,access::write> clean [[texture(4)]],
                      texture2d<float,access::write> reactive [[texture(5)]],
                      texture2d<float,access::write> overlay [[texture(6)]],
                      constant float4 *params [[buffer(0)]], device atomic_uint *stats [[buffer(1)]],
                      uint2 p [[thread_position_in_grid]]) {
    if (p.x>=clean.get_width() || p.y>=clean.get_height()) return;
    float4 tone=params[48];
    float3 color=pow(saturate(scene.read(p).rgb*tone.y+tone.z),float3(tone.w));
    float3 game=finalColor.read(p).rgb;
    bool ui=any(abs(color-game)>float3(1.5f/255.0f));
    clean.write(float4(color,1),p);
    overlay.write(float4(game,ui ? 1.f:0.f),p);
    float2 uv=(float2(p)+0.5f+mv.read(p).xy)/float2(clean.get_width(),clean.get_height());
    constexpr sampler sm(filter::linear,address::clamp_to_edge);
    float3 delta=abs(color-previous.sample(sm,uv).rgb);
    float r=smoothstep(0.06f,0.25f,max(delta.r,max(delta.g,delta.b)));
    if (any(uv<0) || any(uv>1) || tone.x>0) r=1;
    reactive.write(float4(r),p);
    if (((p.x|p.y)&7u)==0) {
        if (ui) atomic_fetch_add_explicit(stats+2,1u,memory_order_relaxed);
        if (r>0.5f) atomic_fetch_add_explicit(stats+3,1u,memory_order_relaxed);
    }
}

// Reinsert the game's own composited HUD pixels after reconstruction, using
// a separate destination so the next frame still sees a clean previous color.
kernel void mc_restore(texture2d<float,access::read> image [[texture(0)]],
                       texture2d<float,access::read> overlay [[texture(1)]],
                       texture2d<float,access::write> dst [[texture(2)]],
                       uint2 p [[thread_position_in_grid]]) {
    if (p.x>=dst.get_width() || p.y>=dst.get_height()) return;
    uint2 q=p*uint2(overlay.get_width(),overlay.get_height())/uint2(dst.get_width(),dst.get_height());
    float4 ui=overlay.read(q);
    dst.write(ui.a>0.5f ? ui : image.read(p),p);
}
