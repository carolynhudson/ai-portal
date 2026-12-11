# firewall_audio_mcp.ps1 - scope the audio-forge door's port to the portal box
# (self-elevates). tools\audio_mcp.py has NO authentication, like ComfyUI and the
# image door: the firewall IS the security model. Inbound 8097 allowed ONLY from
# halo.home.lan. Keep the IP, never a name: a name rule freezes the IP at add time
# (IMAGE_FORGE law). NetSecurity cmdlets, NOT netsh (netsh context broken here).
# The door answers GET /health with the engine state and the gate law, so the
# portal reads it as a status page, and POST /mcp is the tool surface.
param(
    [string]$PortalIp = "192.168.1.228",   # halo.home.lan (static lease: verify)
    [int]$Port = 8097,
    [string]$RuleName = "ai-forge audio-mcp (portal only)"
)
$admin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()
         ).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
if (-not $admin) {
    Write-Host "elevating..."
    Start-Process powershell -Verb RunAs -ArgumentList "-File `"$PSCommandPath`" -PortalIp $PortalIp -Port $Port -RuleName `"$RuleName`""
    exit
}
Remove-NetFirewallRule -DisplayName $RuleName -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName $RuleName -Direction Inbound -Action Allow `
    -Protocol TCP -LocalPort $Port -RemoteAddress $PortalIp -Profile Any |
    Out-Null
Write-Host "inbound TCP $Port now allowed ONLY from $PortalIp"
Write-Host "verify:  Get-NetFirewallRule -DisplayName `"$RuleName`" | Get-NetFirewallPortFilter"
Write-Host "         ... | Get-NetFirewallAddressFilter"
