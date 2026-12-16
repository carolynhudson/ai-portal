# Audio Forge - game sound on the Windows node (proposal + status, 2026-12-11)

The audio half of the forge plan: the portal drives a **ComfyUI stable-audio-3**
engine plus a **deterministic DSP editing lane** on rainbowblock.home.lan over one
MCP door (`http://rainbowblock.home.lan:8097/mcp`). Same operating shape as the
image forge (`docs/IMAGE_FORGE_PROPOSAL.md`): one door per forge, engine
behind a firewall gate, lease-aware idle law, autostart task, and a
`verify_*.ps1` that is the definition of done.

**Status: P0 is done and measured.** The kit lives in
`mesh/nodes/windows-audio/`; the node-side law record (`AUDIO_FORGE.md`) ships
inside it, with every phase's numbers. This doc is the portal-facing summary:
what the door answers, what is proven, what is open. Nothing here is claimed
without a gate that prints the measured value.

## 1. Measured ground (RainbowBlock, 2026-12-11)

| signal | value |
|---|---|
| engine | ComfyUI 0.43.0, torch 2.14.1+cu130, RTX 2080 Ti 11264 MiB (sm_75) |
| SA3 fit (P0.2, probed at 1 Hz) | `small-sfx` fits with room; `medium` fits at **7022 MiB peak** |
| door | 15 MCP tools, :8097, stdlib `http.server`, no auth (firewall = the gate) |
| op surface | **50 ops** (39 sample-rate aware), **8** report-carrying (`REPORT_OPS`) |
| spec | **35 rows**, 9 kinds, 7 rooms, 18 styles |
| gate suite | `audio\verify_dsp.py` **499 gates, 0 failed**, ~35 s, 0 GPU |
| door suite | `audio\verify_door.py` **34 probes over HTTP, 0 FAIL** (refusals included) |
| editing suite | `audio\verify_edit.py` **14 probes, 0 FAIL, 0 GPU** |
| liveness | `tools\audio_smoke.ps1`: **9 of 9 kinds rendered** in 39 s, exit 0 |
| mesh | registry row live: `node_services` reports `audio-mcp 8097 running drift=False`; `node_caps` has **0 audio cards** (see sec 5, P3) |

## 2. What the owner asked (the ear verdicts that shaped the laws)

The owner listens and names the defect; the kit turns each verdict into a
measurable gate:

- `adv_hurt`: crunch plus a delayed *errghh* (heavy) / softened thwack with
  *mmpth* (light) - **not an animal**. Layered row: body + voice layer.
- `amb_forest`: light wind in branches, occasional bird at random intervals,
  **no cicadas**.
- `amb_tavern`: indiscernible talking, room systems audible, source far away,
  a little chorus.
- `stairs_stone`: accepted as-is (the reference for the material laws).
- weapons: sword = "sharp but dampened clang", shield = "short wood thunk",
  hit-monster = "dampened clang mixed with a thwack".
- **the length ask**: "an animation is 1.9 s and the asset is 1.5 s" - which
  became the length/fill lanes (sec 3.4).
