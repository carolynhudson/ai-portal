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
* a read token sees both mesh tools at `tools/list`;
* issue with `deliver_to` puts record `agent-token-<name>` addressed
  to the node; a hub failure does not fail the issue;
* revoke rm's the record and reports the outcome.
