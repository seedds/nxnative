// Texture copies drawn as a render pass: colour, depth and stencil (nvn_mtl.m copy_t2t_draw)
#include <metal_stdlib>
using namespace metal;
struct V { float4 p [[position]]; };
vertex V vs(uint id [[vertex_id]]) { float2 uv = float2((id << 1) & 2, id & 2); V o; o.p = float4(uv * float2(2, -2) + float2(-1, 1), 0, 1); return o; }
// p[0] = source origin (texels) + source texels per destination texel, p[1] = destination origin + source level size, p[2] = the lowest and highest source coordinates
// sampled (COPY_T2T_EDGE: the source region's first and last texel centres, so a band of the destination past the region repeats its last column and row; else unbounded)
fragment float4 fs(V in [[stage_in]], texture2d<float> t [[texture(0)]], sampler s [[sampler(0)]], constant float4 *p [[buffer(0)]]) {
  float2 st = clamp(p[0].xy + (in.p.xy - p[1].xy) * p[0].zw, p[2].xy, p[2].zw); return t.sample(s, st / p[1].zw, level(0)); }
// DLSS's alpha-only pass: p[2] bounds the input content's texel centers. Clamp before sampling so padding around a dynamic or offset input never contributes alpha.
fragment float4 fsa(V in [[stage_in]], texture2d<float> t [[texture(0)]], sampler s [[sampler(0)]], constant float4 *p [[buffer(0)]]) {
  float2 st = p[0].xy + (in.p.xy - p[1].xy) * p[0].zw; st = clamp(st, p[2].xy, p[2].zw); return float4(0, 0, 0, t.sample(s, st / p[1].zw, level(0)).a); }
// fs with each colour channel squared, keeping its sign: c * |c| (COPY_T2T_SQUARE: an upscaler's square-rooted input into linear colour, up_mfx_encode)
fragment float4 fsq(V in [[stage_in]], texture2d<float> t [[texture(0)]], sampler s [[sampler(0)]], constant float4 *p [[buffer(0)]]) {
  float2 st = clamp(p[0].xy + (in.p.xy - p[1].xy) * p[0].zw, p[2].xy, p[2].zw); float4 c = t.sample(s, st / p[1].zw, level(0)); return float4(c.rgb * abs(c.rgb), c.a); }
