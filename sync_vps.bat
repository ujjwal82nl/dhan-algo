@echo off
REM sync_vps.bat — Wrapper to run sync_vps.ps1 from cmd.exe or double-click
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0sync_vps.ps1" %*
endlocal
