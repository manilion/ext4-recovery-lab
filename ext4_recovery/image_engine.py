"""Read-only ext4/JBD2 research engine. Inputs are offline regular-file images.
No replay, mount, device access or original-image writes. All results candidates.
"""
import os, stat, struct, uuid, functools, bisect, zlib
from collections import defaultdict, OrderedDict
from .metadata import parse_node, le16, le32

MAGIC = 0xc03b3998
class Bad(ValueError): pass

def be32(b,p): return struct.unpack_from('>I',b,p)[0]
def crc_table(poly, reflected):
    out=[]
    for i in range(256):
        c=i if reflected else i<<24
        for _ in range(8):
            c=((c>>1) ^ (poly if c&1 else 0)) if reflected else (((c<<1)&0xffffffff) ^ (poly if c&0x80000000 else 0))
        out.append(c)
    return out
_REVERSE=bytes(int(format(x, "08b")[::-1],2) for x in range(256))
_C32C=crc_table(0x82f63b78,True)
def crc32be(data,c=0xffffffff):
    # Reflect bits to use the standard-library C CRC32 implementation.
    seed=int.from_bytes(c.to_bytes(4,"big").translate(_REVERSE),"little") ^ 0xffffffff
    v=zlib.crc32(bytes(data).translate(_REVERSE),seed)^0xffffffff
    return int.from_bytes(v.to_bytes(4,"big").translate(_REVERSE),"little")

def crc32c(data,c=0xffffffff):
    for x in data: c=(c>>8)^_C32C[(c^x)&255]
    return c

def crc16(data,c=0xffff):
    for x in data:
        c^=x
        for _ in range(8): c=(c>>1)^(0xa001 if c&1 else 0)
    return c

