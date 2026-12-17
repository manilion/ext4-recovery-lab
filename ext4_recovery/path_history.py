"""Bounded historical path evidence, scoped to one requested transaction."""
from collections import deque
from . import image_engine as ie


def paths_at(fs,j,seq,only=None,max_dirs=1000,max_blocks=10000):
    if seq not in j.tx: raise ie.Bad('sequence not available')
    if not 1<=max_dirs<=100000 or not 1<=max_blocks<=100000: raise ie.Bad('invalid path-search limits')
    if only is not None and not 1<=only<=fs.inodes: raise ie.Bad('invalid inode filter')
    queue=deque([(2,(),frozenset())]); seen=set(); records=[]; issues=[]; examined=0; scanned=0; truncated=False
    while queue:
        if examined>=max_dirs or scanned>=max_blocks:
            truncated=True; break
        ino,parts,ancestors=queue.popleft()
        if ino in ancestors or ino in seen:
            issues.append(dict(inode=ino,path_hex=[p.hex() for p in parts],reason='cycle or directory alias not followed')); continue
        seen.add(ino); examined+=1
        try: d=ie.directory_history(fs,j,ino,seq,max_blocks-scanned,False)
        except ie.Bad as exc:
            issues.append(dict(inode=ino,path_hex=[p.hex() for p in parts],reason=str(exc))); continue
        scanned+=d['scanned_blocks']
        if d['truncated'] or d['missing_logical_blocks'] or d['unmapped_logical_ranges'] or d['rejected_blocks']:
            issues.append(dict(inode=ino,path_hex=[p.hex() for p in parts],reason='incomplete historical directory leaves',missing=d['missing_logical_blocks'],unmapped=d['unmapped_logical_ranges'],rejected=d['rejected_blocks']))
        if d['truncated']: truncated=True
        for e in d['entries']:
            name=bytes.fromhex(e['name_hex'])
            if not name or name in (b'.',b'..') or b'/' in name or b'\0' in name: continue
            child=e['inode']; childparts=parts+(name,)
            # Directory entries do not store generation. The child historical
            # inode must be available at the same sequence, but this is still
            # name evidence, not proof of identity across different lifetimes.
            b,o=fs.inode_loc(child); data=j.historical(b,seq); m=None
            if data is not None:
                raw=data[o:o+fs.isize]
                if fs.inode_valid(child,raw):
                    meta=ie.inode_meta(raw)
                    if not meta['dtime'] and meta['links']: m=meta
            if only is None or child==only:
                records.append(dict(inode=child,generation=m['generation'] if m else None,
                                    path='/'+'/'.join(p.decode('utf-8','backslashreplace') for p in childparts),
                                    path_hex=[p.hex() for p in childparts],file_type=e['file_type'],
                                    evidence='historical_live_inode_and_dirent' if m else 'dirent_only'))
            if e['file_type']==2 and m and m['mode']&0xf000==0x4000:
                if len(queue)+examined>=max_dirs: truncated=True
                else: queue.append((child,childparts,ancestors|{ino}))
            elif e['file_type']==2:
                issues.append(dict(inode=child,path_hex=[p.hex() for p in childparts],reason='historical directory inode unavailable'))
    return dict(sequence=seq,paths=records,issues=issues,examined_directories=examined,scanned_blocks=scanned,
                truncated=truncated,note='Only same-sequence retained history from root; incomplete paths are not guessed. Directory entries do not bind inode generation; no original names are automatically used for writes.')
