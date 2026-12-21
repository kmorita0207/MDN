@echo off
rem Double-click launcher. Arguments are passed to collect.py as-is.
cd /d "%~dp0"
py -3 collect.py %*
pause
