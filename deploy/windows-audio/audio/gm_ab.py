"""P0.3e: the model/chain A/B harness (audio/gm_ab.py).

The owner's ears of 2026-12-09 produced RECIPES (a crunch plus a grunt 0.5 s later, a
clang plus a wood thunk, a wind bed with a bird at random intervals, a tavern of three
far murmurs) and COLOUR VERDICTS (the forest is a cicada invasion, the tavern sounds
like kids with instruments, the steps are inaudible, the sword needs a sharp but
dampened clang). A single 8-step render cannot answer a recipe, and a taste verdict
cannot be settled by an argument - so this harness renders the same recipes through
three arms and reports the MEASUREMENTS:

  A  stable_audio_3_small_sfx   lcm/simple/8/cfg1     the shipped lane (the control)
  B  stable_audio_3_medium      euler/normal/20/cfg4  the bigger model
  C  stable_audio_3_small_sfx   euler/normal/20/cfg4  the sampler, alone

B-C is the model's contribution; A-C is the sampler's. (Measured on 2026-12-09 in
temp/probe_medium.txt: at euler/20/cfg4 medium writes a forest bed at -27.49 LUFS
against small-sfx's -31.89 and a sword hit at -18.13 against -20.83, and at the shipped
lcm/8/cfg1 medium lands ON the 0.00 dBFS rail where small-sfx sits at -4.47. So the
model and the sampler have to be moved together, which is why there are three arms.)

Why the harness exists at all: the set's loudness purchase (peak_gain_db + crest_gain_db
in the lane's own report) is 15-27 dB on four rows, and the lane's WATCH line says out
loud that such a row is "a row whose RENDER is too quiet, and the answer is a louder
generation (the model/seed A/B), never a hotter gain". This is that A/B.

THE LAW IT RUNS ON: every row goes through the SAME code as the shipped set -
gm_set.render_layers (the layer lane: per-take onset alignment, per-take op chain, per-
take room or ISO air), gm_set.style (the mix, the row's room, the loop period law, the
events on the closed loop, kit.mix_level) and gm_set.gate (the ladder, the anti-crackle
laws, the analysis rows, the audibility law, the band laws). Nothing is re-implemented
here: the harness adds ARMS, SEEDS, EVIDENCE, and a RANKING.

THE RANKING IS MEASURED, NOT TASTED. Cost, lowest first:

    100 x hard defects + 40 x soft defects + 25 x colour-law failures
    + 25 x layer-law failures + 10 x peak-limited + (peak_gain_db + crest_gain_db)

Hard/soft defects are kit.analyze's rows on the contract file (clipping, true peak,
click, dropout, silence / dc, hum, sagging, loop wrap, truncated end). Colour-law
failures are the rows the owner's words became (band ceilings and floors, flatness,
cpp, rt60, centroid). Layer-law failures are the audibility and off-the-rail gates.
The loudness purchase is the last term, and it is the only term the A/B is about -
which is why it is reported in its own column and printed as the headline, not buried.

A candidate is only PREFERRED over arm A when its cost is lower by --margin (default
25, one failure class), so a 0.4 dB loudness gain with a soft defect does not win.

VRAM law: the engine is held warm inside a row (the row's takes are one session),
POST /free at every ARM SWITCH, and the arms run A, C, B so the 8795 MiB model loads
last - the switch into it is the only heavy swap in the batch. `max_render_s` per arm
caps the loop beds: 16 s is safe on the small model (measured 10778 MiB of 11264 at
14 s), 12 s is the safe ask on the medium one.

A long run writes its JSON evidence BEFORE printing and flushes: a PowerShell pipe
buffers everything to the end, which looks like a hang.

Usage (run with the forge venv):
  C:\\forge\\venv\\Scripts\\python.exe C:\\forge\\kit\\audio\\gm_ab.py --dry-run
  C:\\forge\\venv\\Scripts\\python.exe C:\\forge\\kit\\audio\\gm_ab.py --arms A C --only amb_forest
  C:\\forge\\venv\\Scripts\\python.exe C:\\forge\\kit\\audio\\gm_ab.py --seeds 2
"""
import argparse
import json
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import gm_set                                              # noqa: E402  (the runner)
import kit                                                 # noqa: E402  (the DSP kit)

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
SPEC_PATH = os.path.join(KIT_DIR, "gm_ab.json")
OUT_DIR = r"C:\forge\ComfyUI\output\gm_ab"
LOG_DIR = r"C:\forge\logs"
COLOUR_PREFIXES = ("band shape", "spectral shape", "pitch strength", "the tail")
LAYER_PREFIXES = ("the layers", "the events")


