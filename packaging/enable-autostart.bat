@echo off
setlocal
rem Creates a shortcut to llama-tray.exe in the Windows Startup folder,
rem so the app starts automatically at login. Run this from the folder
rem that contains llama-tray.exe.
set "TARGET=%~dp0llama-tray.exe"
set "LINK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\llama-tray.lnk"
if not exist "%TARGET%" (
    echo llama-tray.exe was not found next to this script.
    pause
    exit /b 1
)
powershell -NoProfile -Command "$ws = New-Object -ComObject WScript.Shell; $sc = $ws.CreateShortcut('%LINK%'); $sc.TargetPath = '%TARGET%'; $sc.WorkingDirectory = '%~dp0'; $sc.Description = 'Llama Server Tray'; $sc.Save()"
if errorlevel 1 (
    echo Failed to create the shortcut.
    pause
    exit /b 1
)
echo Autostart enabled: %LINK%
pause