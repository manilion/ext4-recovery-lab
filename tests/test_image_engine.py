import hashlib, json, os, pathlib, shutil, struct, subprocess, sys, tempfile, unittest
from ext4_recovery.image_engine import FS, Reader, InternalJournal, Journal, Bad, crc32be, crc32c, discover, hash_preview, directory_history
ROOT=pathlib.Path(__file__).resolve().parents[1]
BS=4096; M=0xc03b3998; U=b'B'*16

def crc_reference(data,c=0xffffffff):
    # Independent slow reference implementation for synthetic fixture construction.
    for x in data:
        c^=x<<24
        for _ in range(8): c=((c<<1)&0xffffffff)^(0x04c11db7 if c&0x80000000 else 0)
    return c

def make_journal(path, data, target, seq=50, start=1, revoke=None, bad=False, uid=U, total=12, extra=()):
    BS=len(data)
    s=bytearray(BS); struct.pack_into('>IIIIII',s,0,M,4,0,BS,total,1); struct.pack_into('>II',s,24,(seq+1)&0xffffffff,0); struct.pack_into('>III',s,36,1,3,0); s[48:64]=uid
    d=bytearray(BS); struct.pack_into('>III',d,0,M,1,seq); struct.pack_into('>IHHI',d,12,target,0,0 if extra else 8,0); d[24:40]=uid
    for i,(b,payload) in enumerate(extra): struct.pack_into('>IHHI',d,40+i*12,b,0,2|(8 if i==len(extra)-1 else 0),0)
    c=bytearray(BS); struct.pack_into('>III',c,0,M,2,seq); c[12:14]=b'\1\4'; crc=crc_reference(data,crc_reference(d))
    for _,payload in extra: crc=crc_reference(payload,crc)
    struct.pack_into('>I',c,16,crc^(1 if bad else 0)); struct.pack_into('>QI',c,48,1700000000,0)
    blocks=[bytes(BS)]*total; blocks[0]=s; parts=[d,data]+[payload for _,payload in extra]+[c]
    if revoke is not None:
        r=bytearray(BS); struct.pack_into('>IIIIQ',r,0,M,5,seq,24,revoke); parts.insert(0,r)
    for part in parts:
        blocks[start]=part; start=1 if start+1==total else start+1
    path.write_bytes(b''.join(blocks))

