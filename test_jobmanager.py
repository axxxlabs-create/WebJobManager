#!/usr/bin/env python3
"""Offline integration smoke test. Uses a temporary private data directory."""
import contextlib
import http.cookiejar
import json
import re
import socket
import sqlite3
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import build_opener, HTTPCookieProcessor, Request
from urllib.error import HTTPError

APP = Path(__file__).with_name('jobmanager.py').resolve()

class IntegrationTest(unittest.TestCase):
    def test_full_lifecycle(self):
        with tempfile.TemporaryDirectory() as d:
            root=Path(d)
            with socket.socket() as s:
                s.bind(('127.0.0.1',0)); port=s.getsockname()[1]
            cmd=[sys.executable,str(APP),'serve','--data',d,'--port',str(port),'--workers','1']
            base=f'http://127.0.0.1:{port}'
            client=build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
            def get(path='/'): return client.open(base+path,timeout=5).read().decode()
            def post(path,data,origin=None):
                headers={} if origin is None else {'Origin':origin}
                return client.open(Request(base+path,data=urlencode(data).encode(),headers=headers),timeout=5).read().decode()
            def wait(fn,seconds=10):
                until=time.monotonic()+seconds
                while time.monotonic()<until:
                    try:
                        result=fn()
                        if result: return result
                    except (OSError,sqlite3.Error): pass
                    time.sleep(.1)
                self.fail('Condition did not become true')
            def query(sql,args=()):
                with contextlib.closing(sqlite3.connect(root/'jobs.sqlite3')) as db:
                    db.row_factory=sqlite3.Row
                    return db.execute(sql,args).fetchone()
            def latest(name): return query('SELECT * FROM runs WHERE name=? ORDER BY id DESC LIMIT 1',(name,))
            def state(name,expected):
                r=latest(name); return r if r and r['state']==expected else None
            def create(name,command,**kw):
                post('/create',dict(name=name,command=command,cwd=d,priority='0',timeout='0',interval='0',run_now='1',csrf=csrf,**{}) | kw,base)
                return latest(name)
            def action(name,ident): return post('/action',dict(action=name,id=ident,csrf=csrf))
            def start():
                p=subprocess.Popen(cmd,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
                wait(lambda: 'Sign in' in get()); return p
            def stop(p): p.terminate(); p.wait(timeout=10); self.assertEqual(p.returncode,0)
            p=start()
            try:
                self.assertIn('Sign in',get())
                for path in ('/api/resources','/assets/resources.js'):
                    with self.assertRaises(HTTPError) as denied: get(path)
                    self.assertEqual(denied.exception.code,401)
                with client.open(base,timeout=5) as response:
                    self.assertEqual(response.headers.get('Referrer-Policy'),'same-origin')
                for origin in ('null','http://evil.example',f'http://localhost:{port}'):
                    with self.assertRaises(HTTPError) as denied:
                        post('/login',{'password':(root/'password.txt').read_text().strip()},origin)
                    self.assertEqual(denied.exception.code,403)
                    self.assertIn(b'Cross-origin request denied.',denied.exception.read())
                with self.assertRaises(HTTPError) as e: post('/create',{'name':'unauthorized','command':'echo forbidden'})
                self.assertEqual(e.exception.code,403)
                with self.assertRaises(HTTPError) as e: client.open(Request(base+'/',headers={'Host':'evil.example'}))
                self.assertEqual(e.exception.code,403)
                html=post('/login',{'password':(root/'password.txt').read_text().strip()},base)
                csrf=re.search(r'name="csrf" value="([^"]+)"',html).group(1)
                self.assertIn('Create job',html)
                self.assertIn('System resources',html)
                self.assertIn('id="metric-workers"',html)
                self.assertIn('src="/assets/resources.js"',html)
                def metrics():
                    return {m['id']:m for m in json.loads(get('/api/resources'))['cards']}
                m=metrics()
                self.assertEqual(m['workers']['value'],'1 / 1 free')
                self.assertTrue({'cpu','ram','swap','storage','home','load','manager','uptime'}.issubset(m))
                for metric in m.values():
                    if metric['percent'] is not None:
                        self.assertTrue(0 <= metric['percent'] <= 100)
                with client.open(base+'/assets/resources.js',timeout=5) as response:
                    self.assertEqual(response.headers.get_content_type(),'text/javascript')
                    self.assertIn(b'/api/resources',response.read())
                with client.open(base+'/api/resources',timeout=5) as response:
                    self.assertEqual(response.headers.get_content_type(),'application/json')
                    self.assertEqual(response.headers['Cache-Control'],'no-store')
                    self.assertIsNone(response.headers.get('Access-Control-Allow-Origin'))
                    self.assertIn("script-src 'self'; connect-src 'self'",response.headers['Content-Security-Policy'])
                with self.assertRaises(HTTPError) as denied:
                    client.open(Request(base+'/api/resources',headers={'Origin':'http://evil.example'}),timeout=5)
                self.assertEqual(denied.exception.code,403)
                for origin in ('null','http://evil.example',f'http://localhost:{port}'):
                    with self.assertRaises(HTTPError) as denied:
                        post('/create',{'name':'cross-origin','command':'echo forbidden','csrf':csrf},origin)
                    self.assertEqual(denied.exception.code,403)
                self.assertIsNone(latest('cross-origin'))
                with self.assertRaises(HTTPError) as e: post('/create',{'name':'bad','command':'echo forbidden','csrf':'wrong'})
                self.assertEqual(e.exception.code,403)
                create('success','printf "hello <script>"')
                r=wait(lambda:state('success','succeeded')); self.assertEqual(r['exit_code'],0)
                self.assertIn('hello &lt;script&gt;',get('/run?id='+str(r['id'])))
                create('failure','exit 7'); r=wait(lambda:state('failure','failed')); self.assertEqual(r['exit_code'],7)
                old=r['id']; action('retry',old); r=wait(lambda:state('failure','failed')); self.assertGreater(r['id'],old)
                create('blocker','sleep 60'); r=wait(lambda:state('blocker','running'))
                create('low','echo low',priority='-20'); create('high','echo high',priority='20'); q=create('queuedcancel','echo never')
                m=metrics(); self.assertEqual(m['workers']['value'],'0 / 1 free')
                self.assertIn('3 queued',m['workers']['detail'])
                self.assertEqual(m['workers']['percent'],100)
                action('cancel',q['id']); self.assertTrue(state('queuedcancel','canceled'))
                action('cancel',r['id']); wait(lambda:state('blocker','canceled'))
                high=wait(lambda:state('high','succeeded')); low=wait(lambda:state('low','succeeded')); self.assertLess(high['started'],low['started'])
                self.assertEqual(metrics()['workers']['value'],'1 / 1 free')
                create('timeout','sleep 60',timeout='1'); wait(lambda:state('timeout','timed_out'))
                create('recurring','echo scheduled',interval='1',run_now='0'); self.assertIsNone(latest('recurring'))
                j=query("SELECT * FROM jobs WHERE name='recurring'"); action('pause',j['id']); self.assertEqual(query('SELECT enabled FROM jobs WHERE id=?',(j['id'],))[0],0)
                action('resume',j['id']);
                with contextlib.closing(sqlite3.connect(root/'jobs.sqlite3')) as db:
                    with db: db.execute('UPDATE jobs SET next_run=? WHERE id=?',(time.time()-1,j['id']))
                wait(lambda:state('recurring','succeeded'))
                # Editing/deletion routes require auth, explicit confirmation, and safe states.
                original=wait(lambda:state('success','succeeded')); jid=original['job_id']
                self.assertIn(f'/edit-job?id={jid}',get())
                self.assertIn('hello &lt;script&gt;',get(f'/edit-job?id={jid}'))
                edit=dict(id=jid,name='edited',command='printf new-output',cwd=d,priority='40',timeout='10',interval='0',enabled='1',update_queued='1',csrf=csrf)
                for path,data,origin in [('/edit-job',dict(edit,csrf='bad'),base),('/delete-job',dict(id=jid,confirm='1',csrf='bad'),base),('/edit-job',edit,'http://evil.example'),('/delete-run',dict(id=original['id'],confirm='1',csrf=csrf),'null')]:
                    with self.assertRaises(HTTPError) as denied: post(path,data,origin)
                    self.assertEqual(denied.exception.code,403)
                self.assertEqual(query('SELECT name FROM jobs WHERE id=?',(jid,))[0],'success')
                with self.assertRaises(HTTPError) as invalid: post('/edit-job',dict(edit,priority='101'),base)
                self.assertEqual(invalid.exception.code,400)
                blocker=create('crud blocker','sleep 60'); blocker=wait(lambda:state('crud blocker','running'))
                action('run',jid); queued=latest('success'); self.assertEqual(queued['state'],'queued')
                # Both the saved definition and a queued snapshot can be edited atomically.
                post('/edit-job',edit,base)
                self.assertEqual(query('SELECT name FROM jobs WHERE id=?',(jid,))[0],'edited')
                changed=query('SELECT * FROM runs WHERE id=?',(queued['id'],))
                self.assertEqual((changed['name'],changed['command'],changed['priority'],changed['timeout']),('edited','printf new-output',40,10))
                self.assertEqual(query('SELECT command FROM runs WHERE id=?',(original['id'],))[0],original['command'])
                action('run',jid); second=latest('edited'); self.assertEqual(second['state'],'queued')
                self.assertIn('A queued run will not execute',get(f'/delete-run?id={second["id"]}'))
                with self.assertRaises(HTTPError) as denied: post('/delete-run',dict(id=second['id'],csrf=csrf),base)
                self.assertEqual(denied.exception.code,400)
                self.assertIsNotNone(query('SELECT id FROM runs WHERE id=?',(second['id'],)))
                post('/delete-run',dict(id=second['id'],csrf=csrf,confirm='1'),base)
                self.assertIsNone(query('SELECT id FROM runs WHERE id=?',(second['id'],)))
                for path,ident in [('/delete-run',blocker['id']),('/delete-job',blocker['job_id'])]:
                    with self.assertRaises(HTTPError) as denied: get(f'{path}?id={ident}')
                    self.assertEqual(denied.exception.code,409)
                    with self.assertRaises(HTTPError) as denied: post(path,dict(id=ident,csrf=csrf,confirm='1'),base)
                    self.assertEqual(denied.exception.code,400)
                action('cancel',blocker['id']); wait(lambda:state('crud blocker','canceled'))
                completed=wait(lambda:state('edited','succeeded')); self.assertEqual(completed['id'],queued['id'])
                self.assertIn('new-output',get(f'/run?id={completed["id"]}'))
                self.assertTrue((root/'logs'/f'{completed["id"]}.log').is_file())
                self.assertIn('Confirm deletion',get(f'/delete-job?id={jid}'))
                post('/delete-run',dict(id=completed['id'],csrf=csrf,confirm='1'),base)
                self.assertIsNone(query('SELECT id FROM runs WHERE id=?',(completed['id'],)))
                self.assertFalse((root/'logs'/f'{completed["id"]}.log').exists())
                self.assertIsNotNone(query('SELECT id FROM jobs WHERE id=?',(jid,)))
                # Retry uses the historical snapshot. Run now uses the saved edit.
                action('retry',original['id']); retried=wait(lambda:state('success','succeeded') if latest('success')['id']!=original['id'] else None)
                self.assertGreater(retried['id'],second['id'])
                self.assertEqual(retried['command'],original['command'])
                # Delete a recurring definition and its history/logs.
                rec=query("SELECT * FROM jobs WHERE name='recurring'"); rr=latest('recurring')
                action('pause',rec['id'])
                post('/delete-job',dict(id=rec['id'],csrf=csrf,confirm='1'),base)
                self.assertIsNone(query('SELECT id FROM jobs WHERE id=?',(rec['id'],)))
                self.assertIsNone(query('SELECT id FROM runs WHERE job_id=?',(rec['id'],)))
                self.assertFalse((root/'logs'/f'{rr["id"]}.log').exists())
                create('shutdown','sleep 60'); wait(lambda:state('shutdown','running')); stop(p)
                self.assertTrue(state('shutdown','interrupted'))
                p=start(); self.assertTrue(state('success','succeeded')); self.assertIn('Sign in',get())
            finally:
                if p.poll() is None: stop(p)

if __name__=='__main__': unittest.main(verbosity=2)
