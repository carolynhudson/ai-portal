"""P0.3b: the Guild Master SFX test set - render, style, gate (audio/gm_set.py).

The owner's test asks, as rows in `audio/gm_sfx.json`: footsteps in a dungeon,
sword hit and miss, magic missile cast and impact, heal, fireball cast and
impact, adventurers hurt, small/large monsters hit by weapon and spell, goblin
and troll idle/attack/hurt/die, and seamless ambience loops. Each row also
carries the game's kind (guild-master/docs/SFX_FORGE.md: step rustle combat
spell loot die shout stairs ambient) so the portal's mint_sfx.py can pick a
winner per kind.

Per row: render through the Stable Audio 3 small-sfx graph (the P0.2 measured
lane: 4692 MiB peak for 30 s, ~2 s wall), then style it door-side -
onset trim, the ROOMS convolution (physics rows, not plug-in numbers), loop
closure for the ambience rows (crop to the PERIOD loop_points found, then the
crossfade off the ladder chosen by measurement), loudness to the game's MIX
LADDER by kind with kit.mix_level (repair FIRST, then gain in capped steps, and
the squeeze only when the peak ceiling refuses the target - the crest law says a
-1 dBFS peak cannot reach its LUFS alone, and the ears said the old
uncapped-amplification lane shipped crackles), end fade - write the contract
file (48 kHz PCM_16, mono for positional, stereo for loops), and gate the row's
targets ON THE CONTRACT FILE, not on the raw render.

Engine protocol facts this file obeys (all measured, not assumed):
  * the harvest key is outputs[node]["audio"] = [{filename, subfolder, type}];
  * /queue entries are LISTS [number, prompt_id, prompt, extra, last_node_id];
  * /free returns an EMPTY body, so its response is never json.load'ed;
  * the engine writes FLAC 44100 stereo, which is NOT the contract, so every
    file goes through kit.save to 48 kHz PCM_16;
  * **EmptyLatentAudio.seconds has min 1.0, max 1000.0, step 0.1** (measured
    from the node's own 400 validation body). A 0.5 s footstep is therefore
    UNRENDERABLE as a 0.5 s graph: the lane law is render LONG (2x the ask,
    floor 1.2 s) and crop to the ask after aligning on the onset. The crop is
    exact, so the length gate on a cropped one-shot is +/- 20 ms, not a 12 %
    band;
  * the VRAM peak of the loop lane is ~10778 MiB of 11264 at 14 s (nvidia-smi
    at 4 Hz) - the P0.2 1 Hz number (4692 MiB at 30 s) was a floor and this
    lane runs close to the card, so ambience renders go alone.
VRAM law: one GPU engine at a time. The batch holds the engine warm for one
session and POSTs /free at the end (the door's per-job /free is the door's law;
reloading 3.3 GB per row would be pure waste inside one batch). --free-each
restores the per-job law when asked.

A long run writes its JSON evidence BEFORE printing, and flushes: a PowerShell
pipe (Select-Object) buffers everything to the end, which looks like a hang.

Usage (run with the forge venv):
  C:\\forge\\venv\\Scripts\\python.exe C:\\forge\\kit\\audio\\gm_set.py --dry-run
  C:\\forge\\venv\\Scripts\\python.exe C:\\forge\\kit\\audio\\gm_set.py --only step_walk sword_hit_monster
  C:\\forge\\venv\\Scripts\\python.exe C:\\forge\\kit\\audio\\gm_set.py --kinds step combat spell
  C:\\forge\\venv\\Scripts\\python.exe C:\\forge\\kit\\audio\\gm_set.py
"""
import argparse
import json
import os
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import kit                                              # noqa: E402  (the DSP kit)

KIT_DIR = os.path.dirname(os.path.abspath(__file__))
SPEC_PATH = os.path.join(KIT_DIR, "gm_sfx.json")
# the accepted material, measured (audio\characterize.py corpus): the reference the
# colour laws are cut on, and the thing `validate` checks them against
CORPUS_PATH = os.path.join(KIT_DIR, "accepted_corpus.json")
OPS_CHAR_PATH = os.path.join(KIT_DIR, "ops_character.json")
BASE = "http://127.0.0.1:8188"
OUT_DIR = r"C:\forge\ComfyUI\output\gm_sfx"
LOG_DIR = r"C:\forge\logs"
GAME_KINDS = ("step", "rustle", "combat", "spell", "loot", "die", "shout",
              "stairs", "ambient")


# ---------------------------------------------------------------- free-form law
def freeform_laws(spec, kind):
    """The colour laws a FREE-FORM ask inherits, by kind.

    Every colour law in this set lives on a ROW (band_frac_max, flatness_min, the
    centroid window), and the door's `audio_generate` synthesizes a row from the ask,
    so a free-form ask had NO colour law at all: measured 2026-12-12, a 12 s ambient
    ask rendered centroid 65.5 Hz with mid+upper+high = 0.0000 - a sub-bass drone, no
    air, no drips - and the only floor in reach was the global 60.0 Hz, a not-silence
    guard. It passed.

    The floors are read from the spec (`freeform_laws_by_kind`): a centroid floor and
    optional `band_frac_min` band floors, each from the ACCEPTED corpus - per kind,
    the minimum of the accepted rows times 0.6 (centroid) / 0.5 (band). A kind with
    fewer than 2 accepted rows gets NO law; a law derived from one row is the run-#1
    mistake (23 band floors plus 42 centroid windows that the owner's own accepted
    files did not meet). Returns {} for an uncovered kind, so the caller can say WHY
    the render has no colour law.

    `negative_extra` is the prompt law: the engine answers a low room-tone ask with a
    drone, and the prompt owns the SOURCE, so the drone is refused in the negative
    list, not with a lowpass.
    """
    d = spec.get("defaults") or {}
    law = (d.get("freeform_laws_by_kind") or {}).get(kind) or {}
    laws = {}
    if isinstance(law.get("centroid_min_hz"), (int, float)):
        laws["centroid_min_hz"] = float(law["centroid_min_hz"])
    if isinstance(law.get("band_frac_min"), dict) and law["band_frac_min"]:
        laws["band_frac_min"] = dict((str(b), float(v))
                                     for b, v in law["band_frac_min"].items())
    tail = (d.get("freeform_negative_by_kind") or {}).get(kind)
    if tail:
        laws["negative_extra"] = str(tail)
    return laws


def merge_negative(base, extra):
    """Append the kind's negative tail to the ask's, deduped, order kept."""
    seen, out = set(), []
    for piece in [p.strip() for p in str(base or "").split(",") if p.strip()] + \
                 [p.strip() for p in str(extra or "").split(",") if p.strip()]:
        key = piece.lower()
        if key not in seen:
            seen.add(key)
            out.append(piece)
    return ", ".join(out)


# --------------------------------------------------------------- engine client
def api(path, data=None, timeout=60):
    req = urllib.request.Request(
        BASE + path,
        data=json.dumps(data).encode() if data is not None else None,
        headers={"Content-Type": "application/json"})
    return json.load(urllib.request.urlopen(req, timeout=timeout))


def free_engine():
    """POST /free. The body is empty by design: never json.load the response."""
    try:
        req = urllib.request.Request(
            BASE + "/free",
            data=json.dumps({"unload_models": True, "free_memory": True}).encode(),
            headers={"Content-Type": "application/json"})
        urllib.request.urlopen(req, timeout=180).read()
        return "ok"
    except Exception as exc:                                     # noqa: BLE001
        return "err %s" % type(exc).__name__


def vram_free_mib():
    try:
        d = api("/system_stats", timeout=30)["devices"][0]
        return round(int(d["vram_free"]) / 1048576.0, 1)
    except Exception:                                            # noqa: BLE001
        return None


class PeakSampler(threading.Thread):
    """nvidia-smi polling for the batch's peak VRAM. The P0.2 lesson: at 1 Hz a
    2 s render yields ~2 samples and MISSES the peak (4692 MiB read there,
    10778 MiB measured at 4 Hz on the same lane), so the default is 4 Hz."""

    def __init__(self, hz=0.25):
        threading.Thread.__init__(self, daemon=True)
        self.samples = []
        self.stop = threading.Event()
        self.hz = hz

    def run(self):
        while not self.stop.is_set():
            try:
                out = subprocess.run(
                    ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=10).stdout.strip()
                self.samples.append(out.split(",")[0].strip())
            except Exception:                                    # noqa: BLE001
                self.samples.append("err")
            self.stop.wait(self.hz)

    def peak_mib(self):
        vals = [int(v) for v in self.samples if v.isdigit()]
        return max(vals) if vals else 0


def graph(engine, seconds, prompt, negative, seed, prefix):
    """The canonical SA3 graph (the shipped blueprint's node set, minus the
    reprompt lane, which is not installed by decision)."""
    return {
        "25": {"class_type": "CheckpointLoaderSimple",
               "inputs": {"ckpt_name": engine["ckpt"]}},
        "26": {"class_type": "CLIPLoader",
               "inputs": {"clip_name": "t5gemma_b_b_ul2.safetensors",
                           "type": "stable_audio", "device": "default"}},
        "6": {"class_type": "CLIPTextEncode",
              "inputs": {"text": prompt, "clip": ["26", 0]}},
        "7": {"class_type": "CLIPTextEncode",
              "inputs": {"text": negative, "clip": ["26", 0]}},
        "11": {"class_type": "EmptyLatentAudio",
               "inputs": {"seconds": float(seconds), "batch_size": 1}},
        "3": {"class_type": "KSampler",
              "inputs": {"seed": int(seed), "steps": int(engine["steps"]),
                         "cfg": float(engine["cfg"]), "sampler_name": engine["sampler"],
                         "scheduler": engine["scheduler"], "denoise": 1.0,
                         "model": ["25", 0], "positive": ["6", 0],
                         "negative": ["7", 0], "latent_image": ["11", 0]}},
        "12": {"class_type": "VAEDecodeAudio",
               "inputs": {"samples": ["3", 0], "vae": ["25", 2]}},
        "9": {"class_type": "SaveAudio",
              "inputs": {"audio": ["12", 0], "filename_prefix": prefix}},
    }


def harvest(outs):
    """The audio harvest: outputs[node]["audio"] = [{filename, subfolder, type}]."""
    files, keys = [], set()
    for nid, blob in (outs or {}).items():
        for key, items in (blob or {}).items():
            keys.add("%s:%s" % (nid, key))
            if key != "audio" or not isinstance(items, list):
                continue
            for it in items:
                if isinstance(it, dict) and it.get("filename"):
                    files.append("%s/%s" % (it.get("subfolder", ""), it["filename"]))
    return files, sorted(keys)


def render(engine, row, seconds, seed, timeout, prefix=None):
    """One render: post /prompt, poll /history, return (local path, meta).

    `prefix` is the SaveAudio prefix. The A/B harness (audio/gm_ab.py) passes its
    own so its raw renders land under gm_ab/ and never overwrite the shipped
    set's raws (the chain replay reads those by path)."""
    if prefix is None:
        prefix = "gm_sfx/%s_%d" % (row["id"], seed)
    prompt = "%s, %s" % (row["prompt"], engine["spine"])
    negative = row.get("negative") or engine["negative"]
    t0 = time.time()
    try:
        pid = api("/prompt", {"prompt": graph(engine, seconds, prompt,
                                              negative, seed, prefix),
                              "client_id": "gm-set"}, timeout=120)["prompt_id"]
    except urllib.error.HTTPError as exc:                        # noqa: PERF203
        body = exc.read().decode("utf-8", "replace")[:1200]
        return None, {"status": "submit error %s" % exc.code, "body": body}

    deadline, hist, q_state = t0 + timeout, None, ""
    while time.time() < deadline:
        try:
            q = api("/queue", timeout=30)
            q_state = "running=%d pending=%d" % (len(q.get("queue_running", [])),
                                                 len(q.get("queue_pending", [])))
        except Exception:                                        # noqa: BLE001
            q_state = "queue err"
        try:
            h = api("/history/%s" % pid, timeout=30)
            if h:
                hist = h.get(pid)
                break
        except Exception:                                        # noqa: BLE001
            pass
        time.sleep(1.0)
    wall = round(time.time() - t0, 2)
    if hist is None:
        return None, {"status": "TIMEOUT after %s s" % wall, "prompt_id": pid,
                      "wall_s": wall, "queue": q_state}
    files, keys = harvest(hist.get("outputs", {}))
    meta = {"status": (hist.get("status") or {}).get("status_str", "unknown"),
            "prompt_id": pid, "wall_s": wall, "queue": q_state,
            "output_keys": keys, "saved": files, "seed": seed}
    if not files:
        meta["status"] = "no audio output (keys: %s)" % ", ".join(keys)
        return None, meta
    path = os.path.join(r"C:\forge\ComfyUI\output", files[0].replace("/", os.sep))
    if not os.path.exists(path):
        meta["status"] = "harvested file missing: %s" % path
        return None, meta
    return path, meta


# ------------------------------------------------------------------ layer lane
# The owner's asks of 2026-12-09 are SEQUENCES, not single renders: "a starting
# sickening crunch sound mixed with a *errghh* with maybe a 0.5 sec or so delay",
# "a softened thwack mixed with a similarly delayed *mmpth*", "a dampened clang
# mixed with a thwack sound and have the game mix in a specific monster hit",
# a tavern of "layered vocalizations" with the source "far away" and "a little
# chorus" (and "the indiscernible part is important"), a forest of wind with "an
# occasional bird or other animal noise played at random intervals". A single
# 8-step render cannot answer any of those, so a row may declare:
#
#   "layers":  takes mixed on ONE timeline (offset_s, gain_db, pan, per-take ops)
#   "events":  takes placed on the CLOSED loop, wrapping across the seam
#
# Every layer's DSP is door-side (kit.chain, the door's own op shape): a
# deterministic filter inside a ComfyUI graph is a graph that cannot be measured,
# replayed, or gated. Each take keeps its own raw render in the evidence, so a
# chain replay can rebuild the row from the raws without the GPU.
LAYER_KEYS = ("name", "prompt", "negative", "spine", "seconds", "render_s", "trim_s",
              "seed_off", "offset_s", "gain_db", "pan", "onset", "pre_ms", "onset_rel",
              "ops", "room", "distance_m", "times", "random", "var_pct", "min_gap_s",
              "steps", "cfg", "sampler", "scheduler", "ckpt", "note",
              "take_ref_lufs", "edge_ms", "take_compress", "min_rise_db")
BAND_NAMES = ("sub", "low", "lowmid", "mid", "upper", "high")


def layer_engine(engine, layer):
    """A take samples on the row's engine, with per-take overrides (the A/B's
    axis: model, steps, cfg, sampler, scheduler, spine)."""
    eng = dict(engine)
    for k in ("steps", "cfg", "sampler", "scheduler", "ckpt", "spine", "negative"):
        if k in layer:
            eng[k] = layer[k]
    return eng


