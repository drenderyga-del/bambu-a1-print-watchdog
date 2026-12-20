import json, os, re, secrets, shutil, socket, ssl, struct, subprocess, sys, threading, time
from datetime import datetime
import paho.mqtt.client as mqtt
import filament, bot_ui, inspection, print_history, spool_choice
from delivery import Delivery

HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, 'config.json')
with open(CONFIG if os.path.exists(CONFIG) else os.path.join(HERE, 'config.example.json')) as f:
    CFG = json.load(f)
FRAMES = os.path.join(HERE, 'frames'); os.makedirs(FRAMES, exist_ok=True)
JOB_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.job.json')
CONF = os.path.expanduser('~/Library/Application Support/BambuStudio/BambuStudio.conf')
FRAME_EVERY = CFG.get('frame_every_s', 90)
KEEP_FRAMES = CFG.get('keep_frames', 200)


def log(*a):
    print(datetime.now().strftime('%H:%M:%S'), *a, flush=True)


def creds():
    p = os.path.join(HERE, 'printer.json')
    pj = json.load(open(p)) if os.path.exists(p) else {}
    sn, code = pj.get('serial'), pj.get('access_code')
    if not (sn and code):
        t = open(CONF).read(); t = t[:t.rfind('}') + 1]
        sn2, code2 = next(iter(json.loads(t)['access_code'].items()))
        sn, code = sn or sn2, code or code2
    return sn, code


def port_open(ip, port, timeout=1):
    try:
        socket.create_connection((ip, port), timeout).close(); return True
    except OSError:
        return False


def find_ip():
    ip = CFG.get('ip')
    for _ in range(3):
        if ip and port_open(ip, 8883, 4):
            return ip
        time.sleep(2)
    out = subprocess.run(['arp', '-a'], capture_output=True, text=True).stdout
    for tok in out.split():
        cand = tok.strip('()')
        if cand.count('.') == 3 and cand[0].isdigit() and port_open(cand, 8883):
            log('принтер найден на', cand); return cand
    raise SystemExit('принтер не найден в сети')


TG_FILE = os.path.join(HERE, 'telegram.json')


CONTROL_FROM = {'pause': 'RUNNING', 'resume': 'PAUSE', 'stop': 'PAUSE'}
CONTROL_TO = {'pause': ('PAUSE',), 'resume': ('RUNNING',), 'stop': ('FAILED', 'IDLE', 'FINISH')}
STALE_CONTROL = 'Печать или её состояние изменились. Откройте /status.'


def tg_api(method, data, timeout=20):
    import urllib.request
    with open(TG_FILE) as f: tg = json.load(f)
    req = urllib.request.Request(f'https://api.telegram.org/bot{tg["token"]}/{method}', json.dumps(data).encode(),
                                 {'Content-Type': 'application/json'})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


OUTBOX = None


def telegram(text, photo=None, buttons=None, *, strict=False):
    import urllib.request, uuid
    try:
        with open(TG_FILE) as f: tg = json.load(f)
    except (OSError, ValueError):
        if strict: raise
        return
    if not tg.get('chat_id'):
        if strict: raise RuntimeError('Нет чата Telegram')
        return
    base = f'https://api.telegram.org/bot{tg["token"]}/'
    try:
        jpeg = None
        if isinstance(photo, bytes):
            jpeg = photo
        elif photo and os.path.exists(photo):
            captured = os.path.getmtime(photo)
            if time.time() - captured > 180:
                text += f'\n(кадр от {datetime.fromtimestamp(captured):%d.%m %H:%M}, свежий снять не удалось)'
            with open(photo, 'rb') as image: jpeg = image.read()
        if jpeg:
            b = uuid.uuid4().hex
            body = (f'--{b}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{tg["chat_id"]}\r\n'
                    f'--{b}\r\nContent-Disposition: form-data; name="caption"\r\n\r\n{text[:1000]}\r\n'
                    + (f'--{b}\r\nContent-Disposition: form-data; name="reply_markup"\r\n\r\n{json.dumps(buttons)}\r\n' if buttons else '')
                    +
                    f'--{b}\r\nContent-Disposition: form-data; name="photo"; filename="frame.jpg"\r\n'
                    f'Content-Type: image/jpeg\r\n\r\n').encode() + jpeg + f'\r\n--{b}--\r\n'.encode()
            req = urllib.request.Request(base + 'sendPhoto', body, {'Content-Type': f'multipart/form-data; boundary={b}'})
        else:
            req = urllib.request.Request(base + 'sendMessage', json.dumps({'chat_id': tg['chat_id'], 'text': text, **({'reply_markup': buttons} if buttons else {})}).encode(),
                                         {'Content-Type': 'application/json'})
        with urllib.request.urlopen(req, timeout=20) as response:
            if not json.load(response).get('ok'): raise RuntimeError('Telegram не подтвердил доставку')
    except Exception as e:
        if strict: raise
        log('Telegram не отправлен:', type(e).__name__)


def important(text, photo=None, buttons=None):
    if OUTBOX:
        try:
            return OUTBOX.enqueue(text, photo, buttons)
        except OSError as e:
            log('Не удалось сохранить уведомление:', type(e).__name__)
    threading.Thread(target=telegram, args=(text, photo, buttons), daemon=True).start()


def notify(title, text, photo=None, buttons=None):
    log('УВЕДОМЛЕНИЕ:', title, '-', text)
    head = title if title[:1] and not title[:1].isalnum() else f'🖨 {title}'
    important(f'{head}\n{text}', photo, buttons)
    local_notice(title, text)


def local_notice(title, text):
    s = lambda x: x.replace('\\', '\\\\').replace('"', '\\"')
    try:
        subprocess.run(['osascript', '-e',
                        f'display notification "{s(text)}" with title "{s(title)}" sound name "Submarine"'], timeout=5)
    except (OSError, subprocess.TimeoutExpired):
        log('Локальное уведомление недоступно')


_HMS = None
TOPICS = [(r'закончил|пуст|run ?out', '🧵 Закончился пластик на катушке.',
           'Вставьте новую катушку, заправьте пруток и нажмите «Продолжить».'),
          (r'запута|застрял|заклин|tangl|stuck', '🧶 Пруток запутался или застрял на катушке.',
           'Распутайте пруток, проверьте, что катушка крутится, и нажмите «Продолжить».'),
          (r'экструз|выдавлен|засор|clog', '💧 Пластик плохо выходит из сопла.',
           'Проверьте сопло и подачу прутка, потом нажмите «Продолжить».')]


