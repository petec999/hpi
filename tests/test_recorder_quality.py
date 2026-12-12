from datetime import datetime, timedelta, timezone
import unittest
from adaptive.recorder_quality import audit, room_quality, COUNTERS, MEASUREMENTS


def fixture():
    start = datetime(2026, 1, 1, tzinfo=timezone.utc)
    def at(i):
        return (start+timedelta(minutes=5*i)).isoformat()
    stats = {}
    for k in COUNTERS:
        delta = {'liw': .1, 'integrator': .1, 'gross': .3, 'taken': 0, 'net': .3}[k]
        stats[k] = [dict(start=at(i),end=at(i+1),change=delta,state=100+delta*(i+1)) for i in range(6)]
    for k in MEASUREMENTS:
        mean = {'power_kw':1.2,'fact':40,'fset':40,'two':33,'twi':30,'target':31}[k]
        stats[k] = [dict(start=at(i),end=at(i+1),mean=mean,min=mean,max=mean) for i in range(6)]
    history = {k:[dict(start=at(0),end=at(6),state=v)] for k,v in
               dict(mode='Quiet',flimit='on',defrost='off',dhw='off').items()}
    return dict(start=at(0),end=at(6),as_of=at(6),statistics=stats,history=history,
                core_log_complete=True,core_restarts=[])


class TestAudit(unittest.TestCase):
    def test_clean_requires_confirmation(self):
        r=audit(fixture())
        self.assertEqual(r['eligible_windows'],5)
        self.assertAlmostEqual(r['selected_windows_cop'],3)
        self.assertFalse(r['complete_cop_period'])
        self.assertTrue(r['direct_meter_complete'])
        self.assertAlmostEqual(r['direct_meter_kwh'],.6)
        self.assertFalse(r['write_authorized'])

    def test_restart_even_without_entity_gap(self):
        d=fixture(); rows=d['statistics']['liw']
        d['core_restarts']=[dict(start=rows[2]['start'],end=rows[2]['end'])]
        r=audit(d)
        self.assertIn('core_restart',r['rows'][2]['issues'])
        self.assertIn('recovery_confirmation_pending',r['rows'][3]['issues'])
        self.assertTrue(r['rows'][4]['cop_eligible'])
        self.assertAlmostEqual(r['direct_meter_kwh'],.6)

    def test_delayed_integrators_and_derived_power(self):
        d=fixture(); d['statistics']['integrator'][2]['change']=.048
        d['statistics']['power_kw'][2].update(mean=.36,min=.012,max=1.2)
        d['statistics']['net'][2]['change']=.13
        r=audit(d)['rows'][2]
        self.assertTrue({'electric_integrator_mismatch','derived_power_mismatch','heat_net_mismatch'}<=set(r['issues']))
        self.assertFalse(r['cop_eligible'])

    def test_missing_and_reset(self):
        d=fixture(); d['statistics']['two'].pop(2)
        d['statistics']['liw'][3]['state']=1
        r=audit(d)
        self.assertIn('missing_measurement:two',r['rows'][2]['issues'])
        self.assertIsNone(r['rows'][3]['liw_kwh'])
        self.assertFalse(r['direct_meter_complete'])

    def test_unavailable_not_off(self):
        d=fixture(); rows=d['statistics']['liw']
        d['history']['defrost']=[dict(start=rows[0]['start'],end=rows[1]['start'],state='off'),
                                 dict(start=rows[1]['start'],end=rows[1]['end'],state='unavailable'),
                                 dict(start=rows[2]['start'],end=rows[-1]['end'],state='off')]
        r=audit(d)['rows'][1]
        self.assertEqual(r['phase'],'unknown')
        self.assertIn('history_gap:defrost',r['issues'])

    def test_fail_closed(self):
        for field,value in [('core_log_complete',False),('as_of','2025-01-01T00:00:00Z'),('start','2026-01-01T00:00:00')]:
            d=fixture(); d[field]=value
            with self.assertRaises(ValueError): audit(d)

    def test_null_counter_or_extrema(self):
        d=fixture(); d['statistics']['liw'][2]['state']=None
        d['statistics']['twi'][3]['min']=None
        r=audit(d)
        self.assertIn('invalid_counter:liw',r['rows'][2]['issues'])
        self.assertIsNone(r['rows'][2]['liw_kwh'])
        self.assertIn('missing_measurement:twi',r['rows'][3]['issues'])

    def test_room_event_held_is_not_fresh(self):
        kw=dict(source_verified=True,retained_allowed=True)
        self.assertEqual(room_quality(20,**kw)['status'],'event_held')
        self.assertFalse(room_quality(19.1,**kw)['comfort_allows_review'])
        self.assertFalse(room_quality(20,**kw,restored_unconfirmed=True)['comfort_allows_review'])
        self.assertEqual(room_quality(20,source_verified=True,device_report_verified=True)['status'],'device_report')
        self.assertFalse(room_quality(20)['comfort_allows_review'])


if __name__ == '__main__': unittest.main()
