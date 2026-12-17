#!/usr/bin/env python3
"""Audit exported extent TSV and deletion timestamps, never access a block device.
Structural consistency only: cannot establish block ownership or content integrity.
"""
import argparse
import collections
import csv
import datetime
import json

def rows(path):
    with open(path, newline='', encoding='utf-8') as f:
        yield from csv.DictReader(f, delimiter='\t')

def check_extents(path, filesystem_blocks):
    if filesystem_blocks <= 1:
        raise ValueError('filesystem_blocks must be greater than 1')
    by_inode = collections.defaultdict(list)
    physical = []
    errors = []
    count = 0
    for n,r in enumerate(rows(path),2):
        key = (int(r['inode']), int(r['generation']))
        lo, p, k, u = (int(r[x]) for x in ('logical_block','physical_block','blocks','unwritten'))
        count += 1
        if key[0] <= 0 or key[1] < 0 or lo < 0 or p <= 0 or k <= 0 or p+k > filesystem_blocks or lo+k > 2**32 or u not in (0,1):
            errors.append({'line':n,'reason':'invalid_extent'}); continue
        by_inode[key].append((lo,lo+k,n))
        physical.append((p,p+k,n,key))
    for key,extents in by_inode.items():
        end = -1
        for lo,hi,n in sorted(extents):
            if lo < end: errors.append({'line':n,'reason':'logical_overlap','inode':key})
            end=max(end,hi)
    # Any physical overlap (including between candidates) must be reviewed.
    high=-1; prev=None
    for lo,hi,n,key in sorted(physical):
        if lo < high: errors.append({'line':n,'other_line':prev,'reason':'physical_overlap'})
        if hi > high: high=hi; prev=n
    return {'extent_rows':count,'inode_generations':len(by_inode),'errors':errors,
            'note':'No bitmap, metadata block, journal checksum, or file content verification performed.'}

def deletion_histogram(path):
    counts=collections.Counter(); distinct=set()
    for row in rows(path):
        t=datetime.datetime.fromisoformat(row['dtime'])
        if t.tzinfo is not None: t=t.astimezone(datetime.timezone.utc)
        k=t.isoformat(sep=' ',timespec='seconds')
        counts[k]+=1; distinct.add((row['inode'],row['generation']))
    return {'records':sum(counts.values()),'unique_inode_generations':len(distinct),
            'per_second':dict(sorted(counts.items())),
            'note':'Naive timestamps retain input timezone; counts are inode records, not recovered files.'}

def main():
    p=argparse.ArgumentParser(description=__doc__); sub=p.add_subparsers(dest='command',required=True)
    s=sub.add_parser('extents'); s.add_argument('tsv'); s.add_argument('--filesystem-blocks',required=True,type=int)
    s=sub.add_parser('timeline'); s.add_argument('tsv')
    a=p.parse_args(); result=check_extents(a.tsv,a.filesystem_blocks) if a.command=='extents' else deletion_histogram(a.tsv)
    print(json.dumps(result,ensure_ascii=False,indent=2)); return 2 if result.get('errors') else 0
if __name__=='__main__': raise SystemExit(main())