def prep_layer(layer, x, sr, spec, sr_out, place=True):
    """One rendered take -> the shape the mix wants. Door-side, no VRAM: resample
    to the contract rate, align on the take's own onset (a take that starts with
    silence puts its event at the wrong time on the timeline), ride the op chain,
    then place it in space (its own room, or pure air absorption for a source
    that is simply FAR - the tavern's "setting the source far away").
    `place=False` stops before the placement, which is the order `render_layers`
    uses: the take is REFERENCED at the level its source arrives at, and only then
    placed (see `place_layer` for the measurement that fixed the order).

    Two laws the first layer run (2026-12-09, arm A) paid for:

    * `pan` is a MONO-to-stereo placement, so a take that asks for a position is
      folded first. The engine renders stereo; `kit.mix_layers_at` refuses to
      pan a stereo take (rightly: panning a stereo pair throws half of a source
      with a width away), and the crash named the forest wind bed. A panned take
      is a POINT in the field - the row's room, applied to the whole mix, is
      what gives it width.
    * a `trim_s` crop is a sample-accurate cut, and the cut lands mid-waveform:
      measured, a 0.113 s crop of a 440 Hz tone placed over a quiet bed leaves a
      0.46 step at the take's edge - five times the bed's 99th-percentile step -
      and that edge IS the file's worst_step row. A step in the middle of a
      cropped hit is the shape of a click, so the crop is faded at its edges:
      `edge_ms` (default 6.0) of equal-power ramp, inaudible on a 0.2 s hit, and
      only the tail is faded when the take is onset-aligned (the onset trim
      already leaves `pre_ms` of silence at the head). Measured: with the fade the
      mixed file reports NO defect rows; without it, the edge is the worst step.
    """
    if sr != sr_out:
        x = kit.resample(x, sr, sr_out)
        sr = sr_out
    onset = bool(layer.get("onset", True))
    if onset:
        x = kit.trim_to_onset(x, sr, pre_ms=float(layer.get("pre_ms", 5.0)),
                              rel=float(layer.get("onset_rel", 0.35)))
    if layer.get("trim_s"):
        edge = float(layer.get("edge_ms", 6.0)) / 1000.0
        x = kit.trim(x, sr, 0.0, float(layer["trim_s"]))
        x = kit.fade(x, sr, in_s=(0.0 if onset else edge), out_s=edge)
    if layer.get("pan") is not None and np2d(x) > 1:
        x = kit.to_mono(x)
    if layer.get("ops"):
        x = kit.chain(layer["ops"], x, sr)
    if place:
        x = place_layer(layer, x, sr)
    return x, sr


def place_layer(layer, x, sr):
    """PLACE a shaped take in space: its own room, or pure ISO 9613-1 air
    absorption for a source that is simply FAR.

    THE REFERENCE COMES FIRST, THE PLACEMENT SECOND (render_layers), and that
    order is a measurement, not taste. On the 2026-12-09 tavern smoke the shipped
    order - place, then reference - took murmur_a in at -31.83 LUFS (its raw
    render), spent ~28 dB of it on a 5.2 kHz lowpass and 8 m of air, and asked
    `kit.match_takes` to put the source back: +30.28 dB, over the 24 dB cap, and
    the row died on 'a take this quiet is a failed render'. A take-reference cap
    is a law about GENERATION, and the row's own `distance_m` is not a failed
    render - it is the recipe placing the source ('setting the source far away',
    the owner's words). Referencing a placed take makes the cap refuse the row's
    own design, and the gain would undo the placement the row paid for."""
    if layer.get("room"):
        return kit.apply_room(x, sr, name=layer["room"],
                              distance_m=float(layer.get("distance_m", 0.0)))
    if layer.get("distance_m"):
        return kit.air_absorb(x, sr, distance_m=float(layer["distance_m"]))
    return x


def take_reference(row, spec):
    """The row's TAKE-REFERENCE knobs (kit.match_takes): row wins, defaults back them.

    Measured on the P0.3e tavern smoke (2026-12-09, arm A): the row's reference
    ceiling was a DEFAULTS-ONLY number, and the hearth take (-43.93 LUFS in, peak
    -21.09 dBFS) needed +19.97 dB to reach -30 LUFS, which at a -3 dBFS ceiling
    lands its peak at -1.12 - so the take came back `limited` at -27.98, the four
    takes spread 2.02 dB over the 1.0 dB gate, and the row failed on a KNOB it had
    no way to turn. The ceiling is a per-ASSET choice (a 14 s bed with a crackle
    in it needs the full 21 dB of peak headroom a -0.9 ceiling allows; a 0.4 s
    sword hit does not need it), so the row owns it. Same for the gain cap: a take
    over the cap is a failed render, and the row is the only place that knows what
    a loud take of THIS asset looks like.
    """
    d = spec["defaults"]
    return {"ref_lufs": float(row.get("layer_ref_lufs", d.get("layer_ref_lufs", -30.0))),
            "ceiling_dbfs": float(row.get("layer_ref_ceiling_dbfs",
                                          d.get("layer_ref_ceiling_dbfs", -3.0))),
            "max_gain_db": float(row.get("layer_ref_max_gain_db",
                                         d.get("layer_ref_max_gain_db", 24.0))),
            "compress": bool(row.get("layer_ref_compress", d.get("layer_ref_compress", False)))}


def render_layers(engine, row, spec, seed, timeout, key="layers", prefix=None,
                  max_render_s=None):
    """Render and prep every take of a row. Returns (parts, metas).

    `prefix` is the SaveAudio prefix's folder (see render), and `max_render_s`
    caps every take's render length: the 8795 MiB model needs a shorter bed on
    this 11 GiB card than the 2165 MiB one, and the A/B records the effective
    length in the take's meta so the arm difference is evidence, not a hidden
    variable."""
    sr_out = int(spec["contract"]["samplerate"])
    knobs = take_reference(row, spec)
    parts, metas = [], []
    for i, layer in enumerate(row.get(key) or []):
        name = layer.get("name") or ("l%d" % i if key == "layers" else "e%d" % i)
        ask = float(layer.get("seconds", 1.5))
        render_s = float(layer.get("render_s") or max(1.0, min(ask * 2.0, 120.0)))
        if max_render_s:
            render_s = min(render_s, float(max_render_s))
        lrow = {"id": "%s.%s" % (row["id"], name), "kind": row["kind"],
                "title": "%s/%s" % (row["title"], name), "room": layer.get("room") or row["room"],
                "prompt": layer["prompt"], "negative": layer.get("negative") or row.get("negative")}
        lseed = int(seed) + int(layer.get("seed_off", 0))
        path, meta = render(layer_engine(engine, layer), lrow, render_s, lseed, timeout,
                            prefix=(None if prefix is None
                                    else "%s/%s" % (prefix, lrow["id"])))
        metas.append(dict(meta, name=name, render_s=render_s, seed=lseed,
                          prompt=layer["prompt"]))
        if path is None:
            raise RuntimeError("layer %s: %s" % (name, meta.get("status")))
        x, sr = kit.load(path)
        x, sr = prep_layer(layer, x, sr, spec, sr_out, place=False)
        parts.append({"name": name, "x": x, "sr": sr, "layer": layer,
                      "gain_db": float(layer.get("gain_db", 0.0)),
                      "pan": layer.get("pan"), "offset_s": float(layer.get("offset_s", 0.0)),
                      "raw": path})
    reference_parts(row, spec, parts, metas, key=key, knobs=knobs)
    return parts, metas


def reference_parts(row, spec, parts, metas, key="layers", knobs=None):
    """Put every take of a row on ONE loudness reference, THEN place it. Split out
    of `render_layers` so a chain replay (`audio\\gm_replay.py`) can rebuild a row
    from raw FLACs that are already on disk: the laws get re-measured on material
    that exists, which is how a law gets fixed without spending another render.

    ONE LOUDNESS REFERENCE for the takes (kit.match_takes). Measured on the first
    layer run: the takes of one recipe arrived at a 25 dB spread of loudness, so
    the recipe's gain_db numbers sat on top of an uncontrolled level - the mix
    showed up with samples over full scale on the sword rows, and a two-take hit
    reported a rise of 38.74 dB, which is not audibility, it is two takes with
    nothing in common. A take sets take_ref_lufs to keep its own level (JSON
    false), which is a recipe's way of saying "this one is meant to be quiet".
    A take SHORTER than one loudness window (0.06 s at 48 kHz, kit.match_takes)
    cannot be measured at all, and the row says so: `take_ref_lufs: false` on that
    take, which is the recipe keeping its own level (the step rows' heel click is a
    60 ms transient - measured, its take needs +0 dB, and the row's rise law is
    what makes it audible, not its LUFS).
    The take's peak ceiling is -3 dBFS (layer_ref_ceiling_dbfs): measured, a
    14 s tavern murmur arrived at -52.54 LUFS with its peak at -27.44 (a 25 dB
    crest), and a -6 ceiling stopped it 1.11 dB short of the reference, which
    fired the spread gate. The bed's headroom is the MIX's problem, and the rail
    gate (the mix's peak <= 0 dBFS) is where the summed peaks are collected.
    """
    knobs = knobs or take_reference(row, spec)
    ref = float(knobs["ref_lufs"])
    if parts:
        sr_out = int(parts[0]["sr"])
        refs = [(ref if ly.get("take_ref_lufs") is None
                 else (None if ly["take_ref_lufs"] is False
                       else float(ly["take_ref_lufs"])))
                for ly in (row.get(key) or [])]
        out, rrep = kit.match_takes([p["x"] for p in parts], sr_out, ref_lufs=ref,
                                    ceiling_dbfs=float(knobs["ceiling_dbfs"]),
                                    max_gain_db=float(knobs["max_gain_db"]),
                                    names=[p["name"] for p in parts], refs=refs,
                                    compress=bool(knobs["compress"]))
        for i, (p, r, m) in enumerate(zip(parts, rrep["takes"], metas)):
            p["x"] = out[i]
            p["ref"] = r
            m["ref"] = r
            # REFERENCE, THEN PLACE (gm_set.place_layer, and the measurement that
            # fixed the order is in that docstring): the take is referenced at the
            # level its SOURCE arrives at, so the row's `distance_m` is free to
            # attenuate and the reference cap stays a law about generation.
            p["x"] = place_layer(p["layer"], p["x"], p["sr"])
            m["place"] = {"distance_m": float(p["layer"].get("distance_m", 0.0)),
                          "room": p["layer"].get("room") or row["room"],
                          "lufs_after": round(kit.lufs(p["x"], p["sr"]), 2)}
    return parts, metas


def load_parts(row, spec, paths, key="layers"):
    """Rebuild a row's PARTS from raw takes that are already on disk (no engine, no
    VRAM): the pair (parts, metas) `render_layers` returns, from files.

    This is the chain replay the layer lane was built for (see the note above
    `LAYER_KEYS`): every take keeps its raw render in the evidence, so a law
    change - a band floor, a shelf on one take, a reference knob - is TESTED in
    milliseconds on the material the last run made, and gated by the same `gate()`.
    `audio\\gm_replay.py` is the caller; run #1 of 2026-12-10 (62 of 96 candidates
    failed) is the proof of the need: 65 of those failures were laws that refused
    the owner's own accepted files, and every one of them was settled by replaying
    raws, not by rendering more."""
    sr_out = int(spec["contract"]["samplerate"])
    layers = row.get(key) or []
    parts, metas = [], []
    for i, layer in enumerate(layers):
        name = layer.get("name") or ("l%d" % i if key == "layers" else "e%d" % i)
        path = paths[i] if i < len(paths) else None
        if not path or not os.path.exists(path):
            raise RuntimeError("layer %s: no raw take to replay (%s)" % (name, path))
        x, sr = kit.load(path)
        x, sr = prep_layer(layer, x, sr, spec, sr_out, place=False)
        parts.append({"name": name, "x": x, "sr": sr, "layer": layer,
                      "gain_db": float(layer.get("gain_db", 0.0)),
                      "pan": layer.get("pan"), "offset_s": float(layer.get("offset_s", 0.0)),
                      "raw": path})
        metas.append({"name": name, "path": path, "status": "replay",
                      "prompt": layer.get("prompt")})
    reference_parts(row, spec, parts, metas, key=key)
    return parts, metas


def ref_summary(rows):
    """Aggregate the per-take reference rows into the numbers the gate reads: the
    spread BEFORE the reference (the justification), the spread AFTER it (the law),
    the biggest gain paid, and which takes are limited or skipped."""
    ins = [r["lufs_in"] for r in rows if not r["skipped"]]
    outs = [r["lufs_out"] for r in rows if not r["skipped"]]
    return {"n": len(rows), "n_referenced": len(outs),
            "n_skipped": int(sum(1 for r in rows if r["skipped"])),
            "n_limited": int(sum(1 for r in rows if r["limited"])),
            "ref_lufs": (rows[0]["ref_lufs"] if rows else None),
            "spread_in_db": (round(max(ins) - min(ins), 2) if len(ins) > 1 else 0.0),
            "spread_out_db": (round(max(outs) - min(outs), 2) if len(outs) > 1 else 0.0),
            "gain_max_db": (round(max(r["gain_db"] for r in rows), 2) if rows else 0.0),
            "takes": [{"name": r["name"], "lufs_in": r["lufs_in"], "lufs_out": r["lufs_out"],
                       "gain_db": r["gain_db"], "peak_out_dbfs": r["peak_out_dbfs"],
                       "limited": r["limited"], "skipped": r["skipped"]} for r in rows]}


def reference_bed(row, spec, x, sr):
    """Put the bed of a layered asset on the takes' reference, so a take's gain_db
    is a level RELATIVE TO THE BED - which is what the rise arithmetic
    (10*log10(1+10^(g/10))) is a table of. The gain is plain (kit.match_takes'
    default), and a plain gain is ratio-preserving, so the loop lane's seam laws
    (join slope, level step, wrap band step) cannot be moved by it.

    The bed rides the ROW's reference knobs (`take_reference`), not the defaults:
    with the reference before the placement (see `place_layer`), a bed built from
    sources placed at 5-9 m arrives ~20 dB under the reference, and the row is the
    only place that knows how far its sources stand - its `layer_ref_max_gain_db`
    and `layer_ref_ceiling_dbfs` are the numbers that let the bed up."""
    kn = take_reference(row, spec)
    if x is None:
        return x, None
    out, rrep = kit.match_takes([x], sr, ref_lufs=float(kn["ref_lufs"]),
                                ceiling_dbfs=float(kn["ceiling_dbfs"]),
                                max_gain_db=float(kn["max_gain_db"]),
                                names=["bed"],
                                compress=bool(kn["compress"]))
    return out[0], rrep["takes"][0]


def place_events(parts, loop_s, seed, edge_s=0.15):
    """Place the loop's events on the closed loop.

    `random: true` draws the offsets from a generator seeded by the row's seed, so
    "an occasional bird at random intervals" is random to the ear and reproducible
    in the evidence; `times` repeats ONE take (a 0.25 s call placed three times in
    a 14 s bed, each detuned by up to `var_pct` percent so the repetition is not
    the same sample twice - the ear hears a chorus of insects, not a scratched
    record). Offsets keep `min_gap_s` apart and sit `edge_s` inside the loop, and
    the mix wraps, so a call that runs off the end re-enters at the head."""
    import random

    out = []
    taken = []
    for j, part in enumerate(parts):
        layer = part["layer"]
        n = int(layer.get("times", 1))
        dur = kit.dur(part["x"], part["sr"])
        gap = float(layer.get("min_gap_s", 0.7))
        rng = random.Random(int(seed) * 7919 + j * 131)
        for k in range(n):
            x = part["x"]
            if layer.get("var_pct"):
                rate = 1.0 + (rng.random() * 2.0 - 1.0) * float(layer["var_pct"]) / 100.0
                x = kit.rate_change(x, part["sr"], rate)
            if layer.get("random"):
                hi = max(edge_s, loop_s - dur - edge_s)
                for _try in range(64):
                    off = edge_s + rng.random() * max(0.0, hi - edge_s)
                    if all(abs(off - t) >= gap for t in taken):
                        break
                taken.append(off)
            else:
                off = float(layer.get("offset_s", 0.0)) + k * gap
            out.append(dict(part, x=x, offset_s=round(off, 4),
                            name="%s%s" % (part["name"], "" if n == 1 else str(k + 1))))
    return out