def arm_engine(spec, arm_name, arm):
    """The row engine for one arm: the spec's engine, with the arm's knobs on it.

    `spine` and `negative` stay the spec's: the A/B's axis is the model and the
    sampler, and a prompt that changes with the arm measures two things at once."""
    eng = dict(spec["engine"])
    eng["spine"] = spec["style_spine"]
    eng["negative"] = spec["negative_default"]
    for k in ("ckpt", "steps", "cfg", "sampler", "scheduler"):
        if k in arm:
            eng[k] = arm[k]
    return eng


def score_of(rec):
    """The measured cost of one candidate, lowest first, with its parts kept visible.

    Every term is a gate the row already has; none of them is an opinion. The purchase
    term is in dB (the lane's own peak_gain_db + crest_gain_db), so a candidate that
    renders LOUDER pays less, and the row's colour/defect failures dominate it."""
    m = rec.get("measured") or {}
    s = m.get("analysis_summary") or {}
    lrep = (rec.get("style") or {}).get("loudness") or {}
    hard = len(s.get("hard") or [])
    soft = len(s.get("soft") or [])
    names = [g["name"] for g in rec.get("gates") or [] if not g["pass"]]
    colour = [n for n in names if n.startswith(COLOUR_PREFIXES)]
    layers = [n for n in names if n.startswith(LAYER_PREFIXES)]
    peak_limited = bool((m.get("peak_dbfs") or -99) >= -1.15)
    purchase = round(float(lrep.get("peak_gain_db", 0.0)) + float(lrep.get("crest_gain_db", 0.0)), 2)
    return {"cost": round(100.0 * hard + 40.0 * soft + 25.0 * len(colour)
                          + 25.0 * len(layers) + (10.0 if peak_limited else 0.0)
                          + purchase, 2),
            "hard": hard, "soft": soft, "colour": colour, "layer_law": layers,
            "fails": names, "peak_limited": peak_limited, "purchase_db": purchase,
            "raw_lufs": (rec.get("raw") or {}).get("lufs_mean"),
            "lufs": m.get("lufs"), "peak_dbfs": m.get("peak_dbfs"),
            "centroid_hz": m.get("centroid_hz"), "flatness": (m.get("analysis") or {}).get(
                "band", {}).get("flatness"),
            "cpp": m.get("cpp"), "rt60_s": m.get("rt60_s"),
            "min_rise_db": (rec.get("style") or {}).get("layers", {}).get("min_rise_db"),
            "wall_s": (rec.get("render") or {}).get("wall_s")}


def refused(rec, exc, stage):
    """A candidate the RENDER made unusable: recorded, scored, and the run CONTINUES.

    Cost is one hard gate (100.0), so a refused render can never be PREFERRED and never
    wins a row; `raw_lufs` is carried so the table shows how quiet the render was. The
    law behind most of these is the kit's own: "a take this quiet is a failed render,
    and the answer is a louder generation, never a hotter gain" (kit.match_takes, the
    take reference's cap). The A/B's job is to MEASURE the model/chain/seed axes, and a
    model that answers a bed prompt at -59 LUFS is a finding the table has to print.
    """
    rec["render"] = dict(rec.get("render") or {}, status=str(exc))
    rec["failures"] = ["%s: %s" % (stage, exc)]
    rec["verdict"] = "FAIL"
    rec["score"] = {"cost": 100.0, "hard": 1, "soft": 0, "colour": [], "layer_law": [],
                    "fails": ["%s: refused render" % stage], "peak_limited": False,
                    "purchase_db": None,
                    "raw_lufs": (rec.get("raw") or {}).get("lufs_mean"),
                    "lufs": None, "peak_dbfs": None, "centroid_hz": None,
                    "flatness": None, "cpp": None, "rt60_s": None, "min_rise_db": None,
                    "wall_s": (rec.get("render") or {}).get("wall_s"),
                    "reason": "%s refused the render" % stage}
    return rec


