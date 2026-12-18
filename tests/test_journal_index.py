import hashlib
import json
import pathlib
import random
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from collections import defaultdict
from types import SimpleNamespace

from ext4_recovery import image_engine as ie, journal_index as ji
from test_modern_journal import fixture, U
from test_image_engine import make_journal, ROOT


class HistoricalLookup(unittest.TestCase):
    def test_equivalent_to_linearly_walking_transactions(self):
        # Deterministic randomized chains around uint32 wrap, with missing and
        # physically discontinuous transactions plus multiple tags/revokes.
        rng=random.Random(42)
        for base in (0, 200, 0xffffffb0):
            j=ie.Journal.__new__(ie.Journal)
            j.tx={}; j._chain_start={}; j.index=defaultdict(list); j.revokes=defaultdict(list)
            for i in range(150):
                if i%13==7: continue
                s=(base+i)&0xffffffff
                tags={b:(i,b) for b in range(10) if rng.randrange(8)==0}
                revokes={b for b in range(10) if b not in tags and rng.randrange(12)==0}
                j.tx[s]=dict(start=i*3, next=(i+1)*3+(i%11==5), tags=tags, revokes=revokes)
            j.payload=lambda b,s: (b,s)
            j._build_history_index()
            def reference(b,s):
                for _ in range(len(j.tx)):
                    t=j.tx.get(s)
                    if t is None or b in t['revokes']: return None
                    if b in t['tags']: return (b,s)
                    prev=(s-1)&0xffffffff
                    if prev not in j.tx or j.tx[prev]['next']!=t['start']: return None
                    s=prev
            for i in range(151):
                for b in range(12):
                    s=(base+i)&0xffffffff
                    self.assertEqual(j.historical(b,s),reference(b,s),(base,b,s))

    def test_lookup_does_not_walk_long_chain(self):
        class CountingDict(dict):
            reads=0
            def __getitem__(self,key):
                self.reads+=1
                return super().__getitem__(key)
            def get(self,key,default=None):
                self.reads+=1
                return super().get(key,default)
        j=ie.Journal.__new__(ie.Journal)
        j.tx=CountingDict({s:dict(start=s,next=s+1,tags={8:(0,8)} if s==0 else {},revokes=set()) for s in range(50000)})
        j._chain_start={}; j.index=defaultdict(list); j.revokes=defaultdict(list)
        j.payload=lambda b,s: (b,s)
        j._build_history_index()
        j.tx.reads=0
        self.assertEqual(j.historical(8,49999),(8,0))
        self.assertIsNone(j.historical(7,49999))
        self.assertLessEqual(j.tx.reads,2)

    def test_scanned_wrap_revoke_and_gap(self):
        # Real synthetic v1 transactions, including ring/sequence wrap and a
        # physically disconnected sequence. Revoke must hide the earlier tag.
        with tempfile.TemporaryDirectory() as d:
            p=pathlib.Path(d)/'journal'
            total=32; bs=1024; image=bytearray(total*bs)
            def add(seq,start,target,revoke=None):
                make_journal(p,bytes([target])*bs,target,seq=seq,start=start,total=total,revoke=revoke)
                raw=p.read_bytes()
                image[:bs]=raw[:bs]
                for off in range(bs,len(raw),bs):
                    if any(raw[off:off+bs]):
                        self.assertFalse(any(image[off:off+bs]))
                        image[off:off+bs]=raw[off:off+bs]
            add(0xffffffff,29,80) # positions 29..31 -> next 1
            add(0,1,81,80)        # positions 1..4 -> next 5
            add(1,5,80)          # positions 5..7 -> next 8
            add(2,10,82)         # physical gap
            p.write_bytes(image)
            with ie.Reader(p) as r:
                j=ie.Journal(SimpleNamespace(bs=bs,uuid=U,blocks=1000),r).scan()
                self.assertEqual(set(j.tx),{0xffffffff,0,1,2})
                self.assertEqual(j.historical(80,0xffffffff),bytes([80])*bs)
                self.assertIsNone(j.historical(80,0))
                self.assertEqual(j.historical(80,1),bytes([80])*bs)
                self.assertEqual(j.historical(81,1),bytes([81])*bs)
                self.assertIsNone(j.historical(80,2))
                self.assertEqual(j._chain_start,{0xffffffff:0xffffffff,0:0xffffffff,1:0xffffffff,2:2})


