param([Parameter(Mandatory=$true)][string]$AppRoot,[Parameter(Mandatory=$true)][string]$Version,[switch]$StopOnly)
$ErrorActionPreference='Stop'
if ($Version -notmatch '^\d+\.\d+\.\d+(-[A-Za-z0-9.-]+)?$') {throw 'Invalid installed version'}
$AppRoot=[IO.Path]::GetFullPath($AppRoot)
$ProtectedRoot=[IO.Path]::GetFullPath((Join-Path $env:ProgramW6432 'GuLuNote'))
if ($AppRoot.TrimEnd('\') -ne $ProtectedRoot.TrimEnd('\')) {throw 'The SYSTEM helper requires the protected Program Files installation'}
if ((Get-Item -LiteralPath $AppRoot).Attributes -band [IO.FileAttributes]::ReparsePoint) {throw 'The installation directory cannot be a junction or symbolic link'}
$Cli=Join-Path $AppRoot "versions\$Version\GuLuNote.Cli.exe"
$Codex=Join-Path $AppRoot "versions\$Version\_internal\codex\codex.exe"
$TaskName='GuLuNote-IsolationHost-1E3927AF-4406-4216-A746-191C984A8122'
$Old=Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($Old) {
    $Prefix=$AppRoot.TrimEnd('\')+'\versions\'
    if (-not $Old.Actions[0].Execute.StartsWith($Prefix,[StringComparison]::OrdinalIgnoreCase)) {throw 'Isolation task belongs to another installation'}
    Stop-ScheduledTask -TaskName $TaskName
    for ($i=0;$i -lt 40 -and (Get-ScheduledTask $TaskName).State -eq 'Running';$i++) {Start-Sleep -Milliseconds 250}
    if ((Get-ScheduledTask $TaskName).State -eq 'Running') {throw 'Previous isolation host did not stop'}
}
if ($StopOnly) {return}
if (-not (Test-Path $Cli -PathType Leaf) -or -not (Test-Path $Codex -PathType Leaf)) {throw 'Isolation binaries missing'}
& $Cli _run isolation-host prepare
if ($LASTEXITCODE -ne 0) {throw 'Could not prepare isolated path queries'}
# Only inbound host-browser traffic to the official callback port is permitted.
# No outbound loopback exception is configured.
$Hash=[Security.Cryptography.SHA256]::Create()
try {$Bytes=$Hash.ComputeHash([Text.Encoding]::UTF8.GetBytes($Version))} finally {$Hash.Dispose()}
$RuleId=[Guid]::new([byte[]]($Bytes[0..15]))
$RuleName="GuLuNote-CodexCallback-$RuleId"
$Rule=Get-NetFirewallRule -Name $RuleName -ErrorAction SilentlyContinue
if (-not $Rule) {
    New-NetFirewallRule -Name $RuleName -DisplayName "GuLuNote-$RuleId" -Direction Inbound -Action Allow -Protocol TCP -LocalPort 1455 -LocalAddress 127.0.0.1 -RemoteAddress 127.0.0.1 -Program $Codex -Profile Any | Out-Null
} else {
    $Program=($Rule | Get-NetFirewallApplicationFilter).Program
    if ($Program -ne $Codex) {throw 'Callback firewall rule belongs to another installation'}
}
$Action=New-ScheduledTaskAction -Execute $Cli -Argument '_run isolation-host run'
$Trigger=New-ScheduledTaskTrigger -AtStartup
$Principal=New-ScheduledTaskPrincipal -UserId 'SYSTEM' -LogonType ServiceAccount -RunLevel Highest
$Settings=New-ScheduledTaskSettingsSet -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
Register-ScheduledTask -TaskName $TaskName -Action $Action -Trigger $Trigger -Principal $Principal -Settings $Settings -Force | Out-Null
$State=Join-Path $AppRoot 'isolation-host\status.json'
# Do not mistake a recently stopped version's heartbeat for the new task.
Remove-Item -LiteralPath $State -Force -ErrorAction SilentlyContinue
Start-ScheduledTask -TaskName $TaskName
$Ready=$false
$Timer=[Diagnostics.Stopwatch]::StartNew()
while ($Timer.Elapsed.TotalSeconds -lt 90) {
    Start-Sleep -Milliseconds 250
    try {
        # Publication replaces a private temporary file before applying the
        # read-only status ACL. Retry that brief sharing/access window.
        $Value=Get-Content -LiteralPath $State -Raw -Encoding UTF8 -ErrorAction Stop | ConvertFrom-Json -ErrorAction Stop
        if ($Value.ready -and [Math]::Abs(([DateTimeOffset]::UtcNow.ToUnixTimeMilliseconds()/1000)-$Value.heartbeat) -lt 5) {$Ready=$true;break}
    } catch {continue}
}
if (-not $Ready) {throw 'Installed isolation host did not become ready'}
