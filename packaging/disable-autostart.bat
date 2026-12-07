@echo off
setlocal
rem Removes the llama-tray autostart shortcut from the Windows Startup folder.
set "LINK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\llama-tray.lnk"
if exist "%LINK%" (
    del "%LINK%"
    echo Autostart disabled: removed %LINK%
) else (
    echo No llama-tray autostart shortcut found.
)
pause