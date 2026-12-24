#ifndef AppVersion
  #error AppVersion is required
#endif
#ifndef BuildSlot
  #error BuildSlot is required
#endif
#if Pos('-', AppVersion) > 0
  #define NumericVersion Copy(AppVersion, 1, Pos('-', AppVersion) - 1)
#else
  #define NumericVersion AppVersion
#endif
[Setup]
AppId={{1E3927AF-4406-4216-A746-191C984A8122}
AppName=GuLuNote
AppVersion={#AppVersion}
VersionInfoVersion={#NumericVersion}
AppPublisher=GuLuNote
DefaultDirName={autopf}\GuLuNote
DefaultGroupName=GuLuNote
OutputDir={#OutputRoot}
OutputBaseFilename=GuLuNote-{#AppVersion}-windows-x64-setup
ArchitecturesAllowed=x64os
ArchitecturesInstallIn64BitMode=x64os
MinVersion=10.0.22000
PrivilegesRequired=admin
Compression=lzma2/normal
SolidCompression=yes
WizardStyle=modern
CloseApplications=no
RestartApplications=no
UninstallDisplayIcon={app}\GuLuNote.exe
SetupLogging=yes
AppMutex=Global\GuLuNote-Runtime-1E3927AF-4406-4216-A746-191C984A8122
DisableProgramGroupPage=yes
DisableDirPage=yes
UsePreviousAppDir=no

[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"; Flags: checkedonce

[Files]
Source: "{#WorkRoot}\bootstrap\GuLuNote.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#WorkRoot}\bootstrap\GuLuNote.Cli.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#WorkRoot}\installed.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#WorkRoot}\uninstall-firewall.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#WorkRoot}\install-isolation-host.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#WorkRoot}\uninstall-isolation-host.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#WorkRoot}\frozen\GuLuNoteApp\*"; DestDir: "{app}\versions\{#BuildSlot}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#VCRedist}"; DestDir: "{tmp}"; DestName: "GuLuNote-vc-runtime.exe"; Flags: deleteafterinstall

[Icons]
Name: "{group}\GuLuNote"; Filename: "{app}\GuLuNote.exe"
Name: "{group}\GuLuNote Maintenance"; Filename: "{app}\GuLuNote.Cli.exe"; Parameters: "maintenance"
Name: "{group}\Uninstall GuLuNote"; Filename: "{uninstallexe}"
Name: "{autodesktop}\GuLuNote"; Filename: "{app}\GuLuNote.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\GuLuNote.Cli.exe"; Parameters: "maintenance"; Description: "Open GuLuNote Maintenance (new library or upgrade)"; Flags: postinstall nowait skipifsilent runasoriginaluser; Check: CanLaunch

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File ""{app}\uninstall-isolation-host.ps1"" -AppRoot ""{app}"" -Version ""{#BuildSlot}"""; Flags: runhidden waituntilterminated; RunOnceId: "GuLuNoteIsolationHostCleanup"
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File ""{app}\uninstall-firewall.ps1"" -AppRoot ""{app}"""; Flags: runhidden waituntilterminated; RunOnceId: "GuLuNoteFirewallCleanup"

[UninstallDelete]
Type: filesandordirs; Name: "{app}\isolation-host"

[Code]
var
  RuntimeNeedsRestart: Boolean;
  IsolationSetupFailed: Boolean;

function NeedRestart(): Boolean;
begin
  Result := RuntimeNeedsRestart;
end;

function CanLaunch(): Boolean;
begin
  Result := not RuntimeNeedsRestart and not IsolationSetupFailed;
end;

function GetCustomSetupExitCode(): Integer;
begin
  if IsolationSetupFailed then
    Result := 1
  else
    Result := 0;
end;

procedure CurPageChanged(CurPageID: Integer);
begin
  if (CurPageID = wpFinished) and IsolationSetupFailed then begin
    WizardForm.FinishedHeadingLabel.Caption := 'GuLuNote setup needs repair';
    WizardForm.FinishedLabel.Caption := 'The isolated AI runtime was not configured. Run this installer again to repair the installation before starting GuLuNote.';
  end;
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
begin
  Result := '';
  if CompareText(RemoveBackslashUnlessRoot(ExpandConstant('{app}')),
    RemoveBackslashUnlessRoot(ExpandConstant('{autopf}\GuLuNote'))) <> 0 then
    Result := 'GuLuNote must be installed in the protected Program Files directory. Remove the /DIR override and run Setup again.';
end;

procedure CurStepChanged(CurStep: TSetupStep);
var
  Code: Integer;
begin
  if CurStep = ssInstall then begin
    ExtractTemporaryFile('GuLuNote-vc-runtime.exe');
    if not Exec(ExpandConstant('{tmp}\GuLuNote-vc-runtime.exe'), '/install /quiet /norestart', '', SW_HIDE, ewWaitUntilTerminated, Code) then
      RaiseException('Could not install the required Microsoft C++ runtime.');
    if (Code <> 0) and (Code <> 1638) and (Code <> 3010) then
      RaiseException('Microsoft C++ runtime installation failed: ' + IntToStr(Code));
    RuntimeNeedsRestart := Code = 3010;
    if DirExists(ExpandConstant('{app}')) then begin
      // A same-version repair must release the installed Python/DLL files
      // before extraction, even though the ordinary application is stopped.
      ExtractTemporaryFile('install-isolation-host.ps1');
      if not Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
        '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + ExpandConstant('{tmp}\install-isolation-host.ps1') + '" -AppRoot "' + ExpandConstant('{app}') + '" -Version "{#BuildSlot}" -StopOnly',
        '', SW_HIDE, ewWaitUntilTerminated, Code) then
        RaiseException('Could not stop the previous isolated AI runtime.');
      if Code <> 0 then
        RaiseException('Could not stop the previous isolated AI runtime: ' + IntToStr(Code));
    end;
  end;
  if CurStep = ssPostInstall then begin
    IsolationSetupFailed := True;
    if not Exec(ExpandConstant('{sys}\icacls.exe'),
      '"' + ExpandConstant('{app}\versions\{#BuildSlot}\_internal\codex') + '" /grant "*S-1-15-2-1:(OI)(CI)(RX)" /T /Q',
      '', SW_HIDE, ewWaitUntilTerminated, Code) then
      RaiseException('Could not prepare isolated Codex program access.');
    if Code <> 0 then
      RaiseException('Could not prepare isolated Codex program access: ' + IntToStr(Code));
    if not Exec(ExpandConstant('{sys}\WindowsPowerShell\v1.0\powershell.exe'),
      '-NoProfile -NonInteractive -ExecutionPolicy Bypass -File "' + ExpandConstant('{app}\install-isolation-host.ps1') + '" -AppRoot "' + ExpandConstant('{app}') + '" -Version "{#BuildSlot}"',
      '', SW_HIDE, ewWaitUntilTerminated, Code) then
      RaiseException('Could not configure the isolated AI runtime.');
    if Code <> 0 then
      RaiseException('Could not configure the isolated AI runtime: ' + IntToStr(Code));
    IsolationSetupFailed := False;
  end;
end;
