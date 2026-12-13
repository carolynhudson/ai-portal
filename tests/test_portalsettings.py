"""The projects root — the one portal setting that says where an agent may write (§6.14.1n).

`portalsettings.validate_projects_root` is read-only and answers with a reason, so the tests are
about *which* values are refused and whether the refusal is the fact a person can act on. Every
test works in a temporary home; the operator's real `~/ai` tree is never touched — `home()` and
`portal_home()` are patched, which is also the seam the tests use to place a path outside the home
and a path inside the portal's own home.
"""
from __future__ import annotations

import os

import pytest

from app import vitals
from app.core import portalsettings


@pytest.fixture
def sandbox(tmp_path, monkeypatch):
    """A home directory, a portal home under it, and nothing else."""
    home = tmp_path / "home"
    home.mkdir()
    (home / "ai").mkdir()
    monkeypatch.setattr(portalsettings, "home", lambda: str(home))
    monkeypatch.setattr(portalsettings, "portal_home", lambda: str(home / "ai"))
    return home


# --- the accept/refusal line ---------------------------------------------------------------

def test_the_default_is_the_folder_the_operator_named(sandbox, monkeypatch):
    monkeypatch.setenv("HOME", str(sandbox))
    v = portalsettings.validate_projects_root("~/ai-projects")
    assert v["ok"], v
    assert v["path"] == os.path.realpath(str(sandbox / "ai-projects"))
    assert v["will_create"] is True and v["exists"] is False, "a missing folder is fine; creation is a separate ask"


def test_a_path_that_already_exists_is_accepted_and_reported_as_existing(sandbox):
    target = sandbox / "code"
    target.mkdir()
    v = portalsettings.validate_projects_root(str(target))
    assert v["ok"] and v["exists"] is True and v.get("will_create") is False


def test_a_relative_path_is_refused_because_it_depends_on_where_the_service_started(sandbox):
    v = portalsettings.validate_projects_root("ai-projects")
    assert not v["ok"]
    assert "relative" in v["error"] and "~/ai-projects" in v["error"], "the refusal names the fix"


def test_a_path_outside_the_home_is_refused_and_names_the_home(sandbox):
    outside = str(sandbox.parent / "anywhere-projects")
    v = portalsettings.validate_projects_root(outside)
    assert not v["ok"]
    assert os.path.realpath(outside) in v["error"]
    assert os.path.realpath(str(sandbox)) in v["error"], "the operator is told what the portal considers reachable"


def test_the_portal_home_itself_and_anything_inside_it_are_refused(sandbox):
    inside = portalsettings.validate_projects_root(str(sandbox / "ai" / "projects"))
    assert not inside["ok"] and "portal's own home" in inside["error"]

    exact = portalsettings.validate_projects_root(str(sandbox / "ai"))
    assert not exact["ok"] and "model library" in exact["error"]


def test_a_path_escaping_the_home_through_dotdot_is_refused(sandbox):
    v = portalsettings.validate_projects_root("~/../outside")
    assert not v["ok"] and "outside your home" in v["error"]


def test_an_existing_file_is_refused_as_what_it_is(sandbox):
    f = sandbox / "notes.txt"
    f.write_text("not a folder")
    v = portalsettings.validate_projects_root(str(f))
    assert not v["ok"] and "is not a directory" in v["error"]


def test_a_file_as_the_ancestor_of_a_missing_folder_is_refused(sandbox):
    f = sandbox / "notes.txt"
    f.write_text("not a folder")
    v = portalsettings.validate_projects_root(str(f / "projects"))
    assert not v["ok"]
    assert str(f) in v["error"], "the refusal names the ancestor that blocks it, not the leaf that does not exist"


def test_an_unwriteable_ancestor_is_refused_before_the_setting_is_saved(sandbox):
    locked = sandbox / "locked"
    locked.mkdir(mode=0o500)
    v = portalsettings.validate_projects_root(str(locked / "projects"))
    assert not v["ok"] and "not writable" in v["error"], "a save that succeeds and a create that never does is the failure this prevents"
    locked.chmod(0o700)


