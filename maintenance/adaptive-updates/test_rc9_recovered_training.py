import ast,datetime as dt,types,unittest,time,math
from pathlib import Path
src=Path(__file__).with_name('_hpi_adaptive_runtime.py').read_text()
tree=ast.parse(src)
def extracts(names,g):
    code=ast.Module(body=[n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name in names],type_ignores=[])
    exec(compile(code,'rc9','exec'),g)
    return g
class Audit(unittest.TestCase):
    def setUp(self):
        self.end=dt.datetime(2026,12,28,12,tzinfo=dt.timezone.utc)
        self.h=dt.timedelta(hours=1)
        self.hist={self.end-i*self.h:dict(outside=5,heat=2,room=20) for i in range(1,201)}
        self.repaired=self.end-10*self.h
        self.hist[self.repaired]['counter_repair']={'quality':'estimated_counter_history'}
        self.lib=types.SimpleNamespace(HOUR=self.h,DEFAULT={},ENERGY=[],ROOM=[],inputs=lambda t,rows:dict(last=5,rise=0,rise6=0,sin=0,cos=1,room_C=20,room_change=0,outside_3h=5),mean=__import__("statistics").mean,clip=lambda x,*args:x,linear=lambda *a:0,simulate=lambda *a:{},predict=lambda *a,**kw:dict(raw_kwh=12.4,raw_room_C=20.1,status='shadow'))
        self.events=[]
        self.g=extracts({'_h9_train','_h9_recovered_refit','_h11_recovered_thermal'},dict(_h9_fit=lambda *a,**kw:{},_h9_ledger=lambda rt,items:self.events.extend(items),_ac03_num=lambda x:isinstance(x,(float,int)) and math.isfinite(x),time=time))
    def test_strict_unchanged(self):
        r=self.g['_h9_train'](self.lib,self.hist,self.end)
        self.assertNotIn('recovered_audit',r)
    def test_exact_membership(self):
        r=self.g['_h9_train'](self.lib,self.hist,self.end,True)
        proof=r['recovered_audit']
        expected=[int((self.repaired+i*self.h).timestamp()) for i in range(-5,7) if self.repaired+i*self.h+6*self.h<=self.end]
        self.assertEqual(proof['origins'],expected)
        self.assertEqual(proof['omitted_hours'],[])
    def test_old_archive_without_recent(self):
        r=self.g['_h9_recovered_refit'](None,self.lib,self.end,self.hist,[],None,[])
        self.assertEqual(r['fit'],'ready')
        self.assertTrue(r['_weights']['recovered_audit']['origins'])
        self.assertEqual([x[0] for x in self.events],['counter_shadow_weights','v11_recovered_training_audit'])
    def test_separate_forecast(self):
        r=self.g['_h9_train'](self.lib,self.hist,self.end,True)
        f=self.g['_h11_recovered_thermal'](self.lib,self.end,[],[],[],r)
        self.assertEqual(f['net_kwh'],12.4)
        self.assertFalse(f['write_authorized'])
        self.assertEqual(f['training_pairs'],r['samples'])
    def test_reject_no_recovered_origins(self):
        self.assertIsNone(self.g['_h11_recovered_thermal'](self.lib,self.end,[],[],[],{}))
    def test_v10_audit_records_subsets(self):
        f=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_h10_train')
        code=ast.unparse(f)
        self.assertIn("weights['recovered_membership']",code)
        self.assertIn("weights['recovered_energy_origins']",code)
        self.assertIn("weights['recovered_count_origins']",code)
    def test_v10_recovered_actual_training(self):
        H=3600000; M=60000; cut=int(self.end.timestamp())*1000
        history={self.end-i*self.h:dict(electric=1,airwell=0,heat=2) for i in range(1,217)}
        repaired=self.end-10*self.h
        history[repaired]['counter_repair']={'estimated':True}
        class Series:
            def numeric(self,a,b):return [(a,b,25.)]
        class Flag:
            def const(self,a,b,state):return True
        tr=types.SimpleNamespace(wi=Series(),curve=Series(),hz=Series(),flags=[Flag() for i in range(5)],
            six=lambda t,recovered=False:dict(off=1,stops=1,recent_off=1,boosts=1,loaded=1,water_gap=1,flow_gap=1,return_trend=1,running=1,recent_load=1,defrost_minutes=1),
            duty=lambda a,b:(120,3))
        p=types.SimpleNamespace(H=H,M=M,training_copy=lambda tr,a,b,*args,**kw:(tr,[(0,a,a+1000,25)] if args and a==int(repaired.timestamp())*1000 else []))
        lib=types.SimpleNamespace(utc=lambda v:dt.datetime.fromtimestamp(v,dt.timezone.utc) if isinstance(v,(int,float)) else dt.datetime.fromisoformat(v.replace('Z','+00:00')),OLD=[],CURRENT=[],predict=lambda *a,**kw:dict(status='shadow',heat_kwh=12,outdoor_forecast_C=5))
        g=extracts({'_h10_train'},dict(_h9_train=lambda *a:{},_h10_fit=lambda rows,keys,y,alpha:dict(n=len(rows))))
        w=g['_h10_train'](lib,p,history,tr,cut,augmented=True,recovered=True)
        self.assertIn('off',w)
        self.assertEqual(len(w['counter_origins']),10)
        self.assertEqual(w['recovered_membership'][str(int(repaired.timestamp())*1000)],w['counter_origins'])
        self.assertEqual(len(w['recovered_energy_origins']),10)
        self.assertEqual(len(w['recovered_count_origins']),9)
        self.assertEqual(w['off']['n'],w['windows'])

if __name__=='__main__':unittest.main()
