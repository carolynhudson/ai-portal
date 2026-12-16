# verify_audio.ps1 - the audio forge's definition of done, on this box.
# Quick pass (about 15 s): the venv, the engine, the door on 8097, the 15-tool
# surface, the colour law (accepted-relative), the measured op table, the
# characterization files, the audio models, the autostart task, the firewall rule.
#   -Full   also runs audio\verify_dsp.py (the gate suite), audio\verify_door.py
#           (the door over HTTP, including its refusals) and audio\verify_edit.py
#           (the P0.4 editing lane: inject a defect, ask the door to repair it,
#           gate the compare - an op that cannot show its improvement does not ship)
#   -Gpu    also generates one file through the door (a real render: ~1 min, VRAM)
# Exit code = the number of FAIL lines (0 is the definition of done).
param(
    [int]$Port = 8097,
    [int]$EnginePort = 8188,
    [string]$Root = "C:\forge",
    [switch]$Full,
    [switch]$Gpu
)
$fail = 0
function Check([string]$label, [bool]$ok, [string]$detail = "") {
    if ($ok) { Write-Host "PASS  $label $detail" -ForegroundColor Green }
    else     { Write-Host "FAIL  $label $detail" -ForegroundColor Red; $script:fail++ }
}
function McpCall([string]$name, $toolArgs, [int]$timeoutSec = 120) {
    # one JSON-RPC tools/call, exactly as the portal calls the door
    $body = @{ jsonrpc = "2.0"; id = 1; method = "tools/call"
               params = @{ name = $name; arguments = $toolArgs } } |
             ConvertTo-Json -Depth 8 -Compress
    $r = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/mcp" -Method Post `
        -ContentType "application/json" -Body $body -TimeoutSec $timeoutSec
    $text = (@($r.result.content) | ForEach-Object { $_.text }) -join ""
    if ($r.result.isError) { throw ("tool " + $name + " answered isError: " + $text) }
    return ($text | ConvertFrom-Json)
}
$py = Join-Path $Root "venv\Scripts\python.exe"

# 1. the venv python is the one with the audio stack (bare "python" has no numpy)
$ver = & $py -c 'import numpy,scipy,soundfile,torch;print(numpy.__version__,scipy.__version__,soundfile.__version__,torch.cuda.is_available(),torch.cuda.get_device_name(0))' 2>&1
Check "venv python: numpy/scipy/soundfile + torch CUDA" ("$ver" -like "* True *") "$ver"

# 2. the engine (ComfyUI) answers and the card is the 2080 Ti's
try {
    $st = Invoke-RestMethod "http://127.0.0.1:$EnginePort/system_stats" -TimeoutSec 10
    Check "engine /system_stats" $true ("ComfyUI " + $st.system.comfyui_version + " | torch " + $st.system.pytorch_version)
    $g = @($st.devices | Where-Object { $_.type -eq "cuda" })[0]
    Check "VRAM visible (11 GiB class)" ([double]$g.vram_total -gt 10GB) ("{0} | {1:N2} GiB" -f $g.name, ($g.vram_total / 1GB))
} catch { Check "engine /system_stats" $false $_.Exception.Message }

# 3. the door: health page (the portal's status view of this forge)
try {
    $h = Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 20
    Check "audio door GET /health" ([bool]$h.ok) ("server " + $h.server + " " + $h.version + " | " + @($h.tools).Count + " tools")
    Check "the door sees the engine" ([bool]$h.health.engine_up) ("vram_free " + $h.health.vram_free_mib + " MiB | ram_free " + $h.health.ram_free_mib + " MiB | queue " + $h.health.queue_pending)
    Check "the door converts the engine's BYTES to MiB" ($h.health.vram_total_mib -gt 10000 -and $h.health.vram_total_mib -lt 20000) ("vram_total_mib " + $h.health.vram_total_mib)
    $need = @("audio_health","audio_caps","audio_laws","audio_ops","audio_analyze","audio_compare","audio_edit","audio_place","audio_loop","audio_generate","audio_render_row","audio_replay","audio_validate_spec","audio_getfile","audio_free")
    $missing = @($need | Where-Object { @($h.tools) -notcontains $_ })
    Check "the 15-tool audio surface" ($missing.Count -eq 0) ("missing: " + ($missing -join ","))
} catch { Check "audio door GET /health" $false $_.Exception.Message }

