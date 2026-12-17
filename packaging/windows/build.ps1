param(
    [Parameter(Mandatory=$true)][string]$Version,
    [ValidateSet('Candidate')][string]$Configuration = 'Candidate',
    [Parameter(Mandatory=$true)][string]$CachePath,
    [string[]]$TrialBuilds = @(),
    [switch]$Offline,
    [switch]$AllowDirty,
    [string]$SigningProfile
)
. "$PSScriptRoot\common.ps1"
Set-Location -LiteralPath $RepoRoot
if ($env:OS -ne 'Windows_NT' -or -not [Environment]::Is64BitOperatingSystem) { throw 'Windows x64 build environment required' }
if ($Version -notmatch '^\d+\.\d+\.\d+(-[A-Za-z0-9.-]+)?$') { throw 'Invalid version' }
$Product = (Get-Content -Raw -LiteralPath "$RepoRoot\front\package.json" | ConvertFrom-Json).version
if ($Version -cne $Product) { throw "Build version must match the frontend package" }
$Source = Get-SourceInfo
$Dirty = $Source.dirty
if ($Dirty -and -not $AllowDirty) { throw 'Use a clean source checkout; internal test builds require -AllowDirty' }
if (-not $Offline) { & "$PSScriptRoot\fetch-deps.ps1" -CachePath $CachePath }
$Assets = Get-LockedAssets
foreach ($Asset in $Assets) { $null = Assert-Asset $Asset $CachePath }
& "$PSScriptRoot\bootstrap-build.ps1" -CachePath $CachePath
$Python = Join-Path $CachePath 'tools\python\python.exe'
$Npm = Join-Path $CachePath 'tools\node\npm.cmd'
$env:PATH = (Join-Path $CachePath 'tools\node') + ';' + $env:PATH
$Work = Join-Path $RepoRoot "build\windows\$Version"
$Stage = Join-Path $Work 'stage'
$Output = Join-Path $RepoRoot "dist\windows\$Version\candidate"
if (Test-Path $Work) { throw "Build directory already exists; choose a new version or remove only the previous build directory: $Work" }
New-Item -ItemType Directory -Force -Path $Stage,$Output | Out-Null
$Wheelhouse = Join-Path $CachePath 'wheelhouse'
$PipArgs = @('-m','pip','install','--no-index','--find-links',$Wheelhouse,'-r',"$RepoRoot\requirements.lock",'-r',"$PSScriptRoot\requirements-windows.lock",'-r',"$PSScriptRoot\requirements-build.lock")
Invoke-Checked $Python $PipArgs
Invoke-Checked $Python @('-m','pip','install','--no-index','--no-build-isolation','--no-deps',$RepoRoot)
Invoke-Checked $Python @("-c", "import app, importlib.metadata as m; assert app.__version__ == m.version('gulunote-system') == '$Version'")
$env:VITE_DATA_MODE = 'api'
$NpmArgs = @('--prefix',"$RepoRoot\front",'ci','--cache',"$CachePath\npm")
if ($Offline) { $NpmArgs += '--offline' }
Invoke-Checked $Npm $NpmArgs
Invoke-Checked $Npm @('--prefix',"$RepoRoot\front",'run','typecheck')
Invoke-Checked $Npm @('--prefix',"$RepoRoot\front",'run','build')
$MysqlZip = Assert-Asset ($Assets | Where-Object id -eq 'mysql') $CachePath
Expand-Archive -LiteralPath $MysqlZip -DestinationPath "$Work\mysql-unpack"
Move-Item (Get-ChildItem "$Work\mysql-unpack" -Directory | Select-Object -First 1).FullName "$Stage\mysql"
$CodexZip = Assert-Asset ($Assets | Where-Object id -eq 'codex') $CachePath
Expand-Archive -LiteralPath $CodexZip -DestinationPath "$Stage\codex"
$Codex = Get-ChildItem "$Stage\codex" -Filter '*.exe' -Recurse | Where-Object Name -Match '^codex(-x86_64.*)?\.exe$' | Select-Object -First 1
if (-not $Codex) { throw 'Codex executable missing from locked archive' }
if ($Codex.FullName -ne "$Stage\codex\codex.exe") { Move-Item -LiteralPath $Codex.FullName -Destination "$Stage\codex\codex.exe" }
New-Item -ItemType Directory -Force -Path "$Stage\playwright\chromium-1148","$Stage\front","$Stage\backend","$Stage\licenses" | Out-Null
Expand-Archive -LiteralPath (Assert-Asset ($Assets | Where-Object id -eq 'chromium') $CachePath) -DestinationPath "$Stage\playwright\chromium-1148"
Copy-Item -Recurse "$RepoRoot\front\dist" "$Stage\front\dist"
Copy-Item -Recurse "$RepoRoot\backend\migrations" "$Stage\backend\migrations"
Get-ChildItem "$Stage\backend\migrations" -Directory -Recurse -Filter '__pycache__' | Remove-Item -Recurse -Force
Copy-Item "$RepoRoot\front\public\assets\fonts\OFL-*.txt" "$Stage\licenses"
Copy-Item "$PSScriptRoot\dependencies.lock.json" "$Stage\licenses\dependency-lock.json"
$ManifestArgs = @("$PSScriptRoot\payload.py",'create','--root',$Stage,'--repo',$RepoRoot,'--version',$Version)
foreach ($Bundle in $TrialBuilds) { $ManifestArgs += @('--trial-build', $Bundle) }
if ($Dirty) { $ManifestArgs += '--dirty' }
Invoke-Checked $Python $ManifestArgs
& "$PSScriptRoot\verify-payload.ps1" -PayloadPath $Stage -PythonPath $Python
$env:GULUNOTE_PACKAGE_STAGE = $Stage
Invoke-Checked $Python @('-m','PyInstaller','--noconfirm','--workpath',"$Work\pyinstaller",'--distpath',"$Work\frozen","$PSScriptRoot\gulunote.spec")
$env:PYTHONPATH = "$RepoRoot\backend"
Invoke-Checked $Python @('-m','PyInstaller','--noconfirm','--onefile','--windowed','--name','GuLuNote','--specpath',"$Work\bootstrap-spec",'--workpath',"$Work\bootstrap-gui",'--distpath',"$Work\bootstrap","$PSScriptRoot\bootstrap.py")
Invoke-Checked $Python @('-m','PyInstaller','--noconfirm','--onefile','--console','--name','GuLuNote.Cli','--specpath',"$Work\bootstrap-spec",'--workpath',"$Work\bootstrap-cli",'--distpath',"$Work\bootstrap","$PSScriptRoot\bootstrap.py")
foreach ($Script in @('uninstall-firewall.ps1','install-isolation-host.ps1','uninstall-isolation-host.ps1')) {Copy-Item "$PSScriptRoot\$Script" "$Work\$Script"}
Invoke-Checked $Python @("$PSScriptRoot\tests\frozen_smoke.py","$Work\frozen\GuLuNoteApp\GuLuNote.Cli.exe","$Work\smoke")
if ($SigningProfile) {
    if (-not (Test-Path -LiteralPath $SigningProfile)) { throw 'Signing profile must be a local PowerShell signing script' }
    foreach ($File in @("$Work\bootstrap\GuLuNote.exe","$Work\bootstrap\GuLuNote.Cli.exe","$Work\frozen\GuLuNoteApp\GuLuNote.App.exe","$Work\frozen\GuLuNoteApp\GuLuNote.Cli.exe")) { & $SigningProfile $File; if ($LASTEXITCODE -ne 0) { throw 'Signing failed' } }
}
$CliHash = (Get-FileHash "$Work\frozen\GuLuNoteApp\GuLuNote.Cli.exe" -Algorithm SHA256).Hash.ToLowerInvariant()
$ManifestHash = (Get-FileHash "$Stage\payload-manifest.json" -Algorithm SHA256).Hash.ToLowerInvariant()
$Slot = "$Version-b" + $CliHash.Substring(0,16) + $ManifestHash.Substring(0,16)
@{version=$Version;slot=$Slot;cli=$CliHash;manifest=$ManifestHash} | ConvertTo-Json | Set-Content -Encoding UTF8 "$Work\installed.json"
$Iscc = Join-Path $CachePath 'tools\inno\ISCC.exe'
$Vc = Assert-Asset ($Assets | Where-Object id -eq 'vcredist') $CachePath
Invoke-Checked $Iscc @("/DAppVersion=$Version","/DBuildSlot=$Slot","/DWorkRoot=$Work","/DOutputRoot=$Output","/DVCRedist=$Vc","$PSScriptRoot\installer.iss")
$Installer = Join-Path $Output "GuLuNote-$Version-windows-x64-setup.exe"
if ($SigningProfile) { & $SigningProfile $Installer; if ($LASTEXITCODE -ne 0) { throw 'Installer signing failed' } }
$Signed = (Get-AuthenticodeSignature -LiteralPath $Installer).Status -eq 'Valid'
if ($SigningProfile -and -not $Signed) { throw 'Invalid installer signature' }
@{version=$Version;sha256=(Get-FileHash $Installer -Algorithm SHA256).Hash.ToLowerInvariant();signed=$Signed;dirty=$Dirty;status='candidate';source_commit=$Source.source_commit} | ConvertTo-Json | Set-Content -Encoding UTF8 "$Output\candidate.json"
Copy-Item "$Stage\payload-manifest.json" $Output
Write-Host "Candidate ready: $Installer. Complete native installation acceptance before release."
