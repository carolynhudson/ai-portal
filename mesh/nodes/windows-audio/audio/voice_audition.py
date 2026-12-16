"""voice_audition.py - the P1 audition gate: every rendered voice line is
judged here before anything calls it a sample (AUDIO_FORGE.md: "P1 voice
engines in isolated venvs, each with an audition gate (recall/lp/cpp)").

Run it in the GATES venv (C:\\forge\\venv_voice\\gates - faster-whisper,
numpy/scipy/soundfile + the kit): the engine venv never imports the kit, and
the judge never shares a process with the renderer (the door's gate law:
an op that measures its own work must hand the report to the caller, and a
model may not grade its own homework).

Laws, each named and measured (the physics came from the Halo voice-roleplay
lane; refs in memory #257/#262):

1. RECALL (voice_factory 2026-11-20): whisper small transcribes the line; the
   expected words found / expected words must be >= 0.60. A drone, a run-on,
   a hallucinated "Thank you very much" all fail here - this is the objective
   listening gate, not a vibe. avg_logprob ships as evidence.
2. DRONE (Pocket law 2026-11-20, voiced-lane dose 2026-12-16): zcr gate 0.23.
   The drone signature is 0.26 (measured on the Pocket lane), clean speech
   0.05-0.18, and a [laugh] tag's fricative bursts measure 0.214 - the gate
   sits in the gap: it kills drones, it ships laughter, and the whisper-only
   SFX voice gate (0.18) is available per call.
3. LADDER: kit.mix_level onto the voice rung (speech -16 LUFS, ceiling
   -0.9 dBFS true peak - the contract ceiling of the forge). The gate is
   |lufs_out - rung| <= 1.0, PEAK-LIMITED waived at the ceiling (the crest
   arithmetic of gm_set: the lane says out loud when the pair cannot reach).
4. CEILING: true peak <= -0.9 dBFS + 0.05 tolerance, always.
5. DEFECTS: the lane REPAIRS FIRST (the P0 mix_level law): exact-zero runs >=
   3 ms (the dropout row, a pure engine artifact in a voice line) are filled
   by kit.inpaint neighbour mode before anything is judged - the report
   carries the fill spans. Then kit.analyze rows on the NORMALIZED line:
   hard rows FAIL, soft rows WATCH. cpp/hfn ship as the metallic/hiss
   evidence (the voice-era probes), the numeric law for cpp on speech is set
   from the accepted corpus - this first report IS the corpus.

Usage:
  gates\\python.exe voice_audition.py --wav line.wav --text "the expected line" \
      --engine kokoro --voice af_heart [--target -16] [--json out.json]
Exit 0 = PASS, 1 = FAIL (every FAIL line names its law).
"""
from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
from pathlib import Path

sys.path.insert(0, r"C:\forge\kit\audio")
import kit  # noqa: E402

WHISPER_DIR = r"C:\forge\voice\models\whisper-small"
RECALL_MIN = 0.60          # Halo voice_factory law (2026-11-20)
ZCR_MAX = 0.23             # voice-lane drone gate 2026-12-16: above the corpus
                           # material (clean 0.05-0.18, [laugh] 0.214 - chatterbox
                           # CUDA set), below the drone signature 0.26 (Pocket law
                           # 2026-11-20); the SFX whisper-voice gate was 0.18
CPP_SPEECH_MAX = 6.0       # set 2026-12-16 from the accepted kokoro corpus: voiced
                           # speech carries cpp 3.98-5.27 (6 voices, all-PASS); the
                           # SFX whisper-phonation law has unvoiced whisper at
                           # 8.2-8.4, so above ~6 on a VOICED line is the metallic
                           # signature, not the material
LUFS_TOL = 1.0
CEIL_DBFS = -0.9
MODEL = None               # whisper model, loaded once for batch runs


def norm_words(text):
    t = re.sub(r"[^a-z0-9' ]+", " ", text.lower())
    return [w for w in t.split() if w]


def word_recall(expected, heard):
    e, h = norm_words(expected), norm_words(heard)
    if not e:
        return 0.0
    sm = difflib.SequenceMatcher(a=e, b=h, autojunk=False)
    matched = sum(b.size for b in sm.get_matching_blocks())
    return matched / float(len(e))


