"""audio kit: the deterministic DSP layer of the forge (P0 of kit\\AUDIO_FORGE.md).

No model, no GPU, no ffmpeg, no torchaudio. Pure numpy + scipy + soundfile, so a
render that needs only level, length, spectrum, space, or loops costs CPU time
and zero VRAM, and the same input + params always give the same bytes.

Provenance (port, not invention): the hygiene functions (speech_mask, vad_trim,
denoise, floor_db, zcr), the VoiceFX prosody chain, and the metric probes (cpp,
hfn, band_ratio) are ported from the voice-roleplay lane on the Halo box
(tools/fish_refinery.py, app/slots/dsp.py, tools/dsp_ceiling_sweep.py). The
ceilings baked into VoiceFX (pitch +/-3 st, rate 0.8-1.25, tilt -12..+6 dB,
chest -9..0 dB) are MEASURED there: beyond them a phase vocoder turns metallic
(user ears Nov 2026: "the more shifted they are the more an almost metallic
sounding digital distortion comes out"), and cpp is the probe that sees it.
Laws honored here: torchaudio.load is banned (its sox binding segfaults, memory
263); a noise-floor gate cannot judge whispered speech; measure HF LEVEL, not HF
fraction; RBJ biquads keep every alpha term or they go unstable (a hushed render
once overflowed to NaN).

Ops are callable from Python, from the CLI, or from a JSON chain (what the audio
door sends). Every op is (x, sr, params) -> (y, sr); nothing reads a file
except load/save, and save enforces the forge output contract.
"""
from __future__ import annotations

import io
import inspect
import json
import math

import numpy as np
import soundfile as sf
from scipy import signal

try:
    import soxr
    HAVE_SOXR = True
except Exception:  # soxr is optional; scipy lane is the fallback
    HAVE_SOXR = False

SR_CONTRACT = 48000          # the game contract: 48 kHz
SUBTYPE_CONTRACT = "PCM_16"  # 16-bit PCM, Godot imports it directly
K_48 = (                     # ITU-R BS.1770-4 K-weighting, defined at 48 kHz
    (np.array([1.5351, -2.6916, 1.1983]), np.array([1.0, -1.6906, 0.7324])),
    (np.array([1.0, -2.0, 1.0]), np.array([1.0, -1.9900, 0.9900])),
)


# ---------------------------------------------------------------- io / contract
def load(path):
    """(float32 (n,) mono or (n,ch), sr). soundfile only - see the torchaudio law."""
    x, sr = sf.read(path, dtype="float32", always_2d=True)
    x = x.T if x.shape[0] <= x.shape[1] else x          # soundfile gives (frames, ch)
    x = np.ascontiguousarray(x.T, dtype="float32")       # -> (ch, frames)
    return x[0] if x.shape[0] == 1 else x, sr


def save(path, x, sr=SR_CONTRACT, subtype=SUBTYPE_CONTRACT, rate=SR_CONTRACT):
    """Write with the forge contract applied: resampled to 48 kHz, 16-bit PCM.
    OGG/FLAC keep their own codecs (libsndfile), so Godot's (ogg|wav|mp3) hook
    is served without an ffmpeg binary."""
    x = np.asarray(x, "float32")
    if sr != rate:
        x = resample(x, sr, rate)
    x = np.clip(x, -1.0, 1.0)
    data = x.T if np.ndim(x) > 1 else x
    sf.write(path, data, rate, subtype=subtype)
    return path


def to_mono(x):
    x = np.atleast_2d(np.asarray(x, "float32"))
    return x.mean(axis=0).astype("float32")


def to_stereo(x, mode="dual"):
    """Force the 2-channel shape (the loop contract's stereo form). A (1, N)
    array is mono that arrived 2-D - most ops return atleast_2d - so it gets
    duplicated; only a genuinely multi-channel array passes through untouched."""
    x = np.atleast_1d(np.asarray(x, "float32"))
    if np.ndim(x) > 1 and x.shape[0] > 1:
        return x
    if np.ndim(x) > 1:
        x = x[0]
    if mode == "dual":
        return np.stack([x, x]).astype("float32")
    l = x * math.sqrt(0.5)
    r = x * math.sqrt(0.5)
    return np.stack([l, r]).astype("float32")


def dur(x, sr):
    return float(np.atleast_2d(np.asarray(x)).shape[-1]) / float(sr)


def _fit_len(x, n):
    """Trim or zero-pad to exactly n samples: a crossfade (automation's wet
    send) needs both signals on one timeline, and a resampled/WSOLA'd one is
    routinely a sample short."""
    x = np.atleast_2d(np.asarray(x, "float64"))
    n = int(n)
    m = x.shape[-1]
    if m == n:
        return x
    if m > n:
        return x[..., :n]
    return np.concatenate([x, np.zeros((x.shape[0], n - m), x.dtype)], axis=-1)


# ------------------------------------------------------------------- measurement
def _2d(x):
    return np.atleast_2d(np.asarray(x, "float64"))


def peak(x):
    return float(np.abs(_2d(x)).max()) if np.size(x) else 0.0


def peak_dbfs(x):
    p = peak(x)
    return 20.0 * math.log10(p) if p > 1e-12 else -200.0


def rms(x):
    x = _2d(x)
    if x.size == 0:
        return 0.0            # an empty slice is silence, not NaN
    return float(np.sqrt((x * x).mean() + 1e-24))


def rms_dbfs(x):
    r = rms(x)
    return 20.0 * math.log10(r) if r > 1e-12 else -200.0


def lufs(x, sr):
    """Integrated loudness (ITU-R BS.1770-4, no gating beyond the -70 LU floor),
    measured through the 48 kHz K-weighting filters (audio is resampled for the
    measurement, never for the output). 1 kHz sine at -20 dBFS reads -20 LUFS."""
    x = _2d(x)
    if HAVE_SOXR:
        y = np.stack([soxr.resample(ch, sr, 48000) for ch in x]) if sr != 48000 else x
    else:
        y = np.stack([resample_poly(ch, sr, 48000) for ch in x]) if sr != 48000 else x
    for b, a in K_48:
        y = signal.lfilter(b, a, y, axis=-1)
    blocks = 480 * 4                                     # 400 ms at 48 kHz
    n = y.shape[-1] // blocks
    if n == 0:
        n, y = 1, y[..., :blocks]
    m = (y[..., :n * blocks].reshape(y.shape[0], n, blocks) ** 2).mean(axis=(0, 2))
    loud = -0.691 + 10.0 * np.log10(np.maximum(m, 1e-24))
    kept = loud[loud > -70.0]
    if kept.size == 0:
        return -70.0
    return float(-0.691 + 10.0 * math.log10(np.mean(10.0 ** ((kept + 0.691) / 10.0))))


