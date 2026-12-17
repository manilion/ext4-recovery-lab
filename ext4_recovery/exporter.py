"""Export one selected historical candidate without modifying the source image."""
import hashlib
import os
import re
import tempfile
from pathlib import Path
from . import image_engine as ie


def export_inode(fs,j,ino,seq,output,max_bytes=1024**3,expected_sha256=None):
    if expected_sha256 is not None and not re.fullmatch(r'[0-9a-fA-F]{64}',expected_sha256):
        raise ie.Bad('invalid expected SHA256')
    output=Path(output).absolute()
    if os.path.lexists(output): raise ie.Bad('output already exists')
    if not output.parent.is_dir(): raise ie.Bad('output parent must exist')
    plan=ie.checked_candidate(fs,j,ino,seq,max_bytes)
    h=hashlib.sha256(); count=0
    # Do not publish a partial file or overwrite existing paths. Temp directory
    # is private and on the same filesystem as the output.
    with tempfile.TemporaryDirectory(prefix='.ext4-export-',dir=output.parent) as temp:
        staging=Path(temp)/'payload'
        fd=os.open(staging,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'wb') as f:
            for chunk in ie.content_chunks(fs,plan):
                f.write(chunk); h.update(chunk); count+=len(chunk)
            if count!=plan['size']: raise ie.Bad('export length mismatch')
            if expected_sha256 is not None and h.hexdigest()!=expected_sha256.lower(): raise ie.Bad('candidate does not match expected SHA256')
            f.flush(); os.fsync(f.fileno())
        fs.r.unchanged()
        if isinstance(j.src,ie.Reader): j.src.unchanged()
        # Read back the output to detect an unexpected staging mismatch.
        check=hashlib.sha256()
        with ie.Reader(staging) as f:
            for off in range(0,f.size,1024*1024): check.update(f.read(off,min(1024*1024,f.size-off)))
            f.unchanged()
        if check.digest()!=h.digest(): raise ie.Bad('export readback mismatch')
        fs.r.unchanged()
        if isinstance(j.src,ie.Reader): j.src.unchanged()
        os.link(staging,output)
    return dict(status='exported_candidate',output=str(output),inode=ino,sequence=seq,size=count,
                sha256=h.hexdigest(),expected_sha256_verified=expected_sha256 is not None,
                note='Exported current candidate bytes; historical content unverified unless independently matched. Source image unchanged by this command.')
