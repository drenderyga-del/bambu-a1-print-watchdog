import json
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import bot_ui
import filament
import monitor


class WatchdogTests(unittest.TestCase):
    def mocked(self, obj, name, *args, **kwargs):
        p = patch.object(obj, name, *args, **kwargs)
        self.addCleanup(p.stop)
        return p.start()

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        for module, paths in (
            (monitor, {'HERE': root, 'FRAMES': root, 'JOB_FILE': root / 'job.json',
                       'CONFIRMED': root / 'confirmed.json'}),
            (bot_ui, {'HERE': root, 'TG_FILE': root / 'tg.json', 'CARD_FILE': root / 'card.json'}),
            (filament, {'SPOOLS': root / 'spools.json', 'USAGE': root / 'usage.jsonl',
                        'SPLIT': root / 'split.json'}),
        ):
            for key, value in paths.items(): self.mocked(module, key, str(value))
        (root / 'tg.json').write_text(json.dumps({'chat_id': 42, 'token': 'test'}))
        self.mocked(monitor, 'creds', return_value=('test', 'test'))
        self.mocked(monitor, 'find_ip', return_value='test.invalid')
        self.mocked(monitor, 'log')
        self.mocked(monitor, 'telegram')
        self.notify = self.mocked(monitor, 'notify')
        self.local_notice = self.mocked(monitor, 'local_notice')
        self.mocked(monitor, 'CFG', {'auto_pause': True})
        self.sleep = self.mocked(monitor.time, 'sleep')
        self.mocked(monitor, 'grab_frame', return_value=b'second')
        self.mocked(monitor.threading, 'Thread')
        self.w = monitor.Watch()
        self.w.incident = Mock()
        self.w.client = Mock()
        self.w.client.publish.return_value.rc = monitor.mqtt.MQTT_ERR_SUCCESS
        self.w.client.is_connected.return_value = True
        self.w.job = {'task': 'box', 'pct': 25, 'done': False, 'grams': 100, 'start': '2026-01-01T10:00:00'}
        self.ui = self.w.ui
        self.ui.card = 10
        self.ui.api = Mock(return_value={'ok': True, 'result': {'message_id': 11}})
        self.ui.media_api = Mock(return_value={'ok': True, 'result': {'message_id': 12}})
        self.ui.refresh_card = Mock()
        self.report(gcode_state='RUNNING', subtask_name='box', mc_percent=25)

    def report(self, **data):
        msg = SimpleNamespace(payload=json.dumps({'print': data}))
        self.w.on_message(self.w.client, None, msg)

    def press(self, data, mid=10, chat=42):
        self.ui.on_callback({'id': 'cb', 'data': data,
                             'message': {'message_id': mid, 'chat': {'id': chat}, 'caption': 'Оповещение'}})

    def test_interrupted_status_write_preserves_last_complete_report(self):
        path = self.root / 'status.json'
        before = path.read_bytes()
        real_dump = json.dump
        def interrupted(value, stream, **kwargs):
            if 'status.json' in stream.name:
                stream.write('{')
                raise OSError('simulated disk failure')
            return real_dump(value, stream, **kwargs)
        with patch.object(monitor.json, 'dump', side_effect=interrupted), self.assertRaises(OSError):
            self.report(nozzle_temper=180)
        self.assertEqual(path.read_bytes(), before)
        self.assertFalse((self.root / 'status.json.tmp').exists())
        self.report(nozzle_temper=205)
        self.assertEqual(json.loads(path.read_text())['nozzle_temper'], 205)

    def test_old_confirmation_cannot_stop_another_pause_even_for_same_file(self):
        self.report(gcode_state='PAUSE')
        old = self.w.control_id
        self.press('stop?:' + old, mid=33)
        confirm, cancel = self.ui.api.call_args.args[1]['reply_markup']['inline_keyboard'][0]
        self.assertEqual(confirm['callback_data'], 'stop!:' + old)
        self.press(cancel['callback_data'], mid=33)
        self.assertEqual(self.ui.card, 10)
        self.assertEqual(self.ui.api.call_args.args[1]['reply_markup'], bot_ui.pause_keyboard(old))
        self.report(gcode_state='RUNNING')
        self.report(gcode_state='PAUSE')
        self.assertNotEqual(self.w.control_id, old)
        for action in [confirm['callback_data'], 'resume:' + old, 'resume', 'stop!', 'stop?']:
            self.press(action, mid=33)
        self.w.client.publish.assert_not_called()

    def test_valid_pause_and_resume_with_alert(self):
        old = self.w.control_id
        self.report(mc_percent=26)
        self.assertEqual(old, self.w.control_id)
        self.press('pause?:' + old)
        confirm = self.ui.api.call_args.args[1]['reply_markup']['inline_keyboard'][0][0]['callback_data']
        self.w.client.publish.assert_not_called()
        self.sleep.side_effect = lambda _: self.report(gcode_state='PAUSE')
        self.press(confirm)
        self.assertEqual(json.loads(self.w.client.publish.call_args.args[1])['print']['command'], 'pause')
        paused = self.w.control_id
        self.sleep.side_effect = lambda _: self.report(gcode_state='RUNNING')
        self.press('resume:' + paused, mid=33)
        self.assertEqual(self.w.client.publish.call_count, 2)
        self.assertEqual(json.loads(self.w.client.publish.call_args.args[1])['print']['command'], 'resume')
        method, data = self.ui.api.call_args.args
        self.assertEqual(method, 'editMessageCaption')
        self.assertEqual(data['message_id'], 33)
        self.assertIn('Продолжено', data['caption'])
        self.assertEqual(self.ui.card, 10)
        self.press('resume:' + paused)
        self.assertEqual(self.w.client.publish.call_count, 2)

    def test_duplicate_during_wait_and_wrong_state_do_not_publish(self):
        token = self.w.control_id
        self.press('resume:' + token)
        self.press('stop!:' + token)
        self.press('pause!:' + token, chat=999)
        self.w.client.publish.assert_not_called()
        self.assertIsNone(self.w.send_control('pause', token))
        self.assertIsNotNone(self.w.send_control('pause', token))
        self.w.client.publish.assert_called_once()

    def test_disconnect_expired_telemetry_and_reconnect(self):
        token = self.w.control_id
        self.w.client.is_connected.return_value = False
        self.press('pause!:' + token)
        self.w.client.is_connected.return_value = True
        self.w.report_at = time.monotonic() - 61
        self.report(command='ack')
        self.press('pause!:' + token)
        self.w.client.publish.assert_not_called()
        self.w.on_connect(self.w.client, None, None, 0)
        self.w.client.publish.reset_mock()
        self.report(mc_percent=30)
        self.assertIsNone(self.w.control_id)
        self.report(gcode_state='RUNNING')
        self.assertNotEqual(self.w.control_id, token)
        self.press('pause!:' + token)
        self.w.client.publish.assert_not_called()

    def test_widget_requires_current_card_chat_and_state(self):
        self.ui.card_widget = True
        q = {'id': 'w', 'message_id': 10, 'data': 'pause:' + self.w.control_id}
        for change in [{}, {'chat': {'id': 999}}, {'chat': {'id': 42}, 'message_id': 99},
                       {'chat': {'id': 42}, 'data': 'pause'}, {'chat': {'id': 42}, 'data': 'pause:old'}]:
            self.ui.on_widget_query({**q, **change})
        self.w.client.publish.assert_not_called()
        self.sleep.side_effect = lambda _: self.report(gcode_state='PAUSE')
        self.ui.on_widget_query({**q, 'chat': {'id': 42}})
        self.w.client.publish.assert_called_once()

    def test_timeout_leaves_resume_button_in_place(self):
        self.report(gcode_state='PAUSE')
        self.press('resume:' + self.w.control_id, mid=33)
        self.assertEqual([c.args[0] for c in self.ui.api.call_args_list], ['answerCallbackQuery', 'sendMessage'])
        self.assertIn('не подтвердил', self.ui.api.call_args.args[1]['text'])

    def test_usage_limit_alert_and_recovery_are_sent_once(self):
        for _ in range(4): self.w.ai_failure(RuntimeError("You've hit your usage limit. Try again later."))
        self.notify.assert_called_once()
        self.assertIn('Лимит', self.ui.card_html())
        self.assertIn('Лимит', json.loads(self.ui.card_data())['c'][2])
        monitor.CFG['auto_pause'] = False
        self.w.ai_success()
        self.w.ai_success()
        self.assertEqual(self.notify.call_count, 2)
        self.assertIn('выключена', self.notify.call_args.args[1])
        self.assertIsNone(self.w.ai_issue)

    def test_transient_errors_keep_three_attempt_threshold(self):
        for _ in range(2): self.w.ai_failure(TimeoutError())
        self.notify.assert_not_called()
        self.w.ai_failure(TimeoutError())
        self.notify.assert_called_once()

    def test_broken_resize_cannot_return_the_previous_photo(self):
        latest = self.root / 'latest.jpg'
        latest.write_bytes(b'old')
        resize = self.mocked(monitor.subprocess, 'run', side_effect=subprocess.CalledProcessError(1, 'sips'))
        with self.assertRaises(subprocess.CalledProcessError): monitor.save_frame(b'bad')
        self.assertTrue(resize.call_args.kwargs['check'])
        self.assertEqual(latest.read_bytes(), b'old')

    def check_frame(self, verdicts):
        current = self.root / 'first.jpg'
        current.write_bytes(b'first')
        second = self.root / 'second.jpg'
        second.write_bytes(b'second')
        (self.root / 'latest.jpg').write_bytes(b'unrelated')
        self.mocked(monitor, 'save_frame', return_value=str(second))
        ai = self.mocked(monitor, 'ai_check', side_effect=verdicts)
        self.w.check_frame(str(current), self.w.control_id, 'box', self.w.job['start'], None, '')
        return ai

    def test_new_task_during_recheck_discards_old_result(self):
        def check(*args, **kwargs):
            if kwargs: return 'suspect', 'first'
            self.report(subtask_name='other')
            return 'fail', 'second'
        ai = self.check_frame(check)
        self.assertEqual(ai.call_count, 2)
        self.w.client.publish.assert_not_called()
        self.assertNotIn('second', (self.root / 'verdicts.log').read_text())

    def test_confirmed_fail_uses_exact_recheck_photo_and_new_pause_token(self):
        def progress(seconds):
            if seconds == 1: self.report(gcode_state='PAUSE')
        self.sleep.side_effect = progress
        ai = self.check_frame([('suspect', 'first'), ('fail', 'second')])
        self.assertEqual(ai.call_count, 2)
        self.assertEqual((self.root / 'suspect_first.jpg').read_bytes(), b'first')
        self.w.client.publish.assert_called_once()
        title, body, image, keyboard = self.notify.call_args.args
        self.assertIn('поставил паузу', title)
        self.assertEqual(Path(image).read_bytes(), b'second')
        self.assertEqual(keyboard, bot_ui.pause_keyboard(self.w.control_id))
        self.report(gcode_state='RUNNING')
        self.assertEqual(json.loads(Path(monitor.CONFIRMED).read_text())['start'], self.w.job['start'])

    def test_previous_run_of_same_file_is_not_a_reference(self):
        old = self.root / 'old.jpg'
        old.touch()
        Path(monitor.CONFIRMED).write_text(json.dumps({'subtask': 'box', 'frame': str(old), 'start': 'yesterday'}))
        self.w.ok_hist = [(time.time() - 500, str(old), ('box', 'yesterday'))]
        ai = self.check_frame([('ok', 'clear')])
        self.assertIsNone(ai.call_args.args[4])
        self.assertIsNone(ai.call_args.kwargs['prev'])
        self.assertEqual(Path(self.w.ok_hist[0][1]).read_bytes(), b'first')

    def test_unconfirmed_failure_does_not_pause(self):
        self.check_frame([('fail', 'first'), ('unclear', 'second')])
        self.w.client.publish.assert_not_called()
        self.notify.assert_called_once()
        self.assertIn('продолжается', self.notify.call_args.args[1])

    def test_failed_publish_warns_without_offering_resume(self):
        self.w.client.publish.return_value.rc = monitor.mqtt.MQTT_ERR_NO_CONN
        self.check_frame([('fail', 'first'), ('fail', 'second')])
        self.assertIn('Не удалось', self.notify.call_args.args[0])
        self.assertNotIn('Продолжить', self.notify.call_args.args[1])
        self.assertIsNone(self.notify.call_args.args[3])

    def test_warning_mode_never_publishes(self):
        monitor.CFG['auto_pause'] = False
        self.check_frame([('fail', 'first'), ('fail', 'second')])
        self.w.client.publish.assert_not_called()
        self.assertIsNone(self.notify.call_args.args[3])
        self.assertNotIn('Продолжить', self.notify.call_args.args[1])

    def test_valid_stop_requires_confirmation_and_preserves_pinned_card(self):
        self.report(gcode_state='PAUSE')
        token = self.w.control_id
        self.press('stop?:' + token, mid=33)
        self.w.client.publish.assert_not_called()
        yes = self.ui.api.call_args.args[1]['reply_markup']['inline_keyboard'][0][0]
        self.sleep.side_effect = lambda _: self.report(gcode_state='FAILED')
        self.press(yes['callback_data'], mid=33)
        self.w.client.publish.assert_called_once()
        self.assertEqual(json.loads(self.w.client.publish.call_args.args[1])['print']['command'], 'stop')
        self.assertEqual(self.ui.card, 10)
        self.assertIn('остановлена', self.ui.api.call_args.args[1]['caption'])
        self.assertEqual(filament.rows()[0]['used_g'], 25)

    def test_stale_report_requests_full_status_before_enabling_buttons(self):
        self.w.report_at = time.monotonic() - 61
        old = self.w.control_id
        self.report(nozzle_temper=204)
        self.assertIsNone(self.w.control_id)
        self.assertEqual(json.loads(self.w.client.publish.call_args.args[1])['pushing']['command'], 'pushall')
        self.report(gcode_state='RUNNING')
        self.assertNotEqual(self.w.control_id, old)
        self.assertIsNotNone(self.w.control_id)

    def test_compact_card_has_two_neutral_actions_and_an_accurate_reserve(self):
        filament.add('PLA', '95C643', 505, 'Green')
        filament.add('PLA', '414950', 345, 'Graphite')
        filament.add('PLA', 'FFFFEE', 760, 'Ivory')
        self.mocked(bot_ui.panel_art, 'spool_card', return_value=b'jpeg')
        self.ui.on_text('/spools')
        _, caption, kb, edit = self.ui.media_api.call_args.args
        self.assertIsNone(edit)
        self.assertEqual(kb['inline_keyboard'], [[bot_ui.btn('Взвесить', 'weigh:1'),
                                                  bot_ui.btn('Сменить', 'pick:0')]])
        self.assertIn('2 шт.', caption)
        self.assertIn('1,10 кг', caption)
        self.press('pick:0', mid=12)
        data = self.ui.api.call_args.args[1]
        self.assertEqual(data['message_id'], 12)
        options = [b['callback_data'] for row in data['reply_markup']['inline_keyboard'] for b in row]
        self.assertNotIn('use:1', options)
        self.assertIn('use:2', options)
        self.assertIn('use:3', options)

    def test_identical_spool_names_remain_distinguishable_when_switching(self):
        for _ in range(3): filament.add('PLA', 'FFFFFF', 500, '')
        self.ui.show_stock(choose=True)
        rows = self.ui.api.call_args.args[1]['reply_markup']['inline_keyboard']
        self.assertNotEqual(rows[0][0]['text'], rows[1][0]['text'])
        self.assertIn('№2', rows[0][0]['text'])
        self.press('use:2', mid=11)
        self.assertIn('№2', self.ui.api.call_args.args[1]['text'])

    def test_menu_stock_can_open_active_settings_without_a_persistent_keyboard(self):
        filament.add('PLA', '000000', 21, 'Black')
        self.ui.on_text('🧵 Катушки')
        self.assertEqual(self.ui.api.call_args_list[0].args[1]['reply_markup'], {'remove_keyboard': True})
        self.ui.on_text('/stock')
        self.assertEqual(self.ui.api.call_args.args[1]['reply_markup']['inline_keyboard'][0][0]['callback_data'], 'sp:1')
        self.ui.on_text('/help')
        self.assertIn('/stock', self.ui.api.call_args.args[1]['text'])

    def test_switch_from_command_is_confirmed_once_and_protects_both_spools(self):
        filament.add('PLA', '95C643', 300, 'Green')
        filament.add('PLA', '000000', 200, 'Black')
        self.w.handle_text('/use 2')
        self.assertEqual(filament.load()['active'], 1)
        confirm = self.ui.api.call_args.args[1]['reply_markup']['inline_keyboard'][0][0]['callback_data']
        self.press(confirm, mid=99)
        self.assertEqual(filament.load()['active'], 1)
        self.press(confirm, mid=11)
        self.assertEqual(filament.load()['active'], 2)
        self.press(confirm, mid=11)
        self.assertEqual(filament.segments('box', 50), [(1, 25), (2, 25)])
        for sid in (1, 2):
            self.w.handle_text(f'/del {sid}')
            self.assertIsNone(self.ui.wiz)
            self.assertIsNotNone(filament.get(filament.load(), sid))
        self.w.client.publish.assert_not_called()

    def test_first_spool_and_expired_add_form(self):
        self.ui.on_text('/spools')
        self.assertIn('add', str(self.ui.api.call_args.args[1]['reply_markup']))
        self.ui.on_text('/add')
        for data in ['wz:t:PLA Basic', 'wz:c:95C643', 'wz:g:750', 'wz:n:']:
            self.press(data, mid=11)
        self.press('wz:ok', mid=22)
        self.assertFalse(filament.load()['spools'])
        self.press('wz:ok', mid=11)
        self.press('wz:ok', mid=11)
        self.assertEqual(len(filament.load()['spools']), 1)
        self.assertEqual(filament.load()['active'], 1)

    def test_ui_weight_during_print_keeps_physical_remainder(self):
        sid = filament.add('PLA', 'AAAAAA', 500, 'green')
        self.ui.navigate(f'weigh:{sid}', 10)
        self.ui.on_text('450')
        spool = filament.get(filament.load(), sid)
        self.assertEqual(spool['remaining_g'], 475.0)
        self.assertEqual(filament.live_left(spool, 'box', 100, 25), 450.0)

    def test_ui_price_requires_explicit_mass_and_keeps_price_fields(self):
        sid = filament.add('PLA', 'AAAAAA', 500, 'green')
        self.ui.navigate(f'price:{sid}', 10)
        self.ui.on_text('990 / 750')
        spool = filament.get(filament.load(), sid)
        self.assertEqual(spool['price_rub'], 990.0)
        self.assertEqual(spool['net_g'], 750.0)

    def test_stale_spool_change_confirmation_is_rejected_after_state_change(self):
        sid = filament.add('PLA', 'AAAAAA', 500, 'green')
        self.ui.navigate(f'use:{sid}', 10)
        token = self.ui.wiz['token']
        self.report(gcode_state='PAUSE')
        with self.assertRaises(ValueError): self.ui.navigate(f'confirm:{sid}:{token}', 10)
        self.assertIsNotNone(self.ui.wiz)

    def test_history_rejects_invalid_job_id_without_external_calls(self):
        self.ui.navigate('job:0:missing-print-id', 10)
        self.assertTrue(self.ui.api.called)
        self.assertFalse(self.ui.media_api.called)

    def test_photo_400_html_falls_back_to_plain_text(self):
        self.ui.media_api.return_value = {'ok': False, 'error_code': 400,
                                          'description': "can't parse entities"}
        self.ui.api.side_effect = [{'ok': False, 'error_code': 400, 'description': 'parse error'},
                                   {'ok': True, 'result': {'message_id': 13}}]
        self.ui.rich('<b>broken & text</b>', picture=lambda: b'jpg', plain='broken text')
        self.ui.media_api.assert_called_once()
        self.assertEqual(self.ui.api.call_count, 2)
        self.assertNotIn('parse_mode', self.ui.api.call_args.args[1])
        self.assertEqual(self.ui.api.call_args.args[1]['text'], 'broken text')

    def test_photo_timeout_does_not_duplicate_text_fallback(self):
        self.ui.media_api.return_value = {'ok': False, 'description': 'Нет ответа Telegram'}
        self.ui.rich('<b>caption</b>', picture=lambda: b'jpg')
        self.ui.media_api.assert_called_once()
        self.ui.api.assert_not_called()

    def test_clone_opens_add_flow_with_copied_fields(self):
        sid = filament.add('PLA', 'AAAAAA', 500, 'green')
        filament.set_price(sid, 990, 750)
        self.ui.navigate(f'clone:{sid}', 10)
        self.assertEqual(self.ui.wiz['step'], 'grams')
        self.assertEqual(self.ui.wiz['type'], 'PLA')
        self.assertEqual(self.ui.wiz['color'], 'AAAAAA')
        self.assertEqual(self.ui.wiz['price_rub'], 990.0)

    def test_card_refresh_replaces_expired_buttons_with_unchanged_text(self):
        self.ui.rich = Mock(return_value={'ok': True})
        self.ui.card_text = (self.ui.card_html(), 'old')
        bot_ui.UI.refresh_card(self.ui)
        self.ui.rich.assert_called_once()
        kb = self.ui.rich.call_args.args[1]['inline_keyboard'][0]
        self.assertIn('pause?:' + self.w.control_id, [x['callback_data'] for x in kb])
        bot_ui.UI.refresh_card(self.ui)
        self.ui.rich.assert_called_once()

    def test_text_and_card_hide_previous_job_verdict(self):
        log = self.root / 'verdicts.log'
        log.write_text('2026-01-01 09:59:59\tfail\told reason\n')
        self.assertNotIn('old reason', self.w.status_text())
        self.assertNotIn('old reason', self.ui.card_html())
        self.assertNotIn('old reason', self.ui.card_data())
        log.write_text('2026-01-01 10:01:59\tok\tcurrent reason\n')
        self.assertIn('current reason', self.w.status_text())
        self.assertIn('current reason', self.ui.card_data())

    def test_suspect_and_fail_trigger_immediate_two_frame_review(self):
        for verdict in ('suspect', 'fail'):
            with self.subTest(verdict=verdict):
                self.sleep.reset_mock()
                monitor.grab_frame.reset_mock()
                ai = self.check_frame([(verdict, 'first'), ('ok', 'clear')])
                self.sleep.assert_not_called()
                monitor.grab_frame.assert_called_once()
                self.assertEqual(ai.call_count, 2)
                second = ai.call_args.args
                self.assertEqual(Path(second[0]).read_bytes(), b'second')
                self.assertEqual(Path(second[5][0]).read_bytes(), b'first')
                self.assertFalse(self.w.reviewing)
                self.w.client.publish.assert_not_called()

    def test_state_change_during_capture_cancels_recheck(self):
        def capture(*args):
            self.report(gcode_state='PAUSE')
            return b'second'
        monitor.grab_frame.side_effect = capture
        ai = self.check_frame([('suspect', 'first')])
        ai.assert_called_once()
        self.assertFalse(self.w.reviewing)
        self.w.client.publish.assert_not_called()

    def test_failed_immediate_capture_warns_without_using_old_photo(self):
        monitor.grab_frame.side_effect = TimeoutError()
        ai = self.check_frame([('suspect', 'first')])
        ai.assert_called_once()
        self.notify.assert_called_once()
        self.assertEqual(Path(self.notify.call_args.args[2]).read_bytes(), b'first')
        self.assertFalse(self.w.reviewing)
        self.w.client.publish.assert_not_called()

    def test_review_uses_astra_without_first_models_diagnosis(self):
        def run(cmd, **kwargs):
            self.assertEqual(cmd[cmd.index('-m') + 1], 'gpt-6.3-astra')
            self.assertNotIn('false lead', cmd[-1])
            self.assertTrue(cmd[cmd.index('--output-schema') + 1].endswith('review_schema.json'))
            Path(cmd[cmd.index('-o') + 1]).write_text(json.dumps(
                dict(verdict='fail', reason='нити', defect='spaghetti', seen='a', earlier='b',
                     same_defect_visible_in_both=False)))
            return SimpleNamespace(returncode=0)
        (self.root / 'prompt.txt').write_text('prompt')
        self.mocked(monitor.subprocess, 'run', side_effect=run)
        verdict, _ = monitor.ai_check('latest', {}, None, '', first=('first', 'false lead'), effort='medium')
        self.assertEqual(verdict, 'suspect')

    def test_review_error_and_rejection_leave_printer_running(self):
        self.check_frame([('fail', 'first'), TimeoutError()])
        self.w.client.publish.assert_not_called()
        self.assertIn('не ответила', self.notify.call_args.args[1])
        self.check_frame([('fail', 'first'), ('ok', 'чисто')])
        self.w.client.publish.assert_not_called()
        self.notify.assert_called_once()

    def test_confirmed_defect_requires_both_frames(self):
        result = {'seen': 'видно', 'earlier': 'видно', 'same_defect_visible_in_both': True,
                  'defect': 'detached', 'verdict': 'fail', 'reason': 'оторвалась'}
        self.assertEqual(monitor.inspection.decode(result, True)[0], 'fail')
        for bad in ({'defect': 'none'}, {'seen': ''}, {'same_defect_visible_in_both': 'true'}):
            self.assertNotEqual(monitor.inspection.decode({**result, **bad}, True)[0], 'fail')

    def test_adaptive_schedule(self):
        self.report(layer_num=3, mc_remaining_time=60)
        self.assertEqual(self.w.check_interval(), 90)
        self.report(layer_num=20)
        self.assertEqual(self.w.check_interval(), 180)
        self.w.good_count = 3
        self.assertEqual(self.w.check_interval(), 360)
        self.report(mc_remaining_time=10)
        self.assertEqual(self.w.check_interval(), 180)
        self.w.attention = True
        self.assertEqual(self.w.check_interval(), 90)
        monitor.CFG.update(adaptive_ai=False, ai_every_s=240)
        self.assertEqual(self.w.check_interval(), 240)

    def test_declaration_is_local_and_never_controls_the_printer(self):
        self.report(gcode_state='FINISH')
        filament.add('PLA Basic', 'AAAAAA', 500, 'Gray')
        filament.add('PLA Basic', 'F55A74', 400, 'Purple')
        self.w.ask_codex = Mock()
        self.w.handle_text('Печатаем сегодня фиолетовым')
        self.assertEqual(filament.load()['active'], 2)
        self.assertIn('400 г', monitor.telegram.call_args.args[0])
        self.w.ask_codex.assert_not_called()
        self.w.client.publish.assert_not_called()
        self.ui.refresh_card.assert_called()

    def test_missing_external_suggests_file_color_once_without_debit(self):
        self.report(gcode_state='FINISH')
        self.mocked(monitor, 'important')
        filament.add('PLA Basic', '5E43B7', 400, 'Purple')
        db = filament.load()
        db['active'] = None
        filament.save(db)
        self.mocked(filament, 'plate_info', return_value={'weight_g': 50, 'filament': 'PLA #5E43B7'})
        self.report(gcode_state='RUNNING', subtask_name='next', mc_percent=4)
        self.w.fetch_weight(self.w.job)
        self.report(vt_tray={'tray_color': '5E43B7FF', 'tray_type': 'PLA'})
        monitor.important.assert_called_once()
        self.assertIn('печатаем №1', monitor.important.call_args.args[0])
        self.report(gcode_state='FINISH')
        self.assertIsNone(filament.rows()[-1]['spool'])
        self.assertEqual(filament.get(filament.load(), 1)['remaining_g'], 400)
        self.w.client.publish.assert_not_called()

    def test_inventory_commands_stay_local_and_archive_after_print(self):
        self.w.ask_codex = Mock()
        filament.add('PLA', '000000', 400, 'Black')
        for cmd in ('/price 1 1250 1000', '/estimate 40', '/profile 1', '/empty 1'):
            self.w.handle_text(cmd)
        self.assertEqual(filament.active(filament.load())['price_rub'], 1250)
        self.report(gcode_state='FINISH')
        self.w.handle_text('/archive')
        self.assertIn('Black', monitor.telegram.call_args.args[0])
        self.assertEqual(filament.rows()[-1]['cost_rub'], 125)
        self.assertIsNone(filament.load()['active'])
        self.w.ask_codex.assert_not_called()
        self.w.client.publish.assert_not_called()

    def test_new_external_setting_asks_once_and_accepts_late_choice(self):
        self.report(gcode_state='FINISH')
        self.mocked(monitor, 'important')
        filament.add('PLA Basic', '00AE42', 500, 'Apple Green')
        filament.add('PLA Basic', 'F55A74', 400, 'Purple')
        self.report(vt_tray={'tray_color': '00AE42FF', 'tray_type': 'PLA'})
        self.w.handle_text('печатаем apple green')
        change = dict(tray_color='5E43B7FF', tray_type='PLA')
        self.report(gcode_state='PREPARE', subtask_name='next', mc_percent=0, vt_tray=change)
        self.report(gcode_state='RUNNING', mc_percent=20, vt_tray=change)
        self.w.job['grams'] = 40
        monitor.important.assert_called_once()
        self.assertIn('External', monitor.important.call_args.args[0])
        self.assertIn('печатаем №2', monitor.important.call_args.args[0])
        self.assertIn('Purple', monitor.important.call_args.args[0])
        self.assertIsNone(filament.load()['active'])
        self.w.handle_text('печатаем фиолетовым')
        self.report(gcode_state='FINISH', mc_percent=100)
        self.assertEqual(filament.rows()[-1]['spool'], 2)
        self.assertEqual(filament.load()['spools'][1]['remaining_g'], 360)
        self.w.client.publish.assert_not_called()

    def test_weigh_from_telegram_button_during_print_does_not_charge_twice(self):
        sid = filament.add('PLA', 'AAAAAA', 500, 'Gray')
        self.ui.show_spools = Mock()
        self.ui.media_api = Mock(return_value={'ok': True, 'result': {'message_id': 33}})
        self.press('weigh:1', mid=33)
        self.w.handle_text('430,5')
        sp = filament.get(filament.load(), sid)
        self.assertEqual(filament.live_left(sp, 'box', 100, 25), 430.5)
        self.report(gcode_state='FINISH')
        self.assertEqual(filament.get(filament.load(), sid)['remaining_g'], 355.5)

    def test_late_external_report_does_not_charge_previous_spool(self):
        self.report(gcode_state='FINISH')
        self.mocked(monitor, 'important')
        filament.add('PLA', '00AE42', 500, 'Apple Green')
        self.report(vt_tray={'tray_color': '00AE42FF', 'tray_type': 'PLA'})
        self.w.handle_text('печатаем apple green')
        self.report(gcode_state='RUNNING', subtask_name='next', mc_percent=1)
        self.report(vt_tray={'tray_color': '5E43B7FF', 'tray_type': 'PLA'})
        self.w.job['grams'] = 50
        self.report(gcode_state='FINISH', mc_percent=100)
        monitor.important.assert_called_once()
        self.assertIsNone(filament.rows()[-1]['spool'])
        self.assertEqual(filament.load()['spools'][0]['remaining_g'], 500)

    def test_shortage_warns_once_and_resets_after_fix(self):
        sid = filament.add('PLA', 'AAAAAA', 50, 'Test')
        self.report(mc_remaining_time=60)
        self.w.check_supply()
        self.w.check_supply()
        self.notify.assert_called_once()
        self.assertIn('50 г', self.notify.call_args.args[1])
        self.assertIn('20 мин', self.notify.call_args.args[1])
        filament.weigh(sid, 250)
        self.w.check_supply()
        self.assertNotIn('warned_spool', self.w.job)

    def collect_alerts(self, state='FINISH'):
        self.w.job['done'] = state in ('FINISH', 'IDLE')
        self.report(gcode_state=state, subtask_name='Wibble_Stand_print_h70,lwg0,wx4,ww17',
                    mc_percent=100, layer_num=539, total_layer_num=539)
        self.mocked(monitor.threading, 'Timer')
        self.mocked(monitor, 'save_frame', return_value='frame.jpg')
        self.mocked(monitor, 'hms_text', return_value=None)
        self.w.incident = monitor.Watch.incident.__get__(self.w)

    def test_unload_after_finish_is_one_instruction_without_old_print_or_photo(self):
        self.collect_alerts()
        self.report(print_error=0x07FFC003)
        self.report(hms=[{'attr': 0x12FF2000, 'code': 0x00020004}])
        self.w.flush_incident()
        self.notify.assert_called_once()
        title, body, photo, kb = self.notify.call_args.args
        self.assertIn('Выгрузка', title)
        self.assertIn('катушк', body)
        for word in ('Wibble', '539', '100%', '07FF', '12FF', 'AMS', 'проблем'):
            self.assertNotIn(word, title + body)
        self.assertIsNone(photo)
        self.assertIsNone(kb)
        monitor.grab_frame.assert_not_called()
        self.assertEqual(len(filament.rows()), 0)

    def test_load_prompt_beats_empty_sensor_in_either_order(self):
        self.collect_alerts('IDLE')
        sensor = {'hms': [{'attr': 0x12FF2000, 'code': 0x00020002}]}
        check = {'print_error': 0x07FF8007}
        for first, second in ((sensor, check), (check, sensor)):
            self.report(**first)
            self.report(**second)
            self.report(**second)
            self.w.flush_incident()
            self.notify.assert_called_once()
            title, body, photo, kb = self.notify.call_args.args
            self.assertIn('Загрузка', title)
            for word in ('сопла', '«Готово»', '«Повторить»'):
                self.assertIn(word, body)
            for word in ('Wibble', 'закончился', 'ошибк', '12FF', '07FF', 'слой'):
                self.assertNotIn(word, title + body)
            self.assertIsNone(photo)
            self.assertIsNone(kb)
            self.notify.reset_mock()
            self.report(print_error=0, hms=[])
        monitor.grab_frame.assert_not_called()
        self.w.client.publish.assert_not_called()

    def test_idle_sensor_alone_does_not_claim_an_empty_spool(self):
        self.collect_alerts()
        self.report(hms=[{'attr': 0x12FF2000, 'code': 0x00020002}])
        self.w.flush_incident()
        title, body, photo, kb = self.notify.call_args.args
        self.assertIn('нить', (title + body).lower())
        self.assertNotIn('закончился', title + body)
        self.assertIsNone(photo)

    def test_pause_with_runout_still_has_active_job_photo_and_controls(self):
        self.collect_alerts('RUNNING')
        self.report(gcode_state='PAUSE', mc_percent=44, layer_num=220, print_error=0x07FF8011,
                    hms=[{'attr': 0x12FF2000, 'code': 0x00020002}])
        self.w.flush_incident()
        title, body, photo, kb = self.notify.call_args.args
        self.assertIn('пауз', title.lower())
        self.assertIn('Закончился пластик', body)
        self.assertIn('Wibble Stand', body)
        self.assertIn('44%', body)
        self.assertNotIn('_print_', body)
        self.assertNotIn('07FF', body)
        self.assertEqual(photo, 'frame.jpg')
        self.assertEqual(kb, bot_ui.pause_keyboard(self.w.control_id))

    def test_unrelated_alarm_is_not_lost_next_to_filament_prompt(self):
        self.collect_alerts()
        monitor.hms_text.side_effect = lambda code: 'Неисправен датчик.' if code == '0300400000010001' else None
        self.report(print_error=0x07FF8007, hms=[{'attr': 0x03004000, 'code': 0x00010001}])
        self.w.flush_incident()
        text = ' '.join(' '.join(c.args[:2]) for c in self.notify.call_args_list)
        self.assertIn('Неисправен датчик', text)
        self.assertIn('0300-4000-0001-0001', text)
        self.assertIn('Повторить', text)
        self.assertNotIn('Wibble', text)

    def test_active_sensor_warning_survives_a_simultaneous_nozzle_prompt(self):
        self.collect_alerts('RUNNING')
        self.report(gcode_state='PAUSE', print_error=0x07FFC00A,
                    hms=[{'attr': 0x12FF2000, 'code': 0x00020002}])
        self.w.flush_incident()
        title, body, _, kb = self.notify.call_args.args
        self.assertIn('пауз', title.lower())
        self.assertIn('не видит нить', body)
        self.assertIn('«Продолжить» на принтере', body)
        self.assertNotIn('«Готово»', body)
        self.assertEqual(kb, bot_ui.pause_keyboard(self.w.control_id))

    def test_cutter_warning_is_not_mistaken_for_a_tangled_spool(self):
        self.collect_alerts()
        monitor.hms_text.return_value = 'Нож застрял.'
        self.report(print_error=0x07FF8002)
        self.w.flush_incident()
        title, body, photo, kb = self.notify.call_args.args
        self.assertIn('Нож застрял', body)
        self.assertNotIn('катушк', body)
        self.assertIsNone(photo)

    def test_cancelled_print_is_named_once_without_raw_task_and_code(self):
        self.collect_alerts('RUNNING')
        self.report(gcode_state='FAILED', print_error=0x0300400C)
        self.w.flush_incident()
        title, body, _, kb = self.notify.call_args.args
        self.assertIn('отменена', title)
        self.assertIn('Wibble Stand', body)
        self.assertNotIn('0300', body)
        self.assertNotIn('lwg0', body)
        self.assertIsNone(kb)

    def test_finish_during_load_prompt_keeps_the_receipt(self):
        self.complete_with_camera()
        self.mocked(monitor, 'hms_text', return_value=None)
        self.report(print_error=0x07FF8007)
        self.w.flush_incident()
        self.finish_queue.enqueue.assert_called_once()
        self.assertEqual(self.finish_queue.enqueue.call_args.args[1], b'card')
        self.notify.assert_called_once()
        self.assertIn('Загрузка', self.notify.call_args.args[0])
        self.assertIsNone(self.notify.call_args.args[2])
        monitor.grab_frame.assert_called_once()

    def complete_with_camera(self):
        self.finish_queue = self.mocked(monitor, 'OUTBOX', Mock())
        self.mocked(monitor.threading, 'Timer')
        self.w.incident = monitor.Watch.incident.__get__(self.w)
        frame = self.root / 'camera.jpg'
        frame.write_bytes(b'finished print')
        self.mocked(monitor, 'save_frame', return_value=str(frame))
        self.mocked(bot_ui.panel_art, 'status_card', return_value=b'card')
        self.report(gcode_state='FINISH', mc_percent=100)
        return self.w.job['print_id']

    def test_finish_queues_one_new_card_and_updates_pin_with_the_exact_frame(self):
        filament.add('PLA Basic', '5E43B7', 288.3, 'Purple')
        self.w.job['grams'] = 15.8
        pid = self.complete_with_camera()
        self.w.flush_incident()
        self.report(gcode_state='FINISH')
        self.w.flush_incident()
        self.ui.media_api.assert_called_once()
        image, caption, controls, edit = self.ui.media_api.call_args.args
        self.assertEqual((image, edit), (b'card', 10))
        caption = caption.replace('\u202f', ' ')
        self.assertIn('15,8 г', caption)
        self.assertIn('осталось 272,5 г', caption)
        self.assertNotIn('5E43B7', caption)
        self.assertNotIn('PLA BASIC', caption)
        self.assertEqual(controls['inline_keyboard'][0][0]['callback_data'], 'finishpic:' + pid)
        self.notify.assert_not_called()
        self.local_notice.assert_called_once()
        self.finish_queue.enqueue.assert_called_once()
        text, panel, keyboard = self.finish_queue.enqueue.call_args.args
        self.assertEqual(panel, b'card')
        self.assertTrue(text.startswith('✅ Готово\n'))
        self.assertIn('Purple', text)
        self.assertIn('осталось 272,5 г', text.replace('\u202f', ' '))
        self.assertNotIn('<b>', text)
        self.assertEqual(keyboard, controls)
        self.assertEqual(self.ui.card, 10)
        self.assertEqual(len(filament.rows()), 1)
        self.ui.media_api.reset_mock()
        bot_ui.UI.refresh_card(self.ui)
        self.ui.media_api.assert_not_called()
        self.report(gcode_state='RUNNING', subtask_name='next', mc_percent=0)
        self.press('finishpic:' + pid, mid=42)
        self.assertEqual(self.ui.media_api.call_args.args[0], b'finished print')
        self.w.client.publish.assert_not_called()

    def test_finish_does_not_report_another_spool_after_a_change_or_reweigh(self):
        filament.add('PLA', '5E43B7', 150, 'Purple <2>')
        filament.add('PLA', '00AB00', 600, 'Green')
        self.complete_with_camera()
        filament.weigh(1, 300)
        db = filament.load()
        filament.switch(db, 2)
        filament.save(db)
        self.w.flush_incident()
        text = self.ui.media_api.call_args.args[1]
        text = text.replace('\u202f', ' ')
        self.assertIn('Purple &lt;2&gt;', text)
        self.assertIn('осталось 50 г', text)
        self.assertNotIn('Green', text)
        self.assertNotIn('300 г', text)

    def test_split_finish_keeps_both_spools_and_does_not_guess_partial_price(self):
        filament.add('PLA', '5E43B7', 300, 'Purple')
        filament.add('PLA', '000000', 500, 'Black')
        filament.set_price(1, 1200)
        db = filament.load()
        filament.switch(db, 2, 'box', 35)
        filament.save(db)
        self.complete_with_camera()
        self.w.flush_incident()
        caption = self.ui.media_api.call_args.args[1]
        caption = caption.replace('\u202f', ' ')
        for phrase in ('Purple', 'Black', '35 г', '65 г', '265 г', '435 г'):
            self.assertIn(phrase, caption)
        self.assertNotIn('₽', caption)
        self.notify.assert_not_called()

    def test_legacy_finish_uses_only_recorded_grams_after_a_reweigh(self):
        filament.add('PLA', '5E43B7', 250, 'Purple')
        pid = self.complete_with_camera()
        path = self.root / 'history' / (pid + '.json')
        data = json.loads(path.read_text())
        data.pop('usage')
        path.write_text(json.dumps(data))
        filament.weigh(1, 700)
        self.w.flush_incident()
        caption = self.ui.media_api.call_args.args[1]
        self.assertIn('100', caption)
        self.assertNotIn('700', caption)
        self.assertNotIn('осталось', caption)

    def test_finish_still_queues_card_if_editing_the_pin_fails(self):
        filament.add('PLA', '5E43B7', 250, 'Purple')
        pid = self.complete_with_camera()
        self.ui.media_api.return_value = {'ok': False, 'description': 'No response'}
        self.w.flush_incident()
        self.finish_queue.enqueue.assert_called_once()
        message, image, buttons = self.finish_queue.enqueue.call_args.args
        self.assertIn('Purple', message)
        self.assertEqual(image, b'card')
        self.assertIn('finishpic:' + pid, str(buttons))
        self.notify.assert_not_called()
        self.local_notice.assert_called_once()

    def test_finish_push_is_not_replayed_on_reconnect_or_periodic_card_refresh(self):
        self.complete_with_camera()
        self.w.flush_incident()
        self.w.prev_state = None
        self.report(gcode_state='FINISH')
        self.w.flush_incident()
        bot_ui.UI.refresh_card(self.ui)
        self.report(gcode_state='IDLE')
        self.report(gcode_state='FINISH')
        self.w.flush_incident()
        self.finish_queue.enqueue.assert_called_once()
        self.assertEqual(self.finish_queue.enqueue.call_args.args[1], b'card')
        self.notify.assert_not_called()
        self.assertEqual(len(filament.rows()), 1)

    def test_finish_without_pin_still_queues_the_card(self):
        self.complete_with_camera()
        self.ui.card = None
        self.w.flush_incident()
        self.finish_queue.enqueue.assert_called_once()
        self.assertEqual(self.finish_queue.enqueue.call_args.args[1], b'card')
        self.ui.media_api.assert_not_called()
        self.notify.assert_not_called()

    def test_finish_without_ui_still_notifies(self):
        self.complete_with_camera()
        self.w.ui = None
        self.w.flush_incident()
        self.notify.assert_called_once()
        self.assertIn('без списания', self.notify.call_args.args[1])
        self.ui.media_api.assert_not_called()

    def test_finish_without_camera_keeps_card_and_text_fallback(self):
        self.complete_with_camera()
        monitor.grab_frame.side_effect = OSError('offline')
        bot_ui.panel_art.status_card.return_value = None
        self.w.flush_incident()
        self.notify.assert_not_called()
        self.ui.media_api.assert_not_called()
        method, fields = self.ui.api.call_args.args
        self.finish_queue.enqueue.assert_called_once()
        text, image, buttons = self.finish_queue.enqueue.call_args.args
        self.assertIsNone(image)
        self.assertIn('Box', text)
        self.assertIn('без списания', text)
        self.assertNotIn('finishpic:', str(buttons))
        self.assertNotIn("'photo'", str(buttons))
        self.assertEqual(method, 'editMessageText')
        self.assertIn('Готово', fields['text'])
        self.assertIn('без списания', fields['text'])
        self.assertNotIn('finishpic:', str(fields['reply_markup']))

    def test_idle_after_finish_keeps_the_same_result_and_archived_frame(self):
        pid = self.complete_with_camera()
        self.w.flush_incident()
        self.report(gcode_state='IDLE', subtask_name='')
        self.assertEqual(self.ui.status_info()[0], 'FINISH')
        self.assertIn('finishpic:' + pid, str(self.ui.card_kb(None)))
        self.notify.assert_not_called()

    def test_unmodified_final_card_is_a_success_and_not_a_duplicate(self):
        self.complete_with_camera()
        self.ui.media_api.return_value = {'ok': False, 'error_code': 400, 'description': 'message is not modified'}
        self.w.flush_incident()
        self.notify.assert_not_called()
        self.local_notice.assert_called_once()

    def test_stale_finish_cannot_overwrite_next_job(self):
        self.complete_with_camera()
        self.report(gcode_state='RUNNING', subtask_name='next', mc_percent=0)
        self.w.flush_incident()
        self.assertNotEqual(self.w.job['task'], 'box')
        self.ui.media_api.assert_not_called()
        self.notify.assert_not_called()
        self.finish_queue.enqueue.assert_called_once()
        self.assertEqual(self.finish_queue.enqueue.call_args.args[1], b'card')
        self.assertNotIn('finishpic:', str(self.finish_queue.enqueue.call_args.args[2]))
        self.assertEqual(bot_ui.panel_art.status_card.call_args.args[:2], ('FINISH', 'Box'))

    def test_hms_is_not_silenced_when_finish_arrives_at_the_same_time(self):
        self.complete_with_camera()
        self.w.incident(line='Ошибка принтера (12345678)')
        self.w.flush_incident()
        self.notify.assert_called_once()
        self.assertIn('12345678', self.notify.call_args.args[1])
        self.finish_queue.enqueue.assert_not_called()

    def test_short_job_cannot_send_delayed_second_card(self):
        started = self.w.job
        self.complete_with_camera()
        self.ui.send_card = Mock()
        self.w.start_card(started)
        self.ui.send_card.assert_not_called()

    def test_history_records_events_usage_and_exact_finish_photo(self):
        self.w.event('Изменение')
        self.report(gcode_state='FINISH')
        print_id = filament.prints(filament.rows())[0]['print_id']
        frame = self.root / 'camera.jpg'
        frame.write_bytes(b'frame')
        self.mocked(monitor, 'save_frame', return_value=str(frame))
        self.w.inc = {'state': 'FINISH', 'control_id': self.w.control_id, 'lines': [], 'print_id': print_id}
        self.w.flush_incident()
        item = monitor.print_history.details(self.root, print_id)
        self.assertEqual(item['task'], 'box')
        self.assertIn('Изменение', item['events'][0])
        self.assertEqual(Path(item['photo']).read_bytes(), b'frame')
        self.assertEqual(monitor.print_history.details(self.root, '../other'), {})

    def test_important_notification_queues_photo_and_buttons(self):
        outbox = self.mocked(monitor, 'OUTBOX', Mock())
        self.mocked(monitor.subprocess, 'run', side_effect=OSError())
        monitor.important('hello', 'frame', {'inline_keyboard': []})
        outbox.enqueue.assert_called_once_with('hello', 'frame', {'inline_keyboard': []})