def hms_text(code):
    global _HMS
    if _HMS is None:
        _HMS = {}
        dirs = ['/Applications/BambuStudio.app/Contents/Resources/hms',
                os.path.expanduser('~/Library/Application Support/BambuStudio/hms/local'),
                os.path.expanduser('~/Library/Application Support/BambuStudio/hms/cloud')]
        order = [f'hms_{l}_{m}.json' for l in ('en', 'ru') for m in ('093', '22E', '039', '26A')]
        for name in order:
            for d in dirs:
                try:
                    data = json.load(open(os.path.join(d, name))).get('data', {})
                except (OSError, ValueError):
                    continue
                for sect in data.values():
                    for arr in (sect.values() if isinstance(sect, dict) else []):
                        for e in arr if isinstance(arr, list) else []:
                            if e.get('ecode') and e.get('intro'): _HMS[e['ecode'].upper()] = e['intro']
    return _HMS.get(code.upper())


def fmt_code(code):
    return '-'.join(code[i:i + 4] for i in range(0, len(code), 4))


def restart():
    if not os.environ.get('MONITOR_SUPERVISED'):
        subprocess.Popen(['/bin/bash', os.path.join(HERE, 'run.sh')], start_new_session=True,
                         stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    os._exit(75)


def ping_ok(ip):
    return subprocess.run(['ping', '-c', '2', '-t', '4', ip], capture_output=True).returncode == 0


def grab_frame(ip, code):
    ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
    s = ctx.wrap_socket(socket.create_connection((ip, 6000), 10), server_hostname=ip)
    try:
        s.sendall(struct.pack('<IIII', 0x40, 0x3000, 0, 0) + b'bblp'.ljust(32, b'\0') + code.encode().ljust(32, b'\0'))
        def rx(n):
            b = b''
            while len(b) < n:
                c = s.recv(n - len(b))
                if not c: raise IOError('камера закрыла соединение')
                b += c
            return b
        size = struct.unpack('<I', rx(16)[:4])[0]
        img = rx(size)
    finally:
        s.close()
    if img[:2] != b'\xff\xd8': raise IOError('не JPEG')
    return img


FRAME_LOCK = threading.Lock()


def save_frame(img):
    with FRAME_LOCK:
        raw = os.path.join(FRAMES, 'raw.jpg')
        with open(raw, 'wb') as f: f.write(img)
        stamp = os.path.join(FRAMES, datetime.now().strftime('%Y%m%d_%H%M%S_%f') + '.jpg')
        subprocess.run(['sips', '--resampleWidth', '1024', raw, '--out', stamp], capture_output=True, check=True)
        latest = os.path.join(FRAMES, 'latest.jpg')
        shutil.copyfile(stamp, latest + '.tmp')
        os.replace(latest + '.tmp', latest)
        old = sorted(f for f in os.listdir(FRAMES) if re.fullmatch(r'20\d{6}_\d{6}(?:_\d{6})?\.jpg', f))
        for f in old[:-max(1, KEEP_FRAMES)]:
            os.remove(os.path.join(FRAMES, f))
        return stamp


PROJECTS = os.path.dirname(HERE)
REF = os.path.join(FRAMES, 'reference.png')


def find_reference(subtask):
    import glob, re, zipfile
    best = None
    for f in glob.glob(os.path.join(PROJECTS, '*', '*.3mf')):
        stem = os.path.basename(f)[:-4]
        if subtask == stem or subtask.startswith(stem + '_'):
            if not best or len(stem) > len(best[1]): best = (f, stem)
    if not best: return None, ''
    f, stem = best
    plate_name = subtask[len(stem) + 1:]
    try:
        with zipfile.ZipFile(f) as z:
            cfg = z.read('Metadata/model_settings.config').decode()
            ids = dict((n, i) for i, n in re.findall(
                r'plater_id" value="(\d+)"/>\s*<metadata key="plater_name" value="([^"]*)"', cfg))
            m = re.fullmatch(r'plate_(\d+)', plate_name)
            pid = ids.get(plate_name) or (m.group(1) if m else '1')
            open(REF, 'wb').write(z.read(f'Metadata/plate_{pid}.png'))
            info = json.loads(z.read(f'Metadata/plate_{pid}.json'))
            ps = json.loads(z.read('Metadata/project_settings.config')) if 'Metadata/project_settings.config' in z.namelist() else {}
        objs = ', '.join(o['name'] for o in info.get('bbox_objects', []))
        sup = ps.get('enable_support') == '1' or 'key="enable_support" value="1"' in cfg
        extra = (f'. В файле ВКЛЮЧЕНЫ ПОДДЕРЖКИ ({ps.get("support_type", "tree")}): на превью их нет, а на столе под деталью/нависаниями '
                 f'будут деревья, зигзаги, частокол, «бахрома» — это норма') if sup else ''
        return REF, f'проект {stem}, стол «{plate_name or pid}», объекты: {objs}{extra}'
    except Exception as e:
        log('превью не найдено:', e); return None, ''


CONFIRMED = os.path.join(HERE, 'confirmed.json')


def codex_error(r):
    errs = [l for l in (r.stderr + r.stdout).splitlines() if l.startswith('ERROR:')]
    return errs[-1][7:] if errs else f'код {r.returncode}'


def ai_check(path, st, ref, ref_desc, ok_frame=None, first=None, effort='low', prev=None):
    out = os.path.join(HERE, f'.verdict_{os.getpid()}_{threading.get_ident()}.json')
    if os.path.exists(out): os.remove(out)
    with open(os.path.join(HERE, 'prompt.txt')) as f: prompt = f.read()
    prog = (f"\nПрогресс: {st.get('mc_percent')}%, слой {st.get('layer_num')} из {st.get('total_layer_num')}"
            f" — деталь сейчас примерно на {st.get('layer_num', 0) * 100 // max(st.get('total_layer_num') or 1, 1)}% своей высоты.")
    imgs = ['-i', path]; n = 1
    if ref:
        imgs += ['-i', ref]; n += 1
        prompt += (f"\nПервая картинка — кадр с камеры. Вторая — превью из слайсера ({ref_desc}), только чтобы ты знал, "
                   f"какой формы модель; на столе её недопечатанный низ. Отличия от превью сами по себе — не сбой.")
    if ok_frame:
        imgs += ['-i', ok_frame['frame']]; n += 1
        prompt += (f"\nКартинка №{n} — кадр этой же печати на слое {ok_frame['layer']}: тогда сторож заподозрил сбой "
                   f"(«{ok_frame['reason']}»), человек подошёл, проверил, всё нормально, печать продолжена. "
                   f"То, что было на том кадре, — норма для этой детали (в т.ч. отличие от превью). "
                   f"suspect/fail ставь только если по сравнению с ним появилось что-то НОВОЕ: нити, сдвиг, падение, ком.")
    if prev:
        imgs += ['-i', prev[0]]; n += 1
        prompt += (f"\nКартинка №{n} — кадр этой же печати {prev[1]} мин назад, тогда всё было нормально. Сравни с ним "
                   f"свежий кадр (картинка №1): если деталь, которая там стояла, исчезла, упала, сдвинулась по столу "
                   f"или на её месте комок/нити — fail. Если деталь на месте и просто стала выше — ok.")
    if first:
        imgs += ['-i', first[0]]; n += 1
        prompt += inspection.review_prompt(n)
    prompt += prog
    model = CFG.get('ai_review_model', inspection.REVIEW_MODEL) if first else CFG.get('ai_model', 'gpt-6-luna')
    schema = 'review_schema.json' if first else 'verdict_schema.json'
    cmd = ['codex', 'exec', '-m', model, '-c', f'model_reasoning_effort={effort}',
           '--ephemeral', '--skip-git-repo-check', '--ignore-rules', '-s', 'read-only', '-C', '/tmp',
           '--output-schema', os.path.join(HERE, schema), '-o', out] + imgs + ['--', prompt]
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=240)
    try:
        if r.returncode or not os.path.exists(out): raise RuntimeError(codex_error(r))
        with open(out) as f: return inspection.decode(json.load(f), bool(first))
    finally:
        if os.path.exists(out): os.remove(out)