- **the durability ask** (this doc's reason to exist): keep the code and the
  learning in the portal's project, so the next model can jump into the audio
  forge MCP and make good sound fast, and so a new audio forge can be built
  and deployed on another box.

## 3. Design

### 3.0 Principles (each traces to a measured gap)

* **The gate is the contract.** A render is shippable only if its measured
  numbers pass its own row's gates, and the answer prints `measured` next to
  `req`. A PASS with no numbers is a claim, not a measurement.
* **An op prints before/after through `kit.compare`; an op that cannot show
  its own improvement does not ship.** (Executed: 14 defect-injection probes.)
* **A report that never leaves the process cannot be acted on.** Ops that
  measure their own work return `(y, report)`; `REPORT_OPS` names them,
  `apply_op(report_out=)` / `chain(reports=)` collect, the door answers
  `audio_edit` with `op_reports`.
* **Honesty caps.** A length ask the asset cannot gain lands SHORT and reports
  `max_add_s`/`short_s`; an asset with no decay is REFUSED with a reason
  ("re-render"), never stretched into artifacts.
* **A join must never add.** Edit-lane crossfades are equal **GAIN**
  (`lo + hi = 1`), not the loop law's equal POWER: measured **+0.85 dBFS** on a
  file whose ceiling is **-0.90** - clipping bought with a repair.
* **Colour laws are cut on the accepted corpus**, never invented: centroid
  window = accepted x [1/4, 4]; band floors = accepted x 0.6 (audibility rows)
  / x 0.3 (voice-body rows). A new project re-cuts them on its own corpus.
* **Deterministic work is door-side, not inside a graph.** The 50 ops run on
  CPU, in-process, are testable, and never queue behind a render.
* **Idle law + lease law**: one GPU, `RENDER_LOCK`, yield on a mesh lease,
  idle supervisor `POST /free`. Idle services return RAM/VRAM.
* **Honesty gates are probes too**: two of the 14 (a dropout under
  declick/declip, a tonal hum bed) require the door to KEEP reporting the
  defect. An op that claims a defect away is worse than one that cannot fix it.

### 3.1 Architecture

```
portal (halo)  --MCP over HTTP-->  audio-mcp :8097  (tools/audio_mcp.py)
                                     |  GPU tools -> ComfyUI :8188 (SA3 graph, built in code)
                                     |  CPU tools -> audio/kit.py (50 ops) + audio/gm_set.py (gates)
                                     |  lease     -> C:/forge/etc/mesh_leases.json (read-only)
                                     |  autostart -> task ai-forge-audio-mcp
                                     |  gate      -> firewall 8097 from 192.168.1.228 only
meshd :8092  <-- services.json row --+  (node_services / mesh_service see it; cards are open)
```

The engine is shared with the image forge (one ComfyUI, one venv). The door is
a second process, so the image forge and the audio forge are separate doors
with separate idle laws.

### 3.2 Tool surface (15 tools, read `audio_caps` first)

`audio_health`, `audio_caps`, `audio_laws`, `audio_ops`, `audio_validate_spec`,
`audio_generate`, `audio_render_row`, `audio_replay`, `audio_edit`,
`audio_loop`, `audio_place`, `audio_analyze`, `audio_compare`, `audio_getfile`,
`audio_free`. Every GPU tool takes a lease-shaped path and returns the gate
table; every CPU tool answers in-process. Refusals are structured (reason,
sandbox, cap), never a stack trace.

### 3.3 The contract unit is a row, not a workflow JSON

The image forge's unit is a workflow JSON in `workflows/`. Sound has no such
graph vocabulary, so the audio forge's unit is a **spec row**
(`audio/gm_sfx.json`, `audio/gm_ab.json`): kind, length, LUFS rung, prompt
law, takes, gates, band floors, centroid window, room, style. The SA3 graph is
**built in code** from the row (`audio/gm_ab.py`), which is why a new kind is a
data row and a new engine is one file, not a graph migration.

The asset contract: 48 kHz, PCM_16, mono one-shots, stereo loops, ceiling
-0.9 dBFS (true peak measured), per-kind LUFS ladder (combat/shout -15,
spell/die -16, step -17, loot -18, stairs -19, rustle -21, ambient -22),
tolerance 1.5 dB.

### 3.4 The editing lane (this is what makes the forge useful at 0 GPU cost)

50 measured ops (`audio/ops_character.json`: 50 x 4 signal classes, dry/wet/
delta). The lanes that came out of the owner's asks:

* **loudness**: `mix_level` puts a row on its rung at the ceiling (measured:
  35/35 rows, per-kind spread 0.00-0.30 dB, loudest peak -0.90 dBFS).
* **repair**: `declip`, `declick`, `highpass`, `denoise`, `hum` lanes - each
  gated on the metric that moves that defect (`floor_db` for hiss, not `hfn`;
  a SPARSE 80 Hz-spaced bed for hum injection, because a single sine is inert
  to `hum_excess_db`).
* **length**: `extend_tail` splits at the peak's -18 dB crossing and
  WSOLA-stretches only the audible decay, crossfade folded into the factor:
  `step_walk` 24000 -> 43200 frames on a +0.4 s ask, **955-sample attack
  bit-identical (max diff 0.0)**, peak unmoved, `compare` CLEAN.
* **fill**: `inpaint` heals a masked span from the neighbour (0.212 s on
  `step_walk`) or from a sibling take aligned by cross-correlation (0.3227 s
  on `step_walk_pair`, correlation reported). A 12 ms dropout -> 0.04 ms
  longest zero run, `dropout` in `fixed_defects`, FAIL -> CLEAN, peak kept.
* **loops**: `loop_close_best` + the seam gates (all four ambience loops CLEAN).

Two measured hazards are built in, because they shipped defects before they
were understood: a WSOLA output's last window is window-sum **digital
silence** (padding with it produced `dropout` HARD rows at 48-75 ms), and an
equal-POWER join **adds** on in-phase material.

### 3.5 What the portal can ask for today

Generate a row (`audio_generate` / `audio_render_row`, verdict + gates + path),
iterate a prompt/model A/B at 0 GPU (`audio_replay` over the recorded
`C:\forge\logs\gm_ab-*.json`), edit (`audio_edit` with an op chain and
`op_reports`), close a loop (`audio_loop`), place a layer in a bed
(`audio_place`), measure (`audio_analyze` / `audio_compare`), and release the
card (`audio_free`). Fetch the WAV with `GET /files/<name>`.

## 4. Acceptance anchors

1. `verify_audio.ps1 -Full` - ALL PASS (door replies, 15 tools, the spec's own
   laws, the op table, the mesh registry, then the three python suites).
2. `audio\verify_dsp.py` - 499 gates, 0 failed, 0 GPU.
3. `audio\verify_edit.py` - 14 probes: each named defect is injected into
   ACCEPTED audio, the live door is asked for the chain, and the repair is
   gated by `compare`; two probes are honesty gates. Evidence in
   `C:\forge\ComfyUI\output\gm_edit\<run>\`.
4. `audio\verify_door.py` - the door over HTTP, refusals included.
5. `tools\audio_smoke.ps1` - 9 kinds rendered; NOTE rows are material, not
   noise (this seed's free-form 3 s `rustle` ends mid-decay: a
   `truncated_end` soft row - exactly the argument between the length lane and
   a re-render).
6. `tests/test_windows_audio.py` (this repo) - the kit's laws, enforced on the
   repo copy: ASCII/5.1, the contract and the ladder, the inventory schema,
   the door law, the report-travel law, the honesty cap, the equal-GAIN join,
   no secrets, no weights, the mesh registration row, and the length/fill
   lanes executed on synthetic material with no GPU.

## 5. Phases

* **P0.1-P0.3c DONE** - fetch (3/3 rows at declared sizes), the render budget
  measured, the 50-op kit with 499 gates, the 35-row Guild Master set
  (35/35 pass their gates), the four ambience loops CLEAN.
* **P0.4 DONE (2026-12-10, 2026-12-11)** - the repair/loop lanes, then the
  length/fill lanes with the honesty cap, the refusal, the equal-GAIN join and
  the report-travel plumbing.
* **P0.5 DONE** - the smoke (9 kinds, NOTE/`-Strict` law).
* **P0.6 DONE** - the door on :8097, the firewall gate, the autostart task,
  the registry row, 34 over-the-wire probes.
* **P0.7 (open, node side)** - the render round on the **51 replay findings**
  (band floors / centroid windows that reject accepted-grade material) plus
  the smoke's material rows: free-form `rustle` renders a low rumble (84.3 %
  low-band energy vs the 66.46 dominance limit) and ends mid-decay; free-form
  12 s `ambient` draws `noisy_transition`/`hum` soft rows. Method: 0-GPU
  iteration via `audio_replay` first, then targeted re-renders; decide per row
  (prompt law, ladder/dose change, or an edit-lane repair).
* **P1 (open, node side)** - the voice lane: Chatterbox, Kokoro, Fish S2-Pro
  INT8, MOSS-VoiceGenerator and the ported DSP, each in an **isolated venv**
  (`C:\forge\venv_voice\*`; MOSS pins numpy 1.26, the forge venv is numpy 2.5 /
  py3.13), each behind an audition gate (recall / low-pass / cpp).
* **P2 (open, portal side)** - the portal consumes the door: an MCP row for the
  portal's own agent (`{"type": "remote", "url": "http://rainbowblock.home.lan:8097/mcp"}`),
  and the portal's game-asset pipeline (the same way it consumes the image
  forge) - requests a kind, gets the gate table + the WAV, keeps the verdict.
* **P3 (open, mesh)** - `mesh/meshd` grows an audio lane in `normalize_cards`:
  fetch `audio_caps` from :8097 and emit `kind: "audio-forge"` cards (honest
  per-kind VRAM floors from the P0.2 table, `idle_policy: {lease_yield: true,
  free_after_s: 600}`, `state` from the door's queue, `pack: null` per the
  nullable-pack law, bench #44). Until that lands, the registry row is the
  advertisement and `mesh.place` cannot route by audio capability.
* **P4 (open, deploy)** - a second box runs `mesh/nodes/windows-audio` from this
  repo (the kit's steps) and registers its own registry row; the portal learns
  two audio nodes from `node_services`.

## 6. Decisions the owner owes

1. **Merge and push**: `mesh/nodes/windows-audio/`, `tests/test_windows_audio.py`
   and this doc are prepared on the node's clone of `ai-portal` (remote
   `cortana@halo.home.lan:/home/cortana/ai-projects/ai-portal`). Node law:
   commit yes, push no - the push gate is the portal's.
2. **P3**: approve the meshd audio-card lane (Rust, portal-owned; build with
   `cargo build --release` in `mesh/meshd`, stage with
   `deploy/windows-agent`'s `deploy_meshd.ps1` pattern).
3. **P2**: add the door to the portal's MCP list (no UI page exists for it; it
   is a config row, like the agent kit's `halo-kb` door).
4. **A git remote for the node's kit repo** (`C:\forge\kit` has none): the kit
   is the live source of the deploy folder; without a remote the merge is a
   manual copy, which is how drift starts.
5. **The 1.3 GB duplicate safetensors** at the `C:\forge\ComfyUI\models` root:
   deletion is the owner's call (the kit never deletes weights).

## 7. Honest limits

* **One 11 GiB card, and this node is a MINOR ASSISTANT** until the GPU
  upgrade: renders serialize (`RENDER_LOCK`), and the node never swaps the
  portal's resident model for forge work.
* `medium` fits (7022 MiB measured) but leaves no room for a second resident;
  long-form work beyond ~120 s is unmeasured on this card.
* The SFX lane is stable-audio-3 `small-sfx`/`medium` only; voice is P1 and
  unbuilt. The reprompt text encoder is deliberately not installed (the
  contracts supply prompts, so its 4 GB and its VRAM are not paid for).
* The 499 gates measure the kit, not the game: the rows pass their own gates
  and the owner's ears remain the final verdict (the ear verdicts above are
  how the laws were cut, and new ones will cut more).
* Colour/band laws are **relative to the accepted corpus**. A brand-new kind
  with no accepted sibling has no colour law - it gets the ladder and the
  defect gates only, until a take is accepted.
* The door has **no authentication**: the firewall rule is the gate, pinned to
  the portal's static-lease **IP** (a name rule freezes the IP it resolved at
  add time and breaks silently).

## 8. Sources

* `mesh/nodes/windows-audio/AUDIO_FORGE.md` - the node's law record: phases,
  measured tables (P0.2 VRAM/wall, the 50-op character table), and the
  lessons with the runs that cost them.
* `mesh/nodes/windows-audio/README.md` - install steps, mesh registration row,
  the reuse/swap list for building a NEW audio forge MCP.
* `C:\forge\ComfyUI\output\gm_sfx\` - the 35 accepted files (every probe's
  subject); `gm_edit\<run>\` - the injection/repair evidence;
  `C:\forge\logs\gm_ab-*.json` - the A/B evidence `audio_replay` reads.
* `docs/IMAGE_FORGE_PROPOSAL.md`, `docs/NODE_CONTRACT.md`,
  `docs/mesh-forge-enroll.md` - the shape this kit follows.
