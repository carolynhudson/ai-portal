"""Mesh secrets-store lane on /mesh (finding #85): confirm-gated put /
rm / share and their redaction law.

The gap these tests exist for: the zero-knowledge vault had no portal
lane, so secrets entered by hand-run meshctl; the fix adds a route layer
and this file pins its promises:

  * put/rm/share refuse without confirm (409) - the server re-checks the
    owner's word, it does not trust the page;
  * responses and the audit carry names, kinds, sizes, recipients -
    NEVER values; the value reaches meshctl only through a temp file
    (--from), never argv;
  * record-name and recipient validation refuse non-record shapes;
    empty and oversize values refuse;
  * GET /api/mesh/secrets is metadata-only.

The meshctl stub records argv; the put branch reads the temp file back
so a leak into argv would show in the log.
"""
import json
import os
import stat
import tempfile

os.environ.setdefault("AI_PORTAL_HOME", tempfile.mkdtemp(prefix="aipp-msui-"))
os.environ.setdefault("AI_PORTAL_PASSWORD", "test-password-123")

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.core import config as cfg, db, meshhub  # noqa: E402
from app.main import app  # noqa: E402

VAL = "hf_Sup3rS3cr3tValu3_NOT_FOR_LOGS_0123456789"

STUB = """#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
log = os.environ["STUB_LOG"]
with open(log, "a") as f:
    f.write(json.dumps(args) + "\\n")
cmd = args[0]
if cmd == "nodesjson":
    print(json.dumps({"nodes": [{"name": "halo", "fp": "a" * 64, "agepub": "age1x"},
                                {"name": "forge", "fp": "b" * 64, "agepub": "age1y"}]}))
elif cmd == "lsjson":
    print(json.dumps({"secrets": [{"name": "forge-key", "kind": "secret", "size": 12,
                                   "recipients": ["halo"], "updated": 1, "owner": "a" * 64,
                                   "id": "i", "sha": "s", "created": 0}]}))
elif cmd == "get":
    sys.stdout.buffer.write(b"ciphertext-bytes")
elif cmd == "put":
    i = args.index("--from")
    val = open(args[i + 1], "rb").read()
    with open(log, "a") as f:
        f.write(json.dumps(["FILEBYTES", len(val)]) + "\\n")
    print("stored ok")
elif cmd in ("rm", "share"):
    print("ok")
"""


@pytest.fixture()
def stub(tmp_path, monkeypatch):
    exe = tmp_path / "meshctl"
    exe.write_text(STUB)
    exe.chmod(exe.stat().st_mode | stat.S_IEXEC)
    log = tmp_path / "calls.jsonl"
    log.touch()
    monkeypatch.setenv("AIPP_MESHCTL", str(exe))
    monkeypatch.setenv("STUB_LOG", str(log))
    return log


def _calls(log):
    return [json.loads(l) for l in log.read_text().splitlines()]


@pytest.fixture()
def client():
    c = TestClient(app)
    c.cookies.set(cfg.COOKIE_NAME, cfg.make_token(cfg.load()))
    return c


def _events(kind):
    """Audit rows by kind, read through the db API: the routes write on a
    worker thread (thread-local conn), the file is the meeting point."""
    return " ".join(str(dict(r)) for r in
                    db.query("SELECT detail FROM events WHERE kind = ?", (kind,)))


# ---------------------------------------------------------------- auth gate
def test_the_vault_endpoints_require_auth():
    anon = TestClient(app)
    assert anon.get("/api/mesh/secrets", follow_redirects=False).status_code == 401
    for url in ("/api/mesh/secrets/put", "/api/mesh/secrets/rm", "/api/mesh/secrets/share"):
        r = anon.post(url, json={"name": "x", "value": "v", "confirm": True},
                      follow_redirects=False)
        assert r.status_code == 401, url


# ---------------------------------------------------------------- confirm gate
def test_put_refuses_without_confirm_and_never_calls_meshctl(client, stub):
    r = client.post("/api/mesh/secrets/put",
                    json={"name": "forge-key", "value": VAL, "confirm": False})
    assert r.status_code == 409
    assert "confirm" in r.json()["detail"]
    assert _calls(stub) == [], "meshctl moved without the owner's confirm"


def test_rm_share_refuse_without_confirm(client, stub):
    assert client.post("/api/mesh/secrets/rm",
                       json={"name": "forge-key", "confirm": False}).status_code == 409
    assert client.post("/api/mesh/secrets/share",
                       json={"name": "forge-key", "recipients": "halo",
                             "confirm": False}).status_code == 409
    assert _calls(stub) == []


