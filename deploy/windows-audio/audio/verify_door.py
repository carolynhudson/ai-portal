"""audio/verify_door.py - the audio forge's DOOR test: every tool of
`tools\\audio_mcp.py` called over MCP exactly as the portal calls it.

`verify_dsp.py` proves the DSP and the laws (it imports the door and checks its
measure table). This file proves the SERVICE: the JSON-RPC handshake, the tool
table, each answer's numbers, the download route, and the REFUSALS - a door that
does not refuse a bad op name, a bad room, a path outside its roots, or a render
whose out_root escapes the forge is a door that will quietly do the wrong thing
at 3 a.m. from a portal prompt.

Every probe prints one line: PASS (with the measured numbers) or FAIL. Exit code
= the number of FAILs, so `verify_audio.ps1 -Full` and CI both read it.

The length/fill probes ride the door's `op_reports`: `extend_tail`'s `add_s`,
`max_add_s` and `short_s`, its `refused` with the reason, and `inpaint`'s span
mode, source and correlation. That key is the promise that an op's own
measurement reaches the caller - a refusal the caller cannot see is a refusal
that never happened.

Run (the door must be listening; start it with `..\\start_audio_mcp.ps1`):

    C:\\forge\\venv\\Scripts\\python.exe audio\\verify_door.py [--url URL] [--gpu]

`--gpu` adds the GPU lane: one free-form generate, one spec row, and the idle
law (the door's VRAM must be back after the jobs). That costs renders and VRAM,
so it is opt-in; the CPU probes never touch the engine.

The replay probe finds its own subject: the newest `C:\\forge\\logs\\gm_ab-*.json`
whose raw FLACs are still on disk, so it keeps working as new runs land.
"""

import argparse
import glob
import json
import os
import urllib.parse
import urllib.request

DEFAULT_URL = "http://127.0.0.1:8097"
SFX = r"C:\forge\ComfyUI\output\gm_sfx"
SPEC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gm_ab.json")
NEED = ["audio_health", "audio_caps", "audio_laws", "audio_ops", "audio_analyze",
        "audio_compare", "audio_edit", "audio_place", "audio_loop",
        "audio_generate", "audio_render_row", "audio_replay",
        "audio_validate_spec", "audio_getfile", "audio_free"]
fails = [0]
_id = [0]


def rpc(url, method, params=None):
    """One JSON-RPC call to POST /mcp. A notification answers 202 with no body."""
    _id[0] += 1
    body = {"jsonrpc": "2.0", "id": _id[0], "method": method, "params": params or {}}
    req = urllib.request.Request(
        url + "/mcp", data=json.dumps(body).encode(), method="POST",
        headers={"Content-Type": "application/json",
                 "Accept": "application/json, text/event-stream"})
    with urllib.request.urlopen(req, timeout=1800) as r:
        raw = r.read().decode()
    return json.loads(raw) if raw else {}


def call(url, name, args=None):
    rep = rpc(url, "tools/call", {"name": name, "arguments": args or {}})
    if "error" in rep:
        return {"__rpc_error": rep["error"]}
    res = rep.get("result") or {}
    return {"is_error": bool(res.get("isError")),
            "text": "".join(c.get("text", "") for c in res.get("content") or [])}


