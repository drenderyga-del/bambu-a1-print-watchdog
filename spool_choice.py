"""Match explicit spool declarations locally. No LLM, network or printer commands."""
import argparse
import json
import re
from datetime import datetime
from pathlib import Path

import filament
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
