"""Настройка Telegram: python3 tg_setup.py  (токен берётся из telegram.json или спрашивается).
Перед запуском напиши боту в Telegram любое сообщение — отсюда берётся chat_id."""
import json, os, urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
F = os.path.join(HERE, 'telegram.json')
tg = json.load(open(F)) if os.path.exists(F) else {}
if not tg.get('token'):
    tg['token'] = input('Токен бота от @BotFather: ').strip()
    json.dump(tg, open(F, 'w')); os.chmod(F, 0o600)
upd = json.load(urllib.request.urlopen(f'https://api.telegram.org/bot{tg["token"]}/getUpdates', timeout=20))
chats = [u['message']['chat'] for u in upd.get('result', []) if 'message' in u]
if not chats:
    raise SystemExit('Сообщений боту нет — напиши ему что-нибудь и запусти ещё раз.')
tg['chat_id'] = chats[-1]['id']
json.dump(tg, open(F, 'w')); os.chmod(F, 0o600)
print('chat_id сохранён:', chats[-1].get('first_name') or chats[-1].get('title'))
import sys; sys.path.insert(0, HERE)
from monitor import telegram
telegram('🖨 Сторож печати подключён. Сюда будут приходить паузы и сбои.')
