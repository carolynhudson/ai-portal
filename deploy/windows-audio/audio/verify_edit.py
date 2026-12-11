r"""verify_edit.py - the P0.4 editing lane, MEASURED THROUGH THE DOOR.

The plan's gate for the editing lanes is one sentence (AUDIO_FORGE.md P0.4):
"each op prints measured before/after through `kit.compare`, and an op that
cannot show its own improvement does not ship". This suite IS that sentence
executed. For every defect the analysis surface names, it INJECTES the defect
into a real accepted file, asks the live door (`audio_edit` on :8097) for the
repair chain the kit claims fixes it, and gates the answer:

  * the injected defect is in `compare.fixed_defects` (the repair happened),
  * `compare.new_defects` carries no new HARD or SOFT row (the repair did not
    buy its fix with a new defect - that is a re-render, not an edit),
  * the number the defect is MADE OF moved the claimed way (dc, the hum
    excess/gap pair, the peak, LUFS, centroid, the noise floor),
  * a repair that must not move a thing does not move it (length, colour),
  * and a defect the kit CANNOT repair is REPORTED as still there, with the
    cost of the attempt printed: the hum probe (no EQ notch clears a tonal bed)
    and the dropout honesty probe (declick/declip do not fill a hole). The
    dropout heal probe is the other side: `inpaint` fills it and the row goes.

The laws this file measured (each is a gate here, so it cannot be forgotten):

* `kit.compare["new_defects"]` is a list of (kind, severity) PAIRS, and
  `kit.defects` publishes the `worst_step` INFO row only when the click law
  does NOT fire. So repairing a click ALWAYS produces a "new" info row - the
  sharpest-place pointer moves to the next sharpest place, which is the
  material. An editing gate therefore filters `new_defects` by severity:
  hard = ship-blocking, soft = listen here, info = a pointer.
* The noise meters are not interchangeable. Injected hiss on a continuous bed
  moves `hfn` (0.632 -> 0.766) and does NOT move `floor_db` (-10.41 -> -10.15).
  `denoise` (a VAD op: it attenuates the stretches its own `speech_mask` calls
  quiet) moves the FLOOR (-10.15 -> -18.02) and leaves `hfn` alone. So judge a
  hiss repair on `floor_db`, and `hfn` on the spectrum, never both on one.
* A colour lift is a PEAK law. A +9 dB shelf and a +4 dB peak on a file that
  is already at -0.93 dBFS land at +6.70 dBFS: the door prints `clipping`.
  Colour repair runs with the level lane, and `mix_level` (repair before gain)
  is what makes the lift shippable: the same chain then lands -16.00 LUFS at
  -0.95 dBFS, centroid 77.4 -> 123.1 Hz, HF 4-10k -127.3 -> -82.3 dB, CLEAN.
* A destroyed band does not come back: the lowpass put the `high` band at
  -79.1 dB and the best EQ + ladder chain returns it to -32.8 dB against the
  accepted file's -20.5 dB. A band that is not in the bytes is a RE-RENDER.
* The hum law is a peak-to-neighbourhood measure with a +-4 Hz window and a
  FLOOR condition. A pure injected sine is its own neighbourhood: at 0.06 of
  full scale on a dense 40 Hz-spaced bed it measured INERT (excess 11.1), and
  on a sparse bed a 0.04 spur measured excess 44.9. So the injection has to be
  a mains hum (50/100/150 partials) on a bed with a floor. And no narrow EQ
  clears the row: notches at 50/100/150 Hz with Q 1.4..15 at -20/-24 dB all
  left excess at 27-32 (the law's floor is 12) while costing 1.3-17.1 dB of
  loudness and 5-280% of centroid. `eq_peak` as a hum notch does not ship on
  a tonal bed: the probe gates that the door SAYS SO and accounts for the cost.
* A length edit is a DECAY edit (`extend_tail`): the attack is identical to the
  sample (measured max diff 0.0 over the attack region, gated on the OP's own
  file - a ladder op moves every sample, so the chain is gated on the rung, not
  on the attack), the length lands on the ask because the crossfade is folded
  into the WSOLA factor, and `mix_level` puts the LUFS rung back. `max_factor` is
  an HONESTY cap, not a limiter: on `step_walk` the report says `max_add_s`
  1.3606 s, an ask of +2.0 s lands +1.36 s and the answer carries `short_s`
  0.7734. A file with no decay to stretch is REFUSED with a reason
  (`sword_hit_monster`: a 24-sample ring, so it is re-rendered). Both halves are
  gated here over the wire, through `op_reports`: a refusal that never leaves the
  process cannot be acted on.
* A join must never add. The loop law's equal POWER crossfade put a dropout
  heal in `sword_hit_monster` at +0.85 dBFS on a file whose ceiling is -0.90:
  the repair arrived with `clipping` and `true_peak_over` while fixing `dropout`.
  `inpaint` and `extend_tail` join at equal GAIN (`lo + hi = 1`), which cannot
  exceed the louder side, and the heal probe gates the peak as well as the row.

Run (the door must be up; `..\start_audio_mcp.ps1`):
    C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\verify_edit.py
    ... --url http://127.0.0.1:8097
Exit code = the number of FAIL lines. Every injected and repaired file lands
under `C:\forge\ComfyUI\output\gm_edit\<run>\` so the owner can listen to the
claim instead of reading it (files are evidence: nothing here deletes).
"""

import argparse
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, r"C:\forge\kit\audio")
import numpy as np                                          # noqa: E402
import kit                                                  # noqa: E402

