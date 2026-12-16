"""audio/gm_replay.py - rebuild one row of the A/B from the RAW takes an earlier run
left on disk, and gate the result. No engine, no VRAM, no minutes: the laws get
re-measured on material that already exists.

The layer lane keeps every take's raw render (the note above `gm_set.LAYER_KEYS`:
"a deterministic filter inside a ComfyUI graph is a graph that cannot be measured,
replayed, or gated"), so the whole chain after the GPU - the take reference, the
placement, the mix, the ladder, the loop crop, the gate - runs here in milliseconds.
That is the difference between fixing a law and guessing at one: run #1 of
2026-12-10 failed 62 of 96 candidates, and every band-law and shelf dose in this
file's history was chosen by a replay pass over the SAME raws, not by another
render.

Usage (venv python, offline):

  python gm_replay.py --evidence C:\\forge\\logs\\gm_ab-<stamp>.json --row step_walk
  python gm_replay.py --evidence ... --row sword_block --arm C --seed 21011
  python gm_replay.py --evidence ... --row step_walk --patch patch.json --wav out.wav
  python gm_replay.py --evidence ... --failed            # every failed candidate

`--patch` is a JSON dict merged into the ROW: scalars replace the row's knobs
(`band_frac_min`, `centroid_min`, `layer_ref_max_gain_db`, ...), and `layers` /
`events` lists merge BY TAKE NAME, so `{"layers": [{"name": "click", "ops": [...]}]}`
changes one take's chain. The take whose raw is replayed is the newest file the run
wrote for it (`<folder>/*.<name>_<index>.flac`), which is the render the run gated.
"""

import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gm_set  # noqa: E402
import kit  # noqa: E402

AB_OUT = r"C:\forge\ComfyUI\output\gm_ab"


def patch_row(row, patch):
    """Apply a replay patch to a COPY of the row: scalars overwrite the row's knobs,
    `layers` / `events` lists merge BY TAKE NAME (in the row's own order). Never
    mutates the spec - a replay must not rewrite the law the shipped set is gated
    on, it proposes one for a human to put in the JSON."""
    out = dict(row)
    for k, v in (patch or {}).items():
        if k in ("layers", "events"):
            base = [dict(l) for l in (row.get(k) or [])]
            byn = dict((l.get("name"), l) for l in base)
            for add in v:
                tgt = byn.get(add.get("name"))
                if tgt is None:
                    base.append(dict(add))
                    byn[add.get("name")] = base[-1]
                else:
                    tgt.update(dict((kk, vv) for kk, vv in add.items() if kk != "name"))
            out[k] = base
        else:
            out[k] = v
    return out


def find_raw(folder, row, layer, index, stem=None):
    """The newest raw take the run wrote for this layer (`*.<name>_<index>.flac`).

    `stem` is the file name the render used, for the rows whose raw is a FILE next
    to the take folders (a single-take row: `<row>-<seed>_00001.flac`)."""
    name = stem or layer.get("name") or ("l%d" % index)
    hits = sorted(glob.glob(os.path.join(folder, "*.%s_*.flac" % name)),
                  key=os.path.getmtime)
    if not hits:
        hits = sorted(glob.glob(os.path.join(folder, "*%s*.flac" % name)),
                      key=os.path.getmtime)
    return hits[-1] if hits else None


def gate_line(c):
    """One line per failed gate: the law, the measurement, the requirement."""
    return "  FAIL %-46s %-42s REQ %s" % (c["name"][:46], str(c["measured"])[:42],
                                          str(c["req"])[:88])


