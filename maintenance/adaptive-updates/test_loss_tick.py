from test_pilot_v9 import _h9_library,unittest
import copy
class Tick(unittest.TestCase):
 def setUp(self):
    self.l=l=_h9_library('sensor.room')
    self.t=l.utc('2026-12-27T02:00:00+01:00')
    self.d={}
    for period,n in [('hour',1),('5minute',12)]:
        tab=self.d[period]={}
        for k in l.IDS:
            tab[k]=[]
            for i in range(-1,6*n):
                t=self.t-6*l.HOUR+i*l.HOUR/n
                val=1/n if k in [l.SENSORS[x] for x in ('heat','gross','electric')] else 0
                tab[k].append(dict(start=t.isoformat(),end=(t+l.HOUR/n).isoformat(),state=10+(i+1)*val,change=val,mean=20,min=20,max=20))
    self.jump()
 def jump(self,key='loss',v=.0001,i=2,j=6):
    a=self.d['5minute'][self.l.SENSORS[key]]
    for r in a[i:j]:r['state']+=v
    a[i]['change']+=v
    a[j]['change']-=v
 def reject(self):
    with self.assertRaises(ValueError):self.l.parse(self.d,self.t)
 def test_closed(self):
    before=copy.deepcopy(self.d)
    rows,_=self.l.parse(self.d,self.t)
    self.assertTrue(rows[0]['loss_tick_removed'])
    self.assertEqual(self.d,before)
    self.assertEqual(sum(r['loss'] for r in rows),0)
 def test_large(self):
    self.jump()
    self.reject()
 def test_bad_state(self):
    self.d['5minute'][self.l.SENSORS['loss']][4]['state']+=.0002
    self.reject()
 def test_unmatched(self):
    self.d['5minute'][self.l.SENSORS['loss']][2]['change']=0
    self.reject()
 def test_multiple(self):
    self.jump(i=8,j=9)
    self.reject()
 def test_other(self):
    self.jump('airwell')
    self.reject()
 def test_hourly(self):
    self.d['hour'][self.l.SENSORS['loss']][1]['change']=.0001
    self.reject()
 def test_gap(self):
    del self.d['5minute'][self.l.SENSORS['loss']][3]
    self.reject()
 def test_lew(self):
    self.d['hour'][self.l.SENSORS['airwell']][1].update(state=10.04,change=.04)
    self.reject()
 def test_net(self):
    self.d['5minute'][self.l.SENSORS['heat']][4]['change']+=.1
    self.reject()
