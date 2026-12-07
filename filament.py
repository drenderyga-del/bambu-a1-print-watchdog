"""Учёт катушек и расхода филамента.

spools.json — катушки: id, тип, цвет, название, сколько осталось (г). active — какая стоит на принтере.
usage.jsonl — по строке на каждую печать: сколько грамм ушло и с какой катушки.

Граммы берутся из нарезанного 3mf (Metadata/slice_info.config, weight стола).
Если печать прервана — пропорционально прогрессу (приблизительно).
"""
import glob, json, os, re, zipfile
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECTS = os.path.dirname(HERE)
SPOOLS = os.path.join(HERE, 'spools.json')
USAGE = os.path.join(HERE, 'usage.jsonl')
LOW_G = 100  # предупреждать, если осталось меньше
SPLIT = os.path.join(HERE, '.job_split.json')  # смена катушки посреди печати: {'task', 'seg': [[id, с какого %, время]]}


def find_3mf(subtask):
    """subtask_name = <имя 3mf>_<имя стола> -> (путь, имя, имя стола, номер стола) или None."""
    best = None
    for f in glob.glob(os.path.join(PROJECTS, '*', '*.3mf')):
        stem = os.path.basename(f)[:-4]
        if subtask == stem or subtask.startswith(stem + '_'):
            if not best or len(stem) > len(best[1]): best = (f, stem)
    if not best: return None
    f, stem = best
    plate = subtask[len(stem) + 1:]
    try:
        cfg = zipfile.ZipFile(f).read('Metadata/model_settings.config').decode()
    except Exception:
        cfg = ''
    ids = {n: i for i, n in re.findall(r'plater_id" value="(\d+)"/>\s*<metadata key="plater_name" value="([^"]*)"', cfg)}
    m = re.fullmatch(r'plate_(\d+)', plate)
    return f, stem, plate, ids.get(plate) or (m.group(1) if m else '1')


def plate_grams(subtask):
    """Сколько грамм по слайсеру на этот стол, или None."""
    r = find_3mf(subtask)
    if not r: return None
    import xml.etree.ElementTree as ET
    try:
        for p in ET.fromstring(zipfile.ZipFile(r[0]).read('Metadata/slice_info.config')).iter('plate'):
            md = {m.get('key'): m.get('value') for m in p.findall('metadata')}
            if md.get('index') == str(r[3]) and md.get('weight'):
                return float(md['weight'])
    except Exception:
        pass
    return None


def load():
    try:
        return json.load(open(SPOOLS))
    except (OSError, ValueError):
        return {'spools': [], 'active': None}


def save(d):
    json.dump(d, open(SPOOLS, 'w'), ensure_ascii=False, indent=1)


def norm_color(c):
    return (c or '').strip().lstrip('#').upper()[:6]


def get(d, sid):
    return next((s for s in d['spools'] if str(s['id']) == str(sid)), None)


def active(d, tray=None):
    """Катушка на принтере: явно выбранная; если не выбрана — единственная того же цвета, что задан на принтере."""
    s = get(d, d.get('active'))
    if s: return s
    if tray:
        same = [x for x in d['spools'] if norm_color(x['color']) == norm_color(tray.get('tray_color'))]
        if len(same) == 1: return same[0]
    return None


def add(type_, color, remaining, name=''):
    d = load()
    sid = max([s['id'] for s in d['spools']] + [0]) + 1
    d['spools'].append({'id': sid, 'type': type_.upper(), 'color': norm_color(color), 'name': name,
                        'remaining_g': float(remaining), 'added': datetime.now().isoformat(timespec='seconds')})
    if d.get('active') is None: d['active'] = sid
    save(d); return sid


def switch(d, new_id, task=None, pct=None):
    """Ставит катушку активной. Если идёт печать (task, pct) — запоминает, с какого процента она пошла."""
    old = d.get('active'); d['active'] = new_id
    if not task or pct is None or old == new_id: return
    try:
        sp = json.load(open(SPLIT))
    except (OSError, ValueError):
        sp = None
    if not sp or sp.get('task') != task:
        sp = {'task': task, 'seg': [[old, 0, None]]}
    sp['seg'].append([new_id, pct, datetime.now().isoformat(timespec='minutes')])
    json.dump(sp, open(SPLIT, 'w'), ensure_ascii=False)


def segments(task, end_pct):
    """[(id катушки, доля печати в %)] для этой печати; без смены катушки — None."""
    try:
        sp = json.load(open(SPLIT))
    except (OSError, ValueError):
        return None
    if sp.get('task') != task: return None
    seg = sp['seg']; out = []
    for i, (sid, start, _) in enumerate(seg):
        stop = seg[i + 1][1] if i + 1 < len(seg) else end_pct
        if stop > start: out.append((sid, stop - start))
    return out


def used_now(task, grams, pct, sid):
    """Сколько граммов текущей печати уже ушло с катушки sid (для живого остатка)."""
    if not grams: return 0
    seg = segments(task, pct)
    if seg is None: return grams * pct / 100
    return grams * sum(p for i, p in seg if i == sid) / 100


def record(task, grams, percent, finished, tray=None):
    seg = segments(task, 100 if finished else (percent or 0))
    if seg and grams is not None:
        try:
            os.remove(SPLIT)
        except OSError:
            pass
        d = load(); parts = []
        for sid, p in seg:
            used = round(grams * p / 100, 1); s = get(d, sid)
            row = {'ts': datetime.now().isoformat(timespec='seconds'), 'task': task, 'finished': finished,
                   'percent': percent, 'plate_g': grams, 'used_g': used,
                   'spool': s and s['id'], 'type': s and s['type'], 'color': s and s['color']}
            open(USAGE, 'a').write(json.dumps(row, ensure_ascii=False) + '\n')
            if s:
                s['remaining_g'] = round(s['remaining_g'] - used, 1)
                parts.append(f'~{used} г с {label(s)}, осталось ~{max(s["remaining_g"], 0):.0f} г'
                             + (' ⚠️ заканчивается' if s['remaining_g'] < LOW_G else ''))
            else:
                parts.append(f'~{used} г с катушки не из списка')
        save(d)
        return 'ушло ' + '; '.join(parts)
    return record_one(task, grams, percent, finished, tray)


