import hashlib, html, json, os, re, secrets, threading, time, urllib.error, urllib.request
from collections import Counter
from datetime import datetime
from pathlib import Path

import filament, panel_art, print_history

HERE = os.path.dirname(os.path.abspath(__file__))
TG_FILE = os.path.join(HERE, 'telegram.json')
CARD_FILE = os.path.join(HERE, '.card.json')

MENU = {'📊 Статус': '/status', '📷 Фото': '/photo', '🧵 Катушки': '/spools', '📈 Расход': '/stats', '🗂 История': '/history', '＋ Катушка': '/add'}
# Older keyboards keep sending their labels until explicitly dismissed.
HIDE_KEYBOARD = {'remove_keyboard': True}

TYPES = ['PLA Basic', 'PLA Matte', 'PLA Silk', 'PETG']
COLORS = {'чёрный': '000000', 'белый': 'FFFFFF', 'серый': '8E9089', 'красный': 'C12E1F', 'оранжевый': 'FF6A13',
          'жёлтый': 'F4EE2A', 'зелёный': '00AE42', 'голубой': '6FCAEF', 'синий': '0A2989', 'фиолетовый': '5E43B7',
          'розовый': 'F55A74', 'коричневый': '9D432C', 'бежевый': 'F7E6DE'}
ALIASES = {'черный': 'чёрный', 'желтый': 'жёлтый', 'зеленый': 'зелёный', 'сиреневый': 'фиолетовый',
           'бирюзовый': 'голубой', 'золотой': 'жёлтый', 'серебряный': 'серый', 'black': 'чёрный', 'white': 'белый',
           'grey': 'серый', 'gray': 'серый', 'red': 'красный', 'orange': 'оранжевый', 'yellow': 'жёлтый',
           'green': 'зелёный', 'blue': 'синий', 'purple': 'фиолетовый', 'pink': 'розовый', 'brown': 'коричневый'}
GRAMS = [1000, 750, 500, 250]


def esc(s):
    return html.escape(str(s), quote=False)


def dot(hexc):
    try:
        r, g, b = (int(hexc[i:i + 2], 16) for i in (0, 2, 4))
    except (ValueError, TypeError):
        return '⚪'
    pal = {'⚫': (0, 0, 0), '⚪': (255, 255, 255), '🔴': (220, 40, 40), '🟠': (255, 140, 0), '🟡': (250, 220, 40),
           '🟢': (40, 170, 70), '🔵': (40, 110, 220), '🟣': (140, 70, 200), '🟤': (130, 80, 40)}
    gray = max(r, g, b) - min(r, g, b) < 30
    if gray: return '⚫' if r + g + b < 200 else ('⚪' if r + g + b > 560 else '🔘')
    if g > r * 1.12 and g > b * 1.15: return '🟢'
    return min(pal, key=lambda k: sum((a - c) ** 2 for a, c in zip(pal[k], (r, g, b))))


def color_from_text(t):
    t = t.strip().lower().lstrip('#')
    if re.fullmatch(r'[0-9a-f]{6}', t): return t.upper()
    t = ALIASES.get(t, t)
    return COLORS.get(t)


def btn(text, data, style=None):
    b = {'text': text, 'callback_data': data}
    if style: b['style'] = style
    return b


def pause_keyboard(control_id):
    return {'inline_keyboard': [[btn('▶️ Продолжить', f'resume:{control_id}', 'success'),
                                 btn('⏹ Стоп', f'stop?:{control_id}', 'danger')]]}


def number(value, allow_zero=False):
    match = re.fullmatch(r'\s*(\d{1,7}(?:[.,]\d{1,3})?)\s*г?\s*', str(value))
    if not match: raise ValueError('Напишите число, например 430.')
    value = float(match[1].replace(',', '.'))
    if not value and not allow_zero: raise ValueError('Нужно число больше нуля.')
    return value


def short(text, n):
    return text[:n-1] + '…' if len(text) > n else text


def spool_label(sp):
    if sp.get('name'): return short(sp['name'], 21)
    color = next((name for name, code in COLORS.items() if code == sp['color']), '#' + sp['color'])
    return short(f"{sp['type']} · {color}", 21)


def history_key(row):
    if row.get('print_id'): return row['print_id']
    return hashlib.blake2s((row['ts'] + row['task']).encode(), digest_size=9).hexdigest()


def duration(minutes):
    minutes = int(minutes or 0)
    return f'{minutes//60} ч {minutes%60:02d} мин' if minutes >= 60 else f'{minutes} мин'


def friendly_name(task):
    """Separate the project and named plate, leaving the actual job ID alone."""
    title, _, plate = (task or '').partition('_print_')
    title = re.sub(r'_print$', '', title).replace('_', ' ').strip() or 'Bambu A1'
    title = re.sub(r'\bx(\d+)\b', r'×\1', title, flags=re.I)
    if re.fullmatch(r'plate_1', plate): plate = ''
    plate = re.sub(r'^plate_(\d+)$', r'Стол \1', plate).replace('_', ' ').strip()
    return title[:1].upper() + title[1:], plate[:1].upper() + plate[1:]


def grams(value):
    return f'{value:.1f}'.removesuffix('.0').replace('.', ',') + '\u202fг'


def finish_lines(result):
    usage = result.get('usage') or {}
    lines = []
    parts = usage.get('spools') or []
    for sp in parts[:5]:
        name = short(sp.get('name') or 'Без катушки', 35)
        color = dot(sp['color']) + ' ' if sp.get('color') else ''
        used = sp.get('used_g')
        line = f'{color}<b>{esc(name)}</b> · ' + (grams(used) if used is not None else 'расход неизвестен')
        if sp.get('id') is None:
            line += ' · без списания'
        elif sp.get('archived'):
            line += ' · в архиве'
        elif sp.get('remaining_g') is not None:
            left = sp['remaining_g']
            if left <= 0: line += f"\nПроверьте вес или подтвердите /empty {sp['id']}"
            else: line += ' · осталось ' + grams(left)
        lines.append(line)
    if len(parts) > 5: lines.append(f'Ещё катушек — {len(parts) - 5}')
    if usage.get('cost_rub') is not None:
        lines.append(f"Стоимость пластика · {usage['cost_rub']:.2f} ₽".replace('.', ','))
    return '\n'.join(lines) or 'Нет данных о расходе.'


