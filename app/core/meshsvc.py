"""mesh.service — authenticated discovery and credential brokering (mesh P4).

An authenticated device should be able to enumerate the mesh's services
and retrieve credentials it has already been granted, without the owner
copy-pasting tokens onto the box. Three laws shape this module:

* **enumeration is door-authenticated only.** A service inventory is an
  attack-surface inventory: it is served to identities the mesh already
  vouches for — the hub's mesh-CA TLS lane (a leaf on every call) and
  the portal's bearer-token door (``app/core/kb_http.py``) — never on
  an open port.
* **fetch is allowlist-gated by the owner.** The door serves records the
  portal can decrypt AND that the owner listed in the portal setting
  ``mesh_agent_secrets`` (empty by default: no record is fetchable
  until the owner says so). "Retrieve access you already have" —
  issuing is never a mesh tool. An identity that mints its own tokens
  is a privilege-escalation loop, so nothing here issues; issuance
  stays behind the portal's confirm-gate.
* **the hub stays zero-knowledge.** Brokering is a ``meshctl`` age
  ciphertext record with a recipient ACL; this module adds no
  server-side authority. The audit names the record, never its value.

The issuance side lands: issuing a token with ``deliver_to`` feeds the
cleartext (the one response that ever carries it) into
``meshhub.put`` as record ``agent-token-<slug>`` addressed ``--to`` the
node; ``encrypt_for`` adds the owner, so the ACL is {halo, node}. The
box-side retrieve is the proven hub-first pattern — ``meshctl get
agent-token-<slug>`` with the file-fallback law intact — rotation is a
re-issue, and revocation is ``agents.revoke`` (the door) plus
``meshhub.rm`` of the record (the hub). The paste becomes optional,
not mandatory.
"""
from __future__ import annotations

import json
import threading
import time
from urllib.parse import urlsplit, urlunsplit

import httpx

from . import agents, db, meshhub, meshplace, meshstatus

RECORD_PREFIX = "agent-token-"


def record_for(name: str) -> str:
    """The hub record an issued identity's token lands in (hub slug law:
    lowercase, digits, dashes — same shape the identity itself uses)."""
    return f"{RECORD_PREFIX}{str(name).strip().lower()}"


def fetchable() -> list[str]:
    """The owner's allowlist: hub record names the door may serve via
    mesh_fetch. Empty default is the point — silence means 'nope'."""
    from . import portalsettings
    raw = str(portalsettings.get_value("mesh_agent_secrets") or "")
    return [s.strip().lower() for s in raw.split(",") if s.strip()]


