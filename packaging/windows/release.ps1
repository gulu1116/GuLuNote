param([Parameter(Mandatory=$true)][string]$CandidatePath, [Parameter(Mandatory=$true)][string]$AcceptanceReport)
. "$PSScriptRoot\common.ps1"
$Candidate = Get-Content -Raw -Encoding UTF8 "$CandidatePath\candidate.json" | ConvertFrom-Json
$Report = Get-Content -Raw -Encoding UTF8 $AcceptanceReport | ConvertFrom-Json
if ($Candidate.dirty) { throw 'Dirty source cannot be promoted' }
$Installer = Join-Path $CandidatePath "GuLuNote-$($Candidate.version)-windows-x64-setup.exe"
$Hash = (Get-FileHash $Installer -Algorithm SHA256).Hash.ToLowerInvariant()
if ($Hash -ne $Candidate.sha256 -or $Report.installer_sha256 -ne $Hash) { throw 'Acceptance does not match this installer' }
for ($i=1; $i -le 21; $i++) {
    $Key='W{0:D2}' -f $i
    $Case=$Report.cases.PSObject.Properties[$Key]
    if (-not $Case -or $Case.Value.status -ne 'pass' -or -not $Case.Value.evidence) { throw "Incomplete acceptance: $Key" }
}
$Manifest = Get-Content -Raw -Encoding UTF8 "$CandidatePath\payload-manifest.json" | ConvertFrom-Json
if ($Report.source_commit -ne $Manifest.source_commit -or $Report.dependency_lock_sha256 -ne $Manifest.dependency_lock_sha256) { throw 'Source/dependency evidence mismatch' }
if ($Candidate.signed -and (Get-AuthenticodeSignature $Installer).Status -ne 'Valid') { throw 'Installer signature failed' }
$Destination = Join-Path (Split-Path $CandidatePath -Parent) 'release'
if (Test-Path $Destination) { throw 'Release directory already exists' }
New-Item -ItemType Directory $Destination | Out-Null
Copy-Item "$CandidatePath\*" $Destination
Copy-Item $AcceptanceReport "$Destination\acceptance.json"
Write-Host "Validated installer copied to $Destination"
