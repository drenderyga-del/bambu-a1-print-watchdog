import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import filament
import spool_choice as choice


VIOLET = {'tray_type': 'PLA', 'tray_color': '5E43B7FF'}
GREEN = {'tray_type': 'PLA', 'tray_color': '00AE42FF'}


class SpoolChoiceTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        root = Path(folder.name)
        self.path = root / 'spools.json'
        mocks = patch.multiple(filament, SPOOLS=str(self.path), USAGE=str(root/'usage.jsonl'),
                               SPLIT=str(root/'.job_split.json'))
        mocks.start()
        self.addCleanup(mocks.stop)
        filament.add('PLA Basic', '00AE42', 500, 'Apple Green')
        filament.add('PLA Basic', 'F55A74', 400, 'Purple')
        filament.add('PLA Silk', '2E8B57', 250, 'Silk Green-Red')
        filament.add('PLA', '6FCAEF', 500, 'Bambu PLA Basic Blueberry Bubblegum (градиент)')
        self.state = dict(gcode_state='IDLE', vt_tray=VIOLET)
        self.job = None

    def printing(self):
        self.state.update(gcode_state='RUNNING', subtask_name='box')
        self.job = dict(task='box', grams=100, pct=30, done=False)

    def choose(self, phrase, **opts):
        return choice.choose(choice.parse(phrase), self.state, self.job, **opts)

    def test_explicit_choice_by_colour_uses_name_before_stale_swatch(self):
        for s in ('Печатаем сегодня фиолетовым!', 'Сегодня печатаем фиолетовым',
                  'на принтере стоит фиолетовая катушка', 'Поставил Purple', 'печатаем №2'):
            self.assertEqual(self.choose(s)[1], 2, s)
        self.assertIn('400 г', self.choose('печатаем фиолетовым')[0])
        self.assertIsNone(self.choose('печатаем розовым')[1])
        self.assertEqual(filament.load()['active'], 2)
        self.assertIsNone(filament.check_default(VIOLET))
        self.assertEqual(filament.load()['spools'][1]['color'], 'F55A74')

    def test_named_partial_full_and_transliterated_spool(self):
        for text, sid in [('печатаем Blueberry', 4), ('печатаем Блуберри Баблгам', 4),
                          ('выбери Apple Green', 1), ('печатаем силк грин', 3)]:
            self.assertEqual(self.choose(text)[1], sid)

    def test_question_negation_future_and_ambiguous_phrases_cannot_switch(self):
        before = self.path.read_bytes()
        for text in ('Печатаем фиолетовым?', 'Если печатаем фиолетовым', 'Не печатаем фиолетовым',
                     'печатаем не зелёным', 'печатаем завтра Purple', 'стоит ли поменять на Purple',
                     'Например, печатаем сегодня фиолетовым', 'А сколько осталось Purple?', 'Purple'):
            self.assertIsNone(choice.parse(text), text)
        for text in ('Печатаем зелёным', 'печатаем красным и фиолетовым', 'выбери PLA', 'выбери №87'):
            self.assertIsNone(self.choose(text)[1])
        self.assertIn('№3', self.choose('печатаем зеленым')[0])
        self.assertEqual(self.choose('печатаем фиолетовым', preview=True)[1], 2)
        self.assertEqual(self.path.read_bytes(), before)

    def test_empty_estimate_does_not_hide_physical_spool_or_invent_weight(self):
        db = filament.load()
        db['spools'][3]['remaining_g'] = -12.4
        filament.save(db)
        message, sid = self.choose('печатаем Blueberry')
        self.assertEqual(sid, 4)
        self.assertIn('/left 4', message)
        self.assertEqual(filament.load()['spools'][3]['remaining_g'], -12.4)

    def test_explicit_default_survives_reloads_and_multiple_jobs(self):
        self.choose('печатаем фиолетовым')
        for n in range(2):
            self.assertIsNone(filament.check_default(VIOLET))
            filament.record(f'box-{n}', 20, 100, True, VIOLET)
        self.assertEqual([r['spool'] for r in filament.rows()], [2, 2])
        self.assertEqual(filament.load()['spools'][1]['remaining_g'], 360)

    def test_external_change_does_not_assign_by_colour_without_confirmation(self):
        self.choose('печатаем фиолетовым')
        self.assertIn('External', filament.check_default(GREEN))
        self.assertIsNone(filament.active(filament.load(), GREEN))
        filament.record('box', 150, 100, True, GREEN)
        self.assertIsNone(filament.rows()[0]['spool'])
        self.assertEqual([s['remaining_g'] for s in filament.load()['spools']], [500, 400, 250, 500])
        filament.add('PLA', '333333', 1000, 'Black')
        self.assertIsNone(filament.load()['active'])

    def test_correcting_forgotten_selection_charges_full_print(self):
        self.printing()
        result, sid = self.choose('печатаем сегодня фиолетовым')
        self.assertIsNone(sid)
        self.assertIn('с начала печати №2', result)
        self.assertEqual(filament.load()['active'], 1)
        self.assertEqual(self.choose('с начала печати №2')[1], 2)
        filament.record('box', 100, 100, True)
        self.assertEqual([(r['spool'], r['used_g']) for r in filament.rows()], [(2, 100)])

    def test_actual_replacement_only_bills_new_material_after_switch(self):
        self.printing()
        self.assertEqual(self.choose('поменял на фиолетовый')[1], 2)
        self.assertEqual(self.choose('поменял на фиолетовый')[1], 2)
        self.assertIsNone(self.choose('с начала печати №1')[1])
        filament.record('box', 100, 100, True)
        self.assertEqual([(r['spool'], r['used_g']) for r in filament.rows()], [(1, 30), (2, 70)])

    def test_correction_cannot_change_a_completed_job(self):
        self.assertIsNone(self.choose('с начала печати №2')[1])
        self.assertEqual(filament.load()['active'], 1)

    def test_cli_dry_run_and_real_selection_only_while_idle(self):
        from datetime import datetime
        status = self.path.parent/'status.json'
        state = dict(self.state, updated=datetime.now().isoformat())
        status.write_text(json.dumps(state))
        with patch('builtins.print'):
            with patch.object(sys, 'argv', ['spool_choice.py', '--check', 'печатаем фиолетовым']):
                choice.main()
            self.assertEqual(filament.load()['active'], 1)
            with patch.object(sys, 'argv', ['spool_choice.py', 'печатаем фиолетовым']):
                choice.main()
            self.assertEqual(filament.load()['active'], 2)
            for change in ({'gcode_state': 'RUNNING'}, {'updated': '2000-01-01T00:00:00'}):
                status.write_text(json.dumps({**state, **change}))
                with patch.object(sys, 'argv', ['spool_choice.py', 'печатаем №1']), patch('sys.stderr'):
                    with self.assertRaises(SystemExit): choice.main()
                self.assertEqual(filament.load()['active'], 2)
