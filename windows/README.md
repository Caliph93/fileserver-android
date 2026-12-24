# File Server PC (Windows receiver)

Self-contained Windows Setup for the PC side of the Android app. There is no visible app,
tray icon, or window.

## What Setup installs

- A hidden background receiver (`FileServerPC.exe`) that starts automatically at login.
- Python runtime and `pywin32` bundled inside the executable; Python is not installed
  separately and nothing is downloaded during install or runtime.
- A Windows Firewall rule for TCP `8765` from the local subnet.
- A right-click **Send to > Send to Phone** shortcut.
- An uninstall entry that stops the receiver and removes the firewall rule.

Logs: `%LOCALAPPDATA%\FileServerPC\receiver.log`

## Dependencies

- Windows 10/11 x64.
- KMPlayer for video playback, subtitle loading, and KMPlayer remote keys.
- Windows Media Player is used for audio (`mp3`, `wav`, `wma`) when available; KMPlayer is
  used as fallback.
- KMPlayer is intentionally not bundled in the installer.

## Android features supported

- `GET /ping`
- `GET /play?u=...`
- `GET /loadsub?u=...`
- `GET /cmd?c=volup|voldown|seekf|seekb|fs|exit`
- `GET /listdir?d=...` and `/copy`, `/copystart`, `/copystate`, `/copycancel`
- LAN validation allows private/loopback addresses and only phone port `8000` as a copy source.
- `Send to Phone` scans private `/24` LANs for the phone on port `8000` and uploads to `/`.

## Build

GitHub Actions builds `windows/dist-installer/FileServerPC-Setup-<version>.exe` on
`windows-latest` and publishes it for tags named `win-v*`.

Local build on Windows:

```powershell
cd windows
py -3.12 -m pip install -r requirements-build.txt
py -m unittest discover -s tests -v
pyinstaller --noconfirm --clean FileServerPC.spec
& "${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe" /DAppVersion=1.0.0 installer\FileServerPC.iss
```

Silent install:

```powershell
FileServerPC-Setup-1.0.0.exe /VERYSILENT /SUPPRESSMSGBOXES /NORESTART
```

The earlier scripts in the old `fileserver` folder (`fileserver.bat`,
`fileserver_debug.bat`, `send2phone.bat`, `send2phone.ps1`, `pc ba srt.py`) are superseded by
this installer.