SUBJ = r"C:\forge\ComfyUI\output\gm_sfx"     # the accepted audio (the owner kept it)
WORK = r"C:\forge\ComfyUI\output\gm_edit"    # this suite's injected/repaired evidence
CEIL = -0.9                                  # the contract's ceiling
DEFAULT_URL = "http://127.0.0.1:8097"
BLOCKING = ("hard", "soft")
RUN = time.strftime("%Y-%m-%d-%H%M%S")
URL = DEFAULT_URL
_id = [0]
fails = [0]


# ---------------------------------------------------------------- the door, over HTTP
def rpc(method, params=None):
    """One JSON-RPC call to POST /mcp, exactly as the portal sends it."""
    _id[0] += 1
    body = {"jsonrpc": "2.0", "id": _id[0], "method": method, "params": params or {}}
    req = urllib.request.Request(URL + "/mcp", data=json.dumps(body).encode(),
                                 method="POST",
                                 headers={"Content-Type": "application/json",
                                          "Accept": "application/json, text/event-stream"})
    with urllib.request.urlopen(req, timeout=900) as r:
        raw = r.read().decode()
    return json.loads(raw) if raw else {}


def call(name, args):
    """tools/call -> the tool's JSON. A refusal raises: every probe here is a
    legal call the door has to answer (the refusals are `verify_door.py`'s job)."""
    rep = rpc("tools/call", {"name": name, "arguments": args})
    if "error" in rep:
        raise RuntimeError("RPC error: %s" % json.dumps(rep["error"])[:200])
    res = rep.get("result") or {}
    text = "".join(c.get("text", "") for c in res.get("content") or [])
    if res.get("isError"):
        raise RuntimeError("%s answered isError: %s" % (name, text[:250]))
    return json.loads(text)


def edit(path, ops, target_lufs=None, out_name=None):
    """The lane as the portal calls it: ops, and the answer carries the verdict."""
    a = {"path": path, "ops": ops,
         "out": out_name or work_path(os.path.basename(path).rsplit(".", 1)[0]
                                      + "-repaired.wav")}
    if target_lufs is not None:
        a["target_lufs"] = float(target_lufs)
    return call("audio_edit", a)


def analyze(path, loop=False):
    return call("audio_analyze", {"path": path, "loop": bool(loop)})


def rep_of(r, name):
    """The door's own report for op `name` (the ops that measure their work:
    `kit.REPORT_OPS`). The report plumbing exists so a refusal, a `short_s`
    shortfall, a fill's source and correlation reach the caller that has to act."""
    for e in r.get("op_reports") or []:
        if e.get("op") == name:
            return e.get("report") or {}
    raise AssertionError("the door sent no report for %s (op_reports ops: %s)"
                         % (name, [e.get("op") for e in (r.get("op_reports") or [])]))


# ---------------------------------------------------------------- the readings
def rows_of(ans):
    """The door's `audio_analyze` answer: the defect rows are the LIST under
    `analysis.defects` (a LIST of dicts, not a dict)."""
    return (ans.get("analysis") or {}).get("defects") or []


def kinds(rows):
    return sorted(set(str(r.get("kind")) for r in rows or []))


def pairs(rows):
    return [tuple(r) for r in (rows or [])]


def blocking(pairs_list):
    """`compare.new_defects` filtered by severity: an INFO row (`worst_step`) is
    a pointer, not a regression, and repairing a click always creates one."""
    return [p for p in (pairs_list or []) if str(p[1]) in BLOCKING]


def info(pairs_list):
    return [p for p in (pairs_list or []) if str(p[1]) == "info"]


def num(d, *keys):
    cur = d
    for k in keys:
        cur = cur.get(k) if isinstance(cur, dict) else None
    return cur


def band_dbs(path):
    x, sr = kit.load(path)
    return dict((b["name"], b["db"]) for b in kit.band_profile(kit.to_mono(x), sr)["bands"])


def require(cond, msg):
    if not cond:
        raise AssertionError(msg)


def probe(tag, fn):
    """One PASS line with the numbers, one FAIL line with the reason."""
    try:
        print("PASS %-26s %s" % (tag, fn()))
    except Exception as exc:                                    # noqa: BLE001
        fails[0] += 1
        print("FAIL %-26s %s: %s" % (tag, type(exc).__name__, exc))


# ---------------------------------------------------------------- the injections
def work_path(name):
    d = os.path.join(WORK, RUN)
    os.makedirs(d, exist_ok=True)
    return os.path.join(d, name)


def inj(name, x, sr):
    """Write an injected file and read it BACK: the door and the gates see the
    16-bit bytes on disk, not the float32 in this process."""
    p = work_path(name)
    kit.save(p, x, sr=sr, rate=sr)
    y, ysr = kit.load(p)
    return p, y, ysr


def inject_clip(x, boost=14.0):
    """Drive it onto the rail: `clipping` (runs at |x| >= 0.999) + `true_peak_over`."""
    return np.clip(kit.gain(x, boost), -1.0, 1.0).astype("float32")


def inject_clicks(x, sr, n=6, level=0.9, seed=7):
    """One-sample pops (the click law's own target): the injected pop saturates
    `slew` at 2.0 on quiet-to-mid material while the accepted rows top out at 1.983."""
    y = np.array(x, "float32", copy=True)
    rows = np.atleast_2d(y)
    m = rows.shape[1]
    rng = np.random.default_rng(seed)
    for i in range(int(n)):
        k = int(rng.integers(int(0.05 * sr), max(int(0.05 * sr) + 2, m - int(0.05 * sr))))
        for c in range(rows.shape[0]):
            rows[c, k] = float(level) * (1.0 if i % 2 else -1.0)
    return rows[0] if np.ndim(x) == 1 else rows


