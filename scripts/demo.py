#!/usr/bin/env python3
"""Create and analyze a disposable synthetic journal example; no existing input."""
import argparse, hashlib, pathlib, shutil, subprocess, sys
root=pathlib.Path(__file__).resolve().parents[1]
sys.path[:0]=[str(root),str(root/'tests')]
from test_image_engine import make_journal, BS
p=argparse.ArgumentParser(description=__doc__); p.add_argument('--output',type=pathlib.Path,required=True); p.add_argument('--simulate',action='store_true'); a=p.parse_args()
if a.simulate and not shutil.which('e2fsck'): raise SystemExit('Simulation requires e2fsck; use analysis-only demo here')
if not shutil.which('gcc'): raise SystemExit('Install gcc and libext2fs-dev for the synthetic demo')
out=a.output.absolute(); out.mkdir(mode=0o700,parents=False,exist_ok=False)
exe=out/'make-fixture'; img=out/'source.img'; old=out/'historical.bin'; journal=out/'journal.bin'
subprocess.run(['gcc',str(root/'tests/make_fixture.c'),'-o',str(exe),'-lext2fs','-lcom_err'],check=True)
ino,b,child=map(int,subprocess.check_output([str(exe),str(img),str(old),'names'],text=True).split()); raw=old.read_bytes()
make_journal(journal,raw[:BS],b,extra=[(child,raw[BS:])]); before=hashlib.sha256(img.read_bytes()).hexdigest()
cli=[sys.executable,str(root/'ext4-recovery')]; inputs=[str(img),'--journal',str(journal)]
with (out/'candidates.json').open('x') as f: subprocess.run(cli+['plan','image',*inputs],stdout=f,check=True)
with (out/'paths.json').open('x') as f: subprocess.run(cli+['analyze','paths',*inputs,'--sequence','50'],stdout=f,check=True)
args=['--inode',str(ino),'--sequence','50','--expected-sha256',hashlib.sha256(b'X'*6000).hexdigest()]
subprocess.run(cli+['export',*inputs,*args,'--output',str(out/'payload.bin')],check=True)
if a.simulate:
    subprocess.run(cli+['simulate',*inputs,*args,'--name','恢复/demo.bin','--output',str(out/'clone.img')],check=True)
    subprocess.run(cli+['delta','create',str(img),str(out/'clone.img'),'--output',str(out/'blocks.delta')],check=True)
assert hashlib.sha256(img.read_bytes()).hexdigest()==before
print('Synthetic fixture demo complete; source image unchanged:',out)
