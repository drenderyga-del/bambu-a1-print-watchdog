import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import filament
import spool_choice as choice
import spool_profiles as profiles


class InventoryTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        mocked = patch.multiple(filament, SPOOLS=str(root/'spools.json'), USAGE=str(root/'usage.jsonl'),
                                SPLIT=str(root/'split.json'), PROJECTS=str(root))
        mocked.start()
        self.addCleanup(mocked.stop)
        filament.add('PLA Basic', 'F55A74', 250, 'Purple')
        filament.add('PLA Matte', 'F7E6DE', 120, 'Desert')

    def command(self, text, job=None):
        return choice.inventory_command(text, {'gcode_state': 'RUNNING' if job else 'IDLE'}, job)

    def test_suggest_by_family_and_name_with_wrong_swatch_and_exclude_other_materials(self):
        filament.add('PETG', '5E43B7', 900, 'Purple')
        filament.add('PLA Silk', '5E43B7', 220, 'Violet')
        before = filament.load()
        purple = {'tray_type': 'PLA', 'tray_color': '#5e43b7ff'}
        self.assertEqual([s['id'] for s in choice.candidates(before, purple)], [4, 1])
        self.assertIn('несколько', choice.suggestion(before, purple))
        self.assertEqual(choice.candidates(before, dict(purple, tray_color='F55A74')), [])
        self.assertEqual(choice.candidates(before, {}), [])
        self.assertEqual(filament.load(), before)

    def test_lookup_single_plate_in_local_multiplate_project(self):
        project = self.root/'thing'
        project.mkdir()
        with zipfile.ZipFile(project/'part.3mf', 'w') as z:
            z.writestr('Metadata/slice_info.config', '''<config>
              <plate><metadata key="index" value="1"/><metadata key="weight" value="80"/></plate>
              <plate><metadata key="index" value="2"/><metadata key="weight" value="132.5"/>
              <filament type="PLA" color="#F7E6DE"/></plate></config>''')
        plate = filament.plate_info('part_plate_2')
        self.assertEqual(plate['weight_g'], 132.5)
        self.assertEqual(filament.plate_grams('part_plate_1'), 80)
        self.assertIn('Desert', choice.suggestion(filament.load(), choice.plate_tray(plate)))
        self.assertIsNone(choice.plate_tray({'filament': 'PLA #000000, PLA #FFFFFF'}))

    def test_archiving_keeps_history_price_calibration_and_ids(self):
        self.command('/price 2 990 750')
        self.command('/flow 2 0,99')
        self.command('/k 2 0.02')
        filament.record('first', 12, 100, True)
        rows = filament.rows()
        self.assertIn('архиве', self.command('/empty 2'))
        self.assertIn('Desert', self.command('/archive'))
        self.assertFalse(choice.matches(filament.load(), ['desert']))
        self.assertEqual(filament.add('PLA', '000000', 150, 'Black'), 3)
        self.assertIn('Возвращена', self.command('/restore 2 35,5'))
        sp = filament.get(filament.load(), 2)
        self.assertEqual((sp['remaining_g'], sp['price_rub'], sp['flow_ratio'], sp['flow_k']), (35.5, 990, .99, .02))
        self.assertEqual(filament.load()['active'], 1)
        self.assertEqual(filament.rows(), rows)

    def test_estimated_negative_is_not_confirmed_empty(self):
        self.assertIn('/empty 1', filament.record('part', 270, 100, True))
        self.assertEqual(filament.active(filament.load())['remaining_g'], -20)
        self.assertIn('взвешиванием', self.command('/estimate 80'))
        filament.weigh(1, 0)
        self.assertIsNone(filament.active(filament.load()))
        self.assertEqual(filament.load()['archive'][0]['remaining_g'], 0)
        self.assertIn('Purple', self.command('/archive'))

    def test_empty_before_switch_archives_only_after_final_split(self):
        job = dict(task='part', pct=40, done=False, grams=100)
        self.assertIn('после списания', self.command('/empty 1', job))
        db = filament.load()
        self.assertEqual(db['active'], 1)
        filament.switch(db, 2, 'part', 40)
        filament.save(db)
        filament.record('part', 100, 100, True)
        self.assertEqual([(r['spool'], r['used_g']) for r in filament.rows()], [(1, 40), (2, 60)])
        self.assertEqual(filament.load()['archive'][0]['id'], 1)
        self.assertEqual(filament.active(filament.load())['remaining_g'], 60)

    def test_weighing_zero_can_be_corrected_before_finish(self):
        filament.weigh(1, 0, 'part', 40, 100)
        filament.weigh(1, 80, 'part', 40, 100)
        filament.record('part', 100, 100, True)
        self.assertEqual(filament.active(filament.load())['remaining_g'], 20)
        filament.weigh(1, 0, 'second', 40, None)
        filament.record('second', None, 50, False)
        self.assertEqual(filament.load()['archive'][0]['id'], 1)

    def test_price_and_estimate_include_live_spend_once(self):
        self.command('/price 1 990 750')
        job = dict(task='part', pct=50, done=False, grams=100)
        preview = self.command('/estimate 120', job)
        self.assertIn('останется 80 г', preview)
        self.assertIn('158,40 ₽', preview)
        self.assertEqual(filament.active(filament.load())['remaining_g'], 250)
        self.assertEqual(filament.rows(), [])
        self.assertIn('Не хватит 5 г', self.command('/estimate 125 2'))

    def test_invalid_commands_leave_inventory_intact(self):
        before = Path(filament.SPOOLS).read_bytes()
        for line in ['/empty', '/empty 1 extra', '/empty 11', '/price 1 nan', '/price 2 150 0',
                     '/price 1 -5', '/profile 1 ../../../other', '/flow 1 inf', '/flow 1 0.1', '/k 1 -1',
                     '/restore 1 20', '/estimate nan', '/estimate -12', '/profile 1 custom']:
            self.assertTrue(self.command(line), line)
            self.assertEqual(Path(filament.SPOOLS).read_bytes(), before, line)

    def test_local_profile_and_per_spool_flow_do_not_transfer_to_different_base(self):
        (self.root/'special.json').write_text(json.dumps(dict(inherits='Generic PLA @BBL A1',
            filament_flow_ratio=['0.99813'], filament_colour=['#ABCDEF'])))
        db = filament.load()
        sp = filament.get(db, 1)
        sp.update(profile='custom', preset='special')
        filament.save(db)
        self.assertEqual(profiles.settings(sp, None, self.root)[1]['filament_flow_ratio'], ['0.99813'])
        self.command('/flow 1 1,01')
        self.command('/k 1 0,025')
        _, overrides = profiles.settings(filament.active(filament.load()), None, self.root)
        self.assertEqual(overrides['filament_flow_ratio'], ['1.01'])
        self.assertNotIn('flow_k', overrides)
        self.command('/profile 1 silk')
        sp = filament.active(filament.load())
        self.assertNotIn('flow_k', sp)
        parent, settings = profiles.settings(sp, None, self.root)
        self.assertIn('Silk', parent)
        self.assertNotIn('filament_flow_ratio', settings)
        self.assertIn('Matte', self.command('/profile 2'))
        self.assertNotIn('flow_ratio', filament.get(filament.load(), 2))
        with self.assertRaises(ValueError): profiles.settings(dict(sp, profile='custom', preset='../bad'), None, self.root)
        with self.assertRaises(ValueError): profiles.settings({'type': 'PETG'}, None, self.root)


if __name__ == '__main__':
    unittest.main()
