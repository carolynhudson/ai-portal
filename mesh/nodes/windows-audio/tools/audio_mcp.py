r"""audio_mcp.py - the AUDIO DOOR: the kit's lanes over MCP on :8097 (P0.6).

The image forge's door (`tools\forge_mcp.py`) is the shape this copies: plain
stdlib `http.server`, hand-rolled MCP over streamable HTTP (`POST /mcp` with
JSON-RPC 2.0, `GET /health`, `GET /files/<name>`), no authentication (ComfyUI has
none either - the FIREWALL gates the port to the portal IP 192.168.1.228, and the
portal is the only peer), one GPU engine at a time behind a lock, and an idle
supervisor that returns the VRAM.

Why the door exists: the deterministic DSP must run DOOR-SIDE, never inside a
ComfyUI graph. A filter inside a graph cannot be measured, replayed, or gated, and
the kit's whole value is that every step is measured. So the engine does one thing
- render raw audio from a prompt - and the door owns level, distance, room, mix,
loop, repair, and every gate.

What a caller gets, and the law that comes with it:

* `audio_generate` / `audio_render_row` (GPU, lease) - the file PLUS its gate list,
  each gate with its measurement and its requirement, and a verdict. A generated
  file that fails a gate is REPORTED as failing (`strict: true` refuses to call it
  shipable). A FAIL line is evidence about the gate first: A/B run #1 (2026-12-10)
  failed 62 of 96 candidates and 65 of those failures were laws the owner's own
  accepted files do not satisfy, so the numbers travel with the verdict.
* `audio_edit` / `audio_loop` / `audio_place` (CPU, no lease) - the op surface,
  measured per op (`ops_character.json`) and reported per op (`op_reports`: the
  dose that landed, the span filled, the refusal and its reason - `short_s` and
  `max_add_s` on a length edit), with `kit.compare` as the edit-safety gate: an
  edit that de-railed, de-loudened, cracked, loop-seamed, over-squeezed, blew the
  true peak, dulled the top band, added a tone, added a module, moved the
  centroid hard, made the voice mushy (cpp) or shortened the file is reported as
  a regression, not hidden.
* `audio_laws` / `audio_ops` / `audio_caps` - what the gates will ask, cut on the
  accepted corpus (the audio the owner kept), so the next model can jump in and
  make good audio without re-deriving this file's README.
* `audio_replay` - rebuild a row from the raw FLACs a past run left on disk and
  re-gate it at 0 GPU seconds. This is the iteration loop.
* `audio_validate_spec` - the spec's own laws, before a single render is queued.

Laws this door enforces (see `audio\README.md` and `..\AUDIO_FORGE.md`):

* Contract: 48 kHz, PCM_16, one-shots mono, loops stereo, ceiling -0.9 dBFS.
* Loudness ladder by kind (combat/shout -15, spell/die -16, step -17, loot -18,
  stairs -19, rustle -21, ambient -22), spread <= 1.0 dB inside a kind.
* Repair runs BEFORE the gain; the gain cap is 12 dB per round, 16 rounds; a take
  that needs more than the cap is a failed render and gets REFUSED by name.
* The reference runs before the placement; the prompt owns the source, the DSP
  owns the distance; room is a colour law; a detune is pitch_shift, not rate_change.
* The colour laws are cut on the accepted corpus (window = accepted x [1/4, 4],
  floors = accepted x 0.6 on the audibility rows, x 0.3 on the voice-body rows).
* VRAM law: one GPU engine at a time, and an idle door frees the engine
  (`POST /free`), so an idle service hands its RAM and VRAM back. A committed mesh
  lease (read-only from `C:\forge\etc\mesh_leases.json`, meshd is the single
  writer) means the GPU is promised: GPU work is refused until it clears.

Run (the launcher redirects stdout to C:\forge\logs\audio_mcp.log):
    C:\forge\venv\Scripts\python.exe C:\forge\kit\tools\audio_mcp.py
Self-test without a server (prints the tool table and runs one CPU tool):
    C:\forge\venv\Scripts\python.exe C:\forge\kit\tools\audio_mcp.py --selftest
"""

import argparse
import copy
import glob
import json
import os
import re
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

AUDIO_DIR = r"C:\forge\kit\audio"
sys.path.insert(0, AUDIO_DIR)
import kit                                              # noqa: E402
import gm_set                                           # noqa: E402
import gm_ab                                            # noqa: E402
import gm_replay                                        # noqa: E402
import numpy as np                                      # noqa: E402

API = "http://127.0.0.1:8188"
PORT = 8097
PROTOCOL = "2025-03-26"
SERVER = "audio-mcp"
VERSION = "0.1"
OUT = r"C:\forge\ComfyUI\output\gm_mcp"
SPEC_AB = os.path.join(AUDIO_DIR, "gm_ab.json")
SPEC_SET = os.path.join(AUDIO_DIR, "gm_sfx.json")
CORPUS_JSON = os.path.join(AUDIO_DIR, "accepted_corpus.json")
OPS_JSON = os.path.join(AUDIO_DIR, "ops_character.json")
LEASES_PATH = r"C:\forge\etc\mesh_leases.json"
MESH_HEALTHZ = "http://127.0.0.1:8092/healthz"   # meshd's OPEN health page (nvml)
CONF_PATH = r"C:\forge\kit\audio_mcp.json"
LOG_DIR = r"C:\forge\logs"
IDLE_S = 600.0
CHECK_S = 10.0
# the kit's own render floors: EmptyLatentAudio.seconds has min 1.0, and a one-shot
# is rendered LONG then cropped (the crop is the length law)
MIN_RENDER_S = 1.0
RENDER_MULT = 2.0

RENDER_LOCK = threading.Lock()
STATS = {"renders": 0, "renders_failed": 0, "edits": 0, "refusals": 0, "errors": 0,
         "t0": time.time(), "last_job": None, "last_free": None, "frees": 0}


def log(msg):
    print(time.strftime("%Y-%m-%d %H:%M:%S ") + str(msg), flush=True)


def _conf():
    out = {"idle_s": IDLE_S, "check_s": CHECK_S}
    try:
        with open(CONF_PATH, "r") as fh:
            for k, v in json.load(fh).items():
                out[k] = v
    except Exception:                                      # noqa: BLE001
        pass
    return out


def _api(method, path, payload=None, timeout=20.0):
    """One call to ComfyUI. /free returns an EMPTY body (measured), so JSON decode
    failures are not errors here."""
    req = urllib.request.Request(API + path, method=method)
    data = None
    if payload is not None:
        data = json.dumps(payload).encode()
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, data, timeout=timeout) as r:
            raw = r.read()
    except Exception as exc:                               # noqa: BLE001
        return {"error": "%s" % exc}
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except Exception:                                      # noqa: BLE001
        return {}


def engine_free():
    """Return the engine's RAM and VRAM (the idle law)."""
    r = _api("POST", "/free", {"unload_models": True, "free_memory": True})
    STATS["last_free"] = time.strftime("%Y-%m-%dT%H:%M:%S")
    STATS["frees"] += 1
    return r


def device_vram(timeout=3.0):
    """The device's real VRAM, asked from the node's own lease authority: meshd's
    OPEN /healthz page, which reads nvml.

    MEASURED LAW 2026-12-12 (this 2080 Ti, Windows 11): every PER-PROCESS CUDA
    view lies about free VRAM. While nvidia-smi and meshd (nvml) reported
    342 MiB free, ComfyUI's /system_stats reported 9063 MiB free and a FRESH
    `torch.cuda.mem_get_info()` reported 7868 MiB - WDDM shows a process its own
    pool, not the device. So a door that advertises the engine's number invites
    the portal to commit work the node's lease authority will deny (measured the
    same minute: mesh_lease 2048 MiB -> denied, "free 347 MiB"). The door's
    headroom is therefore meshd's number; the engine's pool number is reported
    beside it, labelled."""
    try:
        with urllib.request.urlopen(MESH_HEALTHZ, timeout=timeout) as r:
            d = json.loads(r.read())
    except Exception:                                      # noqa: BLE001
        return {"source": "meshd /healthz UNREACHABLE - no device truth"}
    v = d.get("verdict") or {}
    vm = d.get("vram_mib") or {}
    free = v.get("free_vram_mib")
    if free is None and vm.get("total") is not None and vm.get("used") is not None:
        free = vm["total"] - vm["used"]
    return {"vram_free_mib": free, "vram_used_mib": vm.get("used"),
            "vram_total_mib": vm.get("total"), "node_state": v.get("state"),
            "vram_free_min_mib": (v.get("policy") or {}).get("vram_free_min_mib"),
            "source": "meshd /healthz (nvml, the node's lease authority)"}


def engine_status():
    """Measured engine state: VRAM/RAM and the versions from /system_stats, queue
    depth. The engine reports BYTES (measured: vram_total 11810832384 = 11.26 GiB
    on this 2080 Ti), so the door converts to MiB once, here.

    VRAM naming law (measured 2026-12-12, see `device_vram`): `vram_free_mib` is
    the DEVICE's free - the headroom a caller may commit. The engine's own pool
    reading, which excludes other processes and overstates free by ~8 GiB here,
    is `vram_free_engine_pool_mib` and is never headroom."""
    st = _api("GET", "/system_stats", timeout=8.0)
    q = _api("GET", "/queue", timeout=8.0)
    dev = (st.get("devices") or [{}])[0] if (st or {}).get("devices") else {}
    sysd = (st or {}).get("system") or {}

    def gib(v):
        """Bytes -> MiB (a value under 1e6 is already counted, so it passes through)."""
        try:
            v = float(v)
        except Exception:                                  # noqa: BLE001
            return None
        return round(v / 1048576.0, 1) if v > 1e6 else round(v, 1)

    truth = device_vram()
    pool_free = gib(dev.get("vram_free"))
    return {"engine_up": bool(sysd.get("comfyui_version") or dev),
            "comfyui_version": sysd.get("comfyui_version"),
            "pytorch_version": sysd.get("pytorch_version"),
            "python_version": (sysd.get("python_version") or "").split(" ")[0],
            "vram_total_mib": truth.get("vram_total_mib") or gib(dev.get("vram_total")),
            "vram_free_mib": truth.get("vram_free_mib"),
            "vram_free_engine_pool_mib": pool_free,
            "vram_source": truth.get("source"),
            "node_state": truth.get("node_state"),
            "vram_free_min_mib": truth.get("vram_free_min_mib"),
            "ram_free_mib": gib(sysd.get("ram_free")),
            "queue_running": len((q or {}).get("queue_running") or []),
            "queue_pending": len((q or {}).get("queue_pending") or [])}


