# fetch_models.ps1 - fetch / repair individual model rows (Windows node).
# The installer's download lane, pointed at ONE row: verify_forge.ps1 says a
# model file is missing, this brings that file and nothing else (the installer
# is the full ~35 GB bring-up). Same law as install_forge.ps1: public HF repos,
# no login; rows with a dest are moved into place; nothing is ever deleted
# (disk is cheap, deletion is the owner's call). -Only is a regex on the file
# name; sections default to hf + hf_extra, -IncludeGGUF adds the optional tier.
# -Manifest points at another inventory file in the same schema (audio uses
# ..\audio_files.json); rows resolve with the SAME typed-folder/dest rule, so
# one law covers every forge inventory. ASCII only, PS 5.1.
param(
    [string]$Only = '',
    [string[]]$Sections = @('hf', 'hf_extra'),
    [switch]$IncludeGGUF,
    [string]$Root = 'C:\forge',
    [string]$Manifest = ''
)
$ErrorActionPreference = 'Continue'
$Sections = ($Sections -join ',') -split ',' | ForEach-Object { $_.Trim() } | Where-Object { $_ }
if ($IncludeGGUF -and ($Sections -notcontains 'hf_optional_gguf')) { $Sections += 'hf_optional_gguf' }

$Comfy = Join-Path $Root 'ComfyUI'
$VenvPy = Join-Path $Root 'venv\Scripts\python.exe'
$Hf = Join-Path $Root 'venv\Scripts\hf.exe'
if (-not (Test-Path $Hf)) { $Hf = $VenvPy }
$InvPath = Join-Path $PSScriptRoot '..\model_files.json'
if ($Manifest) {
    if ([System.IO.Path]::IsPathRooted($Manifest)) { $InvPath = $Manifest }
    else { $InvPath = Join-Path $PSScriptRoot $Manifest }
}
if (-not (Test-Path $InvPath)) { throw('manifest not found: ' + $InvPath) }
$Inv = Get-Content $InvPath -Raw | ConvertFrom-Json
$want = 0
$have = 0
$fail = 0

foreach ($section in $Sections) {
    foreach ($row in $Inv.$section) {
        if ($Only -and ($row.file -notmatch $Only)) { continue }
        $want += 1
        $rel = $row.file
        if ($row.dest) { $rel = $row.dest }
        $target = Join-Path (Join-Path $Comfy 'models') $rel
        if (Test-Path $target) { 'have: ' + $rel; $have += 1; continue }
        'download: ' + $section + '  ' + $row.repo + ' :: ' + $row.file + '  (' + $row.size_gb + ' GB)'
        if ($Hf -eq $VenvPy) {
            & $VenvPy -m huggingface_hub.cli download $row.repo $row.file --local-dir (Join-Path $Comfy 'models')
        } else {
            & $Hf download $row.repo $row.file --local-dir (Join-Path $Comfy 'models')
        }
        if ($LASTEXITCODE -ne 0) {
            'FAILED ' + $row.file + ' (exit ' + $LASTEXITCODE + ') - a license-gated repo needs a sign-in:  & ' + $Hf + ' auth login'
            $fail += 1
            continue
        }
        if ($row.dest) {
            $landed = Join-Path (Join-Path $Comfy 'models') $row.file
            $dest = Join-Path (Join-Path $Comfy 'models') $row.dest
            New-Item -ItemType Directory -Force -Path (Split-Path $dest) | Out-Null
            if ((Test-Path $landed) -and ($landed -ne $dest)) { Move-Item -Force $landed $dest }
        }
        $fi = Get-Item $target -ErrorAction SilentlyContinue
        if ($fi) {
            $minMB = 0
            if ($row.size_gb) { $minMB = [double]$row.size_gb * 900 }
            if ($fi.Length / 1MB -ge $minMB) { 'landed: ' + $rel + '  ' + [math]::Round($fi.Length / 1MB, 0) + ' MB' + '  section=' + $section; $have += 1 }
            else { 'SUSPECT SIZE ' + $rel + '  ' + [math]::Round($fi.Length / 1MB, 0) + ' MB (expected ~' + $row.size_gb + ' GB)'; $fail += 1 }
        } else { 'MISSING AFTER DOWNLOAD: ' + $rel; $fail += 1 }
    }
}
'rows wanted ' + $want + '   present/landed ' + $have + '   failed ' + $fail
if ($fail -gt 0) { exit 1 }