# ------------------------------------------------------------------ processing
def target_for(row, spec):
    """The row's loudness target: the row's own number, else the game's MIX
    LADDER by kind (defaults.lufs_by_kind), else the room's. A sword hit owns
    the mix and an ambience bed sits under it; the per-kind spread gate is what
    makes the ladder a law instead of a wish."""
    d = spec["defaults"]
    if "lufs" in row:
        return float(row["lufs"])
    by = d.get("lufs_by_kind") or {}
    if row["kind"] in by:
        return float(by[row["kind"]])
    return float(kit.ROOMS[row["room"]]["lufs"])


def keep_flatten(lv):
    """KEEP-IF-BETTER: the flatten op is a tool, the bed's STEADINESS is the law.

    `lv` is kit.level_flatten's report. Keep the flattened bed only when it moved
    the sag TOWARD zero. Measured on the P0.3e tavern smoke (2026-12-09, arm A): a
    bed at sag -2.58 dB came out at -2.64 (gains -1.97..+0.81 dB, edge -1.21) -
    the curve saw the events' dips and the loudness peaks, clamped at one end, and
    moved the bed 0.06 dB the wrong way, and the gate fired on it. Reverting costs
    nothing: the loop's own sag gate judges the file the game plays either way.
    """
    if not lv.get("changed"):
        return True
    if lv.get("sag_db_in") is None or lv.get("sag_db_out") is None:
        return True
    return abs(float(lv["sag_db_out"])) < abs(float(lv["sag_db_in"]))


def loop_crop_ceiling(row, spec):
    """THE LOOP'S CROP IS BOUNDED BY THE ASSET'S LENGTH LAW.

    kit.loop_close_best's `max_s` is the ceiling on the lag it may answer, and the
    row's ask IS the ceiling: `seconds` plus the row's crop tolerance (the same
    tolerance the length gate uses for a cropped asset, line 771). Measured on the
    P0.3e tavern smoke (2026-12-09, arm A): the recipe detuned a bed take with
    rate_change (a SPEED lever), which stretched 14.118 s to 14.706 s, and the
    "long" search - no ceiling - answered the WHOLE clip, so the loop landed 0.41 s
    over the length gate's 14.3 s ceiling. The row's knob `loop_max_s` overrides.
    """
    d = spec["defaults"]
    if "loop_max_s" in row:
        return float(row["loop_max_s"])
    return float(row.get("seconds", 4.0)) + float(
        row.get("crop_tol_s", d.get("crop_tol_s", 0.02)))


def style(row, spec, x, sr, target_s=None, sr_out=48000, layers=None, events=None, seed=0):
    """Raw render -> the styled signal, on the door side (no VRAM). Returns
    (x, target_lufs, sr, report) - the report is the loop/loudness MEASUREMENTS,
    so the evidence file carries the laws, not just the verdicts.

    The chain starts by resampling to the CONTRACT rate: the kit's BS.1770
    K-weighting is defined at 48 kHz, and a peak ceiling asserted at 44.1 kHz
    is not the peak of the 48 kHz file the game loads (measured: a footstep
    normalized to -1.00 dBFS at 44.1 k read -0.99 at 48 k). Style at the
    contract rate, then save without a second resample.

    The crop to the game's length happens AFTER the onset alignment and BEFORE
    the room, so the room's tail lives inside the window (apply_room keeps the
    length).

    A row with `layers` has no single render: the asset is BUILT from takes on
    one timeline (kit.mix_layers_at), each take aligned on its own onset,
    filtered by its own op chain, then given gain, pan and distance BEFORE the
    room, so the room is the room the whole asset stands in. A loop with `events`
    gets them placed on the CLOSED loop with `wrap_s`, so a call that runs off
    the end re-enters at the head - and the loop's own seam gates are what judge
    the join, not a new law.

    The loop lane closes on the PERIOD law: kit.loop_close_best crops to a real
    period (corr_min is a floor, prefer="long" takes the longest lag reaching it)
    and scores every (crop, fade) pair on the boundary LEVEL step and the join's
    SAMPLE step, because closing the whole clip left a measured 16.4 dB level step
    on amb_dungeon and scoring the fade at a fixed crop left amb_cave with no rung
    under 4.9x. Loops get kit.level_flatten first: the engine's beds decay inside
    their own loop (amb_dungeon -28.48 dB of momentary loudness), and a bed that
    decays pumps every cycle. The loudness lane is kit.mix_level, not
    normalize_lufs and not the plain ladder: a one-shot at a -1 dBFS peak with a
    13-30 dB crest cannot reach -16 LUFS (measured -26.03 for a boot thud), the
    raw renders sit at -43.7..-18.5 LUFS, and a lane that only turns the gain up
    raises the engine's own pops - +10.0 dB median, +27.7 dB max, 13 of 35 rows
    over +12 dB, which is the "overamplification clipping crackles" the owner's
    ears named on 2026-12-08. mix_level repairs FIRST (declick, declip if the
    file arrives on the rail), buys loudness in gain steps capped at
    `max_gain_step_db`, squeezes ONLY when the peak ceiling refuses the target
    (a lane that squeezes every round reaches an EQUILIBRIUM under target: the
    set stalled at -25.06 LUFS against a -16 ask), then re-checks. It reports
    the split - `peak_gain_db` (the amplification) vs `crest_gain_db` (the
    compression) - plus `max_step_db`, `limit` and `drc_in/out_db`, so the gates
    judge the PRICE of the loudness, not only the number. The end fade runs
    BEFORE the loudness op, so the file lands on target as written."""
    d = spec["defaults"]
    loops = bool(row.get("loop"))
    ceiling = float(row.get("ceiling_dbfs", d["ceiling_dbfs"]))
    aud = float(row.get("audible_min_db", d.get("audible_min_db", 1.0)))
    rep = {}
    if layers:
        x, rep["layers"] = kit.mix_layers_at(
            [p["x"] for p in layers], sr_out,
            offsets_s=[p["offset_s"] for p in layers],
            gains_db=[p["gain_db"] for p in layers],
            pans=[p["pan"] for p in layers],
            names=[p["name"] for p in layers], audible_min_db=aud,
            min_rise_db=[p["layer"].get("min_rise_db") for p in layers])
        rep["layers"]["ref"] = ref_summary([p["ref"] for p in layers if p.get("ref")])
        sr = sr_out
    elif x is None:
        raise ValueError("style: row %r has no render and no layers" % row.get("id"))
    x = kit.to_stereo(x, "dual") if loops and np2d(x) < 2 else (kit.to_mono(x) if not loops else x)
    if sr != sr_out:
        x = kit.resample(x, sr, sr_out)
        sr = sr_out
    if not loops:
        # `onset_rel` is the energy-fraction the head cut aligns on, and it is
        # per-row because rows differ: kit.onsets returns every frame whose
        # energy delta clears rel x the clip's biggest delta, so rel 0.35 (the
        # default) aligns on the FIRST thing that makes a sound. sword_block
        # measured first_onset 500 ms at the 250 ms gate: the render starts with
        # steel dragging, and the clang - the event the row is about - is the
        # loud one. Raising rel to 0.6 keeps only the clang's frame. Measured on
        # run #3's own renders: 34 of 35 rows land at 0-150 ms with the default,
        # so this is a row knob, not a kind knob (raising it for all combat rows
        # pushes sword_hit_monster 150 ms and sword_clash_shield 140 ms later).
        if not layers:
            x = kit.trim_to_onset(x, sr, pre_ms=float(row.get("pre_ms", 5.0)),
                                  rel=float(row.get("onset_rel", d.get("onset_rel", 0.35))))
        if target_s and kit.dur(x, sr) > float(target_s):
            x = kit.trim(x, sr, 0.0, float(target_s))
    x = kit.apply_room(x, sr, name=row["room"],
                       distance_m=float(row.get("distance_m", 0.0)))
    target = target_for(row, spec)
    if loops and row.get("level_flatten", d.get("level_flatten_default", True)):
        # the bed has to be STEADY before it is looped: run #3's amb_dungeon
        # momentary loudness fell 28.48 dB inside its own 14 s (amb_tavern 8.44),
        # and a bed that decays inside its loop pumps on every cycle. No crop and
        # no crossfade touch that - the decay is in the material, and
        # loudness_match is one global gain.
        x0 = x
        x, rep["level"] = kit.level_flatten(
            x, sr, window_s=float(row.get("level_window_s", d["level_window_s"])),
            hop_s=float(row.get("level_hop_s", d["level_hop_s"])),
            max_gain_db=float(row.get("level_max_gain_db", d["level_max_gain_db"])),
            edge_s=float(row.get("level_edge_s", d["level_edge_s"])))
        # KEEP-IF-BETTER (gm_set.keep_flatten): the op is a tool, the bed's
        # steadiness is the law, so a flatten that did not steady the bed is
        # reverted and reported. See the helper's docstring for the measurement.
        if not keep_flatten(rep["level"]):
            x, rep["level"] = x0, dict(rep["level"], changed=False, reverted=True)
    if loops:
        # the bed law: crop to a REAL period (corr_min is a real gate: at 0.25 the
        # search answered "the whole clip" on all four beds, corr 0.258-0.323, so
        # nothing was cropped and the crop step walked out as a thump - amb_dungeon
        # 25.15 dB crop -> 9.19 dB out), and prefer the LONGEST lag reaching it. The
        # crop and the crossfade are then chosen TOGETHER by the two-number score
        # in loop_close_best: the boundary LEVEL step (the thump each cycle) and
        # the join's SAMPLE step (the click). Measured why: amb_dungeon's longest
        # lag at 0.5 closed at 0.8 dB with a 1.0 s fade and 9.19 dB with a 0.1 s
        # one, and amb_cave's longest lag (13.252 s, corr 0.52) has NO fade that
        # closes under 4.9x, because that crop's boundary sits 21.15 dB down. See
        # kit.loop_close_best's four laws; loudness_match is one global gain and a
        # level step is a ratio, so the seam has to be fixed here.
        x, rep["loop"] = kit.loop_close_best(
            x, sr, ladder=tuple(d.get("ladder_s") or (0.1, 0.25, 0.5, 1.0, 2.0)),
            min_s=float(row.get("loop_min_s",
                                float(row.get("seconds", 4.0)) * float(d["loop_min_s_frac"]))),
            # THE CROP IS BOUNDED BY THE ASSET'S LENGTH LAW (gm_set.loop_crop_ceiling,
            # and the measurement that wrote it is in that docstring): the loop may be
            # any period, and it is still the asset the game loaded.
            max_s=loop_crop_ceiling(row, spec),
            slope_max=float(row.get("loop_slope_max", d["loop_slope_max"])),
            step_max=float(row.get("loop_level_step_db_max", d["loop_level_step_db_max"])),
            prefer=row.get("loop_prefer", "long"),
            corr_min=float(row.get("loop_corr_min", d["loop_period_corr_min"])),
            crops=int(row.get("loop_crops", d["loop_crops"])),
            crop_sep=float(row.get("loop_crop_sep_s", d["loop_crop_sep_s"])),
            tie=float(row.get("loop_tie", d["loop_tie"])),
            wrap_max_db=float(row.get("loop_wrap_db_max", d["loop_wrap_db_max"])))
        if events:
            # the events ride the CLOSED loop (wrap_s), so a call that runs off
            # the end re-enters at the head: an event that stops at the loop's end
            # is a hole the ear hears every cycle, and the loop's own seam gates
            # (join slope, level step, sag) are what judge the placement.
            loop_s = kit.dur(x, sr)
            # the bed joins the reference too: an event at -9 dB is -9 dB OVER THE
            # BED, and the bed's own loudness is whatever the render brought
            x, bed = reference_bed(row, spec, x, sr)
            parts = place_events(events, loop_s, seed)
            rep["event_parts"] = [{"name": p["name"], "offset_s": p["offset_s"],
                                   "gain_db": p["gain_db"], "dur_s": round(kit.dur(p["x"], p["sr"]), 3),
                                   "raw": p.get("raw")} for p in parts]
            x, rep["events"] = kit.mix_layers_at(
                [x] + [p["x"] for p in parts], sr,
                offsets_s=[0.0] + [p["offset_s"] for p in parts],
                gains_db=[0.0] + [p["gain_db"] for p in parts],
                pans=[None] + [p["pan"] for p in parts],
                names=["bed"] + [p["name"] for p in parts],
                audible_min_db=aud, wrap_s=loop_s,
                min_rise_db=[None] + [p["layer"].get("min_rise_db") for p in parts])
            rep["events"]["ref"] = ref_summary(
                ([bed] if bed else []) + [p["ref"] for p in parts if p.get("ref")])
    else:
        if events:
            x, bed = reference_bed(row, spec, x, sr)
            parts = place_events(events, kit.dur(x, sr), seed)
            rep["event_parts"] = [{"name": p["name"], "offset_s": p["offset_s"],
                                   "gain_db": p["gain_db"],
                                   "dur_s": round(kit.dur(p["x"], p["sr"]), 3),
                                   "raw": p.get("raw")} for p in parts]
            x, rep["events"] = kit.mix_layers_at(
                [x] + [p["x"] for p in parts], sr,
                offsets_s=[0.0] + [p["offset_s"] for p in parts],
                gains_db=[0.0] + [p["gain_db"] for p in parts],
                pans=[None] + [p["pan"] for p in parts],
                names=["bed"] + [p["name"] for p in parts], audible_min_db=aud,
                min_rise_db=[None] + [p["layer"].get("min_rise_db") for p in parts])
            rep["events"]["ref"] = ref_summary(
                ([bed] if bed else []) + [p["ref"] for p in parts if p.get("ref")])
        x = kit.to_mono(x)
        x = kit.fade(x, sr, out_s=float(row.get("fade_out_s", d["fade_out_s"])))
    x, rep["loudness"] = kit.mix_level(
        x, sr, target=target, ceiling_dbfs=ceiling,
        max_rounds=int(d.get("match_max_rounds", 16)),
        max_gain_step_db=float(d.get("max_gain_step_db", 12.0)),
        tol_db=float(d.get("match_tol_db", 0.35)),
        repair=bool(d.get("mix_repair", True)))
    # P0.7 (2026-12-12): THE CEILING IS A PROMISE ABOUT THE TRUE PEAK - that is the
    # number `defects` judges (`true_peak_over`, HARD) - and the ladder settles the
    # SAMPLE peak. Measured on sword_hit_monster: the row landed at exactly -0.90 dBFS
    # sample with the true peak at -0.39 (seed 21002 at one EQ dose) and -0.10 (the
    # same row, another seed), so every row that touches the ceiling was a coin toss
    # against a HARD defect, the coin being the intersample ripple of its own EQ. One
    # honest attenuation at the end of the pipeline, pure gain, no detail spent; the
    # loudness it costs is reported and the rung has 1.5 dB of tolerance.
    if bool(d.get("true_peak_guard", True)):
        x, rep["true_peak_guard"] = kit.true_peak_limit(
            x, sr, ceiling_dbfs=ceiling, over=int(d.get("true_peak_over", 4)))
    return x, target, sr, rep