def show(tag, res, keys=(), expect_error=False):
    """One PASS/FAIL line per probe. `keys` are the numbers to echo (dots walk
    dicts, an integer part walks a list)."""
    def at(d, path):
        cur = d
        for part in path.split("."):
            if isinstance(cur, dict):
                cur = cur.get(part)
            elif isinstance(cur, list) and part.isdigit():
                cur = cur[int(part)] if int(part) < len(cur) else None
            else:
                cur = None
        return cur
    if res.get("__rpc_error"):
        fails[0] += 1
        print("FAIL %-26s RPC %s" % (tag, json.dumps(res["__rpc_error"])[:200]))
        return None
    if res.get("is_error"):
        if expect_error:
            print("PASS %-26s REFUSED: %s" % (tag, res["text"][:150]))
            return None
        fails[0] += 1
        print("FAIL %-26s %s" % (tag, res["text"][:280]))
        return None
    if expect_error:
        fails[0] += 1
        print("FAIL %-26s expected a refusal, got data" % tag)
        return None
    try:
        d = json.loads(res["text"])
    except Exception:
        fails[0] += 1
        print("FAIL %-26s not JSON: %s" % (tag, res["text"][:200]))
        return None
    print("PASS %-26s %s" % (tag, " ".join(
        "%s=%s" % (k, json.dumps(at(d, k))[:58]) for k in keys)))
    return d


def replay_subject():
    """The newest A/B run whose RAW FLACs are still on disk: row id, arm, seed."""
    for ev in sorted(glob.glob(r"C:\forge\logs\gm_ab-*.json"),
                     key=os.path.getmtime)[::-1]:
        try:
            with open(ev, "r") as fh:
                cands = json.load(fh).get("candidates") or []
        except Exception:
            continue
        for c in cands:
            paths = ((c.get("raw") or {}).get("paths") or [])
            if paths and all(os.path.exists(p) for p in paths):
                return ev, str(c["id"]), str(c["arm"]), int(c["seed"])
    return None, None, None, None


def vram_truth_law(url):
    """VRAM NAMING LAW (measured 2026-12-12, this 2080 Ti / Windows 11): a door
    must advertise the headroom the node's lease authority will actually commit.
    The device's free VRAM is nvml's (meshd's open /healthz); the engine's own
    pool reading is a per-process WDDM view and measured 9063 MiB "free" on a
    device with 342 MiB free - and a fresh torch.cuda.mem_get_info() said 7868.
    So the gate is: the door's `vram_free_mib` tracks meshd's number, it names
    its source, and the pool reading ships labelled as NOT headroom."""
    try:
        with urllib.request.urlopen("http://127.0.0.1:8092/healthz", timeout=8) as r:
            mz = json.loads(r.read())
    except Exception as exc:                               # noqa: BLE001
        fails[0] += 1
        print("FAIL %-26s meshd /healthz unreachable: %s" % ("vram truth source", exc))
        return
    mesh_free = (mz.get("verdict") or {}).get("free_vram_mib")
    h = call(url, "audio_health")
    d = json.loads(h["text"]) if h.get("text", "").strip().startswith("{") else {}
    door_free = d.get("vram_free_mib")
    pool = d.get("vram_free_engine_pool_mib")
    src = d.get("vram_source") or ""
    print("PASS %-26s meshd(nvml)=%s MiB  door=%s MiB  engine pool=%s MiB  "
          "node_state=%s  source=%s" % ("vram truth law", mesh_free, door_free, pool,
                                        d.get("node_state"), src))
    if door_free is None:
        fails[0] += 1
        print("FAIL %-26s the door reports no device vram_free_mib" % "vram truth law")
    elif mesh_free is not None and abs(door_free - mesh_free) > 1024:
        fails[0] += 1
        print("FAIL %-26s door says %s MiB, the lease authority says %s MiB"
              % ("vram truth law", door_free, mesh_free))
    if pool is None or "nvml" not in src:
        fails[0] += 1
        print("FAIL %-26s the pool reading is unlabelled (source %r) - the WDDM "
              "number must never be the advertised headroom" % ("vram truth law", src))


