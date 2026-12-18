#!/bin/bash
# Integration test for an isolated, disposable Linux VM (e.g. GitHub-hosted CI).
# Only mounts a newly created regular file, never an existing image or device.
set -euo pipefail
cd "$(dirname "$0")/.."
ROOT="$PWD"
for cmd in mke2fs e2fsck sudo mount umount mountpoint python3; do command -v "$cmd" >/dev/null; done
T=$(mktemp -d)
cleanup() {
  if mountpoint -q "$T/mnt"; then
    sudo umount -- "$T/mnt" || { echo "Unmount failed; preserving $T" >&2; return 1; }
  fi
  rm -rf -- "$T"
}
trap cleanup EXIT
mkdir "$T/mnt"
IMG="$T/source.img"
truncate -s 64M "$IMG"
mke2fs -q -F -t ext4 -b 4096 -I 256 \
  -O none,has_journal,extent,filetype,64bit,flex_bg,sparse_super,large_file,huge_file,dir_nlink,extra_isize,metadata_csum \
  -E lazy_itable_init=0,lazy_journal_init=0 "$IMG"
sudo mount -t ext4 -o loop,nodiscard,nodelalloc,journal_checksum "$IMG" "$T/mnt"
# Write one known file, make a distinct committed version, record its inode.
INO=$(sudo python3 - "$T/mnt" <<'PY'
import os,sys
p=os.path.join(sys.argv[1],'fixture.bin')
with open(p,'xb') as f:
    f.write(b'kernel-journal-fixture\n'*300); f.flush(); os.fsync(f.fileno())
fd=os.open(sys.argv[1],os.O_RDONLY|os.O_DIRECTORY)
try: os.fsync(fd)
finally: os.close(fd)
print(os.stat(p).st_ino)
PY
)
sync
sleep 2
sudo rm -- "$T/mnt/fixture.bin"
sync
sudo umount -- "$T/mnt"
e2fsck -fn "$IMG"
# Independently verify expected payload, no synthetic Journal supplied.
python3 "$ROOT/ext4-recovery" analyze journal "$IMG" > "$T/journal.json"
cat "$T/journal.json"
python3 "$ROOT/ext4-recovery" index create "$IMG" --output "$T/journal.sqlite"
python3 "$ROOT/ext4-recovery" index check-source "$IMG" --index "$T/journal.sqlite"
python3 "$ROOT/ext4-recovery" index transactions "$T/journal.sqlite" > "$T/index-transactions.json"
# Independent view of the disposable kernel-generated journal, for CI diagnosis.
if command -v debugfs >/dev/null; then
  debugfs -R 'logdump -O' "$IMG" 2>&1 | head -n 120 || true
fi
python3 "$ROOT/ext4-recovery" plan image "$IMG" --inode "$INO" > "$T/plan.json"
python3 - "$T" "$INO" "$ROOT" <<'PY'
import hashlib,json,pathlib,subprocess,sys
p=pathlib.Path(sys.argv[1]); ino=int(sys.argv[2]); cli=pathlib.Path(sys.argv[3])/'ext4-recovery'; image=p/'source.img'
report=json.loads((p/'plan.json').read_text()); print(json.dumps(report['summary'],indent=2))
assert report['journal']['checksum'] in ('crc32c_v2','crc32c_v3'), report['journal']['checksum']
assert not report['truncated']
indexed=json.loads((p/'index-transactions.json').read_text())
assert indexed['next_offset'] is None
assert {r['sequence'] for r in indexed['rows']}=={r['seq'] for r in json.loads((p/'journal.json').read_text())['transactions']}
rows=[r for r in report['candidates'] if r['inode']==ino and r['status']=='candidate_only']
assert len(rows)==1, report
h=hashlib.sha256(b'kernel-journal-fixture\n'*300).hexdigest()
args=['--inode',str(ino),'--sequence',str(rows[0]['sequence']),'--expected-sha256',h]
before=hashlib.sha256(image.read_bytes()).hexdigest()
subprocess.run([sys.executable,str(cli),'export',str(image),*args,'--output',str(p/'payload.bin')],check=True)
assert hashlib.sha256((p/'payload.bin').read_bytes()).hexdigest()==h
subprocess.run([sys.executable,str(cli),'simulate',str(image),*args,'--name','recovered.bin','--output',str(p/'recovered.img')],check=True)
assert hashlib.sha256(image.read_bytes()).hexdigest()==before
PY
e2fsck -fn "$T/recovered.img"
echo 'Real kernel Journal integration and independent fsck passed.'