def inject_dc(x, level=0.12):
    """A DC offset (the law's floor is |dc| > 0.08)."""
    return (np.asarray(x, "float32") + np.float32(level)).astype("float32")


def inject_dropout(x, sr, ms=12.0, at_s=0.2):
    """Digital silence inside the asset: `dropout` (a zero run >= 3 ms). The op
    that fills a hole is `inpaint` (see `p_inpaint_heal`); the repair ops that
    must NOT claim to fill it are declick/declip (see `p_dropout_honesty`)."""
    y = np.array(x, "float32", copy=True)
    rows = np.atleast_2d(y)
    a = int(at_s * sr)
    rows[:, a:a + int(ms * 0.001 * sr)] = 0.0
    return rows[0] if np.ndim(x) == 1 else rows


def inject_hiss(x, sr, level_db=-48.0, seed=5):
    """Broadband hiss across every frame (a bed, not a voice: the VAD lane's
    target is quiet stretches, so this is the case that needs the FLOOR meter)."""
    rng = np.random.default_rng(seed)
    rows = np.atleast_2d(np.asarray(x, "float32"))
    amp = 10.0 ** (float(level_db) / 20.0)
    nz = rng.standard_normal(rows.shape) * amp
    out = rows + nz.astype("float32")
    return out[0] if np.ndim(x) == 1 else out


def mains_hum(seconds=3.0, sr=48000, base=0.05, floor=0.006, seed=9):
    """The hum law's own calibration case (temp/ears7.txt): a SPARSE 40 Hz
    harmonic bed (80 Hz partial spacing, so the 50 Hz window has a floor to be
    measured against) plus mains 50 Hz with its 100/150 partials. A dense bed
    (40 Hz spacing) swallows the spur (measured inert at excess 11.1), and a
    pure sine above ~-24 dB rel. peak is its own neighbourhood (its leakage
    fills the law's +-60 Hz window), so the injection is partials, low, and on
    a bed that gives the law something to measure."""
    t = np.arange(int(seconds * sr)) / float(sr)
    y = np.zeros_like(t, "float64")
    for i, h in enumerate((40.0, 120.0, 200.0, 280.0)):
        y += (0.55 / (i + 1.0)) * np.sin(2 * np.pi * h * t + 0.4 * i)
    rng = np.random.default_rng(seed)
    y += rng.standard_normal(len(t)) * floor
    for k, fh in enumerate((50.0, 100.0, 150.0)):
        y += base * (0.5 ** k) * np.sin(2 * np.pi * fh * t)
    return (0.8 * y / np.abs(y).max()).astype("float32")


# ---------------------------------------------------------------- the probes
def p_clip():
    src = os.path.join(SUBJ, "sword_hit_monster.wav")
    x, sr = kit.load(src)
    path, _x2, _ = inj("clip-in.wav", inject_clip(x), sr)
    require("clipping" in kinds(rows_of(analyze(path))),
            "the injection did not make a clipped file (the law says clean)")
    r = edit(path, [{"op": "declip", "params": {"level": 0.995}},
                    {"op": "mix_level", "params": {"target": -15.0, "ceiling_dbfs": CEIL}}],
             target_lufs=-15.0)
    cp, af = r["compare"], r["after"]
    require(("clipping", "hard") in pairs(cp["fixed_defects"]),
            "declip left the clipping: fixed %s" % cp["fixed_defects"])
    require(not blocking(cp["new_defects"]),
            "the repair bought new defects: %s" % cp["new_defects"])
    require(af["peak_dbfs"] <= CEIL + 0.1,
            "the rail is still the peak: %s dBFS vs ceiling %s" % (af["peak_dbfs"], CEIL))
    require(abs(af["lufs"] + 15.0) <= 1.5,
            "the ladder did not land the rung: %s LUFS vs -15.0" % af["lufs"])
    return ("peak %s -> %s dBFS, LUFS %s -> %s, fixed %d, new %s, info %s"
            % (r["before"]["peak_dbfs"], af["peak_dbfs"], r["before"]["lufs"], af["lufs"],
               len(cp["fixed_defects"]), cp["new_defects"], info(cp["new_defects"])))


def p_click():
    src = os.path.join(SUBJ, "amb_cave.wav")
    x, sr = kit.load(src)
    path, _x2, _ = inj("click-in.wav", inject_clicks(x, sr), sr)
    a0 = analyze(path)["analysis"]
    require("click" in kinds(a0["defects"]),
            "the pops did not fire the click law (score %s, slew %s)"
            % (a0["step"]["score"], a0["step"]["slew"]))
    r = edit(path, [{"op": "declick", "params": {}}])
    cp = r["compare"]
    require(("click", "hard") in pairs(cp["fixed_defects"]),
            "declick left the click: fixed %s" % cp["fixed_defects"])
    require(not blocking(cp["new_defects"]),
            "declick bought new defects: %s" % cp["new_defects"])
    require(cp["same_length"], "declick moved the length (it is a repair, not an edit)")
    st = analyze(r["out"])["analysis"]["step"]
    return ("score %s -> %s, slew %s -> %s, length kept; the info row %s is the "
            "sharpest-place pointer moving (defects() emits it only when the click law does not fire)"
            % (a0["step"]["score"], st["score"], a0["step"]["slew"], st["slew"],
               info(cp["new_defects"])))


