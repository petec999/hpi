import os,json,time,math,threading,tempfile,unittest
from types import SimpleNamespace
from pathlib import Path
src=Path(__file__).with_name('_hpi_adaptive_runtime.py').read_text()
exec(src[src.index('class _DefrostResearch:'):src.index('def _nfw_start(runtime):')])

class Research(unittest.TestCase):
    def setUp(self):
        self.d=_DefrostResearch(None)
    def feed(self,t,x=30,on=False,heat=True,frame=None):
        return self.d.step(t,dict(fact=x,defrost=on,heat=heat,frame=t if frame is None else frame),t)
    def test_replay_transitions(self):
        for x in (20,40,34,38,38,34,38,32,34,35,40,40):
            self.setUp()
            self.feed(0,x)
            for i in range(1,31):
                s=self.feed(i)
                self.assertEqual(s,'pending' if i>=6 and x!=32 else 'observing')
            self.assertEqual(self.feed(31,on=True),'active')
            self.assertEqual(self.d.counts['matched'],int(x!=32))
            self.assertEqual(self.feed(32),'recovery')
    def test_gap(self):
        self.feed(0,40)
        self.feed(1)
        self.assertEqual(self.feed(7),'observing')
    def test_frozen(self):
        self.feed(0,40)
        for t in range(1,8):
            self.assertEqual(self.feed(t,frame=1),'observing')
    def test_timeout(self):
        self.feed(0,40)
        for t in range(1,55): self.feed(t)
        self.assertEqual(self.d.counts['false'],1)
        self.assertEqual(self.d.counts['alerts'],1)
    def test_nonheat(self):
        for x in (0,32,40):
            self.feed(0,x,heat=x!=40)
            for t in range(1,9): self.assertEqual(self.feed(t),'observing')
    def test_censor(self):
        self.feed(0,20)
        for t in range(1,8): self.feed(t)
        self.d.step(8,None,8)
        self.assertEqual(self.d.counts['censored'],1)
    def test_sample(self):
        o=[0]*22
        o[12]=0xf019
        o[13]=0xf200
        o[3]=95
        p=SimpleNamespace(GetCompInfo=lambda x:(34,40),GetTwiTwo=lambda x:(29,32),Get3way=lambda h:'CH')
        rt=SimpleNamespace(g={'PyHaier':p},frames_lock=threading.Lock(),number=float,
             raw={'ch_heating':'ON','satps':-3}.get,
             frames={'R101':(1,[5]),'R141':(1,[0]),'R241':(1,o)})
        r=self.d.sample(rt,2)
        self.assertEqual([r[k] for k in ('fact','fset','tdef','tao','tsatpsact','fan','heat')],[40,34,-1.4,2.5,-3,95,True])
        with self.assertRaises(ValueError): self.d.sample(rt,9)
    def test_log(self):
        with tempfile.TemporaryDirectory() as root:
            self.d.path=Path(root)/'samples'
            self.d.append({'state':'gap'})
            self.assertEqual(json.loads(self.d.path.read_text())['state'],'gap')
