# register_audio_mcp_autostart.ps1 - start the audio-forge door at logon
# (user-level task; registration self-elevates; the action MUST carry
# -ExecutionPolicy Bypass: machine policy is Restricted, see 2026-11-07 law).
# The door idles itself: after audio_mcp.json's idle_s it POSTs /free, so an
# idle audio service leaves the GPU to the image forge and to mesh leases.
param(
    [string]$Root = "C:\forge",
    [string]$TaskName = "ai-forge-audio-mcp"
)
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
         ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Write-Host "elevating..."
    Start-Process powershell -Verb RunAs -ArgumentList "-File `"$PSCommandPath`" -Root `"$Root`" -TaskName `"$TaskName`""
    exit
}
$action = New-ScheduledTaskAction -Execute "powershell.exe" `
    -Argument "-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File `"$PSScriptRoot\start_audio_mcp.ps1`" -Root `"$Root`""
$trigger = New-ScheduledTaskTrigger -AtLogOn
$settings = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
    -StartWhenAvailable -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction SilentlyContinue
Register-ScheduledTask -TaskName $TaskName -Action $action -Trigger $trigger -Settings $settings `
    -Description "audio-forge MCP door, port 8097, firewall-gated to the portal box (AI portal)" | Out-Null
Write-Host "task '$TaskName' registered (starts hidden at logon)."
Write-Host "run now:  Start-ScheduledTask -TaskName '$TaskName'"
Write-Host "restart:  .\restart_audio_mcp.ps1 (no admin needed)"
