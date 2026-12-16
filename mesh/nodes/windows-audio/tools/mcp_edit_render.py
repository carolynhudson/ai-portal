import json
import time
import urllib.request

# mcp_edit_render.py : live E2E of the portal's repro through the MCP door:
# qwen21_edit with fills(image, prompt, negative_prompt, resolution) + seeds,
# then measure the output (corners must stay flat magenta per the brief).
URL = "http://127.0.0.1:8096/mcp"


def rpc(method, params=None):
    body = {"jsonrpc": "2.0", "id": int(time.time() * 1000) % 10**9,
            "method": method, "params": params or {}}
    r = urllib.request.Request(URL, data=json.dumps(body).encode(),
                               headers={"Content-Type": "application/json"})
    return json.loads(urllib.request.urlopen(r, timeout=1800).read().decode())


def call(tool, args):
    res = rpc("tools/call", {"name": tool, "arguments": args})["result"]
    return res.get("isError", False), json.loads(res["content"][0]["text"])


err, r = call("forge_render", {
    "contract": "qwen21_edit",
    "fills": {
        "image": "ring_src_s999.png",
        "prompt": ("Preserve <image1> exactly as the base image: keep the megastructure "
                   "ring and the pasture beneath it untouched - same shapes, same lighting, "
                   "same colors. Every area outside the ring and pasture must remain the "
                   "flat solid magenta chroma background (RGB 255, 0, 255) with no gradients, "
                   "no shadows, no new objects, no text."),
        "negative_prompt": "gradient background, shadows on background, text, watermark, "
                           "new objects, changed pasture, cropped ring",
        "resolution": 0},
    "seeds": [42],
    "prefix": "forge/ringedit",
    "timeout_s": 1500})
print("render isError=%s" % err)
print(json.dumps(r, indent=1)[:1200])
if not err and r.get("ok"):
    res0 = r["results"][0]
    err, v = call("forge_verify", {"filename": res0["filename"],
                                   "subfolder": res0.get("subfolder", ""),
                                   "spec": {}})
    print("verify:", json.dumps(v, indent=1)[:900])
    err, g = call("forge_getfile", {"filename": res0["filename"],
                                    "subfolder": res0.get("subfolder", "")})
    print("getfile:", json.dumps(g)[:400])
