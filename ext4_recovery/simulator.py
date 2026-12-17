"""Experimental clone-only relink. Linux, no block device or original writes."""
import hashlib
import os
import re
import shutil
import subprocess
import tempfile
from pathlib import Path
from contextlib import ExitStack
from . import image_engine as ie
from .metadata import entry, le32


def run(cmd, **kwargs):
    p = subprocess.run(cmd, capture_output=True, text=True, **kwargs)
    if p.returncode:
        raise ie.Bad('%s failed (%d): %s' % (Path(cmd[0]).name,p.returncode,(p.stdout+'\n'+p.stderr)[-6000:]))
    return p.stdout + p.stderr if 'input' not in kwargs else p.stdout


def content_hash(fs, raw, es):
    size=ie.inode_meta(raw)['size']; h=hashlib.sha256(); zero=bytes(1024*1024); pos=0
    def fill(n):
        while n:
            k=min(n,len(zero)); h.update(zero[:k]); n-=k
    for l,p,n,u in es:
        start=l*fs.bs; length=min(n*fs.bs,size-start)
        if length<=0: break
        fill(start-pos)
        if u: fill(length)
        else:
            off=p*fs.bs
            while length:
                k=min(length,len(zero)); h.update(fs.r.read(off,k)); off+=k; length-=k
        pos=min(size,start+n*fs.bs)
    fill(size-pos)
    return h.hexdigest()


def path_components(name):
    if not isinstance(name,str): raise ie.Bad('relative UTF-8 path required')
    try: raw=name.encode('utf-8')
    except UnicodeError as exc: raise ie.Bad('invalid UTF-8 path') from exc
    parts=raw.split(b'/')
    if not 1<=len(raw)<=1024 or len(parts)>16 or any(not 1<=len(x)<=255 or x in (b'.',b'..') or any(c<32 or c==127 for c in x) for x in parts):
        raise ie.Bad('safe relative path required (no traversal, controls or empty components)')
    return parts


def lookup_entry(fs,parent,name):
    raw=fs.inode(parent); m=ie.inode_meta(raw); found=[]
    if fs.inode_alloc(parent) is not True or not fs.inode_valid(parent,raw) or m['mode']&0xf000!=0x4000 or m['flags']&0x1000 or m['dtime'] or not m['links']:
        raise ie.Bad('prototype requires checksum-valid non-indexed directories')
    seed=ie.crc32c(__import__('struct').pack('<II',parent,m['generation']),fs.seed)
    pos=0
    for l,p,n,u in ie.extents(fs,parent,raw,fs.block):
        if u or l!=pos: raise ie.Bad('directory extent hole or unwritten extent')
        for b in range(p,p+n):
            d=fs.block(b); limit=fs.bs-12
            if d[-12:-4]!=b'\0\0\0\0\x0c\0\0\xde' or ie.crc32c(d[:limit],seed)!=le32(d,fs.bs-4): raise ie.Bad('directory checksum mismatch')
            off=0
            while off<limit:
                e=entry(d,off,limit)
                if not e: raise ie.Bad('bad dirent chain')
                if e[0] and e[4]==name: found.append((e[0],e[3]))
                off+=e[1]
            if off!=limit: raise ie.Bad('bad directory end')
        pos+=n
    if pos*fs.bs!=m['size']: raise ie.Bad('directory mapping size mismatch')
    if len(found)>1: raise ie.Bad('duplicate directory name')
    return found[0] if found else None


def check_directory(fs, ino, name):
    parts=path_components(name); parent=2
    for component in parts[:-1]:
        e=lookup_entry(fs,parent,component)
        if e is None:
            if ino is None: return # missing parent can be created on the clone
            raise ie.Bad('recovered parent directory missing')
        if e[1]!=2: raise ie.Bad('destination parent is not a directory (no symlink traversal)')
        parent=e[0]
    found=lookup_entry(fs,parent,parts[-1])
    if ino is None and found: raise ie.Bad('destination already exists')
    if ino is not None and found!=(ino,1): raise ie.Bad('directory entry verification failed')