def finish_info(task, result):
    name, plate = friendly_name(result.get('task') or task)
    elapsed = duration(result['minutes']) if 'minutes' in result else 'Готово'
    end = 'Завершено в ' + result['end'][11:16] if result.get('end') else ''
    return 'FINISH', name, 100, elapsed, end, plate


def finish_keyboard(result):
    row = [btn('Катушки', 'spools+')]
    if result.get('photo'):
        row.insert(0, btn('Фото результата', 'finishpic:' + result['print_id']))
    return {'inline_keyboard': [row]}


def finish_summary(result):
    return html.unescape(re.sub(r'</?b>', '', finish_lines(result)))


def finish_text(task, result):
    name, plate = friendly_name(task)
    title = ' · '.join(filter(None, (name, plate)))
    if 'minutes' in result: title += ' · ' + duration(result['minutes'])
    return title + '\n' + finish_summary(result)


def pages(action, page, count, size):
    buttons = []
    if page > 0: buttons.append(btn('← Назад', f'{action}:{page-1}'))
    if (page+1)*size < count: buttons.append(btn('Дальше →', f'{action}:{page+1}'))
    return [buttons] if buttons else []


def color_rows(action):
    colors = [btn(f'{dot(c)} {n}', f'{action}:{c}') for n, c in COLORS.items()]
    return [colors[i:i+2] for i in range(0, len(colors), 2)]


