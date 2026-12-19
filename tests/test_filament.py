import json
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
import filament
import bot_ui


class FilamentTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.paths = {
            'SPOOLS': os.path.join(self.tmp.name, 'spools.json'),
            'USAGE': os.path.join(self.tmp.name, 'usage.jsonl'),
            'SPLIT': os.path.join(self.tmp.name, '.job_split.json'),
        }
        self.patch = patch.multiple(filament, **self.paths)
        self.patch.start()
        filament.save({'spools': [
            {'id': 1, 'type': 'PLA', 'color': '00AA00', 'name': 'green', 'remaining_g': 500},
            {'id': 2, 'type': 'PLA', 'color': '0000AA', 'name': 'blue', 'remaining_g': 500},
        ], 'active': 1})

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def test_split_print_is_one_print_and_preserves_color_usage(self):
        with open(filament.SPLIT, 'w') as f:
            json.dump({'task': 'job', 'seg': [[1, 0, None], [2, 40, None]]}, f)
        filament.record('job', 100, 100, True)
        rs = filament.rows()
        self.assertEqual(len(rs), 2)
        self.assertEqual(rs[0]['print_id'], rs[1]['print_id'])
        self.assertEqual([s['remaining_g'] for s in filament.load()['spools']], [460, 440])
        html = bot_ui.UI.stats_html(None)
        self.assertIn('печатей — 1', html)
        self.assertIn('40 г', html)
        self.assertIn('60 г', html)
        self.assertEqual(len(filament.prints(rs)), 1)
        self.assertEqual(filament.prints(rs)[0]['used_g'], 100.0)
        self.assertEqual(filament.stats_text(30).splitlines()[0],
                         'За 30 дн.: печатей — 1 (1 до конца, 0 прервано), ~100 г')
        text = filament.stats_text(30)
        self.assertIn('PLA #00AA00: 40 г', text)
        self.assertIn('PLA #0000AA: 60 г', text)

    def test_legacy_segments_and_repeats_with_explicit_ids(self):
        row = {'ts': '2026-01-01T00:00:00', 'task': 'part', 'percent': 100,
               'finished': True, 'plate_g': 50, 'used_g': 25}
        parts = [row, row, {**row, 'print_id': 'a'}, {**row, 'print_id': 'b'}]
        self.assertEqual([p['used_g'] for p in filament.prints(parts)], [50, 25, 25])

    def test_unknown_weight_clears_split(self):
        with open(filament.SPLIT, 'w') as f:
            json.dump({'task': 'job', 'seg': [[1, 0, None], [2, 50, None]]}, f)
        filament.record('job', None, 50, False)
        self.assertFalse(os.path.exists(filament.SPLIT))
        filament.record('job', 100, 100, True)
        self.assertEqual([s['remaining_g'] for s in filament.load()['spools']], [400, 500])

    def test_empty_split_clears_split(self):
        with open(filament.SPLIT, 'w') as f:
            json.dump({'task': 'job', 'seg': [[1, 50, None]]}, f)
        filament.record('job', 100, 20, False)
        self.assertFalse(os.path.exists(filament.SPLIT))

    def test_price_cost_summary_and_partial_price(self):
        filament.set_price(1, 200, 1000)
        with open(filament.SPLIT, 'w') as f:
            json.dump({'task': 'priced', 'seg': [[1, 0, None], [2, 50, None]]}, f)
        filament.record('priced', 100, 100, True)
        entries = filament.prints(filament.rows())
        self.assertEqual(entries[-1]['cost_rub'], 10.0)
        self.assertTrue(entries[-1]['partial_cost'])
        self.assertEqual(filament.cost_summary(filament.rows()), (10.0, 1))

    def test_forecast_and_live_left_only_charge_active_spool(self):
        d = filament.load(); d['active'] = 1; filament.save(d)
        spools = filament.load()['spools']
        self.assertEqual(filament.live_left(spools[0], 'live', 100, 25), 475.0)
        self.assertEqual(filament.live_left(spools[1], 'live', 100, 25), 500.0)
        self.assertEqual(filament.forecast(spools[0], 'live', 100, 25, 30),
                         {'left_g': 475.0, 'need_g': 75.0, 'deficit_g': 0.0, 'minutes_to_empty': 190.0})

    def test_weigh_mid_print_does_not_double_count(self):
        d = filament.load(); d['active'] = 1; filament.save(d)
        filament.weigh(1, 450, task='live', pct=25, grams=100)
        spool = filament.get(filament.load(), 1)
        self.assertEqual(spool['remaining_g'], 475.0)
        self.assertEqual(filament.live_left(spool, 'live', 100, 25), 450.0)


if __name__ == '__main__':
    unittest.main()
