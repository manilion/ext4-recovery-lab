import sys, pathlib, tempfile, struct, unittest
from ext4_recovery.metadata import parse_node, dir_entries, Bad
from ext4_recovery.plan_audit import check_extents, deletion_histogram

class Tests(unittest.TestCase):
    def test_extent_leaf(self):
        raw=struct.pack('<HHHHI',0xf30a,1,4,0,0)+struct.pack('<IHHI',0,4,0,100)+bytes(36)
        self.assertEqual(parse_node(raw,0,0,2**32,1000,True),[(0,100,4,False)])
        with self.assertRaises(Bad): parse_node(raw,0,0,2**32,102,True)
    def test_directory_entry(self):
        data=struct.pack('<IHBB',2,4096,1,2)+b'.'+bytes(4087)
        self.assertEqual(dir_entries(data,100),[(2,2,b'.',False)])
        self.assertEqual(dir_entries(bytes(4096),100),[])
    def test_overlap(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/'e.tsv'
            p.write_text('inode\tgeneration\tlogical_block\tphysical_block\tblocks\tunwritten\n1\t1\t0\t50\t4\t0\n2\t1\t0\t53\t4\t0\n')
            self.assertEqual(check_extents(p,100)['errors'][0]['reason'],'physical_overlap')
    def test_timeline(self):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/'d.tsv'; p.write_text('dtime\tinode\tgeneration\n2020-01-01 01:02:03\t1\t1\n2020-01-01 01:02:03\t2\t1\n')
            self.assertEqual(deletion_histogram(p)['records'],2)
if __name__=='__main__': unittest.main()
