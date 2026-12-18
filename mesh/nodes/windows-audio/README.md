# audio forge - Windows remote backend (rainbowblock.home.lan)

The Windows half of the audio-forge plan (`docs/AUDIO_FORGE_PROPOSAL.md`):
a ComfyUI **stable-audio-3** backend plus a deterministic DSP editing lane,
behind one MCP door on port 8097, that the Halo portal drives over HTTP. Same
operating shape as the image forge (`deploy/windows-forge`): one door per
forge, no auth on the door (the firewall scopes the port to the portal IP),
lease-aware idle law, autostart task, and a `verify_*.ps1` that is the
definition of done.

The node-side law record ships in this folder as `AUDIO_FORGE.md`: every
phase's measured numbers, and the laws each run paid for. This README is the
install path; `AUDIO_FORGE.md` is why the files look the way they do.

## Prerequisite

The **image kit** (`deploy/windows-forge`) is installed first: it brings
ComfyUI, the CUDA venv and the model-fetch lane to `C:\forge`. The audio forge
**shares that engine and venv** - it adds 3 model rows, 2 pip deps, one door
process, one port. Overlay this folder's files into the same `C:\forge\kit`
directory; `parse_check.ps1` and `tools\fetch_models.ps1` are the identical
files, the rest are new names.

The engine must be ComfyUI >= 0.22.0 (stable-audio-3 nodes are built in -
no custom node installed; this box runs 0.43.0).

## Layout

| file | what |
|---|---|
| `parse_check.ps1` | **run first** (same preflight as the image kit): real PowerShell parser over every `.ps1`, per-line errors, non-ASCII bytes flagged, nonzero exit on failure |
| `audio_files.json` | the audio model inventory, same row schema as `model_files.json`: sections `audio_hf` (the 3.5 GB bring-up trio), `audio_hf_extra` (+9.2 GB base/music tiers), `audio_p1_isolated` (voice engines, own venvs - not fetched by `fetch_models.ps1`) |
| `tools\fetch_models.ps1` | the fetch lane; `-Manifest <this file> -Sections audio_hf,audio_hf_extra`. Public Comfy-Org repos, anonymous, nothing ever deleted |
| `tools\audio_mcp.py` | **the door**: 15 MCP tools on :8097 over stdlib `http.server` - `POST /mcp` (JSON-RPC), `GET /health` (status page), `GET /files/<name>` (fetch a render). GPU tools call the render path verbatim; the 50-op edit/analysis surface runs in-process on CPU; `RENDER_LOCK` + lease-yield + idle supervisor hand the card back |
| `tools\audio_smoke.ps1` | the liveness command: one render per contract kind (9), prints PASS/NOTE rows, exit 0 = the forge generates |
| `audio\kit.py` | the op surface: 50 DSP ops (39 sample-rate aware), `measure`/`analyze`/`compare`/`defects`, the loudness ladder, the contract, `extend_tail`/`inpaint` (the length/fill lanes), `REPORT_OPS` |
| `audio\gm_set.py` | the 35-row Guild Master spec (the contract unit: rows, not workflow JSONs) + the gate law + the colour laws cut on the accepted corpus |
| `audio\gm_ab.py` / `gm_ab.json` | the graph builder (the SA3 node set in code) + the A/B spec: arms, seeds, the 0-GPU replay loop |
| `audio\accepted_corpus.json` / `ops_character.json` | measured tables: 35 accepted rows, 50 ops x 4 signal classes (dry/wet/delta) - the numbers the laws are cut on |
| `audio\verify_dsp.py` | the gate suite (499 gates, 0 failed, ~35 s, 0 GPU) |
| `music\music_render.mjs` + `dom_shim.mjs` + `package.json` | **the P2.5 music lane's renderer**: Node + pinned strudel (`@strudel/core 1.3.0`, `mini 1.3.0`, `webaudio 1.4.0`, `node-web-audio-api 2.3.0`), spec in / raw float WAV + report out. Install: `npm install` **in this folder** (the lockfile pins the versions), and Node >= 24 (this box runs 26). The door spawns it per job with an absolute `node.exe` path; `instruments.json` is the sample registry (`music_sample_register` writes it). The renderer is RAW on purpose - the door repairs, lands the loudness, gates (`AUDIO_FORGE.md`, P2.5) |
| `audio\verify_door.py` | the door as a service: 34 MCP probes over HTTP, refusals included, exit = FAIL count |
| `audio\verify_edit.py` | the editing lane: 14 probes that inject a named defect into accepted audio, ask the live door for the repair chain, and gate the answer (0 GPU) |
| `audio\characterize.py` | regenerates `ops_character.json` / `accepted_corpus.json` when the op surface or the material changes |
| `start_audio_mcp.ps1` / `restart_audio_mcp.ps1` | launch hidden + log; idempotent (port guard), restart needs no admin |
| `register_audio_mcp_autostart.ps1` | **elevated**: user-level task `ai-forge-audio-mcp`, starts the door hidden at logon |
| `firewall_audio_mcp.ps1` | **elevated**: inbound 8097 allowed ONLY from `192.168.1.228` - the door has no auth, the rule is the gate. IP, never a name |
| `verify_audio.ps1` | the definition of done: door replies, 15 tools, the spec's own laws, the op table, the registry, and (`-Full`) the three python suites; (`-Gpu`) one render + fetch |
| `audio_mcp.json` | the door's knobs: `idle_s` (seconds of no GPU work before `POST /free`), `check_s` |

