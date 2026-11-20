#ifndef AppVersion
  #error AppVersion is required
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

[Tasks]
Name: desktopicon; Description: "Create a desktop shortcut"; Flags: checkedonce

[Files]
Source: "{#WorkRoot}\bootstrap\GuLuNote.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#WorkRoot}\bootstrap\GuLuNote.Cli.exe"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#WorkRoot}\installed.json"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#WorkRoot}\uninstall-firewall.ps1"; DestDir: "{app}"; Flags: ignoreversion
Source: "{#WorkRoot}\frozen\GuLuNoteApp\*"; DestDir: "{app}\versions\{#AppVersion}"; Flags: ignoreversion recursesubdirs createallsubdirs
Source: "{#VCRedist}"; DestDir: "{tmp}"; DestName: "GuLuNote-vc-runtime.exe"; Flags: deleteafterinstall

[Icons]
Name: "{group}\GuLuNote"; Filename: "{app}\GuLuNote.exe"
Name: "{group}\Uninstall GuLuNote"; Filename: "{uninstallexe}"
Name: "{autodesktop}\GuLuNote"; Filename: "{app}\GuLuNote.exe"; Tasks: desktopicon

[Run]
Filename: "{app}\GuLuNote.exe"; Description: "Start GuLuNote"; Flags: postinstall nowait skipifsilent runasoriginaluser; Check: CanLaunch

[UninstallRun]
Filename: "{sys}\WindowsPowerShell\v1.0\powershell.exe"; Parameters: "-NoProfile -NonInteractive -ExecutionPolicy Bypass -File ""{app}\uninstall-firewall.ps1"" -AppRoot ""{app}"""; Flags: runhidden waituntilterminated; RunOnceId: "GuLuNoteFirewallCleanup"

[Code]
var
  RuntimeNeedsRestart: Boolean;

function NeedRestart(): Boolean;
begin
  Result := RuntimeNeedsRestart;
end;

function CanLaunch(): Boolean;
begin
  Result := not RuntimeNeedsRestart;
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
  end;
  if CurStep = ssPostInstall then begin
    if not Exec(ExpandConstant('{sys}\icacls.exe'),
      '"' + ExpandConstant('{app}\versions\{#AppVersion}\_internal\codex') + '" /grant "*S-1-15-2-1:(OI)(CI)(RX)" /T /Q',
      '', SW_HIDE, ewWaitUntilTerminated, Code) then
      RaiseException('Could not prepare isolated Codex program access.');
    if Code <> 0 then
      RaiseException('Could not prepare isolated Codex program access: ' + IntToStr(Code));
  end;
end;
