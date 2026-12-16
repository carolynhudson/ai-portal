# install_audio_forge.ps1 - audio forge installer for a mesh node (idempotent).
#
# What this is: the executable fresh-node lane for the audio forge kit
# (mesh/nodes/windows-audio on the portal, C:\forge\kit on the node). The prose
# lane is the kit README, "Steps on a fresh box"; this is the same order in
# one command. The audio forge rides the SAME ComfyUI + venv as the image
# forge (measured: numpy/scipy/soundfile resolve inside the ComfyUI venv; the
# door is stdlib-only), so the image-forge installer is a PRECONDITION, not a
# re-install: SA3 renders run inside ComfyUI (needs ComfyUI >= 0.22.0).
#
# Lanes:
#   -CheckOnly            every check, changes nothing (audit / CI lane)
#   (default)             checks, then the mutations, then verify_audio.ps1
#   -SkipModels           runtime only; fetch later with tools\fetch_models.ps1
#   -IncludeExtra         + audio_hf_extra rows (base variants, small_music)
#
# Laws it obeys (AUDIO_FORGE.md): the door has NO auth, so the firewall rule
# is the gate (8097 from the portal IP only); the two elevated steps (firewall,
# autostart task) self-eleviate - owner UAC, and a headless prompt cancels
# itself; nothing is ever deleted; the venv python, never bare "python".
# ASCII only, PS 5.1. Run: powershell -ExecutionPolicy Bypass -File .\install_audio_forge.ps1

param(
    [string]$Root = 'C:\forge',
    [switch]$CheckOnly,
    [switch]$SkipModels,
    [switch]$IncludeExtra
)
$ErrorActionPreference = 'Stop'

$RootDir = $Root
$Comfy = Join-Path $RootDir 'ComfyUI'
$VenvPy = Join-Path $RootDir 'venv\Scripts\python.exe'
$Kit = $PSScriptRoot
$Log = Join-Path $RootDir 'logs\install-audio.log'
New-Item -ItemType Directory -Force -Path (Join-Path $RootDir 'logs') | Out-Null
$PortalIp = '192.168.1.228'
$RuleName = 'ai-forge audio-mcp (portal only)'
$TaskName = 'ai-forge-audio-mcp'
$Port = 8097

function Say([string]$m) {
    $line = '{0}  {1}' -f (Get-Date -Format 'HH:mm:ss'), $m
    Write-Host $line
    Add-Content -Path $Log -Value $line
}

$fails = @()
function Check([bool]$ok, [string]$label, [string]$detail) {
    if ($ok) { Say ('PASS  ' + $label + '  ' + $detail) }
    else { Say ('FAIL  ' + $label + '  ' + $detail); $fails += $label }
}

Say ('audio forge install -> ' + $RootDir + '  (CheckOnly=' + $CheckOnly + ')')

# ------------------------------------------------------------------ 1. base
# The audio forge is the image forge's sibling: same ComfyUI, same venv.
$baseOk = (Test-Path (Join-Path $Comfy 'main.py')) -and (Test-Path $VenvPy)
Check $baseOk 'base forge (ComfyUI + venv)' $(if ($baseOk) { $Comfy } else { 'run the image-forge installer first: deploy\windows-forge\install_forge.ps1 - the audio forge renders INSIDE that ComfyUI' })
if (-not $baseOk) { Say 'ABORT: no base forge; every later step rides it.'; exit 1 }

# ------------------------------------------------- 2. ComfyUI >= 0.22 (SA3)
$ver = '0.0.0'
$pyproj = Join-Path $Comfy 'pyproject.toml'
if (Test-Path $pyproj) {
    $m = [regex]::Match((Get-Content $pyproj -Raw), 'version\s*=\s*"(\d+)\.(\d+)\.(\d+)"')
    if ($m.Success) { $ver = $m.Groups[1].Value + '.' + $m.Groups[2].Value + '.' + $m.Groups[3].Value }
}
$parts = $ver.Split('.')
$verOk = ([int]$parts[0] -gt 0) -or (([int]$parts[0] -eq 0) -and ([int]$parts[1] -ge 22))
Check $verOk 'ComfyUI >= 0.22.0 (stable-audio-3 support)' ('measured ' + $ver)

# ------------------------------------------------------- 3. audio venv deps
$req = Join-Path $Kit 'requirements-audio.txt'
$depProbe = & $VenvPy -c "import numpy, scipy.signal, soundfile, soxr; print(numpy.__version__, scipy.__version__, soundfile.__version__, soxr.__version__)" 2>$null
Check ([bool]$depProbe) 'audio deps importable (numpy scipy soundfile soxr)' $(if ($depProbe) { ('measured ' + [string]$depProbe) -replace ' ', ' / ' } else { 'not yet - the pip step installs requirements-audio.txt' })

