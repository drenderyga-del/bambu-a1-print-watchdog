import glob, json, math, os, re, tempfile, uuid, zipfile
from itertools import groupby
from datetime import datetime, timedelta

HERE = os.path.dirname(os.path.abspath(__file__))
PROJECTS = os.path.dirname(HERE)
SPOOLS = os.path.join(HERE, 'spools.json')
USAGE = os.path.join(HERE, 'usage.jsonl')
LOW_G = 100
SPLIT = os.path.join(HERE, '.job_split.json')


def find_3mf(subtask):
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


def plate_info(subtask):
    r = find_3mf(subtask)
    if not r: return None
    import xml.etree.ElementTree as ET
    try:
        for p in ET.fromstring(zipfile.ZipFile(r[0]).read('Metadata/slice_info.config')).iter('plate'):
            md = {m.get('key'): m.get('value') for m in p.findall('metadata')}
            if md.get('index') == str(r[3]):
                return {'weight_g': float(md['weight']) if md.get('weight') else None,
                        'filament': ', '.join(f"{f.get('type')} {f.get('color')}" for f in p.findall('filament'))}
    except Exception:
        pass
    return None


def plate_grams(subtask):
    return (plate_info(subtask) or {}).get('weight_g')


def load():
    try:
        with open(SPOOLS) as f: return json.load(f)
    except (OSError, ValueError):
        return {'spools': [], 'active': None}


def save(d):
    folder = os.path.dirname(SPOOLS) or '.'
    fd, tmp = tempfile.mkstemp(prefix='.spools.', dir=folder, text=True)
    try:
        with os.fdopen(fd, 'w') as f:
            json.dump(d, f, ensure_ascii=False, indent=1)
            f.flush(); os.fsync(f.fileno())
        os.replace(tmp, SPOOLS)
    except Exception:
        try: os.unlink(tmp)
        except OSError: pass
        raise


def norm_color(c):
    return (c or '').strip().lstrip('#').upper()[:6]


def get(d, sid):
    return next((s for s in d['spools'] if str(s['id']) == str(sid)), None)


def active(d, tray=None):
    # An External setting is not a sensor or a unique physical spool ID.
    return get(d, d.get('active'))


def external(tray):
    tray = tray or {}
    code = norm_color(tray.get('tray_color'))
    material = (tray.get('tray_type') or '').strip().upper()
    if not material or not re.fullmatch('[A-F0-9]{6}', code): return None
    return [material, code]


def check_default(tray):
    """Check the first complete External report of a new print, once."""
    current = external(tray)
    d = load()
    spool = active(d)
    if not spool:
        if d['spools']:
            return 'Какая катушка установлена? До выбора расход останется без привязки.'
        return None
    if not current: return None
    previous = d.get('selection') or {}
    last = previous.get('external') if previous.get('id') == spool['id'] else None
    same = (current[1] == norm_color(spool.get('slicer_color') or spool['color'])
            and current[0].partition(' ')[0] == (spool.get('type') or '?').strip().upper().partition(' ')[0])
    # A manual choice wins even when External was already out of date.
    if current == last or same or (previous.get('id') == spool['id'] and not last):
        if current != last:
            d['selection'] = {'id': spool['id'], 'external': current}
            save(d)
        return None
    # No automatic debit to an old default or a similar-looking spool.
    d['active'] = None
    d['unconfirmed'] = spool['id']
    save(d)
    return (f'Какая катушка установлена? В External указано {current[0]} #{current[1]}, '
            f'раньше выбрана №{spool["id"]} · {spool.get("name") or spool["type"]}. '
            'До выбора расход останется без привязки.')


def archive(d, sid):
    """Move a confirmed empty spool out of circulation. Caller saves d."""
    sp = get(d, sid)
    if not sp: raise ValueError('Катушка не найдена. Проверьте /spools.')
    sid = sp['id']
    d['last_id'] = max(sid, d.get('last_id', 0))
    d['spools'].remove(sp)
    sp['balance_before_archive_g'] = sp['remaining_g']
    sp['remaining_g'] = 0
    sp['archived_at'] = datetime.now().isoformat(timespec='seconds')
    d.setdefault('archive', []).append(sp)
    if d.get('active') == sid: d['active'] = None
    if d.get('unconfirmed') == sid: d.pop('unconfirmed')
    if (d.get('selection') or {}).get('id') == sid: d.pop('selection')
    return sp


