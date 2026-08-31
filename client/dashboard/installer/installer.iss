#define MyAppName "Endpoint Smart Guard"
#define MyAppVersion "2.0.5"
#define MyAppPublisher "Bitsoft"
#define MyAppExeName "Endpoint Smart Guard.exe"
#define MyAppIcon "..\build\icon.ico"
#define MySourceDir "..\dist\win-unpacked"
#define MyServiceSourceDir "..\..\process-control-service\bin\Release\net9.0-windows\win-x64\publish"
#define MyServiceExeName "ProcessControlService.exe"
#define MyServiceName "ITAssetSyncProcessControl"

[Setup]
AppId={{D90A8F4D-A60D-4B0E-8017-2049C8EB3830}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppPublisher={#MyAppPublisher}
DefaultDirName={autopf}\{#MyAppName}
DefaultGroupName={#MyAppName}
DisableProgramGroupPage=yes
OutputDir=..\..\installer
OutputBaseFilename=EndpointSmartGuard-Setup-{#MyAppVersion}
SetupIconFile={#MyAppIcon}
UninstallDisplayIcon={app}\{#MyAppExeName}
Compression=lzma2
SolidCompression=yes
WizardStyle=modern
ArchitecturesInstallIn64BitMode=x64compatible
PrivilegesRequired=admin

[Languages]
Name: "en"; MessagesFile: "compiler:Default.isl"
Name: "th"; MessagesFile: "compiler:Languages\Thai.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"

[Files]
Source: "{#MySourceDir}\*"; DestDir: "{app}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#MyServiceSourceDir}\*"; DestDir: "{app}\service"; Flags: ignoreversion recursesubdirs createallsubdirs

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{cm:UninstallProgram,{#MyAppName}}"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Run]
; Register the background enforcement service (Process Control / USB Control / part of System
; Monitoring all depend on it - see CLAUDE.md). Registration + the one-time elevation this
; installer already requires is the *only* admin prompt needed; the service then runs
; continuously from boot with no further prompts.
Filename: "{sys}\sc.exe"; Parameters: "create {#MyServiceName} binPath= ""{app}\service\{#MyServiceExeName}"" start= auto DisplayName= ""ITAssetSync Process Control"""; Flags: runhidden; StatusMsg: "Installing background service..."
Filename: "{sys}\sc.exe"; Parameters: "description {#MyServiceName} ""Monitors and blocks risky process launches for ITAssetSync."""; Flags: runhidden
; Restrict Stop/Pause/Reconfigure to SYSTEM/Administrators only - a standard logged-on user can
; query status but cannot tamper with it (see CLAUDE.md's Anti-Kill note).
Filename: "{sys}\sc.exe"; Parameters: "sdset {#MyServiceName} ""D:(A;;GA;;;SY)(A;;GA;;;BA)(A;;CCLCSWLOCRRC;;;IU)"""; Flags: runhidden
; Auto-restart if the process is ever killed directly (e.g. Task Manager) rather than stopped
; through the Service Control Manager.
Filename: "{sys}\sc.exe"; Parameters: "failure {#MyServiceName} reset= 86400 actions= restart/5000/restart/5000/restart/60000"; Flags: runhidden
Filename: "{sys}\sc.exe"; Parameters: "failureflag {#MyServiceName} 1"; Flags: runhidden
Filename: "{sys}\sc.exe"; Parameters: "start {#MyServiceName}"; Flags: runhidden; StatusMsg: "Starting background service..."
; runasoriginaluser -- see CLAUDE.md and client\installer.iss's identical fix: without this,
; the post-install launch inherits this installer's elevation (PrivilegesRequired=admin, needed
; for the service registration above), but every later double-click launches at normal user
; privilege. Windows' UIPI then blocks that unprivileged relaunch from reaching the still-running
; elevated instance via Electron's single-instance-lock IPC, so reopening silently does nothing
; while the original elevated (hidden-to-tray) process keeps running.
Filename: "{app}\{#MyAppExeName}"; Description: "{cm:LaunchProgram,{#MyAppName}}"; Flags: nowait postinstall skipifsilent runasoriginaluser

[UninstallRun]
Filename: "{sys}\sc.exe"; Parameters: "stop {#MyServiceName}"; Flags: runhidden; RunOnceId: "StopITAssetSyncProcessControlService"
Filename: "{sys}\sc.exe"; Parameters: "delete {#MyServiceName}"; Flags: runhidden; RunOnceId: "DeleteITAssetSyncProcessControlService"

[Code]
// Refuses to uninstall while the dashboard (or its tray icon) is still running, the same way
// many security products do - deleting files out from under a running process is unreliable
// (Windows file-in-use errors) and would also silently leave the always-on Windows Service
// enforcing rules for an app that's half-removed. Checked via the same exe re-invoked with a
// hidden `--is-another-instance-running` flag (see src/main/index.ts), which just probes
// requestSingleInstanceLock() - no window, no password needed for this check itself.
function IsAppRunning(): Boolean;
var
  ResultCode: Integer;
  ExePath: String;
begin
  Result := False;
  ExePath := ExpandConstant('{app}\{#MyAppExeName}');
  if not FileExists(ExePath) then
    Exit;
  if Exec(ExePath, '--is-another-instance-running', '', SW_HIDE, ewWaitUntilTerminated, ResultCode) then
    Result := (ResultCode = 0);
end;

// Same reasoning as InitializeUninstall() below, but for a fresh install/upgrade: if an older
// version of the dashboard is still running, the [Files] section's copy of {app}\* would
// silently skip/fail on locked files (out\main\index.js etc.), leaving a half-upgraded app that
// still looks installed. IsAppRunning() itself already no-ops (returns False) when
// {app}\{#MyAppExeName} doesn't exist yet, so this is a no-op for a genuine first-time install.
//
// Deliberately NOT in InitializeSetup(): a real compile-time-adjacent bug hit here - Inno Setup's
// {app} constant is not resolved yet that early (it's only established once the wizard has
// collected the destination directory), so any ExpandConstant('{app}\...') call from inside
// IsAppRunning() during InitializeSetup() throws "Internal error: An attempt was made to expand
// the 'app' constant before it was initialized" and the installer can't even start.
// PrepareToInstall() is the hook actually designed for this - it runs after the wizard has
// finished collecting information (so {app} is fully resolved, including the auto-filled
// existing install path on an upgrade) but before any files are copied.
function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  while IsAppRunning() do
  begin
    if MsgBox('{#MyAppName} is still running, including in the system tray. Please close it completely (right-click the tray icon and Quit), then click Retry.', mbError, MB_RETRYCANCEL) = IDCANCEL then
    begin
      Result := 'Setup cannot continue while {#MyAppName} is running.';
      Exit;
    end;
  end;
end;

// Gates uninstallation behind the same admin password the dashboard itself uses (LockManager).
// The password is never checked here in Pascal Script - it's written to a temp file and handed
// to the installed exe via a hidden `--verify-uninstall-password-file` CLI flag (see
// src/main/index.ts), which decrypts the real password hash (safeStorage/DPAPI) and verifies it.
// This keeps the one source of truth for "is this the right password" inside the app itself.
function IsUninstallPasswordRequired(): Boolean;
var
  ResultCode: Integer;
  ExePath: String;
begin
  // Fail open if the app binary is missing - nothing to verify a password against.
  Result := False;
  ExePath := ExpandConstant('{app}\{#MyAppExeName}');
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
  ExePath := ExpandConstant('{app}\{#MyAppExeName}');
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
    PromptLabel.Caption := 'Enter the administrator password to continue uninstalling {#MyAppName}.';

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

// Returning False here silently cancels uninstallation - no password, no Cancel/Close click,
// and no wrong password ever let it proceed. The running-app check comes first: no point
// asking for a password to uninstall something that can't actually be removed yet.
function InitializeUninstall(): Boolean;
begin
  while IsAppRunning() do
  begin
    if MsgBox('{#MyAppName} is still running, including in the system tray. Please close it completely (right-click the tray icon and Quit), then click Retry.', mbError, MB_RETRYCANCEL) = IDCANCEL then
    begin
      Result := False;
      Exit;
    end;
  end;
  if IsUninstallPasswordRequired() then
    Result := AskUninstallPassword()
  else
    Result := True;
end;

// Stops and removes any existing ITAssetSyncProcessControl service before [Files] copies
// anything - a real bug hit on a real upgrade: installing a new build directly over an existing
// install (without uninstalling first) left the OLD service running untouched, because Windows
// won't let a running exe/dll be overwritten. The dashboard's own files updated fine (silently
// masking the problem), but Process Control kept enforcing the old build's logic the whole time -
// while still showing "Active" in the tray, since that only reflects *a* service being alive,
// not *which* one. InitializeSetup() above handles the same risk for the dashboard's own files.
// Harmless no-op on a genuine first install (sc.exe just fails quietly - Inno Setup doesn't
// treat a non-zero Exec() result as fatal here, matching how [Run]/[UninstallRun] already work).
procedure StopAndRemoveExistingService();
var
  ResultCode: Integer;
begin
  Exec(ExpandConstant('{sys}\sc.exe'), 'stop {#MyServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  // sc.exe returning doesn't strictly guarantee the process has fully released its file handles
  // yet - a short pause here is cheaper than a flaky "file in use" failure during file copying.
  Sleep(1000);
  Exec(ExpandConstant('{sys}\sc.exe'), 'delete {#MyServiceName}', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssInstall then
    StopAndRemoveExistingService();
end;