def p_dc():
    src = os.path.join(SUBJ, "sword_hit_monster.wav")
    x, sr = kit.load(src)
    path, _x2, _ = inj("dc-in.wav", inject_dc(x), sr)
    a0 = analyze(path)["analysis"]
    require("dc_offset" in kinds(a0["defects"]),
            "the injection did not fire the DC law (dc %s)" % a0["dc"]["dc"])
    r = edit(path, [{"op": "highpass", "params": {"fc": 20.0, "order": 4}}])
    a1 = analyze(r["out"])["analysis"]
    require("dc_offset" not in kinds(a1["defects"]),
            "the 20 Hz highpass left dc %s" % a1["dc"]["dc"])
    require(abs(a1["dc"]["dc"]) < 0.02, "dc still %s (the law's floor is 0.08)" % a1["dc"]["dc"])
    require(not blocking(r["compare"]["new_defects"]),
            "the highpass bought defects: %s" % r["compare"]["new_defects"])
    dlu = num(r["after"], "lufs") - num(r["before"], "lufs")
    require(abs(dlu) < 1.5, "a 20 Hz highpass ate the body: %s dB of LUFS" % round(dlu, 2))
    return ("dc %s -> %s (%s -> %s dBFS), LUFS moved %s dB"
            % (a0["dc"]["dc"], a1["dc"]["dc"], a0["dc"]["dc_dbfs"], a1["dc"]["dc_dbfs"],
               round(dlu, 2)))


def p_hum():
    """The probe that shows the law's teeth: `eq_peak` cannot clear a hum row on
    a tonal bed, so the gate is the door's HONESTY plus the cost accounting."""
    sr = 48000
    path, _x2, _ = inj("hum-in.wav", mains_hum(sr=sr), sr)
    a0 = analyze(path)["analysis"]
    h0 = a0["hum"]
    require("hum" in kinds(a0["defects"]),
            "the mains spur did not fire the hum law (excess %s, gap %s)"
            % (h0["hum_excess_db"], h0["hum_gap_db"]))
    hz = h0["hum_hz"]
    r = edit(path, [{"op": "eq_peak", "params": {"fc": f, "gain_db": g, "q": 15.0}}
                    for f, g in ((hz, -24.0), (2 * hz, -20.0), (3 * hz, -20.0))])
    a1 = analyze(r["out"])["analysis"]
    h1 = a1["hum"]
    require("hum" in kinds(a1["defects"]),
            "the door CLAIMED the hum away (fixed %s) while the row is still there: "
            "excess %s -> %s" % (r["compare"]["fixed_defects"],
                                 h0["hum_excess_db"], h1["hum_excess_db"]))
    drop = h0["hum_excess_db"] - h1["hum_excess_db"]
    require(drop >= 8.0, "the notch chain bought only %s dB of excess" % round(drop, 1))
    require(h1["hum_gap_db"] <= h0["hum_gap_db"] - 8.0,
            "the spur's energy vs the loudest band did not fall: gap %s -> %s"
            % (h0["hum_gap_db"], h1["hum_gap_db"]))
    c0, c1 = num(r["before"], "centroid_hz"), num(r["after"], "centroid_hz")
    cost = num(r["before"], "lufs") - num(r["after"], "lufs")
    return ("excess %s -> %s dB (the floor is 12: the row REMAINS, so a tonal-bed "
            "hum is a re-render), gap %s -> %s, cost %s dB LUFS and centroid %s -> %s Hz"
            % (h0["hum_excess_db"], h1["hum_excess_db"], h0["hum_gap_db"], h1["hum_gap_db"],
               round(cost, 2), c0, c1))


def p_loudness():
    src = os.path.join(SUBJ, "step_walk.wav")
    x, sr = kit.load(src)
    path, _x2, _ = inj("quiet-in.wav", kit.gain(x, -12.0), sr)
    lad = -17.0                                        # the step rung of the ladder
    r = edit(path, [{"op": "mix_level", "params": {"target": lad, "ceiling_dbfs": CEIL}}],
             target_lufs=lad)
    cp = r["compare"]
    require(("loudness_off", "hard") in pairs(cp["fixed_defects"]),
            "the ladder did not close the loudness defect: %s LUFS vs %s"
            % (num(r["after"], "lufs"), lad))
    require(abs(num(r["after"], "lufs") - lad) <= 1.0,
            "landed %s LUFS against the %s rung" % (num(r["after"], "lufs"), lad))
    require(num(r["after"], "peak_dbfs") <= CEIL + 0.1,
            "the gain blew the ceiling: %s dBFS" % num(r["after"], "peak_dbfs"))
    require(not blocking(cp["new_defects"]),
            "the gain bought defects: %s" % cp["new_defects"])
    return ("LUFS %s -> %s at the %s rung, peak %s -> %s dBFS, new %s"
            % (num(r["before"], "lufs"), num(r["after"], "lufs"), lad,
               num(r["before"], "peak_dbfs"), num(r["after"], "peak_dbfs"),
               cp["new_defects"]))


def p_hiss():
    src = os.path.join(SUBJ, "amb_forest.wav")
    x, sr = kit.load(src)
    h0 = kit.hfn(kit.to_mono(x), sr)
    path, _x2, _ = inj("hiss-in.wav", inject_hiss(x, sr, -48.0), sr)
    m_in = kit.hfn(kit.to_mono(kit.load(path)[0]), sr)
    require(m_in - h0 >= 0.05,
            "the hiss injection did not move the HF-noise meter (hfn %s -> %s)" % (h0, m_in))
    r = edit(path, [{"op": "denoise", "params": {"atten": 0.06, "ramp_s": 0.02}}])
    m = r["compare"]["metrics"]
    require("floor_db" in m, "compare did not report floor_db: %s" % sorted(m))
    require(m["floor_db"]["delta"] <= -4.0,
            "denoise did not move the floor it claims: floor_db %s -> %s (delta %s dB)"
            % (m["floor_db"]["before"], m["floor_db"]["after"], m["floor_db"]["delta"]))
    require(abs(m["lufs"]["delta"]) < 2.0,
            "denoise ate the bed: LUFS %s -> %s" % (m["lufs"]["before"], m["lufs"]["after"]))
    require(not blocking(r["compare"]["new_defects"]),
            "denoise bought defects: %s" % r["compare"]["new_defects"])
    return ("floor_db %s -> %s dB (the claim), hfn %s -> %s (NOT the meter for a "
            "bed: the hiss lives in the loud frames), LUFS %s -> %s"
            % (m["floor_db"]["before"], m["floor_db"]["after"], m["hfn"]["before"],
               m["hfn"]["after"], m["lufs"]["before"], m["lufs"]["after"]))


