@echo off
setlocal
cd /d "%~dp0"

python -m pip install --quiet -r requirements.txt pyinstaller
if errorlevel 1 goto fail

python -m PyInstaller --onefile --noconsole --clean --name ClaudeSwitcher claude_switcher.py
if errorlevel 1 goto fail

copy /y dist\ClaudeSwitcher.exe ClaudeSwitcher.exe >nul
rmdir /s /q build 2>nul
rmdir /s /q dist 2>nul
del /q ClaudeSwitcher.spec 2>nul

echo Done: ClaudeSwitcher.exe
pause
exit /b 0

:fail
echo Build failed. Scroll up for the error.
pause
exit /b 1
