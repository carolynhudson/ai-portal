"""mesh P4: authenticated discovery and credential brokering
(docs/MESH_SERVICE_BROKER.md).

The gap these tests exist for: issuing a mesh token produced a paste
the owner carried to the box by hand, and nothing on the mesh side
could answer "what services exist and where does my credential go".
The pins below are the promises that make discovery+fetch safe to
expose on the door:

  * the empty allowlist default fetches nothing - the owner's naming
    is the grant;
  * fetch serves allowlisted records and refuses the rest, naming
    the law; the audit names the record, never the value;
  * mesh_services degrades per lane and lists names, never values;
  * delivery at issue lands agent-token-<name> addressed to the
    node; a hub failure degrades to the paste and never fails the
    issue; revoke rm's the record;
  * issuing is not a door tool at any scope.
"""
from __future__ import annotations

import json
import sqlite3
import threading

import pytest

from app.core import (agents, db, kb_http, kb_mcp, meshhub, meshplace,
                      meshstatus, meshsvc, portalsettings)


@pytest.fixture()
def mesh_db(monkeypatch, tmp_path):
    """A private base: same schema and migrations, no portal rows."""
    conn = sqlite3.connect(str(tmp_path / "mesh.db"))
    conn.row_factory = sqlite3.Row
    monkeypatch.setattr(db._local, "conn", conn, raising=False)
    db.init()
    yield conn


@pytest.fixture()
def mesh_routes(monkeypatch, tmp_path):
    """Route-level isolation: TestClient answers from an AnyIO worker
    thread, where a main-thread conn patch is invisible and the fallback
    is the suite-wide db. Redirecting db.DB (plus a fresh thread-local)
    gives every worker thread a per-test base, schema law included -
    rows written through the door cannot arrive at any later test."""
    monkeypatch.setattr(db, "DB", tmp_path / "portal.db")
    monkeypatch.setattr(db, "_local", threading.local())


def events_of(conn) -> list[tuple[str, str]]:
    return [(r["kind"], r["detail"]) for r in
            conn.execute("SELECT kind, detail FROM events ORDER BY id").fetchall()]


def test_record_for_follows_the_hub_slug_law():
    assert meshsvc.record_for("RainbowBlock-Audio") == "agent-token-rainbowblock-audio"


def test_meshd_v0_cards_are_mapped_and_registry_rows_ride(mesh_db, monkeypatch):
    """meshd 0.3.2 emits schema v0 cards (service/kind/state - no id/
    display/health keys). The door's card view must map them (service->id,
    kind+service->display, state->health) and show the mesh_status registry
    rows beside them: that is how the audio forge door becomes visible over
    the mesh - a node announces what it runs, the portal does not hand-pin
    one forge URL per service (P3 mapping + the enumeration the owner asked
    for, measured against the live node on 2026-12-13)."""
    monkeypatch.setattr(meshhub, "nodes", lambda: [])
    monkeypatch.setattr(meshhub, "listing", lambda: [])
    monkeypatch.setattr(meshplace, "bundle", lambda force=False: {"nodes": [
        {"ok": True, "url": "http://rainbowblock.home.lan:8092", "node": "rainbowblock",
         "cards": [{"service": "z_image", "kind": "image-forge", "state": "idle",
                    "pref": "low"}],
         "services": [{"id": "audio-mcp", "display": "audio-forge MCP door",
                       "kind": "gateway", "port": 8097, "status": "enabled",
                       "observed": "running"}]}]})
    b = meshsvc.services(actor="agent:rainbowblock-audio")
    d = b["doors"][0]
    assert d["cards"][0]["id"] == "z_image"
    assert d["cards"][0]["display"] == "image-forge z_image"
    assert d["cards"][0]["health"] == "idle"
    assert d["services"][0]["id"] == "audio-mcp" and d["services"][0]["port"] == 8097


