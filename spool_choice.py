"""Match explicit spool declarations locally. No LLM, network or printer commands."""
import argparse
import json
import re
from datetime import datetime
from pathlib import Path

import filament
import preflight
import spool_profiles
from bot_ui import ALIASES, COLORS


def words(value):
    return re.findall(r'[a-zа-я0-9]+', value.casefold().replace('ё', 'е'))


# All tokens in a declaration must match. A colour in an unrelated sentence
# or an alternative ("purple or green") must never switch a spool.
DECLARATION = re.compile(
    r'(?:(?:сегодня|сейчас|теперь) )?'
    r'(?P<verb>печатаем|печатаю|будем печатать|буду печатать|используем|использую|'
    r'на принтере(?: стоит)?|стоит|поставил[аи]?|установил[аи]?|зарядил[аи]?|'
    r'заменил[аи]? на|поменял[аи]? на|сменил[аи]? на|с начала(?: печати)?|выбери|поставь)'
    r' (?:(?:сегодня|сейчас|теперь) )?(?:на |из )?(?P<name>.+)'
)

COLOR_WORDS = {}
for key in COLORS:
    base = words(key)[0]
    for suffix in ('ый', 'ий', 'ым', 'им', 'ой', 'ей', 'ая', 'яя', 'ую', 'юю', 'ого', 'его', 'ом', 'ем'):
        COLOR_WORDS[base[:-2] + suffix] = base
for alias, key in ALIASES.items():
    if alias.isascii():
        COLOR_WORDS[alias] = words(key)[0]
COLOR_WORDS.update({'violet': 'фиолетовый', 'beige': 'бежевый', 'пурпл': 'фиолетовый',
                    'перпл': 'фиолетовый', 'сиреневый': 'фиолетовый', 'сиреневым': 'фиолетовый',
                    'сиреневую': 'фиолетовый', 'сиреневая': 'фиолетовый'})
PALETTE = {code: words(name)[0] for name, code in COLORS.items()}
TERMS = {'блуберри': 'blueberry', 'блубери': 'blueberry', 'баблгам': 'bubblegum',
         'дезерт': 'desert', 'эппл': 'apple', 'грин': 'green', 'элегу': 'elegoo', 'силк': 'silk'}
FILLER = {'катушка', 'катушку', 'катушке', 'катушкой', 'катушки', 'филамент', 'филаментом',
          'пластик', 'пластиком', 'пластика', 'цвет', 'цвета', 'цветом', 'номер'}


def parse(text):
    if not text or len(text) > 180 or re.search(r'[?？/;\n]', text): return None
    match = DECLARATION.fullmatch(' '.join(words(text)))
    if not match: return None
    tokens = [t for t in match['name'].split() if t not in FILLER]
    if not tokens or set(tokens) & {'ли', 'не', 'или', 'если', 'можно', 'завтра', 'вчера', 'потом'}:
        return None
    verb = match['verb']
    mode = 'start' if verb.startswith('с начала') else 'switch' if verb.startswith(
        ('поставил', 'сменил', 'заменил', 'поменял', 'установил', 'зарядил')) else 'default'
    return mode, tokens


def canonical(token):
    token = TERMS.get(token, token)
    return COLOR_WORDS.get(token, token)


def matches(db, tokens):
    if len(tokens) == 1 and tokens[0].isdigit():
        sp = filament.get(db, tokens[0])
        return [sp] if sp else []
    query = {canonical(t) for t in tokens}
    if not query - {'pla', 'petg', 'abs', 'basic', 'bambu', 'elegoo', 'matte', 'silk'}: return []
    found = []
    for sp in db['spools']:
        name = {canonical(t) for t in words(sp.get('name') or '')}
        keys = name | set(words(sp['type']))
        code = filament.norm_color(sp['color'])
        keys.add(code.lower())
        # Named colours take precedence over stale swatches (e.g. Purple saved as pink).
        if code in PALETTE and not name.intersection(PALETTE.values()):
            keys.add(PALETTE[code])
        if query <= keys: found.append(sp)
    return found


def describe(sp, left=None):
    grams = sp['remaining_g'] if left is None else left
    weight = f'~{grams:g} г' if grams > 0 else 'остаток нужно взвесить'
    return f'№{sp["id"]} · {sp.get("name") or sp["type"]} · {weight}'


