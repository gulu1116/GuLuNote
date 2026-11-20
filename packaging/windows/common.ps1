Set-StrictMode -Version Latest
$ErrorActionPreference = 'Stop'
$RepoRoot = (Resolve-Path (Join-Path $PSScriptRoot '..\..')).Path

function Invoke-Checked {
    param([string]$Program, [string[]]$Arguments = @())
    & $Program @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$Program failed (exit $LASTEXITCODE)" }
}

function Assert-Asset {
    param($Asset, [string]$CachePath)
    $Path = Join-Path $CachePath $Asset.file
    if (-not (Test-Path -LiteralPath $Path -PathType Leaf)) { throw "Missing cached asset: $($Asset.id)" }
    if ((Get-Item -LiteralPath $Path).Length -ne $Asset.size_bytes) { throw "Wrong asset length: $($Asset.id)" }
    if ((Get-FileHash -LiteralPath $Path -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Asset.sha256) { throw "Wrong asset SHA-256: $($Asset.id)" }
    return $Path
}

function Get-LockedAssets {
    $Lock = Get-Content -Raw -Encoding UTF8 (Join-Path $PSScriptRoot 'dependencies.lock.json') | ConvertFrom-Json
    if ($Lock.schema_version -ne 1) { throw 'Unsupported dependency lock' }
    foreach ($Asset in $Lock.assets) {
        if ($Asset.sha256 -notmatch '^[a-f0-9]{64}$' -or $Asset.size_bytes -le 0) { throw 'Incomplete dependency lock' }
    }
    return $Lock.assets
}

function Get-SourceInfo {
    $Export = Join-Path $RepoRoot 'source-manifest.json'
    if (Test-Path -LiteralPath $Export) {
        $Info = Get-Content -Raw -Encoding UTF8 $Export | ConvertFrom-Json
        if ($Info.source_commit -notmatch '^[a-f0-9]{40}$') { throw 'Invalid exported source commit' }
        foreach ($Entry in $Info.files) {
            if ($Entry.path -match '(^|/)\.\.(/|$)' -or [IO.Path]::IsPathRooted($Entry.path)) { throw 'Unsafe exported source path' }
            $File = Join-Path $RepoRoot $Entry.path
            if ((Get-FileHash -LiteralPath $File -Algorithm SHA256).Hash.ToLowerInvariant() -ne $Entry.sha256) { throw "Exported source changed: $($Entry.path)" }
        }
        return $Info
    }
    $Commit = & git -C $RepoRoot rev-parse HEAD
    if ($LASTEXITCODE -ne 0) { throw 'Build requires Git or a verified export-source.py archive' }
    $Changes = @(& git -C $RepoRoot status --porcelain)
    if ($LASTEXITCODE -ne 0) { throw 'Cannot read source status' }
    return @{source_commit=$Commit;dirty=($Changes.Count -gt 0)}
}
