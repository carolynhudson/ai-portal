# retire_prose.ps1 - retire the dedicated prose lane (llama-server :8081). Self-elevates.
# LAW (owner 2026-11-12): the router (:8082) is the ONLY network-exposed llama.cpp
# surface. The prose model (Qwen3-30b-A3B-Instruct Q4_K_M) lives in the router library
# C:\forge\llama\router\models, so this lane is pure duplication of a file the router
# already loads on demand. Measured 2026-12-12, why it matters to the forges: the lane
# held ~10 GiB VRAM 24/7 (used 10090 MiB, meshd free 1175 MiB against the 3072 floor),
# which kept meshd verdict.state=busy, which meant NO mesh GPU lease could ever be
# granted on this node. After retiring: used 2351 MiB, free 8914 MiB, state=safe.
# Reversible: .\retire_prose.ps1 -Restore re-enables task + firewall rule and starts it.
# WHY THIS FILE CHANGED: the old version ran un-elevated with -ErrorAction SilentlyContinue
# on Disable-ScheduledTask and Disable-NetFirewallRule, both of which answer "Access is
# denied", and it printed "prose lane RETIRED" anyway. The lane therefore resurrected at
# the next logon - which is exactly what had happened (task Ready/Enabled, running since
# boot). A gate that reports success on a swallowed failure is a lying gate: now every
# step is verified and a non-durable retire exits 1 and says what is left.
param([switch]$Restore)
$ErrorActionPreference = "Stop"
$task = "ai-forge-llama-prose"
$rule = "ai-forge llama prose (portal only)"
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
         ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    $cli = ""
    if ($Restore) { $cli = " -Restore" }
    Write-Output "elevating (task control and firewall rules need admin)..."
    Start-Process powershell -Verb RunAs -ArgumentList "-ExecutionPolicy Bypass -File `"$PSCommandPath`"$cli"
    exit
}
# The node's own numbers: meshd /healthz is open (no token) and is the lease authority,
# so this is the number a lease decision is made from, not a per-process CUDA pool view.
function Get-NodeState {
    try {
        $h = Invoke-RestMethod "http://127.0.0.1:8092/healthz" -TimeoutSec 8
        return "meshd state=$($h.verdict.state) free_vram_mib=$($h.verdict.free_vram_mib) free_ram_mib=$($h.verdict.free_ram_mib) floor=$($h.verdict.policy.vram_free_min_mib)"
    } catch {
        return "meshd /healthz unreadable: $($_.Exception.Message)"
    }
}
if ($Restore) {
    Enable-ScheduledTask -TaskName $task | Out-Null
    Enable-NetFirewallRule -DisplayName $rule | Out-Null
    Start-ScheduledTask -TaskName $task
    Start-Sleep -Seconds 8
    $st = (Get-ScheduledTask -TaskName $task).State
    Write-Output "prose lane RESTORED: task State=$st, firewall rule enabled, task started"
    Write-Output "after: $(Get-NodeState)"
    exit 0
}
Write-Output "before: $(Get-NodeState)"
Disable-ScheduledTask -TaskName $task | Out-Null
Stop-ScheduledTask -TaskName $task -ErrorAction SilentlyContinue
foreach ($c in (Get-NetTCPConnection -State Listen -LocalPort 8081 -ErrorAction SilentlyContinue)) {
    Stop-Process -Id $c.OwningProcess -Force -ErrorAction SilentlyContinue
}
Start-Sleep -Seconds 3
if (Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue) {
    Disable-NetFirewallRule -DisplayName $rule | Out-Null
}
# Verify, do not assume: the point of the exercise is a lane that stays retired.
$listen = @(Get-NetTCPConnection -State Listen -LocalPort 8081 -ErrorAction SilentlyContinue)
$taskState = (Get-ScheduledTask -TaskName $task).State
$ruleEnabled = $null
$rf = Get-NetFirewallRule -DisplayName $rule -ErrorAction SilentlyContinue
if ($rf) { $ruleEnabled = $rf.Enabled }
$fail = @()
if ($listen.Count -gt 0) { $fail += "8081 still listening (pid $($listen[0].OwningProcess))" }
if ($taskState -ne "Disabled") { $fail += "task not disabled: State=$taskState (it will start again at logon)" }
if ($null -ne $ruleEnabled -and "$ruleEnabled" -ne "False") { $fail += "firewall rule still enabled: $ruleEnabled" }
Write-Output "after:  $(Get-NodeState)"
Write-Output "task State=$taskState   firewall rule Enabled=$ruleEnabled"
if ($fail.Count -gt 0) {
    Write-Output "RETIRE INCOMPLETE:"
    foreach ($f in $fail) { Write-Output "  - $f" }
    Write-Output "Run .\retire_prose.ps1 from an elevated shell to finish it."
    exit 1
}
Write-Output "prose lane RETIRED, verified durable: task Disabled, 8081 closed, firewall rule off"
Write-Output "router id Qwen3-30b-A3B-Instruct replaces it (chat model=<id> loads on demand)"
exit 0
