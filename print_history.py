"""Job metadata is separate from the per-spool usage ledger. Photos never leave the local archive unless requested."""
import json
import os
import re
import shutil
from datetime import datetime
from pathlib import Path


def _path(root, key, suffix):
    if not isinstance(key, str) or not re.fullmatch('[0-9a-f]{32}', key):
        raise ValueError('Некорректный номер печати')
    return Path(root) / 'history' / (key + suffix)


def finish(root, job, state, usage=None):
    target = _path(root, job['print_id'], '.json')
    target.parent.mkdir(mode=0o700, exist_ok=True)
    fields = {k: job.get(k) for k in ('task', 'start', 'events', 'print_id')}
    fields.update(state=state, end=datetime.now().isoformat(timespec='seconds'))
    if usage is not None: fields['usage'] = usage
    temp = target.with_suffix('.tmp')
    temp.write_text(json.dumps(fields, ensure_ascii=False))
    os.replace(temp, target)


def save_photo(root, key, photo, keep=100):
    target = _path(root, key, '.jpg')
    if not target.with_suffix('.json').exists() or keep <= 0: return
    temp = target.with_suffix('.jpg.tmp')
    shutil.copyfile(photo, temp)
    os.replace(temp, target)
    images = [p for p in target.parent.glob('*.jpg') if re.fullmatch(r'[a-f0-9]{32}\.jpg', p.name)]
    for old in sorted(images, key=lambda p: p.stat().st_mtime_ns, reverse=True)[keep:]:
        old.unlink(missing_ok=True)


def details(root, key):
    try:
        data = json.loads(_path(root, key, '.json').read_text())
        if data.get('print_id') != key: return {}
        path = _path(root, key, '.jpg')
        if path.is_file(): data['photo'] = str(path)
        if data.get('start') and data.get('end'):
            seconds = (datetime.fromisoformat(data['end']) - datetime.fromisoformat(data['start'])).total_seconds()
            if seconds >= 0: data['minutes'] = round(seconds / 60)
        return data
    except (OSError, ValueError, TypeError, AttributeError):
        return {}