def restore(d, sid, grams):
    sp = next((s for s in d.get('archive', []) if str(s['id']) == str(sid)), None)
    if not sp or get(d, sid): raise ValueError('Нет такой катушки в архиве.')
    if not math.isfinite(grams) or round(grams, 1) <= 0:
        raise ValueError('Укажите взвешенный остаток от 0,1 г.')
    d['archive'].remove(sp)
    sp.pop('archived_at', None)
    sp.pop('balance_before_archive_g', None)
    sp['remaining_g'] = round(grams, 1)
    d['spools'].append(sp)
    return sp


def add(type_, color, remaining, name=''):
    d = load()
    sid = max([s['id'] for s in d['spools']] + [d.get('last_id', 0)]) + 1
    d['last_id'] = sid
    d['spools'].append({'id': sid, 'type': type_.upper(), 'color': norm_color(color), 'name': name,
                        'remaining_g': float(remaining), 'added': datetime.now().isoformat(timespec='seconds')})
    if len(d['spools']) == 1 and not d.get('unconfirmed'): d['active'] = sid
    save(d); return sid


def set_price(sid, price_rub, net_g=1000):
    price_rub = float(price_rub); net_g = float(net_g)
    if not math.isfinite(price_rub) or not math.isfinite(net_g) or price_rub < 0 or net_g <= 0:
        raise ValueError('цена неотрицательная, масса должна быть положительной')
    d = load(); s = get(d, sid)
    if not s: raise ValueError(f'катушка #{sid} не найдена')
    s['price_rub'] = price_rub; s['net_g'] = net_g
    save(d); return s


def switch(d, new_id, task=None, pct=None, *, tray=None, changed_now=False):
    old = d.get('active')
    d['active'] = new_id
    d['selection'] = {'id': new_id, 'external': external(tray)}
    d.pop('unconfirmed', None)
    if old is None and not changed_now: return
    if not task or pct is None or old == new_id or not pct: return
    try:
        with open(SPLIT) as f: sp = json.load(f)
    except (OSError, ValueError):
        sp = None
    if not sp or sp.get('task') != task:
        sp = {'task': task, 'seg': [[old, 0, None]]}
    sp['seg'].append([new_id, pct, datetime.now().isoformat(timespec='minutes')])
    with open(SPLIT, 'w') as f: json.dump(sp, f, ensure_ascii=False)


def segments(task, end_pct):
    try:
        with open(SPLIT) as f: sp = json.load(f)
    except (OSError, ValueError):
        return None
    if sp.get('task') != task: return None
    seg = sp['seg']; out = []
    for i, (sid, start, _) in enumerate(seg):
        stop = seg[i + 1][1] if i + 1 < len(seg) else end_pct
        if stop > start: out.append((sid, stop - start))
    return out


def used_now(task, grams, pct, sid):
    if not task or not grams or pct is None: return 0
    seg = segments(task, pct)
    if seg is None:
        d = load()
        return grams * pct / 100 if str(d.get('active')) == str(sid) else 0
    return grams * sum(p for i, p in seg if i == sid) / 100


def live_left(spool, task, grams, pct):
    if not spool: return 0.0
    return max(float(spool.get('remaining_g', 0)) - used_now(task, grams, pct, spool.get('id')), 0.0)


def forecast(spool, task, grams, pct, remaining_min):
    left = live_left(spool, task, grams, pct)
    need = max(float(grams or 0) * (100 - float(pct or 0)) / 100, 0.0)
    deficit = max(need - left, 0.0)
    minutes = None
    if grams and remaining_min and grams > 0 and remaining_min > 0 and need > 0:
        minutes = round(left / (need / float(remaining_min)), 1)
    return {'left_g': round(left, 1), 'need_g': round(need, 1),
            'deficit_g': round(deficit, 1), 'minutes_to_empty': minutes}


