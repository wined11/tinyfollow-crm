@echo off
setlocal
cd /d "%~dp0"
where py >nul 2>nul
if not errorlevel 1 goto use_py
where python >nul 2>nul
if errorlevel 1 goto no_python
python -B app.py --demo
goto done
:use_py
py -3 -B app.py --demo
goto done
:no_python
echo Python 3.11 or later is required.
pause
exit /b 1
:done
if errorlevel 1 pause