def np2d(x):
    return 2 if getattr(x, "ndim", 1) > 1 and x.shape[0] > 1 else 1


def loop_law(x, sr):
    """The numbers a loop is heard as: the SAMPLE step AT THE WRAP against the
    clip's own worst sample step (the click), and the HEAD/TAIL LEVEL step (the
    thump on every cycle). The correlation number the first pilot used is gone:
    it scored 0.31 on a loop that thumped 16.4 dB, because correlation sees the
    waveform and the ear hears the level.

    The click is the RATIO, not the step in dB over the RMS. loop_close's
    construction (y = concat(x[k:], xfade), the xfade's last sample x[k-1]) puts
    the wrap at an ORDINARY adjacent sample step of the crop, x[k-1] -> x[k], at
    any fade length, so the question is only "is the wrap step worse than this
    file's own worst step?". Measured: |x[-1]-x[0]| over the clip's RMS (the
    field kept as `step_db`) is set by the material's BRIGHTNESS, not by a
    defect - a continuous band-limited signal's natural sample step is
    sqrt(2)*2*pi*f_c/sr of its RMS, i.e. -14.6 dB at a 1 kHz centroid and -36 dB
    at a 100 Hz one, which is exactly why the dungeon and cave drones pass a
    -30 dB floor and the bright tavern (-3.73) and forest (-18.27) beds fail it
    with measured join slopes of 0.067 and 0.303."""
    import math
    import numpy as np
    m = kit.to_mono(x)
    a = np.atleast_2d(np.asarray(x, "float64"))
    rms = float(np.sqrt(np.mean(m ** 2)) + 1e-12)
    step = float(np.abs(m[-1] - m[0]))
    wrap = max([float(np.abs(ch[-1] - ch[0])) for ch in a], default=0.0)
    own = max([float(np.abs(np.diff(ch)).max()) for ch in a], default=0.0)
    return {"step_db": round(20.0 * math.log10(max(step, 1e-12) / rms), 2),
            "level_step_db": round(kit.loop_step_db(m, sr), 2),
            "wrap_step": round(wrap, 6), "own_step": round(own, 6),
            "join_slope": round(wrap / (own + 1e-12), 3)}


def side_mid(x, sr):
    """Stereo width as a number: RMS(side)/RMS(mid). The room presets measure
    0.055 (room_small) to 0.847 (cave), so a loop that comes back at 0.00 is a
    room that never ran."""
    import numpy as np
    if np2d(x) < 2:
        return None
    mid = float(np.sqrt(np.mean(kit.to_mono(x) ** 2)) + 1e-12)
    side = float(np.sqrt(np.mean((x[1] - x[0]) ** 2)))
    return round(side / mid, 4)


def measure(x, sr, dyn_db=30.0):

    o = kit.onsets(x, sr)
    return {"len_s": round(kit.dur(x, sr), 3),
            "peak_dbfs": round(kit.peak_dbfs(x), 2),
            "lufs": round(kit.lufs(x, sr), 2),
            "centroid_hz": int(round(kit.centroid(x, sr))),
            "hfn": round(kit.hfn(x, sr), 3),
            "cpp": round(kit.cpp(x, sr), 2),
            "side_mid": side_mid(x, sr),
            "onsets_n": len(o),
            "first_onset_ms": int(round(1000.0 * o[0])) if o else None,
            # the LEVEL answer to "when does it start": onsets sees flux, so a
            # clip that begins at full blast reports no onset at its head
            "start_ms": kit.start_ms(x, sr, dyn_db=dyn_db),
            "finite": bool(np_finite(x))}


def np_finite(x):
    import numpy as np
    return bool(np.all(np.isfinite(x)))


