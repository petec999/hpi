import ast
import json
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

source=Path(__file__).with_name('_hpi_adaptive_runtime.py')
tree=ast.parse(source.read_bytes())
tree.body=[n for n in tree.body if getattr(n,'name','').startswith('_nfw_')
           or isinstance(n,ast.Assign) and getattr(n.targets[0],'id','').startswith('_NFW_')]
exec(compile(tree,str(source),'exec'))

class NativeFrameLifecycle(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.directory=Path(tmp.name)
    def watch(self,trial=None):
        w=_NFW_FrameWatch(self.directory,trial_id=trial,max_duration_s=60)
        self.addCleanup(w.close)
        return w
    def start(self,w):
        w.start()
        self.assertTrue(w.ready.wait(3))
        return w.summary()
    def check_running(self,w):
        s=self.start(w)
        self.assertEqual(s['state'],'running',s)
        self.assertEqual(s['schema'],3)
        self.assertFalse(s['write_authorized'])
        return s
    def capture(self,w):
        return self.directory/('capture-'+w.session+'.jsonl')
    def bytes_snapshot(self):
        return {p.name:p.read_bytes() for p in self.directory.iterdir() if p.name!='capture.lock'}
    def test_completed_explicit_trial_recognized_without_new_write(self):
        w=self.watch('old')
        self.check_running(w)
        self.assertEqual(w.close(),'complete')
        before=self.bytes_snapshot()
        next=self.watch('old')
        s=self.start(next)
        self.assertEqual(s['state'],'complete',s)
        self.assertIsNone(s['error'])
        self.assertEqual(s['previous_session']['session'],w.session)
        self.assertEqual(s['previous_session']['state'],'complete')
        self.assertFalse(s['session_recorded'])
        self.assertEqual(self.bytes_snapshot(),before)
    def test_incomplete_claim_not_invented_complete(self):
        prior='a'*32
        (self.directory/'trial-old.used').write_text(prior+'\n')
        p=self.directory/('capture-'+prior+'.jsonl')
        p.write_text(json.dumps(dict(kind='header',schema=3,session=prior))+'\n')
        for f in self.directory.iterdir():f.chmod(0o600)
        before=self.bytes_snapshot()
        s=self.start(self.watch('old'))
        self.assertEqual(s['state'],'not_started',s)
        self.assertIsNone(s['error'])
        self.assertEqual(s['previous_session']['state'],'incomplete')
        self.assertEqual(before,self.bytes_snapshot())
    def test_new_runtime_can_start_despite_old_claim_and_preserves_bytes(self):
        old=self.watch('v03-d4f69aa7-research-20261215')
        self.check_running(old);old.close()
        before=self.bytes_snapshot()
        rt=SimpleNamespace()
        with patch.dict(globals(),{'_NFW_DIR':self.directory}):
            _nfw_start(rt);w=rt._nfw_watch
            self.addCleanup(w.close)
            self.assertTrue(w.ready.wait(3));self.assertEqual(w.state,'running',w.summary())
            _nfw_start(rt);self.assertIs(w,rt._nfw_watch)
            w.close();_nfw_start(rt);self.assertIs(w,rt._nfw_watch)
        after=self.bytes_snapshot()
        self.assertEqual({k:after[k] for k in before},before)
        self.assertTrue(self.capture(w).is_file())
    def test_no_concurrent_writer(self):
        first=self.watch();self.check_running(first)
        s=self.start(self.watch())
        self.assertEqual(s['state'],'not_started',s)
        self.assertEqual(s['stop_reason'],'capture_busy')
        self.assertIsNone(s['error'])
        self.assertEqual(len(list(self.directory.glob('capture-*.jsonl'))),1)
    def test_retention_count_never_deletes(self):
        for i in range(8):
            p=self.directory/('capture-%032x.jsonl'%i);p.write_bytes(b'old\n');p.chmod(0o600)
        before=self.bytes_snapshot()
        s=self.start(self.watch())
        self.assertEqual(s['state'],'not_started',s)
        self.assertEqual(s['stop_reason'],'capture_quota')
        self.assertIsNone(s['error'])
        self.assertEqual(before,self.bytes_snapshot())
    def test_byte_quota_is_hard(self):
        for i in range(4):
            p=self.directory/('capture-%032x.jsonl'%i)
            with p.open('wb') as f:f.truncate(16*1024*1024)
            p.chmod(0o600)
        s=self.start(self.watch())
        self.assertEqual(s['stop_reason'],'capture_quota')
        self.assertEqual(len(list(self.directory.glob('capture-*.jsonl'))),4)
    def test_actual_collision_remains_error(self):
        w=self.watch()
        p=self.capture(w);p.write_bytes(b'old\n');p.chmod(0o600)
        s=self.start(w)
        self.assertEqual(s['state'],'failed',s)
        self.assertIn('FileExistsError',s['error'])
        self.assertEqual(p.read_bytes(),b'old\n')
    def test_unsafe_claim_is_real_error_and_not_overwritten(self):
        p=self.directory/'trial-old.used';p.symlink_to('/dev/null')
        s=self.start(self.watch('old'))
        self.assertEqual(s['state'],'failed',s)
        self.assertIsNotNone(s['error'])
        self.assertTrue(p.is_symlink())
    def test_capture_terminal_and_fresh_offer(self):
        w=self.watch();self.check_running(w)
        self.assertTrue(w.offer(dict(R101=[0]*6,R141=[0]*16,R201=[0],R241=[0]*22),
                            {k:time.monotonic() for k in ('R101','R141','R201','R241')}))
        deadline=time.monotonic()+2
        while w.summary().get('accepted',0)==0 and time.monotonic()<deadline: time.sleep(.02)
        self.assertGreater(w.summary()['accepted'],0)
        self.assertEqual(w.close(),'complete')
        rows=[json.loads(line) for line in self.capture(w).read_text().splitlines()]
        self.assertEqual(rows[0]['session'],w.session)
        self.assertEqual(rows[-1]['kind'],'end')
        self.assertEqual(rows[-1]['state'],'complete')