def test_mesh_services_brief_is_the_small_model_answer(mesh_db, monkeypatch):
    """Harness bootstrap law (owner 2026-12-13): one door + one token in
    the harness config; the mesh answers inventory at runtime. brief=true
    must fit a small model's context: counts per kind + compact rows, no
    card bodies, hub names only - and it must be MUCH smaller than the
    full view over the same mesh."""
    doors = {"nodes": [
        {"ok": True, "url": "http://halo:8092", "node": "halo",
         "cards": [{"service": f"m{i}", "kind": "llm-router", "state": "idle",
                    "pref": "med", "limits": {"concurrency": 1}} for i in range(20)],
         "services": [{"id": "halo-kb", "display": "x" * 400, "kind": "gateway",
                       "port": 8090, "status": "enabled",
                       "observed": {"state": "running"}}]},
        {"ok": True, "url": "http://rb.home.lan:8092", "node": "rainbowblock",
         "cards": [{"service": "z_image", "kind": "image-forge", "state": "rendering",
                    "pref": "low"}],
         "services": [{"id": "audio-mcp", "kind": "gateway", "port": 8097,
                       "status": "enabled", "observed": "running"}]}]}
    monkeypatch.setattr(meshhub, "nodes", lambda: [
        {"name": "forge", "roles": ["forge"], "agepub": "age1" + "x" * 60,
         "fp": "f" * 64, "added": 1}])
    monkeypatch.setattr(meshhub, "listing", lambda: [
        {"name": "subagent-key", "kind": "secret", "size": 564,
         "recipients": ["halo"], "updated": 1}])
    monkeypatch.setattr(meshplace, "bundle", lambda force=False: doors)
    full = meshsvc.services(actor="agent:x")
    b = meshsvc.services(actor="agent:x", brief=True)
    s_full, s_brief = len(json.dumps(full)), len(json.dumps(b))
    assert s_brief * 3 < s_full, f"brief must be markedly cheaper: {s_brief} vs {s_full}"
    halo = next(d for d in b["doors"] if d["node"] == "halo")
    assert "cards" not in halo and halo["card_kinds"]["llm-router"] == {"cards": 20, "idle": 20}
    assert halo["rows"][0] == {"id": "halo-kb", "kind": "gateway", "port": 8090,
                               "state": "running"}
    rb = next(d for d in b["doors"] if d["node"] == "rainbowblock")
    assert rb["rows"][0]["state"] == "running", "string-form observed must map too"
    assert b["hub"]["nodes"] == [{"name": "forge", "roles": ["forge"]}], "names, not fingerprints"
    assert b["records"]["records"] == [{"name": "subagent-key", "kind": "secret"}]
    assert b["fetchable"] == full["fetchable"] and "note" in b


def test_mesh_services_filters_land_on_one_door_and_kind(mesh_db, monkeypatch):
    monkeypatch.setattr(meshhub, "nodes", lambda: [])
    monkeypatch.setattr(meshhub, "listing", lambda: [])
    monkeypatch.setattr(meshplace, "bundle", lambda force=False: {"nodes": [
        {"ok": True, "url": "http://halo:8092", "node": "halo",
         "cards": [{"service": "m", "kind": "llm-router", "state": "idle"}],
         "services": [{"id": "halo-kb", "kind": "gateway", "port": 8090,
                       "status": "enabled"}]},
        {"ok": True, "url": "http://rb:8092", "node": "rainbowblock",
         "cards": [{"service": "z_image", "kind": "image-forge", "state": "idle"}],
         "services": [{"id": "audio-mcp", "kind": "gateway", "port": 8097},
                      {"id": "comfyui", "kind": "engine", "port": 8188}]}]})
    n = meshsvc.services(actor="agent:x", node="rainbowblock")
    assert [d["node"] for d in n["doors"]] == ["rainbowblock"]
    k = meshsvc.services(actor="agent:x", node="rainbow", kind="gateway")
    d = k["doors"][0]
    assert [r["id"] for r in d["services"]] == ["audio-mcp"]
    assert d["cards"] == [], "kind filter cuts cards too - the answer is about gateways"
    assert meshsvc.services(actor="agent:x", node="nope")["doors"] == []


# ------------------------------------------------------------------ allowlist

def test_the_empty_default_fetches_nothing(mesh_db):
    assert meshsvc.fetchable() == []
    out = meshsvc.fetch("subagent-key", actor="agent:anyone")
    assert "allowlist" in out["error"]


