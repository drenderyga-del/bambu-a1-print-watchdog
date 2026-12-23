"""Group A1 print_error and HMS reports by the action on the printer's screen."""

UNLOAD = {'07FF8003', '07FFC003', '07FFC008', '12FF200000020004'}
INSERT = {'07FF8006', '07FFC006', '07FFC009'}
CHECK_NOZZLE = {'07FF8007': 'Готово', '07FFC00A': 'Продолжить'}
NO_FILAMENT = {'12FF200000020001', '12FF200000020002'}
# During manual spool changes the empty sensor may arrive in a separate MQTT report.
MANUAL_CODES = UNLOAD | INSERT | set(CHECK_NOZZLE) | NO_FILAMENT
RUNOUT = {'07FF8011', '07FF8030', '07FFC030'}
WARNINGS = {
    '0300400C': 'Задание отменено.',
    '07FF8001': 'Не удалось отрезать нить. Проверьте нож на принтере.',
    '07FF8002': 'Нож застрял. Проверьте, свободно ли двигается его рычаг.',
    '07FF8010': 'Проверьте, не запуталась ли нить и свободно ли вращается катушка.',
    '12FF800000020001': 'Проверьте, не запуталась ли нить и свободно ли вращается катушка.',
    '12FF200000020005': 'Проверьте экструдер. В нём мог остаться обломок нити.',
    '12FF200000020006': 'Пластик не выходит из сопла. Проверьте подачу нити и экструдер.',
    '12FF200000020007': 'Принтер не смог проверить наличие нити. Откройте подсказку на экране принтера.',
}


def fmt_code(code):
    return '-'.join(code[i:i + 4] for i in range(0, len(code), 4))


def describe(codes, state, lookup):
    """Keep actual faults even when they arrive alongside manual spool prompts."""
    remaining = set(codes)
    if state in ('IDLE', 'FINISH', 'FAILED'):
        remaining -= MANUAL_CODES
    steps = []
    title = '⚠️ Проверьте принтер'
    if remaining & UNLOAD:
        title = '🧵 Выгрузка пластика'
        steps.append('Вытяните нить из трубки со стороны катушки. Если принтер всё ещё ждёт, '
                     'проверьте, не оборвалась ли нить в трубке или экструдере.')
        remaining -= UNLOAD
    confirm = next((label for code, label in CHECK_NOZZLE.items() if code in remaining), None)
    if confirm or remaining & INSERT:
        title = '🧵 Загрузка пластика'
        if confirm:
            steps.append(f'Пластик выходит из сопла?\nДа — нажмите «{confirm}» на принтере.\n'
                         'Нет — слегка подтолкните нить и нажмите «Повторить».')
        else:
            steps.append('Вставьте нить в трубку до упора. Дальше следуйте подсказкам на экране принтера.')
        remaining.difference_update(INSERT, CHECK_NOZZLE)

    warnings = []
    if remaining & RUNOUT:
        warnings.append('Закончился пластик. Установите другую катушку и заправьте нить.')
        remaining -= RUNOUT | NO_FILAMENT
    elif remaining & NO_FILAMENT:
        warnings.append('Принтер не видит нить. Проверьте катушку и подачу пластика.')
        remaining -= NO_FILAMENT
    for code in sorted(remaining):
        text = WARNINGS.get(code)
        if not text:
            detail = lookup(code) or 'Откройте сообщение на экране принтера.'
            text = f'{detail}\nКод {fmt_code(code)}'
        if text not in warnings: warnings.append(text)
    if warnings: title = '⚠️ Проверьте принтер'
    return title, warnings + steps
