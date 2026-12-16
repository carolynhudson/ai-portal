# audio_smoke.ps1 - P0.5: one render per CONTRACT, through the door, fetched, gated.
#
# The smoke is the "is the audio forge alive, and give me one file of each kind"
# command: 9 kinds (the game's contract set) rendered on the shipped lane, each
# file read back from disk, FETCHED over the door's GET /files route (the portal
# gets its audio that way), and gated on the door's own numbers: the loudness
# rung it reads from the spec (audio_caps -> lufs_by_kind, so this script has no
# loudness numbers of its own), the -0.9 dBFS ceiling, the render's gate list,
# and the loop seam (the loop lane runs on an ACCEPTED loop, at 0 GPU seconds).
#
# GPU: about 1-2 minutes for the 9 renders (the small-sfx lane runs 35 rows in
# 87 s), plus the first render's model load. One engine at a time and the door
# frees the engine after every job (the VRAM law), so this is safe to run while
# the image forge is idle - and it REFUSES with a reason if a mesh lease owns
# the card, which the script prints as SKIP, not FAIL.
#
# Exit code = the number of FAIL lines (0 is a live forge). The smoke FAILs on
# what the forge OWNS: no file, the rung, the ceiling, the length, fetchability,
# the loop seam, the VRAM handback. The door's own ANALYSIS verdict on a
# free-form prompt is MATERIAL for the render round (it prints with the file
# path), not a liveness failure: the prompts here are the smoke's, written from
# the ear verdicts, and the shipped prompts live in gm_set.SPEC.
#   powershell -ExecutionPolicy Bypass -File .\tools\audio_smoke.ps1
#   ... -Kinds combat,step       (a subset)
#   ... -Seed 4321               (a different seed sweep slot)
#   ... -NoGpu                   (the door + the loop lane only, no render)
#   ... -Strict                  (a door gate finding counts as a FAIL: the law
#                                 is the gate, for when the asks are SPEC prompts)
param(
    [int]$Port = 8097,
    [string]$Kinds = "combat,step,loot,stairs,rustle,spell,die,shout,ambient",
    [int]$Seed = 90210,
    [int]$TimeoutSec = 900,
    [switch]$NoGpu,
    [switch]$Strict
)
$fail = 0
$note = 0
function Check([string]$label, [bool]$ok, [string]$detail = "") {
    if ($ok) { Write-Host "PASS  $label $detail" -ForegroundColor Green }
    else     { Write-Host "FAIL  $label $detail" -ForegroundColor Red; $script:fail++ }
}
function Skip([string]$label, [string]$detail) {
    Write-Host "SKIP  $label $detail" -ForegroundColor Yellow
}
function Note([string]$label, [string]$detail) {
    Write-Host "NOTE  $label $detail" -ForegroundColor DarkGray; $script:note++
}
function McpCall([string]$name, $toolArgs, [int]$timeoutSec = 120) {
    $body = @{ jsonrpc = "2.0"; id = 1; method = "tools/call"
               params = @{ name = $name; arguments = $toolArgs } } |
              ConvertTo-Json -Depth 10 -Compress
    $r = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/mcp" -Method Post `
        -ContentType "application/json" -Body $body -TimeoutSec $timeoutSec
    $text = (@($r.result.content) | ForEach-Object { $_.text }) -join ""
    if ($r.result.isError) { throw ("tool " + $name + " answered isError: " + $text) }
    return ($text | ConvertFrom-Json)
}

