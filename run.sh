#!/bin/bash
cd "$(cd "$(dirname "$0")" && pwd)"
if [ "$(pgrep -f "$PWD/run.sh" | grep -v $$ | wc -l)" -gt 0 ]; then exit 0; fi
export MONITOR_SUPERVISED=1
while true; do
  python3 "$PWD/monitor.py" >> "$PWD/monitor.log" 2>&1
  echo "$(date +%H:%M:%S) monitor.py завершился (код $?), перезапуск через 30 с" >> "$PWD/monitor.log"
  sleep 30
done
