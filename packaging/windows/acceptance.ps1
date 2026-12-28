param(
    [Parameter(Mandatory=$true)][string]$InstallerPath,
    [ValidateSet('CleanOffline','Connected','Full')][string]$Profile = 'CleanOffline',
    [Parameter(Mandatory=$true)][string]$EvidencePath,
    [string]$TestPython
)
. "$PSScriptRoot\common.ps1"
if ($env:OS -ne 'Windows_NT') { throw 'Run acceptance on a disposable Windows VM' }
$RunBrowser = $Profile -in @('Connected','Full')
if ($RunBrowser -and -not $TestPython) { throw 'Browser acceptance requires -TestPython with the locked test dependencies' }
New-Item -ItemType Directory -Force -Path $EvidencePath | Out-Null
$Hash = (Get-FileHash $InstallerPath -Algorithm SHA256).Hash.ToLowerInvariant()
$Result = @{installer_sha256=$Hash;profile=$Profile;os=[Environment]::OSVersion.Version.ToString();cases=@{};status='incomplete'}
$Install = Start-Process -FilePath $InstallerPath -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',"/LOG=`"$EvidencePath\install.log`"") -PassThru -Wait
if ($Install.ExitCode -notin @(0,3010)) { throw "Installer failed: $($Install.ExitCode)" }
$Cli = Join-Path $env:ProgramFiles 'GuLuNote\GuLuNote.Cli.exe'
. "$PSScriptRoot\tests\maintenance_smoke.ps1"
Initialize-SmokeLibrary $Cli $EvidencePath
function Start-InstalledService($LogName) {
    Start-Process -FilePath $Cli -ArgumentList @('start','--no-browser') -PassThru -RedirectStandardOutput "$EvidencePath\$LogName.stdout.log" -RedirectStandardError "$EvidencePath\$LogName.stderr.log"
}
function Wait-InstalledService($Process) {
    for ($i=0; $i -lt 180; $i++) {
        Start-Sleep -Seconds 1
        if ($Process.HasExited) { throw 'Installed service exited; inspect service logs' }
        $State = (& $Cli status --json | ConvertFrom-Json)
        if ($State.state -eq 'running') { return $State }
    }
    throw 'Installed services did not become ready'
}
$Service = Start-InstalledService 'service'
try {
    $State = Wait-InstalledService $Service
    Invoke-Checked $Cli @('doctor','--json')
    $Bootstrap = Invoke-RestMethod -Uri "$($State.local_url)/api/v1/bootstrap" -SessionVariable Session
    if (-not $Bootstrap.data.sections_ready -or -not $Bootstrap.data.capabilities.desktop_management) { throw 'Installed bootstrap invalid' }
    if ($TestPython) {
        Invoke-Checked $TestPython @("$PSScriptRoot\tests\service_smoke.py",'--origin',$State.local_url,'--evidence',"$EvidencePath\functional")
        if ($RunBrowser) {
            $Installed = Get-Content -Raw "$env:ProgramFiles\GuLuNote\installed.json" | ConvertFrom-Json
            $PreviousBrowsers = $env:PLAYWRIGHT_BROWSERS_PATH
            try {
                $env:PLAYWRIGHT_BROWSERS_PATH = Join-Path $env:ProgramFiles "GuLuNote\versions\$($Installed.slot)\_internal\playwright"
                Invoke-Checked $TestPython @("$PSScriptRoot\tests\browser_smoke.py",'--origin',$State.local_url,'--output',"$EvidencePath\browser")
                $Life = @("$PSScriptRoot\tests\life_report.py",'--origin',$State.local_url,'--directory',$EvidencePath)
                Invoke-Checked $TestPython ($Life + @('--phase','save'))
                Invoke-Checked $Cli @('stop')
                if (-not $Service.WaitForExit(90000)) { throw 'Service did not stop for persistence check' }
                $Service = Start-InstalledService 'restart'
                $Restarted = Wait-InstalledService $Service
                if ($State.local_url -ne $Restarted.local_url) { throw 'Local origin changed on restart' }
                Invoke-Checked $TestPython ($Life + @('--phase','verify'))
                Invoke-Checked $TestPython @("$PSScriptRoot\tests\service_smoke.py",'--origin',$State.local_url,'--evidence',"$EvidencePath\functional",'--verify-restored')
                $Result.restart = 'passed'
                $Result.browser = 'passed'
            } finally {
                $env:PLAYWRIGHT_BROWSERS_PATH = $PreviousBrowsers
            }
        }
        foreach ($Key in @('W03','W05','W06')) {
            $Result.cases[$Key] = @{status='partial';evidence='functional/service-smoke.json; additional matrix cases remain'}
        }
    }
    Invoke-Checked $Cli @('backup','--output',"$EvidencePath\library.zip")
    $Preview = (& $Cli restore --input "$EvidencePath\library.zip" | ConvertFrom-Json).preview
    $Expected = (Get-FileHash "$EvidencePath\library.zip" -Algorithm SHA256).Hash
    if ($LASTEXITCODE -ne 0 -or $Preview.mode -ne 'restore' -or $Preview.package -ne $Expected -or -not $Preview.preview_id) {
        throw 'Backup and restore preview mismatch'
    }
    Write-Host 'Installed backup and restore preview match'
    if ($Profile -eq 'Connected') {
        $Result.cases.W08 = @{status='partial';evidence='backup hash and preview verified; disconnected trial and activation pending'}
    } else {
        Test-OfflineRestore $Cli $Service $EvidencePath
        $Result.cases.W08 = @{status='partial';evidence='offline candidate verified; after authorized release run service_smoke.py --verify-restored; cross-platform matrix pending'}
    }
    $Result.cases.W01 = @{status='partial';evidence='installation and first startup; clean-system and Home/Pro matrix require separate evidence'}
    $Result.cases.W14 = @{status='partial';evidence='start/stop smoke; crash scenarios still required'}
    for ($i=2; $i -le 21; $i++) {
        $Key='W{0:D2}' -f $i
        if (-not $Result.cases.ContainsKey($Key)) { $Result.cases[$Key]=@{status='unverified';evidence='See full acceptance matrix'} }
    }
} finally {
    if (-not $Service.HasExited) { & $Cli stop }
    if (-not $Service.WaitForExit(90000)) { throw 'Installed service failed to stop safely' }
    $Result | ConvertTo-Json -Depth 8 | Set-Content -Encoding UTF8 "$EvidencePath\report.json"
}
Write-Host 'Installation smoke finished. report.json records unverified full-acceptance items explicitly.'
