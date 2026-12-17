"""Experimental ext4 structural parsers derived from the incident tools.
No device access. 4 KiB directory blocks only; checksum tails, indexed directory
metadata, journal transactions, and inode generations are not fully validated.
Results are candidates, never permission to write or recover an inode.
"""
import struct
BS = 4096
class Bad(ValueError): pass
def le16(b,p): return struct.unpack_from('<H',b,p)[0]
def le32(b,p): return struct.unpack_from('<I',b,p)[0]

def parse_node(raw, depth, low, high, disk_blocks, root=False):
    if len(raw)<12: raise Bad('short extent node')
    magic,entries,maximum,d=struct.unpack_from('<HHHH',raw)
    if magic!=0xf30a or d!=depth or not 0<entries<=maximum<=(len(raw)-12)//12:
        raise Bad('invalid extent header')
    if root and maximum>4: raise Bad('invalid inode root capacity')
    rows=[]; last=-1
    for i in range(entries):
        off=12+12*i; logical=le32(raw,off)
        if not low<=logical<high or logical<=last: raise Bad('invalid logical key')
        last=logical
        if depth:
            physical=le32(raw,off+4)|(le16(raw,off+8)<<32)
            if not 0<physical<disk_blocks: raise Bad('bad child pointer')
            rows.append((logical,physical))
        else:
            n=le16(raw,off+4); unwritten=n>32768
            if unwritten: n-=32768
            physical=(le16(raw,off+6)<<32)|le32(raw,off+8)
            if not n or logical+n>high or not 0<physical or physical+n>disk_blocks:
                raise Bad('bad leaf extent')
            if rows and logical<rows[-1][0]+rows[-1][2]: raise Bad('overlapping logical ranges')
            rows.append((logical,physical,n,unwritten))
    if not root and rows[0][0]!=low: raise Bad('child first key differs from index')
    return rows

def entry(data,p,limit):
    if p+8>limit: return None
    ino,rec,n,typ=struct.unpack_from('<IHBB',data,p)
    need=(8+n+3)&~3
    if rec<8 or rec%4 or p+rec>limit or need>rec or typ>7: return None
    name=data[p+8:p+8+n]
    if ino and (not n or b'\0' in name or b'/' in name): return None
    return ino,rec,n,typ,name,need

def dir_entries(data, maxino, slack=False):
    if len(data) != BS: raise ValueError("only 4096-byte blocks supported")
    """Require a complete legal rec_len chain before examining slack."""
    chain=[]; p=0
    while p<BS:
        e=entry(data,p,BS)
        if e is None or e[0]>maxino: return []
        chain.append((p,e)); p+=e[1]
    if p!=BS: return []
    out=[]
    for p,(ino,rec,n,typ,name,need) in chain:
        if ino: out.append((ino,typ,name,False))
        if slack:
            # Deleted entries may remain within a previous entry's enlarged rec_len.
            for off in range(p+(need if ino else 8),p+rec-7,4):
                e=entry(data,off,p+rec)
                if e and 0<e[0]<=maxino and e[2] and e[4] not in (b'.',b'..'):
                    out.append((e[0],e[3],e[4],True))
    return out
