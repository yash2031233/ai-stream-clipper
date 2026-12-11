@echo off
rem Posts the next clips waiting in repost_queue.json (used for reposting to a new channel)
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo ==== %date% %time% repost >> stats_log.txt
python run.py --repost 6 >> stats_log.txt 2>&1