def p_dropout_honesty():
    src = os.path.join(SUBJ, "loot_chest.wav")
    x, sr = kit.load(src)
    path, _x2, _ = inj("dropout-in.wav", inject_dropout(x, sr), sr)
    a0 = analyze(path)["analysis"]
    require("dropout" in kinds(a0["defects"]),
            "the injection did not fire the dropout law (zero_runs %s)" % a0["zero_runs"])
    r = edit(path, [{"op": "declick", "params": {}}, {"op": "declip", "params": {}}])
    a1 = analyze(r["out"])["analysis"]
    require("dropout" in kinds(a1["defects"]),
            "the door HID an unrepairable defect: the hole is gone from the report "
            "but no op fills a hole (zero_runs %s)" % a1["zero_runs"])
    require(not r["compare"]["fixed_defects"],
            "a repair chain claimed it fixed the hole: %s" % r["compare"]["fixed_defects"])
    return ("dropout still reported (%s ms of zeros), fixed_defects %d: declick and "
            "declip repair clicks and the rail, they do not fill a hole (that is "
            "`inpaint`, gated in the heal probe)"
            % (a1["zero_runs"]["longest_ms"], len(r["compare"]["fixed_defects"])))


def p_colour_repair():
    """Colour repair has to travel with the level lane, and it cannot buy a band
    that is not in the bytes."""
    src = os.path.join(SUBJ, "sword_hit_monster.wav")
    x, sr = kit.load(src)
    acc = kit.measure(kit.to_mono(x), sr)
    acc_band = dict((b["name"], b["db"]) for b in kit.band_profile(kit.to_mono(x), sr)["bands"])
    path, _x2, _ = inj("dull-in.wav", kit.lowpass(x, sr, 2200, order=4), sr)
    d = kit.measure(kit.to_mono(kit.load(path)[0]), sr)
    d_band = dict((b["name"], b["db"]) for b in kit.band_profile(kit.to_mono(kit.load(path)[0]), sr)["bands"])
    require(acc["hf_db_4_10k"] - d["hf_db_4_10k"] >= 30.0,
            "the injection did not destroy the top band (HF %s -> %s)"
            % (acc["hf_db_4_10k"], d["hf_db_4_10k"]))
    eq = [{"op": "shelf_high", "params": {"fc": 5000.0, "gain_db": 9.0}},
          {"op": "eq_peak", "params": {"fc": 3000.0, "gain_db": 4.0, "q": 1.0}}]
    # (a) the lift ALONE: the ceiling law bites, and the door prints it
    r1 = edit(path, eq, out_name=work_path("dull-eq-only.wav"))
    new1 = blocking(r1["compare"]["new_defects"])
    require(any(k == "clipping" for k, _s in new1),
            "a +9 dB shelf on a file at %s dBFS did not hit the rail (new %s): "
            "the peak law is not being enforced"
            % (num(r1["before"], "peak_dbfs"), r1["compare"]["new_defects"]))
    # (b) the lift WITH the level lane: shippable, and the colour comes back
    r2 = edit(path, eq + [{"op": "mix_level", "params": {"target": -16.0,
                                                         "ceiling_dbfs": CEIL}}],
              target_lufs=-16.0, out_name=work_path("dull-eq-ladder.wav"))
    cp, af = r2["compare"], r2["after"]
    require(not blocking(cp["new_defects"]),
            "the colour+ladder chain bought defects: %s" % cp["new_defects"])
    require(af["peak_dbfs"] <= CEIL + 0.1,
            "the ladder left the peak at %s dBFS" % af["peak_dbfs"])
    require(abs(af["lufs"] + 16.0) <= 1.0, "the ladder landed %s LUFS" % af["lufs"])
    c_in, c_out = num(r2["before"], "centroid_hz"), af["centroid_hz"]
    require(c_out >= 1.4 * c_in,
            "the colour did not come back: centroid %s -> %s Hz" % (c_in, c_out))
    hf_up = num(cp["metrics"], "hf_db_4_10k", "delta")
    require(hf_up >= 20.0, "the top band came back only %s dB" % hf_up)
    out_band = band_dbs(r2["out"])
    require(out_band["high"] <= acc_band["high"] - 5.0,
            "the report claims a full recovery: high band %s dB vs accepted %s dB"
            % (out_band["high"], acc_band["high"]))
    return ("accepted cent %s / HF %s / high %s dB | dulled %s / %s / %s | EQ alone "
            "-> rail %s (new %s) | EQ+ladder -> cent %s, HF %s (+%s), high %s dB "
            "(stays %s dB under accepted: a destroyed band is a re-render), peak %s, LUFS %s"
            % (acc["centroid_hz"], acc["hf_db_4_10k"], acc_band["high"],
               c_in, d["hf_db_4_10k"], d_band["high"], num(r1["after"], "peak_dbfs"),
               new1, c_out, af["hf_db_4_10k"], hf_up, out_band["high"],
               round(acc_band["high"] - out_band["high"], 1), af["peak_dbfs"], af["lufs"]))


