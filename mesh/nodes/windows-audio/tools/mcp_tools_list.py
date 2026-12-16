import json, re, urllib.request

# mcp_tools_list.py - ask the portal MCP door what tools my token sees NOW.
# Reads the endpoint + bearer token from C:\forge\kit\opencode.json (never prints the token).
cfg = json.load(open(r"C:\forge\kit\opencode.json", encoding="utf-8"))
mcp = (cfg.get("mcp") or {}).get("halo-kb") or {}
url = mcp.get("url")
headers = mcp.get("headers") or {}
if not url:
    print("no mcp.halo-kb.url in opencode.json"); raise SystemExit(1)
auth = headers.get("Authorization", "")
print("door:", re.sub(r"\/\/[^@]*@", "//<redacted>@", url) if "@" in url else url)

body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode()
req = urllib.request.Request(url, data=body, headers={
    "Content-Type": "application/json",
    "Accept": "application/json, text/event-stream",
    "Authorization": auth})
with urllib.request.urlopen(req, timeout=30) as r:
    raw = r.read().decode("utf-8", "replace")
# parse SSE "data: {...}" lines or plain json
m = re.search(r"data: (\{.*\})", raw)
payload = json.loads(m.group(1)) if m else json.loads(raw)
names = sorted(t["name"] for t in payload.get("result", {}).get("tools", []))
print("tools exposed to this token:", names)