# Linux _IOW(0x94, 9, int), stable for the supported x86_64/arm64 ABI.
FICLONE = 0x40049409


def load_batch(path):
    import json
    with ie.Reader(path) as r:
        if r.size>1024*1024: raise ie.Bad('batch JSON exceeds 1 MiB')
        rows=json.loads(r.read(0,r.size)); r.unchanged()
    return rows


def validate_batch(rows):
    if not isinstance(rows,list) or not 1<=len(rows)<=1000: raise ie.Bad('batch must be a JSON array with 1..1000 items')
    names=set(); inodes=set()
    for x in rows:
        if not isinstance(x,dict) or not {'inode','sequence','name'}<=x.keys() or x.keys()-{'inode','sequence','name','expected_sha256'}: raise ie.Bad('invalid batch item keys')
        if type(x['inode']) is not int or not 11<=x['inode']<=0xffffffff or type(x['sequence']) is not int or not 0<=x['sequence']<=0xffffffff: raise ie.Bad('invalid inode or sequence')
        name=x['name']
        path_components(name)
        if name in names or x['inode'] in inodes: raise ie.Bad('duplicate name or inode')
        names.add(name); inodes.add(x['inode'])
        digest=x.get('expected_sha256')
        if digest is not None and (not isinstance(digest,str) or not re.fullmatch(r'[0-9a-fA-F]{64}',digest)): raise ie.Bad('invalid expected SHA256')
    for name in names:
        parts=name.split('/')
        if any('/'.join(parts[:i]) in names for i in range(1,len(parts))): raise ie.Bad('file/directory destination conflict')


def preflight(fs,j,rows,max_image_bytes):
    validate_batch(rows)
    variants=ie.discover(fs,j,limit=10000)
    if variants['truncated']: raise ie.Bad('candidate discovery truncated')
    byino={}
    for x in variants['candidates']: byino.setdefault(x['inode'],[]).append(x)
    plans=[]; intervals=[]; count=0; logical=0
    for row in rows:
        ino,seq=row['inode'],row['sequence']; check_directory(fs,None,row['name'])
        selected=byino.get(ino,[])
        if len(selected)!=1 or selected[0]['warnings']: raise ie.Bad('ambiguous, blocked, or overlapping historical mappings: inode %d'%ino)
        # Do not silently substitute another historical mapping.
        plan=ie.candidate(fs,j,ino,seq)
        def mapping(x): return (x['generation'],x['size'],[(e['logical_block'],e['physical_block'],e['blocks'],e['unwritten']) for e in x['extents']])
        if mapping(plan)!=mapping(selected[0]): raise ie.Bad('selected historical mapping disagrees with discovered candidate')
        logical+=plan['size']
        if logical>max_image_bytes: raise ie.Bad('aggregate candidate logical bytes exceed limit')
        count+=sum(e['blocks'] for e in plan['extents'])
        if count>1048576: raise ie.Bad('prototype batch block limit exceeded')
        for e in plan['extents']: intervals.append((e['physical_block'],e['physical_block']+e['blocks']))
        plans.append((row,plan))
    high=-1
    for a,b in sorted(intervals):
        if a<high: raise ie.Bad('selected candidate physical overlap')
        high=b
    # Hash only after the whole batch passes structural preflight.
    for row,plan in plans:
        h=ie.hash_preview(fs,j,row['inode'],row['sequence'],max_image_bytes)['sha256_preview']
        if row.get('expected_sha256') is not None and row['expected_sha256'].lower()!=h: raise ie.Bad('candidate does not match expected SHA256: inode %d'%row['inode'])
        plan['sha256_preview']=h
    return plans


def normalize(rows):
    out=[]
    for l,p,n,u in rows:
        if out and out[-1][0]+out[-1][2]==l and out[-1][1]+out[-1][2]==p and out[-1][3]==u:
            a,b,k,v=out[-1]; out[-1]=(a,b,k+n,v)
        else: out.append((l,p,n,u))
    return out