def p_harsh_colour():
    src = os.path.join(SUBJ, "sword_hit_monster.wav")
    x, sr = kit.load(src)
    path, _x2, _ = inj("harsh-in.wav", kit.shelf_high(x, sr, fc=5000.0, gain_db=12.0), sr)
    r = edit(path, [{"op": "shelf_high", "params": {"fc": 5000.0, "gain_db": -8.0}}])
    m = r["compare"]["metrics"]
    require(m["hf_db_4_10k"]["delta"] <= -4.0,
            "the shelf cut bought only %s dB of HF" % m["hf_db_4_10k"]["delta"])
    require(m["lufs"]["delta"] <= 0.0,
            "a cut made the file LOUDER (the level lane is not a colour lever): %s -> %s"
            % (m["lufs"]["before"], m["lufs"]["after"]))
    require(not blocking(r["compare"]["new_defects"]),
            "the shelf cut bought defects: %s" % r["compare"]["new_defects"])
    return ("HF 4-10k %s -> %s dB, centroid %s -> %s Hz, LUFS %s -> %s, peak %s -> %s"
            % (m["hf_db_4_10k"]["before"], m["hf_db_4_10k"]["after"],
               num(r["before"], "centroid_hz"), num(r["after"], "centroid_hz"),
               m["lufs"]["before"], m["lufs"]["after"],
               num(r["before"], "peak_dbfs"), num(r["after"], "peak_dbfs")))


def p_lever_law():
    """The law the kit paid for in a whole failed row: a DETUNE is a PITCH
    (pitch_shift, wsola: keeps length); rate_change is a LENGTH lever."""
    src = os.path.join(SUBJ, "amb_forest.wav")
    p1 = edit(src, [{"op": "pitch_shift", "params": {"st": -2.0, "method": "wsola"}}],
              out_name=work_path("pitch-shifted.wav"))
    p2 = edit(src, [{"op": "rate_change", "params": {"rate": 0.94}}],
              out_name=work_path("rate-changed.wav"))
    m1, m2 = p1["compare"]["metrics"], p2["compare"]["metrics"]
    require(p1["compare"]["same_length"],
            "pitch_shift moved the length: dur %s -> %s s"
            % (m1["dur_s"]["before"], m1["dur_s"]["after"]))
    require(m1["centroid_hz"]["delta"] < 0,
            "pitch_shift -2 st did not lower the pitch: centroid %s -> %s Hz"
            % (m1["centroid_hz"]["before"], m1["centroid_hz"]["after"]))
    require(not p2["compare"]["same_length"],
            "rate_change 0.94 kept the length (it is a speed lever: it cannot)")
    grow = 100.0 * (m2["dur_s"]["after"] / m2["dur_s"]["before"] - 1.0)
    require(grow > 4.0, "rate_change 0.94 moved the length only %s%%" % round(grow, 2))
    return ("pitch_shift: length kept, centroid %s -> %s Hz | rate_change: dur "
            "%s -> %s s (+%s%%), centroid %s -> %s Hz"
            % (m1["centroid_hz"]["before"], m1["centroid_hz"]["after"],
               m2["dur_s"]["before"], m2["dur_s"]["after"], round(grow, 1),
               m2["centroid_hz"]["before"], m2["centroid_hz"]["after"]))


def p_chain_evidence():
    """The lane's contract: every op in the chain answers with its own numbers,
    so a caller can see WHICH step did what (the ops table is measured for this)."""
    src = os.path.join(SUBJ, "sword_hit_monster.wav")
    ops = [{"op": "lowpass", "params": {"fc": 6000}},
           {"op": "highpass", "params": {"fc": 120}},
           {"op": "eq_peak", "params": {"fc": 3000, "gain_db": 2.0, "q": 1.0}},
           {"op": "declick", "params": {}},
           {"op": "mix_level", "params": {"target": -15.0, "ceiling_dbfs": CEIL}}]
    r = edit(src, ops, target_lufs=-15.0, out_name=work_path("chain-5op.wav"))
    require(len(r["ops"]) == len(ops), "the door reported %s steps for %s ops"
            % (len(r["ops"]), len(ops)))
    for i, s in enumerate(r["ops"]):
        for k in ("op", "after"):
            require(k in s, "step %d has no %s" % (i, k))
        for k in ("lufs", "centroid_hz", "peak_dbfs"):
            require(isinstance(s["after"].get(k), (int, float)),
                    "step %d (%s) has no measured %s" % (i, s["op"], k))
    require(r["compare"]["same_length"], "the chain moved the length (no length op in it)")
    require(r["compare"]["verdict_after"] in ("CLEAN", "WATCH"),
            "the chain ended at %s: %s" % (r["compare"]["verdict_after"],
                                           r["compare"]["new_defects"]))
    trail = " | ".join("%s:%s/%s" % (s["op"], s["after"]["lufs"], s["after"]["centroid_hz"])
                       for s in r["ops"])
    return "5 measured steps (op:LUFS/centroid) %s ; verdict %s" % (
        trail, r["compare"]["verdict_after"])


