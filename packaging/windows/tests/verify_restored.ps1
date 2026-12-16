# Run on the same isolated VM only after separately authorized activation.
param([Parameter(Mandatory=$true)][string]$EvidencePath)
$ErrorActionPreference='Stop'
$Check=(Get-Content -Raw -Encoding UTF8 "$EvidencePath\offline-smoke.json" | ConvertFrom-Json).restore_check
$NoteId=$Check.note_id
$AssetId=$Check.asset_id
$ExpectedHash=$Check.expected_hash
$env:GULUNOTE_DESKTOP_ROOT=Join-Path $EvidencePath 'test\GuLuNote'
$Cli=Join-Path $env:ProgramFiles 'GuLuNote\GuLuNote.Cli.exe'
$State=(& $Cli status --json | ConvertFrom-Json)
if ($State.state -ne 'running' -or $State.local_url -notmatch '^http://127\.0\.0\.1:[0-9]+$') {throw 'Local test service required'}
$Origin=$State.local_url
$Boot=Invoke-RestMethod "$Origin/api/v1/bootstrap" -SessionVariable WebSession
$Headers=@{'X-CSRF-Token'=$Boot.data.csrf_token;'X-Library-Epoch'=$Boot.data.library_epoch}
$Restored=(Invoke-RestMethod "$Origin/api/v1/notes/$NoteId" -WebSession $WebSession -Headers $Headers).data
if (-not $Restored.markdown.Contains('Windows offline test')) {throw 'Restored note missing'}
$null=Invoke-WebRequest "$Origin/api/v1/assets/$AssetId/download" -WebSession $WebSession -UseBasicParsing -OutFile "$EvidencePath\restored.png"
if ((Get-FileHash "$EvidencePath\restored.png" -Algorithm SHA256).Hash -ne $ExpectedHash) {throw 'Restored attachment hash mismatch'}
$RestoredThumbnail=$false
for ($Attempt=0;$Attempt -lt 120;$Attempt++) {
    try {
        $null=Invoke-WebRequest "$Origin/api/v1/assets/$AssetId/thumbnail" -WebSession $WebSession -UseBasicParsing -OutFile "$EvidencePath\restored-thumbnail.png"
        $RestoredThumbnail=$true;break
    } catch {Start-Sleep -Milliseconds 500}
}
if (-not $RestoredThumbnail) {throw 'Restored thumbnail did not become available'}