## Steps on a fresh box

One command, then read its output:

```powershell
cd C:\forge\kit
Set-ExecutionPolicy -Scope Process Bypass -Force
.\parse_check.ps1                      # every .ps1 must print PARSE OK
.\install_audio_forge.ps1              # checks -> pip -> models -> firewall -> task -> start -> verify_audio
.\tools\audio_smoke.ps1                # GPU liveness: 9 kinds, exit 0
```

`install_audio_forge.ps1` is the same order the block below spells out
(idempotent; `-CheckOnly` runs every check and changes nothing;
`-SkipModels` / `-IncludeExtra` steer the 12 GB fetch). The manual lane:

```powershell
cd C:\forge\kit
Set-ExecutionPolicy -Scope Process Bypass -Force
.\parse_check.ps1                      # every .ps1 must print PARSE OK

# the two venv deps ComfyUI's requirements do not carry (soundfile 0.14.0,
# soxr 1.2.0 measured here). Bare "python" is the WindowsApps stub: use the venv.
C:\forge\venv\Scripts\python.exe -m pip install -r .\requirements-audio.txt

# 3.5 GB bring-up trio (small_sfx 2165 MB, t5gemma TE 1132 MB, medium 8795 MB
# measured); add -Sections audio_hf,audio_hf_extra for the base/music tiers.
.\tools\fetch_models.ps1 -Manifest C:\forge\kit\audio_files.json -Sections audio_hf

.\firewall_audio_mcp.ps1               # elevated (self-elevates)
.\register_audio_mcp_autostart.ps1     # elevated
.\start_audio_mcp.ps1                  # logs: C:\forge\logs\audio_mcp.log

.\verify_audio.ps1 -Full               # ALL PASS is the definition of done
.\tools\audio_smoke.ps1                # GPU liveness: 9 kinds, exit 0
```

`verify_audio.ps1` reads the autostart task and the firewall rule, so those two
elevated steps must have run (a headless UAC prompt dies with "The operation
was canceled by the user" - run them from an elevated shell).

## Verify from the portal (halo.home.lan)

```bash
curl -s http://rainbowblock.home.lan:8097/health         # tools, VRAM MiB, ops, contract, ladder
curl -s http://rainbowblock.home.lan:8188/system_stats   # the shared engine
```

To point the portal's own agent at the door, add an MCP row (the portal's
config, not a UI page):

```json
"audio-mcp": { "type": "remote", "url": "http://rainbowblock.home.lan:8097/mcp" }
```

No token: the door is unauthenticated by law and the firewall scopes it to the
portal IP. Never paste a token into a kit file (`tests/test_windows_forge.py`
scans for credential material; the same law covers this kit).

