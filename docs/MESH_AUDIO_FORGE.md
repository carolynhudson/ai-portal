# Audio forge on the mesh — the door, the registry row, the install lane

The audio forge is a second forge on the Windows node (RainbowBlock, RTX
2080 Ti): ComfyUI stable-audio-3 behind its own MCP door, for game sound
work (generation, a deterministic 51-op DSP edit lane, per-kind loudness
and colour laws). This doc is the mesh-side registration lane: how the
portal and any mesh node find the door, install it, and wire it to agents
— the audio sibling of `IMAGE_FORGE_PROPOSAL.md`, with the kit's own law
record in `mesh/nodes/windows-audio/AUDIO_FORGE.md`.

## The door

One process, three routes: `POST /mcp` (MCP tools: generate, edit,
analyze, ops, health), `GET /health`, `GET /files/<name>` (generated WAVs).
It carries **no authentication by design** — the node's firewall rule
gates port 8097 to the portal IP only (`firewall_audio_mcp.ps1`; keep the
IP, never a name: a name rule freezes the IP at add time). The same law
as the image forge door:8096. The door obeys the node's lease law: it
yields GPU work to a committed mesh lease and POSTs `/free` to ComfyUI
when idle, so an idle audio forge returns the card.

## Discovery: the registry row, not a second forge URL

The portal has one remote-forge setting (`remote_forge_url`) and derives
the node's meshd/router ports from it. That is a single-entry shape; the
mesh already has the multi-service answer, and this is the lane:

* the node keeps a **service registry** (`C:/forge/etc/services.json`,
  published by meshd): one row per service — id, kind, launcher, task,
  port, auth, health URL, idle policy. The audio door is one row
  (`"id": "audio-mcp"`, port 8097);
* `mesh_status` (MCP, ONE-token bearer) returns those rows with an
  `observed` field per row (meshd's TCP probe), so the portal sees
  enabled-and-running, enabled-and-down, retired;
* `meshplace` (portal) already calls `mesh_status` on every known door
  for leases; it now harvests the rows from the **same call** — one door,
  one status call. `meshsvc.services()` shows them beside the cards to
  every door-authenticated identity;
* meshd 0.3.2 cards are schema v0 (`service`/`kind`/`state`): the door's
  card view maps `service→id`, `kind+service→display`, `state→health`
  (the P3 mapping). The audio forge has **no cards** until meshd grows
  the card lane for audio (NODE_CONTRACT P3) — the registry row is the
  honest announcement surface today, and that is stated, not hidden.

So "add the audio forge to the mesh" on a node is a data edit: the
services.json row. No portal setting per service, no rebuild.

## The agent lane — the tree, not the wiring (harness bootstrap law)

Harness config stays **one door and one token** (the `halo-kb` row): the
mesh answers inventory at runtime, so the audio door is reached through
the one door it is announced behind:

* `mesh_services {node: "rainbowblock"}` — the row is the discovery:
  `audio-mcp`, port 8097, state `running` (meshd's TCP probe observed);
* `mesh_call {door: "rainbowblock/audio-mcp", tool: "audio_caps"}` —
  omit `args` first and the door's schema arrives **on demand** (the
  tree, not the deluge); the first call a new model should make is
  `audio_caps`: contract, loudness ladder, per-kind colour laws, and
  the prompt law ("name the sources, not the register"), so the next
  model can make good samples without reading this doc.

Why the door is **not** a standing harness MCP row: the door has 51 ops
and its `tools/list` measures **2,199 tokens** of passive load (meshd's
door-price pass, 2026-12-15) that occupies every model request's
context (the KV cache amortizes the prefill, never the *space* — the
door-price law). Wiring it into every agent's window is exactly what
the tree lane exists to avoid. Measured
live 2026-12-15: `audio_caps` answered through `mesh_call` with zero
extra passive schema.

Owner opt-in only — one dedicated, large-context audio session — is the
direct remote MCP entry, no header, no token: the door has no auth and
the firewall is the gate (name law: `.home.lan` references; the rule
keeps the static IP):

```json
"mcp": {
  "audio-forge": { "type": "remote",
                   "url": "http://RainbowBlock.home.lan:8097/mcp" }
}
```

## Install on a fresh node

`mesh/nodes/windows-audio` is the whole kit (door, op kit, specs, manifests,
suites, PS glue, law record). The executable lane is
`install_audio_forge.ps1` — idempotent, `-CheckOnly` for the audit pass:

1. the image forge is the precondition (same ComfyUI + venv; SA3 needs
   ComfyUI >= 0.22.0) — run `windows-forge\install_forge.ps1` first;
2. pinned venv deps from `requirements-audio.txt` (numpy, scipy,
   soundfile, soxr at the versions the 507 kit gates run against);
3. models from `audio_files.json` via `tools\fetch_models.ps1 -Manifest
   ..\audio_files.json -Sections audio_hf` (public HF repos, anonymous;
   nothing is ever deleted);
4. the firewall gate + the autostart task (both self-elevate — owner
   UAC), then the door + engine start;
5. `verify_audio.ps1` ALL PASS is the definition of done, and
   `tools\audio_smoke.ps1` proves GPU liveness across the nine kinds.

Then the mesh half: the services.json row (above), and meshd enrollment
via the kit's mesh lane (`mesh_selfheal.ps1` — a bare cert copy yields
401; enroll, do not paste).

## Gates this lane ships with

`tests/test_meshplace.py` (registry rows ride the status call),
`tests/test_meshsvc.py` (v0 card mapping + rows shown to door-authed
identities), `tests/test_windows_audio.py` (the kit ships the installer
and the pins, pure ASCII, PS 5.1, no secrets). Node-side truth:
`install_audio_forge.ps1 -CheckOnly` prints PASS/FAIL per precondition
with measured values.
