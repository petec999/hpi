from datetime import datetime, timedelta, timezone
import unittest
from adaptive.recorder_collector import collect, evaluate_shadow, qualify_curve_rows
from adaptive.recorder_quality import COUNTERS, MEASUREMENTS, HISTORY
from adaptive.comfort_curve_shadow import REQUIRED

BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)


def at(i):
    return (BASE+timedelta(minutes=5*i)).isoformat()


def event(i, msg):
    return dict(time=at(i), source='supervisor', message=msg)


def running(i):
    return event(i, "INFO [supervisor.homeassistant.core] Home Assistant Core state changed to APIState(core_state='RUNNING', offline_db_migration=False)")


def restart(i):
    return event(i, 'INFO [supervisor.docker.manager] Restarting homeassistant')


def fixture():
    aliases = {k: 'test.'+k for k in COUNTERS+MEASUREMENTS+HISTORY}
    stats = {}
    for k in COUNTERS:
        delta = {'liw': .1, 'integrator': .1, 'gross': .3, 'taken': 0, 'net': .3}[k]
        stats[aliases[k]] = [dict(start=at(i),end=at(i+1),change=delta,state=100+delta*(i+4)) for i in range(-3,12)]
    for k in MEASUREMENTS:
        value = {'power_kw':1.2,'fact':40,'fset':40,'two':33,'twi':30,'target':31}[k]
        stats[aliases[k]] = [dict(start=at(i),end=at(i+1),mean=value,min=value,max=value) for i in range(-3,12)]
    history = {aliases[k]:[dict(start=at(-3),end=at(12),state=v)] for k,v in
               dict(mode='Quiet',flimit='on',defrost='off',dhw='off').items()}
    page = dict(request=dict(source=['supervisor'],start_time=at(-5),end_time=at(12)),
                response=dict(records=[running(-4)]))
    return dict(start=at(0),end=at(12),as_of=at(12),aliases=aliases,
                statistics_responses=[dict(response=dict(statistics=stats))],
                history_responses=[dict(response=dict(history=history))],supervisor_pages=[page])


def curve_rows():
    return [dict(at=BASE.timestamp()+300*(i+1), room=19.2, room_max=19.2,
                 two=33,twi=30,native=31,outdoor=0,band='test',owner='auto',
                 **dict.fromkeys(REQUIRED, True)) for i in range(12)]


class CollectorTests(unittest.TestCase):
    def test_clean_preroll(self):
        r=collect(fixture())
        self.assertEqual(r['eligible_windows'],12)
        self.assertAlmostEqual(r['direct_meter_kwh'],1.2)
        self.assertAlmostEqual(r['hour_cop'],3)
        self.assertFalse(r['write_authorized'])

    def test_restart_and_recovery(self):
        d=fixture(); d['supervisor_pages'][0]['response']['records'] += [restart(3),running(4)]
        r=collect(d)
        self.assertEqual(r['eligible_windows'],10)
        self.assertIn('core_restart',r['rows'][3]['issues'])
        self.assertIn('recovery_confirmation_pending',r['rows'][4]['issues'])
        self.assertIsNone(r['hour_cop'])
        self.assertAlmostEqual(r['selected_windows_cop'],3)
        self.assertAlmostEqual(r['direct_meter_kwh'],1.2)

    def test_pagination_requires_anchor_and_final_page(self):
        d=fixture(); p=d['supervisor_pages'][0]
        p['response']['next_start_time']=at(3)
        with self.assertRaises(ValueError): collect(d)
        d['supervisor_pages'].append(dict(request=dict(source=['supervisor'],start_time=at(3),end_time=at(12)),response=dict(records=[restart(3),running(4)])))
        self.assertEqual(collect(d)['eligible_windows'],10)
        p['response']['records']=[]
        with self.assertRaises(ValueError): collect(d)

    def test_incomplete_coverage_or_filtered_logs(self):
        for k,v in [('end_time',at(11)),('source',['core']),('contains','restart'),('level','warning')]:
            d=fixture(); d['supervisor_pages'][0]['request'][k]=v
            with self.assertRaises(ValueError): collect(d)

    def test_open_restart(self):
        d=fixture();d['supervisor_pages'][0]['response']['records'].append(restart(9))
        r=collect(d)
        self.assertEqual(r['eligible_windows'],9)
        self.assertTrue(all('core_restart' in row['issues'] for row in r['rows'][9:]))

    def test_missing_counter_predecessor_and_duplicate(self):
        d=fixture(); s=d['statistics_responses'][0]['response']['statistics'];s['test.liw'].pop(0)
        with self.assertRaises(ValueError): collect(d)
        d=fixture();s=d['statistics_responses'][0]['response']['statistics'];s['test.liw'].append(s['test.liw'][-1])
        with self.assertRaises(ValueError): collect(d)

    def test_missing_hour_counter_not_partial_total(self):
        d=fixture();s=d['statistics_responses'][0]['response']['statistics'];s['test.liw'].pop(8)
        r=collect(d)
        self.assertFalse(r['direct_meter_complete'])
        self.assertIsNone(r['direct_meter_kwh'])
        self.assertAlmostEqual(r['partial_direct_meter_kwh'],1.1)

    def test_bridge_veto_and_no_flag_promotion(self):
        d=fixture();rows=curve_rows();rows[0]['energy_confirmed']=False
        q=collect(d); copies=qualify_curve_rows(rows,q)
        self.assertFalse(copies[0]['energy_confirmed'])
        self.assertTrue(copies[1]['energy_confirmed'])
        self.assertEqual(copies,rows)
        rows[0]['energy_confirmed']=True
        d['supervisor_pages'][0]['response']['records'] += [restart(3),running(4)]
        q=collect(d);copies=qualify_curve_rows(rows,q)
        self.assertFalse(copies[3]['energy_confirmed'])
        self.assertTrue(rows[3]['energy_confirmed'])
        self.assertTrue(copies[3]['room_confirmed'])
        self.assertFalse(qualify_curve_rows(rows, {})[0]['energy_confirmed'])

    def test_strict_and_event_sensitivity_cannot_bypass_veto(self):
        d=fixture();rows=curve_rows();now=BASE.timestamp()+3600
        self.assertEqual(evaluate_shadow(d,rows,now,35)['shadow']['strict']['status'],'review_only')
        d['supervisor_pages'][0]['response']['records'] += [restart(3),running(4)]
        r=evaluate_shadow(d,rows,now,35)['shadow']
        self.assertEqual(r['strict']['reason'],'unconfirmed_energy_confirmed')
        for v in r['event_variants']:
            self.assertEqual(v['status'],'hold')
            self.assertIsNone(v['hypothetical_curve_c'])
        for row in rows:
            row.update(room_confirmed=False,room_event_driven=True,room_available=True,
                       room_source_continuous=True,room_report_basis='recorder_state_change',
                       room_report_at=BASE.timestamp(),room_report_value=19.2)
        r=evaluate_shadow(d,rows,now,35)['shadow']
        self.assertTrue(all(v['status']=='hold' and v['reason']=='unconfirmed_energy_confirmed' for v in r['event_variants']))


if __name__ == '__main__': unittest.main()
