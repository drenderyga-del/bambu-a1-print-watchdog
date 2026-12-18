import json, os, re, socket, ssl, struct, subprocess, sys, threading, time
from datetime import datetime
import paho.mqtt.client as mqtt
import filament, bot_ui

HERE = os.path.dirname(os.path.abspath(__file__))
CFG = json.load(open(os.path.join(HERE, 'config.json' if os.path.exists(os.path.join(HERE, 'config.json')) else 'config.example.json')))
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


RESUME_KB = {'inline_keyboard': [[{'text': '▶️ Продолжить', 'callback_data': 'resume', 'style': 'success'},
                                  {'text': '⏹ Стоп', 'callback_data': 'stop?', 'style': 'danger'}]]}


def tg_api(method, data, timeout=20):
    import urllib.request
    tg = json.load(open(TG_FILE))
    req = urllib.request.Request(f'https://api.telegram.org/bot{tg["token"]}/{method}', json.dumps(data).encode(),
                                 {'Content-Type': 'application/json'})
    return json.loads(urllib.request.urlopen(req, timeout=timeout).read())


def telegram(text, photo=None, buttons=None):
    import urllib.request, uuid
    try:
        tg = json.load(open(TG_FILE))
    except (OSError, ValueError):
        return
    if not tg.get('chat_id'): return
    base = f'https://api.telegram.org/bot{tg["token"]}/'
    try:
        if photo and os.path.exists(photo) and time.time() - os.path.getmtime(photo) > 180:
            text += f'\n(кадр от {datetime.fromtimestamp(os.path.getmtime(photo)):%d.%m %H:%M}, свежий снять не удалось)'
        if photo and os.path.exists(photo):
            b = uuid.uuid4().hex
            body = (f'--{b}\r\nContent-Disposition: form-data; name="chat_id"\r\n\r\n{tg["chat_id"]}\r\n'
                    f'--{b}\r\nContent-Disposition: form-data; name="caption"\r\n\r\n{text[:1000]}\r\n'
                    + (f'--{b}\r\nContent-Disposition: form-data; name="reply_markup"\r\n\r\n{json.dumps(buttons)}\r\n' if buttons else '')
                    +
                    f'--{b}\r\nContent-Disposition: form-data; name="photo"; filename="frame.jpg"\r\n'
                    f'Content-Type: image/jpeg\r\n\r\n').encode() + open(photo, 'rb').read() + f'\r\n--{b}--\r\n'.encode()
            req = urllib.request.Request(base + 'sendPhoto', body, {'Content-Type': f'multipart/form-data; boundary={b}'})
        else:
            req = urllib.request.Request(base + 'sendMessage', json.dumps({'chat_id': tg['chat_id'], 'text': text, **({'reply_markup': buttons} if buttons else {})}).encode(),
                                         {'Content-Type': 'application/json'})
        urllib.request.urlopen(req, timeout=20).read()
    except Exception as e:
        log('Telegram не отправлен:', e)


def notify(title, text, photo=None, buttons=None):
    log('УВЕДОМЛЕНИЕ:', title, '-', text)
    s = lambda x: x.replace('\\', '\\\\').replace('"', '\\"')
    subprocess.run(['osascript', '-e',
                    f'display notification "{s(text)}" with title "{s(title)}" sound name "Submarine"'])
    head = title if title[:1] and not title[:1].isalnum() else f'🖨 {title}'
    threading.Thread(target=telegram, args=(f'{head}\n{text}', photo, buttons), daemon=True).start()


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


def save_frame(img):
    raw = os.path.join(FRAMES, 'raw.jpg'); open(raw, 'wb').write(img)
    latest = os.path.join(FRAMES, 'latest.jpg')
    subprocess.run(['sips', '--resampleWidth', '1024', raw, '--out', latest], capture_output=True)
    stamp = os.path.join(FRAMES, datetime.now().strftime('%Y%m%d_%H%M%S') + '.jpg')
    subprocess.run(['cp', latest, stamp])
    old = sorted(f for f in os.listdir(FRAMES) if f[:2] == '20')
    for f in old[:-KEEP_FRAMES]:
        os.remove(os.path.join(FRAMES, f))


