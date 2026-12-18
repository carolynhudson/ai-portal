# AUDIO FORGE - the sound factory on RainbowBlock (plan + contract)

Status: **P0.1, P0.2, P0.3, P0.3b, P0.3c, P0.4 (all lanes), P0.5, P0.6, P0.7
PASSED** (fetch, render budget, DSP kit: **507 measured gates, 0 failed, ~40
s**; the 35-row Guild Master set: 35/35 rows pass the gate law, per-kind
loudness spread 0.00-0.34 dB, all four ambience loops CLEAN; the door: 48 MCP
probes at 0 GPU and 55 with `--gpu`, 0 FAIL on :8097; the editing lane: 14
probes, 0 FAIL at 0 GPU seconds). Owner picks
recorded 2026-12-01; nothing is claimed until its phase's gate prints measured
values. This file is the lane map; the image forge's lane map lives in
`C:\forge\llama\BUILD.md`, same discipline.
Next: the voice lane (P1, the audition gate) - the 8 seed-0 colour decisions
landed 2026-12-15 (render round, kit `3a6ffd6`) and the arm B dose is
**P0.3f PASSED 2026-12-15** (0-GPU replay lane, see the bullet below), so the
node lane is clear until P1; P2 (the portal's MCP row - the JSON now ships in
`docs/MESH_AUDIO_FORGE.md`, the owner adds the config row) and P3 (meshd
audio cards; the portal-side card MAPPING + registry-row enumeration landed
2026-12-13, P4b). **The owner's elevation step is DONE 2026-12-13**: the elevated
`.\retire_prose.ps1` printed `task State=Disabled`, `firewall rule Enabled=False`
and the retire is verified durable (checked after: task Disabled, 0 listeners on
:8081, GPU 2163 MiB used / 8865 free, meshd `safe` free 9103). The one surviving
`llama-server.exe` on this box is the **router on :8082** (`--models-max 1`,
`-ngl 0`: zero GPU layers, `--sleep-idle-seconds 900`), and the router's
on-demand chat model (router id `Qwen3-30b-A3B-Instruct`) is what replaces the
retired :8081 prose server. The 2026-12-11
steps are **done** (task
`ai-forge-audio-mcp` registered, 8097 gated to `192.168.1.228`), and the kit is
merged into the portal repo as `mesh/nodes/windows-audio` (project home,
branch `audio-forge-home` - see P4 below).

## What it is

A ComfyUI-based audio forge with the same operating shape as the image forge on
this box: workflow contracts auto-discovered from `C:\forge\kit\workflows\*.json`,
one MCP door per forge, lease-aware supervisor, meshd service cards, idle law
(idle services return RAM and VRAM), inbound gated to the portal IP.

## Priority ladder (owner, 2026-12-01)

1. **P0 - make and edit game sounds.** One-shot SFX, seamless ambience loops,
   and an editing kit (level, filters, pitch/tempo, reverb, denoise, trim,
   extend, loop, format). This is the product; everything else is optional.
2. **P1 - voice lanes.** Offline sample factory for custom voices with emotive
   tags (not real-time). Owner picked: Chatterbox + Kokoro + ported DSP;
   plus MOSS-VoiceGenerator (voice DESIGN); plus Fish S2-Pro INT8 (best acting,
   research-only licence).
3. **P2 - durable trained voices.** GPT-SoVITS fine-tune on ~1 min of samples,
   trained on this GPU. Halo's own doc parks this as "best via the ComfyUI node
   box" (`voice-roleplay/docs/VOICE_DESIGN.md`). Documented, not built.

**Monster-language ambiance** (owner: not a goal, leave room): it is a free
rider on P1 - phoneme/pinyin/duration control (MOSS-TTS, IndexTTS) plus the
formant/pitch DSP lanes. No dedicated build.

## Consumer contract (the game)

`guild-master/docs/SFX_FORGE.md`: the game synthesises 9 placeholder SFX and
overrides them per kind from `res://assets/audio/<kind>.(ogg|wav|mp3)`.
Kinds: `step rustle combat spell loot die shout stairs ambient` - all
positional 3D except `ambient`, which must be a **seamless loop**. Style spine:
stone dungeon, torchlit, close, dry reverb, cozy low-fi, no music, no UI beeps.

Forge output contract (owner pick): **WAV 48 kHz mono 16-bit** for positional
SFX, **stereo WAV** for loops/ambience. No ffmpeg dependency (soundfile /
libsndfile writes WAV and Ogg Vorbis; MP3 needs an ffmpeg binary - not
installed, not needed by Godot).

The mint batch runs portal-side (`guild-master/tools/mint_sfx.py`); this node
supplies the contracts and the fetchable files.

## Lane map

| id | engine | weights | device | VRAM / RAM | speed | status |
|---|---|---|---|---|---|---|
| sfx-fast | Stable Audio 3 **small-sfx** (433M, SFX-trained, <=120 s) | 2.27 GB | CUDA (CPU-capable) | **measured 4660 MiB (6 s) / 4692 MiB (30 s)** | 30 s of audio in ~2 s wall | **P0.2 PASSED** |
| sfx-quality | Stable Audio 3 **medium** (1.4B, <=380 s) | 9.22 GB | CUDA | **measured 7022 MiB (30 s)** of 11264 - fits, ~4.2 GiB headroom | 30 s of audio in 5.2 s wall | **P0.2 PASSED, fits native** |
| sfx-moss | MOSS-SoundEffect **v2.0** (1.3B DiT flow-match, 48 kHz, <=30 s, Apache-2.0) | ~11 GB bf16 / ~5.5 GB int8 | CUDA, **isolated py3.12 venv**, CLI subprocess | int8 est 6-8 GB | PENDING | P1 |
| text-enc | t5gemma_b_b_ul2 (all SA3) | 1.19 GB | CUDA | shared | - | P0 |
| reprompt | qwen3.5_2b_bf16 (SA3 reprompt only) | ~4 GB | CUDA | - | - | SKIPPED: contracts supply prompts |
| voice-clone | Chatterbox Multilingual V3 / Turbo (500M / 350M, MIT, clone ~5 s, `[laugh] [whisper]` tags) | ~3.2 GB | CUDA (cu124 torch) / CPU | measured fits (2080 Ti, 8.4 GiB free at voice time) | **measured: 13-word line in 3.4-4.4 s wall CUDA / 20.6 s CPU (generate only)** | **P1 LIVE** (4/4 audition PASS: clones + [whisper] + [laugh]; clone reference can be any clean line, e.g. a kokoro render) |
| voice-bulk | Kokoro-82M (Apache-2.0, 54 voices, 24 kHz) | 0.33 GB | CPU (onnxruntime) | ~1 GB | **measured RTF ~0.12: 5.5 s line in 0.65 s wall** | **P1 LIVE** (6 voices rendered; per-voice bin = (510,1,256) style table, raw flat array fails rank) |
| voice-design | MOSS-VoiceGenerator (1.7B, Apache-2.0, text -> timbre+emotion, NO reference) | 4.3 GB (landed, audited) | CUDA (torch 2.9.1+cu128, SDPA - flash-attn wants sm_80+) | fits: 1.7B bf16 in the 8.4 GiB voice-time budget | **measured 29 s wall / ~6 s line (RTF ~4.9)** on the 2080 Ti (3.4 it/s, Turing SDPA bf16; Halo 8060S was 2.8 s/audio-s) | **P1 LIVE** (3/3 judged PASS, one via tail-fade dose; free-text DESIGN: tavern keeper, old blacksmith, court schemer) |
| voice-acting | Fish S2-Pro INT8 (4B+0.4B, Imagilux int8 5.1 GB; **research licence, non-commercial**) | 5.1 GB | CUDA (CPU also) | est 6-8 GB (vendor floor 24 GB bf16) | Halo CPU RTF ~30 | P1 private lanes |
| dsp | `kit\audio\kit.py` - deterministic CPU kit + analysis surface (42 ops, 46 metric gates) | 0 | CPU | ~0 | verifier: 368 gates in 25.5 s | **P0.3, P0.3b, P0.3c PASSED** |
| gates | faster-whisper small int8 (recall, avg_logprob) + cpp/hfn/floor metrics | ~0.5 GB | CPU | ~2 GB | 5.5 s line judged in ~4 s wall (batched) | **P1 LIVE** - CT2 batch law: raw whisper input MUST be 1-D float32 ((1,n) dies 'MatMul batch'; measured 2026-12-16); pins fw 1.1.1 + ct2 4.6.0 |

VRAM law on this box (inherited): 11264 MiB total, ~3.3 GiB already committed
by the desktop at idle. One GPU engine resident at a time; ComfyUI keeps
`--disable-smart-memory --preview-method none` and the door POSTs `/free` after
every job; a meshd VRAM lease cuts the idle timer, so router work and renders
stay exclusive. Voice engines are **started per job and stopped after** - never
resident, never idle-wheels.

## Model rows

