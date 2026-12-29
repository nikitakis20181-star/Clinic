@echo off
cd /d "%~dp0"
where py >nul 2>nul && (py -3 start_demo.py) || (python start_demo.py)
pause