# the prompts: the kit's own law is that the PROMPT OWNS THE SOURCE at
# conversational level and the DSP owns the distance, so none of these ask for
# "far away" (that is how a bed prompt renders silence: measured, memory 396).
# P0.7 (measured 2026-12-13, temp/prompt_law2.py): NAME THE SOURCES, NOT THE
# REGISTER. The old ambient ask said "a low room tone with air movement" - a
# spectrum instruction - and the engine made a 76.9 Hz drone with 0.0020 of the
# energy above the low band (the kind law's floor is 74.0 Hz / 0.0001, so it
# squeaked past by 2.9 Hz). Naming sources ("moving air through a dungeon,
# water drips, a faint torch crackle") at the same seed class measured 269.4 Hz
# with air 0.0211: 10x the air, 3.5x the centroid. A register word ("low",
# "deep", "dark" as a NOUN of tone) is a drone instruction; a source list is free.
$prompts = [ordered]@{
    combat  = "a heavy sword hit on a monster body: a dampened metal clang mixed with a soft thwack, one short one-shot, no long tail"
    step    = "a single heavy boot step on stone flags: a short scuff with grit and a small low thump, one-shot"
    loot    = "a wooden chest lid opening with coins and a metal clasp jingle, one short one-shot"
    stairs  = "one step on a worn stone stair: a heavy boot on stone with grit and a short tail, one-shot"
    rustle  = "a swarm of rats: many small body rustles, claw scratches and small squeaks, dense and continuous"
    spell   = "a magic missile cast: a short bright rising whoosh with an electric sparkle, one-shot"
    die     = "an armoured body falling dead: mail and plate clinks with a heavy dull thump, one-shot"
    shout   = "a monster roar: a guttural growl rising into a shout, one short one-shot"
    ambient = "a stone corridor ambience: moving air through a dungeon, occasional water drips, a faint torch crackle, continuous bed, no music"
}
$seconds = @{ ambient = 12.0; rustle = 3.0; spell = 2.0 }

$caps = McpCall "audio_caps" @{} 60
$ladder = $caps.lufs_by_kind
$ceil = [double]$caps.ceiling_dbfs
$tol = 1.5
if ($caps.lufs_tolerance_db) { $tol = [double]$caps.lufs_tolerance_db }
Check "the door answers audio_caps (the ladder, the ceiling, the kinds)" `
    (@($caps.kinds).Count -ge 9 -and $null -ne $ladder) ("kinds " + (@($caps.kinds) -join ",") + " | ceiling " + $ceil + " dBFS | tolerance " + $tol + " dB")

# (the count check lives below: in 5.1 `Check label (pipeline).Count -eq 0 ...`
# binds -eq/0 as POSITIONAL args, so the boolean must be computed on its own line)
$want = @($Kinds -split ",") | Where-Object { $_ }
$unknown = @()
foreach ($k in $want) { if (@($caps.kinds) -notcontains $k) { $unknown += $k } }
Check "the smoke asks only kinds the kit knows" ($unknown.Count -eq 0) ("asked " + ($want -join ",") + " | unknown: " + ($unknown -join ","))
$t0 = Get-Date
$rendered = 0
foreach ($k in $want) {
    if ($NoGpu) { Skip ("render " + $k) "-NoGpu"; continue }
    $secs = 1.5
    if ($seconds.ContainsKey($k)) { $secs = $seconds[$k] }
    try {
        $g = McpCall "audio_generate" @{ kind = $k; arm = "A"; seed = $Seed; prompt = $prompts.$k; seconds = $secs } $TimeoutSec
    } catch { Check ("render " + $k) $false $_.Exception.Message; continue }
    if ($g.verdict -eq "REFUSED" -or $g.verdict -eq "BUSY") {
        Skip ("render " + $k) ("the door yields the card: " + $g.reason)
        continue
    }
    $p = [string]$g.out.path
    $ok = $p -and (Test-Path $p)
    Check ("render " + $k) $ok ("verdict " + $g.verdict + " | gates " + $g.n_gates + " | failed " + $g.n_failed + " | " + $p)
    if (-not $ok) { continue }
    $rendered++
    $m = $g.measured
    $rung = [double]$ladder.$k
    Check ("  " + $k + ": lands the " + $rung + " LUFS rung (+" + $tol + ")") `
        ([math]::Abs([double]$m.lufs - $rung) -le $tol) ("LUFS " + $m.lufs + " | peak " + $m.peak_dbfs + " dBFS | true peak " + $m.analysis_summary.true_peak_dbfs + " dBFS")
    Check ("  " + $k + ": stays under the " + $ceil + " dBFS ceiling") ([double]$m.peak_dbfs -le $ceil + 0.1) ("peak " + $m.peak_dbfs + " dBFS")
    $len = [double]$m.len_s
    Check ("  " + $k + ": the length is the ask (+" + $secs + " s)") ($len -ge 0.2 -and $len -le $secs + 1.0) ("len " + $len + " s of " + $secs + " s asked")
    $nm = Split-Path -Leaf $p
    try {
        # -UseBasicParsing is NOT optional in 5.1: the IE engine's HTML parse of a
        # WAV response dies with "Object reference not set to an instance of an object"
        $dl = Invoke-WebRequest "http://127.0.0.1:$Port/files/$nm" -UseBasicParsing -TimeoutSec 120
        Check ("  " + $k + ": GET /files fetches it") ($dl.RawContentLength -eq (Get-Item $p).Length) ("$nm | " + $dl.RawContentLength + " bytes | " + $dl.Headers["Content-Type"])
    } catch { Check ("  " + $k + ": GET /files fetches it") $false $_.Exception.Message }
    if ([int]$g.n_failed -gt 0) {
        # MATERIAL, not a smoke failure: the door's own law on a free-form ask.
        # The gate's measured/req text travels in the response, so the note is
        # the finding in one line, with the file to listen to.
        $asum = $g.measured.analysis_summary
        Note ("  " + $k + ": the door's law says this render is not shippable") ("verdict " + $g.verdict + " | shippable " + $g.shippable + " | hard [" + (@($asum.hard) -join ",") + "] | soft [" + (@($asum.soft) -join ",") + "] | " + $p)
        foreach ($gt in @($g.gates | Where-Object { -not $_.pass })) {
            Note ("  " + $k + " gate: " + [string]$gt.name) ("measured " + [string]$gt.measured + " | req " + [string]$gt.req)
        }
        if ($Strict) {
            Check ("  " + $k + " (-Strict): the door's verdict is PASS") ($g.verdict -eq "PASS") ($g.n_failed.ToString() + " gate(s) failed, see the notes above")
        }
    }
}

