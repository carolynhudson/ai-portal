# MESH_SERVICE_BROKER — authenticated discovery & credential brokering (mesh P4)

An authenticated mesh device can enumerate the mesh's services and
retrieve credentials it has already been granted, without the owner
copy-pasting tokens onto the box. The portal MCP door (`/api/mcp`) is
the broker; the hub stays a zero-knowledge ciphertext store.

## The three laws

1. **Enumeration is door-authenticated only.** A service inventory is
   an attack-surface inventory. It is served to identities the mesh
   already vouches for — the hub's mesh-CA TLS lane (leaf on every
   call) and the portal door's bearer token — never on an open port.
2. **Fetch is allowlist-gated by the owner.** `mesh_fetch` serves a
   record only if the portal can decrypt it **and** the owner named it
   in the portal setting `mesh_agent_secrets` (Settings page; default
   empty: no record is fetchable until the owner says so). Issuing is
   never a mesh tool: an identity that mints its own tokens is a
   privilege-escalation loop, so issuance stays behind the portal's
   confirm-gate (`Settings → Agents`, `tools/issue_agent_token.py`).
3. **The hub stays zero-knowledge.** Brokering is a `meshctl` age
   ciphertext record with a recipient ACL. No server-side authority
   is added. The audit names records and sizes, never values.

## Door tools (read scope; `app/core/kb_mcp.py` → `app/core/meshsvc.py`)

* `mesh_services` — hub nodes (name, roles), meshd doors with service
  cards (`id, display, health, pref, auth`), hub-visible records
  (names, kinds, recipients — **never values**), and `fetchable`: the
  live allowlist. Every lane degrades with its own reason, like every
  mesh card.
* `mesh_fetch {name}` — the cleartext of one allowlisted record. A
  non-allowlisted name refuses with the law, not a 404; audit events:
  `mesh.fetch` / `mesh.fetch.denied` / `mesh.fetch.fail` (name + size
  only).

## Delivery at issue ("where does the new token go?")

Issuing with `deliver_to` (Settings route) or `--deliver-to <node>`
(CLI) feeds the cleartext — the one response that ever carries it —
into `meshhub.put` as record **`agent-token-<identity>`**, addressed
`--to` the node. `encrypt_for` adds the owner, so the ACL is
`{halo, node}`. Delivery failure never fails the issue: the paste
path stays intact (file-fallback law preserved).

Box side, the proven hub-first pattern:

```
meshctl get agent-token-rainbowblock-forge-2   # -> the bearer token
```

Paste targets stay valid: the peer's `opencode.json`
`mcp` block `Authorization: Bearer` (URL
`http://192.168.1.228:8090/api/mcp`). A launcher can fetch
hub-first and fall back to a file, exactly like
`start_forge_router.ps1` does with `subagent-key`.

## Revocation semantics

* **The security act:** `agents.revoke` (Settings → Agents) — the
  door stops accepting the token immediately (`last_seen` was the
  liveness proof; `0.0` meant "the config never picked the token up").
* **Store hygiene, automatic:** revoke also `meshhub.rm`s
  `agent-token-<identity>` so the revoked token stops being
  fetchable. Hub failures never block the door revocation
  (`hub_record.note` names the residue).
* **Rotation:** revoke → re-issue (with `deliver_to`), node
  re-fetches. The age identity is stable; grants ride the pubkey.

## Scope rules (unchanged, enforced by `app/core/kb_http.py`)

* `mesh_services` / `mesh_fetch` are **read-scope** tools: visible and
  callable by any valid token; `tools/list` filtering hides nothing
  new for read identities, and scope refusals name the scope.
* Destructive hub verbs (`put/rm/share`) are **not door tools**. The
  portal performs `put`/`rm` on its own issue/revoke flow only,
  behind the confirm-gate.
* Portal-session (browser) callers keep full tool scope, as before.

## Files

| File | Role |
| --- | --- |
| `app/core/meshsvc.py` | services/fetch/deliver/undeliver + the laws |
| `app/core/kb_mcp.py` | the two door tools + dispatch (lazy mesh import) |
| `app/core/kb_http.py` | scope table (`READ_TOOLS` += mesh tools) |
| `app/core/portalsettings.py` | `mesh_agent_secrets` (spec + slug validation) |
| `app/main.py` | issue `deliver_to` / revoke `hub_record` |
| `tools/issue_agent_token.py` | `--deliver-to`, `meshctl get` hint |
| `tests/test_meshsvc.py` | the pins below |

## Pins (`tests/test_meshsvc.py`)

* the empty default fetches nothing; the allowlist names slugs only;
* `mesh_fetch` serves an allowlisted record and refuses a
  non-allowlisted one, naming the law;
* `mesh_services` degrades per lane (hub down, door down) and never
  lists a value;
* `mesh_services(brief=true)` is markedly cheaper than the full view
  (counts per kind + rows, no card bodies, hub names only); `node`/
  `kind` filter to one door / one kind;
* a read token sees both mesh tools at `tools/list`;
* issue with `deliver_to` puts record `agent-token-<name>` addressed
  to the node; a hub failure does not fail the issue;
* revoke rm's the record and reports the outcome.

## Harness bootstrap law (owner 2026-12-13)

The open question the owner asked: how does a harness (opencode, or any
MCP client) reach the mesh's services **without** the operator editing
harness settings every time the mesh changes? The answer the mesh shape
already implies, made explicit:

