#!/usr/bin/env python3
"""Strict local/CI gate. No device writes; kernel test is separate."""
import argparse, ast, pathlib, shutil, subprocess, sys
p=argparse.ArgumentParser(description=__doc__); p.add_argument('--require-fsck',action='store_true'); a=p.parse_args()
root=pathlib.Path(__file__).resolve().parents[1]
for dep in ('gcc','e2fsck') if a.require_fsck else ('gcc',):
    if not shutil.which(dep): raise SystemExit('Missing required dependency: '+dep)
for path in [root/'ext4-recovery',*root.glob('ext4_recovery/*.py'),*root.glob('tests/*.py')]:
    ast.parse(path.read_text(encoding='utf-8'),filename=str(path),feature_version=(3,8))
# Do not silently skip C tests due to missing headers or compiler errors.
with __import__('tempfile').TemporaryDirectory() as t:
    for name in ('tests/make_fixture.c','ext4_recovery/native/simulate_batch.c'):
        subprocess.run(['gcc','-Wall','-Wextra','-Werror','-O2',str(root/name),'-o',str(pathlib.Path(t)/pathlib.Path(name).stem),'-lext2fs','-lcom_err'],check=True)
subprocess.run([sys.executable,'-m','unittest','discover','-s','tests','-v'],cwd=root,check=True)
print('Local test gate passed; independent fsck required:',a.require_fsck)
