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
import sys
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


def freeform_law(url):
    """P0.7 LAW (measured 2026-12-12): a FREE-FORM ask inherits a colour law by kind.

    Every colour law in the set lives on a ROW, and the door's audio_generate
    synthesizes a row from the ask, so a free-form ask had NO colour law: the 12 s
    ambient ask rendered centroid 65.5 Hz with mid+upper+high = 0.0000 - a sub-bass
    drone with no air and no drips - and passed, because the only floor in reach was
    the global 60.0 Hz not-silence guard. The gate is four things:

      1. the door ADVERTISES the per-kind law (audio_caps.freeform_laws_by_kind);
      2. the ACCEPTED corpus satisfies every law (a law that fails the owner's own
         accepted files is the run-#1 mistake: 62 of 96 candidates);
      3. the coverage rule holds: a kind with >= 2 accepted rows HAS a law, a kind
         with fewer has NONE (one row's number as a law for every future ask);
      4. the law has TEETH: a 60 Hz drone is refused for the ambient kind, always,
         and the real flagged material is refused when it is still on disk.
    """
    here = os.path.dirname(os.path.abspath(__file__))
    caps = json.loads(call(url, "audio_caps")["text"])
    laws = caps.get("freeform_laws_by_kind") or {}
    kinds = caps.get("kinds") or []
    # P0.7 (2026-12-13): THE PROMPT LAW TRAVELS WITH THE DOOR. A model that reads
    # audio_caps before generating must not have to rediscover that a REGISTER word is
    # a drone instruction. Measured on the 12 s ambient bed, one seed each, every
    # number taken from the FILE by kit (the door's `measured` carries no band keys):
    #   "a low room tone with air movement ..."  arm A   centroid  76.9 Hz  air 0.0020
    #   "moving air through a dungeon, water drips, a torch crackle"
    #                                          arm A        269.4 Hz       air 0.0211
    #                                          arm B       2344.7 Hz       air 0.8760
    # The ambient kind law is centroid 74.0 Hz / mid 0.0001, so the register ask PASSES
    # as a drone by 2.9 Hz: the kind law catches the worst case, the prompt law is what
    # buys the bed. Each probe reads one fact out of the caps, so a caps edit that drops
    # a measurement fails by name.
    plaw = str(((caps.get("laws") or {}).get("prompt_law")) or "")
    for tag, ok in (
            ("freeform law 1 register", "register" in plaw.lower()),
            ("freeform law 2 sources", "source" in plaw.lower()),
            ("freeform law 3 drone proof", "76.9" in plaw and "0.0020" in plaw),
            ("freeform law 4 bed proof", "269.4" in plaw and "0.0211" in plaw
             and "2344.7" in plaw and "0.8760" in plaw)):
        print("%-5s %-26s %s" % ("PASS" if ok else "FAIL", tag, plaw[:110]))
        if not ok:
            fails[0] += 1
    if not laws:
        fails[0] += 1
        print("FAIL %-26s the door advertises no freeform_laws_by_kind"
              % "freeform kind law")
        return
    # kind of each accepted row, from the two specs
    kind_of = {}
    for path in (os.path.join(here, "gm_sfx.json"), os.path.join(here, "gm_ab.json")):
        with open(path, encoding="utf-8") as fh:
            for r in json.load(fh).get("kinds") or []:
                kind_of.setdefault(r["id"], r["kind"])
    with open(os.path.join(here, "accepted_corpus.json"), encoding="utf-8") as fh:
        corpus = json.load(fh)["by_id"]
    by_kind = {}
    for rid, m in corpus.items():
        k = kind_of.get(rid)
        if k and isinstance(m.get("centroid_hz"), (int, float)):
            by_kind.setdefault(k, []).append((float(m["centroid_hz"]), rid))
    # 2 + 3: accepted material satisfies the law, and coverage follows the data.
    # A kind gets a law when the accepted floor x0.6 is TIGHTER than the global
    # centroid guard; where x0.6 is looser (shout: troll_idle sits at 84.7 Hz, so
    # 50.8 < the global 60) the global guard already binds and a law would be
    # decoration - the gate FAILs either way if the spec disagrees with the corpus.
    with open(SPEC, encoding="utf-8") as fh:
        global_floor = float((json.load(fh).get("defaults") or {})
                             .get("centroid_min_hz") or 0.0)
    bad, thin, tight = [], [], []
    for k in kinds:
        pts = by_kind.get(k) or []
        law = (laws.get(k) or {}).get("centroid_min_hz")
        if len(pts) < 2:
            if law is not None:
                thin.append("%s has only %d accepted row(s) and a %s Hz law"
                            % (k, len(pts), law))
            continue
        derived = round(0.6 * min(pts)[0], 1)
        if derived <= global_floor:
            if law is not None:
                thin.append("%s: accepted x0.6 is %s Hz, looser than the global %s, "
                            "so a law here is decoration" % (k, derived, global_floor))
            continue
        if law is None:
            thin.append("%s: %d accepted rows give a %s Hz floor (global %s) and the "
                        "kind has NO law" % (k, len(pts), derived, global_floor))
            continue
        if abs(law - derived) > 0.5:
            thin.append("%s: the law %s is not the accepted floor x0.6 (%s)"
                        % (k, law, derived))
            continue
        worst = min(pts)
        if worst[0] < law:
            bad.append("%s: accepted %s sits at %s Hz, under the %s Hz law"
                       % (k, worst[1], worst[0], law))
        tight.append("%s %s/%s margin %.1f Hz" % (k, law, worst[1], worst[0] - law))
    print("PASS %-26s %d kind laws; accepted tightest: %s"
          % ("freeform kind law", len(laws), "; ".join(tight)))
    for msg in bad:
        fails[0] += 1
        print("FAIL %-26s %s" % ("freeform kind law", msg))
    for msg in thin:
        fails[0] += 1
        print("FAIL %-26s coverage: %s" % ("freeform kind law", msg))
    # 4: the BAND floors, the same derivation rule (accepted minimum x 0.5), because
    # the centroid floor alone was not a law: the re-render moved the drone from 65.5
    # to 93.4 Hz and it PASSED with mid+upper+high = 0.0000.
    bmin_bad, bmin_tight = [], []
    for k in sorted(laws):
        for band, lim in sorted(((laws[k] or {}).get("band_frac_min") or {}).items()):
            key = "%s_frac" % band
            pts = sorted((float(m[key]), rid) for rid, m in corpus.items()
                         if kind_of.get(rid) == k and isinstance(m.get(key), (int, float)))
            if len(pts) < 2:
                bmin_bad.append("%s band %s: only %d accepted row(s) to derive from"
                                % (k, band, len(pts)))
                continue
            worst, wid = pts[0]
            derived = round(worst * 0.5, 6)
            if worst < lim:
                bmin_bad.append("%s: accepted %s sits at %s, under the %s floor"
                                % (k, wid, worst, lim))
            if abs(lim - derived) > max(0.00005, derived * 0.2):
                bmin_bad.append("%s band %s: the floor %s is not the accepted min x0.5 "
                                "(%s from %s)" % (k, band, lim, derived, wid))
            bmin_tight.append("%s.%s >= %s (accepted min %s at %s)"
                              % (k, band, lim, worst, wid))
    print("%-5s %-26s %s" % ("PASS" if not bmin_bad else "FAIL",
                             "freeform band floor", "; ".join(bmin_tight) or "none stated"))
    for msg in bmin_bad:
        fails[0] += 1
        print("FAIL %-26s %s" % ("freeform band floor", msg))
    # 5: teeth, on a drone that exists in code (a 60 Hz sine: no air at all), plus the
    # real flagged render, which is the finding the law was written for
    import numpy as np
    import kit
    sr = 48000
    tone = 0.3 * np.sin(2.0 * np.pi * 60.0 * np.arange(int(3.0 * sr)) / sr)
    tm = kit.measure(tone, sr)
    amblaw = (laws.get("ambient") or {}).get("centroid_min_hz")
    ambmid = ((laws.get("ambient") or {}).get("band_frac_min") or {}).get("mid")
    teeth = (amblaw is not None and ambmid is not None
             and tm["centroid_hz"] < amblaw and tm["mid_frac"] < ambmid)
    print("%-5s %-26s a 60 Hz drone: centroid %s Hz (floor %s), mid %s (floor %s)"
          % ("PASS" if teeth else "FAIL", "freeform law teeth", tm["centroid_hz"],
             amblaw, tm["mid_frac"], ambmid))
    if not teeth:
        fails[0] += 1
    # The fixture, PINNED in the kit (2026-12-15): the old path was the door's
    # OWN render tree at a fixed seed, and the 12/13 prompt-law re-render of
    # that seed wrote clean audio over the 65.5 Hz drone - a gate's fixture
    # must not live where door renders land. This is the era render s90215
    # (85.7 Hz, mid 0.0000). The flag law is the row's law: the render trips
    # when it breaks ANY merged floor (the original tripped both; this trips
    # mid, 100% under the 0.0001 floor).
    drone = os.path.join(here, "fixtures", "law_teeth_drone.wav")
    if os.path.exists(drone):
        rm = kit.load(drone)[0]
        rm = kit.measure(rm, 48000)
        ok_m = amblaw is not None and ambmid is not None \
            and (rm["centroid_hz"] < amblaw or rm["mid_frac"] < ambmid)
        print("%-5s %-26s centroid %s Hz (floor %s), mid %s (floor %s)"
              % ("PASS" if ok_m else "FAIL", "freeform law teeth (material)",
                 rm["centroid_hz"], amblaw, rm["mid_frac"], ambmid))
        if not ok_m:
            fails[0] += 1
    else:
        fails[0] += 1
        print("FAIL %-26s fixture missing: %s" % ("freeform law teeth (material)", drone))
    # the door MERGES the law into the synthesized row (0 GPU: the row builder only)
    sys.path.insert(0, os.path.join(os.path.dirname(here), "tools"))
    import audio_mcp
    spec, row = audio_mcp._row_from_args({"kind": "ambient", "prompt": "a stone room tone"})
    got = row.get("centroid_min_hz")
    gband = (row.get("band_frac_min") or {}).get("mid")
    neg = row.get("negative") or ""
    ok = (got == amblaw and gband == ambmid and "drone" in neg and "rumble" in neg)
    print("%-5s %-26s row carries centroid_min_hz=%s, mid floor %s, negative tail %d terms"
          % ("PASS" if ok else "FAIL", "freeform law merge", got, gband,
             len(neg.split(","))))
    if not ok:
        fails[0] += 1
    spec2, row2 = audio_mcp._row_from_args({"kind": "stairs", "prompt": "a stone step"})
    ok2 = "centroid_min_hz" not in row2 and "NO kind colour law" in row2.get("note", "")
    print("%-5s %-26s an uncovered kind says so in the row note (%s)"
          % ("PASS" if ok2 else "FAIL", "freeform law honesty",
             "no law invented" if ok2 else "silent"))
    if not ok2:
        fails[0] += 1
    # an ask may RAISE the floor, and the raise must survive
    spec3, row3 = audio_mcp._row_from_args({"kind": "ambient", "prompt": "a cave bed",
                                           "centroid_min_hz": 140.0})
    ok3 = row3.get("centroid_min_hz") == 140.0
    print("%-5s %-26s ask override 140.0 -> %s"
          % ("PASS" if ok3 else "FAIL", "freeform law override",
             row3.get("centroid_min_hz")))
    if not ok3:
        fails[0] += 1
    # THE TEETH OF THE LAW THE ABOVE PROBES ONLY ADVERTISE (P0.7, 2026-12-13): the
    # kind law rides a free-form ask ONLY IF the ask reaches the engine the caller
    # named. `audio_generate` advertises `arm?`, and `tool_generate` used to call
    # `_generate(a)` with its default arm "A", so every free-form `arm: "B"` ask
    # rendered on the small-sfx checkpoint and ANSWERED `arm: "A"` - a measurement with
    # no engine attached to it (the fix: `_generate(a, arm=a.get("arm"))`; the
    # measurement is temp/arm_b.py). Both probes live in `cpu_probes`, 0 GPU: an
    # unknown arm is refused BY NAME, and an arm that names no engine is refused too.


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
    freeform_law(url)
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
        # P0.7 (2026-12-13): THE ASK'S ARM IS AN ASK, WITH TEETH. `audio_generate`
        # advertises `arm?` and `tool_generate` used to call `_generate(a)` with its
        # default arm "A", so EVERY free-form `arm: "B"` ask rendered on the small-sfx
        # checkpoint and ANSWERED `arm: "A"` - a measurement with no engine attached
        # (the fix: `arm_b.py` renders the same bed on both arms and the table
        # attributes every number). 0-GPU gates: an unknown arm is refused BY NAME
        # (before the fix it was ignored and the render happened on A), and an arm that
        # names NO engine is refused too - the door must not fall back to a default and
        # then report it as the ask.
        ("arm B ask honours arm Z", call(url, "audio_generate", {
            "kind": "ambient", "arm": "no-such-arm", "seed": 999, "seconds": 1.0,
            "prompt": "a forest bed"})),
        ("arm naming a real engine", call(url, "audio_generate", {
            "kind": "ambient", "arm": "A ", "seed": 999, "seconds": 1.0,
            "prompt": "a forest bed"})),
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
        ["verdict", "n_gates", "n_failed", "shippable", "out.path", "arm", "ckpt",
         "measured.lufs", "measured.peak_dbfs", "measured.centroid_hz"])
    if g and g.get("verdict") != "PASS":
        for f in (g.get("failures") or [])[:6]:
            print("     gate: %s" % str(f)[:180])
    # P0.7: the answer must NAME THE ENGINE that made the file, so the number on it
    # is attributable to a checkpoint (measured 2026-12-13: before the fix a free-form
    # arm "B" ask answered arm "A" and carried no ckpt at all).
    named = bool(g) and str(g.get("arm")) == "A" and "small_sfx" in str(g.get("ckpt"))
    print("%-5s %-26s answer says arm=%s ckpt=%s"
          % ("PASS" if named else "FAIL", "the answer names its engine",
             (g or {}).get("arm"), (g or {}).get("ckpt")))
    if not named:
        fails[0] += 1
    # THE POSITIVE HALF OF THE ARM LAW, on the card: ask for arm B (the medium
    # checkpoint) and the answer must say B, name the medium ckpt, and put the file
    # in the B folder. Before the fix this probe's ask rendered on A and answered A.
    b = show("audio_generate arm B", call(url, "audio_generate", {
        "kind": "combat", "arm": "B", "seed": 4243, "seconds": 2.0,
        "prompt": "a sword hit on a wooden shield: a short wood thunk, one-shot"}),
        ["verdict", "arm", "ckpt", "out.path", "measured.lufs", "measured.centroid_hz"])
    if b:
        attr = (str(b.get("arm")) == "B" and "medium" in str(b.get("ckpt"))
                and str(((b.get("out") or {}).get("path")) or "").count(os.sep + "B" + os.sep) >= 1)
        print("%-5s %-26s arm=%s ckpt=%s in the B folder: %s"
              % ("PASS" if attr else "FAIL", "the arm B file is attributable",
                 b.get("arm"), b.get("ckpt"),
                 ((b.get("out") or {}).get("path"))))
        if not attr:
            fails[0] += 1
        for f in (b.get("failures") or [])[:4]:
            print("     gate: %s" % str(f)[:180])
    # THE LAW THE ARM LAW BUYS (measured 2026-12-13): the SAME bed ask on both arms,
    # every number taken FROM THE FILES by kit (the door's `measured` carries no band
    # keys). Arm B, the medium weights, is a BRIGHTER INSTRUMENT, not a better one: on
    # the 12 s stone corridor bed it measured air (mid+upper+high energy frac) 0.8760
    # against arm A's 0.0119, centroid 2344.7 Hz against 143.4. So: ask B for wind,
    # leaves, the hiss of moving air; ask A for body, room, stone. Gated as a number so
    # the next model reads a law and not a taste.
    bed = ("a stone corridor ambience: moving air through a dungeon, occasional water "
           "drips, a faint torch crackle, continuous bed, no music")
    import kit                                                # noqa: F401 (local, as in freeform_law)
    air = {}
    for arm, seed in (("A", 4251), ("B", 4252)):
        rr = call(url, "audio_generate", {"kind": "ambient", "arm": arm, "seed": seed,
                                         "seconds": 8.0, "prompt": bed})
        # `call()` ALREADY flattens the MCP envelope to {is_error, text}; unwrapping
        # `content` again is a probe bug that made every file "missing" (measured:
        # this probe FAILed with `arms with a file on disk: []` while the door's
        # stats.renders counted both beds).
        dd = json.loads(rr.get("text") or "{}")
        p = (dd.get("out") or {}).get("path")
        if p and os.path.exists(p) and str(dd.get("arm")) == arm:
            xx, ss = kit.load(p)
            mm = kit.measure(xx, ss)
            air[arm] = (mm["mid_frac"] + mm["upper_frac"] + mm["high_frac"],
                        mm["centroid_hz"])
    if air.get("A") and air.get("B"):
        ok = air["B"][0] > air["A"][0]
        print("%-5s %-26s air A %s (centroid %s Hz) vs B %s (centroid %s Hz)"
              % ("PASS" if ok else "FAIL", "B is the air arm, A the body arm",
                 "%.5f" % air["A"][0], "%.1f" % air["A"][1],
                 "%.5f" % air["B"][0], "%.1f" % air["B"][1]))
        if not ok:
            fails[0] += 1
    else:
        fails[0] += 1
        print("FAIL %-26s arms with a file on disk: %s (the answer must also say the "
              "arm it rendered)" % ("B is the air arm, A the body arm", sorted(air)))
    r = show("audio_render_row", call(url, "audio_render_row", {
        "row": "sword_hit_monster", "arm": "A", "seed": 21002}),
        ["id", "verdict", "n_gates", "n_failed", "out.path", "measured.lufs"])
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
