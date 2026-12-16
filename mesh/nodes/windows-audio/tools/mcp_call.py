import json, sys, urllib.request

# mcp_call.py <tool> [json-params-file] : call one door tool over MCP HTTP.
# Prints the result text. Token read from opencode.json, never printed.
cfg = json.load(open(r"C:\forge\kit\opencode.json", encoding="utf-8"))
mcp = (cfg.get("mcp") or {}).get("halo-kb") or {}
url = mcp["url"]
tool = sys.argv[1]
params = {}
if len(sys.argv) > 2:
    params = json.load(open(sys.argv[2], encoding="utf-8"))

body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": tool, "arguments": params}}).encode()
req = urllib.request.Request(url, data=body, headers={
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "Authorization": mcp.get("headers", {}).get("Authorization", "")})
with urllib.request.urlopen(req, timeout=60) as r:
    raw = r.read().decode("utf-8", "replace")
import re
m = re.search(r"data: (\{.*\})", raw)
payload = json.loads(m.group(1)) if m else json.loads(raw)
res = payload.get("result", payload)
for c in res.get("content", []):
    print(c.get("text", ""))
if res.get("isError"):
    print("(isError)")
    sys.exit(1)