def candidates(db, tray):
    """Rank exact swatches first. A palette name can rescue a stale swatch."""
    current = filament.external(tray)
    if not current: return []
    material, code = current
    named = matches(db, [PALETTE[code]]) if code in PALETTE else []
    exact = [s for s in db['spools'] if filament.norm_color(s.get('slicer_color') or s['color']) == code]
    result = []
    for sp in exact + named:
        if sp in result or sp['type'].upper().split()[:1] != material.split()[:1]: continue
        colors = {canonical(t) for t in words(sp.get('name') or '')} & set(PALETTE.values())
        if code in PALETTE and colors and PALETTE[code] not in colors: continue
        result.append(sp)
    return result


def suggestion(db, tray):
    options = candidates(db, tray)
    if not options: return 'Укажите цвет или название, например «печатаем фиолетовым», или откройте /spools.'
    lines = ['Подходят несколько катушек.'] if len(options) > 1 else ['Возможное совпадение']
    lines.extend(describe(sp) for sp in options[:6])
    lines.append(f'Для подтверждения напишите «печатаем №{options[0]["id"]}»' +
                 (' или укажите другой номер.' if len(options) > 1 else '.'))
    return '\n'.join(lines)


def plate_tray(plate):
    # Multi-filament files cannot identify a single external spool.
    m = re.fullmatch(r'([^,#]+?)\s+#?([0-9a-fA-F]{6}(?:[0-9a-fA-F]{2})?)', plate.get('filament') or '')
    return {'tray_type': m[1], 'tray_color': m[2]} if m else None


FORMATS = {'/empty': '/empty 2', '/restore': '/restore 2 430', '/archive': '/archive',
           '/price': '/price 2 1490 [1000]', '/estimate': '/estimate 125 [2]',
           '/profile': '/profile 2 [basic|matte|silk|generic|custom]',
           '/flow': '/flow 2 0,98 или /flow 2 reset', '/k': '/k 2 0,02 или /k 2 reset'}


def inventory_command(text, state, job):
    """Handle inventory-only commands under the watch lock, without printer I/O."""
    parts = text.lower().split()
    cmd = parts[0].split('@')[0] if parts else ''
    if cmd not in FORMATS: return None
    args = [v.replace(',', '.') for v in parts[1:]]
    usage = 'Формат команды ' + FORMATS[cmd]
    # Reject exponents, infinities, negative weights and accidental command suffixes.
    for index, arg in enumerate(args):
        if index == 1 and (cmd == '/profile' or (cmd in ('/flow', '/k') and arg == 'reset')): continue
        if not re.fullmatch(r'\d{1,9}(?:\.\d{1,8})?', arg): return usage
    db = filament.load()
    try:
        if cmd == '/archive':
            if args: return usage
            rows = [f'№{s["id"]} · {s.get("name") or s["type"]} · {s["archived_at"][:10]}'
                    for s in reversed(db.get('archive', []))]
            if not rows: return 'Архив пуст.'
            return 'Закончились\n' + '\n'.join(rows[:40]) + '\nВернуть после взвешивания — /restore НОМЕР ГРАММЫ.'
        if cmd == '/estimate':
            if len(args) not in (1, 2) or float(args[0]) <= 0: return usage
            sp = filament.get(db, args[1]) if len(args) == 2 else filament.active(db)
            if not sp: return 'Выберите катушку в /spools.'
            if job and not job.get('done'):
                sp = dict(sp, remaining_g=filament.live_left(sp, job['task'], job.get('grams'), job.get('pct')))
            return describe(sp) + '\n' + preflight.describe({'weight_g': args[0]}, sp)
        if not args or not args[0].isdigit(): return usage
        if cmd == '/restore':
            if len(args) != 2: return usage
            sp = filament.restore(db, args[0], float(args[1]))
            filament.save(db)
            return 'Возвращена ' + describe(sp) + '. Выбор на принтере сохранён.'
        sp = filament.get(db, args[0])
        if not sp: return 'Катушка не найдена. Проверьте /spools или /archive.'
        sid = sp['id']
        if cmd == '/empty':
            if len(args) != 1: return usage
            if (job and not job.get('done')) or state.get('gcode_state') in ('PREPARE', 'RUNNING', 'PAUSE'):
                if not job or job.get('done') or not job.get('task'):
                    return 'Жду данные о печати, повторите через несколько секунд.'
                sp['empty_after'] = job['task']
                msg = f'№{sid} уйдёт в архив после списания за текущую печать.'
            else:
                filament.archive(db, sid)
                msg = f'№{sid} в архиве. История сохранена.'
            filament.save(db)
            return msg
        if cmd == '/price':
            if len(args) not in (2, 3): return usage
            sp = filament.set_price(sid, args[1], args[2] if len(args) == 3 else 1000)
            return f'№{sid} · {sp["price_rub"]:g} ₽ за {sp["net_g"]:g} г. Проверить расход — /estimate 100 {sid}.'
        if cmd == '/profile' and len(args) == 1: return spool_profiles.describe(sp)
        if len(args) != 2: return usage
        if cmd == '/profile':
            spool_profiles.bind(sp, args[1])
        else:
            spool_profiles.calibration(sp, 'flow_ratio' if cmd == '/flow' else 'flow_k', args[1])
        filament.save(db)
        return spool_profiles.describe(sp)
    except ValueError as exc:
        return str(exc)