def verify_item(r,fs,cr,cf,row,plan,newino):
    raw=cf.inode(newino); meta=ie.inode_meta(raw)
    if newino!=plan['inode'] or not cf.inode_valid(newino,raw) or cf.inode_alloc(newino) is not True: raise ie.Bad('recovered inode invalid')
    if meta['generation']!=(1 if plan['generation']==0xffffffff else plan['generation']+1) or meta['size']!=plan['size'] or meta['mode']!=0o100600 or meta['links']!=1 or meta['dtime']: raise ie.Bad('recovered inode attributes invalid')
    es=ie.extents(cf,newino,raw,cf.block)
    expected=[(e['logical_block'],e['physical_block'],e['blocks'],e['unwritten']) for e in plan['extents']]
    if normalize(es)!=normalize(expected): raise ie.Bad('physical mappings changed')
    for l,p,n,u in es:
        if cf.allocation(p,n)!=(n,0): raise ie.Bad('recovered data bitmap mismatch')
        for k in range(0,n*cf.bs,1024*1024):
            length=min(1024*1024,n*cf.bs-k)
            if r.read(p*cf.bs+k,length)!=cr.read(p*cf.bs+k,length): raise ie.Bad('original payload blocks changed')
    digest=content_hash(cf,raw,es)
    if digest!=plan['sha256_preview']: raise ie.Bad('recovered content hash mismatch')
    check_directory(cf,newino,row['name'])
    return dict(original_inode=plan['inode'],recovered_inode=newino,sequence=plan['sequence'],name='/'+row['name'],size=plan['size'],candidate_sha256=digest,expected_sha256_verified=row.get('expected_sha256') is not None,physical_mappings_unchanged=True)