def weigh(sid, remaining_g, task=None, pct=None, grams=None):
    d = load(); s = get(d, sid)
    if not s: raise ValueError(f'катушка #{sid} не найдена')
    remaining_g = float(remaining_g)
    if not math.isfinite(remaining_g) or remaining_g < 0: raise ValueError('остаток не может быть отрицательным')
    if remaining_g == 0:
        if task:
            # Preserve every segment until the final usage record is written.
            s['empty_after'] = task
        else:
            archive(d, sid)
            save(d)
            return 0
    else:
        s.pop('empty_after', None)
    if task is not None and pct is not None and grams is not None:
        remaining_g += used_now(task, grams, pct, sid)
    s['remaining_g'] = round(remaining_g, 1); save(d)
    return s['remaining_g']


def _cost(s, used):
    if not s or s.get('price_rub') is None or not s.get('net_g'):
        return None
    return round(float(used) * float(s['price_rub']) / float(s['net_g']), 2)


def record(task, grams, percent, finished, tray=None, print_id=None):
    message = _record(task, grams, percent, finished, tray, print_id)
    d = load()
    empty = [s for s in d['spools'] if s.get('empty_after') == task and task]
    for sp in empty:
        sp.pop('empty_after')
        archive(d, sp['id'])
        message += f"\n№{sp['id']} в архиве."
    if empty: save(d)
    return message


def _low_stock(s):
    if s['remaining_g'] <= 0 and not s.get('empty_after'):
        return f" · проверьте вес или подтвердите конец командой /empty {s['id']}"
    return ' ⚠️ заканчивается' if 0 < s['remaining_g'] < LOW_G else ''


def _record(task, grams, percent, finished, tray=None, print_id=None):
    seg = segments(task, 100 if finished else (percent or 0))
    if seg is not None:
        try: os.remove(SPLIT)
        except OSError: pass
    if seg and grams is not None:
        d = load(); parts = []
        print_id = print_id or uuid.uuid4().hex
        ts = datetime.now().isoformat(timespec='seconds')
        for sid, p in seg:
            used = round(grams * p / 100, 1); s = get(d, sid)
            cost = _cost(s, used)
            row = {'print_id': print_id, 'ts': ts, 'task': task, 'finished': finished,
                   'percent': percent, 'plate_g': grams, 'used_g': used,
                   'spool': s and s['id'], 'type': s and s['type'], 'color': s and s['color'],
                   'cost_rub': cost, 'partial_cost': cost is None}
            with open(USAGE, 'a') as f: f.write(json.dumps(row, ensure_ascii=False) + '\n')
            if s:
                s['remaining_g'] = round(s['remaining_g'] - used, 1)
                price = f', ~{cost:.2f} ₽' if cost is not None else ''
                parts.append(f'~{used} г с {label(s)}{price}, осталось ~{max(s["remaining_g"], 0):.0f} г'
                             + _low_stock(s))
            else:
                parts.append(f'~{used} г с катушки не из списка')
        save(d)
        return 'ушло ' + '; '.join(parts)
    return record_one(task, grams, percent, finished, tray, print_id)


def record_one(task, grams, percent, finished, tray=None, print_id=None):
    d = load(); s = active(d, tray)
    used = None if grams is None else round(grams if finished else grams * (percent or 0) / 100, 1)
    cost = _cost(s, used) if used is not None else None
    row = {'print_id': print_id or uuid.uuid4().hex, 'ts': datetime.now().isoformat(timespec='seconds'), 'task': task, 'finished': finished,
           'percent': percent, 'plate_g': grams, 'used_g': used,
           'spool': s and s['id'], 'type': s and s['type'], 'color': s and s['color'],
           'cost_rub': cost, 'partial_cost': cost is None}
    with open(USAGE, 'a') as f: f.write(json.dumps(row, ensure_ascii=False) + '\n')
    if used is None:
        return 'расход не посчитан: не нашёл 3mf с весом'
    if not s:
        return f'ушло ~{used} г, но катушка не выбрана (/use N)'
    s['remaining_g'] = round(s['remaining_g'] - used, 1); save(d)
    price = f', ~{cost:.2f} ₽' if cost is not None else ''
    txt = f'ушло ~{used} г с катушки {label(s)}{price}, осталось ~{max(s["remaining_g"], 0):.0f} г'
    return txt + _low_stock(s)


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
        with open(USAGE) as f:
            for ln in f:
                r = json.loads(ln)
                if days is None or datetime.fromisoformat(r['ts']) >= datetime.now() - timedelta(days=days):
                    out.append(r)
    except OSError:
        pass
    return out


