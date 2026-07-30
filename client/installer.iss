; Inno Setup script for the IT Asset Sync collector.
; Builds a per-user installer (no admin required) around the single-file
; ITAssetSync.exe produced by build.ps1 -- run build.ps1 first, then compile
; this script with ISCC.exe (Inno Setup 6).
;
; Bump AppVersion here alongside $script:APP_VERSION in ITAssetSync.ps1 --
; there is no automatic link between the two.

#define MyAppName "IT Asset Sync"
#define MyAppVersion "4.8"
#define MyAppPublisher "IT Department"
#define MyAppExeName "ITAssetSync.exe"

[Setup]
AppId={{704978EA-2B8A-4DB4-A4E4-7E190F1C866D}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
; Installs per-user under %LOCALAPPDATA%, not Program Files -- matches this
; app's existing no-admin-required philosophy (Windows Config's own actions
; are individually elevation-gated; the base app itself never needs admin
; just to run) and avoids the exe's own session-cache folder falling back to
; %LOCALAPPDATA% anyway because Program Files isn't writable (see
; ITAssetSync.ps1's Get-ExeDirectory / Get-SessionPath fallback logic).
DefaultDirName={localappdata}\Programs\ITAssetSync
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=lowest
OutputDir=output
OutputBaseFilename=ITAssetSync-Setup-v{#MyAppVersion}
SetupIconFile=..\settings.ico
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create a &desktop shortcut"; GroupDescription: "Additional shortcuts:"

[Files]
; The compiled single-file exe -- build.ps1 must be run first (bakes in
; config.json + the icon). This script does not embed config itself.
Source: "output\{#MyAppExeName}"; DestDir: "{app}"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
Filename: "{app}\{#MyAppExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent
