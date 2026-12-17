"""Read-only block-delta archive for two complete offline filesystem images.
A validated archive proves a byte transformation, NOT a valid recovery or
permission to write it to a device. No apply command is provided.
"""
import hashlib
import json
import os
import re
import tempfile
import zipfile
from pathlib import Path
from . import image_engine as ie

MAX_RECORDS=65536
MAX_MANIFEST=32*1024**2
MEMBERS={'manifest.json','before.bin','after.bin'}


def digest(data): return hashlib.sha256(data).hexdigest()


def validate_max(n):
    if type(n) is not int or not 1<=n<=MAX_RECORDS: raise ie.Bad('max changed blocks must be 1..65536')


def geometry(fs):
    if not fs.clean or fs.r.size!=fs.bs*fs.blocks: raise ie.Bad('clean filesystem image with exact filesystem length required')
    return dict(uuid=fs.info()['uuid'],block_size=fs.bs,blocks=fs.blocks,size=fs.r.size)


def create(base,result,output,max_changed=MAX_RECORDS):
    validate_max(max_changed)
    output=Path(output).absolute()
    if os.path.lexists(output): raise ie.Bad('output already exists')
    if not output.parent.is_dir(): raise ie.Bad('output parent must exist')
    with ie.Reader(base) as a,ie.Reader(result) as b:
        af=ie.FS(a); bf=ie.FS(b); g=geometry(af)
        if g!=geometry(bf): raise ie.Bad('filesystem identity or geometry mismatch')
        ha=hashlib.sha256(); hb=hashlib.sha256(); rows=[]
        with tempfile.TemporaryDirectory(prefix='.ext4-delta-',dir=output.parent) as temp:
            t=Path(temp)
            with (t/'before.bin').open('xb') as x,(t/'after.bin').open('xb') as y:
                for off in range(0,a.size,1024*1024):
                    n=min(1024*1024,a.size-off); aa=a.read(off,n); bb=b.read(off,n); ha.update(aa); hb.update(bb)
                    if aa==bb: continue
                    for i in range(0,n,af.bs):
                        old,new=aa[i:i+af.bs],bb[i:i+af.bs]
                        if old==new: continue
                        if len(rows)>=max_changed: raise ie.Bad('changed-block limit exceeded')
                        x.write(old); y.write(new); rows.append(dict(block=(off+i)//af.bs,before_sha256=digest(old),after_sha256=digest(new)))
                for f in (x,y): f.flush(); os.fsync(f.fileno())
            manifest=dict(schema=1,geometry=g,base_sha256=ha.hexdigest(),result_sha256=hb.hexdigest(),changed_blocks=rows,
                          note='Byte-level difference only; not a metadata whitelist, fsck result, historical content proof, or write authorization.')
            data=json.dumps(manifest,ensure_ascii=True,separators=(',',':')).encode('ascii')
            if len(data)>MAX_MANIFEST: raise ie.Bad('manifest too large')
            archive=t/'delta.zip'
            with zipfile.ZipFile(archive,'x',compression=zipfile.ZIP_STORED) as z:
                z.writestr('manifest.json',data)
                for name in ('before.bin','after.bin'): z.write(t/name,name)
            # Independently re-read the archive, base and reconstructed bytes
            # before publication; no image writes occur.
            report=verify(base,archive,max_changed)
            if report['result_sha256']!=manifest['result_sha256']: raise ie.Bad('delta readback mismatch')
            a.unchanged(); b.unchanged()
            with archive.open('rb') as f: os.fsync(f.fileno())
            os.link(archive,output)
    report.update(output=str(output),status='delta_created')
    return report


def verify(base,archive,max_changed=MAX_RECORDS):
    validate_max(max_changed)
    with ie.Reader(base) as r,ie.Reader(archive) as ar:
        fs=ie.FS(r); g=geometry(fs)
        if ar.size>2*max_changed*fs.bs+MAX_MANIFEST+1024*1024: raise ie.Bad('delta archive exceeds size limit')
        try:
            with os.fdopen(os.dup(ar.fd),'rb') as fp,zipfile.ZipFile(fp) as z:
                members=z.infolist()
                if len(members)!=3 or {i.filename for i in members}!=MEMBERS or any(i.compress_type!=zipfile.ZIP_STORED or i.flag_bits&1 for i in members): raise ie.Bad('unexpected delta archive members or format')
                if z.getinfo('manifest.json').file_size>MAX_MANIFEST: raise ie.Bad('manifest exceeds limit')
                m=json.loads(z.read('manifest.json'))
                if not isinstance(m,dict) or m.get('schema')!=1 or m.get('geometry')!=g: raise ie.Bad('delta schema or base geometry mismatch')
                rows=m.get('changed_blocks')
                if not isinstance(rows,list) or len(rows)>max_changed: raise ie.Bad('invalid changed-block count')
                def sha(v): return isinstance(v,str) and re.fullmatch(r'[0-9a-f]{64}',v) is not None
                if not sha(m.get('base_sha256')) or not sha(m.get('result_sha256')): raise ie.Bad('invalid image digest')
                prev=-1
                for row in rows:
                    if not isinstance(row,dict) or set(row)!={'block','before_sha256','after_sha256'} or type(row['block']) is not int or not prev<row['block']<fs.blocks or not sha(row['before_sha256']) or not sha(row['after_sha256']) or row['before_sha256']==row['after_sha256']: raise ie.Bad('invalid, unordered or duplicate delta block')
                    prev=row['block']
                if any(z.getinfo(n).file_size!=len(rows)*fs.bs for n in ('before.bin','after.bin')): raise ie.Bad('delta payload size mismatch')
                ha=hashlib.sha256(); hb=hashlib.sha256(); pos=0
                def unchanged_until(end):
                    nonlocal pos
                    while pos<end:
                        n=min(1024*1024,end-pos); b=r.read(pos,n); ha.update(b); hb.update(b); pos+=n
                with z.open('before.bin') as before,z.open('after.bin') as after:
                    for row in rows:
                        off=row['block']*fs.bs; unchanged_until(off)
                        old,new=before.read(fs.bs),after.read(fs.bs); actual=r.read(off,fs.bs)
                        if len(old)!=fs.bs or len(new)!=fs.bs or old!=actual or digest(old)!=row['before_sha256'] or digest(new)!=row['after_sha256']: raise ie.Bad('delta block or before-image mismatch at %d'%row['block'])
                        ha.update(old); hb.update(new); pos+=fs.bs
                    if before.read(1) or after.read(1): raise ie.Bad('unexpected trailing delta payload')
                unchanged_until(r.size)
                if ha.hexdigest()!=m['base_sha256'] or hb.hexdigest()!=m['result_sha256']: raise ie.Bad('base or reconstructed image SHA256 mismatch')
        except (zipfile.BadZipFile,RuntimeError,UnicodeError,TypeError) as e: raise ie.Bad('invalid delta archive: '+str(e)) from e
        r.unchanged(); ar.unchanged()
        return dict(status='delta_bytes_verified',geometry=g,changed_block_count=len(rows),changed_bytes=len(rows)*fs.bs,
                    base_sha256=ha.hexdigest(),result_sha256=hb.hexdigest(),
                    note='Verified byte transformation only. Result filesystem was not mounted or checked with fsck. No apply or device write performed.')