def test_a_non_string_is_refused_without_a_traceback(sandbox):
    for value in (None, 7, ["~/ai-projects"], {"path": "~/ai-projects"}):
        v = portalsettings.validate_projects_root(value)
        assert not v["ok"] and "path string" in v["error"]


def test_an_empty_string_is_refused(sandbox):
    assert "empty" in portalsettings.validate_projects_root("   ")["error"]


def test_a_null_byte_is_refused(sandbox):
    assert "null byte" in portalsettings.validate_projects_root("~/ai-projects\x00")["error"]


def test_deep_traversal_is_refused(sandbox):
    v = portalsettings.validate_projects_root("~/ai-projects/" + "../" * 40 + "x")
    assert not v["ok"] and "traversal" in v["error"]


# --- storing it ---------------------------------------------------------------------------

def test_an_unknown_key_is_refused_and_names_the_keys_the_page_can_write(sandbox, monkeypatch):
    monkeypatch.setattr(portalsettings.db, "set_setting", lambda *a, **k: pytest.fail("a refusal must not write"))
    out = portalsettings.set_value("router_poll_ms", 10)
    assert not out["ok"]
    assert "projects_root" in out["error"], "the answer says what the page can write, not just no"


def test_an_accepted_value_is_stored_and_read_back_as_the_same_string(sandbox, monkeypatch):
    store: dict[str, str] = {}
    monkeypatch.setattr(portalsettings.db, "set_setting", lambda k, v: store.__setitem__(k, str(v)))
    monkeypatch.setattr(portalsettings.db, "get_setting", lambda k, default=None: store.get(k, default))

    target = sandbox / "work"
    out = portalsettings.set_value("projects_root", f"  {target}  ")
    assert out["ok"], out
    assert store["projects_root"] == str(target), "the stray spaces are trimmed at the boundary, not stored"
    assert portalsettings.projects_root() == os.path.realpath(str(target))


def test_a_refused_value_never_reaches_the_store(sandbox, monkeypatch):
    store: dict[str, str] = {}
    monkeypatch.setattr(portalsettings.db, "set_setting", lambda k, v: store.__setitem__(k, str(v)))
    out = portalsettings.set_value("projects_root", str(sandbox.parent / "nope"))
    assert not out["ok"] and store == {}


def test_view_reports_the_effective_value_and_the_path_it_resolves_to(sandbox, monkeypatch):
    # The store is the sandbox's own row, written the way the page writes it. Patching
    # `db.current_settings` process-wide leaks into every later test in the process — the portal's
    # read endpoint answers through it, so a patched read made *this* test's assertions pass while
    # the endpoint test behind it stopped reading a store at all (measured: green alone, failing in
    # the full suite). A fixture's mutations must be as local as the fixture's home.
    portalsettings.db.init()
    portalsettings.db.set_setting("projects_root", "~/ai-projects")
    monkeypatch.setenv("HOME", str(sandbox))
    v = portalsettings.view()["projects_root"]
    assert v["kind"] == "text" and v["default"] == "~/ai-projects"
    assert v["path"] == os.path.realpath(str(sandbox / "ai-projects"))
    assert v["exists"] is False
    assert "folder" in v["help"]


# --- the endpoints (D1: every read is also an endpoint) ------------------------------------

def _client():
    from fastapi.testclient import TestClient

    from app.core import config as cfg
    from app.main import app
    c = TestClient(app)
    c.cookies.set(cfg.COOKIE_NAME, cfg.make_token(cfg.load()))
    return c


