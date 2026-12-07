"""Интерфейс Telegram-бота сторожа: меню, карточка печати, катушки кнопками, добавление катушки по шагам.

Использует Bot API 10.x: sendRichMessage (таблицы, заголовки), цветные кнопки (style), при ошибке —
обычный текст. Состояние мастера добавления — в памяти (после перезапуска начинается заново).
"""
import html, json, os, re, threading, time, urllib.error, urllib.request
from datetime import datetime
import filament

HERE = os.path.dirname(os.path.abspath(__file__))
TG_FILE = os.path.join(HERE, 'telegram.json')
CARD_FILE = os.path.join(HERE, '.card.json')   # какое сообщение — живая карточка печати

# кнопки нижнего меню -> команда
MENU = {'📊 Статус': '/status', '📷 Фото': '/photo', '🧵 Катушки': '/spools', '📈 Расход': '/stats'}
MENU_KB = {'keyboard': [[{'text': '📊 Статус'}, {'text': '📷 Фото'}], [{'text': '🧵 Катушки'}, {'text': '📈 Расход'}]],
           'resize_keyboard': True, 'is_persistent': True, 'input_field_placeholder': 'Вопрос про печать или кнопка'}

TYPES = ['PLA Basic', 'PLA Matte', 'PLA Silk', 'PETG']
# название -> HEX (цвета Bambu, где есть)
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
    """Кружок-эмодзи, ближайший к цвету катушки."""
    try:
        r, g, b = (int(hexc[i:i + 2], 16) for i in (0, 2, 4))
    except (ValueError, TypeError):
        return '⚪'
    pal = {'⚫': (0, 0, 0), '⚪': (255, 255, 255), '🔴': (220, 40, 40), '🟠': (255, 140, 0), '🟡': (250, 220, 40),
           '🟢': (40, 170, 70), '🔵': (40, 110, 220), '🟣': (140, 70, 200), '🟤': (130, 80, 40)}
    gray = max(r, g, b) - min(r, g, b) < 30
    if gray: return '⚫' if r + g + b < 200 else ('⚪' if r + g + b > 560 else '🔘')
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


