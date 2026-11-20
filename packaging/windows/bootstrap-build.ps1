param([Parameter(Mandatory=$true)][string]$CachePath)
. "$PSScriptRoot\common.ps1"
$Assets = Get-LockedAssets
foreach ($Asset in $Assets) { $null = Assert-Asset $Asset $CachePath }
$Tools = Join-Path $CachePath 'tools'
New-Item -ItemType Directory -Force -Path $Tools | Out-Null
$Runtime = Assert-Asset ($Assets | Where-Object id -eq 'vcredist') $CachePath
$RuntimeProcess = Start-Process -FilePath $Runtime -ArgumentList @('/install','/quiet','/norestart') -PassThru -Wait
if ($RuntimeProcess.ExitCode -notin @(0,1638,3010)) { throw "Microsoft C++ runtime preparation failed: $($RuntimeProcess.ExitCode)" }
if ($RuntimeProcess.ExitCode -eq 3010) { throw 'Microsoft C++ runtime preparation requires a Windows restart before building' }
$Python = Join-Path $Tools 'python\python.exe'
if (-not (Test-Path $Python)) {
    $Installer = Assert-Asset ($Assets | Where-Object id -eq 'python') $CachePath
    $Process = Start-Process -FilePath $Installer -ArgumentList @('/quiet','InstallAllUsers=0',"TargetDir=`"$Tools\python`"",'PrependPath=0','Include_launcher=0','Include_test=0','Shortcuts=0') -PassThru -Wait
    if ($Process.ExitCode -ne 0) { throw "Python install failed: $($Process.ExitCode)" }
}
$Inno = Join-Path $Tools 'inno\ISCC.exe'
if (-not (Test-Path $Inno)) {
    $Installer = Assert-Asset ($Assets | Where-Object id -eq 'inno') $CachePath
    $Process = Start-Process -FilePath $Installer -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',"/DIR=`"$Tools\inno`"") -PassThru -Wait
    if ($Process.ExitCode -ne 0) { throw "Inno Setup install failed: $($Process.ExitCode)" }
}
$Node = Join-Path $Tools 'node'
if (-not (Test-Path $Node)) {
    Expand-Archive -LiteralPath (Assert-Asset ($Assets | Where-Object id -eq 'node') $CachePath) -DestinationPath (Join-Path $Tools 'node-unpack')
    Move-Item (Get-ChildItem (Join-Path $Tools 'node-unpack') -Directory | Select-Object -First 1).FullName $Node
}
Write-Host 'Build tools ready. No global PATH or execution policy was changed.'