def hear(path):
    """whisper small int8 on CPU, weights pinned to the local model dir (the
    manifest law: the bytes are the inventory, no surprise re-download).
    Audio enters as RAW float32 decoded by the kit (soundfile law): the av/
    PyAV decode path is version-fragile on this box (measured 2026-12-16:
    av 19 dropped the metadata_errors kwarg faster-whisper 1.2.1 passes), and
    the node law bans ffmpeg installs - the kit's own loader is the lane.

    THE BATCH LAW (measured 2026-12-16, cost four stack permutations to
    find): whisper's raw-array lane treats a RANK-2 input as a batch, and
    the CT2 batched decoder dies with 'MatMul: batch dimension of inputs a
    and b should match' on this box. kit.resample is 2-D by contract
    ((ch, frames) via atleast_2d), so the gate RAVERL the array: 1-D float32
    at 16 kHz, always. The identical audio passes on the same stack 1-D and
    fails (1, n) - the resample was never the poison, the rank was.
    Venv pins that ship this lane: faster-whisper 1.1.1 + ctranslate2 4.6.0
    (+ setuptools 80.9.0 for ctranslate2's pkg_resources on py3.13,
    + requests for faster-whisper 1.1.x)."""
    global MODEL
    import numpy as np
    from faster_whisper import WhisperModel
    if MODEL is None:
        MODEL = WhisperModel(WHISPER_DIR, device="cpu", compute_type="int8",
                             local_files_only=True)
    x, sr = kit.load(path)
    x = np.asarray(kit.to_mono(x), dtype=np.float32)
    if sr != 16000:
        x = np.asarray(kit.resample(x, sr, 16000), dtype=np.float32).ravel()
    segments, _info = MODEL.transcribe(np.ascontiguousarray(x), beam_size=5)
    text, lps, n = [], [], 0
    for s in segments:
        text.append(s.text.strip())
        lps.append(float(s.avg_logprob))
        n += 1
    return " ".join(text), (sum(lps) / n if n else None)


def repair(x, sr):
    """The speech-lane repair the SFX laws taught: digital silence (exact-zero
    runs >= 3 ms, the kit's dropout row) is an engine artifact, not material -
    kit.inpaint neighbour mode is the op that clears it (equal-gain joins, the
    peak-safe law). Anything the repair cannot clear ships as-rendered and
    loses the gate honestly."""
    zr = kit.zero_runs(x, sr)
    if not zr["runs"]:
        return x, None
    import numpy as np
    m = kit.to_mono(x)
    z = (m == 0.0).astype(np.int8)
    d = np.diff(np.concatenate([[0], z, [0]]))
    spans = []
    for s, e in zip(np.flatnonzero(d > 0), np.flatnonzero(d < 0)):
        if (e - s) / float(sr) * 1000.0 >= 3.0:
            spans.extend([s / float(sr), e / float(sr)])
    y, rep = kit.inpaint(m, sr, spans=spans)
    return y, rep


