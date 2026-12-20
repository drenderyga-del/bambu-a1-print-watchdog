import io
import json
import os
import tempfile
import unittest
from pathlib import Path
from urllib.error import HTTPError, URLError

from unittest.mock import patch

import monitor
from delivery import Delivery


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def test_enqueue_persists_private_photo_and_restarts(self):
        photo = self.root / 'frame.jpg'
        photo.write_bytes(b'frame')
        queue = self.root / 'queue'
        d = Delivery(queue, lambda *args: None)
        ident = d.enqueue('hello', str(photo), {'inline_keyboard': []})
        entry = json.loads((queue / (ident + '.json')).read_text())
        self.assertEqual(Path(entry['photo']).read_bytes(), b'frame')
        self.assertEqual((queue / (ident + '.json')).stat().st_mode & 0o777, 0o600)
        sent = []
        self.assertTrue(Delivery(queue, lambda *args: sent.append(args)).step())
        self.assertEqual(sent, [('hello', entry['photo'], {'inline_keyboard': []})])
        self.assertFalse((queue / (ident + '.json')).exists())

    def test_rendered_card_survives_offline_retry_and_restart(self):
        queue = self.root / 'queue'
        def offline(*args):
            raise URLError('offline')
        d = Delivery(queue, offline)
        kb = {'inline_keyboard': [[{'text': 'Катушки', 'callback_data': 'spools+'}]]}
        ident = d.enqueue('✅ Готово', b'jpeg', kb)
        image = queue / (ident + '.photo')
        self.assertEqual(image.stat().st_mode & 0o777, 0o600)
        d.step(now=100)
        sent = []
        restarted = Delivery(queue, lambda *args: sent.append(args))
        self.assertTrue(restarted.step(now=500))
        self.assertEqual(sent, [('✅ Готово', b'jpeg', kb)])
        self.assertFalse(image.exists())
        self.assertFalse(restarted.step(now=501))

    def test_delayed_card_is_one_photo_message_without_stale_camera_warning(self):
        config = self.root / 'telegram.json'
        config.write_text(json.dumps({'token': 'test', 'chat_id': 42}))
        queue = self.root / 'queue'
        d = Delivery(queue, lambda *args: monitor.telegram(*args, strict=True))
        kb = {'inline_keyboard': [[{'text': 'Катушки', 'callback_data': 'spools+'}]]}
        ident = d.enqueue('✅ Готово\n🟣 Purple', b'\xff\xd8\x00card', kb)
        os.utime(queue / (ident + '.photo'), (1, 1))
        with patch.object(monitor, 'TG_FILE', str(config)), patch(
                'urllib.request.urlopen', return_value=io.BytesIO(b'{"ok":true}')) as send:
            self.assertTrue(d.step())
            self.assertFalse(d.step())
        send.assert_called_once()
        req = send.call_args.args[0]
        self.assertTrue(req.full_url.endswith('/sendPhoto'))
        self.assertIn(b'\xff\xd8\x00card', req.data)
        self.assertIn('✅ Готово\n🟣 Purple'.encode(), req.data)
        self.assertIn(b'spools+', req.data)
        self.assertNotIn('кадр от'.encode(), req.data)

    def test_old_camera_photo_still_has_capture_warning(self):
        config = self.root / 'telegram.json'
        config.write_text(json.dumps({'token': 'test', 'chat_id': 42}))
        image = self.root / 'old.jpg'
        image.write_bytes(b'frame')
        os.utime(image, (1, 1))
        with patch.object(monitor, 'TG_FILE', str(config)), patch(
                'urllib.request.urlopen', return_value=io.BytesIO(b'{"ok":true}')) as send:
            monitor.telegram('warning', image, strict=True)
        self.assertIn('кадр от'.encode(), send.call_args.args[0].data)

    def test_retries_network_and_uses_429_retry_after(self):
        calls = []
        def send(*args):
            calls.append(1)
            if len(calls) == 1:
                raise URLError('secret detail')
            if len(calls) == 2:
                raise HTTPError('url', 429, 'limited', {}, None)
        d = Delivery(self.root / 'q', send)
        ident = d.enqueue('x')
        d.step(now=100)
        path = self.root / 'q' / (ident + '.json')
        item = json.loads(path.read_text())
        self.assertEqual(item['next'], 102)
        error = HTTPError('url', 429, 'limited', {}, None)
        error.read = lambda: b'{"parameters":{"retry_after":17}}'
        d.send = lambda *a: (_ for _ in ()).throw(error)
        d.step(now=item['next'])
        item = json.loads(path.read_text())
        self.assertEqual(item['next'], 119)

    def test_waiting_item_does_not_block_another(self):
        calls = []
        def send(text, *args):
            calls.append(text)
            if text == 'first':
                raise URLError('offline')
        d = Delivery(self.root / 'q', send)
        d.enqueue('first')
        d.enqueue('second')
        d.step(now=100)
        self.assertTrue(d.step(now=100))
        self.assertEqual(calls, ['first', 'second'])

    def test_permanent_error_expiry_and_safe_photo_removal(self):
        queue = self.root / 'q'
        d = Delivery(queue, lambda *a: (_ for _ in ()).throw(HTTPError('u', 400, 'bad', {}, None)))
        ident = d.enqueue('x')
        item_path = queue / (ident + '.json')
        item = json.loads(item_path.read_text())
        outside = self.root / 'important'; outside.write_text('keep')
        item['photo'] = str(outside)
        item_path.write_text(json.dumps(item))
        d.step()
        self.assertFalse(item_path.exists())
        self.assertTrue(outside.exists())
        expiring = Delivery(self.root / 'q2', lambda *a: None, max_age=1)
        stale = expiring.enqueue('old')
        expiring.step(now=10**10)
        self.assertFalse((self.root / 'q2' / (stale + '.json')).exists())


if __name__ == '__main__':
    unittest.main()
