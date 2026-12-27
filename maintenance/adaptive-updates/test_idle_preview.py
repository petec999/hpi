import unittest
from test_v10_shadow import _h10_lib

class Idle(unittest.TestCase):
    def setUp(self):
        self.p=p=_h10_lib()
        self.t=t=10*p.H
        self.base=dict(start=p.iso(t),heat_kwh=12,outdoor_forecast_C=8,status='shadow')
        self.w=dict(cutoff=t,**{k:dict(bias=b,coefficients={},logit=False) for k,b in
                                [('residual',0),('off',120),('count',2)]})
        self.rows=[]
        for i,v in enumerate([0,28,29,27,8,'off','off','on','quiet','0']):
            seq=[]
            a=t-6*p.H
            for b in [t-4*p.H,t-2*p.H]:
                seq.extend([[a,b,v],[b,b+14000,None if i<5 else 'unavailable']])
                a=b+14000
            seq.append([a,t,v])
            self.rows.append(seq)
    def preview(self):
        p=self.p
        tr=p.Trace(self.rows)
        strict=p.enrich(self.base,tr,self.w)
        result=p.preview(self.base,tr,self.w,strict,12)
        self.assertEqual(strict['pulse_status'],'v9_only')
        with self.assertRaises(ValueError):tr.six(self.t)
        return result
    def test_idle(self):
        self.rows[7][-1][1]=self.t-self.p.H
        self.rows[7].append([self.t-self.p.H,self.t,'off'])
        r=self.preview()
        self.assertFalse(r['write_authorized'] or r['training_allowed'])
        self.assertEqual(r['quality'],'estimated_idle')
        self.assertEqual(len(r['gaps']),2)
        self.assertEqual(r['heat_kwh'],12)
    def test_reject(self):
        for i,j,k,v in [(0,2,2,20),(1,2,2,32),(3,2,2,28),(5,2,2,'on'),
                        (6,2,2,'on'),(9,2,2,'7'),(9,1,2,'unknown'),(4,0,0,4*self.p.H+2)]:
            with self.subTest(i=i,v=v):
                self.setUp()
                self.rows[i][j][k]=v
                with self.assertRaises(ValueError):self.preview()
    def test_long(self):
        self.rows[0][1][1]+=10000
        self.rows[0][2][0]+=10000
        with self.assertRaises(ValueError):self.preview()
    def test_recent(self):
        for seq in self.rows:seq[2][1]=seq[3][0]=self.t-10000;seq[3][1]=seq[4][0]=self.t-5000
        with self.assertRaises(ValueError):self.preview()
    def test_stable_power(self):
        p=self.p
        tr=p.Trace([[[4*p.H,self.t,v]] for v in [20,28,29,27,8,'off','off','on','quiet','0']])
        strict=p.enrich(self.base,tr,self.w)
        r=p.preview(self.base,tr,self.w,strict,18)
        self.assertEqual(r['quality'],'observed_inputs')
        self.assertEqual(r['off_minutes'],120)
        self.assertEqual(strict['pulse_status'],'shadow')
