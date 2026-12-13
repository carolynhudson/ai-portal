r"""verify_dsp.py - the measured gates for audio/kit.py (P0.3 of kit\AUDIO_FORGE.md).

Every gate MEASURES something about a render; none of them trusts a docstring.
Order matters: probes are gated first, because a broken probe fakes every gate
above it (the Halo lesson: cpp is the probe that sees phase-vocoder metallic,
so the probe gets tested before it is trusted to judge an op).

Gates: probe sanity, the 48 kHz / PCM_16 output contract, byte-level
determinism, level, time and pitch (the measured ceiling law and the
cpp >= 0.85x cleanliness law), spectrum, space (RT60 measured off an impulse),
room simulation (the published ISO 9613-1 air table, Sabine's geometry law, and
the RT60 measured off the TAIL of a generated impulse - never off the whole IR,
whose direct tap owns the 60 dB reference), automation (the keyframe lane the
owner asked for: the percent convention, a fade as its special case - bit-exact
with kit.fade, the filter ladders on a flat-spectrum source, and the two-pass
pitch law, where the read-out indexes its curve by OUTPUT sample and the WSOLA
head must not move the pitch at all),
dynamics (the "compression with adjustable gating" ask, judged on the ABSOLUTE
floor - a compressor moves the speech level too, so a relative floor cannot
see a gate close), colour/damage (bitcrush judged as the distortion it is: a
mid-rise quantizer leaves digital silence silent), loudness matching (the deficit
a peak-limited one-shot cannot reach is bought back as compression: crest
21-27 -> 12-17 dB, cpp x0.80, a four-shot set's spread 5.8 -> 0.03 dB, and an ask
the crest cannot buy is flagged, not faked), repair and the level lane (the owner's
"overamplification clipping crackles" and "make some sounds louder without as much
amplification": a pop is a DISCONTINUITY - sigma, absolute level AND slew together, so
a scuff's 20 447 "pops" are the product and stay, a clipped top is de-railed without
inventing the peak that was lost, and the loudness is bought in capped 12 dB steps
with the squeeze running ONLY where the ceiling refuses - accounted exactly as
peak_gain + crest_gain, with the dynamic range printed as the detail price), the layer lane (kit.mix_layers_at:
the owner's asks are SEQUENCES - a crunch then, 0.5 s later, a grunt - so offsets, dB
gains and equal-power pan, with each layer's audibility measured as rise_db over its own
span), seamless
loops (the FOUR laws, every
one measured on the game set: the lag IS the period, so crop to it; prefer the
LONGEST lag reaching corr_min, because a low floor answers with the whole clip;
score every (crop, fade) PAIR on level step / join slope / SPECTRAL wrap over
6.0 dB / 2.0x / 20.0 dB, ties to the longest crop then the shortest fade; measure
the slope and its denominator PER CHANNEL, with the join window ONE SAMPLE WIDER
than the crossfade because the entering sample IS the seam), the bed law
(kit.level_flatten: one gain curve, the SAME gain at head and tail so it cannot
create a seam step, judged on the FINAL file's sag in absolute value), the attack
law (kit.start_ms answers "speaks at once" as LEVEL, where kit.onsets sees only
flux), the eyes-and-ears analysis surface (every detector gated on BOTH sides:
firing on an injected defect, silent on the 112 accepted game rows), the style
spine (cohesion measured as the spread a style REMOVES - loudness, HF tilt,
centroid - and a dull far take that is peak-limited at -1 dBFS is printed, not
failed), and the streaming VoiceFX law (ceilings clamped, pass through exact,
chunked == one-shot bit-exact), and the length/fill edit lane on the ACCEPTED
files (a decay stretch whose attack is bit-identical, a cap that reports its own
shortfall, a clang with no decay that is REFUSED with a reason, a WSOLA grid that
never ships its unplaced silence as a `dropout`, a hole that stops being zeros,
and joins at equal GAIN so a repair never raises the peak).

The gates are ratio/relative where the probe is scale-free (cpp) and absolute
where the physics is absolute (contract rate, LUFS targets, RT60). Each one
carries the number it was calibrated on, so a future machine sees the physics,
not a magic constant.

Run:
    C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\verify_dsp.py
Exit 0 and ALL PASS is the definition of done for the kit. A FAIL line prints
the measured value and the gate it missed. --verbose prints every measurement.
"""
import hashlib
import json
import math
import os
import sys
import time

import numpy as np
import soundfile as sf

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kit  # noqa: E402  (path set on purpose: the verifier lives beside kit.py)

SR = kit.SR_CONTRACT
ROWS = []
FAILS = []
NOTES = []
VERBOSE = "--verbose" in sys.argv or "-v" in sys.argv
T0 = time.time()


def gate(name, got, want, ok):
    ok = bool(ok)
    ROWS.append((name, got, want, ok))
    if not ok:
        FAILS.append(name)
    if VERBOSE:
        print("%-42s %-24s %-34s %s" % (name, got, want, "PASS" if ok else "FAIL"))


def note(text):
    NOTES.append(text)


def f(v, nd=3):
    return ("%." + str(nd) + "f") % v


def sg(v, nd=2):
    return ("%+." + str(nd) + "f") % v


def near(a, b, tol):
    return abs(a - b) <= tol


# ------------------------------------------------------------------ test signals
def sine(amp=0.1, freq=1000.0, seconds=1.0, sr=SR):
    t = np.arange(int(seconds * sr)) / sr
    return (amp * np.sin(2 * math.pi * freq * t)).astype("float32")


def tone(seconds=0.75, f0=110.0, nharm=8, tilt=1.0, level=0.35, sr=SR, am=0.0):
    """Deterministic harmonic stack (fixed phases): the source for every pitch,
    harmony, cpp and HF measurement. tilt rolls off the harmonics (a voice, not
    a sawtooth); am adds a 3 Hz amplitude modulation (syllable-ish)."""
    n = int(seconds * sr)
    t = np.arange(n) / sr
    x = np.zeros(n)
    for k in range(1, nharm + 1):
        x += (1.0 / k ** tilt) * np.sin(2 * math.pi * f0 * k * t + 0.7 * k)
    x *= level / (np.abs(x).max() + 1e-12)
    if am > 0:
        x *= 1.0 + am * np.sin(2 * math.pi * 3.0 * t)
    return x.astype("float32")


def noise(seconds=0.5, seed=1, level=0.2, lowpass_hz=None, sr=SR):
    rng = np.random.default_rng(seed)
    x = rng.standard_normal(int(seconds * sr))
    x = kit.normalize_peak(x, 20 * math.log10(level))
    if lowpass_hz:
        x = kit.lowpass(x, sr, lowpass_hz)
    return x.astype("float32")


def speech_like(seconds_gaps=0.6, burst=0.40, gap=0.60, floor=-54.0, sr=SR, seed=5):
    """Four voiced bursts over a noise floor: the source for gate, denoise,
    vad_trim, floor_db, dynamics. Voiced = 150 Hz harmonic stack + 4 Hz AM."""
    parts = []
    for i in range(4):
        parts.append(tone(burst, 150.0, 6, 1.2, 0.22, sr, am=0.5))
        parts.append(noise(gap, seed + i, level=10.0 ** (floor / 20.0), sr=sr))
    return np.concatenate(parts).astype("float32")


def drone(seconds=1.0, base=40.0, harmonics=(2, 3, 5, 10), seed=2, sr=SR, ramp_to=None):
    """Period-locked drone: exact period 1/base seconds, so loop seams are
    measurable (a loop point at a whole period must be seamless). `ramp_to`
    adds a slow level ramp - the shape a generated ambience has when it decays,
    which is what makes closing the WHOLE clip a level step."""
    n = int(seconds * sr)
    t = np.arange(n) / sr
    rng = np.random.default_rng(seed)
    x = np.zeros(n)
    for h in harmonics:
        x += np.sin(2 * math.pi * base * h * t + float(rng.uniform(0, 6.283)))
    x *= 0.4 / (np.abs(x).max() + 1e-12)
    if ramp_to is not None:
        x *= np.linspace(1.0, float(ramp_to), n)
    return x.astype("float32")


def clicks(times, seconds=1.5, level=0.7, f=3000.0, sr=SR):
    n = int(seconds * sr)
    x = np.zeros(n)
    for t0 in times:
        i = int(t0 * sr)
        k = int(0.004 * sr)
        j = np.arange(k) / sr
        x[i:i + k] += level * np.exp(-j * 900.0) * np.sin(2 * math.pi * f * j)
    return x.astype("float32")


def decay(known_rt60=0.5, seconds=2.0, f=400.0, sr=SR):
    """Exponential decay with a KNOWN RT60 - validates kit.rt60."""
    n = int(seconds * sr)
    t = np.arange(n) / sr
    env = 10.0 ** (-3.0 * t / known_rt60)
    return (0.5 * env * np.sin(2 * math.pi * f * t)).astype("float32")


def texture_bed(seconds=8.0, tex_s=0.5, swell_s=4.0, noise=0.10, seed=7, sr=SR):
    """An ambience bed with TWO timescales: a texture element every `tex_s` and
    a swell every `swell_s`, over filtered noise. The shape that makes the loop
    question real - the best-correlating lag is the texture (a 0.5 s flutter),
    the USABLE loop is the swell (a 4 s room), so a bed needs the longest lag
    that correlates well enough, not the best score."""
    n = int(seconds * sr)
    t = np.arange(n) / sr
    j = np.arange(int(0.12 * sr)) / sr
    tex = np.zeros(n)
    spike = np.exp(-j * 30.0) * np.sin(2 * math.pi * 1200.0 * j)
    for i in range(int(seconds / tex_s)):
        i0 = int(i * tex_s * sr)
        tex[i0:i0 + len(spike)] += spike
    swell = 0.35 + 0.65 * (0.5 + 0.5 * np.sin(2 * math.pi * t / swell_s))
    rng = np.random.default_rng(seed)
    x = tex * swell + kit.lowpass(rng.standard_normal(n), sr, 3000.0) * noise
    return kit.normalize_peak(x, -6.0).astype("float32")


def f0_of(x, sr=SR, win=2048, hop=512):
    m = kit.to_mono(np.asarray(x))
    vals = [kit._f0_frame(m[s:s + win], sr) for s in range(0, max(1, len(m) - win), hop)]
    vals = [v for v in vals if v > 0]
    return float(np.median(vals)) if len(vals) >= 3 else 0.0


def st(fa, fb):
    return 12.0 * math.log2(fa / fb) if fa > 0 and fb > 0 else 0.0


def seam(x, sr=SR):
    """Loop-boundary discontinuity, in units of the signal's own RMS."""
    m = kit.to_mono(np.asarray(x))
    return float(abs(m[-1] - m[0]) / (kit.rms(m) * math.sqrt(2.0) + 1e-12))


def spike(x, at_s, level, sr=SR):
    """One sample of injected level: the classic single-sample pop."""
    y = np.array(x, "float64")
    y[..., int(at_s * sr)] += level
    return y


def rail(x, at_s, dur_ms, level=1.0, sr=SR):
    """A stretch pinned at full scale: the waveform flattened against the rail."""
    y = np.array(x, "float64")
    a = int(at_s * sr)
    y[..., a:a + max(1, int(dur_ms * 0.001 * sr))] = level
    return y


def drop(x, at_s, dur_ms, sr=SR):
    """A stretch of digital silence INSIDE the file: a chopped render."""
    y = np.array(x, "float64")
    a = int(at_s * sr)
    y[..., a:a + max(1, int(dur_ms * 0.001 * sr))] = 0.0
    return y


def tailcut(seconds=0.43, knee=0.4, rate=45.0, sr=SR):
    """A thump cropped while its tail was still falling: sustain to `knee`,
    exponential decay, cut at `seconds`. The shape of a truncated one-shot;
    `tail_slope_db` sees it (measured -8.9 dB per 40 ms at these settings)."""
    x = tone(seconds, 320.0, 4, 1.0, 0.35, sr=sr)
    t = np.arange(x.shape[-1]) / sr
    return x * np.where(t <= knee, 1.0, np.exp(-rate * np.maximum(0.0, t - knee)))


def kinds(a):
    """An analyze report's rows as (kind, severity) - what these gates assert."""
    return [(d["kind"], d["severity"]) for d in a["defects"]]


def rowat(a, kind):
    for d in a["defects"]:
        if d["kind"] == kind:
            return d
    return None


def onset_ms(x, frac=0.2, sr=SR):
    """First sample above frac * peak, in ms (a level onset, not an energy
    flux: pre-ringing from a zero-phase filter moves flux onsets to sample 0)."""
    m = kit.to_mono(np.asarray(x))
    idx = np.flatnonzero(np.abs(m) > frac * (np.abs(m).max() + 1e-12))
    return float(idx[0]) / sr * 1000.0 if idx.size else 0.0


def seg_db(x, t0, t1, sr=SR):
    """RMS level of a time window, dBFS (the loudness of one pass)."""
    m = kit.to_mono(np.asarray(x))
    return 20 * math.log10(float(np.sqrt((m[int(t0 * sr):int(t1 * sr)] ** 2).mean())) + 1e-12)


def floor_level(x, sr=SR, guard_s=0.030):
    """Absolute RMS level of the STEADY non-speech core, dBFS. floor_db is a
    ratio to the speech level, so an op that also lowers the speech (a
    compressor) shows no floor movement there; a gate gets judged on the
    absolute number (measured: -72.7 -> -80.8 dBFS, deep gap to digital
    silence, while the relative floor sat at -61 dB)."""
    m = kit.speech_mask(kit.to_mono(np.asarray(x)), sr)
    g = int(guard_s * sr)
    k = np.convolve(m.astype(np.int32), np.ones(2 * g + 1, np.int32), "same")
    ns = (k == 0)
    return kit.rms_dbfs(kit.to_mono(np.asarray(x))[ns]) if ns.any() else -200.0


def rms_at(x, t0, t1, sr=SR):
    m = kit.to_mono(np.asarray(x))
    a, b = int(t0 * sr), int(t1 * sr)
    seg = m[a:b]
    return float(np.sqrt((seg ** 2).mean() + 1e-18))


def sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for blk in iter(lambda: fh.read(65536), b""):
            h.update(blk)
    return h.hexdigest()


def workdir():
    pref = os.path.join(os.environ.get("TEMP", "."), "opencode", "dsp_verify")
    try:
        os.makedirs(pref, exist_ok=True)
    except OSError:
        pref = os.path.join(os.environ.get("TEMP", "."), "dsp_verify")
        os.makedirs(pref, exist_ok=True)
    return pref


# ------------------------------------------------------------------ probe gates
def gates_probes():
    s1k = sine(0.1, 1000.0, 1.0)
    lo = kit.lufs(s1k, SR)
    gate("probe: lufs of -20 dBFS peak 1 kHz sine", f(lo, 2) + " LUFS",
         "-23.0 LUFS +/- 0.5 (RMS of a sine)", near(lo, -23.0, 0.5))
    t110 = tone(1.0, 110.0, 8, 1.0, 0.4)
    nz = noise(1.0, 11, 0.2)
    c_tone, c_noise = kit.cpp(t110, SR), kit.cpp(nz, SR)
    gate("probe: cpp separates harmonic from noise",
         "tone %s / noise %s (x%s)" % (f(c_tone, 2), f(c_noise, 2), f(c_tone / c_noise, 2)),
         "tone >= 3.0 and >= 1.25x noise", c_tone >= 3.0 and c_tone >= 1.25 * c_noise)
    bright = tone(1.0, 110.0, 60, 0.6, 0.4)          # harmonics all through the top band
    h_bright, h_noise = kit.hfn(bright, SR), kit.hfn(nz, SR)
    gate("probe: hfn reads air vs ringing", "hiss %s / harmonic-top %s" % (f(h_noise, 3), f(h_bright, 3)),
         "hiss >= 0.9, harmonic top <= 0.7", h_noise >= 0.9 and h_bright <= 0.7)
    z = kit.zcr(sine(0.3, 1000.0, 1.0))
    gate("probe: zcr matches the tone", f(z, 4), "2f/sr = 0.0417 +/- 0.004", near(z, 2 * 1000.0 / SR, 0.004))
    r60, full = kit.rt60(decay(0.5, 2.0), SR)
    gate("probe: rt60 on a known decay", f(r60) + " s (complete=%s)" % full,
         "0.50 s +/- 15 %", near(r60, 0.50, 0.075))
    burst = kit.normalize_peak(tone(0.40, 150.0, 6, 1.0, 0.30), -6.0)
    gapn = noise(0.50, 3, level=10.0 ** (-54.0 / 20.0))
    ref = np.concatenate([burst, gapn, burst, gapn, burst]).astype("float32")
    want_floor = 20 * math.log10(kit.rms(gapn) / kit.rms(burst))
    fd = kit.floor_db(ref, SR)
    gate("probe: floor_db tracks an injected noise floor", f(fd, 2) + " dB",
         "%s dB +/- 2 (true floor)" % f(want_floor, 2), near(fd, want_floor, 2.0))
    o = kit.onsets(clicks([0.20, 0.61, 1.10], 1.5), SR, hop=0.010, rel=0.35)
    hits = sum(1 for t0 in (0.20, 0.61, 1.10) if any(abs(v - t0) <= 0.03 for v in o))
    gate("probe: onsets find 3 injected clicks", "%d of 3 (n=%d)" % (hits, len(o)),
         "3 of 3 within 30 ms", hits == 3)
    f0 = f0_of(tone(0.8, 220.0, 6, 1.0, 0.4))
    gate("probe: f0 tracker on a 220 Hz stack", f(f0, 2) + " Hz",
         "220 Hz within 0.25 st", abs(st(f0, 220.0)) < 0.25)


# ------------------------------------------------------------------ contract
def gates_contract(tmp):
    x = tone(0.25, 220.0, 6, 1.0, 0.4)
    p = os.path.join(tmp, "contract_mono.wav")
    kit.save(p, x, SR)
    info = sf.info(p)
    gate("contract: rate + subtype", "%d Hz %s" % (info.samplerate, info.subtype),
         "48000 Hz PCM_16", info.samplerate == 48000 and info.subtype == "PCM_16")
    gate("contract: mono stays mono", "%d ch" % info.channels, "1 channel", info.channels == 1)
    y, sr2 = kit.load(p)
    d = float(np.abs(np.asarray(y, "float64") - np.asarray(x, "float64")).max())
    gate("contract: 16-bit round trip", f(d, 6), "<= 3.05e-05 (1 LSB)", d <= 3.06e-5)
    st44 = kit.resample(x, SR, 44100)
    p2 = os.path.join(tmp, "contract_resample.wav")
    kit.save(p2, st44, 44100)
    info2 = sf.info(p2)
    gate("contract: save resamples 44.1k input to the contract rate",
         "%d Hz, %d frames" % (info2.samplerate, info2.frames),
         "48000 Hz, frames ~= 0.25 s", info2.samplerate == 48000 and near(info2.frames / 48000.0, 0.25, 0.005))
    up = kit.resample(tone(0.6, 1000.0, 1, 0.0, 0.4, sr=44100), 44100, SR)
    f0 = f0_of(up)
    gate("probe: resample preserves pitch", f(f0, 1) + " Hz",
         "1000 Hz within 1 %", abs(f0 - 1000.0) <= 10.0)
    a = kit.resample(tone(0.5, 1000.0, 1, 0.0, 0.4, sr=44100), 44100, SR)
    gate("probe: resample length ratio", f(kit.dur(a, SR) / 0.5, 4),
         "1.0 +/- 0.002 (duration kept)", near(kit.dur(a, SR) / 0.5, 1.0, 0.002))
    s1 = os.path.join(tmp, "det_a.wav")
    s2 = os.path.join(tmp, "det_b.wav")
    spec = [{"op": "style", "params": {"name": "dungeon_mid"}},
            {"op": "pitch_shift", "params": {"st": -2.0}},
            {"op": "reverb_schroeder", "params": {"seconds": 0.4, "wet": 0.2}},
            {"op": "normalize_lufs", "params": {"target": -16.0}}]
    src = kit.mix_layers([tone(0.6, 110.0, 8, 1.0, 0.4), noise(0.6, 3, 0.12)], gains=[1.0, 0.7])
    kit.save(s1, kit.chain(spec, src, SR), SR)
    kit.save(s2, kit.chain(spec, src, SR), SR)
    gate("determinism: same chain, byte-identical file", sha256(s1)[:16],
         "identical sha256 for two runs", sha256(s1) == sha256(s2))
    g7 = kit.apply_gen("synth_noise_sweep", SR, {"seed": 7, "seconds": 0.4})
    g7b = kit.apply_gen("synth_noise_sweep", SR, {"seed": 7, "seconds": 0.4})
    g8 = kit.apply_gen("synth_noise_sweep", SR, {"seed": 8, "seconds": 0.4})
    gate("determinism: seeded generator repeats", "max diff %s" % f(float(np.abs(g7 - g7b).max()), 9),
         "0.0 for the same seed, > 0 for a new seed",
         float(np.abs(g7 - g7b).max()) == 0.0 and float(np.abs(g7 - g8).max()) > 0.05)
    return src
# ------------------------------------------------------------------ level
def gates_level():
    src = tone(1.0, 150.0, 8, 1.1, 0.30, am=0.4)
    base = kit.lufs(src, SR)
    g6 = kit.apply_op("gain", src, SR, {"db": 6.0})
    gate("gain: +6 dB measured on LUFS", sg(kit.lufs(g6, SR) - base) + " dB",
         "+6.0 dB +/- 0.3", near(kit.lufs(g6, SR) - base, 6.0, 0.3))
    n20 = kit.apply_op("normalize_lufs", src, SR, {"target": -20.0})
    gate("normalize_lufs: lands on target", f(kit.lufs(n20, SR), 2) + " LUFS",
         "-20.0 +/- 0.3", near(kit.lufs(n20, SR), -20.0, 0.3))
    gate("normalize_lufs: never clips (peak headroom)", f(kit.peak_dbfs(n20), 2) + " dBFS",
         "<= -1.0 dBFS", kit.peak_dbfs(n20) <= -0.99)
    n3 = kit.apply_op("normalize_peak", src, SR, {"target_dbfs": -3.0})
    gate("normalize_peak: lands on target", f(kit.peak_dbfs(n3), 2) + " dBFS",
         "-3.0 +/- 0.1", near(kit.peak_dbfs(n3), -3.0, 0.1))
    two = kit.mix_layers([src, src])
    one = kit.mix_layers([src, src], mode="max")
    gate("mix_layers: sum of in-phase copies is +6 dB", sg(kit.peak_dbfs(two) - kit.peak_dbfs(src)) + " dB",
         "+6.02 dB +/- 0.2", near(kit.peak_dbfs(two) - kit.peak_dbfs(src), 6.02, 0.2))
    gate("mix_layers: max mode keeps the louder layer", f(kit.peak_dbfs(one), 2) + " dBFS",
         "equal to one layer (%s)" % f(kit.peak_dbfs(src), 2), near(kit.peak_dbfs(one), kit.peak_dbfs(src), 0.1))
    bed = noise(2.0, 21, 0.25)
    side = np.zeros(len(bed), "float32")
    side[int(0.5 * SR):int(1.5 * SR)] = tone(1.0, 300.0, 5, 1.0, 0.22, am=0.6)
    loud = np.zeros(len(bed), "float32")
    loud[int(0.5 * SR):int(1.5 * SR)] = tone(1.0, 300.0, 5, 1.0, 0.70, am=0.6)
    d_soft = kit.duck(bed, side, SR, depth_db=-9.0)
    d_loud = kit.duck(bed, loud, SR, depth_db=-9.0)
    drop_soft = 20 * math.log10(rms_at(bed, 0.7, 1.3) / rms_at(d_soft, 0.7, 1.3))
    drop_loud = 20 * math.log10(rms_at(bed, 0.7, 1.3) / rms_at(d_loud, 0.7, 1.3))
    gate("duck: ducks the bed under the side", sg(-drop_soft) + " dB (side ~-16 dBFS)",
         "-1.5 .. -9.0 dB", 1.5 <= drop_soft <= 9.5)
    gate("duck: a louder side ducks deeper", sg(-drop_loud) + " vs %s dB" % sg(-drop_soft),
         "at least 1.5 dB deeper", drop_loud >= drop_soft + 1.5)
    quiet = 20 * math.log10(rms_at(bed, 0.0, 0.3) / rms_at(d_soft, 0.0, 0.3))
    gate("duck: untouched outside the side", sg(quiet) + " dB",
         "0.0 +/- 0.5 (outside)", near(quiet, 0.0, 0.5))


# ------------------------------------------------------------------ true-peak ceiling
def gates_true_peak():
    """P0.7 (2026-12-12): the ceiling the set PROMISES is the TRUE peak (the number
    `defects` judges as `true_peak_over`, HARD), and every level op in the kit settles
    the SAMPLE peak. Reproduce the real case, then gate the guard on it."""
    src = kit.apply_op("eq_peak", tone(0.6, 220.0, 7, 1.0, 0.35),
                       SR, {"fc": 320.0, "gain_db": 6.0, "q": 0.9})
    src = kit.apply_op("normalize_peak", src, SR, {"target_dbfs": -0.9})
    tp_in, pk_in = kit.true_peak_dbfs(src, SR), kit.peak_dbfs(src)
    gate("the gap is real: sample peak at the ceiling, true peak over it",
         "peak %s dBFS, true peak %s dBFS" % (f(pk_in, 2), f(tp_in, 2)),
         "sample at -0.9 +/- 0.05 while true peak > -0.9",
         near(pk_in, -0.9, 0.05) and tp_in > -0.9)
    rep = {}
    out = kit.apply_op("true_peak_limit", src, SR, {"ceiling_dbfs": -0.9}, report_out=rep)
    tp_out = kit.true_peak_dbfs(out, SR)
    gate("true_peak_limit: lands the true peak under the ceiling",
         f(tp_out, 2) + " dBFS", "<= -0.90 dBFS", tp_out <= -0.9)
    gate("true_peak_limit: the sample peak is under it too",
         f(kit.peak_dbfs(out), 2) + " dBFS", "<= -0.90 dBFS", kit.peak_dbfs(out) <= -0.9)
    gain_db = float(rep.get("gain_db", 0.0))
    gate("true_peak_limit: pure gain, so the file is the same signal scaled",
         "gain %s dB, rounds %s" % (f(gain_db, 2), rep.get("rounds")),
         "negative gain, exact scale (max residual < 1e-4)",
         gain_db < 0.0 and float(np.max(np.abs(out - src * (10.0 ** (gain_db / 20.0)))))
         < 1e-4)
    cost = kit.lufs(src, SR) - kit.lufs(out, SR)
    gate("true_peak_limit: the loudness it costs is reported",
         "measured %s dB, report says %s dB" % (sg(cost), f(rep.get("lufs_cost_db"), 2)),
         "within 0.15 dB of the report", abs(cost - float(rep.get("lufs_cost_db", 0.0)))
         <= 0.15)
    gate("true_peak_limit: no new defect rows from the guard",
         "before %s hard, after %s hard" % (len([d for d in kit.analyze(src, SR, "b")
                                                 ["defects"] if d["severity"] == "hard"]),
                                            len([d for d in kit.analyze(out, SR, "a")
                                                 ["defects"] if d["severity"] == "hard"])),
         "after <= before", len([d for d in kit.analyze(out, SR, "a")["defects"]
                                 if d["severity"] == "hard"])
         <= len([d for d in kit.analyze(src, SR, "b")["defects"]
                 if d["severity"] == "hard"]))
    clean = kit.apply_op("normalize_peak", tone(0.5, 200.0, 6, 1.0, 0.25),
                         SR, {"target_dbfs": -6.0})
    rep2 = {}
    out2 = kit.apply_op("true_peak_limit", clean, SR, {"ceiling_dbfs": -0.9},
                        report_out=rep2)
    gate("true_peak_limit: a file under the ceiling is returned untouched",
         "gain %s dB, identical %s" % (f(rep2.get("gain_db", 99.0), 2),
                                       bool(np.array_equal(out2, clean))),
         "0.0 dB and byte-identical",
         abs(float(rep2.get("gain_db", 99.0))) < 1e-6 and bool(np.array_equal(out2, clean)))
    refused = ""
    try:
        kit.apply_op("true_peak_limit", clean, SR, {"ceiling_dbfs": 3.0})
    except Exception as exc:                                   # noqa: BLE001
        refused = "%s: %s" % (type(exc).__name__, exc)
    gate("true_peak_limit: a ceiling above 0 dBFS is REFUSED", refused[:70],
         "ValueError naming the ceiling", "ValueError" in refused and "ceiling" in refused)


# ------------------------------------------------------------------ time / pitch
def gates_time_pitch():
    src = tone(0.75, 220.0, 7, 1.0, 0.4)
    base_f0, base_cpp = f0_of(src), kit.cpp(src, SR)
    for rate in (1.25, 0.8):
        y = kit.apply_op("rate_change", src, SR, {"rate": rate})
        ratio = kit.dur(y, SR) / kit.dur(src, SR)
        want_st = 12.0 * math.log2(rate)
        got_st = st(f0_of(y), base_f0)
        gate("rate_change(%s): length and pitch move together" % f(rate, 2),
             "len x %s, f0 %s st" % (f(ratio, 3), sg(got_st)),
             "len x %s +/- 0.02, f0 %s st +/- 0.6" % (f(1.0 / rate, 3), sg(want_st)),
             near(ratio, 1.0 / rate, 0.02) and near(got_st, want_st, 0.6))
    for fac in (1.25, 0.8):
        y = kit.apply_op("time_stretch", src, SR, {"factor": fac})
        ratio = kit.dur(y, SR) / kit.dur(src, SR)
        c = kit.cpp(y, SR)
        gate("time_stretch(%s): length moves, pitch does not" % f(fac, 2),
             "len x %s, f0 %s st" % (f(ratio, 3), sg(st(f0_of(y), base_f0))),
             "len x %s +/- 0.02, f0 within 0.5 st" % f(fac, 2),
             near(ratio, fac, 0.02) and abs(st(f0_of(y), base_f0)) < 0.5)
        gate("time_stretch(%s): stays clean (cpp law)" % f(fac, 2),
             "cpp %s / %s = %s" % (f(c), f(base_cpp), f(c / base_cpp)),
             "cpp >= 0.85x baseline", c >= 0.85 * base_cpp)
    for stt in (-5.0, -2.0, 2.0, 3.0):
        y = kit.apply_op("pitch_shift", src, SR, {"st": stt})
        got_st, ratio = st(f0_of(y), base_f0), kit.dur(y, SR) / kit.dur(src, SR)
        c = kit.cpp(y, SR)
        gate("pitch_shift(%+g st): pitch lands, length holds" % stt,
             "f0 %s st, len x %s" % (sg(got_st), f(ratio, 3)),
             "f0 %s st +/- 0.40, len 1.0 +/- 0.02" % sg(stt),
             near(got_st, stt, 0.40) and near(ratio, 1.0, 0.02))
        gate("pitch_shift(%+g st): harmonic structure survives" % stt,
             "cpp %s (baseline %s)" % (f(c), f(base_cpp)),
             "cpp >= 0.80x baseline", c >= 0.80 * base_cpp)
    pv = kit._pvoc_stretch(src, 1.25)
    gate("pvoc stretcher: length moves (it is a rate lever, not a pitch lever)",
         "len x %s, f0 %s st" % (f(len(pv) / len(src), 3), sg(st(f0_of(pv), base_f0))),
         "len x 1.25 +/- 0.02 (pitch scaling is its documented limit)",
         near(len(pv) / len(src), 1.25, 0.02))
    try:
        kit.pitch_shift(src, SR, 2.0, method="pvoc")
        refused = ""
    except ValueError as exc:
        refused = str(exc)
    gate("pitch_shift: the pvoc knob is refused, not silently wrong", refused[:46],
         "ValueError naming the wsola law", "wsola" in refused)
    clip = clicks([0.31], 1.2)
    t0 = kit.apply_op("trim_to_onset", clip, SR, {"pre_ms": 5.0})
    gate("trim_to_onset: one-shot starts on the transient",
         f(kit.onset_index(t0, SR) / SR * 1000.0, 2) + " ms",
         "<= 5 ms (was %s ms)" % f(kit.onset_index(clip, SR) / SR * 1000.0, 1),
         kit.onset_index(t0, SR) / SR <= 0.005)
    tr = kit.apply_op("trim", src, SR, {"start": 0.2, "end": 0.6})
    gate("trim: exact window", f(kit.dur(tr, SR), 4) + " s",
         "0.4000 s +/- 1 ms", near(kit.dur(tr, SR), 0.4, 0.001))
    fd = kit.apply_op("fade", src, SR, {"in_s": 0.05, "out_s": 0.05})
    lend = kit.dur(fd, SR)
    head = 20 * math.log10(rms_at(fd, 0.0, 0.002) + 1e-12)
    tail = 20 * math.log10(rms_at(fd, lend - 0.002, lend) + 1e-12)
    body = 20 * math.log10(rms_at(fd, 0.3, 0.4) + 1e-12)
    gate("fade: head and tail ramped out, body intact",
         "head %s dB, tail %s dB, body %s dB" % (f(head, 1), f(tail, 1), f(body, 1)),
         "head and tail >= 25 dB below body", min(body - head, body - tail) >= 25.0)
    gate("fade: length preserved", f(kit.dur(fd, SR), 4), "same as input",
         near(kit.dur(fd, SR), kit.dur(src, SR), 1e-4))
    rv = kit.reverse(kit.reverse(src))
    gate("reverse: involution is exact", "max diff %s" % f(float(np.abs(rv - src).max()), 9),
         "0.0", float(np.abs(rv - src).max()) < 1e-6)


# ------------------------------------------------------------------ spectrum
def gates_spectrum():
    nz = noise(0.75, 31, 0.25)
    hf0 = kit.band_db(nz, SR, 4000, 10000)
    lp = kit.apply_op("lowpass", nz, SR, {"fc": 1500.0})
    gate("lowpass(1500): HF collapses", sg(kit.band_db(lp, SR, 4000, 10000) - hf0) + " dB",
         "<= -30 dB", kit.band_db(lp, SR, 4000, 10000) - hf0 <= -30.0)
    gate("lowpass: no NaN, peak stays sane",
         "finite=%s peak %s dBFS" % (np.isfinite(lp).all(), f(kit.peak_dbfs(lp), 1)),
         "all finite, peak < 0 dBFS", bool(np.isfinite(lp).all()) and kit.peak_dbfs(lp) < 0.0)
    low0 = kit.band_db(nz, SR, 30, 150)
    hp = kit.apply_op("highpass", nz, SR, {"fc": 500.0})
    gate("highpass(500): low end collapses", sg(kit.band_db(hp, SR, 30, 150) - low0) + " dB",
         "<= -30 dB", kit.band_db(hp, SR, 30, 150) - low0 <= -30.0)
    gate("highpass: RBJ/butterhead stay stable (no NaN)",
         "peak %s dBFS, finite=%s" % (f(kit.peak_dbfs(hp), 1), np.isfinite(hp).all()),
         "all finite", bool(np.isfinite(hp).all()))
    sh = kit.apply_op("shelf_high", nz, SR, {"fc": 4000.0, "gain_db": 6.0})
    gate("shelf_high(+6 dB at 4k)", sg(kit.band_db(sh, SR, 5000, 11000) - kit.band_db(nz, SR, 5000, 11000)) + " dB",
         "+6.0 dB +/- 1.5", near(kit.band_db(sh, SR, 5000, 11000) - kit.band_db(nz, SR, 5000, 11000), 6.0, 1.5))
    sh_lo = kit.shelf_high(nz, SR, 4000.0, -12.0)
    gate("shelf_high(-12 dB): the HF ceiling of a style, measured",
         sg(kit.band_db(sh_lo, SR, 5000, 11000) - kit.band_db(nz, SR, 5000, 11000)) + " dB",
         "-12.0 dB +/- 2", near(kit.band_db(sh_lo, SR, 5000, 11000) - kit.band_db(nz, SR, 5000, 11000), -12.0, 2.0))
    eq = kit.apply_op("eq3", nz, SR, {"low_db": 4.0})
    band = (90, 135)
    lowd = kit.band_db(eq, SR, *band) - kit.band_db(nz, SR, *band)
    gate("eq3(low +4 at 110 Hz): the chest band answers", sg(lowd) + " dB at 90-135 Hz",
         "+4.0 dB +/- 2 (broadband source, narrow probe)", near(lowd, 4.0, 2.0))
    pk = kit.apply_op("eq_peak", nz, SR, {"fc": 1000.0, "gain_db": -6.0, "q": 4.0})
    dip = kit.band_db(pk, SR, 900, 1100) - kit.band_db(nz, SR, 900, 1100)
    far = kit.band_db(pk, SR, 200, 400) - kit.band_db(nz, SR, 200, 400)
    gate("eq_peak: narrow dip is narrow", "in %s dB, 200-400 Hz %s dB" % (sg(dip), sg(far)),
         "dip -6 +/- 2 dB, far band within 1.5 dB", near(dip, -6.0, 2.0) and abs(far) <= 1.5)
    extreme = kit.eq3(kit.eq3(nz, SR, 24.0, 12.0, 24.0), SR, -24.0, 0.0, -24.0)
    gate("stability: extreme EQ chain (the NaN law)", "finite=%s peak %s dBFS" % (
        np.isfinite(extreme).all(), f(kit.peak_dbfs(extreme), 1)),
         "all finite", bool(np.isfinite(extreme).all()))
# ------------------------------------------------------------------ space
def gates_space():
    imp = clicks([0.0], 2.5, level=0.9, f=2500.0)
    for secs in (0.25, 0.50, 0.80):
        y = kit.reverb_schroeder(imp, SR, seconds=secs, wet=1.0, damping=0.45)
        r, full = kit.rt60(y, SR)
        gate("reverb: RT60 measured off an impulse (seconds=%s)" % f(secs, 2),
             "%s s%s" % (f(r), "" if full else " (clip ended)"),
             "%s s x 0.45 .. 1.4" % f(secs, 2), 0.45 * secs <= r <= 1.4 * secs)
    dry = kit.reverb_schroeder(imp, SR, seconds=0.5, wet=0.0)
    wet30 = kit.reverb_schroeder(imp, SR, seconds=0.5, wet=0.30)
    tail_a = 20 * math.log10(rms_at(dry, 0.30, 0.60) + 1e-12)
    tail_b = 20 * math.log10(rms_at(wet30, 0.30, 0.60) + 1e-12)
    gate("reverb: a wet send puts energy after the source", sg(tail_b - tail_a) + " dB",
         ">= +8 dB of tail at wet 0.30", tail_b - tail_a >= 8.0)
    conv = kit.reverb_conv(imp, SR, wet=0.35)
    conv2 = kit.reverb_conv(imp, SR, wet=0.35)
    tail_c = 20 * math.log10(rms_at(conv, 0.30, 0.60) + 1e-12)
    gate("reverb_conv: procedural IR gives a tail, deterministically",
         "tail %s dB, max diff %s" % (f(tail_c, 1), f(float(np.abs(conv - conv2).max()), 9)),
         "tail >= +8 dB and bit-identical twice", tail_c - tail_a >= 8.0 and float(np.abs(conv - conv2).max()) == 0.0)
    gate("reverb_conv: length preserved", "%d frames" % conv.shape[-1],
         "%d (same as input)" % imp.shape[-1], conv.shape[-1] == imp.shape[-1])
    dl = kit.delay(imp, SR, time_s=0.25, feedback=0.35, mix=0.30, taps=4)
    direct = rms_at(dl, 0.0, 0.02)
    t1 = 20 * math.log10(rms_at(dl, 0.25, 0.27) / direct)
    t2 = 20 * math.log10(rms_at(dl, 0.50, 0.52) / direct)
    want1 = 20 * math.log10(0.30 * 0.35)
    gate("delay: echo lands exactly at time_s, at the asked level",
         "echo1 %s dB at 0.25 s, echo2 %s dB at 0.50 s" % (sg(t1), sg(t2)),
         "echo1 %s dB +/- 1.5, echo2 >= 15 dB down" % (sg(want1), ),
         near(t1, want1, 1.5) and t2 <= -15.0)
    nz = noise(0.45, 41, 0.30)
    hf = lambda d: kit.band_db(kit.muffle(nz, SR, distance_m=d), SR, 4000, 10000)
    h0, h3, h9 = hf(0.0), hf(3.0), hf(9.0)
    gate("muffle: HF falls with distance (the air law)",
         "0m %s / 3m %s / 9m %s dB" % (f(h0, 1), f(h3, 1), f(h9, 1)),
         "0->3m >= 4 dB, 9m no brighter than 3m, 9m HF below -100 dBFS",
         h0 - h3 >= 4.0 and h9 <= h3 + 0.5 and h9 <= -100.0)
    l0 = kit.lufs(nz, SR)
    l3 = kit.lufs(kit.muffle(nz, SR, distance_m=3.0), SR)
    l9 = kit.lufs(kit.muffle(nz, SR, distance_m=9.0), SR)
    gate("muffle: level falls with distance (inverse-ish law)",
         "0m %s / 3m %s / 9m %s LUFS" % (f(l0, 1), f(l3, 1), f(l9, 1)),
         "monotone, each step >= 1.5 dB", l0 - l3 >= 1.5 and l3 - l9 >= 1.5)
    burst = tone(0.08, 120.0, 3, 1.0, 0.9)          # band-limited: no pre-ring
    pd = kit.muffle(burst, SR, distance_m=1.0, pre_delay_ms=18.0)
    gate("muffle: pre_delay puts the sound at a place",
         "onset %s ms (unmuffled %s ms)" % (f(onset_ms(pd), 1), f(onset_ms(burst), 1)),
         "18 ms +/- 4", near(onset_ms(pd), 18.0, 4.0))


# ------------------------------------------------------------------ room simulation
# The room presets stand on three laws, so each is gated on published numbers:
# the ISO 9613-1 air-absorption table, Sabine's geometry law, and the RT60
# measured off the impulse the kit generates. A room preset is a row of physics
# (see kit.ROOMS), so the verifier can and does check it.
ISO_AIR = [
    # (t_c, rh, p_kPa, f Hz, dB/km, label) - the reference table that ships with
    # the ISO 9613-1 / Bass 1995 implementation kit.air_alpha is ported from.
    (20, 50, 101.325, 100, 0.294, "20C/50% 100 Hz"),
    (20, 50, 101.325, 1000, 4.66, "20C/50% 1 kHz"),
    (20, 50, 101.325, 10000, 158.8, "20C/50% 10 kHz"),
    (20, 50, 101.325, 100000, 3280.0, "20C/50% 100 kHz"),
    (20, 70, 101.325, 1000, 4.98, "humid 1 kHz"),
    (20, 70, 101.325, 10000, 117.5, "humid 10 kHz"),
    (0, 50, 101.325, 1000, 6.83, "cold 1 kHz"),
    (0, 50, 101.325, 10000, 172.1, "cold 10 kHz"),
    (30, 80, 101.325, 1000, 7.41, "hot/humid 1 kHz"),
    (30, 80, 101.325, 10000, 80.7, "hot/humid 10 kHz"),
    (20, 50, 80.0, 1000, 4.62, "low pressure 1 kHz"),
    (20, 5, 101.325, 1000, 26.51, "very dry 1 kHz"),
    (20, 5, 101.325, 4000, 64.48, "very dry 4 kHz"),
    (-20, 50, 101.325, 1000, 9.14, "very cold 1 kHz"),
]


def _strip(name, sr=SR):
    """The IR with the direct path and the early-reflection window removed, for
    a clean RT60 read (see kit.room_report for why)."""
    r = kit.ROOMS[name]
    ir = kit.to_mono(kit.room_ir(name, sr))
    k = int(round((r["pre_delay_ms"] + r["er_taps"][-1][0] + 5.0) / 1000.0 * sr))
    return ir[k:]


def gates_rooms():
    import hashlib
    # ---- the air law (every room preset and every distance lever rides on it)
    worst, wl = 0.0, ""
    for t_c, rh, p, fq, want, label in ISO_AIR:
        got = kit.air_alpha(fq, t_c, rh, p) * 1000.0
        rel = abs(got - want) / want
        if rel > worst:
            worst, wl = rel, label
    gate("air law: ISO 9613-1 / Bass 1995 reproduces the published table (14 rows)",
         "worst %s: %s%% off; 1 kHz 20C/50%% = %s dB/km (want 4.66)" %
         (wl, f(100 * worst, 2), f(kit.air_alpha(1000.0, 20, 50) * 1000, 2)),
         "every row within 1 %", worst <= 0.01)
    gate("air law: dry air absorbs more at 1 kHz than damp air (the N2 peak)",
         "5%% RH %s dB/km vs 50%% %s dB/km" % (f(kit.air_alpha(1000.0, 20, 5) * 1000, 1),
                                               f(kit.air_alpha(1000.0, 20, 50) * 1000, 1)),
         ">= 4x", kit.air_alpha(1000.0, 20, 5) > 4.0 * kit.air_alpha(1000.0, 20, 50))
    src = kit.apply_gen("synth_noise_sweep", SR, {"seconds": 1.0, "f0": 100.0, "f1": 16000.0})
    dist = (1.0, 2.0, 4.0, 8.0, 16.0)
    pk = [kit.peak_dbfs(kit.air_absorb(src, SR, d)) for d in dist]
    drops = [pk[i] - pk[i + 1] for i in range(len(dist) - 1)]
    gate("air law: 1/r spreading, 6 dB per doubling of distance",
         "falls %s dB per doubling (2/4/8/16 m)" % ", ".join(f(d, 2) for d in drops),
         "5.8 .. 8.5 dB each", all(5.8 <= d <= 8.5 for d in drops))
    hf = [kit.band_db(kit.air_absorb(src, SR, d), SR, 4000, 10000) for d in (1.0, 20.0, 100.0)]
    gate("air law: 4-10 kHz is gone long before the low end",
         "HF %s -> %s dB (1 m -> 100 m)" % (f(hf[0], 1), f(hf[2], 1)),
         ">= 25 dB lost", hf[0] - hf[2] >= 25.0)
    ratio = [kit.band_db(kit.air_absorb(src, SR, d), SR, 100, 300) -
             kit.band_db(kit.air_absorb(src, SR, d), SR, 4000, 10000)
             for d in (8.0, 20.0, 100.0, 2000.0)]
    gate("air law: the low-to-HF ratio rises with distance (why a far shout is a rumble)",
         "lo-hf %s -> %s dB (8 m -> 2 km), +5 dB by 100 m" % (f(ratio[0], 1), f(ratio[3], 1)),
         "monotone, and >= 5 dB up by 100 m",
         all(ratio[i] <= ratio[i + 1] + 0.5 for i in range(3)) and ratio[2] - ratio[0] >= 5.0)
    cen = [kit.centroid(kit.air_absorb(src, SR, d), SR) for d in (1.0, 20.0, 100.0)]
    gate("air law: and the centroid walks down", "centroid %s / %s / %s Hz" %
         (f(cen[0], 0), f(cen[1], 0), f(cen[2], 0)), "each step >= 300 Hz",
         cen[0] - cen[1] >= 300.0 and cen[1] - cen[2] >= 300.0)
    far = kit.air_absorb(src, SR, 2000.0)
    gate("air law: kilometres of air stay finite and near-silent (the clamp works)",
         "peak %s dBFS, centroid %s Hz, finite %s" % (f(kit.peak_dbfs(far), 1),
                                                       f(kit.centroid(far, SR), 0),
                                                       bool(np.isfinite(far).all())),
         "peak <= -60 dBFS, finite, centroid <= 6 kHz",
         bool(np.isfinite(far).all()) and kit.peak_dbfs(far) <= -60.0 and kit.centroid(far, SR) <= 6000.0)
    bare = kit.air_absorb(src, SR, 100.0, spreading=False)
    gate("air law: spreading off leaves only the air's own HF loss",
         "peak %s dBFS vs raw %s" % (f(kit.peak_dbfs(bare), 1), f(kit.peak_dbfs(src), 1)),
         "within 10 dB of raw", abs(kit.peak_dbfs(bare) - kit.peak_dbfs(src)) <= 10.0)
    ha = [hashlib.sha256(kit.air_absorb(src, SR, 33.0).tobytes()).hexdigest() for _ in range(2)]
    gate("air law: deterministic", ha[0][:16], "byte-identical twice", ha[0] == ha[1])
    # ---- Sabine: geometry + material
    stone = [("stone_brick", 80.0)]
    crowded = [("stone_brick", 50.0), ("crowd", 30.0)]
    dry_a = kit.sabine_rt60(48.0, stone)[500.0]
    crowd_a = kit.sabine_rt60(48.0, crowded)[500.0]
    gate("sabine: a room full of bodies shortens the tail",
         "stone %s s -> stone+crowd %s s" % (f(dry_a, 2), f(crowd_a, 2)), ">= 4x shorter",
         dry_a / crowd_a >= 4.0)
    gate("sabine: ten times the volume at the same absorption rings ten times longer",
         "%s s -> %s s" % (f(dry_a, 2), f(kit.sabine_rt60(480.0, stone)[500.0], 2)),
         "6 .. 12x", 6.0 <= kit.sabine_rt60(480.0, stone)[500.0] / dry_a <= 12.0)
    corr = [("stone_brick", 44.4), ("stone_rough", 13.2), ("stone_brick", 13.2)]
    sealed = kit.sabine_rt60(36.96, corr)[500.0]
    opend = kit.sabine_rt60(36.96, corr + [("opening", 1.5)])[500.0]
    gate("sabine: one open doorway (alpha 1) is the biggest absorber in a dungeon",
         "sealed %s s -> with a 1.5 m2 door %s s" % (f(sealed, 2), f(opend, 2)),
         ">= 1.3x shorter", sealed / opend >= 1.3)
    hall = kit.sabine_rt60(1512.0, [("stone_brick", 420.0), ("stone_rough", 216.0),
                                    ("wood_deck", 216.0)])
    gate("sabine: in a big stone volume HF decays faster than LF (air + timber)",
         "125 Hz %s s, 4 kHz %s s" % (f(hall[125.0], 2), f(hall[4000.0], 2)),
         "4k <= 0.8 x 125 Hz", hall[4000.0] <= 0.8 * hall[125.0])
    gate("sabine: outdoors has no room at all (volume 0 = no preset tail)",
        "%r" % (kit.sabine_rt60(0.0, stone),), "empty dict",
        kit.sabine_rt60(0.0, stone) == {})
    # ---- the generated impulses
    hh = [hashlib.sha256(b"".join(np.ascontiguousarray(kit.room_ir(n, SR)).tobytes()
                                  for n in sorted(kit.ROOMS))).hexdigest() for _ in range(2)]
    gate("room IRs: deterministic (all %d rooms, hashed)" % len(kit.ROOMS), hh[0][:16],
         "byte-identical twice", hh[0] == hh[1])
    for name in sorted(kit.ROOMS):
        rep = kit.room_report(name, SR)
        preset = rep["preset_rt60_s"]["mid"]
        meas = rep["measured_rt60_s"]
        if preset <= 0.0:
            gate("room %-11s: outdoors, so NO tail" % name,
                 "rt60 %s s, complete %s" % (f(meas, 2), rep["measured_rt60_complete"]),
                 "< 0.5 s and not complete", meas < 0.5 and not rep["measured_rt60_complete"])
        else:
            gate("room %-11s: RT60 measured off the impulse hits the preset" % name,
                 "%s s vs preset %s s (ratio %s)" % (f(meas, 2), f(preset, 2), f(meas / preset, 2)),
                 "ratio 0.85 .. 1.30", 0.85 <= meas / preset <= 1.30)
        if preset > 0.0:
            tail = _strip(name)
            rl, _ = kit.rt60(kit.lowpass(tail, SR, 300.0, order=2), SR)
            rh, _ = kit.rt60(kit.highpass(tail, SR, 3000.0, order=2), SR)
            gate("room %-11s: the HF tail is shorter than the LF tail" % name,
                 "hi %s s / lo %s s = %s" % (f(rh, 2), f(rl, 2), f(rh / max(rl, 1e-6), 2)),
                 "<= 0.85", rh <= 0.85 * rl)
        r = kit.ROOMS[name]
        ir = kit.to_mono(kit.room_ir(name, SR))
        tap = int(round((r["pre_delay_ms"] + r["er_taps"][0][0]) / 1000.0 * SR))
        local = tap < len(ir) and float(abs(ir[tap])) >= float(np.abs(ir[tap - 3:tap + 4]).max()) - 1e-12
        gate("room %-11s: the first early reflection lands at 2d/c" % name,
             "tap at %s ms (sample %d), local max %s" %
             (f(rep["first_er_ms"], 1), tap, local), "local peak at the tap", local)
        frac = rep["energy_direct"] + rep["energy_er"] + rep["energy_tail"]
        gate("room %-11s: the energy split direct/ER/tail accounts for the impulse" % name,
             "%s + %s + %s = %s" % (f(rep["energy_direct"], 3), f(rep["energy_er"], 3),
                                    f(rep["energy_tail"], 3), f(frac, 3)),
             "sum within 0.02 of 1.000", abs(frac - 1.0) <= 0.02)
        if r["volume_m3"] > 0.0:
            sab = rep["sabine_rt60_s"].get("500", 0.0)
            gate("room %-11s: Sabine (sealed, empty, diffuse) is not below the preset" % name,
                 "sabine %s s vs preset %s s" % (f(sab, 2), f(preset, 2)),
                 "sabine >= preset", sab >= preset)
        y2 = np.atleast_2d(kit.apply_room(kit.apply_gen("synth_thump", SR, {"seconds": 0.3}),
                                          SR, name=name))
        ym = np.atleast_2d(kit.apply_room(kit.apply_gen("synth_thump", SR, {"seconds": 0.3}),
                                          SR, name=name, stereo=False))
        # measured on the STEREO render: a mono round-trip erases the decorrelation
        # (that is exactly how this gate first read 0.0000 on every room)
        ratio = 0.0
        if y2.shape[0] > 1:
            mid = float((((y2[0] + y2[1]) * 0.5) ** 2).sum())
            side = float((((y2[0] - y2[1]) * 0.5) ** 2).sum())
            ratio = side / max(mid, 1e-12)
        gate("room %-11s: stereo out is decorrelated, mono out is one channel" % name,
             "side/mid %s, stereo ch %d, mono ch %d" % (f(ratio, 4), int(y2.shape[0]),
                                                        int(ym.shape[0])),
             "side/mid >= 0.02 when width>0, mono = 1 ch",
             (ratio >= 0.02 if r["width"] > 0 else True) and int(ym.shape[0]) == 1)
        gate("room %-11s: a wet room send does not clip the asset" % name,
             "peak %s dBFS, finite %s" % (f(kit.peak_dbfs(y2), 1), bool(np.isfinite(y2).all())),
             "peak <= 6 dBFS, finite", bool(np.isfinite(y2).all()) and kit.peak_dbfs(y2) <= 6.0)
    # ---- apply_room behaviour
    click = kit.apply_gen("synth_click", SR, {"seconds": 0.05, "f": 2000.0})
    passthru = kit.apply_room(click, SR, name="cave", wet=0.0, air=False, stereo=False)
    gate("apply_room: wet 0 (no air, mono IR) is a bit-exact passthrough",
         "max delta %s" % f(float(np.abs(kit.to_mono(passthru) - click).max()), 9),
         "exactly 0.0", float(np.abs(kit.to_mono(passthru) - click).max()) == 0.0)
    gate("apply_room: length is preserved (the tail lives inside the window)",
         "%d in, %d out" % (click.shape[-1], kit.apply_room(click, SR, name="cave").shape[-1]),
         "equal", click.shape[-1] == kit.apply_room(click, SR, name="cave").shape[-1])
    ladder = [kit.apply_room(kit.apply_gen("synth_noise_sweep", SR, {"seconds": 0.6}), SR,
                             name="cave", distance_m=d) for d in (0.0, 4.0, 12.0, 24.0)]
    lc = [kit.centroid(y, SR) for y in ladder]
    ll = [kit.lufs(y, SR) for y in ladder]
    gate("room distance: further away in the same room = duller, in 60 Hz steps",
         "centroid %s" % " / ".join(f(c, 0) for c in lc), "each step >= 60 Hz lower",
         all(lc[i] - lc[i + 1] >= 60.0 for i in range(3)))
    gate("room distance: and quieter (the same room, further down it)",
         "LUFS %s" % " / ".join(f(v, 1) for v in ll), "each step >= 1.5 dB",
         all(ll[i] - ll[i + 1] >= 1.5 for i in range(3)))
    rep = kit.room_report("hallway", SR)
    gate("room_report: the door's room probe returns the room as numbers",
         "keys %d, preset mid %s s, measured %s s, first ER %s ms" %
         (len(rep), f(rep["preset_rt60_s"]["mid"], 2), f(rep["measured_rt60_s"], 2),
          f(rep["first_er_ms"], 1)),
         ">= 18 keys with the RT60 pair and the ER time",
         len(rep) >= 18 and rep["measured_rt60_s"] > 0.0 and rep["first_er_ms"] > 0.0)
    gate("room_report: RT60 read off the whole impulse is the pessimistic one (documented)",
         "tail %s s vs whole %s s" % (f(rep["measured_rt60_s"], 2), f(rep["measured_rt60_full_s"], 2)),
         "whole < tail (the direct tap sets the 60 dB reference)",
         rep["measured_rt60_full_s"] < rep["measured_rt60_s"])
    try:
        kit.room_ir({"title": "bad row"})
        raised = ""
    except ValueError as exc:
        raised = str(exc)
    gate("custom room: a partial row is refused, naming what is missing", raised[:46],
         "ValueError naming rt60", "rt60" in raised)
    custom = {"title": "tiny cell", "volume_m3": 12.0, "surfaces": [("stone_brick", 46.0)],
              "rt60": (0.3, 0.25, 0.18), "pre_delay_ms": 2.0,
              "er_taps": [(5.8, -6.0), (11.6, -9.0)], "er_hf_fc": 8000.0,
              "er_level_db": -14.0, "reverb_level_db": -22.0, "wet": 0.22, "width": 80.0,
              "air": (14.0, 60.0), "lufs": -16.0, "eq": (0.0, 0.0, 0.0), "notes": ""}
    y = kit.apply_room(click, SR, name=custom)
    gate("custom room: the door can send a room as a row of numbers",
         "finite %s, peak %s dBFS, len %d" % (bool(np.isfinite(y).all()),
                                              f(kit.peak_dbfs(y), 1), y.shape[-1]),
         "finite, < 6 dBFS, same length",
         bool(np.isfinite(y).all()) and kit.peak_dbfs(y) < 6.0 and y.shape[-1] == click.shape[-1])


# ------------------------------------------------------------------ automation
# The ask, in the owner's words: "pass a sound file and a percentage time series
# of values that are transitioned between, to perform an operation on the sound"
# - most commonly a fade in/out, "but also all sorts of manipulations". That is
# the automation lane: keyframes over time, interpolated to every sample, riding
# ONE lever. Every gate here is a LAW the lane was calibrated on (2026-12-03),
# measured on a FLAT noise source for the filter levers (a band level then
# follows the cutoff) and on an 110 Hz harmonic stack for pitch and rate.
#
# The pitch/rate gates encode the two-pass law proven by probe, because it is
# the part a future machine cannot guess: the read-out indexes its curve by
# OUTPUT sample (the source-index law is 2.3 st off in mid-sweep), and pass 1
# (the WSOLA head) must not move the pitch at all - measured flat to 0.05 st
# through a -5..+5 st sweep. And kit._f0_frame answers ~1215 Hz (its own 1200 Hz
# ceiling) on a frame that is not periodic: that number is a FAILED measurement
# here, never a pitch.
def _auto_rms(x, t0, t1, sr=SR):
    """RMS dBFS of a time window (mono)."""
    m = kit.to_mono(np.asarray(x, "float64"))
    seg = m[int(t0 * sr):int(t1 * sr)]
    return 20.0 * math.log10(float(np.sqrt((seg ** 2).mean())) + 1e-12)


def _auto_f0(x, t0, t1, sr=SR):
    """f0 as the median of 2048-sample probes over a window; 0.0 when the probe
    did not get a pitch (needs 3 usable frames, and rejects the 1200 Hz ceiling
    answer and periods a 2048-sample frame cannot resolve)."""
    m = kit.to_mono(np.asarray(x, "float64"))
    a, b = int(t0 * sr), int(t1 * sr)
    vals = [kit._f0_frame(m[s:s + 2048], sr) for s in range(a, max(a + 1, b - 2048), 512)]
    vals = [v for v in vals if 25.0 < v < 1150.0]
    return float(np.median(vals)) if len(vals) >= 3 else 0.0


def _auto_st(y, base=110.0, nw=8, span=0.10, sr=SR):
    """Pitch in semitones re: `base` at the centres of nw equal windows of the
    output; None where the probe failed. Windows are narrow on purpose: on a
    sweep a wide window averages a slope."""
    m = len(y)
    span = max(float(span), 3072.0 / sr)        # 3 usable 2048 frames, or every window reads 0
    out = []
    for i in range(nw):
        c = int(m * (i + 0.5) / nw)
        t0 = max(0.0, min((c - 0.5 * span * sr) / sr, (m - span * sr) / sr))
        v = _auto_f0(y, t0, t0 + span, sr)
        out.append(12.0 * math.log2(v / base) if v > 0.0 else None)
    return out


def _auto_class(vals, octaves=1):
    """Distance to the source's PITCH CLASS. The WSOLA head preserves the note,
    and a frame the autocorrelation cannot resolve reads an octave off, so the
    head is judged mod 12 st - the harmonic content is what must be preserved."""
    return [min(abs(v - 12.0 * k) for k in range(-octaves, octaves + 1)) for v in vals]


def _auto_pred(y, curve, n, nw=8, base=110.0):
    """The law: pitch at final output sample j is curve[j] (the OUTPUT index),
    so the window centres read the curve at centre * len(y) / n."""
    return [12.0 * math.log2(float(np.interp(((i + 0.5) / nw) * len(y),
                                            np.arange(n, dtype="float64"), curve)))
            for i in range(nw)]


def _auto_len_law(curve, n):
    """The read-out's own length law: it stops where the CUMULATIVE stride runs
    out of source, so len = the x with integral(stride) = n (not n / mean)."""
    pos = np.cumsum(np.asarray(curve, "float64"))
    k = int(np.argmax(pos >= n - 1.0))
    return k if pos[-1] >= n - 1.0 else len(pos)


def gates_automation():
    import hashlib
    src = noise(2.0, 3, 0.30)
    flat = noise(2.0, 21, 0.30)          # flat spectrum: a band level follows the cutoff
    mono = noise(2.0, 9, 0.30)
    st_in = np.stack([noise(2.0, 9, 0.30), noise(2.0, 11, 0.30)]).astype("float32")
    hh = tone(1.0, 110.0, 8, 1.0, 0.35)  # pitch/rate source: 110 Hz stack, no AM
    levers = [("gain", {"values": "0,100,0"}), ("gain_db", {"values": "-12,0"}),
              ("pan", {"values": "0,100,0"}), ("width", {"values": "0,100,0"}),
              ("fc", {"values": "100,0"}), ("hpf", {"values": "100,0"}),
              ("tilt_db", {"values": "0,100"}),
              ("wet", {"values": "0,100", "op": "chorus"}),
              ("pitch_st", {"values": "-5,5", "unit": "value"}),
              ("rate", {"values": "100,0"})]

    # ---- registry, the shape law, the cost of a preview
    gate("automation: registered as an op, sr-aware, documented",
         "in OPS %s, in SR_OPS %s, doc names the series %s"
         % ("automation" in kit.OPS, "automation" in kit.SR_OPS, "keyframes" in kit.OPS["automation"][1]),
         "in OPS and SR_OPS, docstring names keyframes",
         "automation" in kit.OPS and "automation" in kit.SR_OPS
         and "keyframes" in kit.OPS["automation"][1])
    gate("automation: every lever has a floor, a top, a neutral, a fade verdict",
         "%d levers, %d neutral, %d fadeable, %d curves"
         % (len(kit.AUTOMAP), len(kit.AUTO_NEUTRAL), len(kit.FADE_PARAMS), len(kit.CURVE_SHAPES)),
         "lever set == neutral set, floor < top, fades on a subset",
         set(kit.AUTOMAP) == set(kit.AUTO_NEUTRAL)
         and all(v[1] > v[0] for v in kit.AUTOMAP.values())
         and set(kit.FADE_PARAMS) <= set(kit.AUTOMAP) and len(kit.CURVE_SHAPES) >= 5)
    bad, worst_cost, worst_lev = [], 0.0, ""
    for param, kw in levers:
        x = st_in if param == "width" else mono
        t_run = time.time()
        y = kit.automation(x, SR, param=param, **kw)
        dt = time.time() - t_run
        if dt > worst_cost:
            worst_cost, worst_lev = dt, param
        z = np.atleast_2d(np.asarray(x))
        ch, ln = int(np.atleast_2d(y).shape[0]), int(np.atleast_2d(y).shape[-1])
        want_ch = 2 if param in ("pan", "width") else 1
        tol = 0.0
        if param == "rate":
            want_ln = _auto_len_law(kit.automation_curve(values=kw["values"], n=z.shape[-1],
                                                         sr=SR, param="rate")[0], z.shape[-1])
        elif param == "pitch_st":
            # the two-pass decoupling (stretch by P, read out at P) consumes whole
            # samples at both ends: measured 0.9935 .. 1.0080 of the input, exact
            # (1.0000) for every other lever, so length is preserved to 1.5 %
            want_ln, tol = z.shape[-1], 0.015 * z.shape[-1]
        else:
            want_ln = z.shape[-1]
        if not (np.isfinite(y).all() and y.dtype == np.float32 and ch == want_ch
                and abs(ln - want_ln) <= tol):
            bad.append("%s: %s %dch len %d want %d" % (param, y.dtype, ch, ln, want_ln))
    gate("automation: all %d levers render finite float32 of the declared shape" % len(levers),
         "10 levers finite float32, channels and length per law" if not bad else "; ".join(bad),
         "finite, float32, length per the lever's own law", not bad)
    gate("automation: cheap enough to preview (worst lever on 2 s of audio)",
         "%s s on the %s lever" % (f(worst_cost, 3), worst_lev), "<= 0.5 s", worst_cost <= 0.5)

    # ---- the percent law: the ask is a PERCENTAGE time series
    half = kit.automation(src, SR, values="50")
    frac = kit.automation(src, SR, values="0.5", unit="fraction")
    gate("percent law: 50 % on gain is 6.02 dB below the source (0..100 IS the lever)",
         "%s dB vs source %s dB (delta %s dB)"
         % (f(kit.rms_dbfs(half), 2), f(kit.rms_dbfs(src), 2),
            f(kit.rms_dbfs(half) - kit.rms_dbfs(src), 2)),
         "-6.02 +/- 0.05 dB", abs(kit.rms_dbfs(half) - kit.rms_dbfs(src) + 6.02) <= 0.05)
    gate("percent law: unit=fraction 0.5 is the same lane, bit-exact",
         "bit-identical %s (level %s dB)" % (bool(np.array_equal(half, frac)),
                                             f(kit.rms_dbfs(frac), 2)),
         "identical bytes", bool(np.array_equal(half, frac)))
    db12 = kit.automation(src, SR, values="-12", unit="value", param="gain_db")
    gate("percent law: unit=value is the lever's own unit (-12 dB means -12 dB)",
         "%s dB vs source %s dB (delta %s dB)" % (f(kit.rms_dbfs(db12), 2), f(kit.rms_dbfs(src), 2),
                                                  f(kit.rms_dbfs(db12) - kit.rms_dbfs(src), 2)),
         "-12.00 +/- 0.05 dB", abs(kit.rms_dbfs(db12) - kit.rms_dbfs(src) + 12.0) <= 0.05)
    floors = {p: float(kit.automation_curve(values="0", n=SR, sr=SR, param=p)[0][0])
              for p in sorted(kit.AUTOMAP)}
    want_floor = {"gain": 0.0, "gain_db": -60.0, "pan": -1.0, "width": 0.0, "fc": 60.0,
                  "hpf": 60.0, "tilt_db": -24.0, "wet": 0.0, "pitch_st": -12.0, "rate": 0.5}
    gate("percent law: 0 % is the lever's OFF value (gain 0, fc 60 Hz, wet 0, pan centre)",
         ", ".join("%s %s" % (k, f(floors[k], 1)) for k in ("gain", "fc", "wet", "pan", "tilt_db")),
         "every lever at its declared floor",
         all(abs(floors[k] - want_floor[k]) < 1e-9 for k in want_floor))
    v_fc, _u_fc, _i_fc = kit.automation_curve(values="100,60,40,20,0", n=5 * SR, sr=SR, param="fc")
    got_fc = [float(v_fc[min(int(round(i * 0.25 * 5 * SR)), 5 * SR - 1)]) for i in range(5)]
    want_fc = [60.0 * (16000.0 / 60.0) ** (p / 100.0) for p in (100, 60, 40, 20, 0)]
    gate("percent law: a log lever maps the percentage onto the LOG of its range",
         "%s Hz (log law %s)" % (" ".join(f(a, 0) for a in got_fc), " ".join(f(a, 0) for a in want_fc)),
         "the log law at every keyframe, monotone",
         all(abs(a - b) <= 0.005 * b for a, b in zip(got_fc, want_fc))
         and all(got_fc[i] > got_fc[i + 1] for i in range(4)))
    cust = [kit.centroid(kit.automation(flat, SR, values=p, param="fc", lo=200.0, hi=8000.0), SR)
            for p in ("0", "100")]
    gate("percent law: lo/hi redefine what 100 % means (fc over 200..8000 Hz)",
         "centroid %s -> %s Hz" % (f(cust[0], 0), f(cust[1], 0)),
         "0 % under 150 Hz, 100 % over 3 kHz", cust[0] < 150.0 and cust[1] > 3000.0)

    # ---- keyframe forms: the door sends JSON, the CLI sends text, both land on one lane
    forms = [kit.automation(src, SR, values="0,100,0", times="0,0.5,1"),
             kit.automation(src, SR, values="0,100,0", times="0,1,2", time_unit="s"),
             kit.automation(src, SR, values="0,100,0", times="0,1000,2000", time_unit="ms"),
             kit.automation(src, SR, keyframes="0,0,1,100,2,0", time_unit="s"),
             kit.automation(src, SR, keyframes=[[0, 0], [1, 100], [2, 0]], time_unit="s")]
    same = all(bool(np.array_equal(forms[0], y)) for y in forms[1:])
    gate("keyframes: values+times (frac/s/ms), flat pairs, nested pairs are one lane",
         "bit-identical %s across %d forms" % (same, len(forms) + 1), "all six bit-exact", same)
    pct_times = kit.automation(src, SR, values="0,100,0", times="0,50,100")
    gate("keyframes: a times series that runs past 1.5 reads as percent (0,50,100 = 0,.5,1)",
         "bit-identical to the frac form %s" % bool(np.array_equal(forms[0], pct_times)),
         "the same lane", bool(np.array_equal(forms[0], pct_times)))
    hold = kit.automation_curve(values="0,100", times="0,0.5", n=SR, sr=SR)[0]
    gate("keyframes: a curve that ends early HOLDS its last value (it does not restart)",
         "last value %s, second half all 1.0: %s" % (f(float(hold[-1]), 3),
                                                      bool(np.all(hold[SR // 2:] == 1.0))),
         "holds 1.0 to the end",
         float(hold[-1]) == 1.0 and bool(np.all(hold[SR // 2:] == 1.0)))
    dup = kit.automation_curve(keyframes="0,0,0,100", n=SR, sr=SR)[0]
    gate("keyframes: two keyframes at one instant - the later one wins",
         "v[0] = %s" % f(float(dup[0]), 3), "1.0", abs(float(dup[0]) - 1.0) < 1e-9)
    one = kit.automation_curve(values="50", n=SR, sr=SR)[0]
    gate("keyframes: one value holds the whole file (values=50 is a constant half level)",
         "min %s, max %s" % (f(float(one.min()), 4), f(float(one.max()), 4)),
         "flat 0.5", abs(float(one.min()) - 0.5) < 1e-9 and abs(float(one.max()) - 0.5) < 1e-9)
    fade4 = kit.automation(src, SR, values="0,100,100,0")
    gate("keyframes: an evenly spaced grid ends AT the file's end (the percent-sniff bug)",
         "mid %s dB (source %s), last 20 ms %s dB"
         % (f(_auto_rms(fade4, 0.99, 1.01), 1), f(_auto_rms(src, 0.99, 1.01), 1),
            f(_auto_rms(fade4, 1.98, 2.0), 1)),
         "middle at source level, the end gone (>= 30 dB down)",
         abs(_auto_rms(fade4, 0.99, 1.01) - _auto_rms(src, 0.99, 1.01)) <= 1.0
         and _auto_rms(fade4, 1.98, 2.0) <= _auto_rms(src, 1.98, 2.0) - 30.0)

    # ---- fades: the common case, gated as the special case of the lane that it is
    pairs = [(0.05, 0.25), (0.2, 0.4), (0.0, 0.3), (0.33, 0.0)]
    exact = all(bool(np.array_equal(kit.automation(src, SR, fade_in_s=a, fade_out_s=b,
                                                   curve="equal_power"),
                                    kit.fade(src, SR, in_s=a, out_s=b, shape="equal_power")))
                for a, b in pairs)
    gate("fades: the lane at curve=equal_power is BIT-EXACT kit.fade (one law, two doors)",
         "bit-exact %s over %d in/out pairs" % (exact, len(pairs)), "identical bytes", exact)
    fade_lin = kit.automation(src, SR, fade_in_s=0.2, fade_out_s=0.4)
    gate("fades: the first and last samples are exactly silent",
         "first %s, last %s" % (float(fade_lin[0]), float(fade_lin[-1])),
         "0.0 at both ends", float(fade_lin[0]) == 0.0 and float(fade_lin[-1]) == 0.0)
    early, onset = [], []
    for shape in kit.CURVE_SHAPES:
        y = kit.automation(src, SR, fade_in_s=0.2, fade_out_s=0.4, curve=shape)
        k = int(0.2 * SR)
        env = np.abs(y[:k: max(1, k // 8)])
        early.append(float(np.sqrt((env[:3] ** 2).mean()) /
                           (np.sqrt((env[-3:] ** 2).mean()) + 1e-12)))
        onset.append(1000.0 * int(np.flatnonzero(np.abs(y) > 0.2 * np.abs(y).max())[0]) / SR)
    order = ("ease_in", "smooth", "linear", "equal_power", "ease_out")
    in_order = all(s in kit.CURVE_SHAPES for s in order)
    gate("fades: the curve shapes the ramp (ease_in < smooth < linear < eq_power < ease_out)",
         " ".join("%s %s" % (s, f(early[kit.CURVE_SHAPES.index(s)], 3)) for s in order),
         "monotone up in that order",
         in_order and all(early[kit.CURVE_SHAPES.index(s)] < early[kit.CURVE_SHAPES.index(t)]
                          for s, t in zip(order, order[1:])))
    gate("fades: and the onset in the same order (a ramp that starts loud starts early)",
         " ".join("%s %s ms" % (s, f(onset[kit.CURVE_SHAPES.index(s)], 1)) for s in order),
         "monotone down in that order",
         in_order and all(onset[kit.CURVE_SHAPES.index(s)] > onset[kit.CURVE_SHAPES.index(t)]
                          for s, t in zip(order, order[1:])))
    fade_db = kit.automation(src, SR, fade_in_s=0.05, fade_out_s=0.05, param="gain_db")
    gate("fades: on a dB lever the envelope rides dB, not linear amplitude",
         "first %s dB, mid %s dB, last %s dB (source %s)"
         % (f(_auto_rms(fade_db, 0.0, 0.01), 1), f(_auto_rms(fade_db, 1.0, 1.01), 1),
            f(_auto_rms(fade_db, 1.99, 2.0), 1), f(_auto_rms(src, 1.0, 1.01), 1)),
         "deep at both ends (<= -35 dB), source level in the middle",
         _auto_rms(fade_db, 0.0, 0.01) <= -35.0
         and abs(_auto_rms(fade_db, 1.0, 1.01) - _auto_rms(src, 1.0, 1.01)) <= 1.0
         and _auto_rms(fade_db, 1.99, 2.0) <= -35.0)
    clamped = kit.automation(src, SR, values="0,100,0", clamp="0.3,0.8")
    floor_db = _auto_rms(src, 0.0, 0.02) + 20.0 * math.log10(0.3)
    top_db = _auto_rms(src, 0.99, 1.01) + 20.0 * math.log10(0.8)
    gate("clamp: the range bounds the SERIES, exactly (0.3..0.8 of the lever)",
         "start %s dB (law %s), mid %s dB (law %s)"
         % (f(_auto_rms(clamped, 0.0, 0.02), 2), f(floor_db, 2),
            f(_auto_rms(clamped, 0.99, 1.01), 2), f(top_db, 2)),
         "both ends within 0.3 dB of the law",
         abs(_auto_rms(clamped, 0.0, 0.02) - floor_db) <= 0.3
         and abs(_auto_rms(clamped, 0.99, 1.01) - top_db) <= 0.3)
    cf = kit.automation(src, SR, values="0,100,0", clamp="0.3,0.8", fade_in_s=0.2)
    gate("fades: the envelope rides to the lever's floor, so a clamped lane still starts silent",
         "clamped start %s dB, clamped+faded start %s dB"
         % (f(_auto_rms(clamped, 0.0, 0.02), 1), f(_auto_rms(cf, 0.0, 0.01), 1)),
         "the faded start >= 20 dB below the clamp floor",
         _auto_rms(cf, 0.0, 0.01) <= _auto_rms(clamped, 0.0, 0.02) - 20.0)
    str_fade = kit.automation(src, SR, fade_in_s="0.05", fade_out_s="0.25", curve="equal_power")
    gate("fades: a fade length sent as JSON text is the same lane (the door sends strings)",
         "bit-identical to kit.fade %s" % bool(np.array_equal(
             str_fade, kit.fade(src, SR, in_s=0.05, out_s=0.25, shape="equal_power"))),
         "identical bytes",
         bool(np.array_equal(str_fade, kit.fade(src, SR, in_s=0.05, out_s=0.25, shape="equal_power"))))
    gate("fades: a fade never adds clipping to the asset",
         "peak %s dBFS vs source %s dBFS" % (f(kit.peak_dbfs(fade_lin), 2), f(kit.peak_dbfs(src), 2)),
         "<= the source peak", kit.peak_dbfs(fade_lin) <= kit.peak_dbfs(src) + 1e-6)

    # ---- the filter levers, judged on a flat-spectrum source
    ladder = [(p, kit.automation(flat, SR, values=p, param="fc")) for p in
              ("100", "60", "40", "20", "0")]
    cen_l = [kit.centroid(y, SR) for _, y in ladder]
    hf_l = [kit.band_db(y, SR, 4000, 10000) for _, y in ladder]
    gate("fc lever: 100/60/40/20/0 % walks the centroid down to the floor",
         "centroid %s Hz" % " / ".join(f(c, 0) for c in cen_l),
         "each step <= 0.62x, the last under 60 Hz",
         all(cen_l[i] >= 1.6 * cen_l[i + 1] for i in range(4)) and cen_l[-1] < 60.0)
    gate("fc lever: and 4-10 kHz goes to the floor band by band",
         "HF %s dB" % " / ".join(f(v, 1) for v in hf_l),
         "monotone down, the last at <= -170 dB",
         all(hf_l[i] > hf_l[i + 1] for i in range(4)) and hf_l[-1] <= -170.0)
    open_fc = kit.automation(flat, SR, values="100", param="fc")
    gate("fc lever: fc is a LOWPASS cutoff (the regression gate: it shipped as a highpass)",
         "fc 100 %%: 4-10k %s dB, centroid %s Hz" % (f(kit.band_db(open_fc, SR, 4000, 10000), 1),
                                                      f(kit.centroid(open_fc, SR), 0)),
         "HF present (>= -75 dB), centroid under 12 kHz",
         kit.band_db(open_fc, SR, 4000, 10000) >= -75.0 and kit.centroid(open_fc, SR) < 12000.0)
    q = len(flat) // 4
    for vals, want_dir in (("100,0", -1), ("0,100", 1)):
        y = kit.automation(flat, SR, values=vals, param="fc")
        quarters = [kit.band_db(y[i * q:(i + 1) * q], SR, 4000, 10000) for i in range(4)]
        steps = [quarters[i + 1] - quarters[i] for i in range(3)]
        gate("fc sweep %s: the cutoff moves in EVERY quarter of the file" % vals,
             "HF quarters %s dB" % " ".join(f(v, 1) for v in quarters),
             "monotone %s, >= 15 dB per step" % ("down" if want_dir < 0 else "up"),
             all(want_dir * s >= 15.0 for s in steps))
    hpf_y = kit.automation(flat, SR, values="100", param="hpf")
    gate("hpf lever: 100 % removes the low end and keeps the HF",
         "100-300 Hz %s dB, 4-10k %s dB" % (f(kit.band_db(hpf_y, SR, 100, 300), 1),
                                            f(kit.band_db(hpf_y, SR, 4000, 10000), 1)),
         "LF at the floor (<= -150 dB), HF within 40 dB of open",
         kit.band_db(hpf_y, SR, 100, 300) <= -150.0 and kit.band_db(hpf_y, SR, 4000, 10000) >= -105.0)
    tilt_l = [(p, kit.automation(flat, SR, values=p, param="tilt_db")) for p in ("0", "50", "100")]
    tilt_hf = [kit.band_db(y, SR, 10000, 16000) for _, y in tilt_l]   # above the shelf fc
    tilt_mid = [kit.band_db(y, SR, 5000, 11000) for _, y in tilt_l]   # astride it
    tilt_lo = [kit.band_db(y, SR, 100, 300) for _, y in tilt_l]
    gate("tilt_db lever: -24 dB to +12 dB lands as a SHELF (full gain above fc, LF untouched)",
         "10-16k %s dB, 5-11k %s, 100-300 %s" % (" / ".join(f(v, 1) for v in tilt_hf),
                                                  " / ".join(f(v, 1) for v in tilt_mid),
                                                  " / ".join(f(v, 1) for v in tilt_lo)),
         "10-16k +36 dB (33..39), 5-11k >= 25 dB, LF flat within 1 dB, all monotone",
         33.0 <= tilt_hf[2] - tilt_hf[0] <= 39.0 and tilt_mid[2] - tilt_mid[0] >= 25.0
         and max(tilt_lo) - min(tilt_lo) <= 1.0
         and tilt_hf[0] < tilt_hf[1] < tilt_hf[2] and tilt_mid[0] < tilt_mid[1] < tilt_mid[2])
    tilt_sw = kit.automation(flat, SR, values="0,100", param="tilt_db")
    tq = [kit.band_db(tilt_sw[i * q:(i + 1) * q], SR, 5000, 11000) for i in range(4)]
    gate("tilt_db sweep: the shelf climbs through the whole file",
         "5-11k quarters %s dB" % " ".join(f(v, 1) for v in tq),
         "monotone up, >= 6 dB per step", all(tq[i + 1] - tq[i] >= 6.0 for i in range(3)))
    gate("filter levers: finite and unclipped across every sweep",
         "tilt sweep peak %s dBFS, finite %s" % (f(kit.peak_dbfs(tilt_sw), 2),
                                                  bool(np.isfinite(tilt_sw).all())),
         "finite, peak <= 6 dBFS", bool(np.isfinite(tilt_sw).all()) and kit.peak_dbfs(tilt_sw) <= 6.0)

    # ---- pan and width
    def lr(y, a, b):
        return _auto_rms(y[0], a, b) - _auto_rms(y[1], a, b)

    def sm(z):
        mid, side = (z[0] + z[1]) * 0.5, (z[0] - z[1]) * 0.5
        return float((side ** 2).sum() / ((mid ** 2).sum() + 1e-18))

    yp = kit.automation(mono, SR, values="0,100,0", param="pan", time_unit="s", times="0,1,2")
    ends = (lr(yp, 0.0, 0.04), lr(yp, 0.98, 1.02), lr(yp, 1.96, 2.0))
    gate("pan lever: the lever walks the field (0 % hard left, 100 % hard right)",
         "L/R %s dB at the three keyframes" % " / ".join(sg(v, 1) for v in ends),
         ">= +20, <= -20, >= +20 dB", ends[0] >= 20.0 and ends[1] <= -20.0 and ends[2] >= 20.0)
    pan75 = kit.automation(mono, SR, values="75", param="pan")
    pan_ref = kit.pan(mono, 0.5)
    gate("pan lever: 75 % of the lever IS kit.pan(+0.5) (one constant-power law)",
         "L/R %s dB vs kit.pan %s dB, bit-identical %s" % (f(lr(pan75, 0.5, 1.5), 2),
                                                            f(lr(pan_ref, 0.5, 1.5), 2),
                                                            bool(np.array_equal(pan75, pan_ref))),
         "same L/R within 0.02 dB", abs(lr(pan75, 0.5, 1.5) - lr(pan_ref, 0.5, 1.5)) <= 0.02)
    centre = kit.automation(st_in, SR, values="50", param="pan")
    gate("pan lever: on a stereo source it pans the IMAGE and keeps the width",
         "side/mid at centre %s, input %s" % (f(sm(centre), 4), f(sm(st_in), 4)),
         "within 2 % of the input's width", abs(sm(centre) - sm(st_in)) <= 0.02 * sm(st_in))
    lvl = 20.0 * math.log10(kit.rms(pan75) / kit.rms(mono) + 1e-12)
    gate("pan lever: mono in becomes two channels, 75 % costs the equal-power -3 dB",
         "shape %s, level %s dB vs mono in" % (tuple(int(v) for v in pan75.shape), f(lvl, 2)),
         "2 channels, -3.01 dB +/- 0.1", int(pan75.shape[0]) == 2 and abs(lvl + 3.01) <= 0.1)
    w0 = kit.automation(st_in, SR, values="0", param="width")
    w1 = kit.automation(st_in, SR, values="100", param="width")
    gate("width lever: 0 % is mono (side energy 0), 100 % doubles the side",
         "side/mid in %s, 0 %% %s, 100 %% %s" % (f(sm(st_in), 4), f(sm(w0), 4), f(sm(w1), 4)),
         "0 at 0 %, ~4x (= 2x side) at 100 %", sm(w0) <= 1e-6 and 3.6 <= sm(w1) <= 4.4)

    # ---- the wet send: the law for levers that cannot be interpolated
    dry = kit.automation(src, SR, values="0", param="wet", op="distort", op_params={"drive": 8.0})
    wet_full = kit.automation(src, SR, values="100", param="wet", op="distort",
                              op_params={"drive": 8.0})
    wet_half = kit.automation(src, SR, values="50", param="wet", op="distort",
                              op_params={"drive": 8.0})
    ref_wet = kit.distort(src, drive=8.0)
    gate("wet send: 0 % is a bit-exact dry passthrough",
         "bit-identical %s (peak %s dBFS)" % (bool(np.array_equal(dry, src.astype("float32"))),
                                              f(kit.peak_dbfs(dry), 2)),
         "identical bytes to the input", bool(np.array_equal(dry, src.astype("float32"))))
    gate("wet send: 100 % is the op's render, bit-exact (automation == distort(drive 8))",
         "bit-identical %s, peak %s dBFS (dry %s)" % (bool(np.array_equal(wet_full, ref_wet)),
                                                       f(kit.peak_dbfs(wet_full), 2),
                                                       f(kit.peak_dbfs(dry), 2)),
         "identical bytes to kit.distort(drive=8)", bool(np.array_equal(wet_full, ref_wet)))
    peaks3 = (kit.peak_dbfs(dry), kit.peak_dbfs(wet_half), kit.peak_dbfs(wet_full))
    gate("wet send: 50 % is a crossfade of the two, not a new render",
         "peak dry %s / half %s / full %s dBFS" % tuple(f(v, 2) for v in peaks3),
         "strictly between dry and full", peaks3[0] < peaks3[1] < peaks3[2])
    shape_op = kit.automation(src, SR, values="0,100", param="wet", op="time_stretch",
                              op_params={"factor": 1.6})
    gate("wet send: a shape-changing op is read back onto the input's timeline",
         "len %d (input %d), finite %s" % (int(shape_op.shape[-1]), len(src),
                                            bool(np.isfinite(shape_op).all())),
         "same length as the input, finite",
         int(shape_op.shape[-1]) == len(src) and bool(np.isfinite(shape_op).all()))
    room_send = kit.automation(src, SR, values="0,100", param="wet", op="apply_room",
                              op_params={"name": "cave"})
    ratio = kit.cpp(room_send, SR) / kit.cpp(src, SR)
    gate("wet send: a room (a name, not a number) rides as the send of one render",
         "len %d, cpp x%s of source, peak %s dBFS" % (int(room_send.shape[-1]), f(ratio, 3),
                                                       f(kit.peak_dbfs(room_send), 2)),
         "same length, cpp >= 0.85x, unclipped",
         int(room_send.shape[-1]) == len(src) and ratio >= 0.85
         and kit.peak_dbfs(room_send) <= 6.0)

    # ---- pitch: the two-pass law, proven by probe on this exact source
    for stv in (0.0, 3.0, 5.0, -5.0, 12.0):
        y = kit.automation(hh, SR, values="%+g" % stv, param="pitch_st", unit="value")
        meas = _auto_f0(y, 0.25, 0.85)
        got_st = 12.0 * math.log2(meas / 110.0) if meas > 0.0 else None
        ln = len(y) / float(len(hh))
        gate("pitch lever: %+g st is exact, length preserved" % stv,
             "f0 %s Hz = %s st, len %s" % (f(meas, 1),
                                           sg(got_st, 2) if got_st is not None else "probe failed",
                                           f(ln, 4)),
             "within 0.25 st, length 0.97 .. 1.03",
             got_st is not None and abs(got_st - stv) <= 0.25 and 0.97 <= ln <= 1.03)
    sw_st = np.linspace(-5.0, 5.0, len(hh))
    sw = kit.automation(hh, SR, values="-5,5", param="pitch_st", unit="value")
    obs, pred = _auto_st(sw), _auto_pred(sw, 2.0 ** (sw_st / 12.0), len(hh))
    resid = [o - p for o, p in zip(obs, pred) if o is not None]
    obs_ok = [o for o in obs if o is not None]
    gate("pitch sweep -5..+5 st: the pitch is the curve at the OUTPUT sample",
         "measured %s" % " ".join(sg(o, 2) if o is not None else "  .  " for o in obs),
         "law %s (resid <= 0.45 st)" % " ".join(sg(p, 2) for p in pred),
         len(resid) >= 5 and max(abs(r) for r in resid) <= 0.45
         and all(obs_ok[i] < obs_ok[i + 1] for i in range(len(obs_ok) - 1)))
    head = kit._wsola_stride(np.asarray(hh, "float64"), 1.0 / (2.0 ** (sw_st / 12.0)),
                             win=1024, hop=256)
    head_raw = [o for o in _auto_st(head) if o is not None]
    head_cls = _auto_class(head_raw)
    gate("pitch lane pass 1 (the WSOLA head): a sweep must NOT move the note",
         "pitch class off by %s st (raw %s)" % (" ".join(f(v, 2) for v in head_cls),
                                                " ".join(sg(v, 2) for v in head_raw)),
         "every window within 0.15 st of the source's note",
         len(head_cls) >= 6 and max(head_cls) <= 0.15)
    ramp = np.linspace(1.0, 2.0, len(hh))
    ro = kit._stride_readout(np.asarray(hh, "float64"), ramp)
    ro_obs, ro_pred = _auto_st(ro), _auto_pred(ro, ramp, len(hh))
    ro_res = [o - p for o, p in zip(ro_obs, ro_pred) if o is not None]
    gate("read-out law: a stride ramp is the OUTPUT-index law (source-index is 2.3 st off)",
         "measured %s" % " ".join(sg(o, 2) if o is not None else "  .  " for o in ro_obs),
         "law %s (resid <= 0.30 st)" % " ".join(sg(p, 2) for p in ro_pred),
         len(ro_res) >= 6 and max(abs(r) for r in ro_res) <= 0.30)
    cpp_ratio = kit.cpp(sw, SR) / kit.cpp(hh, SR)
    gate("pitch lane cleanliness: the WSOLA head adds no grit (the kit's cpp law)",
         "cpp %s -> %s (x%s of source)" % (f(kit.cpp(hh, SR), 3), f(kit.cpp(sw, SR), 3),
                                            f(cpp_ratio, 3)),
         ">= 0.85x (a swept pitch reads MORE periodic, not less)", cpp_ratio >= 0.85)

    # ---- rate: the turntable lever (the rate_change law, per sample)
    for pct, want_len in (("100", 0.5000), ("50", 0.8000)):
        y = kit.automation(hh, SR, values=pct, param="rate")
        meas = _auto_f0(y, 0.25, 0.85)
        got_st = 12.0 * math.log2(meas / 110.0) if meas > 0.0 else None
        law = _auto_len_law(kit.automation_curve(values=pct, n=len(hh), sr=SR, param="rate")[0],
                            len(hh)) / float(len(hh))
        want_st = 12.0 * math.log2(0.5 + 1.5 * float(pct) / 100.0)
        ln = len(y) / float(len(hh))
        gate("rate lever: %s %% is a %sx read-out (length and pitch both follow)"
             % (pct, f(0.5 + 1.5 * float(pct) / 100.0, 2)),
             "len %s (cumulative law %s), f0 %s Hz = %s st"
             % (f(ln, 4), f(law, 4), f(meas, 1),
                sg(got_st, 2) if got_st is not None else "probe failed"),
             "len == law +/- 1 %%, pitch %s st +/- 0.25" % sg(want_st, 2),
             abs(ln - law) <= 0.01 and abs(ln - want_len) <= 0.01
             and got_st is not None and abs(got_st - want_st) <= 0.25)
    r_sw = kit.automation(hh, SR, values="0,100", param="rate")
    r_curve = kit.automation_curve(values="0,100", n=len(hh), sr=SR, param="rate")[0]
    r_obs, r_pred = _auto_st(r_sw), _auto_pred(r_sw, r_curve, len(hh))
    r_res = [o - p for o, p in zip(r_obs, r_pred) if o is not None]
    r_ok = [o for o in r_obs if o is not None]
    gate("rate sweep 0..100 %: the same read-out law rides the curve",
         "measured %s" % " ".join(sg(o, 2) if o is not None else "  .  " for o in r_obs),
         "law %s (resid <= 0.70 st)" % " ".join(sg(p, 2) for p in r_pred),
         len(r_res) >= 5 and max(abs(r) for r in r_res) <= 0.70
         and all(r_ok[i] < r_ok[i + 1] for i in range(len(r_ok) - 1)))
    r_back = kit.automation(hh, SR, values="100,0", param="rate")
    law_back = _auto_len_law(kit.automation_curve(values="100,0", n=len(hh), sr=SR,
                                                  param="rate")[0], len(hh)) / float(len(hh))
    gate("rate lever: length is the cumulative-stride law, not n / mean (100,0 reads 0.667)",
         "len %s, law %s" % (f(len(r_back) / float(len(hh)), 4), f(law_back, 4)),
         "within 1 % of the law", abs(len(r_back) / float(len(hh)) - law_back) <= 0.01)
    note("the f0 probe answers 0 in the deepest pitch-down windows (55 Hz needs a longer "
         "frame than its 2048 samples, and ~1215 Hz is its own ceiling on a non-periodic "
         "frame); the pitch gates therefore judge only the windows with a pitch: %d of %d "
         "on the pitch sweep, %d of %d on the rate sweep"
         % (len(obs_ok), len(obs), len(r_ok), len(r_obs)))

    # ---- determinism, the door path, the refusals, the preview
    ndet = 0
    for param, kw in levers:
        x = st_in if param == "width" else mono
        a = hashlib.sha256(np.ascontiguousarray(kit.automation(x, SR, param=param, **kw)).tobytes())
        b = hashlib.sha256(np.ascontiguousarray(kit.automation(x, SR, param=param, **kw)).tobytes())
        ndet += int(a.hexdigest() == b.hexdigest())
    gate("automation: every lever is byte-identical twice (no RNG in the lane)",
         "%d of %d levers byte-identical" % (ndet, len(levers)), "all of them",
         ndet == len(levers))
    door = kit.apply_op("automation", src, SR, {"values": "0,100,100,0", "param": "gain",
                                                "curve": "equal_power"})
    direct = kit.automation(src, SR, values="0,100,100,0", param="gain", curve="equal_power")
    gate("automation: apply_op with all-string JSON params is the same lane (the door path)",
         "bit-identical %s" % bool(np.array_equal(door, direct)), "identical bytes",
         bool(np.array_equal(door, direct)))
    refusals = [
        # (params, source, message that must appear, gate label)
        ({"values": "0,100", "param": "bogus"}, "src", "unknown automation param",
         "a lever that does not exist"),
        ({"values": "", "param": "gain"}, "src", "values is empty", "an empty series"),
        ({"values": "0,100", "times": "0,1,2", "param": "gain"}, "src", "3 times for 2 values",
         "a times/values mismatch"),
        ({"values": "0,100", "param": "gain", "curve": "wobble"}, "src", "unknown curve",
         "a curve name"),
        ({"values": "0,100", "param": "gain", "time_unit": "beats"}, "src", "unknown time_unit",
         "a time unit"),
        ({"values": "0,100", "param": "gain", "unit": "watts"}, "src", "unknown unit", "a unit"),
        ({"values": "0,100", "param": "gain", "hi": "0", "lo": "1"}, "src", "must be above lo",
         "a range with hi below lo"),
        ({"values": "0,100", "param": "fc", "lo": "0"}, "src", "a log range needs lo > 0",
         "a log lever floored at zero"),
        ({"values": "0,100", "param": "pitch_st", "fade_in_s": 0.1}, "src", "level-carrying param",
         "a fade on a pitch lever"),
        ({"values": "0,100", "param": "rate", "fade_in_s": "0.1"}, "src", "level-carrying param",
         "a fade on a rate lever, sent as text"),
        ({"values": "0", "param": "width"}, "mono", "needs a stereo signal",
         "width on a mono source"),
        ({"values": "0,100", "param": "wet"}, "src", "needs op=", "the wet lever with no op"),
        ({"values": "0,100", "param": "wet", "op": "nope"}, "src", "unknown op",
         "an unregistered op"),
    ]
    sources = {"src": src, "mono": mono, "stereo": st_in}
    for kw, which, want, label in refusals:
        try:
            kit.automation(sources[which], SR, **kw)
            msg = "NO RAISE"
        except (ValueError, TypeError) as exc:
            msg = str(exc)
        gate("refusal: %s is refused by name" % label, msg[:44], "ValueError naming %r" % want,
             want in msg)
    n2 = int(2.0 * SR)
    rep = kit.automation_report(param="gain", values="0,100,100,0", n=n2, sr=SR, fade_in_s=0.05)
    v_rep = kit.automation_curve(values="0,100,100,0", n=n2, sr=SR, param="gain",
                                 fade_in_s=0.05)[0]
    gate("preview: the door's automation_curve probe returns the lane it will render",
         "keys %d, min %s, max %s, mid %s dB" % (len(rep), f(rep["value_min"], 3),
                                                  f(rep["value_max"], 3), f(rep["gain_db_at_mid"], 2)),
         ">= 16 keys, min 0, max 1, 4 keyframes, mean == the render's curve",
         len(rep) >= 16 and rep["value_min"] == 0.0 and rep["value_max"] == 1.0
         and len(rep["keyframes"]) == 4 and rep["n"] == n2
         and abs(rep["value_mean"] - float(v_rep.mean())) < 1e-6)
    rep_fc = kit.automation_report(param="fc", keyframes="0,0,0.5,60,2,100", time_unit="s",
                                   n=1, sr=SR)
    gate("preview: a preview with no length still reports the mapped range",
         "map %s..%s log %s, unit %s, time_unit %s" % (f(rep_fc["map"]["lo"], 0),
                                                        f(rep_fc["map"]["hi"], 0),
                                                        rep_fc["map"]["log"], rep_fc["unit"],
                                                        rep_fc["time_unit"]),
         "60..16000 log, percent, seconds",
         rep_fc["map"]["lo"] == 60.0 and rep_fc["map"]["hi"] == 16000.0
         and rep_fc["map"]["log"] and rep_fc["unit"] == "percent"
         and rep_fc["time_unit"] == "s")


# ------------------------------------------------------------------ dynamics
def gates_dynamics():
    sp = speech_like()
    sp = kit.normalize_peak(sp, -6.0)
    base_floor = kit.floor_db(sp, SR)
    mask = kit.speech_mask(kit.to_mono(sp), SR)
    g = kit.apply_op("gate", sp, SR, {"thresh_db": -34.0, "atten_db": -24.0, "mask": mask})
    gate("gate: silence drops, speech band intact",
         "floor %s -> %s dB, band %s dB" % (f(base_floor, 1), f(kit.floor_db(g, SR), 1),
                                             sg(kit.band_db(g, SR, 100, 400) - kit.band_db(sp, SR, 100, 400))),
         "floor >= 18 dB lower, band within 1.5 dB",
         kit.floor_db(g, SR) <= base_floor - 18.0 and abs(kit.band_db(g, SR, 100, 400) - kit.band_db(sp, SR, 100, 400)) <= 1.5)
    dn = kit.apply_op("denoise", sp, SR, {"atten": 0.06})
    gate("denoise: hiss floor falls, voiced part unharmed",
         "floor %s -> %s dB, cpp %s -> %s" % (f(base_floor, 1), f(kit.floor_db(dn, SR), 1),
                                               f(kit.cpp(sp, SR)), f(kit.cpp(dn, SR))),
         "floor >= 8 dB lower, cpp >= 0.9x",
         kit.floor_db(dn, SR) <= base_floor - 8.0 and kit.cpp(dn, SR) >= 0.9 * kit.cpp(sp, SR))
    vt = kit.apply_op("vad_trim", sp, SR, {"pad": 0.08, "max_gap": 0.30})
    cut = kit.dur(sp, SR) - kit.dur(vt, SR)
    gate("vad_trim: dead air goes, speech stays",
         "-%s s (cpp %s / %s)" % (f(cut, 2), f(kit.cpp(vt, SR)), f(kit.cpp(sp, SR))),
         ">= 0.6 s cut, cpp >= 0.9x baseline", cut >= 0.6 and kit.cpp(vt, SR) >= 0.9 * kit.cpp(sp, SR))
    # Crest needs TRANSIENTS: a compressor with peak makeup cannot lower the crest
    # of a steady tone (a constant gain leaves a waveform's own peak/rms alone), so
    # the material carries the click layer that the compressor is there to tame.
    body = np.tile(tone(0.25, 150.0, 6, 1.0, 0.25), 4)
    tr = (body + clicks([0.0, 0.25, 0.5, 0.75], 1.0, level=0.80, f=2500.0)).astype("float32")
    crest0 = kit.peak_dbfs(tr) - kit.rms_dbfs(tr)
    cmp1 = kit.apply_op("compress", tr, SR,
                        {"thresh_db": -18.0, "ratio": 8.0, "attack_ms": 2.0, "release_ms": 60.0, "makeup": True})
    crest1 = kit.peak_dbfs(cmp1) - kit.rms_dbfs(cmp1)
    gate("compress: crest factor falls, makeup keeps the peak",
         "crest %s -> %s dB, peak %s dBFS (src %s)" % (f(crest0, 1), f(crest1, 1),
                                                        f(kit.peak_dbfs(cmp1), 1), f(kit.peak_dbfs(tr), 1)),
         "crest >= 3 dB lower, peak within 0.6 dB of the source",
         crest1 <= crest0 - 3.0 and abs(kit.peak_dbfs(cmp1) - kit.peak_dbfs(tr)) <= 0.6)
    two = np.concatenate([tone(0.35, 150.0, 6, 1.0, 0.50), tone(0.35, 150.0, 6, 1.0, 0.11)] * 2).astype("float32")
    gap0 = seg_db(two, 0.0, 0.35) - seg_db(two, 0.35, 0.70)
    cmp2 = kit.apply_op("compress", two, SR,
                        {"thresh_db": -12.0, "ratio": 4.0, "attack_ms": 2.0, "release_ms": 40.0, "makeup": True})
    gap1 = seg_db(cmp2, 0.0, 0.35) - seg_db(cmp2, 0.35, 0.70)
    gate("compress: the loud/soft gap shrinks (the dynamic-range law)",
         "gap %s -> %s dB at ratio 4" % (f(gap0, 2), f(gap1, 2)),
         "gap shrinks >= 3 dB", gap1 <= gap0 - 3.0)
    dg = np.tile(np.concatenate([tone(0.5, 150.0, 6, 1.0, 0.5), noise(0.6, 9, level=10.0 ** -3.0)]), 3).astype("float32")
    fl0 = floor_level(dg)
    dyn = kit.apply_op("dynamics", dg, SR,
                       {"gate_db": -38.0, "gate_atten_db": -24.0, "gate_ratio": 3.0, "thresh_db": -14.0,
                        "ratio": 4.0, "attack_ms": 2.0, "release_ms": 40.0, "makeup": False})
    deep = seg_db(dyn, 0.70, 1.05)
    gate("dynamics: the gate closes on a real gap (the gating ask)",
         "floor %s -> %s dBFS, deep gap %s -> %s dBFS" % (f(fl0, 1), f(floor_level(dyn), 1),
                                                          f(seg_db(dg, 0.70, 1.05), 1), f(deep, 1)),
         "floor >= 6 dB lower, deep gap >= 12 dB lower (a soft expander, not a mute)",
         floor_level(dyn) <= fl0 - 6.0 and deep <= seg_db(dg, 0.70, 1.05) - 12.0)
    gate("dynamics: and the compressor pulls the loud pass down, in the same pass",
         "loud pass %s -> %s dBFS, floor untouched by the comp (makeup off)" % (
             f(seg_db(dg, 0.0, 0.5), 1), f(seg_db(dyn, 0.0, 0.5), 1)),
         "loud pass >= 4 dB lower, all finite",
         seg_db(dyn, 0.0, 0.5) <= seg_db(dg, 0.0, 0.5) - 4.0 and bool(np.isfinite(dyn).all()))


# ------------------------------------------------------------- loudness matching
def spike_bed(bed=0.06, seconds=0.5, f0=90.0, sr=SR):
    """The one-shot shape the game set is built from: a quiet resonant bed with
    a decaying transient on top, normalized to a -1 dBFS peak. Its peak owns
    the level, so normalize_lufs cannot reach a -18 target (measured: -27.8 to
    -22.0 LUFS at crest 21.0-26.8 - the whole deficit comes back as headroom).
    `bed` is the bed level, the knob that walks the crest factor."""
    n = int(seconds * sr)
    t = np.arange(n) / sr
    x = np.zeros(n)
    for k in (1, 2, 3, 5):
        x += (1.0 / k) * np.sin(2 * math.pi * f0 * k * t + 0.7 * k)
    x *= bed / (np.abs(x).max() + 1e-12)
    k = int(0.06 * sr)
    j = np.arange(k) / sr
    x[:k] += np.exp(-j * 400.0) * np.sin(2 * math.pi * 180.0 * j)   # 60 ms transient
    return kit.normalize_peak(x, -1.0).astype("float32")


def gates_loudness():
    tgt, ceil = -18.0, -1.0
    srcs = [("bed2", spike_bed(0.02)), ("bed4", spike_bed(0.04)),
            ("bed6", spike_bed(0.06)), ("bed12", spike_bed(0.12))]
    plain, out, rep = {}, {}, {}
    for nm, x in srcs:
        plain[nm] = kit.lufs(x, SR)
        out[nm], rep[nm] = kit.loudness_match(x, SR, target=tgt, ceiling_dbfs=ceil)
    worst_land = max(abs(kit.lufs(out[nm], SR) - tgt) for nm, _ in srcs)
    gate("loudness_match: a peak-limited source lands ON target (the deficit is bought back)",
         "worst %s dB off -18, rounds %s" % (f(worst_land, 2),
                                             ",".join(str(rep[nm]["rounds"]) for nm, _ in srcs)),
         "within 0.40 dB of target, rounds >= 1",
         worst_land <= 0.40 and all(rep[nm]["rounds"] >= 1 for nm, _ in srcs))
    gainmin = min(kit.lufs(out[nm], SR) - plain[nm] for nm, _ in srcs)
    gate("loudness_match: it buys loudness normalize_lufs cannot reach",
         "plain %s..%s -> matched, at least %s dB up" % (
             f(min(plain.values()), 1), f(max(plain.values()), 1), f(gainmin, 1)),
         ">= 3.0 dB louder than plain normalize_lufs, on every source",
         gainmin >= 3.0)
    worstpk = max(kit.peak_dbfs(out[nm]) for nm, _ in srcs)
    gate("loudness_match: the peak ceiling is ENFORCED, not reported",
         "worst peak %s dBFS" % f(worstpk, 2), "at or under -1.00 dBFS",
         worstpk <= ceil + 0.02)
    crest_drop = min(rep[nm]["crest_in_db"] - rep[nm]["crest_out_db"] for nm, _ in srcs)
    gate("loudness_match: the price is crest factor, and it is actually paid",
         "crest %s..%s -> %s..%s dB, at least %s dB off" % (
             f(min(rep[nm]["crest_in_db"] for nm, _ in srcs), 1),
             f(max(rep[nm]["crest_in_db"] for nm, _ in srcs), 1),
             f(min(rep[nm]["crest_out_db"] for nm, _ in srcs), 1),
             f(max(rep[nm]["crest_out_db"] for nm, _ in srcs), 1), f(crest_drop, 1)),
         "crest falls >= 5.0 dB on every source", crest_drop >= 5.0)
    cppmin = min(kit.cpp(out[nm], SR) / max(kit.cpp(x, SR), 1e-6) for nm, x in srcs)
    gate("loudness_match: the squeeze stays clean (cpp, the metallic probe)",
         "worst cpp x%s" % f(cppmin, 3), ">= 0.72x of the source (game set 0.82-1.01)",
         cppmin >= 0.72)
    spread_in = max(plain.values()) - min(plain.values())
    spread_out = max(kit.lufs(out[nm], SR) for nm, _ in srcs) - min(
        kit.lufs(out[nm], SR) for nm, _ in srcs)
    gate("loudness_match: a set belongs to itself (cohesion = the spread it removes)",
         "spread %s -> %s dB over 4 one-shots" % (f(spread_in, 1), f(spread_out, 2)),
         "out <= 0.40 dB, in >= 3.0 dB", spread_out <= 0.40 and spread_in >= 3.0)

    easy = tone(0.75, 110.0, 8, 1.0, 0.35)
    easy2 = np.atleast_2d(easy.astype("float64"))        # loudness_match works 2-D float64
    plain_easy = kit.normalize_lufs(easy2, SR, target=tgt)
    y0, r0 = kit.loudness_match(easy, SR, target=tgt, ceiling_dbfs=ceil)
    gate("loudness_match: rounds 0 == plain normalize_lufs bit-for-bit (no squeeze needed)",
         "rounds %d, identical=%s, out %s dBFS peak" % (
             r0["rounds"], bool(np.array_equal(y0, plain_easy.astype("float32"))),
             f(kit.peak_dbfs(y0), 2)),
         "rounds 0 and bit-identical",
         r0["rounds"] == 0 and bool(np.array_equal(y0, plain_easy.astype("float32"))))
    d1, rd1 = kit.loudness_match(srcs[2][1], SR, target=tgt, ceiling_dbfs=ceil)
    d2, rd2 = kit.loudness_match(srcs[2][1], SR, target=tgt, ceiling_dbfs=ceil)
    gate("loudness_match: deterministic (no RNG in the squeeze)",
         "bit-identical twice=%s, rounds %d, ratio %s" % (
             bool(np.array_equal(d1, d2)), rd1["rounds"], f(rd1["ratio_last"], 2)),
         "same call twice, byte-identical",
         bool(np.array_equal(d1, d2)) and rd1 == rd2)
    zs = np.zeros(int(0.5 * SR), "float32")
    yz, rz = kit.loudness_match(zs, SR, target=tgt)
    gate("loudness_match: silence has no loudness to move",
         "rounds %d, peak %s, finite=%s" % (rz["rounds"], f(rz["peak_dbfs"], 1),
                                            bool(np.isfinite(yz).all())),
         "rounds 0, no gain, all finite",
         rz["rounds"] == 0 and rz["limit"] is False and bool(np.isfinite(yz).all())
         and float(np.abs(yz).max()) == 0.0)

    yb, rb = kit.loudness_match(srcs[0][1], SR, target=-10.0, ceiling_dbfs=-40.0, max_rounds=4)
    gate("loudness_match: an unreachable target says so (the honest limit flag)",
         "peak %s dBFS, out %s LUFS, rounds %d, limit=%s" % (
             f(rb["peak_dbfs"], 2), f(rb["lufs_out"], 2), rb["rounds"], rb["limit"]),
         "peak at -40.00 (the ceiling wins), limit True, rounds 4",
         near(rb["peak_dbfs"], -40.0, 0.05) and rb["limit"] is True and rb["rounds"] == 4)

    keys = {"rounds", "lufs_in", "lufs_out", "target", "peak_dbfs", "ceiling_dbfs",
            "crest_in_db", "crest_out_db", "ratio_last", "limit"}
    gate("loudness_match: the report states the whole trade (the door prints it)",
         "%d keys, ratio_last %s" % (len(set(rep["bed6"]) & keys), f(rep["bed6"]["ratio_last"], 2)),
         "all 10 keys, ratio_last > 1 where rounds > 0",
         set(rep["bed6"]) >= keys and rep["bed6"]["ratio_last"] > 1.0)
    yr = kit.apply_op("loudness_match", srcs[1][1], SR,
                      {"target": "-20", "ceiling_dbfs": "-3"})
    gate("loudness_match: the op registry takes the door's JSON strings",
         "out %s LUFS, peak %s dBFS, float32=%s" % (
             f(kit.lufs(yr, SR), 2), f(kit.peak_dbfs(yr), 2), bool(yr.dtype == np.float32)),
         "-20.00 LUFS, peak <= -3.00, float32",
         abs(kit.lufs(yr, SR) + 20.0) <= 0.40 and kit.peak_dbfs(yr) <= -2.98
         and bool(yr.dtype == np.float32))
    yq, rq = kit.loudness_match(srcs[0][1], SR, target=-14.0, ceiling_dbfs=-6.5)
    gate("loudness_match: a crest the squeeze cannot buy is flagged, not faked",
         "target -14 needs crest 7.5, the chain floor is ~13: out %s LUFS peak %s, "
         "rounds %d, limit %s (plain %s)" % (
             f(rq["lufs_out"], 2), f(rq["peak_dbfs"], 2), rq["rounds"], rq["limit"],
             f(plain["bed2"], 2)),
         "limit True, peak AT the ceiling, out >= 3.0 dB over plain (never a fake loudness)",
         rq["limit"] is True and near(rq["peak_dbfs"], -6.5, 0.05)
         and rq["lufs_out"] >= plain["bed2"] + 3.0 and rq["rounds"] == 8)
    note("loudness_match: the game set's measured crest was 13.6-30.0 dB, so a -16 LUFS "
         "asset at a -1 dBFS peak is arithmetically out of reach (boot thud -26.03, "
         "dungeon drone -20.77); the compression lane buys the deficit back to -18.00 "
         "with crest 15.0-16.5, cpp x0.82-1.01, set spread 0.18 dB")


# ------------------------------------------------------------------ repair + the level lane
def gates_repair():
    """The repair law and the level lane, both from the owner's ears
    (2026-12-08: "some of the base files (without the digits) had significant
    overamplification clipping crackles", and "an option to handle the
    amplification might be to implement a loudness algorithm and a normalization
    function that measures the audio stream and attempts to make it the ideal
    volume for mixing and detail ... easier to make some sounds louder without as
    much amplification").

    The audit that found the cause is temp/ears29.txt: the RAW engine renders
    are quiet (LUFS -43.7..-18.5), so the ladder applied a makeup gain of +10.0
    dB median, +27.7 dB max, 13 of 35 rows over +12 dB, and raised the engine's
    own pops along with them. The sweep that set every default here is
    temp/ears31.txt, and the unit numbers below are temp/ears32.txt."""
    bed = spike_bed(bed=0.06)                        # the set's one-shot, peak -1.00
    popped = spike(bed, 0.25, 1.0)                   # a pop sitting on the rail
    scuff = noise(1.0, 3, 0.25, lowpass_hz=6000.0)   # broadband texture: a footstep scuff
    click20 = kit.synth_click(SR, 0.020, 1000.0, 0.9)
    clipsn = np.clip(sine(1.6, 1000.0, 1.0), -1.0, 1.0)
    railbed = rail(bed, 0.2, 6.0, 1.0)

    y0, r0 = kit.declick(scuff, SR, slew_min=0.0)
    y6, r6 = kit.declick(scuff, SR)
    gate("declick: broadband texture is NOT the defect (the 147k-pop lesson)",
         "pops %d at slew 0.00, %d at the 0.60 default (%.1f%%), score %s" % (
             r0["pops"], r6["pops"], 100.0 * r6["pops"] / max(1, r0["pops"]),
             f(r6["score_out"], 1)),
         "<= 20% of the slew-0 count (game set measured 147484 -> 1880 = 1.3%)",
         r6["pops"] <= 0.20 * r0["pops"])
    gate("declick: the sigma test alone calls a scuff a defect (why slew exists)",
         "score %s at slew 0.00, %s at 0.60, pops %d -> %d" % (
             f(r0["score_out"], 1), f(r6["score_out"], 1), r0["pops"], r6["pops"]),
         "the scuff keeps its score (a scuff IS broadband: 112 accepted rows run to score 219)",
         r6["score_out"] >= 0.9 * r0["score_out"])
    ycl, rcl = kit.declick(click20, SR)
    gate("declick: a designed click is byte-for-byte untouched (the product, not the pop)",
         "pops %d, peak delta %s dB, bytes identical %s" % (
             rcl["pops"], f(kit.peak_dbfs(ycl) - kit.peak_dbfs(click20), 3),
             np.array_equal(np.asarray(ycl, "float32"), np.asarray(click20, "float32"))),
         "pops 0, 0.00 dB, identical (uncapped it cost 4.57 dB of peak and 3.49 of energy)",
         rcl["pops"] == 0 and np.array_equal(np.asarray(ycl, "float32"),
                                             np.asarray(click20, "float32")))
    worst_e, best_s = 0.0, 0.0
    for fx in (kit.synth_thump(SR, 0.3, 90.0, 45.0, 9.0, 1, 0.9),
               kit.synth_noise_sweep(SR, 0.4, 200.0, 6000.0, 1.0, 7),
               kit.synth_sparkle(SR, 0.5, 40, 2000.0, 9000.0, 3)):
        yy, rr = kit.declick(np.asarray(fx, "float64"), SR)
        e0 = float(np.sqrt((np.asarray(fx, "float64") ** 2).mean()))
        e1 = float(np.sqrt((np.asarray(yy, "float64") ** 2).mean()))
        worst_e = max(worst_e, abs(20 * math.log10(max(e1, 1e-12) / max(e0, 1e-12))))
        best_s = max(best_s, rr["score_out"] / max(rr["score_in"], 1e-9))
    gate("declick: thump/sweep/sparkle keep their level and their shape",
         "worst energy cost %s dB, worst score ratio x%s (1.000 = untouched, below = the op "
         "improved it)" % (f(worst_e, 3), f(best_s, 3)),
         "energy cost <= 0.20 dB and the score never RAISED (measured x0.831: the sweep's own "
         "grains were the sharpest thing in it)",
         worst_e <= 0.20 and best_s <= 1.001)
    yt, rt = kit.declick(sine(0.5, 1000.0, 0.5), SR)
    yn, rn = kit.declick(noise(0.5, 4, 0.3), SR)
    gate("declick: a tone and a noise bed are left alone",
         "tone pops %d, noise pops %d" % (rt["pops"], rn["pops"]),
         "tone 0 pops, noise <= 2 (the MAD-scaled sigma test is robust on stationaries)",
         rt["pops"] == 0 and rn["pops"] <= 2)
    for lev, n, want_pops in ((0.9, 1, 1), (0.5, 1, 1), (0.9, 5, 5), (0.25, 1, 0)):
        t = sine(0.4, 300.0, 1.0)
        rng = np.random.RandomState(11)
        for i, j in enumerate(np.sort(rng.choice(np.arange(200, SR - 200), size=n, replace=False))):
            t[int(j)] += lev * (1.0 if i % 2 == 0 else -1.0)
        yy, rr = kit.declick(t, SR)
        gate("declick: pop at %s x%d - the defect side of the gate" % (f(lev, 2), n),
             "pops %d, score %s -> %s, max_slew %s" % (
                 rr["pops"], f(rr["score_in"], 1), f(rr["score_out"], 1), f(rr["max_slew"], 3)),
             "pops %d, score %s" % (want_pops, "<= 2.0" if want_pops else "unchanged"),
             rr["pops"] == want_pops
             and (rr["score_out"] <= 2.0 if want_pops else rr["score_out"] == rr["score_in"]))
    yrep, rrep = kit.declick(popped, SR)
    y2, r2 = kit.declick(yrep, SR)
    gate("declick: idempotent (a repaired file reports no pops)",
         "pops %d -> %d, score %s -> %s -> %s" % (
             rrep["pops"], r2["pops"], f(rrep["score_in"], 1), f(rrep["score_out"], 1),
             f(r2["score_out"], 1)),
         "second pass repairs 0 and the score does not move",
         r2["pops"] == 0 and abs(r2["score_out"] - rrep["score_out"]) <= 0.01)
    tone1 = sine(0.4, 300.0, 1.0)
    stereo = np.stack([tone1, tone1.copy()])
    stereo[0, 1000] += 0.9
    ys, rs = kit.declick(stereo, SR)
    gate("declick: stereo is per-channel (one pop, one channel moved)",
         "pops %d, ch0 moved %s, ch1 moved %s" % (
             rs["pops"], f(float(np.abs(np.asarray(ys, "float64")[0] - stereo[0]).max()), 3),
             f(float(np.abs(np.asarray(ys, "float64")[1] - stereo[1]).max()), 8)),
         "pops 1, ch1 untouched (float32 rounding only)",
         rs["pops"] == 1 and float(np.abs(np.asarray(ys, "float64")[1] - stereo[1]).max()) < 1e-6)
    yop = kit.apply_op("declick", popped, SR, {"slew_min": "0.6", "dev": "6", "passes": "2"})
    gate("declick: the op registry takes the door's JSON strings",
         "peak %s -> %s dBFS, float32=%s" % (
             f(kit.peak_dbfs(popped), 2), f(kit.peak_dbfs(yop), 2), bool(yop.dtype == np.float32)),
         "the rail pop's peak goes away, float32",
         kit.peak_dbfs(yop) < kit.peak_dbfs(popped) - 0.5 and bool(yop.dtype == np.float32))
    note("declick: the slew sweep on the 35 raw renders (temp/ears31.txt) - slew_min 0.00 repairs "
         "147484 samples and costs a designed 20 ms click 4.57 dB of peak; 0.30 repairs 10620 at "
         "0.00 dB cost; 0.60 (the default) repairs 1880 at 0.00 dB cost with every designed row "
         "untouched; 1.00 repairs 282. It is NOT the crackle meter: the raw median score 1588 only "
         "falls to 1344, because a scuff, a roar and a rat swarm are broadband by nature")

    yd, rd = kit.declip(clipsn, SR)
    yd2, rd2 = kit.declip(yd, SR)
    gate("declip: the flat top goes away (the rail contact, counted)",
         "flat %d -> %d, clipped %d -> %d, runs %d" % (
             rd["flat_in"], rd["flat_out"], rd["clipped_in"], rd["clipped_out"], rd["runs"]),
         "flat and clipped both to 0",
         rd["flat_out"] == 0 and rd["clipped_out"] == 0 and rd["runs"] > 0)
    tp_d = kit.true_peak_dbfs(np.asarray(kit.to_mono(yd), "float64"), SR)
    gate("declip: the arch does not INVENT a peak (the cap is the law)",
         "peak %s -> %s dBFS, true peak %s dBFS" % (
             f(rd["peak_in"], 2), f(rd["peak_out"], 2), f(tp_d, 2)),
         "peak_out <= peak_in + 0.05 and true peak <= 0.05 (uncapped measured +8.68 dBFS)",
         rd["peak_out"] <= rd["peak_in"] + 0.05 and tp_d <= 0.05)
    gate("declip: idempotent (the cap sits under the detector, so a second pass does nothing)",
         "second pass runs %d, flat %d" % (rd2["runs"], rd2["flat_out"]),
         "runs 0, flat 0",
         rd2["runs"] == 0 and rd2["flat_out"] == 0)
    gate("declip: it is a de-rail, not a distortion fix (honest about the HF)",
         "4-12 kHz %s -> %s dB (delta %s), LUFS delta %s" % (
             f(rd["hf_in"], 2), f(rd["hf_out"], 2), f(rd["hf_out"] - rd["hf_in"], 2),
             f(kit.lufs(yd, SR) - kit.lufs(clipsn, SR), 3)),
         "|HF delta| <= 1.0 dB and |LUFS delta| <= 1.0 (a clipped wave's peak is GONE: the "
         "uncapped op 'removed' 19.31 dB of HF by faking the waveform)",
         abs(rd["hf_out"] - rd["hf_in"]) <= 1.0
         and abs(kit.lufs(yd, SR) - kit.lufs(clipsn, SR)) <= 1.0)
    clean = sine(0.5, 440.0, 0.5)
    yc, rc = kit.declip(clean, SR)
    gate("declip: clean material untouched",
         "runs %d, clipped_in %d, peak %s -> %s, allclose %s" % (
             rc["runs"], rc["clipped_in"], f(rc["peak_in"], 2), f(rc["peak_out"], 2),
             np.allclose(np.asarray(yc, "float64"), clean, atol=1e-6)),
         "runs 0, clipped 0, samples equal",
         rc["runs"] == 0 and rc["clipped_in"] == 0
         and bool(np.allclose(np.asarray(yc, "float64"), clean, atol=1e-6)))
    d_before = [dd["kind"] for dd in kit.defects(railbed, SR, ceiling_dbfs=-0.9)]
    yr, rr = kit.declip(railbed, SR)
    d_after = [dd["kind"] for dd in kit.defects(yr, SR, ceiling_dbfs=-0.9)]
    gate("declip: analyze's hard defects go with the rail (clipping / true_peak_over / click)",
         "%s -> %s, clipped %d -> %d, peak %s -> %s" % (
             ",".join(d_before), ",".join(d_after), rr["clipped_in"], rr["clipped_out"],
             f(rr["peak_in"], 2), f(rr["peak_out"], 2)),
         "clipping, true_peak_over and click all gone, peak not raised",
         "clipping" in d_before and "clipping" not in d_after
         and "true_peak_over" not in d_after and "click" not in d_after
         and rr["peak_out"] <= rr["peak_in"] + 0.02)
    ym, rm = kit.mix_level(railbed, SR, target=-15.0, ceiling_dbfs=-0.9,
                           max_gain_step_db=12.0, max_rounds=16)
    gate("declip: the lane de-rails a hot render, then the ladder lands on target",
         "clip_runs %d repaired, out %s LUFS at peak %s dBFS" % (
             rm["clip_runs"], f(rm["lufs_out"], 2), f(rm["peak_dbfs"], 2)),
         "-15.00 LUFS (+/-0.4), peak <= -0.90, clip_runs >= 1",
         abs(rm["lufs_out"] + 15.0) <= 0.4 and rm["peak_dbfs"] <= -0.88
         and rm["clip_runs"] >= 1)

    d_tone = kit.drc(sine(0.4, 1000.0, 1.0), SR)
    two = np.concatenate([sine(0.3, 200.0, 0.5), sine(0.03, 200.0, 0.5)])
    d_two = kit.drc(two, SR)
    d_short = kit.drc(noise(0.1, 2, 0.2), SR)
    d_bed = kit.drc(texture_bed(seconds=12.0, noise=0.10), SR)
    gate("drc: a steady tone has no range, and the window is printed with the number",
         "range %s dB over %d windows of %s s" % (
             f(d_tone["range_db"], 2), d_tone["n"], f(d_tone["win_s"], 4)),
         "range 0.00, n >= 3, win_s reported",
         d_tone["range_db"] == 0.0 and d_tone["n"] >= 3 and d_tone["win_s"] > 0.0)
    gate("drc: a 20 dB level step in one asset reads 20 dB of range",
         "range %s dB (lo %s, hi %s)" % (f(d_two["range_db"], 2), f(d_two["lo_db"], 2),
                                         f(d_two["hi_db"], 2)),
         "20.00 +/- 1.0 dB",
         abs(d_two["range_db"] - 20.0) <= 1.0)
    gate("drc: the window shrinks to fit the asset (a 0.4 s window cannot see a one-shot)",
         "12 s bed: %d windows of %s s, range %s dB | 0.1 s row: n %d" % (
             d_bed["n"], f(d_bed["win_s"], 3), f(d_bed["range_db"], 2), d_short["n"]),
         "bed n >> 3 with range >= 6 dB, 0.1 s row reports n 0 (never a fake 0.00 range)",
         d_bed["n"] > 20 and d_bed["range_db"] >= 6.0 and d_short["n"] == 0)
    gate("drc: registered as a door query",
         "in QUERIES: %s" % ("drc" in kit.QUERIES), "listed", "drc" in kit.QUERIES)

    tgt, ceil, cap, rounds = -15.0, -0.9, 12.0, 16
    yl, rl = kit.mix_level(bed, SR, target=tgt, ceiling_dbfs=ceil,
                           max_gain_step_db=cap, max_rounds=rounds)
    gate("mix_level: a peak-limited one-shot lands ON the ladder target",
         "%s -> %s LUFS (target %s), peak %s dBFS, rounds %d, squeeze %d, limit %s" % (
             f(rl["lufs_in"], 2), f(rl["lufs_out"], 2), f(tgt, 1), f(rl["peak_dbfs"], 2),
             rl["rounds"], rl["squeeze"], rl["limit"]),
         "|distance| <= 0.40 dB, peak <= -0.90, limit False",
         abs(rl["distance_db"]) <= 0.40 and rl["peak_dbfs"] <= -0.88 and rl["limit"] is False)
    four = [(b,) + kit.mix_level(spike_bed(bed=b), SR, target=tgt, ceiling_dbfs=ceil,
                                 max_gain_step_db=cap, max_rounds=rounds)
            for b in (0.03, 0.06, 0.12, 0.25)]
    spread4 = (max(r["lufs_out"] for _b, _y, r in four)
               - min(r["lufs_out"] for _b, _y, r in four))
    gate("mix_level: the ceiling is honoured, not reported",
         "peaks %s dBFS (ceiling %s)" % (
             ",".join(f(kit.peak_dbfs(y), 2) for _b, y, _r in four), f(ceil, 2)),
         "every peak <= -0.90 dBFS",
         all(kit.peak_dbfs(y) <= -0.88 for _b, y, _r in four))
    gate("mix_level: a set of four belongs to itself (the per-kind spread law, at unit scale)",
         "spread %s dB over crest ladders 0.03/0.06/0.12/0.25, any row at limit %s" % (
             f(spread4, 2), any(r["limit"] for _b, _y, r in four)),
         "spread <= 1.00 dB (game set measured 0.00-0.30 by kind), no row at limit",
         spread4 <= 1.0 and not any(r["limit"] for _b, _y, r in four))
    yq, rq = kit.mix_level(sine(0.05, 1000.0, 1.0), SR, target=tgt, ceiling_dbfs=ceil,
                           max_gain_step_db=cap, max_rounds=rounds)
    gate("mix_level: the squeeze runs ONLY when the ceiling refuses (the equilibrium law)",
         "peak %s dBFS with room: out %s LUFS, rounds %d, squeeze %d, ceiling_cost %s dB" % (
             f(rq["peak_in_dbfs"], 2), f(rq["lufs_out"], 2), rq["rounds"], rq["squeeze"],
             f(rq["ceiling_cost_db"], 2)),
         "squeeze 0 on a source whose peak has room (squeezing every round stalled a real set at "
         "-25.06/-25.59/-25.75 against a -16.0 target)",
         rq["squeeze"] == 0 and abs(rq["distance_db"]) <= 0.40)
    gate("mix_level: no gain step is bigger than the cap (less amplification, more crest)",
         "max_step %s dB, cap %s, gain_steps %d, gain_applied %s dB, peak_gain %s, crest_gain %s" % (
             f(rl["max_step_db"], 2), f(cap, 2), rl["gain_steps"], f(rl["gain_applied_db"], 2),
             f(rl["peak_gain_db"], 2), f(rl["crest_gain_db"], 2)),
         "max_step_db <= cap + 0.01, and the loudness is split between peak and crest",
         rl["max_step_db"] <= cap + 0.01 and rl["gain_steps"] >= 1
         and rl["crest_gain_db"] > 0.0)
    gate("mix_level: the loudness is accounted EXACTLY (peak_gain + crest_gain = the rise)",
         "(lufs_out - lufs_repaired) - (peak_gain + crest_gain) = %s dB" % (
             f(rl["lufs_out"] - rl["lufs_repaired"] - rl["peak_gain_db"] - rl["crest_gain_db"], 3)),
         "|residual| <= 0.05 dB (loudness is a peak minus a crest: the split is arithmetic)",
         abs(rl["lufs_out"] - rl["lufs_repaired"] - rl["peak_gain_db"] - rl["crest_gain_db"]) <= 0.05)
    yx, rx = kit.mix_level(bed, SR, target=tgt, ceiling_dbfs=ceil, max_gain_step_db=2.0,
                           max_rounds=2)
    gate("mix_level: an unreachable target says so (rounds exhausted is not a pass)",
         "cap 2 rounds 2: out %s LUFS, distance %s, shortfall %s, limit %s, max_step %s" % (
             f(rx["lufs_out"], 2), f(rx["distance_db"], 2), f(rx["shortfall_db"], 2),
             rx["limit"], f(rx["max_step_db"], 2)),
         "limit True with shortfall >= 3.0 dB printed (the cap costs ROUNDS, and the lane admits it)",
         rx["limit"] is True and rx["shortfall_db"] >= 3.0)
    yu, ru = kit.mix_level(bed, SR, target=-14.0, ceiling_dbfs=-6.5, max_gain_step_db=cap,
                           max_rounds=rounds)
    gate("mix_level: a crest the squeeze cannot buy is flagged, not faked",
         "target -14 at ceiling -6.5: out %s LUFS, peak %s, shortfall %s, limit %s" % (
             f(ru["lufs_out"], 2), f(ru["peak_dbfs"], 2), f(ru["shortfall_db"], 2), ru["limit"]),
         "limit True, peak AT or UNDER the ceiling, shortfall printed",
         ru["limit"] is True and ru["peak_dbfs"] <= -6.48 and ru["shortfall_db"] >= 3.0)
    ynr, rnr = kit.mix_level(popped, SR, target=tgt, ceiling_dbfs=ceil, max_gain_step_db=cap,
                             max_rounds=rounds, repair=False)
    yp, rp = kit.mix_level(popped, SR, target=tgt, ceiling_dbfs=ceil, max_gain_step_db=cap,
                           max_rounds=rounds)
    gate("mix_level: repair-first is the law (crackle, crest and headroom)",
         "score %s -> repair %s / never %s  |  crest_out %s / %s dB  |  peak %s / %s dBFS  |  pops %d" % (
             f(rp["score_in"], 1), f(rp["score_out"], 1), f(rnr["score_out"], 1),
             f(rp["crest_out_db"], 2), f(rnr["crest_out_db"], 2), f(rp["peak_dbfs"], 2),
             f(rnr["peak_dbfs"], 2), rp["pops"]),
         "repaired score <= 70% of the unrepaired, repaired crest_out >= the unrepaired's (the "
         "repair takes the PEAK off the file, not the loudness), pops >= 1, peak <= ceiling. On "
         "the game set the pop was the peak: sword_hit_monster landed -21.85 LUFS at -7.73 dBFS "
         "unrepaired against -15.16 at -0.90 repaired, 13 of 35 rows over score 100 repaired "
         "against 18 of 35 unrepaired",
         rp["score_out"] <= 0.70 * rnr["score_out"] and rp["crest_out_db"] >= rnr["crest_out_db"]
         and rp["pops"] >= 1 and rp["peak_dbfs"] <= ceil + 0.10)
    tbed = texture_bed(seconds=12.0, noise=0.10)
    yb, rb2 = kit.mix_level(tbed, SR, target=-16.0, ceiling_dbfs=ceil, max_gain_step_db=cap,
                            max_rounds=rounds)
    gate("mix_level: the detail price is measured (drc in/out), and the bed is not a brick",
         "drc %s -> %s dB, lufs %s -> %s, squeeze %d, peak %s" % (
             f(rb2["drc_in_db"], 2), f(rb2["drc_out_db"], 2), f(rb2["lufs_in"], 2),
             f(rb2["lufs_out"], 2), rb2["squeeze"], f(rb2["peak_dbfs"], 2)),
         "drc_out >= 1.0 dB and <= drc_in (the compression spends range, and the report says how "
         "much: game set drc_out p10 3.87 dB)",
         rb2["drc_out_db"] >= 1.0 and rb2["drc_out_db"] <= rb2["drc_in_db"] + 0.01)
    ya, ra_ = kit.mix_level(popped, SR, target=tgt, ceiling_dbfs=ceil, max_gain_step_db=cap,
                            max_rounds=rounds)
    yb2, rb3 = kit.mix_level(popped, SR, target=tgt, ceiling_dbfs=ceil, max_gain_step_db=cap,
                             max_rounds=rounds)
    gate("mix_level: deterministic (no RNG in the lane)",
         "bytes identical %s, report identical %s" % (
             np.array_equal(ya, yb2),
             json.dumps(ra_, sort_keys=True) == json.dumps(rb3, sort_keys=True)),
         "both",
         bool(np.array_equal(ya, yb2))
         and json.dumps(ra_, sort_keys=True) == json.dumps(rb3, sort_keys=True))
    yz, rz = kit.mix_level(np.zeros(SR // 4), SR, target=tgt)
    gate("mix_level: silence has no loudness to move",
         "lufs_in %s, lufs_out %s, limit %s, rounds %d" % (
             f(rz["lufs_in"], 1), f(rz["lufs_out"], 1), rz["limit"], rz["rounds"]),
         "-70 / -70 / False / 0, no NaN in the report",
         rz["lufs_in"] <= -69.0 and rz["lufs_out"] <= -69.0 and rz["limit"] is False
         and rz["rounds"] == 0 and not any(isinstance(v, float) and math.isnan(v)
                                           for v in rz.values()))
    need = {"target", "ceiling_dbfs", "tol_db", "max_rounds", "ratio_max", "knee_db",
            "attack_ms", "release_ms", "max_gain_step_db", "repair", "lufs_in", "lufs_out",
            "lufs_repaired", "distance_db", "shortfall_db", "rounds", "ratio_last",
            "gain_applied_db", "max_step_db", "gain_steps", "squeeze", "ceiling_cost_db",
            "peak_dbfs", "peak_in_dbfs", "peak_gain_db", "crest_in_db", "crest_out_db",
            "crest_gain_db", "pops", "clip_runs", "score_in", "score_out", "drc_in_db",
            "drc_out_db", "limit"}
    gate("mix_level: the report states the whole trade (the door prints it)",
         "%d keys, all present %s" % (len(rp), set(rp) >= need),
         "every key of the 35 (loudness, peak, crest, gain, squeeze, repair, detail, limit)",
         set(rp) >= need)
    yop2 = kit.apply_op("mix_level", popped, SR, {"target": "-15", "ceiling_dbfs": "-0.9",
                                                  "max_gain_step_db": "12", "max_rounds": "16"})
    gate("mix_level: the op registry takes the door's JSON strings",
         "out %s LUFS, peak %s dBFS, float32=%s" % (
             f(kit.lufs(yop2, SR), 2), f(kit.peak_dbfs(yop2), 2), bool(yop2.dtype == np.float32)),
         "-15.00 LUFS, peak <= -0.90, float32",
         abs(kit.lufs(yop2, SR) + 15.0) <= 0.40 and kit.peak_dbfs(yop2) <= -0.88
         and bool(yop2.dtype == np.float32))
    # --- THE TAIL LAWS: the ceiling is a PROMISE, the rung runs BOTH ways -------
    # (the chain replay, temp/ears33.txt: stairs_stone, mon_large_hit_spell and
    # amb_dungeon arrive from the room convolution at -0.05 dBFS needing NO gain
    # round, so the rounds' ceiling test never ran and they shipped with a hard
    # true_peak_over; amb_dungeon took no round, landed 4.31 dB OVER its -22.0
    # rung, and put the ambient kind's spread at 4.42 dB against a 1.0 gate. Unit
    # numbers for both laws: temp/ears37.txt, and the set proof temp/ears36.txt:
    # 35 rows, 0 refused, peaks to -0.90, ambient spread 0.0 dB.)
    hot = kit.gain(np.atleast_2d(np.asarray(spike_bed(bed=0.03), "float64")),
                   1.79 - kit.peak_dbfs(np.atleast_2d(np.asarray(spike_bed(bed=0.03),
                                                                      "float64"))))
    yh1, rh1 = kit.mix_level(hot, SR, target=-25.0, ceiling_dbfs=ceil, max_gain_step_db=cap,
                             max_rounds=rounds, repair=False)
    dh1 = [dd["kind"] for dd in kit.defects(yh1, SR, ceiling_dbfs=ceil)]
    gate("mix_level: the ceiling is a promise, not a loop condition (0 rounds, hot peak)",
         "peak IN %s dBFS with %d rounds: pull %s dB, out peak %s dBFS, defects %s, limit %s, "
         "shortfall %s dB" % (
             f(rh1["peak_in_dbfs"], 2), rh1["rounds"], f(rh1["ceiling_pull_db"], 2),
             f(rh1["peak_dbfs"], 2), ",".join(dh1) or "none", rh1["limit"],
             f(rh1["shortfall_db"], 2)),
         "rounds 0 AND out peak <= -0.90 AND no true_peak_over, and the shortfall admitted: a "
         "ceiling only honoured while the lane is raising loudness is not a ceiling (three real "
         "rows shipped at -0.05 dBFS this way)",
         rh1["rounds"] == 0 and rh1["peak_dbfs"] <= ceil + 0.02 and "true_peak_over" not in dh1
         and rh1["ceiling_pull_db"] >= 2.6 and rh1["limit"] is True)
    yh2, rh2 = kit.mix_level(hot, SR, target=-25.0, ceiling_dbfs=ceil, max_gain_step_db=cap,
                             max_rounds=rounds)
    gate("mix_level: a hot render is de-railed FIRST, then the peak is pulled the rest of the way",
         "clip_runs %d, pull %s dB (unrepaired %s), out %s LUFS at %s dBFS, residual %s dB" % (
             rh2["clip_runs"], f(rh2["ceiling_pull_db"], 2), f(rh1["ceiling_pull_db"], 2),
             f(rh2["lufs_out"], 2), f(rh2["peak_dbfs"], 2),
             f(rh2["lufs_out"] - rh2["lufs_repaired"] - rh2["peak_gain_db"]
               - rh2["crest_gain_db"], 3)),
         "clip_runs >= 1, the pull smaller than unrepaired (declip took the rail off first, so the "
         "row keeps 1.26 dB more loudness), and the accounting identity survives the tail's gain "
         "moves (<= 0.05 dB)",
         rh2["clip_runs"] >= 1 and rh2["ceiling_pull_db"] < rh1["ceiling_pull_db"]
         and rh2["lufs_out"] > rh1["lufs_out"]
         and abs(rh2["lufs_out"] - rh2["lufs_repaired"] - rh2["peak_gain_db"]
                 - rh2["crest_gain_db"]) <= 0.05)
    tone = np.atleast_2d(np.asarray(
        0.5 * np.sin(2.0 * np.pi * 200.0 * np.arange(12 * SR) / SR), "float64"))
    yt, rt = kit.mix_level(tone, SR, target=-22.0, ceiling_dbfs=ceil, max_gain_step_db=2.0,
                           max_rounds=rounds, tol_db=0.35)
    gate("mix_level: the rung is the law in BOTH directions (a hot row is pulled DOWN)",
         "tone %s dB over its -22.0 rung with the cap at 2.0: attenuate %s dB, out %s LUFS "
         "(distance %s dB), peak %s dBFS, squeeze %d, rounds %d, limit %s" % (
             f(kit.lufs(tone, SR) + 22.0, 2), f(rt["attenuate_db"], 2), f(rt["lufs_out"], 2),
             f(rt["distance_db"], 2), f(rt["peak_dbfs"], 2), rt["squeeze"], rt["rounds"],
             rt["limit"]),
         "|distance| <= 0.40 with the attenuation NOT capped (5x the cap here): the cap is a law "
         "about AMPLIFICATION, and attenuation is pure gain. A ladder puts a bed under a sword "
         "hit ON PURPOSE, so a hot row is as much a set failure as a quiet one",
         abs(rt["distance_db"]) <= 0.40 and rt["attenuate_db"] >= 5.0 * 2.0
         and rt["peak_dbfs"] <= ceil and rt["squeeze"] == 0)
    gate("mix_level: attenuation spends no detail and raises no crackle (it is pure gain)",
         "drc %s -> %s dB, score %s -> %s (repair %s), pops %d, residual %s dB" % (
             f(rt["drc_in_db"], 2), f(rt["drc_out_db"], 2), f(rt["score_in"], 2),
             f(rt["score_out"], 2), f(rt["score_repaired"], 2), rt["pops"],
             f(rt["lufs_out"] - rt["lufs_repaired"] - rt["peak_gain_db"] - rt["crest_gain_db"], 3)),
         "drc unchanged (<= 0.02 dB), score_out == score_repaired (<= 0.02), pops 0: this is why "
         "the pull-down is uncapped while the gain up is capped",
         abs(rt["drc_out_db"] - rt["drc_in_db"]) <= 0.02
         and abs(rt["score_out"] - rt["score_repaired"]) <= 0.02 and rt["pops"] == 0)
    yw, rw = kit.mix_level(np.atleast_2d(np.asarray(sine(0.2, 800.0, 0.5), "float64")), SR,
                           target=tgt, ceiling_dbfs=ceil, max_gain_step_db=cap, max_rounds=rounds)
    gate("mix_level: the report carries the meter's WINDOW with the drc number",
         "12 s bed: %s dB over %d windows of %s s | 0.5 s row: %s dB over %d windows of %s s" % (
             f(rb2["drc_in_db"], 2), rb2["drc_in_n"], f(rb2["drc_in_win_s"], 4),
             f(rw["drc_in_db"], 2), rw["drc_in_n"], f(rw["drc_in_win_s"], 4)),
         "bed 0.400 s over >= 20 windows, 0.5 s row 0.1429 s (kit.drc shrinks the window to "
         "len/3.5): the window COUNT is not the scope of the detail floor (all 35 game rows "
         "report n >= 8), the window LENGTH is - the p10 floor over every row measured 1.49 dB "
         "and failed material that is steady by design (temp/ears34.txt)",
         rb2["drc_in_win_s"] == 0.4 and rb2["drc_in_n"] >= 20
         and rw["drc_in_win_s"] == 0.1429 and rw["drc_in_n"] >= 3)
    ysq, rsq = kit.mix_level(tbed, SR, target=-8.0, ceiling_dbfs=-14.0, max_gain_step_db=cap,
                             max_rounds=rounds)
    cb = kit.compress(tbed, SR, thresh_db=float(kit.lufs(tbed, SR)), ratio=30.0,
                      attack_ms=5.0, release_ms=50.0, makeup=False)
    dcb = kit.drc(cb, SR)
    gate("mix_level: the ratio law measures what the lane spent (its teeth at unit scale)",
         "bed drc_in %s dB | 16 squeeze rounds at a -14.0 ceiling: -> %s (ratio %s) | 30:1 "
         "compress at the threshold: -> %s (ratio %s) | squeeze 0 on a 99.67 dB asset: ratio 1.002" % (
             f(rsq["drc_in_db"], 2), f(rsq["drc_out_db"], 2),
             f(rsq["drc_out_db"] / rsq["drc_in_db"], 3), f(dcb["range_db"], 2),
             f(dcb["range_db"] / rsq["drc_in_db"], 3)),
         "the squeezed ratio < 0.35, the harder squeeze spends MORE (monotone), and drc_out >= 1.0 "
         "(never a fake 0.00): the game set's floor 0.025 sits under its worst row 0.046 and its "
         "p10 is 0.105 (temp/ears36.txt), so the floor fires on a collapse, not on a sword ring",
         rsq["drc_out_db"] / rsq["drc_in_db"] < 0.35
         and dcb["range_db"] / rsq["drc_in_db"] < rsq["drc_out_db"] / rsq["drc_in_db"]
         and rsq["drc_out_db"] >= 1.0 and rsq["squeeze"] >= 1)
    brick = np.atleast_2d(np.concatenate([
        0.5 * np.sin(2.0 * np.pi * 200.0 * np.arange(3 * SR) / SR),
        5e-06 * np.sin(2.0 * np.pi * 200.0 * np.arange(3 * SR) / SR)]))
    ybr, rbr = kit.mix_level(brick, SR, target=-6.0, ceiling_dbfs=0.0, max_gain_step_db=cap,
                             max_rounds=rounds)
    gate("mix_level: a lane that does not need the ceiling pays nothing in detail",
         "100 dB-range asset, target -6.0 with the ceiling at 0.0: squeeze %d, drc %s -> %s dB "
         "(ratio %s), out %s LUFS, limit %s" % (
             rbr["squeeze"], f(rbr["drc_in_db"], 2), f(rbr["drc_out_db"], 2),
             f(rbr["drc_out_db"] / rbr["drc_in_db"], 3), f(rbr["lufs_out"], 2), rbr["limit"]),
         "squeeze 0 and ratio >= 0.95: the ceiling had room, so the lane bought its 4.33 dB with "
         "gain and spent no dynamics (the equilibrium law, seen from the detail side)",
         rbr["squeeze"] == 0 and rbr["drc_out_db"] / rbr["drc_in_db"] >= 0.95
         and rbr["limit"] is False)
    gate("mix_level: the silence branch reports every key the working branch reports",
         "silence %d keys, working %d, key sets equal %s, missing %s" % (
             len(rz), len(rp), set(rz) == set(rp), sorted(set(rp) - set(rz)) or "none"),
         "identical key sets: the door prints this report for every row, so a silent row must not "
         "arrive with a hole (the probe found lufs_repaired missing on 2026-12-08: 41 keys "
         "against 42)",
         set(rz) == set(rp))
    note("mix_level: on the 35 game rows at the per-kind ladder (temp/ears31.txt) cap 12 dB and "
         "16 rounds put 0 of 35 at limit, |distance| 0.08 dB median / 0.30 max, per-kind spread "
         "0.00-0.30 dB, loudest peak -0.90 dBFS, peak_gain 3.52 median / 19.63 max and crest_gain "
         "5.45 median / 14.30 max. The same cap at 8 rounds leaves one row 6.70 dB short: the cap "
         "costs rounds, never loudness. With the tail laws shipped (temp/ears36.txt, run #5's raws "
         "re-gated): 35/35 rows pass their own gates, 0 refused, peaks -0.90 sample / -0.56 true, "
         "per-kind spread 0.0-0.30, ratio p10 0.105, accounting residual 0.01 dB, and 5 rows sit "
         "peak-limited at the ceiling as RENDER findings")


# ------------------------------------------------------------------ layer lane
def gates_layers():
    """kit.mix_layers_at: layers at TIMES, gains in dB, pan, and the audibility
    law. The owner's asks of 2026-12-09 are sequences (crunch, 0.5 s later a
    grunt; clang plus thwack; a bed with a bird at random intervals), and a
    mixer that stacks everything at sample 0 can only build a chord."""
    def wave(amp, freq, secs, sr=SR):
        return np.atleast_2d(np.asarray(
            amp * np.sin(2.0 * np.pi * freq * np.arange(int(secs * sr)) / sr), "float64"))

    def bandfrac(seg, lo, hi, n=4096, sr=SR):
        v = np.asarray(seg).ravel()
        sp = np.abs(np.fft.rfft(v * np.hanning(v.size), n)) ** 2
        fr = np.fft.rfftfreq(n, 1.0 / sr)
        tot = float(sp.sum())
        return float(sp[(fr >= lo) & (fr < hi)].sum() / tot) if tot > 0.0 else 0.0

    crunch, grunt = wave(0.6, 120.0, 0.25), wave(0.4, 320.0, 0.35)
    y, r = kit.mix_layers_at([crunch, grunt], SR, offsets_s=[0.0, 0.5],
                             names=["crunch", "grunt"])
    b0, b1 = bandfrac(y[:, :int(0.35 * SR)], 60.0, 200.0), bandfrac(y[:, int(0.5 * SR):int(0.9 * SR)], 60.0, 200.0)
    g0, g1 = bandfrac(y[:, :int(0.35 * SR)], 250.0, 450.0), bandfrac(y[:, int(0.5 * SR):int(0.9 * SR)], 250.0, 450.0)
    gate("mix_layers_at: an offset lands its layer at that time (the sequence law)",
         "crunch band %s -> %s across the 0.5 s gap, grunt band %s -> %s" % (
             f(b0, 3), f(b1, 3), f(g0, 3), f(g1, 3)),
         "each layer's own band >= 0.85 in its own window and <= 0.10 in the other's: this is "
         "the shape of 'a crunch mixed with an errghh with a 0.5 sec delay' (the owner's "
         "adv_hurt_heavy), and a mixer with no offsets cannot build it",
         b0 >= 0.85 and b1 <= 0.10 and g1 >= 0.85 and g0 <= 0.10)
    gap = float(np.max(np.abs(y[:, int(0.30 * SR):int(0.45 * SR)])))
    gate("mix_layers_at: the length is offset + length, and the gap between layers is silent",
         "dur %s s (asked 0.25 + 0.5 + 0.35 = 0.85), gap peak %s" % (f(r["dur_s"], 3), f(gap, 9)),
         "dur_s == 0.85 within a sample, and the 0.30-0.45 s window is silence: the ear hears a "
         "SEQUENCE because there is a gap, so a mixer that pads at the head is a mixer",
         abs(r["dur_s"] - 0.85) <= 1.0 / SR and gap < 1e-6)
    gate("mix_layers_at: the mix's loudness sits between its layers' loudnesses",
         "mix %s LUFS, layers %s / %s LUFS, spans %s" % (
             f(r["lufs"], 2), f(r["layers"][0]["lufs_in"], 2), f(r["layers"][1]["lufs_in"], 2),
             json.dumps(r["spans_s"])),
         "min <= mix <= max, and spans_s reports each layer's placement (the seam law for a "
         "bed with events needs to know where the events are)",
         min(l["lufs_in"] for l in r["layers"]) <= r["lufs"] <= max(l["lufs_in"] for l in r["layers"])
         and r["spans_s"] == [[0.0, 0.25], [0.5, 0.85]])
    twin = wave(0.5, 1000.0, 0.2)
    y2, r2 = kit.mix_layers_at([twin, twin], SR)
    ym, rm = kit.mix_layers_at([twin, twin], SR, mode="max")
    gate("mix_layers_at: summing is not free, and peak-picking is (sum_cost_db is the price)",
         "two identical layers: sum peak %s dBFS, sum_cost %s dB | mode=max: peak %s dBFS, "
         "sum_cost %s dB" % (f(r2["peak_dbfs"], 2), f(r2["sum_cost_db"], 2),
                             f(rm["peak_dbfs"], 2), f(rm["sum_cost_db"], 2)),
         "sum_cost 6.02 dB for two identical layers (the exact +6.02 of a sum of equals) and "
         "-0.0 for max: the level lane owns the ceiling, and this op has to report what the "
         "summing cost before it gets there",
         near(r2["sum_cost_db"], 6.02, 0.02) and near(rm["sum_cost_db"], 0.0, 0.02)
         and near(rm["peak_dbfs"], r2["layers"][0]["peak_out_dbfs"], 0.02))
    hot = wave(0.9, 1000.0, 0.2)
    y3, r3 = kit.mix_layers_at([hot, hot, hot], SR)
    gate("mix_layers_at: a mix that arrives on the rail says so (n_clipped is a gain finding)",
         "three layers at 0.9: peak %s dBFS, sum_cost %s dB, samples over full scale %d" % (
             f(r3["peak_dbfs"], 2), f(r3["sum_cost_db"], 2), r3["n_clipped"]),
         "peak > 0 dBFS and n_clipped > 0 reported by the MIX: the lane de-rails it afterwards, "
         "but a mix that arrives on the rail is a mix whose layers were too hot",
         r3["peak_dbfs"] > 0.0 and r3["n_clipped"] > 0 and r3["sum_cost_db"] > 9.0)
    yl, rl = kit.mix_level(y3, SR, target=-16.0, ceiling_dbfs=-0.9, max_rounds=16,
                           max_gain_step_db=12.0)
    al = kit.analyze(yl, SR, label="hot mix", ceiling_dbfs=-0.9, target_lufs=-16.0)
    gate("mix_layers_at: the level lane, not the mixer, owns the ceiling",
         "hot mix %s dBFS through mix_level: out %s LUFS, peak %s dBFS, true peak %s dBFS, "
         "hard defects %s" % (f(r3["peak_dbfs"], 2), f(rl["lufs_out"], 2), f(rl["peak_dbfs"], 2),
                              f(al["true_peak_dbfs"], 2),
                              ", ".join(d["kind"] for d in al["defects"]
                                        if d["severity"] == "hard") or "none"),
         "peak <= -0.9 dBFS, no clipping / true_peak_over row: the mixer reports the rail and the "
         "lane (declip, capped gain, ceiling pull) fixes it, which is the order the ears asked for",
         rl["peak_dbfs"] <= -0.9 and not [d for d in al["defects"]
                                          if d["severity"] == "hard"])
    bed = wave(0.2, 700.0, 1.0)
    voice = wave(0.2, 300.0, 0.3)
    for gain, want_audible, tag in ((12.0, True, "over"), (-12.0, False, "under")):
        yv, rv = kit.mix_layers_at([bed, voice], SR, offsets_s=[0.0, 0.4],
                                   gains_db=[0.0, gain], names=["bed", "voice"])
        ev = [l for l in rv["layers"] if l["role"] == "event"][0]
        bd = [l for l in rv["layers"] if l["role"] == "bed"][0]
        gate("mix_layers_at: rise_db measures audibility (a voice %s dB %s the bed)" % (
                abs(gain), tag),
             "rise %s dB, audible %s (floor %s) | bed role %s, rise %s" % (
                 f(ev["rise_db"], 2), rv["audible"], f(rv["audible_min_db"], 1),
                 bd["role"], bd["rise_db"]),
         "a layer %s dB %s the bed rises about %s dB and is audible=%s; and the BED is never "
         "judged for rise (measured: a quiet 1.0 s bed under a 0.3 s voice at +12 dB reads "
         "-4.05 dB, because removing the bed leaves only the loud voice in the window)" % (
             abs(gain), tag, abs(gain), want_audible),
         rv["audible"] is want_audible and ev["rise_db"] is not None
         and (ev["rise_db"] >= 9.0 if gain > 0 else ev["rise_db"] <= 1.0)
         and bd["role"] == "bed" and bd["rise_db"] is None)
    yd, rd = kit.mix_layers_at([bed, np.zeros((1, int(0.3 * SR)), "float64")], SR,
                               offsets_s=[0.0, 0.4], names=["bed", "dead"])
    gate("mix_layers_at: a silent layer is caught by the audibility law, not by a guess",
         "bed + silent event: rise %s dB, audible %s" % (
             f(rd["min_rise_db"], 2), rd["audible"]),
         "rise 0.00 and audible False: a layer that adds nothing is a bug in the recipe, and "
         "the same law is the number behind 'I still don't quite hear steps in the step series'",
         rd["min_rise_db"] == 0.0 and rd["audible"] is False)
    # The audibility floor is PER LAYER. Measured on the P0.3e arm-A smoke
    # (2026-12-09): the forest's three birds rose 1.26/1.79/2.16 dB at -3 dB over
    # the bed and its two leaf rustles 1.22/0.91 at -5 dB, and the row's single
    # 1.0 dB floor failed the TEXTURE layer by the event's law. The bird is the
    # event the ear is asked to find; the rustle is the floor it stands on, and the
    # tavern's laugh is a shape under its bed on purpose.
    y10, r10 = kit.mix_layers_at([bed, voice], SR, offsets_s=[0.0, 0.4],
                                 gains_db=[0.0, -12.0], names=["bed", "texture"],
                                 audible_min_db=1.0, min_rise_db=[None, 0.2])
    ev10 = [l for l in r10["layers"] if l["role"] == "event"][0]
    bd10 = [l for l in r10["layers"] if l["role"] == "bed"][0]
    _y11, r11 = kit.mix_layers_at([bed, voice], SR, offsets_s=[0.0, 0.4],
                                  gains_db=[0.0, -12.0], names=["bed", "texture"],
                                  audible_min_db=1.0)
    gate("mix_layers_at: the audibility floor is PER LAYER, verdict = the smallest margin",
         "rise %s dB | row floor 1.0: audible %s, margin %s | layer floor 0.2: audible %s, "
         "margin %s | bed floor %s" % (
             f(ev10["rise_db"], 2), r11["audible"], f(r11["min_margin_db"], 2),
             r10["audible"], f(r10["min_margin_db"], 2), bd10["min_rise_db"]),
         "ONE rise, two verdicts: it FAILS a 1.0 dB floor and PASSES a 0.2 dB floor, "
         "min_margin_db == rise - floor, and the bed keeps floor None (a bed is never judged). "
         "This is the forest's rustle at 0.6 and its bird at the row's own 1.0",
         r11["audible"] is False and r10["audible"] is True
         and abs(r10["min_margin_db"] - (ev10["rise_db"] - 0.2)) <= 0.02
         and ev10["min_rise_db"] == 0.2 and bd10["min_rise_db"] is None
         and bd10["audible"] is None)
    _y12, r12 = kit.mix_layers_at([bed, voice], SR, offsets_s=[0.0, 0.4],
                                  gains_db=[0.0, -12.0], names=["bed", "texture"],
                                  min_rise_db=0.1)
    gate("mix_layers_at: a SCALAR floor is the row floor for every judged layer (the old law)",
         "scalar 0.1 dB: floors %s, audible %s, margin %s" % (
             [l["min_rise_db"] for l in r12["layers"]], r12["audible"],
             f(r12["min_margin_db"], 2)),
         "the event's floor is the scalar 0.1, the bed's stays None, and the 0.24 dB rise clears "
         "it: a spec that names no per-layer floor behaves exactly as it did before",
         r12["layers"][1]["min_rise_db"] == 0.1 and r12["layers"][0]["min_rise_db"] is None
         and r12["audible"] is True and abs(r12["min_margin_db"] - 0.14) <= 0.02)
    try:
        kit.mix_layers_at([bed, voice], SR, min_rise_db=[0.5])
        raised = ""
    except ValueError as exc:
        raised = str(exc)
    gate("mix_layers_at refuses a floor count that does not match by name", raised[:44],
         "ValueError naming '2 layers, 1 floors'", "2 layers, 1 floors" in raised)
    # The take reference's knobs are the ROW's (gm_set.take_reference). Measured on
    # the 2026-12-09 smoke: the defaults' -3 dBFS reference ceiling capped the tavern's
    # hearth take (+19.97 dB needed, peak_in -21.09), reported it limited at -27.98,
    # and the four takes spread 2.02 dB over the 1.0 dB gate - a row failing on a knob
    # it had no way to turn.
    import gm_set  # gates_layers imports this further down; the knob gate needs it here
    sp = {"defaults": {"layer_ref_lufs": -30.0, "layer_ref_ceiling_dbfs": -3.0,
                       "layer_ref_max_gain_db": 24.0}}
    k0 = gm_set.take_reference({}, sp)
    k1 = gm_set.take_reference({"layer_ref_ceiling_dbfs": -0.9, "layer_ref_max_gain_db": 30.0}, sp)
    k2 = gm_set.take_reference({"layer_ref_lufs": -26.0}, sp)
    gate("take_reference: the row turns the take-reference knobs, the defaults back them",
         "row none: ref %s ceiling %s cap %s | row -0.9/30: ceiling %s cap %s | row ref -26: "
         "ref %s, ceiling %s" % (
             k0["ref_lufs"], k0["ceiling_dbfs"], k0["max_gain_db"], k1["ceiling_dbfs"],
             k1["max_gain_db"], k2["ref_lufs"], k2["ceiling_dbfs"]),
         "a row that names no knob gets the defaults (-30 / -3.0 / 24); a row that names a "
         "-0.9 ceiling and a 30 dB cap gets them, and the ceiling of a 14 s bed with a "
         "crackle in it is NOT the ceiling of a 0.4 s sword hit; a row that moves the "
         "reference leaves the other knobs alone",
         (k0["ref_lufs"], k0["ceiling_dbfs"], k0["max_gain_db"]) == (-30.0, -3.0, 24.0)
         and k1["ceiling_dbfs"] == -0.9 and k1["max_gain_db"] == 30.0
         and k1["ref_lufs"] == -30.0 and k2["ref_lufs"] == -26.0
         and k2["ceiling_dbfs"] == -3.0 and k2["compress"] is False)
    # REFERENCE FIRST, THEN PLACE (gm_set.place_layer, and render_layers' order). The
    # 2026-12-09 tavern smoke: murmur_a ARRIVED at -31.83 LUFS (a healthy crowd), the
    # row's 5.2 kHz lowpass and 8 m of ISO 9613-1 air spent ~28 dB of it, and the
    # reference - asked to put the source back - needed +30.28 dB. Over the 24 dB cap,
    # so the row died on "a take this quiet is a failed render" while the quietness was
    # the ROW'S OWN PLACEMENT. A take-reference cap is a law about GENERATION.
    lay_far = {"onset": False, "distance_m": 8.0,
               "ops": [{"op": "lowpass", "params": {"fc": 5200.0, "order": 4}}]}
    src_far = noise(2.0, seed=31, level=0.05)
    xpre, _ = gm_set.prep_layer(lay_far, src_far, SR, sp, SR, place=False)
    xpost, _ = gm_set.prep_layer(lay_far, src_far, SR, sp, SR)
    _op, rp_pre = kit.match_takes([xpre], SR, ref_lufs=-30.0, ceiling_dbfs=-3.0,
                                  max_gain_db=60.0, names=["pre"])
    _op2, rp_post = kit.match_takes([xpost], SR, ref_lufs=-30.0, ceiling_dbfs=-3.0,
                                    max_gain_db=60.0, names=["post"])
    g_pre = float(rp_pre["takes"][0]["gain_db"])
    g_post = float(rp_post["takes"][0]["gain_db"])
    gate("the take reference runs BEFORE the placement: a far source is a placement, not a failed render",
         "one source, two orders: referenced SHAPED (placement last) needs %+.2f dB; referenced "
         "PLACED (8 m of air + the 5.2 kHz lowpass first) needs %+.2f dB - that is %+.2f dB "
         "more, and the row's cap is 24.0" % (g_pre, g_post, g_post - g_pre),
         "placement (kit.air_absorb / kit.apply_room, the recipe's `distance_m` = 'setting the "
         "source far away') comes AFTER the reference, so the reference cap stays a law about "
         "the RENDER and the row's distance is free to attenuate. Measured on the smoke's own "
         "take: -31.83 LUFS in, +30.28 dB demanded, refused",
         g_pre <= 24.0 and g_post > 24.0 and (g_post - g_pre) >= 8.0)
    bed_far = noise(2.0, seed=33, level=0.002)
    try:
        _b0, r0 = gm_set.reference_bed({}, sp, bed_far, SR)
        dref, refused = "accepted at %+.2f dB" % r0["gain_db"], False
    except ValueError as exc:
        dref, refused = str(exc)[:56], True
    _b1, r1b = gm_set.reference_bed({"layer_ref_max_gain_db": 40.0}, sp, bed_far, SR)
    gate("reference_bed rides the ROW's reference knobs (a bed placed at 5-9 m needs its row's cap)",
         "bed at %s LUFS | defaults cap 24: %s | row knob cap 40: accepted, gain %+.2f dB, out "
         "%s LUFS" % (round(r1b["lufs_in"], 2), dref, r1b["gain_db"], r1b["lufs_out"]),
         "the bed of a layered asset is referenced on the SAME knobs as its takes "
         "(gm_set.take_reference): with reference-before-placement the bed arrives at the placed "
         "level, so the row that places its sources 9 m out is the row that knows how much gain "
         "the bed is owed - the defaults' 24 dB cap refuses it",
         refused and abs(float(r1b["lufs_out"]) + 30.0) <= 0.5)
    yg, rg = kit.mix_layers_at([bed, voice], SR, offsets_s=[0.0, 0.4],
                               gains_db=[0.0, 12.0], names=["bed", "voice"])
    evg = [l for l in rg["layers"] if l["role"] == "event"][0]
    gate("mix_layers_at: gains are dB, and the report shows the layer at its new level",
         "voice at +12.00 dB: peak_out %s dBFS (source %s dBFS + 12.00)" % (
             f(evg["peak_out_dbfs"], 2), f(kit.peak_dbfs(voice), 2)),
         "peak_out == source peak + gain within 0.02 dB",
         abs(evg["peak_out_dbfs"] - (kit.peak_dbfs(voice) + 12.0)) <= 0.02)
    panned = wave(0.3, 900.0, 0.3)
    yp, rp = kit.mix_layers_at([np.stack([bed[0], bed[0] * 0.6]), panned], SR,
                               offsets_s=[0.0, 0.3], pans=[None, -0.8], names=["bed", "left"])
    seg_l = yp[0, int(0.3 * SR):int(0.6 * SR)]
    seg_r = yp[1, int(0.3 * SR):int(0.6 * SR)]
    yone, _r1 = kit.mix_layers_at([panned], SR, pans=[-0.8])
    rms_in = float(np.sqrt(np.mean(panned ** 2)))
    rms_out = float(np.sqrt(np.mean(yone[0] ** 2 + yone[1] ** 2)))
    gate("mix_layers_at: a mono layer in a stereo bed is promoted, and pan is equal-power",
         "mix %d ch, layer window L peak %s vs R peak %s | pan -0.8 alone: total RMS %s -> %s dBFS "
         "(source %s)" % (
             yp.shape[0], f(float(np.max(np.abs(seg_l))), 4), f(float(np.max(np.abs(seg_r))), 4),
             f(20 * np.log10(max(rms_in, 1e-12)), 2), f(20 * np.log10(max(rms_out, 1e-12)), 2),
             f(kit.rms_dbfs(panned), 2)),
         "2 channels, the panned layer's energy on the left (pan -0.8), and its TOTAL power "
         "preserved within 0.1 dB (cos^2 + sin^2 = 1: pan PLACES, it does not attenuate - the "
         "measure is L^2 + R^2, not the channel average, which would read -3.01 dB for a "
         "correct pan). This is the tavern lever - voices spread around a room, not a wall of "
         "mush in the middle",
         yp.shape[0] == 2 and float(np.max(np.abs(seg_l))) > float(np.max(np.abs(seg_r)))
         and abs(20 * np.log10(max(rms_out, 1e-12)) - 20 * np.log10(max(rms_in, 1e-12))) <= 0.1
         and [l["role"] for l in rp["layers"]] == ["bed", "event"])
    # a layer's AUDIBILITY cannot depend on where it sits in the field: kit.pan is
    # equal-power (gated above) while kit.lufs averages the channels' power (the
    # mono-compatible reading), so a naive rise measure punishes a panned layer by
    # up to 3.01 dB. Measured on the first layer run: the forest bird at -3 dB over
    # its bed rose 0.79 dB, not the 1.76 dB the arithmetic promises.
    (brz, erz), _ = kit.match_takes([noise(2.0, seed=11, level=0.15), noise(0.4, seed=5, level=0.15)],
                                    SR, ref_lufs=-30.0, max_gain_db=40.0, names=["bed", "evt"])
    rises_p, lufs_p = [], []
    for pn in (None, -0.9, -0.35, 0.0, 0.35, 0.9):
        _y, rp2 = kit.mix_layers_at([brz, erz], SR, offsets_s=[0.0, 1.0], gains_db=[0.0, -3.0],
                                    pans=[None, pn], names=["bed", "evt"])
        ev = [l for l in rp2["layers"] if l["name"] == "evt"][0]
        rises_p.append(ev["rise_db"])
        lufs_p.append(ev["lufs_in"])
    panned = [v for pn, v in zip((None, -0.9, -0.35, 0.0, 0.35, 0.9), rises_p) if pn is not None]
    spread_rise = max(panned) - min(panned)
    split_tax = round(lufs_p[0] - min(lufs_p[1:]), 2)
    gate("mix_layers_at: a layer's rise is PAN-INVARIANT, and an equal-power pan costs the "
         "mono-compat meter a constant 3.01 dB",
         "pan %s: rise %s dB (spread %s) | the layer's own LUFS on the meter: unpanned %s, panned "
         "%s (the split tax %s dB)" % (
             ",".join(str(v) for v in (-0.9, -0.35, 0.0, 0.35, 0.9)),
             ",".join(str(v) for v in panned), f(spread_rise, 3), f(lufs_p[0], 2),
             ",".join(str(v) for v in lufs_p[1:]), f(split_tax, 2)),
         "rise spread <= 0.05 dB and the split tax 3.01 +/- 0.05 dB: kit.pan is equal-power "
         "(cos^2+sin^2 = 1) while kit.lufs AVERAGES the channels' power, so a mono layer promoted "
         "by a pan reads 3.01 dB quiet on that meter at EVERY position - a constant tax, not a "
         "position effect. The rise is therefore measured on the pan-neutral mix, so a layer at "
         "-3 dB over the bed raises it by 1.76 dB wherever it sits (the tavern spreads six "
         "sources across the room and each has to stay audible at its own dB)",
         spread_rise <= 0.05 and abs(split_tax - 3.01) <= 0.05)
    ym2, rm2 = kit.mix_layers_at([crunch, grunt], SR)
    gate("mix_layers_at: mono layers with no pan stay mono (the contract's one-shot is mono)",
         "%d channels" % ym2.shape[0], "1 channel: a mono SFX stays mono until the room makes it stereo",
         ym2.shape[0] == 1 and rm2["n"] == 2)
    bird = wave(0.15, 3000.0, 0.3)
    _x0, r0 = kit.mix_layers_at([bed, bird], SR, offsets_s=[0.0, 0.9], names=["bed", "bird"])
    xw, rw = kit.mix_layers_at([bed, bird], SR, offsets_s=[0.0, 0.9], names=["bed", "bird"],
                               wrap_s=1.0)
    head0 = bandfrac(_x0[:, :int(0.2 * SR)], 2500.0, 3600.0)
    head1 = bandfrac(xw[:, :int(0.2 * SR)], 2500.0, 3600.0)
    seam = float(np.abs(xw[:, 0] - xw[:, -1]).max())
    own = float(np.abs(np.diff(xw)).max())
    gate("mix_layers_at: wrap_s keeps the loop the loop's length and re-enters the event at the head",
         "no wrap: dur %s s, head event frac %s | wrap_s 1.0: dur %s s, wrapped %d, head event "
         "frac %s" % (f(r0["dur_s"], 3), f(head0, 4), f(rw["dur_s"], 3), rw["n_wrapped"], f(head1, 4)),
         "the wrapped mix is EXACTLY the loop's length and the event's tail shows up at the head "
         "(frac >= 0.20 against <= 0.01): a bird call that starts before the seam must not be cut "
         "in half, and an event that stops at the loop's end is a hole the ear hears every cycle",
         rw["dur_s"] == 1.0 and rw["n_wrapped"] == 1 and head1 >= 0.20 and head0 <= 0.01)
    gate("mix_layers_at: the wrapped event does not click at the seam (the loop law, at unit scale)",
         "seam step %s vs the file's own worst step %s (ratio %s)" % (
             f(seam, 5), f(own, 5), f(seam / own, 3)),
         "ratio <= 2.0, the same law as the game set's loop_join_slope_max: measured exactly "
         "1.000, so the wrap step IS an ordinary adjacent sample step of this material",
         seam / own <= 2.0)
    xi, ri = kit.mix_layers_at([bed, wave(0.15, 3200.0, 0.25)], SR, offsets_s=[0.0, 0.45],
                               names=["bed", "bird"], wrap_s=1.0)
    gate("mix_layers_at: an event inside a wrapped loop is judged, the bed is not",
         "min_rise %s dB, audible %s, wrapped %d, roles %s" % (
             f(ri["min_rise_db"], 2), ri["audible"], ri["n_wrapped"],
             ",".join(l["role"] for l in ri["layers"])),
         "rise ~3.6 dB, audible True, roles bed,event: the forest bed's shape (wind loop + an "
         "occasional call) is measured the same way whether the call is inside the loop or across "
         "its seam",
         ri["audible"] is True and ri["min_rise_db"] >= 3.0 and ri["n_wrapped"] == 0
         and [l["role"] for l in ri["layers"]] == ["bed", "event"])
    for wv, wants in ((0.0, "must be positive"), (-1.0, "must be positive"),
                      (0.01, "shorter than one loudness window")):
        try:
            kit.mix_layers_at([bed, bird], SR, wrap_s=wv)
            raised = ""
        except ValueError as exc:
            raised = str(exc)
        gate("mix_layers_at refuses wrap_s %s by name" % wv, raised[:44],
             "ValueError naming %r" % wants, wants in raised)
    mono2 = [crunch, grunt]
    stereo2 = [crunch, np.stack([grunt[0], grunt[0]])]
    for lset, kw, why, wants in (
            (mono2, dict(offsets_s=[0.0, -0.1]), "a negative offset", "offset must be >= 0"),
            (mono2, dict(offsets_s=[0.0]), "an offset count mismatch", "2 layers, 1 offsets"),
            (mono2, dict(gains_db=[0.0, float("nan")]), "a non-finite gain",
             "gain must be finite dB"),
            (mono2, dict(pans=[None, 2.0]), "a pan outside -1..1", "pan must be -1..1"),
            (stereo2, dict(pans=[None, 0.0]), "pan on a stereo layer",
             "is stereo, so pan is refused"),
            (mono2, dict(mode="add"), "an unknown mode", "mode must be")):
        try:
            kit.mix_layers_at(lset, SR, **kw)
            raised = ""
        except ValueError as exc:
            raised = str(exc)
        gate("mix_layers_at refuses %s by name" % why, raised[:44],
             "ValueError naming %r" % wants, wants in raised)
    try:
        kit.mix_layers_at([], SR)
        raised = ""
    except ValueError as exc:
        raised = str(exc)
    gate("mix_layers_at refuses no layers by name", raised[:44], "ValueError naming 'no layers'",
         "no layers" in raised)
    try:
        kit.mix_layers_at([crunch, np.zeros((1, 0), "float64")], SR)
        raised = ""
    except ValueError as exc:
        raised = str(exc)
    gate("mix_layers_at refuses an empty layer by name", raised[:44],
         "ValueError naming 'is empty'", "is empty" in raised)
    bad = np.array([[np.nan, 0.1, 0.2]], "float64")
    try:
        kit.mix_layers_at([crunch, bad], SR)
        raised = ""
    except ValueError as exc:
        raised = str(exc)
    gate("mix_layers_at refuses a non-finite layer by name", raised[:44],
         "ValueError naming 'non-finite'", "non-finite" in raised)
    note("mix_layers_at: measured teeth (this run) - two identical layers sum to +6.02 dB, three "
         "at 0.9 peak land at +8.63 dBFS with 7600 samples over full scale, a voice 12 dB over a "
         "bed rises 11.88 dB, 12 dB under it rises 0.24 dB (audible False), a silent layer rises "
         "0.00, and a full-span bed is reported as role 'bed' with no rise. On the game set the "
         "law is the row knob audible_min_db: a composite one-shot (crunch + delayed grunt) wants "
         "each layer heard, and a tavern bed wants individual voices NOT heard (the owner's "
         "'the indiscernible part is important'), so its rows set the floor low and the bed's own "
         "steadiness is what the loop gates judge")
    # ---- the take reference (kit.match_takes, gm_set.prep_layer): the recipe's dB
    # numbers need ONE reference under them. The first layer run (2026-12-09, arm A)
    # measured the alternative: one recipe's raw renders at a 25 dB spread, a mix
    # that arrived with samples OVER FULL SCALE on the rows whose layer asks +3 dB,
    # a layer rise reported at 38.74 dB (not audibility: two takes with nothing in
    # common), a HARD defect row on arm A's step_sneak, and a crash because
    # the forest wind bed is stereo and the recipe asked for a pan.
    import gm_set  # the lane's own laws (prep_layer) are gated here: no GPU needed

    loud, quiet = noise(2.0, seed=3, level=0.2), sine(0.002, 1000.0, 2.0)
    _o1, rr = kit.match_takes([loud, quiet], SR, ref_lufs=-30.0, max_gain_db=40.0,
                              names=["loud", "quiet"])
    gate("match_takes: a 33 dB spread of takes lands on one reference (the recipe's arithmetic needs it)",
         "in %s / %s LUFS (spread %s dB) -> out %s / %s LUFS (spread %s dB), gains %s / %s dB" % (
             f(rr["takes"][0]["lufs_in"], 2), f(rr["takes"][1]["lufs_in"], 2),
             f(rr["spread_in_db"], 2), f(rr["takes"][0]["lufs_out"], 2),
             f(rr["takes"][1]["lufs_out"], 2), f(rr["spread_out_db"], 2),
             sg(rr["takes"][0]["gain_db"]), sg(rr["takes"][1]["gain_db"])),
         "spread_out <= 0.5 dB, every take within 0.3 dB of the -30 reference, and the loud take "
         "comes DOWN while the quiet one comes UP: the game set's raw renders sit at -43.7..-18.5 "
         "LUFS, so a take's gain_db is only a recipe on top of a level the render chose",
         rr["spread_out_db"] <= 0.5 and rr["spread_in_db"] >= 30.0
         and all(abs(t["lufs_out"] + 30.0) <= 0.3 for t in rr["takes"])
         and rr["takes"][0]["gain_db"] < 0.0 < rr["takes"][1]["gain_db"])
    gate("match_takes: the gain is PLAIN, so the peak moves exactly with the loudness (the loop seam laws cannot move)",
         " | ".join("%s: peak %s->%s dBFS, lufs %s->%s (peak move %s, lufs move %s)" % (
             t["name"], f(t["peak_in_dbfs"], 2), f(t["peak_out_dbfs"], 2), f(t["lufs_in"], 2),
             f(t["lufs_out"], 2), f(t["peak_out_dbfs"] - t["peak_in_dbfs"], 2),
             f(t["lufs_out"] - t["lufs_in"], 2)) for t in rr["takes"]),
         "peak move == loudness move within 0.05 dB for every take: the reference is a global "
         "gain, not a compressor, and the loop lane's seam laws (join slope, head/tail level "
         "step, band step at the wrap) are RATIOS of one file, which a gain cancels",
         all(abs((t["peak_out_dbfs"] - t["peak_in_dbfs"]) - (t["lufs_out"] - t["lufs_in"])) <= 0.05
             for t in rr["takes"]))
    spk = spike(sine(0.0032, 1000.0, 1.0), 0.4, 0.95)
    _o2, rr2 = kit.match_takes([spk], SR, ref_lufs=-30.0, ceiling_dbfs=-6.0,
                               max_gain_db=40.0, names=["spiky"])
    t2 = rr2["takes"][0]
    gate("match_takes: the peak ceiling wins over the reference and the shortfall is reported (limited)",
         "in %s LUFS at %s dBFS peak: gain %s dB (the ceiling's room, not the %s dB the reference "
         "asked), out %s LUFS at %s dBFS, limited %s" % (
             f(t2["lufs_in"], 2), f(t2["peak_in_dbfs"], 2), f(t2["gain_db"], 2),
             f(-30.0 - t2["lufs_in"], 2), f(t2["lufs_out"], 2), f(t2["peak_out_dbfs"], 2),
             t2["limited"]),
         "gain == ceiling_dbfs - peak_in, lufs_out stays UNDER the reference, limited True: the "
         "report says 'this take needs a LOUDER RENDER' by name, and never fakes the level with "
         "a gain that would put the take on the rail (the anti-brick law of P0.3d)",
         t2["limited"] is True and abs(t2["gain_db"] - (-6.0 - t2["peak_in_dbfs"])) <= 0.05
         and t2["lufs_out"] < -30.0 and t2["peak_out_dbfs"] <= -5.9)
    _o3, rr3 = kit.match_takes([loud, quiet], SR, ref_lufs=-30.0, max_gain_db=40.0,
                               names=["loud", "quiet"], refs=[-30.0, None])
    gate("match_takes: refs=[None] passes a take through (a recipe can keep one layer's own level)",
         "n_referenced %d, n_skipped %d, quiet: %s LUFS in and %s out, gain %s dB" % (
             rr3["n_referenced"], rr3["n_skipped"], f(rr3["takes"][1]["lufs_in"], 2),
             f(rr3["takes"][1]["lufs_out"], 2), f(rr3["takes"][1]["gain_db"], 2)),
         "skipped True, samples untouched (identical LUFS), n_referenced 1: take_ref_lufs false "
         "is a recipe's way of saying 'this one is meant to be quiet at its own level'",
         rr3["takes"][1]["skipped"] is True and rr3["takes"][1]["lufs_out"] == rr3["takes"][1]["lufs_in"]
         and rr3["n_skipped"] == 1 and rr3["n_referenced"] == 1)
    for kw, wants, why in (
            (dict(ref_lufs=-30.0, max_gain_db=24.0, names=["loud", "quiet"]), "over the",
             "a take needing more than the gain cap"),
            (dict(ref_lufs=5.0), "ref_lufs must be -90..0", "a reference above full scale"),
            (dict(ceiling_dbfs=5.0), "ceiling_dbfs must be -60..0", "a ceiling above full scale"),
            (dict(names=["only-one"]), "2 takes, 1 names", "a name count mismatch"),
            (dict(refs=[-30.0]), "2 takes, 1 refs", "a ref count mismatch")):
        try:
            kit.match_takes([loud, quiet], SR, **kw)
            raised = ""
        except ValueError as exc:
            raised = str(exc)
        gate("match_takes refuses %s by name" % why, raised[:52],
             "ValueError naming %r" % wants, wants in raised)
    for xs, wants, why in (([], "no takes", "no takes at all"),
                           ([sine(0.2, 1000.0, 0.02)], "shorter than one loudness window",
                            "a take under one 400 ms loudness window")):
        try:
            kit.match_takes(xs, SR)
            raised = ""
        except ValueError as exc:
            raised = str(exc)
        gate("match_takes refuses %s by name" % why, raised[:52],
             "ValueError naming %r" % wants, wants in raised)
    try:
        kit.match_takes([loud], 0)
        raised = ""
    except ValueError as exc:
        raised = str(exc)
    gate("match_takes refuses a zero sample rate by name", raised[:52],
         "ValueError naming 'sr must be positive'", "sr must be positive" in raised)
    (br, er), _ = kit.match_takes([noise(2.0, seed=11, level=0.15), noise(0.4, seed=5, level=0.15)],
                                  SR, ref_lufs=-30.0, max_gain_db=40.0, names=["bed", "evt"])
    worst = 0.0
    tbl = []
    for g in (-9.0, -7.0, -5.0, -3.0, 3.0):
        _y, rg = kit.mix_layers_at([br, er], SR, offsets_s=[0.0, 1.0], gains_db=[0.0, g],
                                   names=["bed", "evt"])
        want = 10.0 * math.log10(1.0 + 10.0 ** (g / 10.0))
        got_r = [l for l in rg["layers"] if l["name"] == "evt"][0]["rise_db"]
        worst = max(worst, abs(got_r - want))
        tbl.append("%+.1f dB -> measured %s, arithmetic %s" % (g, f(got_r, 2), f(want, 2)))
    gate("the reference makes the rise arithmetic TRUE: 10*log10(1+10^(g/10)) is the recipe's table",
         "; ".join(tbl) + " | worst error %s dB" % f(worst, 2),
         "every measured rise within 0.30 dB of the arithmetic: this is how the forest's 'an "
         "occasional bird, audible but not the story' is -3 dB (1.76) and the tavern's "
         "'indiscernible laugh, far away' is -9 dB (0.46), and the table is only true when the "
         "takes start on one reference (the first layer run measured 38.74 dB on unreferenced ones)",
         worst <= 0.30)
    ysum, rs0 = kit.mix_layers_at([br, er], SR, offsets_s=[0.0, 0.0], names=["bed", "evt"])
    rise0 = round(kit.lufs(ysum[:, :int(0.4 * SR)], SR) - kit.lufs(br[:, :int(0.4 * SR)], SR), 2)
    gate("two referenced, decorrelated takes at 0 dB sum to +3.01 dB of loudness (what the rail gate prices)",
         "bed %s LUFS -> mix %s LUFS over the shared 0.4 s span: rise %s dB" % (
             f(kit.lufs(br[:, :int(0.4 * SR)], SR), 2),
             f(kit.lufs(ysum[:, :int(0.4 * SR)], SR), 2), f(rise0, 2)),
         "rise 3.01 +/- 0.30 dB: EQUAL layers (the reference's whole point) sum in POWER, so a "
         "recipe that stacks N layers at 0 dB pays 10*log10(N) dB of peak, and mix_layers_at's "
         "n_clipped/peak_dbfs is where that is collected before the level lane",
         abs(rise0 - 3.01) <= 0.30)
    stereo = np.stack([sine(0.30, 900.0, 0.5), sine(0.24, 1100.0, 0.5)])
    pm, _ = gm_set.prep_layer({"pan": -0.6, "onset": False}, stereo, SR, {"defaults": {}}, SR)
    ps, _ = gm_set.prep_layer({"onset": False}, stereo, SR, {"defaults": {}}, SR)
    gate("prep_layer: a take that asks for a pan is folded to mono, a take that does not keeps stereo",
         "in %d channels | pan -0.6: %d channel(s) | no pan: %d channels" % (
             gm_set.np2d(stereo), gm_set.np2d(pm), gm_set.np2d(ps)),
         "2, 1, 2: pan is a MONO-to-stereo placement, so a panned take is a point in the field "
         "(the row's room, applied to the whole mix, is what gives it width); kit.mix_layers_at "
         "refuses to pan a stereo pair and the first layer run crashed on the forest wind bed",
         gm_set.np2d(stereo) == 2 and gm_set.np2d(pm) == 1 and gm_set.np2d(ps) == 2)
    src = sine(0.5, 440.0, 1.0)
    yfx, _ = gm_set.prep_layer({"trim_s": 0.113, "onset": False, "edge_ms": 6.0}, src, SR,
                               {"defaults": {}}, SR)
    yraw, _ = gm_set.prep_layer({"trim_s": 0.113, "onset": False, "edge_ms": 0.0}, src, SR,
                                {"defaults": {}}, SR)
    qbed = noise(1.0, seed=9, level=0.05)
    mfx, rfx = kit.mix_layers_at([qbed, yfx], SR, offsets_s=[0.0, 0.3], names=["bed", "hit"])
    mraw, rraw = kit.mix_layers_at([qbed, yraw], SR, offsets_s=[0.0, 0.3], names=["bed", "hit"])
    afx, araw = kit.analyze(mfx, SR), kit.analyze(mraw, SR)
    defrows = lambda a: sorted(set("%s/%s" % (d["kind"], d["severity"]) for d in a["defects"]))
    raww = rowat(araw, "worst_step")
    gate("prep_layer fades a trim_s crop, so the crop edge is not the file's worst step (teeth both sides)",
         "edge_ms 6.0: rows %s | edge_ms 0.0: rows %s, worst_step at %s s, step %s against the "
         "bed's p99 %s (the same crop, no fade)" % (
             ",".join(defrows(afx)) or "none", ",".join(defrows(araw)) or "none",
             (raww or {}).get("at_s", "-"), f(float(np.abs(np.diff(mraw[0])).max()), 3),
             f(float(np.percentile(np.abs(np.diff(mraw[0])), 99)), 4)),
         "with the fade: NO defect rows at all; without it: the crop edge IS the file's worst step "
         "(5x the bed's 99th-percentile step). The honest label is worst_step/info, not click - "
         "measured, the click law does not fire on a burst edge, so this is a pointer an editor "
         "follows, and 6 ms of equal-power ramp erases it (the owner's step rows are exactly the "
         "rows whose takes are cropped to 0.2-0.3 s)",
         not defrows(afx) and raww is not None
         and float(np.abs(np.diff(mraw[0])).max()) > 4.0 * float(
             np.percentile(np.abs(np.diff(mraw[0])), 99)))
    # KEEP-IF-BETTER (gm_set.keep_flatten): the flatten is a tool, the bed's
    # STEADINESS is the law. The P0.3e tavern smoke (2026-12-09) measured the case
    # the lane used to ship: a bed at sag -2.58 dB came out at -2.64, so the op
    # moved the bed 0.06 dB AWAY from steady and the gate fired on the op. These
    # numbers are the measured reports, both directions.
    for lv, want, why in (
            ({"changed": True, "sag_db_in": -2.58, "sag_db_out": -2.64}, False,
             "the tavern bed moved 0.06 dB the wrong way"),
            ({"changed": True, "sag_db_in": -17.26, "sag_db_out": -10.85}, True,
             "the dungeon bed moved 6.41 dB toward steady"),
            ({"changed": True, "sag_db_in": -1.0, "sag_db_out": -1.0}, False,
             "no move is not an improvement"),
            ({"changed": False, "sag_db_in": -3.0, "sag_db_out": -3.0}, True,
             "the op did nothing, there is nothing to revert"),
            ({"changed": True}, True, "a report with no sag numbers cannot be judged")):
        gate("keep_flatten: %s" % why,
             "sag %s -> %s dB => keep %s" % (lv.get("sag_db_in"), lv.get("sag_db_out"),
                                             gm_set.keep_flatten(lv)),
             "keep %s" % want, gm_set.keep_flatten(lv) is want)
    # The period law, with a knob for the bed that HAS no period. An indiscernible
    # crowd is aperiodic BY DESIGN: the P0.3e tavern bed measured corr -1.0 at every
    # lag (the search's whole-clip answer) and closed at 0.07 dB of level step and
    # 0.459x join slope. The law does not disappear, it MOVES TO THE SEAM - so the
    # seam gates have to pass when the period gate is dispensed with.
    spec_sfx = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                           "gm_sfx.json"), encoding="utf-8"))
    tv = [r for r in spec_sfx["kinds"] if r["id"] == "amb_tavern"][0]
    murmur = np.stack([noise(14.0, seed=11, level=0.05), noise(14.0, seed=12, level=0.05)])
    closed, lrep_tv = kit.loop_close_best(murmur, SR, ladder=(0.1, 0.5, 1.0), min_s=6.0,
                                          corr_min=0.5, crops=4, crop_sep=0.5, tie=0.05)
    _c1, fail_need, _m1 = gm_set.gate(tv, spec_sfx, closed, SR, -22.0, srep={"loop": lrep_tv})
    _c2, fail_disp, _m2 = gm_set.gate(dict(tv, loop_period_required=False), spec_sfx,
                                      closed, SR, -22.0, srep={"loop": lrep_tv})
    seams = ("seamless loop", "the crop and the crossfade close quietly",
             "the loop's loudness is steady")
    gate("the period gate FIRES on an aperiodic bed, and the row's knob moves the law to the seam",
         "corr %s, lag %s s, found %s | the row asks for a period: %s | the row dispenses: %s | "
         "seam gates: %s" % (
             lrep_tv["corr"], f(lrep_tv["lag"], 3), lrep_tv["found"],
             [x for x in fail_need if x.startswith("the period is real")] or "passed",
             [x for x in fail_disp if x.startswith("the period is real")] or "passed",
             [x for x in fail_need + fail_disp if x.startswith(seams)] or "all pass"),
         "the fixture is the tavern's shape (a bed with no period, closed on the whole clip); the "
         "gate FAILS while the row asks for a period, PASSES with loop_period_required false, and "
         "every seam gate (the join click, the level step, the pair score, the sag) passes in "
         "BOTH: the law is measured on the seam, not dropped",
         float(lrep_tv["corr"]) < 0.5
         and any(x.startswith("the period is real") for x in fail_need)
         and not any(x.startswith("the period is real") for x in fail_disp)
         and not [x for x in fail_need + fail_disp if x.startswith(seams)])
    note("the take reference: measured teeth (this run) - a 33 dB spread of takes closes to <=0.5 "
         "dB on plain gains (peak move == loudness move, so the loop seam laws cannot move), a "
         "spiky take is limited to its ceiling's room and reported, refs=[None] passes a take "
         "through, and the layer table is real: -9 -> 0.51, -7 -> 0.79, -5 -> 1.19, -3 -> 1.76, "
         "+3 -> 4.76 dB, worst error <=0.02 dB, with two equal layers summing to +3.08 dB of "
         "loudness in the shared span. Law: reference FIRST, and the recipe's dB numbers become "
         "the design tool the owner's asks need ('a little chorus', 'source far away', 'the "
         "indiscernible part is important')")


# ------------------------------------------------------------------ colour
def gates_colour():
    src = tone(0.6, 200.0, 6, 1.0, 0.35)
    hf0 = kit.band_db(src, SR, 4000, 10000)
    for mode in ("tanh", "fuzz", "fold", "crush"):
        y = kit.apply_op("distort", src, SR, {"drive": 4.0, "mix": 0.6, "mode": mode})
        gate("distort(%s): adds HF, stays legal" % mode,
             "HF %s dB, peak %s dBFS, finite=%s" % (sg(kit.band_db(y, SR, 4000, 10000) - hf0),
                                                      f(kit.peak_dbfs(y), 1), np.isfinite(y).all()),
             "HF >= +2 dB, peak <= 0, all finite",
             kit.band_db(y, SR, 4000, 10000) - hf0 >= 2.0 and kit.peak_dbfs(y) <= 0.0 and bool(np.isfinite(y).all()))
    t = kit.distort(src, 4.0, 0.6, "tanh")
    fz = kit.distort(src, 4.0, 0.6, "fuzz")
    gate("distort: mode is a real switch, not a label",
         "max diff tanh vs fuzz %s" % f(float(np.abs(t - fz).max()), 4),
         "> 0.01 (modes differ)", float(np.abs(t - fz).max()) > 0.01)
    crush_src = tone(0.6, 200.0, 6, 1.0, 0.45)
    bc = kit.apply_op("bitcrush", crush_src, SR, {"bits": 4})
    gate("bitcrush: quantisation adds distortion, length kept",
         "HF %s dB, cpp %s -> %s" % (sg(kit.band_db(bc, SR, 4000, 10000) - kit.band_db(crush_src, SR, 4000, 10000)),
                                      f(kit.cpp(crush_src, SR)), f(kit.cpp(bc, SR))),
         "HF >= +20 dB, length unchanged, finite",
         kit.band_db(bc, SR, 4000, 10000) - kit.band_db(crush_src, SR, 4000, 10000) >= 20.0
         and bc.shape == crush_src.shape and bool(np.isfinite(bc).all()))
    sil = np.concatenate([np.zeros(SR // 2), tone(0.2, 200.0, 4, 1.0, 0.4), np.zeros(SR // 2)]).astype("float32")
    ysil = kit.to_mono(kit.bitcrush(sil, 4))
    edge = np.r_[ysil[:SR // 2], ysil[-SR // 2:]]
    gate("bitcrush: digital silence stays silent (no dither)",
         "max abs in the silence regions %s" % f(float(np.abs(edge).max()), 6),
         "exactly 0 (a mid-rise quantizer is idle-channel silent)", float(np.abs(edge).max()) == 0.0)
    nz = noise(0.5, 51, 0.25)
    dec = kit.apply_op("decimate", nz, SR, {"factor": 4})
    hfdec = kit.band_db(dec, SR, 6000, 12000) - kit.band_db(nz, SR, 6000, 12000)
    gate("decimate: sample-and-hold dulls the HF (pixel-art lever)",
         "HF %s dB, len x %s" % (sg(hfdec), f(kit.dur(dec, SR) / kit.dur(nz, SR), 4)),
         "<= -1.5 dB (the rest comes back as aliasing), length kept",
         hfdec <= -1.5 and near(kit.dur(dec, SR), kit.dur(nz, SR), 1e-4))
    ch = kit.apply_op("chorus", src, SR, {"rate_hz": 0.6, "depth_ms": 8.0, "mix": 0.35})
    gate("chorus: thickens without moving pitch, length, or loudness",
         "f0 %s st, len %s, LUFS %s dB" % (sg(st(f0_of(ch), f0_of(src))), f(kit.dur(ch, SR) / kit.dur(src, SR), 4),
                                            sg(kit.lufs(ch, SR) - kit.lufs(src, SR), 1)),
         "f0 within 0.4 st, length 1.000, LUFS within 1.5 dB",
         abs(st(f0_of(ch), f0_of(src))) < 0.4 and near(kit.dur(ch, SR) / kit.dur(src, SR), 1.0, 1e-3)
         and abs(kit.lufs(ch, SR) - kit.lufs(src, SR)) <= 1.5)
    det = tone(0.6, 440.0, 4, 1.0, 0.4)
    det = kit.gain(det, -20.0)                      # 440 + 40 cents
    det = kit.apply_op("rate_change", det, SR, {"rate": 1.0 / (2.0 ** (40.0 / 1200.0))})
    f_in = f0_of(det)
    at1 = kit.apply_op("autotune", det, SR, {"strength": 1.0, "root_hz": 440.0})
    at0 = kit.apply_op("autotune", det, SR, {"strength": 0.0, "root_hz": 440.0})
    off_in, off_1, off_0 = st(f_in, 440.0), st(f0_of(at1), 440.0), st(f0_of(at0), 440.0)
    gate("autotune: pulls a 40-cent-detuned note onto the scale",
         "detune %s -> %s st at strength 1.0" % (sg(off_in), sg(off_1)),
         ">= 60 % of the detune removed (|out| <= 0.4 |in|)", abs(off_1) <= 0.4 * abs(off_in) + 0.05)
    gate("autotune: strength 0.0 is a no-op", "detune %s -> %s st" % (sg(off_in), sg(off_0)),
         "within 15 % of the input detune", abs(off_0) >= 0.85 * abs(off_in))


# ------------------------------------------------------------------ looping
def gates_looping():
    dr = drone(1.007, base=4.0, harmonics=(2, 3, 5, 10))       # period 0.25 s, off-beat length
    a, b, c = kit.loop_points(dr, SR, min_s=0.24, max_s=0.27)
    gate("loop_points: finds the real period", "start %s s, corr %s" % (f(a), f(c, 3)),
         "lag is a multiple of 0.25 s +/- 0.008", abs(a - round(a / 0.25) * 0.25) <= 0.008)
    raw_seam = seam(dr)
    closed = kit.apply_op("loop_close", dr, SR, {"fade_s": 0.25})
    gate("loop_close: the seam stops being a step",
         "raw %s -> closed %s" % (f(raw_seam, 3), f(seam(closed), 3)),
         "closed <= raw / 3", seam(closed) <= raw_seam / 3.0)
    gate("loop_close: keeps the length, so the loop keeps its period",
         "%s s (in %s s, fade 0.25 s)" % (f(kit.dur(closed, SR), 4), f(kit.dur(dr, SR), 4)),
         "input length exactly (the crossfade is at the end)",
         near(kit.dur(closed, SR), kit.dur(dr, SR), 1.0 / SR))
    # The seam geometry the game set caught (all loops clicked, boundary step
    # +4.8..+9.6 dB over the clip's own RMS): loop_close puts the crossfade at
    # the END, so the wrap is y[-1] = x[k-1] -> y[0] = x[k], an ordinary sample
    # step at ANY fade length, and the loop's one discontinuity sits INSIDE the
    # crossfade region (x[n-1] -> x[n-k], a jump back by the fade).
    bed = drone(3.0, base=4.0, harmonics=(2, 3, 5, 10), ramp_to=0.35)   # period 0.25, decaying
    bed_own = float(np.abs(np.diff(kit.to_mono(bed))).max())
    for fs in (0.11, 0.19, 0.33):
        zc = kit.loop_close(bed, SR, fade_s=fs)
        m = kit.to_mono(zc)
        wrap = abs(float(m[-1] - m[0]))
        gate("loop_close: fade %s s (no 0.25 s multiple) wraps at an ordinary sample step"
             % f(fs, 2),
             "wrap %s = x%s of the clip's own worst step %s (raw seam was %s)" % (
                 f(wrap, 5), f(wrap / (bed_own + 1e-12), 3), f(bed_own, 5), f(seam(bed), 3)),
             "wrap <= 1.0 x the clip's own worst step (the old build jumped a whole fade back)",
             wrap <= bed_own + 1e-9 and seam(zc) <= seam(bed))
    flat = drone(3.0, base=4.0, harmonics=(2, 3, 5, 10))              # period 0.25, level flat
    zf = kit.loop_close(flat, SR, fade_s=0.5)                         # 2 whole periods
    jf = float(np.abs(np.diff(kit.to_mono(zf))).max())
    own_f = float(np.abs(np.diff(kit.to_mono(flat))).max())
    gate("loop_close: a fade that IS a period multiple: the join is the xfade's own sqrt(2) bump, not a discontinuity",
         "worst step in the file %s vs the clip's own %s, ratio x%s" % (
             f(jf, 6), f(own_f, 6), f(jf / (own_f + 1e-12), 4)),
         "ratio <= 1.45 (measured 1.39): an equal-power xfade of coherent material sums sin+cos, which peaks at sqrt(2) = 1.414 - the join stays BOUNDED while a non-periodic crop's join jumps 19x (below)",
         jf <= 1.45 * own_f + 1e-9)
    zr = kit.loop_close(bed, SR, fade_s=0.5)                          # same fade, decaying crop
    jr = float(np.abs(np.diff(kit.to_mono(zr))).max())
    gate("loop_close: a decaying crop leaves the jump inside the join (why the ladder scores it)",
         "ratio x%s on the decaying crop vs x%s on the flat one" % (
             f(jr / (bed_own + 1e-12), 2), f(jf / (own_f + 1e-12), 2)),
         "the decaying crop's ratio is the larger (the ladder's slope score is what rejects it)",
         jr > jf and jr > 2.0 * bed_own)
    long = kit.apply_op("extend_loop", dr, SR, {"seconds": 6.0, "fade_s": 0.25})
    long2 = kit.apply_op("extend_loop", dr, SR, {"seconds": 6.0, "fade_s": 0.25})
    gate("extend_loop: exact length, deterministic (the no-model 'make it longer')",
         "%s s, identical twice=%s, seam %s (raw %s)" % (
             f(kit.dur(long, SR), 3), bool(np.array_equal(long, long2)), f(seam(long), 3), f(raw_seam, 3)),
         "6.000 s and bit-identical twice",
         near(kit.dur(long, SR), 6.0, 1.0 / SR) and bool(np.array_equal(long, long2)))
    m = kit.to_mono(closed)
    joins = [k * m.shape[-1] for k in range(1, 6) if k * m.shape[-1] < len(m)]
    worst = max(abs(float(m[j] - m[j - 1])) for j in joins) if joins else 0.0
    inside = float(np.abs(np.diff(m)).mean())
    gate("extend_loop: internal joins are not clicks",
         "worst join %s x mean step (mean %s)" % (f(worst / (inside + 1e-12), 2), f(inside, 5)),
         "worst join <= 6x the mean step", worst <= 6.0 * inside + 1e-9)

    # --- the period law: the lag IS the loop period (crop x[..., :lag]) --------
    per16 = drone(2.0, base=6.25, harmonics=(2, 3, 5, 10))       # period 0.16 s = 7680 samples
    g_on = kit.loop_points(per16, SR, min_s=0.128, max_s=0.6)    # 6144: on the 64 grid
    g_off = kit.loop_points(per16, SR, min_s=0.2, max_s=0.6)     # 9600: 0.16 s is off the grid
    gate("loop_points: the search grid starts at int(min_s*sr) and strides 64",
         "min_s 0.128 -> lag %s s (true 0.16), min_s 0.2 -> lag %s s (2x)" % (
             f(g_on[0], 4), f(g_off[0], 4)),
         "on-grid finds 0.1600, off-grid lands on the 0.3200 multiple, both corr 1.0",
         near(g_on[0], 0.16, 0.002) and near(g_off[0], 0.32, 0.002)
         and g_on[2] > 0.999 and g_off[2] > 0.999)
    gate("loop_points: the SECOND number is lag+win, so the loop to keep is x[..., :lag]",
         "start %s s, end %s s, win %s s" % (f(g_on[0], 4), f(g_on[1], 4),
                                             f(g_on[1] - g_on[0], 4)),
         "end - start == 4096/sr == 0.0853 s (a 0.085 s span is not a loop)",
         near(g_on[1] - g_on[0], 4096.0 / SR, 1e-9))

    bed = drone(6.0, base=4.0, harmonics=(2, 3, 5, 10), ramp_to=0.3)   # 0.25 s period, decaying
    lag, _e, corr = kit.loop_points(bed, SR, min_s=0.2, max_s=0.6)
    y, rep = kit.loop_close_best(bed, SR, min_s=0.2, max_s=0.6)
    gate("loop_close_best: the period crop is the structural fix (no crossfade buys back a decay)",
         "period %s s corr %s: whole-clip step %s dB -> crop %s dB, closed %s dB (step_max %s)" % (
             f(rep["lag"], 3), f(rep["corr"], 3), f(rep["step_db_whole"], 2),
             f(rep["step_db_crop"], 2), f(rep["step_db_out"], 2), f(rep["step_max"], 1)),
         "|crop| <= |whole| and |crop| <= step_max (measured 3.23 vs 13.11: the crop cuts the level step 10 dB). Closing the WHOLE clip only DRESSES a decay - this bed loses 3.5 dB per period - and loudness_match is ONE global gain, so a level step (a RATIO) is untouchable there: amb_dungeon measured 25.15 -> 9.19 -> 9.25 dB after matching",
         abs(rep["step_db_crop"]) <= abs(rep["step_db_whole"])
         and abs(rep["step_db_crop"]) <= rep["step_max"])
    gate("loop_close_best: the crop IS the lag, and the length survives the close",
         "lag %s s, dur_crop %s s, fade %s s, dur_out %s s" % (
             f(rep["lag"], 4), f(rep["dur_crop"], 4), f(rep["fade_s"], 4), f(rep["dur_out"], 4)),
         "dur_crop == lag, dur_out == dur_crop (the loop keeps its period)",
         near(rep["dur_crop"], rep["lag"], 1e-4)
         and near(rep["dur_out"], rep["dur_crop"], 1e-4))
    crop_best = min(rep["crops"], key=lambda c: c["score"])
    lad_best = min(rep["ladder"], key=lambda r: r["score"])
    score3 = max(abs(rep["step_db_out"]) / rep["step_max"], rep["join_slope"] / rep["slope_max"],
                 rep["wrap_db"] / rep["wrap_max_db"])
    gate("loop_close_best: the score IS the three audibles over their limits, and limit is score > 1",
         "score %s == max(step %s, slope %s, wrap %s) from step %s dB, slope x%s, wrap %s dB (limits %s/%s/%s), limit %s" % (
             f(rep["score"], 3), f(abs(rep["step_db_out"]) / rep["step_max"], 3),
             f(rep["join_slope"] / rep["slope_max"], 3), f(rep["wrap_db"] / rep["wrap_max_db"], 3),
             f(rep["step_db_out"], 2), f(rep["join_slope"], 3), f(rep["wrap_db"], 2),
             f(rep["step_max"], 1), f(rep["slope_max"], 1), f(rep["wrap_max_db"], 1), rep["limit"]),
         "reported == recomputed (within rounding) and limit == (score > 1). The SLOPE term owns on this bed (x4.095 of the clip's own worst step, score 2.047): a bed that decays 3.5 dB per period has NO pair inside all three limits, so the kit FLAGS it - arithmetically out of reach, like the loudness ceiling. A loop that flags never ships",
         near(rep["score"], score3, 0.002) and rep["limit"] is (rep["score"] > 1.0)
         and near(rep["score"], rep["join_slope"] / rep["slope_max"], 0.002)
         and rep["limit"] is True and len(rep["ladder"]) >= 2)
    gate("loop_close_best: it takes the LOWEST-SCORING PAIR, and reports every crop it scored",
         "crop %s s fade %s s score %s == the min of the crops (%s s at %s); fade == its ladder's best rung (%s s); n_crops %d, crops listed %d" % (
             f(rep["dur_crop"], 4), f(rep["fade_s"], 4), f(rep["score"], 3),
             f(crop_best["lag"], 4), f(crop_best["score"], 3), f(lad_best["fade_s"], 4),
             rep["n_crops"], len(rep["crops"])),
         "winner score == the crops' min score, its fade == that crop's min-score rung, and n_crops >= 2 (measured: the 0.5 s crop at corr 1.0 scores 2.047 and beats the 0.5067 s crop at 19.744, whose join is x39.5 - scoring the crops is what makes a bad crop VISIBLE, which a fade ladder pinned to one crop cannot do)",
         near(rep["score"], crop_best["score"], 0.002)
         and near(rep["fade_s"], lad_best["fade_s"], 1e-4)
         and rep["n_crops"] >= 2 and len(rep["crops"]) == min(rep["n_crops"], 8))
    tb = texture_bed()
    p_best = kit.loop_points(tb, SR, min_s=0.5)
    p_long = kit.loop_points(tb, SR, min_s=0.5, prefer="long", corr_min=0.5)
    gate("loop_points: prefer='long' finds the BED, not the flutter (the loop a game can use)",
         "best lag %s s (corr %s), long lag %s s (corr %s), swell every 4.00 s" % (
             f(p_best[0], 3), f(p_best[2], 3), f(p_long[0], 3), f(p_long[2], 3)),
         "long lag >= 4.0 s, longer than the best lag, corr >= 0.5 (measured 7.56 s at corr 0.551: it is the LARGEST lag reaching corr_min, NOT a swell multiple - the old claim measured false)",
         p_long[0] >= 4.0 and p_long[0] > p_best[0] and p_long[2] >= 0.5)
    _y_b, rep_b = kit.loop_close_best(tb, SR, min_s=0.5, prefer="best")
    _y_l, rep_l = kit.loop_close_best(tb, SR, min_s=0.5, prefer="long")
    flat_crop = min(rep_b["crops"], key=lambda c: c["join_slope"])
    gate("loop_close_best: the CROP joins the search - the flattest join loses to its spectral wrap",
         "picked crop %s s slope x%s wrap %s dB score %s | the flattest-join crop %s s slope x%s wrap %s dB score %s" % (
             f(rep_b["dur_crop"], 3), f(rep_b["join_slope"], 3), f(rep_b["wrap_db"], 2),
             f(rep_b["score"], 3), f(flat_crop["dur"], 3), f(flat_crop["join_slope"], 3),
             f(flat_crop["wrap_db"], 2), f(flat_crop["score"], 3)),
         "the winner is NOT the flattest join and NOT that crop (measured: picked 0.5 s at slope x0.347 / 5.99 dB / score 0.416; the 4.5 s crop's join is smoother at x0.187 but its seam WRAPS at 13.75 dB, so it scores 0.688 and loses). This is why law 3 scores the PAIR on three numbers: a fade ladder pinned to one crop cannot see a crop that flaps",
         rep_b["dur_crop"] < flat_crop["dur"] and rep_b["join_slope"] > flat_crop["join_slope"]
         and rep_b["score"] < flat_crop["score"] and flat_crop["wrap_db"] >= 10.0
         and rep_b["limit"] is False)
    gate("loop_close_best: scores inside `tie` are ONE bucket, and the bucket takes the LONGEST crop",
         "prefer=best crop %s s score %s | prefer=long crop %s s fade %s s score %s corr %s slope x%s limit %s (tie 0.05)" % (
             f(rep_b["dur_crop"], 3), f(rep_b["score"], 3), f(rep_l["dur_crop"], 3),
             f(rep_l["fade_s"], 3), f(rep_l["score"], 3), f(rep_l["corr"], 3),
             f(rep_l["join_slope"], 3), rep_l["limit"]),
         "the two scores sit inside one tie (measured 0.416 vs 0.421) and the LONGEST crop wins: 7.56 s at corr 0.551 (the bed a game loops) over the 0.5 s crop at corr 0.981 (a 2 Hz flutter a game cannot use), with limit False and slope x0.842 <= slope_max. The 19.4 dB boundary step of the 4.5 s crop STAYS in its report: the join is the audible event, and loudness_match measured -53.69 -> 0.12 dB on amb_forest",
         abs(rep_l["score"] - rep_b["score"]) <= 0.05
         and rep_l["dur_crop"] > rep_b["dur_crop"] and rep_l["dur_crop"] >= 4.0
         and rep_l["corr"] >= 0.5 and rep_l["limit"] is False
         and rep_l["join_slope"] <= rep_l["slope_max"]
         and rep_l["n_crops"] > rep_b["n_crops"])
    y2, rep2 = kit.loop_close_best(bed, SR, min_s=0.2, max_s=0.6)
    st = np.stack([bed, drone(6.0, base=4.0, harmonics=(2, 3, 5, 10), seed=4, ramp_to=0.3)])
    ys, reps = kit.loop_close_best(st, SR, min_s=0.2, max_s=0.6)
    gate("loop_close_best: deterministic, and it keeps stereo (loops ship stereo)",
         "identical twice=%s, report identical=%s, shape %s, step_out %s dB" % (
             bool(np.array_equal(y, y2)), rep == rep2, str(ys.shape), f(reps["step_db_out"], 2)),
         "bit-identical, same report, (2, n) float32",
         bool(np.array_equal(y, y2)) and rep == rep2 and ys.shape[0] == 2
         and bool(ys.dtype == np.float32))
    yb, rb = kit.loop_close_best(per16, SR, min_s=0.128, max_s=0.6, prefer="best")
    gate("loop_close_best: a 0.16 s period is a BUZZ, and the 0.25 s crop floor will not take it",
         "lag %s s corr %s -> cropped %s to %s s, slope x%s, wrap %s dB, score %s, limit %s, n_crops %d" % (
             f(rb["lag"], 3), f(rb["corr"], 3), rb["cropped"], f(rb["dur_crop"], 3),
             f(rb["join_slope"], 2), f(rb["wrap_db"], 2), f(rb["score"], 2), rb["limit"],
             rb["n_crops"]),
         "the true 0.16 s period is UNDER the 0.25 s crop floor, so the crop set is only the >=0.25 s lags (n_crops 1: the 0.48 s third harmonic) and that close FLAGS (score 81.9, join x163.9): a 0.16 s loop has no clean close, so it is not a bed - do not loop one. Run #3's `cropped False` was the OLD law offering the whole clip; the crop is now a candidate that has to win",
         rb["cropped"] is True and rb["dur_crop"] >= 0.25 and rb["limit"] is True
         and rb["score"] > 1.0 and rb["n_crops"] == 1)
    one = tone(0.5, 900.0, 3, 1.5, 0.5)
    yo, ro = kit.loop_close_best(one, SR)
    gate("loop_close_best: a one-shot has no loop (found False, the whole clip as a LAST resort, limit True)",
         "lag %s s, corr %s, found %s, cropped %s, dur_out %s s (in %s s), score %s, limit %s" % (
             f(ro["lag"], 3), f(ro["corr"], 1), ro["found"], ro["cropped"], f(ro["dur_out"], 3),
             f(kit.dur(one, SR), 3), f(ro["score"], 3), ro["limit"]),
         "found False, corr -1.0 (the search had no room), cropped False, dur_out == the input's 0.5 s, limit True. 'No crop' is offered ONLY when nothing reached corr_min: measured on the beds, closing the WHOLE clip is hair-quiet (amb_cave 0.107 vs its 13.252 s period at 0.209, amb_tavern 0.027 vs 0.028) because an xfade over a decay is smooth - and then the loop is not a period, law 1 never ran, and the thump walks out",
         ro["found"] is False and ro["cropped"] is False and ro["corr"] == -1.0
         and near(ro["dur_out"], kit.dur(one, SR), 1e-4) and ro["limit"] is True)
    yr = kit.apply_op("loop_close_best", bed, SR, {"min_s": "0.2", "max_s": "0.6"})
    gate("loop_close_best: the op registry takes the door's JSON strings",
         "shape %s %s, dur %s s (best dur_out %s s)" % (
             str(yr.shape), yr.dtype, f(kit.dur(yr, SR), 4), f(rep["dur_out"], 4)),
         "float32 (1, n), length == the measured close",
         bool(yr.dtype == np.float32 and yr.ndim == 2 and yr.shape[0] == 1)
         and near(kit.dur(yr, SR), rep["dur_out"], 1e-4))
    # --- law 2: corr_min is a floor, not a formality (the game beds are NOT periodic)
    nbed = noise(6.0, 12, 0.22, lowpass_hz=500.0) * np.linspace(1.0, 0.25, int(6.0 * SR))
    lags25 = kit.loop_lags(nbed, SR, min_s=1.0, corr_min=0.25)
    lags50 = kit.loop_lags(nbed, SR, min_s=1.0, corr_min=0.5)
    q50 = kit.loop_points(nbed, SR, min_s=1.0, prefer="long", corr_min=0.5)
    _yn, rep_n = kit.loop_close_best(nbed, SR, min_s=1.0, prefer="long", corr_min=0.5)
    gate("loop_lags: corr_min is a real floor - a low one hands back a WHOLE-CLIP lag, the floor refuses",
         "non-periodic 6.0 s bed: floor 0.25 -> %d lags, longest %s s (corr %s) | floor 0.50 -> %d lags; "
         "best %s s at corr %s; close found %s corr %s score %s" % (
             len(lags25), f(max(lag for lag, _c in lags25), 4),
             f(dict(lags25)[max(lag for lag, _c in lags25)], 3), len(lags50),
             f(q50[0], 4), f(q50[2], 3), rep_n["found"], f(rep_n["corr"], 3), f(rep_n["score"], 3)),
         "the 0.25 floor admits 33 lags and its LONGEST is 5.5853 s = 93% of the clip at corr 0.271 - 'no crop' wearing a period. The 0.5 floor admits NONE, so loop_close_best runs its LAST-RESORT branch: it offers the honest best lag (4.8853 s) plus the whole clip, its report says corr 0.373 (UNDER the floor) and its score (0.476) looks fine - the score cannot see that the period is unverified, which is why the runner's loop gate requires the report's corr >= the row's loop_corr_min. Measured on the game's four beds at 0.25: ALL answered with the whole clip (corr 0.258-0.303), law 1 never ran, and a 9.19-30 dB thump walked out (amb_dungeon 9.19 dB after the close)",
         len(lags50) == 0 and len(lags25) >= 10
         and max(lag for lag, _c in lags25) >= 5.0
         and q50[2] < 0.5 and rep_n["corr"] < 0.5 and rep_n["score"] < 1.0)
    rep_ms = {ms: kit.loop_close_best(tb, SR, min_s=ms, prefer="long")[1]
              for ms in (1.0, 4.0)}
    gate("loop_close_best: the score's law lets a SHORT crop that closes quieter BEAT the bed - min_s is the knob",
         "texture bed 8.0 s: min_s 1.0 -> crop %s s score %s (corr %s) | min_s 4.0 -> crop %s s score %s (corr %s)" % (
             f(rep_ms[1.0]["dur_crop"], 3), f(rep_ms[1.0]["score"], 3), f(rep_ms[1.0]["corr"], 3),
             f(rep_ms[4.0]["dur_crop"], 3), f(rep_ms[4.0]["score"], 3), f(rep_ms[4.0]["corr"], 3)),
         "the short crop scores BETTER (measured 1.0 s at 0.193 vs the 7.56 s bed at 0.421) and the tie rule cannot save the bed (0.193 and 0.421 are not inside one tie of 0.05): a 1 s loop of a 4 s swell FLUTTERS, and no audible-number score rewards a long crop for its own sake. So the row knob is loop_min_s_frac (gm_sfx.json 0.5: a 14 s bed may only crop to >= 7 s), measured here at min_s 4.0 = the 8 s bed's half, which puts the 7.56 s bed back on top",
         rep_ms[1.0]["dur_crop"] < 2.0 and rep_ms[1.0]["score"] < rep_ms[4.0]["score"]
         and rep_ms[4.0]["dur_crop"] >= 4.0 and rep_ms[4.0]["limit"] is False
         and rep_ms[1.0]["limit"] is False)

    # --- law 4: the slope's denominator is PER CHANNEL (a wide bed cancels in mono)
    mid = drone(6.0, base=0.5, harmonics=(2, 3, 5), ramp_to=0.5)
    side = noise(6.0, 91, 0.22, lowpass_hz=3000.0)
    wbed = np.stack([mid + 0.9 * side, mid - 0.9 * side])   # mid cancels, the side IS the bed
    mono_own = float(np.abs(np.diff(kit.to_mono(wbed))).max())
    chan_own = max([float(np.abs(np.diff(ch)).max()) for ch in wbed], default=0.0)
    _yw, wrep = kit.loop_close_best(wbed, SR, min_s=1.0, prefer="long", corr_min=0.5)
    xw = wbed[..., :int(round(wrep["lag"] * SR))]
    crop_own = max([float(np.abs(np.diff(ch)).max()) for ch in xw], default=0.0)
    kw = min(int(wrep["fade_s"] * SR), xw.shape[-1] // 4)
    zw = kit.loop_close(xw, SR, fade_s=wrep["fade_s"])
    join_w = max([float(np.abs(np.diff(ch)).max()) for ch in np.atleast_2d(zw)[..., -(kw + 1):]],
                 default=0.0)
    gate("loop_close_best: the slope's denominator is PER CHANNEL (a wide bed cancels in the mono downmix)",
         "per-channel step %s vs mono %s (x%s); report own_step %s == the crop's per-channel %s; join step %s reads slope x%s per channel, x%s on a mono denominator" % (
             f(chan_own, 6), f(mono_own, 6), f(chan_own / (mono_own + 1e-12), 1),
             f(wrep["own_step"], 6), f(crop_own, 6), f(join_w, 6), f(wrep["join_slope"], 3),
             f(join_w / (mono_own + 1e-12), 1)),
         "own_step == the CROPPED clip's per-channel worst step (0.011271, not the mono 7.6e-05) and a mono denominator inflates THIS bed's ratio x148 (x160 on the clip). A click lives in ONE channel, so one channel is the law; the game's beds measure per-channel/mono 1.58-1.96 (amb_cave side/mid 2.74) and a clean cave bed read slope 8.69 on a mono denominator",
         near(wrep["own_step"], crop_own, 1e-6) and chan_own / (mono_own + 1e-12) >= 50.0
         and (join_w / (mono_own + 1e-12)) / wrep["join_slope"] >= 50.0)
    aw = kit.analyze(_yw, SR, label="wide", is_loop=True)
    gate("loop_close_best: the FILE is the judge - a wide bed closes with no click, and the kit flags what it cannot fix",
         "closed %s s at fade %s s: slope x%s, score %s, limit %s; analyze verdict %s, hard/soft rows %s" % (
             f(wrep["dur_crop"], 3), f(wrep["fade_s"], 3), f(wrep["join_slope"], 3),
             f(wrep["score"], 3), wrep["limit"], aw["verdict"],
             ",".join(d["kind"] for d in aw["defects"] if d["severity"] != "info") or "-"),
         "verdict CLEAN with no hard/soft row (measured) while limit is True: decorrelated material crossed at equal power sums to x2.67 of its own step, over slope_max 2.0 (the sqrt(2) bound only holds for COHERENT material), so the kit says 'no clean close' and the file still passes the ears - flag, never hide",
         aw["verdict"] == "CLEAN"
         and not [d for d in aw["defects"] if d["severity"] != "info"]
         and wrep["limit"] is True)

    # --- where the seam actually lives: the ENTERING sample (the P0.3c fix) ----
    sbed = kit.to_stereo(drone(12.0, base=0.5, harmonics=(2, 3, 5), ramp_to=0.5), "dual")
    geo, srows = [], []
    for fs in (0.1, 0.5, 2.0):
        k = min(int(fs * SR), sbed.shape[-1] // 4)
        z = kit.loop_close(sbed, SR, fade_s=fs)
        n = sbed.shape[-1]
        own = max([float(np.abs(np.diff(ch)).max()) for ch in sbed[:, :4 * k]], default=0.0)
        geo.append(bool(np.allclose(z[:, -1], sbed[:, k - 1])) and bool(np.allclose(z[:, 0], sbed[:, k])))
        entering = float(np.abs(sbed[:, n - 1] - sbed[:, n - k]).max())
        ins = max([float(np.abs(np.diff(ch)).max()) for ch in z[:, -k:]], default=0.0)
        incl = max([float(np.abs(np.diff(ch)).max()) for ch in z[:, -(k + 1):]], default=0.0)
        wrap = float(np.abs(z[:, -1] - z[:, 0]).max())
        srows.append((entering / (own + 1e-12), ins / (own + 1e-12), incl / (own + 1e-12),
                      wrap / (own + 1e-12)))
    gate("loop_close: y[-1] == x[k-1] and y[0] == x[k] at every fade (the wrap is an ordinary sample step)",
         "fades 0.1/0.5/2.0 s: identities %s; the wrap step is x%s/x%s/x%s of the clip's own worst step" % (
             ",".join(str(g) for g in geo), *(f(r[3], 3) for r in srows)),
         "all six identities True and every wrap <= 1.0x own (measured 0.056/0.939/0.104). This is what concat(x[k:], xfade) buys: the crossfade's last sample IS x[k-1] (hi=1, lo=0) and the file starts at x[k], so the loop wraps with a step the material already contains - at ANY fade length, which is the law the first construction (concat(xfade, x[2k:])) broke by jumping BACK by the fade",
         all(geo) and max(r[3] for r in srows) <= 1.0)
    gate("loop_close: the seam is the ENTERING sample, so the join window is ONE SAMPLE WIDER",
         "fade 0.1/0.5/2.0 s: entering x%s/x%s/x%s of own; the same window WITHOUT it x%s/x%s/x%s; WITH it (what kit measures) x%s/x%s/x%s" % (
             *(f(r[0], 1) for r in srows), *(f(r[1], 3) for r in srows),
             *(f(r[2], 1) for r in srows)),
         "the entering step is >= 100x own (measured 231/2688/166) while the strict-inside window reads 0.54-1.11 - a CLEAN number that hides it, and the kit's window reproduces the entering ratio exactly. y[n-k] = x[n-k] is a jump BACK by the fade length; measuring only INSIDE the crossfade is what let amb_tavern's 0.1 s fade score the flattest slope of any pair (0.064) and ship a HARD `click` in the contract file",
         min(r[0] for r in srows) >= 100.0 and max(r[1] for r in srows) <= 1.5
         and all(near(r[2], r[0], 1e-6) for r in srows))

    # --- the whoosh gate: a slope-only ladder's flattest rung, judged by the score
    cbody = kit.to_stereo(drone(12.0, base=0.5, harmonics=(2, 3, 5), seed=3, ramp_to=0.6), "dual")
    ctail = kit.to_stereo(noise(4.0, 91, 0.25), "dual")
    cb = np.asarray(cbody, "float64")
    cb[:, -ctail.shape[-1]:] = cb[:, -ctail.shape[-1]:] * 0.3 + ctail * 0.9
    cb[:, 200] += 0.85                                     # a transient right after the head
    yc, rep_c = kit.loop_close_best(cb, SR, ladder=(0.1, 0.25, 0.5, 1.0, 2.0),
                                    min_s=6.0, prefer="long", corr_min=0.5)
    rung01 = min(rep_c["ladder"], key=lambda r: r["fade_s"])
    z01 = kit.loop_close(cb[..., :int(round(rep_c["lag"] * SR))], SR, fade_s=0.1)
    a01 = kit.analyze(z01, SR, label="fade0.1", is_loop=True)
    ac = kit.analyze(yc, SR, label="clicky", is_loop=True)
    gate("loop_close_best: the pair score rejects the rung a slope-only ladder takes (the whoosh gate)",
         "picked fade %s s slope x%s wrap %s dB score %s | the 0.1 s rung slope x%s wrap %s dB score %s | that close: %s %s" % (
             f(rep_c["fade_s"], 3), f(rep_c["join_slope"], 3), f(rep_c["wrap_db"], 2),
             f(rep_c["score"], 3), f(rung01["join_slope"], 3), f(rung01["wrap_db"], 2),
             f(rung01["score"], 3), a01["verdict"],
             ",".join(d["kind"] for d in a01["defects"] if d["severity"] != "info") or "-"),
         "the kit takes the 1.0 s fade (slope x0.011, wrap 8.02 dB, score 0.401, limit False) and its file measures CLEAN; the 0.1 s rung's slope (x0.065) is a score of 4.04 because its seam WRAPS at 80.8 dB, and the analysis layer agrees (WATCH, loop_wrap_spectrum). Under the OLD join window that rung was the flattest slope in the ladder and it walked out as the loop. A crop whose boundary sits 20+ dB down plays a loud bright opening against a quiet dark ending: a gain cannot fix it (a ratio) and a crossfade cannot (the material differs), so the score has to SEE it",
         near(rep_c["fade_s"], 1.0, 1e-4) and rep_c["limit"] is False
         and rung01["score"] > 1.0 and rung01["wrap_db"] >= rep_c["wrap_max_db"]
         and ("loop_wrap_spectrum" in [d["kind"] for d in a01["defects"]])
         and ac["verdict"] == "CLEAN"
         and not [d for d in ac["defects"] if d["severity"] != "info"])

    # --- the bed law: flatten the sag BEFORE closing (a sagging loop pumps) ----
    def edge_gain(x_in, y_out, w=4800):
        """The gain the op applied at the very head and the very tail, dB: the
        edge law says the two numbers are the SAME, so the op cannot create the
        level step the seam law measures."""
        a = float(np.sqrt((np.asarray(x_in)[..., :w] ** 2).mean()) + 1e-12)
        b = float(np.sqrt((np.asarray(y_out)[..., :w] ** 2).mean()) + 1e-12)
        c = float(np.sqrt((np.asarray(x_in)[..., -w:] ** 2).mean()) + 1e-12)
        d = float(np.sqrt((np.asarray(y_out)[..., -w:] ** 2).mean()) + 1e-12)
        return 20.0 * math.log10(b / a), 20.0 * math.log10(d / c)

    sag_srcs = (("14 s drone ramp", kit.to_stereo(
                     drone(14.0, base=0.5, harmonics=(2, 3, 5), ramp_to=0.35), "dual")),
                ("12 s texture bed", kit.to_stereo(texture_bed(), "dual")),
                ("6 s decaying drone", kit.to_stereo(
                     drone(6.0, base=4.0, harmonics=(2, 3, 5, 10), ramp_to=0.3), "dual")))
    flats = []
    for tag, xs in sag_srcs:
        ys_f, rp = kit.level_flatten(xs, SR, window_s=2.0, max_gain_db=12.0, edge_s=1.0)
        gh, gt = edge_gain(xs, ys_f)
        flats.append((tag, xs, ys_f, rp, gh, gt))
    gate("level_flatten: the SAME gain at head and tail, so the op cannot create a seam step",
         "; ".join("%s head %s dB tail %s dB (delta %s) | seam %s -> %s dB" % (
             tag, f(gh, 3), f(gt, 3), f(gh - gt, 4), f(kit.loop_step_db(xs, SR), 2),
             f(kit.loop_step_db(ys_f, SR), 2)) for tag, xs, ys_f, rp, gh, gt in flats),
         "delta == 0 and the head/tail step UNCHANGED (measured 0.318/0.318, 0.806/0.806, 0.365/0.365 dB and 10.16 -> 10.16, 18.37 -> 18.37, 13.11 -> 13.11): a gain difference between the ends IS the level step, so the edge law forces one value over edge_s at both ends. The op evens the bed and leaves the seam exactly where the measurement put it",
         all(near(gh, gt, 1e-4) for _t, _x, _y, _r, gh, gt in flats)
         and all(near(kit.loop_step_db(ys_f, SR), kit.loop_step_db(xs, SR), 0.02)
                 for _t, xs, ys_f, _r, _gh, _gt in flats))
    gate("level_flatten: the law is the FINAL file's sag in ABSOLUTE value, not its sign",
         "; ".join("%s sag %s -> %s dB, momentary std %s -> %s, gain %s..%s dB" % (
             tag, rp["sag_db_in"], rp["sag_db_out"], rp["lufs_mom_std_in"],
             rp["lufs_mom_std_out"], rp["gain_min_db"], rp["gain_max_db"])
             for tag, _x, _y, rp, _gh, _gt in flats),
         "|sag_out| < |sag_in| and the momentary spread shrinks (measured -6.65 -> -2.96, -3.86 -> -3.38, -7.13 -> -6.39; std 3.73 -> 3.20, 4.33 -> 4.04, 2.75 -> 2.42). 'Closer to zero' is the law, not 'more positive': the game's amb_cave bed measured sag 0.44 -> 0.05 (it moves DOWN), which is why the runner's gate is abs(sag_out) < abs(sag_in) and the FILE gate is sag_db > -6.0",
         all(abs(rp["sag_db_out"]) < abs(rp["sag_db_in"]) for _t, _x, _y, rp, _gh, _gt in flats)
         and all(rp["lufs_mom_std_out"] < rp["lufs_mom_std_in"]
                 for _t, _x, _y, rp, _gh, _gt in flats)
         and all(abs(rp["gain_max_db"]) <= 12.0 and abs(rp["gain_min_db"]) <= 12.0
                 for _t, _x, _y, rp, _gh, _gt in flats))
    gate("level_flatten: ONE gain curve across both channels, deterministic, shape and dtype kept",
         "; ".join("%s %s %s twice=%s report-same=%s peak %s -> %s dBFS" % (
             tag, str(ys_f.shape), ys_f.dtype, bool(np.array_equal(ys_f, kit.level_flatten(
                 xs, SR, window_s=2.0, max_gain_db=12.0, edge_s=1.0)[0])),
             rp == kit.level_flatten(xs, SR, window_s=2.0, max_gain_db=12.0, edge_s=1.0)[1],
             f(kit.peak_dbfs(xs), 2), f(kit.peak_dbfs(ys_f), 2))
             for tag, xs, ys_f, rp, _gh, _gt in flats),
         "stereo in, stereo out, float32, bit-identical twice with an identical report, and the peak moves under 1 dB (measured -8.62 -> -8.38, -6.00 -> -5.29, -8.15 -> -7.79): the gain is one curve for both channels, so the stereo image survives (per-channel gains would steer the bed toward one speaker)",
         all(ys_f.shape == np.atleast_2d(xs).shape and bool(ys_f.dtype == np.float32)
             for tag, xs, ys_f, rp, _gh, _gt in flats)
         and all(abs(kit.peak_dbfs(ys_f) - kit.peak_dbfs(xs)) <= 1.0
                 for tag, xs, ys_f, rp, _gh, _gt in flats))
    deep = kit.to_stereo(drone(14.0, base=0.5, harmonics=(2, 3, 5), ramp_to=0.02), "dual")
    clamps = [(g, kit.level_flatten(deep, SR, window_s=2.0, max_gain_db=g, edge_s=1.0))
              for g in (6.0, 12.0, 24.0)]
    gate("level_flatten: the clamp is a clamp (a 34 dB sag is not all recoverable, and more clamp buys more sag)",
         " | ".join("clamp %s dB: gain %s..%s, sag %s -> %s dB" % (
             g, rp["gain_min_db"], rp["gain_max_db"], rp["sag_db_in"], rp["sag_db_out"])
             for g, (_y, rp) in clamps),
         "every gain inside +-clamp (measured -6.0..6.0, -12.0..12.0, -24.0..24.0 on a bed that asks for ~34 dB) and |sag_out| strictly shrinks as the clamp grows: the clamp is the op's honesty limit, so a bed that needs more than max_gain_db keeps a measurable sag and the FINAL-file gate (sag_db > -6.0) is what catches it",
         all(abs(rp["gain_max_db"]) <= g + 1e-9 and abs(rp["gain_min_db"]) <= g + 1e-9
             for g, (_y, rp) in clamps)
         and abs(clamps[2][1][1]["sag_db_out"]) < abs(clamps[0][1][1]["sag_db_out"]))
    tiny = tone(0.2, 900.0, 3, 1.0, 0.5)
    yt, rt = kit.level_flatten(tiny, SR, window_s=2.0)
    gate("level_flatten: a clip too short to measure is left ALONE, with the reason in the report",
         "changed %s, frames %s, reason %r, shape %s, bytes-identical %s" % (
             rt["changed"], rt["frames"], rt.get("reason", ""), str(yt.shape),
             bool(np.array_equal(yt, np.atleast_2d(tiny).astype("float32")))),
         "changed False, frames 1 (a 2 s window on a 0.2 s clip), reason 'too short to measure a loudness series', output == the input. The loudness series needs >= 3 live frames to fit a curve; inventing one on a 0.2 s one-shot would rewrite a file the contract already accepts",
         rt["changed"] is False and rt["frames"] == 1
         and rt.get("reason", "") == "too short to measure a loudness series"
         and bool(np.array_equal(yt, np.atleast_2d(tiny).astype("float32"))))
    mono_flat = kit.level_flatten(drone(6.0, base=4.0), SR, window_s=2.0)[0]
    op_flat = kit.apply_op("level_flatten", drone(6.0, base=4.0), SR,
                           {"window_s": "2.0", "max_gain_db": "12.0"})
    gate("level_flatten: mono stays mono, and the door's op path returns the signal only",
         "mono in (1, %d) -> %s; apply_op %s %s dur %s s (in %s s)" % (
             int(6.0 * SR), str(mono_flat.shape), str(op_flat.shape), op_flat.dtype,
             f(kit.dur(op_flat, SR), 3), f(kit.dur(drone(6.0, base=4.0), SR), 3)),
         "a mono clip stays (1, n) (the op adds no channels) and the registered op takes the door's JSON strings and returns the SIGNAL, not the (y, report) tuple - the report ops need a lambda wrapper in OPS, and this one has it",
         mono_flat.shape == (1, int(6.0 * SR)) and bool(op_flat.dtype == np.float32)
         and op_flat.ndim == 2 and near(kit.dur(op_flat, SR), 6.0, 1.0 / SR))
    # ---- THE LOOP'S CROP IS BOUNDED BY THE ASSET'S LENGTH LAW
    # (gm_set.loop_crop_ceiling, the ceiling gm_set.style passes as kit.loop_close_best's
    # `max_s`). Measured on the 2026-12-09 P0.3e tavern smoke (arm A): the recipe detuned a
    # bed take with rate_change - a SPEED lever - which stretched 14.118 s to 14.706 s, and
    # the "long" search, having no ceiling, answered the WHOLE clip: the loop landed 0.41 s
    # over the row's length gate (14.3 s for a 14.0 s ask).
    import gm_set
    spec_tv = json.load(open(os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                          "gm_sfx.json"), encoding="utf-8"))
    tv14 = dict([r for r in spec_tv["kinds"] if r["id"] == "amb_tavern"][0], seconds=14.0)
    ceil_row = gm_set.loop_crop_ceiling(tv14, spec_tv)
    ceil_knob = gm_set.loop_crop_ceiling(dict(tv14, loop_max_s=12.0), spec_tv)
    ceil_bare = gm_set.loop_crop_ceiling({"seconds": 8.0}, {"defaults": {}})
    over = kit.to_stereo(noise(14.706, seed=13, level=0.05), "dual")
    yc, crep = kit.loop_close_best(over, SR, ladder=(0.1, 0.5, 1.0), min_s=6.0,
                                   max_s=ceil_row, corr_min=0.5, crops=4, crop_sep=0.5)
    _cy, ceil_rep = kit.loop_close_best(over, SR, ladder=(0.1, 0.5, 1.0), min_s=6.0,
                                        corr_min=0.5, crops=4, crop_sep=0.5)
    _c, fail_len, _m = gm_set.gate(dict(tv14, loop_period_required=False), spec_tv,
                                   yc, SR, -22.0, cropped=True, srep={"loop": crep})
    gate("a bed LONGER than the row's ask cannot become the loop: max_s is the length gate's ceiling",
         "ask 14.0 s -> ceiling %s s | row knob loop_max_s 12.0 -> %s s | bare row 8.0 s with no "
         "crop_tol_s -> %s s | a 14.706 s bed: unbounded search answers %s s (corr %s), bounded "
         "answers %s s (corr %s) | the row's length gate: %s" % (
             f(ceil_row, 3), f(ceil_knob, 3), f(ceil_bare, 3),
             f(kit.dur(_cy, SR), 3), f(ceil_rep["corr"], 3),
             f(kit.dur(yc, SR), 3), f(crep["corr"], 3),
             [x for x in fail_len if x.startswith("loop length is the PERIOD")] or "passes"),
         "the ceiling is the ask plus the row's crop tolerance (14.02 for the 14.0 s row, 8.02 for "
         "a bare 8.0 s row with no `crop_tol_s` in the defaults), the row's `loop_max_s` wins over "
         "it, and loop_close_best's LAST-RESORT whole-clip candidate is bounded by `max_s` (it "
         "wasn't: the unbounded search took the whole 14.706 s over-length clip, corr -1.0, and "
         "the row's length gate fired) - the loop is a PERIOD and it is also the asset the game "
         "loaded, so the length law is never traded for a period. The rate_change that made the "
         "over-length bed is the bug the ceiling catches; the tavern row's detune is a pitch_shift "
         "(see the row's note), so the bed keeps the length the loop law crops to",
         near(ceil_row, 14.02, 1e-9) and near(ceil_knob, 12.0, 1e-9) and near(ceil_bare, 8.02, 1e-9)
         and kit.dur(_cy, SR) > ceil_row + 1.0 / SR
         and kit.dur(yc, SR) <= ceil_row + 1.0 / SR
         and not [x for x in fail_len if x.startswith("loop length is the PERIOD")])
    note("the loop crop ceiling (gm_set.loop_crop_ceiling) measured on the 2026-12-09 tavern smoke: "
         "the recipe's bed detune was a rate_change (a SPEED lever) and it stretched the 14.118 s "
         "take to 14.706 s; the 'long' search with no ceiling answered the whole clip and the "
         "asset landed 0.41 s over its length gate (14.3 s). Law: a detune is a PITCH (pitch_shift, "
         "wsola, keeps the length), and the loop's crop is bounded by the ask plus the crop "
         "tolerance, so a period can never outvote the asset's length")
    note("loop_close_best: measured on the game set's four ambience loops (2026-12-04/-05): "
         "the pair law's winners are amb_dungeon 12.992 s at fade 0.10 s (score 0.22), "
         "amb_cave 14.252 s at fade 0.25 s (score 0.69, row knob corr_min 0.4: at 0.5 its ONE "
         "candidate scored 2.34 and flagged), amb_tavern 13.756 s at fade 2.0 s (score 0.511), "
         "amb_forest 8.076 s at fade 1.0 s (score 0.588, row knob 0.4 - at 0.5 nothing reaches "
         "the floor, so the whole clip is offered at 0.339); sag before the crop -17.26/0.44/"
         "-6.24/-9.28 dB flattened to -10.85/0.05/-4.89/-1.48")
    note("the four loop laws, all measured: (1) crop to a real period (amb_dungeon's whole-clip "
         "close left a 16.4 dB head/tail step, the period crop 2.0 dB); (2) prefer the LONGEST lag "
         "reaching corr_min 0.5 (a 0.5 s lag on a 14 s bed scores corr 0.751 - a 2 Hz flutter); "
         "(3) score every (crop, fade) pair on level step / join slope / SPECTRAL wrap over "
         "6.0 dB / 2.0x / 20.0 dB, ties to the longest crop then the shortest fade; (4) measure "
         "slope and denominator PER CHANNEL. Run #3 shipped four loops that clicked, thumped, "
         "pumped and whooshed; all four causes are in these gates")


# ------------------------------------------------------- eyes and ears (P0.3c)
def gates_analysis():
    """The analysis layer's gates. Every threshold here was CUT on the 112
    accepted game rows and then validated on INJECTED defects: each detector is
    shown firing on a real defect and staying silent on material the owner
    accepted. That is the whole point of the layer - an AI editor steers by
    these numbers, so a detector that fires on good audio is worse than none."""
    t0 = tone(1.0, 220.0, 6, 1.0, 0.35)
    nz = noise(3.0, 61, 0.2)
    dr = drone(2.0, 40.0)

    # ---- true peak: the ceiling the game bus obeys is the SAMPLE peak, and the
    # row's 0.5 dB margin exists because 4x oversampling moves HF peaks up.
    hot = 10.0 ** (-0.9 / 20.0) * np.sin(2 * np.pi * 15000.0 * np.arange(int(0.5 * SR)) / SR)
    tp_hot, pk_hot = kit.true_peak_dbfs(hot, SR), kit.peak_dbfs(hot)
    gate("true_peak_dbfs: a contract-legal HF peak oversamples over the ceiling",
         "15 kHz at %s dBFS sample -> %s dBFS true (margin %s dB)"
         % (f(pk_hot, 2), f(tp_hot, 2), f(tp_hot - pk_hot, 2)),
         "sample peak exactly -0.9, true peak 0.4-0.6 dB higher (corpus max -0.48: "
         "this is why the row's margin is 0.5 and the ceiling law is the sample peak)",
         near(pk_hot, -0.9, 1e-6) and -0.60 <= tp_hot <= -0.40)
    loud = 10.0 ** (-0.1 / 20.0) * np.sin(2 * np.pi * 15000.0 * np.arange(int(0.5 * SR)) / SR)
    a_loud = kit.analyze(loud, SR)
    gate("true_peak_dbfs: an over-ceiling sample peak fires the row",
         "sample %s true %s -> %s" % (f(kit.peak_dbfs(loud), 2), f(kit.true_peak_dbfs(loud, SR), 2),
                                      ",".join(k for k, s in kinds(a_loud) if k == "true_peak_over")),
         "true_peak_over/hard, true peak above 0 dBFS (+0.33 measured)",
         ("true_peak_over", "hard") in kinds(a_loud) and kit.true_peak_dbfs(loud, SR) > 0.0)
    lf = 10.0 ** (-3.0 / 20.0) * np.sin(2 * np.pi * 1000.0 * np.arange(int(0.5 * SR)) / SR)
    gate("true_peak_dbfs: LF material is not oversampled (the probe is honest)",
         "1 kHz at -3.0 dBFS: sample %s true %s (delta %s dB)"
         % (f(kit.peak_dbfs(lf), 2), f(kit.true_peak_dbfs(lf, SR), 2),
            f(kit.true_peak_dbfs(lf, SR) - kit.peak_dbfs(lf), 3)),
         "delta within 0.02 dB, no defect rows (a 1 kHz tone at -3 is clean audio)",
         abs(kit.true_peak_dbfs(lf, SR) - kit.peak_dbfs(lf)) <= 0.02
         and not [s for _k, s in kinds(kit.analyze(lf, SR)) if s != "info"])

    # ---- the click law: two arms, both measured. A single-sample pop inflates
    # its OWN local peak (the slew denominator), so slew self-caps near 1.0.
    a_sp = kit.analyze(spike(t0, 0.35, 0.9), SR)
    st_sp = a_sp["step"]
    gate("defect: click fires on a one-sample pop, through the z arm (the gross arm cannot see it)",
         "score %s slew %s z %s -> click at %s s"
         % (f(st_sp["score"], 1), f(st_sp["slew"], 3), f(st_sp["z"], 1), f(rowat(a_sp, "click")["at_s"], 3)),
         "score < 300 AND slew < 1.9 (so the gross arm is silent) while z >= 200 fires the row "
         "at the injected sample; corpus max is z 174.8, score 219.45, slew 1.983",
         ("click", "hard") in kinds(a_sp) and st_sp["score"] < 300.0 and st_sp["slew"] < 1.9
         and st_sp["z"] >= 200.0 and near(rowat(a_sp, "click")["at_s"], 0.35, 1e-4))
    a_half = kit.analyze(spike(t0, 0.35, 0.5), SR)
    gate("defect: a half-scale spike is NOT a click (the z arm's 200 floor)",
         "z %s, rows %s, verdict %s" % (f(a_half["step"]["z"], 1),
                                        ",".join(k for k, _s in kinds(a_half)) or "-", a_half["verdict"]),
         "no click row, z 124 (measured) under the 200 floor, verdict CLEAN with the worst_step pointer",
         "click" not in [k for k, _s in kinds(a_half)] and a_half["verdict"] == "CLEAN"
         and a_half["step"]["z"] < 200.0 and ("worst_step", "info") in kinds(a_half))
    a_tip = kit.analyze(spike(t0, 0.35, 0.12), SR)
    gate("defect: worst_step is an INFO pointer, not a defect (score >= 25 gets a time)",
         "score %s -> %s at %s s, verdict %s" % (f(a_tip["step"]["score"], 1),
                                                 "info row", f(rowat(a_tip, "worst_step")["at_s"], 3),
                                                 a_tip["verdict"]),
         "exactly one row (info) naming 0.35 s, verdict CLEAN: the editor's 'look here', "
         "not a ship-blocker (27 of 112 accepted rows carry one)",
         kinds(a_tip) == [("worst_step", "info")] and a_tip["verdict"] == "CLEAN"
         and near(rowat(a_tip, "worst_step")["at_s"], 0.35, 1e-4))
    ck = clicks([0.2, 0.7, 1.1])
    a_ck = kit.analyze(ck, SR)
    gate("defect: a designed burst is not a click (the z arm's slew floor keeps the law honest)",
         "score %s (saturated by the digital gaps) slew %s -> %s" % (
             f(a_ck["step"]["score"], 0), f(a_ck["step"]["slew"], 3),
             ",".join("%s/%s" % (k, s) for k, s in kinds(a_ck) if s != "info")),
         "NO click row while the score is astronomical: slew 0.405 < 0.6 because the bursts are "
         "band-limited 3 kHz sine; the digital gaps are the dropout row's business",
         "click" not in [k for k, _s in kinds(a_ck)] and a_ck["step"]["slew"] < 0.6
         and ("dropout", "hard") in kinds(a_ck))
    a_nz = kit.analyze(nz, SR)
    gate("defect: slew alone is NEVER the law (broadband material lives at slew 2.0)",
         "white noise: slew %s score %s z %s, rows %s" % (
             f(a_nz["step"]["slew"], 3), f(a_nz["step"]["score"], 2), f(a_nz["step"]["z"], 1),
             ",".join(k for k, _s in kinds(a_nz)) or "-"),
         "no click row at slew 1.999 (the accepted corpus runs to slew 1.983): the AND with "
         "score/z is what makes the row mean anything",
         "click" not in [k for k, _s in kinds(a_nz)] and a_nz["step"]["slew"] >= 1.9
         and a_nz["step"]["score"] < 300.0)

    # ---- clipping: runs, not a count. A rail is a flattened waveform.
    rl = rail(t0, 0.3, 4.0)
    cs_rl = kit.clip_stats(rl)
    a_rl = kit.analyze(rl, SR)
    gate("defect: clipping reports the geometry of the rail (runs are the diagnosis)",
         "%d samples in %d run(s), longest %d, rows %s" % (
             cs_rl["clipped"], cs_rl["runs"], cs_rl["longest_run"],
             ",".join("%s/%s" % (k, s) for k, s in kinds(a_rl) if s != "info")),
         "clipping/hard with 192 samples in ONE run of 192 (4 ms at 48 k), and the "
         "true_peak row agrees (the rail is +0 dBFS)",
         ("clipping", "hard") in kinds(a_rl) and cs_rl["clipped"] == 192
         and cs_rl["runs"] == 1 and cs_rl["longest_run"] == 192
         and ("true_peak_over", "hard") in kinds(a_rl))
    scat = np.array(t0, "float64")
    scat[::97] = 1.0
    cs_sc = kit.clip_stats(scat)
    a_sc = kit.analyze(scat, SR)
    gate("defect: scattered single-sample clips are caught (a rail is not the only shape)",
         "%d clipped samples in %d runs, longest %d, click %s" % (
             cs_sc["clipped"], cs_sc["runs"], cs_sc["longest_run"],
             "fires" if ("click", "hard") in kinds(a_sc) else "silent"),
         "clipping/hard with ~495 runs of length 1 (every 97th sample), plus the click row "
         "(z 318.8 measured): the row names both a waveform and a set of pops",
         ("clipping", "hard") in kinds(a_sc) and cs_sc["clipped"] >= 400
         and cs_sc["runs"] == cs_sc["clipped"] and cs_sc["longest_run"] == 1
         and ("click", "hard") in kinds(a_sc))

    # ---- dropout: exact zeros inside the file, the generation failure no
    # loudness number can see.
    d10 = kit.zero_runs(drop(t0, 0.3, 10.0), SR)
    a_d10 = kit.analyze(drop(t0, 0.3, 10.0), SR)
    gate("defect: dropout fires on a 10 ms gap (a chopped render)",
         "%d run(s), longest %s ms, total %s ms, verdict %s" % (
             d10["runs"], f(d10["longest_ms"], 1), f(d10["total_ms"], 1), a_d10["verdict"]),
         "dropout/hard, runs 1, longest_ms 10.0 (the law is >= 3 ms of exact zeros)",
         ("dropout", "hard") in kinds(a_d10) and d10["runs"] == 1
         and near(d10["longest_ms"], 10.0, 0.05))
    d2 = kit.zero_runs(drop(t0, 0.3, 2.0), SR)
    a_d2 = kit.analyze(drop(t0, 0.3, 2.0), SR)
    gate("defect: a 2 ms gap is under the dropout law (and says so)",
         "%d run(s), longest %s ms, verdict %s" % (d2["runs"], f(d2["longest_ms"], 1), a_d2["verdict"]),
         "runs 0, longest_ms 2.0 under the 3 ms floor, verdict CLEAN: the law is a floor, "
         "reported, not a vibe",
         d2["runs"] == 0 and near(d2["longest_ms"], 2.0, 0.05) and a_d2["verdict"] == "CLEAN")

    # ---- DC: 0.08 (-22 dBFS). The corpus max is 0.077 and it is a 0.407 s crop
    # (a window that short measures sub-Hz rumble as DC); 0.005 fired on 11/112.
    a_dc = kit.analyze(t0 + 0.15, SR)
    gate("defect: dc_offset fires above 0.08 (corpus max 0.077)",
         "dc %s (%s dBFS) -> %s" % (f(a_dc["dc"]["dc"], 4), f(a_dc["dc"]["dc_dbfs"], 1),
                                    ",".join("%s/%s" % (k, s) for k, s in kinds(a_dc) if s != "info")),
         "dc_offset/soft at 0.15, and nothing else (a DC offset is a defect on its own)",
         ("dc_offset", "soft") in kinds(a_dc) and near(a_dc["dc"]["dc"], 0.15, 1e-4)
         and len([r for r in kinds(a_dc) if r[1] != "info"]) == 1)
    hp = kit.highpass(t0 + 0.15, SR, 20.0, 4)
    a_hp = kit.analyze(hp, SR)
    gate("defect: the row's own fix works (highpass 20 Hz removes the DC)",
         "dc %s -> %s, rows %s" % (f(a_dc["dc"]["dc"], 4), f(a_hp["dc"]["dc"], 6),
                                   ",".join(k for k, _s in kinds(a_hp)) or "-"),
         "dc -0.000861 measured, no rows left: the fix string is a fix, not a wish",
         abs(a_hp["dc"]["dc"]) < 0.002 and not kinds(a_hp))

    # ---- hum: the law fires where mains hum lives (a low bed, spectral valleys)
    # and is inert on broadband material; 0 of 112 accepted rows.
    bed = kit.normalize_peak(drone(3.0, 40.0, (2, 3, 5, 10)), -1.0)
    tt = np.arange(int(3.0 * SR)) / SR
    hums = bed + 0.004 * np.sin(2 * np.pi * 50.0 * tt)
    a_hum = kit.analyze(hums, SR)
    hm = a_hum["hum"]
    gate("defect: hum fires on a low bed from -39 dB rel. peak (the foley-recording case)",
         "50 Hz at %s dB rel. peak: %s Hz excess %s dB, gap %s dB -> %s" % (
             f(20 * math.log10(0.004 / 0.891), 1), f(hm["hum_hz"], 0), f(hm["hum_excess_db"], 1),
             f(hm["hum_gap_db"], 1), ",".join("%s/%s" % (k, s) for k, s in kinds(a_hum) if s != "info")),
         "hum/soft naming 50 Hz, excess >= 12 AND gap <= -20 (measured 27.0 / -39.3; "
         "the bed's partials leave a valley for the spur to stand out of)",
         ("hum", "soft") in kinds(a_hum) and near(hm["hum_hz"], 50.0, 1.0)
         and hm["hum_excess_db"] >= 12.0 and hm["hum_gap_db"] <= -20.0)
    a_hum0 = kit.analyze(nz + 0.008 * np.sin(2 * np.pi * 50.0 * tt), SR)
    gate("defect: the same -28 dB spur is INERT on white noise (the neighbourhood is the lever)",
         "%s Hz excess %s dB (the +-60 Hz neighbourhood is as dense as the spur's bin)" % (
             f(a_hum0["hum"]["hum_hz"], 0), f(a_hum0["hum"]["hum_excess_db"], 1)),
         "no hum row, excess 2.6 measured under the 12 dB floor: the law compares the spur "
         "against its OWN neighbourhood, so broadband material cannot trip it",
         "hum" not in [k for k, _s in kinds(a_hum0)] and a_hum0["hum"]["hum_excess_db"] < 12.0)
    a_tone_hum = kit.analyze(t0, SR)
    gate("defect: the floor law - a pure tone's neighbourhood is a void, and a void has no hum",
         "tone 220: excess %s gap %s hz %s" % (
             f(a_tone_hum["hum"]["hum_excess_db"], 1), f(a_tone_hum["hum"]["hum_gap_db"], 1),
             f(a_tone_hum["hum"]["hum_hz"], 0)),
         "-200/void (measured): before the floor law existed the tone's 240 Hz bin scored "
         "16 dB of 'hum' - a peak over an empty neighbourhood is arithmetic, not sound",
         "hum" not in [k for k, _s in kinds(a_tone_hum)]
         and a_tone_hum["hum"]["hum_excess_db"] <= -200.0)
    a_drhum = kit.analyze(dr, SR)
    gate("defect: a drone's own partial is not hum (the gap law's whole purpose)",
         "40 Hz drone: %s Hz excess %s dB, gap %s dB, rows %s" % (
             f(a_drhum["hum"]["hum_hz"], 0), f(a_drhum["hum"]["hum_excess_db"], 1),
             f(a_drhum["hum"]["hum_gap_db"], 1), ",".join(k for k, _s in kinds(a_drhum)) or "-"),
         "no hum row: 180 Hz sits 7.3 dB over its neighbourhood (under 12) and the law "
         "also refuses spurs that are NOT well under the loudest band (-63.4 dB gap)",
         "hum" not in [k for k, _s in kinds(a_drhum)] and a_drhum["hum"]["hum_excess_db"] < 12.0)

    # ---- loudness: the row fires when the target is missed, and its own fix
    # lands the file ON the target.
    lm = kit.apply_op("loudness_match", nz, SR, {"target": -16})
    a_lm = kit.analyze(lm, SR, target_lufs=-16.0)
    gate("defect: loudness_match lands ON the target (the row's own fix, on flat material)",
         "LUFS %s vs target -16, true peak %s, rows %s, verdict %s" % (
             f(a_lm["lufs"], 2), f(a_lm["true_peak_dbfs"], 2),
             ",".join(k for k, _s in kinds(a_lm)) or "-", a_lm["verdict"]),
         "within 0.1 dB of -16 LUFS and CLEAN (the ceiling is inside the round, so no "
         "loudness_off and no true_peak_over)",
         abs(a_lm["lufs"] + 16.0) <= 0.1 and a_lm["verdict"] == "CLEAN")
    a_off = kit.analyze(kit.gain(lm, -6.0), SR, target_lufs=-16.0)
    gate("defect: loudness_off fires when the target is missed (it is a HARD row)",
         "LUFS %s vs -16 -> %s" % (f(a_off["lufs"], 2),
                                   ",".join("%s/%s" % (k, s) for k, s in kinds(a_off) if s != "info")),
         "loudness_off/hard, verdict FAIL: a set whose rows are not at their kind's target "
         "is not a set (the ladder is combat -15 / step -17 / ambient -22, spread <= 1.0 dB)",
         ("loudness_off", "hard") in kinds(a_off) and a_off["verdict"] == "FAIL"
         and near(a_off["lufs"], -22.0, 0.1))

    # ---- sagging: a LOOP law. A one-shot decaying is the asset doing its job
    # (the decay-only version of this row fired on 11 of 112 accepted rows).
    sag = drone(4.0, 40.0, (2, 3, 5, 10), ramp_to=0.3)
    a_sag_l = kit.analyze(sag, SR, is_loop=True)
    a_sag_o = kit.analyze(sag, SR, is_loop=False)
    gate("defect: sagging is a LOOP law (the same file is clean as a one-shot)",
         "sag %s dB: loop rows %s / oneshot rows %s" % (
             f(a_sag_l["sag_db"], 2), ",".join(k for k, _s in kinds(a_sag_l)) or "-",
             ",".join(k for k, _s in kinds(a_sag_o)) or "-"),
         "sagging/soft at -6.92 dB when is_loop, NO row when it is not: a bed that loses 7 dB "
         "per cycle thumps once per cycle; a one-shot is allowed to decay (11/112 fires were honest)",
         ("sagging", "soft") in kinds(a_sag_l) and a_sag_l["sag_db"] <= -6.0
         and "sagging" not in [k for k, _s in kinds(a_sag_o)])
    flat = drone(3.0, 40.0, (2, 3, 5, 10))
    a_flat = kit.analyze(flat, SR, is_loop=True)
    gate("defect: a flat loop does not sag (the probe measures, it does not invent)",
         "sag %s dB, lra %s dB, rows %s" % (
             f(a_flat["sag_db"], 2), f(a_flat["lra_db"], 2),
             ",".join(k for k, _s in kinds(a_flat)) or "-"),
         "no sagging row, |sag| <= 1.0 dB (LRA is 0 on SFX-length material: 3 s short-term "
         "blocks do not exist, measured 0 on every corpus row, so sag is the loudness-range probe here)",
         "sagging" not in [k for k, _s in kinds(a_flat)] and abs(a_flat["sag_db"]) <= 1.0)

    # ---- the loop wrap: a loop can pass every level and step gate and still be
    # HEARD as a flap because its spectrum changes when it wraps.
    tc = np.concatenate([tone(1.5, 440.0, 4, 1.0, 0.3), tone(1.5, 4400.0, 2, 1.0, 0.3)])
    a_tc = kit.analyze(tc, SR, is_loop=True)
    gate("defect: loop_wrap_spectrum fires on a splice (138 dB of HF step at the join)",
         "max step %s dB, bands %s -> %s" % (
             f(kit.band_wrap_db(tc, SR)["max_step_db"], 2), kit.band_wrap_db(tc, SR)["bands"],
             ",".join("%s/%s" % (k, s) for k, s in kinds(a_tc) if s != "info")),
         "loop_wrap_spectrum/soft at >= 20 dB (the 4 accepted closed contract loops wrap at "
         "0.9-18.4 dB; 138 dB is a bright half glued to a dull half)",
         ("loop_wrap_spectrum", "soft") in kinds(a_tc)
         and kit.band_wrap_db(tc, SR)["max_step_db"] >= 20.0)
    for fd, want_max, want_fire in ((0.5, 5.0, False), (0.25, 20.0, True)):
        closed = kit.loop_close(flat, SR, fade_s=fd)
        bw = kit.band_wrap_db(closed, SR)
        a_cl = kit.analyze(closed, SR, is_loop=True)
        gate("defect: the wrap gate cuts inside a real xfade's HF cost (fade %s s on a flat bed)" % fd,
             "wrap %s dB, bands %s, rows %s" % (f(bw["max_step_db"], 2), bw["bands"],
                                                ",".join(k for k, _s in kinds(a_cl)) or "-"),
             ("no row, <= %s dB: a fade >= 0.5 s leaves the wrap clean (2.64 measured)" % want_max)
             if not want_fire else
             ("FIRES at %s dB: an equal-power xfade of COHERENT material moves the top bands "
              "7-21 dB, so the 20 dB law is not padded - the kit's answer is a longer fade, "
              "measured at 0.5 s" % f(bw["max_step_db"], 2)),
             (bw["max_step_db"] <= want_max and "loop_wrap_spectrum" not in [k for k, _s in kinds(a_cl)])
             if not want_fire else (("loop_wrap_spectrum", "soft") in kinds(a_cl)
                                    and bw["max_step_db"] >= want_fire))

    # ---- truncation: decay alone fired on 17 of 112 accepted rows. Truncation
    # is ending while still FALLING (tail_slope_db), not having decayed.
    a_cut = kit.analyze(tailcut(0.43), SR)
    gate("defect: truncated_end fires on a tail cut mid-fall (the slope is the law)",
         "ends %s dBFS, slope %s dB per 40 ms -> %s" % (
             f(a_cut["end_dbfs"], 1), f(a_cut["tail_slope_db"], 1),
             ",".join("%s/%s" % (k, s) for k, s in kinds(a_cut) if s != "info")),
         "truncated_end/soft: above -30 dBFS AND falling >= 8 dB per 40 ms (measured "
         "-24.0 / -8.9; the corpus rows that fire are step_walk_pair -15.4 and troll_hurt -11.0)",
         ("truncated_end", "soft") in kinds(a_cut) and a_cut["end_dbfs"] > -30.0
         and a_cut["tail_slope_db"] <= -8.0)
    a_full = kit.analyze(tailcut(2.0), SR)
    gate("defect: a full decay is not truncated (the probe separates the two cases)",
         "ends %s dBFS, slope %s dB per 40 ms, rows %s" % (
             f(a_full["end_dbfs"], 1), f(a_full["tail_slope_db"], 1),
             ",".join(k for k, _s in kinds(a_full)) or "-"),
         "no truncated_end row: the file reaches its floor (slope 0.0) even though it decayed "
         "the whole way down - the 17 false positives the decay-only law produced are gone",
         "truncated_end" not in [k for k, _s in kinds(a_full)]
         and abs(a_full["tail_slope_db"]) <= 0.5)
    a_flat2 = kit.analyze(drone(2.0, 40.0), SR)
    gate("defect: a sustained one-shot is not truncated",
         "ends %s dBFS, slope %s dB per 40 ms, rows %s" % (
             f(a_flat2["end_dbfs"], 1), f(a_flat2["tail_slope_db"], 1),
             ",".join(k for k, _s in kinds(a_flat2)) or "-"),
         "no truncated_end row: a drone ends at full level on a plateau (slope +0.58 measured), "
         "which is exactly why the AND with a negative slope is required",
         "truncated_end" not in [k for k, _s in kinds(a_flat2)]
         and a_flat2["end_dbfs"] > -30.0 and a_flat2["tail_slope_db"] > -8.0)
    a_cutloop = kit.analyze(tailcut(0.43), SR, is_loop=True)
    gate("defect: the truncation row is a one-shot law (a loop's tail is not a tail)",
         "same file as a loop: rows %s" % (",".join(k for k, _s in kinds(a_cutloop)) or "-"),
         "no truncated_end row when is_loop (a loop has no end to truncate; its laws are "
         "sagging and the wrap)",
         "truncated_end" not in [k for k, _s in kinds(a_cutloop)])

    a_sil = kit.analyze(np.zeros((1, int(0.5 * SR))), SR)
    gate("defect: silence fires when the engine made nothing",
         "rows %s, verdict %s" % (",".join("%s/%s" % (k, s) for k, s in kinds(a_sil)), a_sil["verdict"]),
         "silence/hard AND dropout/hard (digital silence is both), verdict FAIL",
         ("silence", "hard") in kinds(a_sil) and ("dropout", "hard") in kinds(a_sil)
         and a_sil["verdict"] == "FAIL")

    # ---- the attack law: WHEN the file starts making sound (the runner's gate)
    heads = []
    for ms in (0.0, 150.0, 300.0, 600.0):
        xh = tone(1.0, 220.0, 6, 1.0, 0.35)
        if ms:
            k = int(ms * SR / 1000.0)
            xh = np.concatenate([np.zeros(k), xh[:len(xh) - k]])
        heads.append((ms, [kit.start_ms(xh, SR, dyn_db=d) for d in (24.0, 30.0, 36.0)]))
    gate("start_ms: a silent head is read EXACTLY, and the dyn_db knob is a band, not a hair trigger",
         " | ".join("head %s ms -> %s ms (dyn 24/30/36)" % (f(ms, 0), "/".join(str(v) for v in vals))
                    for ms, vals in heads),
         "every head read back exactly (0/150/300/600) at all three dyn_db: the number is the first 10 ms frame whose RMS is within dyn_db of the file's loudest frame, so the knob only moves where an asset's own room tone lives (a game one-shot is 25-35 dB from peak to the tone that starts it)",
         all(v == int(ms) for ms, vals in heads for v in vals))
    blast = [kit.start_ms(clicks([0.0], seconds=1.0, level=0.9), SR),
             kit.start_ms(noise(3.0, 61, 0.2), SR)]
    gate("start_ms: a file that starts AT full blast reads 0 - the question kit.onsets cannot answer",
         "click at sample 0 -> %s ms, 3 s of noise -> %s ms, first flux onset of the click -> %s ms" % (
             blast[0], blast[1], kit.onsets(clicks([0.0], seconds=1.0, level=0.9), SR)[:1]),
         "0 and 0: onsets lists positive energy FLUX, so a clip that begins at full blast has NO onset at its head. Measured on the game set: sword_block's raw render peaks at frame 0 (the clang IS at sample 0), its first flux onset is 10 ms in the raw and 500 ms in the styled file, so the old 'first onset <= 250 ms' gate called an instant asset late at every rel. The ear hears LEVEL",
         blast == [0, 0])
    preroll = np.concatenate([noise(0.15, 5, 0.01), tone(0.85, 220.0, 6, 1.0, 0.35)])
    dyn_knob = [kit.start_ms(preroll, SR, dyn_db=d) for d in (24.0, 30.0, 36.0)]
    gate("start_ms: dyn_db is the asset's own dynamic window (a room tone that starts the file IS a start)",
         "a 150 ms -30 dB pre-roll then the event: start_ms %s ms at dyn 24/30/36" % (
             "/".join(str(v) for v in dyn_knob),),
         "monotone non-increasing in dyn_db (measured 150/0/0: at dyn 24 the pre-roll is under the floor and the event is the start, at 30 and 36 the pre-roll IS the start). The row knob is where the runner's 250 ms attack gate is calibrated, and the pair (start_ms, first_onset_ms) is reported together: one says when sound begins, the other where the events are",
         dyn_knob[0] == 150 and dyn_knob[0] >= dyn_knob[1] >= dyn_knob[2])

    # ---- the report itself: the payload the door sends
    a_rep = kit.analyze(t0, SR, label="tone")
    need = ("label", "sr", "channels", "dur_s", "peak_dbfs", "true_peak_dbfs", "rms_dbfs", "lufs",
            "lra_db", "sag_db", "lufs_mom_min", "lufs_mom_max", "lufs_mom_std", "frames", "win_s",
            "centroid_hz", "band", "hf_db_4_10k", "cpp", "hfn", "zcr", "floor_db",
            "rt60_s", "rt60_complete", "onset_s", "end_dbfs", "tail_slope_db", "decay_db", "step",
            "clip", "zero_runs", "dc", "hum", "defects", "verdict", "report_version")
    missing = [k for k in need if k not in a_rep]
    blob = json.dumps(a_rep, sort_keys=True)
    gate("analyze: the full surface, in one JSON the door can send",
         "%d keys, %d bytes, missing %s" % (len(a_rep), len(blob), missing or "none"),
         "every named key present (metrics + profile + band + step + clip + dc + hum + defects "
         "+ verdict), report_version 1, and small enough to return with an asset",
         not missing and a_rep["report_version"] == 1 and len(blob) <= 6144)
    gate("analyze: deterministic and serialisable (the door sends the same bytes twice)",
         "json equal across two calls: %s, verdict %s" % (
             blob == json.dumps(kit.analyze(t0, SR, label="tone"), sort_keys=True), a_rep["verdict"]),
         "byte-identical JSON, rounded numbers, verdict CLEAN on clean material",
         blob == json.dumps(kit.analyze(t0, SR, label="tone"), sort_keys=True)
         and a_rep["verdict"] == "CLEAN")
    gate("analyze: the verdict law (hard FAIL, soft WATCH, info-only CLEAN)",
         "tone %s / tone+dc %s / tone+spike %s" % (
             a_rep["verdict"], kit.analyze(t0 + 0.15, SR)["verdict"],
             kit.analyze(spike(t0, 0.35, 0.9), SR)["verdict"]),
         "CLEAN / WATCH / FAIL: the one word an agent acts on, with the rows behind it",
         a_rep["verdict"] == "CLEAN" and kit.analyze(t0 + 0.15, SR)["verdict"] == "WATCH"
         and kit.analyze(spike(t0, 0.35, 0.9), SR)["verdict"] == "FAIL")

    # ---- compare: the question an editor asks after an edit
    c0 = kit.compare(t0, t0, SR)
    gate("compare: identity is exactly zero everywhere (the baseline for every delta)",
         "%d metric deltas, all zero: %s, new %s, fixed %s, band_delta %s" % (
             len(c0["metrics"]), all(v["delta"] == 0 for v in c0["metrics"].values()),
             c0["new_defects"], c0["fixed_defects"], c0["band_delta"]),
         "every delta exactly 0 (not 'close'), no rows gained or lost, same_length True, "
         "band_delta all 0.0 - an edit that shows nothing on this is lying",
         all(v["delta"] == 0 for v in c0["metrics"].values()) and not c0["new_defects"]
         and not c0["fixed_defects"] and c0["same_length"]
         and all(b == 0.0 for b in c0["band_delta"]))
    gate("compare: every metric arrives as a before/after/delta triple",
         "%s" % ",".join(sorted(c0["metrics"])),
         "16 metrics, each {before, after, delta}, all deltas 0 on identity: the fixed shape "
         "an agent can parse without knowing the kit",
         len(c0["metrics"]) >= 16 and all(
             sorted(v) == ["after", "before", "delta"] for v in c0["metrics"].values()))
    g6 = kit.compare(t0, kit.gain(t0, 6.0), SR)
    gate("compare: a +6 dB gain moves loudness 6.00 and leaves the spectral SHAPE alone",
         "lufs %s, peak %s, true peak %s, band_delta %s" % (
             f(g6["metrics"]["lufs"]["delta"], 2), f(g6["metrics"]["peak_dbfs"]["delta"], 2),
             f(g6["metrics"]["true_peak_dbfs"]["delta"], 2), g6["band_delta"]),
         "lufs/peak/true-peak deltas 6.0 +/- 0.05; bands 1-4 delta 0.0 (band profiles are "
         "fractions of total power, so they are gain-invariant by construction - the top band's "
         "-5.96 is the relative floor of a quantised tone, measured, not a spectrum change)",
         near(g6["metrics"]["lufs"]["delta"], 6.0, 0.05)
         and near(g6["metrics"]["peak_dbfs"]["delta"], 6.0, 0.05)
         and near(g6["metrics"]["true_peak_dbfs"]["delta"], 6.0, 0.05)
         and all(abs(b) <= 0.05 for b in g6["band_delta"][:4]))
    bad = spike(t0, 0.35, 0.9)
    good = np.array(bad, "float64")
    i = int(0.35 * SR)
    good[i] = 0.5 * (good[i - 1] + good[i + 1])
    c1 = kit.compare(bad, good, SR)
    gate("compare: declicking a pop reports the rows FIXED and nothing NEW",
         "%s -> %s, fixed %s, new %s" % (c1["verdict_before"], c1["verdict_after"],
                                         [k for k, _s in c1["fixed_defects"]], c1["new_defects"]),
         "fixed = click, clipping, true_peak_over; new empty; FAIL -> CLEAN: one interpolated "
         "sample is the whole repair, and the tool says so",
         c1["verdict_before"] == "FAIL" and c1["verdict_after"] == "CLEAN"
         and sorted(k for k, _s in c1["fixed_defects"]) == ["click", "clipping", "true_peak_over"]
         and not c1["new_defects"])
    c2 = kit.compare(t0, rail(t0, 0.3, 4.0), SR)
    gate("compare: an edit that breaks something reports it as NEW defects",
         "new %s, verdict %s -> %s" % ([k for k, _s in c2["new_defects"]],
                                       c2["verdict_before"], c2["verdict_after"]),
         "new = click, clipping, true_peak_over, verdict CLEAN -> FAIL: the editor's stop rule",
         sorted(k for k, _s in c2["new_defects"]) == ["click", "clipping", "true_peak_over"]
         and c2["verdict_before"] == "CLEAN" and c2["verdict_after"] == "FAIL")
    tn = tone(1.0, 220.0, 8, 1.0, 0.35)
    lp = kit.lowpass(tn, SR, 600.0, 4)
    c3 = kit.compare(tn, lp, SR)
    gate("compare: a muffle shows up as the centroid AND the bands the cutoff cut",
         "centroid %s -> %s (delta %s), band_delta %s" % (
             f(c3["metrics"]["centroid_hz"]["before"], 1), f(c3["metrics"]["centroid_hz"]["after"], 1),
             f(c3["metrics"]["centroid_hz"]["delta"], 1), c3["band_delta"]),
         "centroid down ~129 Hz (measured 391.4 -> 262.4); sub/low/lowmid stay within 1.0 dB "
         "(all below 600 Hz), `mid` (500-1500, the band that STRADDLES the cutoff) loses 12.31, "
         "`upper` (1500-4000, fully above it) loses 66.84, `high` moves 0.97 (it was empty: a "
         "relative floor, measured) - so 'muffled' is a shape, not one number",
         c3["metrics"]["centroid_hz"]["delta"] <= -100.0
         and all(abs(b) <= 1.0 for b in c3["band_delta"][:3])
         and c3["band_delta"][3] <= -10.0 and c3["band_delta"][4] <= -60.0
         and abs(c3["band_delta"][5]) <= 2.0)
    c4 = kit.compare(t0, kit.apply_op("time_stretch", t0, SR, {"factor": 1.25}), SR)
    gate("compare: a time stretch reports the length change it made",
         "same_length %s, dur %s -> %s (delta %s)" % (
             c4["same_length"], f(c4["metrics"]["dur_s"]["before"], 3),
             f(c4["metrics"]["dur_s"]["after"], 3), f(c4["metrics"]["dur_s"]["delta"], 3)),
         "same_length False, dur delta +0.25 s on a 1.0 s file at factor 1.25: the pair "
         "(before, after) is what keeps a stretch from being mistaken for a crop",
         c4["same_length"] is False and near(c4["metrics"]["dur_s"]["delta"], 0.25, 0.02))

    # ---- the probes on their own (the ops call these; the door returns them)
    st_sp2 = kit.step_stats(spike(t0, 0.35, 0.9), SR)
    gate("step_stats: the ratios, the robust z, and WHERE the sharpest sample is",
         "max %s p999 %s median %s mad %s score %s z %s slew %s at %s s (slew at %s s)" % (
             f(st_sp2["max"], 5), f(st_sp2["p999"], 5), f(st_sp2["median"], 6), f(st_sp2["mad"], 6),
             f(st_sp2["score"], 1), f(st_sp2["z"], 1), f(st_sp2["slew"], 3), f(st_sp2["at_s"], 4),
             f(st_sp2["slew_at_s"], 4)),
         "score == max/median (+rounding), at_s names the injected sample (0.35), slew "
         "reported separately with its own time: the three numbers the click law is built from",
         near(st_sp2["score"], st_sp2["max"] / (st_sp2["median"] + 1e-12), 0.05)
         and near(st_sp2["at_s"], 0.35, 1e-4) and st_sp2["slew"] > 0.0
         and abs(st_sp2["z"] - (st_sp2["max"] - st_sp2["median"]) / (1.4826 * st_sp2["mad"])) <= 0.2)
    prof = kit.lufs_profile(drone(4.0, 40.0, (2, 3, 5, 10), ramp_to=0.3), SR)
    gate("lufs_profile: momentary series, LRA, sag, and the window it used",
         "frames %d at win %s s, moments %s..%s, LRA %s, sag %s dB" % (
             prof["frames"], f(prof["win_s"], 3), f(prof["lufs_mom_min"], 2),
             f(prof["lufs_mom_max"], 2), f(prof["lra_db"], 2), f(prof["sag_db"], 2)),
         ">= 8 momentary frames at 400 ms, max > min, sag <= -6.0 dB on a bed that loses "
         "12 dB over 4 s (EBU R 106 momentary; LRA needs 3 s short-term blocks)",
         prof["frames"] >= 8 and near(prof["win_s"], 0.4, 1e-6)
         and prof["lufs_mom_max"] > prof["lufs_mom_min"] and prof["sag_db"] <= -6.0)
    bw0 = kit.band_wrap_db(t0, SR)
    gate("band_wrap_db: the wrap's spectral step, band by band (6 named bands)",
         "max_step_db %s, %d band deltas" % (f(bw0["max_step_db"], 2), len(bw0["bands"])),
         "a dict with max_step_db and one signed dB per band (0.0 for a file that is the same "
         "material at both ends - a tone has no wrap to measure)",
         set(bw0) == {"max_step_db", "bands"} and len(bw0["bands"]) == 6
         and abs(bw0["max_step_db"]) <= 5.0)
    note("analysis law (2026-12-05): thresholds are cut on the 112 accepted game rows, and "
         "every detector here is gated on BOTH sides - firing on an injected defect and silent "
         "on accepted material. The click law needs two arms (score>=300 AND slew>=1.9, OR "
         "z>=200 AND slew>=0.6 AND max>=0.2) because a one-sample spike inflates its OWN slew "
         "denominator (0.9 spike on a tone: z 222, slew 0.774) and a designed burst saturates "
         "the score while slew sits at 0.405")
    note("analysis calibration: 0 hard and 0 soft rows over the 112 accepted corpus rows "
         "(temp/ears2.txt), 27 worst_step INFO pointers, and 2 genuine truncated_end rows "
         "(step_walk_pair slope -15.4, troll_hurt -11.0) - those two are real defects in "
         "accepted audio, reported for the owner, not tuned away")
    note("hum law: 16384-point window is itself the calibration - the shipped thresholds "
         "(excess >= 12 dB AND gap <= -20 dB) fire on a 40 Hz bed + 50 Hz spur from -39 dB "
         "rel. peak (27.0/-39.3) and on 0 of 112 rows; at 65536 the SAME thresholds reach -40 dB "
         "on noise but fire on 2 voiced rows (goblin_attack 100 Hz 13.7, goblin_die 180 Hz 15.0) - "
         "the voice's own pitch, so the coarse window ships (temp/ears7.txt, ears8.txt)")
    note("loop wrap law: 20 dB is not padded. A flat periodic bed closed with a 0.25 s "
         "equal-power xfade - the geometry the loop kit itself recommends - leaves 20.86 dB of "
         "band step at the join (top band 20.86, band 4 7.1); the same clip closed at 0.5 s "
         "wraps at 2.64 dB. HF-bearing loops want a fade >= 0.5 s, and the gate proves the "
         "threshold sees that")


# ------------------------------------------------------------------ style spine
def style_target(name):
    for step in reversed(kit.STYLES[name]):
        if step.get("op") == "normalize_lufs":
            return float(step["params"]["target"])
    return None


def gates_styles():
    srcs = {
        "impact": kit.mix_layers([kit.apply_gen("synth_thump", SR, {}),
                                  kit.apply_gen("synth_noise_sweep", SR, {"seconds": 0.35})]),
        "drone": drone(1.5, 40.0, (2, 3, 5, 10)),
        "foley": noise(1.2, 61, 0.30, lowpass_hz=6000),
    }
    for name in sorted(kit.STYLES):
        ys = [kit.apply_style(name, x, SR) for x in srcs.values()]
        tgt = style_target(name)
        ok = all(bool(np.isfinite(y).all()) for y in ys)
        ok = ok and all(kit.peak_dbfs(y) <= 0.05 for y in ys)
        ok = ok and all(kit.lufs(y, SR) > -60.0 for y in ys)
        louds = [kit.lufs(y, SR) for y in ys]
        # A far/dull take has almost no K-weighted energy, so reaching its LUFS
        # target needs more gain than the -1 dBFS peak ceiling allows: that is a
        # measured limit (dungeon_far lands -21.0 with the peak at -1.0), printed,
        # not hidden. A style that is LOW with headroom left is a real failure.
        limited = [y for y, v in zip(ys, louds)
                   if tgt is not None and abs(v - tgt) > 1.5 and kit.peak_dbfs(y) >= -1.15]
        if tgt is not None:
            ok = ok and all(abs(v - tgt) <= 1.5 or kit.peak_dbfs(y) >= -1.15
                            for y, v in zip(ys, louds))
        gate("style %-15s: legal, non-silent, on its loudness target" % name,
             "peak %s dBFS, LUFS %s..%s (target %s, %d peak-limited)" % (
                 f(max(kit.peak_dbfs(y) for y in ys), 1), f(min(louds), 1), f(max(louds), 1),
                 "none" if tgt is None else f(tgt, 1), len(limited)),
             "finite, peak <= 0, LUFS within 1.5 dB (or peak-limited at -1)", ok)
    mid = [kit.apply_style("dungeon_mid", x, SR) for x in srcs.values()]
    raw = list(srcs.values())
    spread = max(kit.lufs(y, SR) for y in mid) - min(kit.lufs(y, SR) for y in mid)
    tilt1 = [kit.band_db(y, SR, 4000, 10000) - kit.band_db(y, SR, 400, 1200) for y in mid]
    tilt0 = [kit.band_db(x, SR, 4000, 10000) - kit.band_db(x, SR, 400, 1200) for x in raw]
    tspread, t0spread = max(tilt1) - min(tilt1), max(tilt0) - min(tilt0)
    cen1 = [kit.centroid(y, SR) for y in mid]
    cen0 = [kit.centroid(x, SR) for x in raw]
    cspread, c0spread = max(cen1) - min(cen1), max(cen0) - min(cen0)
    gate("cohesion: one style = one loudness (the 'they belong' law)",
         "spread %s dB across 3 sources" % f(spread, 2), "<= 1.0 dB", spread <= 1.0)
    gate("cohesion: one style pulls the HF tilt spread together (the shared air law)",
         "spread %s -> %s dB across 3 sources" % (f(t0spread, 1), f(tspread, 1)),
         "styled <= raw / 2 and <= 20 dB", tspread <= 0.5 * t0spread and tspread <= 20.0)
    gate("cohesion: and pulls the centroid spread together (one room, one tone)",
         "spread %s -> %s Hz across 3 sources" % (f(c0spread, 0), f(cspread, 0)),
         "styled <= raw / 2", cspread <= 0.5 * c0spread)
    src = srcs["impact"]
    close, midd, far = (kit.apply_style(s, src, SR) for s in ("dungeon_close", "dungeon_mid", "dungeon_far"))
    cc, cm, cf = (kit.centroid(y, SR) for y in (close, midd, far))
    lc, lm, lf = (kit.lufs(y, SR) for y in (close, midd, far))
    gate("space law: close/mid/far get progressively duller",
         "centroid %s / %s / %s Hz" % (f(cc, 0), f(cm, 0), f(cf, 0)),
         "each step >= 60 Hz lower", cc - cm >= 60.0 and cm - cf >= 60.0)
    gate("space law: and progressively quieter", "LUFS %s / %s / %s" % (f(lc, 1), f(lm, 1), f(lf, 1)),
         "each step >= 1.5 dB", lc - lm >= 1.5 and lm - lf >= 1.5)
    tone_src = tone(0.9, 180.0, 7, 1.0, 0.4)
    big = kit.apply_style("monster_large", tone_src, SR)
    small = kit.apply_style("monster_small", tone_src, SR)
    d_big, d_small = st(f0_of(big), f0_of(tone_src)), st(f0_of(small), f0_of(tone_src))
    gate("creature law: monster_large is clearly bigger", "f0 %s st" % sg(d_big),
         "<= -3.0 st", d_big <= -3.0)
    gate("creature law: monster_small is clearly smaller", "f0 %s st" % sg(d_small),
         ">= +2.5 st", d_small >= 2.5)
    wall = kit.apply_style("behind_wall", srcs["foley"], SR)
    gate("behind_wall: the wall is a real lowpass",
         "HF %s dB vs raw" % sg(kit.band_db(wall, SR, 4000, 10000) - kit.band_db(srcs["foley"], SR, 4000, 10000)),
         "<= -8 dB", kit.band_db(wall, SR, 4000, 10000) - kit.band_db(srcs["foley"], SR, 4000, 10000) <= -8.0)
    try:
        kit.apply_style("no_such_room", src, SR)
        raised = ""
    except ValueError as exc:
        raised = str(exc)
    gate("door input law: unknown style is refused", raised[:46], "ValueError naming the styles",
         "unknown style" in raised)
    try:
        kit.apply_op("no_such_op", src, SR, {})
        raised = ""
    except ValueError as exc:
        raised = str(exc)
    gate("door input law: unknown op is refused", raised[:46], "ValueError listing the ops",
         "unknown op" in raised)
    gate("chain shorthand: {\"style\": name} works",
         "LUFS %s" % f(kit.lufs(kit.chain([{"style": "stone_dry"}], src, SR), SR), 2),
         "same as apply_style", near(kit.lufs(kit.chain([{"style": "stone_dry"}], src, SR), SR),
                                     kit.lufs(kit.apply_style("stone_dry", src, SR), SR), 0.01))
    return srcs


# ------------------------------------------------------------------ streaming
def gates_streaming():
    src = tone(1.2, 220.0, 6, 1.0, 0.4, sr=SR)
    fx = kit.VoiceFX(SR)
    out = np.concatenate([fx.process(src), fx.flush()])
    gate("VoiceFX neutral: pass-through, bit-exact",
         "pass_through=%s, len %d/%d, max diff %s" % (fx.pass_through, len(out), len(src),
                                                        f(float(np.abs(out - src).max()), 9)),
         "pass_through True, identical samples", fx.pass_through and float(np.abs(out - src).max()) == 0.0)
    clamp = kit.VoiceFX(SR, rate=1.6, pitch_st=8.0, tilt_db=20.0, chest_db=-20.0)
    gate("VoiceFX: measured ceilings are enforced, not documented",
         "rate %s pitch %s tilt %s chest %s" % (f(clamp.rate), f(clamp.pitch_st), f(clamp.tilt_db), f(clamp.chest_db)),
         "1.25 / +3.0 / +6.0 / -9.0 (the Halo ceiling law)",
         clamp.rate == 1.25 and clamp.pitch_st == 3.0 and clamp.tilt_db == 6.0 and clamp.chest_db == -9.0)

    def streamed(fx, x, chunks):
        parts = []
        n = len(x)
        step = max(1, n // chunks)
        for i in range(0, n, step):
            parts.append(fx.process(x[i:i + step]))
        parts.append(fx.flush())
        return np.concatenate(parts)

    fx2 = kit.VoiceFX(SR, pitch_st=3.0)
    many = streamed(fx2, src, 14)
    fx3 = kit.VoiceFX(SR, pitch_st=3.0)
    once = np.concatenate([fx3.process(src), fx3.flush()])
    n = min(len(many), len(once))
    exact = bool(np.array_equal(many[:n], once[:n]))
    dif = -200.0 if exact else 20 * math.log10(
        float(np.sqrt(((many[:n] - once[:n]) ** 2).mean())) /
        (float(np.sqrt((once[:n] ** 2).mean())) + 1e-12))
    gate("VoiceFX: chunked == one-shot (streaming is deterministic)",
         "len %d / %d, diff %s dB, exact=%s" % (len(many), len(once), f(dif, 1), exact),
         "<= -60 dB relative, length within 1 %",
         dif <= -60.0 and abs(len(many) - len(once)) <= 0.01 * len(once))
    f0 = f0_of(many)
    gate("VoiceFX: +3 st streamed lands on pitch", "f0 %s st, len x %s" % (
        sg(st(f0, 220.0)), f(len(many) / len(src), 3)),
         "+3.0 st +/- 0.8, length within 4 %", abs(st(f0, 220.0) - 3.0) <= 0.8 and near(len(many) / len(src), 1.0, 0.04))
    fx4 = kit.VoiceFX(SR, rate=1.25)
    fast = streamed(fx4, src, 14)
    gate("VoiceFX: rate 1.25 shortens by 1/rate", "len x %s" % f(len(fast) / len(src), 3),
         "0.80 +/- 0.04", near(len(fast) / len(src), 0.8, 0.04))
    wide = noise(1.2, 71, 0.30)                      # energy in the tilt band
    fx5 = kit.VoiceFX(SR, tilt_db=-9.0)
    tilted = streamed(fx5, wide, 6)
    d = kit.band_db(tilted, SR, 5000, 11000) - kit.band_db(wide, SR, 5000, 11000)
    gate("VoiceFX: tilt -9 dB is a measured HF move", sg(d, 1) + " dB at 5-11k",
         "-9.0 dB +/- 2.5", near(d, -9.0, 2.5))
    fx6 = kit.VoiceFX(SR, chest_db=-6.0)
    chest = streamed(fx6, tone(1.0, 150.0, 8, 1.0, 0.4), 6)
    d2 = kit.band_db(chest, SR, 100, 250) - kit.band_db(tone(1.0, 150.0, 8, 1.0, 0.4), SR, 100, 250)
    gate("VoiceFX: chest -6 dB is a measured 100-250 Hz move", sg(d2, 1) + " dB at 100-250 Hz",
         "-6.0 dB +/- 2.5", near(d2, -6.0, 2.5))


# ------------------------------------------------- length + fill (the P0.4b edit lane)
# A length edit is a DECAY edit, and a fill is a CLAIM about material, so both
# lanes are gated on the owner's ACCEPTED files: every requirement below is one
# of the 2026-12-11 measurements on them - the attack that stays bit-identical,
# the cap that reports its own shortfall, the clang that must be REFUSED, the
# WSOLA grid's unplaced digital silence (a `dropout` row at 74 ms), and the
# equal-POWER join that landed +0.85 dBFS while fixing a hole (`clipping` bought
# with a repair), which is why every join in this lane is equal GAIN.
def gates_length_edit():
    here = os.path.dirname(os.path.abspath(__file__))
    with open(os.path.join(here, "accepted_corpus.json"), "r") as fh:
        corp = json.load(fh)

    def accp(rid):
        p = (corp.get("by_id") or {}).get(rid, {}).get("path")
        if not p or not os.path.exists(p):
            raise AssertionError("the accepted corpus names no readable %s file (%s): "
                                 "re-run audio\\characterize.py corpus" % (rid, p))
        return p

    def blocked(pairs_list):
        return [p for p in (pairs_list or []) if str(p[1]) in ("hard", "soft")]

    def hole(xx, xsr, at_s=0.2, ms=30.0):
        y = np.atleast_2d(np.asarray(xx, "float32")).copy()
        i0 = int(round(at_s * xsr))
        i1 = i0 + int(round(ms * 0.001 * xsr))
        y[:, i0:i1] = 0.0
        return (y[0] if np.ndim(xx) == 1 else y), i0, i1

    x, sr = kit.load(accp("step_walk"))
    n = int(np.atleast_2d(x).shape[1])
    a0 = kit.analyze(x, sr)
    y, rep = kit.extend_tail(x, sr, add_s=0.4)
    ny = int(np.atleast_2d(y).shape[1])
    attack = int((rep["split_s"] - rep["xf_ms"] / 1000.0) * sr)
    d0 = float(np.max(np.abs(np.atleast_2d(x)[:, :attack] - np.atleast_2d(y)[:, :attack])))
    gate("extend_tail: the attack is bit-identical, the length is the ask",
         "%d -> %d frames (ask %d), attack %d frames diff %s"
         % (n, ny, n + int(round(0.4 * sr)), attack, f(d0, 9)),
         "exact (+/- 2 frames), attack diff 0.0",
         abs(ny - (n + int(round(0.4 * sr)))) <= 2 and d0 == 0.0)
    z, _rz = kit.mix_level(y, sr, target=a0["lufs"], ceiling_dbfs=-0.9, max_rounds=16)
    cz = kit.compare(x, z, sr)
    gate("extend_tail then the ladder: the rung comes back, the peak never rises",
         "LUFS %s -> %s, peak %s -> %s dBFS, new %s"
         % (f(a0["lufs"], 2), f(kit.lufs(z, sr), 2), f(a0["peak_dbfs"], 2),
            f(kit.peak_dbfs(z), 2), cz["new_defects"]),
         "|LUFS - rung| <= 0.5, peak <= before + 0.05, 0 new hard/soft",
         abs(kit.lufs(z, sr) - a0["lufs"]) <= 0.5
         and kit.peak_dbfs(z) <= a0["peak_dbfs"] + 0.05
         and not blocked(cz["new_defects"]))
    y2, rep2 = kit.extend_tail(x, sr, add_s=2.0)
    n2 = int(np.atleast_2d(y2).shape[1])
    c2 = kit.compare(x, y2, sr)
    gate("extend_tail: the cap is honesty - past the decay it lands SHORT and says so",
         "ask +2.0 s, max_add_s %s, landed +%s s, short_s %s, capped %s, new %s"
         % (f(rep2["max_add_s"], 4), f(rep2["add_s"], 4), f(rep2["short_s"], 4),
            rep2["capped"], c2["new_defects"]),
         "capped True, 0 < max_add_s < 2.0, short_s > 0, n < ask, 0 new hard/soft",
         rep2["capped"] is True and 0.0 < rep2["max_add_s"] < 2.0
         and rep2["short_s"] > 0.0 and n < n2 < n + int(round(2.0 * sr))
         and not blocked(c2["new_defects"]))
    sw, swsr = kit.load(accp("sword_hit_monster"))
    nsw = int(np.atleast_2d(sw).shape[1])
    ry, rrep = kit.extend_tail(sw, swsr, add_s=1.2)
    gate("extend_tail: a clang with no decay is REFUSED with a reason, not smeared",
         "tail %s ms, max_add_s %s, refused %s, %d -> %d frames"
         % (f(1000.0 * rrep["tail_s"], 1), f(rrep["max_add_s"], 4), rrep["refused"],
            nsw, int(np.atleast_2d(ry).shape[1])),
         "refused True, reason names the decay in ms and 're-render', length kept",
         rrep["refused"] is True and "re-render" in str(rrep["reason"])
         and "ms" in str(rrep["reason"]) and int(np.atleast_2d(ry).shape[1]) == nsw)
    zeros = []
    for rid, add in (("step_walk", 0.4), ("stairs_stone", 0.4),
                     ("loot_chest", 0.4), ("amb_forest", 2.0)):
        xx, xsr = kit.load(accp(rid))
        yy, rr = kit.extend_tail(xx, xsr, add_s=add)
        zr = kit.zero_runs(yy, xsr)
        if rr.get("refused") is False and zr["longest_ms"] >= 3.0:
            zeros.append("%s %s ms" % (rid, f(zr["longest_ms"], 1)))
    gate("extend_tail: the WSOLA grid's unplaced tail never ships as a dropout",
         "4 assets extended, zero runs >= 3 ms: %s" % (", ".join(zeros) or "none"),
         "none (a WSOLA output's last window is digital silence: cut at the last "
         "audible sample, never pad a silent ending with silence)",
         not zeros)

    hx, i0, i1 = hole(sw, swsr, 0.2, 30.0)
    ia = kit.analyze(hx, swsr)
    spans = [[i0 / float(swsr), i1 / float(swsr)]]
    hy, hrep = kit.inpaint(hx, swsr, spans=spans, mode="neighbour")
    ch = kit.compare(hx, hy, swsr)
    za = kit.zero_runs(hy, swsr)
    ent = (hrep.get("spans") or [{}])[0]
    gate("inpaint: a 30 ms dropout heals from the neighbour span (the row goes)",
         "zeros %s -> %s ms, fixed %s, new %s, verdict %s -> %s"
         % (f(ia["zero_runs"]["longest_ms"], 1), f(za["longest_ms"], 1),
            ch["fixed_defects"], ch["new_defects"], ch["verdict_before"],
            ch["verdict_after"]),
         "dropout/hard in fixed_defects, longest zero run < 3 ms, 0 new hard/soft, "
         "before FAIL and after CLEAN",
         ["dropout", "hard"] in [list(p) for p in ch["fixed_defects"]]
         and za["longest_ms"] < 3.0 and not blocked(ch["new_defects"])
         and ch["verdict_before"] == "FAIL" and ch["verdict_after"] == "CLEAN")
    gate("inpaint: the join is equal GAIN - a repair never raises the peak",
         "peak %s -> %s dBFS (ceiling -0.9), source %s s at %s ms"
         % (f(ia["peak_dbfs"], 2), f(kit.peak_dbfs(hy), 2), ent.get("src_s"),
            f(1000.0 * (i1 - i0) / swsr, 1)),
         "after <= before + 0.01 and <= -0.89 (an equal-POWER join measured +0.85 dBFS)",
         kit.peak_dbfs(hy) <= ia["peak_dbfs"] + 0.01 and kit.peak_dbfs(hy) <= -0.89)
    stp = accp("step_walk_pair")                       # the sibling take, as a PATH
    gx, j0, j1 = hole(x, sr, 0.45, 30.0)
    ga = kit.analyze(gx, sr)
    gy, grep = kit.inpaint(gx, sr, spans=[[j0 / float(sr), j1 / float(sr)]],
                           mode="take", src=stp)
    cg = kit.compare(gx, gy, sr)
    zg = kit.zero_runs(gy, sr)
    ent2 = (grep.get("spans") or [{}])[0]
    gate("inpaint: a take fill names the sibling it borrowed (source, lag, corr)",
         "src %s s of %s, corr %s, fill %s dBFS, zeros %s -> %s ms"
         % (ent2.get("src_s"), os.path.basename(stp), ent2.get("corr"),
            ent2.get("fill_rms_dbfs"), f(ga["zero_runs"]["longest_ms"], 1),
            f(zg["longest_ms"], 1)),
         "ok True, src_s and corr not None, dropout in fixed_defects, "
         "0 new hard/soft, longest zero run < 3 ms",
         ent2.get("ok") is True and ent2.get("src_s") is not None
         and ent2.get("corr") is not None
         and ["dropout", "hard"] in [list(p) for p in cg["fixed_defects"]]
         and not blocked(cg["new_defects"]) and zg["longest_ms"] < 3.0)

    tuple_ops = [k for k, fn in kit.REPORT_OPS.items()
                 if k not in kit.OPS or not isinstance(fn(x, sr), tuple)
                 or len(fn(x, sr)) != 2 or not isinstance(fn(x, sr)[1], dict)]
    r_out = {}
    kit.apply_op("declick", hx, swsr, {}, report_out=r_out)
    reps = []
    kit.chain([{"op": "extend_tail", "params": {"add_s": 0.4}},
               {"op": "mix_level", "params": {"target": a0["lufs"], "ceiling_dbfs": -0.9}}],
              x, sr, reports=reps)
    gate("the op's report reaches the caller (apply_op report_out, chain reports)",
         "%d report ops, %d bad, declick report %d keys, chain reports %s"
         % (len(kit.REPORT_OPS), len(tuple_ops), len(r_out),
            ", ".join("%s(%d keys)" % (e["op"], len(e["report"])) for e in reps)),
         "0 bad, declick fills report_out, the chain reports both steps in order",
         not tuple_ops and "score_out" in r_out and "pops" in r_out
         and [e["op"] for e in reps] == ["extend_tail", "mix_level"])


# ------------------------------------------------------------------ characterization
# The kit's op surface and its material are CHARACTERIZED, not documented from
# memory: audio\characterize.py measures (a) every accepted WAV the owner kept and
# (b) every op in kit.OPS on four standard signals, and writes the answers next to
# this file. These gates keep those files true, because the next model reads them
# before it touches the GPU - a stale op table is worse than none.
def gates_characterization():
    import gm_set
    here = os.path.dirname(os.path.abspath(__file__))
    ops_p = os.path.join(here, "ops_character.json")
    corp_p = os.path.join(here, "accepted_corpus.json")
    sig = ("transient", "bed", "tone", "voice")
    gate("characterize.py: both characterization files exist",
         "ops %s, corpus %s" % (os.path.exists(ops_p), os.path.exists(corp_p)),
         "both present (python audio\\characterize.py ops|corpus)",
         os.path.exists(ops_p) and os.path.exists(corp_p))
    if not (os.path.exists(ops_p) and os.path.exists(corp_p)):
        return
    with open(ops_p, "r") as fh:
        ops = json.load(fh)
    missing = [n for n in kit.OPS if n not in ops]
    holes = [(n, s) for n, cell in ops.items() for s in sig if s not in cell]
    errs = [(n, s, cell[s]["error"]) for n, cell in ops.items()
            for s in cell if "error" in cell[s]]
    gate("ops_character: every kit.OPS entry is characterized on all four signals",
         "%d/%d ops, %d holes" % (len(kit.OPS) - len(missing), len(kit.OPS), len(holes)),
         "0 missing, 0 holes", not missing and not holes)
    # An op that only runs on mono is a door that refuses its own contract: the
    # contract is 2-D (ch, n). Characterization found exactly two - reverb_conv
    # ("in1 and in2 should have the same dimensionality") and silence_after
    # ("all the input arrays must have same number of dimensions") - and they are
    # now fixed, so a 0-error table is the law, and the two fixes get their own
    # gates below so they cannot silently regress.
    gate("ops_character: no op raises on a stereo signal (the contract-shape law)",
         "%d errors%s" % (len(errs), "" if not errs else " (first: %s/%s: %s)"
                          % (errs[0][0], errs[0][1], errs[0][2][:60])),
         "0 errors over %d ops x 4 signals" % len(kit.OPS), not errs)
    # the two found bugs, gated directly
    st = kit.to_stereo(noise(0.25, 5, 0.3))
    pad = kit.silence_after(st, SR, 0.2)
    gate("silence_after: 2-D safe, appends the asked silence",
         "%d ch, %d -> %d frames" % (pad.shape[0], st.shape[-1], pad.shape[-1]),
         "2 channels, +9600 frames, tail silent",
         pad.shape[0] == 2 and pad.shape[-1] == st.shape[-1] + int(0.2 * SR)
         and float(np.abs(pad[:, -int(0.2 * SR):]).max()) == 0.0)
    ir_a = noise(0.12, 9, 0.5)
    ir2 = np.stack([ir_a, np.roll(ir_a, int(0.004 * SR))])
    rv2 = kit.reverb_conv(st, SR, ir=ir2, wet=0.35)
    rv1 = kit.reverb_conv(st, SR, ir=ir_a, wet=0.35)
    gate("reverb_conv: a stereo IR per channel, a 1-D IR broadcast to both",
         "2ch ir -> %d ch, 1-D ir -> %d ch, finite=%s"
         % (rv2.shape[0], rv1.shape[0], bool(np.isfinite(rv2).all())),
         "stereo out of both, length preserved, all finite",
         rv2.shape == st.shape and rv1.shape == st.shape and bool(np.isfinite(rv2).all()))
    # A 2-channel IR must convolve PER CHANNEL (that is what a measured stereo IR's
    # image is); a 1-D IR feeds both channels, so its pair is identical.
    gate("reverb_conv: a stereo IR keeps an image (the two channels differ)",
         "stereo ir max channel diff %s, 1-D ir %s"
         % (f(float(np.abs(rv2[0] - rv2[1]).max()), 6), f(float(np.abs(rv1[0] - rv1[1]).max()), 6)),
         "> 0 for the 2-channel IR, == 0 for the 1-D IR",
         float(np.abs(rv2[0] - rv2[1]).max()) > 0.0
         and float(np.abs(rv1[0] - rv1[1]).max()) == 0.0)
    # the short-take reference (measured: this refusal killed all six step_walk
    # candidates of A/B run #1 - a 60 ms heel click is shorter than one BS.1770
    # window, which is a fact about the METER, not a verdict on the material)
    click = kit.to_stereo(noise(0.06, 3, 0.5))
    out, rep = kit.match_takes([click], SR, ref_lufs=-30.0, names=["click"], refs=[None])
    row0 = rep["takes"][0]
    gate("match_takes: a take shorter than one loudness window is skipped, not refused",
         "skipped=%s unmeasurable=%s gain %s dB"
         % (row0.get("skipped"), row0.get("unmeasurable"), f(row0["gain_db"], 1)),
         "skipped and unmeasurable, 0.0 dB, length preserved",
         row0.get("skipped") is True and row0.get("unmeasurable") is True
         and row0["gain_db"] == 0.0 and out[0].shape == click.shape)
    refused = None
    try:
        kit.match_takes([click], SR, ref_lufs=-30.0, names=["click"], refs=[-30.0])
    except ValueError as exc:
        refused = str(exc)
    gate("match_takes: with a reference asked it still refuses (no fake LUFS)",
         "%s" % (refused[:60] if refused else "no refusal"),
         "a ValueError naming the loudness window", bool(refused) and "loudness window" in refused)
    # THE COLOUR LAWS ARE CUT ON THE ACCEPTED CORPUS: every A/B row's colour law has
    # to be satisfiable by the owner's accepted sibling, and a row that tightens
    # past it has to declare and cite that. Run #1 (2026-12-10, 96 candidates, 62
    # failed): 23 band floors and 42 centroid windows refused material the accepted
    # files themselves do not meet, and the SAME prompt on the SAME arm moved the
    # final centroid by a factor of 10 across seeds.
    with open(corp_p, "r") as fh:
        corp = json.load(fh)
    with open(os.path.join(here, "gm_ab.json"), "r") as fh:
        ab = json.load(fh)
    ids = [r["id"] for r in ab["kinds"]]
    have = [i for i in ids if i in corp["by_id"]]
    gate("accepted_corpus: the A/B rows have accepted siblings to be cut against",
         "%d/%d rows measured in the corpus" % (len(have), len(ids)),
         ">= 14 (the 16-row A/B set, from C:\\forge\\ComfyUI\\output\\gm_sfx)",
         len(have) >= 14)
    probs, checked = gm_set.accepted_law_problems(ab)
    tight = [r["id"] for r in ab["kinds"] if r.get("law_tightens_accepted")]
    gate("the colour laws fit the ACCEPTED file (the law-cut law)",
         "%d rows checked, %d problems, declared tightenings: %s"
         % (checked, len(probs), ", ".join(tight) or "none"),
         "0 problems (widen the law, or declare law_tightens_accepted with a note)",
         not probs)
    gate("the complaint rows declare that they tighten past the accepted file",
         "%s" % (", ".join(tight) or "none"),
         "amb_forest and amb_tavern (the cicada bed, the melodic tavern)",
         set(tight) == {"amb_forest", "amb_tavern"})
    # THE MEASURE TABLE IS ONE CODE PATH. `kit.measure` is the canonical table: the
    # corpus was written from it, the audio door answers from it, and gm_ab.json's
    # colour laws are cut from it. It moved from characterize.py into kit.py on
    # 2026-12-10 for exactly this reason, so this gate pins the delegation and the
    # reproduction of the committed corpus.
    import characterize as char
    sample_ids = [i for i in ("sword_hit_monster", "step_walk", "amb_forest")
                  if i in corp["by_id"]]
    same, holes = True, []
    for rid in sample_ids:
        p = corp["by_id"][rid]["path"]
        if not os.path.exists(p):
            holes.append(rid + ":file")
            continue
        xx, xsr = kit.load(p)
        m1, m2 = kit.measure(xx, xsr), char.measure(xx, xsr)
        same = same and m1 == m2
        holes += ["%s:%s" % (rid, k) for k in char.MEAS if k not in m1]
    nomiss = [k for k in char.MEAS for _id, row in corp["by_id"].items() if k not in row]
    gate("the measure table is ONE code path (kit.measure == characterize.measure)",
         "%d accepted files identical, %d missing keys in code, %d in the corpus"
         % (len(sample_ids), len(holes), len(nomiss)),
         "0 diffs, 0 missing keys (a law, the corpus and a door answer share one table)",
         same and not holes and not nomiss)
    # THE DEFECT ROWS ARE A LIST OF DICTS. The door's first `_measure` read
    # analyze()["defects"] as a dict (`...get("summary")`) and raised AttributeError
    # on the first accepted file that carried a defect, so the reading lives in
    # kit.measure and this gate feeds it a rail.
    rail = np.clip(1.35 * np.sin(2 * np.pi * 110.0 * np.arange(int(0.6 * SR)) / SR),
                   -1.0, 1.0).astype("float32")
    rows = kit.analyze(rail, SR)["defects"]
    md = kit.measure(rail, SR, with_defects=True)
    dks = md.get("defects") or []
    gate("kit.measure reads analyze's defects as the LIST it is",
         "analyze rows %s, measure defects %s, verdict %s"
         % (type(rows).__name__, ",".join(dks[:4]), md.get("verdict")),
         "a list of dicts in, sorted 'kind/severity' strings out, clipping/hard named",
         isinstance(rows, list) and rows and all(isinstance(r, dict) for r in rows)
         and all(isinstance(s, str) and "/" in s for s in dks)
         and "clipping/hard" in dks and md.get("verdict") == "FAIL")
    # THE DOOR IS PART OF THE KIT: it has to import, and its answers have to be the
    # same numbers. Importing it starts no server (the server starts in main()).
    import importlib.util
    door_p = os.path.join(os.path.dirname(here), "tools", "audio_mcp.py")
    door, derr = None, None
    try:
        dspec = importlib.util.spec_from_file_location("audio_mcp_door", door_p)
        door = importlib.util.module_from_spec(dspec)
        dspec.loader.exec_module(door)
    except Exception as exc:                                           # noqa: BLE001
        derr = "%s: %s" % (type(exc).__name__, exc)
    gate("the audio door imports (tools\\audio_mcp.py, no server at import)",
         ("%d tools, ok" % len(door.TOOLS)) if door else derr,
         "imports clean, the 15 audio_* tools registered",
         door is not None and len(door.TOOLS) >= 15)
    if door:
        p = corp["by_id"][sample_ids[0]]["path"]
        xx, xsr = kit.load(p)
        dm, km = door._measure(xx, xsr), kit.measure(xx, xsr, with_defects=True)
        shared = [k for k in km if k in dm]
        drift = [k for k in shared if dm[k] != km[k]]
        names = sorted(door.TOOLS)
        need = set("audio_" + s for s in ("health", "caps", "laws", "ops", "analyze",
                                          "compare", "edit", "place", "loop",
                                          "generate", "render_row", "replay",
                                          "validate_spec", "getfile", "free"))
        gate("the door's measures are kit.measure's numbers (no second table)",
             "%d/%d shared keys, %d diffs, %d tools"
             % (len(shared), len(km), len(drift), len(names)),
             "0 diffs, every key covered, the 15-tool audio_* surface",
             not drift and len(shared) == len(km) and need <= set(names))
    # THE P0.4 EDITING LANE, GATED LOCALLY (0 door calls, 0 GPU). `verify_edit.py`
    # runs the same claims over HTTP against the live door; what lives here is the
    # part that has to be true for that suite to MEAN anything: it imports, its
    # injections fire on the accepted audio (an inert injection passes everything
    # and proves nothing), its severity filter is the law, and the two findings the
    # lane produced on 2026-12-10 are pinned as numbers.
    ve, verr = None, None
    try:
        vspec = importlib.util.spec_from_file_location(
            "verify_edit_lane", os.path.join(here, "verify_edit.py"))
        ve = importlib.util.module_from_spec(vspec)
        vspec.loader.exec_module(ve)
    except Exception as exc:                                           # noqa: BLE001
        verr = "%s: %s" % (type(exc).__name__, exc)
    gate("verify_edit.py (the P0.4 editing lane) imports and registers its probes",
         ("%d probes" % len(ve.PROBES)) if ve else verr,
         "imports clean, >= 11 probes (one per defect the analysis surface names)",
         ve is not None and len(ve.PROBES) >= 11)
    if ve:
        dirty = [["worst_step", "info"], ["clipping", "hard"]]
        gate("an editing gate filters compare's new_defects BY SEVERITY",
             "blocking %s | info %s" % (ve.blocking(dirty), ve.info(dirty)),
             "hard+soft only vs the pointer: kit.defects emits the worst_step INFO row only when "
             "the click law does NOT fire, so repairing a click ALWAYS creates a 'new' info row "
             "(measured: score 1245.88 -> 36.16 and new_defects [['worst_step','info']])",
             ve.blocking(dirty) == [["clipping", "hard"]]
             and ve.info(dirty) == [["worst_step", "info"]])
        sw, swsr = kit.load(os.path.join(ve.SUBJ, "sword_hit_monster.wav"))
        cave, cvsr = kit.load(os.path.join(ve.SUBJ, "amb_cave.wav"))
        loot, ltsr = kit.load(os.path.join(ve.SUBJ, "loot_chest.wav"))
        fire = {}
        for tag, sig, srr, want in (("clipping", ve.inject_clip(sw), swsr, "clipping"),
                                    ("click", ve.inject_clicks(cave, cvsr), cvsr, "click"),
                                    ("dc_offset", ve.inject_dc(sw), swsr, "dc_offset"),
                                    ("dropout", ve.inject_dropout(loot, ltsr), ltsr, "dropout"),
                                    ("hum", ve.mains_hum(), 48000, "hum")):
            fire[tag] = want in set(r["kind"] for r in kit.defects(sig, srr))
        gate("every verify_edit injection fires the law it claims (on the accepted audio)",
             ", ".join("%s %s" % (k, "fires" if v else "INERT") for k, v in sorted(fire.items())),
             "all 5 fire (a suite whose injection is inert reports a repair that was never needed)",
             all(fire.values()))
        # FINDING 1: a colour lift is a PEAK law, and the level lane is what makes
        # it shippable (measured on the accepted sword: the file arrives at -0.93 dBFS).
        dull = kit.lowpass(sw, swsr, 2200, order=4)
        lifted = kit.eq_peak(kit.shelf_high(dull, swsr, fc=5000.0, gain_db=9.0),
                             swsr, 3000.0, 4.0, 1.0)
        k1 = set(r["kind"] for r in kit.defects(lifted, swsr))
        landed, lrep = kit.mix_level(lifted, swsr, target=-16.0, ceiling_dbfs=-0.9)
        k2 = set(r["kind"] for r in kit.defects(landed, swsr))
        c_in, c_out = kit.centroid(dull, swsr), kit.centroid(landed, swsr)
        gate("a colour lift is a PEAK law: the shelf needs the level lane, and it cannot "
             "buy a band that is not in the bytes",
             "EQ alone %s dBFS %s | EQ+mix_level %s dBFS %s, centroid %s -> %s Hz, HF 4-10k "
             "%s -> %s dB"
             % (f(kit.peak_dbfs(lifted), 2), sorted(k1), f(kit.peak_dbfs(landed), 2),
                sorted(k2), f(c_in, 1), f(c_out, 1),
                f(kit.measure(dull, swsr)["hf_db_4_10k"], 2),
                f(kit.measure(landed, swsr)["hf_db_4_10k"], 2)),
             "the lift alone lands on the rail (clipping, hard), the same chain with mix_level is "
             "clean, lands the -16 rung under the -0.9 ceiling and lifts the centroid >= 1.4x: "
             "colour repair runs WITH the ladder (the repair-before-gain law, other direction)",
             "clipping" in k1 and "clipping" not in k2 and "true_peak_over" not in k2
             and kit.peak_dbfs(landed) <= -0.9 + 0.1
             and abs(kit.lufs(landed, swsr) + 16.0) <= 1.0 and c_out >= 1.4 * c_in)
        # FINDING 2: `eq_peak` as a hum notch does NOT clear a hum row on a tonal
        # bed, so the door's law is to print the row and account for the cost.
        hb = ve.mains_hum()
        h0 = kit.hum_db(hb, 48000)
        z = hb
        for fh, g in ((50.0, -24.0), (100.0, -20.0), (150.0, -20.0)):
            z = kit.eq_peak(z, 48000, fh, g, 15.0)
        h1 = kit.hum_db(z, 48000)
        k3 = set(r["kind"] for r in kit.defects(z, 48000))
        gate("a tonal-bed hum is NOT an eq_peak job (the door prints it, it never claims it)",
             "excess %s -> %s (the law's floor is 12), gap %s -> %s, hum row after %s, loudness "
             "cost %s dB"
             % (f(h0["hum_excess_db"], 1), f(h1["hum_excess_db"], 1), f(h0["hum_gap_db"], 1),
                f(h1["hum_gap_db"], 1), "hum" in k3,
                f(kit.lufs(hb, 48000) - kit.lufs(z, 48000), 2)),
             "the row REMAINS after the notch chain: measured Q 1.4/2/4/6/10/15 at -20/-24 dB all "
             "leave excess 27-32 (and the wide notches cost 7-17 dB of loudness), because the law "
             "takes the MAX over a +-4 Hz window and a 3 Hz notch leaves the spur's skirts in it",
             "hum" in k3 and h1["hum_excess_db"] > 12.0 and h0["hum_excess_db"] >= 12.0
             and h1["hum_gap_db"] < h0["hum_gap_db"])


# ------------------------------------------------------------------ CLI
def gates_cli(tmp, srcs):
    import subprocess
    py = sys.executable
    kitpy = os.path.join(os.path.dirname(os.path.abspath(__file__)), "kit.py")
    src = os.path.join(tmp, "cli_src.wav")
    dst = os.path.join(tmp, "cli_out.wav")
    kit.save(src, srcs["foley"], SR)
    env = dict(os.environ)
    r = subprocess.run([py, kitpy, "style", "--in", src, "--out", dst, "--style", "dungeon_mid"],
                       capture_output=True, text=True, env=env)
    ok = r.returncode == 0 and os.path.exists(dst)
    info = sf.info(dst) if ok else None
    gate("cli: style chain writes the contract file",
         "rc %d, %s Hz %s ch%d" % (r.returncode, info.samplerate if info else 0,
                                    info.subtype if info else "-", info.channels if info else 0),
         "rc 0, 48000 Hz PCM_16 mono", ok and info.samplerate == 48000 and info.subtype == "PCM_16" and info.channels == 1)
    r2 = subprocess.run([py, kitpy, "gen", "--out", os.path.join(tmp, "cli_gen.wav"),
                         "name=synth_thump", "seconds=0.4", "seed=3"], capture_output=True, text=True, env=env)
    gate("cli: gen (procedural foley, no input file)",
         "rc %d, %d bytes of json" % (r2.returncode, len(r2.stdout)), "rc 0", r2.returncode == 0)
    r3 = subprocess.run([py, kitpy, "report", "--in", src], capture_output=True, text=True, env=env)
    got = "keys %d" % (len(json.loads(r3.stdout)) if r3.returncode == 0 and r3.stdout.strip() else 0)
    gate("cli: report returns the metric suite", got, ">= 14 metrics, rc 0",
         r3.returncode == 0 and len(json.loads(r3.stdout)) >= 14)
    quiet = os.path.join(tmp, "cli_quiet.wav")
    kit.save(quiet, kit.gain(kit.apply_op("loudness_match", noise(3.0, 61, 0.2), SR,
                                          {"target": -16}), -6.0), SR)
    r8 = subprocess.run([py, kitpy, "analyze", "--in", quiet, "target_lufs=-16",
                         "ceiling_dbfs=-0.9", "is_loop=false"], capture_output=True, text=True, env=env)
    j8 = json.loads(r8.stdout) if r8.returncode == 0 and r8.stdout.strip() else {}
    gate("cli: analyze returns the verdict, the rows, and the key=value targets",
         "rc %d, verdict %s, rows %s, v%s, %d bytes" % (
             r8.returncode, j8.get("verdict"),
             ",".join(d["kind"] for d in j8.get("defects", [])) or "-",
             j8.get("report_version"), len(r8.stdout)),
         "rc 0, verdict FAIL with loudness_off (the file sits 6 dB under the target passed as "
         "kv), true_peak_dbfs/hum/step/dc/band/tail_slope_db all keyed, report_version 1",
         r8.returncode == 0 and j8.get("verdict") == "FAIL"
         and "loudness_off" in [d["kind"] for d in j8.get("defects", [])]
         and all(k in j8 for k in ("true_peak_dbfs", "hum", "step", "dc", "band", "tail_slope_db"))
         and j8.get("report_version") == 1)
    hot = os.path.join(tmp, "cli_rail.wav")
    kit.save(hot, rail(noise(1.2, 61, 0.30), 0.3, 4.0), SR)
    r9 = subprocess.run([py, kitpy, "compare", "--in", src, "--in", hot],
                        capture_output=True, text=True, env=env)
    j9 = json.loads(r9.stdout) if r9.returncode == 0 and r9.stdout.strip() else {}
    gate("cli: compare takes two --in files and returns the delta sheet",
         "rc %d, %d deltas, %s -> %s, new %s" % (
             r9.returncode, len(j9.get("metrics", {})), j9.get("verdict_before"),
             j9.get("verdict_after"), [k for k, _s in j9.get("new_defects", [])]),
         "rc 0, CLEAN -> FAIL with clipping in new_defects (the second file has a rail written "
         "at 1.0), 16 metric deltas, band_delta 6 numbers",
         r9.returncode == 0 and j9.get("verdict_before") == "CLEAN"
         and j9.get("verdict_after") == "FAIL"
         and "clipping" in [k for k, _s in j9.get("new_defects", [])]
         and len(j9.get("metrics", {})) >= 16 and len(j9.get("band_delta", [])) == 6)
    r10 = subprocess.run([py, kitpy, "compare", "--in", src], capture_output=True, text=True, env=env)
    gate("cli: compare with one file is refused, in writing",
         "rc %d, %s" % (r10.returncode, (r10.stderr.strip().splitlines() or [""])[-1][:40]),
         "rc != 0 and the message names the need for two files (a door call that cannot be "
         "answered says so, it does not guess)",
         r10.returncode != 0 and "two --in files" in r10.stderr)
    r4 = subprocess.run([py, kitpy, "chain", "--in", src, "--out", os.path.join(tmp, "cli_chain.wav"),
                         "--spec", specfile(tmp), "--channels", "stereo"], capture_output=True, text=True, env=env)
    p = os.path.join(tmp, "cli_chain.wav")
    ok4 = r4.returncode == 0 and os.path.exists(p) and sf.info(p).channels == 2
    gate("cli: chain from a JSON spec file, stereo out",
         "rc %d ch %s" % (r4.returncode, sf.info(p).channels if os.path.exists(p) else 0),
         "rc 0, 2 channels", ok4)
    r5 = subprocess.run([py, kitpy, "ops"], capture_output=True, text=True, env=env)
    gate("cli: ops lists the registry for the door",
         "%d lines" % len(r5.stdout.splitlines()), "rc 0, >= 45 lines",
         r5.returncode == 0 and len(r5.stdout.splitlines()) >= 45)
    r6 = subprocess.run([py, kitpy, "automation_curve", "param=fc", "values=100,0",
                         "seconds=2.0"], capture_output=True, text=True, env=env)
    try:
        lane = json.loads(r6.stdout)
    except ValueError:
        lane = {}
    gate("cli: automation_curve previews a lane as JSON (no audio, no render)",
         "rc %d, keys %d, map %s..%s log %s" % (r6.returncode, len(lane),
                                                lane.get("map", {}).get("lo"),
                                                lane.get("map", {}).get("hi"),
                                                lane.get("map", {}).get("log")),
         "rc 0, fc map 60..16000 log, 2 s of samples",
         r6.returncode == 0 and lane.get("map", {}).get("lo") == 60.0
         and lane.get("map", {}).get("hi") == 16000.0 and lane.get("map", {}).get("log")
         and lane.get("n") == 96000)
    r7 = subprocess.run([py, kitpy, "automation", "--in", src,
                         "--out", os.path.join(tmp, "cli_auto.wav"),
                         "values=0,100,100,0", "curve=equal_power"],
                        capture_output=True, text=True, env=env)
    pa = os.path.join(tmp, "cli_auto.wav")
    ok7 = r7.returncode == 0 and os.path.exists(pa)
    ia = sf.info(pa) if ok7 else None
    first = last = 0.0
    if ok7:
        y = sf.read(pa)[0]
        first, last = float(abs(np.asarray(y).ravel()[0])), float(abs(np.asarray(y).ravel()[-1]))
    gate("cli: the lane runs as an op on a real file, and the contract file fades to silence",
         "rc %d, %s Hz %s ch%d, first %s last %s" % (r7.returncode, ia.samplerate if ia else 0,
                                                     ia.subtype if ia else "-",
                                                     ia.channels if ia else 0, f(first, 6),
                                                     f(last, 6)),
         "rc 0, 48000 Hz PCM_16 mono, silent at both ends",
         ok7 and ia.samplerate == 48000 and ia.subtype == "PCM_16" and ia.channels == 1
         and first == 0.0 and last == 0.0)


def specfile(tmp):
    p = os.path.join(tmp, "chain_spec.json")
    with open(p, "w") as fh:
        json.dump([{"op": "highpass", "params": {"fc": 60}},
                   {"op": "style", "params": {"name": "dungeon_far"}},
                   {"op": "to_stereo", "params": {"mode": "dual"}}], fh)
    return p


# ---------------------------------------------------------------------- runner
def main():
    tmp = workdir()
    gates_probes()
    gates_contract(tmp)
    gates_level()
    gates_true_peak()
    gates_time_pitch()
    gates_spectrum()
    gates_space()
    gates_rooms()
    gates_automation()
    gates_dynamics()
    gates_loudness()
    gates_repair()
    gates_layers()
    gates_colour()
    gates_looping()
    gates_analysis()
    srcs = gates_styles()
    gates_streaming()
    gates_length_edit()
    gates_characterization()
    gates_cli(tmp, srcs)
    width = max(len(r[0]) for r in ROWS)
    print("%-*s  %-26s  %-34s  %s" % (width, "gate", "measured", "requirement", ""))
    print("-" * (width + 76))
    for name, got, want, ok in ROWS:
        print("%-*s  %-26s  %-34s  %s" % (width, name, got, want, "PASS" if ok else "FAIL"))
    print("-" * (width + 76))
    print("%d gates, %d failed, %s s, sr %d, soxr=%s" % (
        len(ROWS), len(FAILS), f(time.time() - T0, 1), SR, kit.HAVE_SOXR))
    for n in NOTES:
        print("note: %s" % n)
    if FAILS:
        print("FAILED: %s" % ", ".join(FAILS))
        return 1
    print("ALL PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