def test_the_endpoints_require_auth():
    from fastapi.testclient import TestClient

    from app.main import app
    c = TestClient(app)
    assert c.get("/api/settings/portal", follow_redirects=False).status_code == 401
    assert c.post("/api/settings/portal", json={"key": "projects_root", "value": "~/x"},
                  follow_redirects=False).status_code == 401
    assert c.post("/api/settings/portal/validate", json={"key": "projects_root", "value": "~/x"},
                  follow_redirects=False).status_code == 401


def test_the_read_endpoint_answers_the_page():
    c = _client()
    r = c.get("/api/settings/portal")
    assert r.status_code == 200, r.text
    row = r.json()["projects_root"]
    for key in ("kind", "default", "help", "value", "path", "exists"):
        assert key in row, key


def test_validate_answers_without_saving(sandbox, monkeypatch):
    monkeypatch.setattr(portalsettings.db, "set_setting", lambda *a, **k: pytest.fail("validate must not write"))
    c = _client()
    r = c.post("/api/settings/portal/validate", json={"key": "projects_root", "value": "relative/path"})
    assert r.status_code == 200, "a refusal is an answer, not an HTTP error"
    assert r.json()["ok"] is False and "relative" in r.json()["error"]


def test_the_write_endpoint_refuses_with_the_reason_the_page_shows(sandbox):
    c = _client()
    outside = str(sandbox.parent / "nope")
    r = c.post("/api/settings/portal", json={"key": "projects_root", "value": outside})
    assert r.status_code == 409, r.text
    assert "outside your home" in r.json()["detail"]


def test_the_write_endpoint_refuses_an_unknown_key_by_name():
    c = _client()
    r = c.post("/api/settings/portal", json={"key": "secrets_path", "value": "~/x"})
    assert r.status_code == 409
    assert "secrets_path" in r.json()["detail"] and "projects_root" in r.json()["detail"]


def test_the_write_endpoint_accepts_a_path_inside_the_home(sandbox, monkeypatch):
    store: dict[str, str] = {}
    monkeypatch.setattr(portalsettings.db, "set_setting", lambda k, v: store.__setitem__(k, str(v)))
    monkeypatch.setattr(portalsettings.db, "get_setting", lambda k, default=None: store.get(k, default))
    target = sandbox / "projects"
    c = _client()
    r = c.post("/api/settings/portal", json={"key": "projects_root", "value": str(target)})
    assert r.status_code == 200, r.text
    assert store["projects_root"] == str(target), "the endpoint stores the string; db.set_setting does the encoding"


def test_projects_root_is_in_the_settings_the_dashboard_reads(sandbox):
    # Asserted against *this* sandbox's store: the default is $HOME-derived, and a test that
    # asserts a literal without seeding the store passes only when an earlier test in the process
    # happens to have left that literal behind.
    portalsettings.db.init()
    portalsettings.db.set_setting("projects_root", str(sandbox / "ai-projects"))
    c = _client()
    assert c.get("/api/settings").json()["projects_root"] == str(sandbox / "ai-projects")


# --- the vitals thresholds (queue 41) -------------------------------------------------------
#
# The operator's rule for the dashboard's thresholds: they are portal settings, not constants in
# the dashboard's script. A number the operator cannot change is a number the operator does not own,
# and a page that writes a number the reader refuses quietly is a page that lies about saving.

def test_the_vitals_thresholds_are_portal_settings():
    """Registered in the same registry the settings page reads, with a numeric control. A key the
    page does not know is a threshold the operator edits by editing a file."""
    for key in vitals.THRESHOLD_KEYS:
        assert key in portalsettings.PORTAL_SETTINGS, key
        spec = portalsettings.PORTAL_SETTINGS[key]
        assert spec["kind"] == "float", f"{key} renders as a {spec['kind']} control"
        assert spec["default"] == vitals.DEFAULTS[key], f"{key} default is not vitals'"


