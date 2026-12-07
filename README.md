# Bambu Lab A1 print watchdog

**English** | [Русский](README.ru.md)

Watches a print on a Bambu Lab A1 over the local network: grabs frames from the printer camera, sends them
to an AI (Codex CLI) for a check, and pauses the print by itself on an obvious failure (spaghetti, a
detached part, a blob on the nozzle). Everything is controlled through a Telegram bot.

> The bot's interface and messages are in Russian.

## Features

- **Pinned status card** at the top of the bot chat. Updates every minute: progress, time left and ETA,
  layer, temperatures, the last AI check, the current spool. Buttons: Photo, Pause (with confirmation), Spools.
- **Auto-pause** on a suspected failure, with "▶️ Resume" / "⏹ Stop" buttons in the alert.
  The frame on which a human pressed Resume is treated as normal for the rest of that print.
- **Filament tracking**: a list of spools, what is left on each, usage per print (the weight comes from the
  sliced 3mf or from the printer's SD card). If you swap spools mid-print, the usage is split between them.
  Spools are added step by step with buttons: type, colour, weight, name.
- **Usage report** for 7/30/90/365 days as a table.
- **Free-text questions** are answered by Codex from the status, spools and usage.
- **Restarts itself** when the printer stops answering or the camera returns "No route to host"
  (on macOS a long-running process sometimes loses its route to LAN devices; only a new process helps).
- Notifications on the Mac (osascript) and in Telegram: errors, HMS codes, pause, failure, print finished.
- Telegram HTML widgets (Bot API 10.4) for the card and the spools are in `widgets/`. As of November 2026
  Telegram refuses widgets from regular bots (`INPUT_MEDIA_WIDGET_NOT_ALLOWED`), so the bot shows the same
  content as rich messages with tables and coloured buttons, and switches to widgets on its own once they
  are allowed.

## Requirements

- Bambu Lab A1 in **LAN Only + Developer Mode** (otherwise the printer rejects the pause command).
- macOS (notifications via osascript, frame resizing via `sips`; the rest is plain Python).
- Python 3.10+ and `pip install paho-mqtt`.
- [Codex CLI](https://github.com/openai/codex), logged in (`codex login`). The model is set in `config.json`.
- Bambu Studio on the same computer, connected to the printer at least once: the serial number and access
  code are read from its config. The LAN-mode access code can also go into `printer.json`:
  `{"access_code": "..."}`.
- A Telegram bot from @BotFather.

## Setup

```bash
cp config.example.json config.json      # ip may stay empty, the printer is found on the network
python3 tg_setup.py                     # asks for the bot token; send the bot any message first
nohup /bin/bash run.sh >/dev/null 2>&1 &
```

`run.sh` keeps the watchdog running and restarts it as a new process. The log is `monitor.log`.
To stop: `pkill -f run.sh; pkill -f monitor.py`.

The AI compares frames with a preview taken from the 3mf in neighbouring folders
(`../<project>/<name>.3mf`), matched by the job name on the printer, so keep the 3mf next to it under
the same name it was printed with.

### config.json

| key | meaning |
|---|---|
| `ip` | printer IP (empty: search the network) |
| `frame_every_s` | how often to grab a frame, s |
| `ai_every_s` | how often to send a frame to the AI, s |
| `ai_model` | Codex model |
| `auto_pause` | `false`: notify only, never pause |
| `keep_frames` | how many frames to keep |

## Bot commands

The menu at the bottom: Status, Photo, Spools, Usage. Text commands still work:
`/add PLA 68724D 750 Name`, `/left 2 430`, `/use 2`, `/del 2`, `/stats 7`.

`print_job.py` starts prints over the network: `info <file.3mf>`, `send <file.3mf> --plate N [--yes]`,
`status`, `pause`, `resume`, `stop`.

## Secrets

`telegram.json`, `printer.json`, `config.json` and all working files (frames, logs, spools) are in
`.gitignore`. Do not commit them.

## License

MIT