def lease_busy():
    """The mesh lease law, read-only: meshd is the single writer of
    `C:\\forge\\etc\\mesh_leases.json`. A committed lease with VRAM on it means the
    GPU is PROMISED to someone, so the audio door does not take it."""
    try:
        with open(LEASES_PATH, "r") as fh:
            data = json.load(fh)
    except Exception:                                      # noqa: BLE001
        return None
    rows = data.get("leases") if isinstance(data, dict) else data
    for row in (rows or []):
        if not isinstance(row, dict):
            continue
        if str(row.get("state", "")).lower() not in ("committed", "active", "held"):
            continue
        mi = row.get("miB") or row.get("mib") or row.get("vram_mib") or 0
        try:
            mi = float(mi)
        except Exception:                                  # noqa: BLE001
            mi = 0.0
        if mi > 0.0:
            return {"holder": row.get("holder") or row.get("node") or row.get("id"),
                    "mib": mi, "state": row.get("state")}
    return None


def supervisor_loop():
    """Idle -> free. The engine is only worth its VRAM while the door is used."""
    conf = _conf()
    idle_s, check_s = float(conf.get("idle_s", IDLE_S)), float(conf.get("check_s", CHECK_S))
    last_use = time.time()
    while True:
        time.sleep(check_s)
        st = engine_status()
        if st["queue_running"] or st["queue_pending"] or RENDER_LOCK.locked():
            last_use = time.time()
            continue
        busy = lease_busy()
        # The FREE decision uses the engine's own pool reading on purpose: it asks
        # "is the engine holding models", which is exactly what POST /free gives
        # back. Device headroom (device_vram) is what the door ADVERTISES, since
        # that is what a caller can commit.
        # BUG FIXED 2026-12-12: engine_status() already converts BYTES -> MiB, and
        # this line divided by 1048576 AGAIN, so the test `free_mib < 10` was
        # always true (9063 MiB read as 0.0086). Result: the door called
        # POST /free on EVERY idle tick, and on every tick a mesh lease was
        # committed - 201 frees in two days, and a yield loop fighting the lease
        # it was supposed to respect. A threshold that cannot be false is not a law.
        free_mib = st.get("vram_free_engine_pool_mib")
        free_mib = float(free_mib) if free_mib is not None else 0.0
        if busy and free_mib < 10.0:
            engine_free()                                   # the GPU is promised: yield NOW
            last_use = time.time()
        elif time.time() - last_use > idle_s and free_mib < 10.0:
            engine_free()
            last_use = time.time()


# ------------------------------------------------------------------ shared plumbing
def _load_spec(path):
    with open(path, "r") as fh:
        return json.load(fh)


def _resolve(path, must_exist=True, write=False):
    """The door's path sandbox. READ roots: the kit's output roots, the kit dir and
    `C:\\forge\\logs` - the A/B evidence that `audio_replay` rebuilds a row from is
    written there by `gm_ab.py`, and the replay lane is the kit's iteration loop.
    WRITE roots: the output roots and the kit dir only (a door that writes into the
    engine's log dir hides its own trail). A door that reads any path on the box is
    a file exfiltration tool, so a path outside these roots is refused by name."""
    roots = ((r"C:\forge\ComfyUI\output", AUDIO_DIR, OUT) if write
             else (r"C:\forge\ComfyUI\output", AUDIO_DIR, OUT, LOG_DIR))
    p = os.path.abspath(str(path))
    for r in roots:
        rp = os.path.abspath(r)
        if p == rp or p.startswith(rp + os.sep):
            if must_exist and not os.path.exists(p):
                raise ValueError("no such file under the kit's roots: %s" % p)
            return p
    raise ValueError("path is outside the kit's %s roots (%s): %s"
                     % ("write" if write else "read", ", ".join(roots), p))


def _measure(x, sr):
    """The numbers the gates speak in, for one signal: `kit.measure` verbatim, so
    a door answer IS the number in `accepted_corpus.json` / `ops_character.json`
    (one table, one code path), plus the channel count and the defect rows.
    `kit.analyze(...)["defects"]` is a LIST of dicts - the first version of this
    read it as a dict and raised AttributeError on a file with a defect, which is
    why the reading now lives in `kit.measure`."""
    m = kit.measure(x, sr, with_defects=True)
    m["channels"] = int(np.atleast_2d(x).shape[0])
    m["sr"] = int(sr)
    return m


def _gates_json(checks):
    return [{"name": n, "measured": v, "req": r, "pass": bool(ok)}
            for n, v, r, ok in checks]


def _out_path(name, ext="wav"):
    stamp = time.strftime("%Y%m-%d")
    d = os.path.join(OUT, stamp)
    os.makedirs(d, exist_ok=True)
    safe = "".join(c for c in str(name) if c.isalnum() or c in "-_")[:80]
    if not safe:
        safe = "audio"
    return os.path.join(d, "%s-%s.%s" % (safe, time.strftime("%H%M%S"), ext))


def _serve_path(name):
    """Resolve a `GET /files/<name>` name inside the door's OUT, and serve only
    what lives there. `_out_path` writes a MONTH SUBDIR (`2026-12/step_walk-114213.wav`)
    and `audio_getfile` answers with a bare basename, so both forms have to work:
    a name with a separator resolves directly, a bare name is found by search and
    the NEWEST match wins (the caller has usually just rendered it). The abspath
    check runs after unquoting, so `..%2f` is refused."""
    p = os.path.abspath(os.path.join(OUT, name))
    if not (p == os.path.abspath(OUT) or p.startswith(os.path.abspath(OUT) + os.sep)):
        raise ValueError("outside the door's output root: %s" % name)
    if os.path.isfile(p):
        return p
    hits = sorted(glob.glob(os.path.join(OUT, "**",
                                         os.path.basename(name)), recursive=True),
                  key=os.path.getmtime)
    if not hits:
        raise ValueError("no such file under %s: %s" % (OUT, name))
    return hits[-1]


def _engine_for(spec, arm):
    eng = gm_ab.arm_engine(spec, arm, spec["arms"][arm])
    return eng


def _row_from_args(a):
    """A free-form ask -> a ROW, so the free-form lane runs the SAME gates as the
    set. The kind selects the loudness rung, the room, the loop law."""
    spec = _load_spec(SPEC_AB)
    kind = str(a.get("kind") or "combat")
    if kind not in gm_set.GAME_KINDS:
        raise ValueError("kind %r is not one of the game's %d: %s"
                         % (kind, len(gm_set.GAME_KINDS), ", ".join(gm_set.GAME_KINDS)))
    loops = bool(a.get("loop"))
    secs = float(a.get("seconds") or (12.0 if loops else 1.5))
    if not 0.2 <= secs <= 120.0:
        raise ValueError("seconds %s outside 0.2..120" % secs)
    lad = spec["defaults"].get("lufs_by_kind") or {}
    laws = gm_set.freeform_laws(spec, kind)
    cmin = float(a["centroid_min_hz"]) if a.get("centroid_min_hz") is not None \
        else laws.get("centroid_min_hz")
    row = {"id": str(a.get("name") or ("gen_" + kind)),
           "kind": kind,
           "title": str(a.get("title") or a.get("prompt") or "")[:120],
           "prompt": str(a.get("prompt") or "").strip(),
           "negative": gm_set.merge_negative(
               str(a.get("negative") or spec.get("negative_default") or ""),
               laws.get("negative_extra")),
           "spine": spec.get("style_spine"),
           "seconds": secs,
           "lufs": float(a["lufs"]) if a.get("lufs") is not None
           else float(lad.get(kind, -16.0)),
           "room": str(a.get("room") or "room_small"),
           "distance_m": float(a.get("distance_m") or 0.0),
           "loop": loops,
           "loop_period_required": loops,
           "audible_min_db": float(a.get("audible_min_db") or 1.0),
           "layers": list(a.get("layers") or []),
           "note": "audio_generate (the door's free-form lane): a row synthesized "
                   "from the ask so the set's gates apply verbatim."}
    # P0.7: a free-form ask used to inherit NO colour law (every one of them lives on
    # a row), which is how a 12 s ambient at centroid 65.5 Hz with zero air - a
    # sub-bass drone - passed as material. The kind's floors come from the ACCEPTED
    # corpus; an ask may raise them, never drop below them silently.
    applied = []
    if cmin is not None:
        row["centroid_min_hz"] = cmin
        applied.append("centroid floor %s Hz" % cmin)
    bmin = dict(laws.get("band_frac_min") or {})
    for band, lim in (a.get("band_frac_min") or {}).items():
        bmin[str(band)] = float(lim)
    if bmin:
        row["band_frac_min"] = bmin
        applied.append("band floors " + ", ".join("%s >= %s" % (b, bmin[b])
                                                  for b in sorted(bmin)))
    if applied:
        row["note"] += (" kind colour law from the accepted corpus: " + "; ".join(applied)
                        + "; the negative tail comes from the kind's law too")
    else:
        row["note"] += (" NO kind colour law for kind %r (fewer than 2 accepted rows "
                        "of that kind): the universal gates only" % kind)
    if a.get("loop_period_s"):
        row["loop_period_s"] = float(a["loop_period_s"])
    if a.get("events"):
        row["events"] = list(a["events"])
    if not row["prompt"] and not row["layers"]:
        raise ValueError("audio_generate needs a prompt, or layers")
    for lay in row["layers"]:
        if not str(lay.get("prompt", "")).strip():
            raise ValueError("a take needs a prompt: %s" % json.dumps(lay)[:80])
    return spec, row


