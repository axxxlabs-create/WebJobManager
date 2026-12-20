"""Built-in, self-contained command templates. No automatic execution or external dependencies for core jobs."""
from pathlib import Path
from urllib.parse import urlsplit
import shlex
import sys

HOME = str(Path.home())
DOWNLOADS = str(Path.home() / 'storage/downloads') if Path(Path.home() / 'storage/downloads').is_dir() else str(Path.home() / 'Downloads')
PYTHON = sys.executable

def field(key, label, default='', kind='path'):
    return dict(key=key,label=label,default=default,kind=kind)

def tpl(id, group, name, description, fields, tool, timeout=600):
    return dict(id=id,group=group,name=name,description=description,fields=fields,tool=tool,timeout=timeout)

TEMPLATES = [
    tpl('system','System','System information','OS, kernel, uptime, Python version and storage capacity.',[], 'Python / standard system utilities',60),
    tpl('memory','System','Memory and CPU snapshot','Read accessible kernel metrics; report restricted metrics explicitly.',[], 'Python',60),
    tpl('processes','System','Process list','List visible processes. Android may limit visibility.',[], 'ps',60),
    tpl('updates','System','Check package updates','Refresh no repositories and install nothing; list available upgrades from existing package metadata.',[], 'apt',120),
    tpl('disk','Storage','Filesystem capacity','Report total, used and free bytes for a selected directory.',[field('source','Directory',HOME,'dir')], 'Python',60),
    tpl('largest','Storage','Largest files report','Recursively report the 50 largest regular files, including hidden files. Do not follow symlinks or modify files.',[field('source','Directory',HOME,'dir')], 'Python',3600),
    tpl('folders','Storage','Largest directories report','Show disk usage of immediate children, sorted by size. Includes hidden folders; does not follow symlinks.',[field('source','Directory',HOME,'dir')], 'du',3600),
    tpl('inventory','Storage','File type inventory','Count files and total bytes by extension, including hidden files. Read-only.',[field('source','Directory',HOME,'dir')], 'Python',3600),
    tpl('duplicates','Storage','Exact duplicate report','Compare size and SHA-256 of regular files. Report matches only; no deletion.',[field('source','Directory',HOME,'dir')], 'Python',7200),
    tpl('archive','Backups','Compressed directory backup','Create a new timestamped .tar.gz archive outside the source. Existing backups are not overwritten.',[field('source','Source directory',DOWNLOADS,'dir'),field('dest','Backup directory',str(Path(HOME)/'wjm-backups'),'outdir')], 'Python',14400),
    tpl('sqlite-check','Database','SQLite integrity check','Run PRAGMA integrity_check on an existing database in read-only mode.',[field('source','SQLite database file','','file')], 'Python / SQLite',3600),
    tpl('sqlite-backup','Database','SQLite online backup','Use SQLite backup API, including committed WAL data, to create a new timestamped backup.',[field('source','SQLite database file','','file'),field('dest','Backup directory',str(Path(HOME)/'wjm-db-backups'),'outdir')], 'Python / SQLite',3600),
    tpl('checksum','Files','SHA-256 checksum','Compute SHA-256 of a file without changing it.',[field('source','File','','file')], 'Python',3600),
    tpl('log-tail','Files','Read recent log lines','Print up to 200 lines from the last 256 KiB of a log file.',[field('source','Log file','','file')], 'Python',60),
    tpl('probe','Media','Inspect video or audio','Print stream, codec, duration and format metadata with ffprobe.',[field('source','Media file','','file')], 'ffprobe',600),
    tpl('remux','Media','MP4 remux / fast start','Copy video and optional audio without re-encoding into a new MP4. Compatible codecs required.',[field('source','Input media file','','file'),field('dest','New MP4 file','','output')], 'ffmpeg',7200),
    tpl('convert','Media','Web-compatible MP4 conversion','Convert to H.264/AAC MP4 with fast start. Original stays intact.',[field('source','Input media file','','file'),field('dest','New MP4 file','','output')], 'ffmpeg (libx264 and AAC)',14400),
    tpl('batch-mp4','Media','Batch MP4 remux','Remux top-level MP4, TS, MP4TS, MKV and MOV files to a separate existing directory. Skip existing outputs.',[field('source','Input directory',DOWNLOADS,'dir'),field('dest','Output directory','','dir')], 'ffmpeg / Python',14400),
    tpl('screenshots','Media','Video screen captures','Extract one JPEG per second into a new directory. Original stays intact.',[field('source','Input video file','','file'),field('dest','New output directory','','output')], 'ffmpeg',7200),
    tpl('thumbnail','Media','Video thumbnail','Extract a JPEG frame at the start of a video, at up to 640 pixels wide.',[field('source','Input video file','','file'),field('dest','New JPEG file','','output')], 'ffmpeg',600),
    tpl('url','Downloads','Direct HTTP(S) download','Download an authorized file to a new local path, without overwriting existing files.',[field('url','HTTP(S) URL','','url'),field('dest','New output file','','output')], 'curl',14400),
    tpl('ytdlp','Downloads','yt-dlp media download','Download authorized media from a single URL, not an entire playlist. Existing files are not overwritten.',[field('url','Media URL','','url'),field('dest','Download directory',DOWNLOADS,'dir')], 'yt-dlp',14400),
    tpl('aria2','Downloads','Aria2 URL download','Download an authorized HTTP(S) file using aria2. Existing files are not overwritten.',[field('url','HTTP(S) URL','','url'),field('dest','Download directory',DOWNLOADS,'dir')], 'aria2c',14400),
]
BY_ID={t['id']:t for t in TEMPLATES}

