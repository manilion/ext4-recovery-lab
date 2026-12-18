"""Local SQLite journal inventory. Never consumed as recovery evidence.

Only the scanned transaction metadata is persisted, not file content or names.
A source fingerprint checks the logical journal bytes, not the full image or
the authenticity/completeness of the database. Recovery always scans the image.
"""
import hashlib
import json
import os
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path

from . import __version__, image_engine as ie

APPLICATION_ID = 0x4552344a  # ER4J
SCHEMA = 1
MAX_EVENTS = 10_000_000
DEFAULT_EVENTS = 2_000_000
MAX_RESULTS = 10_000

NOTE = ('Local research inventory only; retained history may be incomplete. '
        'Not a recovery plan, signature, or authority to relink blocks.')

DDL = """
CREATE TABLE metadata (summary TEXT NOT NULL);
CREATE TABLE transactions (
    sequence INTEGER PRIMARY KEY, start INTEGER NOT NULL, end INTEGER NOT NULL,
    next INTEGER NOT NULL, commit_sec INTEGER NOT NULL, commit_nsec INTEGER NOT NULL,
    chain_start INTEGER NOT NULL, tags INTEGER NOT NULL, revokes INTEGER NOT NULL
);
CREATE INDEX by_time ON transactions(commit_sec, commit_nsec, sequence);
CREATE TABLE events (
    block INTEGER NOT NULL, sequence INTEGER NOT NULL, kind TEXT NOT NULL,
    journal_block INTEGER, flags INTEGER,
    PRIMARY KEY(block, sequence)
) WITHOUT ROWID;
CREATE INDEX by_sequence ON events(sequence, block);
"""


def source_fingerprint(fs, j):
    """Hash exactly the declared journal area; trailing export bytes excluded."""
    h = hashlib.sha256()
    size = j.total * j.bs
    for off in range(0, size, 1024*1024):
        h.update(j.src.read(off, min(1024*1024, size-off)))
    if isinstance(j.src, ie.Reader):
        j.src.unchanged()
    fs.r.unchanged()
    return dict(filesystem_uuid=fs.info()['uuid'], filesystem_blocks=fs.blocks,
                block_size=fs.bs, journal_blocks=j.total,
                journal_sha256=h.hexdigest())


def create(fs, j, output, max_events=DEFAULT_EVENTS):
    if not 1 <= max_events <= MAX_EVENTS:
        raise ie.Bad('max-events must be 1..%d' % MAX_EVENTS)
    if not j._scanned:
        raise ie.Bad('journal must be scanned before indexing')
    output = Path(output).absolute()
    if os.path.lexists(output):
        raise ie.Bad('output already exists')
    tags = sum(len(t['tags']) for t in j.tx.values())
    revokes = sum(len(t['revokes']) for t in j.tx.values())
    if tags + revokes > max_events:
        raise ie.Bad('journal index event limit exceeded')
    summary = dict(schema=SCHEMA, engine_version=__version__, source=source_fingerprint(fs,j),
                   checksum_version=j.checksum_version, head_sequence=j.seq,
                   journal_start=j.start, journal_errno=j.errno,
                   transaction_count=len(j.tx), tags=tags, revokes=revokes,
                   rejected_starts=j.rejected, ambiguous_sequences=len(j.ambiguous),
                   rejection_reasons=dict(j.rejection_reasons), note=NOTE)
    with tempfile.TemporaryDirectory(prefix='.ext4-index-', dir=output.parent) as tmp:
        path = Path(tmp)/'index.sqlite'
        with path.open('xb'):
            pass
        path.chmod(0o600)
        db = sqlite3.connect(str(path))
        try:
            db.execute('PRAGMA application_id=%d' % APPLICATION_ID)
            db.execute('PRAGMA user_version=%d' % SCHEMA)
            db.executescript(DDL)
            with db:
                db.execute('INSERT INTO metadata VALUES (?)', (json.dumps(summary),))
                db.executemany('INSERT INTO transactions VALUES (?,?,?,?,?,?,?,?,?)', (
                    (s,t['start'],t['end'],t['next'],t['commit_sec'],t['commit_nsec'],
                     j._chain_start[s],len(t['tags']),len(t['revokes']))
                    for s,t in j.tx.items()))
                def events():
                    for s,t in j.tx.items():
                        for b,(loc,flags) in t['tags'].items():
                            yield (b,s,'tag',loc,flags)
                        for b in t['revokes']:
                            yield (b,s,'revoke',None,None)
                db.executemany('INSERT INTO events VALUES (?,?,?,?,?)', events())
        finally:
            db.close()
        # Recheck sources before publishing; no existing path can be replaced.
        if isinstance(j.src, ie.Reader): j.src.unchanged()
        fs.r.unchanged()
        with path.open('rb') as f: os.fsync(f.fileno())
        os.link(path, output)
    return dict(output=str(output), **summary)


