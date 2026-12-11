import json, sys, urllib.request
API = "http://127.0.0.1:8188"
pid = sys.argv[1]
with urllib.request.urlopen(API + "/history/" + pid, timeout=30) as r:
    h = json.load(r)
if pid not in h:
    print("not finished")
    sys.exit(2)
out = h[pid]
st = out.get("status", {})
if st.get("status_str") == "error":
    print("ERROR", json.dumps(st)[:400]); sys.exit(1)
for nid, o in out.get("outputs", {}).items():
    for img in o.get("images", []):
        q = urllib.parse.urlencode({"filename": img["filename"],
                                    "subfolder": img.get("subfolder", ""),
                                    "type": img.get("type", "output")})
        with urllib.request.urlopen(API + "/view?" + q, timeout=60) as r:
            data = r.read()
        p = r"C:\Users\morgi\AppData\Local\Temp\opencode\late_" + img["filename"].replace("/", "_")
        open(p, "wb").write(data)
        print("fetched", len(data), "bytes ->", p)
sys.exit(0)
