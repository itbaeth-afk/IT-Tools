; Inno Setup script for the ITAssetSync bundle: the collector (ITAssetSync.exe), the
; process-control-service Windows Service, and the Endpoint Smart Guard dashboard, all in one
; package -- see CLAUDE.md "Endpoint Control" Phase 5. This REVERSES what this script used to be
; (a per-user, no-admin-required wrapper around the collector alone, the "explicit user decision
; (2026-07-30)" CLAUDE.md documents) -- registering a Windows Service needs admin/UAC regardless
; of anything else, so once the service is bundled in, the whole package needs it too. The raw
; ITAssetSync.exe is still fine to copy onto a USB stick and run standalone for an org that only
; wants the collector and has no interest in Endpoint Control -- this installer is specifically
; for the combined, primary-distribution case, not a replacement for that simpler path.
;
; Before compiling, all three components must already be built:
;   1. Collector:              client\build.ps1              -> client\output\ITAssetSync.exe
;   2. Dashboard:               (in client\dashboard)  npm run dist:win  -> dist\win-unpacked\
;   3. process-control-service: (in client\process-control-service)
;      dotnet publish -c Release -r win-x64 --self-contained false
;      -> bin\Release\net9.0-windows\win-x64\publish\
; Then compile this script with ISCC.exe (Inno Setup 6).
;
; Bump AppVersion here alongside $script:APP_VERSION in ITAssetSync.ps1 -- there is no automatic
; link between the two. This is the whole bundle's version now, not just the collector's.

#define MyAppName "IT Asset Sync"
#define MyAppVersion "5.0"
#define MyAppPublisher "IT Department"
#define MyCollectorExeName "ITAssetSync.exe"
#define MyCollectorMutex "Global\ITAssetSync_SingleInstance"
#define MyDashboardName "Endpoint Smart Guard"
#define MyDashboardExeName "Endpoint Smart Guard.exe"
#define MyDashboardSourceDir "dashboard\dist\win-unpacked"
#define MyServiceSourceDir "process-control-service\bin\Release\net9.0-windows\win-x64\publish"
#define MyServiceExeName "ProcessControlService.exe"
#define MyServiceName "ITAssetSyncProcessControl"

[Setup]
AppId={{704978EA-2B8A-4DB4-A4E4-7E190F1C866D}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
; Program Files, not %LOCALAPPDATA% -- this now installs a machine-wide Windows Service, so it
; can no longer live in a per-user, no-admin location the way the collector-only version did.
DefaultDirName={autopf}\ITAssetSync
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
PrivilegesRequired=admin
OutputDir=output
OutputBaseFilename=ITAssetSync-Setup-v{#MyAppVersion}
SetupIconFile=..\settings.ico
UninstallDisplayIcon={app}\{#MyCollectorExeName}
Compression=lzma
SolidCompression=yes
WizardStyle=modern
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

[Languages]
Name: "english"; MessagesFile: "compiler:Default.isl"

[Tasks]
Name: "desktopicon"; Description: "Create desktop icons"; GroupDescription: "Additional icons:"

[Files]
; Collector -- build.ps1 must be run first (bakes in config.json + the icon). This script does
; not embed config itself.
Source: "output\{#MyCollectorExeName}"; DestDir: "{app}"; Flags: ignoreversion
; Dashboard -- `npm run dist:win` in client\dashboard must be run first.
Source: "{#MyDashboardSourceDir}\*"; DestDir: "{app}\Dashboard"; Flags: ignoreversion recursesubdirs createallsubdirs
; process-control-service -- `dotnet publish` in client\process-control-service must be run first.
Source: "{#MyServiceSourceDir}\*"; DestDir: "{app}\Service"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyCollectorExeName}"
Name: "{group}\{#MyDashboardName}"; Filename: "{app}\Dashboard\{#MyDashboardExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyCollectorExeName}"; Tasks: desktopicon
Name: "{autodesktop}\{#MyDashboardName}"; Filename: "{app}\Dashboard\{#MyDashboardExeName}"; Tasks: desktopicon

[Run]
; Register the background enforcement service (Process Control / USB Control / System Monitoring
; all depend on it -- see CLAUDE.md "Endpoint Control"). Registration + the one-time elevation
; this installer already requires is the *only* admin prompt needed; the service then runs
; continuously from boot with no further prompts.
Filename: "{sys}\sc.exe"; Parameters: "create {#MyServiceName} binPath= ""{app}\Service\{#MyServiceExeName}"" start= auto DisplayName= ""ITAssetSync Process Control"""; Flags: runhidden; StatusMsg: "Installing background service..."
Filename: "{sys}\sc.exe"; Parameters: "description {#MyServiceName} ""Monitors and blocks risky process launches for ITAssetSync."""; Flags: runhidden
; Restrict Stop/Pause/Reconfigure to SYSTEM/Administrators only -- a standard logged-on user can
; query status but cannot tamper with it via Task Manager/`net stop`. A real admin can still
; manage it normally via elevation.
Filename: "{sys}\sc.exe"; Parameters: "sdset {#MyServiceName} ""D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;CCLCSWLOCRRC;;;IU)"""; Flags: runhidden
; Auto-restart if the process is ever killed directly (e.g. Task Manager) rather than stopped
; through the Service Control Manager -- standard service recovery, not hidden or deceptive.
Filename: "{sys}\sc.exe"; Parameters: "failure {#MyServiceName} reset= 86400 actions= restart/5000/restart/5000/restart/60000"; Flags: runhidden
Filename: "{sys}\sc.exe"; Parameters: "failureflag {#MyServiceName} 1"; Flags: runhidden
Filename: "{sys}\sc.exe"; Parameters: "start {#MyServiceName}"; Flags: runhidden; StatusMsg: "Starting background service..."
Filename: "{app}\{#MyCollectorExeName}"; Description: "Launch {#MyAppName}"; Flags: nowait postinstall skipifsilent
Filename: "{app}\Dashboard\{#MyDashboardExeName}"; Description: "Launch {#MyDashboardName}"; Flags: nowait postinstall skipifsilent

[UninstallRun]
Filename: "{sys}\sc.exe"; Parameters: "stop {#MyServiceName}"; Flags: runhidden; RunOnceId: "StopITAssetSyncProcessControlService"
Filename: "{sys}\sc.exe"; Parameters: "delete {#MyServiceName}"; Flags: runhidden; RunOnceId: "DeleteITAssetSyncProcessControlService"

[Code]
// The collector (ps2exe-compiled PowerShell, see ITAssetSync.ps1's "Single-instance guard") has
// no CLI probe flag the way the dashboard does below -- it's checked via its own named Windows
// Mutex instead, using Inno's built-in CheckForMutexes(), which works identically at both install
// and uninstall time (unlike the [Setup] AppMutex directive, which only covers install -- using
// CheckForMutexes() explicitly here means both paths are covered the same way, on purpose).
function IsCollectorRunning(): Boolean;
begin
  Result := CheckForMutexes('{#MyCollectorMutex}');
end;

// Same reasoning as IsAppRunning() in the standalone dashboard installer (client\dashboard\
// installer\installer.iss) this was ported from -- the dashboard's single-instance guard is
// Electron's own requestSingleInstanceLock(), not a raw named kernel Mutex Inno could check
// directly, so it exposes a hidden `--is-another-instance-running` CLI flag instead (see
// src\main\index.ts) that this probes via Exec().
function IsDashboardRunning(): Boolean;
var
  ResultCode: Integer;
  ExePath: String;
begin
  Result := False;
  ExePath := ExpandConstant('{app}\Dashboard\{#MyDashboardExeName}');
  if not FileExists(ExePath) then
    Exit;
  if Exec(ExePath, '--is-another-instance-running', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Result := (ResultCode = 0);
end;

// Retry/cancel loop shared by both apps, used before install (PrepareToInstall) and before
// uninstall (InitializeUninstall) -- overwriting or deleting a running exe's files fails with a
// Windows file-in-use error either way, so both paths must clear this the same way.
function WaitUntilAppsClosed(): Boolean;
begin
  Result := True;
  while IsCollectorRunning() do
  begin
    if MsgBox('IT Asset Sync (the collector) is still running. Please close it, then click Retry.', mbError, MB_RETRYCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
  end;
  while IsDashboardRunning() do
  begin
    if MsgBox('{#MyDashboardName} is still running, including in the system tray. Please close it completely (right-click the tray icon and Quit), then click Retry.', mbError, MB_RETRYCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
  end;
end;

// Runs after the wizard has collected the destination directory (so {app} is fully resolved,
// including the auto-filled existing path on an upgrade) but before any files are copied --
// see the standalone dashboard installer's own PrepareToInstall() comment for why this can't be
// done from InitializeSetup() instead ({app} isn't resolved that early).
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if not WaitUntilAppsClosed() then
    Result := 'Setup cannot continue while IT Asset Sync or {#MyDashboardName} is running.';
end;

// Gates uninstallation behind the dashboard's own admin password (LockManager) -- ported
// unchanged from the standalone dashboard installer. The password is never checked here in
// Pascal Script; it's written to a temp file and handed to the installed dashboard exe via a
// hidden `--verify-uninstall-password-file` flag (see src\main\index.ts), which decrypts the
// real password hash (safeStorage/DPAPI) and verifies it -- one source of truth stays inside the
// app itself. The collector has no equivalent password concept, so only the dashboard gates this.
function IsUninstallPasswordRequired(): Boolean;
var
  ResultCode: Integer;
  ExePath: String;
begin
  Result := False;
  ExePath := ExpandConstant('{app}\Dashboard\{#MyDashboardExeName}');
  if not FileExists(ExePath) then
    Exit;
  if Exec(ExePath, '--check-uninstall-password-required', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Result := (ResultCode = 0);
end;

function VerifyUninstallPassword(const Password: String): Boolean;
var
  ResultCode: Integer;
  TempFile: String;
  ExePath: String;
begin
  Result := False;
  ExePath := ExpandConstant('{app}\Dashboard\{#MyDashboardExeName}');
  if not FileExists(ExePath) then
  begin
    Result := True;
    Exit;
  end;
  TempFile := ExpandConstant('{tmp}\esg-uninstall-verify.tmp');
  SaveStringToFile(TempFile, Password, False);
  try
    if Exec(ExePath, '--verify-uninstall-password-file "' + TempFile + '"', '', SW_HIDE,
       ewWaitUntilTerminated, ResultCode) then
      Result := (ResultCode = 0)
    else
      Result := False;
  finally
    if FileExists(TempFile) then
      DeleteFile(TempFile);
  end;
end;

function AskUninstallPassword(): Boolean;
var
  Form: TSetupForm;
  PasswordEdit: TNewEdit;
  OKButton, CancelButton: TNewButton;
  PromptLabel: TNewStaticText;
begin
  Result := False;
  Form := CreateCustomForm(ScaleX(340), ScaleY(150), False, False);
  try
    Form.Caption := '{#MyAppName} - Uninstall';
    Form.Position := poScreenCenter;
    Form.BorderStyle := bsDialog;

    PromptLabel := TNewStaticText.Create(Form);
    PromptLabel.Parent := Form;
    PromptLabel.Left := ScaleX(16);
    PromptLabel.Top := ScaleY(16);
    PromptLabel.Width := Form.ClientWidth - ScaleX(32);
    PromptLabel.AutoSize := True;
    PromptLabel.WordWrap := True;
    PromptLabel.Caption := 'Enter the {#MyDashboardName} administrator password to continue uninstalling {#MyAppName}.';

    PasswordEdit := TNewEdit.Create(Form);
    PasswordEdit.Parent := Form;
    PasswordEdit.Left := ScaleX(16);
    PasswordEdit.Top := PromptLabel.Top + PromptLabel.Height + ScaleY(12);
    PasswordEdit.Width := Form.ClientWidth - ScaleX(32);
    PasswordEdit.PasswordChar := '*';

    CancelButton := TNewButton.Create(Form);
    CancelButton.Parent := Form;
    CancelButton.Caption := 'Cancel';
    CancelButton.ModalResult := mrCancel;
    CancelButton.Cancel := True;
    CancelButton.Width := ScaleX(75);
    CancelButton.Height := ScaleY(23);
    CancelButton.Top := PasswordEdit.Top + PasswordEdit.Height + ScaleY(16);
    CancelButton.Left := Form.ClientWidth - ScaleX(16) - CancelButton.Width;

    OKButton := TNewButton.Create(Form);
    OKButton.Parent := Form;
    OKButton.Caption := 'OK';
    OKButton.ModalResult := mrOk;
    OKButton.Default := True;
    OKButton.Width := ScaleX(75);
    OKButton.Height := ScaleY(23);
    OKButton.Top := CancelButton.Top;
    OKButton.Left := CancelButton.Left - ScaleX(8) - OKButton.Width;

    Form.ActiveControl := PasswordEdit;

    if Form.ShowModal = mrOk then
    begin
      if VerifyUninstallPassword(PasswordEdit.Text) then
        Result := True
      else
        MsgBox('Incorrect password. Uninstall was cancelled.', mbError, MB_OK);
    end;
  finally
    Form.Free;
  end;
end;

// Returning False here silently cancels uninstallation -- no password, no Cancel/Close click, and
// no wrong password ever let it proceed. The running-apps check comes first: no point asking for
// a password to uninstall something that can't actually be removed yet.
function InitializeUninstall(): Boolean;
begin
  if not WaitUntilAppsClosed() then
  begin
    Result := False;
    Exit;
  end;
  if IsUninstallPasswordRequired() then
    Result := AskUninstallPassword()
  else
    Result := True;
end;

// Stops and removes any existing ITAssetSyncProcessControl service before [Files] copies
// anything -- installing a new build directly over an existing install (without uninstalling
// first) would otherwise leave the OLD service running untouched, since Windows won't let a
// running exe/dll be overwritten; the newly-copied files would sit there unused until a reboot
// or manual service restart. Harmless no-op on a genuine first install (sc.exe just fails
// quietly -- Inno Setup doesn't treat a non-zero Exec() result as fatal here, matching how
// [Run]/[UninstallRun] already work).
procedure StopAndRemoveExistingService();
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\sc.exe'), 'stop {#MyServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  // sc.exe returning doesn't strictly guarantee the process has fully released its file handles
  // yet -- a short pause here is cheaper than a flaky "file in use" failure during file copying.
  Sleep(1000);
  Exec(ExpandConstant('{sys}\sc.exe'), 'delete {#MyServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    StopAndRemoveExistingService();
end;