def test_the_allowlist_names_hub_slugs_only(mesh_db):
    bad = portalsettings.set_value("mesh_agent_secrets", "agent-token-forge, Subagent_Key")
    assert not bad["ok"] and "slug" in bad["error"]
    v = portalsettings.set_value("mesh_agent_secrets", "agent-token-forge, subagent-key,agent-token-forge")
    assert v["ok"] and v["value"] == "agent-token-forge,subagent-key"
    assert meshsvc.fetchable() == ["agent-token-forge", "subagent-key"]


def test_mesh_fetch_serves_allowlisted_records_only(mesh_db, monkeypatch):
    portalsettings.set_value("mesh_agent_secrets", "agent-token-forge")
    seen: dict = {}

    def fake_get_text(name: str) -> str:
        seen["name"] = name
        return "tok-12345"

    monkeypatch.setattr(meshhub, "get_text", fake_get_text)
    out = meshsvc.fetch("Agent-Token-Forge", actor="agent:rainbowblock-audio")
    assert out["value"] == "tok-12345" and seen["name"] == "agent-token-forge"
    den = meshsvc.fetch("subagent-key", actor="agent:rainbowblock-audio")
    assert "allowlist" in den["error"]

    evs = events_of(mesh_db)
    kinds = [k for k, _ in evs]
    assert "mesh.fetch" in kinds and "mesh.fetch.denied" in kinds
    assert all("tok-12345" not in d for _, d in evs), "the audit names records, never values"


# -------------------------------------------------------------------- services

def test_services_degrades_per_lane_and_never_shows_values(mesh_db, monkeypatch):
    def dead_nodes():
        raise meshhub.MeshHubError("meshctl not installed")

    monkeypatch.setattr(meshhub, "nodes", dead_nodes)
    monkeypatch.setattr(meshhub, "listing", lambda: [
        {"name": "subagent-key", "kind": "secret", "size": 40,
         "recipients": ["halo", "forge"], "updated": 0}])
    monkeypatch.setattr(meshplace, "bundle", lambda force=False: {"nodes": [
        {"ok": True, "url": "http://rainbowblock.home.lan:8092", "node": "rainbowblock",
         "cards": [{"id": "audio-forge", "display": "Audio forge MCP", "health": "ok",
                    "pref": "high"}]},
        {"ok": False, "url": "http://down.home.lan:8092", "error": "ConnectError"}]})
    b = meshsvc.services(actor="agent:rainbowblock-audio")
    assert b["hub"]["ok"] is False and "meshctl" in b["hub"]["error"]
    assert b["records"]["ok"] and b["records"]["records"][0]["name"] == "subagent-key"
    by_node = {d.get("node"): d for d in b["doors"]}
    assert by_node["rainbowblock"]["cards"][0]["id"] == "audio-forge"
    by_url = {d["url"]: d for d in b["doors"]}
    assert by_url["http://down.home.lan:8092"]["error"] == "ConnectError"
    assert b["fetchable"] == []
    assert all("data" not in r for r in b["records"]["records"]), \
        "the listing carries names and sizes, never ciphertext"


# ---------------------------------------------------------------------- door

class Req:
    """The slice of a request the door reads: method, headers, cookies."""

    def __init__(self, method="POST", headers=None, cookies=None):
        self.method = method
        self.headers = {k.lower(): v for k, v in (headers or {}).items()}
        self.cookies = cookies or {}


def call(door_req, payload):
    return kb_http.handle_request(door_req, json.dumps(payload).encode())


def body_of(resp):
    return json.loads(resp.body)


