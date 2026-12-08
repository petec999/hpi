import unittest
from adaptive.live_runtime import summarize_capacity_effects as summarize


def row(stage='before', **kwargs):
    data = dict(id='one', stage=stage, elapsed_s={'before': -30, '+5min': 310, '+15min': 910}[stage],
                before='quiet + FLimit', after='quiet / OFF', flags=[], fact_hz=40,
                fset_hz=40, two_c=30.6, target_c=31, power_kw=1.1)
    data.update(kwargs)
    return data


class CapacityEffectsTests(unittest.TestCase):
    def test_no_response_after_relay_removal(self):
        x = summarize([row(), row('+5min')])[0]
        self.assertEqual(x['response'], 'no_fact_rise_at_checkpoint')
        self.assertEqual(x['water'], 'deficit_persists')
        self.assertEqual(x['change_kind'], 'flimit_removed')

    def test_real_increase_and_recovery(self):
        x = summarize([row(), row('+5min', fact_hz=65, fset_hz=65, two_c=31.8, power_kw=1.8)])[0]
        self.assertEqual(x['response'], 'fact_increased')
        self.assertEqual(x['water'], 'within_target_tolerance')
        self.assertEqual(x['delta_fact_hz'], 25)
        self.assertEqual(x['delta_power_kw'], .7)

    def test_fset_only(self):
        x = summarize([row(), row('+5min', fset_hz=65)])[0]
        self.assertEqual(x['response'], 'requested_increase_without_fact_rise')

    def test_defrost_or_other_command(self):
        for flag in ['defrost', 'another_command', 'setting_changed', 'telemetry_gap', 'outside_normal_heating']:
            x = summarize([row(), row('+5min', flags=[flag], fact_hz=65)])[0]
            self.assertEqual(x['response'], 'inconclusive')
            self.assertIn(flag, x['flags'])

    def test_missing_and_duplicate(self):
        for rows in [[row('+5min')], [row(), row('+5min'), row('+5min')], [row(), row('+5min', fact_hz=None)], [row(), row('+5min', fact_hz=0)], [row(), row('+5min', elapsed_s=500)]]:
            self.assertEqual(summarize(rows)[0]['response'], 'inconclusive')

    def test_target_change_and_mismatch(self):
        for changes in [{'target_c': 32}, {'after': 'turbo / OFF'}]:
            self.assertEqual(summarize([row(), row('+5min', **changes)])[0]['response'], 'inconclusive')

    def test_longer_window_carries_prior_flags(self):
        out = summarize([row(), row('+5min', flags=['defrost']), row('+15min', fact_hz=65)])
        self.assertEqual(len(out), 2)
        self.assertEqual(out[1]['response'], 'inconclusive')
        self.assertIn('defrost', out[1]['flags'])

    def test_longer_window_carries_prior_validation_failure(self):
        out = summarize([row(), row('+5min', fact_hz=None), row('+15min', fact_hz=65)])
        self.assertEqual(out[1]['response'], 'inconclusive')
        self.assertIn('invalid_or_missing_readings', out[1]['flags'])

    def test_no_5min_checkpoint(self):
        self.assertEqual(summarize([row(), row('+15min')])[0]['response'], 'inconclusive')

    def test_clean_longer_window(self):
        out = summarize([row(), row('+5min'), row('+15min', fact_hz=60, fset_hz=60, two_c=31)])
        self.assertEqual(out[1]['response'], 'fact_increased')

    def test_unknown_power_not_faked(self):
        x = summarize([row(power_kw=None), row('+5min')])[0]
        self.assertIsNone(x['delta_power_kw'])
        self.assertEqual(x['response'], 'no_fact_rise_at_checkpoint')

    def test_empty_and_malformed(self):
        self.assertEqual(summarize([None, {}, {'id':'x', 'stage': []}]), [])

if __name__ == '__main__':
    unittest.main()
