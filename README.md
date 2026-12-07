# Сторож печати для Bambu Lab A1

*English summary below.*

Следит за печатью на Bambu Lab A1 по локальной сети: смотрит в камеру принтера, отдаёт кадры
на проверку ИИ (Codex CLI) и при явном сбое (спагетти, деталь оторвалась, ком на сопле)
сам ставит печать на паузу. Всё общение — через Telegram-бота.

## Что умеет

- **Закреплённая карточка статуса** вверху чата с ботом. Обновляется раз в минуту: процент,
  сколько осталось и до скольки, слой, температуры, последняя проверка ИИ, текущая катушка.
  Кнопки «Фото», «Пауза» (с подтверждением), «Катушки».
- **Автопауза** при подозрении на сбой и кнопки «▶️ Продолжить» / «⏹ Стоп» в уведомлении.
  Кадр, на котором человек нажал «Продолжить», дальше считается нормой для этой печати.
- **Учёт филамента**: список катушек, остатки, расход по каждой печати (вес берётся из нарезанного 3mf
  или с SD-карты принтера). Если сменить катушку посреди печати, расход делится между катушками.
  Катушки добавляются кнопками по шагам: тип, цвет, вес, название.
- **Расход** за 7/30/90/365 дней таблицей.
- **Вопросы обычным текстом** — отвечает Codex по статусу, катушкам и расходу.
- **Сам перезапускается**, если принтер перестал отвечать или камера отдаёт «No route to host»
  (на macOS у долгоживущего процесса иногда ломается сеть до LAN-устройств — помогает только новый процесс).
- Уведомления на Mac (osascript) и в Telegram: ошибки, HMS, пауза, сбой, конец печати.
- HTML-виджеты Telegram (Bot API 10.4) для карточки и катушек лежат в `widgets/`. На ноябрь 2026
  Telegram не пускает виджеты обычным ботам (`INPUT_MEDIA_WIDGET_NOT_ALLOWED`), поэтому бот
  показывает то же самое rich-сообщениями с таблицами и цветными кнопками и сам переключится на
  виджеты, когда их откроют.

## Что нужно

- Bambu Lab A1 в режиме **LAN Only + Developer Mode** (иначе принтер отклоняет команду паузы).
- macOS (уведомления через osascript, уменьшение кадра через `sips`; остальное — обычный Python).
- Python 3.10+ и `pip install paho-mqtt`.
- [Codex CLI](https://github.com/openai/codex), залогиненный (`codex login`). Модель — в `config.json`.
- Bambu Studio на этом же компьютере, хотя бы раз подключённый к принтеру: серийный номер и код
  доступа берутся из его конфига. Код доступа из LAN-режима можно положить в `printer.json`:
  `{"access_code": "..."}`.
- Telegram-бот от @BotFather.

## Установка

```bash
cp config.example.json config.json      # ip можно оставить пустым — принтер найдётся сам
python3 tg_setup.py                     # спросит токен бота; перед этим напиши боту любое сообщение
nohup /bin/bash run.sh >/dev/null 2>&1 &
```

`run.sh` держит сторожа запущенным и перезапускает его новым процессом. Журнал — `monitor.log`.
Остановить: `pkill -f run.sh; pkill -f monitor.py`.

Превью модели для сравнения ИИ ищет в 3mf в соседних папках (`../<проект>/<имя>.3mf`) по имени задачи
на принтере, поэтому 3mf лучше держать рядом под тем же именем, под которым он ушёл на печать.

### config.json

| ключ | что это |
|---|---|
| `ip` | IP принтера (пусто — поиск в сети) |
| `frame_every_s` | как часто снимать кадр, с |
| `ai_every_s` | как часто отдавать кадр ИИ, с |
| `ai_model` | модель Codex |
| `auto_pause` | `false` — только уведомлять, без паузы |
| `keep_frames` | сколько кадров хранить |

## Команды бота

Внизу меню: Статус, Фото, Катушки, Расход. Старые текстовые команды тоже работают:
`/add PLA 68724D 750 Название`, `/left 2 430`, `/use 2`, `/del 2`, `/stats 7`.

`print_job.py` — запуск печати по сети: `info <файл.3mf>`, `send <файл.3mf> --plate N [--yes]`,
`status`, `pause`, `resume`, `stop`.

## Секреты

`telegram.json`, `printer.json`, `config.json` и все рабочие файлы (кадры, журналы, катушки) в `.gitignore`.
Не коммить их.

---

## English summary

A watchdog for the Bambu Lab A1 over LAN. It grabs camera frames, asks an AI (Codex CLI) whether the
print has failed (spaghetti, detached part, blob on the nozzle) and pauses the printer if so. A Telegram
bot shows a pinned, self-updating status card, sends pause alerts with Resume/Stop buttons, tracks
filament spools and usage per print (including spool changes mid-print), and answers free-text questions.
Requires LAN Only + Developer Mode, macOS, Python 3 with `paho-mqtt`, Codex CLI and Bambu Studio
(for the printer serial and access code). The UI text is in Russian.

Setup: `cp config.example.json config.json`, `python3 tg_setup.py`, then `nohup /bin/bash run.sh &`.
