param([Parameter(Mandatory=$true)][string]$AppRoot,[Parameter(Mandatory=$true)][string]$Version)
$ErrorActionPreference='Stop'
if ($Version -notmatch '^\d+\.\d+\.\d+(-[A-Za-z0-9.-]+)?$') {throw 'Invalid installed version'}
$AppRoot=[IO.Path]::GetFullPath($AppRoot)
$TaskName='GuLuNote-IsolationHost-1E3927AF-4406-4216-A746-191C984A8122'
$Task=Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
if ($Task) {
    $Prefix=$AppRoot.TrimEnd('\')+'\versions\'
    if (-not $Task.Actions[0].Execute.StartsWith($Prefix,[StringComparison]::OrdinalIgnoreCase)) {throw 'Isolation task belongs to another installation'}
    Stop-ScheduledTask -TaskName $TaskName
    for ($i=0;$i -lt 40 -and (Get-ScheduledTask $TaskName).State -eq 'Running';$i++) {Start-Sleep -Milliseconds 250}
    if ((Get-ScheduledTask $TaskName).State -eq 'Running') {throw 'Isolation host did not stop'}
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false
}
$Cli=Join-Path $AppRoot "versions\$Version\GuLuNote.Cli.exe"
& $Cli _run isolation-host remove
if ($LASTEXITCODE -ne 0) {throw 'Could not remove isolated object-query permissions'}
