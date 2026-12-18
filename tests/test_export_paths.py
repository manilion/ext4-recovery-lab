import hashlib, json, pathlib, shutil, subprocess, sys, tempfile, unittest
from test_image_engine import make_journal, ROOT, BS
from ext4_recovery import image_engine as ie, exporter, path_history

class ExportPaths(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp=tempfile.TemporaryDirectory(); cls.addClassCleanup(cls.tmp.cleanup)
        cls.dir=pathlib.Path(cls.tmp.name); cls.exe=cls.dir/'fixture'
        if not shutil.which('gcc'): raise unittest.SkipTest('gcc required')
        p=subprocess.run(['gcc',str(ROOT/'tests/make_fixture.c'),'-o',str(cls.exe),'-lext2fs','-lcom_err'],capture_output=True,text=True)
        if p.returncode: raise unittest.SkipTest(p.stderr)
        cls.img=cls.dir/'names.img'; old=cls.dir/'names.old'; cls.j=cls.dir/'names.journal'
        cls.ino,b,child=map(int,subprocess.check_output([str(cls.exe),str(cls.img),str(old),'names'],text=True).split())
        data=old.read_bytes(); make_journal(cls.j,data[:BS],b,extra=[(child,data[BS:])]); cls.before=hashlib.sha256(cls.img.read_bytes()).digest()
    def cli(self,*args):
        return subprocess.run([sys.executable,str(ROOT/'ext4-recovery'),*map(str,args)],capture_output=True,text=True)
    def export(self,out,*args):
        return self.cli('export',self.img,'--journal',self.j,'--inode',self.ino,'--sequence',50,'--output',out,*args)
    def tearDown(self): self.assertEqual(hashlib.sha256(self.img.read_bytes()).digest(),self.before)
    def test_exact_export(self):
        out=self.dir/'export.bin'; h=hashlib.sha256(b'X'*6000).hexdigest(); p=self.export(out,'--expected-sha256',h)
        self.assertEqual(p.returncode,0,p.stderr); self.assertEqual(out.read_bytes(),b'X'*6000); self.assertTrue(json.loads(p.stdout)['expected_sha256_verified']); self.assertEqual(out.stat().st_mode&0o777,0o600)
    def test_hash_failure_no_output(self):
        out=self.dir/'bad.bin'; p=self.export(out,'--expected-sha256','0'*64); self.assertNotEqual(p.returncode,0); self.assertFalse(out.exists())
    def test_existing_and_symlink(self):
        out=self.dir/'exists'; out.write_bytes(b'preserve'); self.assertNotEqual(self.export(out).returncode,0); self.assertEqual(out.read_bytes(),b'preserve')
        link=self.dir/'link'; link.symlink_to(self.img); self.assertNotEqual(self.export(link).returncode,0); self.assertTrue(link.is_symlink())
    def test_limit_no_output(self):
        out=self.dir/'limit'; self.assertNotEqual(self.export(out,'--max-bytes',5999).returncode,0); self.assertFalse(out.exists())
    def test_sparse_export(self):
        p=self.dir/'sparse.img'; old=p.with_suffix('.old'); j=p.with_suffix('.journal'); out=p.with_suffix('.out')
        ino,b,child=map(int,subprocess.check_output([str(self.exe),str(p),str(old),'sparse'],text=True).split()); raw=old.read_bytes(); make_journal(j,raw[:BS],b,extra=[(child,raw[BS:])]); before=hashlib.sha256(p.read_bytes()).digest()
        r=self.cli('export',p,'--journal',j,'--inode',ino,'--sequence',50,'--output',out); self.assertEqual(r.returncode,0,r.stderr); self.assertEqual(out.read_bytes(),(b'X'*BS+bytes(BS))*5+b'X'*BS); self.assertEqual(hashlib.sha256(p.read_bytes()).digest(),before)
    def test_path_evidence(self):
        r=self.cli('analyze','paths',self.img,'--journal',self.j,'--sequence',50,'--inode',self.ino)
        self.assertEqual(r.returncode,0,r.stderr); report=json.loads(r.stdout); self.assertEqual(len(report['paths']),1); e=report['paths'][0]; self.assertEqual(e['path'],'/fixture.txt'); self.assertEqual(e['generation'],12345); self.assertEqual(e['evidence'],'historical_live_inode_and_dirent')
    def test_missing_leaf_never_guessed(self):
        with ie.Reader(self.img) as r,ie.Reader(self.j) as q:
            fs=ie.FS(r); j=ie.Journal(fs,q).scan(); b,_=fs.inode_loc(2); j.tx[50]['tags']={k:v for k,v in j.tx[50]['tags'].items() if k==b}; report=path_history.paths_at(fs,j,50)
            self.assertFalse(report['paths']); self.assertTrue(report['issues'])
    def test_unknown_sequence(self):
        r=self.cli('analyze','paths',self.img,'--journal',self.j,'--sequence',99); self.assertNotEqual(r.returncode,0)
    def test_external_journal_index_cli(self):
        index=self.dir/'history.sqlite'
        p=self.cli('index','create',self.img,'--journal',self.j,'--output',index)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual(json.loads(p.stdout)['transaction_count'],1)
        p=self.cli('index','check-source',self.img,'--journal',self.j,'--index',index)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertTrue(json.loads(p.stdout)['source_matches'])
        with ie.Reader(self.img) as r: b,_=ie.FS(r).inode_loc(self.ino)
        p=self.cli('index','events',index,'--block',b)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual(json.loads(p.stdout)['rows'][0]['sequence'],50)
    def test_modern_journal_end_to_end(self):
        from test_modern_journal import fixture
        old=self.dir/'names.old'; raw=old.read_bytes()[:BS]
        with ie.Reader(self.img) as r: b,_=ie.FS(r).inode_loc(self.ino)
        for version in (2,3):
            with self.subTest(version=version):
                j=self.dir/('modern-%d.journal'%version); j.write_bytes(fixture(bs=BS,version=version,raw=raw,target=b))
                out=self.dir/('modern-%d.out'%version)
                r=self.cli('export',self.img,'--journal',j,'--inode',self.ino,'--sequence',123,'--output',out,'--expected-sha256',hashlib.sha256(b'X'*6000).hexdigest())
                self.assertEqual(r.returncode,0,r.stderr); self.assertEqual(out.read_bytes(),b'X'*6000)