AI_EVERY = CFG.get('ai_every_s', 180)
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
    prompt = open(os.path.join(HERE, 'prompt.txt')).read()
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
        prompt += (f"\nКартинка №{n} — кадр минуту назад, на нём заподозрили брак: «{first[1]}». Это перепроверка "
                   f"по свежему кадру (картинка №1): если тот же признак брака на нём есть — fail, "
                   f"если на свежем кадре всё нормально или признак не подтверждается — ok или unclear.")
    prompt += prog
    cmd = ['codex', 'exec', '-m', CFG.get('ai_model', 'gpt-6-luna'), '-c', f'model_reasoning_effort={effort}',
           '--ephemeral', '--skip-git-repo-check', '--ignore-rules', '-s', 'read-only', '-C', '/tmp',
           '--output-schema', os.path.join(HERE, 'verdict_schema.json'), '-o', out] + imgs + ['--', prompt]
    r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=240)
    if not os.path.exists(out): raise RuntimeError(codex_error(r))
    d = json.load(open(out)); os.remove(out)
    return d['verdict'], d['reason']


HELP = """Что умею:
/status — статус печати
/photo — фото стола сейчас
/spools — катушки и сколько осталось
/stats [дней] — расход филамента (по умолчанию 30 дней)
/add PLA 68724D 750 Зелёная — добавить катушку (тип, цвет HEX, осталось г, название)
/left 2 430 — у катушки #2 осталось 430 г (после взвешивания)
/use 2 — на принтер поставлена катушка #2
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
        self.lock = threading.Lock()
        self.own_pause = None
        self.last_ai = 0
        self.job = None
        try:
            self.job = json.load(open(JOB_FILE))
        except (OSError, ValueError):
            pass
        try:
            self.ui = bot_ui.UI(self, log, telegram)
        except Exception as e:
            log('интерфейс бота не загружен:', e); self.ui = None

    def on_connect(self, c, u, f, rc, p=None):
        log('MQTT подключено', rc)
        c.subscribe(f'device/{self.sn}/report')
        c.publish(f'device/{self.sn}/request', json.dumps({'pushing': {'sequence_id': '0', 'command': 'pushall'}}))

    def on_message(self, c, u, m):
        try:
            d = json.loads(m.payload).get('print', {})
        except ValueError:
            return
        with self.lock:
            self.state.update({k: v for k, v in d.items() if k in self.KEYS})
            self.state['updated'] = datetime.now().isoformat(timespec='seconds')
            st = self.state
            name = st.get('subtask_name', '')
            gs = st.get('gcode_state')
            if gs and gs != self.prev_state:
                mine = gs == 'PAUSE' and self.own_pause is not None
                if self.prev_state == 'PAUSE' and gs == 'RUNNING' and self.own_pause:
                    f, layer, reason = self.own_pause
                    json.dump({'subtask': name, 'frame': f, 'layer': layer, 'reason': reason},
                              open(CONFIRMED, 'w'), ensure_ascii=False)
                    self.own_pause = None; self.last_ai = time.time()
                    log('продолжено человеком — кадр', f, 'считаю нормой')
                if gs in ('FAILED', 'FINISH', 'IDLE'): self.own_pause = None
                if gs in ('PREPARE', 'RUNNING') and name and (not self.job or self.job['task'] != name or self.job['done']):
                    self.job = job = {'task': name, 'pct': 0, 'done': False, 'grams': None,
                                      'start': datetime.now().isoformat(timespec='seconds')}
                    def fetch(job=job):
                        job['grams'] = filament.job_grams(job['task']); log('вес печати:', job['grams'], 'г')
                        self.save_job()
                    threading.Thread(target=fetch, daemon=True).start()
                    if self.ui and self.prev_state is not None:
                        threading.Thread(target=lambda: (time.sleep(20), self.ui.send_card()), daemon=True).start()
                if (gs in ('FINISH', 'FAILED', 'IDLE') and self.job and not self.job['done']
                        and (self.prev_state is not None or self.job['task'] == name)):
                    self.job['done'] = True; self.save_job()
                    fin = gs == 'FINISH'
                    txt = filament.record(self.job['task'], self.job['grams'] or filament.plate_grams(self.job['task']),
                                          100 if fin else self.job['pct'], fin, st.get('vt_tray'))
                    log('филамент:', txt)
                    if gs in ('FINISH', 'FAILED') and self.prev_state is not None: self.incident(extra=f'🧵 {txt}')
                    else: threading.Thread(target=telegram, args=(f'🧵 {self.job["task"]}: {txt}',), daemon=True).start()
                if self.prev_state is not None and gs in ('PAUSE', 'FAILED', 'FINISH') and not mine:
                    self.incident(state=gs)
                log('состояние', self.prev_state, '->', gs)
                self.prev_state = gs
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
            json.dump(st, open(os.path.join(HERE, 'status.json'), 'w'), ensure_ascii=False, indent=1)

    def pause(self, verdict, reason):
        stamp = datetime.now().strftime('%Y%m%d_%H%M%S')
        subprocess.run(['cp', os.path.join(FRAMES, 'latest.jpg'), os.path.join(FRAMES, f'PAUSE_{stamp}.jpg')])
        auto = CFG.get('auto_pause', True)
        frame = os.path.join(FRAMES, f'PAUSE_{stamp}.jpg')
        if auto:
            self.own_pause = (frame, self.state.get('layer_num'), reason)
            self.client.publish(f'device/{self.sn}/request',
                                json.dumps({'print': {'sequence_id': '0', 'command': 'pause', 'param': ''}}))
            log('ОТПРАВЛЕНА ПАУЗА:', verdict, reason)
            for _ in range(20):
                time.sleep(1)
                if self.state.get('gcode_state') == 'PAUSE': break
        ok = self.state.get('gcode_state') == 'PAUSE'
        if not ok: self.own_pause = None
        rejected = any(h.get('attr') == 0x05000400 and h.get('code') == 0x00010007 for h in self.state.get('hms', []))
        title = ('⏸ Сторож поставил паузу' if ok else
                 '❗️ Принтер отклонил паузу (нужен Developer Mode), остановите сами' if auto and rejected else
                 '❗️ Не удалось поставить паузу' if auto else '⚠️ Похоже на сбой')
        st = self.state
        notify(title, f'{st.get("subtask_name") or ""} · {st.get("mc_percent")}%, слой {st.get("layer_num")}/'
               f'{st.get("total_layer_num")}\n\nCodex: {reason}\n\nЕсли всё в порядке, нажмите «Продолжить».',
               os.path.join(FRAMES, f'PAUSE_{stamp}.jpg'), RESUME_KB if ok else None)

    def incident(self, line=None, state=None, extra=None):
        with self.inc_lock:
            if not self.inc: self.inc = {'lines': [], 'state': None, 'timer': None}
            if line and line not in self.inc['lines']: self.inc['lines'].append(line)
            if state: self.inc['state'] = state
            if extra: self.inc['extra'] = extra
            if self.inc['timer']: self.inc['timer'].cancel()
            self.inc['timer'] = threading.Timer(8, self.flush_incident); self.inc['timer'].daemon = True
            self.inc['timer'].start()

    def flush_incident(self):
        with self.inc_lock:
            inc, self.inc = self.inc, None
        if not inc: return
        st = self.state; gs = inc['state'] or st.get('gcode_state')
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
        kb = RESUME_KB if gs == 'PAUSE' else None
        if gs in ('RUNNING', 'PAUSE', 'PREPARE', 'FINISH', 'FAILED'):
            try:
                save_frame(grab_frame(self.ip, self.code))
            except Exception as e:
                log('свежий кадр для уведомления не получен:', e)
        notify(head, body, os.path.join(FRAMES, 'latest.jpg'), kb)

    def notify_fresh(self, title, text, buttons=None):
        def go():
            try:
                save_frame(grab_frame(self.ip, self.code))
            except Exception as e:
                log('свежий кадр для уведомления не получен:', e)
            notify(title, text, os.path.join(FRAMES, 'latest.jpg'), buttons)
        threading.Thread(target=go, daemon=True).start()

    def save_job(self):
        try:
            json.dump(self.job, open(JOB_FILE, 'w'), ensure_ascii=False)
        except (OSError, TypeError):
            pass

    def can_restart(self):
        f = os.path.join(HERE, '.last_restart')
        if os.path.exists(f) and time.time() - os.path.getmtime(f) < 600: return False
        open(f, 'w').close(); return True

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
        try:
            last = open(os.path.join(HERE, 'verdicts.log')).read().strip().splitlines()[-1].split('\t')
            when = last[0][11:16] if last[0][:10] == f'{datetime.now():%Y-%m-%d}' else last[0][5:16]
            t.append(f'Codex (последняя проверка {when}): {last[1]} — {last[2]}')
        except (OSError, IndexError):
            pass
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
        open(out, 'wb').write(img)
        small = os.path.join(FRAMES, 'bed_now_small.jpg')
        subprocess.run(['sips', '--resampleWidth', '1280', out, '--out', small], capture_output=True)
        return small

    def ask_codex(self, q):
        out = os.path.join(HERE, '.answer.txt')
        if os.path.exists(out): os.remove(out)
        ctx = (f'Ты помощник у 3D-принтера Bambu A1 (без AMS, одна внешняя катушка). Отвечай по-русски, коротко, '
               f'только по данным ниже; если данных нет — так и скажи. Секретов (коды, токены) не знаешь и не выдумываешь.\n'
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
        if low.startswith('/left') or low.startswith('/use') or low.startswith('/del'):
            d = filament.load(); sp = filament.get(d, args[0]) if args else None
            if not sp: return telegram('Нет такой катушки. Список: /spools')
            if low.startswith('/left'):
                if len(args) < 2 or not re.fullmatch(r'\d+(\.\d+)?', args[1]):
                    return telegram('Формат: /left 2 430 — у катушки #2 осталось 430 г')
                sp['remaining_g'] = float(args[1])
            elif low.startswith('/use'):
                filament.switch(d, sp['id'], *(self.ui.printing() if self.ui else (None, None)))
            else:
                d['spools'].remove(sp)
                if d.get('active') == sp['id']: d['active'] = None
            filament.save(d); return telegram(filament.spools_text(tray))
        telegram('🤔 думаю…')
        return telegram(self.ask_codex(t))

    def tg_loop(self):
        try:
            chat = str(json.load(open(TG_FILE))['chat_id'])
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
                        if cq.get('data') != 'resume':
                            threading.Thread(target=run_cb, daemon=True).start(); continue
                    msg = cq.get('message', {})
                    if str(msg.get('chat', {}).get('id')) != chat or cq.get('data') != 'resume':
                        tg_api('answerCallbackQuery', {'callback_query_id': cq['id']}); continue
                    gs = self.state.get('gcode_state')
                    if gs != 'PAUSE':
                        tg_api('answerCallbackQuery', {'callback_query_id': cq['id'], 'text': f'Принтер не на паузе ({gs})'})
                        continue
                    log('Telegram: нажато «Продолжить»')
                    self.client.publish(f'device/{self.sn}/request',
                                        json.dumps({'print': {'sequence_id': '0', 'command': 'resume', 'param': ''}}))
                    for _ in range(20):
                        time.sleep(1)
                        if self.state.get('gcode_state') == 'RUNNING': break
                    gs = self.state.get('gcode_state')
                    tg_api('answerCallbackQuery', {'callback_query_id': cq['id'],
                                                   'text': 'Продолжено' if gs == 'RUNNING' else f'Не получилось: {gs}'})
                    note = (f'▶️ Продолжено в {datetime.now():%H:%M}, слой {self.state.get("layer_num")}' if gs == 'RUNNING'
                            else f'❗️ Продолжить не вышло, состояние {gs}')
                    try:
                        key = 'caption' if 'caption' in msg or 'photo' in msg else 'text'
                        tg_api('editMessageCaption' if key == 'caption' else 'editMessageText',
                               {'chat_id': msg['chat']['id'], 'message_id': msg['message_id'],
                                key: (msg.get(key) or '')[:900] + '\n\n' + note, 'reply_markup': {'inline_keyboard': []}})
                    except Exception as e:
                        log('не удалось дописать сообщение о паузе:', e); telegram(note)
            except Exception as e:
                log('Telegram бот:', e); time.sleep(10)

    def card_loop(self):
        while True:
            time.sleep(60)
            try:
                if self.ui: self.ui.refresh_card()
            except Exception as e:
                log('карточка:', e)

    def run(self):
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
        fails = 0; ai_fails = 0; ref_for = None; ref = None; ref_desc = ''
        while True:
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
            running = self.state.get('gcode_state') == 'RUNNING'
            sub = self.state.get('subtask_name')
            if running and sub and sub != ref_for:
                ref_for = sub; ref, ref_desc = find_reference(sub)
                log('превью модели:', ref_desc or 'нет')
            if self.state.get('gcode_state') in ('RUNNING', 'PREPARE', 'PAUSE') or '--always' in sys.argv:
                try:
                    save_frame(grab_frame(self.ip, self.code)); fails = 0
                except Exception as e:
                    fails += 1; log('кадр не получен:', e)
                    if fails >= 3 and getattr(e, 'errno', None) == 65 and self.can_restart():
                        log('камера: No route to host, а принтер пингуется — перезапуск')
                        log('камера: тихий перезапуск')
                        open(restarted_flag, 'w').close()
                        restart()
                    if fails == 5 and running: notify('📷 Камера не отвечает', 'Кадры не проверяются, автопаузы нет. Сторож пробует переподключиться.')
                if running and fails == 0 and time.time() - self.last_ai >= AI_EVERY:
                    self.last_ai = time.time()
                    try:
                        okf = None
                        try:
                            okf = json.load(open(CONFIRMED))
                            if okf.get('subtask') != sub or not os.path.exists(okf['frame']): okf = None
                        except (OSError, ValueError):
                            pass
                        hist = [h for h in getattr(self, 'ok_hist', []) if h[2] == sub and os.path.exists(h[1])]
                        old = [h for h in hist if time.time() - h[0] >= 480]
                        prev = (old[-1][1], int((time.time() - old[-1][0]) // 60)) if old else None
                        v, r = ai_check(os.path.join(FRAMES, 'latest.jpg'), dict(self.state), ref, ref_desc, okf,
                                        prev=prev)
                        if v == 'ok':
                            okp = os.path.join(FRAMES, f'ok_{int(time.time())}.jpg')
                            subprocess.run(['cp', os.path.join(FRAMES, 'latest.jpg'), okp])
                            hist.append((time.time(), okp, sub))
                            keep = hist[-6:]
                            for h in hist[:-6]:
                                try: os.remove(h[1])
                                except OSError: pass
                            self.ok_hist = keep
                        log('Codex:', v, '-', r)
                        if getattr(self, 'ai_alerted', False):
                            self.ai_alerted = False; notify('✅ Кадры снова проверяются', 'Codex ответил, автопауза работает.')
                        ai_fails = 0
                        open(os.path.join(HERE, 'verdicts.log'), 'a').write(
                            f'{datetime.now():%Y-%m-%d %H:%M:%S}\t{v}\t{r}\n')
                        if v in ('fail', 'suspect') and self.state.get('gcode_state') == 'RUNNING':
                            first = os.path.join(FRAMES, 'suspect_first.jpg')
                            subprocess.run(['cp', os.path.join(FRAMES, 'latest.jpg'), first])
                            time.sleep(45)
                            try:
                                save_frame(grab_frame(self.ip, self.code))
                                v2, r2 = ai_check(os.path.join(FRAMES, 'latest.jpg'), dict(self.state), ref, ref_desc,
                                                  okf, (first, r), 'medium', prev)
                            except Exception as e:
                                log('перепроверка не удалась, повторю на следующем кадре:', e)
                                self.last_ai = 0; v2, r2 = 'unclear', ''
                            log('Codex, перепроверка:', v2, '-', r2)
                            open(os.path.join(HERE, 'verdicts.log'), 'a').write(
                                f'{datetime.now():%Y-%m-%d %H:%M:%S}\t{v2}\tперепроверка: {r2}\n')
                            if v2 == 'fail' and self.state.get('gcode_state') == 'RUNNING':
                                self.pause(v2, r2)
                    except Exception as e:
                        ai_fails += 1; log('Codex не ответил:', e)
                        if ai_fails == 3 and self.state.get('gcode_state') == 'RUNNING':
                            why = 'не ответил за 4 минуты' if isinstance(e, subprocess.TimeoutExpired) else str(e)[:120]
                            notify('⚠️ Кадры не проверяются', f'Codex {why}. Пока он молчит, автопаузы нет. Как ответит — напишу.')
                            self.ai_alerted = True
            if '--once' in sys.argv:
                time.sleep(3); break
            time.sleep(FRAME_EVERY)
        c.loop_stop()


if __name__ == '__main__':
    Watch().run()