@contextmanager
def local_index(path):
    """Read a completed local index; no WAL, extension loading or writes."""
    path = Path(path).absolute()
    with ie.Reader(path) as r:
        # SQLite needs a pathname. Reject named-pipe/device/symlink inputs via
        # Reader and require stable identity on both sides of the read.
        def unchanged():
            st = path.lstat()
            if (st.st_dev,st.st_ino)!=(r.initial.st_dev,r.initial.st_ino):
                raise ie.Bad('index path changed during query')
            r.unchanged()
        unchanged()
        db = sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1', uri=True)
        try:
            db.execute('PRAGMA query_only=ON')
            db.execute('PRAGMA trusted_schema=OFF')
            if (db.execute('PRAGMA application_id').fetchone()[0],
                db.execute('PRAGMA user_version').fetchone()[0]) != (APPLICATION_ID,SCHEMA):
                raise ie.Bad('unsupported journal index format')
            # Reject virtual tables or views masquerading as inventory tables.
            tables = dict(db.execute("SELECT name,sql FROM sqlite_master WHERE type='table'"))
            for name in ('metadata','transactions','events'):
                if not (tables.get(name) or '').upper().startswith('CREATE TABLE '+name.upper()+' '):
                    raise ie.Bad('invalid journal index schema')
            db.row_factory = sqlite3.Row
            yield db
            unchanged()
        finally:
            db.close()


def read_summary(db):
    rows = db.execute('SELECT summary FROM metadata LIMIT 2').fetchall()
    if len(rows)!=1:
        raise ie.Bad('invalid index metadata')
    result = json.loads(rows[0][0])
    if not isinstance(result,dict) or result.get('schema')!=SCHEMA or not isinstance(result.get('source'),dict):
        raise ie.Bad('invalid index metadata')
    # Do not echo an untrusted note or treat database contents as verified.
    result['note'] = NOTE
    return result


def info(path):
    with local_index(path) as db:
        return read_summary(db)


def check_source(fs,j,path):
    summary = info(path)
    current = source_fingerprint(fs,j)
    if summary['source']!=current:
        raise ie.Bad('index source fingerprint mismatch')
    return dict(source_matches=True, source=current,
                note='Stored source fingerprint matches the logical journal and filesystem geometry; '
                     'database rows and full-image contents are not authenticated or verified.')


def bounded(value, maximum, label):
    if value is not None and not 0 <= value <= maximum:
        raise ie.Bad('invalid '+label)


def query(path, kind, block=None, sequence=None, since=None, until=None,
          limit=1000, offset=0):
    if kind not in ('transactions','events') or not 1 <= limit <= MAX_RESULTS:
        raise ie.Bad('invalid query kind or limit (1..%d)' % MAX_RESULTS)
    bounded(offset,2**63-1,'offset')
    bounded(sequence,2**32-1,'sequence')
    bounded(block,2**48-1,'filesystem block')
    bounded(since,2**40,'since')
    bounded(until,2**40,'until')
    if since is not None and until is not None and since>=until:
        raise ie.Bad('since must be earlier than until')
    if kind=='events' and block is None and sequence is None:
        raise ie.Bad('events requires --block or --sequence')
    clauses=[]; params=[]
    def where(condition,value):
        if value is not None:
            clauses.append(condition); params.append(value)
    where('sequence=?',sequence)
    if kind=='transactions':
        where('commit_sec>=?',since); where('commit_sec<?',until)
        sql='SELECT sequence,start,end,next,commit_sec,commit_nsec,chain_start,tags,revokes FROM transactions'
        order='commit_sec,commit_nsec,sequence'
    else:
        where('block=?',block)
        sql='SELECT block,sequence,kind,journal_block,flags FROM events'
        order='sequence,block'
    if clauses: sql+=' WHERE '+' AND '.join(clauses)
    with local_index(path) as db:
        rows=[dict(row) for row in db.execute(sql+' ORDER BY '+order+' LIMIT ? OFFSET ?',
                                              params+[limit+1,offset])]
    return dict(rows=rows[:limit], returned=min(len(rows),limit),
                next_offset=offset+limit if len(rows)>limit else None, note=NOTE)