// Ascension: filter only mixed-direction stair steps while converting
// the scene to linear RGB. This runs at scene resolution, before MetalFX,
// and feeds the same pixels to reconstruction and motion interpolation.
// Weights are measured in the game's perceptual space, colours in linear.
static inline float3 ascLinear(float3 c) { return c * abs(c); }
fragment float4 fsq_asc(V in [[stage_in]], texture2d<float> t [[texture(0)]],
                        sampler s [[sampler(0)]], constant float4 *p [[buffer(0)]]) {
    float2 lo = p[2].xy, hi = p[2].zw, inv = 1.f / p[1].zw;
    float2 st = clamp(p[0].xy + (in.p.xy - p[1].xy) * p[0].zw, lo, hi);
    float4 c = t.sample(s, st * inv, level(0));
    float3 rgb = ascLinear(c.rgb);
    float2 dx = float2(1,0), dy = float2(0,1);
    float3 a = t.sample(s, max(st-dx,lo)*inv, level(0)).rgb;
    float3 b = t.sample(s, min(st+dx,hi)*inv, level(0)).rgb;
    float3 d = t.sample(s, max(st-dy,lo)*inv, level(0)).rgb;
    float3 e = t.sample(s, min(st+dy,hi)*inv, level(0)).rgb;
    float3 w = float3(.2126f,.7152f,.0722f);
    float2 g = abs(float2(dot(a-b,w),dot(d-e,w)));
    float major = max(g.x,g.y), minor = min(g.x,g.y);
    float threshold = .025f + .08f * abs(dot(c.rgb,w));
    float mask = smoothstep(threshold, 2.f*threshold, major) *
                 smoothstep(.10f, .65f, minor/max(major,.0001f));
    // A linear ramp has almost no curvature. Keep it and fine continuous
    // contours intact. The blend is convex, including at bright HDR edges.
    float bend = abs(dot(c.rgb - .25f*(a+b+d+e),w));
    float weight = .38f * mask * smoothstep(.035f,.38f,bend/max(major,.0001f));
    float3 mean = .25f * (ascLinear(a)+ascLinear(b)+ascLinear(d)+ascLinear(e));
    return float4(mix(rgb,mean,weight), c.a);
}
// Use the same fixed spatial footprint with and without valid history. Filter
// along a contour, preserving contrast across it and limiting isolated peaks.
struct AscEdge { float4 color; float3 low, high; float edge; };
static inline AscEdge ascEdge(texture2d<float> scene, texture2d<float> source,
                             sampler s, float2 uv, float2 px, float softness) {
    float4 center=scene.sample(s,uv,level(0));
    float3 a=scene.sample(s,uv+float2(px.x,0),level(0)).rgb;
    float3 b=scene.sample(s,uv-float2(px.x,0),level(0)).rgb;
    float3 c=scene.sample(s,uv+float2(0,px.y),level(0)).rgb;
    float3 d=scene.sample(s,uv-float2(0,px.y),level(0)).rgb;
    float3 low=min(min(a,b),min(c,d)), high=max(max(a,b),max(c,d));
    float3 mean=(a+b+c+d)*.25f;
    float3 w=float3(.2126f,.7152f,.0722f);
    float contrast=dot(max(high,center.rgb)-min(low,center.rgb),w);
    float edge=smoothstep(.065f,.32f,contrast/max(dot(mean,w),.025f));
    float outlier=saturate(abs(dot(center.rgb-mean,w))/max(contrast,.002f));
    float4 base=source.sample(s,uv,level(0));
    float4 result=mix(center,base,softness*(.32f+.68f*softness));
    if (edge>0) {
        float2 tangent=float2(dot(c-d,w),dot(b-a,w));
        float strength=max(abs(tangent.x),abs(tangent.y));
        float2 delta=px*tangent*(1.15f/max(strength,.0001f));
        float3 along=.5f*(scene.sample(s,uv+delta,level(0)).rgb+scene.sample(s,uv-delta,level(0)).rgb);
        float alignment=saturate(strength/max(contrast,.002f));
        result.rgb=mix(result.rgb,clamp(along, min(low,center.rgb),max(high,center.rgb)),edge*alignment*.49f);
        result.rgb=mix(result.rgb,mean,edge*outlier*outlier*.32f);
    }
    return {result,min(low,result.rgb),max(high,result.rgb),edge};
}
// The copies around MetalFX's spatial scaler (up_mfx_encode). p[2].x = blend with t1, a smooth picture of the same rectangle (0 = none); p[2].y = 1: the colour squared, sign kept
// (square-root-encoded colour into linear); p[2].zw = t1's coordinate per source texel of the rectangle
fragment float4 fsup(V in [[stage_in]], texture2d<float> t [[texture(0)]], texture2d<float> t1 [[texture(1)]], texture2d<float> history [[texture(2)]], sampler s [[sampler(0)]], constant float4 *p [[buffer(0)]]) {
  float2 st = p[0].xy + (in.p.xy - p[1].xy) * p[0].zw; float4 c = t.sample(s, st / p[1].zw, level(0));
  if (p[2].y == -3.f) return ascEdge(t,t1,s,st/p[1].zw,1.f/p[1].zw,p[2].x).color;
  if (p[2].x > 0) c = mix(c, t1.sample(s, (st - p[0].xy) * p[2].zw, level(0)), p[2].x);
  // Negative mode: reduce stair steps along the local edge tangent. Work
  // in linear RGB but estimate contrast in a perceptual space for HDR.
  if (p[2].y < 0) {
    float2 px = 1.0f / p[1].zw, uv = st * px;
    float3 w = float3(0.2126f, 0.7152f, 0.0722f);
    float3 n = t.sample(s,uv-float2(0,px.y),level(0)).rgb;
    float3 b = t.sample(s,uv+float2(0,px.y),level(0)).rgb;
    float3 l = t.sample(s,uv-float2(px.x,0),level(0)).rgb;
    float3 r = t.sample(s,uv+float2(px.x,0),level(0)).rgb;
    float4 y = sqrt(max(float4(dot(n,w),dot(b,w),dot(l,w),dot(r,w)),0.0f));
    float center = sqrt(max(dot(c.rgb,w),0.0f));
    float hi = max(center,max(max(y.x,y.y),max(y.z,y.w)));
    float lo = min(center,min(min(y.x,y.y),min(y.z,y.w)));
    float span = hi-lo, threshold = max(0.025f,hi*0.085f);
    if (span > threshold) {
      float2 tangent = float2(y.y-y.x,y.z-y.w);
      float len = max(abs(tangent.x),abs(tangent.y));
      float2 d = px*tangent/max(len,0.0001f);
      float3 along = 0.5f*(t.sample(s,uv+0.85f*d,level(0)).rgb+t.sample(s,uv-0.85f*d,level(0)).rgb);
      float3 avg = (n+b+l+r)*0.25f;
      float detail = saturate(abs(center-dot(y,float4(0.25f))) / span);
      float3 filtered = mix(c.rgb,along,0.55f*saturate(len/span));
      // Isolated highlights and near-Nyquist patterns need stronger
      // suppression than coherent lines. Keep the operation in linear RGB.
      float isolated = smoothstep(0.48f,0.95f,detail);
      filtered = mix(filtered,avg,0.26f*detail*detail + 0.16f*isolated);
      float2 sceneUV = (st - p[0].xy) * p[2].zw;
      float3 raw = t1.sample(s,sceneUV,level(0)).rgb;
      float3 low = min(min(n,b),min(l,r)), high = max(max(n,b),max(l,r));
      filtered = mix(filtered,clamp(raw,min(low,c.rgb),max(high,c.rgb)),0.16f*isolated);
      if (p[2].y < -1.5f) {
        // Nonrecursive, same-position history. Bound by both the current
        // neighborhood and a small local change limit. Reject moving edges,
        // disocclusions and chroma changes even at equal luminance.
        float3 old = history.sample(s,sceneUV,level(0)).rgb;
        float3 delta = abs(sqrt(max(old,0.0f))-sqrt(max(raw,0.0f)));
        float diff = max(delta.r,max(delta.g,delta.b)) / max(hi,0.1f);
        float trust = 1.0f-smoothstep(0.04f,0.20f,diff);
        float3 limit = max(abs(raw),float3(hi*hi*0.20f))*0.12f;
        float3 stable = clamp(old,raw-limit,raw+limit);
        filtered += (stable-raw)*(0.35f*trust);
        filtered = clamp(filtered,min(low,c.rgb),max(high,c.rgb));
      }
      c.rgb = mix(c.rgb,filtered,smoothstep(threshold,2.5f*threshold,span));
    }
  }
  if (p[2].y > 0) c.rgb = c.rgb * abs(c.rgb);
  return c; }