def _candidate(spec, row, arm, seed, timeout, out_root):
    """The A/B's candidate pipeline, verbatim (render -> prep -> reference -> place
    -> mix -> style -> gate -> save). No re-implementation: one pipeline, one law."""
    ns = argparse.Namespace(min_render=MIN_RENDER_S, render_mult=RENDER_MULT,
                            timeout=float(timeout), out=out_root)
    return gm_ab.run_candidate(_engine_for(spec, arm), spec, row, int(seed), arm,
                               out_root, ns)


# ------------------------------------------------------------------ tools
def tool_health(a):
    st = engine_status()
    return {"ok": st["engine_up"], "server": SERVER, "version": VERSION,
            "port": PORT, "protocol": PROTOCOL, "engine": API, **st,
            "lease_busy": lease_busy(),
            "render_lock_held": RENDER_LOCK.locked(),
            "ops": len(kit.OPS), "rooms": sorted(kit.ROOMS), "styles": sorted(kit.STYLES),
            "kinds": list(gm_set.GAME_KINDS),
            "contract": _load_spec(SPEC_AB)["contract"],
            "lufs_by_kind": _load_spec(SPEC_AB)["defaults"]["lufs_by_kind"],
            "ceiling_dbfs": _load_spec(SPEC_AB)["defaults"]["ceiling_dbfs"],
            "corpus_rows": (json.load(open(CORPUS_JSON, encoding="utf-8"))
                            .get("n") if os.path.exists(CORPUS_JSON) else None),
            "ops_characterized": (len(json.load(open(OPS_JSON, encoding="utf-8")))
                                  if os.path.exists(OPS_JSON) else None),
            "specs": {"ab": SPEC_AB, "set": SPEC_SET},
            "out": OUT, "log_dir": LOG_DIR, "stats": STATS}


def tool_caps(a):
    """The machine-readable page the next model reads before it generates."""
    spec = _load_spec(SPEC_AB)
    d = spec["defaults"]
    return {"contract": spec["contract"], "ceiling_dbfs": d["ceiling_dbfs"],
            "lufs_by_kind": d["lufs_by_kind"], "lufs_spread_kind_db": d["lufs_spread_kind_db"],
            "lufs_tolerance_db": d.get("lufs_tolerance_db"),
            "rooms": sorted(kit.ROOMS), "styles": sorted(kit.STYLES),
            "ops": sorted(kit.OPS), "kinds": list(gm_set.GAME_KINDS),
            # P0.7: the colour law a FREE-FORM ask inherits, per kind (the accepted
            # corpus x 0.6; {} where fewer than 2 accepted rows of that kind exist).
            # The next model reads this BEFORE generating, so it knows a 12 s ambient
            # ask is refused as a drone at centroid < 74 Hz.
            "freeform_laws_by_kind": dict((k, gm_set.freeform_laws(spec, k))
                                          for k in gm_set.GAME_KINDS),
            "freeform_law_note": d.get("freeform_centroid_law_note"),
            "engines": dict((k, {kk: v.get(kk) for kk in
                                 ("ckpt", "steps", "cfg", "sampler", "scheduler",
                                  "max_render_s", "label")})
                             for k, v in spec["arms"].items()),
            "laws": {
                "colour_law": "centroid window = accepted x [1/4, 4]; band floor = "
                              "accepted x 0.6 (audibility rows) / x 0.3 (voice-body "
                              "rows); the ranking cost pays for colour distance",
                "gain_law": "repair before gain; cap %s dB x %s rounds; a take over "
                            "the cap is REFUSED by name" % (d["max_gain_step_db"],
                                                            d["match_max_rounds"]),
                "reference_law": "takes sit on ONE reference (%s LUFS, plain gain, %s "
                                 "dB cap) BEFORE the placement; take_ref_lufs false "
                                 "opts a < 3072-sample take out"
                                 % (d["layer_ref_lufs"], d["layer_ref_max_gain_db"]),
                "distance_law": "the prompt owns the source, the DSP owns the "
                                "distance (distance_m + kit.air_absorb, ISO 9613-1)",
                # P0.7 (measured 2026-12-13, temp/prompt_law2.py + temp/arm_b.py): the
                # free-form lesson the next model needs most, so the door SHIPS it.
                "prompt_law": "name the SOURCES, not the REGISTER. 'a low room tone "
                              "with air movement' rendered a 76.9 Hz drone with 0.0020 "
                              "of the energy above the low band (the ambient kind law "
                              "is 74.0 Hz / 0.0001, so it passed by 2.9 Hz); naming the "
                              "sources ('moving air through a dungeon, water drips, a "
                              "torch crackle') rendered 269.4 Hz with 0.0211, and the "
                              "same ask on arm B (medium) 2344.7 Hz with 0.8760. A "
                              "register noun ('low room tone', 'deep drone') is a "
                              "drone instruction; a source list is free. Air (the "
                              "energy above the low band) is the lever the register "
                              "word steals: arm A 0.0119 body, arm B 0.8760 wind",
                "room_law": "a transient can afford a long room, a sustained bed "
                            "cannot; room is a colour law (cpp +0.245, +3.77 LUFS at "
                            "wet 0.30 room_small)",
                "pitch_law": "a detune is pitch_shift (wsola); rate_change is a "
                             "LENGTH lever (measured: -2 st stretched a bed 31%)",
                "loop_law": "crop to a REAL period (corr >= 0.4), prefer the longest "
                            "lag, score every (crop, fade) pair on level step / join "
                            "slope / spectral wrap; aperiodic beds set "
                            "loop_period_required false and pass the seam gates",
                "gate_law": "a FAIL line is evidence about the GATE first: A/B run #1 "
                            "failed 62 of 96 and 65 failures were laws the accepted "
                            "files do not satisfy",
                "vram_law": "one engine at a time (RENDER_LOCK); idle %s s -> "
                            "POST /free; a committed mesh lease is yielded to. "
                            "Headroom is the DEVICE's free VRAM from meshd's nvml "
                            "(key vram_free_mib); the engine's pool reading "
                            "(vram_free_engine_pool_mib) overstates free by ~8 GiB "
                            "on Windows and is never a commit budget"
                            % _conf().get("idle_s", IDLE_S)},
            "files": {"readme": os.path.join(AUDIO_DIR, "README.md"),
                      "plan": r"C:\forge\kit\AUDIO_FORGE.md",
                      "accepted_corpus": CORPUS_JSON, "ops_character": OPS_JSON}}


def tool_laws(a):
    """What the gates will ASK, cut on the accepted corpus: contract + ladder + the
    accepted sibling's measurements + the row's declared laws."""
    spec = _load_spec(SPEC_AB)
    corp = json.load(open(CORPUS_JSON, encoding="utf-8")) if os.path.exists(CORPUS_JSON) else {}
    by = corp.get("by_id") or {}
    rows = {r["id"]: r for r in spec["kinds"]}
    rid = a.get("id")
    kind = a.get("kind")
    hits = []
    for k, row in rows.items():
        if rid and k != rid:
            continue
        if kind and row.get("kind") != kind:
            continue
        acc = by.get(k) or {}
        hits.append({"id": k, "kind": row.get("kind"), "loop": bool(row.get("loop")),
                     "room": row.get("room"), "seconds": row.get("seconds"),
                     "ladder_lufs": (spec["defaults"]["lufs_by_kind"] or {}).get(row["kind"]),
                     "accepted": acc,
                     "law_centroid_hz": [row.get("centroid_min_hz",
                                                 spec["defaults"]["centroid_min_hz"]),
                                         row.get("centroid_max_hz",
                                                 spec["defaults"]["centroid_max_hz"])],
                     "law_band_min": row.get("band_frac_min") or {},
                     "law_band_max": row.get("band_frac_max") or {},
                     "law_flatness": [row.get("flatness_min"), row.get("flatness_max")],
                     "law_cpp": [row.get("cpp_min"), row.get("cpp_max")],
                     "law_audible_min_db": row.get("audible_min_db"),
                     "law_tightens_accepted": bool(row.get("law_tightens_accepted")),
                     "takes": [l.get("name") for l in (row.get("layers") or [])]
                              + [e.get("name") for e in (row.get("events") or [])],
                     "note": row.get("note")})
    if not hits:
        raise ValueError("no row matches id=%r kind=%r (ids: %s)"
                         % (rid, kind, ", ".join(sorted(rows))))
    probs, _ = gm_set.accepted_law_problems(spec)
    return {"contract": spec["contract"], "ceiling_dbfs": spec["defaults"]["ceiling_dbfs"],
            "lufs_by_kind": spec["defaults"]["lufs_by_kind"],
            "rows": hits, "law_gate_problems": probs,
            "accepted_corpus_measures": corp.get("measures"),
            "accepted_corpus_n": corp.get("n")}


def tool_ops(a):
    """The op table with its MEASURED deltas (`ops_character.json`), one row per op
    per signal class: the dose the rows reach for, and what it costs."""
    if not os.path.exists(OPS_JSON):
        raise ValueError("ops_character.json is missing: run audio\\characterize.py ops")
    data = json.load(open(OPS_JSON, encoding="utf-8"))
    name = a.get("name")
    if name:
        if name not in data:
            raise ValueError("no op %r (ops: %s)" % (name, ", ".join(sorted(data))))
        return {"op": name, "measured": data[name], "schema": kit.OPS[name][1]}
    out = {}
    for k, cell in sorted(data.items()):
        out[k] = {"schema": kit.OPS[k][1] if k in kit.OPS else "",
                  "delta": dict((s, (cell[s].get("delta") if s in cell else None))
                                for s in ("transient", "bed", "tone", "voice")),
                  "params": dict((s, cell[s].get("params")) for s in cell if "params" in cell[s])}
    return {"ops": out, "n": len(out),
            "signals": ["transient", "bed", "tone", "voice"],
            "report_ops": sorted(kit.REPORT_OPS),
            "read": "delta values are wet - dry in the unit of the measure (dB, Hz, "
                    "frac, s); the bed column is the one a sustained game asset reads; "
                    "report_ops are the ops whose report travels in audio_edit's "
                    "op_reports (dose, spans, refusal reason)"}


