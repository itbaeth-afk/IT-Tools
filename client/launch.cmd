@echo off
rem -----------------------------------------------------------------------
rem  AV-friendly launcher: runs ITAssetSync.ps1 via the OS PowerShell host.
rem  No PS2EXE wrapper -- so antivirus engines see a normal Microsoft-signed
rem  powershell.exe loading a plain text .ps1, which is almost never flagged.
rem
rem  Place this file in the same folder as ITAssetSync.ps1 and config.json,
rem  then double-click. For settings that need admin (rename, system locale,
rem  delivery optimization), use launch-admin.cmd instead.
rem -----------------------------------------------------------------------
setlocal
set SCRIPT_DIR=%~dp0
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%SCRIPT_DIR%ITAssetSync.ps1" %*