def test_the_threshold_defaults_the_page_shows_are_the_ones_the_strip_uses(sandbox):
    """Two sources of truth for a number is two numbers that disagree. The page's `default` and
    the reader's default are asserted equal, through the view the page consumes."""
    view = portalsettings.view()
    for key in vitals.THRESHOLD_KEYS:
        assert view[key]["value"] == vitals.DEFAULTS[key], key
        assert view[key]["kind"] == "float"


def test_a_stored_threshold_replaces_only_that_threshold(sandbox, monkeypatch):
    monkeypatch.setattr(portalsettings, "home", lambda: str(sandbox))
    out = portalsettings.set_value("vram_danger", 50)
    assert out["ok"] is True, out
    assert portalsettings.get_value("vram_danger") == 50.0
    assert portalsettings.get_value("pool_danger") == vitals.DEFAULTS["pool_danger"]


def test_a_threshold_the_strip_would_ignore_is_refused_at_the_gate():
    """`validate` is asked *before* Save. A value the reader would fall back on must not be
    savable, because a saved value that does nothing is worse than a refused one."""
    for bad in ("seventy", -1, 140, True, {"a": 1}):
        out = portalsettings.validate_threshold("vram_danger", bad)
        assert out["ok"] is False, f"{bad!r} was accepted"
        assert "vram_danger" in out["error"], out
    assert portalsettings.validate_threshold("vram_danger", 88)["ok"] is True


def test_the_ladder_is_refused_at_the_gate(sandbox, monkeypatch):
    """`pool_danger` below `pool_watch` is savable by a page with no rule and is the one
    configuration that makes the strip lie: the danger rung fires before the watch rung exists."""
    out = portalsettings.validate_threshold("pool_danger", 40.0)
    assert out["ok"] is False and "pool_watch" in out["error"], out
    out = portalsettings.validate_threshold("pool_watch", 95.0)
    assert out["ok"] is False and "pool_danger" in out["error"], out
    # Unset on the other side: a lone value has no rung to disagree with.
    assert portalsettings.validate_threshold("vram_danger", 95.0)["ok"] is True


def test_a_stored_threshold_set_that_cannot_be_read_is_said_by_the_strip():
    """A threshold the operator saved that the reader cannot use must appear on the strip. Silent
    fallback is the failure mode this repo has been bitten by in every other read path."""
    snap = {"ts": 1.0, "memory": {"total": 100, "available": 50},
            "disk": {"root": None, "ai": None}, "gpu": None,
            "_thresholds": {"pool_watch": "seventy"}}
    out = vitals.strip(snap)
    assert out["thresholds_error"], out
    assert "pool_watch" in out["thresholds_error"]


# --- the remote forge URL (§6.14.1x: the settings page's forge card) -----------------------

def test_the_forge_url_accepts_the_shape_the_owner_pastes():
    ok = portalsettings.validate_remote_forge_url("http://RainbowBlock.local:8188")
    assert ok["ok"] and ok["host"] == "rainbowblock.local"
    # loopback and LAN addresses are the same shape; a bare host is valid
    assert portalsettings.validate_remote_forge_url("http://192.168.1.30:8188")["ok"]
    assert portalsettings.validate_remote_forge_url("http://localhost")["ok"]  # port 8188 default


def test_the_forge_url_refusals_name_the_fact():
    v = portalsettings.validate_remote_forge_url("http://user:pass@host:8188")
    assert not v["ok"] and "credentials" in v["error"]
    v = portalsettings.validate_remote_forge_url("ftp://host:21")
    assert not v["ok"] and "scheme" in v["error"]
    v = portalsettings.validate_remote_forge_url("RainbowBlock.local:8188")
    assert not v["ok"]
    v = portalsettings.validate_remote_forge_url("")
    assert not v["ok"]
    v = portalsettings.validate_remote_forge_url("http://host:99999")
    assert not v["ok"] and "port" in v["error"]


