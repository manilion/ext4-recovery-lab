import hashlib, json, pathlib, shutil, subprocess, sys, tempfile, unittest
from test_image_engine import make_journal, BS, ROOT
from ext4_recovery import image_engine as ie

class Simulator(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('gcc'): raise unittest.SkipTest('gcc required')
        cls.tmp=tempfile.TemporaryDirectory(); cls.addClassCleanup(cls.tmp.cleanup); cls.dir=pathlib.Path(cls.tmp.name); cls.exe=cls.dir/'make'
        p=subprocess.run(['gcc',str(ROOT/'tests/make_fixture.c'),'-o',str(cls.exe),'-lext2fs','-lcom_err'],capture_output=True,text=True)
        if p.returncode: raise unittest.SkipTest(p.stderr)
    def fixture(self,mode):
        p=self.dir/(self._testMethodName+mode+'.img'); old=p.with_suffix('.old'); j=p.with_suffix('.journal')
        vals=list(map(int,subprocess.check_output([str(self.exe),str(p),str(old),mode],text=True).split())); ino,b=vals[:2]; raw=old.read_bytes()
        bs={'bs1':1024,'bs2':2048}.get(mode,4096)
        make_journal(j,raw[:bs],b,extra=[(vals[2],raw[bs:])] if len(vals)>2 else [])
        return p,j,ino
    def cli(self,p,j,ino,out,*args):
        return subprocess.run([sys.executable,str(ROOT/'ext4-recovery'),'simulate',str(p),'--journal',str(j),'--inode',str(ino),'--sequence','50','--name','recovered.txt','--output',str(out),'--allow-no-fsck',*args],capture_output=True,text=True)
    def test_regular(self):
        p,j,ino=self.fixture('names'); out=p.with_suffix('.out'); before=hashlib.sha256(p.read_bytes()).digest(); r=self.cli(p,j,ino,out); self.assertEqual(r.returncode,0,r.stderr); x=json.loads(r.stdout)
        self.assertEqual(x['candidate_sha256'],hashlib.sha256(b'X'*6000).hexdigest()); self.assertTrue(x['physical_mappings_unchanged']); self.assertEqual(hashlib.sha256(p.read_bytes()).digest(),before)
        self.assertTrue(out.is_file()); self.assertGreater(x['changed_filesystem_blocks'],0); self.assertEqual(x['output_sha256'],hashlib.sha256(out.read_bytes()).hexdigest())
        self.assertEqual(x['changed_filesystem_blocks'],len(x['block_delta']))
    def test_sparse_depth_one(self):
        p,j,ino=self.fixture('sparse'); out=p.with_suffix('.out'); r=self.cli(p,j,ino,out); self.assertEqual(r.returncode,0,r.stderr); x=json.loads(r.stdout)
        self.assertEqual(x['candidate_sha256'],hashlib.sha256((b'X'*BS+bytes(BS))*5+b'X'*BS).hexdigest()); self.assertTrue(x['physical_mappings_unchanged'])
        with ie.Reader(out) as f:
            fs=ie.FS(f); raw=fs.inode(x['recovered_inode']); self.assertEqual(ie.le16(raw,46),1)
    def test_reject_used(self):
        p,j,ino=self.fixture('used'); out=p.with_suffix('.out'); r=self.cli(p,j,ino,out); self.assertNotEqual(r.returncode,0); self.assertFalse(out.exists())
    def test_reject_live_inode(self):
        p,j,ino=self.fixture('keep'); out=p.with_suffix('.out'); r=self.cli(p,j,ino,out); self.assertNotEqual(r.returncode,0); self.assertFalse(out.exists())
    def test_no_overwrite(self):
        p,j,ino=self.fixture('names'); out=p.with_suffix('.out'); out.write_bytes(b'keep'); r=self.cli(p,j,ino,out); self.assertNotEqual(r.returncode,0); self.assertEqual(out.read_bytes(),b'keep')
        r=self.cli(p,j,ino,p); self.assertNotEqual(r.returncode,0)
    def test_reject_device(self):
        p,j,ino=self.fixture('names'); out=p.with_suffix('.out'); r=self.cli('/dev/null',j,ino,out); self.assertNotEqual(r.returncode,0); self.assertFalse(out.exists())
    def test_size_cap(self):
        p,j,ino=self.fixture('names'); out=p.with_suffix('.out'); r=self.cli(p,j,ino,out,'--max-image-bytes','1024'); self.assertNotEqual(r.returncode,0); self.assertFalse(out.exists())
    def test_reject_bad_name(self):
        p,j,ino=self.fixture('names'); out=p.with_suffix('.out'); r=self.cli(p,j,ino,out,'--name','../../evil'); self.assertNotEqual(r.returncode,0); self.assertFalse(out.exists())

    def test_block_sizes(self):
        for mode in ('bs1','bs2'):
            with self.subTest(mode=mode):
                p,j,ino=self.fixture(mode); out=p.with_suffix('.out'); r=self.cli(p,j,ino,out); self.assertEqual(r.returncode,0,r.stderr); self.assertEqual(json.loads(r.stdout)['candidate_sha256'],hashlib.sha256(b'X'*6000).hexdigest())
    def test_expected_hash(self):
        p,j,ino=self.fixture('names'); out=p.with_suffix('.out'); r=self.cli(p,j,ino,out,'--expected-sha256','0'*64); self.assertNotEqual(r.returncode,0); self.assertFalse(out.exists())
        r=self.cli(p,j,ino,out,'--expected-sha256',hashlib.sha256(b'X'*6000).hexdigest()); self.assertEqual(r.returncode,0,r.stderr); self.assertTrue(json.loads(r.stdout)['expected_sha256_verified'])
    def test_existing_symlink(self):
        p,j,ino=self.fixture('names'); out=p.with_suffix('.out'); out.symlink_to(p); before=hashlib.sha256(p.read_bytes()).hexdigest(); r=self.cli(p,j,ino,out); self.assertNotEqual(r.returncode,0); self.assertTrue(out.is_symlink()); self.assertEqual(hashlib.sha256(p.read_bytes()).hexdigest(),before)
    def test_default_fsck_gate(self):
        if shutil.which('e2fsck'): self.skipTest('e2fsck available; no missing-tool gate needed')
        p,j,ino=self.fixture('names'); out=p.with_suffix('.out'); args=[sys.executable,str(ROOT/'ext4-recovery'),'simulate',str(p),'--journal',str(j),'--inode',str(ino),'--sequence','50','--name','recovered.txt','--output',str(out)]
        r=subprocess.run(args,capture_output=True,text=True); self.assertNotEqual(r.returncode,0); self.assertIn('e2fsck unavailable',r.stderr); self.assertFalse(out.exists())
    def test_existing_directory_and_symlink(self):
        for mode,name,success in [('existingdir','existing/file.bin',True),('symlink','alias/file.bin',False)]:
            with self.subTest(mode=mode):
                p,j,ino=self.fixture(mode); out=p.with_suffix('.out'); before=hashlib.sha256(p.read_bytes()).digest()
                r=self.cli(p,j,ino,out,'--name',name)
                self.assertEqual(r.returncode==0,success,r.stderr)
                self.assertEqual(out.exists(),success); self.assertEqual(hashlib.sha256(p.read_bytes()).digest(),before)
                if not success: self.assertIn('not a directory',r.stderr)
    def test_nonempty_journal_not_safe_for_recovery(self):
        import struct
        p,j,ino=self.fixture('names'); out=p.with_suffix('.out')
        with j.open('r+b') as f: f.seek(28); f.write(struct.pack('>I',1))
        r=self.cli(p,j,ino,out); self.assertNotEqual(r.returncode,0); self.assertFalse(out.exists())
