@echo off
rem Saves today's YouTube stats snapshot (run daily by Windows Task Scheduler)
cd /d "%~dp0"
echo ==== %date% %time% ==== >> stats_log.txt
python run.py --stats >> stats_log.txt 2>&1