def run_candidate(eng, spec, row, seed, arm, out_dir, a):
    """One (row, arm, seed): render the takes, style, gate, save. Returns the record."""
    sr_out = int(spec["contract"]["samplerate"])
    loops = bool(row.get("loop"))
    ask = float(row["seconds"])
    rid = row["id"]
    prefix = "gm_ab/%s/%s-%d" % (arm, rid, seed)
    max_rs = (spec["arms"][arm] or {}).get("max_render_s")
    render_s = ask if loops else max(a.min_render, min(ask * a.render_mult, 120.0))
    if loops and max_rs:
        render_s = min(render_s, float(max_rs))
    cropped = (not loops) and render_s > ask
    layered = bool(row.get("layers"))
    rec = {"id": rid, "arm": arm, "kind": row["kind"], "title": row["title"],
           "room": row["room"], "asked_s": ask, "render_s": render_s,
           "max_render_s": max_rs, "cropped": cropped, "seed": seed, "loops": loops,
           "layered": layered}
    parts, ev_parts, raw, raw_sr, raws = None, None, None, sr_out, []
    try:
        if layered:
            parts, lmetas = gm_set.render_layers(eng, row, spec, seed, a.timeout,
                                                 key="layers", prefix=prefix,
                                                 max_render_s=max_rs)
            rec["layer_renders"] = lmetas
        elif row.get("render_s"):
            path, meta = gm_set.render(eng, row, float(row["render_s"]), seed, a.timeout,
                                       prefix=prefix)
            rec["render"] = meta
            if path is None:
                rec["failures"], rec["verdict"] = ["render: %s" % meta.get("status")], "FAIL"
                return rec
            raw, raw_sr = kit.load(path)
            raws = [path]
        else:
            path, meta = gm_set.render(eng, row, render_s, seed, a.timeout, prefix=prefix)
            rec["render"] = meta
            if path is None:
                rec["failures"], rec["verdict"] = ["render: %s" % meta.get("status")], "FAIL"
                return rec
            raw, raw_sr = kit.load(path)
            raws = [path]
        for p in parts or []:
            raws.append(p.get("raw"))
        if row.get("events"):
            ev_parts, emetas = gm_set.render_layers(eng, row, spec, seed, a.timeout,
                                                   key="events", prefix=prefix,
                                                   max_render_s=max_rs)
            rec["event_renders"] = emetas
            for p in ev_parts or []:
                raws.append(p.get("raw"))
    except (RuntimeError, ValueError) as exc:
        # ONE CANDIDATE NEVER KILLS THE RUN. A layer render that dies (engine error) and
        # a take the REFUSAL law rejects (kit.match_takes: a take needing more than
        # `max_gain_db` to sit on the reference is a failed render) are the A/B's
        # evidence, not its end: measured on the 2026-12-09 smoke, murmur_a arrived at
        # -59.22 LUFS (peak -34.91, +29.22 dB needed against a 24.0 cap) and the whole
        # run died on the ValueError. Scored as a hard failure (cost 100), the candidate
        # ranks last, the run keeps going, and the row's evidence says WHY.
        return refused(rec, exc, "layer render")

    # the loudness the RENDER brought, measured on the raws: this is the A/B's headline
    # number, independent of what the lane later did to it.
    raw_lufs = []
    for path in raws:
        try:
            x, sr = kit.load(path)
            raw_lufs.append(round(kit.lufs(x, sr), 2))
        except Exception:                                          # noqa: BLE001
            pass
    rec["raw"] = {"paths": raws, "n": len(raws), "lufs": raw_lufs,
                  "lufs_mean": (round(sum(raw_lufs) / len(raw_lufs), 2) if raw_lufs else None),
                  "lufs_min": (min(raw_lufs) if raw_lufs else None),
                  "sr": raw_sr, "layered": layered}

    try:
        x, target, sr_done, srep = gm_set.style(row, spec, raw, raw_sr,
                                                target_s=(None if loops else ask),
                                                sr_out=sr_out, layers=parts, events=ev_parts,
                                                seed=seed)
    except ValueError as exc:
        # the bed's own reference (style -> reference_bed) refuses a render too quiet to
        # bring to the reference: a scored finding, not the end of the run.
        return refused(rec, exc, "style")
    out = os.path.join(out_dir, arm, "s%d" % seed, "%s.wav" % rid)
    os.makedirs(os.path.dirname(out), exist_ok=True)
    kit.save(out, x, sr=sr_done, rate=sr_out)
    final, fsr = kit.load(out)
    checks, fails, m = gm_set.gate(row, spec, final, fsr, target, cropped=cropped, srep=srep)
    rec["out"] = {"path": out, "bytes": os.path.getsize(out), "sr": fsr,
                  "ch": gm_set.np2d(final), "lufs_target": target}
    rec["style"] = srep
    rec["measured"] = m
    rec["gates"] = [{"name": n, "measured": v, "req": r, "pass": ok}
                    for n, v, r, ok in checks]
    rec["failures"] = fails
    rec["verdict"] = "PASS" if not fails else "FAIL"
    rec["score"] = score_of(rec)
    return rec