def test_the_forge_url_saves_and_the_view_sees_it_as_a_url_not_a_path(sandbox, monkeypatch):
    monkeypatch.setenv("HOME", str(sandbox))
    out = portalsettings.set_value("remote_forge_url", "http://rainbowbox.local:8188")
    assert out["ok"] and out["host"] == "rainbowbox.local"
    row = portalsettings.view()["remote_forge_url"]
    assert row["value"] == "http://rainbowbox.local:8188"
    assert "path" not in row, "a URL is not a folder: view() must not resolve it as a path"


# --- the mesh door list (P3: doors are per-node owner data; services are
#     each node's own announcement - the portal never lists a service) -------

def test_mesh_doors_stores_cleaned_per_node_urls(sandbox, monkeypatch):
    monkeypatch.setenv("HOME", str(sandbox))
    out = portalsettings.set_value(
        "mesh_doors", "http://127.0.0.1:8092, http://RainbowBlock.home.lan:8092/")
    assert out["ok"]
    assert out["doors"] == ["http://127.0.0.1:8092", "http://RainbowBlock.home.lan:8092"]
    # a door named twice is one door
    out = portalsettings.set_value("mesh_doors", "http://a:8092, http://a:8092")
    assert out["ok"] and out["doors"] == ["http://a:8092"]
    # empty is legal: the forge seed door stays, the list adds nothing
    out = portalsettings.set_value("mesh_doors", "")
    assert out["ok"] and out["value"] == ""


def test_mesh_doors_refusals_name_the_fact(sandbox, monkeypatch):
    monkeypatch.setenv("HOME", str(sandbox))
    for bad, why in [("http://node", "port"),        # a door needs an explicit port
                     ("ftp://node:8092", "scheme"),
                     ("http://u:p@node:8092", "credentials")]:
        out = portalsettings.set_value("mesh_doors", bad)
        assert not out["ok"], bad
        assert why in out["error"], (bad, out.get("error"))


def test_the_door_list_saves_and_the_endpoint_returns_the_cleaned_row(sandbox, monkeypatch):
    monkeypatch.setenv("HOME", str(sandbox))
    c = _client()
    r = c.post("/api/settings/portal", json={
        "key": "mesh_doors",
        "value": "http://node-a:8092,http://node-a:8092, http://node-b:8092"})
    assert r.status_code == 200, r.text
    assert r.json()["doors"] == ["http://node-a:8092", "http://node-b:8092"]
    assert portalsettings.get_value("mesh_doors") == "http://node-a:8092,http://node-b:8092"
    r = c.post("/api/settings/portal", json={"key": "mesh_doors", "value": "http://u:p@x:8092"})
    assert r.status_code == 409 and "credentials" in r.json()["detail"]


def test_the_forge_endpoints_answer_the_card(sandbox, monkeypatch):
    monkeypatch.setenv("HOME", str(sandbox))
    c = _client()
    g = c.get("/api/settings/forge")
    assert g.status_code == 200, g.text
    body = g.json()
    assert set(body) == {"url", "probe"} and "ok" in body["probe"]

    # the page's contract: Test needs confirm, and the probe answers with a reason
    t = c.post("/api/settings/forge/test", json={"url": "http://127.0.0.1:1/", "confirm": False})
    assert t.status_code == 409
    t = c.post("/api/settings/forge/test", json={"url": "http://127.0.0.1:1/", "confirm": True})
    assert t.status_code == 200 and t.json()["ok"] is False and t.json()["error"]

    # a refused URL is refused by the setting, not stored
    r = c.post("/api/settings/portal", json={"key": "remote_forge_url",
                                             "value": "http://u:p@x:8188"})
    assert r.status_code == 409 and "credentials" in r.json()["detail"]


def test_the_forge_endpoints_require_auth():
    from fastapi.testclient import TestClient

    from app.main import app
    c = TestClient(app)
    assert c.get("/api/settings/forge", follow_redirects=False).status_code == 401
    assert c.post("/api/settings/forge/test", json={"url": "http://x", "confirm": True},
                  follow_redirects=False).status_code == 401