# the loop lane, on an accepted loop: a real period, the seam gates, 0 GPU seconds
if (-not $NoGpu) {
    $lp = "C:\forge\ComfyUI\output\gm_sfx\amb_forest.wav"
    try {
        $l1 = McpCall "audio_loop" @{ path = $lp } 300
        $wrap = [double]$l1.loop.wrap_step_db
        Check "audio_loop closes an accepted loop (the seam law)" ($wrap -le [double]$l1.loop.wrap_limit_db) ("lag " + $l1.loop.lag + " s | corr " + $l1.loop.corr + " | wrap " + $wrap + " dB vs floor " + $l1.loop.wrap_limit_db + " | sag " + $l1.loop.sag_db + " dB")
        Check "  the loop's file is fetchable" (Test-Path $l1.out) ("$($l1.out)")
    } catch { Check "audio_loop closes an accepted loop (the seam law)" $false $_.Exception.Message }
}

$h = Invoke-RestMethod "http://127.0.0.1:$Port/health" -TimeoutSec 20
# VRAM TRUTH LAW (measured 2026-12-12): this gate asks "did the ENGINE hand its
# pool back", so it reads vram_free_engine_pool_mib. vram_free_mib is the DEVICE's
# free (nvml via meshd) - 340-1300 MiB on this box, because the retired
# llama-prose lane holds ~10 GiB. Gating the device number here fails a correct
# engine, exactly as verify_door.py's version did.
Check "the engine handed its VRAM pool back" ([double]$h.health.vram_free_engine_pool_mib -gt 9000) ("engine pool " + $h.health.vram_free_engine_pool_mib + " MiB | device free " + $h.health.vram_free_mib + " MiB | node_state " + $h.health.node_state + " | ram_free " + $h.health.ram_free_mib + " MiB | frees " + $h.health.stats.frees + " | renders " + $h.health.stats.renders)
Write-Host ""
Write-Host ("smoke: {0} of {1} kinds rendered in {2:N0} s, seed {3}; {4} note(s) of material; exit {5} (FAIL count){6}" -f `
    $rendered, $want.Count, ((Get-Date) - $t0).TotalSeconds, $Seed, $note, $fail, $(if ($Strict) { ", -Strict" } else { "" })) -ForegroundColor Cyan
exit $fail
