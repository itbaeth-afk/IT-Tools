@echo off
rem -----------------------------------------------------------------------
rem  Elevated launcher (triggers UAC). Required for System Settings actions
rem  that touch HKLM / system policy (Rename, Delivery Optimization,
rem  System Locale, Install Thai language pack, Windows Update on/off).
rem
rem  Passes the FULLY-QUALIFIED script path (%~dp0ITAssetSync.ps1) as a
rem  single -ArgumentList element rather than relying on -WorkingDirectory --
rem  confirmed by testing that Start-Process silently resets the child's
rem  working directory to C:\WINDOWS\system32 when combined with
rem  -Verb RunAs, regardless of -WorkingDirectory being set. That made the
rem  old relative '-File','ITAssetSync.ps1' unresolvable (System32 has no
rem  such file), so the elevated console printed a command-not-found error
rem  and closed instantly -- looked like the app "popped up and vanished."
rem  A single -ArgumentList array element doesn't need manual quote
rem  escaping for the space in "Ai Project" -- Start-Process quotes each
rem  array element as its own argument automatically.
rem -----------------------------------------------------------------------
setlocal
powershell -NoProfile -ExecutionPolicy Bypass -Command "Start-Process powershell -ArgumentList @('-NoProfile','-ExecutionPolicy','Bypass','-File','%~dp0ITAssetSync.ps1') -Verb RunAs"