HELP = """Что умею:
/status — статус печати
/photo — фото стола сейчас
/spools — катушки и сколько осталось
/stats [дней] — расход филамента (по умолчанию 30 дней)
/add PLA 68724D 750 Зелёная — добавить катушку (тип, цвет HEX, осталось г, название)
/left 2 430 — у катушки #2 осталось 430 г (после взвешивания)
/use 2 — на принтер поставлена катушка #2
/empty 2 — катушка закончилась · /archive — архив · /restore 2 430 — вернуть
/price 2 1490 1000 — цена и масса · /estimate 125 — расчёт на 125 г
/profile 2 — профиль · /flow 2 0,98 — Flow Ratio · /k 2 0,02 — запись K для справки
/del 2 — убрать катушку
Остальное — пиши обычным текстом, отвечу через Codex."""


class Watch:
    KEYS = ['gcode_state', 'subtask_name', 'mc_percent', 'mc_remaining_time', 'layer_num', 'total_layer_num',
            'nozzle_temper', 'nozzle_target_temper', 'bed_temper', 'bed_target_temper', 'print_error', 'hms', 'vt_tray']

    def __init__(self):
        self.sn, self.code = creds()
        self.ip = find_ip()
        self.state = {}; self.prev_state = None; self.prev_err = 0; self.prev_hms = '[]'; self.prev_codes = set(); self.seeded = False
        self.inc = None; self.inc_lock = threading.Lock(); self.ok_hist = []
        for f in os.listdir(FRAMES):
            if f.startswith('ok_'): os.remove(os.path.join(FRAMES, f))
        self.lock = threading.RLock()
        self.control_id = self.previous_control_id = None
        self.report_at = None
        self.pending_until = 0
        self.ai_fails = 0
        self.ai_issue = None
        self.good_count = 0
        self.attention = False
        self.reviewing = False
        self.last_review_warning = None
        self.own_pause = None
        self.last_ai = 0
        self.job = None
        try:
            with open(JOB_FILE) as f: self.job = json.load(f)
        except (OSError, ValueError):
            pass
        try:
            self.ui = bot_ui.UI(self, log, telegram)
        except Exception as e:
            log('интерфейс бота не загружен:', e); self.ui = None

    def on_connect(self, c, u, f, rc, p=None):
        with self.lock:
            self.control_id = self.previous_control_id = self.report_at = None
        log('MQTT подключено', rc)
        c.subscribe(f'device/{self.sn}/report')
        c.publish(f'device/{self.sn}/request', json.dumps({'pushing': {'sequence_id': '0', 'command': 'pushall'}}))

    def on_message(self, c, u, m):
        try:
            d = json.loads(m.payload).get('print', {})
        except ValueError:
            return
        update = {k: v for k, v in d.items() if k in self.KEYS}
        if not update: return
        with self.lock:
            old_name = self.state.get('subtask_name', '')
            self.state.update(update)
            now = time.monotonic()
            if self.report_at is not None and now - self.report_at > 60:
                self.control_id = self.previous_control_id = None
                if 'gcode_state' not in update:
                    c.publish(f'device/{self.sn}/request', json.dumps({'pushing': {'sequence_id': '0', 'command': 'pushall'}}))
            self.report_at = now
            self.state['updated'] = datetime.now().isoformat(timespec='seconds')
            st = self.state
            name = st.get('subtask_name', '')
            gs = st.get('gcode_state')
            if ('gcode_state' in update or self.control_id) and (
                    not self.control_id or gs != self.prev_state or name != old_name):
                self.previous_control_id = self.control_id if name == old_name or not name else None
                self.control_id = secrets.token_hex(8)
                self.pending_until = 0
            if name != old_name or gs != self.prev_state:
                self.good_count = 0
                self.attention = False
                self.last_review_warning = None
            if name != old_name:
                self.own_pause = None
            if gs and (gs != self.prev_state or (name and name != old_name and gs in ('RUNNING', 'PREPARE'))):
                mine = gs == 'PAUSE' and self.own_pause is not None
                if self.prev_state == 'PAUSE' and gs == 'RUNNING' and self.own_pause:
                    f, layer, reason = self.own_pause
                    with open(CONFIRMED, 'w') as out:
                        json.dump({'subtask': name, 'start': (self.job or {}).get('start'),
                                   'frame': f, 'layer': layer, 'reason': reason}, out, ensure_ascii=False)
                    self.own_pause = None; self.last_ai = time.time()
                    log('продолжено человеком — кадр', f, 'считаю нормой')
                if gs in ('FAILED', 'FINISH', 'IDLE'): self.own_pause = None
                if gs in ('PREPARE', 'RUNNING') and name and (not self.job or self.job['task'] != name or self.job['done']):
                    self.last_ai = 0
                    self.job = job = {'task': name, 'print_id': secrets.token_hex(16), 'events': [], 'pct': 0, 'done': False, 'grams': None,
                                      'start': datetime.now().isoformat(timespec='seconds')}
                    job['check_external'] = True
                    self.check_external(fresh='vt_tray' in update)
                    self.save_job()
                    threading.Thread(target=self.fetch_weight, args=(job,), daemon=True).start()
                    if self.ui and self.prev_state is not None:
                        threading.Thread(target=self.start_card, args=(job,), daemon=True).start()
                if (gs in ('FINISH', 'FAILED', 'IDLE') and self.job and not self.job['done']
                        and (self.prev_state is not None or self.job['task'] == name)):
                    ident = self.job.setdefault('print_id', secrets.token_hex(16))
                    self.job['done'] = True; self.save_job()
                    fin = gs == 'FINISH'
                    txt = filament.record(self.job['task'], self.job['grams'] or filament.plate_grams(self.job['task']),
                                          100 if fin else self.job['pct'], fin, st.get('vt_tray'), print_id=ident)
                    usage = None
                    if fin:
                        try: usage = filament.finished_usage(ident)
                        except (OSError, ValueError, KeyError) as e: log('Нет сводки расхода:', type(e).__name__)
                    try: print_history.finish(HERE, self.job, gs, usage)
                    except (OSError, ValueError) as e: log('Не удалось сохранить сведения о печати:', type(e).__name__)
                    log('филамент:', txt)
                    if fin:
                        self.incident(state=gs)
                    elif gs == 'FAILED' and self.prev_state is not None:
                        self.incident(extra=f'🧵 {txt}')
                    else: important(f'🧵 {self.job["task"]}: {txt}')
                if gs == 'PAUSE':
                    self.event('Автопауза · ' + self.own_pause[2] if mine else 'Пауза принтера')
                if self.prev_state is not None and gs in ('PAUSE', 'FAILED') and not mine:
                    self.incident(state=gs)
                log('состояние', self.prev_state, '->', gs)
                self.prev_state = gs
            if 'vt_tray' in update and gs in ('RUNNING', 'PREPARE', 'PAUSE'):
                self.check_external()
            if self.job and not self.job['done'] and gs in ('RUNNING', 'PAUSE'):
                p = max(self.job['pct'], st.get('mc_percent') or 0)
                if p != self.job['pct']: self.job['pct'] = p; self.save_job()
            err = st.get('print_error', 0)
            if not self.seeded:
                self.seeded = True; self.prev_err = err
                self.prev_codes = {f'{h.get("attr", 0):08X}{h.get("code", 0):08X}' for h in st.get('hms', [])}
            if err and err != self.prev_err:
                c = f'{err:08X}'; self.incident(line=f'{hms_text(c) or "ошибка принтера"} ({fmt_code(c)})')
            self.prev_err = err
            codes = {f'{h.get("attr", 0):08X}{h.get("code", 0):08X}' for h in st.get('hms', [])}
            for c in sorted(codes - self.prev_codes):
                self.incident(line=f'{hms_text(c) or "предупреждение принтера"} ({fmt_code(c)})')
            self.prev_codes = codes
            # The CLI can read the status concurrently with every MQTT update.
            status = os.path.join(HERE, 'status.json')
            tmp = status + '.tmp'
            try:
                with open(tmp, 'w') as f:
                    json.dump(st, f, ensure_ascii=False, indent=1)
                os.replace(tmp, status)
            except OSError:
                try: os.remove(tmp)
                except OSError: pass
                raise

    def control_error(self, command, control_id):
        if (not control_id or control_id != self.control_id or command not in CONTROL_FROM
                or self.state.get('gcode_state') != CONTROL_FROM[command]):
            return STALE_CONTROL
        if not self.client.is_connected() or self.report_at is None or time.monotonic() - self.report_at > 60:
            return 'Нет свежих данных от принтера. Проверьте связь и откройте /status.'
        if time.monotonic() < self.pending_until:
            return 'Команда уже отправлена. Жду ответа принтера.'

    def send_control(self, command, control_id, own_pause=None):
        with self.lock:
            error = self.control_error(command, control_id)
            if error: return error
            result = self.client.publish(f'device/{self.sn}/request',
                                         json.dumps({'print': {'sequence_id': '0', 'command': command, 'param': ''}}))
            if result.rc != mqtt.MQTT_ERR_SUCCESS: return 'Не удалось передать команду принтеру.'
            self.pending_until = time.monotonic() + 20
            if own_pause: self.own_pause = own_pause

    def wait_control(self, command, control_id):
        for _ in range(20):
            time.sleep(1)
            with self.lock:
                if self.control_id != control_id:
                    return self.previous_control_id == control_id and self.state.get('gcode_state') in CONTROL_TO[command]
        return False

    def pause(self, verdict, reason, control_id, source):
        if control_id != self.control_id: return
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        frame = os.path.join(FRAMES, f'PAUSE_{stamp}.jpg')
        shutil.copyfile(source, frame)
        auto = CFG.get('auto_pause', True)
        st = dict(self.state)
        ok = False
        if auto:
            own = (frame, st.get('layer_num'), reason)
            error = self.send_control('pause', control_id, own)
            if error == STALE_CONTROL: return
            if error:
                log('пауза не отправлена:', error)
            else:
                log('ОТПРАВЛЕНА ПАУЗА:', verdict, reason)
                ok = self.wait_control('pause', control_id)
                with self.lock:
                    if self.own_pause != own: return
                    if not ok: self.own_pause = None
                    paused_id = self.control_id
        rejected = any(h.get('attr') == 0x05000400 and h.get('code') == 0x00010007 for h in self.state.get('hms', []))
        title = ('⏸ Сторож поставил паузу' if ok else
                 '❗️ Принтер отклонил паузу (нужен Developer Mode), остановите сами' if auto and rejected else
                 '❗️ Не удалось поставить паузу' if auto else '⚠️ Похоже на сбой')
        action = 'Если всё в порядке, нажмите «Продолжить».' if ok else 'Проверьте принтер.'
        notify(title, f'{st.get("subtask_name") or ""} · {st.get("mc_percent")}%, слой {st.get("layer_num")}/'
               f'{st.get("total_layer_num")}\n\nCodex: {reason}\n\n{action}',
               frame, bot_ui.pause_keyboard(paused_id) if ok else None)

    def incident(self, line=None, state=None, extra=None):
        if line: self.event(line)
        with self.inc_lock:
            if not self.inc: self.inc = {'lines': [], 'state': None, 'timer': None}
            if line and line not in self.inc['lines']: self.inc['lines'].append(line)
            if state:
                self.inc['state'] = state
                self.inc['snapshot'] = dict(self.state)
                if state in ('FINISH', 'FAILED'): self.inc['print_id'] = (self.job or {}).get('print_id')
            if extra: self.inc['extra'] = extra
            if state or 'control_id' not in self.inc: self.inc['control_id'] = self.control_id
            if self.inc['timer']: self.inc['timer'].cancel()
            self.inc['timer'] = threading.Timer(8, self.flush_incident); self.inc['timer'].daemon = True
            self.inc['timer'].start()

    def flush_incident(self):
        with self.inc_lock:
            inc, self.inc = self.inc, None
        if not inc: return
        st = inc.get('snapshot', self.state); gs = inc['state'] or st.get('gcode_state')
        if inc['state'] == 'PAUSE' and inc['control_id'] != self.control_id: return
        name = st.get('subtask_name') or ''; pct = st.get('mc_percent') or 0
        head = {'PAUSE': '⏸ Принтер на паузе', 'FAILED': '⛔️ Печать остановлена',
                'FINISH': '✅ Печать готова'}.get(inc['state'] or '', '⚠️ Принтер сообщает о проблеме')
        sub = name if inc['state'] == 'FINISH' else f'{name} · {pct}%, слой {st.get("layer_num")}/{st.get("total_layer_num")}'
        lines, codes, hints = [], [], []
        for l in inc['lines']:
            m = re.match(r'(.*) \(([0-9A-F-]+)\)$', l)
            text, code = (m.group(1), m.group(2)) if m else (l, None)
            if code: codes.append(code)
            topic = next((t for t in TOPICS if re.search(t[0], text, re.I)), None)
            if topic:
                if topic[1] not in lines: lines.append(topic[1]); hints.append(topic[2])
            elif text not in lines and not (hints and code):
                lines.append(text)
        body = sub + ('\n\n' + '\n'.join(lines) if lines else '')
        if gs == 'PAUSE' and (hints or lines):
            body += '\n\n' + (hints[0] if hints else 'Посмотрите на принтер, поправьте и нажмите «Продолжить».')
        if inc.get('extra'): body += '\n\n' + inc['extra']
        if codes: body += f'\n\nкод {", ".join(codes)}'
        kb = bot_ui.pause_keyboard(inc['control_id']) if gs == 'PAUSE' and inc['control_id'] else None
        photo = None
        if gs in ('RUNNING', 'PAUSE', 'PREPARE', 'FINISH', 'FAILED') and inc['control_id'] == self.control_id:
            try:
                photo = save_frame(grab_frame(self.ip, self.code))
                if inc['control_id'] != self.control_id: photo = None
            except Exception as e:
                log('свежий кадр для уведомления не получен:', e)
                body += '\n\nСвежий кадр получить не удалось.'
        if photo and inc.get('print_id'):
            try: print_history.save_photo(HERE, inc['print_id'], photo, int(CFG.get('history_photos', 100)))
            except (OSError, ValueError) as e: log('Не удалось сохранить фото истории:', type(e).__name__)
        if inc['state'] == 'FINISH' and not inc['lines']:
            # Archiving the photo and alerting the Mac are independent of Telegram.
            result = print_history.details(HERE, inc.get('print_id'))
            body = bot_ui.finish_text(name, result)
            if self.ui and result.get('state') == 'FINISH':
                # Use the archived job even if a new print started during aggregation.
                important(*self.ui.finish_notification(name, result))
                local_notice(head, body)
                try: self.ui.finish_card(inc.get('print_id'))
                except Exception as e: log('Не удалось обновить карточку:', type(e).__name__)
                return
        notify(head, body, photo, kb)

    def start_card(self, job):
        time.sleep(20)
        if self.job is job and not job['done'] and self.ui:
            self.ui.send_card()

    def notify_fresh(self, title, text, buttons=None):
        def go():
            try:
                save_frame(grab_frame(self.ip, self.code))
            except Exception as e:
                log('свежий кадр для уведомления не получен:', e)
            notify(title, text, os.path.join(FRAMES, 'latest.jpg'), buttons)
        threading.Thread(target=go, daemon=True).start()

    def save_job(self):
        with self.lock:
            try:
                with open(JOB_FILE + '.tmp', 'w') as f: json.dump(self.job, f, ensure_ascii=False)
                os.replace(JOB_FILE + '.tmp', JOB_FILE)
            except (OSError, TypeError) as e:
                log('Запись задания не удалась:', type(e).__name__)

    def check_external(self, fresh=True):
        job = self.job
        if not job or job['done'] or not job.get('check_external'): return
        tray = self.state.get('vt_tray')
        if not filament.external(tray): return
        # The tray may only be reported on changes. Recheck a cached
        # match with the first fresh report unless already awaiting a reply.
        try:
            warning = filament.check_default(tray)
        except OSError as e:
            log('Не удалось проверить катушку:', type(e).__name__)
            return
        if fresh or warning:
            job.pop('check_external', None)
            self.save_job()
        if warning:
            warning += '\n' + spool_choice.suggestion(filament.load(), tray)
            self.event(warning)
            important('🧵 ' + warning)

    def fetch_weight(self, job):
        plate = filament.plate_info(job['task']) or {}
        grams = filament.job_grams(job['task'], plate)
        with self.lock:
            if self.job is not job or job['done']: return
            job['grams'] = grams
            if job.get('check_external'):
                db = filament.load()
                if db['spools'] and not filament.active(db):
                    tray = spool_choice.plate_tray(plate)
                    message = 'Какая катушка установлена? До выбора расход останется без привязки.'
                    if tray: message += ' Подсказка по файлу печати.'
                    message += '\n' + spool_choice.suggestion(db, tray)
                    job.pop('check_external', None)
                    self.event(message)
                    important('🧵 ' + message)
            self.save_job()
        log('вес печати:', grams, 'г')
        self.check_supply()

    def event(self, text):
        with self.lock:
            if not self.job or self.job['done']: return
            events = self.job.setdefault('events', [])
            events.append(f'{datetime.now():%H:%M} · {text[:240]}')
            del events[:-30]
            self.save_job()

    def supply(self):
        with self.lock:
            st, job = self.state, self.job
            if (not job or job['done'] or not job.get('grams') or job['task'] != st.get('subtask_name')
                    or st.get('gcode_state') not in ('PREPARE', 'PAUSE', 'RUNNING')): return None
            sp = filament.active(filament.load(), st.get('vt_tray'))
            if not sp: return None
            pct = job.get('pct') or 0
            estimate = filament.forecast(sp, job['task'], job['grams'], pct, st.get('mc_remaining_time'))
            return dict(estimate, spool=sp)

    def check_supply(self):
        with self.lock:
            est = self.supply()
            if not est: return
            sp = est['spool']
            if not est['deficit_g']:
                if self.job.pop('warned_spool', None) is not None: self.save_job()
                return
            if self.job.get('warned_spool') == sp['id']: return
            self.job['warned_spool'] = sp['id']
            text = (f"{sp.get('name') or sp['type']} · осталось ~{est['left_g']:.0f} г, "
                    f"до конца нужно ~{est['need_g']:.0f} г. Не хватит ~{est['deficit_g']:.0f} г.")
            if est['minutes_to_empty'] is not None and self.state.get('gcode_state') == 'RUNNING':
                text += f"\nПри текущем темпе пластик закончится примерно через {round(est['minutes_to_empty'])} мин."
            self.event(text)
        notify('🧵 Приготовьте следующую катушку', text, None,
               {'inline_keyboard': [[bot_ui.btn('Мои катушки', 'spools+')]]})

    def can_restart(self):
        f = os.path.join(HERE, '.last_restart')
        if os.path.exists(f) and time.time() - os.path.getmtime(f) < 600: return False
        open(f, 'w').close(); return True

    def last_verdict(self):
        try:
            with open(os.path.join(HERE, 'verdicts.log'), 'rb') as f:
                size = f.seek(0, os.SEEK_END)
                f.seek(max(0, size - 8192))
                line = f.read().splitlines()[-1].decode()
            stamp, verdict, reason = line.split('\t', 2)
            start = (self.job or {}).get('start')
            when = datetime.fromisoformat(stamp)
            if start and when < datetime.fromisoformat(start): return None
            return stamp, verdict, reason
        except (OSError, IndexError, ValueError):
            return None

    def status_text(self):
        st = self.state; gs = st.get('gcode_state') or '?'
        t = [f'Принтер: {gs}']
        if gs in ('RUNNING', 'PAUSE', 'PREPARE'):
            rem = st.get('mc_remaining_time') or 0
            end = datetime.fromtimestamp(time.time() + rem * 60).strftime('%H:%M')
            t += [f'{st.get("subtask_name")}',
                  f'{st.get("mc_percent")}%, слой {st.get("layer_num")}/{st.get("total_layer_num")}, '
                  f'осталось {rem // 60} ч {rem % 60} мин (до ~{end})',
                  f'сопло {st.get("nozzle_temper", 0):.0f}°, стол {st.get("bed_temper", 0):.0f}°']
            g = self.job and self.job.get('grams')
            if g: t.append(f'на эту печать ~{g:.0f} г, израсходовано ~{g * (st.get("mc_percent") or 0) / 100:.0f} г')
        last = self.last_verdict()
        if self.ai_issue and gs == 'RUNNING':
            t.append('⚠️ ' + self.ai_issue)
        elif last:
            when = last[0][11:16] if last[0][:10] == f'{datetime.now():%Y-%m-%d}' else last[0][5:16]
            t.append(f'Codex (последняя проверка {when}): {last[1]} — {last[2]}')
        sp = filament.active(filament.load(), st.get('vt_tray'))
        t.append('Катушка: ' + (f'{filament.label(sp)}, ~{max(sp["remaining_g"], 0):.0f} г' if sp else 'не выбрана (/spools)'))
        return '\n'.join(t)

    def photo(self):
        out = os.path.join(FRAMES, 'bed_now.jpg')
        try:
            img = grab_frame(self.ip, self.code)
        except OSError as e:
            raise RuntimeError('камера не отвечает' + (' (принтер в сети — сторож перезапустится сам в течение 3 мин)'
                                                       if ping_ok(self.ip) else ', принтер не в сети (выключен?)')) from e
        with open(out, 'wb') as f: f.write(img)
        small = os.path.join(FRAMES, 'bed_now_small.jpg')
        try:
            subprocess.run(['sips', '--resampleWidth', '1280', out, '--out', small], capture_output=True, check=True)
        except subprocess.CalledProcessError as e:
            raise RuntimeError('Не получилось обработать фото. Попробуйте ещё раз.') from e
        return small

    def ask_codex(self, q):
        out = os.path.join(HERE, '.answer.txt')
        if os.path.exists(out): os.remove(out)
        ctx = (f'Ты помощник у 3D-принтера Bambu A1 (без AMS, одна внешняя катушка). Отвечай по-русски, коротко, '
               f'только по данным ниже; если данных нет — так и скажи. Ты не можешь менять катушки и не подтверждай смену. Секретов (коды, токены) не знаешь и не выдумываешь.\n'
               f'Сейчас {datetime.now():%Y-%m-%d %H:%M}.\n\nСТАТУС:\n{self.status_text()}\n\n'
               f'КАТУШКИ:\n{filament.spools_text(self.state.get("vt_tray"))}\n\nРАСХОД:\n{filament.stats_text(30)}\n\n'
               f'ВОПРОС: {q}')
        r = subprocess.run(['codex', 'exec', '-m', CFG.get('ai_model', 'gpt-6-luna'), '-c', 'model_reasoning_effort=low',
                        '--ephemeral', '--skip-git-repo-check', '--ignore-rules', '-s', 'read-only', '-C', '/tmp',
                        '-o', out, '--', ctx], stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=180)
        if not os.path.exists(out): return 'Codex не ответил: ' + codex_error(r)
        return open(out).read().strip() or 'Codex не ответил'

    def handle_text(self, text):
        if self.ui and self.ui.on_text(text): return
        with self.lock:
            reply = spool_choice.inventory_command(text, self.state, self.job)
        if reply is not None:
            telegram(reply)
            if self.ui: self.ui.refresh_card()
            return
        request = spool_choice.parse(text)
        if request:
            with self.lock:
                message, sid = spool_choice.choose(request, self.state, self.job)
                if sid is not None:
                    if self.job and not self.job.get('done'):
                        self.job.pop('check_external', None)
                    self.event(message)
                    log('Катушка по сообщению: №', sid)
            telegram(message)
            if sid is not None:
                self.check_supply()
                if self.ui: self.ui.refresh_card()
            return
        t = text.strip(); low = t.lower().split('@')[0]; args = t.split()[1:]
        tray = self.state.get('vt_tray')
        if low in ('/start', '/help', 'помощь'):
            return telegram(HELP)
        if low in ('/status', 'статус'):
            return telegram(self.status_text())
        if low in ('/photo', 'фото'):
            return telegram(self.status_text().split('\n')[0] + f' {self.state.get("mc_percent", "")}%', self.photo())
        if low in ('/spools', 'катушки'):
            return telegram(filament.spools_text(tray))
        if low.startswith('/stats') or low in ('расход', 'статистика'):
            days = int(args[0]) if args and args[0].isdigit() else 30
            return telegram(filament.stats_text(days))
        if low.startswith('/add'):
            if len(args) < 3 or not re.fullmatch(r'#?[0-9a-fA-F]{6}', args[1]) or not re.fullmatch(r'\d+(\.\d+)?', args[2]):
                return telegram('Формат: /add PLA 68724D 750 Зелёная\n(тип, цвет HEX, сколько грамм осталось, название)')
            sid = filament.add(args[0], args[1], float(args[2]), ' '.join(args[3:]))
            return telegram(f'Добавлена катушка #{sid}\n\n' + filament.spools_text(tray))
        cmd = t.split(maxsplit=1)[0].split('@')[0].lower() if t else ''
        if cmd in ('/left', '/use', '/del'):
            d = filament.load(); sp = filament.get(d, args[0]) if args else None
            if not sp: return telegram('Нет такой катушки. Список: /spools')
            if cmd == '/left':
                if len(args) != 2 or not re.fullmatch(r'\d{1,7}([.,]\d+)?', args[1]):
                    return telegram('Формат: /left 2 430 — у катушки #2 осталось 430 г')
                weight = float(args[1].replace(',', '.'))
                with self.lock:
                    task, pct = self.ui.printing() if self.ui else (None, None)
                    if self.job and not self.job.get('done'):
                        task, pct = self.job['task'], self.job['pct']
                    filament.weigh(sp['id'], weight, task, pct, (self.job or {}).get('grams'))
                self.check_supply()
                if not weight:
                    return telegram('После печати катушка уйдёт в архив.' if task else 'Катушка в архиве. Вернуть — /restore НОМЕР ГРАММЫ.')
                return telegram(filament.spools_text(tray))
            elif cmd == '/use':
                with self.lock:
                    d = filament.load()
                    if not filament.get(d, sp['id']): return telegram('Нет такой катушки. Список: /spools')
                    filament.switch(d, sp['id'], *(self.ui.printing() if self.ui else (None, None)), tray=tray)
                    filament.save(d)
                self.check_supply()
                return telegram(filament.spools_text(tray))
            else:
                d['spools'].remove(sp)
                if d.get('active') == sp['id']: d['active'] = None
            filament.save(d); self.check_supply(); return telegram(filament.spools_text(tray))
        telegram('🤔 думаю…')
        return telegram(self.ask_codex(t))

    def tg_loop(self):
        try:
            with open(TG_FILE) as f: chat = str(json.load(f)['chat_id'])
            if self.ui: self.ui.setup()
            threading.Thread(target=self.card_loop, daemon=True).start()
        except Exception as e:
            log('Telegram бот не запущен:', e); return
        offset = None
        while True:
            try:
                q = {'timeout': 50, 'allowed_updates': ['callback_query', 'message', 'widget_query', 'shared_widget_query']}
                if offset: q['offset'] = offset
                for u in tg_api('getUpdates', q, timeout=70).get('result', []):
                    offset = u['update_id'] + 1
                    m = u.get('message')
                    if m and str(m.get('chat', {}).get('id')) == chat and m.get('text'):
                        log('Telegram:', m['text'][:80])
                        def run_cmd(txt=m['text']):
                            try:
                                self.handle_text(txt)
                            except Exception as e:
                                log('Telegram команда:', e); telegram(f'Не получилось: {e}')
                        threading.Thread(target=run_cmd, daemon=True).start()
                        continue
                    wq = u.get('widget_query')
                    if wq and self.ui:
                        def run_wq(wq=wq):
                            try:
                                self.ui.on_widget_query(wq)
                            except Exception as e:
                                log('виджет:', e)
                        threading.Thread(target=run_wq, daemon=True).start(); continue
                    cq = u.get('callback_query')
                    if not cq: continue
                    if self.ui and str(cq.get('message', {}).get('chat', {}).get('id')) == chat:
                        def run_cb(cq=cq):
                            try:
                                return self.ui.on_callback(cq)
                            except Exception as e:
                                log('Telegram кнопка:', e); tg_api('answerCallbackQuery', {'callback_query_id': cq['id'], 'text': f'Ошибка: {e}'})
                                return True
                        threading.Thread(target=run_cb, daemon=True).start()
                    else:
                        tg_api('answerCallbackQuery', {'callback_query_id': cq['id']})
            except Exception as e:
                log('Telegram бот:', e); time.sleep(10)

    def card_loop(self):
        while True:
            time.sleep(60)
            try:
                if self.ui: self.ui.refresh_card()
            except Exception as e:
                log('карточка:', e)

    def ai_failure(self, error):
        self.ai_fails += 1
        limited = 'hit your usage limit' in str(error).lower()
        if self.ai_issue or (not limited and self.ai_fails < 3): return
        why = 'Лимит Codex исчерпан.' if limited else 'Codex не отвечает.'
        self.ai_issue = f'{why} Автопауза недоступна.'
        notify('⚠️ Кадры не проверяются', self.ai_issue + ' Сообщу, когда проверки возобновятся.')

    def ai_success(self):
        self.ai_fails = 0
        if not self.ai_issue: return
        self.ai_issue = None
        note = 'Автопауза включена.' if CFG.get('auto_pause', True) else 'Автопауза выключена в настройках.'
        notify('✅ Кадры снова проверяются', note)

    def check_interval(self):
        return inspection.interval(CFG, self.state, self.good_count, self.attention)

    def review_warning(self, control_id, frame, reason):
        if control_id != self.control_id: return
        self.attention = True
        self.event('Нужен осмотр. ' + reason)
        now = time.monotonic()
        if self.last_review_warning is not None and now - self.last_review_warning < 600: return
        self.last_review_warning = now
        notify('🔎 Проверьте печать', f'{reason}\nПечать продолжается. Для паузы откройте /status.', frame)

    def check_frame(self, current, control_id, sub, start, ref, ref_desc):
        self.last_ai = time.time()
        try:
            okf = None
            try:
                with open(CONFIRMED) as f: okf = json.load(f)
                if (not start or okf.get('start') != start or okf.get('subtask') != sub
                        or not os.path.exists(okf['frame'])): okf = None
            except (OSError, ValueError):
                pass
            hist = []
            for h in self.ok_hist:
                if h[2] == (sub, start) and os.path.exists(h[1]): hist.append(h)
                else:
                    try: os.remove(h[1])
                    except OSError: pass
            old = [h for h in hist if time.time() - h[0] >= 480]
            prev = (old[-1][1], int((time.time() - old[-1][0]) // 60)) if old else None
            v, r = ai_check(current, dict(self.state), ref, ref_desc, okf, prev=prev)
            if control_id != self.control_id: return
            self.good_count = self.good_count + 1 if v == 'ok' else 0
            self.attention = v != 'ok'
            if v == 'ok':
                okp = os.path.join(FRAMES, f'ok_{int(time.time())}.jpg')
                shutil.copyfile(current, okp)
                hist.append((time.time(), okp, (sub, start)))
                keep = hist[-6:]
                for h in hist[:-6]:
                    try: os.remove(h[1])
                    except OSError: pass
                self.ok_hist = keep
            log('Codex:', v, '-', r)
            with open(os.path.join(HERE, 'verdicts.log'), 'a') as out:
                out.write(f'{datetime.now():%Y-%m-%d %H:%M:%S}\t{v}\t{r}\n')
            if v not in ('fail', 'suspect'):
                self.ai_success()
            elif self.state.get('gcode_state') == 'RUNNING':
                first = os.path.join(FRAMES, 'suspect_first.jpg')
                shutil.copyfile(current, first)
                self.reviewing = True
                if control_id != self.control_id: return
                try:
                    second = save_frame(grab_frame(self.ip, self.code))
                except Exception as e:
                    log('кадр для перепроверки не получен:', e)
                    self.review_warning(control_id, first, 'Есть подозрение на брак. Камера не дала второй кадр.')
                    self.last_ai = 0
                    return
                if control_id != self.control_id: return
                model = CFG.get('ai_review_model', inspection.REVIEW_MODEL)
                try:
                    v2, r2 = ai_check(second, dict(self.state), ref, ref_desc, okf, (first,), 'medium', prev)
                except Exception as e:
                    if control_id != self.control_id: return
                    log('недоступна вторая модель', model, type(e).__name__)
                    self.review_warning(control_id, second, f'Есть подозрение на брак. Модель {model} не ответила.')
                    return
                if control_id != self.control_id: return
                self.ai_success()
                self.attention = v2 != 'ok'
                self.event(f'Перепроверка · {model} · {v2} · {r2}')
                log('Codex, перепроверка:', model, v2, '-', r2)
                with open(os.path.join(HERE, 'verdicts.log'), 'a') as out:
                    out.write(f'{datetime.now():%Y-%m-%d %H:%M:%S}\t{v2}\t{model} · {r2}\n')
                if v2 == 'fail' and self.state.get('gcode_state') == 'RUNNING':
                    self.pause(v2, r2, control_id, second)
                elif v2 in ('suspect', 'unclear'):
                    self.review_warning(control_id, second, r2)
        except Exception as e:
            log('проверка кадра не удалась:', e)
            if control_id == self.control_id:
                self.good_count = 0
                self.attention = False
                self.ai_failure(e)
        finally:
            self.reviewing = False

    def run(self):
        global OUTBOX
        if os.path.exists(TG_FILE):
            try:
                OUTBOX = Delivery(os.path.join(HERE, '.outbox'),
                                  lambda *args: telegram(*args, strict=True), log)
                OUTBOX.start()
            except OSError as e:
                log('Очередь недоступна:', type(e).__name__)
        c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2)
        c.username_pw_set('bblp', self.code)
        c.tls_set(cert_reqs=ssl.CERT_NONE); c.tls_insecure_set(True)
        c.on_connect = self.on_connect; c.on_message = self.on_message
        c.reconnect_delay_set(5, 60)
        c.connect_async(self.ip, 8883, 30); c.loop_start()
        self.client = c
        threading.Thread(target=self.tg_loop, daemon=True).start()
        lost_since = None; restarted_flag = os.path.join(HERE, '.restarted')
        if os.path.exists(restarted_flag):
            os.remove(restarted_flag); log('перезапущен после потери связи')
        fails = 0; ref_for = None; ref = None; ref_desc = ''
        while True:
            cycle = time.monotonic()
            if c.is_connected():
                lost_since = None
            else:
                lost_since = lost_since or time.time()
                if time.time() - lost_since > 180 and ping_ok(self.ip) and not port_open(self.ip, 8883, 5):
                    log('принтер пингуется, но сторож до него не достаёт — перезапуск')
                    log('потерял связь с принтером — тихий перезапуск')
                    open(restarted_flag, 'w').close()
                    restart()
            upd = self.state.get('updated')
            if (self.state.get('gcode_state') in ('RUNNING', 'PREPARE') and upd
                    and (datetime.now() - datetime.fromisoformat(upd)).total_seconds() > 300 and self.can_restart()):
                log('принтер молчит с', upd, '— перезапуск')
                log('тихий перезапуск')
                open(restarted_flag, 'w').close()
                restart()
            with self.lock:
                control_id = self.control_id
                running = self.state.get('gcode_state') == 'RUNNING' and bool(control_id)
                sub = self.state.get('subtask_name')
                start = (self.job or {}).get('start')
            self.check_supply()
            if running and (sub, start) != ref_for:
                ref_for = (sub, start)
                ref, ref_desc = find_reference(sub) if sub else (None, '')
                log('превью модели:', ref_desc or 'нет')
            if self.state.get('gcode_state') in ('RUNNING', 'PREPARE', 'PAUSE') or '--always' in sys.argv:
                try:
                    current = save_frame(grab_frame(self.ip, self.code)); fails = 0
                except Exception as e:
                    fails += 1; log('кадр не получен:', e)
                    if fails >= 3 and getattr(e, 'errno', None) == 65 and self.can_restart():
                        log('камера: No route to host, а принтер пингуется — перезапуск')
                        log('камера: тихий перезапуск')
                        open(restarted_flag, 'w').close()
                        restart()
                    if fails == 5 and running: notify('📷 Камера не отвечает', 'Кадры не проверяются, автопаузы нет. Сторож пробует переподключиться.')
                if running and control_id == self.control_id and fails == 0 and time.time() - self.last_ai >= self.check_interval():
                    self.check_frame(current, control_id, sub, start, ref, ref_desc)
            if '--once' in sys.argv:
                time.sleep(3); break
            time.sleep(max(5, FRAME_EVERY - (time.monotonic() - cycle)))
        c.loop_stop()


if __name__ == '__main__':
    Watch().run()
