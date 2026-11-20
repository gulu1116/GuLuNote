param([Parameter(Mandatory=$true)][string]$CachePath)
. "$PSScriptRoot\common.ps1"
New-Item -ItemType Directory -Force -Path $CachePath | Out-Null
foreach ($Asset in Get-LockedAssets) {
    $Path = Join-Path $CachePath $Asset.file
    New-Item -ItemType Directory -Force -Path (Split-Path $Path -Parent) | Out-Null
    try { $null = Assert-Asset $Asset $CachePath; continue } catch { }
    $Temporary = "$Path.download"
    Invoke-WebRequest -UseBasicParsing -Uri $Asset.url -OutFile $Temporary
    if ((Get-FileHash -LiteralPath $Temporary -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Asset.sha256) {
        throw "Downloaded asset checksum failed: $($Asset.id)"
    }
    Move-Item -LiteralPath $Temporary -Destination $Path -Force
    $null = Assert-Asset $Asset $CachePath
}