def cpu_probes(url):
    rep = rpc(url, "initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                                 "clientInfo": {"name": "verify_door", "version": "1"}})
    si = (rep.get("result") or {}).get("serverInfo") or {}
    print("PASS %-26s %s" % ("initialize", json.dumps(si)))
    if not si.get("name"):
        fails[0] += 1
        print("FAIL %-26s no serverInfo" % "initialize")
    rpc(url, "notifications/initialized")
    tl = rpc(url, "tools/list")
    tools = [t["name"] for t in (tl.get("result") or {}).get("tools") or []]
    missing = [t for t in NEED if t not in tools]
    print("%-5s %-26s %d tools, missing %s"
          % ("PASS" if not missing else "FAIL", "tools/list", len(tools),
             ", ".join(missing) or "none"))
    if missing:
        fails[0] += 1

    show("audio_health", call(url, "audio_health"),
         ["ok", "engine_up", "vram_total_mib", "vram_free_mib", "pytorch_version",
          "stats.renders"])
    vram_truth_law(url)
    show("audio_caps", call(url, "audio_caps"),
         ["contract.samplerate", "contract.subtype", "contract.channels_one_shot",
          "ceiling_dbfs", "ops", "rooms", "kinds", "engines.A.label"])
    show("audio_validate_spec", call(url, "audio_validate_spec"),
         ["verdict", "rows", "accepted_law_checked_rows", "problems",
          "accepted_law_problems"])
    show("audio_laws adv_hurt_heavy", call(url, "audio_laws",
                                           {"id": "adv_hurt_heavy"}),
         ["rows.0.id", "rows.0.kind", "rows.0.ladder_lufs",
          "rows.0.law_centroid_hz", "rows.0.accepted.centroid_hz",
          "rows.0.takes", "law_gate_problems"])
    show("audio_laws kind=step", call(url, "audio_laws", {"kind": "step"}),
         ["rows.0.id", "rows.0.law_band_min", "accepted_corpus_n"])
    show("audio_ops", call(url, "audio_ops"), ["n", "signals", "report_ops"])
    show("audio_ops lowpass", call(url, "audio_ops", {"name": "lowpass"}),
         ["op", "schema", "measured.bed.delta.centroid_hz"])
    show("audio_analyze one-shot", call(url, "audio_analyze",
                                        {"path": SFX + r"\sword_hit_monster.wav"}),
         ["dur_s", "lufs", "centroid_hz", "cpp", "verdict", "channels",
          "band_detail.0.name"])
    show("audio_analyze loop", call(url, "audio_analyze",
                                    {"path": SFX + r"\amb_forest.wav",
                                     "loop": True}),
         ["dur_s", "lufs", "analysis.verdict", "analysis.sag_db"])
    ed = show("audio_edit 4 ops", call(url, "audio_edit", {
        "path": SFX + r"\sword_hit_monster.wav",
        "ops": [{"op": "lowpass", "params": {"fc": 6000}},
                {"op": "highpass", "params": {"fc": 120}},
                {"op": "eq_peak", "params": {"fc": 3000, "gain_db": 2.0, "q": 1.0}},
                {"op": "gain", "params": {"db": -2}}]}),
        ["contract.dur_s", "contract.channels", "before.lufs", "after.lufs",
         "before.centroid_hz", "after.centroid_hz", "compare.verdict_after",
         "compare.new_defects"])
    # the door's own download route, on the file the edit above wrote
    if ed and ed.get("out"):
        try:
            nm = os.path.basename(ed["out"])
            with urllib.request.urlopen(url + "/files/" + urllib.parse.quote(nm),
                                        timeout=120) as r:
                data, ctype = r.read(), r.headers.get("Content-Type")
            on = os.path.getsize(ed["out"])
            if len(data) == on and ctype == "audio/wav":
                print("PASS %-26s %s -> %d bytes (%s), on disk %d"
                      % ("GET /files/<name>", nm, len(data), ctype, on))
            else:
                fails[0] += 1
                print("FAIL %-26s %d bytes vs on disk %d, ctype %s"
                      % ("GET /files/<name>", len(data), on, ctype))
        except Exception as exc:
            fails[0] += 1
            print("FAIL %-26s %s" % ("GET /files/<name>", exc))
    # THE LENGTH AND FILL LANES OVER THE WIRE: `op_reports` is the door's promise
    # that an op's own measurement reaches the caller - a `short_s` shortfall, a
    # refusal with its reason, a fill's source. A report that never leaves the
    # process cannot be acted on by the model that has to decide the next step.
    show("audio_edit extend_tail +0.4 s", call(url, "audio_edit", {
        "path": SFX + r"\step_walk.wav",
        "ops": [{"op": "extend_tail", "params": {"add_s": 0.4}}]}),
        ["contract.dur_s", "compare.verdict_after", "compare.same_length",
         "op_reports.0.op", "op_reports.0.report.add_s",
         "op_reports.0.report.max_add_s", "op_reports.0.report.short_s"])
    show("audio_edit extend_tail past the decay", call(url, "audio_edit", {
        "path": SFX + r"\sword_hit_monster.wav",
        "ops": [{"op": "extend_tail", "params": {"add_s": 1.2}}]}),
        ["contract.dur_s", "op_reports.0.report.refused",
         "op_reports.0.report.max_add_s", "op_reports.0.report.reason"])
    show("audio_edit inpaint a hole from a take", call(url, "audio_edit", {
        "path": SFX + r"\step_walk.wav",
        "ops": [{"op": "inpaint", "params": {"spans": [[0.45, 0.48]], "mode": "take",
                                             "src": SFX + r"\step_walk_pair.wav"}}]}),
        ["contract.dur_s", "compare.verdict_after", "compare.fixed_defects",
         "op_reports.0.report.spans.0.mode", "op_reports.0.report.spans.0.src_s",
         "op_reports.0.report.spans.0.corr", "op_reports.0.report.zeros_out_runs"])
    show("audio_place 12 m of air", call(url, "audio_place", {
        "path": SFX + r"\sword_hit_monster.wav", "distance_m": 12.0}),
        ["distance_m", "before.lufs", "after.lufs", "before.centroid_hz",
         "after.centroid_hz"])
    show("audio_place tavern room", call(url, "audio_place", {
        "path": SFX + r"\sword_hit_monster.wav", "room": "tavern", "wet": 0.25}),
        ["room", "wet", "before.cpp", "after.cpp", "after.lufs"])
    show("audio_loop amb_forest", call(url, "audio_loop",
                                       {"path": SFX + r"\amb_forest.wav"}),
         ["loop.lag", "loop.corr", "loop.score", "loop.sag_db",
          "loop.wrap_step_db", "loop.wrap_limit_db"])
    show("audio_compare same file", call(url, "audio_compare", {
        "a": SFX + r"\sword_hit_monster.wav",
        "b": SFX + r"\sword_hit_monster.wav"}),
        ["verdict_before", "verdict_after", "same_length", "new_defects"])
    show("audio_getfile", call(url, "audio_getfile",
                               {"path": SFX + r"\sword_hit_monster.wav"}),
         ["bytes", "download"])
    ev, rid, arm, seed = replay_subject()
    if not ev:
        fails[0] += 1
        print("FAIL %-26s no A/B run with raws on disk to replay" % "audio_replay")
    else:
        show("audio_replay " + rid, call(url, "audio_replay", {
            "evidence": ev, "spec": SPEC, "row": rid, "arm": arm, "seed": seed}),
            ["row", "arm", "seed", "verdict", "n_failed", "out.path"])
    print("== refusals (the door's law, exercised on purpose) ==")
    for tag, res in [
        ("op name not in the kit", call(url, "audio_edit", {
            "path": SFX + r"\step_walk.wav", "ops": [{"op": "no_such_op"}]})),
        ("room not in ROOMS", call(url, "audio_place", {
            "path": SFX + r"\step_walk.wav", "room": "castle"})),
        ("row not in the spec", call(url, "audio_render_row",
                                     {"row": "no_such_row"})),
        ("law id not in the spec", call(url, "audio_laws",
                                        {"id": "no_such_row"})),
        ("edit with no ops", call(url, "audio_edit",
                                  {"path": SFX + r"\step_walk.wav"})),
        ("read outside the roots", call(url, "audio_analyze", {
            "path": r"C:\Windows\System32\cmd.exe"})),
        ("write into the log dir", call(url, "audio_edit", {
            "path": SFX + r"\step_walk.wav", "out": r"C:\forge\logs\evil.wav",
            "ops": [{"op": "gain", "params": {"db": 0}}]})),
        ("render out_root escape", call(url, "audio_generate", {
            "kind": "combat", "prompt": "a sword hit", "seed": 1,
            "out_root": r"C:\Windows\Temp"})),
        ("generate with no prompt", call(url, "audio_generate",
                                         {"kind": "combat", "seed": 1})),
        ("file that does not exist", call(url, "audio_analyze", {
            "path": r"C:\forge\ComfyUI\output\gm_sfx\no_such_file.wav"})),
        ("inpaint src outside the roots", call(url, "audio_edit", {
            "path": SFX + r"\step_walk.wav",
            "ops": [{"op": "inpaint", "params": {"spans": [[0.2, 0.212]],
                                                 "mode": "take",
                                                 "src": r"C:\Windows\System32\cmd.exe"}}]})),
    ]:
        show(tag, res, expect_error=True)
    show("audio_free", call(url, "audio_free"),
         ["state.vram_free_mib", "state.ram_free_mib"])


def gpu_probes(url):
    print("== the GPU lane (renders: minutes and VRAM) ==")
    g = show("audio_generate combat", call(url, "audio_generate", {
        "kind": "combat", "arm": "A", "seed": 4242,
        "prompt": "a heavy sword hit on a monster body: a dampened metal clang "
                  "mixed with a soft thwack, one short one-shot, no long tail"}),
        ["verdict", "n_gates", "n_failed", "shippable", "out.path",
         "measured.lufs", "measured.peak_dbfs", "measured.centroid_hz"])
    if g and g.get("verdict") != "PASS":
        for f in (g.get("failures") or [])[:6]:
            print("     gate: %s" % str(f)[:180])
    r = show("audio_render_row", call(url, "audio_render_row", {
        "row": "sword_hit_monster", "arm": "A", "seed": 21002}),
        ["row", "verdict", "n_gates", "n_failed", "out.path", "measured.lufs"])
    if r and r.get("verdict") != "PASS":
        for f in (r.get("failures") or [])[:6]:
            print("     gate: %s" % str(f)[:180])
    h = show("audio_health after the jobs", call(url, "audio_health"),
             ["vram_free_mib", "vram_free_engine_pool_mib", "ram_free_mib",
              "stats.renders", "stats.frees"])
    # The idle law is about the ENGINE: it must hand its pool back after a job.
    # (Gate fixed 2026-12-12: this used to test `vram_free_mib >= 9000`, which it
    # passed by reading the WDDM pool number on a device with 342 MiB free - a PASS
    # bought with a lie. Device headroom is gated against meshd by vram_truth_law.)
    if h and (h.get("vram_free_engine_pool_mib") or 0) < 9000:
        fails[0] += 1
        print("FAIL %-26s the engine kept its VRAM (%s MiB pool free)"
              % ("idle law after a job", h.get("vram_free_engine_pool_mib")))


def main():
    ap = argparse.ArgumentParser(description="test the audio forge door over MCP")
    ap.add_argument("--url", default=DEFAULT_URL)
    ap.add_argument("--gpu", action="store_true",
                    help="also run the GPU lane (renders, minutes, VRAM)")
    a = ap.parse_args()
    print("audio door verify: %s" % a.url)
    cpu_probes(a.url)
    if a.gpu:
        gpu_probes(a.url)
    print("%d FAIL lines" % fails[0])
    return 1 if fails[0] else 0


if __name__ == "__main__":
    raise SystemExit(main())