# ----------------------------------------------------------------------- gates
def gate(row, spec, x, sr, target_lufs, cropped=False, srep=None):
    """Every target judged on the contract file. Returns (rows, failures)."""
    d = spec["defaults"]
    srep = srep or {}
    m = measure(x, sr, dyn_db=float(d.get("attack_dyn_db", 30.0)))
    loops = bool(row.get("loop"))
    tol = float(row.get("crop_tol_s", 0.02)) if cropped else float(row.get("len_tol_s", d["len_tol_s"]))
    ask = float(row["seconds"])
    checks, fails = [], []

    def chk(name, value, ok, req):
        """(name, measured, the condition, the requirement) - and the condition
        MUST be a real bool. The P0.3c and loop gates shipped with the boolean in
        the `req` slot; a non-empty string is truthy, so five gates (the three
        analysis rows, the corr floor, the crossfade) recorded PASS for every row
        and never gated at all. Run #3 proved it: amb_forest's corr 0.409 read
        PASS against the 0.5 floor. A gate that cannot fail is worse than no gate."""
        if isinstance(ok, (str, bytes, list, tuple, dict)):
            raise TypeError("gate %r: the condition must be a bool, got %s (args swapped?)"
                            % (name, type(ok).__name__))
        checks.append((name, value, req, bool(ok)))
        if not ok:
            fails.append(name)

    chk("finite+non-silent", "peak %s dBFS" % m["peak_dbfs"],
        m["finite"] and m["peak_dbfs"] >= float(row.get("peak_min_dbfs", d["peak_min_dbfs"])),
        "finite, peak >= %s dBFS" % row.get("peak_min_dbfs", d["peak_min_dbfs"]))
    chk("peak headroom", "%s dBFS" % m["peak_dbfs"],
        m["peak_dbfs"] <= float(row.get("peak_max_dbfs", d["peak_max_dbfs"])),
        "peak <= %s dBFS" % d["peak_max_dbfs"])
    if not loops:
        chk("length of the ask", "%s s (asked %s s%s)" % (m["len_s"], round(ask, 2),
                                                          ", cropped" if cropped else ""),
            abs(m["len_s"] - ask) <= tol, "within %s s" % tol)
    luf_lo = target_lufs - float(row.get("lufs_tol_db", d["lufs_tol_db"]))
    luf_hi = target_lufs + float(row.get("lufs_tol_db", d["lufs_tol_db"]))
    # The kit's loudness law, measured: a -1 dBFS peak with a 22-30 dB crest
    # cannot reach -16 LUFS (a boot thud read -26.03, a 14 s drone -20.77), so
    # kit.mix_level buys the deficit back as compression and lands ON target.
    # When the crest floor (~13 dB on spiky material) makes the pair (target,
    # ceiling) unreachable it flags limit=True with the peak AT the ceiling: that
    # asset is accepted as peak-limited (peak >= -1.15 dBFS), and the per-kind
    # spread gate in main() is what proves the set belongs to itself. "Quiet with
    # headroom left" is the failure, and it is a FAIL.
    lrep = srep.get("loudness") or {}
    lyrep, evrep = srep.get("layers") or {}, srep.get("events") or {}
    peak_limited = m["peak_dbfs"] >= -1.15
    chk("loudness (LUFS)", "%s (target %s, crest %s->%s, rounds %s%s)" % (
        m["lufs"], target_lufs, lrep.get("crest_in_db", "-"), lrep.get("crest_out_db", "-"),
        lrep.get("rounds", "-"), ", peak-limited" if peak_limited else ""),
        luf_lo <= m["lufs"] <= luf_hi or peak_limited,
        "%s .. %s LUFS (or peak-limited at the ceiling)" % (luf_lo, luf_hi))
    # The lane's own law (2026-12-08). The owner's ask was a loudness algorithm
    # that MEASURES the stream and makes it the ideal volume "for mixing and
    # detail", so that loudness does not have to be bought with amplification -
    # and the ears found exactly that defect in the shipped set: "significant
    # overamplification clipping crackles" (ears29: makeup gain +10.0 dB median,
    # +27.7 max, 13 of 35 rows over +12 dB, one raw render written over 0 dBFS).
    # So the lane reports WHERE every dB came from, and these gates judge the
    # price: the gain cap, the repair, the arithmetic of the report, the detail.
    # Every number below is measured on the 35 raw renders (temp/ears31.txt):
    # cap 12 dB with 16 rounds puts 0 of 35 at limit, |distance| 0.08 dB median
    # and 0.30 max, per-kind spread 0.00-0.30 dB, loudest peak -0.90 dBFS.
    if lrep:
        cap = float(d.get("max_gain_step_db", 12.0))
        tol_lane = float(lrep.get("tol_db", d.get("match_tol_db", 0.35)))
        chk("mix_level reached its target (no silent shortfall)",
            "distance %s dB, shortfall %s dB, rounds %s, squeeze %s, gain applied %s dB, "
            "atten %s dB, limit %s" % (
                lrep.get("distance_db", "-"), lrep.get("shortfall_db", "-"),
                lrep.get("rounds", "-"), lrep.get("squeeze", "-"),
                lrep.get("gain_applied_db", "-"), lrep.get("attenuate_db", "-"),
                lrep.get("limit", "-")),
            (lrep.get("limit") is False
             and abs(float(lrep.get("distance_db", 99.0)))
             <= float(row.get("lufs_tol_db", d["lufs_tol_db"])) + tol_lane)
            or peak_limited,
            "limit False and |target - lufs_out| <= %s dB, or the row is PEAK-LIMITED at the "
            "ceiling (crest law): the lane says out loud when the pair (target, ceiling) is "
            "out of reach, and a row that quietly lands under its kind is the set lying about "
            "itself. Measured waiver: sword_hit_monster is 1.05 dB under its -15.0 rung with "
            "its peak at -0.90 = the ceiling after 16 rounds and 8 squeezes - a 0.5 s spike "
            "cannot carry a 14.1 dB crest, so the fix is a LOUDER RENDER (prompt, seed), not a "
            "hotter gain. The cap costs ROUNDS, never loudness: cap 12 at 8 rounds left one "
            "row 6.70 dB short, at 16 rounds 0 of 35 are"
            % round(float(row.get("lufs_tol_db", d["lufs_tol_db"])) + tol_lane, 2))
        chk("the amplification stayed inside the cap (the anti-crackle law)",
            "biggest single gain step %s dB (cap %s), peak gain %s dB, crest gain %s dB, "
            "ceiling cost %s dB" % (lrep.get("max_step_db", "-"), cap,
                                    lrep.get("peak_gain_db", "-"),
                                    lrep.get("crest_gain_db", "-"),
                                    lrep.get("ceiling_cost_db", "-")),
            float(lrep.get("max_step_db", 99.0)) <= cap + 0.01,
            "no gain round over %s dB: the loudness a row cannot buy with peak room has to "
            "come from crest. The accounting is exact - lufs_out - lufs_repaired == "
            "peak_gain_db + crest_gain_db to 0.01 dB - so a row that needs +20 dB of peak "
            "gain is a row whose raw render was 20 dB too quiet, and that is a PROMPT and "
            "seed finding, not a gain knob" % cap)
        chk("the repair ran BEFORE the gain (the anti-crackle law)",
            "pops %s, clip runs %s, score %s -> %s AT THE REPAIR (final file %s) | in %s LUFS, "
            "repaired %s LUFS" % (
                lrep.get("pops", "-"), lrep.get("clip_runs", "-"),
                lrep.get("score_in", "-"), lrep.get("score_repaired", "-"),
                lrep.get("score_out", "-"), lrep.get("lufs_in", "-"),
                lrep.get("lufs_repaired", "-")),
            float(lrep.get("score_repaired", 99e3))
            <= float(lrep.get("score_in", 0.0)) + 1.0,
            "score_repaired <= score_in: declick then declip run on the render, and the ladder "
            "raises whatever is left, so the order is the law (measured both ways on a shipped "
            "row: clean-then-louden 35.2, louden-then-clean 19.5). Unrepaired, "
            "sword_hit_monster lands -21.85 LUFS with its peak pinned at -7.73 dBFS by a pop on "
            "the rail; repaired it reaches -15.16 at -0.90. THE GATED NUMBER IS THE REPAIR "
            "STAGE, not the final file: `score` is the biggest sample step over the MEDIAN step, "
            "and compression RAISES that ratio legitimately (it shrinks the loud parts, the "
            "median tracks the loud parts, and the attack transient survives) - the chain replay "
            "of 2026-12-08 (temp/ears33.txt) showed 9 rows whose FINAL score rose while the "
            "repair itself lowered every one of them (set median 85.9 -> 52.4, rows over 100 "
            "15 -> 6). The final file's crackle is judged where the ears are: the hard "
            "click/clipping rows of `analyze` below, the peak ceiling, and the clip runs")
        acct = abs(float(lrep.get("lufs_out", 0.0)) - float(lrep.get("lufs_repaired", 0.0))
                   - (float(lrep.get("peak_gain_db", 0.0)) + float(lrep.get("crest_gain_db", 0.0))))
        chk("the lane's accounting adds up (the report is arithmetic)",
            "lufs_out - lufs_repaired %s dB vs peak_gain + crest_gain %s dB (residual %s dB)" % (
                round(float(lrep.get("lufs_out", 0.0)) - float(lrep.get("lufs_repaired", 0.0)), 2),
                round(float(lrep.get("peak_gain_db", 0.0)) + float(lrep.get("crest_gain_db", 0.0)), 2),
                round(acct, 3)),
            acct <= 0.05,
            "residual <= 0.05 dB: loudness is peak minus crest, so the loudness this lane "
            "buys MUST split exactly into the peak part and the crest part. A report that "
            "does not add up is a report that cannot be audited, and every threshold in "
            "this file is a measurement")
    # The eyes and ears (P0.3c): the full analyze report on the CONTRACT FILE,
    # with this row's ceiling, its kind's loudness target, and its loop law.
    # Every threshold behind these rows is cut on this corpus (the 112 accepted
    # rows in audio/gm_sfx.json, measured 2026-12-05), so the set is both the
    # product and the calibration - which is why a row that fires here is a
    # finding to ship, not a threshold to tune away.
    #
    # The loudness_off row is waived for a peak-limited row: the pair (target,
    # ceiling) is arithmetically out of reach for that asset (the crest law),
    # the gate above accepts it at the ceiling, and a hard row the set is
    # allowed to pass would make the whole row-gate lie.
    tgt_a = None if peak_limited else target_lufs
    a_rep = kit.analyze(x, sr, label=row["id"],
                        ceiling_dbfs=float(row.get("ceiling_dbfs", d["ceiling_dbfs"])),
                        target_lufs=tgt_a, is_loop=loops)
    hard = [r for r in a_rep["defects"] if r["severity"] == "hard"]
    soft = [r for r in a_rep["defects"] if r["severity"] == "soft"]
    info = [r for r in a_rep["defects"] if r["severity"] == "info"]
    m["analysis"] = a_rep
    m["analysis_summary"] = {
        "verdict": a_rep["verdict"], "hard": [r["kind"] for r in hard],
        "soft": [r["kind"] for r in soft], "info": [r["kind"] for r in info],
        "true_peak_dbfs": a_rep["true_peak_dbfs"], "sag_db": a_rep["sag_db"],
        "tail_slope_db": a_rep["tail_slope_db"], "end_dbfs": a_rep["end_dbfs"],
        "lra_db": a_rep["lra_db"], "dc": a_rep["dc"]["dc"],
        "hum_excess_db": a_rep["hum"]["hum_excess_db"],
        "worst_step_at_s": (info[0]["at_s"] if info else None),
        "loudness_row_waived": bool(peak_limited)}
    # NOTE the argument order, learned the expensive way (run #3): chk's third
    # slot is the CONDITION, the fourth is the requirement text.
    chk("analysis: no HARD defect rows (the shipped-audio law)",
        "%s (tp %s dBFS, zero runs %s, clipped %s, dc %s)" % (
            a_rep["verdict"], a_rep["true_peak_dbfs"], a_rep["zero_runs"]["runs"],
            a_rep["clip"]["clipped"], a_rep["dc"]["dc"]),
        not hard,
        "no clipping / true_peak_over / click / dropout / silence rows: every one of these "
        "fires on an injected defect and on 0 of the 112 accepted rows (ears2.txt)")
    chk("analysis: no SOFT rows (the listen-here law)",
        "%s%s" % (", ".join("%s @ %s s" % (r["kind"], r["at_s"]) for r in soft) or "none",
                  " (loudness_off waived: peak-limited)" if peak_limited and tgt_a is None else ""),
        not soft,
        "no dc_offset / hum / sagging / loop_wrap_spectrum / truncated_end rows; a soft row "
        "here is a real defect (the 2 corpus rows that fired, step_walk_pair and troll_hurt, "
        "both end mid-decay at -15.4 / -11.0 dB per 40 ms)")
    chk("analysis: the info pointers are recorded (where to listen)",
        "%d info row(s)%s" % (len(info), (", worst step at %s s" % info[0]["at_s"]) if info else ""),
        True,
        "no gate: 27 of 112 accepted rows carry a worst_step pointer (a sword hit IS a "
        "broadband transient, score to 219), so the row is evidence for an editor, not a verdict")
    # The LAYER lane (2026-12-09): the owner's asks are sequences - "a starting
    # sickening crunch mixed with a *errghh* with maybe a 0.5 sec or so delay",
    # "a dampened clang mixed with a thwack", a bed with "an occasional bird ...
    # at random intervals" - and a layered asset fails in two specific ways: a
    # take that is not audible (the "I still don't quite hear steps" complaint),
    # and a recipe whose gains arrive on the rail. kit.mix_layers_at measures both.
    for tag, ly in (("layers", lyrep), ("events", evrep)):
        if not ly:
            continue
        aud_f = float(row.get("audible_min_db", d.get("audible_min_db", 1.0)))
        chk("the %s are audible (the 'I still don't quite hear steps' law)" % tag,
            "min rise %s dB, min margin %s dB over %d layers (row floor %s dB): %s | mix %s "
            "LUFS, peak %s dBFS, sum cost %s dB" % (
                ly.get("min_rise_db", "-"), ly.get("min_margin_db", "-"), ly.get("n", 0), aud_f,
                ", ".join("%s %s/%s dB" % (l["name"], l["rise_db"], l.get("min_rise_db", "-"))
                          for l in ly["layers"] if l["role"] != "bed") or "no event layers",
                ly.get("lufs", "-"), ly.get("peak_dbfs", "-"), ly.get("sum_cost_db", "-")),
            bool(ly.get("audible")),
            "every event layer raises the mix's loudness inside its OWN span by >= its floor over "
            "the mix without it (each take's `min_rise_db`, defaulting to the row's "
            "`audible_min_db`): the rise print is name rise/floor, and the verdict is the "
            "smallest margin. A full-span bed is role 'bed' and is not judged: measured, a quiet "
            "bed under a loud call reads -4.05 dB for that reason alone. A layer that does not "
            "rise is a take the ear will not hear - which is the shape of the step complaint. The "
            "floor is per layer because a row's events do not share a purpose: the forest's bird "
            "is the event to find (rise 1.26/1.79/2.16 at the 1.0 dB floor), its leaf rustle is "
            "texture (0.91 dB at -5 dB over the bed)")
        chk("the %s' gains keep the mix off the rail (the recipe's own headroom)" % tag,
            "mix peak %s dBFS, samples over full scale %d, sum cost %s dB, wrapped %d" % (
                ly.get("peak_dbfs", "-"), ly.get("n_clipped", 0), ly.get("sum_cost_db", "-"),
                ly.get("n_wrapped", 0)),
            float(ly.get("peak_dbfs", 99.0)) <= 0.0,
            "the mix's peak <= 0 dBFS before the level lane: summing is not free (two identical "
            "takes land +6.02 dB over one), so the layer gains are the recipe's job. The lane "
            "de-rails what arrives, and a mix that shows up with %s samples over full scale is a "
            "recipe that is shouting, which the ears called overamplification"
            % ly.get("n_clipped", 0))
        ref = ly.get("ref")
        if ref:
            smax = float(row.get("take_spread_max_db", d.get("take_spread_max_db", 1.0)))
            chk("the %s sit on one loudness reference (the recipe's dB numbers mean something)" % tag,
                "ref %s LUFS: spread %s dB in -> %s dB out (floor %s dB), gain max %s dB, "
                "limited %d, skipped %d | %s" % (
                    ref.get("ref_lufs", "-"), ref.get("spread_in_db", "-"),
                    ref.get("spread_out_db", "-"), smax, ref.get("gain_max_db", "-"),
                    ref.get("n_limited", 0), ref.get("n_skipped", 0),
                    ", ".join("%s %s->%s (%+s dB)" % (t["name"], t["lufs_in"], t["lufs_out"],
                                                      t["gain_db"])
                              for t in ref.get("takes") or [])[:170]),
                float(ref.get("spread_out_db", 0.0)) <= smax
                and int(ref.get("n_limited", 0)) == 0
                and int(ref.get("n_referenced", 0)) >= 1,
                "the takes of one recipe measured a %s dB spread of loudness (raw renders sit at "
                "-43.7..-18.5 LUFS), so a take's gain_db is only a recipe on top of ONE "
                "reference: the rise arithmetic 10*log10(1+10^(g/10)) (-3 dB -> 1.76, -5 -> 1.19, "
                "-9 -> 0.46) is a design tool only when the layers start equal, and a take that "
                "lands under the reference at its peak ceiling is a take that needs a LOUDER "
                "RENDER, not a hotter gain" % ref.get("spread_in_db", "-"))
    # The COLOUR laws the ears asked for as numbers (2026-12-09). "Sounds too much
    # like a cicada invasion" is a band shape, and it measured: that bed put 0.966
    # of its energy in 1500-4000 Hz at a flatness of 0.002 - a tone, not wind.
    # "Kids playing with musical instruments" is pitch strength in a crowd bed.
    # "Sharp but dampened clang" is a bright attack with a SHORT tail.
    bands = {b["name"]: b for b in a_rep["band"]["bands"]}
    for nm, lim in sorted((row.get("band_frac_max") or {}).items()):
        chk("band shape: '%s' energy under the ceiling" % nm,
            "%s of the energy in %s-%s Hz (ceiling %s) | tilt %s dB, centroid %s Hz" % (
                bands[nm]["frac"], bands[nm]["lo"], bands[nm]["hi"], lim,
                a_rep["band"]["tilt_db"], a_rep["band"]["centroid_hz"]),
            float(bands[nm]["frac"]) <= float(lim),
            "the row's own band ceiling: the spectrum the ear complained about, as a number")
    for nm, lim in sorted((row.get("band_frac_min") or {}).items()):
        chk("band shape: '%s' energy over the floor" % nm,
            "%s of the energy in %s-%s Hz (floor %s)" % (
                bands[nm]["frac"], bands[nm]["lo"], bands[nm]["hi"], lim),
            float(bands[nm]["frac"]) >= float(lim),
            "a bed with no air in the top is mud, and a hit with no body is a click")
    if "flatness_min" in row or "flatness_max" in row:
        fmin = float(row.get("flatness_min", -1.0))
        fmax = float(row.get("flatness_max", 2.0))
        chk("spectral shape: flatness (a tone, or wind?)",
            "%s (asked %s .. %s) | centroid %s Hz" % (
                a_rep["band"]["flatness"], row.get("flatness_min", "-"),
                row.get("flatness_max", "-"), a_rep["band"]["centroid_hz"]),
            fmin <= a_rep["band"]["flatness"] <= fmax,
            "geometric-mean/arithmetic-mean of the spectrum: near 0 is a pure tone, near 1 is "
            "noise. The cicada complaint measured 0.002 (a tone in the 1.5-4 kHz band); wind "
            "through leaves is noise-like. This is the row's texture law, not a global one")
    if "cpp_max" in row or "cpp_min" in row:
        cmin = float(row.get("cpp_min", -1.0))
        cmax = float(row.get("cpp_max", 1e9))
        chk("pitch strength (cpp: the melody the tavern must not have)",
            "cpp %s (asked %s .. %s) | hum excess %s dB" % (
                a_rep["cpp"], row.get("cpp_min", "-"), row.get("cpp_max", "-"),
                a_rep["hum"]["hum_excess_db"]),
            cmin <= a_rep["cpp"] <= cmax,
            "cepstral peak prominence measures pitch strength: a crowd murmur that is "
            "INDISCERNIBLE has no strong pitch (the owner's 'the indiscernible part is "
            "important'), and 'kids with musical instruments' is pitched content, which is "
            "what this row must not contain")
    if "rt60_max_s" in row or "rt60_min_s" in row:
        rmin = float(row.get("rt60_min_s", -1.0))
        rmax = float(row.get("rt60_max_s", 1e9))
        chk("the tail is the length the row asked for (a DAMPED clang)",
            "rt60 %s s%s (asked %s .. %s)" % (
                a_rep["rt60_s"], "" if a_rep["rt60_complete"] else " (lower bound: not complete)",
                row.get("rt60_min_s", "-"), row.get("rt60_max_s", "-")),
            rmin <= a_rep["rt60_s"] <= rmax,
            "'more of a sharp but dampened clang': brightness is the centroid, DAMP is the "
            "tail, and the room preset owns the reverb the row stands in")
    cmin = float(row.get("centroid_min_hz", d["centroid_min_hz"]))
    cmax = float(row.get("centroid_max_hz", d["centroid_max_hz"]))
    chk("spectral colour (centroid)", "%s Hz" % m["centroid_hz"],
        cmin <= m["centroid_hz"] <= cmax, "%s .. %s Hz" % (cmin, cmax))
    if loops:
        law = loop_law(x, sr)
        m.update(law)
        lrep_l = srep.get("loop") or {}
        chk("loop length is the PERIOD it found", "%s s (asked %s s, lag %s s, crop %s)" % (
            m["len_s"], round(ask, 2), lrep_l.get("lag", "-"), lrep_l.get("cropped", "-")),
            m["len_s"] <= ask + tol and m["len_s"] >= ask * float(d["loop_len_min_frac"]),
            "<= %s s and >= %s s of the ask (the period crop is the law)"
            % (round(ask + tol, 2), round(ask * float(d["loop_len_min_frac"]), 2)))
        chk("seamless loop: the wrap step against the file's own worst step (the click)",
            "x%s (wrap %s, file's own worst %s; the same step is %s dB over the clip's RMS)" % (
                law["join_slope"], law["wrap_step"], law["own_step"], law["step_db"]),
            law["join_slope"] <= float(row.get("loop_join_slope_max", d["loop_join_slope_max"])),
            "<= %s x the file's own worst sample step. loop_close puts the wrap at an "
            "ORDINARY adjacent sample step of the crop (the crossfade's last sample is "
            "x[k-1], playback resumes at x[k]), so a click is the wrap step being worse "
            "than this file's own worst step. The old gate asked for that step at -30 dB "
            "under the clip's RMS, which a continuous signal cannot promise: its natural "
            "sample step is sqrt(2)*2*pi*f_centroid/sr of its RMS (-14.6 dB at 1 kHz), so "
            "the gate measured the bed's BRIGHTNESS - the dark dungeon and cave drones "
            "passed, the bright tavern (-3.73 dB) and forest (-18.27 dB) beds failed with "
            "measured join slopes of 0.067 and 0.303" % d["loop_join_slope_max"])
        chk("seamless loop: LEVEL step (the thump each cycle)", "%s dB" % law["level_step_db"],
            abs(law["level_step_db"]) <= float(row.get("loop_level_step_db_max",
                                                       d["loop_level_step_db_max"])),
            "|step| <= %s dB" % d["loop_level_step_db_max"])
        chk("the period is real (corr of a clip against itself)",
            "lag %s s, corr %s, found %s | the row %s a period" % (
                lrep_l.get("lag", "-"), lrep_l.get("corr", "-"), lrep_l.get("found", "-"),
                "asks for" if row.get("loop_period_required", True) else "DISPENSES with"),
            (bool(lrep_l.get("found"))
             and float(lrep_l.get("corr", -1.0))
             >= float(row.get("loop_corr_min", d["loop_period_corr_min"])))
            or not row.get("loop_period_required", True),
            "found True, corr >= %s: the crop has to sit on real periodic material. "
            "Run #3's floors were satisfied by the WHOLE CLIP (corr 0.258-0.323 on the four "
            "beds), which is the search saying 'this clip sort of rhymes with itself' - no "
            "crop, and the crop level step walked out as a 9-30 dB thump. A row dispenses with "
            "the period ONLY when its bed has none to find, and the law then lives on the seam: "
            "measured on the P0.3e tavern bed (2026-12-09), an indiscernible crowd correlates at "
            "corr -1.0 at every lag, and its crossfade close joins at 0.07 dB of level step, "
            "0.459x slope and a band wrap under the ceiling - the three gates above"
            % row.get("loop_corr_min", d["loop_period_corr_min"]))
        chk("the crop and the crossfade close quietly (the pair score)",
            "lag %s s, fade %s s, score %s (step %s of %s dB, slope %s of %s), limit %s" % (
                lrep_l.get("lag", "-"), lrep_l.get("fade_s", "-"), lrep_l.get("score", "-"),
                lrep_l.get("step_db_out", "-"), lrep_l.get("step_max", "-"),
                lrep_l.get("join_slope", "-"), lrep_l.get("slope_max", "-"),
                lrep_l.get("limit", "-")),
            lrep_l.get("limit") is False
            and float(lrep_l.get("join_slope", 99.0)) <= float(d["loop_join_slope_max"]),
            "limit False and join slope <= %s x the clip's own worst sample step: "
            "loop_close_best scores the (crop, fade) PAIR on both audible numbers "
            "(|level step| / loop_level_step_db_max, join slope / loop_join_slope_max) and "
            "flags the best pair when the score passes 1.0. Two run-#3 laws: minimizing the "
            "join slope ALONE shipped amb_dungeon's 0.1 s fade (slope 0.013, the flattest "
            "rung) over a 9.19 dB thump; and scoring the fade at a FIXED crop left amb_cave "
            "at slope 4.9-24x with no rung under 1.0, because that crop's boundary lands "
            "21 dB down" % d["loop_join_slope_max"])
        chk("the room ran (stereo side/mid)", "%s" % m["side_mid"],
            m["side_mid"] is not None
            and m["side_mid"] >= float(row.get("side_mid_min", d["side_mid_min"])),
            ">= %s (a mono loop has no space)" % d["side_mid_min"])
        chk("the loop's loudness is steady (no pump each cycle)",
            "sag %s dB (loudness lra %s dB)" % (a_rep["sag_db"], a_rep["lra_db"]),
            a_rep["sag_db"] > float(d["loop_sag_db_max"]),
            "sag_db > %s dB: the spread of the 400 ms momentary-loudness series inside one "
            "loop is the level the game hears rising and falling every cycle. Run #3 shipped "
            "amb_dungeon at -28.48 dB and amb_tavern at -8.44; the crop to a period is what "
            "fixes a bed (measured: the flattened dungeon bed crops to a 0.99 dB loop), "
            "kit.level_flatten evens what the material itself does" % d["loop_sag_db_max"])
        lrep_lv = srep.get("level") or {}
        if lrep_lv.get("changed"):
            # The LAW is the final file (the loop the game plays): its sag, which
            # the soft "sagging" row above gates. The op's own sag_out is the
            # PRE-CROP bed and is diagnostic: measured, amb_dungeon's bed flattens
            # from -17.26 dB sag to -10.85 (the gain is clamped at +-12 dB), and the
            # period crop of that bed closes at 0.99 dB sag, because cropping to a
            # period is what makes the loudness repeat. So this gate asks only that
            # the op moved the bed toward steady.
            chk("level_flatten moved the bed toward steady",
                "sag %s -> %s dB (gain %s..%s dB, edge %s dB), the loop's own sag %s dB" % (
                    lrep_lv["sag_db_in"], lrep_lv["sag_db_out"], lrep_lv["gain_min_db"],
                    lrep_lv["gain_max_db"], lrep_lv["gain_edge_db"], a_rep["sag_db"]),
                abs(lrep_lv["sag_db_out"]) < abs(lrep_lv["sag_db_in"]),
                "sag_db out CLOSER TO ZERO than sag_db in. kit.level_flatten evens the "
                "bed's momentary "
                "loudness with ONE slow curve and the SAME gain at head and tail (a gain "
                "step between them IS the seam's level step). Run #3 measured the beds "
                "decaying inside their own loop (amb_dungeon -28.48 dB of momentary "
                "spread, amb_tavern -8.44): a bed that decays pumps every cycle, and a "
                "global gain cannot see a ratio")
    else:
        # "Speaks at once" is a LEVEL question, and `onsets` measures FLUX, so it
        # cannot answer it for an asset that begins at full blast. sword_block is
        # that asset: its raw render's loudest frame is frame 0 (head energy 0.0 dB
        # under the peak - the clang is at sample 0), and its first flux onset in
        # the styled file is at 500 ms, so the old gate called an instant asset
        # late, and no onset_rel fixed it (measured: rel 0.35/0.5/0.6/0.7/0.8/0.9
        # all returned onset_index 10 ms, the same trim). kit.start_ms asks when
        # the file's energy gets within attack_dyn_db of its loudest frame: 0 for
        # every one-shot in this set, and 150/300/600 for the same files with a
        # silent head injected. The onset count stays as the 'it has an event' law.
        chk("speaks at once (attack)", "starts at %s ms, first onset %s ms, %s onsets"
            % (m["start_ms"], m["first_onset_ms"], m["onsets_n"]),
            m["start_ms"] <= float(row.get("attack_max_ms", d["attack_max_ms"]))
            and m["onsets_n"] >= int(row.get("onset_min", d["onset_min"])),
            "starts within %s ms (energy within %s dB of the file's loudest frame) and has "
            ">= %s onset" % (d["attack_max_ms"], d["attack_dyn_db"], d["onset_min"]))
    return checks, fails, m


