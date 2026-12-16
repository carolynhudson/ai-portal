"""audio/characterize.py - write down what the kit and the material actually measure,
as files the next model reads before it touches the GPU.

Two characterizations, CPU-only, both committed as JSON next to this file:

* `corpus` - every accepted WAV the owner kept (`C:\\forge\\ComfyUI\\output\\gm_sfx`)
  measured with `kit.analyze` + `kit.band_profile` -> `accepted_corpus.json`. This is
  the reference the set's colour laws are cut ON. It exists because run #1 of
  2026-12-10 failed 62 of 96 A/B candidates and 65 of those failures were laws the
  owner's own accepted files do not satisfy (a 0.06 top-band floor on a step row
  whose accepted file measures 0.0153). A law that refuses the accepted asset is a
  broken law, and `verify_dsp.py` now gate-checks that every row's colour window is
  satisfiable by its accepted sibling - which needs this file.

* `ops` - every op in `kit.OPS` applied to four standard signals (a transient, a
  sustained bed, a tone, a voice band) -> `ops_character.json`: what the op does to
  loudness, peak, centroid, top-band energy, flatness, cpp and length, in dB and Hz.
  The op surface is 48 entries, so 192 cells (48 x 4 signals), and this is the page
  that answers "what does `muffle` cost me in centroid" and "how much loudness does
  `air_absorb` at 8 m take" without running an experiment. A cell that raised keeps
  its exception, and `verify_dsp.py` gates the count and the zero-error cell list.

Usage:

  python characterize.py corpus [--in DIR] [--json PATH]
  python characterize.py ops    [--json PATH] [--only op,op] [--md]

`--md` prints the op table as markdown for the README.
"""

import argparse
import glob
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kit  # noqa: E402
import numpy as np  # noqa: E402

HERE = os.path.dirname(os.path.abspath(__file__))
ACCEPTED = r"C:\forge\ComfyUI\output\gm_sfx"
CORPUS_JSON = os.path.join(HERE, "accepted_corpus.json")
OPS_JSON = os.path.join(HERE, "ops_character.json")
# THE canonical measures table lives in `kit.measure` (line 804): the corpus is
# written from it, the audio door answers from it, and `gm_ab.json`'s colour laws
# are cut from it, so a number in a law, a number in these JSON files, and a
# number the door reports are one number from one code path. `MEAS` is the column
# order this file's tables print in.
MEAS = kit.MEASURE_KEYS


def measure(x, sr):
    return kit.measure(x, sr)


def signals(sr=kit.SR_CONTRACT):
    """The four material classes the kit's laws talk about: a transient (sword hit,
    heel click), a sustained bed (wind, crowd), a tone (the thing the flatness law
    catches), a voice band (murmurs, grunts)."""
    rs = np.random.RandomState(7)
    n = int(0.30 * sr)
    env = np.exp(-np.arange(n) / (0.045 * sr))
    click = kit.highpass(rs.randn(n) * env, sr, fc=400.0, order=2)
    bed = kit.lowpass(np.convolve(rs.randn(int(6.0 * sr)), np.ones(96) / 96.0, "same"),
                      sr, fc=2500.0, order=2)
    t = np.arange(int(2.0 * sr)) / sr
    tone = 0.5 * np.sin(2 * np.pi * 440 * t) + 0.22 * np.sin(2 * np.pi * 1320 * t) \
        + 0.10 * np.sin(2 * np.pi * 2200 * t)
    am = 0.55 + 0.45 * np.sin(2 * np.pi * 3.1 * np.arange(int(3.0 * sr)) / sr)
    voice = kit.lowpass(kit.highpass(rs.randn(int(3.0 * sr)), sr, fc=180.0, order=2) * am,
                        sr, fc=3200.0, order=4)
    return {"transient": kit.to_stereo(click * 0.5), "bed": kit.to_stereo(bed * 0.25),
            "tone": kit.to_stereo(tone * 0.4), "voice": kit.to_stereo(voice * 0.35)}


# One parameter set per op: the dose the kit's own rows use, so the table answers
# "what does the dose I reach for do", not "what does an arbitrary dose do".
OP_PARAMS = {
    "gain": {"db": -6.0}, "normalize_peak": {"target_dbfs": -1.0},
    "normalize_lufs": {"target": -20.0}, "loudness_match": {"target": -20.0},
    "mix_level": {"target": -20.0}, "fade": {"in_s": 0.02, "out_s": 0.05},
    "trim": {"start": 0.05, "end": 0.25}, "trim_to_onset": {"pre_ms": 20.0},
    "vad_trim": {"pad": 0.05, "max_gap": 0.3}, "resample": {"sr_out": 24000},
    "silence_after": {"s": 0.2}, "time_stretch": {"factor": 1.25},
    "pitch_shift": {"st": 3.0}, "rate_change": {"rate": 1.15},
    "lowpass": {"fc": 2500.0}, "highpass": {"fc": 200.0},
    "eq_peak": {"fc": 2500.0, "gain_db": 6.0, "q": 1.0},
    "shelf_high": {"fc": 4000.0, "gain_db": 6.0},
    "eq3": {"low_db": 3.0, "mid_db": 0.0, "high_db": 3.0},
    "reverb_schroeder": {"seconds": 0.6, "wet": 0.3},
    "apply_room": {"name": "room_small", "wet": 0.3},
    "air_absorb": {"distance_m": 8.0}, "delay": {"time_s": 0.12, "mix": 0.25},
    "muffle": {"distance_m": 6.0}, "compress": {"thresh_db": -20.0, "ratio": 3.0},
    "level_flatten": {"target": -22.0, "window_s": 0.4},
    "gate": {"thresh_db": -45.0, "atten_db": -20.0},
    "dynamics": {"gate_db": -48.0, "thresh_db": -20.0, "ratio": 3.0},
    "denoise": {"atten": 0.06}, "declick": {}, "declip": {},
    "distort": {"drive": 6.0, "mix": 0.3}, "bitcrush": {"bits": 8},
    "decimate": {"factor": 4}, "chorus": {"rate_hz": 0.6, "depth_ms": 8.0, "mix": 0.3},
    "autotune": {"strength": 0.6}, "loop_close": {"fade_s": 0.05},
    "loop_close_best": {}, "extend_loop": {"seconds": 2.0},
    "stereo_width": {"width": 1.4}, "pan": {"pan_pos": 0.3},
    "to_stereo": {"mode": "dual"}, "style": {"name": "dungeon_mid"},
    "automation": {"param": "gain_db", "values": [0.0, -6.0], "times": [0.0, 1.0]},
}
SIGNALS_ALL = ("transient", "bed", "tone", "voice")


