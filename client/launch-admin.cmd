@echo off
rem -----------------------------------------------------------------------
rem  Elevated launcher (triggers UAC). Required for System Settings actions
rem  that touch HKLM / system policy (Rename, Delivery Optimization,
rem  System Locale, Install Thai language pack).
rem
rem  Uses Start-Process -WorkingDirectory + relative -File so paths with
rem  spaces (e.g. "Ai Project") never need quote escaping.
rem -----------------------------------------------------------------------
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process powershell -WorkingDirectory '%~dp0' -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File','ITAssetSync.ps1') -Verb RunAs"
