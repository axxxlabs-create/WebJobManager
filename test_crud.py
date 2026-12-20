"""Store-level regressions for edit/delete, migration and permanent IDs."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from jobmanager import Store

class CrudTest(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory(); self.addCleanup(self.tmp.cleanup)
        self.store=Store(self.tmp.name)
    def params(self,**kw):
        return dict(name='task',command='echo original',cwd=self.tmp.name,priority='0',timeout='0',interval='0',run_now='1',enabled='1') | kw
    def one(self,sql,args=()):
        with self.store.connect() as db: return db.execute(sql,args).fetchone()
    def test_edit_snapshots_and_schedule(self):
        old=self.store.create(self.params(interval='10')); r=self.one('SELECT * FROM runs WHERE id=?',(old,)); jid=r['job_id']
        initial=self.one('SELECT * FROM jobs WHERE id=?',(jid,))
        self.store.claim(); queued=self.store.action('run',jid)
        self.store.edit(jid,self.params(name='new',command='echo new',interval='10'))
        self.assertEqual(self.one('SELECT next_run FROM jobs WHERE id=?',(jid,))[0],initial['next_run'])
        self.assertEqual(self.one('SELECT command FROM runs WHERE id=?',(queued,))[0],r['command'])
        self.store.edit(jid,self.params(name='newer',command='echo newer',interval='20',update_queued='1',enabled='0'))
        self.assertIsNone(self.one('SELECT next_run FROM jobs WHERE id=?',(jid,))[0])
        self.assertEqual(self.one('SELECT enabled FROM jobs WHERE id=?',(jid,))[0],0)
        self.assertEqual(self.one('SELECT command FROM runs WHERE id=?',(queued,))[0],'echo newer')
        self.assertEqual(self.one('SELECT command FROM runs WHERE id=?',(old,))[0],r['command'])
        self.store.edit(jid,self.params(interval='20',enabled='1'))
        self.assertGreater(self.one('SELECT next_run FROM jobs WHERE id=?',(jid,))[0],initial['next_run'])
        self.store.edit(jid,self.params(interval='0')); self.assertIsNone(self.one('SELECT next_run FROM jobs WHERE id=?',(jid,))[0])
    def test_migrate_and_never_reuse_ids(self):
        old=self.store.create(self.params()); job=self.one('SELECT job_id FROM runs WHERE id=?',(old,))[0]
        self.store.log_path(old).write_text('old log')
        # v1.1 schema is identical except for the new ID counter table.
        with self.store.connect() as db: db.execute('DROP TABLE id_counters')
        password=self.store.password; self.store=Store(self.tmp.name)
        self.assertEqual(self.store.password,password)
        self.assertEqual(self.one('SELECT command FROM jobs WHERE id=?',(job,))[0],'echo original')
        self.assertEqual(self.store.remove('job',job,True),[])
        self.assertFalse(self.store.log_path(old).exists())
        self.assertIsNone(self.one('SELECT * FROM runs WHERE id=?',(old,)))
        self.assertIsNone(self.one('SELECT * FROM jobs WHERE id=?',(job,)))
        self.store=Store(self.tmp.name)
        new=self.store.create(self.params()); newjob=self.one('SELECT job_id FROM runs WHERE id=?',(new,))[0]
        self.assertGreater(new,old); self.assertGreater(newjob,job)
        self.assertEqual(self.one('PRAGMA foreign_key_check'),None)
    def test_cleanup_failure_does_not_reuse_log_id(self):
        old=self.store.create(self.params()); log=self.store.log_path(old); log.write_text('old log')
        with patch.object(Path,'unlink',side_effect=PermissionError('denied')):
            self.assertEqual(self.store.remove('run',old,True),[old])
        self.assertTrue(log.exists()); self.assertIsNone(self.one('SELECT id FROM runs WHERE id=?',(old,)))
        new=self.store.create(self.params()); self.assertGreater(new,old); self.assertFalse(self.store.log_path(new).exists())
    def test_delete_queued_job_without_execution(self):
        rid=self.store.create(self.params()); jid=self.one('SELECT job_id FROM runs WHERE id=?',(rid,))[0]
        with self.assertRaises(ValueError): self.store.remove('job',jid,False)
        self.assertEqual(self.store.remove('job',jid,True),[]); self.assertIsNone(self.store.claim())

if __name__=='__main__': unittest.main(verbosity=2)
