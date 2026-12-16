import json, re, urllib.request

cfg = json.load(open(r"C:\forge\kit\opencode.json", encoding="utf-8"))
mcp = (cfg.get("mcp") or {}).get("halo-kb") or {}
body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
req = urllib.request.Request(mcp["url"], data=body, headers={
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "Authorization": mcp.get("headers", {}).get("Authorization", "")})
with urllib.request.urlopen(req, timeout=30) as r:
    raw = r.read().decode("utf-8", "replace")
m = re.search(r"data: (\{.*\})", raw)
payload = json.loads(m.group(1)) if m else json.loads(raw)
for t in payload["result"]["tools"]:
    if t["name"] == "thread_post":
        print(json.dumps(t.get("inputSchema", {}), indent=1))