class UI:
    def __init__(self, watch, log, telegram):
        self.w = watch; self.log = log; self.telegram = telegram
        with open(TG_FILE) as f: self.tg = json.load(f)
        self.chat = self.tg['chat_id']
        self.wiz = None
        self.form_lock = threading.RLock()
        self.card_widget = False
        self.photos = set()
        self.card = self._load_card()
        self.card_text = None; self.card_lock = threading.Lock()

    def api(self, method, data, timeout=20):
        req = urllib.request.Request(f'https://api.telegram.org/bot{self.tg["token"]}/{method}',
                                     json.dumps(data).encode(), {'Content-Type': 'application/json'})
        try:
            return json.loads(urllib.request.urlopen(req, timeout=timeout).read())
        except urllib.error.HTTPError as e:
            try:
                r = json.loads(e.read())
            except ValueError:
                r = {'ok': False, 'description': str(e)}
            if 'not modified' not in r.get('description', ''):
                self.log('Telegram', method, ':', r.get('description'))
            return r
        except Exception as e:
            self.log('Telegram', method, ':', e); return {'ok': False, 'description': str(e)}

    def media_api(self, image, caption, keyboard, edit):
        boundary = secrets.token_hex(16)
        fields = {'chat_id': str(self.chat), 'reply_markup': json.dumps(keyboard)}
        method = 'editMessageMedia' if edit else 'sendPhoto'
        if edit:
            fields.update(message_id=str(edit), media=json.dumps({'type': 'photo', 'media': 'attach://photo',
                                                                'caption': caption, 'parse_mode': 'HTML'}))
        else:
            fields.update(caption=caption, parse_mode='HTML')
        parts = [f'--{boundary}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n{v}\r\n'.encode()
                 for k, v in fields.items()]
        parts += [f'--{boundary}\r\nContent-Disposition: form-data; name="photo"; filename="panel.jpg"\r\n'
                  f'Content-Type: image/jpeg\r\n\r\n'.encode(), image, f'\r\n--{boundary}--\r\n'.encode()]
        req = urllib.request.Request(f'https://api.telegram.org/bot{self.tg["token"]}/{method}', b''.join(parts),
                                     {'Content-Type': 'multipart/form-data; boundary=' + boundary})
        try:
            with urllib.request.urlopen(req, timeout=20) as response: return json.load(response)
        except urllib.error.HTTPError as e:
            with e:
                try: return json.loads(e.read())
                except ValueError: return {'ok': False, 'error_code': e.code}
        except (OSError, ValueError) as e:
            self.log('Telegram', method, type(e).__name__)
            return {'ok': False, 'description': 'Нет ответа Telegram'}

    def rich(self, html_body, kb=None, plain=None, edit=None, picture=None, caption=None):
        kb = kb or {'inline_keyboard': []}
        if picture:
            try: image = picture()
            except (ValueError, OSError, TypeError, AttributeError) as e:
                self.log('Иллюстрация недоступна', type(e).__name__)
                image = None
            if image:
                r = self.media_api(image, html_body if caption is None else caption, kb, edit)
                if r.get('ok'):
                    self.photos.add(edit or r['result']['message_id'])
                    return r
                if r.get('error_code') != 400 or 'not modified' in r.get('description', ''): return r
        media = edit in self.photos
        data = {'chat_id': self.chat, 'reply_markup': kb, 'parse_mode': 'HTML'}
        key = 'caption' if media else 'text'
        data[key] = html_body
        if edit: data['message_id'] = edit
        method = ('editMessageCaption' if media else 'editMessageText') if edit else 'sendMessage'
        r = self.api(method, data)
        if not r.get('ok') and r.get('error_code') == 400 and 'parse' in r.get('description', '').lower():
            data.pop('parse_mode')
            data[key] = (plain or html.unescape(re.sub('<[^>]+>', '', html_body)))[:1000 if media else 4000]
            return self.api(method, data)
        return r

    def text(self, t, kb=None):
        d = {'chat_id': self.chat, 'text': t}
        if kb is not None: d['reply_markup'] = kb
        return self.api('sendMessage', d)

    def toast(self, cq, t=None, alert=False):
        d = {'callback_query_id': cq['id']}
        if t: d['text'] = t; d['show_alert'] = alert
        self.api('answerCallbackQuery', d)

    @staticmethod
    def fit(obj, shrink):
        for n in (60, 40, 24, 14, 8):
            t = json.dumps(shrink(obj, n), ensure_ascii=False, separators=(',', ':'))
            if len(t.encode()) <= 1024: return t
        return t[:300]

    def card_data(self):
        control_id = self.w.control_id
        st = self.w.state; gs = st.get('gcode_state') or '?'
        pct = st.get('mc_percent') or 0; rem = st.get('mc_remaining_time') or 0
        d = {'s': gs, 'n': st.get('subtask_name') or '', 'p': pct, 'u': (st.get('updated') or '')[11:16],
             'control': control_id}
        if gs in ('RUNNING', 'PAUSE', 'PREPARE'):
            d['e'] = datetime.fromtimestamp(time.time() + rem * 60).strftime('%H:%M')
            d['r'] = f'{rem // 60} ч {rem % 60} мин'
            d['l'] = f'{st.get("layer_num")} / {st.get("total_layer_num")}'
            d['t'] = f'{st.get("nozzle_temper", 0):.0f}° / {st.get("bed_temper", 0):.0f}°'
            g = self.w.job and self.w.job.get('grams')
            if g: d['g'] = f'~{g * pct / 100:.0f} из {g:.0f} г'
        last = self.w.last_verdict()
        if gs == 'RUNNING' and self.w.ai_issue:
            d['c'] = ['suspect', d['u'], self.w.ai_issue]
        elif last:
            d['c'] = [last[1], last[0][11:16], last[2]]
        sp = filament.active(filament.load(), st.get('vt_tray'))
        if sp: d['sp'] = [sp['name'] or sp['type'], sp['color'], round(max(self.left(sp), 0))]
        def shrink(d, n):
            d = dict(d)
            if 'c' in d: d['c'] = d['c'][:2] + [d['c'][2][:n * 3]]
            if 'sp' in d: d['sp'] = [d['sp'][0][:n]] + d['sp'][1:]
            d['n'] = d['n'][:n * 2]; return d
        return self.fit(d, shrink)

    def on_widget_query(self, q):
        data = q.get('data') or ''; mid = q.get('message_id'); qid = q['id']
        ans = lambda t: self.api('answerWidgetQuery', {'widget_query_id': qid, 'data': t[:300]})
        if str(q.get('chat', {}).get('id')) != str(self.chat): return ans('чужой чат')
        self.log('виджет:', data)
        if data == 'photo':
            ans('фото придёт в чат')
            return self.w.handle_text('/photo')
        command, _, control_id = data.partition(':')
        if command in ('pause', 'resume', 'stop'):
            if not self.card_widget or not mid or mid != self.card: return ans('Откройте /status.')
            return self.run_control(command, control_id, ans)
        return ans('Откройте /spools.')

    def ai_status(self, gs):
        if self.w.reviewing: return "🔎 Идёт независимая перепроверка"
        if gs == 'RUNNING' and self.w.ai_issue: return '⚠️ ' + self.w.ai_issue
        last = self.w.last_verdict()
        if not last: return '⏳ эту печать ещё не проверял'
        icon = {'ok': '✅', 'suspect': '⚠️', 'fail': '❌'}.get(last[1], '❔')
        age = (datetime.now() - datetime.fromisoformat(last[0])).total_seconds()
        if gs == 'RUNNING' and age > 600:
            return f'⚠️ кадры не проверяются с {last[0][11:16]}, автопаузы нет'
        return f'{icon} {last[0][11:16]} {last[2]}'

    def printing(self):
        st = self.w.state
        if st.get('gcode_state') in ('RUNNING', 'PAUSE', 'PREPARE') and st.get('subtask_name'):
            return st['subtask_name'], st.get('mc_percent') or 0
        return None, None

    def left(self, sp):
        task, pct = self.printing(); g = self.w.job and self.w.job.get('grams')
        if not task or not g or (self.w.job or {}).get('done'): return max(0, sp['remaining_g'])
        return filament.live_left(sp, task, g, pct)

    def setup(self):
        if not self.card or self.card_widget: threading.Thread(target=self.send_card, daemon=True).start()
        self.api('setMyCommands', {'commands': [
            {'command': 'status', 'description': 'карточка печати'},
            {'command': 'photo', 'description': 'фото стола сейчас'},
            {'command': 'spools', 'description': 'взвесить или сменить катушку'},
            {'command': 'stock', 'description': 'все катушки и настройки'},
            {'command': 'add', 'description': 'добавить катушку'},
            {'command': 'stats', 'description': 'расход и стоимость'},
            {'command': 'history', 'description': 'прошлые печати и фото'},
            {'command': 'price', 'description': 'цена катушки'},
            {'command': 'help', 'description': 'что умею'}]})

    def _load_card(self):
        try:
            with open(CARD_FILE) as f: c = json.load(f)
            if c.get('media'): self.photos.add(c['id'])
            self.card_widget = c.get('widget', False); return c.get('id')
        except (OSError, ValueError):
            return None

    def finished(self):
        job = self.w.job or {}
        if self.w.state.get('gcode_state') not in ('FINISH', 'IDLE') or not job.get('done'): return {}
        if self.w.state.get('subtask_name') not in ('', None, job.get('task')): return {}
        result = print_history.details(HERE, job.get('print_id'))
        if result.get('state') != 'FINISH': return {}
        if 'usage' not in result:
            # Older jobs have ledger rows but no historical remaining balance.
            try: result['usage'] = filament.finished_usage(job.get('print_id'), at_finish=False)
            except (OSError, ValueError, KeyError): pass
        return result

    def status_info(self, result=None):
        st = dict(self.w.state)
        gs = st.get('gcode_state')
        result = self.finished() if result is None else result
        if gs == 'FINISH' or result:
            return finish_info(st.get('subtask_name'), result)
        active = gs in ('RUNNING', 'PREPARE', 'PAUSE')
        rem = st.get('mc_remaining_time')
        remain = duration(rem) if rem is not None and rem > 0 else 'Расчёт времени'
        if gs == 'PAUSE': end = 'Печать приостановлена'
        elif active and rem: end = 'До ' + datetime.fromtimestamp(time.time() + rem * 60).strftime('%H:%M')
        elif active: end = 'Уточняю время'
        else: end = 'Обновлено в ' + ((st.get('updated') or '')[11:16] or '—')
        layer = f"Слой {st.get('layer_num') or 0} из {st.get('total_layer_num') or '—'}" if active else ''
        pct = int(st.get('mc_percent') or 0) if active or gs == 'FAILED' else 0
        name = st.get('subtask_name') if active or gs == 'FAILED' else 'Сторож печати'
        return gs, name, pct, remain, end, layer

    def card_html(self, result=None):
        st = self.w.state
        result = self.finished() if result is None else result
        if st.get('gcode_state') == 'FINISH' or result:
            _, name, _, elapsed, end, plate = self.status_info(result)
            title = ' · '.join(filter(None, (name, plate)))
            timing = '  ·  '.join(filter(None, (elapsed if elapsed != 'Готово' else '', end)))
            return '\n'.join(filter(None, (f'<b>Готово · {esc(title)}</b>', timing, finish_lines(result))))
        gs, name, pct, remain, end, layer = self.status_info()
        active = gs in ('RUNNING', 'PREPARE', 'PAUSE')
        title = {'RUNNING': 'Печать', 'PAUSE': 'Пауза', 'PREPARE': 'Подготовка', 'FINISH': 'Готово',
                 'FAILED': 'Остановлено', 'IDLE': 'Принтер свободен'}.get(gs, 'Жду данные принтера')
        rows = [f'<b>{title} · {esc((name or "A1")[:100])}</b>']
        if active:
            rows.append(f'{pct}%  ·  {remain}  ·  {layer}')
            rows.append(f"Сопло {st.get('nozzle_temper', 0):.0f}°   ·   Стол {st.get('bed_temper', 0):.0f}°")
        sp = filament.active(filament.load(), st.get('vt_tray'))
        if sp:
            rows.append(f'\n{dot(sp["color"])} <b>{esc(sp["name"] or sp["type"])}</b> · ~{self.left(sp):.0f} г')
            supply = self.w.supply()
            if supply:
                missing = supply['deficit_g']
                if missing: rows.append(f'⚠️ Не хватит ~{missing:.0f} г. Подготовьте замену.')
                else: rows.append(f'До конца нужно ~{supply["need_g"]:.0f} г')
        else: rows.append('\nКатушка не выбрана')
        if active: rows.append('\n' + esc(self.ai_status(gs)[:280]))
        return '\n'.join(rows)

    def card_kb(self, control_id, result=None):
        gs = self.w.state.get('gcode_state')
        result = self.finished() if result is None else result
        if result.get('photo'): return finish_keyboard(result)
        row = [btn('Фото', 'photo')]
        if control_id and gs == 'RUNNING':
            row.append(btn('Пауза', f'pause?:{control_id}'))
        else:
            row.append(btn('Катушки', 'spools+'))
        rows = [row]
        if control_id and gs == 'PAUSE': rows += pause_keyboard(control_id)['inline_keyboard']
        return {'inline_keyboard': rows}

    def render_card(self, edit=None, *, finished_id=None):
        with self.w.lock:
            token = self.w.control_id
            result = self.finished()
            if finished_id and result.get('print_id') != finished_id:
                return {'ok': False, 'description': 'different job'}
            info = self.status_info(result)
            body = self.card_html(result)
            kb = self.card_kb(token, result)
        key = (body, token, info, kb)
        if edit and self.card_text == key: return None
        caption = body.split('\n', 2)[-1] if info[0] in ('RUNNING', 'PAUSE', 'PREPARE') else body
        if info[0] == 'FINISH':
            caption = finish_lines(result)
            plain = html.unescape(re.sub(r'</?b>', '', body))
        else:
            plain = self.w.status_text()
        result = self.rich(body, kb, plain=plain, edit=edit,
                           picture=lambda: panel_art.status_card(*info), caption=caption)
        if result.get('ok') or 'not modified' in result.get('description', ''):
            self.card_text = key
        return result

    def send_card(self):
        with self.card_lock:
            r = self.render_card()
            if not r.get('ok'): return
            mid = r['result']['message_id']
            old = self.card
            if old and not self.card_widget:
                self.api('editMessageReplyMarkup', {'chat_id': self.chat, 'message_id': old,
                                                     'reply_markup': {'inline_keyboard': []}})
            self.card = mid
            self.card_widget = False
            with open(CARD_FILE, 'w') as f: json.dump({'id': mid, 'media': mid in self.photos}, f)
            self.api('pinChatMessage', {'chat_id': self.chat, 'message_id': mid, 'disable_notification': True})
            if old: self.api('unpinChatMessage', {'chat_id': self.chat, 'message_id': old})

    def finish_notification(self, task, result):
        try: image = panel_art.status_card(*finish_info(task, result))
        except (ValueError, OSError, TypeError, AttributeError) as e:
            self.log('Не удалось нарисовать итоговую карточку:', type(e).__name__)
            image = None
        caption = finish_summary(result) if image else finish_text(task, result)
        return '✅ Готово\n' + caption, image, finish_keyboard(result)

    def finish_card(self, print_id):
        # The standalone receipt is already queued. Only edit this job's live pin.
        with self.card_lock:
            if not self.card or not print_id: return
            response = self.render_card(edit=self.card, finished_id=print_id)
            if response and not response.get('ok') and any(
                    x in response.get('description', '') for x in ('not found', "can't be edited")):
                self.card = None

    def refresh_card(self):
        if not self.card: return
        with self.card_lock:
            r = self.render_card(edit=self.card)
            if r and not r.get('ok') and any(x in r.get('description', '') for x in ('not found', "can't be edited")):
                self.card = None
        if not self.card: self.send_card()

    def show_spools(self, edit=None):
        self.wiz = None
        db = filament.load()
        active = filament.active(db, self.w.state.get('vt_tray'))
        if not active:
            # Don't leave a deleted spool's photo above a new list.
            if edit in self.photos:
                self.api('editMessageReplyMarkup', {'chat_id': self.chat, 'message_id': edit,
                                                    'reply_markup': {'inline_keyboard': []}})
                edit = None
            return self.show_stock(edit, choose=True)
        left = self.left(active)
        spare = [sp for sp in db['spools'] if sp != active]
        weight = sum(max(0, self.left(sp)) for sp in spare)
        amount = f'{weight / 1000:.2f} кг'.replace('.', ',') if weight >= 1000 else f'{weight:.0f} г'
        summary = f'В запасе <b>{len(spare)} шт.</b> · {amount}' if spare else 'Других катушек пока нет.'
        body = (f'<b>{esc(active["name"] or active["type"])}</b> · {left:.0f} г\n'
                f'{esc(active["type"])} · на принтере\n\n{summary}')
        row = [btn('Взвесить', f'weigh:{active["id"]}'), btn('Сменить', 'pick:0')]
        return self.rich(body, {'inline_keyboard': [row]}, edit=edit, caption=summary,
                         picture=lambda: panel_art.spool_card(active, left, True))

    def show_stock(self, edit=None, page=0, choose=False):
        self.wiz = None
        db = filament.load()
        active = filament.active(db, self.w.state.get('vt_tray'))
        items = [s for s in db['spools'] if s != active]
        if active and not choose: items.insert(0, active)
        page = min(max(0, page), max(0, (len(items)-1)//5))
        title = 'Какую катушку установили?' if choose else 'Все катушки'
        if not items: title = 'Добавьте новую катушку' if active else 'Добавьте первую катушку'
        rows = []
        names = Counter(spool_label(sp) for sp in db['spools'])
        for sp in items[page*5:page*5+5]:
            prefix = '✓ ' if sp == active else ''
            name = spool_label(sp)
            if names[name] > 1: prefix += f"№{sp['id']} "
            label = f'{prefix}{name} · {self.left(sp):.0f} г'
            rows.append([btn(label, f'{"use" if choose else "sp"}:{sp["id"]}')])
        rows += pages('pick' if choose else 'list', page, len(items), 5)
        actions = [btn('＋ Новая', 'add')]
        if active: actions.insert(0, btn('← К катушке', 'spools'))
        rows.append(actions)
        return self.rich(f'<b>{title}</b>', {'inline_keyboard': rows}, edit=edit)

    def spool_view(self, sid, edit=None):
        self.wiz = None
        db = filament.load()
        sp = filament.get(db, sid)
        if not sp: return self.show_spools(edit)
        on = filament.active(db, self.w.state.get('vt_tray')) == sp
        left = self.left(sp)
        lines = [f'<b>{esc(sp["name"] or sp["type"])}</b> · {left:.0f} г',
                 f'{esc(sp["type"])}  ·  #{esc(sp["color"])}  ·  {"на принтере" if on else "в запасе"}']
        if sp.get('price_rub') is not None and sp.get('net_g'):
            lines.append(f'{sp["price_rub"]/sp["net_g"]:.2f} ₽/г  ·  в остатке ~{left*sp["price_rub"]/sp["net_g"]:.0f} ₽')
        else: lines.append('Укажите цену для расчёта расходов.')
        rows = [[btn('Взвесить', f'weigh:{sid}'), btn('Цена', f'price:{sid}')],
                [btn('Название', f'rename:{sid}'), btn('Цвет', f'recolor:{sid}')],
                [btn('＋ Такая же', f'clone:{sid}'), btn('Удалить', f'del?:{sid}')],
                [btn('← Все катушки', 'list:0')]]
        if not on: rows.insert(0, [btn('Поставить на принтер', f'use:{sid}')])
        self.rich('\n'.join(lines), {'inline_keyboard': rows}, edit=edit,
                  picture=lambda: panel_art.spool_card(sp, left, on), caption=lines[-1])

    def change(self, action, sid, mid):
        db = filament.load()
        sp = filament.get(db, sid)
        if not sp: return self.show_spools(mid)
        self.wiz = {'step': action, 'id': sp['id'], 'mid': mid}
        hints = {'weigh': 'Напишите вес пластика без пустой катушки в граммах, например <b>430</b>.',
                 'price': 'Напишите цену в ₽ за 1 кг, например <b>1490</b>. Для другой массы укажите цену и вес в граммах, например <b>990 / 750</b>.',
                 'rename': 'Напишите новое название катушки.',
                 'recolor': 'Напишите цвет или HEX, например <b>83BD45</b>.'}
        rows = color_rows('editcolor') if action == 'recolor' else []
        on = filament.active(db, self.w.state.get('vt_tray')) == sp
        rows.append([btn('Отмена', 'spools' if action == 'weigh' and on else f'sp:{sid}')])
        self.rich(f'<b>{esc(sp["name"] or sp["type"])}</b>\n\n{hints[action]}', {'inline_keyboard': rows}, edit=mid)

    def changed(self):
        self.w.check_supply()
        self.card_text = None
        self.refresh_card()

    def apply_change(self, value):
        z = self.wiz
        action, sid, mid = z['step'], z['id'], z['mid']
        with self.w.lock:
            db = filament.load()
            sp = filament.get(db, sid)
            if not sp: raise ValueError('Катушка больше не найдена. Откройте /spools.')
            if action == 'weigh':
                task, pct = self.printing()
                filament.weigh(sid, number(value, allow_zero=True), task, pct, (self.w.job or {}).get('grams'))
            elif action == 'price':
                m = re.fullmatch(r'\s*(\d+(?:[.,]\d+)?)\s*₽?(?:\s*(?:/|за|\s)\s*(\d+(?:[.,]\d+)?)\s*г?)?\s*', value)
                if not m: raise ValueError('Укажите цену за 1 кг или цену и массу, например 990 / 750.')
                filament.set_price(sid, number(m[1], True), number(m[2] or '1000'))
            elif action == 'rename':
                if not value.strip(): raise ValueError('Напишите название.')
                sp['name'] = value.strip()[:60]
                filament.save(db)
            elif action == 'recolor':
                color = color_from_text(value)
                if not color: raise ValueError('Нужен цвет или код из шести символов, например 83BD45.')
                sp['color'] = color
                sp.pop('slicer_color', None)
                filament.save(db)
        if action == 'weigh' and (filament.active(db, self.w.state.get('vt_tray')) == sp or not filament.get(filament.load(), sid)):
            self.show_spools(mid)
        else:
            self.spool_view(sid, mid)
        self.changed()

    def wiz_step(self, edit=None):
        z = self.wiz; s = z['step']
        got = ''.join(f'{k} · <b>{esc(v)}</b>\n' for k, v in
                      (('Тип', z.get('type')), ('Цвет', z.get('color') and f'{dot(z["color"])} #{z["color"]}'),
                       ('Осталось', z.get('grams') and f'{z["grams"]:.0f} г')) if v)
        cancel = [btn('Отмена', 'wz:cancel')]
        if s == 'type':
            q = 'Какой пластик? Кнопкой или напиши словом.'
            kb = [[btn(t, f'wz:t:{t}') for t in TYPES[:2]], [btn(t, f'wz:t:{t}') for t in TYPES[2:]], cancel]
        elif s == 'color':
            q = 'Какой цвет? Кнопкой, словом («голубой») или HEX (6FCAEF).'
            kb = color_rows('wz:c') + [cancel]
        elif s == 'grams':
            q = 'Сколько граммов на катушке? Кнопкой или числом (взвесь без пустой катушки, если она начатая).'
            kb = [[btn(f'{g} г', f'wz:g:{g}') for g in GRAMS], cancel]
        elif s == 'name':
            q = 'Как назвать? Напиши (например «Blueberry») или пропусти.'
            kb = [[btn('Пропустить', 'wz:n:')], cancel]
        else:
            q = f'Название: <b>{esc(z.get("name") or "—")}</b>. Добавить?'
            kb = [[btn('Добавить', 'wz:ok')], cancel]
        body = f'<b>Новая катушка</b>\n{got}\n{q}'
        edit = edit or z.get('mid')
        r = self.rich(body, {'inline_keyboard': kb}, edit=edit)
        if not edit and r.get('ok'): z['mid'] = r['result']['message_id']

    def wiz_next(self):
        for s in ('type', 'color', 'grams', 'name'):
            if s == 'name' and 'name' not in self.wiz or s != 'name' and not self.wiz.get(s):
                self.wiz['step'] = s; return
        self.wiz['step'] = 'confirm'

    def wiz_text(self, t):
        z = self.wiz; s = z['step']
        if s == 'type':
            z['type'] = t.strip()[:20]
        elif s == 'color':
            c = color_from_text(t)
            if not c: self.text('Не узнала цвет. Напиши словом (синий, голубой…) или HEX, например 6FCAEF'); return True
            z['color'] = c
        elif s == 'grams':
            m = re.fullmatch(r'\s*(\d+(?:[.,]\d+)?)\s*г?\s*', t)
            if not m: self.text('Напиши число граммов, например 480'); return True
            z['grams'] = number(t)
        elif s == 'name':
            z['name'] = '' if t == '/skip' else t.strip()[:60]
        else:
            return False
        self.wiz_next(); self.wiz_step(); return True

    def wiz_add(self):
        z = self.wiz; self.wiz = None
        sid = filament.add(z['type'], z['color'], z['grams'], z.get('name') or '')
        if z.get('price_rub') is not None: filament.set_price(sid, z['price_rub'], z.get('net_g') or 1000)
        return sid

    def stats_html(self, days=30):
        raw = filament.rows(days)
        jobs = filament.prints(raw)
        if not jobs: return f'<b>Расход за {days} дней</b>\nЗа этот период нет печатей.'
        total = sum(j['used_g'] or 0 for j in jobs)
        ok = sum(j['finished'] for j in jobs)
        money, missing = filament.cost_summary(raw)
        lines = [f'<b>Расход за {days} дней</b>', f'~{total:.0f} г  ·  печатей — {len(jobs)}',
                 f'Готово {ok}  ·  прервано {len(jobs)-ok}']
        if any(j['cost_rub'] is not None for j in jobs):
            lines.append(f'<b>{money:.2f} ₽</b> по известным ценам')
        if missing: lines.append(f'Неполные данные о цене у {missing} печатей.')
        by = {}
        for r in raw:
            key = (r.get('type') or 'Без типа', r.get('color') or '')
            by[key] = by.get(key, 0) + (r['used_g'] or 0)
        lines.append('')
        for (material, c), grams in sorted(by.items(), key=lambda v: -v[1])[:12]:
            lines.append(f'{dot(c)} {esc(material[:20])} {esc(c)}  ·  <b>{grams:.0f} г</b>')
        return '\n'.join(lines)

    def show_stats(self, days=30, edit=None):
        kb = [[btn(f'{n} дн.', f'stats:{n}', 'primary' if n == days else None) for n in (7, 30, 90, 365)],
              [btn('История печатей', 'history:0'), btn('Катушки', 'spools+')]]
        self.rich(self.stats_html(days), {'inline_keyboard': kb}, edit=edit)

    def history(self, edit=None, page=0, key=None):
        jobs = list(reversed(filament.prints(filament.rows())))
        job = next((j for j in jobs if history_key(j) == key), None) if key else None
        if job:
            extra = print_history.details(HERE, job.get('print_id'))
            when = datetime.fromisoformat(job['ts']).strftime('%d.%m.%Y  ·  %H:%M')
            end = 'Готово' if job['finished'] else f'Прервана на {job["percent"]}%'
            lines = [f'<b>{esc(job["task"][:130])}</b>', f'{when}  ·  {end}']
            if 'minutes' in extra: lines.append(f'Время печати  ·  {duration(extra["minutes"])}')
            used = job['used_g']
            if used is not None: lines.append(f'Расход  ·  {used:g} г')
            if job.get('cost_rub') is not None:
                tail = ' по известным ценам' if job['partial_cost'] else ''
                lines.append(f'Пластик  ·  {job["cost_rub"]:.2f} ₽{tail}')
            events = extra.get('events') or []
            if events: lines.append('\n<b>События</b>\n' + '\n'.join(esc(x[:115]) for x in events[-4:]))
            if not extra.get('photo'): lines.append('\nФинальное фото не сохранено.')
            picture = (lambda: Path(extra['photo']).read_bytes()) if extra.get('photo') else None
            return self.rich('\n'.join(lines), {'inline_keyboard': [[btn('← К истории', f'history:{page}')]]},
                             picture=picture)
        page = max(0, min(page, max(0, (len(jobs)-1)//5)))
        rows = []
        for j in jobs[page*5:page*5+5]:
            when = datetime.fromisoformat(j['ts']).strftime('%d.%m  %H:%M')
            name = short(j['task'].replace('_print_plate_1', '').replace('_', ' '), 20)
            rows.append([btn(f'{"✓" if j["finished"] else "×"}  {when}  ·  {name}', f'job:{page}:{history_key(j)}')])
        rows += pages('history', page, len(jobs), 5)
        rows.append([btn('Расход и стоимость', 'stats')])
        caption = '<b>История печатей</b>\n' + ('Выберите печать, чтобы увидеть детали.' if jobs else 'Здесь появятся завершённые печати.')
        self.rich(caption, {'inline_keyboard': rows}, edit=edit if edit not in self.photos else None)

    def on_text(self, t):
        with self.form_lock:
            if t.strip() in MENU:
                self.text('Все разделы теперь в меню рядом с полем ввода.', HIDE_KEYBOARD)
            if t.strip() == '📷 Фото':
                self.wiz = None
                self.w.handle_text('/photo')
                return True
            t = MENU.get(t.strip(), t.strip())
            cmd = t.split(maxsplit=1)[0].lower().split('@')[0] if t else ''
            args = t.split()[1:]
            if cmd == '/skip' and (self.wiz or {}).get('step') != 'name':
                self.text('Пропустить можно только название новой катушки.')
                return True
            if cmd.startswith('/') and cmd != '/skip': self.wiz = None
            if self.wiz and (not cmd.startswith('/') or cmd == '/skip'):
                try:
                    if self.wiz['step'] in ('rename', 'recolor', 'weigh', 'price'):
                        self.apply_change(t)
                    elif not self.wiz_text(t): self.text('Подтвердите действие кнопкой или нажмите «Отмена».')
                except ValueError as e: self.text(str(e))
                return True
            if cmd in ('/start', '/help', 'помощь'):
                self.text('Bambu A1 · Сторож печати\n\n/status — печать и время до конца\n/photo — фото стола\n'
                          '/spools — взвесить или сменить катушку\n/stock — все катушки, цены и настройки\n'
                          '/add — новая катушка\n/history — печати и фотографии\n/stats — расход и стоимость\n\n'
                          '/estimate 125 — запас и стоимость на 125 г\n/empty 2 — катушка закончилась\n'
                          '/archive — архив · /restore 2 430 — вернуть\n/profile 2 — профиль для нарезки\n\n'
                          'Для выбора катушки напишите «печатаем фиолетовым» или «печатаем Blueberry».', HIDE_KEYBOARD)
            elif cmd in ('/status', 'статус'): self.send_card()
            elif cmd in ('/spools', 'катушки'): self.show_spools()
            elif cmd == '/stock': self.show_stock()
            elif cmd.startswith(('/use', '/del')):
                if cmd not in ('/use', '/del') or len(args) != 1 or not args[0].isdigit():
                    self.text('Укажите номер катушки, например /use 2 или /del 2.')
                elif not filament.get(filament.load(), args[0]):
                    self.text('Катушка не найдена. Откройте /stock.')
                else:
                    self.navigate(('use:' if cmd == '/use' else 'del?:') + args[0], None)
            elif cmd in ('/stats', 'расход', 'статистика'):
                self.show_stats(min(3650, max(1, int(args[0]))) if args and re.fullmatch(r'\d{1,4}', args[0]) else 30)
            elif cmd in ('/history', 'история'): self.history()
            elif cmd == '/add' and not args: self.begin_add()
            elif cmd == '/cancel': self.show_spools()
            elif cmd == '/price':
                try:
                    if len(args) not in (2, 3): raise ValueError
                    with self.w.lock:
                        filament.set_price(args[0], number(args[1], True), number(args[2]) if len(args) == 3 else 1000)
                    self.spool_view(args[0])
                except ValueError: self.text('Формат /price 2 1490 1000 — номер катушки, цена в ₽ и масса пластика в граммах.')
            else: return False
            return True

    def begin_add(self, copy=None):
        self.wiz = {'step': 'type'}
        if copy:
            self.wiz.update(step='grams', type=copy['type'], color=copy['color'],
                            name=copy.get('name') or '', price_rub=copy.get('price_rub'), net_g=copy.get('net_g'))
        self.wiz_step()

    def run_control(self, command, control_id, answer, message=None):
        error = self.w.send_control(command, control_id)
        if error: return answer(error)
        self.log('Telegram: нажато', command)
        answer('Команда отправлена')
        ok = self.w.wait_control(command, control_id)
        if not ok:
            self.text('Принтер не подтвердил команду. Проверьте /status.')
        elif message and message['message_id'] != self.card and command in ('resume', 'stop'):
            note = (f'▶️ Продолжено в {datetime.now():%H:%M}, слой {self.w.state.get("layer_num")}'
                    if command == 'resume' else '⏹ Печать остановлена')
            key = 'caption' if 'caption' in message or 'photo' in message else 'text'
            r = self.api('editMessageCaption' if key == 'caption' else 'editMessageText',
                         {'chat_id': self.chat, 'message_id': message['message_id'],
                          key: (message.get(key) or '')[:900] + '\n\n' + note,
                          'reply_markup': {'inline_keyboard': []}})
            if not r.get('ok'): self.text(note)
        self.card_text = None
        self.refresh_card()

    def on_callback(self, cq):
        data = cq.get('data') or ''; msg = cq.get('message', {}); mid = msg.get('message_id')
        if str(msg.get('chat', {}).get('id')) != str(self.chat): return False
        action, _, control_id = data.partition(':')
        if action in ('pause?', 'stop?', 'pause!', 'stop!', 'resume', 'card'):
            if action == 'card':
                if not control_id or control_id != self.w.control_id:
                    self.toast(cq, 'Откройте /status.'); return True
                self.toast(cq, 'Отменено')
                kb = self.card_kb(control_id) if mid == self.card else pause_keyboard(control_id)
                self.api('editMessageReplyMarkup', {'chat_id': self.chat, 'message_id': mid, 'reply_markup': kb})
                return True
            command = action.rstrip('?!')
            if action.endswith('?'):
                error = self.w.control_error(command, control_id)
                if error:
                    self.toast(cq, error, True); return True
                self.toast(cq)
                what = 'пауза' if command == 'pause' else 'остановить печать совсем'
                kb = [[btn(f'Да, {what}', f'{command}!:{control_id}', 'danger'), btn('Нет', f'card:{control_id}')]]
                self.api('editMessageReplyMarkup', {'chat_id': self.chat, 'message_id': mid,
                                                    'reply_markup': {'inline_keyboard': kb}})
            else:
                self.run_control(command, control_id, lambda text: self.toast(cq, text), msg)
            return True
        if data == 'photo':
            self.toast(cq, 'Снимаю…')
            self.w.handle_text('/photo')
            return True
        self.toast(cq)
        with self.form_lock:
            if 'photo' in msg: self.photos.add(mid)
            try:
                self.navigate(data, mid)
            except ValueError as e: self.text(str(e))
        return True

    def navigate(self, data, mid):
        action, _, value = data.partition(':')
        if action == 'finishpic':
            details = print_history.details(HERE, value)
            if not details.get('photo'): return self.text('Фото этой печати больше нет в архиве.')
            try: image = Path(details['photo']).read_bytes()
            except OSError: return self.text('Не удалось открыть фото этой печати.')
            name, plate = friendly_name(details.get('task'))
            caption = ' · '.join(filter(None, (name, plate, details.get('end', '')[11:16])))
            r = self.media_api(image, esc(caption), {'inline_keyboard': []}, None)
            if not r.get('ok'): return self.text('Не удалось отправить фото. Попробуйте ещё раз.')
            return r
        if action == 'spools+': return self.show_spools()
        if action == 'spools': return self.show_spools(mid)
        if action in ('list', 'pick'): return self.show_stock(mid, int(value), action == 'pick')
        if action == 'history+': return self.history()
        if action == 'history': return self.history(mid, int(value))
        if action == 'job':
            page, _, key = value.partition(':')
            return self.history(mid, int(page), key)
        if action == 'stats': return self.show_stats(int(value) if value else 30, mid if value else None)
        if action == 'sp': return self.spool_view(value, mid)
        if action in ('weigh', 'price', 'rename', 'recolor'): return self.change(action, value, mid)
        if action == 'editcolor':
            if self.wiz and self.wiz.get('mid') == mid and self.wiz['step'] == 'recolor': self.apply_change(value)
            return
        if action in ('use', 'del?', 'confirm', 'clone'):
            db = filament.load()
            sp = filament.get(db, value.split(':')[0])
            if not sp: return self.show_spools(mid)
            if action == 'clone': return self.begin_add(sp)
            if action in ('use', 'del?'):
                removing = action == 'del?'
                if removing and self.printing()[0] and self.in_use(db, sp):
                    return self.text('С этой катушки идёт списание. Удалить её можно после печати.')
                if removing or self.printing()[0]:
                    token = secrets.token_hex(5)
                    self.wiz = {'step': 'confirm_change', 'mid': mid, 'token': token, 'action': action,
                                'id': sp['id'], 'session': self.w.control_id}
                    title = 'Удалить катушку' if removing else 'Уже установили на принтер'
                    kb = [[btn('Удалить' if removing else 'Да, заменён', f'confirm:{sp["id"]}:{token}',
                               'danger' if removing else None), btn('Отмена', f'sp:{sp["id"]}' if removing else 'spools')]]
                    label = esc(spool_label(sp))
                    if sum(spool_label(item) == spool_label(sp) for item in db['spools']) > 1:
                        label = f"№{sp['id']} {label}"
                    result = self.rich(f'{title} <b>{label}</b>?', {'inline_keyboard': kb}, edit=mid)
                    if not mid and result.get('ok'): self.wiz['mid'] = result['result']['message_id']
                    return
            with self.w.lock:
                db = filament.load()
                sp = filament.get(db, sp['id'])
                if not sp: raise ValueError('Катушки больше нет. Откройте /spools.')
                if action == 'confirm':
                    z = self.wiz or {}
                    if (z.get('step') != 'confirm_change' or z.get('mid') != mid or z.get('id') != sp['id']
                            or z.get('session') != self.w.control_id or z.get('token') != value.partition(':')[2]):
                        raise ValueError('Подтверждение устарело. Откройте /spools.')
                    action = z['action']
                    self.wiz = None
                elif self.printing()[0]: raise ValueError('Печать уже идёт. Выберите катушку ещё раз.')
                if action == 'del?':
                    if self.printing()[0] and self.in_use(db, sp): raise ValueError('Катушка участвует в печати.')
                    db['last_id'] = max(db.get('last_id', 0), sp['id'])
                    db['spools'].remove(sp)
                    if db.get('active') == sp['id']: db['active'] = None
                else:
                    filament.switch(db, sp['id'], *self.printing(), tray=self.w.state.get('vt_tray'))
                filament.save(db)
            self.show_spools(mid)
            self.changed()
            return
        if action == 'add': return self.begin_add()
        if action == 'wz':
            z = self.wiz or {}
            if mid != z.get('mid'): return self.text('Эта форма закрыта. Откройте /add.')
            key, _, val = value.partition(':')
            if key == 'cancel':
                self.wiz = None
                return self.rich('Добавление отменено.', {'inline_keyboard': [[btn('К катушкам', 'spools')]]}, edit=mid)
            expected = {'type': 't', 'color': 'c', 'grams': 'g', 'name': 'n', 'confirm': 'ok'}
            if expected.get(z.get('step')) != key: return
            if key == 'ok':
                with self.w.lock: sid = self.wiz_add()
                self.spool_view(sid, mid)
                self.changed()
                return
            z[z['step']] = number(val) if key == 'g' else val
            self.wiz_next()
            self.wiz_step(mid)

    def in_use(self, db, spool):
        task, pct = self.printing()
        return (filament.active(db, self.w.state.get('vt_tray')) == spool
                or any(str(sid) == str(spool['id']) for sid, _ in (filament.segments(task, pct) or [])))