# 4. MCP handshake (tools/list is what an MCP client reads first)
try {
    $bl = @{ jsonrpc = "2.0"; id = 1; method = "tools/list"; params = @{} } | ConvertTo-Json -Compress
    $rl = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/mcp" -Method Post -ContentType "application/json" -Body $bl -TimeoutSec 20
    Check "MCP POST /mcp tools/list" (@($rl.result.tools).Count -ge 15) (@($rl.result.tools).Count.ToString() + " tools, each with inputSchema")
} catch { Check "MCP POST /mcp tools/list" $false $_.Exception.Message }

# 5. the law, asked of the door (this is what the portal reads before it generates)
try {
    $v = McpCall "audio_validate_spec" @{}
    Check "audio_validate_spec (the spec's own laws)" ($v.verdict -eq "PASS") ("rows " + $v.rows + " | problems " + @($v.problems).Count + " | accepted-law problems " + @($v.accepted_law_problems).Count)
} catch { Check "audio_validate_spec" $false $_.Exception.Message }
try {
    $L = McpCall "audio_laws" @{ kind = "step" }
    Check "audio_laws (colour law cut on the accepted corpus)" (@($L.rows).Count -ge 1 -and @($L.law_gate_problems).Count -eq 0) ("rows " + @($L.rows).Count + " | accepted corpus n " + $L.accepted_corpus_n)
} catch { Check "audio_laws" $false $_.Exception.Message }
try {
    $O = McpCall "audio_ops" @{}
    Check "audio_ops (the measured op table)" ($O.n -ge 50) ($O.n.ToString() + " ops x 4 signals, from ops_character.json")
} catch { Check "audio_ops" $false $_.Exception.Message }

# 5b. the editing lane travels on the wire: an op's OWN report reaches the caller
# (the cap's max_add_s, a refusal's reason, a fill's source) - a report that
# never leaves the process cannot be acted on by the model that chooses next.
try {
    $E = McpCall "audio_edit" @{ path = (Join-Path $Root "ComfyUI\output\gm_sfx\step_walk.wav"); ops = @(@{ op = "extend_tail"; params = @{ add_s = 0.4 } }) }
    $r0 = $E.op_reports[0].report
    Check "audio_edit answers with the op's own report (op_reports)" ($E.contract.dur_s -gt $E.before.dur_s -and $null -ne $r0.max_add_s -and $r0.refused -eq $false) ("dur " + $E.before.dur_s + " -> " + $E.contract.dur_s + " s | add_s " + $r0.add_s + " | max_add_s " + $r0.max_add_s + " | short_s " + $r0.short_s + " | verdict " + $E.compare.verdict_after)
} catch { Check "audio_edit op_reports" $false $_.Exception.Message }

# 6. the analysis lane on an accepted file (CPU only, no render)
try {
    $an = McpCall "audio_analyze" @{ path = (Join-Path $Root "ComfyUI\output\gm_sfx\sword_hit_monster.wav") }
    Check "audio_analyze measures an accepted file" ($an.dur_s -gt 0 -and $null -ne $an.lufs) ("dur " + $an.dur_s + " s | LUFS " + $an.lufs + " | centroid " + $an.centroid_hz + " | verdict " + $an.verdict)
} catch { Check "audio_analyze" $false $_.Exception.Message }

# 7. the kit's committed knowledge (the next model reads these)
foreach ($f in @("tools\audio_mcp.py","audio\kit.py","audio\gm_set.py","audio\gm_ab.py","audio\gm_ab.json","audio\gm_replay.py","audio\characterize.py","audio\accepted_corpus.json","audio\ops_character.json","audio\verify_dsp.py","audio\verify_door.py","audio\verify_edit.py","audio\README.md","AUDIO_FORGE.md","audio_mcp.json")) {
    Check ("file: " + $f) (Test-Path (Join-Path $PSScriptRoot $f))
}
$corp = Get-Content (Join-Path $PSScriptRoot "audio\accepted_corpus.json") -Raw | ConvertFrom-Json
Check "accepted corpus covers the accepted set" ($corp.n -ge 35) ("n " + $corp.n + " rows x " + @($corp.measures).Count + " measures")
$opsChar = Get-Content (Join-Path $PSScriptRoot "audio\ops_character.json") -Raw | ConvertFrom-Json
Check "ops characterized" (@($opsChar.PSObject.Properties).Count -ge 50) (@($opsChar.PSObject.Properties).Count.ToString() + " ops measured on 4 signals")
$ab = Get-Content (Join-Path $PSScriptRoot "audio\gm_ab.json") -Raw | ConvertFrom-Json
Check "the A/B spec is committed (the spec is data)" (@($ab.kinds).Count -ge 16) (@($ab.kinds).Count.ToString() + " rows, " + @($ab.arms.PSObject.Properties).Count + " arms")

