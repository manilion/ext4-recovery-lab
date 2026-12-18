"""Synthetic format fixtures; checksums use an independent bitwise implementation."""
import hashlib, pathlib, struct, tempfile, unittest
from types import SimpleNamespace
from ext4_recovery.image_engine import Journal, Reader, Bad
M=0xc03b3998; U=b'B'*16

def crc(data, seed=0xffffffff):
    for x in data:
        seed ^= x
        for _ in range(8): seed=(seed>>1)^(0x82f63b78 if seed&1 else 0)
    return seed

def fixture(bs=1024, version=3, wide=True, wrap=False, corrupt=None, escaped=False, multi=False, raw=None, target=80, tag_uuid=U):
    seq=123; total=16; seed=crc(U); sb=bytearray(bs)
    struct.pack_into('>IIIIII',sb,0,M,4,0,bs,total,1)
    struct.pack_into('>II',sb,24,seq+1,0)
    struct.pack_into('>III',sb,36,0,(8 if version==2 else 16)|(2 if wide else 0)|1,0)
    sb[48:64]=U; sb[80]=4; struct.pack_into('>I',sb,252,crc(sb[:1024]))
    def descriptor(payload,target,flags=8):
        d=bytearray(bs); struct.pack_into('>III',d,0,M,1,seq)
        check=crc(payload,crc(struct.pack('>I',seq),seed))
        if version==3: struct.pack_into('>IIII',d,12,target,flags,0,check); off=28
        else:
            struct.pack_into('>IHH',d,12,target,check&0xffff,flags); off=22+(4 if wide else 0)
        d[off:off+16]=tag_uuid; struct.pack_into('>I',d,bs-4,crc(d,seed)); return d
    payload=bytearray(raw if raw is not None else b'X'*bs)
    if escaped: payload[:4]=bytes(4)
    d=descriptor(payload,target,8|(1 if escaped else 0))
    rev=bytearray(bs); width=8 if wide else 4
    struct.pack_into('>IIII',rev,0,M,5,seq,16+width); rev[16:16+width]=(88).to_bytes(width,'big'); struct.pack_into('>I',rev,bs-4,crc(rev,seed))
    commit=bytearray(bs); struct.pack_into('>III',commit,0,M,2,seq); struct.pack_into('>QI',commit,48,1700000000,0); struct.pack_into('>I',commit,16,crc(commit,seed))
    parts=[rev,d,payload]
    if multi: parts.extend([descriptor(b'Y'*bs,81),b'Y'*bs])
    parts.append(commit)
    if corrupt:
        targets={'super':sb,'descriptor':d,'payload':payload,'revoke':rev,'commit':commit}
        targets[corrupt][100]^=1
    blocks=[bytes(bs)]*total; blocks[0]=sb; pos=total-1 if wrap else 1
    for part in parts:
        blocks[pos]=part; pos=1 if pos+1==total else pos+1
    return b''.join(blocks)

class ModernJournal(unittest.TestCase):
    def parse(self,data,bs=1024):
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/'journal'; p.write_bytes(data)
            with Reader(p) as r:
                j=Journal(SimpleNamespace(bs=bs,uuid=U,blocks=1000),r).scan()
                return j.report(),{s:dict(tags=t['tags'], revokes=t['revokes'],payload=j.payload(80,s) if 80 in t['tags'] else None) for s,t in j.tx.items()}
    def test_bounded_read_ahead(self):
        class CountingSource:
            def __init__(self,data): self.data=data; self.size=len(data); self.calls=[]
            def read(self,off,n):
                self.calls.append((off,n))
                return self.data[off:off+n]
        bs=1024
        raw=bytearray(fixture(bs))
        total=5*1024+1
        raw.extend(bytes(total*bs-len(raw)))
        struct.pack_into('>I',raw,16,total)
        raw[252:256]=bytes(4)
        struct.pack_into('>I',raw,252,crc(raw[:1024]))
        src=CountingSource(bytes(raw))
        j=Journal(SimpleNamespace(bs=bs,uuid=U,blocks=1000),src).scan()
        self.assertIn(123,j.tx)
        self.assertLessEqual(len(j._windows),4)
        # The first transaction's backward prefix check reads the last
        # ring window before the sequential scan. With four cached windows
        # it may be evicted and read again. Count the initial superblock
        # read, six windows and at most one extra wrap lookup.
        self.assertLessEqual(len(src.calls),8)
        self.assertEqual(len([1 for off,n in src.calls if off==0]),2)
        self.assertLessEqual(sum(n for _,n in src.calls),len(raw)+2*bs)
        self.assertTrue(all(n<=1024*1024 for _,n in src.calls))
        self.assertEqual(j.payload(80,123),b'X'*bs)
        with self.assertRaises(Bad): j.block(total)
    def test_v2_v3_sizes_widths_wrap(self):
        for version in (2,3):
            for wide in (False,True):
                for bs in (1024,2048,4096):
                    with self.subTest(version=version,wide=wide,bs=bs):
                        report,tx=self.parse(fixture(bs,version,wide,True,multi=True),bs)
                        self.assertEqual(report['checksum'],'crc32c_v'+str(version)); self.assertEqual(set(tx[123]['tags']),{80,81}); self.assertEqual(tx[123]['revokes'],{88})
    def test_corruption(self):
        for version in (2,3):
            for kind in ('descriptor','payload','revoke','commit'):
                with self.subTest(version=version,kind=kind):
                    report,tx=self.parse(fixture(version=version,corrupt=kind,multi=True)); self.assertFalse(tx); self.assertGreater(report['rejected_starts'],0)
    def test_rejection_diagnostics(self):
        report,tx=self.parse(fixture(corrupt='payload'))
        self.assertFalse(tx)
        self.assertGreater(report['rejection_reasons'].get('journal payload checksum mismatch',0),0)
        self.assertEqual(sum(report['rejection_reasons'].values()),report['rejected_starts'])
        self.assertLessEqual(len(report['rejection_examples']),32)
        self.assertTrue(all(x['sequence']==123 for x in report['rejection_examples']))
    def test_zero_descriptor_uuid_with_bound_checksums(self):
        for version in (2,3):
            for wide in (False,True):
                with self.subTest(version=version,wide=wide):
                    report,tx=self.parse(fixture(version=version,wide=wide,tag_uuid=bytes(16),multi=True))
                    self.assertEqual(set(tx[123]['tags']),{80,81})
                    self.assertEqual(report['rejected_starts'],0)
                    report,tx=self.parse(fixture(version=version,wide=wide,tag_uuid=bytes(16),corrupt='payload'))
                    self.assertFalse(tx)
                    self.assertGreater(report['rejection_reasons'].get('journal payload checksum mismatch',0),0)
    def test_foreign_descriptor_uuid_with_valid_checksums(self):
        for version in (2,3):
            report,tx=self.parse(fixture(version=version,tag_uuid=b'F'*16))
            self.assertFalse(tx)
            self.assertGreater(report['rejection_reasons'].get('tag UUID mismatch: '+(b'F'*16).hex(),0),0)
    def test_superblock_corruption(self):
        with self.assertRaisesRegex(Bad,'superblock checksum'): self.parse(fixture(corrupt='super'))
    def test_escape(self):
        _,tx=self.parse(fixture(escaped=True)); self.assertEqual(tx[123]['payload'][:4],struct.pack('>I',M))
