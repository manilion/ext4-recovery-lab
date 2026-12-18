import errno, hashlib, json, os, pathlib, shutil, subprocess, sys, tempfile, unittest
from unittest.mock import patch
from test_image_engine import make_journal, BS, ROOT
from ext4_recovery import image_engine as ie, simulator

class Batch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not shutil.which('gcc'): raise unittest.SkipTest('gcc required')
        cls.tmp=tempfile.TemporaryDirectory(); cls.addClassCleanup(cls.tmp.cleanup); cls.dir=pathlib.Path(cls.tmp.name); cls.exe=cls.dir/'make'; cls.native=cls.dir/'batch'
        for src,exe in [('tests/make_fixture.c',cls.exe),('ext4_recovery/native/simulate_batch.c',cls.native)]:
            p=subprocess.run(['gcc',str(ROOT/src),'-o',str(exe),'-lext2fs','-lcom_err'],capture_output=True,text=True)
            if p.returncode: raise RuntimeError(p.stderr)
        cls.img=cls.dir/'batch.img'; old=cls.dir/'batch.old'; cls.j=cls.dir/'batch.journal'
        a,b,blk,child=map(int,subprocess.check_output([str(cls.exe),str(cls.img),str(old),'batch-sparse'],text=True).split()); raw=old.read_bytes()
        make_journal(cls.j,raw[:BS],blk,extra=[(child,raw[BS:])]); cls.inos=[a,b]
        cls.before=hashlib.sha256(cls.img.read_bytes()).hexdigest()
        cls.rows=[dict(inode=a,sequence=50,name='first.bin',expected_sha256=hashlib.sha256((b'X'*BS+bytes(BS))*5+b'X'*BS).hexdigest()),dict(inode=b,sequence=50,name='second.bin',expected_sha256=hashlib.sha256(b'Y'*6000).hexdigest())]
    def out(self): return self.dir/(self._testMethodName+'.out')
    def unchanged(self): self.assertEqual(hashlib.sha256(self.img.read_bytes()).hexdigest(),self.before)
    def batch(self,rows=None,**kw): return simulator.simulate_batch(self.img,self.j,self.rows if rows is None else rows,self.out(),allow_no_fsck=True,**kw)
    def test_batch_payload_and_exact_inode(self):
        x=self.batch(); self.assertEqual(x['file_count'],2); self.assertEqual(x['logical_bytes'],11*BS+6000)
        self.assertEqual([f['recovered_inode'] for f in x['files']],self.inos); self.assertTrue(all(f['expected_sha256_verified'] for f in x['files']))
        self.assertEqual(x['output_sha256'],hashlib.sha256(self.out().read_bytes()).hexdigest()); self.unchanged()
        with ie.Reader(self.out()) as r:
            fs=ie.FS(r); self.assertTrue(all(fs.inode_alloc(i) for i in self.inos)); self.assertEqual(ie.le16(fs.inode(self.inos[0]),46),1)
    def test_reverse_batch_order(self):
        x=self.batch(list(reversed(self.rows))); self.assertEqual([f['recovered_inode'] for f in x['files']],list(reversed(self.inos))); self.unchanged()
    def test_duplicate_inode_and_name(self):
        for key in ('inode','name'):
            rows=[dict(x) for x in self.rows]; rows[1][key]=rows[0][key]
            with self.assertRaisesRegex(ie.Bad,'duplicate'): self.batch(rows)
        self.assertFalse(self.out().exists()); self.unchanged()
    def test_bad_second_hash_is_atomic(self):
        rows=[dict(x) for x in self.rows]; rows[1]['expected_sha256']='0'*64
        with self.assertRaisesRegex(ie.Bad,'expected SHA256'): self.batch(rows)
        self.assertFalse(self.out().exists()); self.unchanged()
    def test_native_overlap_refused(self):
        # Bypass Python preflight intentionally, on a private disposable copy.
        clone=self.dir/'native-overlap.img'; shutil.copyfile(self.img,clone)
        with ie.Reader(self.img) as r,ie.Reader(self.j) as q:
            fs=ie.FS(r); j=ie.Journal(fs,q).scan(); a,b=[ie.candidate(fs,j,i,50) for i in self.inos]; p=a['extents'][0]['physical_block']
        rows=['2','%d %d 4096 1 61'%(a['inode'],a['generation']),'0 %d 1 0'%p,'%d %d 4096 1 62'%(b['inode'],b['generation']),'0 %d 1 0'%p]
        fd=os.open(clone,os.O_RDWR)
        try: result=subprocess.run([str(self.native),str(fd)],input='\n'.join(rows)+'\n',text=True,capture_output=True,pass_fds=(fd,))
        finally: os.close(fd)
        self.assertNotEqual(result.returncode,0); self.assertIn('candidate physical overlap',result.stderr); self.unchanged()
    def test_native_range_append_many_extents_and_unwritten(self):
        # Synthetic mappings only: on a fresh clone reserve a free physical
        # span and map 350+ separated logical extents. Force leaf-node splitting
        # beyond the first 4KiB extent block, alternate initialized/unwritten,
        # and independently verify all mappings, allocation, bytes and fsck.
        clone=self.dir/'native-ranges.img'; shutil.copyfile(self.img,clone)
        ino=self.inos[0]
        ranges=[]
        with ie.Reader(self.img) as r:
            fs=ie.FS(r); gen=ie.inode_meta(fs.inode(ino))['generation']
            n=1744
            physical=next(b for b in range(fs.first,fs.blocks-n)
                          if not fs.intersects_metadata(b,b+n) and fs.allocation(b,n)==(0,0))
            ranges.append((0,physical,1024,False))
            for i in range(360):
                ranges.append((1025+i*3,physical+1024+i*2,2,bool(i%2)))
            size=(ranges[-1][0]+2)*BS
            source=r.read(physical*BS,n*BS)
        lines=['1','%d %d %d %d 72616e6765732e62696e'%(ino,gen,size,len(ranges))]
        lines.extend('%d %d %d %d'%(l,p,n,u) for l,p,n,u in ranges)
        fd=os.open(clone,os.O_RDWR)
        try: result=subprocess.run([str(self.native),str(fd)],input='\n'.join(lines)+'\n',text=True,capture_output=True,pass_fds=(fd,))
        finally: os.close(fd)
        self.assertEqual(result.returncode,0,result.stderr)
        with ie.Reader(clone) as r:
            fs=ie.FS(r); raw=fs.inode(ino)
            self.assertGreaterEqual(ie.le16(raw,46),1)
            self.assertTrue(fs.inode_valid(ino,raw))
            self.assertEqual(ie.extents(fs,ino,raw,fs.block),ranges)
            self.assertEqual(fs.allocation(physical,1744),(1744,0))
            self.assertEqual(r.read(physical*BS,1744*BS),source)
            simulator.check_directory(fs,ino,'ranges.bin')
        fsck=shutil.which('e2fsck')
        if fsck:
            result=subprocess.run([fsck,'-fn',str(clone)],capture_output=True,text=True)
            self.assertEqual(result.returncode,0,result.stdout+result.stderr)
        self.unchanged()

    def test_reflink_explicit_no_fallback(self):
        with patch('fcntl.ioctl',side_effect=OSError(errno.EOPNOTSUPP,'unsupported')):
            with self.assertRaisesRegex(ie.Bad,'no full-copy fallback'): self.batch(clone_mode='reflink')
        self.assertFalse(self.out().exists()); self.unchanged()
    def test_real_reflink_if_supported(self):
        try: x=self.batch(clone_mode='reflink')
        except ie.Bad as e:
            if 'reflink unavailable' in str(e): self.skipTest(str(e))
            raise
        self.assertEqual(x['clone_mode'],'reflink'); self.assertEqual(x['file_count'],2); self.unchanged()
    def test_cli_batch(self):
        plan=self.dir/'plan.json'; plan.write_text(json.dumps(self.rows)); r=subprocess.run([sys.executable,str(ROOT/'ext4-recovery'),'simulate-batch',str(self.img),'--journal',str(self.j),'--plan',str(plan),'--output',str(self.out()),'--allow-no-fsck'],capture_output=True,text=True)
        self.assertEqual(r.returncode,0,r.stderr); self.assertEqual(json.loads(r.stdout)['file_count'],2); self.unchanged()
    def test_refuse_plan_symlink(self):
        p=self.dir/'link-plan'; p.symlink_to('/dev/null')
        with self.assertRaises((OSError,ie.Bad)): simulator.load_batch(p)
    def test_fsck_failure_prevents_publication(self):
        # Exercise gate by making the checker fail; no fake checker success used.
        real=simulator.shutil.which
        def which(name): return real('false') if name=='e2fsck' else real(name)
        with patch.object(simulator.shutil,'which',side_effect=which):
            with self.assertRaisesRegex(ie.Bad,'false failed'): self.batch()
        self.assertFalse(self.out().exists()); self.unchanged()
    def test_nested_unicode_paths(self):
        rows=[dict(x) for x in self.rows]; rows[0]['name']='恢复/子 目录/first.bin'; rows[1]['name']='恢复/second file.bin'
        x=self.batch(rows); self.assertEqual([f['name'] for f in x['files']],['/'+r['name'] for r in rows]); self.unchanged()
        with ie.Reader(self.out()) as f:
            fs=ie.FS(f)
            for i,r in zip(self.inos,rows): simulator.check_directory(fs,i,r['name'])
            d,_=simulator.lookup_entry(fs,2,'恢复'.encode()); self.assertEqual(ie.inode_meta(fs.inode(d))['mode']&0o777,0o700)
    def test_path_prefix_conflict(self):
        rows=[dict(x) for x in self.rows]; rows[0]['name']='tree'; rows[1]['name']='tree/second.bin'
        with self.assertRaisesRegex(ie.Bad,'file/directory destination conflict'): self.batch(rows)
        self.assertFalse(self.out().exists()); self.unchanged()
    def test_invalid_relative_paths(self):
        for path in ('/absolute','dir/../x','dir//x','dir/./x','dir/','a\x00b','a\nb','中'*86):
            with self.subTest(path=path):
                rows=[dict(x) for x in self.rows]; rows[0]['name']=path
                with self.assertRaises(ie.Bad): self.batch(rows)
        self.assertFalse(self.out().exists()); self.unchanged()
    def test_delta_roundtrip(self):
        from ext4_recovery import delta
        result=self.batch(); archive=self.dir/'delta.zip'; x=delta.create(self.img,self.out(),archive)
        self.assertEqual(x['changed_block_count'],result['changed_filesystem_blocks']); self.assertEqual(x['result_sha256'],result['output_sha256']); self.assertEqual(delta.verify(self.img,archive)['base_sha256'],result['source_sha256']); self.unchanged()
        with self.assertRaisesRegex(ie.Bad,'already exists'): delta.create(self.img,self.out(),archive)
    def test_delta_corruption_and_wrong_base(self):
        import zipfile
        from ext4_recovery import delta
        self.batch(); arc=self.dir/'good.delta'; delta.create(self.img,self.out(),arc)
        bad=self.dir/'bad.delta'
        with zipfile.ZipFile(arc) as z,zipfile.ZipFile(bad,'x') as out:
            for name in z.namelist():
                data=z.read(name)
                if name=='after.bin': data=bytes([data[0]^1])+data[1:]
                out.writestr(name,data)
        with self.assertRaisesRegex(ie.Bad,'delta block'): delta.verify(self.img,bad)
        with self.assertRaises(ie.Bad): delta.verify(self.out(),arc)
        self.unchanged()
    def test_delta_limit_and_no_device(self):
        from ext4_recovery import delta
        self.batch(); out=self.dir/'limit.delta'
        with self.assertRaisesRegex(ie.Bad,'limit exceeded'): delta.create(self.img,self.out(),out,1)
        self.assertFalse(out.exists())
        with self.assertRaises((ie.Bad,OSError)): delta.create('/dev/null',self.out(),out)
        self.assertFalse(out.exists()); self.unchanged()