def choose(request, state, job, *, preview=False):
    """Return (message, selected id or None). Caller holds the watchdog lock."""
    mode, tokens = request
    db = filament.load()
    options = matches(db, tokens)
    if not options:
        return 'Катушку не менял. Нет точного совпадения. Проверьте /spools или добавьте её через /add.', None
    if len(options) > 1:
        rows = '\n'.join(describe(sp) for sp in options[:8])
        return f'Выбор не изменён. Подходят несколько катушек.\n{rows}\nУточните номер, например «печатаем №{options[0]["id"]}».', None
    sp = options[0]
    sid = sp['id']
    during = state.get('gcode_state') in ('PREPARE', 'RUNNING', 'PAUSE')
    task, pct, grams = None, 0, None
    if during:
        if not job or job.get('done') or not job.get('task') or job['task'] != state.get('subtask_name'):
            return 'Жду данные текущей печати. Повторите выбор через несколько секунд.', None
        task, pct, grams = job['task'], job.get('pct') or 0, job.get('grams')
    elif job and not job.get('done'):
        return 'Неясно, завершилась ли печать. Проверьте /status перед сменой катушки.', None
    old = db.get('active')
    changing = old != sid
    if mode == 'start' and not during:
        return 'Сейчас нет активной печати. Прошлые списания не изменены.', None
    if task and pct and changing and old is not None and mode == 'default':
        return (f'{describe(sp)}\nПечать уже идёт. Если этот пластик стоял с самого начала, '
                f'напишите «с начала печати №{sid}». Если только что заменили — «поменял на №{sid}».'), None
    if mode == 'start' and filament.segments(task, pct) is not None:
        return 'Для этой печати уже отмечена замена. Сохраню разделение расхода без изменений.', None
    split = mode == 'switch' and bool(task and pct and changing)
    if not preview:
        filament.switch(db, sid, task if split else None, pct, tray=state.get('vt_tray'), changed_now=split)
        filament.save(db)
    left = filament.live_left(sp, task, grams, pct) if task and grams and not preview else None
    result = 'Для учёта выбрана ' + describe(sp, round(left, 1) if left is not None else None)
    if split: result += f'\nРасход с этой катушки считаю с {pct}%.'
    elif task and changing: result += '\nУчитываю с начала текущей печати.'
    if sp['remaining_g'] <= 0: result += f'\nПосле взвешивания укажите вес пластика без тары через /left {sid} ГРАММЫ.'
    return result, sid


def main():
    parser = argparse.ArgumentParser(description='Выбор катушки для учёта без команд принтеру')
    parser.add_argument('phrase', nargs='*')
    parser.add_argument('--check', action='store_true', help='только найти катушку')
    args = parser.parse_args()
    if not args.phrase:
        sp = filament.active(filament.load())
        print(describe(sp) if sp else 'Катушка не выбрана')
        return
    request = parse(' '.join(args.phrase))
    if not request: parser.error('Нужна явная фраза, например «печатаем фиолетовым».')
    root = Path(filament.SPOOLS).parent
    if args.check:
        msg, sid = choose(request, {}, None, preview=True)
        print(msg.replace('Для учёта выбрана', 'Найдена'))
    else:
        # During a print use the running bot, which serializes switches with MQTT.
        state = json.loads((root / 'status.json').read_text())
        job_file = root / '.job.json'
        job = json.loads(job_file.read_text()) if job_file.exists() else None
        if (state.get('gcode_state') not in ('IDLE', 'FINISH', 'FAILED')
                or (job and not job.get('done'))
                or not 0 <= (datetime.now() - datetime.fromisoformat(state['updated'])).total_seconds() < 90):
            parser.error('Для смены во время печати или без свежего статуса используйте Telegram.')
        msg, sid = choose(request, state, job)
        print(msg)
    if sid is None: raise SystemExit(1)


if __name__ == '__main__': main()