def services(actor: str = "portal", brief: bool = False,
             node: str = "", kind: str = "", price: bool = False) -> dict:
    """What an authenticated device can see: hub nodes, meshd service
    cards, hub-visible records (names, never values), and what
    mesh_fetch would serve. Every lane degrades with its own reason,
    like every mesh card does.

    HARNESS BOOTSTRAP LAW (owner 2026-12-13): a harness config carries
    ONE door and ONE token; the mesh answers inventory questions at
    runtime, so service changes never edit harness settings. Small
    models call with brief=true (counts + rows, no card bodies) and
    filter with node/kind; the full view stays available for the owner's
    pages and big-model sessions."""
    brief = bool(brief)
    # A harness that asks for prices must not depend on a human visiting
    # the page: the ask itself kicks a background fill, and the answer
    # says plainly when the numbers are not measured yet.
    snap = prices(refresh=True, background=True) if price else None
    node_f = (node or "").strip().lower()
    kind_f = (kind or "").strip().lower()
    out: dict = {"at": time.time(), "caller": actor}
    try:
        nodes = meshhub.nodes()
        for n in nodes:
            n.pop("last", None)
            if brief:
                keep = {k: v for k, v in n.items() if k in ("name", "roles")}
                n.clear()
                n.update(keep)
        out["hub"] = {"ok": True, "nodes": nodes}
    except meshhub.MeshHubError as e:
        out["hub"] = {"ok": False, "error": str(e)[:160]}
    place = meshplace.bundle()
    doors = []
    for d in place.get("nodes", []):
        if node_f and node_f not in str(d.get("node", "")).lower():
            continue
        base = {k: d.get(k) for k in ("ok", "node", "url") if d.get(k)}
        if not d.get("ok"):
            doors.append(base | {"error": d["error"]})
            continue
        rows = d.get("services", [])
        cards = d.get("cards", [])
        if kind_f:
            rows = [r for r in rows if kind_f in str(r.get("kind", "")).lower()]
            cards = [c for c in cards if kind_f in str(c.get("kind", "")).lower()]
        if brief:
            # counts, not bodies: the whole-mesh answer for a small model
            kinds: dict = {}
            for c in d.get("cards", []):
                k = str(c.get("kind") or c.get("service") or "?")
                s = kinds.setdefault(k, {"cards": 0, "idle": 0})
                s["cards"] += 1
                s["idle"] += 1 if c.get("state") == "idle" else 0
            doors.append(base | {
                "card_kinds": kinds,
                "rows": [{"id": r.get("id"), "kind": r.get("kind"),
                          "port": r.get("port"),
                          # meshd sends observed as {state,...}; a row may
                          # carry the plain string; the row's own status is
                          # the last word when nothing was observed
                          "state": (lambda o: o.get("state") if isinstance(o, dict) else o)(
                              r.get("observed")) or r.get("status")}
                         for r in rows]
                          } | _passive(d, rows, snap))
        else:
            doors.append(base | {
                "cards": [{"id": c.get("id") or c.get("service"),
                           "display": c.get("display") or " ".join(
                               x for x in (c.get("kind"), c.get("service")) if x),
                           "health": c.get("health") or c.get("state"),
                           "pref": c.get("pref"),
                           "auth": c.get("auth", "")}
                          for c in cards],
                # meshd 0.3.2 cards are schema v0 (service/kind/state, no
                # id/display/health) - the mapping above is what makes
                # them render. The registry rows (services.json via
                # mesh_status) ride beside the cards: they are how a
                # node announces a service the CARD lane does not cover
                # (the audio forge door has no cards until meshd grows
                # the lane - NODE_CONTRACT, P3), and they carry the
                # port: the enumeration answer to one remote_forge_url.
                "services": rows} | _passive(d, rows, snap))
    out["doors"] = doors
    try:
        listing = meshhub.listing()
        if brief:
            listing = [{"name": r.get("name"), "kind": r.get("kind")}
                       for r in listing]
        out["records"] = {"ok": True, "records": listing}
    except meshhub.MeshHubError as e:
        out["records"] = {"ok": False, "error": str(e)[:160]}
    out["fetchable"] = fetchable()
    if brief:
        out["filters"] = {"brief": True, "node": node_f or None, "kind": kind_f or None}
    out["note"] = ("mesh_fetch serves only records listed in 'fetchable'; issuing "
                   "credentials is a portal-owner act behind the confirm-gate, never "
                   "a mesh tool. A token delivered to a node is fetched with "
                   "meshctl get agent-token-<identity>.")
    return out


def fetch(name: str, actor: str = "portal") -> dict:
    """One allowlisted hub record, cleartext, to a door-authenticated
    caller. The allowlist is the owner's grant; the hub ACL is the
    mesh's; both must say yes. The audit names the record and its size,
    never the value — the audit is readable, the secret is not."""
    name = str(name).strip().lower()
    if name not in fetchable():
        db.event(actor, "mesh.fetch.denied", f"name={name}")
        return {"error": (f"{name!r} is not on the portal's mesh-fetch allowlist "
                          "(setting mesh_agent_secrets). mesh_services reports "
                          "what is fetchable; the owner adds names there.")}
    try:
        value = meshhub.get_text(name)
    except (meshhub.MeshHubError, ValueError) as e:
        db.event(actor, "mesh.fetch.fail", f"name={name}")
        return {"error": f"meshhub: {str(e)[:200]}"}
    db.event(actor, "mesh.fetch", f"name={name} size={len(value)}")
    return {"name": name, "value": value}


# ---------------------------------------------------------------- P5: the proxy

# The edge-model law (owner 2026-12-13): limited context is the scarce
# resource, so tool schemas are a TREE, not a deluge. A harness connects
# to ONE door (halo-kb, ~1.5k tokens of schema) and reaches every other
# door's tools THROUGH it: mesh_services(brief) is the root listing, and
# mesh_call delivers a target tool's schema on demand, as a result -
# context paid only by the session doing that job. Measured passive
# loads: audio-mcp ~2.2k, forge-mcp ~1.3k, meshd ~0.7-1k tokens each:
# a session wired to every door carries ~6.7k tokens of schema in every
# request's window. llama-server's KV/prompt cache amortizes the PREFILL
# (the 2026-12-14 acceptance run logged cache reads of 2.2-4.4k tokens on
# later steps); what it cannot amortize is SPACE - the schema occupies the
# window on every step, a fifth of an 8k edge model. The proxy costs ~330.
#
# Laws inside the proxy:
#  * the caller is the PORTAL's identity toward the door (the ONE-token);
#    the agent's own portal scopes decide what may be aimed: meshd
#    control tools (leases, service control, offload) need write scope,
#    and mesh_call itself is a write-scope door tool (reads enumerate,
#    writes act);
#  * results are CAPPED (max_chars, default 6000, hard ceiling 20k):
#    a big node answer must never blow a 3B model's window - the
#    truncation is stated, never silent;
#  * the audit names door, tool, size - never the arguments' contents.