class Reader:
    def __init__(self,path):
        self.fd=os.open(path,os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
        self.initial=os.fstat(self.fd)
        if not stat.S_ISREG(self.initial.st_mode):
            self.close(); raise Bad('only regular offline images are accepted')
        self.size=self.initial.st_size
    def read(self,off,n):
        if off<0 or n<0 or off+n>self.size: raise Bad('read outside image')
        b=os.pread(self.fd,n,off)
        if len(b)!=n: raise Bad('short read')
        return b
    def unchanged(self):
        s=os.fstat(self.fd)
        if (s.st_size,s.st_mtime_ns,s.st_ctime_ns)!=(self.initial.st_size,self.initial.st_mtime_ns,self.initial.st_ctime_ns): raise Bad('source changed during analysis')
    def close(self):
        os.close(self.fd)
    def __enter__(self): return self
    def __exit__(self,*args): self.close()

class FS:
    def __init__(self,r):
        self.r=r; s=r.read(1024,1024)
        if le16(s,56)!=0xef53: raise Bad('not an ext filesystem')
        log=le32(s,24)
        if log>2: raise Bad('only 1/2/4 KiB blocks supported')
        self.bs=1024<<log; self.inc=le32(s,96); self.ro=le32(s,100); self.compat=le32(s,92)
        # Supported layout features only: filetype, recovery flag, extents, 64bit,
        # flex_bg, checksum seed; no meta_bg, inline, encryption, external journal etc.
        if self.inc & ~0x22c6 or not self.inc&0x40: raise Bad('unsupported incompatible features: %#x'%self.inc)
        if self.ro & ~0x47f or self.ro&0x200: raise Bad('unsupported read-only features: %#x'%self.ro)
        self.csum=bool(self.ro&0x400); self.uuid=s[104:120]
        if self.csum and (s[373]!=1 or crc32c(s[:1020])!=le32(s,1020)): raise Bad('superblock checksum mismatch/unsupported type')
        self.seed=le32(s,624) if self.inc&0x2000 else crc32c(self.uuid)
        self.blocks=le32(s,4)|((le32(s,336)<<32) if self.inc&0x80 else 0)
        self.first=le32(s,20); self.bpg=le32(s,32); self.ipg=le32(s,40); self.inodes=le32(s,0)
        self.isize=le16(s,88); self.ds=le16(s,254) if self.inc&0x80 else 32
        self.jino=le32(s,224); self.clean=bool(le16(s,58)&1) and not bool(le16(s,58)&2) and not bool(self.inc&4) and le32(s,232)==0
        if self.first!=(1 if self.bs==1024 else 0) or not 0<self.bpg<=self.bs*8 or not 0<self.ipg<=self.bs*8 or self.bpg%8 or self.ipg%8 or self.isize<128 or self.isize>self.bs or self.isize&(self.isize-1) or self.ds not in (32,64) or self.blocks*self.bs>r.size or self.blocks<=self.first: raise Bad('invalid filesystem geometry')
        self.ng=(self.blocks-self.first+self.bpg-1)//self.bpg
        if self.ng>1000000 or not 0<self.inodes<=self.ng*self.ipg: raise Bad('invalid group/inode count or analysis limit exceeded')
        self.gdt=r.read((self.first+1)*self.bs,self.ng*self.ds)
        self.tables=[]; self.table_ranges=[]; self.reserved=[]
        self.itlen=(self.ipg*self.isize+self.bs-1)//self.bs
        for g in range(self.ng):
            d=self.desc(g)
            if self.csum:
                z=d[:30]+b'\0\0'+d[32:]
                if crc32c(z,crc32c(struct.pack('<I',g),self.seed))&65535!=le16(d,30): raise Bad('group descriptor checksum mismatch: %d'%g)
            elif self.ro&0x10:
                if crc16(d[32:],crc16(d[:30],crc16(struct.pack('<I',g),crc16(self.uuid))))!=le16(d,30): raise Bad('legacy group descriptor checksum mismatch: %d'%g)
            bb,ib,it=[self.ptr(d,p) for p in (0,4,8)]
            for b,n in ((bb,1),(ib,1),(it,self.itlen)):
                if not self.first<=b<self.blocks or b==0 or b+n>self.blocks: raise Bad('invalid group metadata pointer')
                self.reserved.append((b,b+n))
            self.tables.append(it); self.table_ranges.append((it,it+self.itlen,g))
        self.table_ranges.sort(); self.table_starts=[a for a,_,_ in self.table_ranges]
        # Never treat group metadata as candidate data, even if a damaged bitmap says free.
        self.reserved.append((0,self.first+1+(len(self.gdt)+self.bs-1)//self.bs+le16(s,206)))
        # Backup superblock/GDT layout (meta_bg is rejected above).
        def power(g,k):
            while g>1 and g%k==0: g//=k
            return g==1
        gdtlen=(len(self.gdt)+self.bs-1)//self.bs
        backups={le32(s,588),le32(s,592)}
        for g in range(1,self.ng):
            has=(g in backups) if self.compat&0x200 else (not self.ro&1 or g==1 or any(power(g,k) for k in (3,5,7)))
            if has:
                start=self.first+g*self.bpg; end=start+1+gdtlen+le16(s,206)
                if end>self.blocks: raise Bad('backup metadata exceeds filesystem')
                self.reserved.append((start,end))
        self.reserved.sort()
        for (a,b),(c,d) in zip(self.reserved,self.reserved[1:]):
            if c<b: raise Bad('overlapping primary metadata regions')
        self.reserved_starts=[a for a,b in self.reserved]
    def desc(self,g): return self.gdt[g*self.ds:(g+1)*self.ds]
    def ptr(self,d,p): return le32(d,p)|((le32(d,p+32)<<32) if self.ds==64 else 0)
    def block(self,b):
        if not 0<=b<self.blocks: raise Bad('block outside filesystem')
        return self.r.read(b*self.bs,self.bs)
    def info(self): return dict(uuid=str(uuid.UUID(bytes=self.uuid)),block_size=self.bs,blocks=self.blocks,groups=self.ng,inodes=self.inodes,inode_size=self.isize,journal_inode=self.jino,clean_superblock=self.clean,metadata_checksum=self.csum,features=dict(compat=hex(self.compat),incompat=hex(self.inc),ro_compat=hex(self.ro)))
    @functools.lru_cache(maxsize=256)
    def bitmap(self,g,inode=False):
        d=self.desc(g)
        if le16(d,18)&(1 if inode else 2): return None
        b=self.block(self.ptr(d,4 if inode else 0)); n=(self.ipg if inode else self.bpg)//8
        if self.csum:
            lo=26 if inode else 24; hi=58 if inode else 56
            expected=le16(d,lo)|((le16(d,hi)<<16) if self.ds==64 else 0)
            mask=0xffffffff if self.ds==64 else 0xffff
            if crc32c(b[:n],self.seed)&mask!=expected: raise Bad('bitmap checksum mismatch group %d'%g)
        return int.from_bytes(b,'little')
    def inode_loc(self,ino):
        if not 1<=ino<=self.inodes: raise Bad('inode outside filesystem')
        g,i=divmod(ino-1,self.ipg); b,o=divmod(i*self.isize,self.bs)
        return self.tables[g]+b,o
    def inode(self,ino):
        b,o=self.inode_loc(ino); return self.block(b)[o:o+self.isize]
    def inode_alloc(self,ino):
        g,i=divmod(ino-1,self.ipg); v=self.bitmap(g,True)
        return None if v is None else bool(v>>i&1)
    def allocation(self,b,n):
        used=unknown=0
        if b<self.first or n<=0 or b+n>self.blocks: raise Bad('bad data range')
        while n:
            g,o=divmod(b-self.first,self.bpg); take=min(n,self.bpg-o); v=self.bitmap(g)
            if v is None: unknown+=take
            else: used+=bin((v>>o)&((1<<take)-1)).count('1')
            b+=take; n-=take
        return used,unknown
    def intersects_metadata(self,a,b):
        i=bisect.bisect_left(self.reserved_starts,b)-1
        return i>=0 and self.reserved[i][1]>a
    def inode_valid(self,ino,raw):
        if not self.csum: return True
        if len(raw)!=self.isize: return False
        z=bytearray(raw); low=le16(z,124); z[124:126]=b'\0\0'; mask=65535
        if len(z)>=132 and le16(z,128)>=4:
            low|=le16(z,130)<<16; z[130:132]=b'\0\0'; mask=0xffffffff
        seed=crc32c(struct.pack('<II',ino,le32(raw,100)),self.seed)
        return crc32c(z,seed)&mask==low

def inode_meta(raw):
    return dict(mode=le16(raw,0),size=le32(raw,4)|(le32(raw,108)<<32),dtime=le32(raw,20),links=le16(raw,26),flags=le32(raw,32),generation=le32(raw,100))

def extents(fs,ino,raw,lookup):
    m=inode_meta(raw)
    if not m['flags']&0x80000 or m['flags']&(0x10000000|0x40000000|0x800): raise Bad('not a supported extent inode')
    seen=set(); result=[]
    def walk(data,depth,lo,hi,root=False):
        if depth>5: raise Bad('extent depth exceeds limit')
        if not root and fs.csum:
            off=12+12*le16(data,4)
            if off+4>len(data): raise Bad('extent tail outside block')
            seed=crc32c(struct.pack('<II',ino,m['generation']),fs.seed)
            if crc32c(data[:off],seed)!=le32(data,off): raise Bad('extent node checksum mismatch')
        if root and depth==0 and le16(data,0)==0xf30a and le16(data,2)==0 and le16(data,4)==4: return
        rows=parse_node(data,depth,lo,hi,fs.blocks,root)
        if not depth: result.extend(rows); return
        for i,(l,b) in enumerate(rows):
            if b in seen or len(seen)>=100000: raise Bad('extent cycle or node limit')
            seen.add(b); child=lookup(b)
            if child is None: raise Bad('missing historical extent node %d'%b)
            walk(child,depth-1,l,rows[i+1][0] if i+1<len(rows) else hi)
    walk(raw[40:100],le16(raw,46),0,2**32,True)
    ranges=sorted((p,p+n) for l,p,n,u in result)
    for a,b in ranges:
        if fs.intersects_metadata(a,b): raise Bad('extent intersects primary filesystem metadata')
    if any(b>c for (a,b),(c,d) in zip(ranges,ranges[1:])): raise Bad('physical extent overlap')
    return result

class InternalJournal:
    def __init__(self,fs):
        if not fs.compat&4 or not fs.jino: raise Bad('no internal journal')
        raw=fs.inode(fs.jino)
        if not fs.inode_valid(fs.jino,raw): raise Bad('journal inode checksum mismatch')
        self.fs=fs; self.size=inode_meta(raw)['size']; self.ranges=extents(fs,fs.jino,raw,fs.block)
        pos=0
        for l,p,n,u in self.ranges:
            if l!=pos or u: raise Bad('journal has holes or unwritten extents')
            pos+=n
        if self.size%fs.bs or pos*fs.bs!=self.size: raise Bad('journal extent size mismatch')
        self.starts=[r[0] for r in self.ranges]
    def read(self,off,n):
        bs=self.fs.bs
        if off<0 or n<0 or off%bs or n%bs or off+n>self.size:
            raise Bad('invalid journal read')
        if not n: return b''
        l=off//bs; left=n//bs; chunks=[]
        while left:
            i=bisect.bisect_right(self.starts,l)-1
            if i<0: raise Bad('journal mapping gap')
            a,p,k,u=self.ranges[i]
            if u or not a<=l<a+k: raise Bad('journal mapping gap')
            take=min(left,a+k-l)
            chunks.append(self.fs.r.read((p+l-a)*bs,take*bs))
            l+=take; left-=take
        return b''.join(chunks)

class Journal:
    """JBD2 historical scan (v1 CRC32; v2/v3 CRC32C). Never replay.
    Modern checksums validate records, not completeness of retained history.
    Legacy revoke blocks have no checksum.
    """
    def __init__(self,fs,source):
        self.fs=fs; self.src=source; self.bs=fs.bs; s=source.read(0,self.bs)
        if struct.unpack_from('>II',s)!=(MAGIC,4): raise Bad('not a JBD2 v2 superblock')
        bs,self.total,self.first=struct.unpack_from('>III',s,12)
        self.seq,self.start=struct.unpack_from('>II',s,24); self.errno=be32(s,32)
        compat,inc,ro=struct.unpack_from('>III',s,36)
        self.uuid=s[48:64]; self.wide=bool(inc&2)
        if bs!=self.bs or not 1<=self.first<self.total<=2000000 or self.total*bs>source.size or (self.start and not self.first<=self.start<self.total): raise Bad('bad journal geometry or size limit')
        csum_features=inc&0x18
        self.checksum_version=0
        if compat==1 and csum_features==0: self.checksum_version=1
        elif compat==0 and csum_features==8: self.checksum_version=2
        elif compat==0 and csum_features==16: self.checksum_version=3
        if not self.checksum_version or inc&~0x1b or ro or self.uuid!=fs.uuid: raise Bad('unsupported journal features or UUID mismatch')
        self.seed=crc32c(self.uuid)
        if self.checksum_version>1:
            if s[80]!=4 or crc32c(s[:252]+bytes(4)+s[256:1024])!=be32(s,252): raise Bad('journal superblock checksum mismatch or unknown type')
        self.tx={}; self.index=defaultdict(list); self.revokes=defaultdict(list); self.rejected=0; self.rejection_reasons=defaultdict(int); self.rejection_examples=[]; self.ambiguous=set(); self._windows=OrderedDict(); self._chain_start={}; self._scanned=False
    def block(self,j):
        # Four 1 MiB logical windows: amortize small reads across scans,
        # descriptor/payload validation and subsequent historical lookups.
        # Inputs must remain immutable; caller's unchanged() checks still apply.
        if not 0<=j<self.total: raise Bad('journal block out of range')
        span=max(1,(1024*1024)//self.bs)
        key=j//span
        if key in self._windows:
            self._windows.move_to_end(key)
        else:
            start=key*span
            data=self.src.read(start*self.bs,min(span,self.total-start)*self.bs)
            self._windows[key]=data
            if len(self._windows)>4: self._windows.popitem(last=False)
        off=(j%span)*self.bs
        return self._windows[key][off:off+self.bs]
    def next(self,j): return self.first if j+1==self.total else j+1
    def tags(self,data):
        p=12; modern=self.checksum_version>1
        width=16 if self.checksum_version==3 else (12 if self.wide else 8)+(2 if self.checksum_version==2 else 0)
        limit=self.bs-(4 if modern else 0); tags=[]; have_uuid=False
        if modern: self.check_tail(data)
        while p+width<=limit:
            lo=be32(data,p)
            if self.checksum_version==3:
                flags,hi,checksum=struct.unpack_from('>III',data,p+4)
                if hi and not self.wide: raise Bad('nonzero high block without 64-bit feature')
            else:
                checksum,flags=struct.unpack_from('>HH',data,p+4); hi=be32(data,p+8) if self.wide else 0
            p+=width
            if flags&~15 or flags&4: raise Bad('unsupported tag flags')
            if not flags&2:
                if p+16>limit: raise Bad('truncated tag UUID')
                tag_uuid=data[p:p+16]
                # Linux commit.c copies journal->j_uuid here, which can remain
                # zero for an internal journal. The checksum seed instead comes
                # from the journal superblock UUID, already bound to fs.uuid.
                # Accept zero only with modern descriptor and payload checksums;
                # never accept an arbitrary nonmatching, nonzero UUID.
                if tag_uuid!=self.uuid and not (modern and tag_uuid==bytes(16)):
                    raise Bad('tag UUID mismatch: '+tag_uuid.hex())
                p+=16; have_uuid=True
            elif not have_uuid: raise Bad('first tag lacks UUID')
            b=lo|(hi<<32)
            if not 0<=b<self.fs.blocks: raise Bad('tag out of range')
            tags.append((b,flags,checksum))
            if flags&8: return tags
        raise Bad('descriptor lacks last tag')
    def check_tail(self,data):
        if crc32c(data[:-4]+bytes(4),self.seed)!=be32(data,self.bs-4): raise Bad('journal metadata block checksum mismatch')
    def transaction(self,j):
        first=j; magic,typ,seq=struct.unpack_from('>III',self.block(j)); crc=0xffffffff; tags={}; rev=set(); visited=set()
        while len(visited)<self.total-self.first:
            if j in visited: raise Bad('transaction wraps onto itself')
            data=self.block(j); visited.add(j); ma,ty,sq=struct.unpack_from('>III',data)
            if ma!=MAGIC or sq!=seq: raise Bad('broken transaction chain')
            if ty==1:
                if self.checksum_version==1: crc=crc32be(data,crc)
                j=self.next(j)
                for b,f,checksum in self.tags(data):
                    if j in visited or b in tags: raise Bad('duplicate journal location or tag')
                    payload=self.block(j); visited.add(j)
                    if self.checksum_version==1: crc=crc32be(payload,crc)
                    else:
                        got=crc32c(payload,crc32c(struct.pack('>I',seq),self.seed))
                        if self.checksum_version==2: got &= 0xffff
                        if got!=checksum: raise Bad('journal payload checksum mismatch')
                    if f&1 and payload[:4]!=bytes(4): raise Bad('invalid escaped journal payload')
                    tags[b]=(j,f); j=self.next(j)
                continue
            if ty==5:
                n=be32(data,12); width=8 if self.wide else 4
                if self.checksum_version>1: self.check_tail(data)
                if n<16 or n>self.bs-(4 if self.checksum_version>1 else 0) or (n-16)%width: raise Bad('invalid revoke length')
                for p in range(16,n,width):
                    b=int.from_bytes(data[p:p+width],'big')
                    if b>=self.fs.blocks: raise Bad('revoke outside filesystem')
                    rev.add(b)
            elif ty==2:
                if self.checksum_version==1:
                    if not tags or data[12:14]!=b'\x01\x04' or be32(data,16)!=crc: raise Bad('commit CRC32 mismatch')
                else:
                    if not (tags or rev) or data[12:14]!=bytes(2) or crc32c(data[:16]+bytes(4)+data[20:],self.seed)!=be32(data,16): raise Bad('commit CRC32C mismatch')
                sec,ns=struct.unpack_from('>QI',data,48)
                if ns>=1000000000 or sec>2**40 or rev.intersection(tags): raise Bad('invalid commit/revoke combination')
                return dict(seq=seq,start=first,end=j,next=self.next(j),commit_sec=sec,commit_nsec=ns,tags=tags,revokes=rev),visited
            else: raise Bad('unsupported transaction block')
            j=self.next(j)
        raise Bad('unterminated transaction')
    def scan(self):
        # CRC v1 covers descriptor/data, but not revokes. A valid suffix can omit
        # leading revoke records, especially across ring wrap. Compare candidates
        # sharing a commit, keeping only a strictly longer physical chain.
        if self._scanned: raise Bad("journal scan already performed")
        occupied=set(); chains={}; failed=set()
        for pos in range(self.first,self.total):
            if pos in occupied: continue
            ma,ty,sq=struct.unpack_from('>III',self.block(pos))
            if ma!=MAGIC or ty not in (1,5): continue
            # A leading run of revoke blocks can be checked separately. For a
            # descriptor after a wrap, look backward at possible revoke prefix.
            j=pos; prefix=set()
            while len(prefix)<self.total-self.first-1:
                prev=self.total-1 if j==self.first else j-1
                if struct.unpack_from('>III',self.block(prev))!=(MAGIC,5,sq): break
                if prev in prefix: break
                prefix.add(prev); j=prev
            try: t,visited=self.transaction(j)
            except Bad as exc:
                reason=str(exc)
                self.rejected+=1; self.rejection_reasons[reason]+=1; failed.add(sq)
                if len(self.rejection_examples)<32:
                    self.rejection_examples.append(dict(position=pos, start=j, sequence=sq, reason=reason))
                continue
            if sq in self.ambiguous: continue
            if sq in chains:
                old,seen=chains[sq]
                if old['end']==t['end'] and visited<=seen: continue
                if old['end']!=t['end'] or not seen<visited:
                    self.ambiguous.add(sq); chains.pop(sq,None); continue
            chains[sq]=(t,visited); occupied.update(visited)
        # Modern commit checksums do not bind every preceding descriptor. Do not
        # publish a surviving suffix if another recognized start of that sequence failed.
        if self.checksum_version>1:
            self.ambiguous.update(failed.intersection(chains))
            for seq in failed: chains.pop(seq,None)
        self.tx={s:t for s,(t,_) in chains.items()}
        # Independent sequences cannot claim the same physical journal block.
        owners={}; conflicts=set()
        for seq,(_,blocks) in chains.items():
            for b in blocks:
                if b in owners and owners[b]!=seq: conflicts.update((seq,owners[b]))
                owners[b]=seq
        for seq in conflicts: self.ambiguous.add(seq); self.tx.pop(seq,None)
        self._build_history_index()
        self._scanned=True
        return self
    def _build_history_index(self):
        # Find the first sequence of each physically contiguous chain. Numeric
        # sequence adjacency alone is insufficient across overwritten ring gaps.
        # A full 2**32-sequence cycle is impossible under the journal size cap.
        for seq,t in self.tx.items():
            prev=self.tx.get((seq-1)&0xffffffff)
            if prev is not None and prev['next']==t['start']: continue
            cur=seq
            while cur not in self._chain_start:
                self._chain_start[cur]=seq
                nex=(cur+1)&0xffffffff
                if nex not in self.tx or self.tx[cur]['next']!=self.tx[nex]['start']: break
                cur=nex
        if len(self._chain_start)!=len(self.tx): raise Bad('invalid journal sequence chain')
        # Sort by unsigned numeric sequence for binary searches; modular
        # distance and chain start below prevent crossing wrap/gaps incorrectly.
        for seq,t in self.tx.items():
            for b in t['tags']: self.index[b].append(seq)
            for b in t['revokes']: self.revokes[b].append(seq)
        for events in (self.index,self.revokes):
            for seqs in events.values(): seqs.sort()
    def payload(self,b,s):
        j,f=self.tx[s]['tags'][b]; d=self.block(j)
        return struct.pack('>I',MAGIC)+d[4:] if f&1 else d
    def historical(self,b,s):
        # Find the nearest previous tag/revoke in the same contiguous chain.
        # No current-disk fallback and no crossing an ambiguous or missing
        # transaction. O(log events_for_block) instead of O(transactions).
        first=self._chain_start.get(s)
        if first is None: return None
        reach=(s-first)&0xffffffff
        def nearest(seqs):
            if not seqs: return None
            i=bisect.bisect_right(seqs,s)
            # Negative index intentionally selects the highest sequence after wrap.
            v=seqs[i-1]
            d=(s-v)&0xffffffff
            return (d,v) if d<=reach else None
        tag=nearest(self.index.get(b))
        revoke=nearest(self.revokes.get(b))
        if tag is None or (revoke is not None and revoke[0]<=tag[0]): return None
        # Transaction records are immutable after scan. Fail closed if a caller
        # has nevertheless removed a tag (e.g. test fault injection).
        return self.payload(b,tag[1]) if b in self.tx[tag[1]]['tags'] else None
    def report(self):
        return dict(checksum={1:'legacy_crc32_v1',2:'crc32c_v2',3:'crc32c_v3'}[self.checksum_version],historical_completeness='not_guaranteed',head_sequence=self.seq,start=self.start,journal_errno=self.errno,rejected_starts=self.rejected,rejection_reasons=dict(self.rejection_reasons),rejection_examples=self.rejection_examples,ambiguous_sequences=sorted(self.ambiguous),transactions=[dict({k:v for k,v in t.items() if k not in ('tags','revokes')},blocks=len(t['tags']),revoked=len(t['revokes'])) for t in self.tx.values()])

def candidate(fs,j,ino,seq,raw=None):
    if ino<11 or ino==fs.jino: raise Bad('reserved inode')
    b,o=fs.inode_loc(ino)
    if seq not in j.tx or b not in j.tx[seq]['tags']: raise Bad('no exact committed inode table version')
    raw=j.payload(b,seq)[o:o+fs.isize] if raw is None else raw
    old=inode_meta(raw); now_raw=fs.inode(ino); now=inode_meta(now_raw)
    if not fs.inode_valid(ino,raw) or not fs.inode_valid(ino,now_raw): raise Bad('inode checksum mismatch')
    if old['mode']&0xf000!=0x8000 or old['dtime'] or not old['links'] or not old['size']: raise Bad('historical inode is not a live nonempty regular file')
    if fs.inode_alloc(ino) is not False or not now['dtime'] or now['links'] or old['generation']!=now['generation']: raise Bad('no matching free deleted inode; reused or unknown')
    if j.tx[seq]['commit_sec']>now['dtime']: raise Bad('historical commit after deletion time')
    es=extents(fs,ino,raw,lambda b:j.historical(b,seq)); eof=(old['size']+fs.bs-1)//fs.bs
    result=[]; mapped=0; used=unknown=0; warnings=[]
    for l,p,n,u in es:
        n=min(n,max(0,eof-l))
        if not n: continue
        a,k=fs.allocation(p,n); used+=a; unknown+=k
        mapped+=min(n*fs.bs,old['size']-l*fs.bs)
        result.append(dict(logical_block=l,physical_block=p,blocks=n,unwritten=u,allocated_blocks=a,unknown_blocks=k))
    if old['generation']==0: warnings.append('zero inode generation; reuse cannot be reliably excluded')
    if not fs.clean or j.start or j.errno: warnings.append('filesystem or journal not clean; unreplayed bitmaps may not reflect latest allocation')
    if used: warnings.append('some blocks currently allocated')
    if unknown: warnings.append('some allocation states unknown')
    if not fs.csum: warnings.append('inode/bitmap/extent checksums unavailable (legacy metadata)')
    # Detect possible same-transaction reallocation of journal-owned blocks even with damaged bitmap.
    if isinstance(j.src,InternalJournal):
        if any(e['physical_block']<p+n and p<e['physical_block']+e['blocks'] for e in result for l,p,n,u in j.src.ranges): warnings.append('candidate overlaps internal journal')
    return dict(inode=ino,generation=old['generation'],sequence=seq,commit_sec=j.tx[seq]['commit_sec'],dtime=now['dtime'],size=old['size'],mode=old['mode'],mapped_bytes=mapped,hole_bytes=old['size']-mapped,allocated_blocks=used,unknown_blocks=unknown,extents=result,warnings=warnings,status='blocked' if warnings else 'candidate_only',note='Free now does not prove never overwritten. Historical extent nodes and directory names may be incomplete.')

def discover(fs,j,limit=10000,only=None):
    if limit<=0 or limit>100000: raise Bad('limit must be 1..100000')
    found=[]; rejected=defaultdict(int); seen=set(); examined=0; truncated=False
    # Newest commit first, with physical journal sequence recorded, not silently resolving distinct mappings.
    for seq,t in sorted(j.tx.items(),key=lambda kv:(kv[1]['commit_sec'],kv[1]['commit_nsec']),reverse=True):
        for b in t['tags']:
            i=bisect.bisect_right(fs.table_starts,b)-1
            if i<0: continue
            start,end,g=fs.table_ranges[i]
            if b>=end: continue
            data=j.payload(b,seq)
            for o in range(0,fs.bs,fs.isize):
                slot=((b-start)*fs.bs+o)//fs.isize; ino=g*fs.ipg+slot+1
                if ino<11 or slot>=fs.ipg or ino>fs.inodes or (only is not None and ino!=only): continue
                raw=data[o:o+fs.isize]; m=inode_meta(raw)
                if m['mode']&0xf000!=0x8000 or m['dtime'] or not m['links'] or not m['size']: continue
                examined+=1
                try: r=candidate(fs,j,ino,seq,raw)
                except ValueError as e: rejected[str(e)]+=1; continue
                # retain distinct mapping/size/generation variants, even if repeated inode versions
                key=(ino,r['generation'],r['size'],tuple((e['logical_block'],e['physical_block'],e['blocks'],e['unwritten']) for e in r['extents']))
                if key in seen: continue
                seen.add(key); found.append(r)
                if len(found)>=limit: truncated=True; break
            if truncated: break
        if truncated: break
    by_inode=defaultdict(list); intervals=[]
    for i,r in enumerate(found):
        by_inode[r['inode']].append(i)
        for e in r['extents']: intervals.append((e['physical_block'],e['physical_block']+e['blocks'],i))
    for idx in by_inode.values():
        if len(idx)>1:
            for i in idx: found[i]['warnings'].append('multiple historical mappings for inode'); found[i]['status']='blocked'
    # Sweep: every interval that overlaps any other candidate is flagged; adjacent nonoverlap is fine.
    high=-1; owner=-1
    for a,b,i in sorted(intervals):
        if a<high and i!=owner:
            for k in (i,owner):
                if 'candidate physical overlap' not in found[k]['warnings']: found[k]['warnings'].append('candidate physical overlap'); found[k]['status']='blocked'
        if b>high: high,owner=b,i
    return dict(filesystem=fs.info(),journal=j.report(),examined_live_inode_versions=examined,rejected=dict(rejected),truncated=truncated,summary=dict(candidates=len(found),candidate_only=sum(r['status']=='candidate_only' for r in found),blocked=sum(r['status']=='blocked' for r in found),candidate_logical_bytes=sum(r['size'] for r in found)),candidates=found,note='Candidate assessment only; no recovery or source mutation. Not a complete search for all deleted files.')

def checked_candidate(fs,j,ino,seq,max_bytes):
    r=candidate(fs,j,ino,seq)
    if r['warnings']: raise Bad('preview blocked: '+'; '.join(r['warnings']))
    if max_bytes<=0 or r['size']>max_bytes: raise Bad('preview exceeds byte limit')
    return r

def content_chunks(fs,r):
    """Stream logical bytes, never read unwritten physical blocks or sparse holes."""
    pos=0; zero=bytes(1024*1024)
    def zeros(n):
        if n<0: raise Bad('overlapping logical ranges')
        while n:
            take=min(n,len(zero)); yield zero[:take]; n-=take
    for e in r['extents']:
        logical=e['logical_block']*fs.bs; size=min(e['blocks']*fs.bs,r['size']-logical)
        yield from zeros(logical-pos)
        if e['unwritten']: yield from zeros(size)
        else:
            off=e['physical_block']*fs.bs; left=size
            while left:
                n=min(left,1024*1024); yield fs.r.read(off,n); left-=n; off+=n
        pos=logical+size
    yield from zeros(r['size']-pos)

def hash_preview(fs,j,ino,seq,max_bytes):
    import hashlib
    r=checked_candidate(fs,j,ino,seq,max_bytes); h=hashlib.sha256()
    for chunk in content_chunks(fs,r): h.update(chunk)
    r['sha256_preview']=h.hexdigest(); r['note']='Hash of candidate bytes now, not verification against original content.'
    return r

def directory_history(fs,j,ino,seq,max_blocks=10000,slack=False):
    """Return verified directory-block candidates, never invent a full path.
    Only journal-resident directory data; no stale current block fallback.
    """
    from .metadata import entry
    if not fs.inc&2: raise Bad('filetype directory format required')
    if max_blocks<=0 or max_blocks>100000: raise Bad('max-blocks must be 1..100000')
    b,o=fs.inode_loc(ino); data=j.historical(b,seq)
    if data is None: raise Bad('no contiguous historical inode-table block')
    raw=data[o:o+fs.isize]; m=inode_meta(raw)
    if m['mode']&0xf000!=0x4000 or m['dtime'] or not m['links'] or not fs.inode_valid(ino,raw): raise Bad('not a valid historical live directory inode')
    es=extents(fs,ino,raw,lambda b:j.historical(b,seq)); end=(m['size']+fs.bs-1)//fs.bs
    seed=crc32c(struct.pack('<II',ino,m['generation']),fs.seed); records=[]; missing=[]; rejected=[]; scanned=0; truncated=False
    unmapped=[]; pos=0
    for l,p,n,u in es:
        if l>=end: break
        if l>pos: unmapped.append([pos,l])
        pos=min(end,l+n)
    if pos<end: unmapped.append([pos,end])
    for l,p,n,u in es:
        for k in range(min(n,max(0,end-l))):
            if scanned>=max_blocks: truncated=True; break
            scanned+=1; logical=l+k
            d=None if u else j.historical(p+k,seq)
            if d is None: missing.append(logical); continue
            # dx root/index and malformed/checksum-less blocks are rejected, not parsed as leaves.
            limit=fs.bs
            if fs.csum:
                tail=d[-12:]; limit-=12
                if tail[:8]!=b'\0\0\0\0\x0c\0\0\xde' or crc32c(d[:limit],seed)!=le32(tail,8):
                    rejected.append({'logical_block':logical,'reason':'not a checksum-valid leaf (may be HTree index)'})
                    continue
            elif m['flags']&0x1000:
                rejected.append({'logical_block':logical,'reason':'indexed directory without leaf checksum not supported'}); continue
            pos=0; chain=[]
            while pos<limit:
                e=entry(d,pos,limit)
                if e is None or e[0]>fs.inodes: break
                chain.append((pos,e)); pos+=e[1]
            if pos!=limit:
                rejected.append({'logical_block':logical,'reason':'invalid dirent chain'}); continue
            for off,(child,rec,nm,typ,name,need) in chain:
                def add(i,t,n,sl):
                    records.append(dict(inode=i,file_type=t,name_hex=n.hex(),name=n.decode('utf-8','backslashreplace'),logical_block=logical,slack_candidate=sl))
                if child: add(child,typ,name,False)
                if slack:
                    for so in range(off+(need if child else 8),off+rec-7,4):
                        e=entry(d,so,off+rec)
                        if e and 0<e[0]<=fs.inodes and e[2] and e[4] not in (b'.',b'..'): add(e[0],e[3],e[4],True)
        if truncated: break
    return dict(directory_inode=ino,generation=m['generation'],sequence=seq,scanned_blocks=scanned,missing_logical_blocks=missing,unmapped_logical_ranges=unmapped,rejected_blocks=rejected,truncated=truncated,metadata_checksum=fs.csum,entries=records,note='Historical directory entry candidates only. Names do not store inode generation; slack is unverified. HTree index blocks and missing journal versions are not reconstructed.')