struct D { float d [[depth(any)]]; };
fragment D fsd(V in [[stage_in]], depth2d<float> t [[texture(0)]], sampler s [[sampler(0)]], constant float4 *p [[buffer(0)]]) {
  float2 st = p[0].xy + (in.p.xy - p[1].xy) * p[0].zw; D o; o.d = t.read(uint2(st)); return o; }
struct DS { float d [[depth(any)]]; uint s [[stencil]]; };
fragment DS fsds(V in [[stage_in]], depth2d<float> t [[texture(0)]], texture2d<uint> ts [[texture(1)]], constant float4 *p [[buffer(0)]]) {
  float2 st = p[0].xy + (in.p.xy - p[1].xy) * p[0].zw; DS o; o.d = t.read(uint2(st)); o.s = ts.read(uint2(st)).r; return o; }

// Resolve the scene and its next history together, before HUD composition.
// The history's alpha stores log depth so far-field depth survives FP16.
struct AscResolved { float4 color [[color(0)]]; float4 next [[color(1)]]; };
static inline float ascDepth(float z) { return -log2(max(1.0f-z,1e-7f)); }
// Estimate backward object motion on 4x4 footprints. The camera provides a
// continuous prior, not a constraint on the direction of an object's motion.
static inline float3 ascTone(float3 v) {
    v=max(v,0.f);
    return v/(.12f+dot(v,float3(.2126f,.7152f,.0722f)));
}
static inline float ascDiff(float3 a,float3 b) {
    return dot(abs(a-b),float3(.27f,.55f,.18f));
}
fragment float4 ascMotion(V in [[stage_in]], texture2d<float> scene [[texture(0)]],
        texture2d<float> history [[texture(2)]], depth2d<float> depth [[texture(3)]],
        sampler s [[sampler(0)]], constant float4 *p [[buffer(0)]]) {
    if (p[7].x<=0) return 0;
    float2 px=p[2].zw, uv=min((floor(in.p.xy)*4+2)*px,1-.5f*px);
    float z=depth.read(uint2(uv*float2(depth.get_width(),depth.get_height())));
    float4 clip=float4x4(p[3],p[4],p[5],p[6])*float4(uv*float2(2,-2)+float2(-1,1),z*2-1,1);
    if (z>=1 || clip.w<=1e-6f) return 0;
    float3 ndc=clip.xyz/clip.w;
    float2 cam=(ndc.xy*float2(.5f,-.5f)+.5f-uv)/px;
    if (abs(ndc.z)>1 || length(cam)>96) return 0;
    float target=ascDepth(ndc.z*.5f+.5f);
    const float2 offsets[5]={{0,0},{-1.5f,-1.5f},{1.5f,-1.5f},{-1.5f,1.5f},{1.5f,1.5f}};
    float3 patch[5];
    for (int i=0;i<5;i++) patch[i]=ascTone(scene.sample(s,uv+offsets[i]*px,level(0)).rgb);
    float best=100, initial=100;
    float2 motion=cam;
    // Skip refinement on stable tiles. A zero seed covers stationary objects
    // under a moving camera. Search large to small, then refine to half pixels.
    for (int pass=0;pass<7;pass++) {
        float2 origin=motion;
        float step=16.f/float(1<<max(0,pass-1));
        for (int j=0;j<(pass==0?2:4);j++) {
            float2 dir=j<2 ? float2(j==0?-1:1,0) : float2(0,j==2?-1:1);
            float2 v=pass==0 ? (j==0?cam:float2(0)) : origin+dir*step;
            float2 q=uv+v*px;
            if (any(q<px*.5f)||any(q>1-px*.5f)) continue;
            float4 h=history.sample(s,q,level(0));
            float cost=ascDiff(patch[0],ascTone(h.rgb))*.4f + min(.36f,abs(h.a-target)*1.5f);
            // The four patch contributions and displacement penalty are nonnegative.
            // Score the original camera seed fully for the confidence calculation.
            if ((pass || j) && cost>=best) continue;
            for (int k=1;k<5;k++)
                cost+=.15f*ascDiff(patch[k],ascTone(history.sample(s,q+offsets[k]*px,level(0)).rgb));
            cost+=.00045f*length(v-cam);
            if (!pass && !j) initial=cost;
            if (cost<best) { best=cost; motion=v; }
            if (best<.015f) break;
        }
        if (best<.015f) break;
    }
    float confidence=smoothstep(.015f,.085f,initial-best)*(1-smoothstep(.04f,.20f,best));
    return float4(motion,confidence,ascDepth(z));
}
fragment AscResolved ascTemporal(V in [[stage_in]], texture2d<float> scene [[texture(0)]],
        texture2d<float> source [[texture(1)]], texture2d<float> history [[texture(2)]],
        depth2d<float> depth [[texture(3)]], texture2d<float> vectors [[texture(4)]], sampler s [[sampler(0)]], constant float4 *p [[buffer(0)]]) {
    float2 uv = (in.p.xy-p[1].xy)*p[2].zw;
    float2 px = p[2].zw;
    AscEdge local=ascEdge(scene,source,s,uv,px,p[2].x);
    float4 result=local.color;
    float edge=local.edge;
    float3 luma=float3(.2126f,.7152f,.0722f);
    float z = depth.read(uint2(uv*float2(depth.get_width(),depth.get_height())));
    float4 clip = float4x4(p[3],p[4],p[5],p[6]) * float4(uv*float2(2,-2)+float2(-1,1),z*2-1,1);
    if (edge>0 && p[7].x > 0 && z < 1 && clip.w > 1e-6f) {
        float3 ndc = clip.xyz/clip.w;
        float2 prev = ndc.xy*float2(.5f,-.5f)+.5f;
        // Resolve dense backward motion per pixel. Re-score nearby candidates
        // at silhouettes rather than interpolating across unrelated surfaces.
        float2 camera=prev;
        float weight=1;
        float4 chosen=float4(0);
        if (abs(ndc.z)<=1 && all(prev>=0) && all(prev<=1)) {
            float expected=ascDepth(ndc.z*.5f+.5f);
            float3 ref=ascTone(result.rgb);
            float4 hc=history.sample(s,camera,level(0));
            chosen=hc;
            float cost=ascDiff(ref,ascTone(hc.rgb))+min(.4f,abs(hc.a-expected)*2);
            if (cost>.025f) {
                int2 cell=int2(in.p.xy)/4;
                int2 dir=(int2(in.p.xy)%4)/2*2-1;
                int2 limit=int2(vectors.get_width(),vectors.get_height())-1;
                for (int k=0;k<3;k++) {
                    int2 at=cell+(k==0?int2(0):k==1?int2(dir.x,0):int2(0,dir.y));
                    float4 v=vectors.read(uint2(clamp(at,int2(0),limit)));
                    if (v.z<.1f || abs(v.w-ascDepth(z))>.09f) continue;
                    float2 q=uv+v.xy*px;
                    if (any(q<px*.5f) || any(q>1-px*.5f)) continue;
                    float4 cand=history.sample(s,q,level(0));
                    float err=ascDiff(ref,ascTone(cand.rgb))+min(.4f,abs(cand.a-expected)*2)+.012f+.035f*(1-v.z);
                    if (err<cost) { cost=err; prev=q; weight=v.z; chosen=cand; }
                }
            }
        }
        float motion = length((prev-uv)/px);
        if (all(prev>=px*.5f) && all(prev<=1-px*.5f) && abs(ndc.z)<=1 && motion<96) {
            float4 h = chosen;
            float dz = abs(h.a-ascDepth(ndc.z*.5f+.5f));
            float trust = weight*(1-smoothstep(.018f,.09f,dz));
            float3 delta = abs(result.rgb-h.rgb);
            float norm = max(.025f,dot(max(result.rgb,h.rgb),luma));
            trust *= 1-smoothstep(.18f,.70f,max(delta.x,max(delta.y,delta.z))/norm);
            trust *= 1-smoothstep(12.f,96.f,motion);
            // Bound the correction itself. Fractional reprojection must not
            // repeatedly low-pass an edge while the camera moves.
            float3 radius=(local.high-local.low)*.16f;
            float3 residual=clamp(h.rgb,local.low,local.high)-result.rgb;
            float historyWeight=mix(.62f,.45f,smoothstep(.25f,4.f,motion));
            result.rgb+=clamp(residual,-radius,radius)*(historyWeight*trust*edge);
        }
    }
    return {result,float4(result.rgb,ascDepth(z))};
}
