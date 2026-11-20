param([Parameter(Mandatory=$true)][string]$InstallerPath, [Parameter(Mandatory=$true)][string]$EvidencePath)
$ErrorActionPreference='Stop'
New-Item -ItemType Directory -Force -Path $EvidencePath | Out-Null
$Cli=Join-Path $env:ProgramFiles 'GuLuNote\GuLuNote.Cli.exe'
if (Test-Path $Cli) { throw 'Use a fresh Windows snapshot for this clean installation check' }
$Report=@{installer_sha256=(Get-FileHash $InstallerPath -Algorithm SHA256).Hash.ToLowerInvariant();os=[Environment]::OSVersion.Version.ToString();cases=@{};status='incomplete'}
$Install=Start-Process $InstallerPath -ArgumentList @('/VERYSILENT','/SUPPRESSMSGBOXES','/NORESTART',"/LOG=`"$EvidencePath\install.log`"") -PassThru -Wait
if ($Install.ExitCode -ne 0) { throw "Clean installation failed or requires restart: $($Install.ExitCode)" }
Remove-Item Env:\GULUNOTE_DESKTOP_ROOT -ErrorAction SilentlyContinue
$Service=Start-Process $Cli -ArgumentList @('start','--no-browser') -RedirectStandardOutput "$EvidencePath\service.stdout.log" -RedirectStandardError "$EvidencePath\service.stderr.log" -PassThru
try {
    $Ready=$false
    for ($Attempt=0;$Attempt -lt 180;$Attempt++) {
        Start-Sleep -Seconds 1
        if ($Service.HasExited) { throw 'Installed application exited during startup' }
        $State=(& $Cli status --json | ConvertFrom-Json)
        if ($State.state -eq 'running') {$Ready=$true;break}
    }
    if (-not $Ready) {throw 'Installed application did not become ready'}
    $Origin=$State.local_url
    $Boot=Invoke-RestMethod "$Origin/api/v1/bootstrap" -SessionVariable WebSession
    $Headers=@{'X-CSRF-Token'=$Boot.data.csrf_token;'X-Library-Epoch'=$Boot.data.library_epoch}
    function Call-Api($Path,$Payload=$null,$Method='GET') {
        if ($null -ne $Payload) {
            $Payload['operation_id']=[guid]::NewGuid().ToString();$Payload['library_epoch']=$Boot.data.library_epoch
            $Bytes=[Text.Encoding]::UTF8.GetBytes(($Payload | ConvertTo-Json -Depth 20 -Compress))
            return (Invoke-RestMethod "$Origin/api/v1$Path" -WebSession $WebSession -Headers $Headers -ContentType 'application/json; charset=utf-8' -Method $Method -Body $Bytes).data
        }
        return (Invoke-RestMethod "$Origin/api/v1$Path" -WebSession $WebSession -Headers $Headers -Method $Method).data
    }
    $Fixture='{"title":"\u4e2d\u6587\u7b14\u8bb0","markdown":"# \u4e2d\u6587\u7b14\u8bb0\n\nWindows offline test\n\n```mermaid\ngraph LR\nA-->B\n```\n\nFormula: $a^2+b^2=c^2$"}' | ConvertFrom-Json
    $Note=Call-Api '/notes' @{title=$Fixture.title;markdown=$Fixture.markdown} 'POST'
    $NoteId=$Note.id
    Add-Type -AssemblyName System.Drawing
    $Bitmap=New-Object Drawing.Bitmap(1200,800)
    $Graphics=[Drawing.Graphics]::FromImage($Bitmap)
    try {$Graphics.Clear([Drawing.Color]::FromArgb(38,91,66));$Bitmap.Save("$EvidencePath\fixture.png",[Drawing.Imaging.ImageFormat]::Png)} finally {$Graphics.Dispose();$Bitmap.Dispose()}
    $Image=[IO.File]::ReadAllBytes("$EvidencePath\fixture.png")
    $ExpectedHash=(Get-FileHash "$EvidencePath\fixture.png" -Algorithm SHA256).Hash
    $Upload=Call-Api '/uploads' @{note_id=$NoteId;category='image';file_name='offline.png';declared_mime='image/png';expected_bytes=$Image.Length} 'POST'
    $null=Invoke-RestMethod "$Origin/api/v1/uploads/$($Upload.upload_id)/body" -WebSession $WebSession -Headers $Headers -Method PUT -ContentType 'application/octet-stream' -Body $Image
    $Asset=Call-Api "/uploads/$($Upload.upload_id)/complete" @{} 'POST'
    $AssetId=$Asset.asset_id
    $null=Call-Api "/notes/$NoteId/content" @{writer_id=[guid]::NewGuid().ToString();client_seq='1';base_revision='1';save_kind='manual';title=$Fixture.title;markdown=($Fixture.markdown+"`n`n![offline](asset:$AssetId)")} 'PUT'
    $Thumbnail=$false
    for ($Attempt=0;$Attempt -lt 120;$Attempt++) {
        $Assets=Call-Api "/notes/$NoteId/assets"
        if ($Assets.items[0].thumbnail_status -eq 'ready') {$Thumbnail=$true;break}
        Start-Sleep -Milliseconds 500
    }
    if (-not $Thumbnail) {throw 'Bundled thumbnail worker failed'}
    $null=Invoke-WebRequest "$Origin/api/v1/assets/$AssetId/download" -WebSession $WebSession -UseBasicParsing -OutFile "$EvidencePath\download.png"
    if ((Get-FileHash "$EvidencePath\download.png" -Algorithm SHA256).Hash -ne $ExpectedHash) {throw 'Attachment hash mismatch'}
    foreach ($Kind in @('note_markdown','note_pdf')) {
        $Job=Call-Api '/exports' @{kind=$Kind;target_ids=@($NoteId)} 'POST'
        $Complete=$false
        for ($Attempt=0;$Attempt -lt 240;$Attempt++) {
            $Transfer=Call-Api "/transfers/$($Job.transfer_id)"
            if ($Transfer.state -eq 'succeeded') {$Complete=$true;break}
            if ($Transfer.state -in @('failed','cancelled')) {throw "$Kind failed"}
            Start-Sleep -Milliseconds 500
        }
        if (-not $Complete) {throw "$Kind timed out"}
        $Extension=if ($Kind -eq 'note_pdf') {'pdf'} else {'zip'}
        $null=Invoke-WebRequest "$Origin/api/v1/transfers/$($Job.transfer_id)/download" -WebSession $WebSession -UseBasicParsing -OutFile "$EvidencePath\$Kind.$Extension"
        if ($Extension -eq 'pdf' -and [Text.Encoding]::ASCII.GetString([IO.File]::ReadAllBytes("$EvidencePath\$Kind.pdf"),0,5) -ne '%PDF-') {throw 'Invalid PDF header'}
    }
    & $Cli backup --output "$EvidencePath\library.zip"
    if ($LASTEXITCODE -ne 0) {throw 'Installed backup failed'}
    & $Cli restore --input "$EvidencePath\library.zip" --replace-existing
    if ($LASTEXITCODE -ne 0) {throw 'Installed restore failed'}
    $Boot=Invoke-RestMethod "$Origin/api/v1/bootstrap" -SessionVariable WebSession
    $Headers=@{'X-CSRF-Token'=$Boot.data.csrf_token;'X-Library-Epoch'=$Boot.data.library_epoch}
    $Restored=Call-Api "/notes/$NoteId"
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
    $Report.cases=@{installation='pass';first_start='pass';note='pass';attachment_sha256='pass';thumbnail='pass';markdown_export='pass';pdf_export='pass';backup_restore='pass';restored_thumbnail='pass'}
    $Report.status='smoke_passed'
} finally {
    & $Cli stop
    if (-not $Service.WaitForExit(90000)) {throw 'Installed application did not stop safely'}
    $Report | ConvertTo-Json -Depth 10 | Set-Content -Encoding UTF8 "$EvidencePath\offline-smoke.json"
}