class JournalInventory(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.root=pathlib.Path(self.tmp.name)
        self.path=self.root/'journal'; self.path.write_bytes(fixture(multi=True))
        self.raw=self.path.read_bytes()
        self.index=self.root/'index.sqlite'
        self.reader=ie.Reader(self.path); self.addCleanup(self.reader.close)
        self.fs=SimpleNamespace(bs=1024,uuid=U,blocks=1000,r=self.reader, info=lambda: {'uuid':'42424242-4242-4242-4242-424242424242'})
        self.j=ie.Journal(self.fs,self.reader).scan()

    def test_create_query_fingerprint(self):
        result=ji.create(self.fs,self.j,self.index)
        self.assertEqual(result['transaction_count'],1)
        self.assertEqual(result['tags'],2); self.assertEqual(result['revokes'],1)
        self.assertEqual(result['source']['journal_sha256'],hashlib.sha256(self.raw).hexdigest())
        self.assertEqual(self.index.stat().st_mode&0o777,0o600)
        before=self.index.read_bytes()
        self.assertEqual(ji.info(self.index)['source'],result['source'])
        tx=ji.query(self.index,'transactions',since=1700000000,until=1700000001)
        self.assertEqual(tx['rows'][0]['sequence'],123); self.assertEqual(tx['rows'][0]['chain_start'],123)
        self.assertEqual(ji.query(self.index,'transactions',since=1700000001)['returned'],0)
        first=ji.query(self.index,'events',sequence=123,limit=2)
        self.assertEqual(first['next_offset'],2)
        self.assertEqual([x['block'] for x in first['rows']],[80,81])
        last=ji.query(self.index,'events',sequence=123,offset=2,limit=2)
        self.assertEqual(last['rows'],[dict(block=88,sequence=123,kind='revoke',journal_block=None,flags=None)])
        self.assertIsNone(last['next_offset'])
        tag=ji.query(self.index,'events',block=80)['rows'][0]
        self.assertEqual(tag,dict(block=80,sequence=123,kind='tag',journal_block=3,flags=8))
        self.assertTrue(ji.check_source(self.fs,ie.Journal(self.fs,self.reader),self.index)['source_matches'])
        self.assertEqual(self.index.read_bytes(),before)
        self.assertEqual(self.path.read_bytes(),self.raw)
        self.assertNotIn(b'X'*1024,before)

    def test_limits_and_existing_output(self):
        with self.assertRaises(ie.Bad): ji.create(self.fs,self.j,self.index,max_events=2)
        self.assertFalse(self.index.exists())
        self.index.write_bytes(b'preserve')
        with self.assertRaises(ie.Bad): ji.create(self.fs,self.j,self.index)
        self.assertEqual(self.index.read_bytes(),b'preserve')
        self.index.unlink(); self.index.symlink_to(self.path)
        with self.assertRaises(ie.Bad): ji.create(self.fs,self.j,self.index)
        self.assertEqual(self.path.read_bytes(),self.raw)
        with self.assertRaises((OSError,ie.Bad)): ji.info(self.index)

    def test_source_mismatch(self):
        ji.create(self.fs,self.j,self.index)
        p=self.root/'other'; raw=bytearray(self.raw); raw[-1]^=1; p.write_bytes(raw)
        with ie.Reader(p) as r:
            with self.assertRaisesRegex(ie.Bad,'fingerprint mismatch'):
                ji.check_source(self.fs,ie.Journal(self.fs,r),self.index)
        self.fs.blocks+=1
        with self.assertRaisesRegex(ie.Bad,'fingerprint mismatch'): ji.check_source(self.fs,self.j,self.index)

    def test_changed_source_no_output(self):
        with self.path.open('ab') as f: f.write(b'changed')
        with self.assertRaisesRegex(ie.Bad,'source changed'): ji.create(self.fs,self.j,self.index)
        self.assertFalse(self.index.exists())

    def test_empty_index_and_double_scan(self):
        p=self.root/'corrupt'; p.write_bytes(fixture(corrupt='payload'))
        with ie.Reader(p) as r:
            j=ie.Journal(self.fs,r).scan()
            self.assertFalse(j.tx)
            with self.assertRaises(ie.Bad): j.scan()
            report=ji.create(self.fs,j,self.index)
            self.assertEqual(report['transaction_count'],0)
            self.assertGreater(report['rejected_starts'],0)
            self.assertEqual(ji.query(self.index,'transactions')['rows'],[])

    def test_reject_bad_index_and_queries(self):
        db=sqlite3.connect(str(self.index)); db.close()
        with self.assertRaises(ie.Bad): ji.info(self.index)
        self.index.unlink()
        ji.create(self.fs,self.j,self.index)
        for args in (dict(kind='events'),dict(kind='events',block=-1),
                     dict(kind='transactions',sequence=2**32),dict(kind='transactions',limit=0),
                     dict(kind='transactions',limit=10001),dict(kind='transactions',since=2,until=1),
                     dict(kind='transactions',offset=-1)):
            with self.subTest(args=args), self.assertRaises(ie.Bad): ji.query(self.index,**args)
        with self.assertRaises((OSError,ie.Bad)): ji.info('/dev/null')

    def test_cli_query(self):
        ji.create(self.fs,self.j,self.index)
        p=subprocess.run([sys.executable,str(ROOT/'ext4-recovery'),'index','events',str(self.index),'--block','80'],capture_output=True,text=True)
        self.assertEqual(p.returncode,0,p.stderr)
        self.assertEqual(json.loads(p.stdout)['rows'][0]['sequence'],123)


if __name__=='__main__':
    unittest.main()
