# Disposable VM only. Never replay these confirmations on a user's installation.
function Initialize-SmokeLibrary($Cli, $EvidencePath) {
    $env:GULUNOTE_DESKTOP_ROOT = Join-Path $EvidencePath 'test\GuLuNote'
    if (Test-Path -LiteralPath $env:GULUNOTE_DESKTOP_ROOT) { throw 'Use a new empty test root' }
    $Created = (& $Cli maintenance initialize --confirm NEW | ConvertFrom-Json)
    if ($LASTEXITCODE -ne 0 -or $Created.phase -ne 'initialized') { throw 'Explicit new library failed' }
}

function Test-OfflineRestore($Cli, $Service, $EvidencePath) {
    & $Cli stop | Out-Null
    if ($LASTEXITCODE -ne 0 -or -not $Service.WaitForExit(90000)) { throw 'Exit required before restore' }
    $Package = Join-Path $EvidencePath 'library.zip'
    $Expected = (Get-FileHash -LiteralPath $Package -Algorithm SHA256).Hash
    $Preview = (& $Cli maintenance restore --input $Package | ConvertFrom-Json)
    if ($LASTEXITCODE -ne 0 -or $Preview.mode -ne 'restore' -or $Preview.package -ne $Expected -or
        -not $Preview.preview_id -or -not $Preview.confirmation) { throw 'Restore preview mismatch' }
    $Prepared = (& $Cli maintenance prepare --preview-id $Preview.preview_id --confirm $Preview.confirmation | ConvertFrom-Json)
    if ($LASTEXITCODE -ne 0 -or $Prepared.phase -ne 'verified' -or $Prepared.id -ne $Preview.preview_id -or
        $Prepared.new.version -ne $Preview.target_program -or $Prepared.new.revision -ne $Preview.target_revision) {
        throw 'Offline verification failed'
    }
    $History = (& $Cli maintenance records | ConvertFrom-Json)
    if ($LASTEXITCODE -ne 0 -or $History.active.cutover -ne $Prepared.id -or
        $History.'restore-journal'.phase -ne 'verified') { throw 'Activation evidence missing' }
    $Before = Join-Path $env:GULUNOTE_DESKTOP_ROOT "library\backups\$($Prepared.id)\before.zip"
    if ((Get-FileHash -LiteralPath $Before -Algorithm SHA256).Hash -ne $Prepared.protected) {
        throw 'Protection package mismatch'
    }
    # Integrated acceptance must authorize release separately. Do not restart business services.
}