def tool_analyze(a):
    path = _resolve(a["path"])
    x, sr = kit.load(path)
    m = _measure(x, sr)
    m["path"] = path
    m["band_detail"] = kit.band_profile(kit.to_mono(x), sr)["bands"]
    m["analysis"] = kit.analyze(kit.to_mono(x), sr, label=os.path.basename(path),
                                ceiling_dbfs=-0.9,
                                target_lufs=(a.get("target_lufs")
                                             if a.get("target_lufs") is not None else None),
                                is_loop=bool(a.get("loop")))
    return m


def tool_compare(a):
    """The edit-safety gate: `kit.compare` is the law an edited file has to clear."""
    x, sx = kit.load(_resolve(a["a"]))
    y, sy = kit.load(_resolve(a["b"]))
    rep = kit.compare(x, y, sx, ceiling_dbfs=float(a.get("ceiling_dbfs", -0.9)),
                      target_lufs=(float(a["target_lufs"])
                                   if a.get("target_lufs") is not None else None))
    rep["a"], rep["b"] = a["a"], a["b"]
    rep["before"] = _measure(x, sx)
    rep["after"] = _measure(y, sy)
    return rep


def _resolve_op_params(nm, params):
    """A param that names a FILE is a door path, not a string for the process to
    open anywhere: `inpaint` mode `take` reads a sibling take, and a door that
    passes that param straight to the kit is a file-read tool. Every path param
    goes through `_resolve` (the same sandbox as `path`), and the kit gets the
    absolute path it is allowed to read."""
    if nm == "inpaint" and params.get("src"):
        p = dict(params)
        p["src"] = _resolve(params["src"])
        return p
    return params


def tool_edit(a):
    """The op surface, door-side, measured. `ops` is a list of {op, params}; the
    result carries the per-op delta, the per-op REPORT (the ops that measure
    their own work: `extend_tail`'s refusal and `short_s`, `inpaint`'s spans,
    `declick`'s score, `mix_level`'s rounds) and the `kit.compare` verdict."""
    path = _resolve(a["path"])
    x, sr = kit.load(path)
    ops = a.get("ops") or []
    if not ops:
        raise ValueError("audio_edit needs ops: [{op, params}, ...]")
    steps, reports, before = [], [], _measure(x, sr)
    for i, step in enumerate(ops):
        nm = step.get("op") if isinstance(step, dict) else step
        params = (step.get("params") or {}) if isinstance(step, dict) else {}
        if nm not in kit.OPS:
            raise ValueError("op %r is not a kit op (%d ops: %s)"
                             % (nm, len(kit.OPS), ", ".join(sorted(kit.OPS))))
        params = _resolve_op_params(nm, params)
        rep = {}
        x = kit.apply_op(nm, x, sr, params, report_out=rep)
        steps.append({"i": i, "op": nm, "params": params, "after": _measure(x, sr)})
        if rep:
            reports.append({"i": i, "op": nm, "params": params, "report": rep})
    out = a.get("out")
    out = _resolve(out, must_exist=False, write=True) if out else _out_path(
        os.path.basename(path).rsplit(".", 1)[0] + "-edit")
    kit.save(out, x, sr=sr, rate=sr)
    final, fsr = kit.load(out)
    # the edit-safety gate compares the FILE the caller handed in against the FILE
    # this call wrote, so the original is re-read from disk (the same bytes, not a
    # in-memory copy of a chain that has already been mutated)
    orig, osr = kit.load(path)
    rep = kit.compare(orig, final, fsr, ceiling_dbfs=float(a.get("ceiling_dbfs", -0.9)),
                      target_lufs=(float(a["target_lufs"])
                                   if a.get("target_lufs") is not None else None))
    STATS["edits"] += 1
    return {"out": out, "ops": steps, "op_reports": reports, "before": before,
            "after": _measure(final, fsr), "compare": rep,
            "contract": {"sr": fsr, "channels": int(np.atleast_2d(final).shape[0]),
                         "dur_s": round(kit.dur(final, fsr), 4)}}


def tool_place(a):
    """The placement law on a finished file: distance is ISO 9613-1 air, room is a
    colour law. `distance_m` alone (no room) is how a source reads FAR."""
    path = _resolve(a["path"])
    x, sr = kit.load(path)
    dist = float(a.get("distance_m") or 0.0)
    room = a.get("room")
    wet = float(a.get("wet") if a.get("wet") is not None else 0.3)
    if dist > 0.0:
        x = kit.air_absorb(x, sr, distance_m=dist)
    if room:
        if room not in kit.ROOMS:
            raise ValueError("room %r is not one of %s" % (room, ", ".join(sorted(kit.ROOMS))))
        x = kit.apply_room(x, sr, name=room, wet=wet,
                           distance_m=dist, air=bool(a.get("air", True)),
                           seed=int(a.get("seed") or 0))
    out = a.get("out")
    out = _resolve(out, must_exist=False, write=True) if out else _out_path(
        os.path.basename(path).rsplit(".", 1)[0] + "-placed")
    kit.save(out, x, sr=sr, rate=sr)
    final, fsr = kit.load(out)
    STATS["edits"] += 1
    return {"out": out, "distance_m": dist, "room": room, "wet": wet,
            "before": _measure(np.atleast_2d(np.asarray(kit.load(path)[0], "float32")), sr),
            "after": _measure(final, fsr)}


def tool_loop(a):
    """The loop lane on a finished file: crop to a REAL period and close it, then
    the seam gates (level step, join slope, spectral wrap, sag)."""
    path = _resolve(a["path"])
    x, sr = kit.load(path)
    spec = _load_spec(SPEC_AB)
    d = spec["defaults"]
    kw = {"ladder": tuple(d["ladder_s"]), "min_s": float(d["loop_min_s_frac"]) * kit.dur(x, sr),
          "crops": int(d["loop_crops"]), "crop_sep": float(d["loop_crop_sep_s"]),
          "tie": float(d["loop_tie"]), "step_max": float(d["loop_level_step_db_max"]),
          "slope_max": float(d["loop_join_slope_max"]),
          "wrap_max_db": float(d["loop_wrap_db_max"]),
          "corr_min": (float(a["corr_min"]) if a.get("corr_min") is not None
                       else float(d["loop_period_corr_min"])),
          "prefer": a.get("prefer", "long")}
    if a.get("period_s"):
        kw["max_s"] = float(a["period_s"])
    if a.get("max_s"):
        kw["max_s"] = float(a["max_s"])
    y, rep = kit.loop_close_best(x, sr, **kw)
    out = a.get("out")
    out = _resolve(out, must_exist=False, write=True) if out else _out_path(
        os.path.basename(path).rsplit(".", 1)[0] + "-loop")
    kit.save(out, y, sr=sr, rate=sr)
    final, fsr = kit.load(out)
    # the seam numbers the loop gates judge: `sag_db` is the loudness sag across the
    # loop, the wrap step is analyze(is_loop=True)["loop_wrap"]["max_step_db"] (the
    # spectral step at the seam). The first version asked analyze for a "step_db"
    # key, which does not exist, so the door reported the wrap as null on every call.
    al = kit.analyze(kit.to_mono(final), fsr, is_loop=True)
    rep["sag_db"] = al.get("sag_db")
    rep["wrap_step_db"] = (al.get("loop_wrap") or {}).get("max_step_db")
    rep["wrap_limit_db"] = float(d["loop_wrap_db_max"])
    rep["sag_limit_db"] = float(d["loop_sag_db_max"])
    STATS["edits"] += 1
    return {"out": out, "loop": rep, "before": _measure(x, sr),
            "after": _measure(final, fsr),
            "law": "crop to a real period (corr >= 0.4), prefer the LONGEST lag, "
                   "score every (crop, fade) pair; aperiodic beds move the law to "
                   "the seam gates (wrap <= %s dB, sag >= %s dB)"
                   % (d["loop_wrap_db_max"], d["loop_sag_db_max"])}


def _generate(a, row=None, spec=None, arm="A"):
    """The GPU lane. One engine at a time, the file's gate list always returned."""
    if row is None:
        spec, row = _row_from_args(a)
    spec = copy.deepcopy(spec)
    spec["kinds"] = [row]
    problems, _per, _miss = gm_set.validate(spec)
    if problems:
        raise ValueError("spec problem, nothing rendered: %s" % "; ".join(problems[:8]))
    arm = str(arm or "A")
    if arm not in spec["arms"]:
        raise ValueError("arm %r is not one of %s" % (arm, ", ".join(sorted(spec["arms"]))))
    seed = int(a.get("seed") or 12345)
    # the write sandbox applies to a render's out_root too: a door that renders
    # wherever the caller names is a door that writes outside the forge
    out_root = (_resolve(a["out_root"], must_exist=False, write=True)
                if a.get("out_root") else OUT)
    for k in ("steps", "cfg", "sampler", "scheduler", "ckpt"):
        if a.get(k) is not None:
            spec["arms"][arm][k] = a[k]
    busy = lease_busy()
    if busy and not a.get("force"):
        STATS["refusals"] += 1
        return {"verdict": "REFUSED", "reason": "the GPU is under a committed mesh "
                "lease (%s, %s MiB): the audio door yields the card"
                % (busy.get("holder"), busy.get("mib")),
                "lease": busy, "law": "one engine at a time, and an idle service "
                "returns its VRAM"}
    if not RENDER_LOCK.acquire(blocking=False):
        if a.get("wait") is False:
            STATS["refusals"] += 1
            return {"verdict": "BUSY", "reason": "the audio door is rendering; one "
                    "engine at a time (the VRAM contract)"}
        RENDER_LOCK.acquire()
    try:
        STATS["renders"] += 1
        t0 = time.time()
        rec = _candidate(spec, row, arm, seed, a.get("timeout") or 300.0, out_root)
        STATS["last_job"] = {"id": rec.get("id"), "arm": arm, "seed": seed,
                             "verdict": rec.get("verdict"), "wall_s": round(time.time() - t0, 2)}
        if rec.get("verdict") != "PASS":
            STATS["renders_failed"] += 1
    finally:
        RENDER_LOCK.release()
    strict = bool(a.get("strict"))
    out = (rec.get("out") or {}).get("path")
    keep = ("id", "arm", "kind", "verdict", "failures", "score", "measured", "gates",
            "raw", "render", "layer_renders", "event_renders", "style", "asked_s",
            "render_s", "cropped", "loops", "layered")
    res = dict((k, rec[k]) for k in keep if k in rec)
    res["out"] = rec.get("out")
    # THE ANSWER NAMES ITS ENGINE (P0.7, measured 2026-12-13): a measurement that
    # cannot be attributed to a checkpoint is not a measurement. `ckpt` is the one
    # this render actually used, after any `ckpt`/`steps`/`cfg` override in the ask.
    res["arm"] = arm
    res["ckpt"] = str(spec["arms"][arm].get("ckpt") or "")
    if isinstance(res.get("measured"), dict):
        m = res["measured"]
        res["measured"] = dict((k, m[k]) for k in
                               ("len_s", "lufs", "peak_dbfs", "true_peak_dbfs",
                                "centroid_hz", "cpp", "hfn", "side_mid", "start_ms",
                                "onsets_n", "step_db", "level_step_db", "wrap_step",
                                "analysis_summary") if k in m)
    if isinstance(res.get("style"), dict):
        s = res["style"]
        res["style"] = dict((k, s[k]) for k in ("layers", "level", "loop", "loudness",
                                                "events", "true_peak_guard") if k in s)
    res["strict"] = strict
    res["shippable"] = (rec.get("verdict") == "PASS") if strict else (out is not None)
    res["n_gates"] = len(rec.get("gates") or [])
    res["n_failed"] = len(rec.get("failures") or [])
    res["law"] = "the verdict travels with the file: a FAIL is a fact about the " \
                 "gate and the material, and the gate list carries each measurement"
    if not a.get("keep_engine"):
        engine_free()
    return res


