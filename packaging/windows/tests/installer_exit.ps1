param(
    [Parameter(Mandatory=$true)][string]$Iscc,
    [Parameter(Mandatory=$true)][string]$EvidencePath
)
$ErrorActionPreference='Stop'
New-Item -ItemType Directory -Force $EvidencePath | Out-Null
$Source=Get-Content (Join-Path $PSScriptRoot '..\installer.iss') -Raw -Encoding UTF8
$Code=$Source.Substring($Source.IndexOf('[Code]')+6)
$Code=$Code.Substring(0,$Code.IndexOf('function PrepareToInstall'))
$Cases=@()
foreach ($Failed in @($false,$true)) {
    $Name=if ($Failed) {'failure'} else {'success'}
    $Flag=if ($Failed) {'True'} else {'False'}
    $Script=@"
[Setup]
AppId=GuLuNote-Installer-Exit-Acceptance
AppName=GuLuNote installer exit acceptance
AppVersion=0.0.0
DefaultDirName={tmp}\GuLuNoteInstallerExitTest
CreateAppDir=no
Uninstallable=no
PrivilegesRequired=lowest
DisableDirPage=yes
DisableProgramGroupPage=yes
OutputDir=$EvidencePath
OutputBaseFilename=$Name
[Code]
$Code
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then begin
    IsolationSetupFailed := $Flag;
    if CanLaunch then Log('can_launch=true') else Log('can_launch=false');
    if IsolationSetupFailed then RaiseException('Deliberate isolated runtime setup failure');
  end;
end;
"@
    $Path=Join-Path $EvidencePath "$Name.iss"
    Set-Content -LiteralPath $Path -Encoding UTF8 -Value $Script
    $Compile=Start-Process $Iscc -ArgumentList @("`"$Path`"") -RedirectStandardOutput "$EvidencePath\$Name.compile.stdout.log" -RedirectStandardError "$EvidencePath\$Name.compile.stderr.log" -Wait -PassThru
    if ($Compile.ExitCode -ne 0) {throw "$Name installer exit probe did not compile"}
    $Log=Join-Path $EvidencePath "$Name.install.log"
    $Install=Start-Process "$EvidencePath\$Name.exe" -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',"/LOG=`"$Log`"") -Wait -PassThru
    $Expected=if ($Failed) {1} else {0}
    if ($Install.ExitCode -ne $Expected) {throw "$Name returned $($Install.ExitCode), expected $Expected"}
    $ExpectedLaunch=if ($Failed) {'can_launch=false'} else {'can_launch=true'}
    if (-not (Select-String -LiteralPath $Log -SimpleMatch $ExpectedLaunch -Quiet)) {throw "$Name launch guard failed"}
    $Cases+=@{case=$Name;exit_code=$Install.ExitCode;launch_allowed=(-not $Failed);passed=$true}
    Remove-Item -LiteralPath "$EvidencePath\$Name.exe"
}
@{passed=$true;cases=$Cases} | ConvertTo-Json -Depth 6 | Set-Content -Encoding UTF8 "$EvidencePath\result.json"
'Installer success/failure exit codes and launch guard passed'