def char_ops(only=None):
    """Apply each op at its standard dose to each signal and measure the move."""
    only = set(only or [])
    sig = signals()
    ir = kit.to_stereo(np.exp(-np.arange(int(0.25 * kit.SR_CONTRACT))
                              / (0.06 * kit.SR_CONTRACT))
                       * np.random.RandomState(3).randn(int(0.25 * kit.SR_CONTRACT)))
    out = {}
    for name, entry in sorted(kit.OPS.items()):
        if only and name not in only:
            continue
        fn = entry[0] if isinstance(entry, tuple) else entry
        params = dict(OP_PARAMS.get(name, {}))
        if name in ("reverb_conv", "room_conv"):
            params = {"ir": ir, "wet": 0.3}
        if name == "loop_close_best":
            params = {"max_s": 3.0}
        cell = {}
        for sname, x in sig.items():
            if name in kit.SR_OPS:
                params_s = params
            else:
                params_s = dict((k, v) for k, v in params.items()
                                if k not in ("sr_out",))
            dry = measure(x, kit.SR_CONTRACT)
            try:
                y = (fn(x, kit.SR_CONTRACT, **params_s) if name in kit.SR_OPS
                     else fn(x, **params_s))
                y = kit.to_mono(np.atleast_2d(np.asarray(y, "float32")))
                wet = measure(y, kit.SR_CONTRACT)
                cell[sname] = {"params": dict((k, v) for k, v in params_s.items()
                                              if k != "ir"),
                               "dry": dry, "wet": wet,
                               "delta": dict((k, (round(wet[k] - dry[k], 4)
                                                  if isinstance(wet.get(k), float)
                                                  and isinstance(dry.get(k), float)
                                                  else None)) for k in MEAS)}
            except Exception as exc:                                    # noqa: BLE001
                cell[sname] = {"params": dict((k, v) for k, v in params_s.items()
                                              if k != "ir"),
                               "dry": dry,
                               "error": "%s: %s" % (type(exc).__name__, exc)}
        out[name] = cell
    return out


def char_corpus(path=ACCEPTED):
    spec = {}
    sp = os.path.join(HERE, "gm_sfx.json")
    if os.path.exists(sp):
        spec = dict((r["id"], r) for r in json.load(open(sp, encoding="utf-8"))["kinds"])
    files = {}
    for p in sorted(glob.glob(os.path.join(path, "*.wav"))):
        rid = os.path.basename(p)[:-4]
        x, sr = kit.load(p)
        m = measure(x, sr)
        m["kind"] = spec.get(rid, {}).get("kind")
        m["loop"] = bool(spec.get(rid, {}).get("loop"))
        m["path"] = p
        files[rid] = m
    return {"sr": kit.SR_CONTRACT, "n": len(files), "measures": list(MEAS),
            "by_id": files}


def to_md(ops):
    lines = ["| op | lufs | peak | centroid | upper frac | flatness | cpp | length |",
             "|---|---|---|---|---|---|---|---|"]
    for name, cell in sorted(ops.items()):
        d = [cell.get(s, {}).get("delta") for s in SIGNALS_ALL]
        d = [x for x in d if x]
        if not d:
            continue
        med = lambda k: (round(sorted((q[k] for q in d if q.get(k) is not None),
                                      key=abs)[len(d) // 2], 2)
                         if any(q.get(k) is not None for q in d) else None)
        fmt = lambda v: ("%+.2f" % v if isinstance(v, float) else "-")
        lines.append("| %s | %s | %s | %s | %s | %s | %s | %s |" % (
            name, fmt(med("lufs")), fmt(med("peak_dbfs")), fmt(med("centroid_hz")),
            fmt(med("upper_frac")), fmt(med("flatness")), fmt(med("cpp")),
            fmt(med("dur_s"))))
    return "\n".join(lines)


def main():
    ap = argparse.ArgumentParser(description="characterize the material and the op surface")
    ap.add_argument("mode", choices=("corpus", "ops"))
    ap.add_argument("--in", dest="inp", default=ACCEPTED)
    ap.add_argument("--json", default=None)
    ap.add_argument("--only", nargs="*", default=None)
    ap.add_argument("--md", action="store_true")
    a = ap.parse_args()
    if a.mode == "corpus":
        data = char_corpus(a.inp)
        default = CORPUS_JSON
    else:
        data = char_ops(a.only)
        default = OPS_JSON
    path = a.json or default
    with open(path, "w", newline="\n") as fh:
        json.dump(data, fh, indent=1)
        fh.write("\n")
    print("wrote %s (%s)" % (path, ", ".join(list(data)[:6]) + "..."))
    if a.md and a.mode == "ops":
        print(to_md(data))
    return 0


if __name__ == "__main__":
    sys.exit(main())