def tool_generate(a):
    """Free-form: one ask, one gated file. `layers` runs the multi-take recipe lane."""
    # P0.7 (2026-12-13): THE ASK'S ARM IS AN ASK. The schema advertises `arm?` on
    # audio_generate, and this line used to call `_generate(a)` with its default
    # arm="A", so every free-form `arm: "B"` rendered on the small-sfx checkpoint
    # while the answer still read `arm: "A"` - a measurement you cannot attribute.
    # `_generate` validates the name and raises for an unknown arm, so a bad ask is
    # now refused by name instead of quietly rendered.
    return _generate(a, arm=a.get("arm"))


def tool_render_row(a):
    """A row of an EXISTING spec (gm_ab.json / gm_sfx.json) through the A/B lane."""
    spec_path = _resolve(a.get("spec") or SPEC_AB)
    spec = _load_spec(spec_path)
    rid = a.get("row") or a.get("id")
    rows = {r["id"]: r for r in spec["kinds"]}
    if rid not in rows:
        raise ValueError("no row %r in %s (%d rows: %s)"
                         % (rid, spec_path, len(rows), ", ".join(sorted(rows))[:400]))
    return _generate(a, row=rows[rid], spec=spec, arm=a.get("arm") or "A")


def tool_replay(a):
    """The zero-GPU iteration loop: rebuild a row from a past run's RAW FLACs and
    re-gate it. This is how a law gets fixed without spending another render."""
    ev_path = _resolve(a["evidence"])
    spec = _load_spec(_resolve(a.get("spec") or SPEC_AB))
    evidence = json.load(open(ev_path, encoding="utf-8"))
    patch = json.load(open(_resolve(a["patch"]), encoding="utf-8")) if a.get("patch") else None
    rows = {r["id"]: r for r in spec["kinds"]}
    if patch:
        for rid, kv in (patch.get("rows") or {}).items():
            if rid in rows:
                for k, v in kv.items():
                    rows[rid][k] = v
    rid = a.get("row")
    arms = [a.get("arm") or "A"]
    seeds = [int(a.get("seed") or 0)]
    if not rid:
        raise ValueError("audio_replay needs a row id (rows: %s)"
                         % ", ".join(sorted(rows))[:400])
    ns = argparse.Namespace(out=(a.get("out") or r"C:\forge\ComfyUI\output\gm_ab"),
                            raw=True, json=None, wav=None, verbose=True)
    row = rows[rid]
    rec, checks = gm_replay.replay(spec, row, arms[0], seeds[0], ns,
                                   os.path.join(OUT, "replay"), patched=bool(patch))
    out_path = (rec.get("out") or {}).get("path")
    return {"row": rid, "arm": arms[0], "seed": seeds[0], "verdict": rec.get("verdict"),
            "out": rec.get("out"), "raw": rec.get("raw"), "measured": rec.get("measured"),
            "gates": checks, "n_failed": len([c for c in checks if not c.get("pass")]),
            "patched": bool(patch),
            "law": "laws and op doses get settled on the raws of a past run, at 0 "
                   "GPU seconds (gm_replay.py is the kit's iteration loop)"}


def tool_validate_spec(a):
    """The spec's own laws, before a single render is queued - including the
    accepted-corpus law (a colour law the owner's kept audio does not satisfy)."""
    spec_path = _resolve(a.get("spec") or SPEC_AB)
    spec = _load_spec(spec_path)
    problems, per_kind, missing = gm_set.validate(spec)
    probs, checked = gm_set.accepted_law_problems(spec)
    return {"spec": spec_path, "rows": len(spec["kinds"]), "per_kind": per_kind,
            "kinds_missing": missing, "problems": problems,
            "accepted_law_checked_rows": checked, "accepted_law_problems": probs,
            "verdict": "PASS" if not problems and not probs else "FAIL"}


def tool_getfile(a):
    """The bytes of a produced file, for a caller that cannot read the disk."""
    path = _resolve(a["path"])
    with open(path, "rb") as fh:
        data = fh.read()
    rp = os.path.abspath(path)
    rel = (os.path.relpath(rp, OUT).replace("\\", "/")
           if rp.startswith(os.path.abspath(OUT) + os.sep) else os.path.basename(rp))
    return {"path": path, "bytes": len(data), "content_base64": None,
            "download": "/files/%s" % rel,
            "note": "the WAV is served at GET /files/<name> (a name under the door's "
                    "own out root resolves, a bare basename gets the newest match); "
                    "base64 stays out of the tool result so a 5 MB file never enters "
                    "a model's context"}


# ------------------------------------------------------------------ P2.5 music lane
# The pattern-music engine lives in C:\forge\music: strudel (the JS port of
# TidalCycles) under Node, proven in the spike (bench #90, memory #443 carry the
# wiring laws). Division of labour, same as the GPU lane: the renderer produces
# RAW audio and owns NO loudness number; this door repairs, lands the loudness,
# guards the ceiling, closes the loop, and gates - because DSP that runs door-side
# is DSP that can be measured. Pure CPU lane: no lease, no engine, no VRAM.
MUSIC_DIR = r"C:\forge\kit\music"      # git-tracked source; node_modules is a
                                        # junction to C:\forge\music (npm install
                                        # output stays out of history)
NODE_EXE = r"C:\Program Files\nodejs\node.exe"
RENDER_JS = os.path.join(MUSIC_DIR, "music_render.mjs")
INSTRUMENTS = os.path.join(MUSIC_DIR, "instruments.json")
MUSIC_TMP = r"C:\forge\music\tmp"      # scratch stays outside the repo
MUSIC_LUFS = -16.0          # the music lane's rung; the door owns the number
MUSIC_TOL_DB = 1.0
MUSIC_TIMEOUT = 180.0
MUSIC_CLICK_SLEW_MIN = 1.9  # the lane's click line, see _music_hard
MUSIC_LOCK = threading.Lock()


def _music_resolve(path, write=False):
    """The music lane's sandbox. READ roots: the forge's voice renders (a designed
    voice becomes a pattern instrument - the material of this lane), the music
    project, the door's outputs, the kit dir. WRITE roots: music project and door
    outputs. Same law as `_resolve`: a door that reads any path is a file
    exfiltration tool."""
    roots = ((MUSIC_DIR, OUT, AUDIO_DIR, r"C:\forge\ComfyUI\output") if write
             else (r"C:\forge\voice\out", MUSIC_DIR, OUT, AUDIO_DIR,
                   r"C:\forge\ComfyUI\output"))
    p = os.path.abspath(str(path))
    for r in roots:
        rp = os.path.abspath(r)
        if p == rp or p.startswith(rp + os.sep):
            if not write and not os.path.exists(p):
                raise ValueError("no such file under the music lane roots: %s" % p)
            return p
    raise ValueError("path is outside the music lane %s roots (%s): %s"
                     % ("write" if write else "read", ", ".join(roots), p))


