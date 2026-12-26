@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo 正在检查依赖...
python -m pip install -q -r requirements.txt
echo.
start "" http://127.0.0.1:8765
python -m octopus web
pause