def accepted_law_problems(spec, corpus=None):
    """THE COLOUR LAWS ARE CUT ON THE ACCEPTED CORPUS (2026-12-10).

    `accepted_corpus.json` (written by `audio\\characterize.py corpus`) measures the
    files in `C:\\forge\\ComfyUI\\output\\gm_sfx` - the audio the owner ACCEPTED with
    their ears. A row's colour law is a statement about that material, so the law
    must be satisfiable by its accepted sibling: a floor the accepted asset does not
    meet is not a law, it is a wish, and it will refuse good renders.

    Measured on A/B run #1 (2026-12-10, 96 candidates, 62 failed): 23 of the
    failures were `band_frac_min` floors and 42 were centroid windows the owner's
    own accepted files do not satisfy - step_walk's floor was 0.06 of the energy in
    1500-4000 Hz against an accepted file that measures 0.0153, and the centroid
    windows sat at +-50% of the accepted value while the SAME prompt on the SAME
    arm moved the final centroid by a factor of 10 across seeds (missile_cast:
    133 / 2421 / 166 Hz, accepted 687; step_walk: 182 / 963 / 227, accepted 545).

    A row that deliberately tightens past its accepted file - the complaint rows,
    where the accepted asset IS the problem (`amb_forest` and its cicadas: ceiling
    0.55 against an accepted 0.9661, flatness floor 0.005 against an accepted
    0.00193) - has to say so with `law_tightens_accepted: true` AND a `note` that
    cites the complaint, because a silent tightening is how a gate starts refusing
    the material the kit is trying to build.

    Returns (problems, rows checked). No corpus file -> (no problems, 0): a box
    without the corpus cannot run the check, and saying nothing beats inventing a
    law.
    """
    if corpus is None:
        if not os.path.exists(CORPUS_PATH):
            return [], 0
        with open(CORPUS_PATH, "r") as fh:
            corpus = json.load(fh)
    by = (corpus or {}).get("by_id") or {}
    if not by:
        return [], 0
    d = spec["defaults"]
    problems, checked = [], 0
    for row in spec["kinds"]:
        acc = by.get(row["id"])
        if not acc:
            continue
        checked += 1
        tightens, viol = False, []
        cmin = float(row.get("centroid_min_hz", d.get("centroid_min_hz", 0.0)))
        cmax = float(row.get("centroid_max_hz", d.get("centroid_max_hz", 1e9)))
        if not cmin <= float(acc["centroid_hz"]) <= cmax:
            viol.append("centroid window %s..%s Hz, accepted %s Hz"
                        % (cmin, cmax, acc["centroid_hz"]))
        for key, band, test in (("band_frac_min", "min", "floor"),
                                ("band_frac_max", "max", "ceiling")):
            for nm, lim in sorted((row.get(key) or {}).items()):
                val = acc.get(nm + "_frac")
                if val is None:
                    continue
                if (test == "floor" and float(lim) > float(val)) or \
                   (test == "ceiling" and float(lim) < float(val)):
                    viol.append("band '%s' %s %s, accepted %s" % (nm, test, lim, val))
        if "flatness_min" in row and float(row["flatness_min"]) > float(acc["flatness"]):
            viol.append("flatness floor %s, accepted %s" % (row["flatness_min"], acc["flatness"]))
        if "flatness_max" in row and float(row["flatness_max"]) < float(acc["flatness"]):
            viol.append("flatness ceiling %s, accepted %s" % (row["flatness_max"], acc["flatness"]))
        if not viol:
            continue
        if not row.get("law_tightens_accepted"):
            problems.append("%s: the colour law refuses the ACCEPTED file (%s) - widen the "
                            "law to what the owner kept, or set law_tightens_accepted: true "
                            "with a note citing the complaint"
                            % (row["id"], "; ".join(viol)))
        elif not str(row.get("note", "")).strip():
            problems.append("%s: law_tightens_accepted but no note - a law tighter than the "
                            "accepted asset has to cite the ear that asked for it (%s)"
                            % (row["id"], "; ".join(viol)))
    return problems, checked


def validate(spec):
    """Spec law: ids unique, rooms and kinds real, lengths inside the lane."""
    seen, problems = set(), []
    for row in spec["kinds"]:
        for k in ("id", "kind", "title", "prompt", "seconds", "room"):
            if k not in row:
                problems.append("%s: missing %s" % (row.get("id", "?"), k))
        if row["id"] in seen:
            problems.append("%s: duplicate id" % row["id"])
        seen.add(row["id"])
        if row["kind"] not in GAME_KINDS:
            problems.append("%s: kind %r is not one of the game's 9" % (row["id"], row["kind"]))
        if row["room"] not in kit.ROOMS:
            problems.append("%s: unknown room %r" % (row["id"], row["room"]))
        if not 0.2 <= float(row["seconds"]) <= 120.0:
            problems.append("%s: seconds %s outside 0.2..120" % (row["id"], row["seconds"]))
    d = spec["defaults"]
    for k in ("ceiling_dbfs", "loop_level_step_db_max", "loop_join_slope_max",
              "loop_period_corr_min", "loop_len_min_frac", "lufs_spread_kind_db",
              "ladder_s", "lufs_by_kind", "loop_min_s_frac", "attack_max_ms",
              "attack_dyn_db", "onset_rel", "loop_crops", "loop_crop_sep_s",
              "loop_tie", "loop_wrap_db_max", "loop_sag_db_max", "level_window_s",
              "level_hop_s", "level_max_gain_db", "level_edge_s",
              "level_flatten_default", "max_gain_step_db", "match_max_rounds",
              "match_tol_db", "drc_min_db", "drc_min_win_s", "drc_ratio_min",
              "drc_watch_ratio", "purchase_watch_db", "mix_repair"):
        if k not in d:
            problems.append("defaults: missing %s" % k)
    # the loop search knobs have a physical range: a 0-crop search scores one
    # candidate (the crop law cannot run), a crop separator under the 64-sample
    # grid stride (0.001334 s at 48 kHz, and 0.25 s in practice) refills the
    # candidate list with the grid's near-duplicates, and a tie wider than the
    # 0.25 s crossfade rung (measured: the game beds' winners sit 0.003-0.19
    # apart) throws the score away and keeps the length tie-break alone.
    for k, lo, hi in (("loop_crops", 1, 24), ("loop_crop_sep_s", 0.05, 5.0),
                      ("loop_tie", 1e-3, 0.25), ("loop_wrap_db_max", 3.0, 60.0),
                      ("loop_sag_db_max", -40.0, 0.0),
                      ("level_window_s", 0.4, 20.0), ("level_hop_s", 0.02, 2.0),
                      ("level_max_gain_db", 0.0, 48.0), ("level_edge_s", 0.0, 10.0)):
        if k in d and not lo <= float(d[k]) <= hi:
            problems.append("defaults.%s %s outside %s..%s" % (k, d[k], lo, hi))
    # The level lane's knobs are gates too (2026-12-08). The cap is the
    # anti-crackle law, so a cap over 48 dB is a spec that has stopped gating the
    # amplification; rounds under 2 cannot reach a target with the cap in place
    # (the cap costs ROUNDS: cap 12 at 8 rounds left one row 6.70 dB short, at 16
    # rounds 0 of 35 are), and over 64 is a lane that is not converging. The
    # detail knobs have a physical range too: a 0.4 s drc window needs an asset of
    # 1.4 s (kit.drc shrinks the window to len/3.5, floor 64 ms), a ratio floor
    # over 1.0 demands the lane ADD dynamics it cannot, and under 0.025 accepts a
    # brick (the corpus min measured 0.029).
    for k, lo, hi in (("max_gain_step_db", 0.5, 48.0), ("match_max_rounds", 2, 64),
                      ("match_tol_db", 0.05, 3.0), ("drc_min_db", 0.0, 24.0),
                      ("drc_min_win_s", 0.064, 2.0), ("drc_ratio_min", 0.025, 1.0),
                      ("drc_watch_ratio", 0.0, 1.0), ("purchase_watch_db", 3.0, 48.0)):
        if k in d and not lo <= float(d[k]) <= hi:
            problems.append("defaults.%s %s outside %s..%s" % (k, d[k], lo, hi))
    # the spec's numbers are the gates, so a wild one is a broken spec, not a
    # setting: an attack floor over a second accepts a late asset, a 0 dB attack
    # window demands a file with no dynamics, an onset fraction over 1.0 can never
    # fire (onsets() cuts at rel x its own biggest flux).
    for k, lo, hi in (("attack_max_ms", 0.0, 2000.0), ("attack_dyn_db", 6.0, 60.0),
                      ("onset_rel", 0.0, 1.0), ("loop_period_corr_min", 0.0, 1.0)):
        if k in d and not lo <= float(d[k]) <= hi:
            problems.append("defaults.%s %s outside %s..%s" % (k, d[k], lo, hi))
    if "loop_min_s_frac" in d and not 0.0 < float(d["loop_min_s_frac"]) < 1.0:
        problems.append("defaults.loop_min_s_frac %s outside 0..1" % d["loop_min_s_frac"])
    by = d.get("lufs_by_kind") or {}
    for k in GAME_KINDS:
        if k not in by:
            problems.append("defaults.lufs_by_kind: no target for kind %r" % k)
    for k, v in by.items():
        if k not in GAME_KINDS:
            problems.append("defaults.lufs_by_kind: %r is not one of the game's 9" % k)
        elif not -40.0 <= float(v) <= -6.0:
            problems.append("defaults.lufs_by_kind[%s]: %s LUFS outside -40..-6" % (k, v))
    if "ceiling_dbfs" in d and not -6.0 <= float(d["ceiling_dbfs"]) <= -0.1:
        problems.append("defaults.ceiling_dbfs %s outside -6..-0.1 dBFS" % d["ceiling_dbfs"])
    lad = list(d.get("ladder_s") or [])
    if not lad or sorted(lad) != lad or any(v <= 0.0 for v in lad):
        problems.append("defaults.ladder_s must be ascending positive crossfade lengths")
    if "loop_len_min_frac" in d and not 0.0 < float(d["loop_len_min_frac"]) <= 1.0:
        problems.append("defaults.loop_len_min_frac %s outside 0..1" % d["loop_len_min_frac"])
    for row in spec["kinds"]:
        if "lufs" in row and not -40.0 <= float(row["lufs"]) <= -6.0:
            problems.append("%s: lufs %s outside -40..-6" % (row["id"], row["lufs"]))
    # The layer lane (2026-12-09) and the colour laws are spec, so they validate
    # before a single render is submitted: every take needs a prompt, the engine's
    # latent floor is 1.0 s, a take's offsets and gains must be numbers in range,
    # every op must be one the door knows, and a recipe key that does not exist is
    # a silent no-op (the classic "offest_s" typo), so unknown keys are a problem.
    if "audible_min_db" in d and not 0.0 <= float(d["audible_min_db"]) <= 12.0:
        problems.append("defaults.audible_min_db %s outside 0..12" % d["audible_min_db"])
    for k, lo, hi in (("layer_ref_lufs", -90.0, -6.0), ("layer_ref_ceiling_dbfs", -60.0, 0.0),
                      ("layer_ref_max_gain_db", 0.0, 40.0), ("take_spread_max_db", 0.0, 24.0)):
        if k in d and not lo <= float(d[k]) <= hi:
            problems.append("defaults.%s %s outside %s..%s" % (k, d[k], lo, hi))
    for row in spec["kinds"]:
        for key in ("layers", "events"):
            for i, layer in enumerate(row.get(key) or []):
                tag = "%s.%s%d" % (row["id"], key, i)
                if not isinstance(layer, dict):
                    problems.append("%s: a take is not an object" % tag)
                    continue
                for k in sorted(set(layer) - set(LAYER_KEYS)):
                    problems.append("%s: unknown take key %r" % (tag, k))
                if not str(layer.get("prompt", "")).strip():
                    problems.append("%s: a take with no prompt" % tag)
                for k, lo, hi in (("seconds", 1.0, 120.0), ("render_s", 1.0, 120.0),
                                  ("trim_s", 0.02, 120.0), ("offset_s", 0.0, 120.0),
                                  ("gain_db", -60.0, 24.0), ("pan", -1.0, 1.0),
                                  ("times", 1, 24), ("min_gap_s", 0.0, 30.0),
                                  ("var_pct", 0.0, 25.0), ("distance_m", 0.0, 120.0),
                                  ("pre_ms", 0.0, 500.0), ("onset_rel", 0.0, 1.0),
                                  ("edge_ms", 0.0, 200.0), ("take_ref_lufs", -90.0, 0.0),
                                  ("min_rise_db", 0.0, 12.0),
                                  ("steps", 1, 128), ("cfg", 0.0, 20.0)):
                    if k in layer and not lo <= float(layer[k]) <= hi:
                        problems.append("%s: %s %s outside %s..%s" % (tag, k, layer[k], lo, hi))
                if layer.get("room") and layer["room"] not in kit.ROOMS:
                    problems.append("%s: unknown room %r" % (tag, layer["room"]))
                for j, step in enumerate(layer.get("ops") or []):
                    nm = step.get("op", step.get("name")) if isinstance(step, dict) else None
                    if nm not in kit.OPS:
                        problems.append("%s: op %d is %r, not a kit op" % (tag, j, nm))
        if row.get("events") and not row.get("loop"):
            problems.append("%s: events need a loop row (a one-shot places its takes in layers)"
                            % row["id"])
        for key in ("band_frac_max", "band_frac_min"):
            for nm, lim in (row.get(key) or {}).items():
                if nm not in BAND_NAMES:
                    problems.append("%s: %s names band %r, not one of %s"
                                    % (row["id"], key, nm, ", ".join(BAND_NAMES)))
                if not 0.0 <= float(lim) <= 1.0:
                    problems.append("%s: %s[%s] %s outside 0..1" % (row["id"], key, nm, lim))
        for k, lo, hi in (("flatness_min", 0.0, 1.0), ("flatness_max", 0.0, 1.0),
                          ("cpp_min", 0.0, 40.0), ("cpp_max", 0.0, 40.0),
                          ("rt60_min_s", 0.0, 10.0), ("rt60_max_s", 0.0, 10.0),
                          ("audible_min_db", 0.0, 12.0)):
            if k in row and not lo <= float(row[k]) <= hi:
                problems.append("%s: %s %s outside %s..%s" % (row["id"], k, row[k], lo, hi))
    # the colour law's own law: it has to fit the audio the owner kept (see
    # accepted_law_problems for the run #1 numbers behind it)
    acc_problems, _n = accepted_law_problems(spec)
    problems.extend(acc_problems)
    per_kind = {}
    for row in spec["kinds"]:
        per_kind[row["kind"]] = per_kind.get(row["kind"], 0) + 1
    missing = [k for k in GAME_KINDS if k not in per_kind]
    return problems, per_kind, missing