def rt60(x, sr, hop=0.010):
    """Reverb decay time (s): peak envelope to -60 dB, from 10 ms RMS windows.
    Returns (seconds, complete). complete=False means the clip ended before the
    decay hit -60 dB, so the number is a lower bound - never report it as a
    room size. Noise floor of a generated tail shows up here as a short RT60."""
    m = to_mono(_2d(x))
    h = max(1, int(hop * sr))
    n = max(1, len(m) // h)
    e = np.sqrt((m[:n * h].reshape(n, h) ** 2).mean(1) + 1e-18)
    db = 20 * np.log10(e)
    i = int(np.argmax(db))
    below = np.flatnonzero(db[i:] <= db[i] - 60.0)
    if below.size == 0:
        return float((n - i) * hop), False
    return float(below[0] * hop), True


def centroid(x, sr):
    x = to_mono(_2d(x))
    f, P = signal.welch(x, sr, nperseg=min(4096, len(x)))
    P = P + 1e-15
    return float((f * P).sum() / P.sum())


def band_ratio(x, sr, lo, hi):
    """Energy FRACTION of a band (the chest 100-250 Hz probe). For 'is it
    brighter', measure band LEVEL in dB, not fraction: the denominator moves."""
    x = to_mono(_2d(x))
    f, P = signal.welch(x, sr, nperseg=min(4096, len(x)))
    band = (f >= lo) & (f <= hi)
    return float(P[band].sum() / (P.sum() + 1e-15))


def band_db(x, sr, lo, hi):
    x = to_mono(_2d(x))
    f, P = signal.welch(x, sr, nperseg=min(4096, len(x)))
    band = (f >= lo) & (f <= hi)
    p = P[band].mean()
    return 10.0 * math.log10(p + 1e-18)


def zcr(x):
    x = to_mono(_2d(x))
    return float(np.mean(np.abs(np.diff(np.sign(x))) > 0))


def cpp(x, sr, win=2048):
    """Cepstral peak prominence (the pycpp definition, 60-550 Hz quefrency):
    (max - mean) / std of the real cepstrum over the pitch band. Scale-free, so
    the law "cpp >= 0.85x baseline" means the same thing on a whisper and on an
    explosion. Absolute values depend on the material (this kit's test signals:
    harmonic stack 4.6-6.8, broadband noise 3.3), so the LAW is the ratio to the
    asset's own baseline (>= 0.85 = clean). This
    is the probe that sees the metallic artifact (Halo, Nov 2026: "the more
    shifted they are, the more an almost metallic digital distortion comes
    out"), so it gets validated on a known tone before it is trusted (see
    audio/verify_dsp.py)."""
    x = to_mono(_2d(x))
    nfr = len(x) // win
    if nfr < 4:
        return 0.0
    w = np.hanning(win)
    q0, q1 = int(sr / 550), int(sr / 60)
    vals = []
    for i in range(nfr):
        fr = x[i * win:(i + 1) * win] * w
        if np.abs(fr).max() < 1e-4:
            continue
        S = np.abs(np.fft.rfft(fr))
        cep = np.fft.irfft(np.log(S + 1e-12))[q0:q1]
        sd = float(cep.std())
        if sd > 1e-9:
            vals.append((cep.max() - cep.mean()) / sd)
    return float(np.mean(vals)) if vals else 0.0


def hfn(x, sr):
    """Spectral FLATNESS of 4-10 kHz: 1.0 = hiss (energy spread evenly), low =
    harmonic structure in the top band. Measure HF LEVEL with band_db for
    'is it brighter'; this one answers 'is the top end air, or ringing'."""
    x = to_mono(_2d(x))
    f, P = signal.welch(x, sr, nperseg=min(4096, len(x)))
    p = P[(f >= 4000) & (f <= 10000)] + 1e-15
    return float(np.exp(np.log(p).mean()) / p.mean())


def onsets(x, sr, hop=0.010, rel=0.35):
    """Onset times (s) from positive frame-energy flux; first onset is the one a
    game one-shot must start on."""
    x = to_mono(_2d(x))
    h = max(1, int(hop * sr))
    n = max(1, len(x) // h)
    e = np.sqrt((x[:n * h].reshape(n, h) ** 2).mean(1) + 1e-12)
    d = np.maximum(np.diff(e), 0.0)
    if d.max() <= 0:
        return []
    idx = np.flatnonzero(d > rel * d.max())
    return [float(i * hop) for i in idx[:64]]


def onset_index(x, sr, rel=0.35):
    o = onsets(x, sr, rel=rel)
    return int(o[0] * sr) if o else 0


def start_ms(x, sr, dyn_db=30.0, hop=0.010):
    """When the file STARTS MAKING SOUND, in ms: the first frame whose RMS energy
    is within `dyn_db` of the file's loudest frame. `onsets` cannot answer this
    question - it lists positive energy FLUX, so a clip that begins AT full blast
    has no onset at its head at all. Measured on the game set: sword_block's raw
    render peaks at frame 0 (its head energy is 0.0 dB under the peak, the clang
    is at sample 0) and its first flux onset is at 10 ms in the raw but 500 ms in
    the styled file, so the old 'first onset <= 250 ms' gate called an instant
    asset late, at every rel. The ear hears LEVEL, not flux: this is the number
    a one-shot's timing gate runs on. dyn_db is the asset's own dynamic window
    (a game one-shot is 25-35 dB from its loudest frame to the room tone that
    starts it), and the pair (start_ms, first_onset_ms) is reported together:
    the first says when sound begins, the second where the events are."""
    m = to_mono(_2d(x))
    h = max(1, int(hop * sr))
    n = max(1, len(m) // h)
    if n < 1:
        return 0
    e = np.sqrt((m[:n * h].reshape(n, h) ** 2).mean(1) + 1e-12)
    floor = float(e.max()) * (10.0 ** (-float(dyn_db) / 20.0))
    idx = np.flatnonzero(e >= floor)
    return int(round(1000.0 * idx[0] * hop)) if idx.size else int(round(1000.0 * (n - 1) * hop))


# ------------------------------------------------------------- eyes and ears
# P0.3c: the measurement layer an AI editor actually steers with. The law that
# makes it useful: a number is only a decision against a reference (the asset's
# own baseline, the set's ladder, or an explicit target), so every summary here
# is a small fixed set of named values, and `defects` answers "is this a good
# generation" with named rows, each with WHERE in the file. All of it is CPU,
# deterministic, and validated on INJECTED defects (see audio/verify_dsp.py).

BAND_EDGES = (20.0, 60.0, 180.0, 500.0, 1500.0, 4000.0, 12000.0)
BAND_NAMES = ("sub", "low", "lowmid", "mid", "upper", "high")


def _k_weight(x, sr):
    """The BS.1770 K-weighting filters, applied at 48 kHz (resampled for the
    measurement, never for the output) - the shared spine of lufs and the
    momentary/short-term series below."""
    y = _2d(x)
    if sr != 48000:
        y = np.stack([resample(ch, sr, 48000) for ch in y])
    for b, a in K_48:
        y = signal.lfilter(b, a, y, axis=-1)
    return y


def true_peak_dbfs(x, sr, over=4):
    """Inter-sample peak, dBFS: the peak the DAC actually produces, found by
    band-limited upsampling (`over`x). A file that reads -0.9 dBFS sample-peak
    can true-peak over 0 dBFS, and a game bus that hard-limits then distorts on
    waveforms that look clean in `peak_dbfs`."""
    y = _2d(x)
    m = 0.0
    for ch in y:
        m = max(m, float(np.abs(signal.resample_poly(ch, over, 1)).max()))
    return 20.0 * math.log10(m) if m > 1e-12 else -200.0


def lufs_series(x, sr, win_s=0.400, hop_s=0.100, short_s=3.0):
    """Loudness over time, not one number: (times, momentary_lufs) at 400 ms
    windows (EBU R 106 momentary), plus the 3 s short-term series. One integrated
    LUFS cannot see a sagging ambience loop or one hot hit in a set."""
    y = _k_weight(x, sr)
    w, h = int(round(win_s * 48000)), int(round(hop_s * 48000))
    n = y.shape[-1]
    if n < w:
        w, h = max(1, n), max(1, n)
    frames = 1 + max(0, (n - w) // h)
    pw = np.stack([float((y[..., i * h:i * h + w] ** 2).mean()) for i in range(frames)])
    mom = -0.691 + 10.0 * np.log10(np.maximum(pw, 1e-24))
    times = np.arange(frames) * h / 48000.0
    sw = int(round(short_s * 48000))
    nf = max(1, n // sw)
    sw = min(sw, n)                                   # a clip shorter than 3 s IS one block
    pws = (y[..., :nf * sw].reshape(y.shape[0], nf, sw) ** 2).mean(axis=(0, 2))
    short = -0.691 + 10.0 * np.log10(np.maximum(pws, 1e-24))
    return times, mom, short


def lufs_profile(x, sr, win_s=0.400, hop_s=0.100):
    """Summary of `lufs_series`: min/max/std of the momentary series, the EBU
    Tech 3342 loudness range (LRA: 10th..95th of the short-term, gated at -70),
    and `sag_db` (last quarter minus first quarter: the loop/ambience law, a bed
    that fades out over its loop is a bed that thumps on the second cycle)."""
    times, mom, short = lufs_series(x, sr, win_s, hop_s)
    kept = short[short > -70.0]
    lra = float(np.percentile(kept, 95) - np.percentile(kept, 10)) if kept.size >= 2 else 0.0
    q = max(1, len(mom) // 4)
    first = float(np.mean(mom[:q])) if len(mom) else -70.0
    last = float(np.mean(mom[-q:])) if len(mom) else -70.0
    live = mom[mom > -70.0]
    return {"lufs_mom_min": round(float(np.min(mom)), 2),
            "lufs_mom_max": round(float(np.max(mom)), 2),
            "lufs_mom_std": round(float(np.std(live)) if live.size else 0.0, 2),
            "lra_db": round(lra, 2), "sag_db": round(last - first, 2),
            "frames": int(len(mom)), "win_s": round(float(win_s), 3)}


def band_profile(x, sr, edges=BAND_EDGES, names=BAND_NAMES):
    """The brightness SHAPE as a handful of numbers: energy level (dBFS) and
    energy fraction of each log band, plus tilt (top band minus bottom), the 85 %
    roll-off and the spectral flatness. Centroid alone is not enough: a dull
    take and a band-limited take can share a centroid."""
    m = to_mono(_2d(x))
    f, P = signal.welch(m, sr, nperseg=min(8192, max(256, len(m))))
    P = P + 1e-18
    tot = float(P.sum())
    bands = []
    for i, nm in enumerate(names):
        lo, hi = edges[i], edges[i + 1]
        sel = (f >= lo) & (f < hi)
        p = float(P[sel].sum())
        bands.append({"name": nm, "lo": lo, "hi": hi,
                      "db": round(10.0 * math.log10(p / max(1e-18, tot) + 1e-18), 2),
                      "frac": round(p / tot, 4)})
    cum = np.cumsum(P) / tot
    roll = float(f[np.searchsorted(cum, 0.85)] if cum[-1] > 0 else 0.0)
    flat = float(np.exp(np.log(P).mean()) / P.mean())
    top = bands[-1]["db"] if bands else -200.0
    bot = bands[0]["db"] if bands else -200.0
    return {"bands": bands, "tilt_db": round(top - bot, 2),
            "rolloff85_hz": round(roll, 1), "flatness": round(flat, 5),
            "centroid_hz": round(centroid(x, sr), 1)}


def band_series(x, sr, edges=BAND_EDGES, win_s=0.10, hop_s=0.10):
    """Band energies over time, dB (bands x frames): the compact time-series
    form of the spectrum. This is what feeds the automation lane - a keyframe
    lane (a lowpass sweep, a fade, a widening) can be DERIVED from a reference
    file's contour instead of invented, and a loop's wrap is measurable: a
    loop that wraps with a band step is a loop you hear wrap."""
    m = to_mono(_2d(x))
    n, w, h = len(m), int(round(win_s * sr)), max(1, int(round(hop_s * sr)))
    frames = max(1, 1 + (n - w) // h)
    out = np.full((len(BAND_NAMES), frames), -140.0)
    for i in range(frames):
        seg = m[i * h:i * h + w]
        if len(seg) < 32:
            continue
        f, P = signal.welch(seg, sr, nperseg=min(1024, len(seg)))
        P = P + 1e-18
        tot = float(P.sum())
        for j in range(len(BAND_NAMES)):
            sel = (f >= edges[j]) & (f < edges[j + 1])
            out[j, i] = 10.0 * math.log10(float(P[sel].sum()) / tot + 1e-18)
    return {"edges": list(edges), "names": list(BAND_NAMES), "hop_s": hop_s,
            "db": out, "times": np.arange(frames) * h / float(sr)}


def band_wrap_db(x, sr):
    """The spectral step at a loop's join: band profile of the last 10 % minus
    the first 10 %, max |step| over the bands, dB. A loop can pass every level
    and sample-step gate and still be heard as a flap because its HF changes
    when it wraps; 0 dB is a clean wrap, 3 dB is a cycle you can hear."""
    m = _2d(x)
    n = m.shape[-1]
    k = max(1024, int(0.10 * n))
    if n < 4 * k:
        return {"max_step_db": 0.0, "bands": [0.0] * len(BAND_NAMES)}
    a = band_profile(m[..., :k], sr)["bands"]
    b = band_profile(m[..., -k:], sr)["bands"]
    d = [round(b[i]["db"] - a[i]["db"], 2) for i in range(len(a))]
    return {"max_step_db": round(max(abs(v) for v in d), 2), "bands": d}


def _local_peak(m, k=8):
    """Running max of |x| over +/-k samples (the denominator of the slew test)."""
    a = np.abs(m)
    lp = a.copy()
    for s in range(1, k + 1):
        lp = np.maximum(lp, np.concatenate([a[s:], a[-s:]]))
        lp = np.maximum(lp, np.concatenate([a[:s], a[:-s]]))
    return lp


def step_stats(x, sr):
    """Sample-to-sample step statistics (mono): max, p99.9, median, MAD, the two
    ratios that make a click obvious - `score` (max / median: 3-5 for noise,
    ~1.4 for a tone, hundreds for a pop) and `z` (robust sigma of the worst
    step) - plus `slew`, the worst step DIVIDED BY THE LOCAL AMPLITUDE.

    `slew` is loudness-independent: a band-limited signal cannot step faster
    than 2*pi*f_max/sr per sample, so a step large against the amplitude
    around it is a DISCONTINUITY, not a slope (a 1.2 kHz texture spike in an
    ambience bed scores 29.9 on `score` - loud, sharp, legal - with slew 0.16).

    CALIBRATED on the 112 accepted game rows and on injected clicks
    (2026-12-05, temp/ears3.txt), and the calibration is the honest part: no
    single statistic separates a pop from a good transient on this material.
    Accepted rows sit at score 6.5-219, slew to 1.983, z to 175 - a sword hit
    IS a broadband transient - and a one-sample injected click saturates slew
    at exactly 2.0 on quiet beds (amb_cave 0.526 -> 2.000, score 14.4 -> 1008)
    but is invisible on loud transient rows (sword_hit_monster: slew stays
    1.579, score 104 -> 163, inside the accepted band). So the detector fires
    on GROSS defects only - `score >= 300 AND slew >= 1.9` catches every
    injected click on quiet-to-mid material and 0 of 112 accepted rows - and
    the `worst_step` info row (always present, with its time) is the part an
    editor actually steers by: it says where the sharpest place is (rows under
    score 25 are tone-smooth and get no info row)."""
    m = to_mono(_2d(x))
    if len(m) < 3:
        return {"max": 0.0, "p999": 0.0, "median": 0.0, "mad": 0.0, "score": 0.0,
                "z": 0.0, "slew": 0.0, "at_s": 0.0, "slew_at_s": 0.0}
    d = np.abs(np.diff(m))
    med = float(np.median(d))
    mad = float(np.median(np.abs(d - med))) + 1e-12
    mx = float(d.max())
    sl = d / (_local_peak(m, 8)[:len(d)] + 1e-9)
    return {"max": round(mx, 6), "p999": round(float(np.percentile(d, 99.9)), 6),
            "median": round(med, 6), "mad": round(mad, 6),
            "score": round(mx / (med + 1e-12), 2),
            "z": round((mx - med) / (1.4826 * mad), 1),
            "slew": round(float(sl.max()), 3),
            "at_s": round(float(np.argmax(d)) / float(sr), 4),
            "slew_at_s": round(float(np.argmax(sl)) / float(sr), 4)}


def clip_stats(x):
    """Clipping as runs, not a count: sample-peak, the number of clipped samples
    (|x| >= 0.999), how many RUNS of them (a single sample is a transient, a
    40-sample run is a waveform flattened against the rail) and the longest run."""
    m = np.abs(_2d(x))
    hot = m >= 0.999
    if not hot.any():
        return {"clipped": 0, "runs": 0, "longest_run": 0, "peak": round(peak(x), 5)}
    flat = hot.any(axis=0)
    edge = np.diff(np.concatenate([[0], flat.astype(np.int8), [0]]))
    starts = np.flatnonzero(edge > 0)
    ends = np.flatnonzero(edge < 0)
    lens = ends - starts
    return {"clipped": int(flat.sum()), "runs": int(len(starts)),
            "longest_run": int(lens.max()) if lens.size else 0,
            "peak": round(peak(x), 5)}


def zero_runs(x, sr, min_ms=3.0, max_spans=64):
    """Dropouts: runs of EXACT zeros at least `min_ms` long (a generated gap, a
    chopped splice), as (count, longest_ms). Digital silence inside an asset the
    game wanted continuous is a generation failure no loudness number shows.

    `spans` (the mask, start/end in seconds) travels with the count because a
    row that names a dropout is only half the job: `inpaint` repairs spans, and
    inpaint with no spans is a no-op that leaves the zeros standing (measured on
    the 2026-12-17 music loop render, where the repair ladder logged `inpaint`
    and the 74 ms dropout walked out into the gate). One source of the mask, so
    the repair sees exactly what the judge saw."""
    m = to_mono(_2d(x))
    z = (m == 0.0).astype(np.int8)
    if not z.any():
        return {"runs": 0, "longest_ms": 0.0, "total_ms": 0.0, "spans": []}
    d = np.diff(np.concatenate([[0], z, [0]]))
    starts = np.flatnonzero(d > 0)
    ends = np.flatnonzero(d < 0)
    lens = (ends - starts) / float(sr) * 1000.0
    keep = lens >= float(min_ms)
    return {"runs": int(keep.sum()),
            "longest_ms": round(float(lens.max()), 2) if lens.size else 0.0,
            "total_ms": round(float(lens[keep].sum()) if keep.any() else 0.0, 2),
            "spans": [{"start_s": round(float(starts[i]) / float(sr), 5),
                       "end_s": round(float(ends[i]) / float(sr), 5),
                       "ms": round(float(lens[i]), 2)}
                      for i in np.flatnonzero(keep)[:int(max_spans)]]}


def dc_offset(x):
    """Mean level (a DC offset stresses a game bus and clicks at every loop
    wrap). In dBFS of full scale for the report, and in samples for the gate."""
    m = _2d(x)
    return {"dc": round(float(np.mean(m)), 6), "dc_dbfs": round(20.0 * math.log10(abs(float(np.mean(m))) + 1e-12), 1)}


def end_level_db(x, sr, k_ms=10.0):
    """Level of the last 10 ms, dBFS. For a one-shot this is the truncation
    probe: an asset that ends at -20 dBFS was cut off mid-tail; a clean one ends
    near its noise floor."""
    m = to_mono(_2d(x))
    k = max(1, int(k_ms * 0.001 * sr))
    seg = m[-k:] if len(m) >= k else m
    return round(20.0 * math.log10(float(np.sqrt((seg ** 2).mean())) + 1e-12), 2)


def decay_db(x, sr):
    """Max window level minus the last quarter's level, dB: does this asset
    DECAY? A footstep does (it ends in the tail), a drone does not (it is flat),
    and that difference is the only way to tell a truncated tail from a
    sustained asset by number alone. Measured: drone 0.0, tone 0.0, a
    texture bed 3.9, a cut-off thump 12+."""
    m = to_mono(_2d(x))
    h = max(1, int(0.010 * sr))
    n = max(1, len(m) // h)
    e = 20.0 * np.log10(np.sqrt((m[:n * h].reshape(n, h) ** 2).mean(1)) + 1e-18)
    q = max(1, n // 4)
    return round(float(e.max() - np.mean(e[-q:])), 2)


def tail_slope_db(x, sr, k_ms=10.0):
    """Level of the LAST 10 ms minus the median of the 4 windows before it, dB:
    the slope the file is still moving at when it dies. `decay_db` says an asset
    decayed over its whole length; this says whether it was CUT mid-decay (the
    tail was still falling, slope strongly negative) or allowed to plateau
    (the tail reached its floor, slope near 0). That is the quantity that
    separates a truncated tail from an honest decaying one-shot - the 17
    accepted corpus rows all end on a plateau (measured), a thump cropped at
    1.2 s is still falling ~10 dB per 40 ms."""
    m = to_mono(_2d(x))
    k = max(1, int(k_ms * 0.001 * sr))
    n = len(m) // k
    if n < 5:
        return 0.0
    e = 20.0 * np.log10(np.sqrt((m[:n * k].reshape(n, k) ** 2).mean(1)) + 1e-18)
    return round(float(e[-1] - np.median(e[-5:-1])), 2)


def hum_db(x, sr, freqs=(50.0, 60.0, 100.0, 120.0, 150.0, 180.0, 240.0)):
    """Mains hum: each hum partial against the median of its neighbourhood (a
    peak-to-neighbours ratio, so broadband material does not trip it), its level
    against the file's LOUDEST band, and the floor law below.

    Two conditions make the row shippable, both learned on clean material:
    a spur 20+ dB under the loudest band, at a mains frequency, is the mains -
    a 40 Hz drone has its own third partial at 120 Hz, 63 dB over the bins
    around it, and that is the material's voice. And the peak has to rise out of
    a FLOOR: the neighbourhood must carry real energy (within 70 dB of the
    spectrum's peak bin). A pure tone's neighbourhood is a void, and a void has
    no hum in it - measured, the tone's 240 Hz bin scored 16 dB of "hum" before
    this rule existed.

    CALIBRATED on the 112 accepted rows and on injected mains hum (2026-12-05,
    temp/ears7.txt, temp/ears8.txt). The law fires where mains hum lives and
    only there:
      * a 40 Hz harmonic bed + a 50 Hz spur: FIRES from -39 dB rel. peak
        (excess 27.0, gap -39.3) up to -22 dB (42.2 / -21.8) - the neighbourhood
        between the bed's partials is a valley, so a mains spur stands out;
      * white noise: INERT (a -41 dB spur measures 6.7 dB of excess - the
        +-60 Hz neighbourhood is as dense as the spur's own bin);
      * 0 of 112 accepted rows (max excess 8.8, goblin_die's 180 Hz partial).
    The 16384-point window is itself the law: at 65536 the same thresholds fire
    on 2 accepted rows (goblin_attack 100 Hz at 13.7 dB, goblin_die 180 Hz at
    15.0 dB) - that is the VOICE'S OWN PITCH, and it buys sensitivity down to
    -40 dB rel. peak on noise. Sensitivity under the voice is not worth 2 false
    positives on 35 rows, so the shipped resolution is the coarse one."""
    m = to_mono(_2d(x))
    f, P = signal.welch(m, sr, nperseg=min(16384, max(256, len(m))))
    P = P + 1e-18
    prof = band_profile(x, sr)
    tot = float(P.sum())
    loudest = max(b["db"] for b in prof["bands"])
    top = 10.0 * math.log10(float(P.max()) + 1e-18)
    best = (0.0, -200.0, -200.0)
    for fh in freqs:
        sel = (f >= fh - 4) & (f <= fh + 4)
        near = (f >= fh - 60) & (f <= fh + 60) & ~sel
        if not sel.any() or not near.any():
            continue
        floor_med = 10.0 * math.log10(float(np.median(P[near])) + 1e-18)
        if floor_med < top - 70.0:
            continue                                   # a void, not a floor
        excess = 10.0 * math.log10(float(P[sel].max()) / (float(np.median(P[near])) + 1e-18))
        gap = 10.0 * math.log10(float(P[sel].sum()) / (tot + 1e-18)) - loudest
        if gap <= -20.0 and excess > best[1]:
            best = (float(fh), excess, gap)
    return {"hum_hz": round(best[0], 1), "hum_excess_db": round(best[1], 1),
            "hum_gap_db": round(best[2], 1)}


def defects(x, sr, ceiling_dbfs=-0.9, target_lufs=None, lufs_tol_db=1.0, is_loop=False):
    """The named defect list: every check as a row with severity, the measured
    number, and WHERE in the file. This is the answer to "is this a good
    generation, and if not, what is wrong with it" - and every threshold is
    CUT ON the 112 accepted game rows (2026-12-05, temp/ears2.txt), not invented:

      clipping            any |x| >= 0.999 (runs + longest run reported)
      true_peak_over      true peak > ceiling + 0.5 dB: a legal -0.9 dBFS
                          sample peak oversamples to -0.49, corpus max -0.48
      click               score >= 300 AND slew >= 1.9 (accepted rows run to
                          score 219 / slew 1.983 - a sword hit is a transient;
                          injected clicks measure 1000+ / 2.0). Everything
                          sharper than score 25 gets a `worst_step` INFO row
                          naming its time.
      dropout             exact-zero runs >= 3 ms
      dc_offset           |mean| > 0.08 (corpus max 0.077 is a 0.4 s crop)
      hum                 excess >= 12 dB AND gap <= -20 dB (the floor law)
      sagging             loops only, sag <= -6 dB (one-shots decay on purpose)
      loop_wrap_spectrum  band step >= 20 dB at the wrap (closed corpus
                          loops measure 0.9-18.4 dB; 20 is a thump)
      loudness_off        |lufs - target| > tol, when a target is given
      truncated_end       ends above -30 dBFS while still falling
                          >= 8 dB per 40 ms - 2 corpus rows DO (step_walk_pair,
                          troll_hurt): a finding for the owner, not a false
                          positive; the old decay-only law fired on 17
      silence             peak -200 dBFS, the engine made nothing

    severity: "hard" (ship-blocking), "soft" (listen here), "info"."""
    rows = []
    m = to_mono(_2d(x))
    n = len(m)
    st = step_stats(x, sr)
    cs = clip_stats(x)
    tp = true_peak_dbfs(x, sr)
    pk = peak_dbfs(x)
    if cs["clipped"] > 0:
        rows.append({"kind": "clipping", "severity": "hard",
                     "measured": "%d samples in %d runs, longest %d, peak %s dBFS"
                                 % (cs["clipped"], cs["runs"], cs["longest_run"], f2(pk, 2)),
                     "at_s": 0.0, "fix": "gain down %s dB, then re-match loudness"
                                         % f2(max(0.0, pk - ceiling_dbfs), 1)})
    # margin 0.5 dB: a contract-legal -0.9 dBFS sample peak on hot HF material
    # measures true peak -0.49 by 4x oversampling (measured, 15 kHz tone); the
    # corpus of accepted rows runs to -0.48. The ceiling law is the SAMPLE peak.
    if tp > ceiling_dbfs + 0.5:
        rows.append({"kind": "true_peak_over", "severity": "hard",
                     "measured": "true peak %s dBFS vs ceiling %s + 0.5 dB margin (sample peak %s)"
                                 % (f2(tp, 2), f2(ceiling_dbfs, 2), f2(pk, 2)),
                     "at_s": 0.0, "fix": "true-peak limit to %s dBFS" % f2(ceiling_dbfs, 1)})
    # Two arms (both measured, see the docstring): the score/slew arm for gross
    # discontinuities, the z arm for single-sample spikes - a spike inflates its
    # OWN local peak (the slew denominator), so it self-caps slew near 1.0: a 0.9
    # spike on a tone measures z 222 with slew 0.77. The z arm's slew >= 0.6
    # floor keeps pure broadband material out (white noise: z 6.5, slew 2.0;
    # loud gated bursts: z saturated by the digital gaps, slew 0.4).
    gross = st["score"] >= 300.0 and st["slew"] >= 1.9 and st["max"] >= 0.02
    spike_z = st["z"] >= 200.0 and st["slew"] >= 0.6 and st["max"] >= 0.2
    if gross or spike_z:
        rows.append({"kind": "click", "severity": "hard", "slew": st["slew"],
                     "score": st["score"], "z": st["z"],
                     "measured": "worst sample step x%s the median, slew %s (z %s, step %s)"
                                 % (f2(st["score"], 1), f2(st["slew"], 2), f2(st["z"], 1), f2(st["max"], 5)),
                     "at_s": st["at_s"],
                     "fix": "declick that sample, or re-render the row"})
    elif st["score"] >= 25.0:
        rows.append({"kind": "worst_step", "severity": "info",
                     "measured": "sharpest sample step x%s the median, slew %s (z %s, step %s)"
                                 % (f2(st["score"], 1), f2(st["slew"], 2), f2(st["z"], 1), f2(st["max"], 5)),
                     "at_s": st["at_s"],
                     "fix": "none - under the click law; listen here if the row sounds wrong"})
    zr = zero_runs(x, sr)
    if zr["runs"]:
        rows.append({"kind": "dropout", "severity": "hard",
                     "measured": "%d zero run(s), longest %s ms" % (zr["runs"], f2(zr["longest_ms"], 1)),
                     "at_s": 0.0, "fix": "the render is chopped: re-render"})
    dc = dc_offset(x)
    # 0.08 = -22 dBFS. Corpus max is 0.077 and it is a 0.407 s crop: a window
    # that short measures sub-Hz rumble as DC. 0.005 fired on 11/112 rows.
    if abs(dc["dc"]) > 0.08:
        rows.append({"kind": "dc_offset", "severity": "soft", "measured": "dc %s (%s dBFS)"
                     % (f2(dc["dc"], 5), f2(dc["dc_dbfs"], 1)), "at_s": 0.0,
                     "fix": "highpass at 20 Hz"})
    hum = hum_db(x, sr)
    if hum["hum_excess_db"] >= 12.0 and hum["hum_gap_db"] <= -20.0:
        rows.append({"kind": "hum", "severity": "soft",
                     "measured": "%s Hz is %s dB over its neighbourhood and %s dB under the loudest band"
                                 % (f2(hum["hum_hz"], 0), f2(hum["hum_excess_db"], 1), f2(hum["hum_gap_db"], 1)),
                     "at_s": 0.0, "fix": "notch %s Hz (and its partials)" % f2(hum["hum_hz"], 0)})
    prof = lufs_profile(x, sr)
    if is_loop and prof["sag_db"] <= -6.0:
        # a ONE-SHOT is allowed to sag (that is what decay is: 11/112 fires were
        # honest decays of 9-47 dB). A LOOP that sags thumps once per cycle.
        rows.append({"kind": "sagging", "severity": "soft",
                     "measured": "last quarter is %s dB under the first (LRA %s dB)"
                                 % (f2(prof["sag_db"], 1), f2(prof["lra_db"], 1)),
                     "at_s": 0.0, "fix": "level-match, or loop_close on the period"})
    if is_loop:
        bw = band_wrap_db(x, sr)
        # 20 dB, not 3: band energies move with texture, and the 4 accepted
        # closed contract loops wrap at 0.0-18.4 dB. >= 20 is a THUMP.
        if bw["max_step_db"] >= 20.0:
            rows.append({"kind": "loop_wrap_spectrum", "severity": "soft",
                         "measured": "band step %s dB at the wrap" % f2(bw["max_step_db"], 2),
                         "at_s": 0.0, "fix": "crop to the period loop_points found"})
    if target_lufs is not None:
        off = lufs(x, sr) - float(target_lufs)
        if abs(off) > float(lufs_tol_db):
            rows.append({"kind": "loudness_off", "severity": "hard",
                         "measured": "%s LUFS vs target %s (%s dB)"
                                     % (f2(lufs(x, sr), 2), f2(target_lufs, 1), f2(off, 2)),
                         "at_s": 0.0, "fix": "loudness_match to %s" % f2(target_lufs, 1)})
    if n >= int(0.2 * sr) and not is_loop:
        el = end_level_db(x, sr)
        slope = tail_slope_db(x, sr)
        # decay alone fired on 17/112: an honest one-shot decays and PLATEAUS.
        # Truncation is ending while still FALLING: the last 10 ms sits 8+ dB
        # under the windows before it (a crop of a thump mid-tail measures ~-10).
        if el > -30.0 and slope <= -8.0:
            rows.append({"kind": "truncated_end", "severity": "soft",
                         "measured": "file ends at %s dBFS still falling %s dB per 40 ms"
                                     % (f2(el, 1), f2(slope, 1)),
                         "at_s": round(n / float(sr), 3),
                         "fix": "render longer and crop, or fade out"})
    if n and float(np.abs(m).max()) <= 1e-6:
        rows.append({"kind": "silence", "severity": "hard", "measured": "peak -200 dBFS",
                     "at_s": 0.0, "fix": "the engine produced nothing: check the prompt"})
    return rows


def f2(v, nd):
    return ("%." + str(int(nd)) + "f") % float(v)


def analyze(x, sr, label="", ceiling_dbfs=-0.9, target_lufs=None, is_loop=False, lufs_tol_db=1.0):
    """The full JSON a caller steers by: the 17-metric report, the loudness
    profile (momentary + LRA + sag), the band profile, the step statistics,
    true peak, the defect rows, and a one-word verdict. `compare` is its twin.
    All numbers are rounded: this is the payload the door sends, so it has to
    stay small enough to read."""
    rep = report(x, sr, label=label)
    rep["true_peak_dbfs"] = round(true_peak_dbfs(x, sr), 2)
    rep.update(lufs_profile(x, sr))
    rep["decay_db"] = decay_db(x, sr)
    rep["band"] = band_profile(x, sr)
    rep["step"] = step_stats(x, sr)
    rep["clip"] = clip_stats(x)
    rep["zero_runs"] = zero_runs(x, sr)
    rep["dc"] = dc_offset(x)
    rep["hum"] = hum_db(x, sr)
    rep["end_dbfs"] = end_level_db(x, sr)
    rep["tail_slope_db"] = tail_slope_db(x, sr)
    if is_loop:
        rep["loop_wrap"] = band_wrap_db(x, sr)
    rows = defects(x, sr, ceiling_dbfs=ceiling_dbfs, target_lufs=target_lufs,
                   is_loop=is_loop, lufs_tol_db=lufs_tol_db)
    rep["defects"] = rows
    sev = [r["severity"] for r in rows]
    rep["verdict"] = "FAIL" if "hard" in sev else ("WATCH" if "soft" in sev else "CLEAN")
    rep["report_version"] = 1
    return rep


def compare(a, b, sr, ceiling_dbfs=-0.9, target_lufs=None):
    """Did the edit do what I asked, and did it break anything? Metric deltas
    plus the defect diff. Every editing lane in P0.4 gates on this, because an
    agent that cannot measure its own edit cannot stop editing."""
    ra, rb = analyze(a, sr, "before", ceiling_dbfs, target_lufs), analyze(b, sr, "after", ceiling_dbfs, target_lufs)
    keys = ("dur_s", "peak_dbfs", "true_peak_dbfs", "rms_dbfs", "lufs", "lra_db", "sag_db",
            "centroid_hz", "hf_db_4_10k", "zcr", "cpp", "hfn", "floor_db", "rt60_s",
            "onset_s", "end_dbfs")
    out = {}
    for k in keys:
        va, vb = ra.get(k), rb.get(k)
        if isinstance(va, (int, float)) and isinstance(vb, (int, float)):
            out[k] = {"before": va, "after": vb, "delta": round(vb - va, 3)}
    ka = {(r["kind"], r["severity"]) for r in ra["defects"]}
    kb = {(r["kind"], r["severity"]) for r in rb["defects"]}
    return {"metrics": out,
            "new_defects": sorted(kb - ka), "fixed_defects": sorted(ka - kb),
            "verdict_before": ra["verdict"], "verdict_after": rb["verdict"],
            "same_length": int(np.atleast_2d(a).shape[-1]) == int(np.atleast_2d(b).shape[-1]),
            "band_delta": [round(rb["band"]["bands"][i]["db"] - ra["band"]["bands"][i]["db"], 2)
                           for i in range(len(BAND_NAMES))]}


MEASURE_KEYS = ("dur_s", "lufs", "peak_dbfs", "crest_db", "centroid_hz", "cpp",
                "flatness", "sub_frac", "low_frac", "lowmid_frac", "mid_frac",
                "upper_frac", "high_frac", "zcr", "hf_db_4_10k", "rt60_s", "tilt_db")


def measure(x, sr, with_defects=False):
    """One dict of the numbers the gates speak in, for one signal. THE CANONICAL
    table: `characterize.py` writes it (that is how `accepted_corpus.json` and
    `ops_character.json` got their numbers), the audio door answers with it, and
    the colour laws in `gm_ab.json` are cut from it - so the number in a law, the
    number in the committed corpus, and the number the door reports are one
    number from one code path.

    Every band of `band_profile` is recorded BY NAME (`sub_frac` ... `high_frac`):
    the colour laws speak in band names, and `gm_set.accepted_law_problems` checks
    a law about the `low` band against the accepted file's `low` band, not a proxy.

    `with_defects` adds the defect rows as "kind/severity" strings. `defects` is a
    LIST of dicts, not a dict: the door's first `_measure` read it as
    `analyze(...)["defects"].get("summary")` and raised `AttributeError` on the
    first accepted file that carried a defect, so reading it is centralised here."""
    a = analyze(to_mono(x), sr)
    b = band_profile(to_mono(x), sr)
    fr = dict((q["name"], q["frac"]) for q in b["bands"])
    out = {"dur_s": a["dur_s"], "lufs": a["lufs"], "peak_dbfs": a["peak_dbfs"],
           "crest_db": round(a["peak_dbfs"] - a["lufs"], 2),
           "centroid_hz": b["centroid_hz"],
           "cpp": a["cpp"], "flatness": b["flatness"], "zcr": a["zcr"],
           "hf_db_4_10k": a["hf_db_4_10k"], "rt60_s": a.get("rt60_s"),
           "tilt_db": b["tilt_db"]}
    for name in BAND_NAMES:
        out[name + "_frac"] = fr.get(name)
    out = dict((k, (round(v, 5) if isinstance(v, float) else v))
               for k, v in out.items() if v is not None)
    if with_defects:
        out["defects"] = sorted(set("%s/%s" % (r["kind"], r["severity"])
                                    for r in a["defects"]))
        out["verdict"] = a["verdict"]
    return out


# ------------------------------------------------------------------- core ops
def gain(x, db=0.0):
    return (np.asarray(x, "float32") * (10.0 ** (db / 20.0))).astype("float32")


def normalize_peak(x, target_dbfs=-1.0):
    p = peak(x)
    if p < 1e-9:
        return np.asarray(x, "float32")
    return gain(x, target_dbfs - peak_dbfs(x))


def normalize_lufs(x, sr, target=-16.0):
    """Loudness to `target` LUFS (the game's asset law: every asset of a kind
    arrives at one loudness, so a set feels like one set). The gain is applied
    and then only PULLED DOWN if the peak would exceed -1 dBFS: the first
    version normalized the peak to -1 dBFS afterwards, which put the loudness
    back where it started (the verifier caught every style landing 3-5 dB over
    its target). A loudness-limited source can therefore land below target,
    with the shortfall bought back as headroom."""
    cur = lufs(x, sr)
    if cur <= -69.0:
        return np.asarray(x, "float32")
    y = gain(x, target - cur)
    pk = peak_dbfs(y)
    return gain(y, -1.0 - pk) if pk > -1.0 else y


def true_peak_limit(x, sr, ceiling_dbfs=-0.9, over=4, max_rounds=6, margin_db=0.05):
    """THE CEILING AS PROMISED: pure gain, applied until the TRUE peak (oversampled
    by `over`, the same measure the gate judges) sits at or under `ceiling_dbfs`.

    WHY THIS EXISTS (measured 2026-12-12, the P0.7 render round): `mix_level` settles
    the pair unconditionally by pulling the SAMPLE peak to the ceiling, and
    `normalize_lufs` does the same at -1 dBFS - while `defects` judges the TRUE peak
    (`true_peak_over`, HARD). The two numbers are not the same signal: a take EQ of
    +2.5 dB at 320 Hz (a body lift on a sword row) left the sample peak at exactly the
    -0.90 ceiling with the true peak at -0.39 dBFS, and the same trim at a different
    seed gave -0.10. Every row that lands on the ceiling is therefore a coin toss
    against a HARD defect, and the coin is the intersample ripple of whatever EQ the
    row happens to carry. Attenuation is pure gain - scale-invariant, no new
    discontinuity, no detail spent - so the guard costs loudness (reported, and the
    ladder's rung has 1.5 dB of tolerance) and buys the promise.

    Grows the file's headroom, never the other way: a file already under the ceiling
    is returned untouched with `gain_db` 0.0. `report.hit_cap` is True when
    `max_rounds` could not reach the ceiling, so the answer is honest about the
    residual.
    """
    y = np.asarray(x, "float32")
    ceil = float(ceiling_dbfs)
    if not -12.0 <= ceil <= 0.0:
        raise ValueError("ceiling_dbfs %s is outside -12..0 dBFS" % ceiling_dbfs)
    before = float(true_peak_dbfs(y, sr, over=over))
    rep = {"ceiling_dbfs": round(ceil, 3), "over": int(over),
           "true_peak_before_dbfs": round(before, 3), "true_peak_dbfs": round(before, 3),
           "gain_db": 0.0, "rounds": 0, "hit_cap": False}
    if before <= ceil:
        return y, rep
    total, rounds = 0.0, 0
    tp = before
    for _ in range(max(1, int(max_rounds))):
        rounds += 1
        want = ceil - tp - float(margin_db)
        y = gain(y, want)
        total += want
        tp = float(true_peak_dbfs(y, sr, over=over))
        if tp <= ceil:
            break
        if abs(want) < 0.01:                                  # the ripple stopped moving
            break
    rep.update({"true_peak_dbfs": round(tp, 3), "gain_db": round(total, 3),
                "rounds": rounds, "hit_cap": bool(tp > ceil),
                "lufs_cost_db": round(max(0.0, -total), 3)})
    return y, rep


def _norm_ceiling(x, sr, target=-18.0, ceiling_dbfs=-1.0):
    """Loudness to `target`, then the peak to `ceiling_dbfs` (never up). The
    generalization of normalize_lufs, whose -1 dBFS limit is hardcoded: the
    loudness is applied first and the ceiling is the only thing allowed to pull
    it down, so the pair (loudness, ceiling) is honoured in one step."""
    cur = lufs(x, sr)
    if cur <= -69.0:
        return np.asarray(x, "float32")
    y = gain(x, float(target) - cur)
    pk = peak_dbfs(y)
    return gain(y, float(ceiling_dbfs) - pk) if pk > float(ceiling_dbfs) else y


def loudness_match(x, sr, target=-18.0, ceiling_dbfs=-1.0, max_rounds=8,
                   ratio_max=12.0, knee_db=3.0, attack_ms=5.0, release_ms=150.0,
                   tol_db=0.35):
    """Land ON a loudness target with the peak ceiling respected, by taking
    crest factor out (compression) - not by accepting a quiet asset.

    This is the law `normalize_lufs` states, completed. normalize applies the
    gain and then only PULLS DOWN when the peak would exceed -1 dBFS, so a
    loudness-limited source lands below target with its peak at the ceiling.
    Measured on the game set (2026-12-04): a 0.5 s boot thud reads -26.03 LUFS
    at -1.00 dBFS against a -16 target, a 14 s dungeon drone -20.77, while a
    0.7 s creature squeal reaches -17.00 with 2.35 dB of headroom left. The
    spread across one kind was 6.9-9.8 dB, and by the kit's own cohesion law
    (one style = one loudness; cohesion is the spread a chain REMOVES) that set
    does not belong to itself.

    So the deficit is bought back here: normalize (loudness first, peak ceiling
    second, in one step - see _norm_ceiling), and while the target is out of
    reach, squeeze (threshold target - 8 dB, ratio rising with the deficit) and
    normalize again. The ceiling lives INSIDE the loop: applying it after the
    rounds spends the loudness the rounds bought, measured as target -14 at
    ceiling -6.5 landing -19.84 LUFS. Returns (y, report); `limit` is True when
    the rounds ran out first - an honest "this asset cannot be that loud at that
    ceiling", never a silent lie. Measured on the game set: every asset lands
    -18.00 LUFS with peaks -1.5..-4.4, crest 22-30 -> 15-16, cpp x0.82-1.01,
    and the set's loudness spread collapses from 6.9-9.8 dB to 0.18 dB.
    The chain has a crest FLOOR of about 13 dB on transient-heavy material (a
    5 ms attack lets the first 5 ms of a spike through, so the peak resists),
    which is the physics behind `limit`: a target that needs less crest than
    that - e.g. -14 LUFS at a -6.5 dBFS ceiling, which asks for 7.5 dB - flags
    limit True with the peak AT the ceiling, and never fakes the loudness.
    No RNG, so the same input lands the same number twice.
    """
    x2 = np.atleast_2d(np.asarray(x, "float64"))
    lin = lufs(x2, sr)
    if lin <= -69.0:                                    # silence: no loudness to move
        return x2.astype("float32"), {"rounds": 0, "lufs_in": -70.0, "lufs_out": -70.0,
                                      "target": float(target), "peak_dbfs": -200.0,
                                      "ceiling_dbfs": float(ceiling_dbfs),
                                      "crest_in_db": 0.0, "crest_out_db": 0.0,
                                      "ratio_last": 1.0, "limit": False}
    # the ceiling is the contract, so it is INSIDE the loop, not a pull-down after
    # it: normalize_lufs hardcodes its own -1 dBFS peak limit, so a ceiling of -6.5
    # (or -40, to test the flag) applied afterwards spends the loudness the squeeze
    # just bought (measured: target -14 at ceiling -6.5 landed -19.84 that way).
    y = _norm_ceiling(x2, sr, target, ceiling_dbfs)
    rounds, ratio_last = 0, 1.0
    while lufs(y, sr) < float(target) - float(tol_db) and rounds < int(max_rounds):
        deficit = float(target) - lufs(y, sr)
        ratio_last = min(float(ratio_max), 1.0 + 2.0 * deficit / max(float(knee_db), 0.5))
        y = compress(y, sr, thresh_db=float(target) - 8.0, ratio=ratio_last,
                     attack_ms=attack_ms, release_ms=release_ms, makeup=False)
        y = _norm_ceiling(y, sr, target, ceiling_dbfs)
        rounds += 1
    out = lufs(y, sr)
    return y.astype("float32"), {"rounds": int(rounds), "lufs_in": round(lin, 2),
                                 "lufs_out": round(out, 2), "target": float(target),
                                 "peak_dbfs": round(peak_dbfs(y), 2),
                                 "ceiling_dbfs": float(ceiling_dbfs),
                                 "crest_in_db": round(peak_dbfs(x2) - lin, 2),
                                 "crest_out_db": round(peak_dbfs(y) - out, 2),
                                 "ratio_last": round(ratio_last, 2),
                                 "limit": bool(out < float(target) - float(tol_db))}


def drc(x, sr, win_s=0.4, lo_pct=10.0, hi_pct=90.0):
    """Dynamic range in dB: the spread of the SHORT-TERM level (window RMS,
    `lo_pct`..`hi_pct` percentile). This is the DETAIL half of "the ideal volume
    for mixing and detail" - a compressor buys loudness by spending it, and the
    only number that shows the price is the spread left between the loud parts
    and the quiet parts of one asset (a 14 s dungeon bed measured 12.4 dB of
    range; the same bed after a hard squeeze is a brick, and its LUFS alone
    cannot tell the two apart). Windows, not frames: one number per asset, and
    the loudness ladder is one gain per asset too. The window SHRINKS to fit the
    asset (a 0.4 s window cannot measure a 0.6 s footstep: it asks for three
    windows and gets one, so every one-shot row would report 0.0 and the law
    would be a fiction), down to the kit's 3072-sample (64 ms) window floor,
    with a 75% overlap; material shorter than three of those windows reports
    range 0.0 with `n` 0. `win_s` is printed so a number is never read without
    its window."""
    m = to_mono(_2d(x))
    win = min(max(64, int(float(win_s) * float(sr))), int(len(m) / 3.5))
    win = max(3072, win)                                # the kit's window floor: 64 ms
    if len(m) < 3 * win:
        return {"lo_db": 0.0, "hi_db": 0.0, "range_db": 0.0, "n": 0,
                "win_s": round(win / float(sr), 4)}
    hop = max(1, int(win // 4))
    starts = np.arange(0, len(m) - win + 1, hop)
    e = np.sqrt(np.array([float(np.mean(m[s:s + win] ** 2)) for s in starts]) + 1e-12)
    db = 20.0 * np.log10(e)
    lo, hi = float(np.percentile(db, lo_pct)), float(np.percentile(db, hi_pct))
    return {"lo_db": round(lo, 2), "hi_db": round(hi, 2),
            "range_db": round(hi - lo, 2), "n": int(len(starts)),
            "win_s": round(win / float(sr), 4)}


def mix_level(x, sr, target=-16.0, ceiling_dbfs=-1.0, max_rounds=8,
              ratio_max=12.0, knee_db=3.0, attack_ms=5.0, release_ms=150.0,
              tol_db=0.35, max_gain_step_db=None, repair=True, declick_kw=None,
              declip_level=0.995):
    """THE level lane, which is the owner's ask written down (2026-12-08: "a
    loudness algorithm and a normalization function that MEASURES the audio
    stream and attempts to make it the ideal volume for mixing and detail -
    with both of those it might be easier to make some sounds louder without as
    much amplification"). It is three things `loudness_match` is not, and every
    one came off a measurement (temp/ears29.txt, temp/ears30.txt):

    1. IT REPAIRS FIRST. The raw engine renders sit at a worst-step score of
       1588 (median; max 15570) with 28 of 35 rows over 100, and the ladder
       raises them with a makeup gain of +10.0 dB median, +27.7 dB max, 13 of
       35 rows over +12 dB. That is the crackle the owner heard, and it is
       made in this lane, so it is repaired in this lane: `declick` on the raw
       render, then `declip` if the file arrives on the rail. Order was
       measured both ways on a shipped row: clean-then-louden scores 35.2,
       louden-then-clean 19.5 - the gain re-inflates what the repair left, so
       repair runs BEFORE the gain, and one more gentle pass cleans what the
       gain makes (the pass costs at most 0.4 dB of loudness on clean
       material; on the raw renders it costs up to 5.18 dB, and that is why it
       is up here, where the ladder can pay it back).
    2. IT ACCOUNTS FOR THE AMPLIFICATION. Loudness is a peak minus a crest, so
       the loudness this lane buys splits EXACTLY into two parts, and the
       report says which is which: `peak_gain_db` (peak_out - peak_in, the
       part that pushes the samples' tops, bounded by the ceiling) plus
       `crest_gain_db` (crest_in - crest_out, the part bought with
       compression). `gain_applied_db` is the gain this lane actually applied.
       With `max_gain_step_db` set, no round applies more than that and the
       rounds have to buy the rest with crest. That is the "more loud, less
       amplification" lever, and it is a number the runner can gate.
    3. IT MEASURES THE RESULT, INCLUDING THE DETAIL. `distance_db` (signed,
       target - lufs_out), `shortfall_db`, `peak_dbfs` against the ceiling,
       the crackle score in/out, and `drc_in_db`/`drc_out_db` - the spread
       between the loud and quiet parts of the asset, which is what "detail
       for mixing" means. `limit` True is an honest "this asset cannot be that
       loud at that ceiling", never a silent lie.

    THE SQUEEZE RUNS ONLY WHEN THE CEILING REFUSES (the first version squeezed
    every round and reached an EQUILIBRIUM under the target: a 12 dB capped gain
    step and the squeeze's loudness loss cancel, and the set landed at
    -25.06/-25.59/-25.75 LUFS against a -16.0 target, 16 rounds, 0 progress).
    Loudness needs no squeeze when the peak has room - a row whose peak sits at
    -21.34 dBFS can be 19.63 dB louder for free (`peak_gain_db`) - and a row
    that is already peak-limited is the one that has to pay crest.

    THE CEILING IS A PROMISE, NOT A LOOP CONDITION, AND THE RUNG HAS TWO
    DIRECTIONS (the chain replay of 2026-12-08, temp/ears33.txt): three rows that
    need NO loudness - stairs_stone, mon_large_hit_spell, amb_dungeon - arrive
    from the room convolution at -0.05 dBFS, take 0 rounds, so the rounds'
    ceiling test never runs, and they shipped over the -0.9 ceiling with a hard
    `true_peak_over` defect. amb_dungeon's bed also renders 4.31 dB OVER its
    -22.0 rung, takes no round (the loop only raises), and the ambient kind's
    loudness spread landed at 4.42 dB against a 1.0 gate. So the tail settles the
    pair UNCONDITIONALLY: pull the peak to the ceiling (the loudness it costs is
    counted in `ceiling_cost_db`, the peak move reported as `ceiling_pull_db`),
    then pull a hot row down to its rung (`attenuate_db`). A ladder puts a bed
    under a sword hit ON PURPOSE, so a hot row is as much a set failure as a
    quiet one. Attenuation is pure gain - scale-invariant, no new discontinuity,
    no detail spent - so the cap, which is a law about AMPLIFICATION, does not
    apply to it.

    MEASURED ON THE 35 GAME ROWS (temp/ears31.txt, ceiling -0.9): with
    `max_gain_step_db` 12.0 and `max_rounds` 16, `limit` fires on 0 of 35,
    |distance| is 0.08 dB median and 0.30 max, the per-kind loudness spread is
    0.00-0.30 dB (the gate is 1.0), the loudest file peaks at -0.90 dBFS (the
    ceiling, honoured), `peak_gain_db` is 3.52 median / 19.63 max,
    `crest_gain_db` 5.45 median / 14.30 max, and drc_out's 10th percentile is
    3.87 dB, so the set is loud without being a brick. THE CAP COSTS ROUNDS, not
    loudness: the same cap at `max_rounds` 8 leaves one row 6.70 dB short (a
    rounds exhaustion, not a crest floor), which is why 16 is the shipped
    default. And the repair is not decoration: unrepaired, sword_hit_monster
    lands -21.85 LUFS with its peak pinned at -7.73 dBFS because a pop is
    sitting on the rail - 6.69 dB of the mix the row could not buy - while the
    repaired row reaches -15.16 at -0.90 dBFS. Repair-first also lowers the
    crackle score on every sampled row (13 of 35 rows over 100, against 18 of 35
    unrepaired).

    Per kind the target comes from the game's loudness ladder (`lufs_by_kind`
    in the set spec), because a set is one set: the gate is the SPREAD within a
    kind, at most 1.0 dB. Chain: repair -> loudness rounds (normalize, and
    while the ceiling keeps the target out of reach, compress and normalize
    again - the ceiling lives inside the loop) -> final `declick` pass -> a
    small gain correction if that pass spent loudness beyond `tol_db`. Returns
    (y, report). No RNG: the same input lands the same number twice.
    """
    x2 = np.atleast_2d(np.asarray(x, "float64"))
    lin = lufs(x2, sr)
    st_in = step_stats(to_mono(x2), sr)
    d_in = drc(x2, sr)
    pk_in = peak_dbfs(x2)
    rep = {"target": float(target), "ceiling_dbfs": float(ceiling_dbfs),
           "tol_db": float(tol_db), "max_rounds": int(max_rounds),
           "ratio_max": float(ratio_max), "knee_db": float(knee_db),
           "attack_ms": float(attack_ms), "release_ms": float(release_ms),
           "max_gain_step_db": (None if max_gain_step_db is None
                                else float(max_gain_step_db)),
           "repair": bool(repair)}
    if lin <= -69.0:                                    # silence: no loudness to move
        rep.update({"lufs_in": -70.0, "lufs_out": -70.0, "lufs_repaired": -70.0,
                    "distance_db": 0.0,
                    "shortfall_db": 0.0, "rounds": 0, "ratio_last": 1.0,
                    "gain_steps": 0, "squeeze": 0,
                    "gain_applied_db": 0.0, "max_step_db": 0.0,
                    "attenuate_db": 0.0, "ceiling_pull_db": 0.0,
                    "ceiling_cost_db": 0.0,
                    "peak_dbfs": -200.0, "peak_in_dbfs": -200.0, "peak_gain_db": 0.0,
                    "crest_in_db": 0.0, "crest_out_db": 0.0, "crest_gain_db": 0.0,
                    "pops": 0, "clip_runs": 0, "score_in": st_in["score"],
                    "score_repaired": st_in["score"], "score_out": st_in["score"],
                    "drc_in_db": d_in["range_db"], "drc_in_n": d_in["n"],
                    "drc_in_win_s": d_in["win_s"],
                    "drc_out_db": d_in["range_db"], "drc_out_n": d_in["n"],
                    "drc_out_win_s": d_in["win_s"], "limit": False})
        return x2.astype("float32"), rep
    y = x2
    pops, clip_runs = 0, 0
    if repair:
        y, rdec = declick(y, sr, **(declick_kw or {}))
        pops = int(rdec["pops"])
        y = np.atleast_2d(np.asarray(y, "float64"))
        if int(clip_stats(y)["clipped"]) > 0:
            y, rcl = declip(y, sr, level=float(declip_level))
            y = np.atleast_2d(np.asarray(y, "float64"))
            clip_runs = int(rcl["runs"])
    l_rep = lufs(y, sr)
    score_rep = step_stats(to_mono(y), sr)["score"]
    rounds, squeeze, gain_steps, ratio_last = 0, 0, 0, 1.0
    cur, gain_applied, ceiling_cost = l_rep, 0.0, 0.0
    step_max = 0.0
    while cur < float(target) - float(tol_db) and rounds < int(max_rounds):
        # GAIN FIRST, in capped steps, and the squeeze runs ONLY when the peak
        # ceiling is what keeps the target out of reach. Measured why: a lane
        # that squeezes every round reaches an EQUILIBRIUM under the target -
        # the capped gain step and the squeeze's loudness loss cancel, and the
        # set landed -25.06/-25.59/-25.75 LUFS against a -16 target (16 rounds,
        # cap 12). The squeeze is the price of the CEILING, not of loudness: a
        # row whose peak is at -18 dBFS can be 17 dB louder for free, and the
        # row that is already peak-limited is the one that has to pay crest.
        deficit = float(target) - cur
        goal = float(target)
        if max_gain_step_db is not None:
            goal = min(goal, cur + float(max_gain_step_db))
        y = _norm_ceiling(y, sr, goal, ceiling_dbfs)
        applied = max(0.0, goal - cur)
        gain_applied += applied
        step_max = max(step_max, applied)
        gain_steps += 1
        after = lufs(y, sr)
        bit = goal - after                            # loudness the ceiling refused
        ceiling_cost += max(0.0, bit)
        rounds += 1
        cur = after
        if bit > float(tol_db) and cur < float(target) - float(tol_db):
            ratio_last = min(float(ratio_max), 1.0 + 2.0 * deficit / max(float(knee_db), 0.5))
            y = np.atleast_2d(np.asarray(compress(
                y, sr, thresh_db=float(target) - 8.0, ratio=ratio_last,
                attack_ms=attack_ms, release_ms=release_ms, makeup=False), "float64"))
            cur = lufs(y, sr)
            squeeze += 1
    if repair:
        y, r2 = declick(y, sr, **(declick_kw or {}))
        pops += int(r2["pops"])
        y = np.atleast_2d(np.asarray(y, "float64"))
        out = lufs(y, sr)
        if out < float(target) - float(tol_db):
            fix = min(float(max_gain_step_db or 6.0), float(target) - out)
            if fix > 0.0:
                y = np.atleast_2d(np.asarray(gain(y, fix), "float64"))
                gain_applied += fix
                step_max = max(step_max, fix)
                out = lufs(y, sr)
    else:
        out = lufs(y, sr)
    # THE CEILING IS A PROMISE, NOT A LOOP CONDITION. Measured in the chain
    # replay (temp/ears33.txt, 2026-12-08): stairs_stone, mon_large_hit_spell and
    # amb_dungeon arrive from the ROOM convolution at -0.05 dBFS, need NO
    # loudness (0 rounds), so the rounds' ceiling test never runs, and they ship
    # over the -0.9 ceiling with a hard `true_peak_over` defect. A ceiling that
    # is only honoured while the lane is raising loudness is not a ceiling.
    ceil_pull = 0.0
    pk = peak_dbfs(y)
    if pk > float(ceiling_dbfs):
        ceil_pull = round(pk - float(ceiling_dbfs), 2)
        y = np.atleast_2d(np.asarray(gain(y, float(ceiling_dbfs) - pk), "float64"))
        after_pk = lufs(y, sr)
        ceiling_cost += max(0.0, out - after_pk)
        out = after_pk
    # THE RUNG IS THE LAW IN BOTH DIRECTIONS. Same replay: amb_dungeon's bed
    # renders 4.31 dB OVER its -22.0 rung, takes no round (the loop only raises),
    # and the ambient kind's loudness spread lands at 4.42 dB against a 1.0 gate.
    # A ladder puts a bed under a sword hit ON PURPOSE, so a hot row is as much a
    # set failure as a quiet one. Attenuation is pure gain: it is scale-invariant
    # (it cannot raise the step score), it spends no detail, and it adds no
    # discontinuity, so it is not capped - the cap is a law about AMPLIFICATION.
    attenuate = 0.0
    if out > float(target) + float(tol_db):
        attenuate = round(out - float(target), 2)
        y = np.atleast_2d(np.asarray(gain(y, -attenuate), "float64"))
        out = lufs(y, sr)
    pk_out = peak_dbfs(y)
    crest_in, crest_out = pk_in - l_rep, pk_out - out
    d_out = drc(y, sr)
    rep.update({"lufs_in": round(lin, 2), "lufs_out": round(out, 2),
                "lufs_repaired": round(l_rep, 2),
                "distance_db": round(float(target) - out, 2),
                "shortfall_db": round(max(0.0, float(target) - out - float(tol_db)), 2),
                "rounds": int(rounds), "ratio_last": round(ratio_last, 2),
                "gain_applied_db": round(gain_applied, 2),
                "max_step_db": round(step_max, 2),
                "attenuate_db": round(attenuate, 2),
                "ceiling_pull_db": round(ceil_pull, 2),
                "gain_steps": int(gain_steps), "squeeze": int(squeeze),
                "ceiling_cost_db": round(ceiling_cost, 2),
                "peak_dbfs": round(pk_out, 2), "peak_in_dbfs": round(pk_in, 2),
                "peak_gain_db": round(pk_out - pk_in, 2),
                "crest_in_db": round(crest_in, 2), "crest_out_db": round(crest_out, 2),
                "crest_gain_db": round(crest_in - crest_out, 2),
                "pops": int(pops), "clip_runs": int(clip_runs),
                "score_in": st_in["score"], "score_repaired": score_rep,
                "score_out": step_stats(to_mono(y), sr)["score"],
                "drc_in_db": d_in["range_db"], "drc_in_n": d_in["n"],
                "drc_in_win_s": d_in["win_s"],
                "drc_out_db": d_out["range_db"], "drc_out_n": d_out["n"],
                "drc_out_win_s": d_out["win_s"],
                "limit": bool(out < float(target) - float(tol_db))})
    return y.astype("float32"), rep


def match_takes(xs, sr, ref_lufs=-30.0, ceiling_dbfs=-6.0, max_gain_db=24.0,
                names=None, refs=None, compress=False, tol_db=0.25):
    """Put every take of a layered asset on ONE loudness reference, so the
    recipe's dB numbers mean what they say.

    WHY (measured on the first layer run, 2026-12-09, arm A): the raw renders of
    ONE recipe arrive at -43.7..-18.5 LUFS, a 25 dB spread, so a take's
    `gain_db` is a number written on top of an uncontrolled level. Two gates
    fired for exactly that reason: the mix arrived WITH SAMPLES OVER FULL SCALE
    on the sword rows whose clang layer asks +3 dB ("the layers' gains keep the
    mix off the rail"), and a two-take hit reported a layer `rise_db` of 38.74,
    which is not an audibility finding, it is two takes with nothing in common.

    THE ARITHMETIC THIS MAKES TRUE. Two incoherent layers of EQUAL loudness sum
    +6.02 dB, so a layer g dB over the bed raises the mix inside its own span by
    10*log10(1+10^(g/10)): -3 dB -> 1.76, -5 -> 1.19, -7 -> 0.79, -9 -> 0.46,
    +3 -> 4.0 dB (measured through mix_layers_at, verify_dsp). That table is the
    layer recipe's design tool - it is how "an occasional bird, audible but not
    the story" becomes -3 dB and "an indiscernible laugh far away" becomes -9 dB
    - and it is only true when the layers start at one reference.

    THE GAIN IS PLAIN (`compress=False`, the default), because a global gain is
    ratio-preserving: the loop lane's seam laws (join slope, head/tail level
    step, band step at the wrap) are all ratios, so referencing a bed cannot
    create a click, a thump, or a wrap step. `compress=True` routes through
    `loudness_match` (crest out, ceiling inside the rounds) for a take that has
    to be loud at a tight ceiling.

    THE PEAK CEILING WINS. Raising a quiet take with a huge crest can push its
    peak past `ceiling_dbfs`; when it would, the gain is limited to
    `ceiling_dbfs - peak_in`, the take is reported `limited`, and its `lufs_out`
    stays under the reference. The spread is the report's headline: a take that
    cannot reach the reference is a take that needs a LOUDER RENDER, by name -
    the answer is never a hotter gain (the anti-brick law, P0.3d). A take needing
    more than `max_gain_db` is refused outright: a take at -60 LUFS is a failed
    render, and +30 dB of gain is precisely the crackle the owner's ears named.

    Returns (list of takes, report).
    """
    xs = [np.atleast_2d(np.asarray(x, "float32")) for x in xs]
    n = len(xs)
    if n == 0:
        raise ValueError("match_takes: no takes")
    sr = int(sr)
    if sr <= 0:
        raise ValueError("match_takes: sr must be positive, got %r" % (sr,))
    if not -90.0 <= float(ref_lufs) <= 0.0:
        raise ValueError("match_takes: ref_lufs must be -90..0 dBFS, got %r" % (ref_lufs,))
    if not -60.0 <= float(ceiling_dbfs) <= 0.0:
        raise ValueError("match_takes: ceiling_dbfs must be -60..0 dBFS, got %r"
                         % (ceiling_dbfs,))
    names = ["take%d" % i for i in range(n)] if names is None else [str(v) for v in names]
    refs = [ref_lufs] * n if refs is None else list(refs)
    if len(names) != n:
        raise ValueError("match_takes: %d takes, %d names" % (n, len(names)))
    if len(refs) != n:
        raise ValueError("match_takes: %d takes, %d refs" % (n, len(refs)))
    rows, out = [], []
    for i, x in enumerate(xs):
        ref = None if refs[i] is None else float(refs[i])
        if x.shape[-1] < 3072:
            # A take shorter than one loudness window cannot be LUFS-measured: that
            # is a fact about the METER (BS.1770 wants 3072 samples at 48 kHz), not a
            # verdict on the material. A 60 ms heel click is a legitimate take, and a
            # row that says `take_ref_lufs: false` has opted out of the reference for
            # it. Measured on run #1 (2026-12-10): the step rows' `click` take (2880
            # samples) raised this on all six candidates - the kit refused a design
            # it had written itself, on a take whose own gate (`min_rise_db`, measured
            # on its span) is the law that makes a heel click audible.
            if ref is None:
                p0 = round(peak_dbfs(x), 2)
                out.append(x)
                rows.append({"name": names[i], "ref_lufs": None, "lufs_in": None,
                             "lufs_out": None, "peak_in_dbfs": p0, "peak_out_dbfs": p0,
                             "gain_db": 0.0, "skipped": True, "unmeasurable": True,
                             "limited": False})
                continue
            raise ValueError("match_takes: take %r is shorter than one loudness window "
                             "(%d samples at %d Hz): a take this short cannot be measured"
                             % (names[i], x.shape[-1], sr))
        l0 = round(lufs(x, sr), 2)
        p0 = round(peak_dbfs(x), 2)
        if ref is None:
            out.append(x)
            rows.append({"name": names[i], "ref_lufs": None, "lufs_in": l0, "lufs_out": l0,
                         "peak_in_dbfs": p0, "peak_out_dbfs": p0, "gain_db": 0.0,
                         "skipped": True, "limited": False})
            continue
        if compress:
            y, _ = loudness_match(x, sr, target=ref, ceiling_dbfs=float(ceiling_dbfs),
                                  tol_db=float(tol_db))
            g = round(lufs(y, sr) - l0, 2)
        else:
            head = round(float(ceiling_dbfs) - p0, 2)
            g = round(float(ref) - l0, 2)
            if g > head:
                g = head
            y = gain(x, g)
        if abs(g) > float(max_gain_db):
            raise ValueError("match_takes: take %r needs %+.2f dB to sit at %s LUFS, over the "
                             "%s dB cap: a take this quiet (in at %s LUFS, peak %s dBFS) is a "
                             "failed render, and the answer is a louder generation, never a "
                             "hotter gain" % (names[i], g, ref, max_gain_db, l0, p0))
        l1 = round(lufs(y, sr), 2)
        p1 = round(peak_dbfs(y), 2)
        out.append(y)
        rows.append({"name": names[i], "ref_lufs": round(ref, 2), "lufs_in": l0, "lufs_out": l1,
                     "peak_in_dbfs": p0, "peak_out_dbfs": p1, "gain_db": g,
                     "skipped": False,
                     "limited": bool(l1 < ref - float(tol_db) and g < ref - l0)})
    ins = [r["lufs_in"] for r in rows if not r["skipped"]]
    outs = [r["lufs_out"] for r in rows if not r["skipped"]]
    return out, {"takes": rows, "n": n, "ref_lufs": float(ref_lufs),
                 "ceiling_dbfs": float(ceiling_dbfs), "max_gain_db": float(max_gain_db),
                 "compress": bool(compress),
                 "n_referenced": len(outs), "n_skipped": n - len(outs),
                 "n_limited": int(sum(1 for r in rows if r["limited"])),
                 "spread_in_db": (round(max(ins) - min(ins), 2) if len(ins) > 1 else 0.0),
                 "spread_out_db": (round(max(outs) - min(outs), 2) if len(outs) > 1 else 0.0),
                 "gain_max_db": (round(max(r["gain_db"] for r in rows), 2) if rows else 0.0)}


def fade(x, sr, in_s=0.0, out_s=0.0, shape="equal_power"):
    x = np.array(np.asarray(x, "float32"), copy=True)
    n = x.shape[-1]

    def curve(k, rising):
        t = np.linspace(0.0, 1.0, k)
        if shape == "linear":
            g = t if rising else 1.0 - t
        else:                                   # equal power: no dip in a xfade
            g = np.sin(0.5 * np.pi * (t if rising else 1.0 - t))
        return g.astype("float64")

    k = min(int(in_s * sr), n)
    if k > 1:
        x[..., :k] *= curve(k, True)
    k = min(int(out_s * sr), n)
    if k > 1:
        x[..., -k:] *= curve(k, False)
    return x.astype("float32")


def resample_poly(x, sr_in, sr_out):
    g = math.gcd(int(sr_in), int(sr_out))
    up, down = int(sr_out // g), int(sr_in // g)
    x = np.atleast_2d(np.asarray(x, "float64"))
    return np.stack([signal.resample_poly(ch, up, down) for ch in x]).astype("float32")


def resample(x, sr, sr_out, quality="HQ"):
    x = np.atleast_2d(np.asarray(x, "float32"))
    if int(sr) == int(sr_out):
        return x
    if HAVE_SOXR:
        return np.stack([soxr.resample(ch, sr, sr_out, quality=quality) for ch in x]).astype("float32")
    return resample_poly(x, sr, sr_out)


def time_stretch(x, factor, sr=None, win=2048, hop=512):
    """WSOLA time stretch (factor > 1 = longer), pitch preserved. Chosen over a
    phase vocoder for batch work: it keeps transients and does not smear the
    harmonics that cpp measures.

    The law, learned the expensive way (two bugs, both caught by the verifier):
      * The synthesis head advances by a FIXED `hop`; the analysis head advances
        by `hop / factor`, and its exact position is chosen by maximizing the
        correlation with the TAIL ALREADY SYNTHESIZED - that alignment is what
        preserves pitch. (The first version searched around the nominal input
        position and scored against the input frame: it time-scaled the local
        waveform, so stretching 0.8 shifted the pitch by +11.7 st.)
      * The analysis head is clamped to move forward, and the frame count is
        computed up front. (The first version placed the head at the best-match
        position, which on reverbed material sat behind the head: it walked
        backwards forever - a 0.6 s clip burned 600 s of CPU.)
    Deterministic: fixed grid, fixed search step, no randomness."""
    if abs(factor - 1.0) < 1e-6:
        return np.asarray(x, "float32")
    mono = np.ndim(x) == 1
    ch = np.atleast_2d(np.asarray(x, "float64"))
    hs = max(1, int(hop))                                   # synthesis hop (fixed)
    ha = max(1.0, hs / float(factor))                        # nominal analysis hop
    out = []
    w = np.hanning(win)
    search = win // 4
    for row in ch:
        n = len(row)
        frames = max(1, int((n - win) // ha) + 1)
        acc = np.zeros(int(n * factor) + 2 * win)
        accw = np.zeros_like(acc)
        placed = 0
        for k in range(frames):
            o = k * hs
            p = int(round(k * ha))
            if o + win > len(acc) or p + win > n:
                break
            best = p
            if o >= win:
                prev = acc[o - win:o]
                if np.abs(prev).max() > 1e-9:
                    bs, best = -1e30, p
                    for d in range(max(0, p - search), min(n - win, p + search) + 1, 8):
                        s = float(np.dot(prev * w, row[d:d + win] * w))
                        if s > bs:
                            bs, best = s, d
            acc[o:o + win] += row[best:best + win] * w
            accw[o:o + win] += w
            placed = o + win
        y = np.divide(acc, accw, out=np.zeros_like(acc), where=accw > 1e-6)
        out.append(y[:int(round(n * factor))])
    y = np.stack(out).astype("float32")
    return y[0] if mono else y


def pitch_shift(x, sr, st, method="wsola"):
    """Pitch in semitones, duration preserved: WSOLA-stretch by P (length n*P,
    pitch untouched), then a true resample read out at sr/P (length back to n,
    pitch x P). The batch form of the same decoupling the streaming VoiceFX does in
    one pass. `method` is kept in the signature for the door's sake, and only
    "wsola" shifts pitch: the phase-vocoder stretch (kit._pvoc_stretch) scales
    length AND content, so it is a rate lever, not a pitch lever - measured
    +3 st asked, -3 st delivered. Above ~3 st the ceiling law applies (the
    Halo ears law: it turns metallic); the verifier prints the cpp cost.
    """
    if abs(st) < 1e-6:
        return np.asarray(x, "float32")
    if str(method).lower() != "wsola":
        raise ValueError('pitch_shift method must be "wsola" (the pvoc path is a '
                         "rate lever: use time_stretch/rate_change for that)")
    P = 2.0 ** (st / 12.0)
    y = time_stretch(x, P)                          # length x P, pitch untouched
    n = np.atleast_2d(np.asarray(x)).shape[-1]
    # kit.resample scales length by sr_out/sr_in and content by sr_in/sr_out, so
    # reading the stretched clip out at sr/P compresses it back to length n and
    # multiplies the content by P (measured: pitch within 0.15 st of the ask,
    # length x 1.0000).
    y = resample(y, sr, int(round(sr / P)))
    y = np.atleast_2d(y)
    if y.shape[-1] < n:
        y = np.concatenate([y, np.zeros((y.shape[0], n - y.shape[-1]), y.dtype)], axis=-1)
    return (y[0] if np.ndim(x) == 1 else y)[..., :n].astype("float32")


def rate_change(x, sr, rate):
    """Speed WITHOUT pitch control is the honest name for resampling: length
    L/rate, pitch x rate (the game's cheap 'big monster = slower + lower' lever,
    and the free monster-language formant lever)."""
    if abs(rate - 1.0) < 1e-6:
        return np.asarray(x, "float32")
    y = resample(x, int(round(sr * rate)), sr)   # declared at sr*rate -> L/rate, pitch x rate
    return y.astype("float32")


def reverse(x):
    return np.ascontiguousarray(np.asarray(x, "float32")[..., ::-1])


def trim(x, sr, start=0.0, end=None, fade_s=0.0):
    x = np.atleast_2d(np.asarray(x, "float32"))
    a = max(0, int(start * sr))
    b = x.shape[-1] if end is None else min(x.shape[-1], int(end * sr))
    y = x[..., a:b]
    return fade(y, sr, fade_s, fade_s) if fade_s > 0 else y


def trim_to_onset(x, sr, pre_ms=5.0, rel=0.35):
    """Cut the head so the transient is at the start (a one-shot that begins in
    silence feels late in a game). pre_ms keeps a little lead."""
    x = np.atleast_2d(np.asarray(x, "float32"))
    i = onset_index(to_mono(x), sr, rel=rel)
    a = max(0, i - int(pre_ms / 1000.0 * sr))
    return x[..., a:]


def _rbj_peak(sr, fc, q, gain_db):
    A = 10.0 ** (gain_db / 40.0)
    w0 = 2 * np.pi * min(fc, sr / 2 - 1) / sr
    cw, sw = math.cos(w0), math.sin(w0)
    al = sw / (2.0 * q)
    b = np.array([1 + al * A, -2 * cw, 1 - al * A])
    a = np.array([1 + al / A, -2 * cw, 1 - al / A])
    b, a = b / a[0], a / a[0]
    if not (np.isfinite(b).all() and np.isfinite(a).all()):
        raise ValueError("unstable biquad (fc/q/gain)")
    return b, a


def _rbj_shelf(sr, fc, gain_db):
    """RBJ high shelf, Audio-EQ-Cookbook S=1. Keep the 2*sqrt(A)*alpha terms:
    dropping them made a hushed render overflow to NaN (Halo law)."""
    A = 10.0 ** (gain_db / 40.0)
    w0 = 2 * np.pi * min(fc, sr / 2 - 1) / sr
    cw, sw = math.cos(w0), math.sin(w0)
    al = sw / 2.0 * math.sqrt(2.0)
    sq = 2 * math.sqrt(A) * al
    b = np.array([A * ((A + 1) + (A - 1) * cw + sq), -2 * A * ((A - 1) + (A + 1) * cw),
                  A * ((A + 1) + (A - 1) * cw - sq)])
    a = np.array([(A + 1) - (A - 1) * cw + sq, 2 * ((A - 1) - (A + 1) * cw),
                  (A + 1) - (A - 1) * cw - sq])
    b, a = b / a[0], a / a[0]
    if not (np.isfinite(b).all() and np.isfinite(a).all()):
        raise ValueError("unstable shelf")
    return b, a


def eq_peak(x, sr, fc, gain_db, q=1.0):
    b, a = _rbj_peak(sr, fc, q, gain_db)
    return signal.lfilter(b, a, np.asarray(x, "float64"), axis=-1).astype("float32")


def shelf_high(x, sr, fc=4000.0, gain_db=0.0):
    b, a = _rbj_shelf(sr, fc, gain_db)
    return signal.lfilter(b, a, np.asarray(x, "float64"), axis=-1).astype("float32")


def eq3(x, sr, low_db=0.0, mid_db=0.0, high_db=0.0):
    if low_db:
        x = eq_peak(x, sr, 110.0, low_db, 0.7)
    if mid_db:
        x = eq_peak(x, sr, 1200.0, mid_db, 0.9)
    if high_db:
        x = shelf_high(x, sr, 4500.0, high_db)
    return x


def lowpass(x, sr, fc, order=4):
    sos = signal.butter(order, min(fc, sr / 2 - 1) / (sr / 2), "lowpass", output="sos")
    return signal.sosfiltfilt(sos, np.asarray(x, "float64"), axis=-1).astype("float32")


def highpass(x, sr, fc, order=4):
    sos = signal.butter(order, min(fc, sr / 2 - 1) / (sr / 2), "highpass", output="sos")
    return signal.sosfiltfilt(sos, np.asarray(x, "float64"), axis=-1).astype("float32")


def _envelope(x, sr, attack_ms, release_ms):
    e = np.abs(np.atleast_2d(np.asarray(x, "float64")))
    out = np.empty_like(e)
    ca = math.exp(-1.0 / (0.001 * attack_ms * sr))
    cr = math.exp(-1.0 / (0.001 * release_ms * sr))
    for ch in range(e.shape[0]):
        y = 0.0
        row = e[ch]
        for i in range(len(row)):
            v = row[i]
            y = y * (ca if v > y else cr) + v * (1.0 if v > y else 0.0)
            y = max(v, y * (ca if v > y else cr))
            out[ch, i] = y
    return out


def compress(x, sr, thresh_db=-18.0, ratio=3.0, attack_ms=8.0, release_ms=120.0,
             makeup=True):
    x = np.atleast_2d(np.asarray(x, "float64"))
    env = _envelope(x, sr, attack_ms, release_ms)
    db = 20 * np.log10(np.maximum(env, 1e-9))
    over = np.maximum(db - thresh_db, 0.0)
    g_db = -(over * (1.0 - 1.0 / max(ratio, 1.0)))
    y = x * (10.0 ** (g_db / 20.0))
    if makeup:
        y = y * (peak(x) / max(peak(y), 1e-9))
    return y.astype("float32")


def gate(x, sr, thresh_db=-45.0, atten_db=-24.0, ramp_s=0.02, mask=None):
    """Soft noise gate. mask (from speech_mask) is the honest way: gate the
    regions the mask calls non-speech, leave speech (and whisper breath, which
    lives inside the mask) alone."""
    x = np.asarray(x, "float64")
    if mask is None:
        env = _envelope(x, sr, 5.0, 60.0)[0]
        mask = env > (10.0 ** (thresh_db / 20.0))
    return denoise(x, sr, mask, atten=10.0 ** (atten_db / 20.0), ramp_s=ramp_s).astype("float32")


def level_flatten(x, sr, target=None, window_s=2.0, hop_s=0.25, max_gain_db=12.0,
                  ramp_s=1.0, edge_s=1.0):
    """Make an ambience bed's LOUDNESS steady, as (y, report).

    Why this op exists, measured: the engine's beds are not steady. Run #3's
    amb_dungeon momentary loudness falls 28.48 dB across its 14 s, amb_tavern
    8.44 dB. A bed that decays INSIDE its own loop pumps on every cycle - that is
    exactly what the sagging law (sag_db) listens for - and neither the period
    crop nor the crossfade can fix it, because the decay is in the material.

    The gain is ONE curve across both channels (the stereo image survives),
    measured from `lufs_series` on a `window_s` window, clamped to
    +-`max_gain_db`, smoothed so nothing moves faster than `ramp_s`, and FORCED
    TO THE SAME VALUE AT BOTH ENDS over `edge_s`: for a loop the head and the
    tail must get the same gain, because a gain difference between them IS the
    level step the seam law measures. `target` defaults to the series' own
    median, so the op evens the bed without changing its level - the loudness
    lane (loudness_match) owns the level, and it is ONE global gain, which is
    precisely what cannot even a sag.

    No RNG: the same bed flattens the same way.
    """
    x0 = np.atleast_2d(np.asarray(x, "float64"))
    n = x0.shape[-1]
    times, mom, _short = lufs_series(x0, sr, win_s=window_s, hop_s=hop_s)
    live = mom[mom > -70.0]
    if live.size < 3:
        return x0.astype("float32"), {"changed": False, "frames": int(mom.size),
                                      "reason": "too short to measure a loudness series"}

    def _smooth(v, w):
        if w <= 1 or v.size < 2:
            return v.copy()
        w = w + 1 if w % 2 == 0 else w
        pad = (w - 1) // 2
        vp = np.concatenate([np.full(pad, v[0]), v, np.full(pad, v[-1])])
        return np.convolve(vp, np.ones(w) / float(w), mode="valid")

    tgt = float(np.median(live)) if target is None else float(target)
    g = np.clip(tgt - mom, -float(max_gain_db), float(max_gain_db))
    g = _smooth(g, max(1, int(round(float(ramp_s) / max(float(hop_s), 1e-6)))))
    ne = max(1, int(round(float(edge_s) / max(float(hop_s), 1e-6))))
    edge = None
    if 2 * ne < g.size:
        e0, e1 = float(g[:ne].mean()), float(g[-ne:].mean())
        edge = 0.5 * (e0 + e1)
        r = np.linspace(0.0, 1.0, ne)
        g[:ne] = edge + (g[:ne] - edge) * r        # head starts AT the edge gain
        g[-ne:] = edge + (g[-ne:] - edge) * (1.0 - r)   # tail ends AT the same one
    tc = times + float(window_s) / 2.0             # a frame describes its window centre
    gs = np.interp(np.arange(n) / float(sr), tc, g, left=g[0], right=g[-1])
    y = (x0 * (10.0 ** (gs / 20.0))[None, :]).astype("float32")
    a, b = lufs_profile(x0, sr), lufs_profile(y, sr)
    return y, {"changed": True, "target_lufs": round(tgt, 2), "frames": int(g.size),
               "window_s": round(float(window_s), 3), "edge_s": round(float(edge_s), 3),
               "gain_min_db": round(float(np.min(g)), 2), "gain_max_db": round(float(np.max(g)), 2),
               "gain_edge_db": round(edge, 2) if edge is not None else None,
               "sag_db_in": a["sag_db"], "sag_db_out": b["sag_db"],
               "lufs_mom_min_in": a["lufs_mom_min"], "lufs_mom_min_out": b["lufs_mom_min"],
               "lufs_mom_max_in": a["lufs_mom_max"], "lufs_mom_max_out": b["lufs_mom_max"],
               "lufs_mom_std_in": a["lufs_mom_std"], "lufs_mom_std_out": b["lufs_mom_std"]}


# ------------------------------------------------ hygiene (ported, voice-roleplay)
def speech_mask(x, sr, hop=0.010, min_sil=0.25, min_speech=0.12):
    """Frame-energy VAD, RELATIVE (floor = p10, hi = p90, threshold between):
    works on whispered audio, where absolute thresholds and whisper timestamps
    both fail (Halo: 'non-speech' came back empty and the denoiser no-op'd)."""
    x = to_mono(x)
    h = max(1, int(hop * sr))
    n = max(1, len(x) // h)
    e = np.sqrt((x[:n * h].reshape(n, h) ** 2).mean(1) + 1e-12)
    e_d = 20 * np.log10(e)
    thr = np.percentile(e_d, 10) + 0.45 * (np.percentile(e_d, 90) - np.percentile(e_d, 10))
    sp = e_d > thr
    d = np.flatnonzero(np.diff(sp.astype(np.int8))) + 1
    b = np.concatenate(([0], d, [n]))
    runs = [(b[i], b[i + 1], bool(sp[b[i]])) for i in range(len(b) - 1)]
    mf, ms = int(min_sil / hop), int(min_speech / hop)
    changed = True
    while changed:
        changed = False
        for i, (s, e_, v) in enumerate(runs):
            if not v and e_ - s < mf:
                runs[i] = (s, e_, True)
                changed = True
    runs = [(s, e_, v) for (s, e_, v) in runs if v or e_ - s >= ms]
    m = (np.concatenate([np.full(e_ - s, v, bool) for s, e_, v in runs])
         if runs else np.ones(n, bool))
    rep = np.repeat(m, h)
    out = np.zeros(len(x), bool)
    out[:len(rep)] = rep[:len(x)]
    return out


def denoise(x, sr, mask=None, atten=0.06, ramp_s=0.02):
    """Attenuate non-speech stretches to ~6% with 20 ms ramps (soft: no gate
    chirp). Applied to a SOURCE, this kills the hiss a generative engine would
    otherwise imitate from its own reference."""
    x = np.asarray(x, "float64")
    mono = np.ndim(x) == 1
    m = speech_mask(to_mono(x), sr) if mask is None else mask
    w = max(1, int(ramp_s * sr))
    edges = np.convolve(m.astype(np.float64), np.ones(2 * w + 1), "same")
    ramp = np.clip(edges / (2 * w + 1), 0.0, 1.0)
    y = x * (atten + (1.0 - atten) * ramp)
    return y.astype("float32") if mono else y.astype("float32")


def declick(x, sr, dev=6.0, max_pop_s=0.0012, passes=2, min_level=0.002,
            slew_min=0.6, win=8):
    """Repair isolated sample POPS - the crackle a generative audio engine
    leaves in its own output. Measured on the game set (2026-12-08,
    temp/ears29.txt): the RAW engine renders sit at a worst-step score of 1588
    (median, max 15570) and 28 of 35 score over 100, while the shipped files
    read 52 - the engine is clicky, and the loudness ladder then raises those
    clicks by up to +27.7 dB (median +10.0 dB, 13 of 35 rows over +12 dB). So
    the crackle the owner heard is made here, and it is repaired here, BEFORE
    the ladder: clean first, then make loud, never the reverse.

    Law of the lane: a pop is a sample (or a short run) that satisfies THREE
    tests at once - (a) it departs from the INTERPOLATION of its neighbours by
    more than `dev` robust sigmas, (b) the excursion is over `min_level` in
    absolute terms, (c) the excursion is a DISCONTINUITY against the local
    level: `|dx| / local peak` over +/-`win` samples above `slew_min`, the same
    slew number `step_stats` publishes. Plus a length bound: the run is no
    longer than `max_pop_s`.

    (c) is the test that keeps the PRODUCT, and it is measured: without it the
    first pass reported 20 447 pops on a 1.30 s footstep - a third of the file,
    i.e. the scuff itself, the thing the row is for. A footstep, a sword clang
    and a burst of rats are BROADBAND, so their per-sample steps are huge
    against the file's median step (that is what `score` sees: the 112 accepted
    rows run to score 219 and slew 1.983) and a sigma test alone calls the
    texture a defect. A pop is not loud, it is IMPOSSIBLE: a band-limited
    signal cannot step faster than 2*pi*f_max/sr of its own local level, and the
    injected one-sample click saturates slew at exactly 2.000 on a quiet bed
    while the accepted rows top out at 1.983 (temp/ears3.txt).

    THE SWEEP THAT SET THE DEFAULT (temp/ears31.txt, the 35 raw engine renders):
    `slew_min` 0.0 repairs 147 484 samples and costs a designed 20 ms click
    4.57 dB of peak and 3.49 dB of energy; 0.3 repairs 10 620 at 0.00 dB cost;
    0.6 repairs 1 880 at 0.00 dB cost (every designed row - click, thump, sweep,
    sparkle, tone, noise - is byte-for-byte untouched); 1.0 repairs 282. So 0.6
    is the law: it takes the discontinuities (an injected pop at 0.9 and 0.5 of
    full scale is repaired, score 66.0 -> 1.4 and 29.2 -> 1.4) and leaves the
    texture (a 0.25 pop, slew 0.30, is LEFT, as the calibration says it must be:
    no statistic separates a soft pop from a good transient on this material).

    It is also not the crackle meter. The raw renders sit at score 1588 median
    and `declick` at 0.6 moves the median to 1344, because a score of 1588 on a
    scuff, a roar or a rat swarm IS the material: `score` is max step over
    median step, and broadband material has a small median step. The two
    numbers that do report the owner's "overamplification clipping crackles"
    are the CEILING (a pop at the rail pins the peak, and the ladder then
    refuses the loudness: sword_hit_monster lands -21.85 LUFS against a -15.0
    target with peak -7.73 dBFS unrepaired, -15.16 with peak -0.90 repaired) and
    the CLIP RUNS (`clip_stats`). Repair first, then make loud, never the
    reverse; and judge the repair by `pops`, `slew` and the loudness it unlocks.

    The excursion is replaced by a linear interpolation between the two samples
    outside the run - the endpoints are real samples, so no splice step is
    added, which is the seam law of `loop_close` applied to a repair. Runs
    longer than `max_pop_s` are LEFT ALONE and counted in `skipped_runs`: a
    long excursion is a designed transient (a sword, a click sample), not a
    defect. Per channel, stereo-independent. Returns (y, report) - the op
    registered in `OPS` is the signal half, and `step_stats`/`defects` are the
    proof: `score_in`/`score_out` are printed so the repair is measured, not
    asserted."""
    a = np.asarray(x, "float64")
    mono = a.ndim == 1
    rows = np.atleast_2d(a).astype("float64")
    max_len = max(1, int(round(float(max_pop_s) * float(sr))))
    rep = {"pops": 0, "samples": 0, "skipped_runs": 0, "passes": 0,
           "max_dev": 0.0, "max_slew": 0.0, "dev": float(dev),
           "slew_min": float(slew_min), "min_level": float(min_level),
           "max_pop_s": float(max_pop_s),
           "score_in": round(float(step_stats(to_mono(rows), sr)["score"]), 2)}
    for c in range(rows.shape[0]):
        ch = rows[c]
        n = len(ch)
        for _ in range(max(1, int(passes))):
            if n < 4:
                break
            pred = np.empty(n)
            pred[0], pred[-1] = ch[0], ch[-1]
            pred[1:-1] = 0.5 * (ch[:-2] + ch[2:])
            e = np.abs(ch - pred)
            sl = e / (_local_peak(ch, max(1, int(win))) + 1e-9)
            med = float(np.median(e))
            mad = float(np.median(np.abs(e - med))) + 1e-12
            hot = ((e - med > float(dev) * 1.4826 * mad) & (e > float(min_level))
                   & (sl > float(slew_min)))
            if not hot.any():
                break
            edge = np.flatnonzero(np.diff(np.r_[0, hot.astype(np.int8), 0]))
            fixed = 0
            for a_, b_ in zip(edge[::2], edge[1::2]):
                lo, hi = a_ - 1, b_
                if b_ - a_ > max_len or lo < 0 or hi >= n:
                    rep["skipped_runs"] += 1
                    continue
                span = hi - lo
                ramp = np.arange(1, span) / float(span)
                ch[lo + 1:hi] = ch[lo] + (ch[hi] - ch[lo]) * ramp
                rep["pops"] += 1
                rep["samples"] += b_ - a_
                rep["max_dev"] = max(rep["max_dev"], float(e[a_:b_].max()))
                rep["max_slew"] = max(rep["max_slew"], float(sl[a_:b_].max()))
                fixed += 1
            if not fixed:
                break
            rep["passes"] += 1
    rep["score_out"] = round(float(step_stats(to_mono(rows), sr)["score"]), 2)
    y = rows[0] if mono else rows
    return y.astype("float32"), rep


def declip(x, sr, level=0.995, min_run=2, slope_span=2, headroom_db=0.0):
    """Rebuild hard-clipped flat tops (runs of `min_run` samples at or above
    `level`) as a BOUNDED cubic Hermite arch through the two samples outside the
    run, with the end slopes taken from the surrounding signal (`slope_span`
    samples back) and the arch's top capped at `level x 10**(headroom_db/20)`.

    A flat top is a lost waveform, so this op takes the RAIL off it: the flat
    run becomes a bounded arch at the same level, `clipped` and `flat` go to 0,
    the peak does not move, and the file stops touching the ceiling - which is
    what lets the loudness lane raise it at all. Measured on an injected sine
    driven to 1.6 and hard-clipped (temp/ears31.txt): flat 27 500 -> 0, clipped
    27 300 -> 0, peak 0.00 -> -0.04 dBFS, LUFS -7.13 -> -7.18, and a second
    pass reports `runs` 0 (idempotent, because the cap sits a hair under
    `level` so the output never re-triggers the op's own detector).

    THE CAP IS THE LAW, and it is a measured law - and it bounds what the op may
    claim. The first version had no cap, and its tangents scaled with the WHOLE
    run, so a 200-sample run on a sine driven to 3.0 rode the curve to +8.68
    dBFS, raised the file's LUFS by 6.19 dB, and left the clip detector firing
    on the op's own overshoot (`clipped 38000 -> 38000`); it also threw away
    19.31 dB of the 4-12 kHz band, which looked like a repair. It was not: on a
    hard-clipped wave the anchors of every run are ALREADY on the rail, so the
    arch height the cap allows is zero, and that "HF drop" was the op inventing
    a peak the file does not have. With the cap the band moves 0.19-0.85 dB,
    i.e. not at all: a clipped wave's true peak is GONE from the samples, and
    inventing it makes every later gain stage hotter. `hf_in`/`hf_out` against
    `peak_in`/`peak_out` is printed so the limit is visible, not asserted.

    Runs whose anchors are already at the cap are skipped (`skipped_runs`), as
    are runs at the file edges: no anchor to interpolate between. The tangents
    are capped by the arch's own height (`4 x (cap - top anchor)`), so a long
    run gets a gentle arch and a 2-sample run keeps its real slope. Per channel.
    Returns (y, report) with `clipped_in`/`clipped_out` (the 0.999 rail),
    `flat_in`/`flat_out` (samples at `level`), `runs`/`skipped_runs`,
    `peak_in`/`peak_out`, `hf_in`/`hf_out`, `cap`."""
    a = np.asarray(x, "float64")
    mono = a.ndim == 1
    rows = np.atleast_2d(a).astype("float64")
    span_s = max(1, int(slope_span))
    lv = float(level)
    cap = min(1.0, lv * (10.0 ** (float(headroom_db) / 20.0))) * (1.0 - 1e-4)
    bp_in = band_profile(to_mono(rows), sr)
    rep = {"runs": 0, "samples": 0, "skipped_runs": 0, "level": lv,
           "headroom_db": float(headroom_db), "cap": round(cap, 6),
           "clipped_in": int(clip_stats(rows)["clipped"]),
           "flat_in": int((np.abs(rows) >= lv).sum()),
           "peak_in": round(peak_dbfs(rows), 2),
           "hf_in": float(bp_in["bands"][-1]["db"])}
    for c in range(rows.shape[0]):
        ch = rows[c]
        n = len(ch)
        hot = np.abs(ch) >= lv
        if not hot.any():
            continue
        edge = np.flatnonzero(np.diff(np.r_[0, hot.astype(np.int8), 0]))
        for a_, b_ in zip(edge[::2], edge[1::2]):
            if b_ - a_ < int(min_run):
                continue
            lo, hi = a_ - 1, b_
            if lo < 0 or hi >= n:
                rep["skipped_runs"] += 1
                continue
            s = 1.0 if float(ch[a_:b_].mean()) >= 0.0 else -1.0
            v = s * ch                                  # work in the run's sign
            a0, a1 = float(v[lo]), float(v[hi])
            top = max(a0, a1)
            if top >= cap:
                rep["skipped_runs"] += 1               # anchor already at the cap
                continue
            li = max(0, lo - span_s)
            ri = min(n - 1, hi + span_s)
            run = float(hi - lo)
            # a real slope needs two distinct samples; at a file edge there is
            # none, so start (or end) flat rather than divide by zero
            m0 = (v[lo] - v[li]) / float(lo - li) * run if lo > li else 0.0
            m1 = (v[ri] - v[hi]) / float(ri - hi) * run if ri > hi else 0.0
            mcap = 4.0 * (cap - top)
            m0 = float(np.clip(m0, -mcap, mcap))
            m1 = float(np.clip(m1, -mcap, mcap))
            u = np.arange(1, hi - lo) / run
            h00 = 2.0 * u ** 3 - 3.0 * u ** 2 + 1.0
            h10 = u ** 3 - 2.0 * u ** 2 + u
            h01 = -2.0 * u ** 3 + 3.0 * u ** 2
            h11 = u ** 3 - u ** 2
            arch = h00 * a0 + h10 * m0 + h01 * a1 + h11 * m1
            ch[lo + 1:hi] = s * np.clip(arch, min(a0, a1), cap)
            rep["runs"] += 1
            rep["samples"] += b_ - a_
    rep["clipped_out"] = int(clip_stats(rows)["clipped"])
    rep["flat_out"] = int((np.abs(rows) >= lv).sum())
    rep["peak_out"] = round(peak_dbfs(rows), 2)
    rep["hf_out"] = float(band_profile(to_mono(rows), sr)["bands"][-1]["db"])
    y = rows[0] if mono else rows
    return y.astype("float32"), rep


def _env_at(rows, sr, win_ms=5.0):
    """Short-window RMS envelope, one value per sample. 5 ms is the window the
    click law listens on, so a repair that hunts for "where the decay starts"
    and the ear that flags a click agree on the same shape."""
    n = max(1, int(round(float(sr) * float(win_ms) / 1000.0)))
    k = np.ones(n, "float64") / float(n)
    return np.stack([np.sqrt(np.convolve(np.asarray(ch, "float64") ** 2, k, mode="same"))
                     for ch in np.atleast_2d(np.asarray(rows, "float64"))])


def extend_tail(x, sr, add_s=0.30, split_db=-18.0, xf_ms=20.0, max_factor=4.0,
                min_tail_s=0.12, win=2048, hop=512):
    """Make a one-shot LONGER by `add_s` seconds without touching its onset: the
    audible decay (the envelope after `split_db` under the peak, up to the last
    audible sample) gets WSOLA-stretched (pitch kept, the `time_stretch` law) and
    equal-GAIN crossfaded back in; the file's own ending is kept behind it.
    Returns (y, report).

    Why a length edit is a separate op (the owner's ask: an animation is 1.9 s
    and the asset is 1.5 s): `time_stretch` of the whole file moves the onset
    grid and slows the attack, and `rate_change` shifts pitch. Here the attack is
    bit-identical (`rep.split_s - rep.xf_ms/1000` samples unchanged to the
    sample, measured) and only the decay grows. The P0.4 self-proving law: the
    length is the ask (the crossfade is folded INTO the factor), the attack is
    identical, and `compare` reports no new hard/soft row.

    The cap law, which the measurement forced (this is the destroyed-band law
    seen from the other side: some asks are a RE-RENDER, not an edit):
      * `max_factor` (4x by default) is the honesty cap. `rep.max_add_s` is the
        most this asset can gain - the audible decay x (max_factor - 1) - and an
        ask beyond it lands SHORT with `rep.short_s` naming the gap. Nothing is
        fabricated to hit a length.
      * when the audible decay is shorter than `min_tail_s` (and a `win`), the op
        REFUSES: `rep.refused` with a reason. `sword_hit_monster` is the measured
        case: its 5 ms RMS peak sits at 0.5787 s of a 0.600 s file, so its
        "decay" is 24 samples, and a WSOLA of 24 samples is one window plus the
        unplaced grid - digital silence, which the `dropout` law caught at 74 ms.
        A file with no decay to stretch is re-rendered at the asked length.
      * the last samples of a WSOLA output are window-sum tails (digital
        silence), so the stretched segment is cut at its last audible sample; a
        deficit of at most one window is filled by continuing the decay (a ramp
        from the last AUDIBLE sample), and a silent ending is never padded with
        silence. Both facts came out of `dropout` HARD rows on `step_walk`,
        `sword_hit_monster` and `loot_chest` (measured).
      * the join is equal GAIN, not equal power: see `inpaint` - an equal-power
      crossfade of two in-phase signals at full amplitude lands +6 dB over them,
      which on a file at the -0.9 dBFS ceiling is a `clipping` row."""
    rows = np.atleast_2d(np.asarray(x, "float64"))
    mono = np.ndim(x) == 1
    n = int(rows.shape[1])
    rep = {"add_asked_s": round(float(add_s), 4), "add_s": 0.0, "split_s": None,
           "tail_s": 0.0, "factor": 1.0, "xf_ms": 0.0, "capped": False,
           "refused": False, "reason": "", "max_add_s": 0.0, "short_s": 0.0}
    add = int(round(float(add_s) * sr))
    if add <= 0 or n < 8:
        rep["reason"] = "nothing asked (add_s <= 0) or the file is too short"
        return (rows[0] if mono else rows).astype("float32"), rep
    e = _env_at(rows, sr).max(axis=0)
    i_pk = int(np.argmax(e))
    thr = float(e[i_pk]) * 10.0 ** (float(split_db) / 20.0)
    after = np.nonzero(e[i_pk + 1:] <= thr)[0]
    split = (i_pk + 1 + int(after[0])) if len(after) else int(0.6 * n)
    split = int(min(max(split, i_pk + 1), n - 1))
    loud = np.nonzero(e > 1e-7)[0]
    aud = int(loud[-1]) if len(loud) else n - 1            # the last audible sample
    aud = max(aud, split + 1)
    stretchable = aud - split
    need_tail = int(max(float(min_tail_s) * sr, win))
    xf = int(round(float(xf_ms) / 1000.0 * sr))
    xf = int(max(2, min(xf, max(2, stretchable // 2), max(2, split // 2))))
    max_add = max(0.0, (stretchable * (float(max_factor) - 1.0) - xf) / float(sr))
    rep.update({"split_s": round(split / float(sr), 4), "tail_s": round(stretchable / float(sr), 4),
                "xf_ms": round(1000.0 * xf / sr, 2), "max_add_s": round(max_add, 4)})
    if stretchable < need_tail:
        rep.update({"refused": True,
                    "reason": "no decay to stretch: the audible decay is %.1f ms (this op needs "
                              "%d ms) and reaches at most +%.3f s at %sx - re-render at the "
                              "asked length" % (
                                  1000.0 * stretchable / sr, int(1000.0 * need_tail / sr),
                                  max_add, float(max_factor))})
        return (rows[0] if mono else rows).astype("float32"), rep
    want = n + add
    factor = (stretchable + add + xf) / float(stretchable)
    if factor > float(max_factor):
        factor, rep["capped"] = float(max_factor), True
    t = np.linspace(0.0, 1.0, xf)
    hi, lo = t, 1.0 - t                                     # equal GAIN: the peak law
    outs = []
    for ch in rows:
        head = ch[:split]
        tail = np.atleast_2d(time_stretch(ch[split:aud], factor, win=win, hop=hop))[0]
        nz = np.nonzero(np.abs(tail) > 1e-6)[0]
        if len(nz) and tail.shape[0] - int(nz[-1]) > 2:
            tail = tail[:int(nz[-1]) + 1]        # the WSOLA grid's unplaced zeros
        k = int(min(xf, len(head), len(tail)))
        if k < 2:
            outs.append(np.concatenate([head, tail, ch[aud:]]))
            continue
        fade = head[-k:] * lo[:k] + tail[:k] * hi[:k]
        outs.append(np.concatenate([head[:-k], fade, tail[k:], ch[aud:]]))
    y = np.stack(outs)
    filled = False
    if y.shape[1] > want:
        y = y[:, :want]                                       # a decay end: a cut is safe
    elif want - y.shape[1] <= max(4 * win, int(0.05 * sr)):
        # the deficit left by the trim is filled by CONTINUING the decay (a ramp
        # from the last audible sample: the same physics the file is already
        # doing); a bigger deficit is NOT fabricated, it is reported as
        # rep.short_s, and a silent ending is never padded with silence (that is
        # a `dropout` row, measured)
        nz = np.nonzero(np.abs(y).max(axis=0) > 1e-6)[0]
        if len(nz):
            d = want - y.shape[1]
            g = np.linspace(1.0, 0.0, d)                      # the decay continues
            y = np.concatenate([y, y[:, int(nz[-1]):int(nz[-1]) + 1] * g], axis=1)
            filled = True
    if filled:
        fo = int(min(0.012 * sr, max(2, y.shape[1] // 4)))     # the set's fade_out_s
        fo_hi = np.cos(0.5 * np.pi * np.linspace(0.0, 1.0, fo))
        y[:, -fo:] = y[:, -fo:] * fo_hi
    rep.update({"add_s": round((y.shape[1] - n) / float(sr), 4),
                "factor": round(factor, 4),
                "short_s": round(max(0.0, want - y.shape[1]) / float(sr), 4)})
    y = y[0] if mono else y
    return y.astype("float32"), rep


def _spans_pairs(spans):
    """[[t0,t1],...] (the door's JSON) or "t0,t1,t2,t3" (the CLI), in seconds."""
    v = _numlist(spans)
    if not v:
        return []
    if isinstance(v[0], (list, tuple)):
        return [(float(z[0]), float(z[1])) for z in v]
    if len(v) % 2:
        raise ValueError("inpaint spans are pairs: [t0,t1,...] in seconds")
    return [(float(v[i]), float(v[i + 1])) for i in range(0, len(v), 2)]


def inpaint(x, sr, spans=None, mode="neighbour", xf_ms=10.0, src=None,
            search_s=0.30, align=True, hop=256):
    """Fill masked time spans with material borrowed from OUTSIDE the hole, joined
    at both edges by an equal-GAIN crossfade. Returns (y, report).

    Two sources, both real repairs (the P0.4 law: the mask must stop being what
    it was, and `compare` must report no new defect at the seams):
      * `mode="neighbour"` (the default, 0 GPU): the span of equal length from
        the SAME file, the side with the more energy (a chopped render's dropout
        in the middle of a decay has a living neighbourhood; the law's zeros are
        >= 3 ms, so this is the op that clears the `dropout` row).
      * `mode="take"`: the same moment from a SIBLING take (`src`: a path or an
        array, resampled to `sr`). With `align` the pre-hole context (the last
        `search_s`) is matched against the sibling by normalized
        cross-correlation on a `hop`-sample grid, so the fill is the audio that
        WOULD have been there in the other take - the kit's `match_takes` idea
        pointed at one hole.
    The report names the source of every span (mode, source start, lag, corr),
    because a fill is a claim about the material, not a texture generator: a
    `worst_step` INFO row at the join is the pointer, and the op that cannot
    show the row going away does not ship.

    The edges are EQUAL GAIN (`lo + hi = 1`), not the loop law's equal POWER,
    and the reason is a measurement: filling a dropout in `sword_hit_monster`
    with the equal-power crossfade put the peak at **+0.85 dBFS** on a file
    whose ceiling is -0.90 dBFS - `clipping` and `true_peak_over` arrived as NEW
    defects while the `dropout` row was being fixed. Two in-phase decays summed
    at equal power are up to 6 dB over either one, and the ceiling is where the
    ladder lives, so a join must never add: equal gain is peak-safe by
    construction (it cannot exceed the louder side). The cost is a seam dip
    under 3 dB across `xf_ms` on uncorrelated material, and the join shows up as
    the `worst_step` INFO row, printed, never hidden."""
    rows = np.atleast_2d(np.asarray(x, "float64"))
    mono = np.ndim(x) == 1
    n = int(rows.shape[1])
    pairs = _spans_pairs(spans)
    rep = {"spans": [], "n": len(pairs), "sr_in": int(sr)}
    if not pairs:
        return (rows[0] if mono else rows).astype("float32"), rep
    src_rows = None
    if mode == "take":
        if src is None:
            raise ValueError("inpaint mode 'take' needs a src (a path, or an array)")
        sx, ssr = (load(src) if isinstance(src, str) else (src, sr))
        src_rows = np.atleast_2d(np.asarray(sx, "float64"))
        if int(ssr) != int(sr):
            src_rows = np.atleast_2d(resample(src_rows, int(ssr), int(sr)))
        if src_rows.shape[0] == 1 and rows.shape[0] > 1:
            src_rows = np.repeat(src_rows, rows.shape[0], axis=0)
    y = rows.copy()
    for (t0, t1) in sorted(pairs, key=lambda p: -p[0]):        # end first: indices hold
        i0, i1 = int(round(t0 * sr)), int(round(t1 * sr))
        i0, i1 = max(0, min(i0, n)), max(0, min(i1, n))
        L = i1 - i0
        ent = {"t0_s": round(i0 / float(sr), 4), "t1_s": round(i1 / float(sr), 4),
               "len_ms": round(1000.0 * L / sr, 2), "mode": mode, "src_s": None,
               "lag_s": None, "corr": None, "ok": False}
        if L < 4:
            rep["spans"].append(ent)
            continue
        fill = None
        if mode == "take":
            ctx_n = int(min(max(1, int(float(search_s) * sr)), i0))
            ctx = y[:1, max(0, i0 - ctx_n):i0].mean(axis=0)
            p = i0
            if align and len(ctx) >= 8 and src_rows.shape[1] >= L + ctx_n:
                cs = src_rows.mean(axis=0)
                cn = float(np.linalg.norm(ctx))
                best, p_best = -1e30, None
                for q in range(0, cs.shape[0] - (ctx_n + L) + 1, max(1, int(hop))):
                    w = cs[q:q + ctx_n]
                    dn = float(np.linalg.norm(w))
                    if dn < 1e-9:
                        continue
                    c = float(np.dot(ctx, w)) / (cn * dn + 1e-12)
                    if c > best:
                        best, p_best = c, q
                if p_best is not None:
                    p = p_best + ctx_n
                    ent["corr"] = round(best, 4)
            if p + L <= src_rows.shape[1]:
                fill = src_rows[:, p:p + L]
                ent["src_s"] = round(p / float(sr), 4)
        else:
            cands = []
            if i0 - L >= 0:
                cands.append(("before", rows[:, i0 - L:i0], i0 - L))
            if i1 + L <= n:
                cands.append(("after", rows[:, i1:i1 + L], i1))
            if cands:
                side, fill, at = max(cands, key=lambda c: float(np.sqrt(np.mean(c[1] ** 2))))
                ent["src_s"] = round(at / float(sr), 4)
                ent["mode"] = "neighbour_" + side
        if fill is None:
            rep["spans"].append(ent)
            continue
        k = int(round(float(xf_ms) / 1000.0 * sr))
        k = int(min(k, L // 2, i0, n - i1))
        if k >= 2:
            t = np.linspace(0.0, 1.0, k)
            hi, lo = t, 1.0 - t                               # equal GAIN: see the law
            y[:, i0 - k:i0] = y[:, i0 - k:i0] * lo + fill[:, :k] * hi
            y[:, i1:i1 + k] = fill[:, L - k:L] * lo + y[:, i1:i1 + k] * hi
        y[:, i0:i1] = fill
        ent["ok"] = True
        ent["xf_ms"] = round(1000.0 * k / sr, 2)
        ent["fill_rms_dbfs"] = round(rms_dbfs(fill), 2)
        rep["spans"].append(ent)
    rep["peak_out"] = round(peak_dbfs(y), 2)
    zr = zero_runs(y, sr)
    rep["zeros_out_ms"] = round(zr["longest_ms"], 3)
    rep["zeros_out_runs"] = int(zr["runs"])
    y = y[0] if mono else y
    return y.astype("float32"), rep


def vad_trim(x, sr, mask=None, pad=0.08, max_gap=0.30):
    """Cut head/tail to pad around first/last speech, compress internal silences
    to max_gap. Rationale (user ears, Nov 22): a conditioning clip with silent
    areas teaches the engine the noise floor that lives in them."""
    x = np.asarray(x, "float64")
    mono = np.ndim(x) == 1
    m = speech_mask(to_mono(x), sr) if mask is None else mask
    idx = np.flatnonzero(m)
    if idx.size == 0:
        return x.astype("float32")
    a = max(0, idx[0] - int(pad * sr))
    b = min(len(m), idx[-1] + int(pad * sr))
    rows = np.atleast_2d(x)
    parts = []
    seg = np.flatnonzero(np.diff(np.r_[0, m[a:b].astype(np.int8), 0]))
    prev = a
    for s, e_ in zip(seg[::2], seg[1::2]):
        s, e_ = a + s, min(b, a + e_)
        gap = max(0, s - prev)
        parts.append(rows[:, prev:prev + min(gap, int(max_gap * sr))])
        parts.append(rows[:, s:e_])
        prev = e_
    parts.append(rows[:, prev:b])
    y = np.concatenate(parts, axis=-1)
    return (y[0] if mono else y).astype("float32")


def floor_db(x, sr, mask=None, guard_s=0.030):
    """Noise floor relative to speech level, dB (negative = quieter), as
    20*log10 of the RMS ratio: a floor 54 dB under the speech measures -54.
    (The first version used 10*log10 of an amplitude ratio, so every floor
    number printed was exactly half - the verifier's injected -54.69 dB floor
    arrived as -27.34.) Measured on STEADY-STATE silence: samples within
    `guard_s` of a speech region are dropped from both sides, because a
    ramp/transition is not the floor (the verifier measured it 10 dB high
    before this rule). Empty side -> 0, never NaN (the '+nandB' gate-poisoning
    bug)."""
    x = to_mono(x)
    m = speech_mask(x, sr) if mask is None else np.asarray(mask, bool)
    g = max(0, int(guard_s * sr))
    sp, ns = m, ~m
    if g and m.any() and (~m).any():
        k = np.convolve(m.astype(np.int32), np.ones(2 * g + 1, np.int32), "same")
        core_sp, core_ns = (k >= 2 * g + 1), (k == 0)
        if core_sp.any() and core_ns.any():
            sp, ns = core_sp, core_ns
    sp_, ns_ = x[sp], x[ns]
    if len(sp_) == 0 or len(ns_) == 0:
        sp_, ns_ = x[m], x[~m]
    if len(sp_) == 0 or len(ns_) == 0:
        return 0.0
    sp = float(np.sqrt((sp_ ** 2).mean()) + 1e-12)
    nz = float(np.sqrt((ns_ ** 2).mean()) + 1e-12)
    return 20 * math.log10(nz / sp)


# ------------------------------------------------------------ space / colour
def _comb(row, sr, delay_s, g, damping=0.4):
    L = max(1, int(delay_s * sr))
    a = np.zeros(L + 2)
    a[0] = 1.0
    alpha = 1.0 - damping
    a[L] = -g * alpha
    if L + 1 < len(a):
        a[L + 1] = -g * (1.0 - alpha)
    return signal.lfilter([1.0], a, row)


def reverb_schroeder(x, sr, seconds=0.8, wet=0.25, damping=0.45):
    """Deterministic algorithmic reverb (Schroeder: 2 series combs + 2 parallel
    combs + 2 allpasses). No impulse-response file, no VRAM.

    `seconds` is the RT60 law: each comb's feedback gain is set from ITS OWN
    delay so that loop decays -60 dB in `seconds` (g = 10^(-3 L / RT60)), which
    is why the tap lengths differ: with one shared gain, short taps ring longer
    than long ones and the tail length stops being a parameter. `damping` is a
    one-pole in the feedback path: it is unity at DC, so it kills HF tail length
    (a stone room) without shortening the low end. The verifier measures the
    RT60 this produces on a 48 kHz impulse, so the number is measured, not
    inherited."""
    x = np.atleast_2d(np.asarray(x, "float64"))
    base = 0.0200                                        # 20 ms: comb pitch base
    taps_s = [base * 1.557, base * 1.617, base * 0.509, base * 0.491]
    out = np.zeros_like(x)
    for ch in range(x.shape[0]):
        y = x[ch]
        for t in taps_s[:2]:                             # series
            y = _comb(y, sr, t, _comb_g(t, seconds), damping)
        par = sum(_comb(x[ch], sr, t, _comb_g(t, seconds), damping) for t in taps_s[2:])
        y = y + par
        for t, gg in ((base * 0.125, 0.5), (base * 0.033, 0.5)):
            y = _allpass(y, sr, t, gg)
        out[ch] = y
    dry, wetm = math.sqrt(1.0 - wet), math.sqrt(wet)
    return (x * dry + out * wetm).astype("float32")


def _comb_g(delay_s, seconds):
    """Comb feedback gain for a -60 dB decay in `seconds` at this tap length."""
    return float(min(0.999, 10.0 ** (-3.0 * max(delay_s, 1e-6) / max(seconds, 1e-3))))


def _allpass(row, sr, delay_s, g):
    L = max(1, int(delay_s * sr))
    b = np.zeros(L + 1); b[0] = -g; b[L] = 1.0
    a = np.zeros(L + 1); a[0] = 1.0; a[L] = g
    return signal.lfilter(b, a, row)


def make_ir(sr=48000, seconds=0.9, decay=2.2, seed=1234):
    """Procedural plate IR: decaying noise + a sparse early-reflection comb.
    Deterministic (fixed seed), so convolution reverb is reproducible."""
    n = int(seconds * sr)
    rng = np.random.default_rng(int(seed))     # ints only: a JSON param arrives as 3.0
    t = np.arange(n) / sr
    env = np.exp(-t * (3.0 / decay))
    ir = rng.standard_normal(n) * env
    for ms, amp in ((7.0, 0.55), (13.0, 0.42), (21.0, 0.33), (31.0, 0.25)):
        i = int(ms / 1000.0 * sr)
        if i < n:
            ir[i] += amp
    ir /= np.abs(ir).max() + 1e-12
    return ir.astype("float32")


def silence_after(x, sr, s=0.0):
    """Append `s` seconds of silence to the signal.

    The lambda this replaced did `np.concatenate([x, np.zeros(k)])`, which raises
    "all the input arrays must have same number of dimensions" for every contract
    file, because the contract is 2-D (ch, n). Found by `audio\\characterize.py`,
    which runs every op in `OPS` over a stereo signal and records the error: an op
    that only works on mono is a door that refuses its own contract."""
    y = np.atleast_2d(np.asarray(x, "float32"))
    k = max(0, int(round(float(s) * sr)))
    pad = np.zeros(y.shape[:-1] + (k,), "float32")
    return np.concatenate([y, pad], axis=-1)


def reverb_conv(x, sr, ir=None, wet=0.25):
    x = np.atleast_2d(np.asarray(x, "float64"))
    ir = make_ir(sr) if ir is None else np.asarray(ir, "float64")
    # The kit's contract is 2-D (ch, n), so a caller hands over a 2-D IR too.
    # Broadcasting rules: a 1-D IR (one measured impulse response) feeds every
    # channel; a 1-channel IR feeds a stereo signal by reuse; a 2-channel IR
    # convolves per channel, which is what keeps a stereo IR's image. Found by
    # audio\characterize.py: this op raised "in1 and in2 should have the same
    # dimensionality" on every 2-D input, i.e. it was mono-only.
    if ir.ndim == 1:
        ir = np.repeat(ir[None, :], x.shape[0], axis=0)
    while ir.shape[0] < x.shape[0]:
        ir = np.concatenate([ir, ir[-1:]], axis=0)
    y = np.stack([signal.fftconvolve(ch, ir[i % ir.shape[0]], mode="full")[:x.shape[-1]]
                  for i, ch in enumerate(x)])
    dry, wetm = math.sqrt(1.0 - wet), math.sqrt(wet)
    return (x * dry + y * wetm).astype("float32")


def delay(x, sr, time_s=0.25, feedback=0.35, mix=0.30, taps=4):
    x = np.atleast_2d(np.asarray(x, "float64"))
    y = x.copy()
    L = max(1, int(time_s * sr))
    for k in range(1, taps + 1):
        amp = (feedback ** k) * mix
        d = L * k
        if d >= x.shape[-1]:
            break
        y[:, d:] += x[:, :-d] * amp
    return y.astype("float32")


def bitcrush(x, bits=6):
    x = np.asarray(x, "float64")
    q = 2.0 ** (bits - 1)
    return np.clip(np.round(x * q) / q, -1.0, 1.0).astype("float32")


def decimate(x, factor=4):
    """Sample-and-hold downsampling: the 8-bit-crunchie lever for a pixel-art
    game (adds deliberate aliasing/harshness)."""
    x = np.atleast_2d(np.asarray(x, "float64"))
    k = max(1, int(factor))
    return np.repeat(x[:, ::k], k, axis=-1).astype("float32")


def pan(x, pan_pos=0.0):
    x = np.asarray(x, "float32")
    if np.ndim(x) == 1:
        l = x * math.cos((pan_pos + 1) * math.pi / 4)
        r = x * math.sin((pan_pos + 1) * math.pi / 4)
        return np.stack([l, r]).astype("float32")
    return x


def stereo_width(x, width=1.0):
    x = np.atleast_2d(np.asarray(x, "float64"))
    if x.shape[0] < 2:
        return x.astype("float32")
    mid, side = (x[0] + x[1]) * 0.5, (x[0] - x[1]) * 0.5
    side *= float(width)
    return np.stack([mid + side, mid - side]).astype("float32")


def mix_layers(layers, gains=None, mode="sum"):
    """Layer generated takes into one asset (the game-audio trick: a good
    impact = body + transient + tail from three seeds)."""
    layers = [np.atleast_2d(np.asarray(l, "float64")) for l in layers]
    gains = [1.0] * len(layers) if gains is None else list(gains)
    n = max(l.shape[-1] for l in layers)
    ch = max(l.shape[0] for l in layers)
    acc = np.zeros((ch, n))
    peakpick = np.zeros((ch, n))
    for l, g in zip(layers, gains):
        pad = np.zeros((l.shape[0], n - l.shape[-1]))
        l2 = np.concatenate([l, pad], axis=-1) * g
        for c in range(min(l.shape[0], ch)):
            acc[c] += l2[c]
            peakpick[c] = np.where(np.abs(l2[c]) > np.abs(peakpick[c]), l2[c], peakpick[c])
    return (peakpick if mode == "max" else acc).astype("float32")


def mix_layers_at(layers, sr, offsets_s=None, gains_db=None, pans=None, mode="sum",
                  audible_min_db=1.0, names=None, wrap_s=None, min_rise_db=None):
    """Layer takes placed AT TIMES on one timeline, and report what the mix did.

    Why this exists next to `mix_layers`: the owner's ear notes of 2026-12-09 are
    all SEQUENCES, not sums - a heavy hit is "a starting sickening crunch mixed
    with a *errghh* with maybe a 0.5 sec or so delay", a light hit is "a softened
    thwack mixed with a similarly delayed *mmpth*", a sword on a monster is "a
    dampened clang mixed with a thwack", and a tavern is "layered vocalizations"
    of sources "far away" with "a little chorus". A mixer that stacks everything
    at sample 0 cannot build any of those: it can only build a chord.

    Three laws, each one a number in the report:
      * `sum_cost_db` - summing is not free (two identical layers at 0 dB land
        +6.02 dB over one of them), so the mix's peak is reported and the level
        lane, not this op, owns the ceiling.
      * `rise_db` PER LAYER - the loudness of the mix inside that layer's own
        span, minus the loudness of the mix WITHOUT that layer in the same span.
        That is "can the ear hear this layer": the owner's "I still don't quite
        hear steps in the step series" is exactly a layer, a prompt, or a
        transient that does not rise, and `audible` is False when any layer
        rises less than `audible_min_db`. One number over the whole clip (the
        clip's LUFS) cannot see a 0.4 s bird in a 15 s bed, so the span is. A
        layer that spans the mix is reported with role "bed" and NOT judged - the
        bed is the mix, and measured, a quiet 1.0 s bed under a 0.3 s voice at
        +12 dB reads a rise of -4.05 dB for that reason alone.
      * `n_clipped` - how many samples the SUM pushed past full scale. The lane
        repairs and levels after, but a mix that arrives on the rail is a mix
        whose layers were too hot, and that is a gain finding, not a declick.

    `min_rise_db` is the audibility floor PER LAYER (a list, a scalar, or None for
    "use `audible_min_db` everywhere"). A row's events do not share a purpose: the
    forest's bird call is the event the ear is asked to find, and the leaf rustle
    under it is texture. Measured on the P0.3e smoke (2026-12-09, arm A): bird rise
    1.26/1.79/2.16 dB against the row's 1.0 dB floor, rustle 1.22 and 0.91 - the
    row floor judged a texture layer by the event's law. The tavern's events are
    the same story the other way: the chair is meant to be heard, the laugh is a
    shape under the bed ("the indiscernible part is important"). So the floor
    belongs to the layer, and the row's `audible_min_db` is its default. `audible`
    is then the SMALLEST MARGIN (`rise_db - min_rise_db`) over the judged layers,
    reported as `min_margin_db`, so a row with one floor for every layer behaves
    exactly as before.

    `wrap_s` puts the mix on a LOOP's timeline: the output is exactly that long
    and a layer placed near the end CONTINUES at the head (a bird call that
    starts before the seam must not be cut in half, and an event that stops at
    the loop's end is a hole the ear hears every cycle). Reported per layer as
    `wrapped`; the loop's own seam gates then judge the join. The rise measure of
    a wrapped layer reads its window rotated (the seam sits inside the window),
    which is documented, not hidden.

    Returns (x, report). `mode="max"` peak-picks instead of summing. Mono layers
    in a stereo mix are promoted; `pans` places a mono layer in the field
    (equal-power, so a panned layer keeps its peak)."""
    layers = [np.atleast_2d(np.asarray(l, "float64")) for l in layers]
    n = len(layers)
    if n == 0:
        raise ValueError("mix_layers_at: no layers")
    offsets = [0.0] * n if offsets_s is None else [float(v) for v in offsets_s]
    gains = [0.0] * n if gains_db is None else [float(v) for v in gains_db]
    pans = [None] * n if pans is None else list(pans)
    names = ["layer%d" % i for i in range(n)] if names is None else [str(v) for v in names]
    if len(offsets) != n or len(gains) != n or len(pans) != n or len(names) != n:
        raise ValueError("mix_layers_at: %d layers, %d offsets, %d gains, %d pans, %d names"
                         % (n, len(offsets), len(gains), len(pans), len(names)))
    if mode not in ("sum", "max"):
        raise ValueError("mix_layers_at: mode must be \"sum\" or \"max\", got %r" % (mode,))
    if min_rise_db is None:
        floors = [None] * n
    elif isinstance(min_rise_db, (int, float)):
        floors = [float(min_rise_db)] * n
    else:
        floors = [None if v is None else float(v) for v in min_rise_db]
    if len(floors) != n:
        raise ValueError("mix_layers_at: %d layers, %d floors" % (n, len(floors)))
    sr = int(sr)
    if sr <= 0:
        raise ValueError("mix_layers_at: sr must be positive, got %r" % (sr,))
    for i, l in enumerate(layers):
        if l.shape[-1] == 0:
            raise ValueError("mix_layers_at: layer %r is empty" % names[i])
        if not np.all(np.isfinite(l)):
            raise ValueError("mix_layers_at: layer %r has non-finite samples" % names[i])
        if not np.isfinite(offsets[i]) or offsets[i] < 0.0:
            raise ValueError("mix_layers_at: layer %r offset must be >= 0 s, got %r"
                             % (names[i], offsets[i]))
        if not np.isfinite(gains[i]):
            raise ValueError("mix_layers_at: layer %r gain must be finite dB, got %r"
                             % (names[i], gains[i]))
        if pans[i] is not None:
            if l.shape[0] > 1:
                raise ValueError("mix_layers_at: layer %r is stereo, so pan is refused "
                                 "(use stereo_width on it)" % names[i])
            if not -1.0 <= float(pans[i]) <= 1.0:
                raise ValueError("mix_layers_at: layer %r pan must be -1..1, got %r"
                                 % (names[i], pans[i]))

    ch = 2 if any(l.shape[0] > 1 or pans[i] is not None for i, l in enumerate(layers)) else 1
    wrap = None if wrap_s is None else int(round(float(wrap_s) * sr))
    if wrap is not None:
        if wrap <= 0:
            raise ValueError("mix_layers_at: wrap_s must be positive, got %r" % (wrap_s,))
        if wrap < 3072:
            raise ValueError("mix_layers_at: wrap_s is shorter than one loudness window "
                             "(%d samples): a loop this short cannot be measured" % wrap)
    def _placed(pans_list):
        out = []
        for i, l in enumerate(layers):
            li = l
            if pans_list[i] is not None and li.shape[0] == 1:
                li = np.atleast_2d(pan(li[0], float(pans_list[i])))
            if li.shape[0] == 1 and ch == 2:
                li = np.concatenate([li, li], axis=0)
            li = li * (10.0 ** (gains[i] / 20.0))
            p = int(round(offsets[i] * sr))
            if wrap is not None:
                p = p % wrap
            out.append((names[i], li, p, offsets[i], gains[i], pans_list[i]))
        return out

    placed = _placed(pans)
    # THE AUDIBILITY MEASURE IS TAKEN WITH THE PANS NEUTRALISED. kit.pan is
    # equal-power (L=a cos, R=a sin, so L^2+R^2 = a^2: pan PLACES, it does not
    # attenuate - gated in verify_dsp), but kit.lufs averages the channels' power,
    # which is the MONO-COMPATIBLE reading: a mono source panned to the side loses
    # 3.01 dB there (measured: a -30 LUFS take panned 0.25 reads -33.0). A layer's
    # audibility cannot depend on where it sits in the field, so the rise is
    # measured on the pan-neutral mix (mono layers dual-mono), and the mono-compat
    # figure stays in the report as the layer's own `lufs_in`. The first layer run
    # measured the difference: a bird at -3 dB over its bed rose 0.79 dB, not the
    # 1.76 dB the arithmetic promises, because it was panned 0.25.
    placed_m = placed if not any(p is not None for p in pans) else _placed([None] * n)
    total = wrap if wrap is not None else max(p + li.shape[-1] for _n, li, p, _o, _g, _pn in placed)

    def _idx(p, n):
        return (p + np.arange(n)) % total if wrap is not None else np.arange(p, p + n)

    def _accumulate(skip=None, src=None):
        acc = np.zeros((ch, total))
        for (nm, li, p, _o, _g, _pn) in (src if src is not None else placed):
            if nm == skip:
                continue
            idx = _idx(p, li.shape[-1])
            for c in range(min(li.shape[0], ch)):
                seg = li[c, :li.shape[-1]]
                if mode == "sum":
                    np.add.at(acc[c], idx, seg)
                else:
                    cur = acc[c, idx]
                    acc[c, idx] = np.where(np.abs(seg) > np.abs(cur), seg, cur)
        return acc

    acc = _accumulate()
    acc_m = acc if placed_m is placed else _accumulate(src=placed_m)
    spans, rows = [], []
    for (name, li, p, off, g, pn) in placed:
        idx = _idx(p, li.shape[-1])
        end = p + li.shape[-1]
        wrapped = bool(wrap is not None and end > total)
        spans.append([round(p / sr, 4), round(min(total, end) / sr, 4)])
        a = acc_m[:, idx]
        b = _accumulate(skip=name, src=placed_m)[:, idx]
        la = lufs(a, sr) if a.shape[-1] >= 3072 else None
        lb = lufs(b, sr) if b.shape[-1] >= 3072 else None
        rise = None if (la is None or lb is None) else round(la - lb, 2)
        # A layer that spans the mix IS the mix (a room bed under a bird call):
        # its "rise" against the mix without it is not an audibility question, and
        # measured, a quiet 1.0 s bed under a 0.3 s voice at +12 dB reads -4.05 dB
        # for exactly that reason. So full-span layers are reported as `bed` and
        # the audibility law judges the EVENT layers, which is what "I still don't
        # quite hear steps" is a question about.
        is_bed = li.shape[-1] >= 0.9 * total
        floor = audible_min_db if floors[i] is None else floors[i]
        rows.append({"name": name, "role": "bed" if is_bed else "event",
                     "offset_s": round(off, 4), "end_s": round(min(total, end) / sr, 4),
                     "dur_s": round(li.shape[-1] / sr, 4), "gain_db": round(g, 2),
                     "pan": pn, "wrapped": wrapped,
                     "peak_out_dbfs": round(peak_dbfs(li), 2),
                     "lufs_in": round(lufs(li, sr), 2), "lufs_span": (None if la is None
                                                                      else round(la, 2)),
                     "lufs_span_without": (None if lb is None else round(lb, 2)),
                     "min_rise_db": (None if is_bed else round(float(floor), 2)),
                     "audible": (None if is_bed else bool(rise is not None and rise >= floor)),
                     "rise_db": (None if is_bed else rise)})
    rises = [r["rise_db"] for r in rows if r["rise_db"] is not None]
    # The audibility verdict is the SMALLEST MARGIN over the judged layers, so a
    # per-layer floor is a real law and not a print: rise 0.91 dB against a texture
    # floor of 0.6 dB passes, and against the row's 1.0 dB event floor it fails.
    margins = [round(r["rise_db"] - r["min_rise_db"], 2) for r in rows
               if r["rise_db"] is not None and r["min_rise_db"] is not None]
    rep = {"layers": rows, "n": n, "mode": mode, "sr": sr, "spans_s": spans,
           "wrap_s": (None if wrap is None else round(wrap / sr, 4)),
           "dur_s": round(total / sr, 4), "peak_dbfs": round(peak_dbfs(acc), 2),
           "lufs": round(lufs(acc, sr), 2),
           "sum_cost_db": round(peak_dbfs(acc) - max(r["peak_out_dbfs"] for r in rows), 2),
           "lufs_pan_neutral": round(lufs(acc_m, sr), 2),
           "rise_pan_neutral": bool(placed_m is not placed),
           "n_clipped": int(np.count_nonzero(np.abs(acc) > 1.0)),
           "n_wrapped": int(sum(1 for r in rows if r["wrapped"])),
           "min_rise_db": (min(rises) if rises else None),
           "min_margin_db": (min(margins) if margins else None),
           "audible_min_db": float(audible_min_db)}
    rep["audible"] = bool(not margins or min(margins) >= 0.0)
    return acc.astype("float32"), rep


def duck(x, side, sr, depth_db=-9.0, attack_ms=5.0, release_ms=180.0):
    x = np.atleast_2d(np.asarray(x, "float64"))
    env = _envelope(np.atleast_2d(np.asarray(side, "float64")), sr, attack_ms, release_ms)
    db = 20 * np.log10(np.maximum(env[0], 1e-9))
    g = np.clip(1.0 + (10.0 ** (depth_db / 20.0) - 1.0) * np.clip((db + 30.0) / 30.0, 0, 1),
                10.0 ** (depth_db / 20.0), 1.0)
    return (x * g).astype("float32")


# --------------------------------------------------------- seamless looping
def loop_lags(x, sr, min_s=0.5, max_s=None, win=4096, corr_min=0.5):
    """Every lag on the search grid whose self-correlation reaches `corr_min`, as
    a list of (lag_s, corr) sorted by corr desc then lag desc. The grid, the
    window and the correlation are loop_points' (a 64-sample stride from
    `int(min_s * sr)`, a `win`-sample window against the copy `lag` later), and a
    lag IS a loop period; this is the CANDIDATE SET a loop is chosen from.

    One candidate is not enough, and run #3 is the proof: the largest lag
    reaching the floor on amb_cave (13.252 s, corr 0.52) puts the crop boundary
    21.15 dB down, and then NO fade on the ladder closes quietly - every rung
    measured a join slope of 4.9-24x the clip's own worst sample step. A crop
    whose boundary is not a seam cannot be saved by a crossfade, so the crop has
    to be chosen with the fade, against the same measurements."""
    m = to_mono(x)
    n = len(m)
    hi = n - 1 if max_s is None else min(n - 1, int(max_s * sr))
    floor = 0.5 if corr_min is None else float(corr_min)
    seg = m[:win]
    nrm = np.linalg.norm(seg) + 1e-12
    out = []
    for lag in range(max(1, int(min_s * sr)), min(hi, n - win) + 1, 64):
        tail = m[lag:lag + win]
        c = float(np.dot(seg, tail) / (nrm * (np.linalg.norm(tail) + 1e-12)))
        if c >= floor:
            out.append((lag / float(sr), c))
    out.sort(key=lambda t: (-t[1], -t[0]))
    return out


def loop_points(x, sr, min_s=0.5, max_s=None, win=4096, prefer="best", corr_min=None):
    """Best loop pair as (lag, lag + win, corr), in seconds: the LAG whose
    first `win` samples correlate best with the samples `lag` later, i.e. the
    LAG IS THE LOOP PERIOD. The loop to keep is the first `lag` samples
    (`x[..., :lag]`), NOT the span `[start:end]` - that span is only `win`
    (0.085 s at 48 k) and the verifier caught a build that shipped it as a
    loop. `corr` is the correlation at the winning lag; report it, and crop
    before `loop_close`: closing a whole generated ambience leaves a measured
    16.4 dB head/tail level step, closing the period crop of the same clip
    lands at -2.0 dB, because the period crop is where the generated material
    is actually periodic. The search runs on a GRID (64-sample stride from
    `int(min_s * sr)`), so a period that is not on that grid shows up as one of
    its multiples at corr 1.0, or off-grid at corr < 1.0; pick `min_s` so that
    `int(min_s * sr)` is a whole number of strides (see loop_close_best).

    `prefer="long"` answers a different question, and an ambience bed needs it:
    the LARGEST lag that reaches `corr_min`, not the best-scoring one. Measured
    on the game set's beds: a 14 s dungeon drone scores 0.751 at a 0.51 s lag
    (a 2 Hz amplitude wobble - a 0.5 s loop is a flutter, not a room) and 0.757
    at 12.36 s, so the best score picks the unusable lag. `corr_min` defaults to
    0.5 for `prefer="long"`; with no lag reaching it, the best score is returned
    and the caller sees the honest corr."""
    m = to_mono(x)
    n = len(m)
    lo, hi = int(min_s * sr), n - 1 if max_s is None else min(n - 1, int(max_s * sr))
    best, bs = (0.0, n / sr), -1e30
    long_lag, long_c = None, None
    floor = 0.5 if corr_min is None else float(corr_min)
    seg = m[:win]
    nrm = np.linalg.norm(seg) + 1e-12
    for lag in range(max(1, lo), min(hi, n - win) + 1, 64):
        c = float(np.dot(seg, m[lag:lag + win]) / (nrm * np.linalg.norm(m[lag:lag + win]) + 1e-12))
        if c > bs:
            bs, best = c, (lag / sr, (lag + win) / sr)
        if c >= floor and (long_lag is None or lag > long_lag):
            long_lag, long_c = lag, c
    if prefer == "long" and long_lag is not None:
        return long_lag / sr, (long_lag + win) / sr, long_c
    return best[0], best[1], bs


def loop_step_db(z, sr, k_s=0.05):
    """Head/tail RMS level step of a would-be loop, dB (the number a seam is
    heard as: a loop whose end is 16 dB quieter than its start thumps on every
    cycle, no matter how smooth the crossfade is)."""
    m = to_mono(np.asarray(z))
    k = max(1, int(k_s * sr))
    a = float(np.sqrt((m[:k] ** 2).mean()))
    b = float(np.sqrt((m[-k:] ** 2).mean()))
    return 20.0 * math.log10((a + 1e-12) / (b + 1e-12))


def loop_close(x, sr, fade_s=0.05):
    """Make a clip seamlessly loopable (the `ambient` kind's hard requirement),
    by equal-power crossfading the tail INTO the head, with the crossfade placed
    at the END of the file. The result keeps the input's length, so the loop's
    period is exactly the crop's period.

    The construction is the whole law, and the game set caught the first
    version getting it wrong (every loop clicked: boundary step measured +4.8
    to +9.6 dB over the clip's own RMS):

        y = concat(x[k:], xfade)   with  xfade = x[:k] * hi + x[-k:] * lo
        hi = sin(pi t / 2) rising, lo = cos(pi t / 2) falling

    Playback runs x[k:] (the body), then the crossfade, then it wraps to
    y[0] = x[k]. The crossfade's last sample is x[k-1] (hi is 1, lo is 0
    there), so the wrap is x[k-1] -> x[k]: an ordinary sample step, at ANY fade
    length. The first version built concat(xfade, x[2k:]) with
    xfade = x[k:2k]*hi + x[-k:]*lo, which puts the wrap at x[N-1] -> x[N-k]: a
    jump BACK by the fade length, seamless only when that length is a multiple
    of the period (which is why the drone gate, fade 0.25 s on a 0.25 s period,
    passed and the real beds failed)."""
    x = np.atleast_2d(np.asarray(x, "float64"))
    n = x.shape[-1]
    k = min(int(fade_s * sr), n // 4)
    if k < 2:
        return x.astype("float32")
    t = np.linspace(0.0, 1.0, k)
    hi, lo = np.sin(0.5 * np.pi * t), np.cos(0.5 * np.pi * t)     # equal power
    xfade = x[:, :k] * hi + x[:, -k:] * lo
    return np.concatenate([x[:, k:], xfade], axis=-1).astype("float32")


def loop_close_best(x, sr, ladder=(0.10, 0.25, 0.50, 1.00, 2.00), min_s=0.5,
                    max_s=None, win=4096, slope_max=2.0, step_max=6.0,
                    prefer="long", corr_min=None, crops=12, crop_sep=0.25,
                    tie=0.05, wrap_max_db=20.0):
    """Close a generated clip as a MEASUREMENT, not a guess. Returns (y, report).

    Four laws, all measured on the game set (2026-12-04 / -05), all learned from
    runs that shipped loops nobody wanted:

    1. CROP TO A PERIOD. `loop_points` returns the lag whose window correlates
       with itself `lag` later, and that lag IS the period. Closing the WHOLE
       clip of a generated ambience left a measured 16.4 dB head/tail level step
       (amb_dungeon: the material is not periodic over its whole length, it
       decays); cropping to the period crop takes the same clip to -2.0 dB
       before any crossfade.
    2. PREFER THE LONGEST REAL PERIOD (`prefer="long"`). A 14 s dungeon drone
       scores corr 0.751 at a 0.51 s lag (a 2 Hz wobble - a 0.5 s loop audibly
       flutterS) and 0.757 at 12.36 s, so the best score picks the unusable lag.
       The largest lag that reaches `corr_min` (default 0.5) is the bed, and
       `corr_min` is a real floor, not a formality: at 0.25 the "long" search on
       all four beds answered with the WHOLE CLIP (amb_dungeon lag 13.8587 s at
       corr 0.271, amb_cave 0.284, amb_tavern 0.272, amb_forest 0.323) - no crop
       at all, so law 1 never ran and the level step walked out as a 9.19 dB
       thump on amb_dungeon.
    3. CHOOSE THE CROP AND THE CROSSFADE TOGETHER, ON THREE AUDIBLE NUMBERS. Score
       every (crop, fade) pair as
       `max(abs(step_db) / step_max, join_slope / slope_max, wrap_db / wrap_max_db)`:
       the boundary LEVEL step (the thump you hear every cycle), the join's SAMPLE
       step (the click), and the SPECTRAL step at the wrap (band_wrap_db: the
       head's spectrum against the tail's, the flap/whoosh a loop makes when the
       material on the two sides of the seam is differently bright). Take the
       lowest score, and among pairs within `tie` of each other take the LONGEST
       crop (the bed law) and then the shortest fade. `limit` is `score > 1.0`:
       the clip has no pair that is quiet at the boundary (`step_max`, default
       6.0 dB), gentle at the join (`slope_max`, default 2.0 x the clip's own
       worst sample step) and spectrally continuous (`wrap_max_db`, default 20.0
       dB, the same floor the analysis layer's `loop_wrap_spectrum` row uses -
       the accepted corpus wraps at 0.0-18.4 dB). Two run-#3 bugs this law closes:
         - scoring the FADE at a FIXED crop. Minimizing the join slope alone
           picked amb_dungeon's 0.1 s fade (slope 0.013, the flattest rung,
           because a short xfade barely moves anything) for a measured 9.19 dB
           thump, where the 1.0 s fade (slope 0.514) closed at 0.8 dB.
         - scoring one crop only at all. amb_cave's longest lag reaching 0.5
           (13.252 s, corr 0.52) puts the crop boundary 21.15 dB down, and then
           every rung on the ladder measures a join slope of 4.9-24x the clip's
           own step: no fade saves a crop whose boundary is not a seam, so the
           crop joins the search (`loop_lags`, top `crops` by corr, `crop_sep`
           apart, plus the whole clip = no crop at all).
       The third number is not decoration: it is the only one that sees a SPECTRAL
       seam. amb_cave closed at level step -1.14 dB, join slope 0.315, score 0.189
       on the two-number law, and the analysis layer then caught the file wrapping
       at a band step over 20 dB - a crop whose boundary sits 19.65 dB down plays a
       loud bright opening and a quiet dark ending, so the loop WHOOSHES once per
       cycle while every level and sample number stays clean. A gain cannot fix it
       (a ratio) and a crossfade cannot fix it (the material differs), so the score
       has to see it and the crop set has to be wide enough to beat it.
       The boundary level step is NOT the loudness lane's job: `loudness_match`
       is ONE global gain, and a level step is a RATIO, so a gain leaves it
       exactly where it measured (amb_dungeon crop 25.15 -> out 9.19 -> 9.25
       after loudness_match).
    4. THE SLOPE RATIO IS PER CHANNEL. `own` (the clip's own worst sample step,
       the denominator) and the join's step are measured on the loudest channel,
       not on the mono downmix: a wide bed CANCELS in the downmix (the game's
       beds: per-channel step 1.58-1.96x the mono step, amb_cave side/mid 2.74),
       so a mono denominator inflated every cave ratio and a clean bed read
       slope 8.69. A click lives in one channel, so one channel is the law. An
       equal-power xfade of coherent material bounds its own slope at sqrt(2)
       (measured 1.387), so a slope over 2.0 is the clip fighting the fade, not
       the fade's fault.

    The period search is on a GRID: `loop_points` strides 64 samples from
    `int(min_s * sr)`, so it reports the true period only when the period is
    congruent to that start mod 64 - measured, a 0.25 s drone searched from
    min_s 0.2 s lands on 0.5 s (the second harmonic of the period), because
    0.25 s is not on that grid. `found` and `corr` say what the search really
    saw: corr 1.0 means the crop is periodic at `lag`, corr -1.0 means the
    search had no room to run (the clip is shorter than min_s + win) - that is
    the one-shot case, and a one-shot has no loop, so do not close one.

    No RNG: the same clip closes to the same file.
    """
    x0 = np.atleast_2d(np.asarray(x, "float64"))
    n_full = x0.shape[-1]
    floor = 0.5 if corr_min is None else float(corr_min)
    lags = loop_lags(x0, sr, min_s=min_s, max_s=max_s, win=win, corr_min=floor)
    cmap = dict(lags)

    def score_pair(x2, fs, own):
        k = min(int(fs * sr), x2.shape[-1] // 4)            # loop_close's own cap
        z = loop_close(x2, sr, fade_s=fs)
        w = max(1, min(k, z.shape[-1] // 2))
        # ONE SAMPLE WIDER THAN THE CROSSFADE, because that sample IS the seam.
        # y = concat(x[k:], xfade) joins at y[n-k-1] = x[n-1] -> y[n-k] =
        # xfade[0] = x[n-k]: a jump BACK by the fade length. Measuring the deltas
        # strictly INSIDE the last k samples (the first version) left that step
        # out of the join, so amb_tavern's 0.1 s fade scored the flattest slope of
        # any pair (0.064) and the contract file shipped a HARD `click` the
        # analysis layer caught. Including the entering delta makes the join the
        # discontinuity the ear hears, which is what the fade has to buy back.
        join = max([float(np.abs(np.diff(ch)).max())
                    for ch in np.atleast_2d(z)[..., -(w + 1):]],
                   default=0.0) if w > 1 else 0.0
        slope = join / (own + 1e-12)
        s = loop_step_db(z, sr)
        wr = band_wrap_db(z, sr)["max_step_db"]
        return {"k": k, "fade_s": k / float(sr), "step_db": s, "join_slope": slope,
                "wrap_db": wr,
                "score": max(abs(s) / float(step_max), slope / float(slope_max),
                             wr / float(wrap_max_db))}

    # the candidate crops: the floor's best lags, `crop_sep` apart (the grid
    # answers in near-duplicates - amb_dungeon's top 10 sit inside 0.05 s), the
    # longest lag reaching the floor (the bed law), and the whole clip, which is
    # "no crop" and what run #3 shipped.
    picks, last = [], None
    for lag, _c in lags:
        if last is None or last - lag >= crop_sep:
            picks.append(lag)
            last = lag
        if len(picks) >= max(1, int(crops)):
            break
    if prefer == "long" and lags:
        longest = max(lag for lag, _c in lags)
        if longest not in picks:
            picks.append(longest)
    found = bool(lags)
    if not found:                       # the floor saw nothing: the honest best lag
        lag, _e, corr = loop_points(x0, sr, min_s=min_s, max_s=max_s, win=win,
                                    prefer="best", corr_min=corr_min)
        picks = [lag] if int(round(lag * sr)) >= int(0.25 * sr) else []
        cmap[lag] = corr
        found = corr > -1e29
        # "No crop at all" is a LAST RESORT, not a candidate a real period has to
        # beat. Measured on the game's beds: the whole clip closes hair-quiet
        # (amb_cave score 0.107 vs its 13.252 s period at 0.209, amb_tavern 0.027
        # vs 0.028) because closing a decay with a long xfade is smooth - and then
        # the loop is not a period, the crop law never ran, and run #3's thump is
        # back. So the whole clip is only offered when nothing reached the floor.
        #
        # AND IT IS BOUNDED BY `max_s`. The last resort is the asset the game
        # loads, so a caller that asked for a ceiling (gm_set.loop_crop_ceiling:
        # the row's ask plus its crop tolerance) gets a clip under it. Measured on
        # the 2026-12-09 tavern smoke: an aperiodic bed (corr -1.0 at every lag)
        # took the whole 14.706 s clip and the asset landed 0.41 s over its length
        # gate. A period is what to crop to; `max_s` is how long the file may be,
        # and the two laws are not traded against each other.
        whole = n_full / float(sr)
        if max_s is not None and whole > float(max_s):
            whole = float(max_s)
        picks.append(whole)

    trials, best = [], None
    for lag in sorted(set(picks)):
        n = min(n_full, int(round(lag * sr)))
        x2 = x0[..., :n]
        if n < int(0.25 * sr):
            continue
        own = max([float(np.abs(np.diff(ch)).max()) for ch in x2], default=0.0)
        rung, seen, tried = None, [], []
        for fs in ladder:
            k = min(int(fs * sr), x2.shape[-1] // 4)
            if k in seen:                                     # clamped to one fade
                continue
            seen.append(k)
            r = score_pair(x2, fs, own)
            tried.append(r)
            if rung is None or (r["score"], r["k"]) < (rung["score"], rung["k"]):
                rung = r
        if rung is None:
            continue
        rec = {"lag": lag, "corr": round(cmap.get(lag, -1.0), 3), "dur": n / float(sr),
               "step_db_crop": round(loop_step_db(x2, sr), 2), "own_step": own,
               "fade_s": rung["fade_s"], "step_db": rung["step_db"],
               "join_slope": rung["join_slope"], "wrap_db": rung["wrap_db"],
               "score": rung["score"], "k": rung["k"], "tried": tried}
        trials.append(rec)
        # LOWEST SCORE wins; scores inside `tie` of each other are the same
        # bucket, and in that bucket the LONGEST crop wins (the bed law: a 13 s
        # loop cannot flutter), then the shortest fade (a one-shot's event stays
        # intact). A shorter bed that closes quietly beats a long bed that
        # thumps, which is the whole point of scoring the pair.
        key = (round(rung["score"] / max(tie, 1e-9), 0), -lag, rung["k"])
        if best is None:
            best = (key, rec)
        else:
            bkey = best[0]
            if key[0] < bkey[0] or (key[0] == bkey[0]
                                    and (key[1] < bkey[1]
                                         or (key[1] == bkey[1] and key[2] < bkey[2]))):
                best = (key, rec)
    if best is None:                      # nothing to score (a clip shorter than 0.25 s)
        y = loop_close(x0, sr, fade_s=min(int(ladder[0] * sr), n_full // 4) / float(sr))
        return y.astype("float32"), {"lag": round(n_full / float(sr), 4), "corr": -1.0,
                                     "found": False, "cropped": False,
                                     "dur_crop": round(n_full / float(sr), 4),
                                     "fade_s": round(min(int(ladder[0] * sr), n_full // 4)
                                                     / float(sr), 4),
                                     "dur_out": round(n_full / float(sr), 4),
                                     "step_db_whole": round(loop_step_db(x0, sr), 2),
                                     "step_db_crop": round(loop_step_db(x0, sr), 2),
                                     "step_db_out": round(loop_step_db(y, sr), 2),
                                     "join_slope": 0.0, "wrap_db": 0.0, "score": 1e9,
                                     "step_max": float(step_max),
                                     "slope_max": float(slope_max),
                                      "wrap_max_db": float(wrap_max_db), "own_step": 0.0,
                                     "limit": True, "n_crops": 0, "ladder": [],
                                     "crops": []}
    _key, winrec = best
    lag, n = winrec["lag"], min(n_full, int(round(winrec["lag"] * sr)))
    cropped = n < n_full
    x2 = x0[..., :n]
    y = loop_close(x2, sr, fade_s=winrec["fade_s"])
    score_out = winrec["score"]
    return y.astype("float32"), {
        "lag": round(lag, 4),
        "corr": round(cmap.get(lag, -1.0), 3) if found else -1.0,
        "found": bool(found), "cropped": bool(cropped),
        "dur_crop": round(n / float(sr), 4),
        "fade_s": round(winrec["k"] / float(sr), 4),
        # loop_close is length-preserving (the xfade lives at the end), so
        # dur_out == dur_crop: the loop keeps its period, which is what
        # "seamless" has to mean.
        "dur_out": round(int(np.asarray(y).shape[-1]) / float(sr), 4),
        "step_db_whole": round(loop_step_db(x0, sr), 2),
        "step_db_crop": round(winrec["step_db_crop"], 2),
        "step_db_out": round(winrec["step_db"], 2),
        "join_slope": round(winrec["join_slope"], 3),
        "wrap_db": round(winrec["wrap_db"], 2),
        "score": round(score_out, 3),
        "step_max": float(step_max), "slope_max": float(slope_max),
        "wrap_max_db": float(wrap_max_db),
        "own_step": round(winrec["own_step"], 6),
        "limit": bool(score_out > 1.0),
        "n_crops": len(trials),
        "ladder": [{"fade_s": round(r["fade_s"], 4), "step_db": round(r["step_db"], 2),
                    "join_slope": round(r["join_slope"], 3), "wrap_db": round(r["wrap_db"], 2),
                    "score": round(r["score"], 3)}
                   for r in winrec["tried"]],
        "crops": [{"lag": round(r["lag"], 4), "corr": r["corr"],
                   "dur": round(r["dur"], 4), "step_db_crop": r["step_db_crop"],
                   "fade_s": round(r["fade_s"], 4), "step_db": round(r["step_db"], 2),
                   "join_slope": round(r["join_slope"], 3), "wrap_db": round(r["wrap_db"], 2),
                   "score": round(r["score"], 3)}
                  for r in sorted(trials, key=lambda r: r["score"])[:8]]}


def extend_loop(x, sr, seconds, fade_s=0.05):
    """Extend a clip to `seconds` by looping it (closed first, so the joins are
    inaudible). The deterministic 'make it longer' lane - no model, no VRAM."""
    y = loop_close(x, sr, fade_s)
    need = int(seconds * sr)
    parts = []
    got = 0
    while got < need:
        parts.append(y)
        got += y.shape[-1]
    return np.concatenate(parts, axis=-1)[..., :need].astype("float32")


# ------------------------------------------------- modulation / pitch / space
def chorus(x, sr, rate_hz=0.6, depth_ms=8.0, voices=2, mix=0.35, base_ms=18.0):
    """Chorus: LFO-modulated delay voices (fixed phase offsets, so it is
    deterministic). Widens a thin generated voice or a mono SFX without
    changing its loudness envelope."""
    x = np.atleast_2d(np.asarray(x, "float64"))
    n = x.shape[-1]
    t = np.arange(n) / sr
    out = x.copy()
    for v in range(1, max(1, int(voices)) + 1):
        d = (base_ms / 1000.0 * sr) + (depth_ms / 1000.0 * sr) * \
            (0.5 + 0.5 * np.sin(2 * np.pi * rate_hz * t + v * 0.7))
        idx = np.arange(n) - d
        i0 = np.floor(idx).astype(np.int64)
        frac = idx - i0
        ok = i0 >= 0
        i0c = np.clip(i0, 0, n - 2)
        for ch in range(x.shape[0]):
            y = np.zeros(n)
            y[ok] = x[ch, i0c[ok]] * (1 - frac[ok]) + x[ch, i0c[ok] + 1] * frac[ok]
            out[ch] += y * (mix / max(1, voices))
    return out.astype("float32")


def _f0_frame(frame, sr, fmin=55.0, fmax=1200.0):
    """Autocorrelation f0 with parabolic peak interpolation; 0.0 = unvoiced."""
    if len(frame) < 3:                      # nothing to resolve (a 2048 window cannot
        return 0.0                          # see below 55 Hz, an empty one sees nothing)
    frame = frame - frame.mean()
    e = float((frame * frame).sum())
    if e < 1e-9:
        return 0.0
    n = len(frame)
    spec = np.fft.rfft(frame, n=2 * n)
    ac = np.fft.irfft(np.abs(spec) ** 2, n=2 * n)[:n]
    lo, hi = int(sr / fmax), min(n - 2, int(sr / fmin))
    if hi <= lo + 2:
        return 0.0
    seg = ac[lo:hi] / (ac[0] + 1e-12)
    k = int(np.argmax(seg))
    if seg[k] < 0.30:
        return 0.0
    a, b, c = seg[max(k - 1, 0)], seg[k], seg[min(k + 1, len(seg) - 1)]
    den = (a - 2 * b + c)
    shift = 0.5 * (a - c) / den if abs(den) > 1e-12 else 0.0
    lag = (lo + k + shift)
    return float(sr / lag) if lag > 0 else 0.0


def autotune(x, sr, strength=1.0, root_hz=440.0, scale=(0, 2, 4, 5, 7, 9, 11),
             frame_s=0.020, smooth=0.04, max_shift_st=4.0):
    """Auto-tune flavour pitch correction: per-frame f0 -> nearest scale degree
    -> frame-wise pitch ratio, overlap-added. Not transparent by design: the
    hard-tune artifact is the point for monster / goblin / cultist voices, and
    the same code is the vocal-cohesion lever on a roster of generated voices.
    Deterministic (no randomness, fixed frame grid)."""
    x = np.asarray(x, "float64")
    mono = np.ndim(x) == 1
    rows = np.atleast_2d(x)
    hop = max(8, int(frame_s * sr))
    win = 2 * hop
    n = rows.shape[-1]
    starts = list(range(0, max(1, n - win), hop))
    ratios = []
    for s in starts:
        f0 = _f0_frame(rows[0, s:s + win], sr)
        if f0 <= 0:
            ratios.append(1.0)
            continue
        st = 12.0 * math.log2(f0 / root_hz)
        deg = np.array(scale, float)
        octs = np.arange(-4, 5) * 12.0
        grid = np.concatenate([deg + o for o in octs])
        target = grid[np.argmin(np.abs(grid - st))]
        r = 2.0 ** ((target - st) / 12.0)
        r = float(np.clip(r, 2.0 ** (-max_shift_st / 12.0), 2.0 ** (max_shift_st / 12.0)))
        ratios.append(1.0 + (r - 1.0) * float(np.clip(strength, 0.0, 1.0)))
    ratios = np.asarray(ratios, float)
    if len(ratios) > 3 and smooth > 0:
        k = max(1, int(smooth / frame_s))
        ratios = np.convolve(ratios, np.ones(k) / k, mode="same")
    out = np.zeros((rows.shape[0], n + win))
    for i, s in enumerate(starts):
        fr = rows[:, s:s + win]
        r = ratios[i]
        if abs(r - 1.0) < 1e-4:
            y = fr
        else:
            L = fr.shape[-1]
            idx = np.linspace(0.0, L - 1.0, max(2, int(round(L / r))))
            i0 = idx.astype(np.int64)
            frac = idx - i0
            y = np.stack([fr[c, i0] * (1 - frac) + fr[c, np.clip(i0 + 1, 0, L - 1)] * frac
                          for c in range(fr.shape[0])])
        w = np.hanning(y.shape[-1])
        t = min(s + y.shape[-1], out.shape[-1])
        seg = t - s
        out[:, s:t] += y[:, :seg] * w[:seg]
    env = np.zeros(out.shape[-1])
    for i, s in enumerate(starts):
        t = min(s + win, out.shape[-1])
        env[s:t] += 1.0
    out = np.divide(out, env, out=np.zeros_like(out), where=env > 1e-6)[:, :n]
    return (out[0] if mono else out).astype("float32")


def muffle(x, sr, distance_m=3.0, air=1.1, room=0.0, pre_delay_ms=0.0, gain_db=None):
    """Distance / muffling: air absorbs HF with distance (cutoff falls with it),
    level falls off, an optional room send and pre-delay put the sound AT a
    place. This is the cohesion lever for 'they belong in the same dungeon':
    every asset uses the same air, room, and loudness law."""
    x = np.asarray(x, "float64")
    d = max(0.0, float(distance_m))
    fc = max(320.0, 14000.0 * math.exp(-d / max(float(air), 0.05)))
    y = lowpass(x, sr, fc)
    y = y / (1.0 + 0.55 * d)
    if gain_db is not None:
        y = y * (10.0 ** (float(gain_db) / 20.0))
    if room > 0:
        y = reverb_schroeder(y, sr, seconds=0.55 + 0.06 * d, wet=float(room), damping=0.5)
    if pre_delay_ms > 0:
        k = int(pre_delay_ms / 1000.0 * sr)
        pad = np.zeros((1 if np.ndim(y) == 1 else np.atleast_2d(y).shape[0], k), "float32")
        y = np.concatenate([pad, np.atleast_2d(y)], axis=-1)
    return y.astype("float32")


# ------------------------------------------------------------- room simulation
#
# Pre-defined rooms (owner, 2026-12-02): hallway, small room, large room, tavern,
# cave, forest, lab - the places a Guild Master sound happens in. A room is three
# measurable things, and this kit builds all three out of numbers, so a preset is
# a row of physics, not a plug-in's secret:
#
#   1. the TAIL: RT60 per octave band, from geometry + surface material, Sabine
#      with the air term: RT60 = 0.161 V / (A + 4 m V), A = sum(area * alpha(f));
#   2. the EARLY REFLECTIONS: discrete taps at t = 2d/c for a wall at distance d
#      (a corridor's 1.1 m side walls give 6.4 ms flutter - that is what makes a
#      corridor sound like a corridor), duller than the direct path;
#   3. the AIR: ISO 9613-1 absorption, A(f) = alpha(f) * r, which is why a shout
#      down a cave is a rumble (at 20 C / 50 % RH: 0.29 dB/km at 100 Hz,
#      4.66 dB/km at 1 kHz, 158.8 dB/km at 10 kHz).
#
# The knob names follow the reverb the game industry actually ships: Audiokinetic
# RoomVerb, built into Wwise - Pre Delay (default 25 ms), Decay Time = the LOW
# frequency RT60 (default 1.2 s), HF Damping = low:high decay ratio (default
# 2.25), ER Level and Reverb Level (default -20 dB), Density, Diffusion, Stereo
# Width. A ROOMS row is those fields, so a preset reads the same way in this kit
# as on the game's reverb bus, and the door can hand a designer the numbers
# instead of only a WAV.
#
# The RT60 presets sit in the published building-acoustics bands: studio under
# 0.3 s, small meeting room 0.4-0.5, classroom 0.6-0.8, restaurant 0.6-0.8,
# auditorium 1.5, concert hall 1.8-2.2, cathedral 3.0+. Sabine is printed beside
# every preset as a cross-check and it is ALWAYS the larger number: it is the
# sealed, empty, diffuse-field figure, and a real room has a doorway (alpha = 1),
# furniture, and people, and no small hard room ever reaches a diffuse field.
# The verifier gates the RT60 it MEASURES off the generated impulse against the
# preset, and asserts Sabine >= preset.

C_SOUND_MS = 343.0                      # speed of sound, m/s (20 C)
SABINE_K = 0.161                        # 24*log10(2)/c
OCT6 = (125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0)    # the bands the material tables use
AIR_BANDS = (31.5, 63.0, 125.0, 250.0, 500.0, 1000.0, 2000.0, 4000.0, 8000.0, 16000.0)

# Octave-band absorption coefficient alpha (fraction of incident energy a
# surface absorbs) - the standard building-material table (e.g. the table
# reproduced at calculla.com/sound_absorption_coefficients, from the usual
# Sabine-era survey data). Band order is OCT6.
MATERIALS = {
    "stone_brick": [0.03, 0.03, 0.03, 0.04, 0.05, 0.07],       # natural brick
    "stone_rough": [0.01, 0.02, 0.04, 0.06, 0.08, 0.10],       # poured concrete, rough, unpainted
    "plaster": [0.01, 0.02, 0.02, 0.03, 0.04, 0.05],           # gypsum/lime on masonry
    "marble_tile": [0.01, 0.01, 0.01, 0.01, 0.02, 0.02],       # glazed tile
    "wood_parquet": [0.04, 0.04, 0.07, 0.06, 0.06, 0.07],      # parquet on concrete
    "wood_floor_joists": [0.15, 0.11, 0.10, 0.07, 0.06, 0.07],
    "wood_deck": [0.24, 0.19, 0.14, 0.08, 0.13, 0.10],         # tongue-and-groove decking
    "wood_door": [0.10, 0.07, 0.05, 0.04, 0.04, 0.04],         # solid wood panel door
    "carpet": [0.01, 0.02, 0.06, 0.15, 0.25, 0.45],
    "drapery": [0.14, 0.35, 0.53, 0.75, 0.70, 0.60],           # 18 oz/yd2, pleated 50 %
    "crowd": [0.50, 0.56, 0.66, 0.76, 0.80, 0.76],             # benches, fully occupied
    "water_ice": [0.008, 0.008, 0.013, 0.015, 0.020, 0.025],   # wet rock / standing water
    "glass": [0.18, 0.06, 0.04, 0.03, 0.02, 0.02],
    "opening": [1.0, 1.0, 1.0, 1.0, 1.0, 1.0],                 # a doorway: in, and gone
    "leaf_litter": [0.10, 0.20, 0.35, 0.50, 0.60, 0.65],       # forest floor and foliage
}

# The preset table. rt60 = (low < 250 Hz, mid 250-2000, high > 2000) in seconds;
# er_taps = (ms after the pre-delay, dB relative to the direct path) from the
# room's own geometry (t = 2d/c); er_level_db / reverb_level_db are RoomVerb's
# bus gains; wet is the send amount apply_room uses by default; width is
# RoomVerb's Stereo Width (0-180 degrees of L/R decorrelation).
ROOMS = {
    "hallway": {
        "title": "dungeon corridor 6.0 x 2.2 x 2.8 m, rough stone, one open door",
        "dims": (6.0, 2.2, 2.8), "volume_m3": 36.96,
        "surfaces": [("stone_brick", 44.4), ("stone_rough", 13.2),
                     ("stone_brick", 13.2), ("opening", 1.5)],
        "rt60": (0.95, 0.75, 0.45),
        "pre_delay_ms": 4.0,
        # 1.1 m side walls -> 6.4 ms, 1.4 m floor/ceiling -> 8.2 ms, then the
        # flutter multiples and the 3 m end wall at 17.5 ms
        "er_taps": [(6.4, -6.5), (8.2, -8.0), (12.8, -10.5), (16.4, -12.0),
                    (17.5, -13.5), (24.6, -15.5), (31.0, -17.5)],
        "er_hf_fc": 7000.0, "er_level_db": -13.0, "reverb_level_db": -18.0,
        "wet": 0.34, "width": 130.0, "air": (14.0, 65.0), "lufs": -16.0,
        "eq": (0.0, 0.0, -1.0),
        "notes": "the narrow-axis flutter is the cue; Sabine over-predicts badly "
                 "here because a corridor is a duct, not a diffuse field.",
    },
    "room_small": {
        "title": "cellar chamber 4.0 x 4.0 x 3.0 m, stone walls, wood floor, door",
        "dims": (4.0, 4.0, 3.0), "volume_m3": 48.0,
        "surfaces": [("stone_brick", 46.4), ("wood_door", 1.6),
                     ("wood_parquet", 16.0), ("stone_brick", 16.0)],
        "rt60": (0.55, 0.42, 0.28),           # the 0.4-0.5 s small-room class
        "pre_delay_ms": 3.0,
        "er_taps": [(8.75, -7.0), (11.7, -7.5), (17.5, -10.0), (23.4, -12.0),
                    (26.2, -13.5), (31.0, -15.0), (35.0, -17.0)],
        "er_hf_fc": 8000.0, "er_level_db": -14.0, "reverb_level_db": -20.0,
        "wet": 0.26, "width": 95.0, "air": (14.0, 65.0), "lufs": -16.0,
        "eq": (0.0, 0.0, 0.0),
        "notes": "tight, dry, talky: the default voice/one-shot room.",
    },
    "room_large": {
        "title": "great hall 18 x 12 x 7 m, stone, timber roof",
        "dims": (18.0, 12.0, 7.0), "volume_m3": 1512.0,
        "surfaces": [("stone_brick", 420.0), ("stone_rough", 216.0), ("wood_deck", 216.0)],
        "rt60": (2.20, 1.80, 1.10),           # concert-hall class 1.8-2.2 s
        "pre_delay_ms": 12.0,
        "er_taps": [(35.0, -8.0), (52.0, -10.0), (70.0, -11.5), (88.0, -13.0),
                    (105.0, -14.5), (130.0, -16.0), (160.0, -18.0), (200.0, -20.0)],
        "er_hf_fc": 6000.0, "er_level_db": -15.0, "reverb_level_db": -16.0,
        "wet": 0.40, "width": 165.0, "air": (18.0, 50.0), "lufs": -17.0,
        "eq": (-1.0, 0.0, -1.5),
        "notes": "the guild hall: a long tail with the top end already gone.",
    },
    "tavern": {
        "title": "tavern 12 x 8 x 4 m, stone, wood floor, beams, drapery, crowd",
        "dims": (12.0, 8.0, 4.0), "volume_m3": 384.0,
        "surfaces": [("stone_brick", 140.0), ("drapery", 20.0), ("wood_parquet", 96.0),
                     ("wood_deck", 96.0), ("crowd", 30.0)],
        "rt60": (0.85, 0.65, 0.40),           # restaurant class 0.6-0.8 s
        "pre_delay_ms": 8.0,
        "er_taps": [(20.0, -10.0), (31.0, -12.0), (44.0, -13.5), (58.0, -15.0),
                    (72.0, -16.5), (90.0, -18.5)],
        "er_hf_fc": 5000.0, "er_level_db": -16.0, "reverb_level_db": -18.0,
        "wet": 0.30, "width": 145.0, "air": (20.0, 45.0), "lufs": -16.0,
        "eq": (1.5, 0.0, -2.5),
        "notes": "wood and bodies eat the top end first: warm, close, intelligible.",
    },
    "cave": {
        "title": "cave 25 x 18 x 6 m, wet rock, sealed",
        "dims": (25.0, 18.0, 6.0), "volume_m3": 2700.0,
        "surfaces": [("stone_rough", 516.0), ("water_ice", 450.0), ("stone_rough", 450.0)],
        "rt60": (3.50, 2.80, 1.60),           # cathedral class 3.0+
        "pre_delay_ms": 15.0,
        "er_taps": [(45.0, -9.0), (67.0, -11.0), (88.0, -12.5), (110.0, -14.0),
                    (150.0, -16.0), (200.0, -18.0), (260.0, -20.0), (330.0, -22.0)],
        "er_hf_fc": 4500.0, "er_level_db": -16.0, "reverb_level_db": -14.0,
        "wet": 0.45, "width": 170.0, "air": (12.0, 80.0), "lufs": -18.0,
        "eq": (-2.0, 0.0, -4.0),
        "notes": "wet rock absorbs HF, the sealed volume holds the low end: huge, dark.",
    },
    "forest": {
        "title": "forest exterior: no enclosure, soft ground, cold damp air",
        "dims": (0.0, 0.0, 0.0), "volume_m3": 0.0,
        "surfaces": [("leaf_litter", 400.0)],
        "rt60": (0.0, 0.0, 0.0),              # outdoors: no tail at all
        "pre_delay_ms": 0.0,
        "er_taps": [(25.0, -20.0), (41.0, -24.0), (63.0, -27.0), (88.0, -30.0),
                    (120.0, -33.0)],
        "er_hf_fc": 3200.0, "er_level_db": -12.0, "reverb_level_db": -30.0,
        "wet": 0.12, "width": 175.0, "air": (12.0, 80.0), "lufs": -19.0,
        "eq": (-1.0, 0.0, -3.0),
        "notes": "outdoors is an AIR problem, not a TAIL problem: distance kills the "
                 "top end and the soft ground scatters what is left. The preset has "
                 "no RT60 on purpose - the verifier asserts that.",
    },
    "lab": {
        "title": "ritual chamber 10 x 10 x 8 m, stone, domed (the magic room)",
        "dims": (10.0, 10.0, 8.0), "volume_m3": 800.0,
        "surfaces": [("stone_brick", 320.0), ("stone_rough", 100.0), ("stone_brick", 100.0)],
        "rt60": (1.70, 1.35, 0.80),
        "pre_delay_ms": 10.0,
        "er_taps": [(29.0, -8.0), (41.0, -10.0), (57.0, -12.0), (78.0, -14.0),
                    (95.0, -16.0), (120.0, -18.0), (150.0, -20.0)],
        "er_hf_fc": 5500.0, "er_level_db": -15.0, "reverb_level_db": -17.0,
        "wet": 0.36, "width": 150.0, "air": (16.0, 55.0), "lufs": -17.0,
        "eq": (2.5, 0.0, -2.0),
        "notes": "a tall stone room booms: the +2.5 dB low shelf stands in for the "
                 "axial modes around 60-120 Hz that make a chamber feel sacred.",
    },
}


def _room(spec):
    """A room = a ROOMS name, or a row of numbers (the door can send a custom
    room). A dict must carry the fields the builder reads; the rest default to
    the neutral (dry, narrow, warm-air) values, so a partial row is legal."""
    if isinstance(spec, str):
        if spec not in ROOMS:
            raise ValueError("unknown room %r (rooms: %s)" % (spec, ", ".join(sorted(ROOMS))))
        return ROOMS[spec]
    if not isinstance(spec, dict):
        raise ValueError("room must be a name or a dict, got %s" % type(spec).__name__)
    row = {"title": "custom", "dims": (0.0, 0.0, 0.0), "volume_m3": 0.0, "surfaces": [],
           "rt60": (0.6, 0.5, 0.3), "pre_delay_ms": 10.0, "er_taps": [(15.0, -8.0)],
           "er_hf_fc": 6000.0, "er_level_db": -14.0, "reverb_level_db": -18.0,
           "wet": 0.30, "width": 120.0, "air": (20.0, 50.0), "lufs": -16.0,
           "eq": (0.0, 0.0, 0.0), "notes": ""}
    row.update(spec)
    for key in ("rt60", "er_taps", "pre_delay_ms", "reverb_level_db"):
        if key not in spec:
            raise ValueError("a custom room needs %s" % key)
    return row


def air_alpha(f, t_c=20.0, rh=50.0, p_kpa=101.325):
    """Atmospheric absorption coefficient in dB per METRE (ISO 9613-1:1993 as
    revised by Bass, Sutherland, Zuckerwar, Blackstock & Hester 1995, JASA 97(1)
    680: a classical term plus the O2 and N2 vibrational relaxations). Total
    attenuation over a path is alpha * r. Ported from the published reference
    implementation and gated against its test table by verify_dsp.py. The
    memorable rows at 20 C / 50 % RH / 1 atm: 0.294 dB/km at 100 Hz, 4.66 at
    1 kHz, 158.8 at 10 kHz. At 5 % RH it is 26.51 at 1 kHz: very DRY air
    absorbs more at 1 kHz than damp air (the N2 relaxation peak), and at 0 C
    more than at 20 C - a cold dungeon is duller than a warm one for free."""
    T = float(t_c) + 273.15
    pr = float(p_kpa) / 101.325
    h = float(rh) * 10.0 ** (-6.8346 * (273.16 / T) ** 1.261 + 4.6151) / pr
    f_o2 = pr * (24.0 + 4.04e4 * h * (0.02 + h) / (0.391 + h))
    f_n2 = pr * (T / 293.15) ** -0.5 * (9.0 + 280.0 * h *
                                        math.exp(-4.170 * ((T / 293.15) ** (-1.0 / 3.0) - 1.0)))
    classical = 1.84e-11 * (101.325 / float(p_kpa)) * math.sqrt(T / 293.15)
    a_o2 = 0.01275 * math.exp(-2239.1 / T) * f_o2 / (f_o2 ** 2 + f * f)
    a_n2 = 0.1068 * math.exp(-3352.0 / T) * f_n2 / (f_n2 ** 2 + f * f)
    return 8.686 * float(f) * float(f) * (classical + (T / 293.15) ** -2.5 * (a_o2 + a_n2))


def air_absorb(x, sr, distance_m=10.0, t_c=20.0, rh=50.0, p_kpa=101.325,
               spreading=True, clamp_db=90.0):
    """Distance filtering by the ISO 9613-1 law: a cascade of octave-spaced
    peaking filters (Q 1.4) gain-matched to the BAND-TO-BAND STEPS of
    A(f) = alpha(f) * r, which is how the reference player does it, plus 1/r
    geometric spreading (20*log10 r, referenced to 1 m). A(f) is clamped at
    `clamp_db` because below that float32 has nothing left to hear.
    muffle() is the taste lever (one pole, a gain, a room send); this is the
    physics lever, and the room presets use it."""
    x = np.atleast_2d(np.asarray(x, "float64"))
    r = max(0.0, float(distance_m))
    nyq = 0.45 * float(sr)
    bands = [f for f in AIR_BANDS if f < nyq]
    if not bands:
        return x.astype("float32")
    prev = 0.0
    y = x
    for f in bands:
        raw = air_alpha(f, t_c, rh, p_kpa) * r
        a = min(float(clamp_db), raw)
        # A(f) must keep rising: once a band hits the clamp the shelves stop
        # doing anything, and a peaking cascade bounces (the 16 kHz band came
        # back ABOVE 8 kHz at 2 km, which pushed the centroid UP with distance -
        # the opposite of the law). Above the clamp the curve is continued at
        # 6 dB per band: nothing above there is audible in float32 anyway.
        if a <= prev:
            a = prev + (6.0 if prev >= float(clamp_db) - 1e-6 else 0.0)
        step = a - prev
        if step > 0.01:
            y = shelf_high(y, sr, f, -step)
        prev = a
    if spreading and r > 1.0:
        y = y / r
    return y.astype("float32")


def sabine_rt60(volume_m3, surfaces, t_c=20.0, rh=50.0, p_kpa=101.325, bands=OCT6):
    """RT60 per octave band from geometry + materials, Sabine with the air term:

        RT60 = 0.161 V / (A + 4 m V),   A = sum(area * alpha(f))

    m is the atmospheric coefficient in m^-1 (the dB/m figure / 8.686), V the
    volume. A doorway counts as `opening` (alpha 1.0). Returns {band_hz: s}.
    It is the sealed, empty, diffuse-field number, so it is a cross-check
    column, not the preset: for a small hard room it over-predicts by 3-5x."""
    v = float(volume_m3)
    if v <= 0.0:
        return {}
    out = {}
    for i, f in enumerate(bands):
        a = 0.0
        for mat, area in surfaces:
            row = MATERIALS[mat]
            a += float(area) * row[min(i, len(row) - 1)]
        m = air_alpha(f, t_c, rh, p_kpa) / 8.686
        out[float(f)] = SABINE_K * v / (a + 4.0 * m * v)
    return out


def _room_ir_parts(name, sr=48000, tail_s=None, seed=1234, stereo=True):
    """(ir, parts) for a ROOMS row. The impulse is built from the row:
      * direct tap at t=0 (amplitude 1.0),
      * the early reflections: impulses at pre_delay + each tap time, lowpassed
        at er_hf_fc (a stone reflection is duller than the direct path) and
        scaled by the tap level and RoomVerb's ER Level,
      * the tail: three band-split noise components (below 250, 250-2000, above
        2000 Hz), each unit-RMS, each decaying at ITS OWN RT60 (exp(-6.908 t /
        RT60), 6.908 = ln 1000 = -60 dB), summed and scaled by Reverb Level.
    A stereo row decorrelates the side channel: taps re-weighted odd/even, tail
    from a second seed, shifted by a width-dependent fraction of a millisecond.
    Deterministic: the verifier hashes the bytes."""
    r = _room(name)
    rt = [float(v) for v in r["rt60"]]
    span = float(tail_s) if tail_s not in (None, "") else (
        0.40 if max(rt) <= 0.0 else min(6.0, 1.25 * max(rt)))
    n = max(int(round(span * sr)) + 1, int(0.05 * sr))
    t = np.arange(n) / float(sr)
    sr = float(sr)

    def one(s_i, odd_gain, even_gain, shift):
        rng = np.random.default_rng(int(s_i))
        noise = rng.standard_normal(n)
        lo = lowpass(noise, sr, 250.0, order=2)
        hi = highpass(noise, sr, 2000.0, order=2)
        mid = noise - lo - hi
        pre_s = float(r["pre_delay_ms"]) / 1000.0
        # The tail BUILDS UP over the pre-delay (1 - exp(-3t/pre)): a real room
        # has no diffuse energy at t=0, the density arrives after the first
        # reflections. Without this the tail sits on top of the direct path and
        # the pre-delay stops being a parameter (measured: the ER tap no longer
        # showed as the largest peak after t=0).
        build = (1.0 - np.exp(-3.0 * t / pre_s)) if pre_s > 0.0 else np.ones(n)
        tail = np.zeros(n)
        for band, secs in ((lo, rt[0]), (mid, rt[1]), (hi, rt[2])):
            if secs <= 0.0:
                continue
            rms = float(np.sqrt((band ** 2).mean()) + 1e-12)
            tail += (band / rms) * np.exp(-6.9078 * t / secs)
        tail = tail * build
        pre = int(round(pre_s * sr))
        er = np.zeros(n)
        for i, (ms, db) in enumerate(r["er_taps"]):
            k = pre + int(round(float(ms) / 1000.0 * sr))
            if 0 <= k < n:
                er[k] += 10.0 ** (float(db) / 20.0) * (odd_gain if i % 2 == 0 else even_gain)
        er = lowpass(er, sr, min(float(r["er_hf_fc"]), 0.45 * sr), order=1)
        # The ENERGY law (measured, and the second version's fix): the direct tap
        # is 1.0, the early-reflection TRAIN's total energy is 10^(er_level_db/10)
        # and the tail's is 10^(reverb_level_db/10), both relative to the direct
        # path - which is what RoomVerb's ER Level / Reverb Level mean. The tap
        # dB numbers are therefore the PATTERN (relative amplitudes) and the two
        # level knobs set the energy. The first version scaled each part by its
        # own linear gain, so a 3.5 s cave tail carried 800x the direct path's
        # energy and a thump through apply_room peaked at +24 dBFS.
        er = er * math.sqrt(10.0 ** (float(r["er_level_db"]) / 10.0) /
                            max(float((er ** 2).sum()), 1e-12))
        tail = tail * math.sqrt(10.0 ** (float(r["reverb_level_db"]) / 10.0) /
                                max(float((tail ** 2).sum()), 1e-12))
        ir = er + tail
        ir[0] += 1.0
        if shift:
            ir = np.roll(ir, int(round(shift)))
        return ir, er, tail

    ir_l, er_l, tail_l = one(seed, 1.0, 0.55, 0)
    scale = max(1.0, float(np.abs(ir_l).max()))
    ir_l = ir_l / scale
    pre_i = int(round(float(r["pre_delay_ms"]) / 1000.0 * sr))
    last_i = pre_i + int(round(float(r["er_taps"][-1][0]) / 1000.0 * sr))
    w0 = max(0, pre_i - int(round(0.003 * sr)))
    w1 = min(len(ir_l), last_i + int(round(0.005 * sr)))
    e_tot = float((ir_l ** 2).sum())
    e_dir = float(ir_l[0] ** 2)
    e_er = float((ir_l[w0:w1] ** 2).sum()) - e_dir
    parts = {"name": name, "n": n, "tail_s": round(n / sr, 3),
             "rt60_preset_s": rt, "er_taps": len(r["er_taps"]),
             "first_er_ms": round(float(r["pre_delay_ms"]) + float(r["er_taps"][0][0]), 2),
             "ir_energy": round(e_tot, 4), "ir_peak": round(float(np.abs(ir_l).max()), 4),
             "direct_e": e_dir / (e_tot + 1e-18),
             "er_e": e_er / (e_tot + 1e-18),
             "tail_e": (e_tot - e_dir - e_er) / (e_tot + 1e-18)}
    if stereo and float(r["width"]) > 0.0:
        shift = (0.4 + 2.0 * float(r["width"]) / 180.0) / 1000.0 * sr
        ir_r, _, _ = one(seed + 1, 0.55, 1.0, shift)
        ir_r = ir_r / scale
        ir = np.stack([ir_l, ir_r]).astype("float32")
        parts["channels"] = 2
    else:
        ir = ir_l.astype("float32")
        parts["channels"] = 1
    parts["scale"] = round(scale, 4)
    return ir, parts


def room_ir(name, sr=48000, tail_s=None, seed=1234, stereo=True):
    """The impulse response of a ROOMS row (see _room_ir_parts)."""
    return _room_ir_parts(name, sr, tail_s, seed, stereo)[0]


def room_conv(x, sr, ir, wet=0.30):
    """Convolution with a mono or stereo IR: a mono source into a stereo IR
    gives the room around the source (each output channel is the source against
    that channel's impulse), a stereo source maps diagonally. Energy mix is the
    same sqrt(1-wet)/sqrt(wet) law as reverb_conv, and the length is the
    input's (the pre-delay shifts the wet path inside the window, as reverb_conv
    does)."""
    x2 = np.atleast_2d(np.asarray(x, "float64"))
    ir = np.asarray(ir, "float64")
    n = x2.shape[-1]
    if ir.ndim == 1:
        y = np.stack([signal.fftconvolve(ch, ir, mode="full")[:n] for ch in x2])
    else:
        chans = ir.shape[0]
        y = np.zeros((chans, n))
        for oc in range(chans):
            for ic in range(min(x2.shape[0], chans)):
                y[oc] += signal.fftconvolve(x2[ic], ir[oc], mode="full")[:n]
    dry, wetm = math.sqrt(1.0 - float(wet)), math.sqrt(float(wet))
    dry_side = to_stereo(x2) if (ir.ndim > 1 and x2.shape[0] < 2) else x2
    return (np.asarray(dry_side) * dry + y * wetm).astype("float32")


def apply_room(x, sr, name="", wet=None, distance_m=0.0, air=True, stereo=True,
               tail_s=None, seed=1234):
    """Place a sound in a ROOMS row: ISO 9613-1 air at `distance_m` (using the
    room's own temperature/humidity), then convolution with the room's impulse
    (direct + early reflections + band-decayed tail), then the room's stereo
    width. `wet` defaults to the room's declared send. Deterministic: no
    randomness beyond the fixed IR seed. (Signature is (x, sr, name=...) so the
    op registry's takes-sr rule sees it: the first version put `name` first and
    the door path handed the signal to the room name.)"""
    r = _room(name)
    x = np.atleast_2d(np.asarray(x, "float64"))
    if air and float(distance_m) > 0.0:
        t_c, rh = r["air"]
        x = air_absorb(x, sr, distance_m, t_c, rh)
    ir = room_ir(name, sr=sr, tail_s=tail_s, seed=seed, stereo=stereo and float(r["width"]) > 0)
    y = room_conv(x, sr, ir, wet=r["wet"] if wet is None else float(wet))
    if float(r["width"]) > 0.0 and np.atleast_2d(y).shape[0] > 1:
        y = stereo_width(y, float(r["width"]) / 90.0)
    return y.astype("float32")


def room_report(name, sr=48000):
    """A room as numbers: the preset, the RT60 MEASURED off the generated
    impulse (kit rt60), Sabine's cross-check, the first early reflection, and
    how the energy splits direct / early / tail. This is what the door returns
    for `room=`, so a designer sees the space they asked for.

    The RT60 is measured on the TAIL (the direct tap and the early-reflection
    window stripped): kit rt60 counts down 60 dB from the peak, and the peak of
    an IR is the direct tap, which sits 15-30 dB above the tail. Measuring the
    whole IR therefore reads ~0.6x the room's decay (measured 0.53-0.71x) -
    true of the impulse, useless as a room size."""
    r = _room(name)
    ir, parts = _room_ir_parts(name, sr=sr)
    probe = to_mono(ir)
    strip = int(round((float(r["pre_delay_ms"]) + float(r["er_taps"][-1][0]) + 5.0) / 1000.0 * sr))
    m_s, complete = rt60(probe[strip:] if strip < len(probe) else probe, sr)
    f_s, f_full = rt60(probe, sr)
    sab = sabine_rt60(r["volume_m3"], r["surfaces"], r["air"][0], r["air"][1])
    return {"room": name if isinstance(name, str) else r.get("title", "custom"),
            "title": r["title"], "sr": int(sr),
            "preset_rt60_s": {"low": r["rt60"][0], "mid": r["rt60"][1], "high": r["rt60"][2]},
            "measured_rt60_s": round(m_s, 3), "measured_rt60_complete": bool(complete),
            "measured_rt60_full_s": round(f_s, 3),
            "tail_strip_ms": round(strip / float(sr) * 1000.0, 1),
            "sabine_rt60_s": {str(int(k)): round(v, 3) for k, v in sorted(sab.items())},
            "ir_tail_s": parts["tail_s"], "ir_channels": parts["channels"],
            "er_taps": parts["er_taps"], "first_er_ms": parts["first_er_ms"],
            "pre_delay_ms": r["pre_delay_ms"], "wet": r["wet"], "width": r["width"],
            "air_c_rh": list(r["air"]), "lufs_target": r["lufs"],
            "energy_direct": round(parts["direct_e"], 4),
            "energy_er": round(parts["er_e"], 4), "energy_tail": round(parts["tail_e"], 4),
            "notes": r["notes"]}


def distort(x, drive=6.0, mix=1.0, mode="tanh"):
    """Drive in four flavours: tanh (warm saturation), fuzz (hard clip), fold
    (lo-fi bit fold), crush (quantise). All deterministic, all raise HF - the
    verifier measures the HF cost so the setting is chosen, not guessed."""
    x = np.asarray(x, "float64")
    m = str(mode).lower()
    if m == "tanh":
        y = np.tanh(drive * x) / math.tanh(max(drive, 1e-6))
    elif m == "fuzz":
        y = np.clip(drive * x, -1.0, 1.0)
    elif m == "fold":
        y = np.sin(np.clip(drive * x, -3.0, 3.0) * math.pi / 2.0)
    elif m in ("crush", "bits"):
        q = max(2.0, float(drive))
        y = np.round(x * q) / q
    else:
        raise ValueError("distort mode must be tanh|fuzz|fold|crush")
    return (x * (1.0 - mix) + y * mix).astype("float32")


def dynamics(x, sr, gate_db=-48.0, gate_atten_db=-30.0, thresh_db=-18.0, ratio=3.0,
             attack_ms=8.0, release_ms=120.0, knee_db=6.0, gate_ratio=3.0, makeup=True):
    """Gate + soft-knee compressor in one pass: the "compression with adjustable
    gating" ask. The gate is a soft EXPANDER under `gate_db` (it pulls signals
    below the threshold down toward `gate_atten_db`, at `gate_ratio` times the
    overshoot, ramped by the envelope); the compressor is a soft knee over
    `thresh_db`. The first version divided the expander slope by `abs(gate_db)`,
    which made it a no-op at any realistic threshold (measured: the floor went
    UP 7 dB), so the slope is a parameter now, not an accident of the units."""
    x = np.atleast_2d(np.asarray(x, "float64"))
    env = _envelope(x, sr, attack_ms, release_ms)
    db = 20 * np.log10(np.maximum(env, 1e-9))
    g_db = np.zeros_like(db)
    below = db < gate_db
    g_db[below] = np.clip((db[below] - gate_db) * (1.0 - 1.0 / max(float(gate_ratio), 1.0)),
                          float(gate_atten_db), 0.0)
    over = db - thresh_db
    soft = (over > -knee_db) & (over < knee_db)
    hard = over >= knee_db
    g_db[soft] -= (over[soft] + knee_db) ** 2 / (4 * knee_db) * (1 - 1 / max(ratio, 1.0))
    g_db[hard] -= over[hard] * (1 - 1 / max(ratio, 1.0))
    y = x * (10.0 ** (g_db / 20.0))
    if makeup:
        y = y * (peak(x) / max(peak(y), 1e-9))
    return y.astype("float32")


# ------------------------------------------------------------------ modulation
# The ask, in one sentence: "pass a sound file and a percentage time series of
# values that are transitioned between, to perform an operation on the sound -
# most commonly a fade in at the start and/or a fade out at the end, but also
# all sorts of manipulations." That is an AUTOMATION LANE (the DAW/Wwise word
# for a keyframe clip): keyframes over time, interpolated to sample rate,
# driving ONE lever. The lever picks the engine:
#
#   gain, gain_db, pan, width   sample-domain multiply, exact (a fade is the
#                               2-keyframe case, so fade() is a special case of this)
#   fc, hpf, tilt_db            one filter per frame, coefficients follow the curve
#   wet (with op=)              ONE full-strength render of `op`, crossfaded dry/wet
#   pitch_st, rate              a WSOLA/read-out head whose stride follows the curve
#
# A lever that needs a NEW RENDER per value (distortion drive, reverb size, bit
# depth, a room name) cannot be interpolated - that is not a limitation of the
# code, it is what "render at 100% strength and ride the send" means. Drive
# those with param="wet" + op=; the curve then automates the SEND.
#
# Percent law (the door's idiom): values are 0..100 by default, 100 = the top of
# the lever's range, 0 = its floor. The floor is each lever's own off value:
# gain 0, gain_db -60, fc 60 Hz, wet 0, pan centre, tilt -24 dB.

AUTOMAP = {
    # lever -> (floor, top, log-scale). Log for anything heard logarithmically
    # (frequency): a linear cutoff sweep spends the whole curve in the top
    # octaves and does nothing audible for the first half.
    "gain": (0.0, 1.0, False),
    "gain_db": (-60.0, 12.0, False),
    "pan": (-1.0, 1.0, False),
    "width": (0.0, 2.0, False),
    "fc": (60.0, 16000.0, True),
    "hpf": (60.0, 16000.0, True),
    "tilt_db": (-24.0, 12.0, False),
    "wet": (0.0, 1.0, False),
    "pitch_st": (-12.0, 12.0, False),
    "rate": (0.5, 2.0, False),
}

CURVE_SHAPES = ("linear", "equal_power", "smooth", "ease_in", "ease_out")

# Levers that carry a level, so a fade on them means what a designer expects.
FADE_PARAMS = ("gain", "gain_db", "pan", "width", "fc", "hpf", "tilt_db", "wet")

# The do-nothing value of each lever. With no series at all (`fade_in_s` only)
# the lane sits HERE and the fades ride it from the lever's floor: a plain fade
# in on gain is 0 -> 1.0, on gain_db 0 -> 0 dB (not to the top of the range,
# which for a dB lever would be +12 dB), on fc 60 Hz -> open.
AUTO_NEUTRAL = {"gain": 1.0, "gain_db": 0.0, "pan": 0.0, "width": 1.0,
                "fc": 16000.0, "hpf": 60.0, "tilt_db": 0.0, "wet": 1.0,
                "pitch_st": 0.0, "rate": 1.0}


def _numlist(v):
    """The door sends a JSON list, the CLI sends "a,b,c" (JSON also works). A
    keyframe list may arrive flat: "t0,v0,t1,v1"."""
    if v is None:
        return None
    if isinstance(v, str):
        s = v.strip()
        if s.startswith("["):
            return json.loads(s)
        return [_num(p) for p in s.split(",") if p.strip() != ""]
    return list(v)


def _curve_shape(t, shape):
    """Shape of the transition between two keyframes, t in 0..1."""
    t = np.asarray(t, "float64")
    if shape == "linear":
        return t
    if shape == "equal_power":
        return np.sin(0.5 * math.pi * t)
    if shape == "smooth":
        return t * t * (3.0 - 2.0 * t)
    if shape == "ease_in":
        return t * t
    if shape == "ease_out":
        return 1.0 - (1.0 - t) ** 2
    raise ValueError("unknown curve %r (curve: %s)" % (shape, ", ".join(CURVE_SHAPES)))


def _auto_map(param, lo=None, hi=None, log=None, param_map=None):
    """(floor, top, log) for a lever: the registry default, then param_map,
    then a bare lo/hi/log (the CLI cannot send a dict easily)."""
    if param not in AUTOMAP:
        raise ValueError("unknown automation param %r (param: %s)"
                         % (param, ", ".join(sorted(AUTOMAP))))
    p_lo, p_hi, p_log = AUTOMAP[param]
    m = param_map if isinstance(param_map, dict) else {}
    p_lo = float(m.get("lo", p_lo))
    p_hi = float(m.get("hi", p_hi))
    p_log = bool(m.get("log", p_log))
    if lo is not None:
        p_lo = float(lo)
    if hi is not None:
        p_hi = float(hi)
    if log is not None:
        p_log = bool(log)
    if not (p_hi > p_lo):
        raise ValueError("automation %s: hi (%s) must be above lo (%s)" % (param, p_hi, p_lo))
    if p_log and p_lo <= 0.0:
        raise ValueError("automation %s: a log range needs lo > 0, got %s" % (param, p_lo))
    return p_lo, p_hi, p_log


def _auto_keyframes(values, times, keyframes, time_unit, dur_s, neutral=None):
    """[(time_s, raw value)] sorted, with the endpoints held. Three input forms:
    keyframes=[t,v,...] (the canonical form), values+times, or values alone
    (evenly spaced: first value at t=0, last at the end - so values=0,100,100,0
    is a fade in, a hold, a fade out). Times are a fraction of the file by
    default, because the ask is a PERCENTAGE series; a series whose times run
    past 1.5 is read as percent (times=0,50,100 = the first half).

    The evenly-spaced grid is written in FRACTIONS of the file (0..1), never in
    seconds: the grid's own max is 1.0, so the percent sniff below cannot
    misread a 2 s clip's end keyframe as "200 %". (Measured bug: on a 2 s clip
    the sniff divided the whole grid by 100, so a 4-keyframe fade completed in
    20 ms and the asset ended in silence.)"""
    kf = []
    if keyframes is not None:
        rows = _numlist(keyframes)
        if not rows:
            raise ValueError("automation: keyframes is empty")
        if isinstance(rows[0], (list, tuple)):
            kf = [(float(r[0]), float(r[1])) for r in rows]
        elif len(rows) % 2:
            raise ValueError("automation: keyframes needs pairs t,v")
        else:
            kf = [(float(rows[i]), float(rows[i + 1])) for i in range(0, len(rows), 2)]
    elif values is not None:
        vals = [float(v) for v in _numlist(values)]
        if not vals:
            raise ValueError("automation: values is empty")
        if times is None:
            if len(vals) == 1:
                kf = [(0.0, vals[0]), (1.0, vals[0])]
            else:
                kf = [(i / (len(vals) - 1), v) for i, v in enumerate(vals)]
        else:
            ts = [float(t) for t in _numlist(times)]
            if len(ts) != len(vals):
                raise ValueError("automation: %d times for %d values" % (len(ts), len(vals)))
            kf = list(zip(ts, vals))
    elif neutral is not None:
        # no series at all: the lane sits at the lever's neutral value
        kf = [(0.0, float(neutral)), (1.0, float(neutral))]
    if not kf:
        raise ValueError("automation needs values= (or keyframes=)")
    tu = str(time_unit).strip().lower()
    if tu in ("frac", "fraction", "percent", "pct", "%"):
        k = 100.0 if max(t for t, _ in kf) > 1.5 else 1.0
        kf = [(t / k * dur_s, v) for t, v in kf]
    elif tu in ("s", "sec", "second", "seconds"):
        kf = [(t, v) for t, v in kf]
    elif tu in ("ms", "msec"):
        kf = [(t * 0.001, v) for t, v in kf]
    else:
        raise ValueError("unknown time_unit %r (frac, s, ms)" % (time_unit,))
    kf.sort(key=lambda kv: kv[0])
    out = [kf[0]]
    for t, v in kf[1:]:
        if t - out[-1][0] > 1e-9:
            out.append((t, v))
        else:
            out[-1] = (t, v)            # same instant: the later keyframe wins
    return out


def _auto_fade_env(n, sr, in_s, out_s, shape):
    """Unity in the middle, to the floor at both ends (shape = the same curve
    names the keyframes use, so a fade here and kit.fade(shape=) agree)."""
    env = np.ones(n, "float64")
    if in_s and in_s > 0.0:
        k = min(int(float(in_s) * sr), n)
        env[:k] = _curve_shape(np.linspace(0.0, 1.0, k), shape)
    if out_s and out_s > 0.0:
        k = min(int(float(out_s) * sr), n)
        env[n - k:] = _curve_shape(np.linspace(1.0, 0.0, k), shape)
    return env


def automation_curve(values=None, times=None, keyframes=None, n=1, sr=SR_CONTRACT,
                     param="gain", unit="percent", time_unit="frac", curve="linear",
                     lo=None, hi=None, log=None, param_map=None, clamp=None,
                     fade_in_s=0.0, fade_out_s=0.0):
    """The lane as numbers: (value per sample, normalised 0..1 curve, info).
    automation() renders from this; the door previews it with the
    `automation_curve` query, which is the same call.

    values are percentages (0..100) by default: 100 = the top of the lever's
    range, 0 = its floor (see AUTOMAP). unit="fraction" takes 0..1, unit="value"
    takes the lever's own units (a fc sweep as 200,4000 Hz, a gain in dB), and
    lo/hi/param_map redefine the range for the percent case.
    fade_in_s / fade_out_s ride an extra envelope on top of the curve: the lever
    comes up from its floor over fade_in_s and goes back down over fade_out_s."""
    n = int(max(1, n))
    sr = float(sr)
    dur_s = n / sr
    p_lo, p_hi, p_log = _auto_map(param, lo, hi, log, param_map)
    unit = str(unit).strip().lower()
    if unit not in ("percent", "pct", "%", "fraction", "frac", "value"):
        raise ValueError("unknown unit %r (percent, fraction, value)" % (unit,))
    shape = str(curve).strip().lower()
    if values is None and keyframes is None:
        # fades only: the neutral value is in the lever's own units, so the lane
        # rides from the floor to DOING NOTHING (see AUTO_NEUTRAL)
        unit, times = "value", None
    kf = _auto_keyframes(values, times, keyframes, time_unit, dur_s,
                         neutral=AUTO_NEUTRAL.get(param))
    t = np.arange(n) / sr
    u = np.full(n, kf[0][1], "float64")
    if len(kf) > 1:
        tk = np.array([k[0] for k in kf])
        vk = np.array([k[1] for k in kf])
        j = np.clip(np.searchsorted(tk, t, "right") - 1, 0, len(kf) - 2)
        t0, t1 = tk[j], tk[j + 1]
        p = np.clip((t - t0) / np.maximum(t1 - t0, 1e-12), 0.0, 1.0)
        u = vk[j] + (vk[j + 1] - vk[j]) * _curve_shape(p, shape)
        u[t >= tk[-1]] = vk[-1]
    if unit in ("percent", "pct", "%"):
        u = u / 100.0
    elif unit == "fraction":
        pass
    if clamp is not None:
        c = [float(v) for v in _numlist(clamp)]
        if len(c) != 2 or c[1] <= c[0]:
            raise ValueError("automation clamp needs lo,hi with hi > lo")
        u = np.clip(u, c[0], c[1])
    v = u
    if unit != "value":
        v = (p_lo * (p_hi / p_lo) ** u) if p_log else (p_lo + (p_hi - p_lo) * u)
    # the door sends JSON, so a fade length can arrive as the string "0.05"
    in_s = float(_num(fade_in_s) or 0.0)
    out_s = float(_num(fade_out_s) or 0.0)
    if in_s > 0.0 or out_s > 0.0:
        # checked before the envelope is built: a pitch lever has no level to fade,
        # and the designer needs to be told that, not shown a str/float comparison
        if param not in FADE_PARAMS:
            raise ValueError("automation: fade_in_s/fade_out_s need a level-carrying "
                             "param (%s), got %r" % (", ".join(FADE_PARAMS), param))
        env = _auto_fade_env(n, sr, in_s, out_s, shape)
        if param in ("gain_db", "tilt_db"):
            v = v + 20.0 * np.log10(np.maximum(env, 1e-6))
        elif p_log:
            v = p_lo * (v / p_lo) ** env
        else:
            v = v * env
    info = {"param": param, "unit": unit, "time_unit": str(time_unit), "curve": shape,
            "sr": int(sr), "n": n, "dur_s": round(dur_s, 6),
            "map": {"lo": p_lo, "hi": p_hi, "log": p_log},
            "keyframes": [[round(k[0], 6), k[1]] for k in kf],
            "clamp": [float(c[0]), float(c[1])] if clamp is not None else None,
            "fade_in_s": in_s, "fade_out_s": out_s}
    return v, u, info


def automation_report(**kw):
    """The lane as JSON for the door/CLI: the keyframes, the range, and the
    curve's own min/max - preview a fade before spending a render on it."""
    n = int(kw.pop("n", 1))
    sr = kw.pop("sr", SR_CONTRACT)
    v, u, info = automation_curve(values=kw.pop("values", None), times=kw.pop("times", None),
                                  keyframes=kw.pop("keyframes", None), n=n, sr=sr, **kw)
    info.update({"value_min": round(float(v.min()), 6), "value_max": round(float(v.max()), 6),
                 "value_mean": round(float(v.mean()), 6),
                 "value_first": round(float(v[0]), 6), "value_last": round(float(v[-1]), 6),
                 "gain_db_at_mid": round(20.0 * math.log10(max(float(v[n // 2]), 1e-12)), 3)
                 if info["param"] == "gain" else None})
    return info


def _varying_pan(x, v):
    """Constant-power pan law, per sample. Mono in -> stereo out (the kit.pan
    law with a moving knob); stereo in pans the image with a mid/side law, so a
    stereo ambience keeps its width as it walks across the field."""
    mono = np.ndim(x) == 1
    row = np.atleast_2d(np.asarray(x, "float64"))
    ang = (np.clip(np.asarray(v, "float64"), -1.0, 1.0) + 1.0) * math.pi / 4.0
    gl, gr = np.cos(ang), np.sin(ang)
    if row.shape[0] == 1:
        y = np.stack([row[0] * gl, row[0] * gr])
    else:
        gm = 0.5 * (gl + gr)
        mid, side = (row[0] + row[1]) * 0.5, (row[0] - row[1]) * 0.5
        y = np.stack([mid * gl + side * gm, mid * gr - side * gm])
    return y.astype("float32")


def _varying_width(x, v):
    row = np.atleast_2d(np.asarray(x, "float64"))
    if row.shape[0] < 2:
        raise ValueError("automation param width needs a stereo signal (got %d channel)"
                         % row.shape[0])
    mid, side = (row[0] + row[1]) * 0.5, (row[0] - row[1]) * 0.5
    return np.stack([mid + side * v, mid - side * v]).astype("float32")


def _varying_filter(x, sr, v, kind="lowpass", order=4, win=1024, hop=256, shelf_fc=4500.0):
    """A filter whose coefficients follow the curve: one frame at a time, each
    with a `3*hop` warmup so a step in the coefficients decays before the frame
    is used, Hann-windowed and weighted-averaged over the overlap (sum(w) = 2 at
    75 % overlap, so dividing by the accumulated window is exact for a constant
    curve). kind: lowpass | highpass | shelf (v = the shelf's dB)."""
    mono = np.ndim(x) == 1
    ch = np.atleast_2d(np.asarray(x, "float64"))
    sr = float(sr)
    win = int(max(16, win))
    hop = int(max(1, min(hop, win // 4)))
    warm = 3 * hop
    w = np.hanning(win)
    nyq = 0.5 * sr
    vv = np.asarray(v, "float64")
    out = []
    for row in ch:
        n = len(row)
        acc = np.zeros(n, "float64")
        accw = np.zeros(n, "float64")
        for i in range(0, n, hop):
            k = min(win, n - i)
            lo = max(0, i - warm)
            seg = row[lo:i + k]
            if kind == "shelf":
                b, a = _rbj_shelf(sr, shelf_fc, float(vv[i:i + k].mean()))
                y = signal.lfilter(b, a, seg)
            elif kind in ("lowpass", "highpass"):
                fc = math.exp(float(np.log(np.clip(vv[lo:i + k], 20.0, nyq * 0.98)).mean()))
                sos = signal.butter(int(order), min(fc, nyq - 1.0) / nyq,
                                    "lowpass" if kind == "lowpass" else "highpass",
                                    output="sos")
                y = signal.sosfilt(sos, seg)
            else:
                raise ValueError("unknown filter kind %r (lowpass, highpass, shelf)" % (kind,))
            off = i - lo
            y = y[off:off + k]
            acc[i:i + k] += y * w[:k]
            accw[i:i + k] += w[:k]
        out.append(np.divide(acc, accw, out=np.zeros(n, "float64"), where=accw > 1e-9))
    y = np.stack(out)
    return (y[0] if mono else y).astype("float32")


def _curve_at(v, m):
    """A curve evaluated at output indices 0..m-1: a curve describes the INPUT's
    timeline, so past its end it holds its last value (a fade-out that ends at
    the end of the file keeps fading at the same slope, it does not restart)."""
    v = np.asarray(v, "float64")
    if m <= len(v):
        return v[:m]
    return np.concatenate([v, np.full(m - len(v), v[-1], "float64")])


def _stride_readout(row, stride):
    """Variable-speed read-out (a turntable): `stride[j]` = source samples
    consumed to make output sample j, so the curve is indexed by OUTPUT time -
    what you hear at t. Length ~ n/mean(stride), pitch x stride (the
    rate_change law, per sample). Linear interpolation: pitch-down is a mild
    interpolation lowpass, pitch-up needs a pre-lowpass (the caller's job).

    The two laws a probe proved (2026-12-03, gates in audio/verify_dsp.py):
      * pitch at output sample j is stride[j] EXACTLY, because pos = cumsum(stride)
        and d(pos)/dj = stride[j]. Measured on a stride ramp 1 -> 2 over a 110 Hz
        stack: 0.07 st from the output-index law, 2.26 st from the source-index
        law (the tempting reading, and wrong).
      * the LENGTH is where the cumulative stride runs out of source, not
        n / mean(stride): a linear 2.0 -> 0.5 ramp reads 0.667 n (the x with
        2x - 0.75x^2 = 1), not 0.800 n."""
    row = np.asarray(row, "float64")
    s = np.clip(np.asarray(stride, "float64"), 1e-3, 1e3)
    need = int(len(row) / max(float(s.min()), 1e-3)) + 2
    pos = np.cumsum(_curve_at(s, min(need, 4 * len(row) + 4)))
    pos = pos[pos < len(row) - 1.0]
    if pos.size < 2:
        return row[:0]
    return np.interp(pos, np.arange(len(row)), row)


def _wsola_stride(row, stride, win=1024, hop=256, search=None):
    """WSOLA with a stride that follows the curve. `stride[j]` is per SAMPLE, so
    the analysis head advances `hop * stride` per frame (the fixed-synthesis-hop
    law of time_stretch, where the analysis hop is hop/factor): the frame count
    and the output length then follow the curve.

    The alignment law, measured the hard way: the score compares the tail ALREADY
    SYNTHESIZED (output positions [o-win, o)) with the source segment that sits
    UNDER those positions for a candidate analysis start d, which is
    `row[d-win:d]` - the frame placed at o starts at source d, so the source
    under the tail ends at d. Comparing the tail with `row[d:d+win]` (the
    candidate frame itself) scores a position `win` away from the truth: the true
    peak lands outside the search window, the score goes flat, and the pick
    jitters over the whole +/- search range - measured: 180 of 184 frames moved,
    a 110 Hz stack came out at cpp 12.4 (from 4.6) with no pitch at all.
    Bounded up front (the kit's no-infinite-loop law).

    The pitch law, measured on a 110 Hz stack through a -5..+5 st stride sweep:
    the NOTE is preserved in every window to within 0.15 st of pitch, judged
    mod 12 st (a frame the autocorrelation cannot resolve reads an octave off,
    and the FIRST frames are unresolvable by construction: the head runs open
    loop until it has a synthesized tail to align against, so the first ~win
    samples are a startup region). A change that moves the note trips that gate."""
    n = len(row)
    win = int(max(16, min(win, n)))
    hop = int(max(1, min(hop, win // 2)))
    search = int(search if search else win // 4)
    stride = np.clip(np.asarray(stride, "float64"), 1e-3, 1e3)
    mean_s = max(float(stride.mean()), 1e-6)
    acc = np.zeros(int(min(n / mean_s, 8.0 * n)) + 2 * win + 4, "float64")
    accw = np.zeros_like(acc)
    w = np.hanning(win)
    pos, o, placed = 0.0, 0, 0
    frames = int(len(acc) // hop) + 2
    for _ in range(frames):
        if o + win > len(acc) or pos + win > n:
            break
        p = int(round(pos))
        best = min(p, n - win)
        if o >= win and p >= win:
            prev = acc[o - win:o]
            if float(np.abs(prev).max()) > 1e-9:
                bs, best = -1e30, min(p, n - win)
                for d in range(max(win, p - search), min(n, p + search) + 1, 8):
                    s = float(np.dot(prev * w, row[d - win:d] * w))
                    if s > bs:
                        bs, best = s, d
        best = min(max(best, 0), n - win)          # the frame must fit in the source
        acc[o:o + win] += row[best:best + win] * w
        accw[o:o + win] += w
        placed = o + win
        pos += hop * float(stride[min(p, n - 1)])
        o += hop
    y = np.divide(acc, accw, out=np.zeros_like(acc), where=accw > 1e-6)
    return y[:placed]


def _varying_pitch(x, sr, st_curve, win=1024, hop=256):
    """Pitch that moves, length preserved - the two-pass decoupling of
    pitch_shift (WSOLA-stretch by P, then read out at P) with P following the
    curve frame by frame: pass 1 advances the analysis head by 1/P (pitch
    untouched, length x P), pass 2 reads out at P (pitch x P, length back).
    A pre-lowpass at the fastest point of the curve keeps the pitch-up half of a
    sweep from aliasing (the measured law: a linear read-out above Nyquist/2).

    The lane's law, measured (gates: audio/verify_dsp.py, "pitch lever" /
    "pitch sweep" / "read-out law"):
      * pitch at final output sample j is 2^(st_curve[j] / 12) - the curve is
        indexed by the FINAL timeline, residual <= 0.12 st on a -5..+5 st sweep;
      * length lands within 0.8 % of the input (0.9935 .. 1.0080 measured), so
        this is a length-preserving lever in practice, not to the sample;
      * the default search (win // 4 = 256 at win 1024) is not arbitrary: measured
        against 16/32/64/128/256/512/1024, any search under ONE PERIOD of the
        source (436 samples for 110 Hz) cannot reach the phase peak, and the
        output loses its pitch (f0 reads the probe's 1200 Hz ceiling). Keep the
        default at least a period for the material you are pitching: low monster
        voices (60-90 Hz) want a bigger win."""
    mono = np.ndim(x) == 1
    ch = np.atleast_2d(np.asarray(x, "float64"))
    P = 2.0 ** (np.clip(np.asarray(st_curve, "float64"), -48.0, 48.0) / 12.0)
    pm = float(P.max())
    nyq = 0.5 * float(sr)
    out = []
    for row in ch:
        y = _wsola_stride(row, 1.0 / P, win=win, hop=hop)
        if pm > 1.05:
            y = lowpass(y, sr, min(nyq * 0.92, nyq / pm * 0.95), order=4)
        # pass 2 is indexed by the FINAL timeline, which is n samples long, so
        # the curve goes in as it stands (no resampling of the curve)
        out.append(_stride_readout(y, _curve_at(P, len(y))))
    y = np.stack(out)
    return (y[0] if mono else y).astype("float32")


def automation(x, sr, values=None, times=None, keyframes=None, param="gain",
               unit="percent", time_unit="frac", curve="linear", lo=None, hi=None,
               log=None, param_map=None, clamp=None, op="", op_params=None,
               fade_in_s=0.0, fade_out_s=0.0, win=1024, hop=256):
    """ONE lever, ridden by a time series. See the modulation section for the
    law (levers, engines, the percent/100 = top convention).

        automation(x, sr, values="0,100,100,0")                  # fade in, hold, fade out
        automation(x, sr, keyframes="0,0,0.25,100,1,0")          # explicit times
        automation(x, sr, values="100,0", param="fc")            # a lowpass sweep to 60 Hz
        automation(x, sr, values="0,100", param="wet", op="distort")   # ride a distortion send
        automation(x, sr, fade_in_s=0.05, fade_out_s=0.25)       # the plain fades, no series
        automation(x, sr, values="20,80,20", param="pan", time_unit="s", times="0,3,6")

    Length: preserved for gain/gain_db/fc/hpf/tilt_db/pan/width/wet/pitch_st;
    ~1/mean(v) for rate (that is what a rate lever IS - the rate_change law).
    Deterministic: a fixed frame grid, fixed search step, no randomness."""
    mono = np.ndim(x) == 1
    n = np.atleast_2d(np.asarray(x)).shape[-1]
    v, u, info = automation_curve(values=values, times=times, keyframes=keyframes,
                                  n=n, sr=sr, param=param, unit=unit,
                                  time_unit=time_unit, curve=curve, lo=lo, hi=hi,
                                  log=log, param_map=param_map, clamp=clamp,
                                  fade_in_s=fade_in_s, fade_out_s=fade_out_s)
    if param == "gain":
        y = np.atleast_2d(np.asarray(x, "float64")) * v
    elif param == "gain_db":
        y = np.atleast_2d(np.asarray(x, "float64")) * (10.0 ** (v / 20.0))
    elif param == "pan":
        return _varying_pan(x, v)
    elif param == "width":
        return _varying_width(x, v)
    elif param in ("fc", "hpf"):
        # the lever name is not the filter name: "fc" is a LOWpass cutoff. (The
        # first version passed the lever name through as `kind`, and scipy's
        # btype fallback made the cutoff a HIGHPASS: fc at 100 % read as
        # "16 kHz highpass", 4-10 kHz at -103 dB with a centroid of 19.8 kHz.)
        y = _varying_filter(x, sr, v, kind="lowpass" if param == "fc" else "highpass",
                            win=win, hop=hop)
    elif param == "tilt_db":
        y = _varying_filter(x, sr, v, kind="shelf", win=win, hop=hop)
    elif param == "wet":
        if not op:
            raise ValueError('automation param "wet" needs op=<registered op> '
                             "(the curve rides the send of one render)")
        if op not in OPS:
            raise ValueError("unknown op %r for automation op=" % (op,))
        dry = np.atleast_2d(np.asarray(x, "float64"))
        wet = np.atleast_2d(apply_op(op, x, sr, op_params or {}))
        if wet.shape[-1] != n:
            # a shape-changing op (stretch, trim) gets read back onto the input's
            # timeline, so the crossfade has one timeline to work on; the read-out
            # is a sample short, so it is trimmed/padded to n exactly
            wet = _fit_len(np.stack([_stride_readout(ch, np.full(len(ch), len(ch) / float(n)))
                                     for ch in wet]), n)
        if wet.shape[0] == 1 and dry.shape[0] > 1:
            wet = np.repeat(wet, dry.shape[0], axis=0)
        if dry.shape[0] == 1 and wet.shape[0] > 1:
            dry = np.repeat(dry, wet.shape[0], axis=0)
        y = dry * (1.0 - v) + wet * v
    elif param == "pitch_st":
        y = _varying_pitch(x, sr, v, win=win, hop=hop)
    elif param == "rate":
        row = np.atleast_2d(np.asarray(x, "float64"))
        pm = float(v.max())
        nyq = 0.5 * float(sr)
        out = []
        for ch in row:
            c = lowpass(ch, sr, min(nyq * 0.92, nyq / pm * 0.95), order=4) if pm > 1.05 else ch
            out.append(_stride_readout(c, _curve_at(v, len(c))))
        y = np.stack(out)
    else:
        raise ValueError("unknown automation param %r (param: %s)"
                         % (param, ", ".join(sorted(AUTOMAP))))
    y = np.asarray(y, "float32")
    if mono and np.ndim(y) == 2:
        y = y[0]
    return y


# ------------------------------------------------------ procedural foley (free lane)
def synth_noise_sweep(sr, seconds=0.4, f0=200.0, f1=4000.0, q=1.2, seed=7,
                      shape="up", level=0.5):
    """Whoosh / riser / fall: bandpassed noise swept in frequency with an
    envelope. Deterministic, zero model - the free layer for a generated SFX."""
    n = int(seconds * sr)
    rng = np.random.default_rng(int(seed))
    x = rng.standard_normal(n)
    t = np.linspace(0.0, 1.0, n)
    fr = f0 + (f1 - f0) * (t if shape == "up" else 1.0 - t)
    fr = np.clip(fr, 40.0, sr / 2 - 100)
    y = np.zeros(n)
    for i in range(1, n):                                     # per-sample resonator
        w = 2 * math.pi * fr[i] / sr
        a = 2.0 * math.cos(w) * (1.0 - 0.5 / max(q, 0.3))
        b = -(1.0 - 0.5 / max(q, 0.3)) ** 2
        y[i] = x[i] * (1.0 - a - b) + a * y[i - 1] + b * (y[i - 2] if i > 1 else 0.0)
    env = np.sin(np.pi * t) ** 2
    return normalize_peak((y * env * level).astype("float32"), -3.0)


def synth_thump(sr, seconds=0.35, f0=90.0, f1=38.0, decay=9.0, seed=11, level=0.8):
    """Body impact: pitch-dropping sine with exponential decay + a click
    transient. The 'stone on stone' base layer."""
    n = int(seconds * sr)
    t = np.arange(n) / sr
    fr = f1 + (f0 - f1) * np.exp(-t * 18.0)
    ph = 2 * np.pi * np.cumsum(fr) / sr
    y = np.sin(ph) * np.exp(-t * decay)
    y[:min(48, n)] += 0.6 * np.linspace(1, 0, min(48, n))
    rng = np.random.default_rng(int(seed))
    y += rng.standard_normal(n) * np.exp(-t * 90.0) * 0.25
    return normalize_peak((y * level).astype("float32"), -3.0)


def synth_sparkle(sr, seconds=0.6, grains=14, f_lo=1200.0, f_hi=5200.0, seed=3):
    """Magic sparks: short FM sine grains at random times/freqs (seeded)."""
    n = int(seconds * sr)
    y = np.zeros(n)
    rng = np.random.default_rng(int(seed))     # ints only: a JSON param arrives as 3.0
    for _ in range(grains):
        f = float(rng.uniform(f_lo, f_hi))
        i = int(rng.uniform(0, max(1, n - int(0.05 * sr))))
        g = int(0.03 * sr + rng.uniform(0, 0.05 * sr))
        tt = np.arange(g) / sr
        grain = np.sin(2 * np.pi * f * tt) * np.exp(-tt * 90.0)
        y[i:i + g] += grain * 0.35
    return normalize_peak(y.astype("float32"), -6.0)


def synth_click(sr, seconds=0.03, f=2200.0, level=0.4):
    n = int(seconds * sr)
    t = np.arange(n) / sr
    y = np.sin(2 * np.pi * f * t) * np.exp(-t * 900.0)
    return normalize_peak((y * level).astype("float32"), -6.0)


def silence(sr, seconds):
    return np.zeros(int(seconds * sr), "float32")


# ------------------------------------------------------- style spine (cohesion)
# The game's spine (guild-master/docs/SFX_FORGE.md): stone dungeon, torchlit,
# close, dry reverb, cozy low-fi, no music, no UI beeps.
#
# A STYLE chain is what makes a Stable Audio take, a procedural whoosh, and a
# generated monster voice sound like they came from the same place: one air law,
# one room, one loudness target, one HF ceiling. "Feels like they belong" is a
# measurable thing - shared RT60, shared LUFS, shared spectral ceiling - so it
# is done as a chain every asset passes through, not as a prompt adjective.
STYLES = {
    "raw": [],
    "dungeon_close": [
        {"op": "highpass", "params": {"fc": 55}},
        {"op": "lowpass", "params": {"fc": 13500}},
        {"op": "eq3", "params": {"low_db": -1.0, "high_db": 1.0}},
        {"op": "reverb_schroeder", "params": {"seconds": 0.28, "wet": 0.08}},
        {"op": "distort", "params": {"drive": 1.6, "mix": 0.25, "mode": "tanh"}},
        {"op": "normalize_lufs", "params": {"target": -14.0}},
    ],
    "dungeon_mid": [
        {"op": "muffle", "params": {"distance_m": 3.0, "room": 0.16}},
        {"op": "distort", "params": {"drive": 1.4, "mix": 0.20, "mode": "tanh"}},
        {"op": "normalize_lufs", "params": {"target": -16.0}},
    ],
    "dungeon_far": [
        {"op": "muffle", "params": {"distance_m": 9.0, "room": 0.30, "pre_delay_ms": 18.0}},
        {"op": "normalize_lufs", "params": {"target": -18.0}},
    ],
    "behind_wall": [
        {"op": "lowpass", "params": {"fc": 1400}},
        {"op": "reverb_schroeder", "params": {"seconds": 0.70, "wet": 0.30}},
        {"op": "delay", "params": {"time_s": 0.04, "feedback": 0.20, "mix": 0.20, "taps": 2}},
        {"op": "normalize_lufs", "params": {"target": -20.0}},
    ],
    "stone_dry": [
        {"op": "highpass", "params": {"fc": 70}},
        {"op": "lowpass", "params": {"fc": 9000}},
        {"op": "eq3", "params": {"low_db": 2.0, "high_db": -2.0}},
        {"op": "dynamics", "params": {"gate_db": -46.0, "thresh_db": -20.0, "ratio": 3.0}},
        {"op": "normalize_lufs", "params": {"target": -14.0}},
    ],
    "underwater": [
        {"op": "lowpass", "params": {"fc": 620}},
        {"op": "chorus", "params": {"rate_hz": 0.4, "depth_ms": 5.0, "mix": 0.25}},
        {"op": "reverb_schroeder", "params": {"seconds": 0.9, "wet": 0.30}},
        {"op": "normalize_lufs", "params": {"target": -18.0}},
    ],
    "monster_large": [
        {"op": "pitch_shift", "params": {"st": -5.0}},
        {"op": "chorus", "params": {"rate_hz": 0.35, "depth_ms": 6.0, "mix": 0.20}},
        {"op": "reverb_schroeder", "params": {"seconds": 0.6, "wet": 0.20}},
        {"op": "distort", "params": {"drive": 2.2, "mix": 0.30, "mode": "tanh"}},
        {"op": "normalize_lufs", "params": {"target": -12.0}},
    ],
    "monster_small": [
        {"op": "pitch_shift", "params": {"st": 4.0}},
        {"op": "bitcrush", "params": {"bits": 12}},
        {"op": "normalize_lufs", "params": {"target": -14.0}},
    ],
    "voice_dungeon": [
        {"op": "highpass", "params": {"fc": 80}},
        {"op": "dynamics", "params": {"gate_db": -45.0, "thresh_db": -20.0, "ratio": 2.5}},
        {"op": "muffle", "params": {"distance_m": 2.0, "room": 0.12}},
        {"op": "normalize_lufs", "params": {"target": -16.0}},
    ],
    "lofi_ui": [
        {"op": "eq3", "params": {"low_db": -2.0, "high_db": 1.0}},
        {"op": "bitcrush", "params": {"bits": 10}},
        {"op": "decimate", "params": {"factor": 2}},
        {"op": "lowpass", "params": {"fc": 11000}},
        {"op": "normalize_lufs", "params": {"target": -16.0}},
    ],
    # ---------------------------------------------------------------- room presets
    # One ROOMS row each (see the room section): the room is the same for every
    # asset in a scene, which is what makes a footsteps take, a sword hit and a
    # goblin shriek belong to one place. The chain is room -> the room's declared
    # colour -> the room's loudness target. Distance is a param, not a style:
    # apply_room(name=..., distance_m=8.0) puts the same asset down the corridor.
    "hallway": [
        {"op": "apply_room", "params": {"name": "hallway"}},
        {"op": "highpass", "params": {"fc": 55}},
        {"op": "eq3", "params": {"low_db": 0.0, "mid_db": 0.0, "high_db": -1.0}},
        {"op": "normalize_lufs", "params": {"target": -16.0}},
    ],
    "room_small": [
        {"op": "apply_room", "params": {"name": "room_small"}},
        {"op": "highpass", "params": {"fc": 60}},
        {"op": "normalize_lufs", "params": {"target": -16.0}},
    ],
    "room_large": [
        {"op": "apply_room", "params": {"name": "room_large"}},
        {"op": "highpass", "params": {"fc": 45}},
        {"op": "eq3", "params": {"low_db": -1.0, "mid_db": 0.0, "high_db": -1.5}},
        {"op": "normalize_lufs", "params": {"target": -17.0}},
    ],
    "tavern": [
        {"op": "apply_room", "params": {"name": "tavern"}},
        {"op": "highpass", "params": {"fc": 60}},
        {"op": "eq3", "params": {"low_db": 1.5, "mid_db": 0.0, "high_db": -2.5}},
        {"op": "normalize_lufs", "params": {"target": -16.0}},
    ],
    "cave": [
        {"op": "apply_room", "params": {"name": "cave"}},
        {"op": "highpass", "params": {"fc": 40}},
        {"op": "eq3", "params": {"low_db": -2.0, "mid_db": 0.0, "high_db": -4.0}},
        {"op": "normalize_lufs", "params": {"target": -18.0}},
    ],
    "forest": [
        {"op": "apply_room", "params": {"name": "forest"}},
        {"op": "highpass", "params": {"fc": 55}},
        {"op": "eq3", "params": {"low_db": -1.0, "mid_db": 0.0, "high_db": -3.0}},
        {"op": "normalize_lufs", "params": {"target": -19.0}},
    ],
    "lab": [
        {"op": "apply_room", "params": {"name": "lab"}},
        {"op": "highpass", "params": {"fc": 40}},
        {"op": "eq3", "params": {"low_db": 2.5, "mid_db": 0.0, "high_db": -2.0}},
        {"op": "normalize_lufs", "params": {"target": -17.0}},
    ],
}


def apply_style(name, x, sr):
    if name not in STYLES:
        raise ValueError("unknown style %r (styles: %s)" % (name, ", ".join(sorted(STYLES))))
    return chain(STYLES[name], x, sr)


def _style_op(x, sr, name=""):
    """Registry entry for a named style chain (see STYLES); apply_op intercepts
    it, this body is the Python-direct path."""
    return apply_style(name, x, sr)


# ------------------------------------------------------------------ streaming (P1)
def _pvoc_stretch(x, factor, win=1024, hop=256):
    """Batch wrapper over the ported streaming phase-vocoder math (app/slots/
    dsp.py). Kept for A/B against WSOLA: the verifier prints cpp for both, so
    the metallic ceiling is measured on THIS box, not inherited."""
    n = len(x)
    frames = []
    w = np.hanning(win) ** 2.0
    omega = 2 * np.pi * np.arange(win // 2 + 1) * hop / win
    prev, syn = None, np.zeros(win // 2 + 1)
    hs = max(1, round(hop * factor))
    out = np.zeros(int(n * factor) + win)
    pos = 0
    for i in range(0, n - win, hop):
        fr = x[i:i + win] * w
        spec = np.fft.rfft(fr)
        mag, ph = np.abs(spec), np.angle(spec)
        if prev is not None:
            adv = omega + ((ph - prev - omega + np.pi) % (2 * np.pi) - np.pi)
            syn = syn + adv * (hs / hop)
        else:
            syn = ph.copy()
        prev = ph
        y = np.fft.irfft(mag * np.exp(1j * syn), n=win) * w
        out[pos:pos + win] += y
        pos += hs
    return out[:max(1, int(n * factor))].astype("float32")


class VoiceFX:
    """Streaming rate/pitch/tilt/chest chain, ported from app/slots/dsp.py with
    its measured ceilings (pitch +/-3 st, rate 0.8-1.25, tilt -12..+6, chest
    -9..0). P1 uses it inside voice engines; P0 uses the batch wrappers."""

    def __init__(self, sr, rate=1.0, pitch_st=0.0, tilt_db=0.0, chest_db=0.0,
                 win=1024, hop=256):
        self.sr = sr
        self.rate = max(0.8, min(1.25, rate))
        self.pitch_st = max(-3.0, min(3.0, pitch_st))
        self.tilt_db = max(-12.0, min(6.0, tilt_db))
        self.chest_db = max(-9.0, min(0.0, chest_db))
        self.pass_through = (abs(self.rate - 1) < 0.02 and abs(self.pitch_st) < 0.10
                             and abs(self.tilt_db) < 0.25 and abs(self.chest_db) < 0.25)
        self.P = 2.0 ** (self.pitch_st / 12.0)
        self._b, self._a = _rbj_shelf(sr, 4000.0, self.tilt_db) if abs(self.tilt_db) >= 0.25 else (None, None)
        self._b2, self._a2 = _rbj_peak(sr, 165.0, 0.8, self.chest_db) if abs(self.chest_db) >= 0.25 else (None, None)
        self.zi = self.zi2 = None
        f = self.P / self.rate
        self.win, self.ha = win, hop
        self.hs = max(1, round(hop * f))
        self.omega = 2 * np.pi * np.arange(win // 2 + 1) * hop / win
        self.prev = None
        self.syn = np.zeros(win // 2 + 1)
        self.inbuf = np.zeros(0, "float32")
        self.pool = np.zeros(0, "float32")
        self.emitted = 0
        self.rbuf = np.zeros(0, "float32")
        self.cursor = 0.0

    def _pump(self):
        w = np.hanning(self.win) ** 2.0
        while len(self.inbuf) >= self.win:
            fr = self.inbuf[:self.win] * w
            spec = np.fft.rfft(fr)
            mag, ph = np.abs(spec), np.angle(spec)
            if self.prev is not None:
                adv = self.omega + ((ph - self.prev - self.omega + np.pi) % (2 * np.pi) - np.pi)
                self.syn = self.syn + adv * (self.hs / self.ha)
            else:
                self.syn = ph.copy()
            self.prev = ph
            y = (np.fft.irfft(mag * np.exp(1j * self.syn), n=self.win) * w).astype("float32")
            pos = max(0, len(self.pool) - self.win + self.hs)
            if pos + self.win > len(self.pool):
                self.pool = np.concatenate([self.pool, np.zeros(pos + self.win - len(self.pool), "float32")])
            self.pool[pos:pos + self.win] += y
            self.inbuf = self.inbuf[self.ha:]
        stable = len(self.pool) - self.win
        if stable > self.emitted:
            self.rbuf = np.concatenate([self.rbuf, self.pool[self.emitted:stable]])
            self.emitted = stable

    def _resample(self):
        n = len(self.rbuf)
        if n < 2:
            return np.zeros(0, "float32")
        idx = np.arange(self.cursor, n - 1, self.P)
        if len(idx) == 0:
            return np.zeros(0, "float32")
        i0 = idx.astype(np.int64)
        frac = idx - i0
        out = self.rbuf[i0] * (1 - frac) + self.rbuf[i0 + 1] * frac
        keep = i0[-1] + 1
        # The cursor is the position AFTER the last emitted sample, so the next
        # call resumes exactly there. (The first version kept `i0[-1]`, which
        # re-emitted the last position at every call boundary: 14 chunks cost 14
        # duplicate samples, a growing offset that put chunked vs one-shot 6 dB
        # apart.)
        self.cursor = float(idx[-1] + self.P - keep)
        self.rbuf = self.rbuf[keep:]
        return out.astype("float32")

    def process(self, chunk):
        if self.pass_through:
            return np.asarray(chunk, "float32")
        self.inbuf = np.concatenate([self.inbuf, np.asarray(chunk, "float32")])
        self._pump()
        y = self._resample()
        if self._b is not None:
            col, self.zi = signal.lfilter(self._b, self._a, y[:, None], axis=0,
                                          zi=np.zeros((2, 1)) if self.zi is None else self.zi)
            y = col[:, 0].astype("float32")
        if self._b2 is not None:
            col, self.zi2 = signal.lfilter(self._b2, self._a2, y[:, None], axis=0,
                                           zi=np.zeros((2, 1)) if self.zi2 is None else self.zi2)
            y = col[:, 0].astype("float32")
        return y

    def flush(self):
        if self.pass_through:
            return np.zeros(0, "float32")
        self.inbuf = np.concatenate([self.inbuf, np.zeros(self.win, "float32")])
        self._pump()
        if len(self.pool) > self.emitted:
            self.rbuf = np.concatenate([self.rbuf, self.pool[self.emitted:]])
            self.emitted = len(self.pool)
        out = self._resample()
        # The tail is filtered with the BODY's filter state: lfilter from a zero
        # state put a step at the flush boundary (the streaming-equality gate).
        if self._b is not None:
            col, self.zi = signal.lfilter(self._b, self._a, out[:, None], axis=0,
                                           zi=np.zeros((2, 1)) if self.zi is None else self.zi)
            out = col[:, 0].astype("float32")
        if self._b2 is not None:
            col, self.zi2 = signal.lfilter(self._b2, self._a2, out[:, None], axis=0,
                                            zi=np.zeros((2, 1)) if self.zi2 is None else self.zi2)
            out = col[:, 0].astype("float32")
        self.rbuf, self.cursor, self.zi, self.zi2 = np.zeros(0, "float32"), 0.0, None, None
        return out


# ------------------------------------------------------------------ op registry
# The door sends JSON: {"op": name, "params": {...}}. Every entry is a function
# of (x, sr, **params) - the ones whose 2nd parameter is named sr get sr passed
# positionally, the rest are pure sample-domain (see SR_OPS) - and returns (y, sr)
# with y float32, mono (n,) or (ch, n). Names, not order, carry the arguments: a
# door payload can then omit anything and get the documented default.
OPS = {
    # level / length
    "gain": (gain, "db"),
    "normalize_peak": (normalize_peak, "target_dbfs"),
    "normalize_lufs": (normalize_lufs, "target"),
    "loudness_match": (lambda x, sr, **kw: loudness_match(x, sr, **kw)[0],
                       "target,ceiling_dbfs,max_rounds,ratio_max,knee_db,attack_ms,release_ms,tol_db"),
    "mix_level": (lambda x, sr, **kw: mix_level(x, sr, **kw)[0],
                  "target,ceiling_dbfs,max_rounds,ratio_max,knee_db,attack_ms,"
                  "release_ms,tol_db,max_gain_step_db,repair,declip_level"),
    "true_peak_limit": (lambda x, sr, **kw: true_peak_limit(x, sr, **kw)[0],
                        "ceiling_dbfs,over,max_rounds,margin_db"),
    "fade": (fade, "in_s,out_s,shape"),
    "reverse": (reverse, ""),
    "trim": (trim, "start,end,fade_s"),
    "trim_to_onset": (trim_to_onset, "pre_ms,rel"),
    "vad_trim": (vad_trim, "pad,max_gap"),
    "resample": (resample, "sr_out,quality"),
    "silence_after": (silence_after, "s"),
    "extend_tail": (lambda x, sr, **kw: extend_tail(x, sr, **kw)[0],
                    "add_s,split_db,xf_ms,max_factor,min_tail_s,win,hop"),
    "inpaint": (lambda x, sr, **kw: inpaint(x, sr, **kw)[0],
                "spans,mode,xf_ms,src,search_s,align,hop"),
    # time / pitch
    "time_stretch": (time_stretch, "factor,win,hop"),
    "pitch_shift": (pitch_shift, "st,method"),       # method: wsola only (pvoc is a rate lever)
    "rate_change": (rate_change, "rate"),
    # spectrum
    "lowpass": (lowpass, "fc,order"),
    "highpass": (highpass, "fc,order"),
    "eq_peak": (eq_peak, "fc,gain_db,q"),
    "shelf_high": (shelf_high, "fc,gain_db"),
    "eq3": (eq3, "low_db,mid_db,high_db"),
    # space
    "reverb_schroeder": (reverb_schroeder, "seconds,wet,damping"),
    "reverb_conv": (reverb_conv, "ir,wet"),
    "room_conv": (room_conv, "ir,wet"),
    "apply_room": (apply_room, "name,wet,distance_m,air,stereo,tail_s,seed"),
    "air_absorb": (air_absorb, "distance_m,t_c,rh,p_kpa,spreading,clamp_db"),
    "delay": (delay, "time_s,feedback,mix,taps"),
    "muffle": (muffle, "distance_m,air,room,pre_delay_ms,gain_db"),
    # dynamics (the "compression with adjustable gating" ask)
    "compress": (compress, "thresh_db,ratio,attack_ms,release_ms,makeup"),
    "level_flatten": (lambda x, sr, **kw: level_flatten(x, sr, **kw)[0],
                      "target,window_s,hop_s,max_gain_db,ramp_s,edge_s"),
    "gate": (gate, "thresh_db,atten_db,ramp_s,mask"),
    "dynamics": (dynamics, "gate_db,gate_atten_db,thresh_db,ratio,gate_ratio,attack_ms,release_ms,knee_db,makeup"),
    "denoise": (denoise, "mask,atten,ramp_s"),
    # repair: fix the engine's own defects BEFORE the loudness ladder raises them
    "declick": (lambda x, sr, **kw: declick(x, sr, **kw)[0],
                "dev,max_pop_s,passes,min_level,slew_min,win"),
    "declip": (lambda x, sr, **kw: declip(x, sr, **kw)[0],
               "level,min_run,slope_span,headroom_db"),
    # colour / damage
    "distort": (distort, "drive,mix,mode"),          # tanh | fuzz | fold | crush
    "bitcrush": (bitcrush, "bits"),
    "decimate": (decimate, "factor"),
    # voice / wide
    "chorus": (chorus, "rate_hz,depth_ms,voices,mix,base_ms"),
    "autotune": (autotune, "strength,root_hz,scale,frame_s,smooth,max_shift_st"),
    # shape
    "loop_close": (loop_close, "fade_s"),
    "loop_close_best": (lambda x, sr, **kw: loop_close_best(x, sr, **kw)[0],
                        "ladder,min_s,max_s,win,slope_max"),
    "extend_loop": (extend_loop, "seconds,fade_s"),
    "stereo_width": (stereo_width, "width"),
    "pan": (pan, "pan_pos"),
    "to_mono": (to_mono, ""),
    "to_stereo": (to_stereo, "mode"),
    # modulation: one lever ridden by a percentage time series (a fade is the
    # 2-keyframe case; see the modulation section for the lever/engine law)
    "automation": (automation, "values,times,keyframes,param,unit,time_unit,curve,lo,hi,log,param_map,clamp,op,op_params,fade_in_s,fade_out_s,win,hop"),
    # cohesion: one named style chain, from STYLES below
    "style": (_style_op, "name"),
}

# The ops that MEASURE THEIR OWN WORK return (y, report): the dose that landed,
# the span that was filled, the reason a repair REFUSED. Their `OPS` entry is a
# lambda that drops the report (so the plain op call stays a signal), and this
# table is how `apply_op` hands the report to a caller that asked for one. It is
# the P0.4 self-proving law with a wire on it: the door's `audio_edit` answer
# carries `op_reports`, so a refusal, a `short_s` shortfall, a fill's source and
# correlation reach the caller that has to decide what to do next. A repair whose
# report never leaves the process is a repair nobody can audit.
REPORT_OPS = {
    "loudness_match": loudness_match,
    "mix_level": mix_level,
    "true_peak_limit": true_peak_limit,
    "level_flatten": level_flatten,
    "declick": declick,
    "declip": declip,
    "loop_close_best": loop_close_best,
    "extend_tail": extend_tail,
    "inpaint": inpaint,
}

# Generators: no input signal, they make the source (the procedural foley lane
# and the free whoosh/thump layer of a style pass).
GEN_OPS = {
    "synth_noise_sweep": (synth_noise_sweep, "seconds,f0,f1,q,seed,shape,level"),
    "synth_thump": (synth_thump, "seconds,f0,f1,decay,seed,level"),
    "synth_sparkle": (synth_sparkle, "seconds,grains,f_lo,f_hi,seed"),
    "synth_click": (synth_click, "seconds,f,level"),
    "silence": (silence, "seconds"),
    "room_ir": (lambda sr, name="", **kw: room_ir(name, sr, **kw),
                "name,tail_s,seed,stereo"),
}

# Multi-signal helpers (not single-x ops, so not in OPS): use them from Python,
# the CLI's mix subcommand, or a door recipe that loads more than one file.
MULTI_OPS = {
    "mix_layers": (mix_layers, "layers,gains,mode"),   # mode: sum | max
    "duck": (duck, "x,side,sr,depth_db,attack_ms,release_ms"),
}

# Probes the door returns with the asset (measure, do not guess).
QUERIES = ["report", "analyze", "compare", "loop_points", "onsets", "start_ms",
           "rt60", "cpp", "lufs", "hfn", "floor_db", "centroid", "band_db",
           "zcr", "peak_dbfs", "rms_dbfs", "room_report", "sabine_rt60",
           "air_alpha", "automation_curve", "true_peak_dbfs", "lufs_profile",
           "band_profile", "band_series", "step_stats", "clip_stats",
           "zero_runs", "dc_offset", "end_level_db", "decay_db",
           "tail_slope_db", "hum_db", "loop_step_db", "drc"]


def _takes_sr(fn):
    """(x, sr, ...) shape? Drives apply_op dispatch so no op silently loses sr."""
    try:
        ps = list(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        return False
    return len(ps) > 1 and ps[1] == "sr"


SR_OPS = {k for k, (fn, _doc) in OPS.items() if _takes_sr(fn)}


def _check_registries():
    """Import-time guard: every style step names a registered op, every
    generator is a generator. A typo in STYLES fails here, not mid-render."""
    for name, spec in STYLES.items():
        for step in spec:
            op = step.get("op", step.get("name"))
            if op not in OPS:
                raise RuntimeError("style %r uses unregistered op %r" % (name, op))
    for k in set(OPS) & set(GEN_OPS):
        raise RuntimeError("op %r is in both OPS and GEN_OPS" % k)


_check_registries()


def _num(v):
    """JSON/CLI params arrive as strings. Ints stay ints (a seed of 3.0 is a
    TypeError inside numpy), floats parse as floats, 'true'/'false' as bools,
    anything else passes through as text (mode, method, name)."""
    if isinstance(v, str):
        s = v.strip().lower()
        if s in ("true", "false"):
            return s == "true"
        try:
            return int(v)
        except ValueError:
            pass
        try:
            return float(v)
        except ValueError:
            return v
    return v


def apply_op(name, x, sr, params=None, report_out=None):
    """One op by name. The door's unit of work; the CLI calls it too.

    `report_out` (a dict) receives the op's own report for the ops in
    `REPORT_OPS` - the ones that return (y, report). Pass a fresh dict per step
    when the caller needs to know what the op actually did: `extend_tail`'s
    `refused`/`reason`/`short_s`, `inpaint`'s `spans`, `declick`'s score,
    `mix_level`'s rounds. Ops with no report leave the dict untouched."""
    if name not in OPS:
        raise ValueError("unknown op %r (ops: %s)" % (name, ", ".join(sorted(OPS))))
    params = {k: _num(v) for k, v in (params or {}).items()}
    fn = OPS[name][0]
    if name == "style":
        return apply_style(str(params.pop("name", "")), x, sr)
    if name == "resample":
        if "sr_out" not in params:
            raise ValueError("resample needs a sr_out param")
        return resample(x, sr, int(params.pop("sr_out")), **params)
    if name in REPORT_OPS:
        y, rep = REPORT_OPS[name](x, sr, **params)
        if report_out is not None:
            report_out.update(rep)
        return y
    return fn(x, sr, **params) if name in SR_OPS else fn(x, **params)


def apply_gen(name, sr, params=None):
    """Make a signal from nothing (procedural foley, silence)."""
    if name not in GEN_OPS:
        raise ValueError("unknown generator %r (generators: %s)" % (name, ", ".join(sorted(GEN_OPS))))
    params = {k: _num(v) for k, v in (params or {}).items()}
    return GEN_OPS[name][0](sr, **params)


def chain(spec, x, sr, reports=None):
    """Apply an ordered list of {op, params} - the shape the door sends. A step
    may also be written {"style": "dungeon_close"}.

    `reports` (a list) collects one entry per step that has a report:
    {"i", "op", "params", "report"}, in order. A chain that refuses mid-way is
    only debuggable if the answer says which step refused and why."""
    for i, step in enumerate(spec or []):
        name = step.get("op", step.get("name"))
        params = step.get("params", {})
        if name is None and "style" in step:
            name, params = "style", {"name": step["style"]}
        rep = {}
        x = apply_op(name, x, sr, params, report_out=rep)
        if reports is not None and rep:
            reports.append({"i": i, "op": name, "params": params, "report": rep})
    return x


def report(x, sr, label=""):
    r60, full = rt60(x, sr)
    m = {"label": label, "dur_s": round(dur(x, sr), 3), "sr": int(sr),
         "channels": 1 if np.ndim(x) == 1 else int(np.atleast_2d(x).shape[0]),
         "peak_dbfs": round(peak_dbfs(x), 2), "rms_dbfs": round(rms_dbfs(x), 2),
         "lufs": round(lufs(x, sr), 2), "centroid_hz": round(centroid(x, sr), 1),
         "hf_db_4_10k": round(band_db(x, sr, 4000, 10000), 2),
         "chest_ratio_100_250": round(band_ratio(x, sr, 100, 250), 4),
         "zcr": round(zcr(x), 4), "cpp": round(cpp(x, sr), 3),
         "hfn": round(hfn(x, sr), 5), "floor_db": round(floor_db(x, sr), 2),
         "rt60_s": round(r60, 3), "rt60_complete": bool(full),
         "onset_s": round(onset_index(x, sr) / sr, 4)}
    return m


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(prog="kit.py", description="deterministic audio kit: no GPU, no ffmpeg")
    ap.add_argument("op", help="op name, or: ops, styles, rooms, room, report, chain, gen, mix, automation_curve")
    ap.add_argument("--in", dest="src", action="append", help="input file (repeat for mix)")
    ap.add_argument("--out", dest="dst")
    ap.add_argument("--spec", help="JSON file: [{op, params}, ...] for chain")
    ap.add_argument("--style", help="shorthand for one named style chain")
    ap.add_argument("--rate", type=int, default=SR_CONTRACT, help="output rate (contract 48000)")
    ap.add_argument("--subtype", default=SUBTYPE_CONTRACT)
    ap.add_argument("--channels", choices=["mono", "stereo"], help="force the output channel shape")
    # key=value op params come as leftovers: argparse cannot mix a positional
    # list with options in the middle, and the door/PowerShell always write
    # `kit.py <op> --in a --out b key=value ...`
    a, extra = ap.parse_known_args(argv)
    kv = {}
    for p in extra:
        k, _, v = p.partition("=")
        if not k or k == p:
            ap.error("params must be key=value, got %r" % p)
        kv[k.strip()] = v.strip()
    if a.op == "ops":
        print("ops (x, params -> y):")
        for k in sorted(OPS):
            print("  %-18s %s%s" % (k, OPS[k][1], "" if k in SR_OPS else "   [no sr]"))
        print("generators (sr, params -> y):")
        for k in sorted(GEN_OPS):
            print("  %-18s %s" % (k, GEN_OPS[k][1]))
        print("multi-signal:")
        for k in sorted(MULTI_OPS):
            print("  %-18s %s" % (k, MULTI_OPS[k][1]))
        print("styles: %s" % ", ".join(sorted(STYLES)))
        print("probes: %s" % ", ".join(QUERIES))
        return 0
    if a.op == "styles":
        print(json.dumps(STYLES, indent=2))
        return 0
    if a.op in ("rooms", "room"):
        rows = ([room_report(k, a.rate) for k in sorted(ROOMS)] if a.op == "rooms"
                else room_report(kv.pop("name", ""), a.rate))
        print(json.dumps(rows, indent=2, sort_keys=True))
        return 0
    if a.op == "automation_curve":
        kw = {k: _num(v) for k, v in kv.items()}
        if "seconds" in kw:
            kw["n"] = int(round(float(kw.pop("seconds")) * a.rate))
        if "n" not in kw:
            kw["n"] = a.rate                      # a preview with no length = 1 s
        print(json.dumps(automation_report(sr=a.rate, **kw), indent=2, sort_keys=True))
        return 0
    if a.op == "gen":
        if "name" not in kv:
            ap.error("gen needs name=<generator>")
        sr, x = a.rate, apply_gen(kv.pop("name"), a.rate, kv)
    elif a.op == "mix":
        srcs = a.src or []
        if len(srcs) < 2:
            ap.error("mix needs at least two --in files")
        layers = []
        for p in srcs:
            y, r = load(p)
            layers.append(resample(y, r, a.rate) if r != a.rate else y)
        gains = [float(g) for g in str(kv["gains"]).split(",")] if "gains" in kv else None
        sr, x = a.rate, mix_layers(layers, gains=gains, mode=str(kv.get("mode", "sum")))
    else:
        if not a.src:
            ap.error("--in is required for %s" % a.op)
        x, sr = load(a.src[0])
        if a.op == "report":
            print(json.dumps(report(x, sr, a.src[0]), indent=2, sort_keys=True))
            return 0
        if a.op in ("analyze", "compare"):
            tgt = _num(kv.pop("target_lufs", "")) if "target_lufs" in kv else None
            tgt = float(tgt) if isinstance(tgt, (int, float)) else None
            ceil = float(_num(kv.pop("ceiling_dbfs", -0.9)))
            loop = bool(_num(kv.pop("is_loop", "false")))
            if a.op == "analyze":
                rep = analyze(x, sr, label=a.src[0], ceiling_dbfs=ceil,
                              target_lufs=tgt, is_loop=loop)
            else:
                if len(a.src) < 2:
                    ap.error("compare needs two --in files (before, after)")
                y, r2 = load(a.src[1])
                if r2 != sr:
                    y, r2 = resample(y, r2, sr), sr
                rep = compare(x, y, sr, ceiling_dbfs=ceil, target_lufs=tgt)
            print(json.dumps(rep, indent=2, sort_keys=True))
            return 0
        if a.op == "chain":
            x = chain(json.load(open(a.spec)) if a.spec else [], x, sr)
        elif a.style:
            x = apply_style(a.style, x, sr)
        else:
            x = apply_op(a.op, x, sr, kv)
    if a.channels == "mono":
        x = to_mono(x)
    elif a.channels == "stereo":
        x = to_stereo(x)
    if not a.dst:
        ap.error("--out is required")
    if sr != a.rate:
        x, sr = resample(x, sr, a.rate), a.rate
    print(json.dumps(report(x, sr, a.dst), sort_keys=True))
    save(a.dst, x, sr, subtype=a.subtype, rate=a.rate)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
