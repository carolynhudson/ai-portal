# The audio forge - operator manual

The Guild Master audio factory on RainbowBlock (RTX 2080 Ti, 11 GiB). It generates
and edits game sound through ComfyUI, and every file it ships passes the same gates
the ears signed off on. This file is the manual: read it before you touch the GPU,
because almost every knob here exists because a render went wrong and the fix was
measured.

The plan and the law record live in `..\AUDIO_FORGE.md`. This file is the working
document: what to run, what the numbers mean, where the bodies are buried.

## The parts

| file | what it is | GPU |
|---|---|---|
| `kit.py` | 51-op DSP surface + the measurement surface (`analyze`, `band_profile`, `lufs`, `onsets`, `rt60`, ...) + `mix_layers_at`, `match_takes`, `ROOMS`, `STYLES`, `OPS` | no |
| `gm_set.py` | one row: render the takes, run the chain, mix, gate. Also `validate(spec)`, the spec's own law check | render yes |
| `gm_ab.py` | the A/B harness: the same row across arms (model / sampler / DSP lane), ranked by a cost, one audition + best per row | yes |
| `gm_replay.py` | rebuilds a row from the RAW FLACs a past run left on disk and re-gates it. Laws and op doses get settled in milliseconds, at 0 GPU seconds | no |
| `characterize.py` | writes the two files the next model reads first: `accepted_corpus.json` (the owner's kept audio, measured) and `ops_character.json` (every op on four signals, measured) | no |
| `verify_dsp.py` | the gate suite. Exit 0 + ALL PASS is the kit's definition of done | no |
| `verify_door.py` | the door's test: every MCP tool called over HTTP as the portal calls it, plus the refusals, on purpose. `--gpu` adds the render lane. Exit = FAIL count | no (with `--gpu`: yes) |
| `..\tools\audio_mcp.py` | **the audio door**: MCP on :8097, 15 tools, the gate law, the path sandbox, the lease/idle law. Its own section below | on request |
| `gm_sfx.json` | the shipped set (35 accepted rows live in `C:\forge\ComfyUI\output\gm_sfx`) | - |
| `gm_ab.json` | the 16-row A/B set, carrying the colour laws, the shelf doses, the layer recipes | - |

## The contract

`48000 Hz`, `PCM_16`. One-shots are **mono**; loops are **stereo** (two channels,
`channels_loop: 2`). Ceiling `-0.9 dBFS`.

Loudness ladder by game kind (integrated LUFS, tolerance 0.8 dB):

```
combat -15.0  shout -15.0  die -16.0  spell -16.0  loot -18.0
stairs -19.0  step -17.0   rustle -21.0  ambient -22.0
```

Within a kind the rows must sit inside `lufs_spread_kind_db` (1.0 dB) of each other,
so a set does not arrive as a loudness lottery. A row that cannot reach its rung
under the ceiling is printed as peak-limited and waived (the crest law: a -1 dBFS
peak with a 24 dB crest is arithmetically short, and the gate prints the gap instead
of faking it with a limiter).

## Run order

```
# 1. the kit itself (507 gates, ~40 s, CPU only)
C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\verify_dsp.py

# 1b. the door, over HTTP (the door must be listening: ..\start_audio_mcp.ps1)
C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\verify_door.py

# 1c. the editing lane: inject each defect into ACCEPTED audio, ask the door to
# repair it, gate the repair (14 probes, 0 GPU, ~50 s; the door must be listening)
C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\verify_edit.py

# 2. the spec's own laws, before a single render is queued (seconds)
C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\gm_set.py --spec C:\forge\kit\audio\gm_ab.json --dry-run

# 3. the laws on MATERIAL that already exists - no GPU, seconds per row
C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\gm_replay.py --evidence C:\forge\logs\gm_ab-20261209-235418.json --only step_walk --arm B --seed 21005

# 4. the A/B (GPU, hours). One arm, a few rows, while you work:
C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\gm_ab.py --arms B --only step_walk sword_hit_monster --seeds 2 --evidence C:\forge\logs\ab2.json

# 5. the characterizations, when the material or the op surface changed
C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\characterize.py corpus
C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\characterize.py ops --md

# 6. the smoke (GPU, ~1 min): is the forge ALIVE, and give me one file of each kind
powershell -ExecutionPolicy Bypass -File C:\forge\kit\tools\audio_smoke.ps1
```

`gm_ab.py` and `gm_replay.py` exit 1 whenever any candidate failed, so read the
log's summary line, not the exit code.

## The laws (each one cost a render)

**Colour laws are cut on the accepted corpus.** A row's centroid window and band
floors are measured from the sibling file the owner KEPT (`accepted_corpus.json`),
window = accepted x [1/4, 4], floor = accepted x 0.6 on the audibility rows and
x 0.3 on the voice-body rows. A/B run #1 (2026-12-10, 96 candidates, 62 failed)
proved the alternative: 23 band floors and 42 centroid windows refused material the
owner's own accepted files do not satisfy, and the same prompt on the same arm moved
the final centroid by a factor of 10 across seeds (`missile_cast` 133 / 2421 / 166
Hz, accepted 687). A tight hard law refuses good material at random; the A/B ranking
cost (which already pays for colour distance) does the fine work. A row may tighten
past its accepted file on purpose - the complaint rows, where the accepted asset IS
the problem - by declaring `law_tightens_accepted: true` plus a note citing the ear.
`gm_set.validate` enforces all of this, and `verify_dsp.py` gates it.

**A FAIL line is evidence about the GATE first.** Run #1 failed 62 of 96; 65 of the
failures were laws that needed measuring. Fix the law, then the material.

**Repair runs before the gain.** The owner's ears named "overamplification clipping
crackle". `kit.mix_level` de-clips and de-pops FIRST, then raises in capped steps;
the order is gated both ways on a shipped file.

**The gain cap is 12 dB per round, 16 rounds.** A take at -60 LUFS is a failed
render: the answer is a louder generation, never a hotter gain. `match_takes`
refuses above the cap and names the take.

**One loudness reference per recipe.** The raw renders of one recipe measured a
13.75-19.41 dB spread, so a take's `gain_db` is a recipe on top of ONE reference
(`layer_ref_lufs: -30`), applied with a plain gain (ratio-preserving). The gate
prints the spread before and after.

**Reference FIRST, then placement.** Measured: referencing a bed after `muffle`
feeds the reference a signal the placement attenuated by 18 dB, the reference asks
for +15.55 dB, and the bed arrives as a brick. `gm_set.prep_layer(place=False)` is
the order `render_layers` uses.

**The prompt owns the source; the DSP owns the distance.** The model puts a monster
in a cry when you name a monster, so the voice prompts name a human vocal act and
the negatives ban `monster, creature, beast, demon, animal, bird`. Distance is
`distance_m` + `kit.air_absorb` (ISO 9613-1), never a prompt adjective.

**Room is a colour law.** `apply_room` adds coherence (cpp +0.245) and loudness
(+3.77 LUFS at wet 0.30, `room_small`). A transient can afford a long room; a
sustained bed cannot (a 2.2 s RT60 costs 5.9 dB of sag on a 14 s bed), which is why
`amb_tavern` uses `room_small`.

**Flatness is spectral, chorus is time.** A cicada bed is a SPECTRAL tone
(flatness 0.00193): chorus does not touch it (cpp +0.0019), only a band-shape law
does. Chorus is the lever for "the crowd is a room, not one voice".

**`pitch_shift`, never `rate_change`, for a pitch ask.** Measured: -2 st via
`rate_change` lengthened the bed by 31 percent. `rate_change` is a length lever.

**Brightness is bought by a shelf on the take that carries it.** "I still don't
quite hear steps", "sharp but dampened clang": a cited `shelf_high` dose moves the
band share (+12 dB at 4 kHz took the step body's 1500-4000 Hz share from 0.0127 to
0.0209, the sword clang from 0.0059 to 0.0118). A mix-level floor does not buy it.

**The loop closes on the PERIOD.** `kit.loop_close_best` crops to a real lag
(corr of a clip against itself >= 0.4), prefers the LONGEST lag that clears, and
scores every (crop, fade) pair on level step / join slope / spectral wrap.
`loop_period_s` on the row is the period the game loops on;
`loop_crop_ceiling` keeps the crop inside the bed. Aperiodic beds (forest) set
`loop_period_required: false` and move the law to the seam gates
(`loop_wrap_spectrum` <= 12 dB, sag >= -6 dB, len >= 0.6 x the period).

**A 60 ms transient has no LUFS.** One BS.1770 window is 3072 samples at 48 kHz.
`match_takes` SKIPS a take shorter than that when the row opted out
(`take_ref_lufs: false`); its audibility law is `min_rise_db` on its own span.
It still refuses if you ask it to LUFS-match the unmeasurable.

**The bed's steadiness is the law, the flatten op is a tool.**
`gm_set.keep_flatten` keeps the flatten only if it actually reduced the sag.

**Events ride the CLOSED loop, on the crop.** A call running off the end re-enters
at the head (`wrap_s`), so the loop has no seam and no grid. Placing events as
fractions of the ASK (12 s) while the bed arrives at 6.02 s puts the birds on a
5.9 s grid - measured on run #1.

## Engine facts (measured 2026-12-09/10)

- ComfyUI 0.43.0, bundled Python 3.13, harvest key `9:audio`,
  `--disable-smart-memory --preview-method none`.
- `/queue` entries are LISTS, `/free` returns an EMPTY body,
  `EmptyLatentAudio.seconds` has min 1.0 (a 0.5 s ask must ask 1.0 s and crop).
- Idle `vram_free` after `/free`: ~10063 MiB **of the engine's pool**. The DEVICE
  number is the truth and is smaller: measured 2026-12-12, nvidia-smi and meshd
  (nvml) reported 342 MiB free while ComfyUI's `/system_stats` reported 9063 MiB
  and a fresh `torch.cuda.mem_get_info()` reported 7868 MiB - on Windows a
  process sees its own pool, not the card. So never budget GPU work from a
  per-process CUDA reading; the door advertises the device number
  (`vram_free_mib`, from meshd's `/healthz`) and labels the pool number
  (`vram_free_engine_pool_mib`). Models:
  `stable_audio_3_small_sfx` 2165 MiB, `stable_audio_3_medium` 8795 MiB,
  `t5gemma_b_b_ul2` (the text encoder both share).
- Run #1 arms: A `small-sfx lcm/simple/8/cfg1` (max render 16 s), B
  `medium euler/normal/20/cfg4` (max render 12 s - 12 keeps the loop beds off the
  card's edge), C `small-sfx euler/normal/20/cfg4` (the sampler control). B-C is
  the model's contribution, A-C is the sampler's.
- Wall time: A 2.0-3.4 s per render, B 8.1-17.5 s. Peak 10635 MiB.
- One GPU engine at a time (the VRAM law). A batch holds the engine warm inside a
  row and POSTs `/free` at the end; `--free-each` restores the per-job law.
- Raw layout on disk (this is what replay reads, so the take NAME is the file name):
  layered rows `output\gm_ab\<arm>\<row>-<seed>\<row>.<take>_00001.flac`;
  single-take rows `output\gm_ab\<arm>\<row>-<seed>_00001.flac`.

## The Python box

Venv `C:\forge\venv\Scripts\python.exe`: numpy 2.5.4, scipy 1.18.1, soundfile
0.14.0, soxr 1.2.0, torch cu130. No librosa. `torchaudio.load` is banned (it drags
torch into a CPU lane). `np.float32` breaks `json.dumps` - round to float.
Loudness windows need >= 3072 samples.

API facts that bite: `kit.analyze` has NO `crest_db` key (crest = `peak_dbfs -
lufs`); `kit.band_profile(...)["bands"]` is a LIST of dicts (build a name->frac
dict); `kit.OPS[name]` is a `(fn, "param,signal")` tuple and 40 of the 51 take
`(x, sr, ...)`; the ops that measure their own work return `(y, report)` and their
`OPS` entry is a lambda that DROPS the report, so read them through
`kit.REPORT_OPS` - `apply_op(name, x, sr, params, report_out=d)` and
`chain(spec, x, sr, reports=lst)` are how a report reaches a caller, and the door
sends them as `op_reports`; `mix_layers_at` and `match_takes` return 2-D `(1, n)`;
`gm_set.gate()` returns `(checks, fails, m)`; `match_takes` returns `(out, report)`
and RAISES over the gain cap.

Kit files are LF-only, pure ASCII. After any Python edit run
`C:\Users\morgi\AppData\Local\Temp\opencode\check_py.py <files>` (stray-quote
pattern, `py_compile`, non-ASCII). After any `.ps1` edit run `.\parse_check.ps1`
from `C:\forge\kit`.

## Triage playbook

1. Read the tail of the log (`C:\forge\logs\`), not the head.
2. Read the gate NAME, then the MEASUREMENT, then the REQ. A gate that fires on a
   number the accepted asset also misses is a broken law: measure the accepted file
   (`characterize.py corpus`) and re-cut the law.
3. Reproduce it at 0 GPU: `gm_replay.py --evidence <run.json> --only <row> --arm
   <arm> --seed <seed> -v`. It prints every gate with its measurement.
4. Fix the law in `gm_ab.json`, re-replay. Only then spend GPU.
5. The engine dies mostly from VRAM pressure: check `nvidia-smi` and the log tail
   before theorizing. The memory contract is
   `--disable-smart-memory --preview-method none`.
6. The DOOR misbehaving, not the kit: read `C:\forge\logs\audio_mcp.log` (the
   launcher's redirect) and `audio_mcp.err.log`, then run `audio\verify_door.py` -
   it calls every tool the way the portal calls it and prints which refusal fired.
   A door that answers an old answer is an old PROCESS: `restart_audio_mcp.ps1`
   (the code on disk is the law, not the code in memory).

The 62 failures of run #1 replayed to 8 PASS / 3 REFUSED / 51 FAIL after the
accepted-corpus law cut - and the 51 are now MATERIAL findings (dark renders, the
rail, repair-before-gain, the loop period), not gate artifacts. That is the loop:
law, replay, law, replay, render.

## The accepted corpus (the colour reference)

`characterize.py corpus` measures every accepted WAV in
`C:\forge\ComfyUI\output\gm_sfx` with `kit.analyze` + `kit.band_profile`.
The numbers every colour law is cut against (centroid Hz, share of 1500-4000 Hz,
share of 250-800 Hz, flatness):

| row | centroid | upper | lowmid | flatness |
|---|---|---|---|---|
| step_walk | 545.4 | 0.0153 | 0.4071 | 0.00271 |
| step_sneak | 236.2 | 0.0033 | 0.1871 | 0.00446 |
| step_run | 117.5 | 0.0012 | 0.5582 | 0.00418 |
| stairs_stone | 144.4 | 0.0002 | 0.1859 | 0.00585 |
| sword_hit_monster | 155.1 | 0.0070 | 0.0302 | 0.01072 |
| sword_clash_shield | 239.4 | 0.0138 | 0.0722 | 0.01046 |
| sword_miss_whoosh | 165.4 | 0.0007 | 0.1612 | 0.00360 |
| sword_block | 5175.4 | 0.2554 | 0.0258 | 0.07647 |
| missile_cast | 687.3 | 0.0702 | 0.1836 | 0.00829 |
| missile_impact | 2177.2 | 0.9433 | 0.0062 | 0.15218 |
| adv_hurt_heavy | 557.4 | 0.0410 | 0.0642 | 0.00798 |
| adv_hurt_light | 193.6 | 0.0012 | 0.2709 | 0.00333 |
| goblin_attack | 1711.1 | 0.6008 | 0.0030 | 0.01019 |
| goblin_hurt | 718.6 | 0.0517 | 0.0081 | 0.00851 |
| troll_die | 152.3 | 0.0023 | 0.1657 | 0.00443 |
| amb_forest | 2325.3 | 0.9661 | 0.0088 | 0.00193 |
| amb_tavern | 437.9 | 0.0227 | 0.1775 | 0.00278 |

`amb_forest` and `amb_tavern` are the two rows whose accepted asset IS the
complaint (a cicada tone at flatness 0.00193; a crowd with a melody at cpp 11.32
against the human voice's 3.9), which is why they carry `law_tightens_accepted`.

## The op surface, measured

`characterize.py ops` applies every op in `kit.OPS` at the dose the rows reach for,
to four standard signals (a transient, a sustained bed, a tone, a voice band), and
records dry / wet / delta on 16 measures. This is the page that answers "what does
`muffle` cost me in centroid" without an experiment. Highlights (bed signal):

| op | lufs | centroid | upper frac | cpp |
|---|---|---|---|---|
| `muffle` 6 m | -14.07 | -82.4 | -0.0086 | +0.495 |
| `air_absorb` 8 m | -18.07 | -0.4 | -0.0001 | +0.263 |
| `apply_room room_small` wet 0.30 | +3.77 | -35.7 | -0.0036 | +0.245 |
| `pitch_shift +3 st` | ~0 | +63 | +0.0012 | +3.8 |
| `decimate 4` | ~0 | -246 | +0.0026 | +0.893 |
| `shelf_high +6 dB @4k` | +0.01 | +2.2 | +0.0009 | +0.029 |

The full 50-row table (all four signals, all deltas) is `ops_character.json`;
`characterize.py ops --md` prints it for this page. It also caught two ops that were
mono-only (`reverb_conv`, `silence_after`) - an op that refuses the 2-D contract is
a door that refuses its own input - and both are now gated in `verify_dsp.py`.

## The editing lane: a repair must show its own improvement

The law is `kit.compare` and nothing softer: **an op prints its measured
before/after, and an op that cannot show its own improvement does not ship.** So
`audio\verify_edit.py` (14 probes, 0 GPU seconds, ~50 s) takes ACCEPTED audio,
injects each named defect with the kit's own op, asks the LIVE door for the
chain that clears it, and gates the answer. Every repaired file lands in
`C:\forge\ComfyUI\output\gm_edit\<run>\` with `injected-<defect>.wav` next to
`repaired-<defect>.wav`, so the numbers can be heard. What the 2026-12-10 and
2026-12-11 rounds measured, and what is now a gate:

| defect | the door's chain | the measured repair |
|---|---|---|
| clipping | `declip` + `mix_level` | peak -0.00 -> -0.77 dBFS, the `clipping` row gone, LUFS kept |
| clicks | `declick` | the click law's score 1245.88 -> 36.16 (the law is the gate, so this is the loudest number in the suite) |
| DC | `highpass 20` | dc 0.100079 -> 0.004005 (the gate is < 0.01) |
| hiss | `denoise` | `floor_db` -10.15 -> -18.01; the bed floor is what moves (measured: `denoise` leaves `hfn` alone, -0.004, and a hiss is inaudible at `floor_db` -18.01) |
| loudness | `mix_level` | -29.0 -> -17.0 LUFS at the -0.9 ceiling, CLEAN |
| dull (colour) | the door's `chain_for` + `mix_level` | centroid 55.6 -> 85.3, the `dull` rows cleared, peak -0.95 |
| harsh | `shelf_high` cut + `mix_level` | centroid 2903 -> 2125, HF 4-10k -15.42 -> -18.00, CLEAN |
| hum | `notch_hum` + `eq_peak` | **honesty gate** (below) |
| dropout | `declick` + `denoise` + `mix_level` | **honesty gate** (below) |
| dropout (heal) | `inpaint` (neighbour / take) | the `dropout` row FIXED, the longest zero run 12.0 -> 0.04 ms, the fill names its source (neighbour 0.212 s; sibling take 0.3227 s), peak kept -1.28, CLEAN |
| too short (length) | `extend_tail` + `mix_level` | 24000 -> 43200 samples on a +0.4 s ask, the 955-sample attack identical to the sample (max diff 0.0), LUFS back at the -17.0 rung, peak never raised, CLEAN |
| no decay to stretch | `extend_tail` alone | **refusal**: `refused` true, "the audible decay is 1.0 ms (this op needs 120 ms) and reaches at most +0.002 s at 4.0x - re-render at the asked length", the file passed through at 28800 samples, CLEAN |

The laws these rounds cut, in the order they were learned:

* **A colour lift is a PEAK law.** Ask a brightening on a file already at the
  ceiling (shelf +9 and `peak` +4 on a -0.93 dBFS accepted file) and the result
  is `clipping` at **+6.70 dBFS**. The same chain with `mix_level` last lands at
  -0.95 dBFS, LUFS -16.00, centroid 77.4 -> 123.1, HF 4-10k -127.30 -> -82.31,
  CLEAN. Brightness is bought with headroom: a chain that adds gain must end at
  the ladder, and `chain_for` ships that pair.
* **A destroyed band does not come back.** Kill the top octave of
  `sword_hit_monster` (`lowpass 7000`: `high` -20.47 -> -79.1) and the best EQ
  lift gets to -32.8 against the accepted -20.47 - 12.3 dB short, with the
  `thin`/`dark` rows still firing. The gate is honest: an EQ recovers a few dB,
  so a destroyed band is a **RE-RENDER**, not an edit.
* **A tonal hum bed is a hard floor at the source.** No `eq_peak` notch clears
  it: Q 1.4 through 15 leaves the excess at 27-32 dB against a 12 dB floor,
  costing 1.34 dB of LUFS, because the law takes the MAX over a +-4 Hz window
  and a hum bed has no valley. The door's chain (`notch_hum` + `eq_peak`) lands
  40.6 -> 31.9 and **keeps reporting the row**. That is the gate: the repair must
  improve and the row must survive - an op that claims a tonal bed away is worse
  than one that says what it cost. Same for dropout, which `declick` (a
  1-2 ms law) cannot reach: the door reports 0.0226 after (was 0.0236). A hole is
  a re-render for the REPAIR ops; `inpaint` is the op that fills it, and the heal
  is gated as its own probe (below).
* **Judge a defect on the metric that moves it.** Hiss is `floor_db`, not `hfn`
  (0.632 -> 0.766 on hiss, 0.758 -> 0.754 under `denoise`); click is the
  declick law's score, not the LUFS; hum is `hum_excess_db`, and it is
  **inert to a sine**: a tone above about -24 dBFS rel peak is its own
  +-4 Hz neighbourhood, so excess sits at 11.1 no matter the level. Injection
  has to be a SPARSE bed - 80 Hz spacing with a few partials (50/100/150 Hz) at
  -26 dBFS rel peak - which is also what a real mains hum is.
* **A length edit is a DECAY edit.** `time_stretch` of a whole file moves the
  onset grid and `rate_change` shifts pitch; the owner's ask (the animation is
  1.9 s, the asset is 1.5 s) needs the decay longer and the attack UNTOUCHED.
  `extend_tail` stretches only the audible decay below -18 dB, folds the
  crossfade INTO the factor so the length lands on the ask exactly, and the
  attack is bit-identical (measured 0.0 max diff over 955 samples of
  `step_walk`). A longer file is quieter, so the chain ends at `mix_level`.
* **A length cap is an honesty cap.** `max_factor` (4x) bounds the stretch,
  `report.max_add_s` says what this asset can give (`step_walk`: 1.3606 s), and
  an ask past it lands SHORT with `report.short_s` naming the gap (+2.0 s asked,
  +1.2266 s landed, `short_s` 0.7734). Nothing is fabricated to hit a length.
  When the audible decay is under `min_tail_s` there is nothing to stretch and
  the op REFUSES with the reason - `sword_hit_monster` has a 1.0 ms ring, and a
  WSOLA of 24 samples is one window plus unplaced grid: silence. That file gets
  re-rendered at the asked length.
* **A join must never add.** The loop law's equal-POWER crossfade filled a
  dropout in `sword_hit_monster` and put the peak at **+0.85 dBFS** on a file
  whose ceiling is -0.90: the repair arrived with `clipping` and
  `true_peak_over` while fixing `dropout`. Two in-phase decays summed at equal
  power are up to 6 dB over either one, and the ladder lives at the ceiling, so
  `inpaint` and `extend_tail` join at equal GAIN (`lo + hi = 1`), which cannot
  exceed the louder side. The cost is a seam dip under 3 dB on uncorrelated
  material, and it shows up as the `worst_step` INFO row: printed, not hidden.
* **A WSOLA output's last window is digital silence.** The samples past the
  placed grid are window-sum tails, and padding a deficit with silence is a
  `dropout` HARD row (measured at 48-75 ms on `step_walk`, `sword_hit_monster`,
  `loot_chest`). So the stretched segment is cut at its last AUDIBLE sample, a
  deficit of a few windows is filled by CONTINUING the decay (a ramp from the
  last audible sample), and a silent ending is never padded.

Gating a repair reads `compare.new_defects` **by severity**: hard + soft are
blocking, `info` is a pointer. "No new defects at all" is unachievable for a
click repair by construction - `kit.defects` emits the `worst_step` INFO row
only when the click law does NOT fire, so clearing a click always creates an
info row (measured, and gated so it stays that way).

## The door (MCP) - `tools\audio_mcp.py` on :8097

The audio forge's service: the portal (and any MCP client) generates, edits and
measures game SFX over HTTP, and every answer carries its gate list. It is the
image door's twin in shape: stdlib `http.server`, hand-rolled MCP over
streamable-HTTP, no auth (see the firewall law below).

```
POST /mcp      JSON-RPC 2.0: initialize, ping, tools/list, tools/call (a batch works)
GET  /health   the status page: engine, VRAM (device truth from meshd's nvml, plus
               the engine's pool reading, labelled), queue, lease, counters,
               contract, ladder
GET  /files/<name>  a WAV the door produced (audio/wav)
```

**The 15 tools** (`tools/list` prints the schemas; every result is JSON text):

| tool | what it does |
|---|---|
| `audio_health` | measured state: engine, VRAM/RAM in MiB (`vram_free_mib` = the DEVICE's free, the commit budget, from meshd's nvml; `vram_free_engine_pool_mib` = the engine's pool, NOT headroom), queue, lease, counters, the contract |
| `audio_caps` | the surface as data: contract, ladder, rooms, styles, 51 ops, the engine arms, the nine laws. Read this first |
| `audio_laws` | what the gates will ask of a row: the accepted sibling's measures, the colour/flatness/cpp/audibility laws, the take list, plus the accepted-corpus law check (`law_gate_problems`) |
| `audio_ops` | the op table with its MEASURED deltas (from `ops_character.json`), one op or all 50, plus `report_ops` (the ops whose report travels in `audio_edit`'s `op_reports`) |
| `audio_analyze` | measure a file the way the gates measure it (`kit.measure` + the full `kit.analyze` report + the six band fracs) |
| `audio_compare` | the edit-safety gate between two files (`kit.compare`: metric deltas, defect diff, verdict before/after) |
| `audio_edit` | apply an op chain door-side; per-op deltas, the per-op `op_reports` (dose, spans, refusal reason, `short_s`), then `kit.compare` against the file on disk |
| `audio_place` | the placement law on a finished file: `distance_m` (ISO 9613-1 air) and/or a `room` at a `wet` |
| `audio_loop` | the loop lane: crop to a real period, close it, report lag/corr/score/sag/wrap |
| `audio_generate` | the GPU lane from a free-form ask: a row is synthesized, then the set's gates run verbatim (`kind`, `prompt`, `arm`, `seed`, `layers` for a recipe) |
| `audio_render_row` | one row of an existing spec (`gm_ab.json` / `gm_sfx.json`) through the A/B lane |
| `audio_replay` | the zero-GPU iteration loop: rebuild a row from a past run's raw FLACs (`evidence`, `row`, `arm`, `seed`, optional `patch`) |
| `audio_validate_spec` | the spec's own laws, no GPU: schema/kind/ladder/colour + the accepted-corpus law |
| `audio_getfile` | where a file lives, its size, and its `/files/...` download route (bytes never enter a context) |
| `audio_free` | `POST /free` now: hand the engine's RAM and VRAM back |

**The door's laws, in one page:**

* **No auth, the firewall is the gate.** ComfyUI, the image door and this door all
  answer unauthenticated; `firewall_audio_mcp.ps1` allows inbound 8097 ONLY from
  `192.168.1.228` (the portal's IP, never its name - a name rule freezes the IP).
  The portal connects with its hub-issued identity token; the door never prints a secret.
* **Path sandbox.** Reads are limited to `C:\forge\ComfyUI\output`, `C:\forge\kit\audio`,
  the door's own out root and `C:\forge\logs` (the A/B evidence lives there, so the
  replay lane can read it). Writes are limited to the first three. A render's
  `out_root` is checked the same way. Measured: a path outside answers
  `path is outside the kit's read roots (...)`.
* **One engine at a time, and idle gives the card back.** `RENDER_LOCK` serializes
  GPU work; after `audio_mcp.json`'s `idle_s` (600 s) the supervisor POSTs `/free`;
  a committed mesh lease (`C:\forge\etc\mesh_leases.json`, meshd is the only writer)
  makes the door refuse GPU work at once and yield the VRAM.
* **GPU rows reuse the kit, not a copy of it.** `audio_generate` and
  `audio_render_row` call `gm_ab.run_candidate` verbatim (render, prep, reference,
  place, mix, style, gate, save), so a door file and a CLI file go through the
  same chain and the same gates. Deterministic DSP runs DOOR-side, never inside a
  ComfyUI graph: a filter in a graph cannot be measured, replayed, or gated.
* **The verdict travels with the file.** `verdict`, `gates` (each with `measured`
  and `req`), `failures`, `n_gates`, `n_failed` come back with the path. A FAIL is
  evidence about the gate and the material, not a missing file.
* **`kit.measure` is the one measure table** (in `kit.py`): the corpus was written
  from it, the door answers from it, and `gm_ab.json`'s colour laws are cut from it,
  so a number in a law, a number in the committed JSON, and a door answer cannot drift.
* **Every tool names its own `fn`.** The door refuses to start if one is missing;
  the first version's fallback answered an `audio_laws` call with the health
  payload, which is worse than a door that will not start.

**Files that run it** (kit root, PS 5.1, ASCII):

| script | what it does |
|---|---|
| `start_audio_mcp.ps1` | launches the door hidden, stdout to `C:\forge\logs\audio_mcp.log` (idempotent: exits 0 if 8097 already listens) |
| `restart_audio_mcp.ps1` | kills the listener, starts the launcher, proves the port (no admin) |
| `register_audio_mcp_autostart.ps1` | the logon task `ai-forge-audio-mcp` (self-elevates) |
| `firewall_audio_mcp.ps1` | inbound 8097 from the portal IP only (self-elevates) |
| `verify_audio.ps1` | the forge's definition of done: engine, door, tool table, the law, the measured op table, the corpus, the models, the task, the rule. `-Full` adds `verify_dsp.py` + `verify_door.py` + `verify_edit.py`, `-Gpu` renders one file, fetches it and edits it. Exit = FAIL count |
| `tools\audio_smoke.ps1` | P0.5: one render per CONTRACT kind (9), each fetched over `GET /files`, gated on the ladder the door itself publishes (no loudness numbers in the script), the loop seam, the VRAM handback. ~1 min of GPU. `-Kinds`, `-Seed`, `-NoGpu`, `-Strict`. Exit = FAIL count; the door's analysis verdict on a free-form ask prints as `NOTE` (material for the render round), `-Strict` makes it a failure |

Two PS 5.1 traps this round, both measured, both now in the scripts as comments:
`Invoke-WebRequest` on a WAV **needs** `-UseBasicParsing` (the IE engine's HTML
parse of the response dies with "Object reference not set to an instance of an
object"), and `Check "label" (pipeline).Count -eq 0 "detail"` binds `-eq`/`0` as
POSITIONAL arguments - compute the boolean on its own line.

**Test it** (the door must be listening; `restart_audio_mcp.ps1`):

```
C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\verify_door.py          # 48 probes, CPU only (55 with --gpu)
C:\forge\venv\Scripts\python.exe C:\forge\kit\audio\verify_door.py --gpu    # adds the two renders
powershell -ExecutionPolicy Bypass -File C:\forge\kit\verify_audio.ps1 -Full
```

`verify_door.py` calls every tool over MCP exactly as the portal does, prints the
measured numbers, and exercises the refusals on purpose (bad op name, bad room,
bad row id, missing ops, path escapes, a write into the log dir, an `out_root`
outside the forge, a missing file, an `inpaint` `src` outside the roots). Measured
on 2026-12-11: 34 probes, 0 FAIL; the length/fill probes read `op_reports` off the
wire (`add_s` 0.4, `max_add_s` 1.3606, `refused` true with its reason, a take
fill's `src_s` and `corr`); the GPU lane passed a free-form combat row (13 gates,
0 failed, LUFS -15.0 at the combat rung) and handed the VRAM back (10 062 MiB free
after each job).