def _load_instruments():
    try:
        with open(INSTRUMENTS, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except Exception:                                          # noqa: BLE001
        return {}


def _save_instruments(d):
    os.makedirs(MUSIC_DIR, exist_ok=True)
    tmp = INSTRUMENTS + ".tmp"
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(d, fh, indent=1, sort_keys=True)
    os.replace(tmp, INSTRUMENTS)


def tool_music_samples(a):
    inst = _load_instruments()
    return {"instruments": inst, "builtin_voices": ["kick", "snare", "hat"],
            "strudel_synths": ["saw", "sine"],
            "law": "manual mode plays kick/snare/hat (synthesized) + registered forge "
                   "wavs; strudel mode plays registered synths; sample-pack names "
                   "(bd, sn, hh, ...) are CDN sample files and are REFUSED offline; "
                   "a suffix on an instrument is semitones (smith:3 = +3 st)"}


def tool_music_sample_register(a):
    """A forge render (voice line, SFX, anything on disk) becomes a NAMED pattern
    instrument. Registration measures the file, so the registry answers 'what am I
    putting in the mix' without a decode."""
    name = re.sub(r"[^A-Za-z0-9_-]", "", str(a.get("name") or ""))
    if not name:
        raise ValueError("music_sample_register needs a name (letters/digits/_/-)")
    path = _music_resolve(a["path"])
    x, sr = kit.load(path)
    m = _measure(x, sr)
    entry = {"path": path, "sr": int(sr),
             "channels": int(np.atleast_2d(x).shape[0]),
             "len_s": round(kit.dur(x, sr), 3),
             "peak_dbfs": kit.peak_dbfs(x), "rms_dbfs": kit.rms_dbfs(x),
             "lufs": m.get("lufs"),
             "registered": time.strftime("%Y-%m-%dT%H:%M:%S")}
    inst = _load_instruments()
    inst[name] = entry
    _save_instruments(inst)
    return {"name": name, "instrument": entry,
            "law": "registration measures the file and names it to the pattern "
                   "language; the renderer decodes at render time, so the file "
                   "stays on disk (deletion is the owner's call)"}


def _music_hard(rows):
    """The music lane's hard-row law, measured on the first P2.5 renders (a kick
    grid and a saw bed, 2026-12-17): the kit's click law has a z arm (z>=200,
    slew>=0.6) calibrated on one-shot SFX, and HERE it fires on the product - a
    kick's onset (z 270.1, slew 1.10, the 2.5 s hit) and a 100 Hz saw's edge
    (z 2565.8, slew 1.00) are transients, not faults, and declicking them eats
    the drums. The signature that law was written for is the slew-SATURATED
    discontinuity: the gross arm's own floor, slew >= 1.9 (an injected
    one-sample click measures 2.0, the accepted SFX corpus tops out at 1.983).
    So the lane fails a click row only at slew >= 1.9 and carries the rest as
    evidence - the severity law applied to a lane, not a new number."""
    hard = []
    for r in rows:
        if str(r.get("severity")) != "hard":
            continue
        if r.get("kind") == "click" and r.get("slew") is not None \
                and float(r["slew"]) < MUSIC_CLICK_SLEW_MIN:
            continue
        hard.append(r)
    return hard


def _music_zero_spans(x, sr, min_ms=3.0):
    """The dropout law's mask, in the shape inpaint reads. `defects` names a
    dropout (zero_runs counts it) but inpaint needs SPANS, and inpaint with no
    spans is a no-op that leaves the row standing - measured on the first loop
    render, where the ladder logged `inpaint` and the zeros stayed put.
    Zero runs are one channel's truth, so the mask comes from the mono judge,
    exactly the signal `defects` judged."""
    z = kit.zero_runs(kit.to_mono(x), sr, min_ms=min_ms)
    spans = z.get("spans") or z.get("list") or []
    out = []
    for s in spans:
        if isinstance(s, dict):
            out.append([s.get("start_s", s.get("t0")), s.get("end_s", s.get("t1"))])
        else:
            out.append(list(s))
    return [s for s in out if s[0] is not None and s[1] is not None]


def tool_music_render(a):
    """Pattern in, gated WAV out. The renderer (Node/strudel) is RAW; the door
    repairs (declip when the raw clipped), lands the loudness (mix_level, the
    repair-before-gain law), guards the ceiling (true_peak_limit), optionally
    closes the loop (loop_close_best + seam gates), and answers with the gate
    list like every other render lane."""
    tracks = a.get("tracks")
    mini_arg = a.get("mini")
    if not tracks and not mini_arg:
        raise ValueError("music_render needs mini (one pattern) or tracks "
                         "[{mini, fx?, gain?}]")
    mode = str(a.get("mode") or "strudel")
    if mode not in ("strudel", "manual"):
        raise ValueError("mode is 'strudel' (registered synths) or 'manual' "
                         "(instruments + built-in voices), not %r" % mode)
    seconds = float(a.get("seconds") or 8.0)
    if not 1.0 <= seconds <= 300.0:
        raise ValueError("seconds %s outside 1..300" % seconds)
    cps = float(a.get("cps") or 2.0)
    if not 0.1 <= cps <= 16.0:
        raise ValueError("cps %s outside 0.1..16" % cps)
    target = float(a.get("target_lufs") if a.get("target_lufs") is not None
                   else MUSIC_LUFS)
    ceiling = float(a.get("ceiling_dbfs") if a.get("ceiling_dbfs") is not None
                    else -0.9)
    inst = _load_instruments()
    spec = {"mode": mode,
            "tracks": tracks if tracks else [{"mini": mini_arg}],
            "cps": cps, "seconds": seconds, "sr": 48000,
            "seed": int(a.get("seed") or 0),
            "fx": a.get("fx") or {},
            "instruments": dict((k, v["path"]) for k, v in inst.items()
                                if v.get("path"))}
    if not MUSIC_LOCK.acquire(blocking=False):
        STATS["refusals"] += 1
        return {"verdict": "BUSY",
                "reason": "the music lane renders one pattern at a time (CPU graph)"}
    try:
        os.makedirs(MUSIC_TMP, exist_ok=True)
        stamp = time.strftime("%Y%m-%d-%H%M%S")
        spec_p = os.path.join(MUSIC_TMP, "job-%s.json" % stamp)
        raw_p = os.path.join(MUSIC_TMP, "raw-%s.wav" % stamp)
        rep_p = os.path.join(MUSIC_TMP, "rep-%s.json" % stamp)
        with open(spec_p, "w", encoding="utf-8") as fh:
            json.dump(spec, fh)
        t0 = time.time()
        try:
            cp = subprocess.run(
                [NODE_EXE, RENDER_JS, "--spec", spec_p, "--out", raw_p,
                 "--report", rep_p],
                capture_output=True, timeout=float(a.get("timeout") or MUSIC_TIMEOUT))
        except FileNotFoundError:
            raise ValueError("node runtime not found at %s (the music lane's "
                             "dependency)" % NODE_EXE)
        except subprocess.TimeoutExpired:
            raise ValueError("render timed out (timeout %s s)" %
                             (a.get("timeout") or MUSIC_TIMEOUT))
        try:
            rep = json.load(open(rep_p, encoding="utf-8"))
        except Exception:                                      # noqa: BLE001
            rep = {"errors": ["renderer produced no report"]}
        if cp.returncode != 0 or not os.path.exists(raw_p):
            tail = (cp.stderr or b"").decode(errors="replace")[-400:]
            raise ValueError("renderer rc=%s: %s | stderr tail: %s"
                             % (cp.returncode,
                                "; ".join(rep.get("errors") or [])[:400], tail))
        STATS["edits"] += 1
        x, sr = kit.load(raw_p)
        before = _measure(x, sr)
        # REPAIR FIRST (the P0 law, voice-lane edition): judge the raw, repair by the
        # named kind, re-judge - gain comes AFTER. Saw waves click and cropped loops
        # drop out; the ladder is measured, not invented: declip for rails, declick
        # for transients, inpaint neighbour for zero runs.
        repairs = []
        repair_rep = {}
        for _round in range(3):
            rrows = kit.defects(kit.to_mono(x), sr, ceiling_dbfs=ceiling,
                                is_loop=bool(a.get("loop")))
            kinds = set(str(r.get("kind")) for r in _music_hard(rrows))
            if "clipping" in kinds:
                crep = {}
                x = kit.apply_op("declip", x, sr, {}, report_out=crep)
                repairs.append("declip"); repair_rep["declip"] = crep; continue
            if "click" in kinds:
                crep = {}
                x = kit.apply_op("declick", x, sr, {}, report_out=crep)
                repairs.append("declick"); repair_rep["declick"] = crep; continue
            if "dropout" in kinds:
                spans = _music_zero_spans(x, sr)
                if not spans:
                    break                            # row without a mask: stop, report it
                irep = {}
                x = kit.apply_op("inpaint", x, sr,
                                 {"mode": "neighbour", "spans": spans}, report_out=irep)
                repairs.append("inpaint(%d)" % len(spans))
                repair_rep["inpaint"] = irep; continue
            break
        # THE LOOP CLOSES BEFORE THE GAIN. Cropping to a period changes WHAT PLAYS,
        # so the loudness has to land on the material the game loops (measured on
        # the first loop render: closing after mix_level left the LUFS gate judging
        # a file the gain never saw).
        looprep = None
        if a.get("loop"):
            d = _load_spec(SPEC_AB)["defaults"]
            y, looprep = kit.loop_close_best(
                x, sr, ladder=tuple(d["ladder_s"]),
                min_s=float(d["loop_min_s_frac"]) * kit.dur(x, sr),
                crops=int(d["loop_crops"]), crop_sep=float(d["loop_crop_sep_s"]),
                tie=float(d["loop_tie"]), step_max=float(d["loop_level_step_db_max"]),
                slope_max=float(d["loop_join_slope_max"]),
                wrap_max_db=float(d["loop_wrap_db_max"]),
                corr_min=float(d["loop_period_corr_min"]), prefer="long")
            x = y
            # The report is a tree (every crop tried, every ladder rung); the door
            # echoes the receipt, not the tree.
            looprep = {k: looprep.get(k) for k in
                       ("lag", "corr", "found", "cropped", "dur_crop", "fade_s",
                        "dur_out", "step_db_crop", "step_db_out", "join_slope",
                        "wrap_db", "score", "limit", "n_crops")}
        # Transient music has an SFX-sized crest problem: landing -16 LUFS under the
        # -0.9 ceiling needs crest <= 15.1 dB, and a drum beat arrives at ~18.5. The
        # compressor pays the crest cost (opt-out comp:false); kit.drc MEASURES the
        # dynamic-range price before/after (the loudness ladder is one gain per
        # asset - the spread left between loud and quiet is the honest receipt).
        comprep = {"applied": False}
        if a.get("comp", True):
            params = a.get("comp_params") or {"thresh_db": -18.0, "ratio": 3.0,
                                              "attack_ms": 8.0, "release_ms": 120.0}
            pre = kit.drc(x, sr)
            crep = {}
            x = kit.apply_op("compress", x, sr, params, report_out=crep)
            post = kit.drc(x, sr)
            comprep = {"applied": True, "params": params, "range_in": pre,
                       "range_out": post, "report": crep}
        mixrep = {}
        x = kit.apply_op("mix_level", x, sr, {"target": target,
                                              "ceiling_dbfs": ceiling},
                         report_out=mixrep)
        x = kit.apply_op("true_peak_limit", x, sr, {"ceiling_dbfs": ceiling})
        out = _out_path("music-" + str(a.get("name") or mode))
        kit.save(out, x, sr=sr, rate=sr)
        final, fsr = kit.load(out)
        mono = kit.to_mono(final)
        rows = kit.defects(mono, fsr, ceiling_dbfs=ceiling, target_lufs=target,
                           is_loop=bool(a.get("loop")))
        # gate v2 severity law: HARD rows are defects, soft rows are repair leads,
        # info rows (worst_step on transient material) travel as evidence. The
        # music lane grades the click row by slew (_music_hard: a kick onset is
        # the product, a slew-saturated step is a fault).
        hard_rows = _music_hard(rows)
        m = _measure(final, fsr)
        tp = kit.true_peak_dbfs(final, fsr)
        cs2 = kit.clip_stats(final)
        lufs = m.get("lufs")
        gates = [
            ("events", rep.get("events"), "> 0", (rep.get("events") or 0) > 0),
            ("true_peak", round(tp, 2), "<= %s dBFS" % ceiling, tp <= ceiling),
            ("lufs", lufs, "%s +/- %s" % (target, MUSIC_TOL_DB),
             lufs is not None and abs(lufs - target) <= MUSIC_TOL_DB),
            ("clipping", cs2.get("clipped"), "0 samples", cs2.get("clipped") == 0),
            ("defects", sorted(set("%s/%s" % (r["kind"], r["severity"])
                                   for r in hard_rows)),
             "no hard defect rows", not hard_rows),
        ]
        if a.get("loop"):
            al = kit.analyze(mono, fsr, is_loop=True)
            wrap = (al.get("loop_wrap") or {}).get("max_step_db")
            sag = al.get("sag_db")
            d = _load_spec(SPEC_AB)["defaults"]
            gates.append(("loop_wrap", wrap, "<= %s dB" % d["loop_wrap_db_max"],
                          wrap is not None and wrap <= float(d["loop_wrap_db_max"])))
            gates.append(("loop_sag", sag, ">= %s dB" % d["loop_sag_db_max"],
                          sag is not None and sag >= float(d["loop_sag_db_max"])))
        failed = [g for g in gates if not g[3]]
        verdict = "PASS" if not failed else "FAIL"
        STATS["last_job"] = {"id": os.path.basename(out), "mode": mode,
                             "verdict": verdict, "wall_s": round(time.time() - t0, 2)}
        return {"out": out, "verdict": verdict, "gates": _gates_json(gates),
                "n_gates": len(gates), "n_failed": len(failed),
                "measured": m, "raw": raw_p, "raw_measured": before,
                "events": rep.get("events"), "sounds": rep.get("sounds"),
                "mode": mode, "cps": cps, "seconds": seconds,
                "seed": spec["seed"], "spec_tracks": spec["tracks"],
                "fx": spec["fx"], "repairs": repairs, "repair_report": repair_rep,
                "comp_report": comprep, "mix_report": mixrep,
                "loop": looprep,
                "wall_s": round(time.time() - t0, 2),
                "law": "the renderer is raw (peak +3 dBFS raws are normal); the "
                       "door repairs before the gain, lands target_lufs by "
                       "mix_level, caps the true peak, closes loops by the seam "
                       "law, and every gate travels with its measurement"}
    finally:
        MUSIC_LOCK.release()


TOOLS = {
    "audio_health": {"description": "Measured state: engine, VRAM (DEVICE free from "
                     "the node's nvml lease authority = the commit budget; the engine "
                     "pool reading is labelled and is NOT headroom), queue, lease, "
                     "the kit's op/room/style counts, the contract, the ladder, the "
                     "door's counters.", "schema": {}, "fn": tool_health},
    "audio_caps": {"description": ("The kit's surface + the laws as data: contract, "
                                    "loudness ladder, rooms, styles, all %d ops, the "
                                    "engine arms, and the nine laws each gate "
                                    "enforces. Read this before generating."
                                    % len(kit.OPS)),
                   "schema": {"kind": "object", "properties": {}}, "fn": tool_caps},
    "audio_laws": {"description": "What the gates will ask of a row: the accepted "
                   "sibling's measurements, the row's colour/flatness/cpp/audibility "
                   "laws, its takes, and the accepted-corpus law check. args: {id?, kind?}",
                   "schema": {"type": "object", "properties": {
                       "id": {"type": "string"}, "kind": {"type": "string",
                                                          "enum": list(gm_set.GAME_KINDS)}}},
                   "fn": tool_laws},
    "audio_ops": {"description": ("The op surface with its MEASURED deltas (%d ops x 4 "
                                   "signal classes: transient/bed/tone/voice) from "
                                   "ops_character.json, plus `report_ops`: the ops whose "
                                   "report travels in audio_edit's `op_reports`. args: "
                                   "{name?} - one op's dry/wet/delta, or the whole table."
                                   % len(kit.OPS)),
                  "schema": {"type": "object", "properties": {"name": {"type": "string"}}},
                  "fn": tool_ops},
    "audio_analyze": {"description": "Measure a file the way the gates measure it: "
                      "LUFS, peak/true peak, crest, centroid, band shares, flatness, "
                      "cpp, RT60, onset, and the defect verdict. args: {path, loop?, target_lufs?}",
                      "schema": {"type": "object", "required": ["path"],
                                 "properties": {"path": {"type": "string"},
                                                "loop": {"type": "boolean"},
                                                "target_lufs": {"type": "number"}}},
                      "fn": tool_analyze},
    "audio_compare": {"description": "The edit-safety gate between two files (de-rail, "
                      "loudness, crackle, loop seam, over-squeeze, true peak, HF loss, "
                      "toniness, modulation, centroid, cpp, length). args: {a, b}",
                      "schema": {"type": "object", "required": ["a", "b"],
                                 "properties": {"a": {"type": "string"}, "b": {"type": "string"},
                                                "ceiling_dbfs": {"type": "number"},
                                                "target_lufs": {"type": "number"}}},
                      "fn": tool_compare},
    "audio_edit": {"description": "Apply the deterministic op chain to a file, door-side, "
                   "and return the per-op delta, the per-op REPORT (`op_reports`: the ops "
                   "that measure their own work - extend_tail's refusal/reason/short_s, "
                   "inpaint's spans, declick's score, mix_level's rounds) and the "
                   "kit.compare verdict. args: {path, ops: [{op, params}], out?, "
                   "target_lufs?}. A path param inside an op (inpaint mode take's `src`) "
                   "is sandboxed like `path`. Ops never run inside a ComfyUI graph: a "
                   "filter in a graph cannot be measured or gated.",
                   "schema": {"type": "object", "required": ["path", "ops"],
                              "properties": {"path": {"type": "string"},
                                             "ops": {"type": "array", "items": {"type": "object"}},
                                             "out": {"type": "string"},
                                             "ceiling_dbfs": {"type": "number"},
                                             "target_lufs": {"type": "number"}}},
                   "fn": tool_edit},
    "audio_place": {"description": "The placement law on a finished file: distance_m "
                    "through ISO 9613-1 air absorption, and/or a room preset (a colour "
                    "law: a transient affords a long room, a bed does not). "
                    "args: {path, distance_m?, room?, wet?, seed?, out?}",
                    "schema": {"type": "object", "required": ["path"],
                               "properties": {"path": {"type": "string"},
                                              "distance_m": {"type": "number"},
                                              "room": {"type": "string",
                                                       "enum": sorted(kit.ROOMS)},
                                              "wet": {"type": "number"},
                                              "seed": {"type": "integer"},
                                              "out": {"type": "string"}}},
                    "fn": tool_place},
    "audio_loop": {"description": "The loop lane: crop to a REAL period and close it, "
                   "then the seam gates (level step / join slope / spectral wrap / sag). "
                   "args: {path, period_s?, max_s?, corr_min?, prefer?, out?}",
                   "schema": {"type": "object", "required": ["path"],
                              "properties": {"path": {"type": "string"},
                                             "period_s": {"type": "number"},
                                             "max_s": {"type": "number"},
                                             "corr_min": {"type": "number"},
                                             "prefer": {"type": "string",
                                                        "enum": ["long", "short", "score"]},
                                             "out": {"type": "string"}}},
                   "fn": tool_loop},
    "audio_generate": {"description": "Generate game SFX on the GPU through the full "
                       "chain, gated, in ONE call. args: {prompt, kind, seconds?, loop?, "
                       "room?, distance_m?, lufs?, audible_min_db?, centroid_min_hz?, "
                       "layers?:[{name,prompt,gain_db,offset_s,pan,trim_s,ops,take_ref_lufs,"
                       "min_rise_db}], events?, seed?, arm?, steps?, cfg?, sampler?, ckpt?, "
                       "strict?, keep_engine?}. The file comes back with its gate list and "
                       "verdict; a take that needs more than the gain cap is REFUSED by "
                       "name. A free-form ask INHERITS the kind's colour law (audio_caps "
                       "freeform_laws_by_kind): the centroid floor that separates a bed "
                       "from a sub-bass drone. Pass centroid_min_hz to raise it.",
                       "schema": {"type": "object", "properties": {
                           "prompt": {"type": "string"},
                           "kind": {"type": "string", "enum": list(gm_set.GAME_KINDS)},
                           "seconds": {"type": "number"}, "loop": {"type": "boolean"},
                           "room": {"type": "string", "enum": sorted(kit.ROOMS)},
                           "distance_m": {"type": "number"}, "lufs": {"type": "number"},
                           "centroid_min_hz": {"type": "number"},
                           "audible_min_db": {"type": "number"},
                           "layers": {"type": "array", "items": {"type": "object"}},
                           "events": {"type": "array", "items": {"type": "object"}},
                           "loop_period_s": {"type": "number"},
                           "name": {"type": "string"}, "title": {"type": "string"},
                           "negative": {"type": "string"},
                           "seed": {"type": "integer"}, "arm": {"type": "string"},
                           "steps": {"type": "integer"}, "cfg": {"type": "number"},
                           "sampler": {"type": "string"}, "scheduler": {"type": "string"},
                           "ckpt": {"type": "string"}, "strict": {"type": "boolean"},
                           "force": {"type": "boolean"}, "wait": {"type": "boolean"},
                           "keep_engine": {"type": "boolean"}, "out_root": {"type": "string"}}},
                       "fn": tool_generate},
    "audio_render_row": {"description": "One ROW of an existing spec (gm_ab.json / "
                         "gm_sfx.json) through the A/B candidate lane, gated. "
                         "args: {row, spec?, arm?, seed?, strict?}",
                         "schema": {"type": "object", "required": ["row"],
                                    "properties": {"row": {"type": "string"},
                                                   "spec": {"type": "string"},
                                                   "arm": {"type": "string"},
                                                   "seed": {"type": "integer"},
                                                   "strict": {"type": "boolean"},
                                                   "out_root": {"type": "string"}}},
                         "fn": tool_render_row},
    "audio_replay": {"description": "Rebuild a row from the RAW FLACs a past A/B run "
                     "left on disk, re-run the whole post-GPU chain, re-gate: 0 GPU "
                     "seconds. This is how a law gets fixed without another render. "
                     "args: {evidence, row, arm?, seed?, spec?, patch?:{rows:{id:{k:v}}}, out?}",
                     "schema": {"type": "object", "required": ["evidence", "row"],
                                "properties": {"evidence": {"type": "string"},
                                               "row": {"type": "string"},
                                               "arm": {"type": "string"},
                                               "seed": {"type": "integer"},
                                               "spec": {"type": "string"},
                                               "patch": {"type": "object"},
                                               "out": {"type": "string"}}},
                     "fn": tool_replay},
    "audio_validate_spec": {"description": "A spec's own laws, no GPU: the schema/kind/"
                            "room/length law, the ladder law, the knob-range law, and "
                            "the ACCEPTED-CORPUS law (a colour law the owner's kept "
                            "audio does not satisfy is a broken law). args: {spec?}",
                            "schema": {"type": "object",
                                       "properties": {"spec": {"type": "string"}}},
                            "fn": tool_validate_spec},
    "audio_getfile": {"description": "Where a produced file lives and how to download "
                      "it (GET /files/<name>). The bytes stay out of the tool result. "
                      "args: {path}",
                      "schema": {"type": "object", "required": ["path"],
                                 "properties": {"path": {"type": "string"}}},
                      "fn": tool_getfile},
    "audio_free": {"description": "Return the engine's RAM and VRAM now (POST /free). "
                   "An idle door does this by itself after the idle timer.",
                   "schema": {"type": "object", "properties": {}},
                   "fn": lambda a: {"freed": engine_free(),
                                    "state": engine_status()}},
    "music_samples": {"description": "The music lane's instrument table: registered "
                      "forge wavs (measured at register time), the built-in manual-mode "
                      "voices (kick/snare/hat), the strudel synths (saw/sine), and the "
                      "offline law (CDN sample-pack names refused; suffix = semitones). "
                      "args: {}",
                      "schema": {"type": "object", "properties": {}},
                      "fn": tool_music_samples},
    "music_sample_register": {"description": "Name a file as a pattern instrument: a "
                              "forge voice render or SFX becomes an instrument a pattern "
                              "can play (manual mode). Measured at registration (len, "
                              "peak, LUFS, sr). args: {name, path}. The path is "
                              "sandboxed (voice out, music project, door outputs).",
                              "schema": {"type": "object", "required": ["name", "path"],
                                         "properties": {"name": {"type": "string"},
                                                        "path": {"type": "string"}}},
                              "fn": tool_music_sample_register},
    "music_render": {"description": "Pattern music, CPU lane, gated, in ONE call: "
                     "mini-notation through strudel (mode strudel: synths + FX) or the "
                     "own graph (mode manual: kick/snare/hat + registered forge wavs, "
                     "seeded noise, delay bus). The renderer is RAW; the door repairs, "
                     "lands target_lufs (-16 default, the door owns the number), caps "
                     "the true peak (-0.9), optionally closes the loop by the seam law, "
                     "and returns the gate list. args: {mini? | tracks?: [{mini, fx?, "
                     "gain?}], mode?, cps? (0.1..16), seconds? (1..300), seed?, fx?: "
                     "{delay_wet, delay_time, feedback}, loop?, target_lufs?, "
                     "ceiling_dbfs?, name?, timeout?}. Mini 1.3 grammar: 'x(4,1)' stutters, "
                     "'x(4)' is a parse error; 'name:3' = +3 semitones.",
                     "schema": {"type": "object", "properties": {
                         "mini": {"type": "string"},
                         "tracks": {"type": "array", "items": {"type": "object"}},
                         "mode": {"type": "string", "enum": ["strudel", "manual"]},
                         "cps": {"type": "number"}, "seconds": {"type": "number"},
                         "seed": {"type": "integer"},
                         "fx": {"type": "object"},
                         "loop": {"type": "boolean"},
                         "target_lufs": {"type": "number"},
                         "ceiling_dbfs": {"type": "number"},
                         "name": {"type": "string"},
                         "timeout": {"type": "number"}}},
                     "fn": tool_music_render},
}
for _k, _v in TOOLS.items():
    _v.setdefault("schema", {"type": "object", "properties": {}})
    # every tool names its own fn. The first version had a fallback that filled a
    # missing fn with tool_health, and `audio_laws` (whose fn was dropped by an
    # edit) answered every call with the health payload - a door that answers a
    # law question with a VRAM reading is worse than a door that will not start.
    if "fn" not in _v:
        raise RuntimeError("tool %r has no fn: refusing to start" % _k)


# ------------------------------------------------------------------ MCP over HTTP
def _result(rpc_id, payload):
    return {"jsonrpc": "2.0", "id": rpc_id, "result": payload}


def _error(rpc_id, code, msg):
    return {"jsonrpc": "2.0", "id": rpc_id, "error": {"code": code, "message": msg}}


def dispatch(msg):
    """JSON-RPC 2.0: initialize, ping, tools/list, tools/call, notifications."""
    method = msg.get("method")
    rpc_id = msg.get("id")
    params = msg.get("params") or {}
    if method in ("notifications/initialized", "initialized", "notifications/cancelled"):
        return None
    if method == "initialize":
        return _result(rpc_id, {"protocolVersion": PROTOCOL,
                                "capabilities": {"tools": {"listChanged": False}},
                                "serverInfo": {"name": SERVER, "version": VERSION},
                                "instructions": "The audio forge door: generate and "
                                "edit Guild Master game SFX. Read audio_caps and "
                                "audio_laws before you generate; every result "
                                "carries its gate list."})
    if method == "ping":
        return _result(rpc_id, {})
    if method == "tools/list":
        return _result(rpc_id, {"tools": [{"name": k, "description": v["description"],
                                           "inputSchema": v["schema"]}
                                          for k, v in sorted(TOOLS.items())]})
    if method == "tools/call":
        name = params.get("name")
        args = params.get("arguments") or {}
        tool = TOOLS.get(name)
        if not tool:
            return _error(rpc_id, -32601, "no tool %r" % name)
        try:
            out = tool["fn"](args)
            text = json.dumps(out, indent=1, default=str)
            return _result(rpc_id, {"content": [{"type": "text", "text": text}],
                                    "isError": False})
        except Exception as exc:                           # noqa: BLE001
            STATS["errors"] += 1
            log("TOOL %s raised %s" % (name, exc))
            return _result(rpc_id, {"content": [{"type": "text",
                                                 "text": "%s: %s" % (type(exc).__name__, exc)}],
                                    "isError": True})
    return _error(rpc_id, -32601, "no method %r" % method)


class Handler(BaseHTTPRequestHandler):
    server_version = "%s/%s" % (SERVER, VERSION)

    def _send(self, code, body, ctype="application/json"):
        raw = body if isinstance(body, bytes) else json.dumps(body, default=str).encode()
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if self.path == "/health":
            self._send(200, {"ok": True, "server": SERVER, "version": VERSION,
                             "tools": sorted(TOOLS), "health": tool_health({})})
        elif self.path.startswith("/files/"):
            name = urllib.parse.unquote(self.path[len("/files/"):])
            try:
                with open(_serve_path(name), "rb") as fh:
                    self._send(200, fh.read(), ctype="audio/wav")
            except Exception as exc:                       # noqa: BLE001
                self._send(404, {"error": "%s" % exc})
        else:
            self._send(404, {"error": "use POST /mcp, GET /health, GET /files/<name>"})

    def do_POST(self):
        if self.path.split("?")[0] != "/mcp":
            self._send(404, {"error": "POST /mcp only"})
            return
        n = int(self.headers.get("Content-Length") or 0)
        try:
            msg = json.loads(self.rfile.read(n).decode() or "{}")
        except Exception as exc:                           # noqa: BLE001
            self._send(400, _error(None, -32700, "bad JSON: %s" % exc))
            return
        if isinstance(msg, list):                          # a batch
            reps = [x for x in (dispatch(m) for m in msg) if x is not None]
            self._send(200, reps if reps else {"ok": True})
            return
        rep = dispatch(msg)
        if rep is None:
            self.send_response(202)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        self._send(200, rep)

    def log_message(self, fmt, *args):
        log("%s %s" % (self.address_string(), fmt % args))


def main():
    ap = argparse.ArgumentParser(description="the audio forge door (MCP on :8097)")
    ap.add_argument("--port", type=int, default=PORT)
    ap.add_argument("--selftest", action="store_true",
                    help="print the tool table, run one CPU tool, exit (no server)")
    a = ap.parse_args()
    if a.selftest:
        print("tools: %d - %s" % (len(TOOLS), ", ".join(sorted(TOOLS))))
        print("ops %d, rooms %d, styles %d, kinds %d"
              % (len(kit.OPS), len(kit.ROOMS), len(kit.STYLES), len(gm_set.GAME_KINDS)))
        print(json.dumps(tool_health({}), indent=1, default=str)[:1400])
        print(json.dumps(tool_validate_spec({}), indent=1)[:600])
        return 0
    os.makedirs(OUT, exist_ok=True)
    threading.Thread(target=supervisor_loop, daemon=True).start()
    srv = ThreadingHTTPServer(("0.0.0.0", a.port), Handler)
    log("%s %s listening on :%d (engine %s, out %s, idle %s s)"
        % (SERVER, VERSION, a.port, API, OUT, _conf().get("idle_s", IDLE_S)))
    srv.serve_forever()
    return 0


if __name__ == "__main__":
    sys.exit(main())
