"""Per-spool slicing presets. Only local templates can supply printer settings."""
import json
import math
import re
from pathlib import Path

PRESETS = {'basic': 'Bambu PLA Basic @BBL A1', 'silk': 'Generic PLA Silk @BBL A1',
           'matte': 'Bambu PLA Matte @BBL A1', 'generic': 'Generic PLA @BBL A1'}


def default_key(material):
    return {'PLA BASIC': 'basic', 'PLA MATTE': 'matte', 'PLA SILK': 'silk',
            'PLA': 'basic'}.get(material.strip().upper())


def profile_key(sp):
    return sp.get('profile') or default_key(sp['type'])


def bind(sp, key):
    if key not in PRESETS and not (key == 'custom' and sp.get('preset')):
        raise ValueError('Доступны basic, matte, silk, generic и привязанный локальный custom.')
    if not default_key(sp['type']):
        raise ValueError('Эти профили предназначены для PLA.')
    if profile_key(sp) != key:
        sp.pop('flow_ratio', None)
        sp.pop('flow_k', None)
    sp['profile'] = key


def calibration(sp, field, value):
    if field not in ('flow_ratio', 'flow_k') or not profile_key(sp):
        raise ValueError('Сначала выберите профиль PLA.')
    if value == 'reset':
        sp.pop(field, None)
        return
    number = float(str(value).replace(',', '.'))
    low, high = (0.8, 1.2) if field == 'flow_ratio' else (0, 0.1)
    if not math.isfinite(number) or not low <= number <= high:
        raise ValueError(f'Допустимый диапазон {low:g}–{high:g}.')
    sp[field] = number


def describe(sp):
    key = profile_key(sp)
    name = PRESETS.get(key)
    ratio = 'из профиля'
    if key == 'custom':
        try:
            _, data = settings(sp, None, Path(__file__).resolve().parent.parent / 'filaments')
            name = data['name']
            ratio = (data.get('filament_flow_ratio') or [ratio])[0]
        except (KeyError, ValueError, OSError, TypeError):
            return f"№{sp['id']} · проверьте локальный профиль {sp.get('preset', '')}."
    if not name: return f"№{sp['id']} · нет подходящего профиля."
    ratio = sp.get('flow_ratio', ratio)
    k = sp.get('flow_k', 'не указан')
    return (f"№{sp['id']} · {name}\nFlow Ratio {ratio} · K {k} (для справки). "
            'Изменения применяются при следующей нарезке.')


def settings(sp, calibrated_path, custom_dir):
    """Return the installed A1 parent and overrides. Never write K into G-code."""
    key = profile_key(sp)
    if key == 'custom':
        stem = sp.get('preset', '')
        if not re.fullmatch('[a-zA-Z0-9_-]+', stem):
            raise ValueError('Некорректное имя локального профиля.')
        data = json.loads((Path(custom_dir) / (stem + '.json')).read_text())
        parent = data['inherits']
    elif key in PRESETS and default_key(sp['type']):
        parent = PRESETS[key]
        data = json.loads(Path(calibrated_path).read_text()) if key == 'basic' else {}
    else:
        raise ValueError('Нет совместимого профиля для этой катушки.')
    color = sp.get('slicer_color') or (sp.get('color') if key != 'custom' else None)
    if color and re.fullmatch('[A-Fa-f0-9]{6}', color):
        data.update(filament_colour=['#' + color], default_filament_colour=['#' + color])
    if 'flow_ratio' in sp:
        copy = dict(sp)
        calibration(copy, 'flow_ratio', sp['flow_ratio'])
        data['filament_flow_ratio'] = [str(copy['flow_ratio'])]
    return parent, data