class Checksums(unittest.TestCase):
    def test_crc_vectors(self):
        self.assertEqual(crc32be(b'123456789'),0x0376e6e7)
        self.assertEqual(crc32c(b'123456789')^0xffffffff,0xe3069283)
        self.assertEqual(crc32be(b'a'*BS),crc_reference(b'a'*BS))
        self.assertEqual(crc32be(b'b',crc32be(b'a')),crc_reference(b'ab'))
    def test_internal_journal_range_reads(self):
        from types import SimpleNamespace
        bs=1024
        class Memory:
            def __init__(self): self.calls=[]
            def read(self,off,n):
                self.calls.append((off,n))
                return b''.join(bytes([i])*bs for i in range(off//bs,(off+n)//bs))
        r=Memory()
        j=InternalJournal.__new__(InternalJournal)
        j.fs=SimpleNamespace(bs=bs,r=r); j.size=5*bs
        j.ranges=[(0,10,2,False),(2,20,3,False)]; j.starts=[0,2]
        self.assertEqual(j.read(bs,3*bs),bytes([11])*bs+bytes([20])*bs+bytes([21])*bs)
        self.assertEqual(r.calls,[(11*bs,bs),(20*bs,2*bs)])
        self.assertEqual(j.read(0,0),b'')
        for off,n in [(-bs,bs),(0,-bs),(1,bs),(0,1),(4*bs,2*bs)]:
            with self.assertRaises(Bad): j.read(off,n)
    def test_device_and_symlink(self):
        with self.assertRaises((Bad,OSError)): Reader('/dev/null')
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/'link'; p.symlink_to('/dev/null')
            with self.assertRaises((Bad,OSError)): Reader(p)

class RealExt4(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('gcc'): raise unittest.SkipTest('gcc/libext2fs development headers needed')
        cls.tmp=tempfile.TemporaryDirectory(); cls.root=pathlib.Path(cls.tmp.name); cls.addClassCleanup(cls.tmp.cleanup)
        cls.exe=cls.root/'make'
        r=subprocess.run(['gcc',str(ROOT/'tests/make_fixture.c'),'-o',str(cls.exe),'-lext2fs','-lcom_err'],capture_output=True,text=True)
        if r.returncode: raise unittest.SkipTest('libext2fs fixture compilation unavailable: '+r.stderr[-300:])
        cls.img=cls.root/'disk.img'; cls.old=cls.root/'old.bin'
        cls.ino,cls.block=map(int,subprocess.check_output([str(cls.exe),str(cls.img),str(cls.old)],text=True).split())
        cls.raw=cls.old.read_bytes(); cls.before=hashlib.sha256(cls.img.read_bytes()).digest()
    def journal(self, **kw):
        p=self.root/(self._testMethodName+'.bin'); make_journal(p,self.raw,self.block,**kw); return p
    def test_actual_deleted_inode_and_content(self):
        p=self.journal()
        with Reader(self.img) as r,Reader(p) as q:
            fs=FS(r); j=Journal(fs,q).scan(); report=discover(fs,j)
            self.assertEqual(len(report['candidates']),1)
            x=report['candidates'][0]; self.assertEqual(x['inode'],self.ino); self.assertEqual(x['size'],6000); self.assertEqual(x['allocated_blocks'],0); self.assertFalse(x['warnings'])
            self.assertEqual(hash_preview(fs,j,self.ino,50,6000)['sha256_preview'],hashlib.sha256(b'X'*6000).hexdigest())
            with self.assertRaises(Bad): hash_preview(fs,j,self.ino,50,5999)
            r.unchanged(); q.unchanged()
        self.assertEqual(hashlib.sha256(self.img.read_bytes()).digest(),self.before)
    def test_bad_commit_crc(self):
        with Reader(self.img) as r,Reader(self.journal(bad=True)) as q:
            j=Journal(FS(r),q).scan(); self.assertEqual(len(j.tx),0); self.assertGreater(j.rejected,0)
    def test_ring_wrap_and_sequence_wrap(self):
        with Reader(self.img) as r,Reader(self.journal(start=11,seq=0xffffffff)) as q:
            j=Journal(FS(r),q).scan(); self.assertIn(0xffffffff,j.tx); self.assertEqual(j.tx[0xffffffff]['end'],2)
    def test_revoke_prefix_across_wrap(self):
        with Reader(self.img) as r,Reader(self.journal(start=11,revoke=150)) as q:
            j=Journal(FS(r),q).scan(); self.assertEqual(j.tx[50]['revokes'],{150}); self.assertIsNone(j.historical(150,50))
    def test_revoke_tag_conflict(self):
        with Reader(self.img) as r,Reader(self.journal(revoke=self.block)) as q:
            self.assertEqual(len(Journal(FS(r),q).scan().tx),0)
    def test_wrong_journal_uuid(self):
        with Reader(self.img) as r,Reader(self.journal(uid=b'C'*16)) as q:
            with self.assertRaises(Bad): Journal(FS(r),q)
    def test_superblock_checksum(self):
        p=self.root/'damaged.img'; shutil.copyfile(self.img,p)
        with p.open('r+b') as f: f.seek(1024+104); f.write(b'Q')
        with Reader(p) as r:
            with self.assertRaises(Bad): FS(r)
    def test_current_inode_allocated(self):
        p=self.root/'live.img'; old=self.root/'live.old'; ino,b=map(int,subprocess.check_output([str(self.exe),str(p),str(old),'keep'],text=True).split()); jfile=self.root/'live.journal'; make_journal(jfile,old.read_bytes(),b)
        with Reader(p) as r,Reader(jfile) as q:
            fs=FS(r); j=Journal(fs,q).scan(); self.assertEqual(discover(fs,j)['candidates'],[])
    def test_current_block_allocated(self):
        p=self.root/'used.img'; old=self.root/'used.old'; ino,b=map(int,subprocess.check_output([str(self.exe),str(p),str(old),'used'],text=True).split()); jfile=self.root/'used.journal'; make_journal(jfile,old.read_bytes(),b)
        with Reader(p) as r,Reader(jfile) as q:
            fs=FS(r); j=Journal(fs,q).scan(); x=discover(fs,j)['candidates'][0]; self.assertEqual(x['allocated_blocks'],1); self.assertEqual(x['status'],'blocked')
            with self.assertRaises(Bad): hash_preview(fs,j,ino,50,6000)
    def test_internal_journal_mapping(self):
        p=self.root/'internal.img'; old=self.root/'internal.old'
        ino,b=map(int,subprocess.check_output([str(self.exe),str(p),str(old),'internal'],text=True).split()); jfile=self.root/'internal.journal'
        with Reader(p) as r:
            fs=FS(r); ij=InternalJournal(fs); ranges=ij.ranges; total=ij.size//BS
        make_journal(jfile,old.read_bytes(),b,total=total)
        # Inject synthetic transactions only into a disposable libext2fs fixture.
        with p.open('r+b') as out, jfile.open('rb') as src:
            for logical,physical,count,u in ranges:
                src.seek(logical*BS); out.seek(physical*BS); out.write(src.read(count*BS))
        with Reader(p) as r:
            fs=FS(r); j=Journal(fs,InternalJournal(fs)).scan(); self.assertIn(50,j.tx)
            self.assertEqual(hash_preview(fs,j,ino,50,6000)['sha256_preview'],hashlib.sha256(b'X'*6000).hexdigest())
    def test_multiple_block_sizes(self):
        for mode,bs in [('bs1',1024),('bs2',2048)]:
            with self.subTest(bs=bs):
                p=self.root/(mode+'.img'); old=self.root/(mode+'.old'); jfile=self.root/(mode+'.journal')
                ino,b=map(int,subprocess.check_output([str(self.exe),str(p),str(old),mode],text=True).split()); make_journal(jfile,old.read_bytes(),b)
                with Reader(p) as r,Reader(jfile) as q:
                    fs=FS(r); self.assertEqual(fs.bs,bs); j=Journal(fs,q).scan(); self.assertEqual(hash_preview(fs,j,ino,50,6000)['sha256_preview'],hashlib.sha256(b'X'*6000).hexdigest())
    def test_real_external_extent_node_and_sparse_data(self):
        p=self.root/'sparse.img'; old=self.root/'sparse.old'; jfile=self.root/'sparse.journal'
        ino,b,child=map(int,subprocess.check_output([str(self.exe),str(p),str(old),'sparse'],text=True).split())
        raw=old.read_bytes(); self.assertEqual(len(raw),2*BS); make_journal(jfile,raw[:BS],b,extra=[(child,raw[BS:])])
        with Reader(p) as r,Reader(jfile) as q:
            fs=FS(r); j=Journal(fs,q).scan(); x=hash_preview(fs,j,ino,50,11*BS); self.assertEqual(x['hole_bytes'],5*BS); self.assertEqual(len(x['extents']),6)
            self.assertEqual(x['sha256_preview'],hashlib.sha256((b'X'*BS+bytes(BS))*5+b'X'*BS).hexdigest())
        missing=self.root/'missing-child.journal'; make_journal(missing,raw[:BS],b)
        with Reader(p) as r,Reader(missing) as q:
            fs=FS(r); j=Journal(fs,q).scan(); self.assertFalse(discover(fs,j)['candidates'])
    def test_historical_directory_leaf(self):
        p=self.root/'names.img'; old=self.root/'names.old'; jfile=self.root/'names.journal'
        ino,b,child=map(int,subprocess.check_output([str(self.exe),str(p),str(old),'names'],text=True).split())
        raw=old.read_bytes(); make_journal(jfile,raw[:BS],b,extra=[(child,raw[BS:])])
        with Reader(p) as r,Reader(jfile) as q:
            fs=FS(r); j=Journal(fs,q).scan(); entries=directory_history(fs,j,2,50)['entries']; self.assertIn((ino,'fixture.txt'),[(e['inode'],e['name']) for e in entries])
        corrupted=bytearray(raw[BS:]); corrupted[9]^=1; bad=self.root/'bad-dir.journal'; make_journal(bad,raw[:BS],b,extra=[(child,corrupted)])
        with Reader(p) as r,Reader(bad) as q:
            fs=FS(r); j=Journal(fs,q).scan(); report=directory_history(fs,j,2,50); self.assertFalse(report['entries']); self.assertTrue(report['rejected_blocks'])
    def test_legacy_group_descriptor_checksum(self):
        p=self.root/'legacy.img'; old=self.root/'legacy.old'; jfile=self.root/'legacy.journal'
        ino,b=map(int,subprocess.check_output([str(self.exe),str(p),str(old),'legacy'],text=True).split()); make_journal(jfile,old.read_bytes(),b)
        with Reader(p) as r,Reader(jfile) as q:
            fs=FS(r); self.assertFalse(fs.csum); j=Journal(fs,q).scan(); x=discover(fs,j)['candidates'][0]; self.assertEqual(x['status'],'blocked'); self.assertIn('inode/bitmap/extent checksums unavailable (legacy metadata)',x['warnings'])
    def test_cli_end_to_end(self):
        p=self.journal(); cmd=[sys.executable,str(ROOT/'ext4-recovery'),'plan','image',str(self.img),'--journal',str(p)]
        result=subprocess.run(cmd,capture_output=True,text=True); self.assertEqual(result.returncode,0,result.stderr); self.assertEqual(len(json.loads(result.stdout)['candidates']),1)

if __name__=='__main__': unittest.main()