def command(*parts):
    return ' '.join(shlex.quote(str(p)) for p in parts)

def py(code,*args):
    # The code is embedded in the saved command, not a path to this release.
    return command(PYTHON,'-c',code,*args)

WALK = '''import os,sys,stat
root=sys.argv[1]
errors=[]
def bad(e):
    errors.append(str(e))
    print('Skipped:',e,file=sys.stderr)
def files():
    for base,dirs,names in os.walk(root,followlinks=False,onerror=bad):
        for name in names:
            p=os.path.join(base,name)
            try:
                s=os.lstat(p)
                if stat.S_ISREG(s.st_mode): yield p,s.st_size
            except OSError as e: bad(e)
'''

SCRIPTS={
'system': '''import os,platform,shutil,sys
print('System:',platform.platform()); print('Python:',sys.version.split()[0]); print('Logical CPUs:',os.cpu_count()); print('Home:',os.path.expanduser('~'))
for p in ('/proc/uptime','/proc/loadavg'):
    try:
        with open(p) as f: print(p,f.read().strip())
    except OSError as e: print(p,'Unavailable:',e)
for p in (os.path.expanduser('~'),'/sdcard'):
    try: print(p,shutil.disk_usage(p))
    except OSError as e: print(p,'Unavailable:',e)
''',
'memory': '''import os
print('Logical CPUs:',os.cpu_count())
for p in ('/proc/meminfo','/proc/stat','/proc/loadavg'):
    try:
        with open(p) as f:
            print(p); print(f.read().strip())
    except OSError as e: print('Unavailable:',e)
''',
'disk': '''import shutil,sys
s=shutil.disk_usage(sys.argv[1]); print('Path:',sys.argv[1]); print('Total:',s.total,'bytes'); print('Used:',s.used,'bytes'); print('Free:',s.free,'bytes'); print('Free %:',round(s.free/s.total*100,2) if s.total else 'Unavailable')
''',
'largest': WALK+'''import heapq
for p,s in heapq.nlargest(50,files(),key=lambda x:x[1]): print(s,repr(p))
print('Skipped errors:',len(errors))
''',
'inventory': WALK+'''from collections import defaultdict
counts=defaultdict(lambda:[0,0])
for p,s in files():
    ext=os.path.splitext(p)[1].lower() or '(no extension)'; counts[ext][0]+=1; counts[ext][1]+=s
for ext,(n,size) in sorted(counts.items(),key=lambda x:-x[1][1]): print(n,size,repr(ext))
print('Skipped errors:',len(errors))
''',
'duplicates': WALK+'''import hashlib
from collections import defaultdict
by_size=defaultdict(list)
for p,s in files(): by_size[s].append(p)
for size,paths in by_size.items():
    if len(paths)<2: continue
    groups=defaultdict(list)
    for p in paths:
        try:
            h=hashlib.sha256()
            with open(p,'rb') as f:
                for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
            if os.path.getsize(p)!=size: raise OSError('File changed during scan: '+p)
            groups[h.hexdigest()].append(p)
        except OSError as e: bad(e)
    for digest,items in groups.items():
        if len(items)>1:
            print('MATCH',size,digest)
            for p in items: print(' ',repr(p))
print('Report only. Skipped errors:',len(errors))
''',
'archive': '''import sys,tarfile,datetime,secrets
from pathlib import Path
src,dst=map(lambda x:Path(x).resolve(),sys.argv[1:3])
if src==dst or src in dst.parents: raise SystemExit('Backup directory must be outside source directory')
if not src.is_dir(): raise SystemExit('Source must be a directory')
dst.mkdir(parents=True,exist_ok=True)
out=dst/((src.name or 'root')+'-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3)+'.tar.gz')
with tarfile.open(out,'x:gz',dereference=False) as f: f.add(src,arcname=src.name or 'root')
print('Backup:',out)
''',
'sqlite-check': '''import sqlite3,sys,contextlib
from pathlib import Path
with contextlib.closing(sqlite3.connect(Path(sys.argv[1]).resolve().as_uri()+'?mode=ro',uri=True)) as db:
    rows=[r[0] for r in db.execute('PRAGMA integrity_check')]
    for r in rows: print(r)
    if rows!=['ok']: raise SystemExit(1)
''',
'sqlite-backup': '''import sqlite3,sys,contextlib,datetime,secrets
from pathlib import Path
src=Path(sys.argv[1]).resolve(); dst=Path(sys.argv[2]); dst.mkdir(parents=True,exist_ok=True)
out=dst/(src.stem+'-'+datetime.datetime.now().strftime('%Y%m%d-%H%M%S')+'-'+secrets.token_hex(3)+'.sqlite3')
with out.open('xb'): pass
with contextlib.closing(sqlite3.connect(src.as_uri()+'?mode=ro',uri=True)) as a, contextlib.closing(sqlite3.connect(out)) as b:
    a.backup(b)
    if b.execute('PRAGMA integrity_check').fetchone()[0]!='ok': raise SystemExit('Backup integrity check failed')
print('Backup:',out)
''',
'checksum': '''import hashlib,sys
h=hashlib.sha256()
with open(sys.argv[1],'rb') as f:
    for b in iter(lambda:f.read(1024*1024),b''): h.update(b)
print(h.hexdigest(),repr(sys.argv[1]))
''',
'log-tail': '''import sys
with open(sys.argv[1],'rb') as f:
    f.seek(0,2); f.seek(max(0,f.tell()-262144)); lines=f.read().decode('utf-8','replace').splitlines()
print('\\n'.join(lines[-200:]))
''',
'batch-mp4': '''import sys,subprocess
from pathlib import Path
src,dst=map(lambda p:Path(p).resolve(),sys.argv[1:3])
if src==dst: raise SystemExit('Use a different output directory')
failed=done=skipped=0
for p in sorted(src.iterdir()):
    if p.is_symlink() or not p.is_file() or p.suffix.lower() not in ('.mp4','.mp4ts','.ts','.mkv','.mov'): continue
    out=dst/(p.name+'.mp4') if p.suffix.lower()!='.mp4' else dst/p.name
    if out.exists() or out.is_symlink(): print('SKIP existing',out,flush=True); skipped+=1; continue
    print('Processing',p,flush=True)
    rc=subprocess.run(['ffmpeg','-nostdin','-hide_banner','-n','-i',str(p),'-map','0:v:0','-map','0:a?','-c','copy','-movflags','+faststart',str(out)]).returncode
    if rc: failed+=1; print('FAILED (check for partial output)',out,flush=True)
    else: done+=1
print('Done:',done,'Skipped:',skipped,'Failed:',failed)
raise SystemExit(bool(failed))
''',
}