## Mesh registration (the node's own service registry)

The mesh door on the node is **meshd** (`mesh/meshd`), and it publishes
`C:\forge\etc\services.json` verbatim: `node_services` = registry rows vs
reality (TCP probe + `drift` when an `enabled` row's port is closed),
`mesh_service` = start/stop by the row's `launcher`/`port`, `node_caps` =
service cards. So a service is announced by **adding its row** - meshd reads
the registry per request, no rebuild, no restart:

```json
{
  "id": "audio-mcp",
  "display": "audio-forge MCP door (stable-audio-3 renders + deterministic DSP edit lane, python app)",
  "kind": "gateway",
  "launcher": "C:\\forge\\kit\\start_audio_mcp.ps1",
  "task": "ai-forge-audio-mcp",
  "port": 8097,
  "bind": "0.0.0.0",
  "auth": "none; firewall gates to portal IP 192.168.1.228",
  "health": "GET http://127.0.0.1:8097/health (tools, VRAM MiB, lease, ops count, contract, ladder)",
  "idle": { "policy": "no VRAM when idle: renders take the RENDER_LOCK, yield on a mesh lease and POST /free after audio_idle_s with an empty queue; the 50-op edit surface is CPU-only. mesh_service stop mid-render kills that render" },
  "config": "C:\\forge\\kit\\audio_mcp.json",
  "logs": "C:\\forge\\logs\\audio_mcp.log + audio_mcp.err.log",
  "status": "enabled"
}
```

Measured on RainbowBlock (2026-12-11, meshd 0.3.2): `node_services` reports
`audio-mcp port 8097 status enabled observed running drift=False`, and
`mesh_service {id: "audio-mcp", action: "status"|"start"}` answers
`state: running` (the launcher's port guard makes start idempotent).

**Cards are the open half.** `node_caps` builds cards from two hardcoded
sources - the image forge's `forge_caps` at :8096 and the router's model ids -
so the audio forge has **0 cards** until `mesh/meshd/src/main.rs` grows an
audio lane (see `docs/AUDIO_FORGE_PROPOSAL.md` sec 5, P3). Until then the
registry row is the advertisement, and `mesh.place` cannot route by capability.

## Laws this kit encodes (each measured, each a gate)

- **The contract is a WAV contract**: 48 kHz, PCM_16, mono one-shots, stereo
  loops, ceiling **-0.9 dBFS** (true peak measured), and a per-kind LUFS
  ladder - combat/shout -15, spell/die -16, step -17, loot -18, stairs -19,
  rustle -21, ambient -22, tolerance 1.5 dB. Every render is gated against it;
  the gate answers print the measured value next to the requirement.
- **A row's spec is the contract unit** (not a workflow JSON): the graph is
  built in code from the row, so a new kind is a data row, not a graph edit.
- **Nothing ships without a before/after measure.** Every op prints
  `kit.compare` (metrics, new/fixed defects, verdicts, band deltas); an op that
  cannot show its own improvement does not ship.
- **An op that measures its own work returns `(y, report)` and the report
  travels to the caller** (`REPORT_OPS`, `apply_op(report_out=)`,
  `chain(reports=)`, the door's `op_reports`). A refusal that never leaves the
  process cannot be acted on.
- **Honesty caps**: a length ask past what the asset can gain lands SHORT and
  reports `max_add_s`/`short_s`; an asset with no decay is REFUSED with a
  reason (re-render), never stretched into artifacts.
- **A join must never add**: crossfades in the edit lanes are equal GAIN
  (`lo + hi = 1`). The loop law's equal-POWER crossfade filled a hole and
  landed +0.85 dBFS on a file whose ceiling is -0.90: clipping bought with a
  repair.
- **Two probes are honesty gates on purpose** (dropout under declick/declip, a
  tonal hum bed): the door must keep reporting the defect, never claim it away.
- **Idle law**: the door never holds the GPU - `RENDER_LOCK`, lease-yield
  (a committed mesh lease makes it refuse GPU work at once) and an idle
  supervisor that `POST /free`s ComfyUI. Idle services return RAM/VRAM.
- **Never delete model weights** under `C:\forge\ComfyUI\models`; disk is
  cheap, deletion is the owner's call.
- **PS 5.1 and pure ASCII** (the image kit's three run-failure lessons apply
  verbatim to the six `.ps1` files here): no ternary, no `??`, one-line
  expressions inside `throw(...)`, `Language.Parser]::ParseInput` for the
  preflight.

## Building a NEW audio forge MCP on another box

What is engine-agnostic, so it is reused verbatim:

- `audio\kit.py` - the ops, the contract, the ladder, `measure`/`compare`/
  `defects`. Any 48 kHz PCM source can be edited and judged by it.
- `audio\gm_set.py`'s **row schema** - a kind row is `{id, kind, len_s, lufs,
  prompt, takes, gates, band floors, centroid window, ...}`. Write your own
  rows; the colour laws are **cut from your accepted corpus** (accepted x
  [1/4, 4] centroid, x 0.6 audibility band floors, x 0.3 voice-body rows), so a
  new project inherits the method, not Guild Master's taste.
- `tools\audio_mcp.py` - the door template (transport, `/health`, `/files`,
  `RENDER_LOCK`, lease-yield, path sandbox for op params, refusal shapes).
- the three suites' shapes - a gate suite, a door-over-HTTP suite, an
  edit-lane suite that injects defects and gates the repair.
- the six PS glue scripts, `parse_check.ps1`, the firewall/task/idle laws.

What is engine-specific, so it is the swap:

- the graph builder in `audio\gm_ab.py` (the stable-audio-3 node set:
  `CheckpointLoaderSimple` + `CLIPLoader(t5gemma, type=stable_audio)` +
  `CLIPTextEncode` x2 + `EmptyLatentAudio` + `KSampler` + `VAEDecodeAudio` +
  `SaveAudio`). A new engine = a new graph builder + its measured VRAM/wall
  table (P0.2's method: probe, sample `nvidia-smi` at 1 Hz, print peak MiB).
- the model inventory rows (`audio_files.json`), the ladder values, the
  accepted corpus, the prompt law.
- isolated venvs for anything that pins a different numpy (voice engines, MOSS:
  `C:\forge\venv_voice\*`, never the forge venv).

## Notes

- **11 GiB card (RTX 2080 Ti, sm_75).** Measured render budget for the SA3
  graph: `small-sfx` fits with room, `medium` fits at 7022 MiB peak. One GPU,
  so renders serialize on `RENDER_LOCK`; the edit/analysis surface is CPU-only
  and never queued behind a render.
- **VRAM units**: ComfyUI's `/system_stats` reports **bytes**; the door
  converts to MiB once, in `engine_status`, and the gates assert the MiB range.
- **ComfyUI has no authentication**; inbound 8097 (and 8188) are firewalled to
  the portal IP alone. The rule pins the **IP**, not `halo.home.lan`: a name rule
  freezes the IP it resolved at add time and breaks silently when the lease
  moves.
- **Names**: use the router DNS names - `halo.home.lan` (portal),
  `rainbowblock.home.lan` (this node). Measured 2026-12-11: `*.home.lan` answers
  with one clean A record, while `*.local` answers with a **global IPv6 first**
  (`halo.local` -> `2601:602:...` then `192.168.1.228`) and Windows prefers
  IPv6 - that is the stall. Machine settings still pin the static-lease **IP**
  (`192.168.1.228` in every firewall rule): a name rule freezes the IP it
  resolved at add time, and the firewall does not speak mDNS.
- **File encoding**: every `.ps1` here is pure ASCII, no BOM, LF, PS 5.1
  syntax only - the portal test (`tests/test_windows_audio.py`) keeps it true.
- **Licensing**: the Comfy-Org stable-audio-3 repacks are public, no HF login
  (Stability AI Community License + Gemma ToU for the t5gemma text encoder).
- **Node rank**: this node is a MINOR ASSISTANT until the GPU upgrade - idle
  services return RAM/VRAM, and the portal's brain never gets swapped for
  forge work.
