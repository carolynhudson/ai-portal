# start_audio_mcp.ps1 - launch the audio-forge MCP server (hidden, logged).
# The audio door is tools\audio_mcp.py: ComfyUI stable-audio-3 generation, the
# deterministic edit/analysis surface, the gate law, and the idle-free law, all
# behind MCP on port 8097. NO authentication (the firewall rule scopes the port
# to the portal box, the same law as the image forge: firewall_forge_mcp.ps1).
# Idempotent: exits 0 if the port already listens, so logon + manual is safe.
# Machine execution policy is Restricted, so the caller's -ExecutionPolicy Bypass
# is what lets this run (2026-11-07 law). The venv python is the one with numpy,
# scipy, soundfile and torch: system python has none of them (measured 2026-12-10,
# ModuleNotFoundError: numpy), so a launcher that uses bare "python" ships a door
# that dies at import.
param([string]$Root = "C:\forge", [int]$Port = 8097)
$ErrorActionPreference = "Stop"
if (Get-NetTCPConnection -State Listen -LocalPort $Port -ErrorAction SilentlyContinue) {
    Write-Output ("audio door already listening on port " + $Port + " - no start needed")
    exit 0
}
$log = Join-Path $Root "logs\audio_mcp.log"
New-Item -ItemType Directory -Force (Split-Path $log) | Out-Null
$py = Join-Path $Root "venv\Scripts\python.exe"
"--- start $(Get-Date -Format 's') ---" | Add-Content $log
Start-Process -FilePath $py -ArgumentList "`"$Root\kit\tools\audio_mcp.py`"" `
    -WindowStyle Hidden -WorkingDirectory "$Root\kit" -RedirectStandardOutput $log `
    -RedirectStandardError (Join-Path $Root "logs\audio_mcp.err.log")
Write-Output ("audio door started on " + $Port + " (log: " + $log + ")")