def prints(rs):
    def key(row):
        return row.get('print_id') or tuple(row.get(k) for k in ('ts', 'task', 'percent', 'finished', 'plate_g'))

    out = []
    for _, group in groupby(rs, key=key):
        parts = list(group)
        item = {k: parts[0][k] for k in ('ts', 'task', 'percent', 'finished')}
        item['print_id'] = parts[0].get('print_id')
        grams = [r['used_g'] for r in parts if r['used_g'] is not None]
        item['used_g'] = round(sum(grams), 1) if grams else None
        costs = [r.get('cost_rub') for r in parts if r.get('cost_rub') is not None]
        item['cost_rub'] = round(sum(costs), 2) if costs else None
        item['partial_cost'] = any(r.get('partial_cost', 'cost_rub' not in r or r.get('cost_rub') is None)
                                   for r in parts)
        out.append(item)
    return out


def finished_usage(print_id, *, at_finish=True):
    """Snapshot the debited spools before another print or a reweigh changes them."""
    if not print_id: return None
    parts = [r for r in rows() if r.get('print_id') == print_id and r.get('finished')]
    if not parts: return None
    db = load()
    stock = {s['id']: s for s in db.get('archive', []) + db['spools']}
    by_spool = {}
    for row in parts:
        sid = row.get('spool')
        sp = stock.get(sid, {})
        item = by_spool.setdefault(sid, {
            'id': sid, 'name': sp.get('name') or row.get('type'),
            'color': row.get('color'), 'remaining_g': sp.get('remaining_g') if at_finish else None,
            'archived': at_finish and bool(sp.get('archived_at')), 'used_g': None,
        })
        if row.get('used_g') is not None:
            item['used_g'] = round((item['used_g'] or 0) + row['used_g'], 1)
    total = prints(parts)[0]
    return {'spools': list(by_spool.values()), 'used_g': total['used_g'],
            'cost_rub': None if total['partial_cost'] else total['cost_rub']}


def cost_summary(rs):
    entries = prints(rs)
    known = round(sum(r['cost_rub'] or 0 for r in entries), 2)
    missing = sum(1 for r in entries if r.get('partial_cost'))
    return known, missing


def stats_text(days=30):
    raw = rows(days); rs = prints(raw)
    if not rs: return f'За {days} дн. печатей не записано.'
    tot = sum(r['used_g'] or 0 for r in rs)
    by = {}
    for r in raw:
        k = f'{r["type"] or "?"} #{r["color"] or "?"}'
        by[k] = by.get(k, 0) + (r['used_g'] or 0)
    ok = sum(1 for r in rs if r['finished'])
    lines = [f'За {days} дн.: печатей — {len(rs)} ({ok} до конца, {len(rs) - ok} прервано), ~{tot:.0f} г']
    rub, missing = cost_summary(raw)
    if any(r['cost_rub'] is not None for r in rs): lines.append(f'Пластик по известным ценам · {rub:.2f} ₽')
    if missing: lines.append(f'Без полной цены · {missing}')
    lines += [f'  {k}: {g:.0f} г' for k, g in sorted(by.items(), key=lambda x: -x[1])]
    lines.append('\nПоследние:')
    for r in rs[-5:]:
        cut = '' if r['finished'] else f' (прервано на {r["percent"]}%)'
        lines.append(f'  {r["ts"][5:16].replace("T", " ")} {r["task"]} — {r["used_g"] if r["used_g"] is not None else "?"} г{cut}')
    return '\n'.join(lines)


def ftp_grams(subtask):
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


def job_grams(subtask, plate=None):
    g = plate_grams(subtask) if plate is None else plate.get('weight_g')
    if g is None:
        try:
            g = ftp_grams(subtask)
        except Exception:
            g = None
    return g
