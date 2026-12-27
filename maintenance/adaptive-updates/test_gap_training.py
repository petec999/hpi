import unittest
from test_v10_shadow import _h10_lib
class GapTraining(unittest.TestCase):
    def setUp(self):
        self.p=p=_h10_lib()
        self.end=6*p.H
        self.rows=[[[0,self.end,v]] for v in [0,27,28,27,7,'off','off','on','quiet','0']]
    def gap(self,i,l,r,d=14000,a=3600000):
        self.rows[i]=[[0,a,l],[a,a+d,None if i<5 else 'unavailable'],[a+d,self.end,r]]
    def copy(self):
        return self.p.training_copy(self.p.Trace(self.rows),0,self.end)
    def test_mean(self):
        self.gap(1,27,27.4)
        self.assertAlmostEqual(self.copy()[0].wi.at(3600000),27.2)
        self.assertIsNone(self.rows[1][1][2])
    def test_transition(self):
        self.gap(0,0,20)
        with self.assertRaises(ValueError):self.copy()
    def test_no_future(self):
        self.rows[0]=[[0,self.end-1000,0],[self.end-1000,self.end,None],[self.end,self.end+1,0]]
        with self.assertRaises(ValueError):self.copy()
    def test_flag(self):
        self.gap(5,'off','on')
        with self.assertRaises(ValueError):self.copy()
    def test_isolated(self):
        self.gap(9,'0','0')
        with self.assertRaises(ValueError):self.copy()
    def test_limit(self):
        self.gap(0,0,0,120101)
        with self.assertRaises(ValueError):self.copy()
    def test_short(self):
        self.gap(0,0,0,101000)
        self.gap(5,'off','off',101000)
        self.assertEqual(len(self.copy()[1]),2)
        with self.assertRaises(ValueError):self.p.Trace(self.rows).six(self.end)
    def test_moving(self):
        self.gap(0,20,24,1000)
        self.assertEqual(self.copy()[0].hz.at(3600001),22)
        self.gap(0,20,40,1000)
        with self.assertRaises(ValueError):self.copy()
