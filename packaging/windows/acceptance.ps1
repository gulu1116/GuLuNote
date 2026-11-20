param(
    [Parameter(Mandatory=$true)][string]$InstallerPath,
    [ValidateSet('CleanOffline','Full')][string]$Profile = 'CleanOffline',
    [Parameter(Mandatory=$true)][string]$EvidencePath,
    [string]$TestPython
)
. "$PSScriptRoot\common.ps1"
if ($env:OS -ne 'Windows_NT') { throw 'Run acceptance on a disposable Windows VM' }
New-Item -ItemType Directory -Force -Path $EvidencePath | Out-Null
$Hash = (Get-FileHash $InstallerPath -Algorithm SHA256).Hash.ToLowerInvariant()
$Result = @{installer_sha256=$Hash;profile=$Profile;os=[Environment]::OSVersion.Version.ToString();cases=@{};status='incomplete'}
$Install = Start-Process -FilePath $InstallerPath -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',"/LOG=`"$EvidencePath\install.log`"") -PassThru -Wait
if ($Install.ExitCode -notin @(0,3010)) { throw "Installer failed: $($Install.ExitCode)" }
$Cli = Join-Path $env:ProgramFiles 'GuLuNote\GuLuNote.Cli.exe'
$env:GULUNOTE_DESKTOP_ROOT = Join-Path $EvidencePath 'test\GuLuNote'
$Service = Start-Process -FilePath $Cli -ArgumentList @('start','--no-browser') -PassThru -RedirectStandardOutput "$EvidencePath\service.stdout.log" -RedirectStandardError "$EvidencePath\service.stderr.log"
try {
    $Ready = $false
    for ($i=0; $i -lt 180; $i++) {
        Start-Sleep -Seconds 1
        if ($Service.HasExited) { throw 'Installed service exited; inspect service.stderr.log' }
        $State = (& $Cli status --json | ConvertFrom-Json)
        if ($State.state -eq 'running') { $Ready=$true; break }
    }
    if (-not $Ready) { throw 'Installed services did not become ready' }
    Invoke-Checked $Cli @('doctor','--json')
    $Bootstrap = Invoke-RestMethod -Uri "$($State.local_url)/api/v1/bootstrap" -SessionVariable Session
    if (-not $Bootstrap.data.sections_ready -or -not $Bootstrap.data.capabilities.desktop_management) { throw 'Installed bootstrap invalid' }
    if ($TestPython) {
        Invoke-Checked $TestPython @("$PSScriptRoot\tests\service_smoke.py",'--origin',$State.local_url,'--evidence',"$EvidencePath\functional")
        foreach ($Key in @('W03','W05','W06')) {
            $Result.cases[$Key] = @{status='partial';evidence='functional/service-smoke.json; additional matrix cases remain'}
        }
    }
    Invoke-Checked $Cli @('backup','--output',"$EvidencePath\library.zip")
    Invoke-Checked $Cli @('restore','--input',"$EvidencePath\library.zip")
    Invoke-Checked $Cli @('restore','--input',"$EvidencePath\library.zip",'--replace-existing')
    if ($TestPython) {
        Invoke-Checked $TestPython @("$PSScriptRoot\tests\service_smoke.py",'--origin',$State.local_url,'--evidence',"$EvidencePath\functional",'--verify-restored')
    }
    $Result.cases.W08 = @{status='partial';evidence='local complete backup/restore; cross-platform matrix remains'}
    $Result.cases.W01 = @{status='partial';evidence='installation and first startup; clean-system and Home/Pro matrix require separate evidence'}
    $Result.cases.W14 = @{status='partial';evidence='start/stop smoke; crash scenarios still required'}
    for ($i=2; $i -le 21; $i++) {
        $Key='W{0:D2}' -f $i
        if (-not $Result.cases.ContainsKey($Key)) { $Result.cases[$Key]=@{status='unverified';evidence='See full acceptance matrix'} }
    }
} finally {
    & $Cli stop
    if (-not $Service.WaitForExit(90000)) { throw 'Installed service failed to stop safely' }
    $Result | ConvertTo-Json -Depth 8 | Set-Content -Encoding UTF8 "$EvidencePath\report.json"
}
Write-Host 'Installation smoke finished. report.json records unverified full-acceptance items explicitly.'
