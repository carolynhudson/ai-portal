# restart_audio_mcp.ps1 - restart the audio-forge MCP server (port 8097).
# Kills the process listening on the port, then starts the launcher.
# No admin rights needed (own processes, Limited task).
param([int]$Port = 8097)
$procs = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue |
         Select-Object -ExpandProperty OwningProcess -Unique
foreach ($procId in $procs) {
    Stop-Process -Id $procId -Force -ErrorAction SilentlyContinue
    Write-Host "killed pid $procId"
}
Start-Sleep -Seconds 1
Start-Process -FilePath "powershell.exe" -WindowStyle Hidden -ArgumentList `
    "-NoProfile -ExecutionPolicy Bypass -File `"$PSScriptRoot\start_audio_mcp.ps1`""
Start-Sleep -Seconds 4
$listen = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listen) {
    Write-Host "audio door listening pid(s): $(($listen | Select-Object -ExpandProperty OwningProcess -Unique) -join ',')"
} else {
    Write-Host "NOT LISTENING - check C:\forge\logs\audio_mcp.log and C:\forge\logs\audio_mcp.err.log"
    exit 1
}