`C:\forge\kit\audio_files.json` (same row schema as `model_files.json`: public
Comfy-Org HF repos, anonymous download, `dest` when the repo path is not the
typed folder; verify + fetch must resolve rows with the identical rule - the
typed-folder/`dest` law from bench #46). Sizes read from the HF tree API
2026-12-01, not from blog posts.

Voice-model weights (P1) live under `C:\forge\voice\models`, copied from Halo
over SFTP where Halo already paid for them (s2-pro 11 GB, MOSS-TTS-Realtime
4.4 GB, CosyVoice2 5.8 GB) - their own manifest, `voice_files.json`, comes with
the P1 phase.

## The DSP kit (`kit\audio\kit.py`) - **P0.3, P0.3b, P0.3c, P0.3d PASSED: 413 measured gates, 0 failed, 29.9 s**

One module, pure numpy/scipy/soundfile: no torch, no ffmpeg, no GPU, so it runs
door-side for free. `OPS` (51 ops, 40 of them `SR_OPS` signature `(x, sr, ...)`)
+ `GEN_OPS` (6 procedural foley generators: thump, whoosh, noise sweep, sparkle,
rain, fire, footsteps, ...), `MULTI_OPS` (mix/duck), `QUERIES` (17 - the metric
suite the door returns), `STYLES` (18 named chains), `ROOMS` (7 physics rooms,
15 `MATERIALS`), `AUTOMAP` (10 automation levers), a CLI (`ops styles report
chain gen mix rooms room automation`), and `_check_registries()` at import: a
registry/signature drift is a loud import error, never a silent one. Determinism
is a contract: the same input + the same params give a byte-identical file
(sha256-gated).

Ported from the voice-roleplay lane (Halo, measured there, pure numpy/scipy/
soundfile - no torchaudio.load per memory 263, no ffmpeg):

* hygiene: `speech_mask` (relative frame-energy VAD, works on whisper),
  `vad_trim` (80 ms pads, gaps compressed to 0.30 s), `denoise` (soft gate to
  6 %, 20 ms ramps), `floor_db`, `zcr`.
* prosody: `VoiceFX` - phase vocoder stretch + fractional-index resampler
  (pitch/tempo decoupled) + RBJ high-shelf tilt + RBJ peak EQ (chest), with the
  **measured ceilings**: pitch +/-3 st, rate 0.8-1.25, tilt -12..+6 dB,
  chest -9..0 dB.
* metrics/gates: `cpp` (cepstral peak prominence - the metallic-smearing
  probe), `hfn` (4-10 kHz flatness), `band_ratio` (chest 100-250 Hz), whisper
  word-recall (>=60 % PASS) + duration-weighted `avg_logprob`, floor gate,
  ZCR drone gate (speech 0.04-0.12, drone 0.26, gate 0.18).
* build QC (voice_factory): 24 kHz mono, trim, peak 0.7, drop run-ons >12 s,
  near-silent (peak <0.12), speaker-drift (spectral-envelope cosine <0.85),
  cap 22 s of speech (Pocket's 30 s one-speaker conditioning window).

Added for game SFX: fades (linear/equal-power), normalize to peak dBFS and to
loudness target (LUFS, BS.1770), reverse, batch pitch/tempo, 3-band EQ +
highpass/lowpass/peaking EQ, reverb (Schroeder + convolution with a procedural
IR), delay/echo taps, distortion (tanh/fuzz/fold/fold-back/crush), bitcrush +
decimate (the pixel-art lever), noise gate + gate/compressor in one pass,
denoise, vad_trim, chorus, autotune, **loop-point search + crossfade close +
crossfade extend** (autocorrelation - the seamless-loop requirement), trim/crop/
trim-to-onset, layer mix with ducking, stereo width/pan, resample (soxr, scipy
fallback), and format write (WAV 48 kHz mono 16-bit / stereo loop, FLAC, OGG).
`GEN_OPS` is the honest list, not a wish list: `synth_thump`, `synth_click`,
`synth_noise_sweep`, `synth_sparkle`, `silence`, `room_ir` - building blocks for
foley scaffolds (an onset to test a gate against, an IR, a bed to duck under).
Real footsteps, rain, fire come from the SA3 prompt lanes, not from a generator.

### The owner's DSP wishlist, and what the verifier measured

| ask | op | measured (this box, 48 kHz) |
|---|---|---|
| echo | `delay` | echo at time_s to the sample, at the asked level: -19.58 dB at 0.25 s, 2nd tap 15 dB down |
| reverb | `reverb_schroeder`, `reverb_conv` | RT60 measured off an impulse: 0.25/0.50/0.80 s asked -> 0.230/0.430/0.740 s; convolution tail bit-identical twice |
| compression with adjustable gating | `dynamics`, `compress`, `gate` | gate closes on a 0.6 s gap: floor -72.6 -> -80.8 dBFS, deep gap -72.7 -> -87.6 (a soft expander, not a mute); compressor: loud pass -11.5 -> -18.9 dBFS, transient crest 16.4 -> 9.1 dB with the peak held to 0.1 dB |
| auto-tune-like pitch shifting | `pitch_shift`, `autotune`, `rate_change`, `time_stretch` | +/-2, +3, -5 st land within 0.2 st, length x 1.0000; a 40-cent detune is 74 % removed at strength 1.0, 0 % at strength 0 |
| distortion | `distort`, `bitcrush`, `decimate` | HF +80..+104 dB, peak <= 0 dBFS, all finite; bitcrush 4 bits: HF +107 dB, cpp 12.7 -> 24.6, and digital silence stays exactly silent (no dither); decimate dulls HF only -2.5 dB, the rest returns as aliasing (that is the sound) |
| chorus | `chorus` | pitch +0.00 st, length 1.0000, LUFS +0.8 dB |
| controlled mixing | `mix_layers`, `duck`, `pan`, `stereo_width` | in-phase sum +6.02 dB; duck -4.5 dB under a side at -16 dBFS, -7.8 dB under a louder side, +0.00 dB outside the side |
| dampening / muffling | `muffle`, `lowpass`, `shelf_high`, `eq3` | HF 0 m -66.5 -> 3 m -179.8 dB (9 m is at the noise floor), LUFS -19.4 / -47.0 / -59.1 at 0/3/9 m, `pre_delay` puts the onset at 18.0 ms |
| "sounds/voices that feel like they belong" | `STYLES` + `apply_style` | one style = one loudness (spread 0.00 dB over 3 sources) and it **removes** spread: HF tilt 116.6 -> 14.1 dB, centroid 2551 -> 419 Hz. Cohesion is measured as the spread a style removes, not asserted |

### The room presets (`ROOMS`, `room_ir`, `apply_room`) - rows of physics, not plug-in numbers

The owner asked for pre-defined "rooms": the kinds of places sounds happen in
Guild Master. A room is **not** a reverb preset name - it is a geometry, a list
of surfaces with published octave-band absorption coefficients (`MATERIALS`,
15 rows), and a frequency-dependent RT60. The IR is built from those rows:

* **tail**: per-band RT60 -> per-band decay, Sabine cross-check
  `0.161V/(A + 4mV)` with `A = sum(alpha*area)` and the ISO 9613-1 air-
  absorption term `m` at the room's own temperature/humidity. The gate asserts
  Sabine >= the preset (Sabine is the sealed, empty, diffuse-field number, so a
  real room is always shorter: cave 9.22 s Sabine vs 2.80 s preset, hallway 1.57
  vs 0.75 - a corridor is a duct, not a diffuse field, and the note says so).
* **early reflections**: taps at the room's own geometry, `t = 2d/c`
  (`C_SOUND_MS = 343.0`), each lowpassed by its own `er_hf_fc`.
* **energy law**: direct tap 1.0, ER train `10^(er_level_db/10)`, tail
  `10^(reverb_level_db/10)`. The tap dB is a pattern, not a level, so
  convolution is level-preserving; the three fractions must account for the IR
  (gate: sum within 0.02 of 1.000 - measured 1.000 in all 7 rooms).
* **width**: RoomVerb's Stereo Width (0-180 deg of L/R decorrelation). Measured
  side/mid spans 0.055 (room_small, width 95) to 0.847 (cave, width 170), so
  the rooms are audibly different sizes, not the same tail at different gains.

| room | geometry | RT60 lo/mid/hi (asked) | mid measured (ratio) | HF/LF tail | first ER (asked -> measured) | side/mid |
|---|---|---|---|---|---|---|
| `hallway` | 6.0x2.2x2.8 m rough stone, one open door (37 m3) | 0.95/0.75/0.45 | 0.87 s (1.16) | 0.60 | 4+6.4 = 10.4 ms -> 10.4 | 0.221 |
| `room_small` | 4x4x3 m cellar, stone, wood floor, door (48 m3) | 0.55/0.42/0.28 | 0.51 s (1.21) | 0.62 | 3+8.75 = 11.75 -> 11.8 | 0.055 |
| `room_large` | 18x12x7 m great hall, stone, timber roof (1512 m3) | 2.20/1.80/1.10 | 1.83 s (1.02) | 0.76 | 12+35 = 47 -> 47.0 | 0.489 |
| `tavern` | 12x8x4 m, stone, wood, drapery, crowd (384 m3) | 0.85/0.65/0.40 | 0.72 s (1.11) | 0.66 | 8+20 = 28 -> 28.0 | 0.248 |
| `cave` | 25x18x6 m wet rock, sealed (2700 m3) | 3.50/2.80/1.60 | 2.90 s (1.04) | 0.74 | 15+45 = 60 -> 60.0 | 0.847 |
| `forest` | exterior: no enclosure, soft ground, cold damp air | none, on purpose | 0.27 s, incomplete | n/a | 25 -> 25.0 | 0.108 |
| `lab` | 10x10x8 m ritual chamber, domed (800 m3) | 1.70/1.35/0.80 | 1.39 s (1.03) | 0.68 | 10+29 = 39 -> 39.0 | 0.406 |

Every room also carries `wet` (the default send), `lufs` (its loudness target),
`eq` (a 3-band trim: the lab's +2.5 dB low shelf stands in for the 60-120 Hz
axial modes that make a chamber feel sacred), and `air` (its own temperature/
humidity for the air-absorption law). The whole IR reads 0.53-0.71x of the
room's own size **because RT60 is measured on the tail** - the direct tap and
the ER window are stripped before the decay is read (the law that cost the
first 13 calibration failures).

`forest` asserts a negative: outdoors has **no** tail (volume 0 = no preset
tail, rt60 0.27 s and `complete=False`). Outdoors is an AIR problem: the ISO
9613-1 lane reproduces the published absorption table to within 1 % (14 rows),
shows the dry-air N2 peak (5 % RH 26.5 dB/km vs 50 % 4.7 dB/km), gives 1/r
spreading at 6.17-7.30 dB per doubling, walks the centroid 9105 / 7273 / 3885 Hz
over 1/10/100 m, and stays finite and near-silent at kilometres (peak -88 dBFS).

Knob names mirror Audiokinetic RoomVerb (`pre_delay_ms`, `er_level_db`,
`reverb_level_db`, `width`) so a Wwise-aware designer reads the row immediately.
The door can also send a room as **a row of numbers** (custom room) - gated.

### The `automation` lane - deterministic keyframes on one lever

The owner's ask, in their words: "a filter that lets you pass a sound file and a
percentage time series of values that are transitioned between to perform an
operation on the sound ... most common use ... a fade in at the beginning and/or
a fade out at the end ... I don't have a good descriptive name for this
function." It is called **`automation`** (owner named the slot, this node named
the function). It is one op, registered in `OPS`/`SR_OPS`/`QUERIES`, so the
door, the CLI, and a chain all call it the same way, and
`automation_curve` previews the lane as JSON **without rendering audio** (18
keys, and its curve mean equals the render's curve).

The design law: keyframes over time -> **one value per sample** -> drives **one
lever**. Three engines, chosen by what the lever can physically interpolate:

| lever | 0 % .. 100 % (`AUTOMAP`) | engine | measured |
|---|---|---|---|
| `gain` | 0 .. 1.0 | sample multiply | fade at `equal_power` is **bit-identical** to `kit.fade` (4 in/out pairs) |
| `gain_db` | -60 .. +12 dB | sample multiply | `clamp` bounds the series exactly: start = src + 20log10(0.3) |
| `pan` | -1 .. +1 | per-sample equal-power pan | 75 % == `kit.pan(+0.5)` bit-exact; mono in -> 2 ch at -3.01 dB; L/R +28.8 / -35.0 / +28.9 dB at 0/50/100 % |
| `width` | 0 .. 2 | per-sample side scale (stereo only) | side/mid 0.996 -> 0.0000 at 0 % (mono), 3.98x at 100 % |
| `fc` | 60 Hz .. 16 kHz, **log** | one 4th-order lowpass per frame, coefficients follow the curve | centroid 8042 / 924 / 304 / 96 / 35 Hz at 100/60/40/20/0 %; 4-10 kHz -66.9 -> -180.0 dB |
| `hpf` | 60 Hz .. 16 kHz, log | same, highpass | 100 %: 100-300 Hz at -180 dB floor, HF within 40 dB of open |
| `tilt_db` | -24 .. +12 dB | RBJ high shelf per frame | 10-16 kHz moves +36 dB (33..39), LF flat within 1 dB, monotone through the file (+6 dB/quarter) |
| `wet` (with `op=`) | 0 .. 1 | dry/wet crossfade of **one** full-strength render | 100 % is **bit-identical** to `kit.distort(drive=8)`; a room name rides as the send of one render (len 96000 in/out, cpp x0.990) |
| `pitch_st` | -12 .. +12 st | WSOLA head + variable-stride read-out | pitch at **output** sample j = `2^(st[j]/12)`, residual <= 0.45 st over a -5..+5 sweep |
| `rate` | 0.5 .. 2.0 | same lane, read-out side | 100 %: len 0.5000, f0 +12.01 st; 50 %: len 0.8000, +3.88 st; sweep residual <= 0.70 st |

Laws the lane encodes:

* **Percent law** (the door's idiom): values are 0..100, 100 = the top of the
  lever's range, 0 = that lever's own **off** value (gain 0, gain_db -60, fc
  60 Hz, wet 0, pan centre, tilt -24 dB), and `time_unit="fraction"` at 0.5 is
  bit-exact to `times="0,0.5,1"`. A `times` series that runs past 1.5 reads as
  percent (0,50,100 = 0,.5,1) - the sniff, gated.
* **Log levers** (`fc`, `hpf`) map the percentage onto the LOG of the range:
  16000/1713/560/183/60 Hz at 100/60/40/20/0 %. A linear cutoff sweep spends
  the whole curve in the top octaves and does nothing audible for half its
  length.
* **Keyframes come in six forms** (values+times as fraction/s/ms, flat pairs
  `t0,v0,t1,v1`, nested pairs) and all six are **bit-identical** to each other.
  A curve that ends early **holds** its last value (it does not restart); two
  keyframes at one instant - the later wins; one value holds the whole file
  (`values=50` is a constant half level); an evenly spaced grid ends **at** the
  file's end (the percent-sniff bug that shipped a fade that never arrived).
* **Fades ride from the lever's floor to its neutral** (`AUTO_NEUTRAL`), so a
  plain `fade_in_s` on `gain` goes 0 -> 1.0, on `gain_db` -> 0 dB (not +12 dB,
  the top of that range), on `fc` 60 Hz -> open. Shapes are measurably ordered:
  ease_in 0.065 < smooth 0.110 < linear 0.214 < equal_power 0.268 < ease_out
  0.306 (mean level of a 100 ms fade-in). Fade length arriving as JSON **text**
  is the same lane (the door sends strings).
* **Clamp and fade are two separate laws**: `clamp` bounds the value series,
  the fade envelope multiplies it, so a clamped **and** faded lane still starts
  silent (start -33.7 dB vs -64.7 dB). Two gates, not one.
* **A lever that needs a NEW RENDER per value** (distortion drive, reverb size,
  bit depth, a room name) cannot be interpolated - that is physics, not a
  missing feature. Drive those with `param="wet"` + `op=`: the curve rides the
  SEND of one full-strength render, and the render is read back onto the
  input's timeline (a shape-changing op keeps the input's length).
* **Cost**: the worst lever (hpf) on 2 s of audio is **0.111 s** - cheap enough
  for the door to preview on every request (gate: <= 0.5 s).
* **13 refusals, each by name**: unknown lever, empty series, times/values
  mismatch, unknown curve, `hi` below `lo`, a log range floored at 0, a fade on
  a pitch/rate lever (no level to fade), `width` on mono, `wet` with no `op=`,
  an unregistered `op=`. A string-typed fade length is **coerced, not refused**.
* All 10 levers are **byte-identical twice** (no RNG in the lane), and
  `apply_op` with all-string JSON params (the door path) is the same lane.

### The game set (P0.3b) - `audio\gm_sfx.json` + `audio\gm_set.py`, 35 rows on the GPU

The owner's test, as asked: adventurers walking in a dungeon, a sword hitting a
monster and missing, magic missile / heal / fireball being cast, adventurers
getting hit, monsters hit by weapons and spells - "goblins and trolls are the
most common". The spec is 35 rows over the 9 game kinds:

| kind | rows | LUFS target | measured spread (gate: <= 1.0 dB) |
|---|---|---|---|
| `step` | 4 (walk, run, sneak, walk_pair) | -17.00 | 0.34 dB |
| `rustle` | 2 (rats, goblin_idle) | -21.00 | 0.00 dB |
| `combat` | 6 (sword hit/miss/clash/block, mon_small/large_hit_weapon) | -15.00 | 0.28 dB |
| `spell` | 7 (missile cast/impact, heal, fireball cast/impact, mon hit by spell x2) | -16.00 | 0.11 dB |
| `shout` | 7 (adv hurt light/heavy, goblin attack/hurt, troll idle/attack/hurt) | -15.00 | 0.03 dB |
| `die` | 3 (goblin_die, troll_die, die_armor) | -16.00 | 0.04 dB |
| `loot` | 1 (chest) | -18.00 | single row |
| `stairs` | 1 (stone) | -19.00 | single row |
| `ambient` | 4 (dungeon, cave, tavern, forest - seamless stereo loops) | -22.00 | 0.00 dB |

`gm_set.py` renders each row through the SA3 small-sfx graph, applies the row's
`style`/`room`, runs the kit's close for loop rows, writes the contract file
(48 kHz PCM_16, mono positional / stereo loops) to
`C:\forge\ComfyUI\output\gm_sfx\`, and gates every row. **Run #4: 35 rows, 0
failed, 54.2 s wall, peak 4127 MiB, engine free 10062.9 -> 10062.5 MiB, ALL
PASS** (`gm_full4.json`). Every row reports LUFS, true peak, centroid, attack
and the ear's verdict; the set gates are the loudness ladder, the room law and
the set-wide analysis. Run:
`C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\gm_set.py --evidence <path>`.

Laws this phase paid for (each was a FAIL on a real render, not a hypothesis):

* **Loudness is a ladder, not a number.** `lufs_by_kind` puts combat/shout at
  -15, spell/die -16, step -17, loot -18, stairs -19, rustle -21, ambient -22,
  so a footstep never fights a scream in the mix. `loudness_match` lands ON the
  target with ONE global gain, so it cannot repair a level *step* (a ratio) -
  seams are fixed at the source, not by the loudness op.
* **The attack law** (`kit.start_ms` <= 250 ms): the first frame within
  `attack_dyn_db` (30 dB) of the loudest frame. A flux onset detector cannot see
  a clip that starts at full blast, so "the attack is at the front" was an
  unmeasured claim until this. Measured on the set: 0 ms on every one-shot,
  40/10 ms on two loops.
* **The crop-length law is a ROW knob.** The pair score *rewards* a short crop
  that closes quietly, so a 14 s bed would ship as a 0.5 s thump. `loop_min_s_frac`
  0.5 says a 14 s bed may only crop to >= 7 s (measured: min_s 1.0 picks a 1.0 s
  crop at score 0.193; min_s 4.0 picks the 7.56 s bed at 0.421).
* **The bed law.** Loops get `kit.level_flatten` before closing: one slow gain
  curve, both channels, the SAME gain at head and tail (edge delta measured
  0.0 dB), window 2.0 s, clamp +/-12 dB. The law on the FINAL file is
  `sag_db > -6.0`, and the op's own report must satisfy |sag_out| < |sag_in|.
* **`chk`'s argument order is a gate law.** The runner's inner `chk(name, value,
  ok, req)` had two call sites passing the condition in the value slot: five
  gates were alive, printed PASS, and tested nothing. `chk` now raises
  `TypeError` on a str/bytes/list/tuple/dict condition.

### The eyes and ears (P0.3c) - the analysis surface, 46 gates

The owner's ask: loudness, spectrum, and noise/pop/clipping measurement "as a
source of truth when altering a file". The answer is a metric suite in the kit,
door-callable through `QUERIES` and the CLI, with **`analyze` (one verdict) and
`compare` (before/after) as the two entry points** - `compare` is what every
P0.4 editing op will gate with.

* **Loudness**: `lufs` (BS.1770), `lufs_series`/`lufs_profile` - momentary
  `lufs_mom_min/max/std`, `lra_db`, `sag_db` (the loudness curve's slope: a loop
  pumping once per cycle, a bed fading out), and `start_ms` (the attack law).
* **Spectrum**: `band_profile` (6 bands sub 20-60 / low 60-180 / lowmid
  180-500 / mid 500-1.5k / upper 1.5-4k / high 4-12k, each with dB and energy
  fraction), centroid, rolloff85, tilt, flatness, `chest_ratio_100_250`,
  `hf_db_4_10k`, `cpp` and `hfn` (the voice-era metallic/hiss probes, reused
  here as "does this edit make it metal"), `band_series` (drift over time),
  `band_wrap_db` (the **spectral** wrap step at a loop join: a click the level
  meter cannot see).
* **Pop / click / clip**: `step_stats` (worst sample step vs the file's own
  median, z-score, `slew`), `clip_stats` (clipped sample runs), `zero_runs`,
  `dc_offset`, `true_peak_dbfs` (interpolated, so an inter-sample peak over the
  ceiling is caught, not just the sample peak).
* **Shape**: `decay_db`, `tail_slope_db`, `end_level_db` (a render cut off
  mid-tail), `floor_db`, `zcr`, `hum_db` (mains hum).
* **Looping**: `loop_lags` (the period ladder the closer reads, with each lag's
  correlation) - the editor's view of "will this loop, and where".
* **`defects`** turns the numbers into findings with a severity and a fix
  string: hard = FAIL, soft = WATCH (listen here), info = a pointer.

The thresholds are **calibrated on the accepted corpus, not invented**: 112
accepted game rows read 0 hard and 0 soft (27 `worst_step` info pointers; max
true peak -0.48 dBFS, max dc 0.077, max wrap step 18.44 dB, min sag -37.56, min
tail slope -15.4). Every detector is gated on **both sides** - fires on an
injected defect, silent on accepted material. Four laws came out of that:

* **The click gate is a RATIO, not a dB floor.** `loop_step_db` measures
  *brightness*: a natural 1 kHz step is sqrt(2)\*2\*pi\*f_c/sr, i.e. -14.6 dB,
  so any dB floor is a treble filter. The gate is `join_slope` (wrap step over
  the file's own worst sample step) <= 2.0.
* **The click law needs two arms** - `(score >= 300 AND slew >= 1.9) OR
  (z >= 200 AND slew >= 0.6 AND max >= 0.2)` - because a one-sample spike
  inflates its OWN slew denominator (a 0.9 spike on a tone: z 222, slew 0.774)
  and a designed burst saturates the score while slew sits at 0.405.
* **The hum window is itself the calibration.** 16384-point windows: the
  shipped thresholds (excess >= 12 dB AND gap <= -20 dB) fire on a 40 Hz bed +
  50 Hz spur and on **0 of 112** rows; at 65536 the same thresholds reach -40 dB
  on noise but fire on 2 voiced rows (goblin_attack 100 Hz, goblin_die 180 Hz) -
  that is the voice's own pitch, so the coarse window ships.
* **The truncated-tail law** (`end_dbfs > -30` while `tail_slope_db <= -8`)
  found 2 *genuine* defects in accepted audio (step_walk_pair slope -15.4,
  troll_hurt -11.0). They were reported, not tuned away - and run #4's renders
  end at -35.81 and -33.93 dBFS, so the rows are now clean.

### The loudness and repair lane (P0.3d) - **the owner's ears, PASSED: 413 gates, 0 failed**

The ear verdict on the first full set (2026-12-08): *the best sounds as close
but needs refinement*; good `amb_cave`, `amb_dungeon`, the goblin and troll
voices; the **adv** series and the **forest + tavern** beds need work; and
"some of the base files (without the digits) had significant overamplification
clipping crackles". The ask was exact: *an option to handle the amplification
... a loudness algorithm and a normalization function that measures the audio
stream and attempts to make it the ideal volume for mixing and detail ...
easier to make some sounds louder without as much amplification*. That is
`kit.mix_level`, and the audit that set its defaults is `temp/ears29.txt`, the
sweep `temp/ears31.txt`/`ears32.txt`, the chain replay `ears33..ears36.txt`.

* **The cause, measured**: the engine's raw renders sit at **-43.7 .. -18.5
  LUFS**, so a plain normalize applied **+10.0 dB median, +27.7 dB max** (13 of
  35 rows over +12) and raised the engine's own pops with everything else.
  So **repair precedes amplification**: `declick` (three tests - robust sigma
  against neighbour interpolation, `min_level`, and a slew rate over 0.6, only
  over runs of <= `max_pop_s`) then `declip` (a capped de-rail: the arch is
  capped at level x 10^(headroom_db/20), no invented peaks), and only then gain.
  A pop on the rail steals loudness: `sword_hit_monster` unrepaired lands
  **-21.85 LUFS with its peak pinned at -7.73 dBFS**, repaired it reaches
  **-15.16 at -0.90**.
* **The lane**: repair -> gain in capped steps (`max_gain_step_db` 12.0, so a
  row that cannot buy loudness with peak room must buy it with **crest**) ->
  **squeeze only when the ceiling refuses** (compressing every round is an
  equilibrium *under* target: a real set stalled at -25.06/-25.59/-25.75 against
  a -16.0 target) -> final `declick` -> a small gain fix. The accounting is
  exact and gated: `lufs_out - lufs_repaired == peak_gain_db + crest_gain_db`
  (residual <= 0.01 dB over 35 rows), so a row that needs +20 dB of peak gain is
  a **render** finding, never a gain knob.
* **The ceiling is a promise, not a loop condition**, and **the rung runs both
  ways**. Three rows arrive from the room convolution at -0.05 dBFS, need no
  gain round, and shipped a hard `true_peak_over`; `amb_dungeon` took no round,
  landed **4.31 dB over** its -22.0 rung, and put the ambient spread at 4.42 dB
  against a 1.0 gate. So the lane tail pulls the peak to the ceiling
  (`ceiling_pull_db`) and pulls a hot row down to its rung (`attenuate_db`) -
  attenuation is pure gain (scale-invariant, spends no detail, adds no
  discontinuity) so it is **not capped**: the cap is a law about amplification.
* **The ladder** (per kind, gated to 1.0 dB of spread): combat/shout -15, spell
  and die -16, step -17, loot -18, stairs -19, rustle -21, ambient -22, with the
  peak ceiling -0.9 dBFS. The **crest-law waiver** is part of the law: a row
  whose peak sits at the ceiling and still cannot reach its rung is a RENDER
  finding, printed as `WATCH`, never a silent pass and never a hotter gain.
  Measured run #6: 5 rows peak-limited (`sword_hit_monster`, `fireball_impact`,
  `mon_large_hit_weapon`, `mon_large_hit_spell`, `stairs_stone`).
* **The anti-brick law is a RATIO, and the window is part of the number.**
  `drc` is the asset's short-term RMS p10-p90, and `kit.drc` shrinks its window
  to `len/3.5` (floor 64 ms), so a 0.5 s footstep is measured on ~64 ms windows
  and 35 of 35 rows report `n >= 8`: **window LENGTH, not window count, scopes
  honesty** (`drc_min_win_s` 0.35). A p10 FLOOR of 3.0 dB over every row measured
  1.49 and failed material that is steady **by design** (a sword ring, a
  sustained troll growl). So the hard gate is `drc_out/drc_in >= 0.025` (the
  corpus min is 0.046, p10 0.105 - it fires on a collapse, not on a ring) and
  the p10 floor is a printed **WATCH** aspiration.
* **`score` is never a verdict** - it is max step / median step, and
  compression **raises** it legitimately. The gated number is `score_repaired`
  (the repair stage); the final file's crackle is judged by the hard-defect
  sheet, where the ears are.
* **`amb_forest`, measured to its knobs** (`temp/ears35.txt`): the bed renders
  at **-49.6 LUFS / -37.1 dBFS peak with 16.62 dB of short-term range**, and its
  swells are FASTER than the flatten's 2.0 s window (the flatten's own sag read
  -2.01 at that window), so the closed loop pumped **-20.69 dB** (lra 9.64 -
  the `sagging` defect the ears heard) and the search, finding nothing at the
  0.4 floor, fell back to the WHOLE clip (corr -1.0: no period at all). The row
  now carries `level_window_s` 0.5, `level_hop_s` 0.1, `level_max_gain_db` 18.0,
  `loop_corr_min` 0.35: a real **14.4893 s period** at corr 0.371, seam -0.10 dB,
  final sag **-2.63 dB**, lra **0.10**.
* **The three prompts the ears rejected are rewritten voice-first** (the
  `adv_hurt` pair is now a *vocal grunt*, per "more of a vocal utterance or
  grunt sound"; the tavern bed asks for layered murmuring plus moving, drinking
  and eating; the forest bed asks for steady texture with no events), and
  `gm_sfx.json` carries the lane knobs and a `defaults.level_law` record.
* **Proof**: `verify_dsp.py` **413 gates, 0 failed**; the set on the GPU (run
  #6, seed 12345, 87.1 s, peak 10635 MiB) **35 rows, 0 failed, ALL PASS** -
  per-kind spread 0.0-0.30 dB, 0 rows refused, peaks -0.90 sample / -0.56 true,
  0 hard and 0 soft defects, accounting residual 0.01 dB.
* **The worklists the lane prints** (this is what the model/seed A/B works
  down): loudness purchase over 15 dB - `missile_cast` 26.69, `amb_forest`
  25.10, `step_sneak` 19.04, `sword_miss_whoosh` 16.83; peak-limited rows (the
  five above); detail spent under 0.25 of the asset's own range - `sword_block`
  0.05, `sword_miss_whoosh` 0.07, `troll_die` 0.10, `missile_impact` 0.11,
  `goblin_hurt` 0.12.

### The layer lane, the band laws and the model/chain A/B (P0.3e) - **470 gates, 0 failed; the beds pass on arm A**

The owner's ear verdict of 2026-12-09 is the spec of this phase, quoted in the
rows' `note` fields: `adv_hurt` *"sounds like an angry animal rather than a
person ... a starting sickening crunch mixed with an errghh with maybe a 0.5 sec
delay"*; `amb_forest` *"too much like a cicada invasion ... light wind through
tree branches and only an occasional bird at random intervals"*; `amb_tavern`
*"sounds like kids playing with musical instruments ... people indiscernibly
talking (the indiscernible part is important), room effect systems, source far
away, a little chorus, layered with different vocalizations"*; *"I still don't
quite hear steps ... stairs_stone is great"*; the sword *"needs more of a sharp
but dampened clang"*, the shield *"similar with a short wood thunk"*,
hit-monster *"skip the monster sound, dampened clang mixed with a thwack"*.

The lane is `gm_set.render_layers` / `prep_layer` / `place_layer` /
`reference_bed` / `style` + `kit.mix_layers_at` / `kit.match_takes` /
`kit.band_profile`, and the A/B is `audio\gm_ab.py` (arms A/C/B in `gm_ab.json`,
16 rows, evidence JSON in `C:\forge\logs\gm_ab-<stamp>.json`, audition + best WAVs
under `C:\forge\ComfyUI\output\gm_ab\`). The laws it wrote down, each cited:

* **REFERENCE FIRST.** A take goes on ONE loudness reference before the
  recipe's `gain_db` (`kit.match_takes`: ref -30 LUFS, plain gain, 24 dB cap,
  `take_ref_lufs: false` opts out), and the bed is referenced too
  (`reference_bed`), because a take at -43 LUFS and a take at -18 LUFS under one
  set of recipe gains is not a mix. A take over the cap is refused: *"a take
  this quiet is a failed render, and the answer is a louder generation, never a
  hotter gain"*.
* **THE REFERENCE RUNS BEFORE THE PLACEMENT** (`gm_set.place_layer`). The
  tavern's murmur_a arrived at -31.83 LUFS, the layer's 5.2 kHz lowpass and 8 m
  of ISO 9613-1 air spent ~28 dB, and the reference - asked to put the source
  back - demanded +30.28 dB and the row died on its own `distance_m`. Gated: the
  same source needs +15.04 dB referenced shaped, +33.21 dB referenced placed.
  A take-reference cap is a law about GENERATION; `distance_m` is the recipe
  placing the source. Consequence: `reference_bed` rides the ROW's knobs
  (`take_reference`), and a -64.11 LUFS bed that the defaults' 24 cap refuses is
  accepted at +34.11 dB by the row's.
* **THE PROMPT OWNS THE SOURCE, THE DSP OWNS THE DISTANCE.** "far from the
  microphone" in a BED prompt renders silence: murmur_a at -60.28 LUFS, the
  first hearth prompt at -65.8 LUFS (peak -37.88), both refused. The bed prompts
  now ask for the source at conversational level; a one-shot with "far away"
  stays audible (the chair rendered -30.56 LUFS, rise 1.26-1.87 dB), so the
  events keep theirs.
* **THE ROOM IS A COLOUR LAW** (probes 11-13): the same bed is cpp 4.36 dry,
  5.71 through `room_small`, 16.78-17.52 through tavern/cave/hallway/lab/
  room_large/forest at wet 1.0. The room IRs are not periodic on an impulse
  (cpp 3.4-4.6), so the pitch is the room's modes ringing on a SUSTAINED input:
  **a transient can afford a long room, a bed cannot**, and `amb_tavern`'s room
  is `room_small`.
* **FLATNESS IS SPECTRAL, CHORUS IS TIME.** The murmurs arrived as tonal drones
  (662/467/289 Hz, nothing above 4 kHz at -81..-100 dB), the bed at flatness
  0.00014; chorus x4 bought 0.00114 -> 0.00178. The fix is energy above 4 kHz:
  the hearth as a shaped FILL (decimate 4 + chorus + shelf +6 dB at 6 kHz) at
  -3 dB, measured flatness 0.01617, cpp 4.36, upper 0.037, centroid 664. The
  row's 9 kHz lowpass is gone: with it the bed measured 0.00025, because the
  fill's flatness lives above 9 kHz.
* **A DETUNE IS A PITCH, NOT A SPEED** (`pitch_shift`, wsola): `rate_change`
  stretched a 14.118 s bed to 14.706 s, and **the loop's crop is bounded by the
  asset's length law** (`gm_set.loop_crop_ceiling` = ask + crop tolerance, row
  knob `loop_max_s`) - a gate found the kit bug behind it:
  `loop_close_best`'s whole-clip last resort ignored `max_s`, so an aperiodic
  bed answered itself (corr -1.0) and the asset landed 0.41 s over a law it was
  not allowed to break.
* **THE FLOOR IS PER LAYER** (`min_rise_db`, report `min_margin_db` = rise -
  floor) and a rise is measured on the **PAN-NEUTRAL mix** (`kit.pan` is
  equal-power, `kit.lufs` averages channel power: a panned mono layer pays a
  constant 3.01 dB on that meter). Forest: bird 1.0, rustle 0.6. Tavern: chair
  0.4, tankard 0.3, laugh 0.0 - the laugh measured a rise of **-1.10 dB**
  (its drone cancels the bed's, so the layer lowered the loudness of its own
  span); an indiscernible shape under the bed is measured and printed, not
  judged.
* **KEEP-IF-BETTER**: `gm_set.keep_flatten` keeps a `kit.level_flatten` output
  only when |sag_out| < |sag_in| (the tavern bed -2.58 -> -2.64 was reverted).
* **AN APERIODIC BED MOVES THE LAW, IT DOES NOT DROP IT**: a crowd with no
  period (corr -1.0 at every lag) sets `loop_period_required: false` and the
  seam gates have to pass either way (measured closed at 0.07 dB of level step,
  0.459x join slope).
* **BAND LAWS, CUT ON THE 35 ACCEPTED FILES** (`temp/probe6.py`): forest
  `band_frac_max {upper: 0.55}`, `flatness_min 0.005`, centroid 200-3000;
  tavern `cpp_max 8.5`, `flatness_min 0.005`, `band_frac_max {upper: 0.12}`,
  centroid 120-2500; sword `centroid_min 900` + `rt60_max_s 0.9` ("sharp but
  dampened"); steps `band_frac_min {upper: 0.06}` + `centroid_min 250` ("I
  still don't quite hear steps"); `adv_hurt` `band_frac_min {lowmid}` +
  `band_frac_max {high}` (the animal-not-person complaint is a band shape).
* **THE A/B HARNESS NEVER DIES ON ONE CANDIDATE**: `kit.match_takes` raises on
  a refused take, and that exception killed a run. A refused render is now a
  scored hard failure (cost 100, reason verbatim in `failures`), printed in the
  table, excluded from the ranking. Ranking:
  `100*hard + 40*soft + 25*colour + 25*layer + 10*peak_limited + (peak_gain_db +
  crest_gain_db)`, and an arm is PREFERRED over the shipped one only by >= 25.
* **Measured, arm A (the shipped lane), seed 21000**: `amb_forest` PASS cost
  7.82 (-22.00 LUFS, flat 0.01142, cpp 7.77, centroid 695, peak -3.02, bird
  rises 1.29/1.83/2.07, rustles 1.19/0.94); `amb_tavern` PASS cost 7.99
  (-22.00 LUFS, flat 0.00557, cpp 5.75, centroid 286, peak -2.88, raw takes
  -29.56 LUFS mean). GPU run #1 (96 candidates, 3 arms x 2 seeds) below.

### The characterization and replay round (P0.3f) - **481 gates, 0 failed; the law iteration loop is now GPU-free**

The owner's brief for this round: the toolkit and the **audio forge MCP service**
are the point - the generated samples exist to prove the pipeline, act as tests and
supply the metrics - and *"i don't want to loose the code and knowledge you
building ... i want the next ai model to use your audio forge mcp to be able to
just jump in and make great audio samples and effects"*. So the round went to
characterizing what the kit and the material actually do, writing it down, and
building the loop that lets the next model iterate on laws without the GPU.

* **A/B run #1 (2026-12-10, 96 candidates = 16 rows x 3 arms x 2 seeds): 62
  candidates failed.** The arms: A `small-sfx lcm/simple/8/cfg1` (32 candidates,
  11 wins, raw -24.27 LUFS, purchase p50 3.54 dB), C `small-sfx
  euler/normal/20/cfg4` (32, 13 wins, -16.62, -0.86), B `medium
  euler/normal/20/cfg4` (32, 10 wins, -18.35, 7.77). No arm beat the shipped one by
  the 25-cost margin, so the shipped lane stays. Evidence:
  `C:\forge\logs\gm_ab-20261209-235418.json`.
* **THE COLOUR LAWS ARE CUT ON THE ACCEPTED CORPUS.** 65 of those 62 failures were
  GATE artifacts: 23 `band_frac_min` floors and 42 centroid windows that the
  owner's OWN accepted files do not satisfy (`step_walk`'s floor 0.06 of 1500-4000
  Hz against an accepted file measuring 0.0153), and the same prompt on the same
  arm moved the final centroid by a factor of 10 across seeds (`missile_cast`
  133/2421/166 Hz, accepted 687; `step_walk` 182/963/227, accepted 545). Law now:
  window = accepted x [1/4, 4], floor = accepted x 0.6 on the audibility rows and
  x 0.3 on the voice-body rows, and the A/B ranking cost does the fine colour work.
  `gm_set.validate` enforces it (`accepted_law_problems`), `verify_dsp.py` gates it,
  and a row that tightens past its accepted asset - the two complaint rows, whose
  accepted asset IS the complaint - must set `law_tightens_accepted: true` plus a
  note citing the ear.
* **`audio\gm_replay.py` is the iteration loop.** It rebuilds a row from the raw
  FLACs a past run left on disk (take name == raw file name), runs the whole
  post-GPU chain (prep, reference, place, mix, style, loop close, loudness), and
  re-gates it, printing every gate with its measurement. Law and op doses get
  settled in milliseconds at 0 GPU seconds: the 62 failures replayed to **8 PASS /
  51 FAIL / 3 REFUSED**, and the 51 are now MATERIAL findings (dark renders, the
  rail, repair-before-gain, the loop period) rather than gate artifacts.
* **`audio\characterize.py` writes the two files the next model reads first.**
  `accepted_corpus.json`: 35 accepted owner files x 16 measures (the colour
  reference above). `ops_character.json`: all **51 ops x 4 signal classes
  (transient/bed/tone/voice), dry/wet/delta, 0 errors** - the doses the rows
  reach for (`muffle` 6 m costs -14.07 LUFS and -82 Hz of centroid; `air_absorb`
  8 m -18.07 LUFS; `apply_room room_small` +3.77 LUFS and +0.245 cpp;
  `pitch_shift +3 st` +3.8 cpp; `decimate 4` +0.893 cpp; `shelf_high +6 dB@4k`
  +0.0009 of upper-band share).
* **Characterization caught two mono-only ops**, i.e. a door that refuses its own
  contract: `reverb_conv` raised "in1 and in2 should have the same dimensionality"
  on every 2-D input, and `silence_after` (a lambda) raised "all the input arrays
  must have same number of dimensions". Both are fixed - the IR now broadcasts
  (1-D feeds both channels, a 2-channel IR convolves per channel and keeps an
  image, measured channel diff 2.608 vs 0.0) - and three gates keep them honest.
* **`kit.match_takes` SKIPS a take shorter than one BS.1770 window** (3072 samples
  at 48 kHz) when the row opted out (`take_ref_lufs: false`): a 60 ms heel click is
  a legitimate take, and the old refusal killed all six `step_walk` candidates of
  run #1. Asking it to LUFS-match the unmeasurable still refuses, by name.
* **The spec is data, so it goes in git.** `gm_ab.json` was untracked, and a
  hand-written rewrite from notes invented take names (`voice` for `grunt`, `meat`
  for `thwack`) and room presets (`room_stone` for `hallway`) - the take name is
  the raw file name, so an invented name breaks replay. Recovery: the 2026-12-09
  18:02 copy on disk (whose names match the raws) as the structure, plus only what
  has a measurement behind it, by script
  (`C:\Users\morgi\AppData\Local\Temp\opencode\merge_spec.py`). Lesson recorded for
  the kit: commit the spec, and never rebuild a spec from memory.
* The gate count moved 470 -> **481**: the characterization coverage gate (48 ops x
  4 signals, 0 error cells), the two stereo-safety regressions, the short-take
  reference pair, the accepted-corpus coverage gate, the colour-law gate and the
  complaint-row declaration.

### The audio door (P0.6) - **the service exists: `tools\audio_mcp.py` on :8097, 499 gates, 0 failed, 34 door probes, 0 FAIL**

The forge is only "live" if the portal can drive it over HTTP. The audio door is
the image door's twin in shape and the kit's own law on the wire: 15 tools, no
auth (the firewall scopes the port), the gate list travelling with every file.

* **Shape** (measured, this round): `POST /mcp` (JSON-RPC 2.0: `initialize`,
  `ping`, `tools/list`, `tools/call`, batches), `GET /health` (the portal's status
  page: engine, VRAM/RAM in MiB, queue, lease, counters, contract, ladder),
  `GET /files/<name>` (the WAV, `audio/wav`). Stdlib `http.server`
  (`ThreadingHTTPServer`), no dependency, no SSE stream needed for this shape.
* **The tools**: `audio_health`, `audio_caps`, `audio_laws`, `audio_ops`,
  `audio_analyze`, `audio_compare`, `audio_edit`, `audio_place`, `audio_loop`,
  `audio_generate`, `audio_render_row`, `audio_replay`, `audio_validate_spec`,
  `audio_getfile`, `audio_free`. The two GPU tools call `gm_ab.run_candidate`
  **verbatim** (the A/B's candidate pipeline), so a door file and a CLI file go
  through the same chain and the same gates; the deterministic ops run door-side,
  never inside a ComfyUI graph.
* **Lease and VRAM law** (the node's law as MINOR ASSISTANT): `RENDER_LOCK` gives
  one engine at a time; a committed mesh lease in `C:\forge\etc\mesh_leases.json`
  (read-only, meshd is the single writer) makes the door REFUSE GPU work and yield
  the card; after `audio_mcp.json`'s `idle_s` (600 s, supervisor poll 10 s) the
  door POSTs `/free`. Measured: 10 062 MiB free after each GPU job, `frees` 2 -> 3.
* **Path sandbox**: reads from `C:\forge\ComfyUI\output`, `C:\forge\kit\audio`, the
  door's out root and `C:\forge\logs` (the A/B evidence lives there, so the replay
  lane can read it); writes only to the first three, including a render's
  `out_root`. Probed on purpose: a `cmd.exe` read, a write into `C:\forge\logs`,
  and a render into `C:\Windows\Temp` all answer a refusal naming the roots.
* **The bugs this round's probes caught** (each is now a gate, and the door is
  better for them):
  1. `audio_laws` had lost its `fn` to an edit and a fallback filled it with
     `tool_health`, so every law question answered with a VRAM reading. Now every
     tool names its own `fn` and the door **refuses to start** if one is missing.
  2. `_measure` read `kit.analyze(...)["defects"]` as a dict (`.get("summary")`)
     and raised `AttributeError` on the first accepted file carrying a defect;
     `defects` is a LIST of rows. The reading now lives in `kit.measure` and a
     gate feeds it a rail.
  3. `audio_loop` reported the spectral wrap as `null`: it asked `analyze` for a
     `step_db` key that does not exist. The law's number is
     `analyze(is_loop=True)["loop_wrap"]["max_step_db"]`; measured 5.06 dB against
     the 20 dB floor on `amb_forest`.
  4. `GET /files/<name>` 404'd on every file the door wrote: `_out_path` writes a
     MONTH SUBDIR (`2026-12/x.wav`) and the handler joined the flat root. Now a
     name under OUT resolves and a bare basename gets the newest match.
  5. The unit trap, named once more: `/system_stats` reports **BYTES**
     (`vram_total 11810832384` = 11.26 GiB), so the door converts to MiB once, in
     `engine_status`, and a gate asserts the MiB range.
* **One measure table**: `kit.measure` (moved out of `characterize.py` into
  `kit.py`) is what the corpus was written from, what the door answers with and
  what the colour laws are cut on; the delegation is gated, and re-running
  `characterize.py corpus` reproduces the committed corpus with 0 value diffs.
* **The door is tested as a service**: `audio\verify_door.py` (48 probes over
  MCP, the refusals included, exit = FAIL count) and `verify_audio.ps1`
  (`-Full` = the gate suite + the door probes, `-Gpu` = one render). The
  launcher/restart/autostart/firewall companions are the forge's four, twin for
  twin (`start_audio_mcp.ps1`, `restart_audio_mcp.ps1`,
  `register_audio_mcp_autostart.ps1`, `firewall_audio_mcp.ps1`).
* **The GPU lane measured through the door** (2026-12-10): a free-form
  `audio_generate` combat row on arm A passed 13/13 gates at LUFS -15.0, peak
  -1.91 dBFS, 1.5 s; `audio_render_row sword_hit_monster` (arm A, the shipped
  seed) returned its file with ONE gate failing - the `lowmid` band floor - which
  is a material finding of the same family as the 51 replay findings, printed
  with its measurement, not hidden.
* **Owner-side, not mine to do**: the autostart task and the 8097 firewall rule
  self-elevate, and a UAC prompt in a headless session is cancelled
  (measured: `The operation was canceled by the user`). Run
  `register_audio_mcp_autostart.ps1` and `firewall_audio_mcp.ps1` in an elevated
  shell; `verify_audio.ps1` reads both.

### The editing lane and the smoke (P0.4 lanes, P0.5) - **490 gates, 0 failed; 11 edit probes, 0 FAIL; the smoke renders 9 of 9 kinds in 28 s**

* **The gate law, executed.** "An op prints measured before/after through
  `kit.compare`, and an op that cannot show its own improvement does not ship"
  is not a slogan here: `audio\verify_edit.py` injects each named defect into
  ACCEPTED audio with the kit's own op, asks the LIVE door for the chain that
  clears it, and gates the answer. 11 probes, 0 FAIL, 0 GPU seconds. Every
  repaired file lands in `C:\forge\ComfyUI\output\gm_edit\<run>\` as
  `injected-<defect>.wav` next to `repaired-<defect>.wav`, so a number can be
  heard. Measured repairs: clip -0.00 -> -0.77 dBFS with the `clipping` row gone;
  click law 1245.88 -> 36.16; dc 0.100079 -> 0.004005; hiss bed `floor_db`
  -10.15 -> -18.01; loudness -29.0 -> -17.0 at the -0.9 ceiling; dull colour
  centroid 55.6 -> 85.3 with the `dull` rows cleared; harsh centroid 2903 -> 2125.
* **A colour lift is a PEAK law.** Brighten a file that is already at the
  ceiling (shelf +9 with a `peak` +4 on a -0.93 dBFS accepted file) and the
  answer is `clipping` at **+6.70 dBFS**. The same chain with `mix_level` last
  lands at -0.95 dBFS, LUFS -16.00, centroid 77.4 -> 123.1, HF 4-10k -127.30 ->
  -82.31, CLEAN. Brightness is bought with headroom, so `chain_for` ships the
  pair (lift, then the ladder) and a gate asserts both halves.
* **A destroyed band does not come back.** `lowpass 7000` on
  `sword_hit_monster` takes the top octave from -20.47 to -79.1 dB; the best EQ
  lift reaches -32.8, still 12.3 dB under the accepted file, with `thin`/`dark`
  firing. The gate says the truth an agent needs: an EQ recovers a few dB, so a
  destroyed band is a **RE-RENDER**, not an edit.
* **A tonal hum bed is a hard floor at the source - so the door must stay honest.**
  The law takes the MAX of the hum excess over a +-4 Hz window, and a tonal bed
  (mains harmonics) has no valley: no `eq_peak` notch clears it (Q 1.4 through 15
  leaves 27-32 dB of excess against the 12 dB floor, spending 1.34 dB of LUFS).
  The probe is therefore an **honesty gate**: the door's chain must improve
  (40.6 -> 31.9) AND keep reporting the row. Same for dropout, which `declick`
  (a 1-2 ms law) cannot reach: it reports 0.0226 after, was 0.0236. An op that
  claims a tonal bed away is worse than one that says what it cost.
* **Judge a defect on the metric that moves it.** Hiss is *detected* by `hfn`
  (the injection moves it 0.632 -> 0.766) and *repaired* on `floor_db`
  (-10.15 -> -18.01 under `denoise`, which leaves `hfn` alone: -0.004), so the
  probe gates the hiss repair on `floor_db` and never on `hfn`. And
  `hum_excess_db` is **inert to a sine**: a tone above about
  -24 dBFS rel peak is its own +-4 Hz neighbourhood (excess sat at 11.1 at every
  level tried), so a defect injection has to be a SPARSE bed - 80 Hz spacing,
  partials at 50/100/150 Hz, -26 dBFS rel peak - which is what a real mains hum
  is. The gate asserts each injection fires on the accepted file first, so a
  probe can never pass by repairing nothing.
* **`compare.new_defects` is gated BY SEVERITY** (hard + soft blocking, `info`
  a pointer). "No new defects" is unachievable for a click repair by
  construction: `kit.defects` emits the `worst_step` INFO row only when the
  click law does NOT fire, so clearing a click always creates an info row
  (measured, and gated so it stays that way).
* **The smoke (P0.5)** is the liveness command: `tools\audio_smoke.ps1`, 9 kinds,
  one render each, ~1 min of GPU, ladder read from the door so the script carries
  no law of its own. Measured 2026-12-10: 9/9 in 28 s, exit 0; on seed 90212 the
  free-form `rustle` ask rendered a low rumble (84.3 % of the energy in the low
  band) and the 12 s free-form `ambient` ask drew a `noisy_transition`/`hum`
  soft row - both printed as material with the file path, which is exactly the
  render round's input. **This sentence used to cite `low_band_dominance` limit
  66.46 as the law that flagged it; that number is in NO code** (checked
  2026-12-13 against `kit.py`, `gm_set.py` and both specs). The kit's floors are
  PER BAND, and the accepted corpus refutes a 66 % low-band ceiling: the accepted
  `rustle` rows measure sub+low **0.8223-0.8959**, i.e. the flagged render (0.68)
  had LESS low band than the material the owner kept. The law that fires on a bed
  with no air is the per-kind floor of P0.7 below, and it is in the spec.
* **Two PS 5.1 traps, measured** (the kit's rule 1-4 list grows): `Invoke-WebRequest`
  on a WAV **needs** `-UseBasicParsing` (the IE engine's HTML parse of a WAV
  response dies with "Object reference not set to an instance of an object"), and
  `Check "label" (pipeline).Count -eq 0 "detail"` binds `-eq`/`0` as POSITIONAL
  arguments - compute the boolean on its own line.

### The length and fill lanes (P0.4b) - **499 gates, 0 failed; 14 edit probes, 0 FAIL; 34 door probes, 0 FAIL**

* **The owner's ask is a length ask**: "an animation is 1.9 s and the asset is
  1.5 s". Two ops answer it, both **0 GPU** and deterministic (this is an edit,
  not a render, so it belongs door-side where it can be measured and gated):
  `kit.extend_tail` (grow the DECAY, keep the ATTACK) and `kit.inpaint` (fill a
  masked span from the neighbour, or from a sibling take, correlation-aligned).
  The op surface is 48 -> **50 ops** (39 of them `SR_OPS`), and
  `ops_character.json` was regenerated over all 50 x 4 signal classes.
* **A length edit is a decay edit.** `time_stretch` of the whole file moves the
  onset grid and slows the attack; `rate_change` shifts pitch. `extend_tail`
  splits at the peak's -18 dB crossing, WSOLA-stretches only the audible decay,
  and folds the crossfade INTO the factor, so the length lands on the ask
  exactly: `step_walk` 24000 -> 43200 frames on a +0.4 s ask, with the 955-frame
  attack identical to the sample (max diff 0.0), the peak unmoved (-1.28 dBFS),
  `compare` CLEAN, and `mix_level` putting the -17.0 LUFS rung back.
* **The cap is an honesty cap.** `max_factor` 4.0 bounds the stretch and
  `report.max_add_s` names the most this asset can gain (`step_walk` 1.3606 s);
  an ask of +2.0 s lands +1.2266 s and the answer carries `short_s` 0.7734 - the
  shortfall is REPORTED, never fabricated. When the audible decay is under
  `min_tail_s` there is nothing to stretch and the op **REFUSES** with the
  reason: `sword_hit_monster`'s 5 ms-RMS peak sits at 0.5787 s of a 0.600 s file,
  so its "decay" is 24 samples (1.0 ms, `max_add_s` 0.0024 s) - "re-render at
  the asked length". The file is passed through, unchanged, at 28800 frames.
* **A WSOLA output's last window is digital silence.** The samples past the
  placed grid are window-sum tails; padding a length deficit with them shipped
  `dropout` HARD rows at 48-75 ms (measured on `step_walk`, `sword_hit_monster`,
  `loot_chest`). The stretched SEGMENT is now cut at its last AUDIBLE sample, a
  deficit of a few windows is filled by CONTINUING the decay (a ramp from the
  last audible sample), and a silent ending is never padded with silence.
* **A join must never add.** Filling a `sword_hit_monster` dropout with the
  loop law's equal-POWER crossfade put the peak at **+0.85 dBFS** on a file whose
  ceiling is -0.90: `clipping` and `true_peak_over` arrived as NEW defects while
  `dropout` was being fixed. Two in-phase decays summed at equal power are up to
  6 dB over either one, and the ladder lives at the ceiling, so `extend_tail` and
  `inpaint` join at equal GAIN (`lo + hi = 1`), which cannot exceed the louder
  side. The seam shows up as the `worst_step` INFO row: printed, never hidden.
* **A fill is a claim about material, so it names its source.** `inpaint`
  `mode="neighbour"` borrows the equal-length span from the livelier side;
  `mode="take"` aligns the pre-hole context against a sibling by normalized
  cross-correlation on a 256-sample grid and takes the same moment from it.
  Measured: a 12 ms dropout in `step_walk` heals to a 0.04 ms longest zero run
  (`dropout` in `fixed_defects`, no new hard/soft row, FAIL -> CLEAN, peak kept
  at -1.28) from the neighbour at 0.212 s and from `step_walk_pair` at 0.3227 s;
  the 30 ms case on `sword_hit_monster` heals the same way and keeps -0.90 dBFS.
* **The op's report now travels to the caller.** The ops that measure their own
  work return `(y, report)`, and their `OPS` entry is a lambda that DROPS the
  report, so `kit.REPORT_OPS` names the 8 of them (`declick`, `declip`,
  `extend_tail`, `inpaint`, `level_flatten`, `loop_close_best`,
  `loudness_match`, `mix_level`), `apply_op(..., report_out=d)` and
  `chain(..., reports=lst)` collect them, and the door answers `audio_edit` with
  `op_reports` (`audio_ops` publishes the list as `report_ops`). This is what
  makes a refusal usable: `short_s`, `refused` and the refusal text are in the
  answer the next model reads, not in a process it cannot see.
* **A path param is a door path.** `inpaint` mode `take` reads a sibling file, so
  the door resolves op params that name a path through the same sandbox as
  `path`; `verify_door.py` gates that an `src` outside the roots is REFUSED.
* **The gates moved 490 -> 499** (9 new: the attack/length law, the ladder after
  a stretch, the cap's honesty, the refusal, the no-`dropout` law over four
  assets, the heal, the equal-GAIN peak, the take's named source, and the
  report plumbing), the edit probes 11 -> **14** (length fit + the cap, the
  refusal, the heal in both modes), the door probes 31 -> **34** (three ride
  `op_reports`), and `verify_audio.ps1 -Full` asks the door for a length edit and
  asserts the report arrives.

### The free-form, ceiling and arm round (P0.7) - **507 gates, 0 failed; 48 door probes (55 with `--gpu`), 0 FAIL; 14 edit probes, 0 FAIL; the prose lane retired, ALL PROBES PASS**

* **The GPU blocker was a lane nobody was using.** A `llama-server.exe` on :8081
  (the router's own `Qwen3-30B-A3B-Instruct-2507-Q4_K_M`) held ~10 GiB of the
  card, the scheduled task `ai-forge-llama-prose` sat Enabled/Ready and
  resurrected it at every boot, and meshd's verdict was `busy` (free 1175 MiB
  against its 3072 floor) - so the audio door, obeying the lease law, REFUSED
  every render. `.\retire_prose.ps1` stopped it: VRAM used **10090 -> 2351 MiB**,
  meshd verdict **busy -> safe** (free 8914 MiB), ~11.6 GB RAM back, :8081
  closed, and `tools\meshd_probe.ps1` step 8 now **GRANTS** the lease it used to
  have to accept a denial for (granted 128 MiB, free_vram 8704) - ALL PROBES
  PASS. **The durable half is the owner's: DONE 2026-12-13** - `Disable-ScheduledTask`
  answers "Access is denied" un-elevated, so the elevated run is what disables the
  task. Verified after: task `Disabled`, 0 listeners on :8081, firewall rule off,
  GPU 2163 MiB used / 8865 free, meshd `safe` (free 9103). **The trap for the next
  machine:** a `llama-server.exe` IS still running on this box, and it is not the
  prose lane - it is the **router on :8082** (`--models-max 1`, `-ngl 0` = zero GPU
  layers, `--sleep-idle-seconds 900`). Read the command line and the port before
  stopping anything: killing :8082 kills the brain of this box's agents. The
  router's on-demand chat model (router id `Qwen3-30b-A3B-Instruct`) is what
  replaced the dedicated :8081 prose server.
* **A free-form ask had no colour law, and passed on a drone** (measured
  2026-12-12). Every colour law lives on a ROW, so a 12 s free-form `ambient`
  ask rendered a sub-bass drone at centroid **65.5 Hz** with mid+upper+high
  energy **0.0000** - and PASSED, because the only floor it met was the global
  60 Hz not-silence guard. The fix is per-kind laws in `gm_ab.json`
  `defaults.freeform_laws_by_kind`, derived from the ACCEPTED corpus (centroid =
  accepted min x 0.6, band floor = accepted min x 0.5) and adopted only where
  n >= 2 accepted rows exist AND the derived floor is TIGHTER than the global
  guard: ambient 74.0 (+ mid >= 0.0001), combat 88.8, die 90.8, rustle 106.3,
  spell 75.4, step 70.4. **No law** for loot (n=1), stairs (n=1) and shout
  (0.6 x 84.7 = 50.8 is looser than the global 60, so a law would be
  decoration) - and the row says so in its note, which is gated (an
  uncovered kind that invents a law fails).
* **A centroid floor alone is not a law.** The re-render of the same drone under
  the 74.0 floor moved to **93.4 Hz and PASSED with air 0.0000** - a floor on the
  CENTROID only moves the peak of the spectrum, it does not require any. The
  `mid >= 0.0001` floor (the tightest accepted ambient bed, `amb_cave`, at
  0.0002, halved) is what buys the AIR. Both floors ship, and the door's
  negative tail (13 terms: drone, rumble, sub-bass...) is merged into the row
  beside them.
* **THE PROMPT LAW: name the SOURCES, not the REGISTER.** Measured on the 12 s
  ambient bed, one seed each, every number measured FROM THE FILE by kit (the
  door's `measured` carries no band keys):

  | the ask | arm | centroid | air (mid+upper+high) |
  |---|---|---|---|
  | "a low room tone with air movement and distant water drips" | A | 76.9 Hz | 0.0020 |
  | "moving air through a dungeon, water drips, a torch crackle" | A | 269.4 Hz | 0.0211 |
  | the same source list | B | 2344.7 Hz | 0.8760 |

  and on the 8 s bed at the door's own probe seeds (4251/4252): arm A 210.1 Hz /
  0.0194, arm B 1033.3 Hz / 0.3888. A register noun ("low room tone", "deep
  drone") IS a drone instruction: the engine reads it as a spectrum and delivers
  a sub-bass bed that squeaks past the 74.0 floor by 2.9 Hz. A source list is
  free. The law ships **in the door** (`audio_caps.laws.prompt_law`, gated by 4
  probes that each read one measured number out of it, so a caps edit that drops
  a measurement fails by name) and in the smoke's ambient prompt, because the
  next model to knock on :8097 reads `audio_caps` first, not this file.
* **THE CEILING IS A PROMISE ABOUT THE TRUE PEAK** (the 51st op,
  `kit.true_peak_limit`). `mix_level` and `normalize_lufs` settle the SAMPLE
  peak; `defects` judges the TRUE peak (`true_peak_over`, HARD). Measured on
  `sword_hit_monster`: the row landed at exactly the -0.90 ceiling with the true
  peak at **-0.10 dBFS** (seed 21002) and -0.60 (21003) - every row that touched
  the ceiling was a coin toss against a HARD defect, the coin being the
  intersample ripple of its own take EQ. `true_peak_limit` is pure gain (4x
  oversample, the same measure the gate judges), applied at the tail of
  `gm_set.style`, and it REPORTS its price: -0.104 -> -0.95 dBFS for **0.846 dB**
  of loudness (21002), -0.597 -> -0.95 for 0.353 dB (21003). Over a 16-row set
  run it fired on **5 of 16** renders, max cost 0.85 dB, and all 16 shipped with
  **0 HARD rows**; the combat per-kind loudness spread is 0.94 dB, inside the
  1.0 dB gate, so the rung's 1.5 dB tolerance paid for it. 7 gates
  (`verify_dsp.py::gates_true_peak`), including "the gap is real" (sample peak
  at the ceiling while the true peak is over it), "pure gain" (max residual
  1e-4 against the scaled source), "the loudness it costs is reported", and "a
  ceiling above 0 dBFS is REFUSED".
* **THE ASK'S ARM IS AN ASK** (a real door bug, found by a measurement that
  tried to be honest). `audio_generate` advertises `arm?`, and `tool_generate`
  called `_generate(a)` - with its DEFAULT `arm="A"`. So every free-form
  `arm: "B"` ask rendered on the small-sfx checkpoint, put the file in `A\s<seed>\`,
  and ANSWERED `arm: "A"`. Every A/B number this door reported for a free-form
  ask before 2026-12-13 is therefore unattributable - including the one that
  made an earlier probe print "arm B" beside an `A\` path. Fixed (`arm =
  a.get("arm")`, with the arm validation that already existed now reachable),
  and the answer now carries the engine that made the file: `arm` AND `ckpt`
  (`small_sfx` for A, `medium` for B), plus the B folder in the path. Gated five
  ways: an unknown arm is REFUSED BY NAME (before the fix it was ignored and the
  render happened), an arm string that names no engine ("A ") is refused rather
  than defaulted, the A answer names the small-sfx ckpt, the B answer names the
  medium ckpt and the `B\` folder, and the arm B bed's air is measured greater
  than arm A's from the two files.
* **Arm B (the medium weights) is a BRIGHTER INSTRUMENT, not a better one**, and
  it is inside this card now that the prose lane is retired: on the 12 s stone
  corridor bed, air 0.8760 / centroid 2344.7 Hz against arm A's 0.0119 / 143.4.
  Ask B for wind, leaves, the hiss of moving air; ask A for body, room, stone. B
  is **not ship-ready** and the door says so: its 2 s shield-thunk lands at
  -17.83 LUFS against the -15.0 rung (the no-silent-shortfall gate fires), and
  its 12 s bed measured a HARD `click` row (worst sample step x403 the median, z
  303.8), so a B render needs the repair lane and a loudness pass the arm A doses
  do not give it. Both numbers are in the arm's own spec note.
* **Single-seed colour variance is not a guard regression.** The P0.7 set run
  (arm A, seed 0, 16 rows) had **0 HARD rows on all 16** and 8 colour-law
  failures (`band shape: 'upper' energy over the floor` on the step and sword
  rows, flatness on the beds). The gates that fired are band-FRACTION laws, and
  the ladder's lever is a flat gain, which moves fractions by exactly nothing:
  those rows need a PROMPT law, a ladder dose, or the edit lane, decided per row
  - the 0-GPU replay lane (`gm_replay.py` + an evidence JSON) is the cheap first
  move, and it is how the sword row's two doses were settled (the `thwack` take's
  `eq_peak fc=320 gain=2.5 q=0.6`, and the `clang` shelf_high at 4000 Hz cut from
  +12 to **+9 dB**, which moved seed 21003's centroid 655 -> 600.3 Hz, inside the
  619.6 window, while KEEPING upper 0.02450, the owner's "sharp" ask). The sweep
  is **non-monotone** (+12 -> 655, +9 -> 600, +7.5 -> 681, +6 -> 603, +4 -> 584 Hz):
  a take EQ moves the peak, the peak moves the ladder's makeup gain, and every
  number the gate reads moves with it. A narrow Q 0.9 at 2.5 dB cleared the band
  floor and shipped a HARD `true_peak_over` at -0.39 dBFS, which is the same
  true-peak finding above arriving from the other direction.


### Laws the kit encodes (each one was paid for in this session)

* **WSOLA**: fixed synthesis hop, analysis hop `hop/factor`, correlation scored
  against the tail already synthesized (that is what preserves pitch), head
  clamped forward, frame count computed up front. The first version scored
  against the input frame and scaled the local waveform (+11.7 st on a 0.8
  stretch); the second placed the head at the best match and walked backwards
  forever on reverbed material (0.6 s clip, 600 s CPU).
* **`resample` is a true resampler** (pitch preserved, length x `sr_out/sr_in`),
  so `pitch_shift` = WSOLA by P then read out at `sr/P`, and `rate_change` =
  read out at `sr*rate` (measured: rate 1.25 -> length x 0.800, f0 +3.86 st).
* **`_pvoc_stretch` is a rate lever, not a pitch lever** (asked +3 st, delivered
  -3.00 st), so `pitch_shift(method="pvoc")` raises ValueError instead of
  shipping a lying knob.
* **`normalize_lufs` must not normalize the peak afterwards** - it did, which
  put the loudness straight back where it started (every style landed 3-5 dB
  over target). It applies the gain, then only pulls down when peak > -1 dBFS.
* **`floor_db` = 20\*log10 of the RMS ratio**: the first version used 10\*log10
  of an amplitude ratio and halved every floor number (an injected -54.69 dB
  floor read -27.34).
* **A gate is judged on the ABSOLUTE floor** (dBFS of the steady non-speech
  core): a compressor lowers the speech level too, so the relative floor number
  can sit at -61 dB while the gate closes 15 dB underneath it.
* **cpp is scale-free, so the law is a ratio**: on this box kit cpp reads a
  harmonic stack 4.6-6.8 and broadband noise 3.3 (weak absolute separation), so
  the gates are `>= 0.85x baseline` (clean) and `harmonic >= 1.25x noise`.
* **`hfn` is top-band flatness** (hiss 0.976 vs harmonic-top 0.000); the
  distance ladder is measured by **centroid** (3108/499/130 Hz for close/mid/
  far), because the far takes sit in the filter stopband where band level stops
  being informative.
* **Style loudness is peak-limited for dull material**: a heavily muffled far
  take has almost no K-weighted energy, so `dungeon_far` targets -18 LUFS and
  lands -21.0 with the peak at -1.0 dBFS. The gate accepts and prints
  "1 peak-limited"; a style that is low with headroom left is a real failure.
* **Streaming VoiceFX is bit-exact** (chunked == one-shot, measured exact): the
  resampler cursor is the position AFTER the last emitted sample (keeping
  `i0[-1]` re-emitted one sample per call: 14 chunks = 14 samples = 6 dB off),
  and the flush tail is filtered with the body's lfilter state.
* VoiceFX ceilings are in code, not prose: rate 0.8-1.25, pitch +/-3 st, tilt
  -12..+6 dB, chest -9..0 dB (Halo's ear law: past that it turns metallic and
  cpp sees it).
* `gate()`/`denoise` are honest with a `speech_mask`; an envelope gate only
  catches a gap after its release time (3.9 dB of floor drop vs 18 dB with the
  mask), so the mask is the documented path.
* **`fc` is a LOWPASS cutoff.** The automation lane shipped with the filter
  lever wired to a highpass, so "fade the top end out" faded the bottom out
  instead. There is now a named regression gate (`fc 100 %`: 4-10 kHz present at
  >= -75 dB, centroid under 12 kHz).
* **The percent-sniff grid bug**: an evenly spaced keyframe grid (3 values,
  `times="0,0.5,1"`) was read as percent because the sniff asked "is the max
  value > 1?" and a **level** of 1.0 answered yes - so the last keyframe landed
  at 100 s and the fade never arrived. The grid law (an evenly spaced series
  ends AT the file's end) is gated: middle at source level, last 20 ms >= 30 dB
  down.
* **RT60 is measured on the IR TAIL**: the direct tap and the ER window are
  stripped before the decay is read. With the whole IR in the window every room
  read 0.53-0.71x of its own size, and every calibration gate "failed" against
  a correct preset. This was the single most expensive law of the session.
* **Room IR energy law**: direct tap 1.0, ER train `10^(er_level_db/10)`, tail
  `10^(reverb_level_db/10)` - the tap dB is a pattern, so convolution is
  level-preserving (the three fractions sum to 1.000 in all 7 rooms).
* **The WSOLA head is open-loop for the first ~`win` samples** and reads an
  octave down there (raw -11.96 st on a 110 Hz source), then locks: pitch CLASS
  off by 0.02-0.09 st. So the head is judged on pitch class mod 12 st, never on
  the raw number, and `_f0_frame`'s sentinels are never read as a pitch (it
  answers ~1215.2 Hz, its own 1200 Hz ceiling, on a non-periodic frame, and 0
  from a window shorter than 3 frames at hop 512 - a 2048-sample frame cannot
  resolve periods over ~700 samples, i.e. below 55 Hz).
* **The pitch lane indexes the curve by OUTPUT sample** (measured law:
  `2^(st[j]/12)`, residual <= 0.12 st; the source-index law is 2.26 st off), and
  the `rate` lane's length is the **cumulative-stride** law (a 2.0 -> 0.5 ramp
  reads 0.667 n, not 0.800 n - the naive mean-stride answer). `search` must be
  >= one source period (436 samples at 110 Hz); keep `search = win // 4`, and
  use a bigger `win` for 60-90 Hz monster voices. The lane is exact: no kit
  change was needed, and a 40-minute probe is what proved it.
* **A RBJ shelf at 4.5 kHz shows its full gain only in 10-16 kHz**: the asked
  +/-gain gates on 10-16 kHz (+36 dB of a 36 dB lever); 5-11 k averages 29.6 dB
  because the transition band is inside it. Judging a shelf at the wrong band
  turns a correct op into a failing gate.
* **JSON text is a normal param shape, not an error**: the door sends
  `"fade_in_s": "0.25"`, so fade lengths and keyframe series are coerced with
  `_num()`/`_numlist()`. The first version crashed on `'>' not supported between
  'str' and 'float'`, and the `FADE_PARAMS` refusal must fire BEFORE the
  envelope is built, so a bad lever names itself instead of raising a type error.
* **The loop close is a (crop, fade) PAIR score**: `max(|step_db|/6.0,
  join_slope/2.0, wrap_db/20.0)`, `limit` at score > 1.0, ties to the longest
  crop then the shortest fade. "No crop" (the whole clip) is offered ONLY when
  nothing reaches the correlation floor - run #3 shipped four loops that
  clicked, thumped, pumped and whooshed, and amb_dungeon's whole-clip close left
  a 16.4 dB head/tail step where the period crop leaves 2.0 dB.
* **Prefer the LONGEST lag that reaches `corr_min` 0.5**: a 0.5 s lag on a 14 s
  bed scores corr 0.751 and is an audible 2 Hz flutter. The floor law only shows
  on a NON-periodic bed (500 Hz lowpassed noise, 1.0 -> 0.25 ramp): floor 0.25
  finds 33 lags, longest 5.5853 s = 93 % of the clip at corr 0.271; floor 0.5
  finds none, and the report's score 0.476 says "looks fine".
* **The seam is the ENTERING sample** - the join window is one sample WIDER than
  the crossfade, and slope and denominator are measured **per channel**. On the
  gated fixtures the entering sample reads 231x / 2688x / 166x its own step
  while the inside-window reading is 0.536 / 0.903 / 1.108, and a mono
  denominator inflates one row by x148.
* **`loop_close_best`'s `found` is True whenever `loop_points` returns a real
  lag** (`found = corr > -1e29`), including one BELOW `corr_min`, so the runner
  gates the report's `corr` against the row's `loop_corr_min` - the report is a
  measurement, the gate is the law.
* **HF-bearing loops want a fade >= 0.5 s**: a flat periodic bed closed with a
  0.25 s equal-power crossfade - the geometry the loop kit itself recommends -
  leaves 20.86 dB of band step at the join; the same clip closed at 0.5 s wraps
  at 2.64 dB.

Verifiers print measured values, never adjectives: duration ratio, f0 shift in
semitones, LUFS in, peak dBFS, floor dBFS, cpp ratio, RT60, loop-boundary
discontinuity, pair score, wrap spectrum in dB per band, sag in dB.
`audio\verify_dsp.py` is the gate: **368 rows** (142 core + 70 room + 74
automation + 36 loop + 46 analysis + CLI), each with the requirement and the
number it was calibrated on. Run:
`C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\verify_dsp.py -v`.

## Contracts (`kit\workflows\*.json`)

| contract | engine | fills | output |
|---|---|---|---|
| `sfx_one_shot.json` | SA3 small-sfx | prompt, seconds 0.2-12, seed, steps, cfg | WAV mono 48 k |
| `ambient_loop.json` | SA3 small-sfx (medium opt.) | prompt, seconds, seed, loop:bool | seamless stereo WAV (kit closes the loop) |
| `sfx_extend.json` | SA3 latent (VAEEncodeAudio + tail regen) | audio, seconds_out, seed | extended WAV |
| `sfx_edit.json` | SA3 latent inpaint (mask a region) | audio, region, prompt | repaired WAV |

Deterministic DSP work is NOT a ComfyUI graph: it needs no VRAM, so it runs
door-side as kit calls (`dsp_apply`), keeping the GPU for generation only.

## Door shape - **DECIDED** (measured, P0.2)

Verified fact (not opinion): `tools\forge_mcp.py` harvests only
`outputs[*]["images"]` (lines 387-389), so an audio contract rendered through
the image door returns **zero results**. The claim in memory 297 ("no
forge_mcp.py code change is needed") is false for outputs.

Measured by rendering the canonical SA3 graph and dumping `/history/<id>`:

* the output key is **`9:audio`** (node 9 is the `SaveAudio` node) and the
  payload is `[{filename, subfolder, type}]` - a list of dicts, not a path;
* the engine writes **FLAC, 44100 Hz, stereo, PCM_16** and nothing else (6 s
  render = 270336 frames, 30 s = 1327104 frames);
* history keys: `meta, outputs, prompt, status`.

Decision, from those numbers:

1. A **separate door**: `tools\audio_mcp.py` on **:8097**, mirroring the image
   door (contract index, validated fills, seeds, per-contract advertise,
   lease-aware supervisor, `/free` after jobs, getfile-for-bytes). The image
   door stays untouched: the portal consumes it today, and one bug must not hit
   both forges.
2. **The door always post-processes.** The engine's FLAC is not the contract,
   so every harvest goes through `kit.save` to **48 kHz PCM_16** (mono for
   positional SFX, stereo for loops). No branch where a raw FLAC reaches the
   game.
3. **Deterministic DSP is door-side**, not a graph: the kit needs no VRAM, so
   `dsp_apply` / `apply_room` / `automation` run in the door process and the GPU
   is used only for generation. One lever that costs VRAM is never spent on a
   fade.

Protocol facts the door code must honour (all measured, not assumed):
`/queue` entries are **lists** (`[number, prompt_id, prompt, extra,
last_node_id]`), not dicts; `/system_stats` device keys are
`vram_free/vram_total/torch_vram_free/torch_vram_total` (there is **no**
`vram_used`); `/free` returns an **empty body**, so never `json.load` its
response.

## Phases and gates

* **P0.1 PASSED 2026-12-01** fetch `audio_files.json` rows with
  `tools\fetch_models.ps1 -Manifest audio_files.json`: 3/3 rows landed at the
  declared sizes - `checkpoints\stable_audio_3_small_sfx.safetensors` 2165 MB,
  `text_encoders\t5gemma_b_b_ul2.safetensors` 1132 MB,
  `checkpoints\stable_audio_3_medium.safetensors` 8795 MB (log
  `C:\forge\logs\audio_fetch-20261201-172324.log`). Deps added to the forge
  venv: soundfile 0.14.0, soxr 1.2.0.
* **P0.2 PASSED 2026-12-03** - the render budget, measured. Method:
  `sa3_probe.py` builds the canonical SA3 graph (`CheckpointLoaderSimple` +
  `CLIPLoader(t5gemma, type=stable_audio)` + `CLIPTextEncode` x2 +
  `EmptyLatentAudio(seconds, batch)` + `KSampler` (8 steps, cfg 1.0, lcm,
  simple) + `VAEDecodeAudio` + `SaveAudio`) - the node set of the shipped
  blueprint, minus the reprompt lane (qwen3.5_2b, deliberately not installed:
  the contracts supply prompts) - posts `/prompt`, polls `/history/<id>`,
  samples `nvidia-smi` at 1 Hz, and dumps peak MiB, wall s, the history keys,
  and the saved file's rate/channels/frames. Results
  (`sa3_small_6.json`, `sa3_small_30.json`, `sa3_medium_30.json`):

  | graph | seconds out | status | wall s | peak VRAM |
  |---|---|---|---|---|
  | small-sfx | 6.13 | success | 2.03 | 4660 MiB |
  | small-sfx | 30.09 | success | 2.03 | 4692 MiB |
  | medium | 30.09 | success | 5.2 | **7022 MiB of 11264** |

  So **medium fits natively** with ~4.2 GiB to spare, and the 30 s lane is
  ~2.6x faster than real time. Caveat, printed honestly: the peak is sampled at
  1 Hz across a 5.2 s job (5 samples), so it is a floor, not an exact peak -
  and the 2.03 s wall on both small renders is the probe's poll granularity, so
  read it as "~2 s", not as proof that 6 s and 30 s cost the same.
* **P0.3 PASSED 2026-12-02, grown 2026-12-03 and 2026-12-08** `kit\audio\kit.py`
  + `kit\audio\verify_dsp.py`: **368 gates, 0 failed, 25.5 s** (`ALL PASS`,
  exit 0; sr 48000, soxr=True). Run:
  `C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\verify_dsp.py -v`.
  Both files compile and are ASCII-clean. The core is 142 gates; the room
  presets 70; the `automation` lane 74; the loop laws 36; the analysis surface
  46; styles/streaming/CLI 46. The kit's bugs these gates found and fixed are
  listed above (WSOLA, pitch length, LUFS normalize, floor_db units, dynamics
  gate slope, streaming cursor, `to_stereo` on (1, N), reverb RT60 mapping,
  registry drift, seed typing, CLI param parsing, `fc` shipped as a highpass,
  the percent-sniff grid, the IR tail window, the IR energy law, JSON-string
  fade lengths, the loop pair law, the entering-sample seam, the per-channel
  denominator, the corr floor, the click ratio).
* **P0.3b PASSED 2026-12-08** - the Guild Master test set on the GPU:
  `audio\gm_sfx.json` (35 rows over the 9 kinds the owner asked to test:
  adventurer footsteps walk/run/sneak/pair, sword hit, miss, clash, block,
  magic missile cast and impact, heal cast, fireball cast and impact,
  adventurers hurt light/heavy, small and large monsters hit by weapon and by
  spell, goblin and troll idle/attack/hurt/die, loot, stairs, rats, armor die,
  plus 4 seamless ambience loops) and `audio\gm_set.py` (renders through the
  small-sfx graph, applies the row's style/room, closes the loops with the kit,
  writes the 48 kHz PCM_16 contract to `C:\forge\ComfyUI\output\gm_sfx\`, gates
  every row, writes JSON evidence). Run #4: **35 rows, 0 failed, 54.2 s, peak
  4127 MiB, ALL PASS**, per-kind loudness spread 0.00-0.34 dB, four loops CLEAN
  (dungeon 12.992 s crop / 0.1 s fade / score 0.22; cave 14.252 / 0.25 / 0.69;
  tavern 13.756 / 2.0 / 0.511; forest 8.076 / 1.0 / 0.588), set-wide analysis
  0 hard / 0 soft / 28 info pointers. Gate: a listening set the owner can
  judge - it is in `C:\forge\ComfyUI\output\gm_sfx\`.
* **P0.3c PASSED 2026-12-08** - the analysis surface the owner asked for
  (loudness, spectrum, noise/pop/clipping as a source of truth when altering a
  file): 46 gates in `gates_analysis`, thresholds calibrated on the 112 accepted
  corpus rows, every detector gated on both sides. `analyze` gives one verdict
  per file, `compare` gives the before/after pair every P0.4 editing op will
  gate with.
* **P0.3d PASSED 2026-12-08** - the loudness and repair lane, from the owner's
  ears (see the section above): `declick`/`declip`/`drc`/`mix_level` in the kit,
  the per-kind ladder with the crest-law waiver, the ratio anti-brick gate, the
  three rewritten prompts and `amb_forest`'s measured knobs. 413 gates, 0
  failed; the 35-row set on the GPU runs clean (run #6: 0 failed, 87.1 s).
* **P0.3e PASSED 2026-12-15** - the model/chain A/B the owner asked about ("other models we
  could test on or other tweaks to the generation chain"): `small-sfx` vs
  `medium` (fits at 7022 MiB) over the worklists the lane prints, seed sweeps,
  ranked by `kit.analyze` plus the per-kind band/centroid fit, each round
  written as an audition set; MOSS-SoundEffect probed in an isolated py3.12 venv
  as a proposal, not a build. Gate: a measured preference (louder raw renders,
  lower crest purchase, no new defects), not a taste claim. **The measured
   verdict (`gm_ab-set5.json`: 144 candidates = 16 rows x 3 arms x 3 seeds,
   acceptance seeds base 25000, 721.0 s, peak 5666 MiB, audition set
   written): arm A stays shipped - 0 of 16 rows PREFERRED** (margin 25 = one
   failure class). B (medium euler/20/cfg4) and C (the sampler control) DO
   buy the loudness: raw median -20.3 / -16.7 LUFS against A's -25.6,
   purchase p50 5.5 / 4.4 dB against 11.4 - and LOSE the gate: 18 / 20 of 48
   PASS against A's 35, with 17 defect rows (hard 7+8, soft 10+5) against
   A's 5. C proves half of B's loudness is the SAMPLER, not the weights
   (small-sfx at euler/20/cfg4 renders raw -16.7). The failure classes are
   the sound-carrying laws: 'upper' band over floor (the medium's sizzle),
   centroid colour, the anti-crackle repair-order (C fires it on every
   missile_cast seed), the audibility layer law. **B is a measured lane, not
   a shipped arm: creature voices, whooshes, stairs grinds and the forest
   wind bed win on it cleanly** (goblin_attack, troll_die, goblin_hurt,
   stairs_stone, sword_miss_whoosh best-B/C without defect penalty;
   amb_forest best-B) - ask B for air, ask A for body. **Layer recipes are
   arm-A designs:** the tavern renders on A alone (B/C: 6/6 honest REFUSALS,
   the hearth take lands peak +10..+12 dBFS, over the 24 dB gain cap: "a
   take this quiet is a failed render, the answer is a louder generation");
   step_walk's rail-headroom law fails on every B/C seed. adv_hurt_heavy
   passes 9/9 on ALL arms (the only such row). Wall per candidate: A 0.8 s,
   C 1.03 s, B 2.02 s. Consumer law shipped to `audio/GUILD_MASTER.md`.
 * **P0.3f PASSED 2026-12-15 (arm B dose, 0 GPU, replay lane over set5's 48 B
   raws)** - "an arm B dose that survives the ladder", measured without a single
   render. The B-lane rows (goblin_attack, goblin_hurt, troll_die,
   sword_miss_whoosh, stairs_stone, amb_forest) pass **6/6 on seed 25000
   as-rendered**; the dose is for the seeds that fire, and every fix is
   render -> `audio_edit` -> RE-GATE (0 GPU, deterministic). Four findings.
   (1) **truncated_end** (goblin_hurt s26009/27009, stairs s27014): edit
   `fade out_s 0.04` (end -24.0 -> -37.0 dBFS, CLEAN) - and THE FADE IS
   SEED-SENSITIVE AND NON-MONOTONE: 0.04 FIRES on the clean seed 25009, and on
   that seed 0.04 fired while 0.08 cleared. Repair only the fired seeds, ladder
   0.04 -> 0.08, judge the RESULT with audio_analyze. The render-lane row knob
   `fade_out_s` shows the same arithmetic (0.02 keeps s25009, 0.04 breaks it) -
   the tail law is per (row, seed), not per arm. (2) **`hum @ 0.0 s` on
   goblin_attack s25015 is NOT hum: a 180 Hz engine TONE** (13.1 dB over its
   neighbourhood); highpass 60/90/120 all leave it (13.1 -> 14.3). The kit's
   notch is a narrow NEGATIVE `eq_peak`: fc 180 gain -9 q 12 measures 13.1 ->
   6.3 excess, verdict CLEAN, loudness untouched (-15.00 LUFS). (3) **stairs
   s26014 is refused by the repair-order gate with a CLEAN final file** (analyze
   rows [], tp -3.51): that gate judges the LADDER'S REPAIR STAGE (declick's
   score on a grindy raw), exactly as its own text says; audio_analyze on the
   refused file is the consumer's re-gate. (4) **amb_forest s26012's period-law
   FAIL is a MATERIAL law**: `loop_min_s` (5.0), `loop_crop_ceiling` (12.0),
   `loop_corr_min` (0.45) all keep FAIL, and the `loop_min_s` dose BREAKS the
   length law on the passing seed 25012 (crop 6.043 s under the asset floor) -
   knobs do not manufacture a period, a seed swap does (4-8 s in-session).
   Row-knob sweep surface measured too: `onset_rel` 0.5/0.65/0.8 does not trim
   the 180 Hz tone (the tone is the event's own bed, not a head). Consumer
   section "Arm B dose" shipped to `audio/GUILD_MASTER.md`.
* **P0.4 (dsp_apply / loop / repair lanes DONE 2026-12-10; extend / inpaint DONE
  2026-12-11)** - the gate law, executed: `audio\verify_edit.py` (14 probes, 0
  GPU seconds, ~50 s) injects each named defect into ACCEPTED audio, asks the
  live door for the chain that clears it, and gates the answer. 0 FAIL, and the
  rounds cut the colour-lift-is-a-peak law, the destroyed-band-re-renders law,
  the tonal-bed-hum honesty law, judge-a-defect-on-the-metric-that-moves-it, and
  on the length/fill side the decay-length law, the honesty cap (a shortfall is
  reported as `short_s`), the refusal (no decay = re-render), the equal-GAIN join
  (a repair never raises the peak) and the WSOLA unplaced-window law - all now
  gates in `verify_dsp.py`. See the sections below.
* **P0.5 DONE 2026-12-10** - `tools\audio_smoke.ps1`: one render per contract
  kind (9 of them) through the door, each FETCHED over `GET /files` and gated on
  the ladder the door publishes (`audio_caps.lufs_by_kind`, so the script owns no
  loudness numbers), the ceiling, the length, the loop seam, the VRAM handback.
  Measured: **9 of 9 kinds in 28 s** (seed 90214), every rung landed (-15.0 /
  -17.01 / -18.0 / -19.0 / -21.0 / -16.0 / -16.0 / -15.0 / -22.0), all peaks
  under -0.9 dBFS, loop seam 5.06 dB against the 20 dB floor, VRAM handed back.
  Exit 0. The door's own analysis verdict on a free-form ask prints as `NOTE`
  (material for the render round), `-Strict` makes it a failure.
* **P0.6** **DONE** door (`tools\audio_mcp.py` :8097) + registry row + firewall +
  autostart + `verify_audio.ps1` + bench post + memory. Gate: all PASS. (The
  line used to also claim "meshd service cards": measured 2026-12-11, the
  registry **row** ships and the **cards** do not - see P4 and P3 below.)
* **P0.7** **DONE 2026-12-13** the free-form, ceiling and arm round: the prose lane
  retired (VRAM 10090 -> 2351 MiB, meshd `busy` -> `safe`, the lease probe now
  GRANTS), per-kind colour laws for free-form asks (from the accepted corpus, with
  the honesty rule that a kind with < 2 accepted rows gets NO law and says so), the
  prompt law shipped in `audio_caps` ("name the sources, not the register"), the
  51st op `true_peak_limit` (the ceiling as a promise about the TRUE peak: 16/16
  renders ship with 0 HARD rows, for 0-0.85 dB of loudness), and the door's arm law
  fixed (`arm` was dropped on a free-form ask, so every arm B number this door
  reported was unattributable). Gate: 507 kit gates, 48 door probes (55 with
  `--gpu`), 14 edit probes, 9/9 smoke kinds - all 0 FAIL. The owner's elevated
  run landed 2026-12-13, so the prose retire is DURABLE (task `Disabled`, :8081
  closed, firewall rule off; the surviving `llama-server.exe` is the router on
  :8082 with `-ngl 0`, not the prose lane - read the command line before stopping
  anything).
* **P1** voice engines in isolated venvs (`C:\forge\venv_voice\*`), each with an
  audition gate (recall/lp/cpp). Fish lanes marked licence-restricted in cards.
  * **P1 first tooth KOKORO LIVE 2026-12-16**: 6 voices (af_heart, af_nova,
    af_sky, bf_emma, am_michael, bm_george) x one line, **6/6 audition PASS**
    in `C:\forge\voice\out\p1_tooth\`. Render RTF ~0.12 (5.5 s line in
    0.65 s wall, CPU). Corpus numbers (the laws' first accepted set):
    recall 1.000 x6, avg_logprob -0.20..-0.25, lufs_out -16.09..-16.26 at the
    -16 rung, true peak -1.13..-2.63, zcr 0.080-0.177 (drone gate 0.18),
    **cpp 3.88-5.17 voiced speech -> gate law CPP_SPEECH_MAX 6.0** (unvoiced
    whisper carries 8.2-8.4 per the SFX phonation law), hfn 0.44-0.80.
    Lanes: `voice_synth.py` (engine venvs), `voice_audition.py` (gates venv),
    `voice_fetch.py` + `voice_files.json` (weights lane, `--check` audits
    disk vs manifest bytes; chatterbox rows PASS, moss row FAILs by design
    until fetched). The two expensive laws are in the file docstrings (kokoro
    (510,1,256) style tables; whisper 1-D input batch law).
  * **P1 CHATTERBOX LIVE 2026-12-16** (round 2): 4/4 audition PASS in
    `C:\forge\voice\out\p1_chatterbox\` - two clones (af_heart and
    am_michael kokoro lines as the ~4 s references), a `[whisper]` tag line,
    a `[laugh]` tag line. CUDA 3.4-4.4 s wall per line (CPU 20.6 s); venv
    pins chatterbox-tts 0.1.7 + torch 2.6.0+cu124 + setuptools 80.9.0
    (resemble-perth needs pkg_resources - the py3.13 law, memory #434).
    **GATE v2 LAWS from the two refusals**: (1) REPAIR FIRST - a dropout row
    (exact-zero runs >= 3 ms, an AR-engine artifact) is repaired by
    kit.inpaint neighbour mode BEFORE judging; the fill spans ride in the
    json as evidence. (2) THE ZCR DOSE - the voice-lane drone gate is 0.23,
    measured between the material (clean 0.05-0.18, [laugh] fricative
    bursts 0.214) and the drone signature (0.26); the whisper-only SFX gate
    (0.18) stays available per call. Recall law rode the refusals honestly:
    0.923 whisper, 0.909 laugh - both over the 0.60 floor, words intact.
  * **P1 MOSS-VOICEGENERATOR LIVE 2026-12-16** (round 3): voice DESIGN from
    free text, no reference clip - tavern keeper / old blacksmith / court
    schemer rendered in `C:\forge\voice\out\p1_moss\`, judged 2 PASS + 1
    WATCH + the WATCH repaired to PASS: the schemer's soft `truncated_end`
    row cleared by the P0.3f tail-fade dose (`out_s 0.04`) - the dose law
    rides from the SFX lane to the voice lane unchanged, per-row. All recall
    1.000. Build law: **py3.12** (winget `Python.Python.3.12`, the box's
    first second runtime), repo `C:\forge\voice\src\MOSS-TTS`
    `pip install -e ".[torch-runtime]" --extra-index-url
    https://download.pytorch.org/whl/cu128` pins torch 2.9.1+cu128 +
    transformers 5.0.0 - cu128 runs on the 2080 Ti (sm_75) with CUDA True;
    flash-attn is sm_80+ so the card's SDPA fallback is the lane (3.4 it/s,
    RTF ~4.9). The card warns the model is SENSITIVE to decoding: the lane
    ships the card numbers (audio_temperature 1.5, top_p 0.6, top_k 50,
    repetition_penalty 1.1). DESIGN -> CLONE chain is now open: a designed
    voice's render is a legal chatterbox reference clip. **PROVEN 2026-12-16
    the same day**: `p1_chatterbox\clone_smith_designed.wav` - the designed
    blacksmith cloned into a new scene line in 5.6 s CUDA, audition PASS with
    recall 1.000. The forge speaks characters it INVENTED, with zero recorded
    human audio anywhere in the chain (voice tally: 14 judged, 0 FAIL).
  * **P1 WEIGHT LANES 2026-12-17** (owner greenlight "go for p2.5 + pull the
    two voice models"): `fish-s2-pro` 6.96 GB (10 files, `Imagilux/fishaudio-s2-pro`,
    int8_convrot, fish-audio-research licence - private lanes only) and
    `cosyvoice2` 4.86 GB (18 files, `FunAudioLLM/CosyVoice2-0.5B`, apache-2.0)
    landed by the hub lane (hf CLI, the owner's own token on this box - no
    vault-token sharing). The paid law: `iic/CosyVoice2-0.5B` **does not exist
    on the hub** - the vendor READMEs name the iic ids; the public canonical
    repo is `FunAudioLLM/...`, and `Imagilux/fishaudio-s2-pro` is the ungated
    int8 mirror of a licence-gated research repo (no login, licence stated in
    the repo card). `voice_files.json` rows carry repo/files/license, and
    `voice_fetch.py --check` now AUDITS a copy_from_halo row that carries a
    `files` list (this box paid those bytes) instead of printing the owner's-hand
    note: 34 rows audited, **0 FAIL**. Engines unbuilt (weights on disk only).
* **P2.5 THE MUSIC LANE LIVE 2026-12-17** (owner greenlight; plan
  `C:\forge\music\spike\PLAN_P25.md`, spike bench #90): pattern in, gated WAV
  out, through the audio door - three tools on the same door as the SFX and
  voice lanes: `music_render`, `music_sample_register`, `music_samples`
  (18 tools total). The renderer is Node 26 + pinned strudel
  (`@strudel/core 1.3.0`, `mini 1.3.0`, `webaudio 1.4.0`,
  `node-web-audio-api 2.3.0`) in `kit\music\` (git-tracked; `node_modules` is
  a junction to `C:\forge\music` so the npm output stays out of history),
  spawned per job by the door with the ABSOLUTE node path (agent shells have
  no PATH) under `MUSIC_LOCK` - pure CPU, no lease, no VRAM.
  * **The loudness law of this lane: the renderer is RAW, the door owns the
    number.** Manual mode emits float32 WAV on purpose - the raw beat measured
    **+5.4 dBFS peak**, which int16 would clamp before anyone could measure it.
    The door chain, measured end to end: repair ladder (judge -> declip /
    declick / inpaint by the NAMED hard kind, re-judge, max 3 rounds) -> loop
    close -> compressor -> `mix_level(-16.0, -0.9)` -> `true_peak_limit` ->
    gates. Chain order law: **the loop closes BEFORE the gain** (cropping to a
    period changes what plays, so the loudness lands on the material the game
    loops), and repair runs before both.
  * **`kit.drc` is a MEASUREMENT, not a compressor** (the first probe invented
    an op and the door died honestly). The op is `compress`, and the drum dose
    is real: a kick/hat grid arrives at crest 18.6 dB and landing -16 LUFS
    under the -0.9 ceiling needs crest <= 15.1, so the compressor is ON by
    default (3:1 at -18 dB, knee 6); `comp:false` opts out for atmosphere and
    beds. `comp_report.range_in/range_out` (the drc numbers) ride in the
    receipt: the dynamic range paid for the loudness, per job.
  * **The kit's click law does not own percussion** (`_music_hard`): on this
    lane the z arm fires on the product - a kick's onset measured z 270.1 at
    slew 1.10, a 100 Hz saw's edge z 2565.8 at slew 1.00, declicking them eats
    the drums. The lane fails a `click` row only at the gross arm's own floor,
    **slew >= 1.9** (injected clicks measure 2.0, the accepted SFX corpus tops
    at 1.983); under the line the row travels as evidence. The severity law,
    applied to a lane - not a new number.
  * **The inpaint law needs a MASK** - `zero_runs` names a dropout and `inpaint`
    repairs spans; inpaint with no spans is a no-op that logged `inpaint` and
    shipped the zeros (measured on the first loop render). `zero_runs` now
    returns the mask (`spans`, start/end/ms) so the repair sees exactly what
    the judge saw.
  * **The offline law is enforced at the door by NAME**: CDN sample-pack names
    (bd, sn, hh, ...) are refused; the offline vocabulary is the built-in
    kick/snare/hat, registered synths (saw, sine), and registered forge
    samples. An instrument suffix is SEMITONES (`smith:2` = playbackRate
    2^(2/12)); the smith instrument is the P1 designed blacksmith clone
    (7.92 s, measured at registration). mini 1.3 grammar (memory #443): bare
    names parse (`kick*4`, `[a, b]*2`), method calls (`.gain(0.5)`, `.room(4)`)
    are parse errors in this build, so every FX rides in the spec.
  * **E2E through the mesh door** (`mesh_call door=rainbowblock/audio-mcp`),
    2026-12-17: beat (kick/hat/snare/smith:2 + delay bus) **PASS 5/5**,
    strudel saw bed **PASS 5/5**, loop **PASS 7/7** (loop_wrap 3.23 dB,
    loop_sag +0.24 dB) - all land -16.0 LUFS, true peak -1.15..-5.87, 0 clips,
    0 hard rows; wall 1.1-2.6 s per render. The first three renders FAILED on
    the click row and the cure is recorded above.
* **P4 (the merge into the portal project) DONE kit-side 2026-12-11**;
  **PROMOTED to the project home 2026-12-16 (owner decision)** - the whole
  audio-forge project space now lives in the portal repo `ai-portal` as
  **`mesh/nodes/windows-audio/`**, the sibling of the image forge's
  `mesh/nodes/windows-forge/`: a first-class service a leaf node can install
  (owner: the portal GitHub repo IS the audio forge's remote; the earlier
  `deploy/windows-audio/` deploy copy was the true duplicate of the kit and
  was replaced, all consumers - install, `verify_audio.ps1` drift gate,
  `tests/test_windows_audio.py`, both docs - retargeted). Portal gates ride
  it (**`tests/test_windows_audio.py`**, run here with the kit venv) and the
  portal-facing docs (**`docs/AUDIO_FORGE_PROPOSAL.md`**,
  **`docs/MESH_AUDIO_FORGE.md`**). Branch `audio-forge-home`, **pushed
  node->halo**; halo->GitHub is the owner's push gate.
  * **Sync law (drift is the failure mode):** `C:\forge\kit` is the live source
    (the door runs from it), `mesh/nodes/windows-audio/` in the portal clone
    (`C:\forge\src\ai-portal`) is the project copy. After
     any kit change: re-copy the changed file into the project folder, run
    `parse_check.ps1` and `tests/test_windows_audio.py`. A copy that drifts
    fails a portal test, not the next box's install.
  * **The mesh registration, measured (meshd 0.3.2):** the node's mesh door
    publishes `C:\forge\etc\services.json`, so announcing a service is **a
    registry row** (data, read per request - no rebuild, no restart): added
    `audio-mcp` (port 8097, task `ai-forge-audio-mcp`, launcher, health, idle
    policy). `node_services` answers `audio-mcp 8097 status enabled observed
    running drift=False`; `mesh_service {action: status|start}` answers
    `state: running` (the launcher's port guard makes start idempotent).
    `node_caps` answers **22 cards (16 image-forge + 6 llm-router), 0 audio
    cards**: `normalize_cards` is hardcoded to the image forge's `forge_caps`
    at :8096 and the router's model ids. So `mesh.place` cannot route by audio
    capability yet - that is P3, and it is a Rust change in `mesh/meshd`
    (portal-owned: build, deploy, plus the `pack: null` law from bench #44).
  * Kit fix that fell out of the gates (`33cc15a`): `tools\fetch_models.ps1`
    carried "license-gated repo? sign in" - a bare `?` in prose matches the
    portal kit test's PS7 ternary net (`word? word`), so the kit's prose
    avoids bare question marks and both copies stay byte-identical.
  * **P2 (the portal's own MCP row) RETIRED by the harness bootstrap law
    (owner 2026-12-13/14, KB harness-bootstrap + door-price law):** harness
    config is ONE door (halo-kb) + ONE token, and the mesh answers
    inventory at runtime - `mesh_services` lists the announced rows
    (the `audio-mcp` row shows on the rainbowblock door, TCP-observed),
    `mesh_call door=rainbowblock/audio-mcp` drives it, and the schema
    arrives on demand (omit args). The measured price decided it: the
    audio door's `tools/list` is ~2,200 tokens riding EVERY model
    request (the KV cache amortizes the prefill, never the window
    space), so 51 ops wired into every agent's context is exactly what
    the tree lane exists to avoid. Proven live 2026-12-15: `audio_caps`
    answered through `mesh_call` with zero extra passive schema. A
    direct harness row stays an owner opt-in for one dedicated
    big-context audio session, never the default. Open: a **git remote
    for `C:\forge\kit`** (until one exists the merge is a manual copy,
    which is how drift starts).
  * **Mesh law update 2026-12-15 (meshd 0.3.7 on the box, portal running
    `a6ba60c`):** the enumeration lane is LIVE in the running portal -
    `mesh_services` (brief/price/filters) answers the whole mesh in ~2 KB,
    each door's schema price is measured on a background pass, and
    `mesh_call` proved the audio door through the one-door shape. meshd
    cards are STILL image-forge (16) + llm-router (6) only - repo
    `mesh/meshd/main.rs` builds them from `forge_caps` at :8096 + llama
    ids; the audio card lane (P3) stays a Rust change, portal-owned, and
    the registry row stays the honest announcement surface. `verify_audio.ps1`
    now prints the mesh lane (mesh_services/mesh_call) instead of the
    retired MCP-row advice.
  * **The render round (2026-12-15, kit `3a6ffd6`):** the 8 seed-0 colour
    failures from the P0.7 set run, diagnosed from the 0-GPU replay lane and
    fixed at their true causes. **The band law trap:** the band gate measures
    1500-4000 Hz and a high shelf lifts ABOVE its fc - the shipped take
    shelves at fc 3500/4000 left the boost OUTSIDE the measured band. 0-GPU
    dose sweeps: step_walk click 4000+6 -> 1800+9 (upper 0.0058 -> 0.0135),
    step_sneak scuff 3500+12 -> 1800+12 (0.0018 -> 0.0030), sword_clash_shield
    clang+thunk -> both 2000+12 (clang alone maxes at 0.0052 vs floor 0.0083;
    the pair PASSES clean) - all three replay PASS, 0 GPU. The sweeps are
    NON-MONOTONE (fc1800 +12 is WORSE than +9 - the ladder answers every EQ
    move); the grid picks cells, the ear does not interpolate. **The prompt
    law applied to five material rows:** `sword_block` register prompt
    rendered 786/669 Hz twice (floor 1293.8), the source list (ping/ring/slap)
    rendered 2417.8 PASS; `missile_cast`'s "rising arcane zap" is a register
    noun and rendered a 133/129 Hz DRONE twice (the law's drone instruction,
    live); `amb_forest` carried "room tone" + "light" (drone + quietness:
    take-ref refusals at +25.6 dB over the cap) - the beds now name the woody
    body (lowmid floor) and slow swells (the period law: broadband hiss
    correlates at no lag); `amb_tavern` carried register AND distance in the
    prompt ("low murmur ... far from the microphone" - the distance law owns
    distance_m) and "voices at many pitches" cleared the cpp pitch defect
    (9.71 -> 6.68); `missile_impact`'s glassy sources land above 4k (band
    floor 0.566 starved) and the snappy prompt rendered a no-tail click
    (cpp 0.0, rt60 0.03, length gate) - sparks got a settling tail.
    Acceptance = the full-set run, arm A x 3 seeds: the ladder ranks and the
    best wins - the lane's own answer to the single-seed variance run #1
    taught (62/96).
  * **The tavern closes (rounds 8-9b, 2026-12-15, kit 15/16 -> 16/16):** the
    last failing row measured its way to a design, 0 GPU, on the raws of
    rounds 6-8 and the ACCEPTANCE seeds. **The ref gate is crest arithmetic**
    (kit.match_takes 1354/1370): a take is `limited` when the gain to reach
    the reference is capped by the peak ceiling, so a take needs
    chain crest <= ceiling - ref; **gain ops are scale-invariant and can
    never clear a crest pin** (the crest law), and a compressor clears the
    pin and kills the row (flatness 0.0001, cpp 6.4-7.0 measured) - the
    cure is worse than the disease. The row turns the knob (the P0.3e
    lesson): `layer_ref_lufs -34` (budget 34 over murmur chain crests
    29.4-32.7, lim 0 3/3). **The rail take:** a chain that peaks OVER full
    scale before the reference stage (the hearth's gain+6 + eq+9 landed
    peak_in +3.08/+4.65/+4.92 dBFS) has negative headroom and is capped at
    EVERY ref - the landing is fixed by the crest (34.5-36.5 -> the per-take
    `take_ref_lufs -36.5`, gm_set.py:474, spread_out 2.5-2.7 <= 4.0).
    **The whisper phonation law:** unvoiced whisper voices carry cpp 8.2-8.4
    AND flatness 0.003-0.0044 where voiced voices fight both (dark: cpp
    6.3-7.2 / flat 2e-05; bright: cpp 8.9-9.2). **The eq dose poisons the
    whisper era:** eq 2500 +9 measured cpp 8.55-8.69 and flat 0.0027-0.0032;
    +6: cpp 8.24-8.45 and flat 0.0033-0.0034 - the sizzle belongs in the
    prompt, never over the take's peak. **Floor widening (P0.3e precedent):**
    flatness_min 0.005 -> 0.0030 = accepted tavern 0.00278 x 1.08, so
    law_tightens_accepted stays TRUE and the drone era (2e-05..0.0001) stays
    30-150x under. **Acceptance (set4, arm A x 3 seeds, base 25000): 16/16
    rows best-A**, 48 candidates, 190.1 s, peak 3622 MiB; tavern A-PASS 2/3
    (flat 0.00301-0.00316, cpp 8.16-8.42, n_limited 0); forest best-A (the
    crest law's compress+eq dose ships).
  * **P4b (the deployable module + mesh enumeration) 2026-12-13:** the fresh-node
    lane became executable - **`install_audio_forge.ps1`** (idempotent: base
    forge precondition, ComfyUI >= 0.22 measured from `pyproject.toml`, pinned
    deps, models via `fetch_models.ps1 -Manifest audio_files.json`, firewall,
    task, start, `verify_audio.ps1`; `-CheckOnly` = audit lane, measured 8/8
    PASS here) and **`requirements-audio.txt`** (numpy 2.5.4 / scipy 1.18.1 /
    soundfile 0.14.0 / soxr 1.2.0 - the versions the 507 gates run on). Portal
    side, in the clone (branch `audio-forge-kit`): the **P3 card mapping**
    (meshd 0.3.2 v0 cards render: `service->id`, `kind+service->display`,
    `state->health`) and the **registry-row harvest** - `meshplace` now reads
    the services rows from the `mesh_status` call it ALREADY makes, and
    `meshsvc.services()` shows them to door-authenticated identities. That is
    the answer to the one-`remote_forge_url` shape: a node announces every
    service (audio door `port: 8097, observed: running`) through its registry,
    the portal enumerates doors, no per-service portal setting. The lane is
    documented in **`docs/MESH_AUDIO_FORGE.md`** (indexed in DOC_ORDER): door
    law, discovery law, the harness MCP row JSON, install order, gates. New
    gates: `test_meshplace` (rows ride the status call), `test_meshsvc` (v0
    mapping + rows shown), `test_windows_audio` REQUIRED + the installer's
    ASCII/PS7 gates.

## Laws inherited (each cost money somewhere)

PS 5.1 only, `.ps1` pure ASCII, `parse_check.ps1` PARSE OK after every edit;
typed-folder/`dest` row law; never delete model weights; firewall inbound only
from `192.168.1.228`; ComfyUI has no auth so the rule is the gate; one GPU
engine at a time and `/free` after every job; idle services return RAM/VRAM
(node is a MINOR ASSISTANT until the GPU upgrade); isolated venvs for every
voice engine (never touch the image-forge venv: MOSS pins numpy 1.26, the forge
venv is numpy 2.5.4 / py3.13 / torch 2.14+cu130); torchaudio.load is banned
(soundfile only); whisper.cpp/torchaudio need the CUDA `bin\x64` PATH prefix;
no ffmpeg install (v6/v8 binding breakage on Halo); no secrets in files, posts,
or logs; a gate's FAIL is a hypothesis - check the artifact before claiming.

**The name law (owner 2026-12-11, measured here):** `*.home.lan` (the router's
DNS) answers with ONE clean A record - `halo.home.lan` -> 192.168.1.228,
`rainbowblock.home.lan` -> 192.168.1.25, `pihole.home.lan` -> 192.168.1.11 -
while the `.local` names answer with a **global IPv6 first** (`halo.local` ->
`2601:602:57f:ee84:...` then 192.168.1.228) and Windows prefers IPv6: that is
the stall, not the LAN. So every human-facing reference - docs, printed
guidance, the SFTP source in `mesh_selfheal.ps1`, the portal's MCP URL for this
node - says `.home.lan`; machine settings keep pinning the **static-lease IP**
(firewall rules bind `192.168.1.228`: a name rule freezes the IP it resolved at
add time, and the firewall does not speak mDNS). `tests/test_windows_audio.py`
gates both halves of that sentence.

**The VRAM truth law (measured 2026-12-12, this 2080 Ti / Windows 11):** every
PER-PROCESS CUDA view of free VRAM lies on this box. With nvidia-smi and meshd
(nvml) reporting **342 MiB free**, ComfyUI's `/system_stats` reported **9063 MiB
free** and a fresh `torch.cuda.mem_get_info()` reported **7868 MiB** - WDDM shows
a process its own pool, not the device. Consequence, measured the same minute:
`mesh_lease` denied a 2048 MiB ask ("free 347 MiB") while the audio door's
`/health` advertised 9057 MiB, so a portal agent trusting the door would commit
work the node's own lease authority refuses. LAW: the door's advertised
headroom is the DEVICE number, asked from meshd's open `/healthz` (the node's
lease authority, nvml) - key `vram_free_mib`, with `vram_source` naming it; the
engine's pool reading ships beside it as `vram_free_engine_pool_mib` and is
never a commit budget. The idle FREE decision keeps using the pool number,
because that question is "is the engine holding models". Gated by
`verify_door.py::vram_truth_law` (door vs meshd, 1024 MiB tolerance) and by
`tests/test_windows_audio.py`.

Two bugs that law caught in my own door, both fixed and both honest to name:
`supervisor_loop` divided an already-MiB value by 1048576 a second time, so the
idle test `free_mib < 10` could never be false - the door called `POST /free` on
every 10 s idle tick (201 frees in two days) and, worse, on every tick a mesh
lease was committed, fighting the lease it is supposed to yield to. And
`verify_door.py`'s GPU-lane idle gate asserted `vram_free_mib >= 9000`, which it
passed only by reading the WDDM pool number: a PASS bought with a lie.

**The mesh's view of this node (measured 2026-12-12, open for the owner):** the
node reports `verdict.state = busy` with 342-700 MiB free, because ~10 GiB of
VRAM is held by the RETIRED `llama-prose` lane (port 8081, a `llama-server` in
the GPU compute-app list; the router at 8082 is NOT the holder - `/props` says
`model_path: "none"` and every model `unloaded`). At meshd's floor
(`vram_free_min_mib: 3072`) the node can therefore never grant a GPU lease: the
mesh sees the forge as permanently busy. `mesh_service` will not stop
`llama-prose` for me (not on the deny-list, but stopping a lane is the owner's
call). Fixing that is the difference between a forge that answers and a forge
the mesh can route GPU work to.