def replay(spec, row, arm, seed, a, out_dir, patched=False):
    """One (row, arm, seed) from raws on disk -> (record, gate list)."""
    rid = row["id"]
    sr_out = int(spec["contract"]["samplerate"])
    loops = bool(row.get("loop"))
    ask = float(row["seconds"])
    cropped = not loops
    layered = bool(row.get("layers"))
    # the engine's SaveAudio prefix: a layered row writes its takes into
    # `<out>/<arm>/<row>-<seed>/`, a single-take row writes ONE file into
    # `<out>/<arm>/<row>-<seed>_00001.flac` (gm_set.render passes the prefix and the
    # row id as the file name, and ComfyUI appends the queue index).
    folder = os.path.join(a.out, arm, "%s-%d" % (rid, seed)) if layered else os.path.join(a.out, arm)
    rec = {"id": rid, "arm": arm, "seed": seed, "kind": row["kind"],
           "loops": loops, "layered": layered, "folder": folder,
           "asked_s": ask, "cropped": cropped, "patched": bool(patched)}
    parts, ev_parts, raw = None, None, None
    raw_sr = sr_out
    if layered:
        parts, _pm = gm_set.load_parts(row, spec,
                                       [find_raw(folder, row, l, i)
                                        for i, l in enumerate(row.get("layers") or [])],
                                       key="layers")
        if row.get("events"):
            ev_parts, _em = gm_set.load_parts(row, spec,
                                              [find_raw(folder, row, l, i)
                                               for i, l in enumerate(row.get("events") or [])],
                                              key="events")
    elif a.raw:
        path = find_raw(folder, row, {"name": rid}, 0, stem="%s-%d" % (rid, seed))
        if not path:
            rec["failures"], rec["verdict"] = ["no raw render on disk"], "NO RAW"
            return rec, []
        raw, raw_sr = kit.load(path)
        rec["raw_render"] = path
    else:
        rec["failures"], rec["verdict"] = ["row is not layered: replay the raw render"], "SKIP"
        return rec, []
    raws = [p.get("raw") for p in (parts or []) + (ev_parts or []) if p.get("raw")]
    x, target, sr_done, srep = gm_set.style(row, spec, raw, raw_sr,
                                            target_s=(None if loops else ask),
                                            sr_out=sr_out, layers=parts, events=ev_parts,
                                            seed=seed)
    out = os.path.join(out_dir, arm, "%s-%d" % (rid, seed), "%s.wav" % rid)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    kit.save(out, x, sr=sr_done, rate=sr_out)
    final, fsr = kit.load(out)
    checks, fails, m = gm_set.gate(row, spec, final, fsr, target,
                                   cropped=cropped, srep=srep)
    rec["out"] = {"path": out, "bytes": os.path.getsize(out), "sr": fsr}
    rec["raw"] = {"paths": raws, "n": len(raws)}
    rec["style"] = srep
    rec["measured"] = m
    rec["gates"] = [{"name": n, "measured": v, "req": r, "pass": ok}
                    for n, v, r, ok in checks]
    # the failure string carries the MEASUREMENT, not just the law's name: run #1's
    # table read "band shape: 'upper' energy over the floor" for 23 candidates and
    # said nothing about whether the material was 2% or 90% of the way there.
    rec["failures"] = ["%s | %s" % (n, v) for n, v, r, ok in checks if not ok]
    rec["verdict"] = "PASS" if not fails else "FAIL"
    return rec, rec["gates"]


AB_SPEC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gm_ab.json")


def main():
    ap = argparse.ArgumentParser(description="rebuild and gate an A/B row from its raws")
    ap.add_argument("--evidence", required=True)
    ap.add_argument("--spec", default=AB_SPEC)
    ap.add_argument("--out", default=AB_OUT)
    ap.add_argument("--row", default=None)
    ap.add_argument("--arm", default=None, help="arm of the run to replay (default: first)")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--patch", default=None, help="JSON row patch (see the module docstring)")
    ap.add_argument("--wav", default=None, help="also copy the replayed WAV here")
    ap.add_argument("--failed", action="store_true",
                    help="replay every candidate the run failed (needs no --row)")
    ap.add_argument("--raw", action="store_true", help="allow single-take rows")
    ap.add_argument("--json", default=None, help="write the replay evidence here")
    a = ap.parse_args()

    spec = json.load(open(a.spec, encoding="utf-8"))
    by_id = {r["id"]: r for r in spec["kinds"]}
    ev = json.load(open(a.evidence, encoding="utf-8"))
    patch = json.load(open(a.patch, encoding="utf-8")) if a.patch else {}
    cands = ev["candidates"]
    if a.failed:
        todo = [(c["id"], c["arm"], c["seed"]) for c in cands if c["verdict"] != "PASS"]
    else:
        row = by_id.get(a.row)
        if row is None:
            print("no row %r in %s" % (a.row, a.spec))
            return 2
        todo = [(a.row, a.arm or cands[0]["arm"],
                 a.seed if a.seed is not None else cands[0]["seed"])]
    out_dir = os.path.join(a.out, "replay")
    rows_patch = patch.get("rows") or {}
    recs, bad = [], 0
    for rid, arm, seed in todo:
        rp = rows_patch.get(rid) or (patch if (rid == a.row and "rows" not in patch) else {})
        row = patch_row(by_id[rid], rp)
        try:
            rec, checks = replay(spec, row, arm, seed, a, out_dir, patched=bool(rp))
        except (ValueError, RuntimeError) as exc:
            rec, checks = {"id": rid, "arm": arm, "seed": seed, "verdict": "REFUSED",
                           "failures": ["%s" % exc]}, []
        recs.append(rec)
        m = (rec.get("measured") or {}).get("analysis") or {}
        print("%-20s %s s%s %-8s lufs %s cent %s cpp %s peak %s  %s" % (
            rid, arm, seed, rec["verdict"], m.get("lufs"), m.get("centroid_hz"),
            m.get("cpp"), m.get("peak_dbfs"), "; ".join(rec.get("failures") or [])[:120]))
        for c in checks:
            if not c["pass"]:
                print(gate_line(c))
        if a.wav and rec.get("out"):
            w, wsr = kit.load(rec["out"]["path"])
            kit.save(a.wav, w, sr=wsr)
    if a.json:
        with open(a.json, "w") as fh:
            json.dump({"spec": a.spec, "evidence": a.evidence, "patch": patch,
                       "candidates": recs}, fh, indent=1, default=str)
    bad += sum(1 for r in recs if r["verdict"] not in ("PASS", "SKIP", "NO RAW"))
    print("%d replays, %d not PASS, 0 GPU seconds" % (len(recs), sum(
        1 for r in recs if r["verdict"] != "PASS")))
    return 0 if bad == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