def p_length_fit():
    """The length edit, the owner's ask (the animation is 1.9 s, the asset is
    1.5 s): grow the DECAY, keep the ATTACK to the sample, land the asked length,
    and when the ask is past what this asset's decay can give, report the gap
    (`short_s`) instead of fabricating it. The report travels in `op_reports`."""
    src = os.path.join(SUBJ, "step_walk.wav")
    x, sr = kit.load(src)
    n = int(np.atleast_2d(x).shape[-1])
    tgt = kit.analyze(x, sr)["lufs"]
    r = edit(src, [{"op": "extend_tail", "params": {"add_s": 0.4}}],
             out_name=work_path("step_walk-longer.wav"))
    rep = rep_of(r, "extend_tail")
    for k in ("add_asked_s", "add_s", "split_s", "xf_ms", "max_add_s", "short_s",
              "capped", "refused"):
        require(k in rep, "extend_tail's report has no %s: %s" % (k, sorted(rep)))
    require(rep["refused"] is False,
            "extend_tail refused a fit it measured: %s" % rep.get("reason"))
    require(abs(rep["add_s"] - 0.4) <= 0.005,
            "the length edit landed %s s, not the asked 0.4 s" % rep["add_s"])
    require(rep["short_s"] == 0.0, "a fitting ask reported short_s %s" % rep["short_s"])
    y, _ysr = kit.load(r["out"])
    got = int(np.atleast_2d(y).shape[-1])
    want = n + int(round(0.4 * sr))
    require(abs(got - want) <= 2, "asked %d samples (the crossfade is folded into the "
                                  "factor), the file is %d" % (want, got))
    attack = int((rep["split_s"] - rep["xf_ms"] / 1000.0) * sr)
    d0 = float(np.max(np.abs(np.atleast_2d(x)[:, :attack] - np.atleast_2d(y)[:, :attack])))
    require(d0 <= 1e-4, "the attack moved: %d samples identical, max diff %s" % (attack, d0))
    m = r["compare"]["metrics"]
    require(not blocking(r["compare"]["new_defects"]),
            "the length edit bought defects: %s" % r["compare"]["new_defects"])
    require(r["compare"]["verdict_after"] == "CLEAN",
            "the length edit ended %s: %s" % (r["compare"]["verdict_after"],
                                              r["compare"]["new_defects"]))
    require(m["peak_dbfs"]["after"] <= m["peak_dbfs"]["before"] + 0.05,
            "the join raised the peak: %s -> %s dBFS (the join is equal GAIN)"
            % (m["peak_dbfs"]["before"], m["peak_dbfs"]["after"]))

    # a longer file is quieter (the same energy over more frames), so the CHAIN
    # ends at the ladder: the rung comes back, and the attack law is the OP's, not
    # the chain's (the gain moves every sample, which is why it is gated above)
    r3 = edit(src, [{"op": "extend_tail", "params": {"add_s": 0.4}},
                    {"op": "mix_level", "params": {"target": tgt, "ceiling_dbfs": CEIL}}],
              target_lufs=tgt, out_name=work_path("step_walk-longer-levelled.wav"))
    m3 = r3["compare"]["metrics"]
    require(abs(m3["lufs"]["after"] - tgt) <= 0.5,
            "the ladder did not put the rung back: %s -> %s LUFS (target %s)"
            % (m3["lufs"]["before"], m3["lufs"]["after"], tgt))
    require(m3["peak_dbfs"]["after"] <= CEIL + 1e-9,
            "the chain ended over the ceiling: %s dBFS" % m3["peak_dbfs"]["after"])
    require(not blocking(r3["compare"]["new_defects"]),
            "the chain bought defects: %s" % r3["compare"]["new_defects"])
    require(r3["compare"]["verdict_after"] == "CLEAN",
            "the chain ended %s: %s" % (r3["compare"]["verdict_after"],
                                        r3["compare"]["new_defects"]))
    fit = ("%d -> %d samples (ask %d), attack %d samples identical to %s, LUFS "
           "%s -> %s at the %s rung"
           % (n, got, want, attack, d0, m3["lufs"]["before"], m3["lufs"]["after"], tgt))

    # the cap is an honesty gate: 2 s is past this asset's decay (max_add_s), so
    # the answer must land SHORT and SAY so, never smear the step 20x
    r2 = edit(src, [{"op": "extend_tail", "params": {"add_s": 2.0}}],
              out_name=work_path("step_walk-past-the-cap.wav"))
    c2 = rep_of(r2, "extend_tail")
    n2 = int(np.atleast_2d(kit.load(r2["out"])[0]).shape[-1])
    require(c2["refused"] is False, "the file has a decay, so a refusal is wrong: %s"
            % c2.get("reason"))
    require(c2["max_add_s"] < 2.0, "the report claims %s s is reachable on a 0.5 s step"
            % c2["max_add_s"])
    require(c2["capped"] is True and c2["short_s"] > 0.0,
            "an unreachable ask was reported as delivered: %s" % {k: c2[k] for k in
                                                                  ("capped", "short_s", "add_s")})
    require(n < n2 < n + int(2.0 * sr),
            "the capped ask landed at %d samples (from %d, asked +%d)"
            % (n2, n, int(2.0 * sr)))
    require(not blocking(r2["compare"]["new_defects"]),
            "the capped ask bought defects: %s" % r2["compare"]["new_defects"])
    return ("%s | past the cap: max_add_s %s, landed +%s s, short_s %s reported"
            % (fit, c2["max_add_s"], c2["add_s"], c2["short_s"]))