def test_a_read_token_sees_and_can_call_the_mesh_tools(mesh_db):
    tok = agents.issue("rainbowblock-audio", "rainbowblock.home.lan", ("read",))[1]
    req = Req(headers={"authorization": f"Bearer {tok}"})
    lst = body_of(call(req, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
    names = {t["name"] for t in lst["result"]["tools"]}
    assert {"mesh_services", "mesh_fetch"} <= names
    got = body_of(call(req, {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                             "params": {"name": "mesh_fetch",
                                        "arguments": {"name": "subagent-key"}}}))
    assert "allowlist" in got["result"]["content"][0]["text"]


def test_issuing_a_credential_is_not_a_door_tool_at_any_scope(mesh_db):
    tok = agents.issue("rainbowblock-forge", "rainbowblock.home.lan",
                       ("read", "write"))[1]
    req = Req(headers={"authorization": f"Bearer {tok}"})
    lst = body_of(call(req, {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}))
    names = {t["name"] for t in lst["result"]["tools"]}
    assert not {"mesh_put", "mesh_issue", "mesh_share", "mesh_rm"} & names


# ------------------------------------------------------------- deliver/revoke

def _authed_client():
    from fastapi.testclient import TestClient

    from app.core import config as cfg
    from app.main import app
    c = TestClient(app)
    c.cookies.set(cfg.COOKIE_NAME, cfg.make_token(cfg.load()))
    return c


def test_issue_with_deliver_to_lands_in_the_hub_and_revoke_rm_it(mesh_routes, monkeypatch):
    put_calls: list = []
    rm_calls: list = []
    monkeypatch.setattr(meshhub, "put", lambda name, data, recipients=None,
                        kind="secret": put_calls.append((name, data, recipients)))
    monkeypatch.setattr(meshhub, "rm", lambda name: rm_calls.append(name))
    c = _authed_client()
    r = c.post("/api/settings/agents/issue",
               json={"name": "rainbowblock-audio", "machine": "rainbowblock.home.lan",
                     "scopes": "read,write", "confirm": True, "deliver_to": "Forge"})
    assert r.status_code == 200, r.text
    body = r.json()
    d = body["delivery"]
    assert d["ok"] and d["record"] == "agent-token-rainbowblock-audio" and d["node"] == "forge"
    assert put_calls == [("agent-token-rainbowblock-audio", body["token"].encode(),
                          ["forge"])]
    assert d["fetch_with"] == "meshctl get agent-token-rainbowblock-audio"

    r = c.post("/api/settings/agents/revoke",
               json={"name": "rainbowblock-audio", "confirm": True})
    assert r.status_code == 200
    assert r.json()["hub_record"]["ok"] is True
    assert rm_calls == ["agent-token-rainbowblock-audio"]


def test_delivery_failure_degrades_to_the_paste_never_fails_the_issue(mesh_routes,
                                                                      monkeypatch):
    def boom(*a, **k):
        raise meshhub.MeshHubError("all hubs failed: 401")

    monkeypatch.setattr(meshhub, "put", boom)
    c = _authed_client()
    r = c.post("/api/settings/agents/issue",
               json={"name": "rainbowblock-audio", "scopes": "read",
                     "confirm": True, "deliver_to": "forge"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert len(body["token"]) >= 32, "the issue stands; delivery failure is a note"
    assert body["delivery"]["ok"] is False and "paste" in body["delivery"]["error"]


def test_a_plain_issue_carries_no_delivery_block(mesh_routes):
    c = _authed_client()
    r = c.post("/api/settings/agents/issue",
               json={"name": "plain", "scopes": "read", "confirm": True})
    assert r.status_code == 200 and "delivery" not in r.json()


# ---------------------------------------------------------------- P5: the proxy

def _proxy_mesh(monkeypatch):
    """One fake door, one fake token: the proxy's plumbing with no live mesh."""
    monkeypatch.setattr(meshplace, "bundle", lambda force=False: {"nodes": [
        {"ok": True, "node": "rainbowblock", "url": "http://rb:8092",
         "cards": [], "services": [
             {"id": "audio-mcp", "kind": "gateway", "port": 8097,
              "status": "enabled",
              "observed": {"drift": False, "port_open": True, "state": "running"}},
             {"id": "llama-router", "kind": "llm-router", "port": 8082,
              "status": "enabled",
              "observed": {"drift": False, "port_open": False, "state": "stopped"}},
             {"id": "llama-prose", "kind": "gateway", "port": 8081,
              "status": "retired", "observed": "retired"}]}]})
    monkeypatch.setattr(meshstatus, "_token", lambda: ("TOK", "hub"))
    calls: list = []

    def fake_tools(url):
        return [{"name": "mesh_status", "description": "d",
                 "inputSchema": {"type": "object", "properties": {}}},
                {"name": "audio_render", "description": "render",
                 "inputSchema": {"type": "object",
                                 "properties": {"prompt": {"type": "string"}},
                                 "required": ["prompt"]}},
                {"name": "mesh_lease", "description": "lease",
                 "inputSchema": {"type": "object", "properties": {}}}]

    def fake_mcp(url, tool, args, tok):
        calls.append((url, tool, args))
        return {"ok": True, "echo": args, "big": "x" * 9000}
    monkeypatch.setattr(meshsvc, "door_tools", fake_tools)
    monkeypatch.setattr(meshplace, "mcp_tool", fake_mcp)
    return calls


def test_mesh_call_unknown_door_names_the_roots(mesh_db, monkeypatch):
    _proxy_mesh(monkeypatch)
    out = meshsvc.call("nonexistent", "x", actor="portal")
    assert not out["ok"] and "rainbowblock" in out["error"]
    assert "mesh_services" in out["hint"], "the answer teaches the root listing"


def test_mesh_call_schema_on_result_and_unknown_tool(mesh_db, monkeypatch):
    _proxy_mesh(monkeypatch)
    s = meshsvc.call("rainbowblock", "audio_render", actor="portal")
    assert s["ok"] is False and s["state"] == "schema", "args omitted -> schema"
    assert s["inputSchema"]["required"] == ["prompt"]
    bad = meshsvc.call("rainbowblock", "nope", args={}, actor="portal")
    assert "audio_render" in bad["tools_on_this_door"]


def test_mesh_call_forwards_caps_and_audits_size_not_contents(mesh_db, monkeypatch):
    calls = _proxy_mesh(monkeypatch)
    out = meshsvc.call("rainbowblock", "audio_render",
                       args={"prompt": "a secret jingle"}, actor="portal",
                       max_chars=500)
    assert out["ok"] and out["truncated"] and len(out["result"]) < 700
    assert calls == [("http://rb:8092", "audio_render", {"prompt": "a secret jingle"})]
    evs = events_of(mesh_db)
    call_ev = [d for k, d in evs if k == "mesh.call"]
    assert call_ev and "audio_render" in call_ev[0]
    assert all("secret jingle" not in d for _, d in evs), "audit: door/tool/size, never contents"


def test_mesh_call_control_tools_need_write_scope(mesh_db, monkeypatch):
    _proxy_mesh(monkeypatch)
    _, tok = agents.issue("proxy-read", scopes=("read",))
    ro = meshsvc.call("rainbowblock", "mesh_lease", args={},
                      actor=f"agent:{'proxy-read'}")
    assert not ro["ok"] and "write" in ro["error"]
    assert any(k == "mesh.call.denied" for k, _ in events_of(mesh_db))
    agents.issue("proxy-write", scopes=("read", "write"))
    ok = meshsvc.call("rainbowblock", "mesh_lease", args={},
                      actor="agent:proxy-write")
    assert ok["ok"], "write scope may aim control tools at the door"


def test_mesh_call_is_a_write_scope_door_tool(mesh_db):
    """Read tokens enumerate; the proxy is an ACT lane - the tools/list
    scope law keeps mesh_call off read identities."""
    from types import SimpleNamespace
    _, tok = agents.issue("proxy-scope", scopes=("read",))
    req = SimpleNamespace(headers={"authorization": f"Bearer {tok}"}, cookies={})
    actor, allowed = kb_http._identity(req)
    assert actor == "agent:proxy-scope"
    assert "mesh_services" in allowed and "mesh_call" not in allowed, \
        "reads enumerate; writes aim tools at the mesh"
    _, tok2 = agents.issue("proxy-full", scopes=("read", "write"))
    req2 = SimpleNamespace(headers={"authorization": f"Bearer {tok2}"}, cookies={})
    _, allowed2 = kb_http._identity(req2)
    assert "mesh_call" in allowed2


def test_mesh_call_row_target_reaches_the_announced_row(mesh_db, monkeypatch):
    """The tree's branch: an announced row is a door, and the HOST comes
    from the mesh's announcement (a spec names a row, never a host)."""
    calls = _proxy_mesh(monkeypatch)
    out = meshsvc.call("rainbowblock/audio-mcp", "audio_render",
                       args={"prompt": "ping"}, actor="portal")
    assert out["ok"] and out["door"] == "rainbowblock/audio-mcp:8097"
    assert calls[-1][0] == "http://rb:8097", "row port on the announced host"
    by_port = meshsvc.call("rainbowblock:8097", "audio_render",
                           args={"prompt": "ping"}, actor="portal")
    assert by_port["ok"] and calls[-1][0] == "http://rb:8097"
    unknown = meshsvc.call("rainbowblock/nope", "audio_render", args={}, actor="portal")
    assert not unknown["ok"] and "audio-mcp" in " ".join(unknown["rows"]), \
        "the answer shows the rows this node announces"
    unannounced = meshsvc.call("rainbowblock:9999", "audio_render", args={}, actor="portal")
    assert not unannounced["ok"] and "9999" in unannounced["error"]
    smuggle = meshsvc.call("http://evil.example:9/x", "audio_render", args={}, actor="portal")
    assert not smuggle["ok"] and "roots" in smuggle["error"], "no host smuggling through a spec"


def test_mesh_call_row_not_running_names_the_start_lane(mesh_db, monkeypatch):
    _proxy_mesh(monkeypatch)
    out = meshsvc.call("rainbowblock/llama-router", "mesh_status", args={}, actor="portal")
    assert not out["ok"] and out["state"] == "stopped"
    assert "mesh_service" in out["hint"] and "start" in out["hint"], \
        "a stopped row answers with the start lane, not a timeout"
    retired = meshsvc.call("rainbowblock/llama-prose", "x", args={}, actor="portal")
    assert not retired["ok"] and retired["state"] == "retired"


def test_mcp_tool_keeps_a_prose_refusal_as_data(monkeypatch):
    """A gateway that answers a bad call in prose ("ValueError: needs a
    prompt", isError) must not cost the caller a JSONDecodeError."""
    import json as _json

    class Resp:
        def __init__(self, payload):
            self.headers = {"content-type": "application/json"}
            self.text = _json.dumps(payload)

        def raise_for_status(self):
            pass

        def json(self):
            return _json.loads(self.text)

    class Client:
        def __init__(self, **kw):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def post(self, path, headers=None, json=None):
            if (json or {}).get("method") == "tools/call":
                return Resp({"jsonrpc": "2.0", "id": 2, "result": {
                    "content": [{"type": "text",
                                 "text": "ValueError: audio_generate needs a prompt, or layers"}],
                    "isError": True}})
            return Resp({"jsonrpc": "2.0", "id": 1, "result": {}})

    from types import SimpleNamespace
    monkeypatch.setattr(meshplace, "httpx", SimpleNamespace(Client=Client))
    out = meshplace.mcp_tool("http://x:1", "audio_generate", {}, "TOK")
    assert out["ok"] is False and out["isError"]
    assert "needs a prompt" in out["text"], "the door's words survive the lane"


def test_mesh_call_pairs_a_door_refusal_with_its_schema(mesh_db, monkeypatch):
    _proxy_mesh(monkeypatch)
    monkeypatch.setattr(meshplace, "mcp_tool",
                        lambda url, tool, args, tok: {"ok": False, "isError": True,
                                                      "text": "ValueError: needs a prompt"})
    out = meshsvc.call("rainbowblock/audio-mcp", "audio_render",
                       args={"wrong": 1}, actor="portal")
    assert not out["ok"] and out["state"] == "rejected"
    assert "needs a prompt" in out["door_says"], "the door's own words, verbatim"
    assert out["inputSchema"]["required"] == ["prompt"], "and the fix, in the same answer"
    assert out["door"] == "rainbowblock/audio-mcp:8097"
    assert any(k == "mesh.call.rejected" for k, _ in events_of(mesh_db))


def test_a_revoked_identity_has_no_scopes_at_the_proxy(mesh_db, monkeypatch):
    """The door's _identity is the first gate; the proxy's scope read is
    the second - and scopes follow status, so a revoked token can never
    aim a control tool even if it reaches dispatch."""
    _proxy_mesh(monkeypatch)
    agents.issue("proxy-revoke", scopes=("read", "write"))
    assert meshsvc._agent_scopes("agent:proxy-revoke") == ["read", "write"]
    agents.revoke("proxy-revoke")
    assert meshsvc._agent_scopes("agent:proxy-revoke") == []
    out = meshsvc.call("rainbowblock", "mesh_lease", args={}, actor="agent:proxy-revoke")
    assert not out["ok"] and "write" in out["error"]


# ------------------------------------------------- P6: the price of a door

def _priced_mesh(monkeypatch):
    """One node, four rows (two running gateways, a running portal door,
    one stopped), and a counting door_tools: the price lane with no live
    mesh."""
    monkeypatch.setattr(meshplace, "bundle", lambda force=False: {"nodes": [
        {"ok": True, "node": "rainbowblock", "url": "http://rb:8092",
         "cards": [], "services": [
             {"id": "audio-mcp", "kind": "gateway", "port": 8097, "status": "enabled",
              "observed": {"drift": False, "port_open": True, "state": "running"}},
             {"id": "forge-mcp", "kind": "gateway", "port": 8096, "status": "enabled",
              "observed": {"drift": False, "port_open": True, "state": "running"}},
             {"id": "halo-kb", "kind": "gateway", "port": 8090, "status": "enabled",
              "observed": {"drift": False, "port_open": True, "state": "running"}},
             {"id": "llama-router", "kind": "gateway", "port": 8082, "status": "enabled",
              "observed": {"drift": False, "port_open": False, "state": "stopped"}}]}]})
    seen: list = []

    def fake_tools(url, timeout=12.0):
        seen.append(url)
        return [{"name": "x", "inputSchema": {"type": "object"}}] * 4

    monkeypatch.setattr(meshsvc, "door_tools", fake_tools)
    monkeypatch.setattr(meshsvc, "_portal_port", lambda: 8090)
    monkeypatch.setattr(meshsvc, "_price_cache", {})
    monkeypatch.setattr(meshsvc, "_price_at", 0.0)
    return seen


def test_door_prices_are_measured_once_and_ttl_cached(mesh_db, monkeypatch):
    seen = _priced_mesh(monkeypatch)
    snap = meshsvc.prices(refresh=True)
    assert set(snap["doors"]) == {"http://rb:8092", "http://rb:8097",
                                  "http://rb:8096", "http://rb:8090"}, \
        "meshd doors and RUNNING gateway rows are priced; a stopped door is not"
    assert "http://rb:8082" not in seen, "a stopped door has no schema to pay"
    assert len(seen) == 3, "the portal door (:8090) is measured, never dialed"
    payload = json.dumps([{"name": "x", "inputSchema": {"type": "object"}}] * 4)
    d = snap["doors"]["http://rb:8097"]
    assert d["chars"] == len(payload) and d["tokens"] == round(len(payload) / 3.5)
    meshsvc.prices(refresh=True)  # TTL honored: the page does not fan out
    assert len(seen) == 3, "the snapshot is the law: no door call per request"


def test_the_portal_door_is_priced_where_it_lives(mesh_db, monkeypatch):
    """The portal door speaks /api/mcp and wants a bearer the mesh token
    does not satisfy - so its price is read from THIS process's tool list,
    not by dialing ourselves."""
    seen = _priced_mesh(monkeypatch)
    snap = meshsvc.prices(refresh=True)
    me = snap["doors"]["http://rb:8090"]
    assert me["local"] is True and me["tokens"] > 0
    assert "http://rb:8090" not in seen, "no self-dial: the list is right here"
    import json as _json
    from app.core import kb_mcp
    assert me["chars"] == len(_json.dumps(kb_mcp.TOOLS))


def test_a_dead_door_is_recorded_by_name(mesh_db, monkeypatch):
    _priced_mesh(monkeypatch)

    def boom(url, timeout=12.0):
        raise RuntimeError("nope")

    monkeypatch.setattr(meshsvc, "door_tools", boom)
    assert meshsvc.price_door("http://rb:8097") == {"error": "RuntimeError"}


def test_services_price_true_prices_rows_and_brief_stays_brief(mesh_db, monkeypatch):
    _priced_mesh(monkeypatch)
    meshsvc.prices(refresh=True)
    priced = meshsvc.services(actor="portal", brief=True, price=True)
    plain = meshsvc.services(actor="portal", brief=True)
    d0 = priced["doors"][0]
    assert "passive" not in plain["doors"][0], "brief stays brief: price is opt-in"
    assert d0["passive"]["rows"]["audio-mcp"] > 0
    assert d0["passive"]["rows"]["llama-router"] is None, \
        "a stopped row is known-not-priced: that is the truth, not a zero"
    assert len(json.dumps(priced)) - len(json.dumps(plain)) < 400, \
        "the price rides in ~one line: the tree stays cheap"
    m = meshsvc.price_map()
    assert m["doors"]["rainbowblock"]["rows"]["audio-mcp"] > 0, \
        "the site's view of the snapshot: node -> rows -> tokens, no URLs"


def test_price_true_kicks_its_own_fill(mesh_db, monkeypatch):
    """A harness asking for prices cannot depend on a human opening the
    page: the ask itself kicks the fill off-request, and an unmeasured
    snapshot says so in words instead of leaving unexplained nulls."""
    _priced_mesh(monkeypatch)
    seen = {}

    def fake_prices(refresh=False, nodes=None, background=False):
        seen["kw"] = (refresh, background)
        return {"at": 0.0, "doors": {}}

    monkeypatch.setattr(meshsvc, "prices", fake_prices)
    out = meshsvc.services(actor="portal", brief=True, price=True)
    assert seen["kw"] == (True, True), "the ask fills off-request, never inline in the answer"
    assert "measuring" in out["doors"][0]["passive"].get("state", "")


# ------------------------------------------------- P7: the door speaks the model's size

def test_the_door_speaks_the_size_of_a_small_identity(mesh_db, monkeypatch):
    """The acceptance test's finding (2026-12-14): a 2B model in an 8k
    window paid ~1,656 tokens of description it never needed, and called
    mesh_services WITHOUT brief - a ~10 KB answer, half the window, paid
    again on every later request. So the owner names small identities and
    the door shapes itself: dense descriptions, schemas intact, and brief
    is the DEFAULT (enforced, not suggested)."""
    from types import SimpleNamespace
    _, tok = agents.issue("tiny-harness", scopes=("read", "write"))
    monkeypatch.setattr(portalsettings, "get_value",
                        lambda key, *a, **k: "tiny-harness"
                        if key == "mesh_small_context" else "")
    req = SimpleNamespace(headers={"authorization": f"Bearer {tok}"}, cookies={})
    assert kb_http._identity(req)[0] == "agent:tiny-harness"
    assert kb_http._is_small("agent:tiny-harness") is True
    assert kb_http._is_small("agent:big-session") is False
    assert kb_http._is_small("portal") is False, "the portal session is a big session"

    full = kb_mcp.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})["result"]["tools"]
    dense = kb_mcp.dense(full)
    hinted = [t | {"description": t["description"] + kb_http._SMALL_HINT.get(t["name"], "")}
              for t in dense]
    f, d, h = len(json.dumps(full)), len(json.dumps(dense)), len(json.dumps(hinted))
    assert d < f * 0.8 and h < f * 0.85, \
        f"dense must pay for less prose (full {f} -> dense {d} -> hinted {h})"
    assert all(t.get("inputSchema") for t in dense), "validation is not prose: schemas stay"
    assert all(len(t["description"]) <= 330 for t in hinted)

    call = {"jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "mesh_services", "arguments": {}}}
    shaped = kb_http._small_defaults("mesh_services", call, "agent:tiny-harness")
    assert shaped["params"]["arguments"]["brief"] is True, "the flag a 2B model forgets"
    explicit = {"params": {"name": "mesh_services", "arguments": {"brief": False}}}
    assert kb_http._small_defaults("mesh_services", explicit, "agent:tiny-harness") is explicit, \
        "defaults are shaped, capability is not hidden"
    assert kb_http._small_defaults("mesh_services", call, "agent:big-session") is call
