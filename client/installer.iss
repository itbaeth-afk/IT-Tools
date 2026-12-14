; Inno Setup script for the ITAssetSync bundle: the process-control-service Windows Service and
; the Endpoint Smart Guard dashboard, in one admin-required package -- see CLAUDE.md "Endpoint
; Control" Phase 5 and "Endpoint Smart Guard: single unified program". The standalone collector
; (ITAssetSync.exe) was DROPPED from this bundle once the dashboard's System Info page (asset
; sync) and Windows Setting tab (Windows Config deep-links) gave it full functional coverage --
; installing both as separate programs with their own icons/launch checkboxes was confusing once
; "one program" was actually true. The raw ITAssetSync.exe is still fine to build and distribute
; standalone (client\build.ps1) for an org that specifically wants only the collector with no
; interest in Endpoint Control at all -- this installer just no longer bundles it alongside the
; dashboard.
;
; Before compiling, both components must already be built:
;   1. Dashboard:               (in client\dashboard)  npm run dist:win  -> dist\win-unpacked\
;   2. process-control-service: (in client\process-control-service)
;      dotnet publish -c Release -r win-x64 --self-contained true
;      -> bin\Release\net9.0-windows\win-x64\publish\
;      (self-contained since 2026-09-07 -- the target machine must never need a separate .NET
;      Runtime install for this service to start; see CLAUDE.md's Process Control write-up)
; Then compile this script with ISCC.exe (Inno Setup 6).
;
; Bump AppVersion here on every real change to this bundle -- there is no automatic version link
; to the dashboard's own package.json or process-control-service's .csproj.

#define MyAppName "IT Asset Sync"
#define MyAppVersion "5.20"
#define MyAppPublisher "IT Department"
; No longer bundled -- kept only so upgrade cleanup (InstallDelete below) can remove a leftover
; copy + its shortcuts from a machine that installed an older, collector-included version of this
; same installer (same AppId, so Inno treats this as an upgrade, not a fresh install).
#define MyCollectorExeName "ITAssetSync.exe"
#define MyCollectorMutex "Global\ITAssetSync_SingleInstance"
#define MyDashboardName "Endpoint Smart Guard"
#define MyDashboardExeName "Endpoint Smart Guard.exe"
#define MyDashboardSourceDir "dashboard\dist\win-unpacked"
#define MyServiceSourceDir "process-control-service\bin\Release\net9.0-windows\win-x64\publish"
#define MyServiceExeName "ProcessControlService.exe"
#define MyServiceName "ITAssetSyncProcessControl"
; Official signed RustDesk installer for Remote Support -- place it in <repo>\RustDesk\ before
; compiling (gitignored, third-party binary). Bump the name here when bundling a newer one.
#define MyRustDeskSetup "rustdesk-1.5.3-x86_64.exe"
; Set only when THIS installer installed RustDesk; uninstall offers to remove RustDesk only then.
#define MyRegKey "Software\ITAssetSync"
#define MyRustDeskFlag "RustDeskInstalledByITAssetSync"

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
; Repo-root output/ (one level up from this .iss file, which lives in client/), not client/output/
; -- explicit user request (2026-09-07): the compiled installer must always land in the same
; place regardless of how ISCC.exe is invoked (no /O override to remember), since that's where
; they actually look for it. Relative (not an absolute D:\... path) so this still resolves
; correctly if the repo is ever cloned to a different drive/folder name.
OutputDir=..\output
OutputBaseFilename=ITAssetSync-Setup-v{#MyAppVersion}
SetupIconFile=..\settings.ico
UninstallDisplayIcon={app}\Dashboard\{#MyDashboardExeName}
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
; Dashboard -- `npm run dist:win` in client\dashboard must be run first.
Source: "{#MyDashboardSourceDir}\*"; DestDir: "{app}\Dashboard"; Flags: ignoreversion recursesubdirs createallsubdirs
; process-control-service -- `dotnet publish` in client\process-control-service must be run first.
Source: "{#MyServiceSourceDir}\*"; DestDir: "{app}\Service"; Flags: ignoreversion recursesubdirs createallsubdirs
; RustDesk setup -- kept in {app}\RustDesk (admin-only, trusted by Process Control), the same
; folder the dashboard's "Update RustDesk" button downloads newer installers into.
Source: "..\RustDesk\{#MyRustDeskSetup}"; DestDir: "{app}\RustDesk"; Flags: ignoreversion

[Icons]
Name: "{group}\{#MyDashboardName}"; Filename: "{app}\Dashboard\{#MyDashboardExeName}"
Name: "{group}\Uninstall {#MyAppName}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyDashboardName}"; Filename: "{app}\Dashboard\{#MyDashboardExeName}"; Tasks: desktopicon

; Cleans up a leftover collector exe + its shortcuts from a machine that installed an older,
; collector-included version of this same installer (same AppId => Inno treats this as an
; upgrade, not a fresh install, so files/icons Inno itself no longer declares don't get removed
; automatically on their own).
[InstallDelete]
Type: files; Name: "{app}\{#MyCollectorExeName}"
Type: files; Name: "{group}\{#MyAppName}.lnk"
Type: files; Name: "{autodesktop}\{#MyAppName}.lnk"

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
; runasoriginaluser matters here specifically because PrivilegesRequired=admin means this whole
; installer (and everything in [Run] by default) runs elevated -- without this flag, the
; post-install launch would inherit that elevation, but every LATER launch (double-clicking the
; Desktop/Start Menu shortcut) runs at normal user privilege. Windows' UIPI then blocks the
; unprivileged relaunch from reaching the still-running elevated instance via Electron's
; single-instance-lock IPC, so double-clicking to reopen silently does nothing while the original
; (elevated, hidden-to-tray) process keeps running -- a real reported bug, confirmed by tracing
; PrivilegesRequired=admin + this missing flag together; see CLAUDE.md.
Filename: "{app}\Dashboard\{#MyDashboardExeName}"; Description: "Launch {#MyDashboardName}"; Flags: nowait postinstall skipifsilent runasoriginaluser

[UninstallRun]
Filename: "{sys}\sc.exe"; Parameters: "stop {#MyServiceName}"; Flags: runhidden; RunOnceId: "StopITAssetSyncProcessControlService"
Filename: "{sys}\sc.exe"; Parameters: "delete {#MyServiceName}"; Flags: runhidden; RunOnceId: "DeleteITAssetSyncProcessControlService"

[UninstallDelete]
; The service's kept copy of the signed RustDesk config holds the permanent password -- remove
; exactly that file (and its folder only if empty). Nothing else under ProgramData is touched.
Type: files; Name: "{commonappdata}\ITAssetSync\RemoteSupport\applied\config-request.json"
Type: dirifempty; Name: "{commonappdata}\ITAssetSync\RemoteSupport\applied"

[Code]
// The collector is no longer bundled by this installer (see the header comment), but a machine
// upgrading from an older version of this same installer may still have one on disk and running
// -- InstallDelete above can't remove a running exe's file any more than [Files] could overwrite
// one, so this check stays purely for that upgrade-cleanup path. Checked via its own named
// Windows Mutex (see ITAssetSync.ps1's "Single-instance guard") using Inno's built-in
// CheckForMutexes(), which works identically at both install and uninstall time (unlike the
// [Setup] AppMutex directive, which only covers install) -- harmless/always False on a machine
// that never had the collector installed at all.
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

// Retry/cancel loops, used before install (PrepareToInstall) and before uninstall
// (InitializeUninstall) -- overwriting or deleting a running exe's files fails with a Windows
// file-in-use error either way, so both paths must clear this the same way.
function WaitUntilCollectorClosed(): Boolean;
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
end;

function WaitUntilDashboardClosed(): Boolean;
begin
  Result := True;
  while IsDashboardRunning() do
  begin
    if MsgBox('{#MyDashboardName} is still running, including in the system tray. Please close it completely (right-click the tray icon and Quit), then click Retry.', mbError, MB_RETRYCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
  end;
end;

function WaitUntilAppsClosed(): Boolean;
begin
  Result := WaitUntilCollectorClosed() and WaitUntilDashboardClosed();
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

function AskUninstallPassword(var Password: String): Boolean;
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
      begin
        Password := PasswordEdit.Text;
        Result := True;
      end
      else
        MsgBox('Incorrect password. Uninstall was cancelled.', mbError, MB_OK);
    end;
  finally
    Form.Free;
  end;
end;

// Asks a running dashboard to quit itself with the already-verified password (it checks the
// password again, the same way the tray Quit does), then waits up to 15s for it to exit. This
// is what lets the admin uninstall without first quitting from the tray.
function QuitDashboardForUninstall(const Password: String): Boolean;
var
  ResultCode, I: Integer;
  TempFile, ExePath: String;
begin
  Result := not IsDashboardRunning();
  if Result then
    Exit;
  ExePath := ExpandConstant('{app}\Dashboard\{#MyDashboardExeName}');
  TempFile := ExpandConstant('{tmp}\esg-uninstall-quit.tmp');
  SaveStringToFile(TempFile, Password, False);
  try
    Exec(ExePath, '--quit-running-instance-file "' + TempFile + '"', '', SW_HIDE,
      ewWaitUntilTerminated, ResultCode);
  finally
    if FileExists(TempFile) then
      DeleteFile(TempFile);
  end;
  for I := 1 to 30 do
  begin
    if not IsDashboardRunning() then
    begin
      Result := True;
      Exit;
    end;
    Sleep(500);
  end;
end;

// Returning False here silently cancels uninstallation -- no password, no Cancel/Close click, and
// no wrong password ever let it proceed. The password comes first, before the running-app
// check, so the uninstaller can close a running dashboard itself once the admin has proved who
// they are; the manual "quit it from the tray" loop is only the fallback if that fails.
function InitializeUninstall(): Boolean;
var
  Password: String;
begin
  Result := False;
  if not WaitUntilCollectorClosed() then
    Exit;
  Password := '';
  if IsUninstallPasswordRequired() then
    if not AskUninstallPassword(Password) then
      Exit;
  if not QuitDashboardForUninstall(Password) then
    if not WaitUntilDashboardClosed() then
      Exit;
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

function RustDeskExePath(): String;
begin
  Result := ExpandConstant('{commonpf64}\RustDesk\rustdesk.exe');
end;

// Remote Support: installs RustDesk only when it isn't there yet. An existing RustDesk is left
// installed as-is (the service then points it at our server), and is never marked as ours, so
// uninstall will not offer to remove it.
procedure InstallRustDeskIfMissing();
var
  ResultCode, Waited: Integer;
begin
  if FileExists(RustDeskExePath()) then
  begin
    Log('RustDesk already installed; leaving it in place: ' + RustDeskExePath());
    Exit;
  end;
  WizardForm.StatusLabel.Caption := 'Installing RustDesk (Remote Support)...';
  if not Exec(ExpandConstant('{app}\RustDesk\{#MyRustDeskSetup}'), '--silent-install', '',
              SW_HIDE, ewWaitUntilTerminated, ResultCode) then
  begin
    Log('RustDesk setup could not be started: ' + SysErrorMessage(ResultCode));
    Exit;
  end;
  // RustDesk's installer can return before its helper finishes copying files.
  Waited := 0;
  while (not FileExists(RustDeskExePath())) and (Waited < 90000) do
  begin
    Sleep(1000);
    Waited := Waited + 1000;
  end;
  if FileExists(RustDeskExePath()) then
  begin
    RegWriteDWordValue(HKLM64, '{#MyRegKey}', '{#MyRustDeskFlag}', 1);
    Log('RustDesk installed by this setup.');
  end
  else
    Log('RustDesk did not finish installing within 90 seconds.');
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    StopAndRemoveExistingService();
  if CurStep = ssPostInstall then
    InstallRustDeskIfMissing();
end;

// Removes RustDesk only if this setup installed it AND the admin says yes (default No, which is
// also what a silent uninstall gets). A RustDesk that was on the machine before is never touched.
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  Flag: Cardinal;
  ResultCode: Integer;
begin
  if CurUninstallStep <> usUninstall then
    Exit;
  if not RegQueryDWordValue(HKLM64, '{#MyRegKey}', '{#MyRustDeskFlag}', Flag) or (Flag <> 1) then
    Exit;
  if FileExists(RustDeskExePath()) and
     (SuppressibleMsgBox('RustDesk (Remote Support) was installed together with {#MyAppName}.' + #13#10 + #13#10 +
        'Remove RustDesk too? Choose No to keep it.', mbConfirmation, MB_YESNO or MB_DEFBUTTON2, IDNO) = IDYES) then
  begin
    Exec(RustDeskExePath(), '--uninstall', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
    Log('Removed RustDesk installed by this setup: ' + RustDeskExePath());
  end
  else
    Log('RustDesk kept.');
  RegDeleteValue(HKLM64, '{#MyRegKey}', '{#MyRustDeskFlag}');
  RegDeleteKeyIfEmpty(HKLM64, '{#MyRegKey}');
end;
