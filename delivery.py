"""At-least-once Telegram alerts, isolated from printer commands and chat replies."""
import json
import os
import re
import shutil
import threading
import time
import uuid
from pathlib import Path
from urllib.error import HTTPError


class Delivery:
    def __init__(self, directory, send, log=lambda *a: None, *, max_age=86400, max_attempts=12):
        self.directory = Path(directory).resolve()
        self.directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.directory.chmod(0o700)
        self.send, self.log = send, log
        self.max_age, self.max_attempts = max_age, max_attempts
        self._wake = threading.Event()
        self._thread = None

    def enqueue(self, text, photo=None, buttons=None):
        ident = uuid.uuid4().hex
        item = {'id': ident, 'created': time.time(), 'attempts': 0, 'text': text, 'buttons': buttons}
        image = self.directory / (ident + '.photo')
        # Rendered cards are JPEG bytes. Camera files keep their capture time.
        if isinstance(photo, bytes):
            try:
                with os.fdopen(os.open(image, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as f:
                    f.write(photo)
                item['rendered'] = True
            except OSError:
                image.unlink(missing_ok=True)
                raise
        elif photo and os.path.isfile(photo):
            try:
                shutil.copy2(photo, image)
                image.chmod(0o600)
                item['photo'] = str(image)
            except OSError:
                image.unlink(missing_ok=True)
                self.log('Кадр недоступен, отправлю текст')
        try:
            self._write(item)
        except OSError:
            image.unlink(missing_ok=True)
            raise
        self._wake.set()
        return ident

    def _write(self, item):
        path = self.directory / (item['id'] + '.json')
        tmp = path.with_suffix('.tmp')
        try:
            with os.fdopen(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), 'w') as f:
                json.dump(item, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
        finally:
            tmp.unlink(missing_ok=True)

    def _items(self):
        found = []
        for path in self.directory.glob('*.json'):
            if not re.fullmatch('[0-9a-f]{32}', path.stem) or path.is_symlink(): continue
            try:
                item = json.loads(path.read_text())
                if (item['id'] != path.stem or not isinstance(item['text'], str)
                        or not isinstance(item['attempts'], int)
                        or not isinstance(item['created'], (float, int))
                        or not isinstance(item.get('next', 0), (float, int))):
                    raise ValueError
                image = path.with_suffix('.photo')
                item['photo'] = str(image) if image.is_file() and not image.is_symlink() else None
                found.append(item)
            except (OSError, KeyError, ValueError, TypeError):
                self.log('Повреждена запись очереди уведомлений')
        return sorted(found, key=lambda item: item['created'])

    def _drop(self, item):
        path = self.directory / (item['id'] + '.json')
        path.unlink(missing_ok=True)
        path.with_suffix('.photo').unlink(missing_ok=True)

    def step(self, now=None):
        now = time.time() if now is None else now
        for item in self._items():
            if now - item['created'] >= self.max_age or item['attempts'] >= self.max_attempts:
                self.log('Истёк срок доставки уведомления')
                self._drop(item)
                return True
            if item.get('next', 0) > now: continue
            try:
                photo = item.get('photo')
                if photo and item.get('rendered'):
                    photo = Path(photo).read_bytes()
                self.send(item['text'], photo, item.get('buttons'))
            except Exception as error:
                item['attempts'] += 1
                delay = min(900, 2 ** min(item['attempts'], 10))
                if isinstance(error, HTTPError):
                    if error.code == 429:
                        try: delay = max(1, int(json.loads(error.read())['parameters']['retry_after']))
                        except (KeyError, ValueError, TypeError, OSError, AttributeError): delay = 60
                    elif 400 <= error.code < 500 and error.code != 408:
                        self.log('Telegram отклонил уведомление', error.code)
                        self._drop(item)
                        error.close()
                        return True
                    error.close()
                if item['attempts'] >= self.max_attempts:
                    self.log('Исчерпаны попытки доставки уведомления')
                    self._drop(item)
                else:
                    item['next'] = now + delay
                    self._write(item)
                    self.log('Повтор доставки через', delay, 'с')
            else:
                self._drop(item)
            return True
        return False

    def start(self):
        if self._thread and self._thread.is_alive(): return
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def _run(self):
        while True:
            self._wake.clear()
            try:
                if self.step(): continue
                due = min((x.get('next', 0) for x in self._items()), default=time.time() + 60)
                delay = min(60, max(0.1, due - time.time()))
            except Exception as error:
                self.log('Очередь уведомлений:', type(error).__name__)
                delay = 10
            self._wake.wait(delay)
