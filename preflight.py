"""Offline print preflight summary for one plate and one selected spool."""

import math


def _grams(value):
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) and value >= 0 else None


def _material(value):
    value = str(value or '').strip().upper()
    return value.split()[0] if value else None


def _filaments(value):
    return [_material(part) for part in str(value or '').split(',') if _material(part)]


def _rubles(value):
    return f'{value:.2f}'.replace('.', ',')


def describe(plate, spool):
    """Return a compact Russian preflight summary without guessing missing data."""
    plate = plate or {}
    weight = _grams(plate.get('weight_g'))
    materials = _filaments(plate.get('filament'))
    if weight is None:
        first = 'Вес задания неизвестен.'
    else:
        first = f'Задание: {weight:g} г.'

    warnings = []
    if len(materials) > 1:
        warnings.append('В задании несколько филаментов. Одной катушки может не хватить.')
    if not spool:
        warnings.append('Катушка не выбрана — достаточность и стоимость неизвестны.')
        return ' '.join([first] + warnings)
    if spool.get('archived_at'):
        warnings.append('Катушка недоступна (архивная).')
        return ' '.join([first] + warnings)

    spool_material = _material(spool.get('type'))
    if len(materials) == 1:
        if not spool_material:
            warnings.append('Материал катушки неизвестен, совместимость не подтверждена.')
        elif materials[0] != spool_material:
            warnings.append(f'Несовместимый материал. Задание {materials[0]}, катушка {spool_material}.')

    remaining_raw = spool.get('remaining_g')
    try:
        remaining = float(remaining_raw)
    except (TypeError, ValueError):
        remaining = None
    if remaining is not None and not math.isfinite(remaining):
        remaining = None
    if remaining is None:
        stock = 'Остаток неизвестен, достаточность не подтверждена.'
    elif remaining <= 0:
        stock = 'По учёту пластик закончился. Уточните остаток взвешиванием.'
    elif weight is None or warnings:
        stock = f'Остаток {remaining:g} г.'
    elif remaining >= weight:
        stock = f'Хватит. После печати останется {remaining - weight:g} г.'
    else:
        stock = f'Не хватит {weight - remaining:g} г.'

    cost = None
    if weight is not None and not warnings:
        try:
            price = float(spool.get('price_rub'))
            net_g = float(spool.get('net_g'))
            if math.isfinite(price) and math.isfinite(net_g) and price >= 0 and net_g > 0:
                cost = weight * price / net_g
        except (TypeError, ValueError):
            pass
    if cost is not None:
        stock += f' Пластик обойдётся в {_rubles(cost)} ₽.'
    elif weight is not None and not warnings:
        ident = spool.get('id', '?')
        stock += f' Задайте цену командой /price {ident} РУБЛИ ГРАММЫ.'
    if warnings:
        return first + ' ' + ' '.join(warnings) + ' ' + stock
    return first + ' ' + stock
