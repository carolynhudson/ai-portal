# make_pair_code.ps1 - mint a one-time pairing code for the kit agent server.
# Hand the printed code to the portal harness: opencode --server
# http://RainbowBlock.home.lan:24096 (redeem via GET /auth/connect/<code>).
$ErrorActionPreference = "Stop"
$m = Get-Content (Join-Path $PSScriptRoot "agent_server.json") -Raw | ConvertFrom-Json
# agent_server.json carries a STABLE credential: user + password_file path
# (contents = shared subagent token). Older boxes may carry inline password.
$pw = $m.password
if (-not $pw -and $m.password_file) { $pw = (Get-Content $m.password_file -Raw).Trim() }
if (-not $pw) { throw "agent_server.json has neither password nor a readable password_file" }
$b64 = [Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($m.user + ":" + $pw))
$r = Invoke-RestMethod ("http://127.0.0.1:" + $m.port + "/api/pair") -Method Post `
    -Headers @{Authorization = ("Basic " + $b64)} -TimeoutSec 10
Write-Output ("pairing endpoint: " + $m.url)
Write-Output ("redeem: GET " + $m.url + "/auth/connect/<code>")
$r | ConvertTo-Json
