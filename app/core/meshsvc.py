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

import time

from . import db, meshhub, meshplace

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


def services(actor: str = "portal") -> dict:
    """What an authenticated device can see: hub nodes, meshd service
    cards, hub-visible records (names, never values), and what
    mesh_fetch would serve. Every lane degrades with its own reason,
    like every mesh card does."""
    out: dict = {"at": time.time(), "caller": actor}
    try:
        nodes = meshhub.nodes()
        for n in nodes:
            n.pop("last", None)
        out["hub"] = {"ok": True, "nodes": nodes}
    except meshhub.MeshHubError as e:
        out["hub"] = {"ok": False, "error": str(e)[:160]}
    place = meshplace.bundle()
    out["doors"] = [{k: d.get(k) for k in ("ok", "node", "url") if d.get(k)}
                    | ({"error": d["error"]} if not d.get("ok") else
                       {"cards": [{"id": c.get("id") or c.get("service"),
                                   "display": c.get("display") or " ".join(
                                       x for x in (c.get("kind"), c.get("service")) if x),
                                   "health": c.get("health") or c.get("state"),
                                   "pref": c.get("pref"),
                                   "auth": c.get("auth", "")}
                                  for c in d.get("cards", [])],
                        # meshd 0.3.2 cards are schema v0 (service/kind/state, no
                        # id/display/health) - the mapping above is what makes
                        # them render. The registry rows (services.json via
                        # mesh_status) ride beside the cards: they are how a
                        # node announces a service the CARD lane does not cover
                        # (the audio forge door has no cards until meshd grows
                        # the lane - NODE_CONTRACT, P3), and they carry the
                        # port: the enumeration answer to one remote_forge_url.
                        "services": d.get("services", [])})
                    for d in place.get("nodes", [])]
    try:
        out["records"] = {"ok": True, "records": meshhub.listing()}
    except meshhub.MeshHubError as e:
        out["records"] = {"ok": False, "error": str(e)[:160]}
    out["fetchable"] = fetchable()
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