def main():
    ap = argparse.ArgumentParser(description="the P0.3e model/chain A/B over the owner's recipes")
    ap.add_argument("--spec", default=SPEC_PATH)
    ap.add_argument("--out", default=OUT_DIR)
    ap.add_argument("--evidence", default="")
    ap.add_argument("--arms", nargs="*", default=None, help="arm names (default: all, in spec order)")
    ap.add_argument("--only", nargs="*", default=None, help="row ids")
    ap.add_argument("--kinds", nargs="*", default=None, help="game kinds")
    ap.add_argument("--seeds", type=int, default=2, help="seeds per arm (the seed axis, for the "
                                                        "spread a single seed cannot show)")
    ap.add_argument("--seed", type=int, default=21000)
    ap.add_argument("--seed-step", type=int, default=1000, help="seed advance per seed index")
    ap.add_argument("--margin", type=float, default=25.0,
                    help="cost a candidate must beat arm A's by to be PREFERRED")
    ap.add_argument("--timeout", type=float, default=420.0)
    ap.add_argument("--min-render", type=float, default=1.2)
    ap.add_argument("--render-mult", type=float, default=2.0)
    ap.add_argument("--sample-hz", type=float, default=0.25)
    ap.add_argument("--free-each", action="store_true",
                    help="POST /free after every candidate (the door's per-job law; the "
                         "default holds the engine warm inside a row and frees at each "
                         "arm switch)")
    ap.add_argument("--no-free", action="store_true", help="leave the engine loaded at the end")
    ap.add_argument("--dry-run", action="store_true", help="validate the spec, no render")
    a = ap.parse_args()

    with open(a.spec, "r") as fh:
        spec = json.load(fh)
    problems, per_kind, missing = gm_set.validate(spec)
    rows = [r for r in spec["kinds"]
            if (a.only is None or r["id"] in a.only)
            and (a.kinds is None or r["kind"] in a.kinds)]
    arms = a.arms or list(spec["arms"])
    # one render per take, and one for a row with no takes: the batch's real cost is
    # renders, not rows, which is what the budget has to be measured against
    n_takes = sum((len(r.get("layers") or []) + len(r.get("events") or []) or 1) for r in rows)

    if a.dry_run:
        print("spec: %d rows, kinds %s" % (len(rows), json.dumps(per_kind, sort_keys=True)), flush=True)
        print("arms: %s" % ", ".join("%s=%s %s/%s/%s/cfg%s%s" % (
            k, spec["arms"][k].get("ckpt", "?").replace(".safetensors", ""),
            spec["arms"][k].get("sampler"), spec["arms"][k].get("scheduler"),
            spec["arms"][k].get("steps"), spec["arms"][k].get("cfg"),
            (" max_render_s %s" % spec["arms"][k]["max_render_s"])
            if spec["arms"][k].get("max_render_s") else "") for k in arms), flush=True)
        for p in problems:
            print("SPEC PROBLEM: %s" % p, flush=True)
        for r in rows:
            print("  %-20s takes %d  %s" % (
                r["id"], (len(r.get("layers") or []) + len(r.get("events") or []) or 1),
                ", ".join(l.get("name", "?") for l in (r.get("layers") or [])
                          + (r.get("events") or [])) or "single take"), flush=True)
        print("plan: %d rows x %d arms x %d seeds = %d candidates, %d renders, %d WAVs "
              "(%d audition copies + %d best)" % (
                  len(rows), len(arms), a.seeds, len(rows) * len(arms) * a.seeds,
                  n_takes * len(arms) * a.seeds, len(rows) * len(arms) * a.seeds,
                  len(rows) * len(arms) * a.seeds, len(rows)), flush=True)
        print("dry run: %d spec problems -> %s" % (len(problems), "PASS" if not problems else "FAIL"),
              flush=True)
        return 0 if not problems else 1

    os.makedirs(a.out, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    ev_path = a.evidence or os.path.join(LOG_DIR, "gm_ab-%s.json" % stamp)
    pre_free = gm_set.vram_free_mib()
    sampler = gm_set.PeakSampler(hz=max(0.05, float(a.sample_hz)))
    sampler.start()

    cands, t_batch = [], time.time()
    for arm in arms:
        eng = arm_engine(spec, arm, spec["arms"][arm])
        print("== arm %s: %s" % (arm, spec["arms"][arm].get("label", arm)), flush=True)
        free_msg = gm_set.free_engine()
        for si in range(a.seeds):
            seed0 = a.seed + si * a.seed_step
            for ri, row in enumerate(rows):
                seed = seed0 + ri
                rec = run_candidate(eng, spec, row, seed, arm, a.out, a)
                rec["seed_index"] = si
                cands.append(rec)
                sc = rec.get("score") or {}
                if rec["verdict"] != "FAIL":
                    print("%-20s %s s%-2d %-6s cost %7s  raw %s  lufs %6.2f peak %6.2f "
                          "cent %5s flat %s cpp %s rt60 %s rise %s  purchase %s  hard %s soft %s "
                          "colour %s layer %s  %ss" % (
                              row["id"], arm, si, rec["verdict"], sc.get("cost"),
                              ("" if sc.get("raw_lufs") is None else "%6.2f" % sc["raw_lufs"]),
                              sc.get("lufs"), sc.get("peak_dbfs"), sc.get("centroid_hz"),
                              sc.get("flatness"), sc.get("cpp"), sc.get("rt60_s"),
                              sc.get("min_rise_db"), sc.get("purchase_db"), sc.get("hard"),
                              sc.get("soft"), len(sc.get("colour") or []),
                              len(sc.get("layer_law") or []),
                              (rec.get("render") or {}).get("wall_s", "-")), flush=True)
                else:
                    print("%-20s %s s%-2d FAIL  %s" % (row["id"], arm, si,
                                                       "; ".join(rec["failures"])[:200]), flush=True)
                if a.free_each:
                    gm_set.free_engine()
    wall = round(time.time() - t_batch, 1)
    sampler.stop.set()
    sampler.join(timeout=6)
    free_msg = "skipped (--no-free)" if a.no_free else gm_set.free_engine()
    post_free = gm_set.vram_free_mib()

    # ---- the per-row ranking: the arm's job is to move the row's numbers, so the
    # table is per row (a global mean would hide that the medium wins the beds and
    # loses the short one-shots).
    by_row = {}
    for c in cands:
        by_row.setdefault(c["id"], []).append(c)
    ranking, audition = [], os.path.join(a.out, "audition")
    os.makedirs(audition, exist_ok=True)
    best_dir = os.path.join(a.out, "best")
    os.makedirs(best_dir, exist_ok=True)
    for rid, group in sorted(by_row.items()):
        scored = [c for c in group if c["verdict"] != "FAIL" and c.get("score")]
        base = [c for c in scored if c["arm"] == arms[0]]
        base_cost = min([c["score"]["cost"] for c in base]) if base else None
        if scored:
            scored.sort(key=lambda c: (c["score"]["cost"], c["arm"], c["seed_index"]))
        for c in group:
            src = (c.get("out") or {}).get("path")
            if src and os.path.exists(src):
                shutil.copyfile(src, os.path.join(
                    audition, "%s__%s-s%d.wav" % (rid, c["arm"], c.get("seed_index", 0))))
        win = scored[0] if scored else None
        if win:
            shutil.copyfile(win["out"]["path"], os.path.join(
                best_dir, "%s__%s-s%d.wav" % (rid, win["arm"], win.get("seed_index", 0))))
        beats = [c for c in scored if c["arm"] != arms[0] and base_cost is not None
                 and c["score"]["cost"] <= base_cost - float(a.margin)]
        ranking.append({
            "id": rid,
            "winner": (None if win is None else {
                "arm": win["arm"], "seed_index": win.get("seed_index"), "seed": win["seed"],
                "cost": win["score"]["cost"], "purchase_db": win["score"]["purchase_db"],
                "raw_lufs": win["score"]["raw_lufs"], "lufs": win["score"]["lufs"],
                "peak_dbfs": win["score"]["peak_dbfs"], "centroid_hz": win["score"]["centroid_hz"],
                "out": win["out"]["path"]}),
            "baseline_cost": base_cost,
            "preferred_arms": sorted(set(c["arm"] for c in beats)),
            "candidates": [{"arm": c["arm"], "seed_index": c.get("seed_index"),
                            "verdict": c["verdict"],
                            "cost": (c.get("score") or {}).get("cost"),
                            "purchase_db": (c.get("score") or {}).get("purchase_db"),
                            "raw_lufs": (c.get("score") or {}).get("raw_lufs"),
                            "lufs": (c.get("score") or {}).get("lufs"),
                            "peak_dbfs": (c.get("score") or {}).get("peak_dbfs"),
                            "centroid_hz": (c.get("score") or {}).get("centroid_hz"),
                            "flatness": (c.get("score") or {}).get("flatness"),
                            "cpp": (c.get("score") or {}).get("cpp"),
                            "hard": (c.get("score") or {}).get("hard"),
                            "soft": (c.get("score") or {}).get("soft"),
                            "colour_fails": (c.get("score") or {}).get("colour"),
                            "layer_fails": (c.get("score") or {}).get("layer_law"),
                            "fails": (c.get("score") or {}).get("fails")}
                           for c in sorted(group, key=lambda q: (q["arm"], q.get("seed_index", 0)))]})

    arm_stats = {}
    for arm in arms:
        g = [c for c in cands if c["arm"] == arm]
        ok = [c for c in g if c["verdict"] == "PASS" and c.get("score")]
        arm_stats[arm] = {
            "label": spec["arms"][arm].get("label", arm),
            "candidates": len(g), "pass": len(ok),
            "wall_s_mean": (round(sum(float((c.get("render") or {}).get("wall_s") or 0.0)
                                      for c in g) / len(g), 2) if g else None),
            "raw_lufs_mean": (round(sum(c["score"]["raw_lufs"] for c in ok
                                        if c["score"]["raw_lufs"] is not None)
                                    / max(1, sum(1 for c in ok
                                                  if c["score"]["raw_lufs"] is not None)), 2)),
            "purchase_db_mean": (round(sum(c["score"]["purchase_db"] for c in ok) / len(ok), 2)
                                 if ok else None),
            "purchase_db_p50": (sorted(c["score"]["purchase_db"] for c in ok)[len(ok) // 2]
                                if ok else None),
            "hard_total": sum(c["score"]["hard"] for c in ok),
            "soft_total": sum(c["score"]["soft"] for c in ok),
            "colour_fails_total": sum(len(c["score"]["colour"]) for c in ok),
            "layer_fails_total": sum(len(c["score"]["layer_law"]) for c in ok),
            "peak_limited": sum(1 for c in ok if c["score"]["peak_limited"]),
            "wins": sum(1 for r in ranking if (r["winner"] or {}).get("arm") == arm)}

    head = {"spec": a.spec, "arms": {k: spec["arms"][k] for k in arms},
            "rows": len(rows), "seeds": a.seeds, "candidates": len(cands),
            "failed": sum(1 for c in cands if c["verdict"] != "PASS"),
            "margin": a.margin, "wall_s": wall,
            "peak_vram_mib": sampler.peak_mib(), "vram_free_mib_before": pre_free,
            "vram_free_mib_after_free": post_free, "free": free_msg,
            "out": a.out, "audition": audition, "best": best_dir,
            "spec_problems": problems, "kinds": per_kind,
            "ranking_law": ("cost = 100*hard + 40*soft + 25*colour_fails + 25*layer_fails "
                            "+ 10*peak_limited + (peak_gain_db + crest_gain_db); a candidate "
                            "is PREFERRED over the baseline arm only when its cost is lower "
                            "by the margin (%s), so loudness never wins against a defect"
                            % a.margin),
            "contract": spec["contract"]}
    with open(ev_path, "w") as fh:
        json.dump({"head": head, "ranking": ranking, "arm_stats": arm_stats,
                   "candidates": cands}, fh, indent=2, sort_keys=True)

    print("=" * 132, flush=True)
    for arm in arms:
        s = arm_stats[arm]
        print("ARM %-2s %-38s cand %3d pass %3d wins %2d  raw LUFS %7s  purchase p50 %6s  "
              "hard %3d soft %3d colour %3d layer %3d  wall %s" % (
                  arm, s["label"][:38], s["candidates"], s["pass"], s["wins"],
                  s["raw_lufs_mean"], s["purchase_db_p50"], s["hard_total"], s["soft_total"],
                  s["colour_fails_total"], s["layer_fails_total"], s["wall_s_mean"]), flush=True)
    print("-" * 132, flush=True)
    for r in ranking:
        w = r["winner"]
        print("%-20s best %s  cost %s  purchase %s  raw %s  lufs %s  beat %s by >%s: %s" % (
            r["id"], (w or {}).get("arm", "NO CANDIDATE"), (w or {}).get("cost"),
            (w or {}).get("purchase_db"), (w or {}).get("raw_lufs"), (w or {}).get("lufs"),
            arms[0], a.margin, ", ".join(r["preferred_arms"]) or "nothing (the shipped arm wins)"),
            flush=True)
        for c in r["candidates"]:
            print("      %s s%d %-5s cost %7s raw %6s purchase %6s lufs %6s peak %6s cent %5s "
                  "flat %7s cpp %5s hard %s soft %s colour %s layer %s%s" % (
                      c["arm"], c["seed_index"], c["verdict"], c["cost"],
                      ("-" if c["raw_lufs"] is None else c["raw_lufs"]), c["purchase_db"],
                      c["lufs"], c["peak_dbfs"], c["centroid_hz"], c["flatness"], c["cpp"],
                      c["hard"], c["soft"], ",".join(c["colour_fails"]) or "-",
                      ",".join(c["layer_fails"]) or "-",
                      ("  fails: " + ", ".join(c["fails"])[:90]) if c["fails"] else ""), flush=True)
    print("=" * 132, flush=True)
    print("%d candidates, %d failed, %s s, peak %s MiB, engine free: %s -> %s MiB" % (
        len(cands), head["failed"], wall, sampler.peak_mib(), pre_free, post_free), flush=True)
    print("audition: %s\nbest:     %s\nevidence: %s" % (audition, best_dir, ev_path), flush=True)
    return 0 if head["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