def record_one(task, grams, percent, finished, tray=None):
    """Списывает граммы с активной катушки, пишет строку в usage.jsonl. Возвращает текст для уведомления."""
    d = load(); s = active(d, tray)
    used = None if grams is None else round(grams if finished else grams * (percent or 0) / 100, 1)
    row = {'ts': datetime.now().isoformat(timespec='seconds'), 'task': task, 'finished': finished,
           'percent': percent, 'plate_g': grams, 'used_g': used,
           'spool': s and s['id'], 'type': s and s['type'], 'color': s and s['color']}
    open(USAGE, 'a').write(json.dumps(row, ensure_ascii=False) + '\n')
    if used is None:
        return 'расход не посчитан: не нашёл 3mf с весом'
    if not s:
        return f'ушло ~{used} г, но катушка не выбрана (/use N)'
    s['remaining_g'] = round(s['remaining_g'] - used, 1); save(d)
    txt = f'ушло ~{used} г с катушки {label(s)}, осталось ~{max(s["remaining_g"], 0):.0f} г'
    if s['remaining_g'] < LOW_G: txt += ' ⚠️ заканчивается'
    return txt


def label(s):
    return f'#{s["id"]} {s["type"]} {s["name"] or ""} (#{s["color"]})'.replace('  ', ' ')


def spools_text(tray=None):
    d = load()
    if not d['spools']:
        return 'Катушек нет. Добавь: /add PLA 68724D 750 Зелёная\n(тип, цвет HEX, сколько грамм осталось, название)'
    a = active(d, tray)
    lines = []
    for s in d['spools']:
        mark = '▶️ ' if a and s['id'] == a['id'] else '   '
        warn = ' ⚠️' if s['remaining_g'] < LOW_G else ''
        lines.append(f'{mark}{label(s)} — {max(s["remaining_g"], 0):.0f} г{warn}')
    if tray and tray.get('tray_type'):
        lines.append(f'\nНа принтере задано: {tray.get("tray_type")} #{norm_color(tray.get("tray_color"))}')
    return '\n'.join(lines)


def rows(days=None):
    out = []
    try:
        for ln in open(USAGE):
            r = json.loads(ln)
            if days is None or datetime.fromisoformat(r['ts']) >= datetime.now() - timedelta(days=days):
                out.append(r)
    except OSError:
        pass
    return out


def stats_text(days=30):
    rs = rows(days)
    if not rs: return f'За {days} дн. печатей не записано.'
    tot = sum(r['used_g'] or 0 for r in rs)
    by = {}
    for r in rs:
        k = f'{r["type"] or "?"} #{r["color"] or "?"}'
        by[k] = by.get(k, 0) + (r['used_g'] or 0)
    ok = sum(1 for r in rs if r['finished'])
    lines = [f'За {days} дн.: {len(rs)} печатей ({ok} до конца, {len(rs) - ok} прервано), ~{tot:.0f} г']
    lines += [f'  {k}: {g:.0f} г' for k, g in sorted(by.items(), key=lambda x: -x[1])]
    lines.append('\nПоследние:')
    for r in rs[-5:]:
        cut = '' if r['finished'] else f' (прервано на {r["percent"]}%)'
        lines.append(f'  {r["ts"][5:16].replace("T", " ")} {r["task"]} — {r["used_g"] or "?"} г{cut}')
    return '\n'.join(lines)


def ftp_grams(subtask):
    """Если 3mf нет в папках проектов — ищет его на SD-карте принтера (/ и /cache) и берёт вес оттуда."""
    import ssl, tempfile, xml.etree.ElementTree as ET
    from print_job import FTPS
    from monitor import creds, CFG
    sn, code = creds()
    ctx = ssl.create_default_context(); ctx.check_hostname = False; ctx.verify_mode = ssl.CERT_NONE
    f = FTPS(context=ctx); f.connect(CFG['ip'], 990); f.login('bblp', code); f.prot_p()
    try:
        have = {d: set(f.nlst(d)) for d in ('/', '/cache')}
        cands = [subtask, subtask + '.3mf', subtask + '.gcode.3mf']
        hit = next(((d, n) for n in cands for d in have if n in have[d] or f'{d.rstrip("/")}/{n}' in have[d]), None)
        if not hit: return None
        tmp = os.path.join(tempfile.mkdtemp(), 'job.3mf')
        with open(tmp, 'wb') as out:
            f.retr_noclose(f'RETR {hit[0].rstrip("/")}/{hit[1]}', out.write)
    finally:
        try: f.close()
        except Exception: pass
    plates = []
    for p in ET.fromstring(zipfile.ZipFile(tmp).read('Metadata/slice_info.config')).iter('plate'):
        md = {m.get('key'): m.get('value') for m in p.findall('metadata')}
        if md.get('weight'): plates.append((md.get('index'), float(md['weight'])))
    if len(plates) == 1: return plates[0][1]
    m = re.search(r'plate_(\d+)', subtask)
    return next((w for i, w in plates if m and i == m.group(1)), None)


def job_grams(subtask):
    g = plate_grams(subtask)
    if g is None:
        try:
            g = ftp_grams(subtask)
        except Exception:
            g = None
    return g
