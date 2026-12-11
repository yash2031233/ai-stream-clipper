@echo off
rem Daily posting: approved clips first, then anything left in repost_queue.json.
rem YouTube allows ~6 uploads/day; whatever doesn't fit goes the next day.
cd /d "%~dp0"
set PYTHONIOENCODING=utf-8
echo ==== %date% %time% daily post >> stats_log.txt
python run.py --upload-only >> stats_log.txt 2>&1
python run.py --repost 6 >> stats_log.txt 2>&1
