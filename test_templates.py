import contextlib
import http.cookiejar
import re
import sqlite3
import subprocess
import tempfile
import threading
import unittest
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPCookieProcessor
from jobmanager import Store, Server
from job_templates import TEMPLATES, build

class TemplatesTest(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(); self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.src=self.root/"source ' $() ; &"; self.src.mkdir()
        self.dest=self.root/'backups'; self.dest.mkdir()
        self.file=self.src/'example.txt'; self.file.write_text('abc')
        (self.src/'.hidden').write_text('abc'); (self.src/'different.txt').write_text('other')
        self.db=self.src/'data.db'
        with contextlib.closing(sqlite3.connect(self.db)) as db:
            db.execute('create table sample(value text)'); db.execute("insert into sample values('committed')"); db.commit()
    def run_job(self,tid,**params):
        j=build(tid,params)
        p=subprocess.run(['bash','-c',j['command']],cwd=j['cwd'],capture_output=True,text=True,timeout=15)
        self.assertEqual(p.returncode,0,p.stdout+p.stderr); return p.stdout
    def test_every_template_valid_shell(self):
        self.assertEqual(len({t['id'] for t in TEMPLATES}),23)
        for t in TEMPLATES:
            with self.subTest(template=t['id']):
                params={}
                for f in t['fields']:
                    kind=f['kind']; key=f['key']
                    params[key]=str(self.src if key=='source' else self.dest) if kind in ('dir','outdir') else str(self.db if t['id'].startswith('sqlite') else self.file) if kind=='file' else 'https://example.org/file?a=1&b=$foo' if kind=='url' else str(self.root/('output.jpg' if t['id']=='thumbnail' else 'frames' if t['id']=='screenshots' else 'output.mp4'))
                job=build(t['id'],params)
                self.assertLess(len(job['command']),16000)
                p=subprocess.run(['bash','-n','-c',job['command']],capture_output=True)
                self.assertEqual(p.returncode,0,p.stderr)
    def test_reports_and_shell_quoting(self):
        self.assertIn('Free:',self.run_job('disk',source=str(self.src)))
        self.assertIn('.hidden',self.run_job('largest',source=str(self.src)))
        self.assertIn('.txt',self.run_job('inventory',source=str(self.src)))
        result=self.run_job('duplicates',source=str(self.src)); self.assertIn('MATCH',result); self.assertIn('.hidden',result); self.assertIn('example.txt',result)
        self.assertEqual(self.file.read_text(),'abc')
        self.assertIn('ba7816bf8f01cfea',self.run_job('checksum',source=str(self.file)))
        self.assertIn('abc',self.run_job('log-tail',source=str(self.file)))
    def test_backups_and_validation(self):
        self.assertIn('Backup:',self.run_job('archive',source=str(self.src),dest=str(self.dest)))
        import tarfile
        archive=next(self.dest.glob('*.tar.gz'))
        with tarfile.open(archive) as f: self.assertTrue(any(n.endswith('/.hidden') for n in f.getnames()))
        self.assertIn('ok',self.run_job('sqlite-check',source=str(self.db)))
        self.run_job('sqlite-backup',source=str(self.db),dest=str(self.dest))
        with contextlib.closing(sqlite3.connect(next(self.dest.glob('*.sqlite3')))) as db:
            self.assertEqual(db.execute('select value from sample').fetchone()[0],'committed')
        for tid,params in [('archive',dict(source=str(self.src),dest=str(self.src/'inside'))),('batch-mp4',dict(source=str(self.src),dest=str(self.src))),('url',dict(url='file:///etc/passwd',dest=str(self.root/'new'))),('url',dict(url='https://example.org',dest=str(self.file))),('remux',dict(source=str(self.file),dest=str(self.root/'bad.txt')))]:
            with self.subTest(template=tid),self.assertRaises(ValueError): build(tid,params)
    def test_creation_modes(self):
        store=Store(self.root/'state'); job=build('disk',dict(source=str(self.src)))
        self.assertIsNone(store.create(dict(job,mode='save',interval='5')))
        with store.connect() as db:
            self.assertEqual(tuple(db.execute('select enabled,next_run from jobs').fetchone()),(0,None))
            self.assertEqual(db.execute('select count(*) from runs').fetchone()[0],0)
        with self.assertRaises(ValueError): store.create(dict(job,mode='schedule'))
        self.assertIsNone(store.create(dict(job,mode='schedule',interval='10')))
        with store.connect() as db:
            self.assertEqual(db.execute('select count(*) from runs').fetchone()[0],0)
            self.assertEqual(db.execute('select enabled from jobs order by id desc').fetchone()[0],1)
        self.assertIsNotNone(store.create(dict(job,mode='run')))
        self.assertIsNone(store.create(dict(job,mode='save')))
    def test_http_preview_auth_save_and_run(self):
        store=Store(self.root/'state'); server=Server(0,store,1)
        t=threading.Thread(target=server.serve_forever,daemon=True); t.start()
        self.addCleanup(server.server_close); self.addCleanup(server.shutdown)
        base=f'http://127.0.0.1:{server.server_port}'
        client=build_opener(HTTPCookieProcessor(http.cookiejar.CookieJar()))
        def get(path):
            with client.open(base+path,timeout=5) as r:return r.read().decode()
        def post(path,data,origin=base):
            with client.open(Request(base+path,data=urlencode(data).encode(),headers={'Origin':origin}),timeout=5) as r:return r.read().decode()
        self.assertIn('Sign in',get('/templates'))
        with self.assertRaises(HTTPError) as e: post('/template-preview',{'template':'system'} )
        self.assertEqual(e.exception.code,403)
        html=post('/login',dict(password=store.password)); csrf=re.search(r'name="csrf" value="([^"]+)"',html).group(1)
        self.assertIn('Browse 23 job templates',html)
        self.assertIn('Exact duplicate report',get('/templates'))
        self.assertIn('Configure',get('/templates?group=Media'))
        self.assertNotIn('Exact duplicate report',get('/templates?group=Media'))
        self.assertIn('Preview editable job',get('/templates?id=largest'))
        for origin in ['http://evil.example','null']:
            with self.assertRaises(HTTPError) as e: post('/template-preview',dict(csrf=csrf,template='system'),origin)
            self.assertEqual(e.exception.code,403)
        with self.assertRaises(HTTPError) as e: post('/template-preview',dict(csrf='bad',template='system'))
        self.assertEqual(e.exception.code,403)
        preview=post('/template-preview',dict(csrf=csrf,template='disk',source=str(self.src)))
        self.assertIn('Review template job',preview); self.assertIn('value="save" selected',preview)
        with store.connect() as db: self.assertEqual(db.execute('select count(*) from jobs').fetchone()[0],0)
        job=build('disk',dict(source=str(self.src)))
        post('/create',dict(job,csrf=csrf,mode='save'))
        with store.connect() as db:
            jid=db.execute('select id from jobs').fetchone()[0]
            self.assertEqual(db.execute('select count(*) from runs').fetchone()[0],0)
        post('/action',dict(csrf=csrf,action='run',id=jid))
        self.assertIsNotNone(store.claim())

if __name__=='__main__': unittest.main(verbosity=2)
