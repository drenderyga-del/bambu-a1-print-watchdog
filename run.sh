#!/bin/bash
# Сторож печати под присмотром: если monitor.py завершился (сам перезапускается при потере связи
# или не нашёл принтер), через 30 с запускается заново новым процессом.
# Запуск: nohup /bin/bash run.sh >> monitor.log 2>&1 &
cd "$(cd "$(dirname "$0")" && pwd)"
if [ "$(pgrep -f "$PWD/run.sh" | grep -v $$ | wc -l)" -gt 0 ]; then exit 0; fi
export MONITOR_SUPERVISED=1
while true; do
  python3 "$PWD/monitor.py" >> "$PWD/monitor.log" 2>&1
  echo "$(date +%H:%M:%S) monitor.py завершился (код $?), перезапуск через 30 с" >> "$PWD/monitor.log"
  sleep 30
done
