#!/usr/bin/env python3
"""Unified analysis and clone-only experimental CLI for the experimental recovery lab (Python 3.8+)."""
import argparse
import json
import os
import stat
import sqlite3
import sys
from pathlib import Path
from ext4_recovery import metadata, plan_audit, dsm_integrity_audit, image_engine, simulator, exporter, path_history, __version__, doctor, delta, journal_index


def read_export(path, size):
    # Accept only explicitly exported regular files, never a device or symlink.
    fd = os.open(str(path), os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    with os.fdopen(fd, 'rb') as f:
        s = os.fstat(f.fileno())
        if not stat.S_ISREG(s.st_mode) or s.st_size != size:
            raise ValueError('Expected a regular exported file of exactly %d bytes' % size)
        data = f.read(size + 1)
        if len(data) != size:
            raise ValueError('Export size changed during read')
        return data


def emit(result):
    print(json.dumps(result, ensure_ascii=True, indent=2))
    return 2 if result.get('errors') else 0


def main(argv=None):
    os.umask(0o077)
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--version', action='version', version='ext4-recovery '+__version__)
    sub = p.add_subparsers(dest='command', required=True)
    sub.add_parser('doctor', help='Report local dependency and platform availability')
    a = sub.add_parser('analyze', help='Analyze exported metadata, not live devices')
    a = a.add_subparsers(dest='kind', required=True)
    q = a.add_parser('image'); q.add_argument('image', type=Path)
    q = a.add_parser('journal'); q.add_argument('image', type=Path); q.add_argument('--journal', type=Path)
    q = a.add_parser('directory-history'); q.add_argument('image', type=Path); q.add_argument('--journal', type=Path); q.add_argument('--inode', type=int, required=True); q.add_argument('--sequence', type=int, required=True); q.add_argument('--max-blocks', type=int, default=10000); q.add_argument('--slack', action='store_true')
    q = a.add_parser('paths'); q.add_argument('image', type=Path); q.add_argument('--journal', type=Path); q.add_argument('--sequence', type=int, required=True); q.add_argument('--inode', type=int); q.add_argument('--max-dirs', type=int, default=1000); q.add_argument('--max-blocks', type=int, default=10000)
    q = a.add_parser('timeline'); q.add_argument('tsv', type=Path)
    q = a.add_parser('extent-node'); q.add_argument('export', type=Path)
    q.add_argument('--depth', type=int, required=True)
    q.add_argument('--logical-low', type=int, default=0)
    q.add_argument('--logical-high', type=int, default=2**32)
    q.add_argument('--filesystem-blocks', type=int, required=True)
    q.add_argument('--inode-root', action='store_true')
    q = a.add_parser('directory-block'); q.add_argument('export', type=Path)
    q.add_argument('--max-inode', type=int, required=True); q.add_argument('--slack', action='store_true')
    a = sub.add_parser('plan', help='Audit exported candidate extent plan')
    a = a.add_subparsers(dest='kind', required=True)
    q = a.add_parser('image'); q.add_argument('image', type=Path); q.add_argument('--journal', type=Path); q.add_argument('--inode', type=int); q.add_argument('--limit', type=int, default=10000)
    q = a.add_parser('extents'); q.add_argument('tsv', type=Path)
    q.add_argument('--filesystem-blocks', type=int, required=True)
    a = sub.add_parser('preview', help='Hash a selected historical inode candidate (no extraction)')
    a = a.add_subparsers(dest='kind', required=True)
    q = a.add_parser('inode'); q.add_argument('image', type=Path); q.add_argument('--journal', type=Path); q.add_argument('--inode', type=int, required=True); q.add_argument('--sequence', type=int, required=True); q.add_argument('--max-bytes', type=int, default=1024**3)
    q = sub.add_parser('export', help='Export a single selected candidate to a new regular file'); q.add_argument('image', type=Path); q.add_argument('--journal', type=Path); q.add_argument('--inode', type=int, required=True); q.add_argument('--sequence', type=int, required=True); q.add_argument('--max-bytes', type=int, default=1024**3); q.add_argument('--output', type=Path, required=True); q.add_argument('--expected-sha256')
    a = sub.add_parser('audit', help='DSM inventory and baseline comparison')
    a = a.add_subparsers(dest='kind', required=True)
    q = a.add_parser('scan'); q.add_argument('--root', type=Path, default=Path('/')); q.add_argument('--output', type=Path, required=True)
    q = a.add_parser('compare'); q.add_argument('--current', type=Path, required=True); q.add_argument('--baseline', type=Path, required=True); q.add_argument('--output', type=Path, required=True)
    a = sub.add_parser('index', help='Create or query a local journal metadata inventory')
    a = a.add_subparsers(dest='kind', required=True)
    q = a.add_parser('create'); q.add_argument('image', type=Path); q.add_argument('--journal', type=Path); q.add_argument('--output', type=Path, required=True); q.add_argument('--max-events', type=int, default=journal_index.DEFAULT_EVENTS)
    q = a.add_parser('check-source'); q.add_argument('image', type=Path); q.add_argument('--journal', type=Path); q.add_argument('--index', type=Path, required=True)
    q = a.add_parser('info'); q.add_argument('index', type=Path)
    for kind in ('transactions','events'):
        q = a.add_parser(kind); q.add_argument('index', type=Path); q.add_argument('--sequence', type=int); q.add_argument('--limit', type=int, default=1000); q.add_argument('--offset', type=int, default=0)
        if kind=='transactions':
            q.add_argument('--since', type=int); q.add_argument('--until', type=int)
        else:
            q.add_argument('--block', type=int)
    a = sub.add_parser('delta', help='Create or verify an offline block difference archive, no apply'); a = a.add_subparsers(dest='kind', required=True)
    q = a.add_parser('create'); q.add_argument('base', type=Path); q.add_argument('result', type=Path); q.add_argument('--output', type=Path, required=True); q.add_argument('--max-changed', type=int, default=delta.MAX_RECORDS)
    q = a.add_parser('verify'); q.add_argument('base', type=Path); q.add_argument('archive', type=Path); q.add_argument('--max-changed', type=int, default=delta.MAX_RECORDS)
    q = sub.add_parser('simulate', help='Relink one candidate on a new offline image copy only')
    q.add_argument('image', type=Path); q.add_argument('--journal', type=Path); q.add_argument('--inode', type=int, required=True); q.add_argument('--sequence', type=int, required=True); q.add_argument('--output', type=Path, required=True); q.add_argument('--name', required=True); q.add_argument('--max-image-bytes', type=int, default=256*1024**2); q.add_argument('--allow-no-fsck', action='store_true'); q.add_argument('--expected-sha256'); q.add_argument('--clone-mode', choices=('copy','reflink'), default='copy')
    q = sub.add_parser('simulate-batch', help='Relink an explicit batch on a new offline image copy only')
    q.add_argument('image', type=Path); q.add_argument('--journal', type=Path); q.add_argument('--plan', type=Path, required=True); q.add_argument('--output', type=Path, required=True); q.add_argument('--max-image-bytes', type=int, default=256*1024**2); q.add_argument('--allow-no-fsck', action='store_true'); q.add_argument('--clone-mode', choices=('copy','reflink'), default='copy')
    args = p.parse_args(argv)
    try:
        if args.command=='doctor': return emit(doctor.report())
        if args.command=='index':
            if args.kind=='info': return emit(journal_index.info(args.index))
            if args.kind in ('transactions','events'):
                return emit(journal_index.query(args.index,args.kind,block=getattr(args,'block',None),sequence=args.sequence,since=getattr(args,'since',None),until=getattr(args,'until',None),limit=args.limit,offset=args.offset))
        if args.command=='delta': return emit(delta.create(args.base,args.result,args.output,args.max_changed) if args.kind=='create' else delta.verify(args.base,args.archive,args.max_changed))
        if args.command=='simulate':
            return emit(simulator.simulate(args.image,args.journal,args.inode,args.sequence,args.output,args.name,args.max_image_bytes,args.allow_no_fsck,args.expected_sha256,args.clone_mode))
        if args.command=='simulate-batch':
            return emit(simulator.simulate_batch(args.image,args.journal,simulator.load_batch(args.plan),args.output,args.max_image_bytes,args.allow_no_fsck,args.clone_mode))
        if hasattr(args,'image'):
            from contextlib import ExitStack
            with ExitStack() as stack:
                r=stack.enter_context(image_engine.Reader(args.image)); fs=image_engine.FS(r)
                if args.command=='analyze' and args.kind=='image':
                    result=fs.info()
                else:
                    jp=getattr(args,'journal',None)
                    source=stack.enter_context(image_engine.Reader(jp)) if jp else image_engine.InternalJournal(fs)
                    j=image_engine.Journal(fs,source)
                    if args.command=='index' and args.kind=='check-source':
                        return emit(journal_index.check_source(fs,j,args.index))
                    j.scan()
                    if args.command=='index':
                        return emit(journal_index.create(fs,j,args.output,args.max_events))
                    if args.command=='analyze':
                        if args.kind=='directory-history': result=image_engine.directory_history(fs,j,args.inode,args.sequence,args.max_blocks,args.slack)
                        elif args.kind=='paths': result=path_history.paths_at(fs,j,args.sequence,args.inode,args.max_dirs,args.max_blocks)
                        else: result=j.report()
                    elif args.command=='plan': result=image_engine.discover(fs,j,args.limit,args.inode)
                    elif args.command=='export': return emit(exporter.export_inode(fs,j,args.inode,args.sequence,args.output,args.max_bytes,args.expected_sha256))
                    else: result=image_engine.hash_preview(fs,j,args.inode,args.sequence,args.max_bytes)
                    if jp: source.unchanged()
                r.unchanged()
                return emit(result)
        if args.command == 'audit':
            if args.kind == 'scan': dsm_integrity_audit.scan(args.root, args.output)
            else: dsm_integrity_audit.compare(args.current, args.baseline, args.output)
            return 0
        if args.kind in ('timeline', 'extents'):
            # TSV helpers use ordinary text open; reject devices before dispatch.
            if not stat.S_ISREG(args.tsv.lstat().st_mode): raise ValueError('TSV must be a regular file, not a symlink or device')
            return emit(plan_audit.deletion_histogram(args.tsv) if args.kind == 'timeline' else plan_audit.check_extents(args.tsv,args.filesystem_blocks))
        if args.kind == 'extent-node':
            if not 0 <= args.depth <= 5 or not 0 <= args.logical_low < args.logical_high <= 2**32 or args.filesystem_blocks <= 1:
                raise ValueError('Invalid extent geometry')
            raw = read_export(args.export, 60 if args.inode_root else 4096)
            entries = metadata.parse_node(raw,args.depth,args.logical_low,args.logical_high,args.filesystem_blocks,args.inode_root)
            return emit({'entries':entries,'depth':args.depth,'note':'Structural candidates only; checksums, bitmap and ownership not verified.'})
        if args.max_inode <= 0: raise ValueError('Invalid inode limit')
        entries = metadata.dir_entries(read_export(args.export,4096),args.max_inode,args.slack)
        return emit({'entries':[{'inode':i,'type':t,'name_hex':n.hex(),'slack_candidate':s} for i,t,n,s in entries], 'note':'Empty result may mean an invalid block or no live entries. Names are candidates, not verified historical paths.'})
    except (OSError,ValueError,KeyError,sqlite3.Error) as e:
        print('ERROR: '+str(e),file=sys.stderr); return 2


if __name__ == '__main__':
    raise SystemExit(main())