# ---------------------------------------------------------------- put lane
def test_put_happy_value_never_leaves_the_vault_lane(client, stub):
    r = client.post("/api/mesh/secrets/put",
                    json={"name": "forge-key", "value": VAL,
                          "recipients": "halo,forge", "confirm": True})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["ok"] and d["name"] == "forge-key" and d["bytes"] == len(VAL)
    assert d["recipients"] == ["halo", "forge"]
    body = r.text
    assert VAL not in body, "the response echoed the value"
    calls = _calls(stub)
    put = [c for c in calls if c and c[0] == "put"][0]
    assert put[1] == "forge-key" and "--to" in put and put[put.index("--to") + 1] == "halo,forge"
    assert VAL not in json.dumps(calls), "the value rode argv into the stub log"
    assert ["FILEBYTES", len(VAL)] in calls, "the value never reached meshctl via the temp file"
    ev = _events("mesh-secret-put")
    assert "forge-key" in ev and f"bytes={len(VAL)}" in ev and "recipients=halo,forge" in ev
    assert VAL not in ev, "a live secret reached the audit trail"


def test_put_self_only_omits_to(client, stub):
    r = client.post("/api/mesh/secrets/put",
                    json={"name": "solo-key", "value": "v" * 16, "confirm": True})
    assert r.status_code == 200
    put = [c for c in _calls(stub) if c and c[0] == "put"][0]
    assert "--to" not in put


def test_put_refuses_empty_oversize_bad_names(client, stub):
    assert client.post("/api/mesh/secrets/put",
                       json={"name": "ok-name", "value": "", "confirm": True}).status_code == 422
    assert client.post("/api/mesh/secrets/put",
                       json={"name": "ok-name", "value": "x" * 70000,
                             "confirm": True}).status_code == 422
    for bad in ("Forge Key", "_lead", "", "a" * 65, "has space"):
        r = client.post("/api/mesh/secrets/put",
                        json={"name": bad, "value": "v", "confirm": True})
        assert r.status_code == 422, bad
    r = client.post("/api/mesh/secrets/put",
                    json={"name": "ok-name", "value": "v", "recipients": "halo,For Ge",
                          "confirm": True})
    assert r.status_code == 422
    assert _calls(stub) == [], "refusals must not reach meshctl"


def test_put_hub_failure_degrades_with_reason(client, stub, monkeypatch):
    def boom(*a, **k):
        raise meshhub.MeshHubError("all hubs failed: CertificateExpired")
    monkeypatch.setattr(meshhub, "put", boom)
    r = client.post("/api/mesh/secrets/put",
                    json={"name": "forge-key", "value": VAL, "confirm": True})
    assert r.status_code == 502
    assert "CertificateExpired" in r.json()["detail"]
    assert VAL not in r.text
    assert "ok=False" in _events("mesh-secret-put")


# ---------------------------------------------------------------- rm / share
def test_rm_happy_names_only(client, stub):
    r = client.post("/api/mesh/secrets/rm", json={"name": "forge-key", "confirm": True})
    assert r.status_code == 200 and r.json()["ok"]
    assert ["rm", "forge-key"] in _calls(stub)
    assert "mesh-secret-rm" not in _events("mesh-secret-put")  # kinds do not cross
    assert "name=forge-key ok=True" in _events("mesh-secret-rm")


def test_share_happy_and_refuses_empty_recipients(client, stub):
    assert client.post("/api/mesh/secrets/share",
                       json={"name": "forge-key", "recipients": "", "confirm": True}).status_code == 422
    r = client.post("/api/mesh/secrets/share",
                    json={"name": "forge-key", "recipients": "forge", "confirm": True})
    assert r.status_code == 200 and r.json()["recipients"] == ["forge"]
    sh = [c for c in _calls(stub) if c and c[0] == "share"][0]
    assert sh[:2] == ["share", "forge-key"] and sh[sh.index("--to") + 1] == "forge"
    assert "recipients=forge" in _events("mesh-secret-share")


# ---------------------------------------------------------------- listing
def test_secrets_listing_is_metadata_only(client, stub):
    r = client.get("/api/mesh/secrets")
    assert r.status_code == 200
    d = r.json()
    assert d["ok"] and d["nodes"] == ["forge", "halo"]
    row = d["secrets"][0]
    assert row["name"] == "forge-key"
    assert set(row) <= {"name", "kind", "size", "recipients", "updated", "ago"}


def test_secrets_listing_degrades_honestly(client, monkeypatch):
    def boom(*a, **k):
        raise meshhub.MeshHubError("meshctl not installed")
    monkeypatch.setattr(meshhub, "listing", boom)
    d = client.get("/api/mesh/secrets").json()
    assert d["ok"] is False and "meshctl" in d["error"] and d["secrets"] == []