CONTROL_CALLS = {"mesh_lease", "lease_release", "mesh_service",
                 "mesh_router_offload"}  # node-mutating: write scope only
MAX_RESULT = 20_000


def _agent_scopes(actor: str) -> list[str]:
    if actor == "portal":
        return ["read", "write"]
    if not actor.startswith("agent:"):
        return []
    for a in agents.list_agents():
        if a["name"] == actor.split(":", 1)[1]:
            # A revoked identity has NO scopes - the door's _identity is the
            # first gate, this is the second: scopes follow status, always.
            return list(a.get("scopes") or []) if a.get("status") == agents.ACTIVE else []
    return []


def door_tools(url: str, timeout: float = 12.0) -> list[dict]:
    """The door's tool list (the same MCP flow as meshplace.mcp_tool,
    for tools/list): discovery for the proxy's schema-on-result."""
    tok, _ = meshstatus._token()
    h = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json",
         "Accept": "application/json, text/event-stream"}
    with httpx.Client(base_url=url, timeout=timeout) as c:
        r = c.post("/mcp", headers=h, json={
            "jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-03-26", "capabilities": {},
                       "clientInfo": {"name": "aipp-proxy", "version": "1"}}})
        r.raise_for_status()
        sid = r.headers.get("mcp-session-id")
        hh = dict(h)
        if sid:
            hh["mcp-session-id"] = sid
        c.post("/mcp", headers=hh,
               json={"jsonrpc": "2.0", "method": "notifications/initialized"})
        r = c.post("/mcp", headers=hh,
                   json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        r.raise_for_status()
        d = meshplace._parse(r)
        return (d or {}).get("result", {}).get("tools", [])


def _row_state(row: dict) -> str:
    """The row-state law (same as services(brief)'s rows): meshd sends
    observed as {state, port_open, drift}; a row may carry the plain
    string; the row's own status is the last word when nothing was
    observed."""
    o = row.get("observed")
    return str((o.get("state") if isinstance(o, dict) else o)
               or row.get("status") or "").lower()


def _row_list(rows: list[dict]) -> list[str]:
    return [f"{r.get('id')}:{r.get('port')} · {_row_state(r) or '?'}" for r in rows]


def _door_target(spec: str, nodes: list[dict]) -> dict:
    """Resolve a door spec to a call target. The forms:

        node            the node's meshd door (its announced URL)
        node/<row-id>   an announced registry row, e.g. rainbowblock/audio-mcp
        node:<port>     an announced port on the node's own host

    The HOST always comes from the mesh's own announcement: a spec may
    name a row the node announced, it can never smuggle in a host - the
    proxy's reach is exactly what the mesh advertises (URL law: an
    explicit port, and that port must be announced). A row not observed
    running degrades with the start-lane named, never a silent timeout."""
    spec = (spec or "").strip().lower()
    head, _, tail = spec.partition("/")
    name, _, port_spec = head.partition(":")
    node = None
    if name:
        node = next((d for d in nodes if str(d.get("node", "")).lower() == name), None) \
            or next((d for d in nodes if str(d.get("node", "")).lower().startswith(name)), None)
    if node is None:
        roots = ", ".join(str(d.get("node")) for d in nodes if d.get("node"))
        return {"ok": False,
                "error": f"no mesh door {spec!r}; the roots are: {roots or '(no doors up)'}",
                "hint": "mesh_services(brief=true) lists doors, kinds and rows"}
    if not node.get("ok"):
        return {"ok": False, "door": str(node.get("node")),
                "error": f"door degraded: {node.get('error', 'unknown reason')}"}
    node_name = str(node.get("node") or name).lower()
    url, rows = str(node["url"]), node.get("services") or []
    label, row = f"{node_name} (meshd door)", None
    if tail:
        row = next((r for r in rows
                    if str(r.get("id", "")).lower() == tail.strip("/")), None)
        if row is None:
            return {"ok": False, "door": f"{node_name}/{tail}",
                    "error": f"no announced row {tail!r} on {node_name}",
                    "rows": _row_list(rows),
                    "hint": f"mesh_call(door={node_name!r}, ...) is the node's meshd "
                            f"door; a row is door='{node_name}/<id>'"}
    elif port_spec.strip().isdigit():
        port = int(port_spec)
        row = next((r for r in rows if r.get("port") == port), None)
        if row is None:
            return {"ok": False, "door": f"{node_name}:{port}",
                    "error": f"port {port} is not announced on {node_name}",
                    "rows": _row_list(rows),
                    "hint": f"the proxy reaches announced ports only: {node_name}/<id>"}
    if row is not None:
        parts = urlsplit(url)
        # base URL only (scheme://host:port): mcp_tool posts /mcp itself
        url = urlunsplit((parts.scheme, f"{parts.hostname}:{row.get('port')}",
                          "", "", ""))
        label = f"{node_name}/{str(row.get('id')).lower()}:{row.get('port')}"
        state = _row_state(row)
        if state and state not in ("running", "enabled", "active"):
            return {"ok": False, "door": label, "state": state,
                    "error": f"the row is {state!r} on {node_name}",
                    "hint": f"start it with write scope: mesh_call(door={node_name!r}, "
                            f"tool='mesh_service', args={{'action': 'start', "
                            f"'id': {str(row.get('id'))!r}}})"}
    return {"ok": True, "url": url, "door": label}


def call(door: str, tool: str, args: dict | None = None,
         max_chars: int = 6000, actor: str = "portal") -> dict:
    """mesh_call: run ONE tool on ANOTHER mesh door through this
    connection (door = node, node/<row-id> or node:<port>). Args omitted
    (or missing a required field) returns the target tool's inputSchema
    as the result - schemas enter context only for the session that
    uses them."""
    tool = (tool or "").strip().lower()
    args = args if isinstance(args, dict) else {}
    cap = max(200, min(int(max_chars or 6000), MAX_RESULT))
    tgt = _door_target(door, meshplace.bundle().get("nodes", []))
    if not tgt.get("ok"):
        return tgt | ({"tool": tool} if tool else {})
    url, label = tgt["url"], tgt["door"]
    scopes = _agent_scopes(actor)
    if tool in CONTROL_CALLS and "write" not in scopes:
        db.event(actor, "mesh.call.denied", f"door={label} tool={tool} scope")
        return {"ok": False, "door": label, "tool": tool,
                "error": ("node-mutating tools (lease, service control, offload) "
                          "need a write-scoped identity; ask the portal owner "
                          "for a re-issue with write, read scopes enumerate only")}
    try:
        tools = door_tools(url)
    except Exception as e:  # noqa: BLE001 -- the lane names its own truth
        return {"ok": False, "door": label,
                "error": f"door tools/list failed: {type(e).__name__}"}
    target = next((t for t in tools if str(t.get("name", "")).lower() == tool), None)
    if target is None:
        return {"ok": False, "door": label, "tool": tool,
                "error": f"no tool {tool!r} on door {label}",
                "tools_on_this_door": [t.get("name") for t in tools],
                "hint": "mesh_services shows the doors; this lists one door's tools"}
    schema = target.get("inputSchema") or {}
    required = [r for r in (schema.get("required") or []) if isinstance(r, str)]
    if not args and required:
        # schema-on-result: the tree's lazy branch, priced in context only
        # for the caller that asked
        return {"ok": False, "state": "schema", "door": label, "tool": tool,
                "description": target.get("description", ""),
                "inputSchema": schema,
                "hint": f"call mesh_call(door={label!r}, tool={tool!r}, args={{...}}) "
                        f"with the required fields: {', '.join(required)}"}
    tok, _ = meshstatus._token()
    try:
        out = meshplace.mcp_tool(url, tool, args, tok)
    except Exception as e:  # noqa: BLE001
        db.event(actor, "mesh.call.fail", f"door={label} tool={tool}")
        return {"ok": False, "door": label, "tool": tool,
                "error": f"door call failed: {type(e).__name__}"}
    if isinstance(out, dict) and (out.get("isError")
                                  or (out.get("ok") is False and "text" in out)):
        # The door rejected the call (bad args, busy engine): hand back its
        # WORDS together with the schema, so a small model fixes the call in
        # one round trip instead of guessing at an error string.
        db.event(actor, "mesh.call.rejected", f"door={label} tool={tool}")
        return {"ok": False, "door": label, "tool": tool, "state": "rejected",
                "door_says": str(out.get("text", ""))[:600],
                "inputSchema": schema, "required": required,
                "hint": f"the door refused these arguments; re-call "
                        f"mesh_call(door={label!r}, tool={tool!r}, args={{...}}) "
                        f"satisfying the schema above"}
    body = json.dumps(out, default=str, ensure_ascii=False)
    truncated = len(body) > cap
    db.event(actor, "mesh.call", f"door={label} tool={tool} bytes={len(body)}")
    return {"ok": True, "door": label, "tool": tool,
            "result": (body[:cap] + "…[truncated: re-call with a narrower "
                       "request]" if truncated else out),
            "truncated": truncated,
            "note": "the proxy preserves door and portal scopes; results are "
                    f"capped at {cap} chars so a small model's window stays safe"}


# ---------------------------------------------------------------- P6: the price of a door

# The edge-model law made VISIBLE (owner 2026-12-13). A door's tools/list
# rides EVERY model request: the KV cache amortizes the prefill, never
# the SPACE it occupies. So a door's SIZE is a cost every agent pays
# forever: halo-kb ~1.5k tokens,
# audio-mcp ~2.2k, forge-mcp ~1.3k, meshd ~0.7-1k. Measuring it and
# putting the price ON THE ROW lets a small model choose its lane by
# price, and lets the owner see why the portal door's own list is pinned
# under 7,000 chars. The cache is part of the law: the page and the brief
# listing read a snapshot, they never fan out per request.

PRICE_TTL = 9000        # schemas change when a service deploys, not per minute
PRICE_MAX_DOORS = 10    # a bounded pass: the site never blocks on the mesh
_price_cache: dict[str, dict] = {}
_price_at = 0.0
_price_filling = False
_price_lock = threading.Lock()


def _door_url(node: dict, row: dict | None) -> str:
    """scheme://host:port for a door: the node's announced URL, or a row's
    port on that SAME announced host (the host law, shared with the
    proxy -- the mesh's announcement is the only source of hosts)."""
    if row is None:
        return str(node.get("url") or "")
    parts = urlsplit(str(node.get("url") or ""))
    return urlunsplit((parts.scheme, f"{parts.hostname}:{row.get('port')}", "", "", ""))


def price_door(url: str, timeout: float = 8.0) -> dict:
    """Measure ONE door's passive load: the chars of its tools/list and
    the token estimate (JSON schemas run ~chars/3.5). A dead door is
    recorded by NAME -- it is a fact about the mesh, not an exception."""
    try:
        tools = door_tools(url, timeout=timeout)
        n = len(json.dumps(tools))
        entry = {"chars": n, "tokens": round(n / 3.5), "tools": len(tools)}
    except Exception as e:  # noqa: BLE001 -- the lane names its own truth
        entry = {"error": type(e).__name__}
    with _price_lock:
        _price_cache[url] = entry
    return entry


def _portal_port() -> int:
    """This portal's own port: the row that lives on it is measured
    locally, not dialed (the door wants a bearer we do not hold)."""
    from . import config
    try:
        return int(config.load().port)
    except Exception:  # noqa: BLE001 -- a door price is not worth a crash
        return 0


def _fill(nodes: list | None = None) -> None:
    """Measure the doors a session could actually open: each node's meshd
    door plus its RUNNING gateway rows, capped at PRICE_MAX_DOORS. The
    portal's own door is measured WHERE IT LIVES -- this process's tool
    list -- because dialing our own door needs a token we do not hold.
    A dead door is recorded by name, and the pass goes on."""
    global _price_at
    from . import kb_mcp  # local: the list lives in the door, no self-dial
    port = _portal_port()
    targets = []
    for d in (nodes if nodes is not None else meshplace.bundle().get("nodes", [])):
        if not d.get("ok"):
            continue
        targets.append(_door_url(d, None))  # the node's meshd door
        for r in d.get("services") or []:
            if str(r.get("kind", "")).lower() != "gateway":
                continue
            if _row_state(r) not in ("running", "enabled", "active"):
                continue
            targets.append(_door_url(d, r))
    for u in targets[:PRICE_MAX_DOORS]:
        if port and f":{port}" in u:
            n = len(json.dumps(kb_mcp.TOOLS))
            with _price_lock:
                _price_cache[u] = {"chars": n, "tokens": round(n / 3.5),
                                   "tools": len(kb_mcp.TOOLS), "local": True}
        else:
            price_door(u)
    _price_at = time.time()


def prices(refresh: bool = False, nodes: list | None = None,
           background: bool = False) -> dict:
    """The snapshot: what each gateway door costs a model, in tokens. A
    refresh honours PRICE_TTL and measures at most PRICE_MAX_DOORS doors,
    so /place and mesh_services(price=true) read a snapshot instead of
    opening a session per row per request. background=True is the site's
    shape: the page renders the snapshot it already has and asks for a
    fill off-request, so no view ever waits on the mesh."""
    global _price_filling
    if refresh and (time.time() - _price_at) > PRICE_TTL:
        if not background:
            _fill(nodes)
        elif not _price_filling:
            _price_filling = True

            def _run():
                global _price_filling
                try:
                    _fill(nodes)
                finally:
                    _price_filling = False
            threading.Thread(target=_run, name="door-prices", daemon=True).start()
    with _price_lock:
        return {"at": _price_at, "doors": dict(_price_cache)}


def price_map(nodes: list | None = None) -> dict:
    """The snapshot keyed the way the site keys rows -- 'rainbowblock' ->
    {meshd: tokens, rows: {audio-mcp: tokens}} -- so a template never
    learns URLs it could be tempted to dial."""
    snap = prices()
    out = {}
    for d in (nodes if nodes is not None else meshplace.bundle().get("nodes", [])):
        if not d.get("ok"):
            continue
        name = str(d.get("node") or "").lower()
        rows = {}
        for r in d.get("services") or []:
            t = (snap["doors"].get(_door_url(d, r)) or {}).get("tokens")
            if t:
                rows[str(r.get("id") or "").lower()] = t
        out[name] = {"meshd": (snap["doors"].get(_door_url(d, None)) or {}).get("tokens"),
                     "rows": rows}
    return {"at": snap["at"], "doors": out}


def _passive(node: dict, rows: list[dict], snap: dict | None) -> dict:
    """price=true's answer: the per-door token price of the tools/list
    payload, read from the snapshot (never measured inline)."""
    if not snap:
        return {}
    out = {"passive": {
        "meshd": (snap["doors"].get(_door_url(node, None)) or {}).get("tokens"),
        "rows": {str(r.get("id") or "").lower():
                 (snap["doors"].get(_door_url(node, r)) or {}).get("tokens")
                 for r in rows if str(r.get("kind", "")).lower() == "gateway"}},
        "price_note": "tokens = the door's tools/list, occupying every model "
                      "request's context (the KV cache amortizes the prefill, "
                      "never the space); measure before wiring a small model "
                      "to a door"}
    if not snap["doors"]:
        out["passive"]["state"] = ("measuring now: prices are taken on a "
                                   "background pass, re-ask in a few seconds")
    return out


def deliver(name: str, token: str, node: str, actor: str = "portal") -> dict:
    """Land a freshly issued token in the hub, addressed to one node.
    Best-effort by design: the token was already shown once; a hub
    failure degrades delivery to the paste, it never fails the issue."""
    record, node = record_for(name), str(node).strip().lower()
    try:
        meshhub.put(record, token.encode(), recipients=[node])
    except meshhub.MeshHubError as e:
        db.event(actor, "mesh.deliver.fail", f"record={record} node={node}")
        return {"ok": False, "record": record, "node": node,
                "error": f"hub delivery failed; the paste path still works: {str(e)[:160]}"}
    db.event(actor, "mesh.deliver", f"record={record} node={node}")
    return {"ok": True, "record": record, "node": node,
            "fetch_with": f"meshctl get {record}"}


def undeliver(name: str, actor: str = "portal") -> dict:
    """Hygiene at revoke time: rm the hub record so the revoked token
    stops being fetchable. The door revocation (agents.revoke) is the
    security act; this is the store not keeping a dead credential."""
    record = record_for(name)
    try:
        meshhub.rm(record)
    except meshhub.MeshHubError as e:
        db.event(actor, "mesh.undeliver.fail", f"record={record}")
        return {"ok": False, "record": record,
                "note": f"hub record left in place: {str(e)[:160]}"}
    db.event(actor, "mesh.undeliver", f"record={record}")
    return {"ok": True, "record": record}