# ------------------------------------------------------------ 4. models
if (-not $SkipModels) {
    $invPath = Join-Path $Kit 'audio_files.json'
    $inv = Get-Content $invPath -Raw | ConvertFrom-Json
    $secNames = @('audio_hf')
    if ($IncludeExtra) { $secNames += 'audio_hf_extra' }
    $have = 0
    $want = 0
    $missing = @()
    foreach ($sec in $secNames) {
        foreach ($row in $inv.$sec) {
            $want += 1
            $rel = $row.file
            if ($row.dest) { $rel = $row.dest }
            if (Test-Path (Join-Path (Join-Path $Comfy 'models') $rel)) { $have += 1 }
            else { $missing += $rel }
        }
    }
    Check ($have -eq $want) ('audio models (' + $have + '/' + $want + ')') $(if ($have -eq $want) { $secNames -join ' + ' } else { ('missing: ' + ($missing -join ', ')) + ' - the fetch step downloads them' })
}

# -------------------------------------------------- 5. firewall gate (read)
$rule = Get-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
$ruleOk = $false
$ruleDetail = 'rule absent - the install step adds it (self-elevates, owner UAC)'
if ($rule) {
    $flt = $rule | Get-NetFirewallPortFilter -ErrorAction SilentlyContinue
    $addr = $rule | Get-NetFirewallAddressFilter -ErrorAction SilentlyContinue
    $ruleOk = ($rule.Enabled -eq 'True') -and ($flt.LocalPort -eq "$Port") -and ($addr.RemoteAddress -contains $PortalIp)
    $ruleDetail = 'Enabled=' + $rule.Enabled + ' TCP ' + $flt.LocalPort + ' from ' + ($addr.RemoteAddress -join ',')
}
Check $ruleOk ('firewall: ' + $Port + ' from ' + $PortalIp + ' only') $ruleDetail

# ----------------------------------------------------------- 6. autostart
$task = Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
Check ([bool]$task) ('autostart task ' + $TaskName) $(if ($task) { 'State=' + $task.State } else { 'not registered - the install step registers it (self-elevates)' })

# -------------------------------------------------------------- 7. the door
$door = $null
try { $door = Invoke-RestMethod ('http://127.0.0.1:' + $Port + '/health') -TimeoutSec 10 } catch { }
Check ([bool]($door -and $door.ok)) ('door :' + $Port + ' /health') $(if ($door) { 'ops=' + $door.health.ops + ' engine_up=' + $door.health.engine_up + ' node_state=' + $door.health.node_state } else { 'not answering - the install step starts it' })

# ------------------------------------------------- 8. mesh registry row
$svcPath = Join-Path $RootDir 'etc\services.json'
$meshRow = (Test-Path $svcPath) -and ((Get-Content $svcPath -Raw) -match '"id":\s*"audio-mcp"')
Check $meshRow 'mesh registry row (services.json)' $(if ($meshRow) { 'meshd publishes it: node_services lists the door' } else { 'no audio-mcp row - see the kit README mesh registration section' })

if ($CheckOnly) {
    Say ('checks: ' + $fails.Count + ' FAIL')
    exit $(if ($fails.Count) { 1 } else { 0 })
}

# ---------------------------------------------------------------- mutations
Say 'pip: pinned audio deps (idempotent - already-satisfied requirements are a no-op)'
& $VenvPy -m pip install -r $req 2>&1 | ForEach-Object { Say ('  pip: ' + $_) }

if (-not $SkipModels -and $have -lt $want) {
    Say 'models: fetching the missing rows (public HF repos, no login; nothing is deleted)'
    & (Join-Path $Kit 'tools\fetch_models.ps1') -Manifest $invPath -Sections $secNames -Root $RootDir
}

Say 'firewall: 8097 from the portal IP only (self-elevates; approve the UAC prompt)'
& (Join-Path $Kit 'firewall_audio_mcp.ps1') -PortalIp $PortalIp -Port $Port -RuleName $RuleName

Say 'autostart task (self-elevates; approve the UAC prompt)'
& (Join-Path $Kit 'register_audio_mcp_autostart.ps1') -Root $RootDir -TaskName $TaskName

Say 'engines (idempotent: both exit 0 when already up)'
& (Join-Path $Kit 'start_comfyui.ps1') -Root $RootDir
& (Join-Path $Kit 'start_audio_mcp.ps1') -Root $RootDir -Port $Port

Say 'verify_audio.ps1 - the definition of done (ALL PASS)'
& (Join-Path $Kit 'verify_audio.ps1') -Root $RootDir
$rc = $LASTEXITCODE
Say ('install lane done: verify_audio exit ' + $rc)
exit $rc