def audition(wav, text, target=-16.0, zcr_max=ZCR_MAX):
    x, sr = kit.load(wav)
    x, rrep = repair(x, sr)
    rep = kit.analyze(x, sr, label=str(wav), ceiling_dbfs=CEIL_DBFS)
    heard, lp = hear(wav)
    rec = word_recall(text, heard)
    y, lrep = kit.mix_level(x, sr, target=target, ceiling_dbfs=CEIL_DBFS)
    rep2 = kit.analyze(y, sr, label=str(wav), ceiling_dbfs=CEIL_DBFS,
                       target_lufs=target)
    hard = [d for d in rep2.get("defects", []) if d.get("severity") == "hard"]
    soft = [d for d in rep2.get("defects", []) if d.get("severity") == "soft"]
    lufs_out = float(rep2.get("lufs", 0.0))
    tp = float(rep2.get("true_peak_dbfs", 0.0))
    peak_limited = abs(tp - CEIL_DBFS) <= 0.15
    checks = []

    def chk(name, ok, measured, law):
        checks.append({"name": name, "ok": bool(ok), "measured": measured,
                       "law": law})

    chk("recall (the voice_factory law)", rec >= RECALL_MIN,
        "recall %.3f (min %.2f), heard: %r" % (rec, RECALL_MIN, heard[:90]),
        "whisper small must find >= %d%% of the expected words; a drone or a "
        "run-on or a hallucination fails here, as it did on the Pocket lane "
        "2026-11-20" % int(RECALL_MIN * 100))
    chk("no drone (the zcr law)", rep.get("zcr", 0.0) <= zcr_max,
        "zcr %.3f (max %.2f)" % (rep.get("zcr", 0.0), zcr_max),
        "the voice-lane gate 0.23 sits above the corpus material (clean "
        "speech 0.05-0.18, [laugh] bursts 0.214 - measured 2026-12-16) and "
        "below the drone signature 0.26 (Pocket law 2026-11-20)")
    chk("the ladder lands the line on its rung",
        abs(lufs_out - target) <= LUFS_TOL or peak_limited,
        "lufs_out %.2f (target %.1f +/- %.1f), peak_gain %.2f dB, crest_gain "
        "%.2f dB%s" % (lufs_out, target, LUFS_TOL, lrep.get("peak_gain_db", 0.0),
                       lrep.get("crest_gain_db", 0.0),
                       " [PEAK-LIMITED at the ceiling]" if peak_limited else ""),
        "mix_level onto the voice rung, or the row is PEAK-LIMITED at the "
        "ceiling (the crest law of gm_set: say it out loud, never hide it)")
    chk("the ceiling holds (the contract)", tp <= CEIL_DBFS + 0.05,
        "true peak %.2f dBFS (max %.2f)" % (tp, CEIL_DBFS),
        "the forge ceiling, the same -0.9 dBFS true peak the SFX door ships")
    chk("no hard defects (the analyze rows)", not hard,
        "hard %s soft %s" % ([d.get("kind") for d in hard],
                             [d.get("kind") for d in soft]),
        "kit.analyze rows on the NORMALIZED line: hard rows are a FAIL, soft "
        "rows a WATCH; the material tooth of every repair lane")
    chk("the voice is not metallic (the speech cpp law)",
        rep2.get("cpp", 0.0) <= CPP_SPEECH_MAX,
        "cpp %.3f (max %.2f)" % (rep2.get("cpp", 0.0), CPP_SPEECH_MAX),
        "voiced speech carries cpp 3.98-5.27 in the accepted corpus "
        "(kokoro 6 voices, 2026-12-16); unvoiced whisper carries 8.2-8.4 - "
        "over the gate on a voiced line is the metallic signature")

    verdict = "PASS" if all(c["ok"] for c in checks) else "FAIL"
    if verdict == "PASS" and soft:
        verdict = "WATCH"
    return {
        "file": str(wav), "sr": int(sr), "dur_s": round(float(rep.get("dur_s", 0.0)), 3),
        "text": text, "heard": heard, "recall": round(rec, 4),
        "avg_logprob": round(lp, 4) if lp is not None else None,
        "lufs_raw": round(float(rep.get("lufs", 0.0)), 2),
        "lufs_out": round(lufs_out, 2), "true_peak_dbfs": round(tp, 2),
        "peak_gain_db": round(float(lrep.get("peak_gain_db", 0.0)), 2),
        "crest_gain_db": round(float(lrep.get("crest_gain_db", 0.0)), 2),
        "zcr": round(float(rep.get("zcr", 0.0)), 4),
        "cpp": rep.get("cpp"), "hfn": rep.get("hfn"),
        "repair": rrep,
        "centroid_hz": rep.get("centroid_hz"),
        "checks": checks, "verdict": verdict,
    }


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--wav", required=True)
    ap.add_argument("--text", required=True)
    ap.add_argument("--target", type=float, default=-16.0)
    ap.add_argument("--zcr-max", type=float, default=ZCR_MAX,
                    help="voice-lane drone gate (0.23); tighten toward 0.18 "
                         "for whispered-only lines")
    ap.add_argument("--engine", default="")
    ap.add_argument("--voice", default="")
    ap.add_argument("--json", default="")
    args = ap.parse_args()
    rep = audition(args.wav, args.text, target=args.target,
                   zcr_max=args.zcr_max)
    rep["engine"] = args.engine
    rep["voice"] = args.voice
    if args.json:
        Path(args.json).parent.mkdir(parents=True, exist_ok=True)
        with open(args.json, "w", encoding="utf-8") as fp:
            json.dump(rep, fp, indent=1, ensure_ascii=False)
    print("%-6s %s" % (rep["verdict"], args.wav))
    for c in rep["checks"]:
        print("  %-4s %-38s %s" % ("ok" if c["ok"] else "FAIL", c["name"],
                                   c["measured"]))
    return 0 if rep["verdict"] in ("PASS", "WATCH") else 1


if __name__ == "__main__":
    sys.exit(main())
