import contextlib, io, json, pathlib, tempfile, unittest
from ext4_recovery import dsm_integrity_audit as audit

class DSMAudit(unittest.TestCase):
    def fixture(self,root,build='90080'):
        (root/'etc.defaults').mkdir(parents=True); (root/'etc').mkdir(); (root/'usr').mkdir()
        (root/'etc.defaults/VERSION').write_text('productversion="7.4.1"\nbuildnumber="'+build+'"\nsmallfixnumber="2"\n')
        (root/'etc.defaults/synoinfo.conf').write_text('unique="synthetic-test-platform"\n')
        (root/'etc/VERSION').symlink_to('/etc.defaults/VERSION')
        (root/'usr/keep').write_bytes(b'original')
    def test_reference_absolute_symlink(self):
        with tempfile.TemporaryDirectory() as t:
            r=pathlib.Path(t)/'root'; self.fixture(r)
            self.assertEqual(audit.identity(r)['active_version']['buildnumber'],'90080')
            (r/'etc/VERSION').unlink(); (r/'etc/VERSION').symlink_to('../../outside')
            self.assertEqual(audit.identity(r)['active_version'],{})
    def test_scan_compare_missing_and_changed(self):
        with tempfile.TemporaryDirectory() as t,contextlib.redirect_stdout(io.StringIO()):
            p=pathlib.Path(t); a=p/'current'; b=p/'reference'; self.fixture(a); self.fixture(b)
            (a/'usr/keep').write_bytes(b'modified'); (b/'usr/missing').write_bytes(b'expected')
            audit.scan(a,p/'a'); audit.scan(b,p/'b'); audit.compare(p/'a/manifest.jsonl',p/'b/manifest.jsonl',p/'diff')
            x=json.loads((p/'diff/summary.json').read_text()); self.assertEqual(x['counts']['MISSING_CURRENT'],1); self.assertEqual(x['counts']['SHA256_DIFF'],1)
    def test_wrong_version_refused(self):
        with tempfile.TemporaryDirectory() as t,contextlib.redirect_stdout(io.StringIO()):
            p=pathlib.Path(t); self.fixture(p/'a','90080'); self.fixture(p/'b','90081'); audit.scan(p/'a',p/'a-out'); audit.scan(p/'b',p/'b-out')
            with self.assertRaises(SystemExit): audit.compare(p/'a-out/manifest.jsonl',p/'b-out/manifest.jsonl',p/'diff')
            self.assertFalse((p/'diff').exists())
