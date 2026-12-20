#!/usr/bin/env python3
"""Local, authenticated shell-job manager. Python 3.9+, Linux/Termux."""
import argparse
import contextlib
import fcntl
import hmac
import html
import json
import os
from pathlib import Path
import re
import secrets
import signal
import sqlite3
import subprocess
import sys
import threading
import time
from http import HTTPStatus
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlsplit

from resource_monitor import ResourceMonitor
from job_templates import TEMPLATES, BY_ID, build as build_template
import shutil

VERSION = '1.3.0'
STATES = ('queued', 'running', 'succeeded', 'failed', 'canceled', 'timed_out', 'interrupted')
TERMINAL = STATES[2:]

def now(): return time.time()
def esc(x): return html.escape(str(x if x is not None else ''), quote=True)
def stamp(t): return time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(t)) if t else '—'
def bounded(value, lo, hi, label):
    try: n = int(value)
    except (ValueError, TypeError): raise ValueError(f'{label} must be an integer.')
    if not lo <= n <= hi: raise ValueError(f'{label} must be between {lo} and {hi}.')
    return n

class Store:
    def __init__(self, root):
        self.root = Path(root).expanduser().resolve()
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        # Do not put the state directory on Android shared storage.
        self.logs = self.root / 'logs'; self.logs.mkdir(mode=0o700, exist_ok=True)
        self.db = self.root / 'jobs.sqlite3'
        self.password_file = self.root / 'password.txt'
        try:
            fd = os.open(self.password_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as f: f.write(secrets.token_urlsafe(24) + '\n')
        except FileExistsError: pass
        self.password = self.password_file.read_text().strip()
        if not self.password: raise RuntimeError('Password file is empty.')
        with self.connect() as db:
            db.execute('PRAGMA journal_mode=WAL')
            db.executescript('''
            CREATE TABLE IF NOT EXISTS jobs(
                id INTEGER PRIMARY KEY, name TEXT NOT NULL, command TEXT NOT NULL,
                cwd TEXT NOT NULL, priority INTEGER NOT NULL, timeout INTEGER NOT NULL,
                interval_min INTEGER NOT NULL, enabled INTEGER NOT NULL DEFAULT 1,
                next_run REAL, created REAL NOT NULL);
            CREATE TABLE IF NOT EXISTS runs(
                id INTEGER PRIMARY KEY, job_id INTEGER NOT NULL REFERENCES jobs(id),
                name TEXT NOT NULL, command TEXT NOT NULL, cwd TEXT NOT NULL,
                priority INTEGER NOT NULL, timeout INTEGER NOT NULL,
                state TEXT NOT NULL, queued REAL NOT NULL, started REAL, finished REAL,
                exit_code INTEGER, pid INTEGER, cancel_requested INTEGER NOT NULL DEFAULT 0,
                detail TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS id_counters(kind TEXT PRIMARY KEY,last_id INTEGER NOT NULL);
            INSERT OR IGNORE INTO id_counters SELECT 'jobs', COALESCE(MAX(id),0) FROM jobs;
            INSERT OR IGNORE INTO id_counters SELECT 'runs', COALESCE(MAX(id),0) FROM runs;
            CREATE INDEX IF NOT EXISTS queue_idx ON runs(state, priority DESC, id);
            CREATE INDEX IF NOT EXISTS runs_job_idx ON runs(job_id, state);
            ''')
    @contextlib.contextmanager
    def connect(self):
        db = sqlite3.connect(self.db, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA busy_timeout=10000')
        db.execute('PRAGMA foreign_keys=ON')
        try:
            with db: yield db
        finally: db.close()
    @staticmethod
    def allocate_id(db, kind):
        # Only internal table names, under the caller's BEGIN IMMEDIATE transaction.
        if kind not in ('jobs','runs'): raise ValueError('Invalid ID kind.')
        db.execute(f'UPDATE id_counters SET last_id=MAX(last_id,(SELECT COALESCE(MAX(id),0) FROM {kind}))+1 WHERE kind=?',(kind,))
        return db.execute('SELECT last_id FROM id_counters WHERE kind=?',(kind,)).fetchone()[0]
    @staticmethod
    def enqueue(db, j):
        ident=Store.allocate_id(db,'runs')
        db.execute('''INSERT INTO runs(id,job_id,name,command,cwd,priority,timeout,state,queued)
          VALUES(?,?,?,?,?,?,?,'queued',?)''', (ident,j['id'],j['name'],j['command'],j['cwd'],j['priority'],j['timeout'],now()))
        return ident
    @staticmethod
    def validate(p):
        name = p.get('name','').strip(); command = p.get('command','').strip()
        if not name or len(name)>120: raise ValueError('Enter a name of 1–120 characters.')
        if not command or len(command)>16000 or '\x00' in command: raise ValueError('Enter a command of 1–16000 characters.')
        cwd = str(Path(p.get('cwd','').strip() or str(Path.home())).expanduser().resolve())
        if not Path(cwd).is_dir(): raise ValueError('Working directory does not exist.')
        priority = bounded(p.get('priority','0'),-100,100,'Priority')
        timeout = bounded(p.get('timeout','0'),0,604800,'Timeout')
        interval = bounded(p.get('interval','0'),0,525600,'Interval')
        return name,command,cwd,priority,timeout,interval
    def create(self, p):
        name,command,cwd,priority,timeout,interval=self.validate(p)
        mode=p.get('mode','')
        if mode not in ('','save','run','schedule'): raise ValueError('Invalid creation mode.')
        if mode=='schedule' and not interval: raise ValueError('Enter a nonzero repeat interval for scheduled jobs.')
        enabled=0 if mode=='save' and interval else 1
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            ident=self.allocate_id(db,'jobs')
            db.execute('''INSERT INTO jobs(id,name,command,cwd,priority,timeout,interval_min,enabled,next_run,created)
                VALUES(?,?,?,?,?,?,?,?,?,?)''',(ident,name,command,cwd,priority,timeout,interval,enabled,now()+60*interval if interval and enabled else None,now()))
            j = db.execute('SELECT * FROM jobs WHERE id=?',(ident,)).fetchone()
            if mode=='run' or (not mode and (p.get('run_now') == '1' or not interval)): return self.enqueue(db,j)
        return None
    def edit(self, ident, p):
        name,command,cwd,priority,timeout,interval=self.validate(p)
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            j=db.execute('SELECT * FROM jobs WHERE id=?',(ident,)).fetchone()
            if not j: raise ValueError('Job not found.')
            enabled=int(p.get('enabled')=='1') if interval else 1
            if not interval or not enabled: next_run=None
            elif j['enabled'] and j['interval_min']==interval and j['next_run'] is not None: next_run=j['next_run']
            else: next_run=now()+60*interval
            db.execute('''UPDATE jobs SET name=?,command=?,cwd=?,priority=?,timeout=?,interval_min=?,enabled=?,next_run=? WHERE id=?''',
                       (name,command,cwd,priority,timeout,interval,enabled,next_run,ident))
            if p.get('update_queued')=='1':
                db.execute("UPDATE runs SET name=?,command=?,cwd=?,priority=?,timeout=? WHERE job_id=? AND state='queued'",
                           (name,command,cwd,priority,timeout,ident))
    def remove(self, kind, ident, confirmed):
        if not confirmed: raise ValueError('Confirm permanent deletion first.')
        # Serialize against claim/schedule/retry/edit; running jobs cannot disappear.
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if kind=='job':
                if not db.execute('SELECT 1 FROM jobs WHERE id=?',(ident,)).fetchone(): raise ValueError('Job not found.')
                rows=db.execute('SELECT id,state FROM runs WHERE job_id=?',(ident,)).fetchall()
                if any(r['state']=='running' for r in rows): raise ValueError('Cancel running jobs and wait for them to finish before deleting.')
                ids=[r['id'] for r in rows]
                # Preserve the high-water mark even for DBs touched by an older release.
                db.execute("UPDATE id_counters SET last_id=MAX(last_id,(SELECT COALESCE(MAX(id),0) FROM runs)) WHERE kind='runs'")
                db.execute("UPDATE id_counters SET last_id=MAX(last_id,(SELECT COALESCE(MAX(id),0) FROM jobs)) WHERE kind='jobs'")
                db.execute('DELETE FROM runs WHERE job_id=?',(ident,))
                db.execute('DELETE FROM jobs WHERE id=?',(ident,))
            elif kind=='run':
                r=db.execute('SELECT id,state FROM runs WHERE id=?',(ident,)).fetchone()
                if not r: raise ValueError('Run not found.')
                if r['state']=='running': raise ValueError('Cancel this run and wait for it to finish before deleting.')
                ids=[ident]
                db.execute("UPDATE id_counters SET last_id=MAX(last_id,(SELECT COALESCE(MAX(id),0) FROM runs)) WHERE kind='runs'")
                db.execute('DELETE FROM runs WHERE id=?',(ident,))
            else: raise ValueError('Invalid deletion type.')
        # Once committed, IDs are never reused by this version. A failed log unlink
        # cannot make another run inherit that log; report cleanup failures explicitly.
        failures=[]
        for rid in ids:
            try: self.log_path(rid).unlink(missing_ok=True)
            except OSError: failures.append(rid)
        return failures
    def action(self, action, ident):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            if action in ('run','pause','resume'):
                j = db.execute('SELECT * FROM jobs WHERE id=?',(ident,)).fetchone()
                if not j: raise ValueError('Job not found.')
                if action=='run': return self.enqueue(db,j)
                if not j['interval_min']: raise ValueError('Only recurring jobs can be paused.')
                db.execute('UPDATE jobs SET enabled=?,next_run=? WHERE id=?', (int(action=='resume'), now()+60*j['interval_min'] if action=='resume' else None, ident))
            elif action in ('cancel','retry'):
                r = db.execute('SELECT * FROM runs WHERE id=?',(ident,)).fetchone()
                if not r: raise ValueError('Run not found.')
                if action=='cancel':
                    if r['state']=='queued': db.execute("UPDATE runs SET state='canceled',finished=?,detail='Canceled before start' WHERE id=?",(now(),ident))
                    elif r['state']=='running': db.execute('UPDATE runs SET cancel_requested=1 WHERE id=?',(ident,))
                    else: raise ValueError('Run is already finished.')
                else:
                    if r['state'] not in TERMINAL: raise ValueError('Only completed runs can be retried.')
                    # Retry the original snapshot, not the edited definition.
                    return self.enqueue(db,dict(r, id=r['job_id']))
            else: raise ValueError('Unknown action.')
        return None
    def schedule(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            for j in db.execute('SELECT * FROM jobs WHERE enabled=1 AND interval_min>0 AND next_run<=?',(now(),)).fetchall():
                # Skip overlap and missed intervals instead of flooding the queue.
                active = db.execute("SELECT 1 FROM runs WHERE job_id=? AND state IN ('queued','running') LIMIT 1",(j['id'],)).fetchone()
                if not active: self.enqueue(db,j)
                db.execute('UPDATE jobs SET next_run=? WHERE id=?',(now()+60*j['interval_min'],j['id']))
    def claim(self):
        with self.connect() as db:
            db.execute('BEGIN IMMEDIATE')
            r = db.execute("SELECT * FROM runs WHERE state='queued' ORDER BY priority DESC,id LIMIT 1").fetchone()
            if r: db.execute("UPDATE runs SET state='running',started=? WHERE id=?",(now(),r['id']))
            return r
    def finish(self, ident, state, code=None, detail=''):
        with self.connect() as db: db.execute('UPDATE runs SET state=?,finished=?,exit_code=?,detail=?,pid=NULL WHERE id=?',(state,now(),code,detail,ident))
    def recover(self):
        with self.connect() as db: db.execute("UPDATE runs SET state='interrupted',finished=?,pid=NULL,detail='Manager restarted; check for orphaned processes before retry' WHERE state='running'",(now(),))
    def log_path(self, ident): return self.logs / f'{ident}.log'

class Worker(threading.Thread):
    def __init__(self,store,workers):
        super().__init__(name='job-worker',daemon=False); self.store=store; self.workers=workers; self.stop_event=threading.Event(); self.active={}
    def launch(self,r):
        ident=r['id']; f=None; proc=None
        try:
            f=self.store.log_path(ident).open('ab',buffering=0)
            f.write(f'[{stamp(now())}] Started run #{ident}\n'.encode())
            proc=subprocess.Popen(['bash','-c',r['command']],cwd=r['cwd'],stdin=subprocess.DEVNULL,stdout=f,stderr=subprocess.STDOUT,start_new_session=True)
            self.active[ident]={'proc':proc,'file':f,'start':time.monotonic(),'timeout':r['timeout'],'reason':None,'signal_at':None}
            with self.store.connect() as db: db.execute('UPDATE runs SET pid=? WHERE id=?',(proc.pid,ident))
        except Exception as e:
            if proc:
                self.active.pop(ident,None)
                try: os.killpg(proc.pid,signal.SIGKILL)
                except ProcessLookupError: pass
                proc.wait()
            if f: f.write(f'Launch error: {e}\n'.encode()); f.close()
            self.store.finish(ident,'failed',detail=f'Launch error: {e}')
    @staticmethod
    def send(proc,sig):
        try: os.killpg(proc.pid,sig)
        except ProcessLookupError: pass
    def tick(self,shutdown=False):
        with self.store.connect() as db:
            canceled={r[0] for r in db.execute("SELECT id FROM runs WHERE state='running' AND cancel_requested=1")}
        for ident,a in list(self.active.items()):
            p=a['proc']; code=p.poll(); elapsed=time.monotonic()-a['start']
            if not a['reason'] and code is None:
                reason='interrupted' if shutdown else 'canceled' if ident in canceled else 'timed_out' if a['timeout'] and elapsed>=a['timeout'] else None
                if reason:
                    a['reason']=reason; a['signal_at']=time.monotonic(); self.send(p,signal.SIGTERM)
            if a['reason']:
                # Give all children the full grace period even when the shell exits first.
                if time.monotonic()-a['signal_at']<2: continue
                self.send(p,signal.SIGKILL); code=p.poll()
            if code is not None:
                state=a['reason'] or ('succeeded' if code==0 else 'failed')
                a['file'].write(f'\n[{stamp(now())}] {state}; exit={code}\n'.encode()); a['file'].close()
                self.store.finish(ident,state,code); del self.active[ident]
        if not shutdown:
            self.store.schedule()
            while len(self.active)<self.workers and not self.stop_event.is_set():
                r=self.store.claim()
                if r is None: break
                self.launch(r)
    def run(self):
        try:
            while not self.stop_event.is_set():
                try: self.tick()
                except Exception as e: print(f'Worker error: {e}',file=sys.stderr,flush=True)
                self.stop_event.wait(.4)
        finally:
            while self.active:
                try: self.tick(shutdown=True)
                except Exception as e:
                    print(f'Shutdown error: {e}',file=sys.stderr,flush=True)
                    for a in self.active.values(): self.send(a['proc'],signal.SIGKILL)
                    break
                time.sleep(.1)

CSS='''
:root{color-scheme:light dark;--bg:#f3f5fa;--surface:#fff;--ink:#1d2435;--muted:#606c80;--line:#dbe0ea;--accent:#3159b8;--soft:#e7edfc}
@media(prefers-color-scheme:dark){:root{--bg:#10141e;--surface:#1c2433;--ink:#e5ebf7;--muted:#a9b5cc;--line:#374255;--accent:#abc2ff;--soft:#263751}}
*{box-sizing:border-box}body{margin:0;background:var(--bg);color:var(--ink);font:15px/1.5 system-ui,sans-serif}main{max-width:1180px;margin:auto;padding:20px}header{display:flex;align-items:center;justify-content:space-between;gap:12px}h1{font-size:26px;margin:0}h2{font-size:18px;margin:0 0 12px}p{margin:8px 0}a{color:var(--accent)}small,.muted{color:var(--muted)}.panel{background:var(--surface);border:1px solid var(--line);border-radius:16px;padding:18px;margin:16px 0}.stats{display:grid;grid-template-columns:repeat(auto-fit,minmax(110px,1fr));gap:8px;margin:18px 0}.stat{background:var(--surface);border:1px solid var(--line);border-radius:13px;padding:12px;text-decoration:none;color:var(--ink)}.stat strong{display:block;font-size:25px}.stat small{text-transform:capitalize}.fields{display:grid;grid-template-columns:repeat(auto-fit,minmax(190px,1fr));gap:12px}label{display:block;font-weight:600}input:not([type=checkbox]),textarea,select{display:block;width:100%;margin:5px 0 10px;padding:10px;border-radius:8px;border:1px solid var(--line);background:var(--bg);color:var(--ink);font:inherit}textarea,pre,code{font-family:ui-monospace,monospace}button,.button{border:1px solid var(--line);border-radius:9px;padding:8px 12px;background:var(--soft);color:var(--ink);font:inherit;cursor:pointer;text-decoration:none;display:inline-block}button.primary{background:var(--accent);color:var(--surface);border-color:var(--accent);font-weight:650}.actions{display:flex;gap:6px;flex-wrap:wrap}.actions form,header form{margin:0}.scroll{overflow-x:auto}table{border-collapse:collapse;width:100%;text-align:left}th,td{padding:10px 8px;border-bottom:1px solid var(--line);vertical-align:top}th{font-size:12px;text-transform:uppercase;color:var(--muted)}.status{display:inline-block;border:1px solid var(--line);border-radius:30px;padding:3px 9px;font-size:12px;white-space:nowrap}.succeeded{color:#16834e}.failed,.timed_out{color:#c35b50}.running{color:var(--accent)}.notice{border-left:3px solid var(--accent);padding:8px 12px;overflow-wrap:anywhere}pre{white-space:pre-wrap;overflow-wrap:anywhere;background:var(--bg);padding:16px;border-radius:8px;max-height:70vh;overflow:auto}details summary{cursor:pointer;font-weight:650}.login{max-width:450px;margin:10vh auto}footer{color:var(--muted);font-size:12px;margin-top:24px}nav{display:flex;gap:10px;flex-wrap:wrap;margin:12px 0}@media(max-width:600px){main{padding:12px}.panel{padding:12px}h1{font-size:21px}th,td{padding:8px 5px}}
'''
CSS += """
.danger{color:var(--ink);border:1px solid #b94c48;background:var(--surface)}button.danger{background:#a72e32;color:white;border-color:#a72e32}.danger-note{border-left:3px solid #b94c48;padding:8px 12px}.job-form-actions{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin-top:14px}

.resource-head{display:flex;justify-content:space-between;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:12px}.resource-head h2{margin:0}.resource-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(210px,1fr));gap:10px}.metric{padding:13px;border:1px solid var(--line);border-radius:12px;background:var(--bg);min-width:0}.metric h3{font-size:13px;font-weight:600;margin:0 0 5px;color:var(--muted)}.metric-value{display:block;font-size:22px;font-weight:650;overflow-wrap:anywhere;font-variant-numeric:tabular-nums}.metric-detail{display:block;overflow-wrap:anywhere;font-size:12px}.metric progress{display:block;width:100%;height:8px;margin:8px 0;accent-color:var(--accent)}.metric progress[hidden]{display:none}.resource-foot{margin-top:12px;display:block}.resource-head button:disabled{opacity:.6;cursor:default}@media(max-width:480px){.resource-grid{grid-template-columns:repeat(2,minmax(0,1fr))}.metric{padding:10px}.metric-value{font-size:18px}.metric-detail{font-size:11px}}
"""

CSS += """
.template-grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(235px,1fr));gap:12px}.template-card{border:1px solid var(--line);background:var(--bg);border-radius:12px;padding:14px;display:flex;flex-direction:column;gap:5px}.template-card h3{margin:0;font-size:16px}.template-card p{flex:1}.template-card .button{align-self:flex-start}.template-group{margin-top:20px}.template-nav{display:flex;flex-wrap:wrap;gap:8px}
"""

def resource_panel(snapshot):
    cards=[]
    for m in snapshot['cards']:
        p=m['percent']
        bar=f'<progress max="100" value="{0 if p is None else p}" aria-label="{esc(m["title"])} usage"{" hidden" if p is None else ""}></progress>'
        cards.append(f'<article class="metric" id="metric-{esc(m["id"])}"><h3>{esc(m["title"])}</h3><strong class="metric-value">{esc(m["value"])}</strong>{bar}<small class="metric-detail">{esc(m["detail"])}</small></article>')
    return '<section class="panel" id="resources"><div class="resource-head"><div><h2>System resources</h2><small id="resource-status">Snapshot · '+esc(stamp(snapshot['sampled_at']))+'</small></div><button type="button" id="resource-refresh">Refresh</button></div><div class="resource-grid">'+''.join(cards)+'</div><small class="resource-foot">Storage paths may share the same filesystem; do not add their capacities. Android may restrict system metrics. Worker availability shows queue slots, not guaranteed CPU/RAM capacity. Monitoring is informational and does not throttle jobs.</small><noscript><p>JavaScript is disabled; reload the page to update readings.</p></noscript></section><script src="/assets/resources.js" defer></script>'

def page(title, body):
    return ('<!doctype html><html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>'+esc(title)+' · Web Job Manager</title><style>'+CSS+'</style><body><main>'+body+'<footer>Web Job Manager '+VERSION+' · Local shell access · Keep private</footer></main></body></html>').encode()

def form_button(action,ident,csrf,label):
    return f'<form method="post" action="/action"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="action" value="{esc(action)}"><input type="hidden" name="id" value="{ident}"><button>{esc(label)}</button></form>'

def link_button(path, label, danger=False):
    return f'<a class="button{" danger" if danger else ""}" href="{esc(path)}">{esc(label)}</a>'

def tag(s): return f'<span class="status {esc(s)}">{esc(s.replace("_"," "))}</span>'

class Server(ThreadingHTTPServer):
    daemon_threads=True
    allow_reuse_address=True
    def __init__(self,port,store,workers):
        super().__init__(('127.0.0.1',port),Handler); self.store=store; self.workers=workers; self.sessions={}; self.session_lock=threading.Lock(); self.failures=[]; self.resources=ResourceMonitor(store.root)
    def session(self,token):
        with self.session_lock:
            s=self.sessions.get(token)
            if s and s[1]>now(): return s[0]
            self.sessions.pop(token,None); return None
    def new_session(self):
        token=secrets.token_urlsafe(32); csrf=secrets.token_urlsafe(24)
        with self.session_lock:
            self.sessions={k:v for k,v in self.sessions.items() if v[1]>now()}
            if len(self.sessions)>=100: self.sessions.pop(next(iter(self.sessions)))
            self.sessions[token]=(csrf,now()+12*3600)
        return token

class Handler(BaseHTTPRequestHandler):
    server_version='WebJobManager/'+VERSION; sys_version=''
    def setup(self):
        super().setup(); self.connection.settimeout(15)
    def log_message(self,fmt,*args):
        # Never print request URLs, credentials, or commands into access logs.
        pass
    def send_html(self,title,body,status=200,cookie=None):
        data=page(title,body); self.send_response(status); self.headers_common(); self.send_header('Content-Type','text/html; charset=utf-8'); self.send_header('Content-Length',str(len(data)))
        if cookie: self.send_header('Set-Cookie',cookie)
        self.end_headers(); self.wfile.write(data)
    def headers_common(self):
        self.send_header('Cache-Control','no-store'); self.send_header('X-Content-Type-Options','nosniff'); self.send_header('X-Frame-Options','DENY'); self.send_header('Referrer-Policy','same-origin'); self.send_header('Content-Security-Policy',"default-src 'none'; style-src 'unsafe-inline'; script-src 'self'; connect-src 'self'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
    def send_bytes(self,data,content_type,status=200):
        self.send_response(status); self.headers_common(); self.send_header('Content-Type',content_type); self.send_header('Content-Length',str(len(data))); self.end_headers(); self.wfile.write(data)
    def send_json(self,data,status=200):
        self.send_bytes(json.dumps(data,allow_nan=False).encode('utf-8'),'application/json; charset=utf-8',status)
    def redirect(self,path='/',cookie=None):
        self.send_response(303); self.headers_common(); self.send_header('Location',path); self.send_header('Content-Length','0')
        if cookie: self.send_header('Set-Cookie',cookie)
        self.end_headers()
    def valid_host(self):
        host=self.headers.get('Host','').lower(); port=self.server.server_port
        return host in (f'127.0.0.1:{port}',f'localhost:{port}') or (port==80 and host in ('127.0.0.1','localhost'))
    def token(self):
        try:
            c=SimpleCookie(self.headers.get('Cookie','')); return c['wjm_session'].value if 'wjm_session' in c else ''
        except Exception: return ''
    def login(self,msg='',status=200):
        self.send_html('Sign in',f'<section class="panel login"><h1>Web Job Manager</h1><p>Sign in with the local manager password.</p>{("<p class=notice>"+esc(msg)+"</p>") if msg else ""}<form method="post" action="/login"><label>Password<input type="password" name="password" required autocomplete="current-password"></label><button class="primary">Sign in</button></form><p class="muted">Retrieve it with <code>bash wjm.sh password</code>.</p></section>',status)
    def check(self):
        if not self.valid_host(): self.send_html('Denied','<h1>Invalid Host header</h1>',403); return False
        return True
    def do_GET(self):
        if not self.check(): return
        path=urlsplit(self.path); csrf=self.server.session(self.token())
        if path.path in ('/api/resources','/assets/resources.js'):
            if not csrf: self.send_json({'error':'Authentication required'},401); return
            # No CORS headers, and reject explicitly foreign or opaque origins.
            origin=self.headers.get('Origin')
            if origin and origin!='http://'+self.headers.get('Host',''):
                self.send_json({'error':'Cross-origin request denied'},403); return
            if path.path=='/assets/resources.js':
                self.send_bytes(Path(__file__).with_name('resources.js').read_bytes(),'text/javascript; charset=utf-8'); return
            with self.server.store.connect() as db:
                counts={state: db.execute('SELECT count(*) FROM runs WHERE state=?',(state,)).fetchone()[0] for state in ('queued','running')}
            self.send_json(self.server.resources.snapshot(self.server.workers,counts)); return
        if not csrf: self.login(); return
        if path.path=='/': self.dashboard(csrf,parse_qs(path.query)); return
        if path.path=='/templates':
            self.templates(csrf,parse_qs(path.query)); return
        if path.path=='/run':
            try: ident=int(parse_qs(path.query).get('id',[''])[0]); self.run_detail(csrf,ident)
            except (ValueError,OverflowError): self.send_html('Invalid','<p>Invalid run ID.</p>',400)
            return
        if path.path in ('/edit-job','/delete-job','/delete-run'):
            try:
                ident=bounded(parse_qs(path.query).get('id',[''])[0],1,2**63-1,'ID')
                if path.path=='/edit-job': self.edit_job(csrf,ident)
                else: self.confirm_delete(csrf,'job' if path.path=='/delete-job' else 'run',ident)
            except (ValueError,OverflowError) as e: self.send_html('Invalid',f'<p>{esc(e)}</p>',400)
            return
        self.send_html('Not found','<p>Page not found. <a href="/">Dashboard</a></p>',404)
    def do_POST(self):
        if not self.check(): return
        origin=self.headers.get('Origin')
        if origin and origin != 'http://'+self.headers.get('Host',''): self.send_html('Denied','<p>Cross-origin request denied.</p>',403); return
        try:
            length=int(self.headers.get('Content-Length','0'))
            if not 0<=length<=100000 or self.headers.get_content_type()!='application/x-www-form-urlencoded': raise ValueError()
            p={k:v[-1] for k,v in parse_qs(self.rfile.read(length).decode('utf-8'),keep_blank_values=True,max_num_fields=30).items()}
        except (ValueError,UnicodeError): self.send_html('Invalid','<p>Invalid request.</p>',400); return
        if self.path=='/login':
            with self.server.session_lock:
                self.server.failures=[t for t in self.server.failures if t>now()-60]
                blocked=len(self.server.failures)>=8
                valid=not blocked and hmac.compare_digest(p.get('password','').encode(),self.server.store.password.encode())
                if not valid and not blocked: self.server.failures.append(now())
            if blocked: self.login('Too many attempts; try again in one minute.',429); return
            if not valid: self.login('Incorrect password.',403); return
            token=self.server.new_session(); self.redirect('/',f'wjm_session={token}; Path=/; HttpOnly; SameSite=Strict; Max-Age=43200'); return
        csrf=self.server.session(self.token())
        if not csrf or not hmac.compare_digest(p.get('csrf','').encode(),csrf.encode()): self.send_html('Denied','<p>Invalid session or form token. <a href="/">Sign in again</a>.</p>',403); return
        try:
            if self.path=='/logout':
                with self.server.session_lock: self.server.sessions.pop(self.token(),None)
                self.redirect('/', 'wjm_session=; Path=/; HttpOnly; SameSite=Strict; Max-Age=0'); return
            if self.path=='/template-preview':
                self.template_preview(csrf,p); return
            if self.path=='/create': ident=self.server.store.create(p)
            elif self.path=='/action': ident=self.server.store.action(p.get('action',''),bounded(p.get('id'),1,2**63-1,'ID'))
            elif self.path=='/edit-job':
                self.server.store.edit(bounded(p.get('id'),1,2**63-1,'ID'),p); ident=None
            elif self.path in ('/delete-job','/delete-run'):
                failures=self.server.store.remove('job' if self.path=='/delete-job' else 'run',bounded(p.get('id'),1,2**63-1,'ID'),p.get('confirm')=='1')
                if failures:
                    self.send_html('Deleted with warning',f'<h1>Deleted</h1><p class="notice">Database records were deleted, but some log files could not be removed. Check the data logs directory for run IDs {esc(", ".join(map(str,failures)))}.</p><a href="/">Dashboard</a>'); return
                ident=None
            else: self.send_html('Not found','<p>Unknown action.</p>',404); return
            self.redirect(f'/run?id={ident}' if ident else '/')
        except (ValueError,OSError) as e: self.send_html('Action failed',f'<p class="notice">{esc(e)}</p><a href="/">Return to dashboard</a>',400)
    def dashboard(self,csrf,q):
        state=q.get('state',[''])[0]; state=state if state in STATES else ''
        try: offset=max(0,min(1000000,int(q.get('offset',['0'])[0])))
        except ValueError: offset=0
        with self.server.store.connect() as db:
            counts={r['state']:r['n'] for r in db.execute('SELECT state,count(*) n FROM runs GROUP BY state')}
            jobs=db.execute('SELECT * FROM jobs ORDER BY id DESC LIMIT 200').fetchall()
            runs=db.execute('SELECT * FROM runs '+('WHERE state=? ' if state else '')+'ORDER BY id DESC LIMIT 51 OFFSET ?',((state,offset) if state else (offset,))).fetchall()
        stats=''.join(f'<a class="stat" href="/?state={s}"><strong>{counts.get(s,0)}</strong><small>{s.replace("_"," ")}</small></a>' for s in STATES)
        body=f'''<header><div><h1>Job Manager</h1><small>Local queue · {self.server.workers} worker slots</small></div><form method="post" action="/logout"><input type="hidden" name="csrf" value="{esc(csrf)}"><button>Sign out</button></form></header><div class="stats">{stats}</div>{resource_panel(self.server.resources.snapshot(self.server.workers,counts))}
        <section class="panel"><h2>Built-in job templates</h2><p>Choose from ready-to-use system, storage, backup, database, media and download jobs. Configure paths, preview the command, then save or run.</p><a class="button" href="/templates">Browse {len(TEMPLATES)} job templates</a></section><section class="panel"><h2>Create job</h2><form method="post" action="/create"><input type="hidden" name="csrf" value="{esc(csrf)}"><label>Job name<input name="name" required maxlength="120" placeholder="Example: Batch media conversion"></label><label>Bash command / script<textarea name="command" rows="4" maxlength="16000" required placeholder="bash ~/scripts/task.sh"></textarea></label><div class="fields"><label>Working directory<input name="cwd" value="{esc(Path.home())}"></label><label>Priority (higher first)<input type="number" name="priority" value="0" min="-100" max="100" required></label><label>Timeout (seconds; 0 = none)<input type="number" name="timeout" value="0" min="0" max="604800" required></label><label>Repeat interval (minutes; 0 = once)<input type="number" name="interval" value="0" min="0" max="525600" required></label></div><label>Creation mode<select name="mode"><option value="run">Queue immediately</option><option value="save">Save only (pause any schedule)</option><option value="schedule">Schedule only (nonzero interval required)</option></select></label><p><button class="primary">Create job</button></p><small>Recurring jobs skip overlapping and missed intervals. Commands execute with your account permissions.</small></form></section>'''
        body+='<section class="panel"><h2>Run history</h2><nav><a href="/">All runs</a><a href="/?state='+state+'&amp;offset='+str(offset)+'">Refresh</a></nav><div class="scroll"><table><thead><tr><th>ID / name</th><th>Status</th><th>Priority</th><th>Queued</th><th>Exit</th><th>Actions</th></tr></thead><tbody>'
        for r in runs[:50]:
            action=form_button('cancel' if r['state'] in ('queued','running') else 'retry',r['id'],csrf,'Cancel' if r['state'] in ('queued','running') else 'Run again')
            action+=link_button('/edit-job?id='+str(r['job_id']),'Edit job')
            if r['state']!='running': action+=link_button('/delete-run?id='+str(r['id']),'Delete run',True)
            body+=f'<tr><td><a href="/run?id={r["id"]}">#{r["id"]} {esc(r["name"])}</a></td><td>{tag(r["state"])} {"(cancel requested)" if r["cancel_requested"] and r["state"]=="running" else ""}</td><td>{r["priority"]}</td><td>{stamp(r["queued"])}</td><td>{esc(r["exit_code"])}</td><td><div class="actions">{action}</div></td></tr>'
        if not runs: body+='<tr><td colspan="6">No runs.</td></tr>'
        body+='</tbody></table></div><nav>'
        if offset: body+=f'<a href="/?state={state}&amp;offset={max(0,offset-50)}">Newer</a>'
        if len(runs)>50: body+=f'<a href="/?state={state}&amp;offset={offset+50}">Older</a>'
        body+='</nav></section><section class="panel"><h2>Saved jobs and schedules</h2><div class="scroll"><table><thead><tr><th>ID / name</th><th>Interval</th><th>Next run</th><th>Actions</th></tr></thead><tbody>'
        for j in jobs:
            actions=form_button('run',j['id'],csrf,'Run now')+link_button('/edit-job?id='+str(j['id']),'Edit')+link_button('/delete-job?id='+str(j['id']),'Delete job',True)
            if j['interval_min']: actions+=form_button('pause' if j['enabled'] else 'resume',j['id'],csrf,'Pause schedule' if j['enabled'] else 'Resume schedule')
            body+=f'<tr><td>#{j["id"]} {esc(j["name"])}</td><td>{str(j["interval_min"])+" min" if j["interval_min"] else "Once"}</td><td>{stamp(j["next_run"]) if j["enabled"] else "Paused"}</td><td><div class="actions">{actions}</div></td></tr>'
        if not jobs: body+='<tr><td colspan="4">No saved jobs.</td></tr>'
        body+='</tbody></table></div><small>Latest 200 job definitions shown.</small></section>'
        self.send_html('Dashboard',body)
    def templates(self,csrf,q):
        tid=q.get('id',[''])[0]
        head='<nav><a href="/">Dashboard</a><a href="/templates">All templates</a></nav>'
        if tid:
            t=BY_ID.get(tid)
            if not t: self.send_html('Missing',head+'<p>Unknown job template.</p>',404); return
            fields=''.join(f'<label>{esc(f["label"])}<input name="{esc(f["key"])}" value="{esc(f["default"])}" maxlength="4096" required></label>' for f in t['fields'])
            body=head+f'''<section class="panel"><h1>{esc(t['name'])}</h1><p>{esc(t['description'])}</p><p class="muted">Requires: {esc(t['tool'])}. Paths refer to files on the server, not the browser. Use absolute paths or ~. Downloads require permission to access and save the content.</p><form method="post" action="/template-preview"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="template" value="{esc(tid)}">{fields}<button class="primary">Preview editable job</button></form></section>'''
            self.send_html('Configure template',body); return
        groups=list(dict.fromkeys(t['group'] for t in TEMPLATES))
        group=q.get('group',[''])[0]
        body=head+'<section class="panel"><h1>Job template library</h1><p>Templates are never executed or added automatically. Select a template, configure its inputs, and review the full command. Existing jobs remain unchanged.</p><div class="template-nav">'+link_button('/templates','All')
        for g in groups: body+=link_button('/templates?group='+g,g)
        body+='</div><small>Optional command-line programs must be installed separately. Backups and conversions create new files; reports never delete source data.</small></section>'
        for g in groups:
            if group and group!=g: continue
            body+=f'<section class="panel template-group"><h2>{esc(g)}</h2><div class="template-grid">'
            for t in TEMPLATES:
                if t['group']!=g: continue
                required={'processes':['ps'],'updates':['apt'],'folders':['du','sort'],'probe':['ffprobe'],'remux':['ffmpeg'],'convert':['ffmpeg'],'batch-mp4':['ffmpeg'],'screenshots':['ffmpeg'],'thumbnail':['ffmpeg'],'url':['curl'],'ytdlp':['yt-dlp'],'aria2':['aria2c']}.get(t['id'],[])
                missing=[x for x in required if not shutil.which(x)]
                available='Missing: '+', '.join(missing) if missing else 'Required executables found (capabilities not tested)'
                body+=f'<article class="template-card"><h3>{esc(t["name"])}</h3><p>{esc(t["description"])}</p><small>{esc(t["tool"])} · {esc(available)}</small>{link_button("/templates?id="+t["id"],"Configure")}</article>'
            body+='</div></section>'
        self.send_html('Job templates',body)
    def template_preview(self,csrf,p):
        t=BY_ID.get(p.get('template',''))
        if not t: raise ValueError('Unknown job template.')
        job=build_template(t['id'],p)
        self.send_html('Review job',f'''<nav><a href="/">Dashboard</a><a href="/templates?id={esc(t['id'])}">Configure again</a></nav><section class="panel"><h1>Review template job</h1><p>{esc(t['description'])}</p><p class="notice">Nothing has run yet. Review the command and paths. A failed write job can leave partial output; inspect the log and output before retrying. Repeating a fixed-output job may fail if the output already exists.</p><form method="post" action="/create"><input type="hidden" name="csrf" value="{esc(csrf)}"><label>Job name<input name="name" value="{esc(job['name'])}" maxlength="120" required></label><label>Bash command / script<textarea name="command" rows="12" maxlength="16000" required>{esc(job['command'])}</textarea></label><div class="fields"><label>Working directory<input name="cwd" value="{esc(job['cwd'])}"></label><label>Priority<input type="number" name="priority" value="{esc(job['priority'])}" min="-100" max="100" required></label><label>Timeout (seconds)<input type="number" name="timeout" value="{esc(job['timeout'])}" min="0" max="604800" required></label><label>Repeat interval (minutes; 0 = manual)<input type="number" name="interval" value="0" min="0" max="525600" required></label></div><label>Creation mode<select name="mode"><option value="save" selected>Save only (pause any schedule)</option><option value="run">Queue immediately</option><option value="schedule">Schedule only (nonzero interval required)</option></select></label><div class="job-form-actions"><button class="primary">Create job</button>{link_button('/templates','Cancel')}</div></form></section>''')
    def edit_job(self,csrf,ident):
        with self.server.store.connect() as db:
            j=db.execute('SELECT * FROM jobs WHERE id=?',(ident,)).fetchone()
            queued=db.execute("SELECT count(*) FROM runs WHERE job_id=? AND state='queued'",(ident,)).fetchone()[0]
        if not j: self.send_html('Missing','<p>Job not found. <a href="/">Dashboard</a></p>',404); return
        self.send_html('Edit job',f'''<nav><a href="/">Dashboard</a></nav><section class="panel"><h1>Edit job #{ident}</h1><p class="muted">Changes affect future runs. Existing running jobs and completed history are not changed.</p><form method="post" action="/edit-job"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="id" value="{ident}"><label>Job name<input name="name" value="{esc(j['name'])}" maxlength="120" required></label><label>Bash command / script<textarea name="command" rows="8" maxlength="16000" required>{esc(j['command'])}</textarea></label><div class="fields"><label>Working directory<input name="cwd" value="{esc(j['cwd'])}"></label><label>Priority (higher first)<input type="number" name="priority" value="{j['priority']}" min="-100" max="100" required></label><label>Timeout (seconds; 0 = none)<input type="number" name="timeout" value="{j['timeout']}" min="0" max="604800" required></label><label>Repeat interval (minutes; 0 = once)<input type="number" name="interval" value="{j['interval_min']}" min="0" max="525600" required></label></div><label><input type="checkbox" name="enabled" value="1" {'checked' if j['enabled'] else ''}> Enable recurring schedule (if interval is nonzero)</label><label><input type="checkbox" name="update_queued" value="1" checked> Also update runs still queued when saving (currently {queued})</label><p class="muted">Saving does not launch a new run. Use Run now from the dashboard when ready. If the interval changes or a paused schedule is enabled, the next run is calculated from the save time.</p><div class="job-form-actions"><button class="primary">Save changes</button>{link_button('/','Cancel')}</div></form></section>''')
    def confirm_delete(self,csrf,kind,ident):
        with self.server.store.connect() as db:
            if kind=='job':
                item=db.execute('SELECT * FROM jobs WHERE id=?',(ident,)).fetchone()
                rows=db.execute('SELECT state,count(*) n FROM runs WHERE job_id=? GROUP BY state',(ident,)).fetchall()
                counts={r['state']:r['n'] for r in rows}
                running=counts.get('running',0)
                summary=f"This permanently removes the saved job, its schedule, all {sum(counts.values())} current run records (including {counts.get('queued',0)} queued) and their output logs. It also removes any runs added before confirmation."
            else:
                item=db.execute('SELECT * FROM runs WHERE id=?',(ident,)).fetchone()
                running=int(bool(item and item['state']=='running'))
                summary='This permanently removes the selected run and its output log. A queued run will not execute. The saved job and its recurring schedule remain.'
        if not item: self.send_html('Missing','<p>Item not found. <a href="/">Dashboard</a></p>',404); return
        if running:
            self.send_html('Cannot delete',f'<nav><a href="/">Dashboard</a></nav><section class="panel"><h1>Cannot delete {kind} #{ident}</h1><p>Cancel running jobs and wait for them to finish first. For recurring jobs, pause the schedule to prevent new runs.</p></section>',409); return
        self.send_html('Confirm deletion',f'''<nav><a href="/">Dashboard</a></nav><section class="panel"><h1>Delete {kind} #{ident}?</h1><p><strong>{esc(item['name'])}</strong></p><p class="danger-note">{esc(summary)} This cannot be undone from the dashboard. It does not delete files produced by the job.</p><form method="post" action="/delete-{kind}"><input type="hidden" name="csrf" value="{esc(csrf)}"><input type="hidden" name="id" value="{ident}"><label><input type="checkbox" name="confirm" value="1" required> I understand and confirm permanent deletion.</label><div class="job-form-actions"><button class="danger">Delete {kind} permanently</button>{link_button('/','Keep '+kind)}</div></form></section>''')
    def run_detail(self,csrf,ident):
        with self.server.store.connect() as db: r=db.execute('SELECT * FROM runs WHERE id=?',(ident,)).fetchone()
        if not r: self.send_html('Missing','<p>Run not found.</p>',404); return
        log=self.server.store.log_path(ident); text='No output yet.'; prefix=''
        try:
            with log.open('rb') as f:
                f.seek(0,2); size=f.tell(); f.seek(max(0,size-65536)); text=f.read(65536).decode('utf-8','replace')
                if size>65536: prefix='[Showing last 64 KiB]\n'
        except FileNotFoundError: pass
        action=form_button('cancel' if r['state'] in ('queued','running') else 'retry',ident,csrf,'Cancel' if r['state'] in ('queued','running') else 'Run again')
        action+=link_button('/edit-job?id='+str(r['job_id']),'Edit job')
        if r['state']!='running': action+=link_button('/delete-run?id='+str(ident),'Delete run',True)
        self.send_html(f'Run {ident}',f'<nav><a href="/">Dashboard</a><a href="/run?id={ident}">Refresh output</a></nav><section class="panel"><h1>#{ident} {esc(r["name"])}</h1><p>{tag(r["state"])} {esc(r["detail"])}</p><p>Queued: {stamp(r["queued"])} · Started: {stamp(r["started"])} · Finished: {stamp(r["finished"])} · PID: {esc(r["pid"])} · Exit: {esc(r["exit_code"])}</p><p>Working directory: <code>{esc(r["cwd"])}</code></p><details><summary>Command</summary><pre>{esc(r["command"])}</pre></details><div class="actions">{action}</div></section><section class="panel"><h2>Combined output (stdout + stderr)</h2><pre>{esc(prefix+text)}</pre></section>')

@contextlib.contextmanager
def lock_file(root):
    with (root/'manager.lock').open('a+') as f:
        fcntl.flock(f,fcntl.LOCK_EX|fcntl.LOCK_NB)
        try: yield
        finally: fcntl.flock(f,fcntl.LOCK_UN)

def running(root):
    try:
        with lock_file(root): return False
    except BlockingIOError: return True

def info(root):
    try: return json.loads((root/'server.json').read_text())
    except (OSError,ValueError): return {}

def serve(store,port,workers):
    with lock_file(store.root):
        server=Server(port,store,workers); store.recover(); worker=Worker(store,workers)
        stop=threading.Event(); server.timeout=.4
        def halt(*_): stop.set(); worker.stop_event.set()
        signal.signal(signal.SIGINT,halt); signal.signal(signal.SIGTERM,halt)
        (store.root/'server.json').write_text(json.dumps({'pid':os.getpid(),'port':server.server_port,'workers':workers}))
        print(f'Web Job Manager {VERSION}: http://127.0.0.1:{server.server_port}',flush=True)
        worker.start()
        try:
            while not stop.is_set(): server.handle_request()
        finally:
            server.server_close(); worker.stop_event.set(); worker.join(); (store.root/'server.json').unlink(missing_ok=True)

def main():
    os.umask(0o077)
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action',choices=['serve','start','stop','status','password','logs'])
    parser.add_argument('--data',default=os.environ.get('WJM_DATA',str(Path.home()/'.local/share/webjobmanager')))
    parser.add_argument('--port',type=int,default=int(os.environ.get('WJM_PORT','8770')))
    parser.add_argument('--workers',type=int,default=int(os.environ.get('WJM_WORKERS','2')))
    args=parser.parse_args(); store=Store(args.data); root=store.root
    if not 1024<=args.port<=65535 or not 1<=args.workers<=16: parser.error('Port must be 1024–65535 and workers 1–16.')
    if args.action=='password': print(store.password); return
    if args.action=='logs': print(root/'server.log'); return
    if args.action=='status': print('Running: '+str(info(root)) if running(root) else 'Stopped'); return
    if args.action=='serve':
        try: serve(store,args.port,args.workers)
        except (OSError,BlockingIOError) as e: sys.exit(f'Unable to start: {e}')
        return
    if args.action=='start':
        if running(root): print('Already running:',info(root)); return
        with (root/'server.log').open('ab') as log:
            p=subprocess.Popen([sys.executable,str(Path(__file__).resolve()),'serve','--data',str(root),'--port',str(args.port),'--workers',str(args.workers)],stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,start_new_session=True)
        for _ in range(60):
            if p.poll() is not None: sys.exit(f'Start failed. See {root/"server.log"}')
            s=info(root)
            if running(root) and s.get('pid')==p.pid: print(f'Running: http://127.0.0.1:{s["port"]}'); return
            time.sleep(.1)
        sys.exit(f'Start not confirmed. See {root/"server.log"}')
    if args.action=='stop':
        if not running(root): print('Already stopped'); return
        pid=info(root).get('pid')
        if not isinstance(pid,int) or pid<=1: sys.exit('Missing server PID; cannot safely stop.')
        try:
            cmd=Path(f'/proc/{pid}/cmdline').read_bytes().split(b'\0')
            if os.fsencode(str(Path(__file__).resolve())) not in cmd or b'serve' not in cmd: sys.exit('PID does not match this manager; refusing to signal.')
            os.kill(pid,signal.SIGTERM)
        except OSError as e: sys.exit(f'Unable to stop safely: {e}')
        for _ in range(100):
            if not running(root): print('Stopped'); return
            time.sleep(.1)
        sys.exit('Shutdown not confirmed; check server log and status.')

if __name__=='__main__': main()
