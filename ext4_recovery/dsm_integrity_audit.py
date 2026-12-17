#!/usr/bin/env python3
"""Read-only DSM file inventory and optional clean-reference comparison (Python 3.8+).
Only writes a new report directory. Never runs package scripts, fsck, scrub or repair.
"""
import argparse, collections, datetime, hashlib, json, os, re, stat, subprocess, sys
from pathlib import Path

SCOPES = ('bin','sbin','lib','lib64','usr','etc.defaults','var.defaults')
# Local package files and runtime/configuration trees are not firmware baselines.
EXCLUDE = ('usr/local','usr/syno/etc','usr/syno/var','usr/syno/synoman/webman/3rdparty')
CRITICAL = ('etc/VERSION','etc.defaults/VERSION','etc/passwd','etc/group',
            'usr/syno/bin/synopkg','usr/syno/sbin/synosetnoatime',
            'usr/syno/lib/systemd/scripts/synoindex-checkpackage.sh',
            'usr/lib/systemd/system/syno-set-noatime.service',
            'usr/lib/systemd/system/synoindex-checkpackage.service')
VERSION_KEYS = ('majorversion','minorversion','productversion','buildnumber','smallfixnumber','buildphase')
PKG_LINKS = {'target':'@appstore','var':'@appdata','etc':'@appconf','home':'@apphome','tmp':'@apptemp','share':'@appshare'}

def save(p, obj):
    p.write_text(json.dumps(obj, ensure_ascii=True, indent=2)+'\n', encoding='utf-8')

def noatime_open(path, nofollow=True):
    # Run as root on DSM. Do not silently fall back to atime-changing reads.
    flags = os.O_RDONLY | getattr(os,'O_CLOEXEC',0) | getattr(os,'O_NOATIME',0)
    if nofollow: flags |= getattr(os,'O_NOFOLLOW',0)
    return os.fdopen(os.open(str(path), flags),'rb')

def kv(path, keys):
    try:
        with noatime_open(path,False) as f: data=f.read(1024*1024).decode('utf-8','replace')
    except OSError: return {}
    ret={}
    for line in data.splitlines():
        m=re.match(r'^\s*([A-Za-z_][A-Za-z0-9_]*)\s*=\s*["\']?([^"\'\r\n]*)',line)
        if m and m[1] in keys: ret[m[1]]=m[2].strip()
    return ret

def reference_path(root,relative):
    # Interpret absolute symlink targets relative to an offline reference tree,
    # not the host root. Reject traversal beyond that tree and symlink loops.
    todo=collections.deque(relative.split('/')); parts=[]; links=0
    while todo:
        part=todo.popleft()
        if part in ('','.'): continue
        if part=='..':
            if not parts: raise OSError('reference symlink escapes root')
            parts.pop(); continue
        candidate=root.joinpath(*parts,part)
        st=candidate.lstat()
        if stat.S_ISLNK(st.st_mode):
            links+=1
            if links>40: raise OSError('reference symlink loop')
            target=os.readlink(candidate)
            if target.startswith('/'): parts=[]
            todo.extendleft(reversed(target.split('/')))
        else: parts.append(part)
    return root.joinpath(*parts)


def identity(root):
    def read(rel,keys):
        try: return kv(reference_path(root,rel),keys)
        except OSError: return {}
    active=read('etc/VERSION',VERSION_KEYS)
    defaults=read('etc.defaults/VERSION',VERSION_KEYS)
    model=read('etc.defaults/synoinfo.conf',('unique',)).get('unique')
    return {'version':active or defaults,'active_version':active,'defaults_version':defaults,'platform_unique':model}

def mounts():
    try:
        with open('/proc/self/mountinfo',encoding='utf-8') as f:
            return {re.sub(r'\\([0-7]{3})',lambda m:chr(int(m[1],8)),s.split()[4]) for s in f if len(s.split())>5}
    except OSError:
        raise SystemExit('Cannot read mountinfo: refusing live traversal')

def command(argv, timeout=45):
    try:
        p=subprocess.run(argv,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,timeout=timeout,encoding='utf-8',errors='replace')
        return {'argv':argv,'rc':p.returncode,'output':p.stdout}
    except (OSError,subprocess.TimeoutExpired) as e:
        return {'argv':argv,'rc':None,'output':str(e)}

