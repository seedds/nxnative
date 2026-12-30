"""Build a matched velocity vertex/fragment pair including prior CPU-skinned positions."""
import hashlib,subprocess
from pathlib import Path

vertex = {
 '77cfb6906929b4c8': ('1f1fc74b58f0c75e','87b0ef2e22dd920b970e5c6e69f1de35ac8fa2855e79112b1e14fdf4dbda6c12','m_29','m_24'),
 'b991e72f5ed02399': ('a7c91f78c85017c2','10db1072110c8b41bb275adbb1144c0ce3c0e4b312dd291347c772871799d57e','m_37','m_33'),
}

def pair(c,out,td,chain,key,ps):
    vk,digest,prev,cur=vertex[key]
    for codec,data in c.execute('SELECT codec,payload FROM entry JOIN blob ON entry.blob=blob.id WHERE name LIKE ?',('%/mac/'+vk+'_b.metal',)):
        if codec==1: data=subprocess.check_output(['zstd','-dc'],input=data)
        if hashlib.sha256(data).hexdigest()==digest: break
    else: raise ValueError('Missing verified vertex shader '+vk)
    vs=data.decode().split('vertex main0_out main0_z')[0]
    vs=vs.replace('struct main0_out\n{','struct main0_out\n{\n    float4 skinPrev [[user(locn3)]];',1)
    vs=vs.replace('vertex main0_out main0(', 'vertex main0_out mc_skin(uint vid [[vertex_id]], device const uint *history [[buffer(12)]], ',1)
    code="""
    out.skinPrev = out.PREV;
    if (vid < history[0]) {
        float4 p = float4(float3(((device const packed_float3 *)(history + 4))[vid]), 1);
        constant auto &o = (*spvDescriptorSet0.vp_c4)._m0;
        constant auto &v = (*spvDescriptorSet0.vp_c3)._m0;
        float4 world = float4(dot(o[0],p), dot(o[1],p), dot(o[2],p), 1);
        float4 old = float4(dot(o[3],world), dot(o[4],world), dot(o[5],world), 1);
        out.skinPrev = float4(dot(v[26],old),dot(v[27],old),dot(v[28],old),dot(v[29],old));
    }
""".replace('PREV',prev)
    vs=vs.replace('    return out;',code+'    return out;',1)
    ps=ps.replace('struct main0_in\n{','struct main0_in\n{\n    float4 skinPrev [[user(locn3)]];',1)
    ps=ps.replace('    dm_blend0(out, dm_blend);', """
    if (in.skinPrev.w > 1e-5f && in.CUR.w > 1e-5f)
        out.mc_delta = (in.skinPrev.xy/in.skinPrev.w - in.CUR.xy/in.CUR.w) * float2(640.f,360.f);
    dm_blend0(out, dm_blend);""".replace('CUR',cur),1)
    for name,src in [('vs',vs),('ps',ps)]:
        f=Path(td)/(name+'.metal')
        f.write_text(src)
        subprocess.run(['xcrun','-sdk','macosx','metal','-std=metal4.0','-fno-fast-math','-o',str(out/f'mc-{chain}-{key}-{name}.metallib'),str(f)],check=True)
