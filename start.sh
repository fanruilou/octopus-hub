#!/usr/bin/env bash
# Mac / Linux 启动脚本
cd "$(dirname "$0")"
python3 -m pip install -q -r requirements.txt
( sleep 2; (command -v open >/dev/null && open http://127.0.0.1:8765) || xdg-open http://127.0.0.1:8765 ) >/dev/null 2>&1 &
python3 -m octopus web
