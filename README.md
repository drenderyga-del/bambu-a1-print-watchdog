# Bambu Lab A1 print watchdog

**English** | [Русский](README.ru.md)

A small program that runs on your Mac and keeps an eye on a Bambu Lab A1 print: it watches the printer
camera, shows a frame to an AI every few minutes and, on an obvious failure (spaghetti, a detached part,
a blob of plastic on the nozzle), pauses the print by itself and messages you on Telegram.
The Telegram chat also holds a pinned card with the live print status and keeps track of your spools.

> The bot's interface and messages are in Russian.

- [How it works](#how-it-works)
- [Requirements](#requirements)
- [Step-by-step setup](#step-by-step-setup)
- [Everyday use](#everyday-use)
- [Start, stop, check](#start-stop-check)
- [Settings](#settings)
- [Troubleshooting](#troubleshooting)
- [Files](#files)

## How it works

```
 Bambu A1 ──(LAN: MQTT status, camera)──▶ monitor.py on the Mac ──▶ Telegram bot (card, alerts, buttons)
                                              │
                                              ├─ every 3 min: frame + model preview ──▶ Codex CLI ──▶ ok / suspect / fail
                                              │                                         suspect/fail ──▶ new frame ──▶ fail ──▶ pause
                                              └─ print finished ──▶ subtract grams from the spool
```

1. **Printer link.** The computer and the printer are on the same network. The watchdog talks to the printer
   directly (no Bambu cloud): it gets the status (progress, layer, temperatures, errors) and grabs camera frames.
   This needs the printer in **LAN Only** mode with **Developer Mode** on.
2. **Frame checks.** Every 3 minutes the watchdog sends the latest frame to [Codex CLI](https://github.com/openai/codex)
   together with a preview of the model from the 3mf file. The AI answers `ok`, `suspect`, `fail` or `unclear`
   (can't see). After `suspect` or `fail` the watchdog immediately captures a second frame and submits both for review.
   It pauses only if the second verdict is `fail`, the same print is still running and auto-pause is enabled.
   Once the printer confirms the pause, the bot sends the frame with ▶️ Resume and ⏹ Stop buttons.
   If you press Resume, the watchdog treats that frame as normal for the rest of this print.
3. **Telegram.** The pinned card updates every minute. When the print finishes, it shows elapsed time,
   usage and remaining weight per spool. Open the saved final frame with “Фото результата”.
   The bot also sends the final card as a new message at the bottom of the chat. It keeps that
   print’s results when another job starts. If rendering fails, the bot sends a text summary.
   Pauses, errors and camera monitoring outages still trigger separate alerts.
4. **Spools.** You keep a list of spools in the bot. When a print finishes, the watchdog reads the print weight
   from the sliced 3mf and subtracts it from the spool that is on the printer.
5. **Self-recovery.** On macOS a long-running process sometimes loses its route to devices on the local network
   while the printer itself is fine. The watchdog notices (the printer has been silent too long, or the camera
   returns "No route to host"), exits, and `run.sh` starts it again 30 seconds later. Usage can be recovered
   if the watchdog can match the completed print to the saved job after restarting.

The watchdog **does not start** prints and leaves them alone unless something is wrong: the only thing it does
on its own is pause on a failure. Resume or stop with the Telegram buttons.

### Independent review and alerts

Luna screens each scheduled frame. When it reports `suspect` or `fail`, the watchdog immediately
takes a fresh photo and gives **GPT-6.3 Astra** both frames. The review does not include Luna's diagnosis.
Auto-pause requires the reviewer to identify the same visible detachment, spaghetti or nozzle blob in both
images. If the review fails or remains uncertain, the printer keeps running and the bot asks you to check.
It never issues a resume or stop command on its own. Set a different image-capable reviewer in the config
if your account lacks access. Each review consumes additional model usage.

With the defaults, the first five layers and uncertain results get checks every 90 seconds. The normal
interval is 180 seconds. After three clear checks, prints with at least 30 minutes left can go to 360 seconds.
Checks run on frame capture cycles. Network and model latency may increase these times.

During a manual spool change, Telegram prompts explain when to remove the filament, feed it
or check the nozzle. They omit the previous job and bed photo once printing has ended.
Filament alerts stay active during printing. Raw codes are logged. Unrecognized codes appear
in the message with the Bambu Studio description when available.

Important alerts and their photos are queued locally in `.outbox/` until delivered. Temporary errors
are retried up to 12 attempts or 24 hours. An ambiguous timeout can cause a duplicate. Keep this directory
private. Clear it before changing the bot's destination chat. Telegram commands are never queued.

If remaining material is insufficient, the bot estimates the shortfall from print progress and the sliced
weight. The estimate assumes roughly uniform extrusion. New job details and up to 100 final photos are
stored locally in `history/`. Existing usage is preserved. Unknown prices are excluded from cost totals.

## Requirements

- **Bambu Lab A1** (other Bambu models will likely work too, but this is untested).
- **A Mac** that stays on during prints, on the same network as the printer.
  (On-screen notifications and frame resizing use built-in macOS tools. On Linux everything else should work.)
- **Python 3.10+** and `paho-mqtt`. Install `Pillow` for illustrated cards.
- **Codex CLI** signed in to an OpenAI account (it has its own usage limits: when they run out, frames are not
  checked, but everything else keeps working).
- **Telegram** and your own bot (one minute with @BotFather).

## Step-by-step setup

### 1. Turn on LAN Only and Developer Mode on the printer

On the printer screen: **Settings → (network / WLAN) → LAN Only Mode → on**. The **Access Code** appears there;
you'll need it below. Further down the same menu turn on **Developer Mode**. The exact menu path depends on the
firmware; see Bambu's wiki on [LAN Only](https://wiki.bambulab.com/en/knowledge-sharing/enable-lan-mode)
and [Developer Mode](https://wiki.bambulab.com/en/knowledge-sharing/enable-developer-mode).

In LAN Only the printer doesn't use the cloud or the Bambu Handy app. Prints are sent from Bambu Studio over the
local network (or with `print_job.py` from this repo).

You'll also need the printer's **serial number**: it is in the printer settings ("About") and on the label.

### 2. Download and install dependencies

```bash
git clone https://github.com/drenderyga-del/bambu-a1-print-watchdog.git
cd bambu-a1-print-watchdog
python3 -m pip install paho-mqtt "Pillow>=9.1"
```

### 3. Codex CLI

Install [Codex CLI](https://github.com/openai/codex) and sign in:

```bash
codex login
```

Check: `codex exec "say hi"` should answer.

### 4. Printer settings

```bash
cp config.example.json config.json
```

Put the printer IP in `config.json` (shown in the printer's network settings). You can leave it empty and the
watchdog will search the network.

Create `printer.json` with the serial number and access code:

```json
{"serial": "SERIAL_NUMBER", "access_code": "ACCESS_CODE"}
```

If Bambu Studio on this Mac has already connected to the printer, you can skip this file: the watchdog reads
the serial and code from Bambu Studio's settings.

### 5. Telegram bot

1. In Telegram, send [@BotFather](https://t.me/BotFather) the `/newbot` command and pick a name.
   It replies with a **token** like `123456:ABC...`.
2. Open your new bot and send it anything (for example "hi").
3. Run:
   ```bash
   python3 tg_setup.py
   ```
   The script asks for the token, finds your chat and sends "Сторож печати подключён" (watchdog connected) to it.
   The token and chat id are stored in `telegram.json`. The bot only listens to that chat.

### 6. Start

```bash
nohup /bin/bash run.sh >/dev/null 2>&1 &
```

Within half a minute a pinned card with the printer status appears in the bot. That's it.

## Everyday use

- **Send prints as usual** from Bambu Studio. The watchdog notices the print start, pins a new card and starts
  checking frames.
- **For the AI to compare frames with the model**, keep the sliced 3mf in a neighbouring folder under the same
  name it was printed with: `../<project>/<name>.3mf`. Without it the check still works, just without a preview.
- **Print card.** The pinned message shows progress, time left, layer, temperatures, the last AI check
  and the estimated spool balance. Photo requests a fresh frame. Pause asks for confirmation while printing.
  Use `/status` to create a fresh card.
- **A pause from the watchdog**: you get the frame and ▶️ Resume / ⏹ Stop buttons. Look at the printer and decide.
- **Expired buttons.** When the job changes, a pause ends or the printer reconnects, old controls expire.
  Use `/status` to get a fresh card. If the printer has been silent for over a minute, the watchdog waits for
  fresh status data before sending commands.
- **Spools.** Open the Telegram menu next to the message field. Use `/spools` for the active spool and
  total reserve. Tap Weigh and enter grams of filament excluding the empty spool. The bot accounts for
  material used so far in the current print. Use `/help` to dismiss an older persistent keyboard.
- **Switching spools.** Physically change the spool first, then tap Switch and select the replacement.
  During a print the bot asks for confirmation and splits usage according to progress. Statistics count
  one print. Spools used in that print cannot be removed until it ends.
- **Inventory.** Use `/stock` to rename, recolour, weigh, price, copy or remove a spool. Use `/add` for
  step-by-step entry. Enter `1490` for a kilogram or `990 / 750` for 750 g. The equivalent command for
  spool 2 is `/price 2 990 750`. Prices are in RUB and apply to future usage records.
- **History.** Open `/history` and choose a print to see usage, duration, events and a final photo when
  available. Use `/stats` for 7, 30, 90 or 365 days of usage and cost. Incomplete prices are flagged.
- **Ask in plain text**: "how long is left?", "is the spool enough?" — Codex answers.
- Text commands also work: `/status`, `/photo`, `/spools`, `/add PLA 68724D 750 Name`,
  `/left 2 430` (spool #2 has 430 g left), `/use 2`, `/del 2`, `/stats 7`, `/help`.

### Choosing a spool without AMS

Add spools manually with `/add` and enter the net filament weight. In Telegram, say
**«сегодня печатаем фиолетовым»** (printing in purple today), **«печатаем Blueberry»** or
**«печатаем №2»**. The bot matches a colour, name or ID against the inventory, reports the
remaining weight and remembers the choice across prints. If several spools match, specify a name or ID.

During a print use **«с начала печати №2»** to correct the spool for the whole current print, or
**«поменял на №2»** when you have just physically switched spools. A switch splits usage by progress.
The first option cannot overwrite an existing split. After weighing, use `/left 2 430` for 430 g net.

The external holder does not identify the physical spool. The slicer colour and the printer's External
setting can differ. The bot remembers External when you make a selection. If that setting changes
and conflicts with the selected spool at the start of a print, the bot asks once. Unconfirmed usage
is recorded without debiting a spool. If you swap spools without changing External, tell the bot.
The bot suggests matching IDs based on External material and colour. If the printer has no such
data and no spool is selected, a single filament on the local 3MF plate can provide a hint.
Selection sends no commands to the printer and leaves previously sliced files unchanged.

Run `python3 spool_choice.py` to see the selection. Use `python3 spool_choice.py --check "печатаем Purple"`
to preview a match. Omit `--check` to save it while the printer is idle and telemetry is up to date.

### Stock, cost and archive

- `/estimate 125` checks the selected spool for a 125 g print. Use `/estimate 125 2` for spool #2.
  This is a preview. `print_job.py info` checks each sliced plate and flags differences.
- `/price 2 990 750` records 990 RUB for 750 g net on spool #2. Omitting the mass means 1 kg.
  Past usage is preserved and costs are shown only for known prices.
- `/empty 2` or entering a measured weight of 0 g archives spool #2. During a print the move waits
  for the final usage record, including spool changes. An estimated zero or negative balance prompts
  a check. `/archive` lists finished spools. `/restore 2 430` returns #2 with 430 g and the original
  settings, leaving the current selection unchanged.

### Slicing profiles

`/profile 2` shows the preset and `/profile 2 silk` selects Generic PLA Silk for the A1.
PLA presets include `basic`, `matte`, `silk`, `generic` and a locally provisioned `custom` profile.
Use `/flow 2 0.98` to save a measured flow ratio or `/flow 2 reset` to use the profile default.
`/k 2 0.02` records a measured K for reference only. These values are examples. Changing the base
preset clears individual calibration overrides.

For an external slicing script, call `spool_profiles.settings(sp, calibrated_path, custom_dir)`
with the selected spool, a calibrated Basic JSON path and the local presets directory.
It returns the installed A1 parent name and overrides to apply to the flattened parent.
For custom presets, set the spool's `profile` to `custom` and `preset` to the JSON filename stem
in `../filaments/`. The bot does not edit Bambu Studio settings.

### Starting prints from the terminal (optional)

`print_job.py` sends a sliced 3mf to the printer over the network:

```bash
python3 print_job.py info  model_print.3mf                  # plates, time, grams, printer state
python3 print_job.py send  model_print.3mf --plate 1        # upload only
python3 print_job.py send  model_print.3mf --plate 1 --yes  # upload and start
python3 print_job.py status | pause | resume | stop
```

## Start, stop, check

| what | command |
|---|---|
| start | `nohup /bin/bash run.sh >/dev/null 2>&1 &` |
| is it running | `pgrep -fl monitor.py` |
| what's happening | `tail -f monitor.log` |
| stop | `pkill -f run.sh; pkill -f monitor.py` |
| after editing the code | `pkill -f monitor.py` (`run.sh` starts the new version in 30 s) |

After a Mac restart, start the watchdog again. The Mac must not sleep during a print
(for example `caffeinate -s` in a separate terminal window, or the "Prevent sleep" setting).

## Settings

`config.json`:

| key | meaning | default |
|---|---|---|
| `ip` | printer IP (empty: search the network) | — |
| `frame_every_s` | how often to grab a frame, seconds | 90 |
| `ai_every_s` | how often to check a frame with the AI, seconds | 180 |
| `ai_review_model` | independent reviewer after a suspected fault | `gpt-6.3-astra` |
| `adaptive_ai` | adjust checks to print progress | `true` |
| `ai_early_s`, `ai_stable_s` | first layers or uncertain frames, stable long prints (seconds) | 90, 360 |
| `history_photos` | final photos kept locally (0 disables new photos) | 100 |
| `ai_model` | Codex model | — |
| `auto_pause` | `false`: only send a warning, never pause | `true` |
| `keep_frames` | how many frames to keep in `frames/` | 200 |

The AI instructions (what counts as a failure) are in `prompt.txt`; adjust them for your models.

## Troubleshooting

- **The card doesn't update / no alerts.** Check `pgrep -fl monitor.py` and the end of `monitor.log`.
  If there's no process, start `run.sh` again.
- **"принтер не найден в сети" (printer not found) in the log.** Make sure the printer is on and on the same
  network, put its IP in `config.json`. `run.sh` retries every 30 seconds.
- **"ПРИНТЕР ОТКЛОНИЛ ПАУЗУ" (printer rejected the pause).** Developer Mode is off.
- **"Кадры не проверяются" (frames are not being checked).** The watchdog alerts you immediately when
  Codex reports its usage limit, or after three consecutive failures for other errors. Auto-pause is
  unavailable during the outage. The watchdog keeps retrying and tells you when checks resume.
- **False pauses.** Lattice parts, supports and brims sometimes worry the AI. Press Resume: that frame becomes
  normal for this print. If it happens a lot, add explanations to `prompt.txt`.
- **The access code changed** (can happen after a firmware update or toggling LAN Only). Update `printer.json`
  and restart the watchdog.

## Offline tests

Run `python3 -m unittest discover -s tests -v` from the project directory.
The tests use temporary files and simulate the printer, Telegram and Codex.

## Files

| file | what it is |
|---|---|
| `monitor.py` | the watchdog: printer link, camera, AI check, pause, Telegram |
| `bot_ui.py`, `panel_art.py` | Telegram menu, illustrated cards, spools and statistics |
| `inspection.py`, `review_schema.json` | check intervals and auto-pause conditions |
| `delivery.py`, `print_history.py` | notification queue and job archive |
| `filament.py` | spool and usage tracking |
| `spool_choice.py`, `spool_profiles.py`, `preflight.py` | selection, profiles, stock and cost previews |
| `run.sh` | keeps the watchdog running and restarts it |
| `print_job.py` | sending and starting prints over the network |
| `tg_setup.py` | connecting the Telegram bot |
| `prompt.txt`, `verdict_schema.json` | instructions and answer format for the AI |
| `widgets/` | legacy interface templates |

Secrets (`telegram.json`, `printer.json`, `config.json`) and working files (frames, logs, the spool list, usage)
are in `.gitignore` and never go into the repository.

The bot renders cards locally and sends them as photos with Telegram buttons. Without Pillow or a
Cyrillic font it sends text. No domain or web server is required.

## License

MIT