def values(t,p):
    vals={}
    for f in t['fields']:
        v=p.get(f['key'],'').strip(); kind=f['kind']
        if not v or len(v)>4096 or any(ord(c)<32 or ord(c)==127 for c in v): raise ValueError('Enter a valid '+f['label']+'.')
        if kind=='url':
            u=urlsplit(v)
            if u.scheme not in ('http','https') or not u.hostname or u.username is not None or u.password is not None: raise ValueError('Enter an HTTP(S) URL without embedded credentials.')
        else:
            path=Path(v).expanduser().absolute()
            # Check the submitted path before resolving so dangling symlinks are not mistaken for new outputs.
            if kind=='output' and (path.exists() or path.is_symlink()): raise ValueError('Output already exists; choose a new path.')
            path=path.resolve()
            if kind=='dir' and not path.is_dir(): raise ValueError(f'Directory does not exist: {path}')
            if kind=='file' and not path.is_file(): raise ValueError(f'File does not exist: {path}')
            if kind=='outdir' and path.exists() and not path.is_dir(): raise ValueError(f'Not a directory: {path}')
            if kind=='output' and not path.parent.is_dir(): raise ValueError('Output parent directory must exist.')
            v=str(path)
        vals[f['key']]=v
    return vals

def build(tid,p):
    if tid not in BY_ID: raise ValueError('Unknown job template.')
    t=BY_ID[tid]; a=values(t,p); s=a.get('source'); d=a.get('dest'); u=a.get('url')
    if tid=='archive' and (Path(s)==Path(d) or Path(s) in Path(d).parents): raise ValueError('Backup directory must be outside the source. Choose a smaller source or another destination.')
    if tid=='batch-mp4' and s==d: raise ValueError('Choose a separate output directory.')
    if tid in ('remux','convert') and not d.lower().endswith('.mp4'): raise ValueError('Output filename must end in .mp4.')
    if tid in ('thumbnail','screenshots') and '%' in d: raise ValueError('Choose an output path without percent signs for image generation.')
    if tid=='thumbnail' and not d.lower().endswith(('.jpg','.jpeg')): raise ValueError('Output filename must end in .jpg or .jpeg.')
    if tid in SCRIPTS: cmd=py(SCRIPTS[tid],*[a[f['key']] for f in t['fields']])
    elif tid=='processes': cmd=command('ps','-ef')
    elif tid=='updates': cmd=command('apt','list','--upgradable')
    elif tid=='folders': cmd='set -o pipefail\n'+command('du','-h','-d','1','--',s)+' | sort -hr'
    elif tid=='probe': cmd=command('ffprobe','-v','error','-show_format','-show_streams',s)
    elif tid in ('remux','convert'):
        cmd=command('ffmpeg','-nostdin','-hide_banner','-n','-i',s,'-map','0:v:0','-map','0:a?',*(['-c','copy'] if tid=='remux' else ['-c:v','libx264','-preset','fast','-crf','23','-pix_fmt','yuv420p','-c:a','aac','-b:a','128k']),'-movflags','+faststart',d)
    elif tid=='thumbnail': cmd=command('ffmpeg','-nostdin','-hide_banner','-n','-i',s,'-frames:v','1','-vf','scale=min(640\\,iw):-2','-q:v','2','-update','1',d)
    elif tid=='screenshots': cmd=command('mkdir','--',d)+' && '+command('ffmpeg','-nostdin','-hide_banner','-n','-i',s,'-vf','fps=1','-q:v','2',str(Path(d)/'frame-%06d.jpg'))
    elif tid=='url':
        # Exclusive creation also refuses a dangling symlink or a pre-existing destination at run time.
        cmd=py('''import subprocess,sys
with open(sys.argv[2],'xb') as f:
    rc=subprocess.run(['curl','--disable','--fail','--location','--proto','=http,https','--proto-redir','=http,https','--show-error','--',sys.argv[1]],stdout=f).returncode
raise SystemExit(rc)
''',u,d)
    elif tid=='ytdlp': cmd=command('yt-dlp','--ignore-config','--no-playlist','--no-overwrites','--no-progress','-P',d,'--',u)
    elif tid=='aria2': cmd=command('aria2c','--no-conf','--allow-overwrite=false','--auto-file-renaming=false','--follow-torrent=false','--follow-metalink=false','--dir='+d,'--',u)
    else: raise ValueError('Template unavailable.')
    return dict(name=t['name'],command=cmd,cwd=HOME,priority='0',timeout=str(t['timeout']),interval='0')