class UI:
    def __init__(self, watch, log, telegram):
        self.w = watch; self.log = log; self.telegram = telegram
        self.tg = json.load(open(TG_FILE)); self.chat = self.tg['chat_id']
        self.wiz = None            # мастер: {'step', 'type', 'color', 'grams', 'name'} или {'step': 'weigh', 'id'}
        self.card_widget = False; self.spools_mid = None
        self.card = self._load_card()
        self.card_text = None; self.card_lock = threading.Lock()

    # ---------- Telegram API ----------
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

    def rich(self, html_body, kb=None, plain=None, edit=None):
        """Rich-сообщение (или правка edit=message_id). Если Telegram не принял — обычный текст."""
        d = {'chat_id': self.chat, 'rich_message': {'html': html_body}}
        if kb is not None: d['reply_markup'] = kb
        if edit:
            r = self.api('editMessageText', {**d, 'message_id': edit})
        else:
            r = self.api('sendRichMessage', d)
        if r.get('ok') or 'not modified' in r.get('description', ''): return r
        txt = plain or re.sub(r'<[^>]+>', ' ', html_body)
        d = {'chat_id': self.chat, 'text': txt[:4000]}
        if kb is not None: d['reply_markup'] = kb
        return self.api('editMessageText', {**d, 'message_id': edit}) if edit else self.api('sendMessage', d)

    def text(self, t, kb=None):
        d = {'chat_id': self.chat, 'text': t}
        if kb is not None: d['reply_markup'] = kb
        return self.api('sendMessage', d)

    def toast(self, cq, t=None, alert=False):
        d = {'callback_query_id': cq['id']}
        if t: d['text'] = t; d['show_alert'] = alert
        self.api('answerCallbackQuery', d)

    # ---------- HTML-виджеты (Bot API 10.4) ----------
    def widget(self, name, data):
        """Шлёт виджет widgets/<name>.html с chat_data. Возвращает message_id или None."""
        try:
            htm = open(os.path.join(HERE, 'widgets', name + '.html')).read()
        except OSError:
            return None
        r = self.api('sendWidget', {'chat_id': self.chat, 'html': htm, 'chat_data': data, 'allow_queries': True})
        return r['result']['message_id'] if r.get('ok') else None

    def widget_data(self, mid, data):
        r = self.api('editMessageWidgetData', {'chat_id': self.chat, 'message_id': mid, 'chat_data': data})
        return r.get('ok') or 'not modified' in r.get('description', '')

    @staticmethod
    def fit(obj, shrink):
        """JSON не длиннее 1024 байт: укорачивает строки функцией shrink, пока не влезет."""
        for n in (60, 40, 24, 14, 8):
            t = json.dumps(shrink(obj, n), ensure_ascii=False, separators=(',', ':'))
            if len(t.encode()) <= 1024: return t
        return t[:300]

    def card_data(self):
        st = self.w.state; gs = st.get('gcode_state') or '?'
        pct = st.get('mc_percent') or 0; rem = st.get('mc_remaining_time') or 0
        d = {'s': gs, 'n': st.get('subtask_name') or '', 'p': pct, 'u': (st.get('updated') or '')[11:16]}
        if gs in ('RUNNING', 'PAUSE', 'PREPARE'):
            d['e'] = datetime.fromtimestamp(time.time() + rem * 60).strftime('%H:%M')
            d['r'] = f'{rem // 60} ч {rem % 60} мин'
            d['l'] = f'{st.get("layer_num")} / {st.get("total_layer_num")}'
            d['t'] = f'{st.get("nozzle_temper", 0):.0f}° / {st.get("bed_temper", 0):.0f}°'
            g = self.w.job and self.w.job.get('grams')
            if g: d['g'] = f'~{g * pct / 100:.0f} из {g:.0f} г'
        try:
            last = open(os.path.join(HERE, 'verdicts.log')).read().strip().splitlines()[-1].split('\t')
            d['c'] = [last[1], last[0][11:16], last[2]]
        except (OSError, IndexError):
            pass
        sp = filament.active(filament.load(), st.get('vt_tray'))
        if sp: d['sp'] = [sp['name'] or sp['type'], sp['color'], round(max(self.left(sp), 0))]
        def shrink(d, n):
            d = dict(d)
            if 'c' in d: d['c'] = d['c'][:2] + [d['c'][2][:n * 3]]
            if 'sp' in d: d['sp'] = [d['sp'][0][:n]] + d['sp'][1:]
            d['n'] = d['n'][:n * 2]; return d
        return self.fit(d, shrink)

    def spools_data(self):
        d = filament.load(); a = filament.active(d, self.w.state.get('vt_tray'))
        o = {'a': a and a['id'], 's': [[s['id'], s['name'] or s['type'], s['color'], round(max(s['remaining_g'], 0)),
                                       s['type']] for s in d['spools']]}
        return self.fit(o, lambda o, n: {'a': o['a'], 's': [[x[0], x[1][:n]] + x[2:] for x in o['s']]})

    def sync_spools(self):
        """После любой правки катушек — обновить последний виджет катушек и карточку."""
        if self.spools_mid: self.widget_data(self.spools_mid, self.spools_data())
        self.card_text = None; self.refresh_card()

    def on_widget_query(self, q):
        data = q.get('data') or ''; mid = q.get('message_id'); qid = q['id']
        ans = lambda t: self.api('answerWidgetQuery', {'widget_query_id': qid, 'data': t[:300]})
        if str(q.get('chat', {}).get('id', self.chat)) != str(self.chat): return ans('чужой чат')
        self.log('виджет:', data)
        if data == 'photo':
            ans('фото придёт в чат')
            return self.w.handle_text('/photo')
        if data in ('pause', 'resume', 'stop'):
            ans({'pause': 'ставлю паузу…', 'resume': 'продолжаю…', 'stop': 'останавливаю…'}[data])
            want = {'pause': ('PAUSE',), 'resume': ('RUNNING',), 'stop': ('FAILED', 'IDLE', 'FINISH')}[data]
            self.w.client.publish(f'device/{self.w.sn}/request',
                                  json.dumps({'print': {'sequence_id': '0', 'command': data, 'param': ''}}))
            for _ in range(20):
                time.sleep(1)
                if self.w.state.get('gcode_state') in want: break
            gs = self.w.state.get('gcode_state')
            if gs not in want: self.text(f'❗️ Принтер не выполнил «{data}», состояние {gs}')
            self.card_text = None; return self.refresh_card()
        d = filament.load(); k, _, rest = data.partition(':')
        if k == 'add':
            t, c, g = (rest.split('|') + ['', '', ''])[:3]
            if not (t and re.fullmatch(r'[0-9A-Fa-f]{6}', c) and g.isdigit()): return ans('не хватает данных')
            name = next((n for n, h in COLORS.items() if h == c.upper()), '')
            sid = filament.add(t, c, float(g), f'{t} {name}'.strip())
            self.widget_data(mid, self.spools_data()); ans(f'добавлена #{sid}')
            self.wiz = {'step': 'rename', 'id': sid}
            self.text(f'Катушка #{sid} добавлена. Как её назвать? Напиши название или /skip.',
                      {'force_reply': True, 'input_field_placeholder': 'например Blueberry'})
            return self.sync_spools()
        sp = filament.get(d, rest.split(':')[0])
        if not sp: return ans('нет такой катушки')
        if k == 'use':
            filament.switch(d, sp['id'], *self.printing()); msg = 'теперь на принтере'
        elif k == 'w':
            sp['remaining_g'] = float(rest.split(':')[1]); msg = f'записала {sp["remaining_g"]:.0f} г'
        elif k == 'del':
            d['spools'].remove(sp); msg = 'убрала'
            if d.get('active') == sp['id']: d['active'] = None
        else:
            return ans('?')
        filament.save(d); self.widget_data(mid, self.spools_data()); ans(msg)
        if mid != self.spools_mid: self.spools_mid = mid
        self.sync_spools()

    def printing(self):
        """(задача, %) если идёт печать, иначе (None, None) — для учёта смены катушки посреди печати."""
        st = self.w.state
        if st.get('gcode_state') in ('RUNNING', 'PAUSE', 'PREPARE') and st.get('subtask_name'):
            return st['subtask_name'], st.get('mc_percent') or 0
        return None, None

    def left(self, sp):
        """Остаток катушки с учётом уже напечатанной части текущей печати."""
        task, pct = self.printing(); g = self.w.job and self.w.job.get('grams')
        if not task or not g or (self.w.job or {}).get('done'): return sp['remaining_g']
        return sp['remaining_g'] - filament.used_now(task, g, pct, sp['id'])

    def setup(self):
        if not self.card: threading.Thread(target=self.send_card, daemon=True).start()
        self.api('setMyCommands', {'commands': [
            {'command': 'status', 'description': 'карточка печати'},
            {'command': 'photo', 'description': 'фото стола сейчас'},
            {'command': 'spools', 'description': 'катушки и остатки'},
            {'command': 'add', 'description': 'добавить катушку'},
            {'command': 'stats', 'description': 'расход филамента'},
            {'command': 'help', 'description': 'что умею'}]})

    # ---------- карточка печати ----------
    def _load_card(self):
        try:
            c = json.load(open(CARD_FILE)); self.card_widget = c.get('widget', False); return c.get('id')
        except (OSError, ValueError):
            return None

    def card_html(self):
        st = self.w.state; gs = st.get('gcode_state') or '?'
        names = {'RUNNING': 'печатает', 'PAUSE': 'на паузе', 'PREPARE': 'готовится', 'FINISH': 'готово',
                 'FAILED': 'остановлена', 'IDLE': 'свободен'}
        h = []
        if gs in ('RUNNING', 'PAUSE', 'PREPARE'):
            pct = st.get('mc_percent') or 0; rem = st.get('mc_remaining_time') or 0
            end = datetime.fromtimestamp(time.time() + rem * 60).strftime('%H:%M')
            bar = '▰' * round(pct / 10) + '▱' * (10 - round(pct / 10))
            icon = {'PAUSE': '⏸', 'PREPARE': '⏳'}.get(gs, '🖨')
            left = f'{rem // 60} ч {rem % 60:02d} мин' if rem >= 60 else f'{rem} мин'
            h.append(f'<h3>{icon} {pct}% · ещё {left} · до {end}</h3>')
            h.append(f'<p><b>{bar}</b>  {names.get(gs, gs)}</p><p>{esc(st.get("subtask_name") or "")}</p>')
            rows = [('Слой', f'{st.get("layer_num")} / {st.get("total_layer_num")}'),
                    ('Сопло / стол', f'{st.get("nozzle_temper", 0):.0f}° / {st.get("bed_temper", 0):.0f}°')]
            g = self.w.job and self.w.job.get('grams')
            if g: rows.append(('Пластик', f'~{g * pct / 100:.0f} из {g:.0f} г'))
        else:
            icon = {'FINISH': '✅', 'FAILED': '⛔️'}.get(gs, '💤')
            done = f' · {esc(st.get("subtask_name") or "")}' if gs in ('FINISH', 'FAILED') else ''
            h.append(f'<h3>{icon} Готово{done}</h3>' if gs == 'FINISH' else
                     f'<h3>{icon} Печать остановлена{done}</h3>' if gs == 'FAILED' else f'<h3>{icon} Принтер свободен</h3>')
            rows = []
        try:
            if gs not in ('RUNNING', 'PAUSE', 'PREPARE'): raise IndexError
            last = open(os.path.join(HERE, 'verdicts.log')).read().strip().splitlines()[-1].split('\t')
            icon = {'ok': '✅', 'suspect': '⚠️', 'fail': '❌'}.get(last[1], '❔')
            age = (datetime.now() - datetime.fromisoformat(last[0].replace(' ', 'T'))).total_seconds()
            if gs == 'RUNNING' and age > 600:
                rows.append(('Codex', f'⚠️ кадры не проверяются с {last[0][11:16]}, автопаузы нет'))
            else:
                rows.append(('Codex', f'{icon} {last[0][11:16]} {last[2]}'))
        except (OSError, IndexError):
            pass
        sp = filament.active(filament.load(), st.get('vt_tray'))
        rows.append(('Катушка', f'{dot(sp["color"])} {sp["name"] or sp["type"]}, ~{max(self.left(sp), 0):.0f} г'
                     if sp else 'не выбрана'))
        h.append('<table compact>' + ''.join(f'<tr><td><b>{esc(a)}</b></td><td>{esc(b)}</td></tr>' for a, b in rows)
                 + '</table>')
        upd = st.get('updated', '')
        h.append(f'<footer>обновлено {upd[11:16] or "—"}</footer>')
        return ''.join(h)

    def card_kb(self):
        gs = self.w.state.get('gcode_state')
        row = [btn('📷 Фото', 'photo', 'primary')]
        if gs == 'RUNNING': row.append(btn('⏸ Пауза', 'pause?', 'danger'))
        if gs == 'PAUSE': row += [btn('▶️ Продолжить', 'resume', 'success'), btn('⏹ Стоп', 'stop?', 'danger')]
        return {'inline_keyboard': [row + [btn('🧵 Катушки', 'spools+')]]}

    def send_card(self):
        with self.card_lock:
            if self.card and not self.card_widget: self.api('editMessageReplyMarkup', {'chat_id': self.chat, 'message_id': self.card,
                                                               'reply_markup': {'inline_keyboard': []}})
            body = self.card_data()
            mid = self.widget('card', body); self.card_widget = bool(mid)
            if not mid:
                body = self.card_html()
                r = self.rich(body, self.card_kb(), plain=self.w.status_text())
                mid = r.get('ok') and r['result']['message_id']
            if mid:
                if self.card: self.api('unpinChatMessage', {'chat_id': self.chat, 'message_id': self.card})
                self.card = mid; self.card_text = body
                json.dump({'id': self.card, 'widget': self.card_widget}, open(CARD_FILE, 'w'))
                self.api('pinChatMessage', {'chat_id': self.chat, 'message_id': mid, 'disable_notification': True})

    def refresh_card(self):
        """Вызывается из главного цикла: правит живую карточку, если что-то поменялось."""
        if not self.card: return
        with self.card_lock:
            if self.card_widget:
                body = self.card_data()
                if body != self.card_text and self.widget_data(self.card, body): self.card_text = body
                return
            body = self.card_html()
            if body == self.card_text: return
            r = self.rich(body, self.card_kb(), plain=self.w.status_text(), edit=self.card)
            if r.get('ok') or 'not modified' in r.get('description', ''):
                self.card_text = body
            elif 'not found' in r.get('description', '') or "can't be edited" in r.get('description', ''):
                self.card = None

    # ---------- катушки ----------
    def spools_html(self):
        d = filament.load(); a = filament.active(d, self.w.state.get('vt_tray'))
        if not d['spools']:
            return '<h3>🧵 Катушки</h3><p>Пока пусто. Нажми «Новая катушка».</p>'
        rows = ''.join(
            f'<tr><td>{dot(s["color"])} {"<b>" if a and s["id"] == a["id"] else ""}{esc(s["name"] or s["type"])}'
            f'{" ▶" if a and s["id"] == a["id"] else ""}{"</b>" if a and s["id"] == a["id"] else ""}</td>'
            f'<td>{esc(s["type"])}</td><td align="right">{max(s["remaining_g"], 0):.0f} г'
            f'{" ⚠️" if s["remaining_g"] < filament.LOW_G else ""}</td></tr>' for s in d['spools'])
        return ('<h3>🧵 Катушки</h3><table striped compact><tr><th>Катушка</th><th>Тип</th><th>Осталось</th></tr>'
                + rows + '</table><footer>▶ — стоит на принтере. Нажми на катушку, чтобы поставить, взвесить или убрать.</footer>')

    def spools_kb(self):
        d = filament.load()
        kb = [[btn(f'{dot(s["color"])} {s["name"] or s["type"]} · {max(s["remaining_g"], 0):.0f} г', f'sp:{s["id"]}')]
              for s in d['spools']]
        kb.append([btn('➕ Новая катушка', 'add', 'primary'), btn('📈 Расход', 'stats')])
        return {'inline_keyboard': kb}

    def show_spools(self, edit=None):
        if not edit:
            mid = self.widget('spools', self.spools_data())
            if mid: self.spools_mid = mid; return
        self.rich(self.spools_html(), self.spools_kb(), plain=filament.spools_text(self.w.state.get('vt_tray')),
                  edit=edit)

    def spool_view(self, sid, edit):
        d = filament.load(); s = filament.get(d, sid)
        if not s: return self.show_spools(edit)
        on = d.get('active') == s['id']
        body = (f'<h3>{dot(s["color"])} {esc(s["name"] or s["type"])}</h3><table compact>'
                f'<tr><td><b>Тип</b></td><td>{esc(s["type"])}</td></tr>'
                f'<tr><td><b>Цвет</b></td><td>#{esc(s["color"])}</td></tr>'
                f'<tr><td><b>Осталось</b></td><td>~{max(s["remaining_g"], 0):.0f} г</td></tr>'
                f'<tr><td><b>Добавлена</b></td><td>{esc(s.get("added", "")[:10])}</td></tr></table>'
                + ('<p>▶ Сейчас на принтере</p>' if on else ''))
        kb = [[btn('▶️ Поставить на принтер', f'use:{sid}', 'success')] if not on else [],
              [btn('⚖️ Взвесила', f'weigh:{sid}'), btn('🗑 Убрать', f'del?:{sid}', 'danger')],
              [btn('← Все катушки', 'spools')]]
        self.rich(body, {'inline_keyboard': [r for r in kb if r]}, plain=filament.label(s), edit=edit)

    # ---------- мастер «новая катушка» ----------
    def wiz_step(self, edit=None):
        z = self.wiz; s = z['step']
        got = ''.join(f'<p>{k}: <b>{esc(v)}</b></p>' for k, v in
                      (('Тип', z.get('type')), ('Цвет', z.get('color') and f'{dot(z["color"])} #{z["color"]}'),
                       ('Осталось', z.get('grams') and f'{z["grams"]:.0f} г')) if v)
        cancel = [btn('✖️ Отмена', 'wz:cancel')]
        if s == 'type':
            q = 'Какой пластик? Кнопкой или напиши словом.'
            kb = [[btn(t, f'wz:t:{t}') for t in TYPES[:2]], [btn(t, f'wz:t:{t}') for t in TYPES[2:]], cancel]
        elif s == 'color':
            q = 'Какой цвет? Кнопкой, словом («голубой») или HEX (6FCAEF).'
            names = list(COLORS)
            kb = [[btn(f'{dot(COLORS[n])} {n}', f'wz:c:{COLORS[n]}') for n in names[i:i + 3]]
                  for i in range(0, len(names), 3)] + [cancel]
        elif s == 'grams':
            q = 'Сколько граммов на катушке? Кнопкой или числом (взвесь без пустой катушки, если она начатая).'
            kb = [[btn(f'{g} г', f'wz:g:{g}') for g in GRAMS], cancel]
        elif s == 'name':
            q = 'Как назвать? Напиши (например «Blueberry») или пропусти.'
            kb = [[btn('Пропустить', 'wz:n:', 'primary')], cancel]
        else:  # confirm
            q = f'Название: <b>{esc(z.get("name") or "—")}</b>. Добавить?'
            kb = [[btn('✅ Добавить', 'wz:ok', 'success')], cancel]
        body = f'<h3>➕ Новая катушка</h3>{got}<p>{q}</p>'
        edit = edit or z.get('mid')
        r = self.rich(body, {'inline_keyboard': kb}, edit=edit)
        if not edit and r.get('ok'): z['mid'] = r['result']['message_id']

    def wiz_next(self):
        for s in ('type', 'color', 'grams', 'name'):
            if s == 'name' and 'name' not in self.wiz or s != 'name' and not self.wiz.get(s):
                self.wiz['step'] = s; return
        self.wiz['step'] = 'confirm'

    def wiz_text(self, t):
        """Текст во время мастера. True — текст съеден мастером."""
        z = self.wiz; s = z['step']
        if s == 'rename':
            self.wiz = None
            if t.strip().lower() != '/skip':
                d = filament.load(); sp = filament.get(d, z['id'])
                if sp: sp['name'] = t.strip()[:60]; filament.save(d); self.text(f'✏️ Назвала: {sp["name"]}')
            self.sync_spools(); return True
        if s == 'weigh':
            m = re.fullmatch(r'\s*(\d+(?:[.,]\d+)?)\s*г?\s*', t)
            if not m: self.text('Напиши число граммов, например 430'); return True
            d = filament.load(); sp = filament.get(d, z['id']); self.wiz = None
            if sp:
                sp['remaining_g'] = float(m.group(1).replace(',', '.')); filament.save(d)
                self.text(f'⚖️ Записала: {sp["name"] or sp["type"]} — {sp["remaining_g"]:.0f} г')
            self.show_spools(); return True
        if s == 'type':
            z['type'] = t.strip()[:20]
        elif s == 'color':
            c = color_from_text(t)
            if not c: self.text('Не узнала цвет. Напиши словом (синий, голубой…) или HEX, например 6FCAEF'); return True
            z['color'] = c
        elif s == 'grams':
            m = re.fullmatch(r'\s*(\d+(?:[.,]\d+)?)\s*г?\s*', t)
            if not m: self.text('Напиши число граммов, например 480'); return True
            z['grams'] = float(m.group(1).replace(',', '.'))
        elif s == 'name':
            z['name'] = t.strip()[:60]
        else:
            return False
        self.wiz_next(); self.wiz_step(); return True

    def wiz_add(self):
        z = self.wiz; self.wiz = None
        sid = filament.add(z['type'], z['color'], z['grams'], z.get('name') or '')
        d = filament.load(); d['active'] = d.get('active') or sid; filament.save(d)
        return sid

    # ---------- статистика ----------
    def stats_html(self, days=30):
        rs = filament.rows(days)
        if not rs: return f'<h3>📈 Расход за {days} дн.</h3><p>Печатей не записано.</p>'
        tot = sum(r['used_g'] or 0 for r in rs); ok = sum(1 for r in rs if r['finished'])
        by = {}
        for r in rs:
            k = (r['color'] or '', r['type'] or '?'); by[k] = by.get(k, 0) + (r['used_g'] or 0)
        h = [f'<h3>📈 Расход за {days} дн.</h3>',
             f'<p><b>~{tot:.0f} г</b> · {len(rs)} печатей ({ok} до конца, {len(rs) - ok} прервано)</p>',
             '<table striped compact><tr><th>Пластик</th><th>Ушло</th></tr>']
        h += [f'<tr><td>{dot(c)} {esc(t)} #{esc(c or "?")}</td><td align="right">{g:.0f} г</td></tr>'
              for (c, t), g in sorted(by.items(), key=lambda x: -x[1])]
        h.append('</table><p><b>Последние</b></p><table compact>')
        for r in rs[-5:][::-1]:
            cut = '' if r['finished'] else f' (прервано на {r["percent"]}%)'
            h.append(f'<tr><td>{r["ts"][5:16].replace("T", " ")}</td><td>{esc(r["task"])}{cut}</td>'
                     f'<td align="right">{r["used_g"] or "?"} г</td></tr>')
        h.append('</table>')
        return ''.join(h)

    def show_stats(self, days=30, edit=None):
        kb = {'inline_keyboard': [[btn(f'{n} дн.', f'stats:{n}', 'primary' if n == days else None)
                                   for n in (7, 30, 90, 365)]]}
        self.rich(self.stats_html(days), kb, plain=filament.stats_text(days), edit=edit)

    # ---------- входящие ----------
    def on_text(self, t):
        """Возвращает True, если текст обработан здесь; иначе monitor отдаёт его старым командам / Codex."""
        t = MENU.get(t.strip(), t.strip()); low = t.lower().split('@')[0]
        if t.startswith('/') and t != '/skip': self.wiz = None
        if self.wiz and (not t.startswith('/') or t == '/skip') and self.wiz_text(t): return True
        if low in ('/start', '/help', 'помощь'):
            self.text('Привет! Внизу меню: статус, фото, катушки, расход. Катушки добавляются и правятся кнопками. '
                      'Любой вопрос про печать пиши обычным текстом — отвечу через Codex.\n\n'
                      'Старые команды тоже работают: /add PLA 68724D 750 Название, /left 2 430, /use 2, /del 2.',
                      MENU_KB); return True
        if low in ('/status', 'статус'): self.send_card(); return True
        if low in ('/spools', 'катушки'): self.show_spools(); return True
        if low in ('/stats', 'расход', 'статистика'): self.show_stats(); return True
        if low.startswith('/stats '):
            a = t.split()[1]
            if a.isdigit(): self.show_stats(int(a)); return True
        if low == '/add':
            self.wiz = {'step': 'type'}; self.wiz_step(); return True
        return False

    def on_callback(self, cq):
        """True — обработано здесь (кнопка «resume» остаётся в monitor)."""
        data = cq.get('data') or ''; msg = cq.get('message', {}); mid = msg.get('message_id')
        if data == 'resume': return False
        if data == 'card':
            self.toast(cq, 'Обновлено')
            self.card = mid; self.card_text = None; self.refresh_card(); return True
        if data == 'photo':
            self.toast(cq, 'Снимаю…')
            threading.Thread(target=self.w.handle_text, args=('/photo',), daemon=True).start(); return True
        if data == 'spools': self.toast(cq); self.show_spools(mid); return True
        if data == 'spools+': self.toast(cq); self.show_spools(); return True
        if data.startswith('sp:'): self.toast(cq); self.spool_view(data[3:], mid); return True
        if data.startswith('use:'):
            d = filament.load(); s = filament.get(d, data[4:])
            if s: filament.switch(d, s['id'], *self.printing()); filament.save(d)
            self.toast(cq, f'На принтере: {s["name"] or s["type"]}' if s else 'Нет такой катушки')
            self.show_spools(mid); return True
        if data.startswith('weigh:'):
            self.toast(cq); self.wiz = {'step': 'weigh', 'id': data[6:]}
            s = filament.get(filament.load(), data[6:])
            self.text(f'Сколько граммов осталось на «{s["name"] or s["type"] if s else "?"}»? Напиши число '
                      f'(вес пластика без пустой катушки).', {'force_reply': True,
                                                               'input_field_placeholder': 'например 430'})
            return True
        if data.startswith('del?:'):
            self.toast(cq); sid = data[5:]
            self.api('editMessageReplyMarkup', {'chat_id': self.chat, 'message_id': mid, 'reply_markup': {
                'inline_keyboard': [[btn('🗑 Да, убрать', f'del:{sid}', 'danger'), btn('Отмена', f'sp:{sid}')]]}})
            return True
        if data.startswith('del:'):
            d = filament.load(); s = filament.get(d, data[4:])
            if s:
                d['spools'].remove(s)
                if d.get('active') == s['id']: d['active'] = None
                filament.save(d)
            self.toast(cq, 'Убрала'); self.show_spools(mid); return True
        if data == 'add':
            self.toast(cq); self.wiz = {'step': 'type'}; self.wiz_step(); return True
        if data.startswith('wz:'):
            if not self.wiz and data != 'wz:cancel':
                self.toast(cq, 'Начни заново: ➕ Новая катушка'); return True
            k, _, v = data[3:].partition(':')
            if k == 'cancel':
                self.wiz = None; self.toast(cq, 'Отменено')
                self.api('deleteMessage', {'chat_id': self.chat, 'message_id': mid}); return True
            if k == 'ok':
                sid = self.wiz_add(); self.toast(cq, f'Добавлена катушка #{sid}')
                self.show_spools(mid); return True
            self.wiz[{'t': 'type', 'c': 'color', 'g': 'grams', 'n': 'name'}[k]] = float(v) if k == 'g' else v
            self.toast(cq); self.wiz_next(); self.wiz_step(mid); return True
        if data == 'stats' or data.startswith('stats:'):
            self.toast(cq); days = int(data[6:]) if data.startswith('stats:') else 30
            self.show_stats(days, mid if data.startswith('stats:') else None); return True
        if data in ('pause?', 'stop?'):
            self.toast(cq); what = 'Пауза' if data == 'pause?' else 'Остановить печать совсем'
            self.api('editMessageReplyMarkup', {'chat_id': self.chat, 'message_id': mid, 'reply_markup': {
                'inline_keyboard': [[btn(f'Да: {what.lower()}', data[:-1] + '!', 'danger'), btn('Нет', 'card')]]}})
            return True
        if data in ('pause!', 'stop!'):
            cmd = data[:-1]
            want = {'pause': 'PAUSE', 'stop': ('FAILED', 'IDLE', 'FINISH')}[cmd]
            self.log('Telegram: нажато', cmd)
            self.w.client.publish(f'device/{self.w.sn}/request',
                                  json.dumps({'print': {'sequence_id': '0', 'command': cmd, 'param': ''}}))
            for _ in range(20):
                time.sleep(1)
                if self.w.state.get('gcode_state') in want: break
            gs = self.w.state.get('gcode_state'); ok = gs in want
            self.toast(cq, ('Пауза' if cmd == 'pause' else 'Остановлено') if ok else f'Не получилось: {gs}', not ok)
            self.card = mid; self.card_text = None; self.refresh_card(); return True
        self.toast(cq); return True