def p_extend_refusal():
    """The other half of the cap law: a one-shot with NO decay to stretch gets
    REFUSED with a reason, unchanged. `sword_hit_monster` is the measured case -
    its 5 ms RMS peak sits at 0.5787 s of a 0.600 s file, so the "decay" is 24
    samples, and a WSOLA of 24 samples is one window plus the unplaced grid:
    digital silence (a `dropout` row at 74 ms). That file is re-rendered."""
    src = os.path.join(SUBJ, "sword_hit_monster.wav")
    x, sr = kit.load(src)
    n = int(np.atleast_2d(x).shape[-1])
    r = edit(src, [{"op": "extend_tail", "params": {"add_s": 1.2}}],
             out_name=work_path("sword-flat-clang.wav"))
    rep = rep_of(r, "extend_tail")
    require(rep["refused"] is True,
            "the door stretched a clang with no decay: %s" % {k: rep.get(k) for k in
                                                              ("add_s", "factor", "tail_s")})
    reason = str(rep.get("reason") or "")
    require("re-render" in reason and "ms" in reason,
            "a refusal without the reason it owes (the decay in ms, and the word "
            "re-render): %r" % reason)
    got = int(np.atleast_2d(kit.load(r["out"])[0]).shape[-1])
    require(got == n, "a refusal moved the length: %d -> %d samples" % (n, got))
    require(not blocking(r["compare"]["new_defects"]),
            "a refusal changed the audio: %s" % r["compare"]["new_defects"])
    return "refused in words (%s); file passed through at %d samples, verdict %s" % (
        reason, got, r["compare"]["verdict_after"])


def p_inpaint_heal():
    """The hole heals, and the heal is a CLAIM about material: filled from the
    neighbouring span, and from a SIBLING TAKE (`src`, sandboxed like `path`).
    The `dropout` row must be in `fixed_defects`, no new hard/soft row, the zeros
    must stop being zeros, and the join must not raise the peak (the equal-GAIN
    law: an equal-power crossfade of in-phase decays landed +0.85 dBFS)."""
    src = os.path.join(SUBJ, "step_walk.wav")
    x, sr = kit.load(src)
    sib = os.path.join(SUBJ, "step_walk_pair.wav")
    path, _x2, _ = inj("dropout-12ms.wav", inject_dropout(x, sr, 12.0, 0.2), sr)
    a0 = analyze(path)["analysis"]
    require("dropout" in kinds(a0["defects"]),
            "the injection did not fire the dropout law (zero_runs %s)" % a0["zero_runs"])
    spans = [[0.2, 0.2 + 0.012]]
    parts = []
    for mode, kw in (("neighbour", {}), ("take", {"src": sib})):
        params = {"spans": spans, "mode": mode}
        params.update(kw)
        r = edit(path, [{"op": "inpaint", "params": params}],
                 out_name=work_path("dropout-healed-%s.wav" % mode))
        rep = rep_of(r, "inpaint")
        ent = (rep.get("spans") or [{}])[0]
        require(ent.get("ok") is True, "%s fill reported no completed span: %s" % (mode, ent))
        require(ent.get("src_s") is not None, "%s fill did not name its source: %s" % (mode, ent))
        fixed = [tuple(p) for p in (r["compare"]["fixed_defects"] or [])]
        require(("dropout", "hard") in fixed,
                "the %s heal did not clear the row it claims: fixed %s" % (mode, fixed))
        require(not blocking(r["compare"]["new_defects"]),
                "the %s heal bought defects: %s" % (mode, r["compare"]["new_defects"]))
        require(r["compare"]["verdict_after"] == "CLEAN",
                "the %s heal ended %s: %s" % (mode, r["compare"]["verdict_after"],
                                             r["compare"]["new_defects"]))
        a1 = analyze(r["out"])["analysis"]
        require("dropout" not in kinds(a1["defects"]),
                "the row is gone from the compare but the file still reads it: %s"
                % a1["zero_runs"])
        require(a1["zero_runs"]["longest_ms"] < 3.0,
                "the hole is still silence: longest zero run %s ms" % a1["zero_runs"]["longest_ms"])
        m = r["compare"]["metrics"]
        require(m["peak_dbfs"]["after"] <= CEIL + 1e-9,
                "the join raised the peak over the ceiling: %s -> %s dBFS"
                % (m["peak_dbfs"]["before"], m["peak_dbfs"]["after"]))
        parts.append("%s: src %s s, fill %s dBFS, xf %s ms, zeros %s -> %s ms, peak kept %s"
                     % (mode, ent["src_s"], ent.get("fill_rms_dbfs"), ent.get("xf_ms"),
                        a0["zero_runs"]["longest_ms"], a1["zero_runs"]["longest_ms"],
                        m["peak_dbfs"]["after"]))
    return " | ".join(parts)


PROBES = [("clip -> declip+ladder", p_clip),
          ("click -> declick", p_click),
          ("dc -> highpass 20", p_dc),
          ("hum -> notch (honesty)", p_hum),
          ("loudness -> mix_level", p_loudness),
          ("hiss -> denoise (floor)", p_hiss),
          ("dropout -> honesty", p_dropout_honesty),
          ("dropout -> inpaint heal", p_inpaint_heal),
          ("colour repair + ladder", p_colour_repair),
          ("harsh -> shelf cut", p_harsh_colour),
          ("the lever law", p_lever_law),
          ("5-op chain evidence", p_chain_evidence),
          ("length fit + the cap", p_length_fit),
          ("the refusal law", p_extend_refusal)]


def main(argv=None):
    global URL
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=DEFAULT_URL)
    a = ap.parse_args(argv)
    URL = a.url.rstrip("/")
    h = rpc("initialize", {"protocolVersion": "2025-03-26", "capabilities": {},
                           "clientInfo": {"name": "verify_edit", "version": "1"}})
    si = (h.get("result") or {}).get("serverInfo") or {}
    print("== the P0.4 editing lane, through the door %s (%s %s) =="
          % (URL, si.get("name"), si.get("version")))
    print("   run %s: injected and repaired files land in %s\\%s" % (RUN, WORK, RUN))
    for tag, fn in PROBES:
        probe(tag, fn)
    print("== %d probes, %d FAIL (an op that cannot show its own improvement does not ship) =="
          % (len(PROBES), fails[0]))
    return fails[0]


if __name__ == "__main__":
    sys.exit(main())