def simulate_batch(image,journal,rows,output,max_image_bytes=256*1024**2,allow_no_fsck=False,clone_mode='copy'):
    import fcntl
    validate_batch(rows)
    if clone_mode not in ('copy','reflink'): raise ie.Bad('invalid clone mode')
    if not Path('/proc/self/fd').is_dir(): raise ie.Bad('Linux /proc/self/fd required')
    output=Path(output).absolute(); parent=output.parent
    if os.path.lexists(output): raise ie.Bad('output already exists')
    if not parent.is_dir(): raise ie.Bad('output parent must exist')
    if max_image_bytes<=0: raise ie.Bad('positive image limit required')
    gcc=shutil.which('gcc'); fsck=shutil.which('e2fsck')
    if not gcc: raise ie.Bad('gcc and libext2fs development headers required')
    if not fsck and not allow_no_fsck: raise ie.Bad('e2fsck unavailable; install e2fsprogs or explicitly use --allow-no-fsck for an unvalidated experiment')
    with ExitStack() as stack:
        r=stack.enter_context(ie.Reader(image)); fs=ie.FS(r)
        if r.size>max_image_bytes: raise ie.Bad('image exceeds explicit image size limit')
        if not fs.clean or not fs.csum or fs.compat & ~0x3c or fs.ro & ~0x47f: raise ie.Bad('unsupported/unclean filesystem for simulation')
        source=stack.enter_context(ie.Reader(journal)) if journal else ie.InternalJournal(fs)
        j=ie.Journal(fs,source).scan(); plans=preflight(fs,j,rows,max_image_bytes)
        source_path=Path(__file__).resolve().parent/'native'/'simulate_batch.c'
        with tempfile.TemporaryDirectory(prefix='.ext4-sim-',dir=parent) as td:
            td=Path(td); clone=td/'clone.img'; exe=td/'relink'
            run([gcc,'-Wall','-Wextra','-Werror','-O2',str(source_path),'-o',str(exe),'-lext2fs','-lcom_err'])
            before=hashlib.sha256()
            with clone.open('xb') as f:
                if clone_mode=='reflink':
                    # No fallback: a multi-TB full copy must never be implicit.
                    try: fcntl.ioctl(f.fileno(),FICLONE,r.fd)
                    except OSError as e: raise ie.Bad('reflink unavailable; no full-copy fallback: '+str(e)) from e
                for off in range(0,r.size,1024*1024):
                    data=r.read(off,min(1024*1024,r.size-off)); before.update(data)
                    if clone_mode=='copy': f.write(data)
                f.flush(); os.fsync(f.fileno())
            r.unchanged()
            if journal: source.unchanged()
            # Establish the clone is byte-for-byte identical before any mutation.
            with ie.Reader(clone) as cr:
                if cr.size!=r.size: raise ie.Bad('clone size mismatch')
                for off in range(0,r.size,1024*1024):
                    n=min(1024*1024,r.size-off)
                    if r.read(off,n)!=cr.read(off,n): raise ie.Bad('clone content mismatch')
                cr.unchanged()
            r.unchanged()
            fsck_before=run([fsck,'-fn',str(clone)]) if fsck else None
            lines=[str(len(plans))]
            for row,plan in plans:
                lines.append('%d %d %d %d %s'%(plan['inode'],plan['generation'],plan['size'],len(plan['extents']),row['name'].encode('utf-8').hex()))
                lines.extend('%d %d %d %d'%(e['logical_block'],e['physical_block'],e['blocks'],e['unwritten']) for e in plan['extents'])
            fd=os.open(clone,os.O_RDWR|os.O_NOFOLLOW)
            try:
                newinos=list(map(int,run([str(exe),str(fd)],input='\n'.join(lines)+'\n',pass_fds=(fd,)).split())); os.fsync(fd)
            finally: os.close(fd)
            if len(newinos)!=len(plans) or len(set(newinos))!=len(plans): raise ie.Bad('native result count or identity mismatch')
            fsck_after=run([fsck,'-fn',str(clone)]) if fsck else None
            with ie.Reader(clone) as cr:
                cf=ie.FS(cr)
                if cf.uuid!=fs.uuid or not cf.clean: raise ie.Bad('recovered filesystem identity/state mismatch')
                files=[verify_item(r,fs,cr,cf,row,plan,ino) for (row,plan),ino in zip(plans,newinos)]
                cr.unchanged()
            after=hashlib.sha256(); result_hash=hashlib.sha256(); changes=[]; changed=0
            with ie.Reader(clone) as cr:
                for off in range(0,r.size,1024*1024):
                    n=min(1024*1024,r.size-off); a=r.read(off,n); b=cr.read(off,n)
                    after.update(a); result_hash.update(b)
                    if a==b: continue
                    for i in range(0,n,fs.bs):
                        x,y=a[i:i+fs.bs],b[i:i+fs.bs]
                        if x==y: continue
                        blk=(off+i)//fs.bs
                        if blk>=fs.blocks: raise ie.Bad('write outside ext4 filesystem')
                        changed+=1
                        if len(changes)<4096: changes.append(dict(block=blk,before_sha256=hashlib.sha256(x).hexdigest(),after_sha256=hashlib.sha256(y).hexdigest()))
                cr.unchanged()
            r.unchanged()
            if before.digest()!=after.digest(): raise ie.Bad('source image changed')
            if journal: source.unchanged()
            os.link(clone,output); os.unlink(clone)
            return dict(output=str(output),status='fsck_clean_clone' if fsck else 'experimental_clone_without_fsck',clone_mode=clone_mode,files=files,file_count=len(files),logical_bytes=sum(x['size'] for x in files),source_sha256=before.hexdigest(),output_sha256=result_hash.hexdigest(),changed_filesystem_blocks=changed,block_delta=changes,block_delta_truncated=changed>len(changes),source_unchanged=True,fsck_before=fsck_before,fsck_after=fsck_after,attributes='new regular files 0600; new directories use 0700; original metadata/ACL not restored',note='Candidate hashes are current bytes; only trusted independent hashes establish historical matches. Reflink still reads the entire image for audit. Never apply to live devices.')


def simulate(image,journal,ino,seq,output,name,max_image_bytes=256*1024**2,allow_no_fsck=False,expected_sha256=None,clone_mode='copy'):
    result=simulate_batch(image,journal,[dict(inode=ino,sequence=seq,name=name,expected_sha256=expected_sha256)],output,max_image_bytes,allow_no_fsck,clone_mode)
    result.update(result['files'][0]); return result