def scan(root, out):
    root=root.resolve(strict=True)
    live=root==Path('/')
    if not root.is_dir(): raise SystemExit('Root is not a directory')
    out=out.resolve()
    for scope in SCOPES:
        if out==root/scope or root/scope in out.parents:
            raise SystemExit('Output must not be inside a scanned tree')
    mp=mounts()
    dev=root.stat().st_dev
    ident=identity(root)
    header={'kind':'header','schema':1,'identity':ident,'scopes':SCOPES,'exclude':EXCLUDE,
            'root_type':'live' if live else 'reference-tree','hash':'sha256','time':datetime.datetime.now(datetime.timezone.utc).isoformat(),
            'noatime_file_reads':bool(getattr(os,'O_NOATIME',0))}
    counts=collections.Counter(); problems=[]
    out.mkdir(mode=0o700,parents=True,exist_ok=False)
    with (out/'manifest.jsonl').open('w',encoding='utf-8') as mf:
        def emit(r): mf.write(json.dumps(r,ensure_ascii=True,separators=(',',':'))+'\n')
        emit(header)
        def problem(rel,why):
            counts['scan_errors']+=1; problems.append({'path':rel,'issue':why})
        def walk(rel):
            if any(rel==e or rel.startswith(e+'/') for e in EXCLUDE):
                counts['excluded']+=1; return
            p=root/rel
            if str(p) in mp:
                counts['mounts_skipped']+=1; problems.append({'path':rel,'issue':'mount boundary skipped'}); return
            try: s=p.lstat()
            except FileNotFoundError:
                if rel in SCOPES: counts['absent_scope']+=1; problems.append({'path':rel,'issue':'scope absent (may be normal)'})
                else: problem(rel,'vanished during inventory')
                return
            except OSError as e: problem(rel,str(e)); return
            if s.st_dev!=dev: counts['mounts_skipped']+=1; problems.append({'path':rel,'issue':'different filesystem skipped'}); return
            r={'path':rel,'mode':stat.S_IMODE(s.st_mode),'uid':s.st_uid,'gid':s.st_gid}
            try:
                if stat.S_ISLNK(s.st_mode): r.update(type='symlink',target=os.readlink(p))
                elif stat.S_ISDIR(s.st_mode):
                    r.update(type='dir'); emit(r); counts['dir']+=1
                    try:
                        with os.scandir(p) as it: children=sorted(e.name for e in it)
                    except OSError as e: problem(rel,str(e)); return
                    for name in children: walk(rel+'/'+name)
                    return
                elif stat.S_ISREG(s.st_mode):
                    h=hashlib.sha256()
                    with noatime_open(p) as f:
                        a=os.fstat(f.fileno())
                        if (a.st_dev,a.st_ino,a.st_size,a.st_mtime_ns,a.st_ctime_ns)!=(s.st_dev,s.st_ino,s.st_size,s.st_mtime_ns,s.st_ctime_ns):
                            raise OSError('file changed before hashing')
                        for chunk in iter(lambda:f.read(1024*1024),b''): h.update(chunk)
                        b=os.fstat(f.fileno())
                        if (b.st_size,b.st_mtime_ns,b.st_ctime_ns)!=(a.st_size,a.st_mtime_ns,a.st_ctime_ns):
                            raise OSError('file changed while hashing')
                    r.update(type='file',size=s.st_size,sha256=h.hexdigest())
                    counts['bytes_hashed']+=s.st_size
                else: r.update(type='special',filetype=stat.S_IFMT(s.st_mode))
                emit(r); counts[r['type']]+=1
            except OSError as e: problem(rel,str(e))
        for scope in SCOPES: walk(scope)
    checks=[]; pkg=[]; probes=[]
    if live:
        for rel in CRITICAL:
            p=root/rel
            checks.append({'path':str(p),'exists':p.exists(),'readable':os.access(p,os.R_OK)})
        pbase=root/'var/packages'
        if pbase.is_dir():
            for p in sorted(pbase.iterdir()):
                if not p.is_dir() or p.is_symlink(): continue
                info=kv(p/'INFO',('package','version','arch','os_min_ver'))
                item={'name':p.name,'info':info,'links':{},'missing_info':not bool(info)}
                for link,typ in PKG_LINKS.items():
                    q=p/link
                    if q.is_symlink():
                        target=os.readlink(q)
                        # Check package paths only on internal /volumeN or system roots.
                        expected=bool(re.fullmatch(r'/volume[0-9]+/'+re.escape(typ)+'/'+re.escape(p.name),target))
                        item['links'][link]={'target':target,'standard_layout':expected,'target_exists':q.exists() if expected else None}
                    else: item['links'][link]={'present':q.exists(),'symlink':False}
                f=p/'scripts/installer'
                try:
                    with noatime_open(f) as h: source=h.read(2*1024*1024).decode('utf-8','replace')
                    item['uninstall_review']={'wizard_delete_data':'wizard_delete_data' in source,'package_dir':'package_dir' in source,'unquoted_find_delete':bool(re.search(r'find\s+\$\{?\w+\}?\s+[^\n]*-delete',source))}
                except OSError: pass
                pkg.append(item)
        probes=[command(['systemctl','--failed','--no-pager']),command(['synopkg','list']),command(['df','-h']),command(['cat','/proc/mdstat']),command(['dmesg'])]
        # Keep the kernel output local, and do not expose environment or config contents.
        if probes[-1]['rc']==0:
            probes[-1]['output']='\n'.join(s for s in probes[-1]['output'].splitlines() if re.search(r'error|fail|abort|reset|read.only|EXT4-fs|BTRFS',s,re.I))[-200000:]
        save(out/'live-checks.json',{'critical_paths':checks,'packages':pkg,'probes':probes})
    summary={'identity':ident,'counts':dict(counts),'critical_missing':[x['path'] for x in checks if not x['exists']],
             'package_missing_info':[x['name'] for x in pkg if x['missing_info']],
             'package_dangling_standard_links':[x['name']+'/'+k for x in pkg for k,v in x['links'].items() if v.get('target_exists') is False],
             'baseline_compared':False,'note':'Inventory only; absent reference means missing files cannot generally be detected. No repair performed.'}
    save(out/'scan-problems.json',problems); save(out/'summary.json',summary)
    print(json.dumps(summary,indent=2,ensure_ascii=True)); print('Reports:',out)

