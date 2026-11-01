@echo off
setlocal
cd /d "%~dp0"

echo Installing build tools...
python -m pip install --quiet pystray pillow psutil pyinstaller
if errorlevel 1 goto fail

echo Making icon...
python -c "import claude_switcher as c; c.make_icon('C').save('icon.ico', sizes=[(16,16),(32,32),(48,48),(64,64)])"
set ICON=
if exist icon.ico set ICON=--icon icon.ico

echo Building exe (takes a minute)...
python -m PyInstaller --onefile --noconsole --clean --name ClaudeSwitcher %ICON% claude_switcher.py
if errorlevel 1 goto fail

copy /y dist\ClaudeSwitcher.exe ClaudeSwitcher.exe >nul

echo Cleaning up...
rmdir /s /q build 2>nul
rmdir /s /q dist 2>nul
rmdir /s /q __pycache__ 2>nul
del /q ClaudeSwitcher.spec 2>nul
del /q icon.ico 2>nul

echo.
echo Done! Your single file is: ClaudeSwitcher.exe (in this folder)
pause
exit /b 0

:fail
echo.
echo Build failed - scroll up to see the error.
pause
exit /b 1
