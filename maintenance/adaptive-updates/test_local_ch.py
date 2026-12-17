"""Offline replay of the exact lease code. No connection to hardware."""
import ast, math, bisect, json, os, time, threading, tempfile, unittest
from unittest.mock import patch
from types import SimpleNamespace as NS
from pathlib import Path
import hashlib
root=Path(__file__).parent
src=(root/'_hpi_adaptive_runtime.py').read_bytes()
assert hashlib.sha256(src).hexdigest()==json.loads((root/'manifest.json').read_text())['modules'][0]['new_sha256']
tree=ast.parse(src)
compile(tree,'trial','exec')
_ac03_math=math
_ac03_bisect=bisect
for node in tree.body:
    if getattr(node,'name','') in ('_LocalCHLease','_ac03_points','_ac03_num','_ac03_raw_band','_local_ch_start') or (isinstance(node,ast.Assign) and getattr(node.targets[0],'id','')=='_AC03_BOUNDS'):
        exec(compile(ast.Module(body=[node],type_ignores=[]),'test','exec'))

class Trial(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.path=Path(self.tmp.name)
        self.now=1000
        self.wall=1797534000
        self.m=patch.object(time,'monotonic',lambda:self.now)
        self.w=patch.object(time,'time',lambda:self.wall)
        self.m.start();self.w.start()
        self.addCleanup(self.m.stop);self.addCleanup(self.w.stop)
        self.calls=[]
        self.room=19.3
        self.base=30
        self.ack=True
        self.s=NS(target=30,error=0,override=False,dhw=False,defrost=False,fresh=True,
                  mode='quiet',relay=True,heating=True,hz=40,requested_hz=40,return_temp=29,supply_temp=32)
        self.r=NS(frames_lock=threading.Lock(),lock=threading.RLock(),serial_lock=threading.RLock(),
            pending=None,control='auto',fault=None,resume_requested=False,raw=lambda k:1,flag=bool,
            learning=NS(cancel=lambda:None),reg=NS(reset=lambda:None),
            curve_settings=lambda:dict(mode='manual',points=[self.base]*14),
            fresh_room_sensor=lambda k,t:self.room if k=='intemp' else 4,
            snapshot=lambda f:(self.s,'normal',self.base,self.now),
            g=dict(R101=[5],PyHaier=NS(Get3way=lambda f:'CH'),heatingcurve='manual',hcman=[30]*14,
                   new_tempchange=self.send))
        self.job=_LocalCHLease(self.r,self.path)
    def send(self,k,v,f):
        self.assertEqual((k,f),('heat','1'))
        self.assertTrue(self.job.path.is_file())
        self.calls.append(v)
        return 'Central Heating',self.ack
    def step(self,dt=3,age=0):
        self.now+=dt;self.wall+=dt
        self.r.frames={k:(self.now-age,(5,)) for k in ('R101','R141','R201','R241')}
        self.job.step(self.now,self.wall)
    def qualify(self):
        self.step(600)
        for _ in range(100): self.step()
    def active(self):
        self.qualify();self.assertEqual(self.calls,[31])
        self.s.target=31;self.step()
        self.assertEqual(self.job.state,'active')
    def test_expiry(self):
        self.active();self.step(1796);self.assertEqual(self.calls,[31])
        self.step(1);self.assertEqual(self.calls,[31,30])
        self.s.target=30;self.step(15);self.assertEqual(self.job.state,'done')
        self.job=_LocalCHLease(self.r,self.path);self.qualify();self.assertEqual(self.calls,[31,30])
    def test_ha_outage(self):
        self.active();self.room=None;self.step();self.assertEqual(self.calls,[31,30])
    def test_restart(self):
        self.active();self.job=_LocalCHLease(self.r,self.path);self.step()
        self.assertEqual(self.calls,[31,30])
    def test_priority(self):
        self.active();self.s.defrost=True;self.step(1800);self.assertEqual(self.calls,[31])
        self.s.defrost=False;self.s.dhw=True;self.step();self.assertEqual(self.calls,[31])
        self.s.dhw=False;self.step();self.assertEqual(self.calls,[31,30])
    def test_no_ack(self):
        self.ack=False;self.qualify();self.s.target=31;self.step(36)
        self.assertEqual(self.calls,[31,30])
    def test_no_readback(self):
        self.qualify();self.step(31);self.assertEqual(self.job.state,'done')
        self.assertEqual(self.calls,[31])
    def test_operator(self):
        self.active();self.s.target=33;self.step(20);self.assertEqual(self.calls,[31])
        self.assertEqual(self.job.state,'done')
    def test_new_curve(self):
        self.active();self.base=29;self.step();self.assertEqual(self.calls,[31,29])
    def test_native_matches(self):
        self.active();self.base=31;self.step();self.assertEqual(self.calls,[31])
        self.assertEqual(self.job.state,'done')
    def test_no_bus(self):
        self.active();self.step(1801,15);self.assertEqual(self.calls,[31])
        self.step();self.assertEqual(self.calls,[31,30])
    def test_comfort(self):
        self.room=19.5;self.qualify();self.assertFalse(self.calls)
    def test_stop(self):
        self.active();self.s.hz=0;self.step();self.assertEqual(self.calls,[31,30])
    def test_pending(self):
        self.r.pending=True;self.qualify();self.assertFalse(self.calls)
    def test_manual(self):
        self.r.control='manual';self.qualify();self.assertFalse(self.calls)
    def test_corrupt(self):
        self.job.path.write_text('{')
        with self.assertRaises(ValueError):_LocalCHLease(self.r,self.path)
    def test_failed_storage(self):
        with patch.object(self.job,'save',side_effect=OSError):
            with self.assertRaises(OSError): self.qualify()
        self.assertFalse(self.calls)
    def test_cutoff(self):
        self.wall=self.job.STOP;self.qualify();self.assertFalse(self.calls)
    def test_no_reissue(self):
        self.active();self.step(1800);self.step(3);self.assertEqual(self.calls,[31,30])
        self.step(35);self.assertEqual(self.calls,[31,30,30])
    def test_reference_frame(self):
        self.r.g['R101']=[2];self.qualify();self.assertFalse(self.calls)
    def test_restart_before_send(self):
        self.job.save(dict(version=1,base=30,start=self.wall,done=False))
        self.job=_LocalCHLease(self.r,self.path);self.step()
        self.assertEqual(self.job.state,'done');self.assertFalse(self.calls)
    def test_return_without_room_or_outdoor(self):
        self.active()
        self.r.fresh_room_sensor=lambda *args:None
        self.step(1800);self.assertEqual(self.calls,[31,30])
    def test_clock_jump(self):
        self.active();self.wall-=100;self.step();self.assertEqual(self.calls,[31,30])
    def test_low_room_recovery(self):
        self.active();self.room=19.5;self.step();self.assertEqual(self.calls,[31,30])
    def test_too_warm_supply(self):
        self.s.supply_temp=34;self.qualify();self.assertFalse(self.calls)
    def test_unstable_base(self):
        self.step(600);self.step(299);self.assertFalse(self.calls)
    def test_ownership_loss(self):
        self.active();self.r.control='manual';self.step()
        self.assertEqual(self.calls,[31,30])
    def test_pending_expiry(self):
        self.active();self.r.pending=True;self.step(1800);self.assertEqual(self.calls,[31])
        self.r.pending=None;self.step();self.assertEqual(self.calls,[31,30])
    def test_r101_disabled(self):
        self.r.g['R101']=[1]
        self.qualify();self.assertFalse(self.calls)
if __name__=='__main__':unittest.main()