# 8. the audio models on disk (never deleted: disk is cheap, deletion is the owner's call)
foreach ($m in @("checkpoints\stable_audio_3_small_sfx.safetensors","checkpoints\stable_audio_3_medium.safetensors","text_encoders\t5gemma_b_b_ul2.safetensors")) {
    Check ("audio model: " + $m) (Test-Path (Join-Path (Join-Path $Root "ComfyUI\models") $m))
}

# 9. the service is registered and gated
try {
    $t = Get-ScheduledTask -TaskName "ai-forge-audio-mcp" -ErrorAction Stop
    Check "autostart task ai-forge-audio-mcp" ($null -ne $t) ("state " + $t.State)
} catch { Check "autostart task ai-forge-audio-mcp" $false $_.Exception.Message }
$isAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if ($isAdmin) {
    $rule = Get-NetFirewallRule -DisplayName "ai-forge audio-mcp (portal only)" -ErrorAction SilentlyContinue
    $addr = @($rule | Get-NetFirewallAddressFilter | Select-Object -ExpandProperty RemoteAddress) -join ","
    Check "firewall rule 8097 portal-only" ($null -ne $rule -and $addr -eq "192.168.1.228") ("RemoteAddress " + $addr)
} else {
    # netsh reads a rule's filters WITHOUT elevation (measured 2026-12-11), and
    # this rule is the door's ONLY authentication - so the check that proves the
    # gate must not be the one that skips. Get-NetFirewallRule is the richer read
    # (an elevated shell); netsh is the one a normal shell can prove.
    $rarg = 'name=ai-forge audio-mcp (portal only)'
    $txt = & netsh advfirewall firewall show rule $rarg 2>&1
    $on = @($txt | Select-String -Pattern "^Enabled:\s+Yes").Count
    $lport = @($txt | Select-String -Pattern "^LocalPort:\s+8097\b").Count
    $rip = @($txt | Select-String -Pattern "^RemoteIP:\s+192\.168\.1\.228-192\.168\.1\.228\b").Count
    Check "firewall rule 8097 portal-only" ($on -eq 1 -and $lport -eq 1 -and $rip -eq 1) `
        ("netsh: Enabled=Yes Direction=In TCP LocalPort=8097 RemoteIP=192.168.1.228")
}

if ($Full) {
    $dsp = & $py (Join-Path $PSScriptRoot "audio\verify_dsp.py") 2>&1
    $dline = ($dsp | Select-String -Pattern "^\d+ gates, \d+ failed" | Select-Object -Last 1)
    Check "verify_dsp.py (the gate suite)" ("$dsp" -match "ALL PASS") ("$dline")
    $dv = & $py (Join-Path $PSScriptRoot "audio\verify_door.py") 2>&1
    $nfail = @($dv | Select-String -Pattern "^FAIL")
    Check "verify_door.py (the door over HTTP)" ($LASTEXITCODE -eq 0 -and $nfail.Count -eq 0) (@($dv | Select-String -Pattern "^PASS").Count.ToString() + " PASS lines, " + $nfail.Count + " FAIL lines")
    $ev = & $py (Join-Path $PSScriptRoot "audio\verify_edit.py") 2>&1
    $efail = @($ev | Select-String -Pattern "^FAIL")
    Check "verify_edit.py (the editing lane, through the door)" ($LASTEXITCODE -eq 0 -and $efail.Count -eq 0) (@($ev | Select-String -Pattern "^PASS").Count.ToString() + " PASS lines, " + $efail.Count + " FAIL lines, evidence in C:\forge\ComfyUI\output\gm_edit")
}

if ($Gpu) {
    $g1 = McpCall "audio_generate" @{ kind = "combat"; arm = "A"; seed = 4242; prompt = "a heavy sword hit on a monster body: a dampened metal clang mixed with a soft thwack, one short one-shot, no long tail" } 900
    Check "audio_generate through the door" ($g1.out.path -and (Test-Path $g1.out.path)) ("verdict " + $g1.verdict + " | gates " + $g1.n_gates + " | failed " + $g1.n_failed + " | " + $g1.out.path)
    # the render is FETCHABLE: the door's /files route resolves a bare basename
    # (the out path writes a month subdir, so a flat join 404'd: measured)
    $nm = Split-Path -Leaf ([string]$g1.out.path)
    try {
        $dl = Invoke-WebRequest "http://127.0.0.1:$Port/files/$nm" -UseBasicParsing -TimeoutSec 120
        $ondisk = (Get-Item ([string]$g1.out.path)).Length
        Check "GET /files fetches the render" ($dl.RawContentLength -eq $ondisk) ("$nm | " + $dl.RawContentLength + " bytes | " + $dl.Headers["Content-Type"])
    } catch { Check "GET /files fetches the render" $false $_.Exception.Message }
    # and EDITABLE: the P0.4 lane on the file the GPU just made (the kit's whole loop)
    try {
        $ops = @(@{ op = "lowpass"; params = @{ fc = 7000 } },
                 @{ op = "mix_level"; params = @{ target = -15.0; ceiling_dbfs = -0.9 } })
        $e1 = McpCall "audio_edit" @{ path = [string]$g1.out.path; ops = $ops; target_lufs = -15.0 } 300
        $ebad = @($e1.compare.new_defects | Where-Object { $_[1] -ne "info" })
        Check "audio_edit runs the lane on the fresh render" ($ebad.Count -eq 0 -and $e1.after.peak_dbfs -le -0.8 -and (Test-Path $e1.out)) ("LUFS " + $e1.before.lufs + " -> " + $e1.after.lufs + " | peak " + $e1.after.peak_dbfs + " dBFS | new " + (@($e1.compare.new_defects).Count) + " | " + $e1.out)
    } catch { Check "audio_edit runs the lane on the fresh render" $false $_.Exception.Message }
    $h2 = Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 20
    # VRAM TRUTH LAW (2026-12-12): this gate asks "did the ENGINE hand its pool
    # back", so it reads vram_free_engine_pool_mib. vram_free_mib is the DEVICE's
    # free (nvml via meshd): 340-1350 MiB on this box, because the retired
    # llama-prose lane holds ~10 GiB. Gating the device number here fails a
    # correct engine - the same WDDM illusion verify_door.py and audio_smoke.ps1
    # were reading.
    Check "the engine handed its VRAM pool back after the job" ($h2.health.vram_free_engine_pool_mib -gt 9000) ("engine pool " + $h2.health.vram_free_engine_pool_mib + " MiB | device free " + $h2.health.vram_free_mib + " MiB | node_state " + $h2.health.node_state + " | frees " + $h2.health.stats.frees)
}

# SYNC LAW (AUDIO_FORGE.md): C:\forge\kit is the live source, the portal repo's
# mesh\nodes\windows-audio is the COPY, and drift must fail a gate on this node -
# not the next box's install. Compare CONTENT with line endings normalized: git
# core.autocrlf rewrites the copies to CRLF at checkout, so a byte-hash compare
# cries drift on identical content (measured: 10 files "drifted", 9 of them pure
# EOL). The real drift it caught the first day: tools\audio_smoke.ps1 shipped
# without the VRAM-pool gate fix that went into the same kit commit.
$repoCopy = 'C:\forge\src\ai-portal\mesh\nodes\windows-audio'
if (Test-Path $repoCopy) {
    $drift = @()
    $cmp = 0
    Get-ChildItem $repoCopy -Recurse -File | ForEach-Object {
        $rel = $_.FullName.Substring($repoCopy.Length + 1)
        if ($rel -match '__pycache__|\.pyc$|^\.gitignore$|^README\.md$') { return }
        $src = Join-Path 'C:\forge\kit' $rel
        if (-not (Test-Path $src)) { $drift += ($rel + ' (no such file in the node kit)'); return }
        $cmp += 1
        $ta = [IO.File]::ReadAllText($src) -replace "`r`n", "`n"
        $tb = [IO.File]::ReadAllText($_.FullName) -replace "`r`n", "`n"
        if ($ta -ne $tb) { $drift += $rel }
    }
    Check "the deploy kit matches the node kit (sync law)" ($drift.Count -eq 0) ($cmp.ToString() + " files compared content-wise, drift: " + ((@($drift) | Select-Object -First 4) -join ', '))
} else {
    Write-Host "SKIP  the deploy-kit sync check (no clone at $repoCopy)" -ForegroundColor Yellow
}

Write-Host ""
Write-Host "portal-side check (run on halo.home.lan):" -ForegroundColor Cyan
Write-Host "  curl.exe -s http://RainbowBlock.home.lan:$Port/health" -ForegroundColor Cyan
Write-Host "  mesh lane (harness bootstrap law): the door is announced by the node registry - mesh_services node=rainbowblock shows the audio-mcp row; mesh_call door=rainbowblock/audio-mcp tool=audio_caps drives it (one door + one token, schema on demand)" -ForegroundColor Cyan
Write-Host "  default: NO harness MCP row - the door's tools/list is ~2.2k tokens of passive load on every model request (door price law); a direct row is an owner opt-in for one dedicated big-context session" -ForegroundColor Cyan
Write-Host "  Test-NetConnection RainbowBlock.home.lan -Port $Port   (run on halo.home.lan, if enabled)" -ForegroundColor Cyan
exit $fail