def load_manifest(p):
    with p.open(encoding='utf-8') as f:
        header=json.loads(next(f)); rows={}
        for line in f:
            r=json.loads(line); k=r['path']
            if k in rows: raise ValueError('duplicate manifest entry: '+k)
            rows[k]=r
    if header.get('kind')!='header' or header.get('schema')!=1: raise ValueError('unsupported manifest')
    return header,rows

def compare(current, baseline, out):
    a,x=load_manifest(current); b,y=load_manifest(baseline)
    va=a['identity']['version']; vb=b['identity']['version']
    keys=('productversion','buildnumber','smallfixnumber')
    # Require the exact build/update identity; never silently compare against another DSM build.
    if any(not va.get(k) or not vb.get(k) or va[k]!=vb[k] for k in keys):
        raise SystemExit('Reference version/build/update missing or different; comparison refused. '+str((va,vb)))
    ma=a['identity'].get('platform_unique'); mb=b['identity'].get('platform_unique')
    if not ma or not mb or ma!=mb: raise SystemExit('Reference platform missing or different; comparison refused.')
    if a['scopes']!=b['scopes'] or a['exclude']!=b['exclude']: raise SystemExit('Inventory scopes differ.')
    out.mkdir(mode=0o700,parents=True,exist_ok=False)
    diffs=[]; c=collections.Counter()
    for k in sorted(x.keys()|y.keys()):
        u=x.get(k); v=y.get(k)
        if u is None: reason=['MISSING_CURRENT']
        elif v is None: reason=['EXTRA_CURRENT']
        else: reason=[f.upper()+'_DIFF' for f in ('type','sha256','size','target','mode','uid','gid','filetype') if u.get(f)!=v.get(f)]
        if reason: diffs.append({'path':k,'reasons':reason,'current':u,'reference':v}); c.update(reason)
    with (out/'differences.jsonl').open('w',encoding='utf-8') as f:
        for d in diffs: f.write(json.dumps(d,ensure_ascii=True)+'\n')
    summary={'version':va,'platform':ma,'current_entries':len(x),'reference_entries':len(y),'different_paths':len(diffs),'counts':dict(c),'note':'Review scan-problems on BOTH sides; firmware customization and dynamic files may differ legitimately. No repair performed.'}
    save(out/'summary.json',summary); print(json.dumps(summary,indent=2)); print('Reports:',out)

def main():
    os.umask(0o077)
    p=argparse.ArgumentParser(description=__doc__); sp=p.add_subparsers(dest='mode',required=True)
    q=sp.add_parser('scan'); q.add_argument('--root',type=Path,default=Path('/')); q.add_argument('--output',type=Path,required=True)
    q=sp.add_parser('compare'); q.add_argument('--current',type=Path,required=True); q.add_argument('--baseline',type=Path,required=True); q.add_argument('--output',type=Path,required=True)
    a=p.parse_args()
    if a.mode=='scan': scan(a.root,a.output)
    else: compare(a.current,a.baseline,a.output)
if __name__=='__main__': main()
