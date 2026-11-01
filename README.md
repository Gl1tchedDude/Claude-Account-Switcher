# Claude Account Switcher

A small Windows tray app that lets you switch between multiple **Claude Desktop** accounts in one click, with no logging out and back in.

> Unofficial project. Not affiliated with or endorsed by Anthropic.

## Features
- Click the tray icon for a dark popup with one card per account
- One-click switching: Claude closes, the saved login swaps in, Claude reopens
- Add, rename and remove accounts
- Each account has its own color and initial in the tray
- Optional start with Windows
- Built-in Diagnostics window if something goes wrong
- Ships as a single portable `.exe`

## How it works
Claude Desktop stores your login in a few data folders. The app keeps a separate saved copy of those folders for each account and swaps them by renaming (instant, no copying). Nothing is sent over the network and no passwords are read.

## Usage
1. Download `ClaudeSwitcher.exe` from [Releases](../../releases) and move it somewhere permanent.
2. Log in to Claude, run the app, and name your current account.
3. Click the tray icon, choose **Add account**, and log in to the next one.
4. Click any account card to switch.

**Wait for your chats to load before switching.** A login is saved when you switch away from it.

## Build from source
Requires Python 3.10+ on Windows.
```
pip install pystray pillow psutil pyinstaller
python claude_switcher.py        # run directly
build.bat                        # or build ClaudeSwitcher.exe
```

## Security
Saved logins live in `%APPDATA%\ClaudeSwitcher\profiles`. They are working sessions, so **never share or upload that folder**.

## Limitations
- Windows only (tested on Windows 11 with the desktop installer)
- Claude restarts on every switch, so unsent text is lost
- Folder layout may change when Claude updates; check Diagnostics if a switch stops working
- Meant for people who legitimately use separate accounts (e.g. personal and work). Please follow Anthropic's terms of use.
- Unsigned exe: Windows SmartScreen or antivirus may warn. You can build from source instead.

built by claude btw even ts was written by claude

## License
MIT
