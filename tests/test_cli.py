import json, pathlib, subprocess, sys, tempfile, unittest, struct
CLI_PATH = pathlib.Path(__file__).resolve().parents[1] / 'ext4-recovery'
class CLI(unittest.TestCase):
    def run_cli(self,*a):
        return subprocess.run([sys.executable,str(CLI_PATH),*map(str,a)],capture_output=True,text=True)
    def test_help(self):
        r=self.run_cli('--help'); self.assertEqual(r.returncode,0); self.assertIn('analyze',r.stdout)
    def test_timeline(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/'data.tsv'; p.write_text('dtime\tinode\tgeneration\n2026-01-01 01:00:00\t1\t1\n')
            r=self.run_cli('analyze','timeline',p); self.assertEqual(r.returncode,0,r.stderr); self.assertEqual(json.loads(r.stdout)['records'],1)
    def test_extent(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/'root.bin'; p.write_bytes(struct.pack('<HHHHI',0xf30a,1,4,0,0)+struct.pack('<IHHI',0,4,0,100)+bytes(36))
            r=self.run_cli('analyze','extent-node',p,'--inode-root','--depth',0,'--filesystem-blocks',1000); self.assertEqual(r.returncode,0,r.stderr); self.assertEqual(json.loads(r.stdout)['entries'][0][:3],[0,100,4])
    def test_reject_device(self):
        r=self.run_cli('analyze','directory-block','/dev/null','--max-inode',100); self.assertEqual(r.returncode,2)
    def test_apply_not_available(self):
        self.assertNotEqual(self.run_cli('apply').returncode,0)

class ReleaseCLI(unittest.TestCase):
    run_cli=CLI.run_cli
    def test_version_and_doctor(self):
        r=self.run_cli('--version'); self.assertEqual(r.returncode,0,r.stderr); self.assertIn('0.5.0rc1',r.stdout)
        r=self.run_cli('doctor'); self.assertEqual(r.returncode,0,r.stderr); self.assertEqual(json.loads(r.stdout)['version'],'0.5.0rc1')

if __name__=='__main__': unittest.main()
