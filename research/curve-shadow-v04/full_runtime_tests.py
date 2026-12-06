"""Real Runtime plus existing synthetic decoder/clock fixture; no real I/O."""
import unittest
from copy import deepcopy
from unittest.mock import patch, Mock
from adaptive.live_runtime import _ac03_observe, _ac03_view
import test_adaptive_integration as original

POINTS=(45,43,41,38,35,34,32,31,30,29,28,27,26,25)


class FullRuntimeShadow(unittest.TestCase):
    def setUp(self):
        self.fixture=original.RuntimeTest('test_legacy_default')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.r=self.fixture.r
        self.g=self.fixture.g
        self.state={'target':32,'defrost':'OFF','valve':'CH','error':0,'freq':65}
        self.g.update(heatingcurve='manual',hcman=list(POINTS),outsidetemp='ds18b',
                      config={'SETTINGS':{'heatingcurve':'manual','hcman':','.join(map(str,POINTS)),
                                          'hcslope':'1','hcpshift':'0','hcamp':'0'}},
                      _temp_primary={'outtemp':{}})
        self.r.control='auto'
        for name,value in [('GetCHTemp',lambda r:self.state['target']),
                           ('GetDefrost',lambda r:self.state['defrost']),
                           ('Get3way',lambda r:self.state['valve']),
                           ('GetError',lambda r:self.state['error']),
                           ('GetCompInfo',lambda r:[self.state['freq'],self.state['freq'],2,320,30]),
                           ('GetTwiTwo',lambda r:[30,34])]:
            p=patch.object(original.Decoder,name,side_effect=value)
            p.start();self.addCleanup(p.stop)
        p=patch('adaptive.live_runtime.time.time',side_effect=lambda:1700000000+self.fixture.now.return_value)
        p.start();self.addCleanup(p.stop)
        p=patch.object(original.FakeGPIO,'input',side_effect=lambda pin:'1' if pin==2 else '0')
        p.start();self.addCleanup(p.stop)
        for name in ('new_tempchange','set_newframe','gpiocontrol'):
            self.g[name]=Mock(side_effect=AssertionError('unexpected writer '+name))

    def feed(self,t,out,target,*,confirmed=None,refresh=True,age=0):
        self.fixture.now.return_value=1000+t
        self.state['target']=target if confirmed is None else confirmed
        if refresh:self.fixture.refresh()
        self.g['statusdict'].update(hcurve={'value':target},outtemp={'value':out},outtemp_status={'value':'ok'})
        self.g['_temp_primary']['outtemp']={'src':'ds18b','ts':1700001000+t-age,'value':out}
        before=deepcopy((self.g['statusdict'],self.g['config'],self.g['_temp_primary'],self.r.frames))
        writes=list(self.fixture.writes)
        _ac03_observe(self.r,1000+t)
        self.assertEqual(before,(self.g['statusdict'],self.g['config'],self.g['_temp_primary'],self.r.frames))
        self.assertEqual(writes,self.fixture.writes)
        for name in ('new_tempchange','set_newframe','gpiocontrol'):
            self.g[name].assert_not_called()
        result=_ac03_view(self.r)
        self.assertIs(result['write_authorized'],False)
        return result

    def test_confirmed_target_and_dwell(self):
        self.assertEqual(self.feed(0,-2,32)['shadow_target'],32)
        for t in range(30,330,30):self.assertIsNone(self.feed(t,-2.1,34)['candidate'])
        r=self.feed(330,-2.1,34)
        self.assertEqual((r['candidate'],r['confirmed_r101'],r['reason']),(34,34,'raw_persistence_cap'))
        self.assertEqual(r['variants']['hysteresis_unbounded']['shadow_target'],32)

    def test_priority_and_invalid_readback(self):
        self.feed(0,-2,32)
        self.state['defrost']='DEFROST'
        self.assertEqual(self.feed(30,-2.3,34)['reason'],'protected_or_pending')
        self.state['defrost']='OFF'
        self.assertEqual(self.feed(60,-2.3,34,confirmed=32)['reason'],'native_target_not_confirmed')
        self.assertEqual(self.feed(90,-2.3,34,age=181)['reason'],'outdoor_stale')
        self.assertIsNone(self.feed(120,-2.3,34)['candidate'])

    def test_duplicate_frames(self):
        self.feed(0,-2,32)
        self.assertEqual(self.feed(30,-2,32,refresh=False)['reason'],'no_new_complete_frame_set')

    def test_real_tick_and_view(self):
        self.feed(0,-2,32)
        self.fixture.now.return_value=1030
        self.fixture.refresh()
        self.g['_temp_primary']['outtemp']['ts']=1700001030
        self.r.tick()
        v=self.r.view()
        self.assertIn('curve_shadow',v)
        self.assertIs(v['curve_shadow']['write_authorized'],False)
        self.assertEqual(v['curve_shadow']['confirmed_r101'],32)
        for name in ('new_tempchange','set_newframe','gpiocontrol'):
            self.g[name].assert_not_called()

if __name__=='__main__':unittest.main()