1. **The harness config is ONE door and ONE token.** The `halo-kb`
   entry: the portal's MCP URL and the issued token. No service URLs,
   no ports, no per-service rows in harness config, ever.
2. **The mesh answers inventory at runtime.** `mesh_services` is the
   tool: hub nodes, each door's service cards, and every node's
   announced registry rows (id, kind, port, observed state). Small
   models call `brief=true` (counts + rows — measured ~3x+ smaller
   than the full view); `node`/`kind` filter further. A service added
   to a node's `services.json` is discoverable through the door the
   day it exists — no harness edit. The portal site shows the same
   announcement (`/place`, "announced" chips).
3. **Credentials are a lane, not a config.** `mesh_fetch` serves
   owner-allowlisted hub records; issuance stays a portal-owner act
   behind the confirm-gate. The auth/issuance surface is exactly the
   "special-purpose service" the owner allows: it lives on the portal,
   independent of the mesh, and it speaks through the same one door.
4. **The door itself is mesh-visible.** `halo-kb` is a registry row on
   halo (announced, never a credential), so a harness can DISCOVER the
   door from any node it can reach — the bootstrap is one URL + one
   token, and everything behind it is data.
5. **Tool schemas are a tree, not a deluge (P5, `mesh_call`).** Edge
   models make passive load the scarce resource: every connected MCP
   server's `tools/list` rides EVERY request. Measured 2026-12-13:
   halo-kb ~1,490 tokens; audio-mcp ~2,200; forge-mcp ~1,310; meshd
   ~710–1,000. A harness wired to every door pays ~6,700 tokens of pure
   schema — a third of a 20k-context edge model's window. The acceptance
   run (2026-12-14) refined the mechanism, honestly: llama-server DOES
   report prompt-cache reads (2,259–4,434 tokens on later steps), so the
   local engine amortizes the *prefill*. What it cannot amortize is
   **space** — the schema occupies the window on every step, and on an
   8k edge model that is a fifth of the window, permanently. That is the
   cost the tree pays for, not the CPU. So:
   connect ONE door; `mesh_services(brief)` lists the roots (~2 KB);
   `mesh_call(door, tool)` reaches through — args omitted returns the
   target's schema as a result, and results are capped (`max_chars`,
   default 6000, ceiling 20k) with truncation stated, never silent.
   A door is `node` (its meshd door), `node/<row-id>` for a service the
   node announced (`rainbowblock/audio-mcp` → its row port) or
   `node:<port>` — and the HOST always comes from the mesh's own
   announcement, so the proxy's reach is exactly what the mesh
   advertises: a spec names a row, it can never smuggle in a host, and
   an unannounced port is refused by name. A row observed as not-running
   degrades with the start lane named (`mesh_service`, write scope). When
   a door answers a bad call in prose (`ValueError: ... needs a prompt`,
   `isError`), the shared lane keeps the WORDS and the proxy returns them
   with the tool's schema in one answer — the fix arrives with the
   complaint, not as a `JSONDecodeError`.
   Scopes ride through: `mesh_call` is a write-scope tool (reads
   enumerate, writes act), node-mutating tools (`mesh_lease`,
   `mesh_service`, `mesh_router_offload`, `lease_release`) demand write
   at the proxy too, and the audit names door/tool/size — never the
   arguments' contents.
6. **The price of a door is mesh data (P6).** A door's size is a cost
   every agent pays forever, so it is measured and published:
   `mesh_services(brief=true, price=true)` adds `passive` per door —
   the meshd door's tokens and each announced gateway row's. Measured on
   this mesh 2026-12-13: halo meshd 1,004, halo-kb/portal 1,902,
   rainbowblock meshd 714, forge-mcp 1,309, audio-mcp 2,199. Laws
   inside: only RUNNING gateway rows and meshd doors are measured (a
   stopped door has no schema to pay); the portal door is measured
   **locally** (`local: true`) — dialing ourselves needs a token we do
   not hold and its list is in this process; prices are TTL-cached
   (2.5 h, ≤10 doors per pass) and a `price=true` ask kicks a
   background fill, so mesh data never depends on a human opening the
   page; an unmeasured snapshot says `measuring now…`, never silent
   nulls. `/place` renders the same numbers as `~N tok` on the announced
   chips. A model that can see prices chooses its lane; that is the
   edge-model budget, made visible.
7. **The door speaks the model's size (P7, `mesh_small_context`).** The
   acceptance run proved the tree works for a small session, and exposed
   two costs a small model cannot be trusted to avoid: ~1,656 tokens of
   descriptions (70% of its first prompt), and a `mesh_services` call
   without `brief` — a ~10 KB answer, half the window, re-paid every
   step. So the owner names small identities on Settings and the door
   shapes its answer for them: **dense** descriptions (first sentence,
   ≤160 chars — 6,657 → 5,147 chars on this door; the schemas stay,
   because validation is not prose), the facts they must not forget
   written into the descriptions, and `brief=true` **enforced as the
   default** when the flag is absent. `brief=false` said out loud still
   returns the full ~10 KB view: the door shapes defaults, it does not
   hide capability. The portal's own session is never shaped. The shape
   is audited (`visible=N dense=0|1 bytes=…`, `brief=auto`) — a law
   nobody can see drifts.