# ------------------------------------------------------------------------ main
def main():
    ap = argparse.ArgumentParser(description="render and gate the Guild Master SFX test set")
    ap.add_argument("--spec", default=SPEC_PATH)
    ap.add_argument("--out", default=OUT_DIR)
    ap.add_argument("--evidence", default="")
    ap.add_argument("--only", nargs="*", default=None, help="row ids")
    ap.add_argument("--kinds", nargs="*", default=None, help="game kinds")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--seed", type=int, default=12345)
    ap.add_argument("--seed-step", type=int, default=1, help="seed advance per row")
    ap.add_argument("--timeout", type=float, default=300.0)
    ap.add_argument("--sample-hz", type=float, default=0.25,
                    help="nvidia-smi poll period in s (0.25 = 4 Hz; 1 Hz misses the peak)")
    ap.add_argument("--min-render", type=float, default=1.2,
                    help="floor of the render ask: EmptyLatentAudio.seconds has min 1.0")
    ap.add_argument("--render-mult", type=float, default=2.0,
                    help="render this many x the ask for a one-shot, then crop")
    ap.add_argument("--free-each", action="store_true", help="POST /free after every row")
    ap.add_argument("--no-free", action="store_true", help="leave the engine loaded")
    ap.add_argument("--dry-run", action="store_true", help="validate the spec, no render")
    a = ap.parse_args()

    with open(a.spec, "r") as fh:
        spec = json.load(fh)
    problems, per_kind, missing = validate(spec)
    rows = [r for r in spec["kinds"]
            if (a.only is None or r["id"] in a.only)
            and (a.kinds is None or r["kind"] in a.kinds)]
    if a.limit:
        rows = rows[:a.limit]

    if a.dry_run:
        print("spec: %d rows, kinds %s" % (len(rows), json.dumps(per_kind, sort_keys=True)), flush=True)
        print("game kinds covered: %d/9 (missing: %s)" % (9 - len(missing), ", ".join(missing) or "none"), flush=True)
        lad = spec["defaults"].get("lufs_by_kind") or {}
        print("loudness ladder: %s  (ceiling %s dBFS, loop ladder %s s)"
              % (", ".join("%s %s" % (k, lad[k]) for k in sorted(lad)),
                 spec["defaults"].get("ceiling_dbfs"),
                 ",".join(str(v) for v in (spec["defaults"].get("ladder_s") or []))), flush=True)
        for p in problems:
            print("SPEC PROBLEM: %s" % p, flush=True)
        print("dry run: %d rows selected, %d spec problems -> %s"
              % (len(rows), len(problems), "PASS" if not problems else "FAIL"), flush=True)
        return 0 if not problems else 1

    engine = dict(spec["engine"])
    engine["spine"] = spec["style_spine"]
    engine["negative"] = spec["negative_default"]
    os.makedirs(a.out, exist_ok=True)
    os.makedirs(LOG_DIR, exist_ok=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    ev_path = a.evidence or os.path.join(LOG_DIR, "gm_sfx-%s.json" % stamp)

    pre_free = vram_free_mib()
    sampler = PeakSampler(hz=max(0.05, float(a.sample_hz)))
    sampler.start()
    results, t_batch = [], time.time()
    for i, row in enumerate(rows):
        seed = a.seed + i * a.seed_step
        ask = float(row["seconds"])
        loops = bool(row.get("loop"))
        # the lane law: the engine cannot render under 1.0 s, so a short
        # one-shot is rendered long and cropped to the ask after onset alignment
        render_s = float(row.get("render_s") or (
            ask if loops else max(a.min_render, min(ask * a.render_mult, 120.0))))
        cropped = (not loops) and render_s > ask
        layered = bool(row.get("layers"))
        parts, ev_parts, path, meta = None, None, None, {"status": "layered row"}
        try:
            if layered:
                parts, lmetas = render_layers(engine, row, spec, seed, a.timeout,
                                              key="layers")
            else:
                path, meta = render(engine, row, render_s, seed, a.timeout)
            if row.get("events"):
                ev_parts, emetas = render_layers(engine, row, spec, seed, a.timeout,
                                                 key="events")
        except RuntimeError as exc:
            rec = {"id": row["id"], "kind": row["kind"], "title": row["title"],
                   "room": row["room"], "asked_s": ask, "render_s": render_s,
                   "cropped": cropped, "seed": seed, "loops": loops,
                   "render": {"status": str(exc)}, "layered": layered,
                   "failures": ["layer render: %s" % exc], "verdict": "FAIL"}
            results.append(rec)
            print("%-22s LAYER RENDER FAIL: %s" % (row["id"], exc), flush=True)
            if a.free_each:
                free_engine()
            continue
        rec = {"id": row["id"], "kind": row["kind"], "title": row["title"],
               "room": row["room"], "asked_s": ask, "render_s": render_s,
               "cropped": cropped, "seed": seed, "render": meta, "loops": loops,
               "layered": layered}
        if layered:
            rec["raw"] = {"paths": [p["raw"] for p in parts], "renders": lmetas,
                          "kind": "layers"}
            if row.get("events"):
                rec["raw"]["events"] = emetas
            raw, raw_sr = None, int(spec["contract"]["samplerate"])
        elif path is None:
            rec["failures"] = ["render: %s" % meta.get("status")]
            rec["verdict"] = "FAIL"
            results.append(rec)
            print("%-22s RENDER FAIL: %s" % (row["id"], meta.get("status")), flush=True)
            if a.free_each:
                free_engine()
            continue
        raw, raw_sr = kit.load(path)
        rec["raw"] = {"path": path, "sr": raw_sr, "ch": np2d(raw),
                      "len_s": round(kit.dur(raw, raw_sr), 3)}
        x, target, sr_done, srep = style(row, spec, raw, raw_sr,
                                         target_s=(None if loops else ask),
                                         sr_out=int(spec["contract"]["samplerate"]),
                                         layers=parts, events=ev_parts, seed=seed)
        out = os.path.join(a.out, "%s.wav" % row["id"])
        kit.save(out, x, sr=sr_done, rate=int(spec["contract"]["samplerate"]))
        final, fsr = kit.load(out)
        checks, fails, m = gate(row, spec, final, fsr, target, cropped=cropped, srep=srep)
        rec["out"] = {"path": out, "bytes": os.path.getsize(out), "sr": fsr,
                      "ch": np2d(final), "lufs_target": target}
        rec["style"] = srep
        rec["measured"] = m
        rec["gates"] = [{"name": n, "measured": v, "req": r, "pass": ok}
                        for n, v, r, ok in checks]
        rec["failures"] = fails
        rec["verdict"] = "PASS" if not fails else "FAIL"
        results.append(rec)
        print("%-22s %-7s %s  len %6.2fs  LUFS %6.2f  peak %6.2f  cent %5d  start %5s ms  ears %-5s %s"
              % (row["id"], row["kind"],
                 ("st" if rec["loops"] else "mo")
                 + ("L%d" % len(parts) if layered else "")
                 + ("+E%d" % len(ev_parts) if ev_parts else ""),
                 m["len_s"], m["lufs"], m["peak_dbfs"], m["centroid_hz"],
                 m["start_ms"], (m.get("analysis_summary") or {}).get("verdict", "?"),
                 rec["verdict"]), flush=True)
        for tag in ("layers", "events"):
            if srep.get(tag):
                ly = srep[tag]
                print("      %s min rise %s dB (floor %s) audible %s | mix %s LUFS peak %s dBFS "
                      "sum cost %s dB rail %d wrapped %d | %s" % (
                          tag.ljust(6), ly.get("min_rise_db", "-"), ly.get("audible_min_db", "-"),
                          ly.get("audible"), ly.get("lufs"), ly.get("peak_dbfs"),
                          ly.get("sum_cost_db"), ly.get("n_clipped"), ly.get("n_wrapped"),
                          ", ".join("%s@%ss/%sdB rise %s" % (
                              l["name"], l["offset_s"], l["gain_db"], l["rise_db"])
                              for l in ly["layers"] if l["role"] != "bed")), flush=True)
        if a.free_each:
            free_engine()
    wall = round(time.time() - t_batch, 1)
    sampler.stop.set()
    sampler.join(timeout=6)
    free_msg = "skipped (--no-free)" if a.no_free else free_engine()
    post_free = vram_free_mib()

    # Set-level law (the kit's cohesion law, measured as a SPREAD): a set of
    # assets of ONE game kind must arrive at ONE loudness. Per kind, not global:
    # the spec's lufs_by_kind ladder puts a sword hit 6 dB over an ambience bed
    # ON PURPOSE, so a global spread number would be the ladder's own width, not
    # a law. Loops are one kind (ambient), so their spread is a real spread.
    d = spec["defaults"]
    set_checks = []
    # Per kind, and PEAK-LIMITED rows are waived from the spread (the same waiver
    # the row gate carries): the crest law says a 0.5 s spike cannot carry a
    # 14 dB crest at a -0.9 dBFS ceiling, so the row that ends 1 dB under its rung
    # WITH ITS PEAK ON THE CEILING has told the truth, and averaging it into a
    # kind's spread would hide the finding. The waived rows are printed, and the
    # spread WITH them is printed next to the spread without them, so the waiver
    # is visible rather than silent.
    by_kind, peak_rows = {}, []
    for r in results:
        if r["verdict"] != "FAIL" and "measured" in r:
            lrep = ((r.get("style") or {}).get("loudness") or {})
            if float(lrep.get("peak_dbfs", -200.0)) >= -1.15:
                peak_rows.append("%s %s LUFS at %s dBFS" % (r["id"], r["measured"]["lufs"],
                                                            lrep.get("peak_dbfs")))
                continue
            by_kind.setdefault(r["kind"], []).append(r["measured"]["lufs"])
    all_kind = {}
    for r in results:
        if r["verdict"] != "FAIL" and "measured" in r:
            all_kind.setdefault(r["kind"], []).append(r["measured"]["lufs"])
    for kind, vals in sorted(by_kind.items()):
        if len(vals) >= 2:
            sp = round(max(vals) - min(vals), 2)
            lim = float(d["lufs_spread_kind_db"])
            av = all_kind.get(kind) or vals
            set_checks.append({"name": "kind '%s' lands at one loudness" % kind,
                               "measured": "spread %s dB over %d rows (%.2f .. %.2f LUFS); "
                                           "with the peak-limited rows %s dB over %d"
                                           % (sp, len(vals), min(vals), max(vals),
                                              round(max(av) - min(av), 2), len(av)),
                               "req": "<= %s dB (peak-limited rows waived, listed below)" % lim,
                               "pass": sp <= lim})
    if peak_rows:
        set_checks.append({
            "name": "WATCH the peak-limited rows (the render is too quiet)",
            "measured": "; ".join(peak_rows),
            "req": "no gate: these rows sit on the ceiling and still cannot reach their rung, "
                   "which is a FINDING about the render (the prompt is thin, the seed is quiet) "
                   "- the answer is a louder generation, never a hotter gain",
            "pass": True})
    ladder = sorted(set(target_for(r, spec) for r in rows))
    # The lane's PRICE, gated (2026-12-08). The owner's ask was a loudness lane
    # that "measures the audio stream and attempts to make it the ideal volume
    # for mixing and detail", so that loudness does not have to be bought with
    # amplification. kit.mix_level reports where every dB came from
    # (`peak_gain_db` the amplification, `crest_gain_db` the compression), so the
    # set gates three numbers: no row at `limit` (the lane said out loud that the
    # pair (target, ceiling) is out of reach), every single gain step inside the
    # cap, and `drc_out_db` - the spread between the asset's loud and quiet
    # parts, which is what "detail for mixing" means. Measured on the 35 raw
    # renders at cap 12 dB / 16 rounds (temp/ears31.txt): 0 rows at limit, |dist|
    # 0.08 dB median / 0.30 max, drc_out's 10th percentile 3.87 dB. The price of
    # a squeeze-every-round lane is a set that lands ON target as a BRICK (drc ~1
    # dB), and the owner's word for that was "overamplification".
    lane = [(r["id"], (r.get("style") or {}).get("loudness") or {})
            for r in results
            if r["verdict"] != "FAIL" and ((r.get("style") or {}).get("loudness") or {})]
    lane_stats = {}
    if lane:
        def pct(vals, q):
            v = sorted(vals)
            return v[int(round(q * (len(v) - 1)))] if v else None

        cap = float(d.get("max_gain_step_db", 12.0))
        at_limit = [i for i, l in lane
                    if l.get("limit") and float(l.get("peak_dbfs", -200.0)) < -1.15]
        refused = [(i, l) for i, l in lane if l.get("limit")]
        set_checks.append({
            "name": "no row was refused by the ceiling",
            "measured": "%d rows through the lane, refused %d (%s), refused-and-peak-limited %d "
                        "(%s), |distance| p50 %s / max %s dB, rounds max %s, squeeze rounds "
                        "total %s" % (
                            len(lane), len(at_limit), ", ".join(at_limit) or "none",
                            len(refused) - len(at_limit),
                            ", ".join("%s %s LUFS at %s dBFS" % (i, l.get("lufs_out"),
                                                                 l.get("peak_dbfs"))
                                      for i, l in refused
                                      if float(l.get("peak_dbfs", -200.0)) >= -1.15) or "none",
                            round(pct([abs(float(l.get("distance_db", 99.0))) for _i, l in lane], 0.5), 2),
                            round(max(abs(float(l.get("distance_db", 99.0))) for _i, l in lane), 2),
                            max(int(l.get("rounds", 0)) for _i, l in lane),
                            sum(int(l.get("squeeze", 0)) for _i, l in lane)),
            "req": "0 rows refused that are NOT peak-limited (the crest-law waiver the row gate "
                   "carries): a refused row with its peak at the ceiling has told the truth and "
                   "is listed as a render finding, and a row that quietly ships under its kind "
                   "with HEADROOM left is the set lying about itself",
            "pass": not at_limit})
        over = [(i, l.get("max_step_db")) for i, l in lane
                if float(l.get("max_step_db", 0.0)) > cap + 0.01]
        set_checks.append({
            "name": "every gain step stayed inside the cap",
            "measured": "biggest step %s dB (cap %s), peak gain p50 %s / max %s dB, crest gain "
                        "p50 %s / max %s dB, rows over cap %s" % (
                            round(max(float(l.get("max_step_db", 0.0)) for _i, l in lane), 2), cap,
                            round(pct([float(l.get("peak_gain_db", 0.0)) for _i, l in lane], 0.5), 2),
                            round(max(float(l.get("peak_gain_db", 0.0)) for _i, l in lane), 2),
                            round(pct([float(l.get("crest_gain_db", 0.0)) for _i, l in lane], 0.5), 2),
                            round(max(float(l.get("crest_gain_db", 0.0)) for _i, l in lane), 2),
                            ", ".join("%s %s" % (i, v) for i, v in over) or "none"),
            "req": "no gain round over %s dB: the cap is what makes the lane buy crest "
                   "instead of pushing samples at the rail (the cap costs ROUNDS - at 8 "
                   "rounds one row is 6.70 dB short - never loudness)" % cap,
            "pass": not over})
        dmin = float(d.get("drc_min_db", 3.0))
        wmin = float(d.get("drc_min_win_s", 0.35))
        rmin = float(d.get("drc_ratio_min", 0.025))
        wratio = float(d.get("drc_watch_ratio", 0.25))
        buy = float(d.get("purchase_watch_db", 15.0))
        # THE ANTI-BRICK LAW IS A RATIO, AND THE WINDOW IS PART OF THE NUMBER
        # (measured the other shape first, temp/ears33.txt and ears34.txt). The
        # first version of this gate was a p10 FLOOR of 3.0 dB over every row: the
        # replay read 1.49 and failed on material that is steady BY DESIGN - a
        # sword ring, a sustained troll growl (troll_idle's own drc_in is 6.11 dB).
        # And kit.drc SHRINKS its window to fit the asset, so a 0.5 s footstep is
        # measured on ~64 ms windows and 35 of 35 rows report "n >= 8": window
        # COUNT does not separate the honest measurements from the thin ones, the
        # WINDOW LENGTH does (0.4 s needs an asset of >= 1.4 s). So: the HARD gate
        # is the RATIO (what the lane owes the asset it was given, relative to
        # that asset's own range), the floor 0.025 sits under the corpus min 0.029
        # (adv_hurt_light) and fires on a real collapse; the p10 floor moves to a
        # WATCH line, scoped to the rows the 400 ms meter can see, printed with
        # the corpus's real numbers (1.45 dB at p10 on the win_s >= 0.35 rows)
        # because the honest headline is the ladder's demand, not a threshold
        # tuned to 1.4.
        drcs = [float(l.get("drc_out_db", 0.0)) for _i, l in lane
                if float(l.get("drc_out_win_s", 0.0)) >= wmin]
        drc_all = [float(l.get("drc_out_db", 0.0)) for _i, l in lane]
        meas = [(i, l) for i, l in lane
                if int(l.get("drc_in_n", 0)) >= 4 and int(l.get("drc_out_n", 0)) >= 4
                and float(l.get("drc_in_db", 0.0)) > 0.5]
        ratios = sorted([(i, float(l["drc_out_db"]) / float(l["drc_in_db"]), l)
                         for i, l in meas], key=lambda t: t[1])
        under = [(i, round(v, 3)) for i, v, _l in ratios if v < rmin]
        set_checks.append({
            "name": "no asset was squeezed into a brick (the ratio law)",
            "measured": "drc_out/drc_in p10 %s / p50 %s / min %s over %d measurable rows; "
                        "kept least: %s" % (
                            round(pct([v for _i, v, _l in ratios], 0.10), 3),
                            round(pct([v for _i, v, _l in ratios], 0.5), 3),
                            round(ratios[0][1], 3), len(ratios),
                            ", ".join("%s %s" % (i, round(v, 2)) for i, v, _l in ratios[:5])),
            "req": "every measurable row keeps >= %s of its own short-term range. The ratio is "
                   "relative to the ASSET, so a ringing sword (steady by design, drc_in 2.61) "
                   "is not punished and a bed the lane flattened to a brick is. Floor calibrated "
                   "under the corpus min 0.029 of the chain replay (temp/ears34.txt)" % rmin,
            "pass": not under})
        spent = [(i, round(v, 2), l) for i, v, l in ratios if v < wratio]
        set_checks.append({
            "name": "WATCH the detail the lane spent (the ladder's real price)",
            "measured": "rows keeping under %s of their range: %s; long-material p10 %s dB over "
                        "%d rows with window >= %s s (all rows p10 %s, min %s), drc_in p50 %s" % (
                            wratio, ", ".join("%s %s (in %s -> out %s dB)" % (
                                i, v, l.get("drc_in_db"), l.get("drc_out_db"))
                                for i, v, l in spent) or "none",
                            (round(pct(drcs, 0.10), 2) if drcs else None), len(drcs), wmin,
                            round(pct(drc_all, 0.10), 2), round(min(drc_all), 2),
                            round(pct([float(l.get("drc_in_db", 0.0)) for _i, l in lane], 0.5), 2)),
            "req": "no gate: the aspiration is p10 >= %s dB (drc_min_db), and the corpus sits "
                   "under it because the ladder asks for -15 LUFS on renders that arrive at -43 "
                   "LUFS, and every dB of that 28 dB gap is paid with peak gain or with crest. "
                   "These rows are the LISTEN list and the PROMPT/SEED worklist, not a threshold "
                   "to tune away" % dmin,
            "pass": True})
        buys = sorted([(i, round(float(l.get("peak_gain_db", 0.0))
                                 + float(l.get("crest_gain_db", 0.0)), 2))
                       for i, l in lane], key=lambda t: -t[1])
        set_checks.append({
            "name": "WATCH the loudness purchase (which rows the render must make louder)",
            "measured": "peak+crest bought: p50 %s dB, max %s; over %s dB: %s" % (
                round(pct([v for _i, v in buys], 0.5), 2), buys[0][1], buy,
                ", ".join("%s %s" % (i, v) for i, v in buys if v > buy) or "none"),
            "req": "no gate: a row that needs %s dB of loudness is a row whose RENDER is too "
                   "quiet, and the answer is a louder generation (the model/seed A/B), never a "
                   "hotter gain. This is the list the A/B runs work down" % buy,
            "pass": True})
        loud = [(i, l) for i, l in lane if float(l.get("score_out", 0.0)) > 100.0]
        set_checks.append({
            "name": "WATCH the crackle roll-up (where to listen)",
            "measured": "pops repaired %d, clip runs de-railed %d, rows with score_out over "
                        "100: %s" % (
                            sum(int(l.get("pops", 0)) for _i, l in lane),
                            sum(int(l.get("clip_runs", 0)) for _i, l in lane),
                            ", ".join("%s %s" % (i, l.get("score_out")) for i, l in loud)
                            or "none"),
            "req": "no gate: score is max step over median step, and a scuff, a roar and a "
                   "rat swarm are broadband by nature (the raw renders read 1588 median and "
                   "the accepted corpus runs to 219). The numbers that DO report the ears are "
                   "the ceiling and the clip runs, and those are gated above",
            "pass": True})
        lane_stats = {
            "rows": len(lane), "at_limit": len(at_limit),
            "max_gain_step_db": cap, "rounds_max": max(int(l.get("rounds", 0)) for _i, l in lane),
            "squeeze_rounds": sum(int(l.get("squeeze", 0)) for _i, l in lane),
            "distance_db_p50": pct([abs(float(l.get("distance_db", 99.0))) for _i, l in lane], 0.5),
            "distance_db_max": round(max(abs(float(l.get("distance_db", 99.0))) for _i, l in lane), 2),
            "peak_gain_db_p50": pct([float(l.get("peak_gain_db", 0.0)) for _i, l in lane], 0.5),
            "peak_gain_db_max": round(max(float(l.get("peak_gain_db", 0.0)) for _i, l in lane), 2),
            "crest_gain_db_p50": pct([float(l.get("crest_gain_db", 0.0)) for _i, l in lane], 0.5),
            "crest_gain_db_max": round(max(float(l.get("crest_gain_db", 0.0)) for _i, l in lane), 2),
            "gain_applied_db_p50": pct([float(l.get("gain_applied_db", 0.0)) for _i, l in lane], 0.5),
            "drc_out_db_p10": pct(drcs, 0.10), "drc_out_db_p50": pct(drcs, 0.50),
            "drc_min_win_s": wmin, "drc_rows_in_scope": len(drcs),
            "drc_out_db_all_p10": pct(drc_all, 0.10),
            "drc_ratio_min": rmin,
            "drc_ratio_p10": (round(pct([v for _i, v, _l in ratios], 0.10), 3)
                              if ratios else None),
            "drc_ratio_p50": (round(pct([v for _i, v, _l in ratios], 0.5), 3)
                              if ratios else None),
            "detail_spent": [i for i, _v, _l in spent],
            "loudness_purchase_max": [(i, v) for i, v in buys if v > buy],
            "attenuated_rows": sum(1 for _i, l in lane
                                   if float(l.get("attenuate_db", 0.0)) > 0.0),
            "ceiling_pulls": sum(1 for _i, l in lane
                                 if float(l.get("ceiling_pull_db", 0.0)) > 0.0),
            "peak_limited": [i for i, l in lane
                             if float(l.get("peak_dbfs", -200.0)) >= -1.15],
            "rows_refused": at_limit,
            "pops_repaired": sum(int(l.get("pops", 0)) for _i, l in lane),
            "clip_runs_repaired": sum(int(l.get("clip_runs", 0)) for _i, l in lane),
            "score_over_100": [i for i, l in loud]}

    os_vals = [r["measured"]["lufs"] for r in results
               if not r["loops"] and r["verdict"] != "FAIL" and "measured" in r]
    loop_vals = [r["measured"]["lufs"] for r in results
                 if r["loops"] and r["verdict"] != "FAIL" and "measured" in r]
    ladder_report = {
        "targets_used": ladder,
        "one_shot_lufs_span": ([round(min(os_vals), 2), round(max(os_vals), 2)]
                               if os_vals else None),
        "loop_lufs_span": ([round(min(loop_vals), 2), round(max(loop_vals), 2)]
                           if loop_vals else None),
        "one_shot_spread_db": (round(max(os_vals) - min(os_vals), 2) if os_vals else None),
        "mix_level": lane_stats}
    sm = [(r["id"], r["measured"].get("side_mid")) for r in results
          if r["loops"] and r["verdict"] != "FAIL" and "measured" in r]
    if sm:
        bad = [i for i, v in sm if not v or v < float(d["side_mid_min"])]
        set_checks.append({"name": "loops carry their room (side/mid)",
                           "measured": ", ".join("%s %s" % (i, v) for i, v in sm),
                           "req": "all >= %s" % d["side_mid_min"], "pass": not bad})
    # The ear over the whole set (P0.3c): every row analyzed on its contract file.
    # HARD rows are a set failure (clipping, over-ceiling true peak, click,
    # dropout, silence); SOFT rows are the listening list the owner hears, and
    # INFO rows are counted, never judged (27 of 112 accepted rows carry a
    # worst_step pointer because a sword hit IS a broadband transient).
    ears = []
    head_ears = {}
    for r in results:
        if "analysis_summary" in (r.get("measured") or {}):
            ears.append((r["id"], r["measured"]["analysis_summary"]))
    if ears:
        hardl = ["%s: %s" % (i, ",".join(s["hard"])) for i, s in ears if s["hard"]]
        softl = ["%s: %s" % (i, ",".join(s["soft"])) for i, s in ears if s["soft"]]
        set_checks.append({
            "name": "the ear hears no hard defect over the set",
            "measured": "%d rows analyzed, hard [%s], soft [%s], %d info pointers, true peak "
                        "max %s dBFS, sag min %s, tail slope min %s" % (
                            len(ears), "; ".join(hardl) or "none", "; ".join(softl) or "none",
                            sum(len(s["info"]) for _i, s in ears),
                            round(max(s["true_peak_dbfs"] for _i, s in ears), 2),
                            round(min(s["sag_db"] for _i, s in ears), 2),
                            round(min(s["tail_slope_db"] for _i, s in ears), 2)),
            "req": "no hard rows (a soft row is a finding to fix or ship, listed in the evidence)",
            "pass": not hardl})
        head_ears = {"rows": len(ears), "hard": hardl, "soft": softl}
    set_fail = [c["name"] for c in set_checks if not c["pass"]]

    n_fail = sum(1 for r in results if r["verdict"] != "PASS") + len(set_fail)
    head = {"spec": a.spec, "rows": len(results), "failed": n_fail,
            "wall_s": wall, "peak_vram_mib": sampler.peak_mib(),
            "nvidia_smi_samples": len(sampler.samples),
            "sample_hz": 1.0 / max(0.05, float(a.sample_hz)),
            "min_render_s": a.min_render, "render_mult": a.render_mult,
            "vram_free_mib_before": pre_free, "vram_free_mib_after_free": post_free,
            "free": free_msg, "out": a.out, "kinds": per_kind,
            "game_kinds_missing": missing, "spec_problems": problems,
            "set_gates": set_checks,
            "analysis": head_ears,
            "engine": spec["engine"], "contract": spec["contract"],
            "loudness_ladder": ladder_report}
    with open(ev_path, "w") as fh:
        json.dump({"head": head, "rows": results}, fh, indent=2, sort_keys=True)

    print("-" * 118, flush=True)
    for c in set_checks:
        print("%-42s %-58s %s  %s" % ("SET: " + c["name"], c["measured"], c["req"],
                                      "PASS" if c["pass"] else "FAIL"), flush=True)
    for r in results:
        if r["verdict"] != "PASS":
            print("FAIL %s: %s" % (r["id"], ", ".join(r["failures"])), flush=True)
    print("%d rows, %d failed, %s s, peak %s MiB, engine free: %s -> %s MiB"
          % (len(results), n_fail, wall, sampler.peak_mib(), pre_free, post_free), flush=True)
    print("evidence: %s" % ev_path, flush=True)
    print("ALL PASS" if n_fail == 0 else "FAILURES: %d" % n_fail, flush=True)
    return 0 if n_fail == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
