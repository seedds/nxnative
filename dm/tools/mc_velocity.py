"""Build optional MCSM velocity MRT variants from the local Mac shader cache."""
from pathlib import Path
import hashlib, sqlite3, subprocess, tempfile, sys
from contextlib import closing

# Only the verified translations have these SSA names. Never patch unknown code.
variants = {
    '77cfb6906929b4c8': ('434953087bc02ebe9015d4a0a8e54d7105d4a80db375db842171844c37407ab9', '_58', '_62'),
    'b991e72f5ed02399': ('d2c3ede51bd35ad24ea3b778a6f1f4267683c6eda72a5cb58b004e538872ab2a', '_95', '_71'),
}

def build(db, out):
    out.mkdir(exist_ok=True, parents=True)
    chain = db.stem.removeprefix('cas-')
    with closing(sqlite3.connect(db.resolve().as_uri()+'?mode=ro',uri=True)) as c, tempfile.TemporaryDirectory() as td:
        for key,(digest,x,y) in variants.items():
            for codec,data in c.execute("SELECT codec,payload FROM entry JOIN blob ON entry.blob=blob.id WHERE name LIKE ?",('%/mac/'+key+'_b.metal',)):
                if codec==1: data=subprocess.check_output(['zstd','-dc'],input=data)
                if hashlib.sha256(data).hexdigest()==digest: break
            else: raise ValueError('No verified MSL variant for '+key)
            s=data.decode().split('struct main0_out_u')[0]
            s=s.replace('struct main0_out\n{','struct main0_out\n{\n    float2 mc_delta [[color(1)]];',1)
            # Capture before intensity, threshold and UNorm quantization. Retain the
            # original discard, depth test and color 0. Raw texture origin is lower left.
            s=s.replace('    dm_blend0(out, dm_blend);',f'    out.mc_delta = float2({x}, {y}) * float2(640.0f, 360.0f);\n    dm_blend0(out, dm_blend);',1)
            if s.count('mc_delta')!=2: raise ValueError('Unexpected velocity shader layout')
            src=Path(td)/(key+'.metal')
            src.write_text(s)
            target=out/f'mc-{chain}-{key}.metallib'
            subprocess.run(['xcrun','-sdk','macosx','metal','-std=metal4.0','-fno-fast-math','-o',str(target),str(src)],check=True)
            print('Built',target.name)
            import mc_skin
            mc_skin.pair(c,out,td,chain,key,s)

if __name__=='__main__': build(Path(sys.argv[1]),Path(sys.argv[2]))
