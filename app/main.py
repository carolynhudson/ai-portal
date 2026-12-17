"""FastAPI application: auth, HTML pages (HTMX+Jinja), and the JSON API.

Frontend note (decision D1): the UI is HTMX + Jinja with *no JS build step*.
Every read is also exposed as a ``/api/*`` JSON endpoint, and templates may
embed small inline ``<script>`` blocks, so adding a chart (e.g. CPU/RAM) is
just a ``<canvas>`` + a few lines of JS that ``fetch()`` an existing endpoint —
no front-end re-engineering.
"""
from __future__ import annotations

import contextlib
import errno
import hmac
import json
import math
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import urllib.parse
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import JSONResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from . import __version__, metrics, providers
from . import router as router_mod
from .core import (
    agents,
    agentconfig,
    llamakey,
    meshhub,
    meshllama,
    meshllm,
    meshplace,
    meshstatus,
    meshsvc,
    svc_actions,
    db,
    harnessctl,
    harnessupd,
    health,
    hfgrab,
    kb,
    kb_http,
    llamakey,
    logsetup,
    model_config,
    modeladd,
    modelindex,
    modelmigrate,
    memory,
    network,
    paths,
    personality,
    portalsettings,
    presets_store,
    projects,
    pushgate,
    ratelimit,
    routerctl,
    serviceconf,
    serviceenv,
    settingrows,
    systemd,
    updater,
    workroom,
)
from .core import config as cfg
from .providers import PROVIDERS
from .providers import get as get_provider

HERE = Path(__file__).resolve().parent
WEB = HERE.parent / "web"
STARTED_AT = time.time()


def _build_info() -> dict:
    """Which commit this process is running.

    ``app.deploy`` stamps ``BUILD.json`` into the deployed tree; comparing that
    with ``/healthz`` is how "deployed" and "actually serving" become one
    checkable fact (an ``enable --now`` on an active unit does not restart it,
    which once made a deploy look successful while the old code kept running).
    A source checkout has no BUILD.json — which is itself the answer.
    """
    for p in (HERE.parent / "BUILD.json", HERE / "BUILD.json"):
        try:
            info = json.loads(p.read_text())
            if isinstance(info, dict):
                return info
        except (OSError, ValueError):
            continue
    return {"sha": None, "source": str(HERE.parent), "kind": "checkout"}


BUILD = _build_info()


class LoginBody(BaseModel):
    password: str


class ServiceActionBody(BaseModel):
    confirm: bool = False


class UpdateBody(BaseModel):
    target: str = "HEAD"    # "HEAD" (remote default branch) | tag | commit sha
    restart: bool = True    # restart the router once the new release is deployed
    smoke: bool = True      # boot a throwaway worker from the staged release
    dry: bool = False       # stop after staging+verify (deploy nothing)


class RollbackBody(BaseModel):
    release: str            # a name from /api/updates/llamacpp releases
    confirm: bool = False


class GpuUpdateBody(BaseModel):
    packages: list[str]     # subset of health apt gpu_pending; route enforces


class PersonalityApplyBody(BaseModel):
    """Which personality to write, optional edits on top of it, and explicit consent to write it.

    `confirm` defaults to False so a request that omits it is a refusal rather than an apply —
    the same rule as a router stop or a release delete (see PORTAL_PLAN §6).

    `global_edits` and `model_edits` are what the settings editor sends. They are raw on purpose:
    a form field is a string, and coercing strings into registry types is `personality`'s job with
    rules the same page documents, not something pydantic should decide by inferring a type here.
    """
    name: str
    global_edits: dict[str, str] = {}
    model_edits: dict[str, dict[str, str]] = {}
    confirm: bool = False


class PresetsRollbackBody(BaseModel):
    """Restore a named presets.ini snapshot. `confirm` for the same reason as above: this
    replaces a file the router reads and restarts the router."""
    stamp: str
    confirm: bool = False


class PushBody(BaseModel):
    """Commit + push on the operator's word. `confirm` because the mesh
    law is explicit: pushes to GitHub are owner-approved, so a request
    that omits it is a refusal, never a push."""
    message: str = ""
    confirm: bool = False


class PersonalitySaveBody(BaseModel):
    """Create or replace a custom personality.

    No `confirm`: this writes the portal's own definition table, not presets.ini, and it restarts
    nothing. `models_max` stays an int here rather than a string because it is the one value the
    portal itself parses and acts on (`_models_max` refuses the rest), and `models` is a list of
    library model ids and/or stored model config names — `None` meaning the whole library, which is
    what `default` means.
    """
    name: str
    models_max: int = 1
    note: str = ""
    models: list[str] | None = None
    global_edits: dict[str, str] = {}


class ModelConfigSaveBody(BaseModel):
    """Create or update a model config: a name the router will answer to, the library model it
    renames, and the settings that model gets. Values arrive raw for the same reason as an apply
    payload — a form field is a string and the registry decides the type."""
    name: str
    base_model: str
    note: str = ""
    settings: dict[str, str] = {}


class NamedBody(BaseModel):
    """Delete one personality or model config. `confirm` because a delete changes what the next
    apply would write, and because a config name is something other rows already reference."""
    name: str
    confirm: bool = False


class HarnessStartBody(BaseModel):
    """Start the harness host. `port` is a seam for tests and for a host someone wants off the
    default; `confirm` because this installs a systemd unit and starts a service that outlives the
    portal — it is not a button to press twice by accident."""
    port: int | None = None
    confirm: bool = False


class AgentMeshBody(BaseModel):
    """Apply the 'mesh' opencode provider entry (the /llm gateway).
    base_url is a seam for remote portals; ids extend the mesh picker
    ('auto' is always included); posture is the same permission shape
    the router sync uses, refused when unknown."""
    base_url: str | None = None
    posture: str = "project"
    ids: list[str] | None = None


class AgentSyncBody(BaseModel):
    """Regenerate the harness configs. `port` is a seam for the tests and for a router someone
    started on a non-default port; `posture` is the permission shape (§6.14.1m), and an unknown one
    is refused rather than silently read as the default."""
    port: int | None = None
    posture: str = "project"


class PortalSettingBody(BaseModel):
    """One portal setting, raw. `value` stays `Any` for the same reason an apply payload does: a
    number sent as a string, a path with a stray space, a null — each one is an answer the
    validator has to be able to *name*, not a 422 that tells the operator nothing (§6.14.1n)."""
    key: str
    value: Any = None


class AgentIssueBody(BaseModel):
    """Issue a mesh identity. `confirm` because the response carries a live
    token; scopes is the door's policy string ("read" | "read,write").
    `deliver_to` (a mesh node name, e.g. 'forge') also lands the token in
    the hub as record agent-token-<name> addressed to that node, so the
    box can `meshctl get` it — the paste becomes optional (mesh P4,
    docs/MESH_SERVICE_BROKER.md). Delivery failure never fails the issue."""
    name: str
    machine: str = ""
    scopes: str = "read"
    confirm: bool = False
    deliver_to: str = ""


class AgentRevokeBody(BaseModel):
    """Revoke an identity at the door. Revoking also rm's the hub record
    the token was delivered to (store hygiene: a dead credential stops
    being fetchable); a hub failure never blocks the door revocation."""
    name: str
    confirm: bool = False


class MeshPromoteBody(BaseModel):
    """Publish one quarantined mesh write. No `confirm`: promoting is
    additive (a fact joins the store; reject is the delete, gated)."""
    id: int


class MeshRejectBody(BaseModel):
    """Delete one quarantined mesh write. `confirm` because a delete removes
    what a peer's session recorded — the owner's call, made deliberately."""
    id: int
    confirm: bool = False


class MeshSecretPutBody(BaseModel):
    """Store one secret in the hub (meshctl encrypts client-side; the hub
    keeps age ciphertext only). `confirm` because this writes the mesh's
    credential store — the owner's word, re-checked server-side; the value
    rides this request once and is never echoed back."""
    name: str
    value: str
    kind: str = "secret"
    recipients: str = ""
    confirm: bool = False


class MeshSecretRmBody(BaseModel):
    """Delete one hub record. `confirm` because a delete removes a
    credential peers can fetch."""
    name: str
    confirm: bool = False


class MeshSecretShareBody(BaseModel):
    """Owner re-designation (client-side re-encrypt for new recipients).
    `confirm` because changing who-can-decrypt IS the grant."""
    name: str
    recipients: str
    confirm: bool = False


class WorkroomPostBody(BaseModel):
    """One post to a bench. The portal session self-promotes (mesh P1 law);
    this route is the owner's hands on the Workroom page."""
    bench: str
    kind: str = "note"
    text: str
    thread: int | None = None


class WorkroomBenchBody(BaseModel):
    slug: str
    title: str
    goal: str = ""


class WorkroomRejectBody(BaseModel):
    """Delete one quarantined post — same gate as mesh reject."""
    id: int
    confirm: bool = False


class ForgeTestBody(BaseModel):
    """Probe a forge URL from this box. `confirm` because the page is the
    owner's hands: a request leaves the machine on purpose."""
    url: str
    confirm: bool = False


class ProjectCreateBody(BaseModel):
    """A project to create: a name and the init boxes that were ticked (§6.14.1n). The steps are
    raw strings because an unknown step id is a refusal the page should read, not a 422.

    The opening text and the remote are the operator's additions: README.md and AGENTS.md content,
    and a git remote to attach as `origin` — with `pull_first` meaning the remote's own history
    arrives before the init files are written, so a repository's README is not overwritten."""
    name: str
    steps: list[str] = []
    readme_text: str = ""
    agents_text: str = ""
    remote: str = ""
    pull_first: bool = False


class ProjectLaunchBody(BaseModel):
    """Launch a session for a project. `personality` is the operator's choice and is recorded with
    the session (§6.14.1n / queue 33): the launch is the only place the session id, the folder, and
    the personality exist together. `confirm` because this starts a session on the harness host that
    outlives the portal.

    `model` names the model the session runs on, encoded `providerID::modelID` (the model ids
    carry slashes, which is why the separator is not one); empty means the host's own default.
    `agent` is the host's agent for the session (`build`, `plan`, …); empty is the host default.
    V2 binds both at session creation, so a personality can run a model of its own without
    anyone swapping the host's default (measured 2.0.29)."""
    name: str
    personality: str = ""
    model: str = ""
    agent: str = ""
    port: int | None = None
    confirm: bool = False


class ProjectQuitBody(BaseModel):
    """Stop serving a project (queue 32: quitting hands the session back to the harness page)."""
    name: str


class HarnessPromptBody(BaseModel):
    """The send box's payload (§6.14.1v): a project name and the text. The session id is the
    portal's record, not the browser's memory — a page that sends to a session id it remembered
    from an earlier poll sends to a session that may have ended."""
    name: str
    text: str


class HarnessQuestionReplyBody(BaseModel):
    """The question form's answer (§6.14.1v, re-measured on V2): a project name and an answer
    object keyed by the form's field keys — V2's `Form.Answer` is keyed, not positional.
    The project is named, not the form id — the page answers the question its own session is
    holding, and an id the browser remembered from an earlier poll is how an answer lands on
    someone else's session."""
    name: str
    answers: dict


class HarnessQuestionRejectBody(BaseModel):
    """Declining the question. The host has a reply route and a reject route, and an empty answer is
    not the same answer as a refusal."""
    name: str


class ProjectAdoptBody(BaseModel):
    """Adopt a folder that already exists inside the projects root."""
    path: str
    name: str | None = None


class ProjectForgetBody(BaseModel):
    """`confirm` because forgetting a project is a decision the page asks for. The folder on disk is
    never deleted here — that is the operator's verb, not the portal's."""
    path: str
    confirm: bool = False


class ProjectPlanBody(BaseModel):
    """The ticked boxes, dry-run against this box's toolchains."""
    steps: list[str] = []


class ComfyConfigBody(BaseModel):
    listen: str | None = None
    port: int | str | None = None   # str tolerated so we can 400 with a message
    extra_args: str | None = None


class BindBody(BaseModel):
    """Bind request for one managed service.

    ``bind`` is the mode: ``loopback`` (this machine), ``lan`` (one interface
    address — ``address`` optional, defaults to the default-route nic), or
    ``all`` (0.0.0.0 — every interface). ``external`` is the legacy boolean
    shorthand for ``all``/``loopback`` and still works.
    """
    bind: str | None = None
    address: str | None = None
    external: bool | None = None
    restart: bool = False       # restart the unit now (router: confirm first)
    confirm: bool = False


class OpencodeUpdateBody(BaseModel):
    """Verb on the opencode tab. `confirm` because all three verbs restart
    something: the upgrade replaces the binary the host starts next, the restart
    ends the running turn, and the plugin update re-seeds and restarts the host.
    Sessions and transcripts live in the store and survive all three."""
    confirm: bool = False


class ApiKeyBody(BaseModel):
    action: str = "generate"    # generate | revoke | rotate
    force: bool = False


class ComfyDownloadBody(BaseModel):
    url: str
    category: str
    filename: str | None = None


class ComfyUpdateBody(BaseModel):
    restart: bool = True
    #: ``--upgrade`` the packages requirements.txt names. Off by default:
    #: ComfyUI's own instruction is to satisfy requirements, and this machine's
    #: ROCm torch is held either way (see providers/comfyui.write_constraints).
    upgrade: bool = False


class ComfyRollbackBody(BaseModel):
    commit: str
    confirm: bool = False


class AddModelBody(BaseModel):
    """One of: url (direct file), path (local file), hf_cli (pasted
    huggingface-cli/hf download command), or hf_repo (org/name)."""
    url: str | None = None
    path: str | None = None
    hf_cli: str | None = None
    hf_repo: str | None = None
    filename: str | None = None
    category: str | None = None   # safetensors override; else auto-classified
    model_dir: str | None = None  # llama model dir (for mmproj/draft files)


class ModelGrabBody(BaseModel):
    """The -hf spec: org/model:QUANT (GGUF), org/model:VARIANT (Comfy
    chains — one file per category), or bare org/model. Module scope: the
    `from __future__ import annotations` closure-scope trap is pinned."""
    spec: str


class ModelGrabControlBody(BaseModel):
    """pause | resume | cancel for the running grab (file-granular: an
    in-flight file finishes; the HF cache resumes the rest)."""
    command: str


def sanitize_repo_group(value: str) -> str:
    """A tree group name from GGUF metadata words (``general.quantized_by``,
    ``general.organization``): printable, bounded, no slashes. An empty
    result means the chain must continue — the caller's fallback answers."""
    s = re.sub(r"[^A-Za-z0-9 ._-]+", " ", str(value or "")).strip()
    s = re.sub(r"\s{2,}", " ", s)[:48]
    return s


class MigrateModelBody(BaseModel):
    """One cache model id (org/repo:TAG) — the row the Migrate button shows."""
    id: str


class SearchModelsBody(BaseModel):
    """Search parameters for Hugging Face models."""
    query: str
    service: str = "llamacpp"  # "llamacpp" or "comfyui"
    model_type: str | None = None  # pipeline_tag or specific category
    limit: int = 20

_status_cache: tuple[float, dict] = (0.0, {})
_STATUS_TTL = 10.0
_behind_cache: tuple[float, dict] = (0.0, {})
_BEHIND_TTL = 300.0

# The remote forge probe is a LAN request to a peer that is often asleep;
# page loads share one answer for the TTL (the Test button bypasses it).
_forge_cache: tuple[str, float, dict] = ("", 0.0, {})
_FORGE_TTL = 30.0


def _settings() -> cfg.Settings:
    # Lazy init: DB schema + auth (first run generates the password).
    global _settings_cache
    if _settings_cache is None:
        db.init()
        _settings_cache = cfg.load()
    return _settings_cache


_settings_cache: cfg.Settings | None = None


def _num(v) -> float | None:
    """The value as a finite float, or None when there is no number to show.

    Durations and sizes reach these display helpers from timestamp arithmetic,
    journal gaps and cgroup counters, any of which can yield NaN or inf (a clock
    stepped backwards, a counter that wrapped) — and `int(NaN)`/`int(inf)` raise,
    so the isfinite() check is what keeps a bad counter from 500ing a page.

    Everything else renders as nothing: None, a bool, a string from a release
    registry, and Jinja's `Undefined` all mean "there is no number here", and the
    callers turn None into an em dash. `Undefined` is treated as absent rather
    than re-raised deliberately — these helpers are registered as Jinja filters,
    and it is the template that decides whether a missing key is acceptable (it
    guards with `is not none` where it matters). A filter that 500s on Undefined
    takes that decision away from the template and turns every optional field
    into a crash, which is what an earlier version of this line did to six tests.
    """
    if v is None or isinstance(v, bool) or _jinja_undefined(v):
        return None
    # int and float only, not the whole numbers.Real hierarchy: a Decimal or
    # Fraction would want different formatting anyway, and naming the concrete
    # types is what makes the float() below unremarkable.
    if isinstance(v, (int, float)):
        # float(int)/float(float) are total — no value of either type raises,
        # including ±1e308 — and non-finite results are dropped by isfinite()
        # below, so there is nothing a try/except could catch here.
        # pi-lens-ignore: unchecked-throwing-call-python
        f = float(v)
        return f if math.isfinite(f) else None
    return None


def _jinja_undefined(v) -> bool:
    """True for a Jinja Undefined. Imported lazily so non-web callers of _num
    (and the module itself, when used as a library) do not depend on jinja2."""
    try:
        from jinja2 import Undefined
    except ImportError:  # pragma: no cover - jinja2 ships with fastapi's family
        return False
    return isinstance(v, Undefined)


def _dur(seconds: object) -> str:
    """'12d 4h' / '38m' / 'just now' — spans, not ages (uptime, elapsed).

    `seconds` is typed loosely on purpose: this is a Jinja filter and callers
    hand it whatever a probe returned, including nothing. See _num().
    """
    val = _num(seconds)
    if val is None:
        return "—"
    # pi-lens-ignore: unchecked-throwing-call-python
    s = int(val)
    if s < 5:
        return "just now"
    if s < 3600:
        return f"{s // 60}m"
    d, rem = divmod(s, 86400)
    h, m = divmod(rem // 60, 60)
    if d:
        return f"{d}d {h}h"
    if h:
        return f"{h}h {m:02d}m"
    return f"{m}m"


def _ago(hours: object) -> str:
    """'20m' / '3h' / '12d' — the health pane answers "how fresh is this?" in
    the same shape everywhere, because it asks it about a dozen things.
    Loosely typed for the same reason as _dur: it is a filter, not an API."""
    hours = _num(hours)
    if hours is None:
        return "—"
    if hours < 1:
        # pi-lens-ignore: unchecked-throwing-call-python
        return f"{max(0, int(hours * 60))}m"
    if hours < 48:
        return f"{hours:.0f}h"
    return f"{hours / 24:.0f}d"


_UNITS = ("B", "K", "M", "G", "T", "P", "E")


def _ctxlen(n: object) -> str:
    """A token count as "131K" / "1.0M". Context lengths cluster at powers of two
    in the tens of thousands to millions, where bytes formatting happens to give
    the right shape but the wrong unit name — `_human(131072)` says "128K", which
    reads like a size and not like a context window.

    0 renders as "0", not an em dash: a zero trained context is absent data in the
    header and worth seeing as odd, whereas `est_ctx == 0` means "never fits" and
    must not disappear into the same glyph as unknown. Callers distinguish those;
    the formatter does not invent a distinction it cannot see.
    """
    v = _num(n)
    if v is None:
        return "—"
    if v == 0:
        return "0"
    if v >= 1048576:
        return f"{v / 1048576:.1f}M"
    if v >= 1024:
        return f"{v / 1024:.0f}K"
    return f"{v:.0f}"


def _model_row_limits(index_rows: list[dict]) -> dict[str, dict[str, str]]:
    """Per model id: which editor rows that file cannot use, and the fact it is missing.

    Computed from the index on the server, because the naming rules live in the row layer
    (`settingrows.VISIBLE_FACTS`) and a browser copy of them is a second, weaker statement about
    the same files -- the same class of duplication §6.14.1 exists to delete. The reason text comes
    from `settingrows.hidden_reason`, so what the page says a row needs is exactly what the row
    layer checks, and a row that vanishes says why it vanished instead of reading as a build that
    lacks the setting.
    """
    rows = settingrows.editable_rows()
    out: dict[str, dict[str, str]] = {}
    for mrow in index_rows:
        limits = {}
        for r in rows:
            why = settingrows.hidden_reason(r, mrow)
            if why:
                limits[r["key"]] = why
        out[str(mrow.get("id"))] = limits
    return out


def _human(n: object) -> str:
    """Byte count as "71.0G". Anything we cannot read as a finite number — None,
    zero, a string from a registry entry, an inf from a counter that wrapped —
    reads as an em dash, because "—" is the honest answer to "how big?" when the
    answer is "we do not know", and a display helper must not be what 500s a page.

    Above exabytes the ladder runs out and the answer is a literal ">1E": the
    old five-unit version fell out of its loop and returned a bare `str(float)`,
    so an absurd size printed a few hundred digits on a status line.
    """
    size = _num(n)
    if not size:
        return "—"
    for unit in _UNITS:
        if size < 1024:
            return f"{size:.0f}{unit}" if unit == "B" else f"{size:.1f}{unit}"
        size /= 1024
    # Past exabytes the unit ladder is simply out of road. Say so rather than
    # print the number: 1e308 bytes rendered as 290 digits, which is worse than
    # useless on a status line and was the old five-unit version's fallback too.
    return ">1E"


def _discard_upload(dest: Path) -> None:
    """Remove an upload's staging directory, best effort.

    A partial model file is multi-GB and the caller is about to raise, so this
    runs on every failure path — but a failed cleanup must not replace the error
    the caller is trying to report.

    Both halves of that are explicit rather than inherited from the flag: `ignore_errors=True`
    swallows the errors rmtree collects internally (verified on 3.14.4 — a missing path does
    not raise, an unreadable directory returns None), and the `except` below is the backstop
    for anything rmtree itself can raise before it gets to that point, such as a bad argument.
    Discarding it is deliberate: this runs while the caller is already raising, and a cleanup
    traceback must not replace the error being reported.
    """
    try:
        shutil.rmtree(dest, ignore_errors=True)
    except OSError as exc:
        logsetup.get().debug("upload cleanup skipped for %s: %s", dest, exc)


def _busy(kinds: set[str] | None = None) -> HTTPException:
    """The 409 for "the machine is busy", naming what is busy.

    A refusal that says only "already running" leaves the operator guessing
    whether to wait a minute or twenty, and for what.
    """
    return HTTPException(status_code=409,
                         detail="busy — " + updater.busy_reason(kinds))


def _refuse_if_busy(kinds: set[str] | None = None) -> None:
    """Raise the 409 if a job currently owns the machine (default: any job)."""
    if updater.blocker(kinds):
        raise _busy(kinds)


def _require_auth(request: Request) -> None:
    s = _settings()
    token = request.cookies.get(cfg.COOKIE_NAME)
    if token and cfg.token_valid(s, token):
        return
    if request.url.path.startswith("/api/"):
        raise HTTPException(status_code=401, detail="unauthenticated")
    raise HTTPException(status_code=302, headers={"Location": "/login"})


def _llama_behind() -> dict:
    global _behind_cache
    now = time.time()
    if now - _behind_cache[0] < _BEHIND_TTL:
        return _behind_cache[1]
    p = providers.get_llamacpp()
    res = p.behind() if p else {}
    _behind_cache = (now, res)
    return res


def _comfy_with_link(request: Request) -> dict:
    """comfy_snapshot plus the URL THIS client can open (hero jump-off)."""
    d = comfy_snapshot()
    d["link"] = _request_link(request, serviceconf.port_of("comfyui", 8188))
    return d


def _request_link(request: Request, port: int, path: str = "/") -> str:
    """Module-level twin of create_app's _link (the template global): the host
    the client used, sibling port. Single-operator console, same rule."""
    host = request.url.hostname or "127.0.0.1"
    return f"http://{host}:{port}{path}"


def comfy_snapshot() -> dict:
    """Live ComfyUI state for the dashboard hero (mirrors router_mod.snapshot()).

    Probes the endpoint as configured (see :meth:`ComfyUI.endpoint`) and shows
    the bind, so the hero says the same thing the Settings page does about who
    can reach it.
    """
    p = providers.get_comfyui()
    cfg = p.config()
    st = systemd.unit_state(paths.COMFY_UNIT)
    base = p.endpoint()
    web = router_mod.probe(f"{base}/system_stats")
    version = None
    if web["ok"]:
        with contextlib.suppress(Exception):
            version = httpx.get(f"{base}/system_stats",
                                timeout=3).json()["system"]["comfyui_version"]
    return {
        "host": base,
        "port": cfg["port"],
        "bind": serviceconf.service_ports()["comfyui"],
        "service": {"state": st.get("ActiveState", "unknown"),
                    "sub": st.get("SubState"),
                    "since": st.get("ActiveEnterTimestamp", "").split(" ")[0] or None},
        "web": web,
        "version": version,
        "memory": systemd.service_memory(paths.COMFY_UNIT),
        "activity": systemd.journal_tail(paths.COMFY_UNIT, 200)[-80:],
    }


#: Warm-up threads started by `create_app()`, kept reachable so a test can join the one it started
#: instead of racing it. They are daemon threads: nothing in production waits for them, which is
#: precisely what makes them a problem in a test suite that shares one `model_index` table.
INDEX_STARTUP_THREADS: list[threading.Thread] = []


def create_app() -> FastAPI:
    log = logsetup.setup()          # level: AI_PORTAL_LOG_LEVEL (env/unit)
    app = FastAPI(title="AI Portal", version="0.1.0")
    templates = Jinja2Templates(directory=str(WEB / "templates"))
    # the health pane asks "how big / how old" about a dozen things; formatting
    # them once here beats a dozen inconsistent template expressions
    templates.env.filters["ago"] = _ago
    templates.env.filters["dur"] = _dur
    templates.env.filters["sz"] = _human
    templates.env.filters["ctxlen"] = _ctxlen

    def _link(request: Request, port: int, path: str = "/") -> str:
        """The jump-off link builder: the host the CLIENT used, sibling port.

        A page served over halo.local must hand out halo.local:4096, never
        127.0.0.1:4096 — the address the browser reached the portal by is, by
        definition, an address that browser can reach. Service-to-service URLs
        that live on THIS machine (agent configs, harness baseUrls, probes)
        stay loopback; only browser-facing links echo the request host.
        """
        host = request.url.hostname or "127.0.0.1"
        return f"http://{host}:{port}{path}"

    templates.env.globals["_link"] = _link
    # The service-verb law (app/core/svc_actions.py): which start/stop/restart
    # glyphs a unit's state can honestly offer. The hero renders from this, so
    # "a service that cannot be stopped shows no stop button" is the same rule
    # every caller reads, not a template's opinion.
    templates.env.globals["svc_actions"] = svc_actions.actions_for
    app.mount("/static", StaticFiles(directory=str(WEB / "static")), name="static")
    log.info("AI Portal %s: home=%s ai_root=%s state=%s",
             app.version, paths.HOME, paths.AI_ROOT, paths.PORTAL_STATE)

    # The model index (§4.9 N1) has to actually exist for anything that reads it
    # to work, and it must not be a table someone remembers to build by hand. It is
    # created here and populated off the request path: a scan of ~15 headers is
    # sub-second, but a scan of a library on a cold mount or a slow disk must not
    # be able to stall a page load. Failures are logged and leave the index empty,
    # which every reader already treats as "fall back to walking the disk".
    def _index_startup() -> None:
        try:
            # _settings() is what runs db.init() (schema + first-run password),
            # and it is idempotent. rescan() writes an `events` row, so it needs
            # the base schema to exist first — calling it before the first request
            # used to fail with "no such table: events", which silently left the
            # index empty forever.
            _settings()
            modelindex.init()
            r = modelindex.rescan()
            log.info("model index: %s model(s), %s problem(s)",
                     r["models"], len(r["problems"]))
        except Exception:  # noqa: BLE001 — index absence is survivable by design
            log.exception("model index scan failed; readers fall back to disk")

    # Switchable for exactly one reason. This thread rescans whatever `app.core.paths` points at at
    # the moment it happens to run. Pointed at a sandboxed home, that is a warm-up. Pointed at the
    # home some other test file has monkeypatched, it rewrites a table underneath a test that is
    # asserting on that table's contents -- which is how tests in `test_personality.py` started failing
    # at random depending on which file ran before them. The suite turns it off (tests/conftest.py)
    # and the two tests that care about the startup scan turn it back on and wait for it.
    if os.environ.get("AI_PORTAL_INDEX_STARTUP", "1") != "0":
        warmup = threading.Thread(target=_index_startup, daemon=True,
                                  name="model-index-startup")
        INDEX_STARTUP_THREADS.append(warmup)
        warmup.start()

    @app.exception_handler(Exception)
    async def _unhandled(request: Request, exc: Exception):
        """Log the traceback with the request context, then hand back a 500.

        Without this an endpoint failure is a bare 500 in the browser and a
        truncated line in the journal; the file log needs the path + stack to
        be diagnosable after the fact.
        """
        log.exception("unhandled error on %s %s", request.method,
                      request.url.path)
        return JSONResponse(status_code=500,
                            content={"ok": False,
                                     "error": f"{type(exc).__name__}: {exc}"})

    # ------------------------------------------------------------------ open
    @app.get("/healthz")
    def healthz():
        """Liveness + identity: version, deployed sha, pid, uptime.

        Identity matters operationally — without the sha there is no cheap way
        to tell whether the code answering is the code you just deployed.
        """
        _settings()
        return {"ok": True, "portal": "up", "ts": time.time(),
                "app_version": __version__, "build": BUILD,
                "pid": os.getpid(), "uptime_s": round(time.time() - STARTED_AT, 1)}

    @app.get("/favicon.ico", include_in_schema=False)
    def favicon():
        """Browsers auto-probe the site root for this name (Firefox serves the
        tab from it even when the <link> points at /static). The icon is a
        public tile by nature — no auth, no session. 6.14.1zx."""
        from fastapi.responses import FileResponse
        return FileResponse(str(WEB / "static" / "favicon.ico"),
                            media_type="image/x-icon")

    # ------------------------------------------------------------------ auth
    @app.get("/login")
    def login_get(request: Request, error: str | None = None):
        return templates.TemplateResponse(request, "login.html",
                                          {"error": error})

    def _login_blocked(request: Request):
        """Throttle key + 429 payload when a source is out of attempts.

        Needed because the portal listens on the LAN (decision D2): the app
        password is the only gate, so failed attempts are counted per source.
        """
        key = ratelimit.client_key(request)
        ok, retry = ratelimit.allow(key)
        return key, (None if ok else retry)

    @app.post("/login")
    def login_post(request: Request, password: str = Form(...)):
        s = _settings()
        key, retry = _login_blocked(request)
        if retry:
            db.event("portal", "auth", f"login throttled for {key} "
                                       f"(retry in {retry}s)")
            return templates.TemplateResponse(
                request, "login.html",
                {"error": f"too many failed attempts — try again in {retry}s"},
                status_code=429,
                headers={"Retry-After": str(retry)})
        if s.password_hash and cfg.verify_password(password, s.password_hash):
            ratelimit.success(key)
            db.event("portal", "auth", "password login ok")
            resp = RedirectResponse(url="/", status_code=302)
            resp.set_cookie(cfg.COOKIE_NAME, cfg.make_token(s), httponly=True,
                            samesite="lax", path="/", max_age=cfg.SESSION_TTL)
            return resp
        left = ratelimit.failure(key)
        db.event("portal", "auth", f"failed login from {key} ({left} left)")
        return templates.TemplateResponse(
            request, "login.html",
            {"error": "wrong password" if left else
             "wrong password — locked out after too many attempts"},
            status_code=401)

    @app.post("/api/login")
    def api_login(request: Request, body: LoginBody):
        s = _settings()
        key, retry = _login_blocked(request)
        if retry:
            raise HTTPException(status_code=429,
                                detail=f"too many attempts; retry in {retry}s")
        if s.password_hash and cfg.verify_password(body.password, s.password_hash):
            ratelimit.success(key)
            db.event("portal", "auth", "api login ok")
            resp = JSONResponse({"ok": True})
            resp.set_cookie(cfg.COOKIE_NAME, cfg.make_token(s), httponly=True,
                            samesite="lax", path="/", max_age=cfg.SESSION_TTL)
            return resp
        left = ratelimit.failure(key)
        db.event("portal", "auth", f"failed api login from {key} ({left} left)")
        raise HTTPException(status_code=401, detail="wrong password")

    @app.post("/logout")
    def logout():
        resp = RedirectResponse(url="/login", status_code=302)
        resp.delete_cookie(cfg.COOKIE_NAME, path="/")
        return resp

    # ------------------------------------------------------------- HTML pages
    def _provider_card(s) -> dict:
        rows = []
        if s.installed:
            rows.append(["source/lib", s.installed])
        if s.deployed:
            rows.append(["deployed", s.deployed])
        rows.append(["service", f"{s.service_name or '—'}: {s.service_state or '—'}"])
        d = s.detail
        if s.key == "llamacpp":
            if d.get("current_release"):
                rows.append(["release", d["current_release"]])
            if d.get("vulkan_sdk"):
                rows.append(["vulkan sdk", d["vulkan_sdk"].replace(str(paths.HOME), "~")])
        if s.key == "comfyui":
            v = d.get("venv", {})
            if v.get("python"):
                rows.append(["venv", f"py {v['python']} · torch {v.get('torch', '?')}"])
        if s.key == "huggingface":
            rows.append(["cache", _human(d.get("cache_size"))])
            if d.get("repos"):
                rows.append(["repos", ", ".join(r.replace("models--", "").replace("--", "/")
                                                 for r in d["repos"])])
        return {"name": s.name, "healthy": s.healthy,
                "pill": "ok" if s.healthy else (s.service_state or "n/a"),
                "rows": rows}

    @app.get("/")
    def index(request: Request, _=Depends(_require_auth)):
        providers = {p.key: _provider_card(p.status()) for p in PROVIDERS}
        # local named hb, not health: `health` is the probe module (Phase F), and
        # shadowing a module with a dict in one route is how the next person's
        # NameError happens
        hb = _health_bundle()
        snap = router_mod.snapshot()
        # The router's own account of itself, read once at page load like the disk and GPU figures:
        # it costs a `ps`, an HTTP probe and a file read, and none of those is a second-scale number.
        # The page can re-read it on request; the panel says when it was read.
        census = routerctl.self_report()
        # The machine detail section (disk, GPU) renders once, at page load: these are
        # seconds-scale numbers with no second-scale signal in them. They carry the time
        # they were read, and the poll below reports the time of its own sample.
        msnap = metrics.snapshot()
        # the Needs attention hero (6.14.1zi): the curated probe findings, read
        # through the same cached summary /health uses (probes TTL-cache: the
        # page is the first thing an operator opens, and this is what they
        # opened it for).
        advisories = _health_page(refresh=False).get("advisories", [])
        disk = [[k, f"{_human(v['used'])} / {_human(v['total'])} ({v['percent']:.0f}%)"]
                for k, v in (msnap["disk"] or {}).items() if v]
        gpu = msnap.get("gpu")
        gpu_txt = ("GPU {use_percent}%".format(use_percent=gpu["use_percent"])
                   if gpu and gpu.get("use_percent") is not None else "n/a (rocm-smi)")
        return templates.TemplateResponse(request, "dashboard.html",
                                          {"providers": providers, "health": hb,
                                           "advisories": advisories,
                                           "r": snap, "comfy": _comfy_with_link(request), "census": census,
                                           "router_web": _link(request, serviceconf.port_of("llamacpp", 8080)),
                                           "disk": disk, "gpu": gpu_txt,
                                           "sampled": datetime.now().strftime("%H:%M:%S"),
                                           "settings": db.current_settings()})

    @app.get("/models")
    def models(request: Request, _=Depends(_require_auth)):
        p = providers.get_llamacpp()
        live = p.models_live() if p else []
        disk = p.models_scan() if p else []
        for m in disk:
            m["size_h"] = _human(m.get("size"))
        # The header index (§4.9 Phase N) is what answers "can it run here"; the
        # directory listing above cannot, because it only knows filenames. Read
        # only — a page load must never be able to change what is on disk — and it
        # reads the table, it does not rescan: a scan belongs on startup and on
        # explicit action, not on every render of a listing.
        budget = modelindex._pool_bytes()
        try:
            indexed = modelindex.rows()
        except Exception:  # noqa: BLE001 — the page still renders without the index
            indexed = []
        # Which library rows are also live right now, matched on a key both sides
        # agree on. The router registers some models under a HuggingFace-style alias
        # (`unsloth/X-GGUF:Q8_K_XL`) that no directory name resembles, so raw string
        # comparison left a serving model looking idle — the one error a "live" light
        # must not make, because a wrong "not running" invites loading a second copy
        # of a model that is already taking traffic.
        try:
            live_by_key = modelindex.live_keys(live)
        except Exception:  # noqa: BLE001 — the light is a convenience; the page is not
            live_by_key = {}
        library_ids = set()
        # Cache rows in the same repo compete for the same id; the page has to say
        # so before a personality bakes one in (modelindex.id_round_trip).
        siblings = modelindex.cache_sibling_map(indexed)
        for m in indexed:
            m["verdict"] = modelindex.verdict(m, budget)
            # Derived here, not stored: one rule for what a file can do (§4.9.2).
            m["caps"] = modelindex.capabilities(
                m, siblings.get(str(m["id"]).rsplit(":", 1)[0]))
            hit = live_by_key.get(modelindex.router_key(m["id"]))
            m["live"] = bool(hit)
            m["live_as"] = (hit or {}).get("id") or ""
            m["peak_h"] = _human(modelindex.peak_bytes(m))
            library_ids.add(modelindex.router_key(m["id"]))
        # Live models the library does not know: served from outside the scanned tree,
        # or an alias whose weights live under a different name. Listed rather than
        # dropped, because "the router is serving something I cannot see in my library"
        # is a fact an operator needs, and hiding it makes the merged table a lie.
        # A router id that is a MIGRATED cache id (data: hf_repo:hf_tag -> the
        # library row) is not a mystery: presets.ini carried the old section
        # into the running router, and lazy workers outlive their files. The
        # note names the model it moved to and the event that clears it.
        retired = {}
        for m in indexed:
            if m.get("hf_repo"):
                old = f"{m['hf_repo']}:{m.get('hf_tag') or m.get('quant') or ''}"
                retired[old.lower()] = str(m["id"])          # data equality
                retired[modelindex.router_key(old.rstrip(":"))] = str(m["id"])
        extra_live = []
        for m in live:
            rid = str(m.get("id") or "")
            if modelindex.router_key(rid) in library_ids:
                continue
            tgt = retired.get(rid.lower()) or \
                retired.get(modelindex.router_key(rid))
            if tgt:
                prior = str(m.get("note") or "")
                m["note"] = (prior + " — " if prior else "") + \
                    (f"migrated to {tgt}/ — presets.ini updated, clears at "
                     "the next router restart")
            extra_live.append(m)
        # The tree (owner Oct-18: the 12-column wall overflowed its id column on every row
        # and obscured the rest). Levels are the id's own metadata -- the repository
        # namespace is the quantizer (`general.quantized_by`), the stem is the model
        # (`general.name`), the `:QUANT` tag is the file type (`general.file_type`) -- and
        # that triple is the index's unique key, so every leaf is exactly one model and a
        # fourth level is not needed. Zero cost: the facts come out of the ids the page
        # already renders; nothing sniffs GGUF headers at render time.
        def _hf_family(name: str) -> str:
            """The repo name minus its export-family suffix (-GGUF,
            -GGUF-RCO…): the model base the owner's $quantizer/$model/$quant
            pattern puts at level 2, shared by cache rows and migrated
            library rows so both sides of a migration gather together."""
            low = name.casefold()
            for suf in ("-gguf-rco", "-gguf"):
                if low.endswith(suf):
                    return name[: -len(suf)]
            return name

        def _hf_stem(repo_id: str, tag: str) -> str:
            """The cache tree's own stem law (the repo id minus its -GGUF
            family suffix), reused for library rows that carry provenance so
            migrated models keep the exact group they had as cache rows."""
            _r, _, name = repo_id.rpartition("/")
            fam = _hf_family(name)
            return f"{fam}-{tag}" if tag else fam

        by_repo: dict[str, dict[str, list]] = {}
        for m in indexed:
            # The tree is driven by collected data, not folder shape (owner,
            # 6.14.1zl + the org-grouping ruling): level 1 is the
            # QUANTIZER/ORGANIZATION (the org of the repo id, the ledger's
            # org, or the header's own words), level 2 the model base, level
            # 3 the quant tag. Cache rows and migrated library rows of one
            # repo land on the SAME stem node, so a base with quants on both
            # sides of a migration reads as one model.
            repo, _, rest = str(m["id"]).rpartition("/")
            stem, _, tag = rest.rpartition(":")
            hf_repo = m.get("hf_repo") or ""
            if repo:
                org, _, name = repo.rpartition("/")
                fam = _hf_family(name)
                stem = f"{fam}-{tag}" if tag else fam
                repo = org or repo
            elif hf_repo:
                m["hf"] = True
                org, _, _n = hf_repo.rpartition("/")
                repo = org or hf_repo
                stem = _hf_stem(hf_repo, m.get("hf_tag") or tag)
            else:
                m["hf"] = False
                qn = sanitize_repo_group(m.get("quantizer") or "")
                repo = qn or "Unknown"
                stem = str(m.get("name") or "").strip() or stem
            by_repo.setdefault(repo, {}).setdefault(stem, []).append(m)
        mv_tree = [{"repo": repo,
                    "subs": [{"name": name,
                              "bytes": sum(int(m.get("bytes") or 0) for m in by_repo[repo][name]),
                              "leaves": sorted(by_repo[repo][name],
                                               key=lambda m: (str(m.get("quant") or ""),
                                                              str(m["id"])))}
                             for name in sorted(by_repo[repo], key=str.casefold)],
                    "n": sum(len(v) for v in by_repo[repo].values()),
                    "bytes": sum(int(m.get("bytes") or 0)
                                 for v in by_repo[repo].values() for m in v)}
                   for repo in sorted(by_repo, key=str.casefold)]
        pool_h = _human(budget)
        g = metrics.gpu() if hasattr(metrics, "gpu") else None
        if g and g.get("is_igpu"):
            pool_h = f"{pool_h} GTT"
        # Scan problems are not persisted (rescan returns them, the health pane
        # recomputes them), so this page does not claim a count it does not have.
        # The health page is where incomplete shard sets and dead symlinks live.
        cp = providers.get_comfyui()
        comfy = cp.inventory() if cp else []
        for c in comfy:
            c["size_h"] = _human(c["size"])
            for f in c["files"]:
                f["size_h"] = _human(f["size"])
        return templates.TemplateResponse(request, "models.html",
                                          {"live": live, "disk": disk,
                                           "indexed": indexed,
                                           "extra_live": extra_live,
                                           "live_n": sum(1 for m in indexed if m["live"]),
                                           "pool_h": pool_h,
                                           "unknown_n": sum(
                                               1 for m in indexed
                                               if m["verdict"] == "unknown"),
                                           "diskroot": str(paths.LLAMA_MODELS),
                                           # per cache row: can the Migrate button
                                           # be shown, and where would it land.
                                           "mig": _migratable_flags(),
                                           "comfy": comfy,
                                           "mv_tree": mv_tree,
                                           "comfy_categories": cp.categories() if cp else [],
                                           "comfyroot": str(paths.COMFY_MODELS),
                                           # The reference left this page (§6.14.1q / queue 33) and lives on
                                           "home": str(paths.HOME)})

    @app.get("/settings")
    def settings_page(request: Request, _=Depends(_require_auth)):
        # The saved forge URL is rendered into the field (the page shows the
        # truth at first paint; the GET endpoint carries the probe separately).
        return templates.TemplateResponse(request, "settings.html",
                                          {"forge_url": portalsettings.get_value("remote_forge_url"),
                                           "mesh_doors": portalsettings.get_value("mesh_doors")})

    @app.get("/help")
    def help_page(request: Request, q: str = "", _=Depends(_require_auth)):
        """The project's own docs, searchable, addressed by the numbers the UI cites.

        A setting's help says "§6.12.6"; this page is what that pointer means. Search returns
        ranked sections, and a section id is a stable address -- parsed from the heading, so a
        page link cannot drift away from the document it names.
        """
        hits = kb.search(q, limit=40) if q.strip() else []
        return templates.TemplateResponse(request, "help.html", {
            "q": q,
            "hits": hits,
            "toc": kb.toc(),
            "groups": kb.outline(),
            "docs": kb.docs_available(),
            "count": len(kb.sections()),
        })

    def _health_page(refresh: bool = False) -> dict:
        """Health pane data: host probes plus the deployed build's provenance.

        The unit states come from systemd directly rather than from a provider:
        this page has to keep answering when a service is down, which is exactly
        when it gets read.
        """
        router_u = systemd.unit_state(paths.ROUTER_UNIT)
        comfy_u = systemd.unit_state(paths.COMFY_UNIT)
        p = providers.get_llamacpp()
        # Values are str-or-None by design: `built_ago` and friends are absent
        # rather than guessed when a release record predates the field.
        prov: dict[str, str | None] = {}
        try:
            prov = p.provenance() if p else {}
        except Exception as e:  # noqa: BLE001 — a broken release is a row, not a 500
            prov = {"error": f"{type(e).__name__}: {e}"}
        # Unregistered builds belong to the provider, but the health page must
        # still render if the provider throws — a broken release directory is a
        # row on this page, not a 500.
        try:
            builds = p.stray_builds() if p else {}
        except Exception as e:  # noqa: BLE001
            builds = {"strays": [], "unexpected": [], "bytes": 0,
                      "error": f"{type(e).__name__}: {e}"}
        body = health.summary(
            release=({"rocm": prov.get("rocm_built"), "name": prov.get("name")}
                     if prov.get("name") else None),
            service={"state": router_u.get("ActiveState", "unknown")},
            comfy={"state": comfy_u.get("ActiveState", "unknown")},
            builds=builds,
            refresh=refresh)
        # "built 2026-09-11T13:41:12+00:00" is not a fact a person reads; the
        # age is, and the raw stamp stays in the payload for any JSON consumer
        prov["built_ago"] = None
        try:
            built = datetime.fromisoformat(str(prov.get("built_at")))
            prov["built_ago"] = _ago((time.time() - built.timestamp()) / 3600)
        except (TypeError, ValueError):
            pass
        body["deployed"] = prov
        body["builds"] = builds
        body["host"] = health.host()
        # the Portal header line (owner, 6.14.1zj) names the services the
        # operator runs; the advisories already weigh these states.
        body["service"] = router_u
        body["comfy"] = comfy_u
        # The agent-facts review card (mesh P1 quarantine) moved to the top
        # of the Workroom page (owner,
        # 2026-12-12): agent work — and the owner's call on its writes — is
        # read where agent work is launched. The payload drops the mesh keys
        # with the card, so the Health bundle pays for nothing it renders.
        return body

    def _iconinbox_state() -> dict:
        """The forge-finals drop zone (~/ai/state/icons-inbox): the portal
        cannot receive files through the mesh door (P2 is queued), so the
        owner carries PNGs over the LAN; this row answers "did they land?".
        """
        d = paths.PORTAL_STATE.parent / "icons-inbox"
        files = (sorted(d.glob("*.png"), key=lambda p: p.stat().st_mtime,
                        reverse=True) if d.is_dir() else [])
        newest = files[0] if files else None
        return {"dir": str(d), "count": len(files),
                "newest": newest.name if newest else None,
                "age_s": round(time.time() - newest.stat().st_mtime) if newest else None,
                "bytes": sum(f.stat().st_size for f in files)}

    @app.get("/health")
    def health_page(request: Request, refresh: bool = False,
                    _=Depends(_require_auth)):
        """What this machine needs from its operator (PORTAL_PLAN §4.5, F).

        Read-only by construction: the only control on the page is a re-check.
        Applying updates, rebooting and deleting builds stay on the Status page
        and in Settings behind their own confirms — so this pane can be read
        without fear of what reading it might do.
        """
        return templates.TemplateResponse(request, "health.html",
                                          _health_page(refresh))

    @app.get("/updates")
    def updates_page(request: Request, refresh: bool = False,
                     _=Depends(_require_auth)):
        """The unified Updates page (owner, 6.14.1zi): the dashboard's
        tool-repository machinery (moved whole) plus the apt layer from the
        old Health/Updates card. Read of the health bundle, writes are the
        same confirm-gated deploy endpoints the dashboard used."""
        return templates.TemplateResponse(request, "updates.html",
                                          _health_page(refresh))

    # ----------------------------------------------------------------- JSON
    def _health_bundle() -> dict:
        rp = systemd.reboot_pending()
        behind = _llama_behind()
        disk = metrics.disk()
        # The aperture, not rocm-smi's VRAM: on an iGPU the latter is a ~512 MiB
        # stub while the models live in ~108 GiB of GTT (§6.12.0). This is the
        # pool a model either fits into or does not.
        g = health.gpu_aperture()
        gpu_mem = (f"{_human(g.get('pool_used'))} / {_human(g.get('pool_total'))}"
                   if g and g.get("pool_total") else "—")
        n = health.npu()
        if not n.get("node_exists"):
            npu_line = "—"
        elif n.get("devices"):
            npu_line = n["devices"][0]
        elif n.get("xrt_smi"):
            npu_line = "node up, xrt-smi enumerates 0 devices"
        elif n.get("xrt_smi_present"):
            npu_line = "node up, XRT idle"
        else:
            npu_line = "node up, no XRT userspace"
        embed = "+".join(p for p, up in (("8390", n.get("embed_cpu")),
                                         ("8391", n.get("embed_npu"))) if up) or "none"
        bundle = {
            "reboot_required": rp.get("reboot_required", False),
            "vulkan_sdk": str(paths.VULKAN_SDK).replace(str(paths.HOME), "~"),
            "llama_local": behind.get("local", "—"),
            "llama_origin": behind.get("origin", "—") or "—",
            "llama_behind": behind.get("behind", "—"),
            "ai_disk": f"{_human(disk.get('ai', {}).get('used'))} / {_human(disk.get('ai', {}).get('total'))}" if disk.get("ai") else "—",
            "root_disk": f"{_human(disk.get('root', {}).get('used'))} / {_human(disk.get('root', {}).get('total'))}" if disk.get("root") else "—",
            "gpu_mem": gpu_mem,
            "npu": npu_line,
            "embed_endpoints": embed,
        }
        return bundle

    @app.get("/api/help")
    def api_help(q: str = "", _=Depends(_require_auth)):
        return {"query": q, "hits": kb.search(q, limit=40)}

    @app.get("/api/help/section/{ref}")
    def api_help_section(ref: str, _=Depends(_require_auth)):
        """One section's rendered body. 404 is the honest answer to a citation of nothing."""
        s = kb.find(ref)
        if not s:
            raise HTTPException(status_code=404, detail=f"no documented section {ref!r}")
        return {"id": s["id"], "doc": s["doc"], "title": s["title"], "level": s["level"],
                "html": kb.render_markdown(s["body"])}

    # The mesh door (docs/MESH_PROPOSAL.md, phase P0): the portal's memory MCP
    # over HTTP, so a machine that is not this one can read what this one
    # learned. Identities are app/core/agents.py, the policy is
    # app/core/kb_http.py, and the protocol is kb_mcp.handle - the same
    # handler the stdio server runs, so the two doors cannot drift.
    # Under /api/ on purpose: it is a JSON API, not a page, and the page
    # census (test_ui_integration) keeps its rule intact because of it.
    @app.api_route("/api/mcp", methods=["GET", "POST"])
    async def mcp_door(request: Request):
        return kb_http.handle_request(request, await request.body())

    @app.get("/api/status")
    def api_status(_=Depends(_require_auth)):
        global _status_cache
        now = time.time()
        if now - _status_cache[0] < _STATUS_TTL:
            return _status_cache[1]
        providers = {p.key: p.status().to_dict() for p in PROVIDERS}
        body = {"providers": providers, "health": _health_bundle(), "ts": now}
        # persist a snapshot for later history use
        for p in PROVIDERS:
            st = providers[p.key]
            db.upsert_tool({
                "key": p.key, "name": st["name"], "kind": st["kind"],
                "installed": st["installed"], "deployed": st["deployed"],
                "service_name": st["service_name"], "service_state": st["service_state"],
                "healthy": 1 if st["healthy"] else 0, "detail": str(st["detail"])[:2000],
                "updated_at": now,
            })
        _status_cache = (now, body)
        return body

    @app.get("/api/providers/{key}")
    def api_provider(key: str, _=Depends(_require_auth)):
        p = get_provider(key)
        if not p:
            raise HTTPException(status_code=404, detail="unknown provider")
        return p.status().to_dict()

    @app.get("/personalities")
    def personalities_page(request: Request, _=Depends(_require_auth)):
        """Personalities (§4.7): what each one allows, what the worst case costs, and what
        presets.ini would look like if it were applied.

        This page is read-only even though the write path now exists (D7). Applying is a separate
        endpoint — POST /api/personalities/apply — gated on an explicit confirm and on the machine
        being otherwise idle, so the page a person looks at while deciding cannot also be the thing
        that decides for them. Rendering here has no side effects: it does not write, snapshot, or
        restart.
        """
        budget = modelindex._pool_bytes()
        # Read once: the editor's model list and the per-model row limits must come from the same
        # index snapshot, or the page can offer a model its own limits table does not know.
        index_rows = modelindex.rows()
        people = personality.all_personalities()
        cards = [personality.describe(p, budget) for p in people]
        generated = []
        for p in people:
            try:
                g = personality.render(p, budget)
                # "Active" is read off the file, not remembered. render() already compares what this
                # personality would write against what is on disk, so a personality is active exactly
                # when its file is the file -- which is also why a hand-edited presets.ini shows up
                # as "nothing is active" rather than as a personality the router is not running.
                g["active"] = not g.get("changed", True)
                generated.append(g)
            except personality.PersonalityError as exc:
                # A personality that cannot be rendered is reported as such on its own
                # card. Dropping the card would make the page look like the personality
                # does not exist, which is a different and worse lie.
                generated.append({"name": p.get("name"), "error": str(exc), "diff": [],
                                  "text": "", "changed": True, "active": False,
                                  "models": [], "budget": {}})
        # The card carries the live-state fact, so the page states it in exactly one place per card.
        # The deck needs it on the strip and the body needs it under the fold; two Jinja conditions
        # reading `generated` at two positions is what made the last deck attempt look as if two
        # identical conditions disagreed (§6.14.1c Findings 1-2). One value, computed here, read
        # there.
        for card, g in zip(cards, generated, strict=True):
            card["active"] = bool(g.get("active"))
        configs = model_config.rows()
        config_by_name = {c["name"]: c for c in configs}
        # What the editor must show as the personality's current configuration. Built here, from
        # the same personality dicts the cards were built from, so the form and the card cannot
        # describe two different personalities (§6.14.1i).
        config_views = {p.get("name"): personality.settings_view(p, configs=config_by_name)
                        for p in people}
        # What a personality may cover: library model ids, and stored model configs (which carry a
        # base model, shown so the name and the file it renames are visible together). Step 1 of the
        # editor sends this list when it creates a personality, and the two kinds are not
        # interchangeable -- `resolve_targets()` accepts both and refuses a name that is neither.
        attach_options = ([{"name": r["id"], "base": None} for r in index_rows]
                          + [{"name": c["name"], "base": c["base_model"]} for c in configs])
        # The tick list as a tree (owner Oct-18: model ids are long, repetitive, and the flat
        # wall is unusable). The id's repository namespace IS the quantizer for this library
        # (unsloth, ggml-org, ISTA-DASLab ...), so the tree groups by it and the item line
        # carries the short name plus the quant tag; user-authored model personalities get
        # their own group naming the file each alias renames. No GGUF-header sniffing here:
        # the facts come out of the id, the one store the page already reads.
        def _attach_parts(a_id: str) -> dict:
            repo, _, rest = a_id.rpartition("/")
            stem, _, quant = rest.rpartition(":")
            return {"repo": repo or "Local files", "model": stem or rest,
                    "quant": quant or None}
        by_repo: dict[str, list] = {}
        users: list = []
        for opt in attach_options:
            if opt["base"] is None:
                opt.update(_attach_parts(opt["name"]))
                by_repo.setdefault(opt["repo"], []).append(opt)
            else:
                opt.update({"repo": "User-Defined", "model": opt["name"], "quant": None})
                users.append(opt)
        attach_groups = [{"label": repo, "kind": "model",
                          "items": sorted(by_repo[repo], key=lambda o: (o["model"].casefold(),
                                                                        o["quant"] or ""))}
                         for repo in sorted(by_repo, key=str.casefold)]
        if users:
            attach_groups.append({"label": "User-Defined (model personalities)", "kind": "config",
                                  "items": sorted(users, key=lambda o: o["name"].casefold())})
        return templates.TemplateResponse(request, "personalities.html",
                                          {"cards": cards, "generated": generated,
                                           "configs": configs,
                                           "config_views": config_views,
                                           # Queue 33's page half (§6.14.1q): the projects each
                                           # personality runs, from the records the launches wrote.
                                           # The host's fact, so it arrives on the payload and the page
                                           # paints it — a page that invented it would be naming
                                           # sessions it cannot see.
                                           "used_by": projects.by_personality(projects.serve_facts()),
                                           # Queue 33's Now strip (§6.14.1q, state 1): what is active,
                                           # answered by the router itself — the model it serves and the
                                           # port its own env file says it answers on. The file fact
                                           # (`active`) is passed in from the deck loop above so the
                                           # page states it once, not twice.
                                           "now": personality.now_state(
                                               [c["name"] for c in cards if c.get("active")]),
                                           "config_uses": {c["name"]: model_config
                                                           .assigned_personalities(c["name"])
                                                           for c in configs},
                                           # Each key's citation, reduced to the section id the help page
                                           # opens. A key whose cite names no section gets no link: a
                                           # link to nothing is worse than a link that 404s.
                                           "help_refs": {k: kb.ref_of(v.get("cite"))
                                                        for k, v in personality.SETTINGS.items()},
                                           "pool_h": _human(budget),
                                           # The editor's model list comes from the index rather than
                                           # from the personality cards: a per-model section only means
                                           # something if it names a directory the router can see, and
                                           # normalize_proposed() refuses any name that does not.
                                           "model_ids": [r["id"] for r in index_rows],
                                           "attach_options": attach_options,
                                           "attach_groups": attach_groups,
                                           # The editor grids render rows, not SETTINGS lookups: control
                                           # shape, default, unit, rule, help link and visibility facts
                                           # all arrive on the row (app/core/settingrows.py, §6.14.1).
                                           "editor_rows": settingrows.editable_rows(),
                                           "model_row_limits": _model_row_limits(index_rows),
                                           "router_unit": paths.ROUTER_UNIT,
                                           "presets_path": str(paths.PRESETS_INI),
                                           # The reference left this page (§6.14.1q / queue 33) and lives on
                                           # Help, where its per-key anchors come from the same row data the
                                           # editor grids link. Its own heading's anchor is computed by kb —
                                           # the same rule the rows use — so the template names a field, not
                                           # a key.
                                           "reference_anchor": kb.anchor_of("Settings a personality can set"),
                                           "home": str(paths.HOME)})

    @app.get("/api/personalities")
    def api_personalities(_=Depends(_require_auth)):
        """JSON for the same view (D1: every read is also an endpoint)."""
        budget = modelindex._pool_bytes()
        configs = model_config.rows()
        people = personality.all_personalities()
        config_by_name = {c["name"]: c for c in configs}
        # The per-personality budget verdict, on the payload: the page's strips print it, and an
        # endpoint that answers the deck's headline number with nothing leaves a script to infer it
        # from `budget_bytes` (the pool), which is not the same fact.
        verdicts = []
        for p in people:
            name = p.get("name")
            try:
                # `render()`'s budget dict is the deck's verdict: it carries the personality's own
                # name, so a card-to-verdict pairing that read a position would be catchable here.
                v = dict(personality.render(p, budget).get("budget") or {})
            except personality.PersonalityError as exc:
                # A personality that cannot be rendered is a card that says so, not a card that
                # disappears — the same rule the page follows.
                v = {"error": str(exc)}
            v["name"] = str(name)
            verdicts.append(v)
        return {
            "budget_bytes": budget,
            "personalities": [personality.describe(p, budget) for p in people],
            "budgets": verdicts,
            "personalities_on_disk": [p["name"] for p in personality.stored()],
            # Queue 33's Now strip (§6.14.1q, state 1), same fact as the page's: which personality's
            # file is on disk, plus the model and slot the router itself reports.
            "now": personality.now_state(
                [c["name"] for c in
                 (personality.describe(p, budget) for p in people) if c.get("active")]),
            "configs": configs,
            # The same current-configuration view the editor seeds from, so a script driving the
            # API and a person reading the page answer "what does this personality set?" from one
            # place (D1: every read is also an endpoint).
            "config_views": {p.get("name"): personality.settings_view(p, configs=config_by_name)
                             for p in people},
            "assigned": {c["name"]: model_config.assigned_personalities(c["name"]) for c in configs},
            # Queue 33's page half (§6.14.1q): the editor answers *which projects run with this
            # personality*, from the records the launches wrote. The inverse view cannot be asked on
            # the projects page, and a personality edited without knowing a project runs with it is
            # edited blind — the change lands on that project's next launch. `host_ok` travels with
            # the answer: a list assembled while the host was unreachable must say so, because an
            # empty list there is the page claiming it checked.
            "used_by": projects.by_personality(projects.serve_facts()),
            "settings": _setting_specs(),
        }

    @app.post("/api/personalities/preview")
    def api_personality_preview(body: PersonalityApplyBody,
                               _=Depends(_require_auth)):
        """What applying a personality would do, without doing any of it.

        Returns the diff, the budget verdict, and the reasons it would refuse. The UI calls this
        before it enables an Apply button, so an operator sees the exact file and the exact cost
        before anything is gated. Nothing here writes or snapshots. `check_generated()` runs so a
        refusal is reported here rather than discovered at apply time.
        """
        try:
            persona = _personality_by_name(body.name)
        except ValueError as e:
            raise HTTPException(404, str(e)) from None
        budget = modelindex._pool_bytes()
        try:
            # Editor edits are validated before anything is rendered, so a bad value is reported
            # as a refused field here rather than as a file that would not generate.
            persona = personality.normalize_proposed(persona, body.global_edits, body.model_edits)
            rendered = personality.render(persona, budget)
        except personality.PersonalityError as e:
            raise HTTPException(400, str(e)) from None
        known = {r["id"] for r in modelindex.rows()}
        return {
            "name": rendered["name"],
            "models": rendered["models"],
            "models_max": rendered["models_max"],
            "diff": rendered["diff"],
            "changed": rendered["changed"],
            "budget": rendered["budget"],
            "would_refuse": personality.check_generated(rendered["text"], known),
        }

    @app.post("/api/personalities/apply")
    def api_personality_apply(body: PersonalityApplyBody, _=Depends(_require_auth)):
        """Apply a personality to presets.ini, through the gated job system.

        Gated three ways, because this is the only write in the portal that changes what the
        router loads:

          * `confirm` must be true — same rule as a router stop or a release delete;
          * the machine must be otherwise idle (the job kind is in updater.DISRUPTIVE, since the
            apply restarts ai-llama-router);
          * personality.apply() refuses on its own before touching disk if the plan does not fit,
            cannot be priced, or contains a key the registry rejects.

        Runs as a job rather than inline: the restart takes longer than a request should hold a
        connection, and progress must survive the browser going away.
        """
        if not body.confirm:
            raise HTTPException(status_code=400, detail="confirm required")
        try:
            persona = _personality_by_name(body.name)
        except ValueError as e:
            raise HTTPException(404, str(e)) from None
        try:
            persona = personality.normalize_proposed(persona, body.global_edits, body.model_edits)
        except personality.PersonalityError as e:
            raise HTTPException(400, str(e)) from None
        jid = updater.start_job("presets-apply", body.name,
                                lambda log: personality.apply(
                                    persona, modelindex._pool_bytes(), log=log))
        if jid is None:
            raise _busy()
        db.event("portal", "presets-apply-started", f"personality={body.name} job={jid}")
        return {"job": jid, "personality": body.name}

    @app.get("/api/personalities/snapshots")
    def api_presets_snapshots(_=Depends(_require_auth)):
        """Every presets.ini that can be rolled back to, newest first.

        Read-only and deliberately free of any diff body: the page needs to show what exists and
        how big it is. `readable: false` is surfaced rather than filtered out, because a backup
        that exists and cannot be read is the one an operator most needs to know about.
        """
        return {"snapshots": presets_store.list_snapshots(),
                "path": str(paths.PRESETS_INI)}

    @app.post("/api/personalities/rollback")
    def api_presets_rollback(body: PresetsRollbackBody, _=Depends(_require_auth)):
        """Restore a snapshot, then restart the router so it actually re-reads the file.

        Restoring the file without restarting would leave the router running the configuration the
        rollback was meant to undo, which is the failure mode a rollback must not have.
        """
        if not body.confirm:
            raise HTTPException(status_code=400, detail="confirm required")
        jid = updater.start_job("presets-apply", f"rollback {body.stamp}",
                                lambda log: _rollback_presets(body.stamp, log))
        if jid is None:
            raise _busy()
        db.event("portal", "presets-rollback-started",
                 f"stamp={body.stamp} job={jid}")
        return {"job": jid, "stamp": body.stamp}

    def _rollback_presets(stamp: str, log) -> dict:
        """Job body: restore a snapshot, verify it landed, restart the router."""
        try:
            before = presets_store.snapshot(reason=f"before rollback {stamp}",
                                            personality="(rollback)")
            restored = presets_store.restore(stamp)
        except presets_store.PresetsSnapshotError as e:
            raise RuntimeError(str(e)) from e
        log(f"restored presets.ini from snapshot {stamp} ({restored['bytes']} bytes)")
        db.event("portal", "presets-rollback",
                 f"stamp={stamp} undo={before['stamp']} bytes={restored['bytes']}")
        state = systemd.service_action("llamacpp", "restart")
        if not state.get("ok"):
            log(f"router restart FAILED: {state.get('error')}; presets.ini is restored and "
                f"snapshot {before['stamp']} can undo this rollback")
        else:
            log(f"restarted {paths.ROUTER_UNIT}")
        return {**restored, "restart": state}

    def _personality_by_name(name: str) -> dict:
        """Resolve a personality name to the definition the generator will use.

        Built-ins and stored ones resolve identically, which is the point: a custom personality is
        not a second kind of personality with a second set of rules, it is the same shape coming
        from the database instead of from the module. An unknown name raises so the route answers
        404 rather than silently applying something else.
        """
        for p in personality.all_personalities():
            if p.get("name") == name:
                return dict(p)
        raise ValueError(f"no personality named {name!r}")

    def _setting_specs() -> list[dict]:
        """The registry as data: what every writable key means, what it accepts, what it costs.

        `accepts` is left out because it is a callable, and a JSON projection of a callable is a
        string nobody can act on. The rules themselves stay in Python where the generator uses them.
        """
        return [{"key": k, **{f: v for f, v in spec.items() if f != "accepts"}}
                for k, spec in personality.SETTINGS.items()]

    @app.get("/api/model-configs")
    def api_model_configs(_=Depends(_require_auth)):
        """Stored model configs, the library models they may be built on, and who uses them.

        `assigned` is part of the read rather than something the delete route works out later: the
        page has to show that deleting `tiny-chat` would take the settings and the name away from
        `work`, before the operator asks it to.
        """
        configs = model_config.rows()
        return {
            "configs": configs,
            "bases": [r["id"] for r in modelindex.rows()],
            "assigned": {c["name"]: model_config.assigned_personalities(c["name"]) for c in configs},
            "settings": _setting_specs(),
        }

    @app.post("/api/model-configs/save")
    def api_model_config_save(body: ModelConfigSaveBody, _=Depends(_require_auth)):
        """Save one model config. Refuses before writing: a name the router would collide with, a
        base model that is not in the library, or a value the registry refuses.

        Not gated on `confirm` or on the machine being idle: this changes a definition the portal
        keeps, not the file the router reads. presets.ini only changes through Apply.
        """
        try:
            clean = personality.normalize_config(body.name, body.base_model, body.settings,
                                                 body.note)
            saved = model_config.save(clean["name"], clean["base_model"], clean["settings"],
                                      clean["note"])
        except (personality.PersonalityError, model_config.ConfigError) as e:
            raise HTTPException(400, str(e)) from None
        return {"config": saved,
                "assigned": model_config.assigned_personalities(saved["name"]),
                "personalities": [p["name"] for p in personality.stored()]}

    @app.post("/api/model-configs/delete")
    def api_model_config_delete(body: NamedBody, _=Depends(_require_auth)):
        """Delete a model config, unless a personality is still using it.

        The refusal is the interesting half. A config that vanishes from under a personality does
        not error anywhere: the personality simply stops carrying those settings and the next apply
        writes a smaller file than the operator believes they are editing.
        """
        if not body.confirm:
            raise HTTPException(status_code=400, detail="confirm required")
        users = model_config.assigned_personalities(body.name)
        if users:
            raise HTTPException(400, f"{body.name!r} is assigned by {', '.join(users)}; remove it "
                                     f"from those personalities first")
        if not model_config.delete(body.name):
            raise HTTPException(404, f"no model config named {body.name!r}")
        return {"deleted": body.name}

    @app.post("/api/personalities/save")
    def api_personality_save(body: PersonalitySaveBody, _=Depends(_require_auth)):
        """Create or replace a custom personality.

        `safe` and `default` are refused by name: they are derived from the library, which is what
        makes them a floor a bad edit can be recovered to. Saving through here still cannot reach
        presets.ini — that stays Apply's job.
        """
        try:
            saved = personality.save_personality(
                body.name, body.models_max, body.note, body.models, body.global_edits,
                modelindex._pool_bytes())
        except personality.PersonalityError as e:
            raise HTTPException(400, str(e)) from None
        return {"personality": personality.describe(saved, modelindex._pool_bytes()),
                "personalities": [p["name"] for p in personality.stored()]}

    @app.post("/api/personalities/delete")
    def api_personality_delete(body: NamedBody, _=Depends(_require_auth)):
        """Delete a custom personality. `safe` and `default` are refused rather than absent: the
        page should say why the button is not there instead of hiding it."""
        if not body.confirm:
            raise HTTPException(status_code=400, detail="confirm required")
        try:
            if not personality.delete_personality(body.name):
                raise HTTPException(404, f"no personality named {body.name!r}")
        except personality.PersonalityError as e:
            raise HTTPException(400, str(e)) from None
        return {"deleted": body.name}

    @app.get("/api/models")
    def api_models(_=Depends(_require_auth)):
        p = providers.get_llamacpp()
        return {"live": p.models_live() if p else [],
                "disk": p.models_scan() if p else []}

    @app.get("/api/metrics")
    def api_metrics(_=Depends(_require_auth)):
        return metrics.snapshot()

    @app.get("/api/health")
    def api_health(_=Depends(_require_auth)):
        return _health_bundle()

    @app.get("/api/health/detail")
    def api_health_detail(refresh: bool = False, _=Depends(_require_auth)):
        """The health pane as JSON (same bundle as /health, no HTML)."""
        return _health_page(refresh)

    @app.get("/api/router")
    def api_router(raw: bool = False, _=Depends(_require_auth)):
        """Live router state: service, models, loaded, and the pulse (§6.9).

        The raw journal tail is left out unless ``?raw=1`` — the dashboard polls
        this every few seconds, and the pane that reads it is off by default.
        """
        return router_mod.snapshot(raw=raw)

    @app.get("/api/router/report")
    def api_router_report(_=Depends(_require_auth)):
        """The router's own account of itself, and the servers the portal is not responsible for.

        The dashboard's pulse says what the router is doing. This says what it *is*: the unit's main
        process, the workers it spawned, the port and preset file it launched with, and every
        `llama-server` on the box that is neither of those. A hand-started server on the router's port
        makes `systemctl start` succeed while every client is talking to the wrong process, so the
        page has to name those processes rather than report a unit state.
        """
        return routerctl.self_report()

    # ------------------------------------------------------- harness configs (queue 18)
    @app.get("/api/agents/status")
    def api_agents_status(_=Depends(_require_auth)):
        """What the two harness configs are, read without writing anything.

        The harnesses read two files that describe one fact — which models this box can serve and where
        the router answers — so the page shows both, the port they point at, and whether pi has a usable
        credential. Credential values are never in this answer: presence only.
        """
        return agentconfig.status()

    @app.post("/api/agents/sync")
    def api_agents_sync(body: AgentSyncBody, _=Depends(_require_auth)):
        """Regenerate both harness configs from the router's own account (§6.14.1m).

        Writes, so it confirms in the page, logs an event, and refuses loudly when it has nothing to
        generate from: an empty model list, a router that is not answering, or a file it cannot parse.
        """
        out = agentconfig.sync(port=body.port, posture=body.posture)
        db.event("portal", "agents-sync", f"ok={out.get('ok')} models={out.get('models', 0)} posture={out.get('posture', body.posture)}")
        if not out.get("ok"):
            raise HTTPException(status_code=409, detail=out.get("error") or "the configs were not written")
        return out

    @app.post("/api/agents/mesh")
    def api_agents_mesh(body: AgentMeshBody, _=Depends(_require_auth)):
        """Point opencode at the mesh gateway (P2): writes the 'mesh'
        provider entry only - the operator's router provider, mcp block,
        and default model survive. The gateway is READ PATH: opencode
        riding mesh/auto cannot load, unload, or reconfigure a router.
        The gateway token (never the router key) rides the config."""
        out = agentconfig.mesh_sync(base_url=body.base_url,
                                    posture=body.posture, ids=body.ids)
        db.event("portal", "agents-mesh",
                 f"ok={out.get('ok')} models={(out.get('opencode') or {}).get('models', 0)}")
        if not out.get("ok"):
            raise HTTPException(status_code=409, detail=out.get("error") or "the config was not written")
        return out

    # ------------------------------------------------- harness host (queue 30)
    @app.get("/api/harness/status")
    def api_harness_status(_=Depends(_require_auth)):
        """What the harness host is, as the page needs to say it.

        The unit's own state is not the answer. Measured on this box: a second
        `opencode serve` on a busy port starts "successfully" and every request is
        answered by the **first** server — so the read names the process that owns the
        port, and says plainly when that process is not the unit's.
        """
        return harnessctl.status()

    @app.get("/api/harness/models")
    def api_harness_models(_=Depends(_require_auth)):
        """The models the harness host can bind a session to, as `{providerID, id}` pairs —
        the same encoding `create_session` takes. The launch form offers these; a session
        bound here runs its own model without touching the host's default.

        A listed model is not a loaded model (the host lists what its providers know; the
        router loads what it has room for) — the host answers a session on an unloaded model
        with its own refusal, which the page reports as the host's words."""
        try:
            rows = harnessctl.host_models()
        except harnessctl.HarnessError as exc:
            raise HTTPException(status_code=503,
                                detail=f"the host did not answer the model read ({exc})") from None
        out = []
        for m in rows:
            if not isinstance(m, dict):
                continue
            mid = str(m.get("id") or m.get("modelID") or "")
            provider = str(m.get("providerID") or "")
            if not mid or not provider:
                continue
            out.append({"providerID": provider, "id": mid,
                        "name": str(m.get("name") or mid),
                        "encoded": f"{provider}::{mid}"})
        return {"models": out}

    @app.post("/api/harness/start")
    def api_harness_start(body: HarnessStartBody, request: Request,
                          _=Depends(_require_auth)):
        """Install and start `ai-harness`: opencode as a service that is not a child of the portal.

        That separation is the operator's requirement: a session must outlive
        `systemctl --user restart ai-portal`, a closed browser, and a reboot of the portal box
        (which leaves the session id readable so the Projects page can resume it). Refuses a busy
        port rather than shadowing it; refuses without `confirm`.
        """
        if not body.confirm:
            raise HTTPException(status_code=409,
                                detail="starting the harness host installs a unit and starts a service; confirm first")
        port = body.port or harnessctl.DEFAULT_PORT
        if not 1024 <= port <= 65535:
            raise HTTPException(status_code=400, detail="the harness port must be between 1024 and 65535")
        try:
            out = harnessctl.start(port, log=lambda m: print("[ai-portal]", m))
        except harnessctl.HarnessError as e:
            db.event("portal", "harness-start", f"refused: {e}")
            raise HTTPException(status_code=409, detail=str(e)) from None
        db.event("portal", "harness-start", f"port={port} version={out.get('health', {}).get('version')}")
        return out

    @app.get("/api/settings")
    def api_settings(_=Depends(_require_auth)):
        """Tunable settings (poll rates, feature flags) for the dashboard."""
        return db.current_settings()

    @app.get("/api/settings/portal")
    def api_settings_portal(_=Depends(_require_auth)):
        """The portal's own settings, with the path each one resolves to (§6.14.1n)."""
        return portalsettings.view()

    @app.post("/api/settings/portal/validate")
    def api_settings_portal_validate(body: PortalSettingBody, _=Depends(_require_auth)):
        """Tell the page whether this value would be accepted, **without saving it**.

        The projects root decides where an agent writes files, so the page asks before the
        operator has typed Save: a relative path, a path outside the home, a path landing on a
        file, and a path under an unwriteable ancestor are all refusals, and each names the fact.
        """
        if not portalsettings.is_writable(body.key):
            return {"ok": False, "key": body.key,
                    "error": f"unknown portal setting {body.key!r}; the page can write "
                             f"{', '.join(portalsettings.writable_keys())}"}
        if body.key == "projects_root":
            return portalsettings.validate_projects_root(body.value)
        return {"ok": False, "key": body.key, "error": f"{body.key} has no validation rule"}

    @app.post("/api/settings/portal")
    def api_settings_portal_set(body: PortalSettingBody, _=Depends(_require_auth)):
        """Validate and store one portal setting. A refusal never reaches the database."""
        out = portalsettings.set_value(body.key, body.value)
        db.event("portal", "portal-setting", f"key={body.key} ok={out.get('ok')}")
        if not out.get("ok"):
            raise HTTPException(status_code=409, detail=out.get("error") or "the setting was refused")
        return out

    # ------------------------------------------- mesh identities (Settings page)
    # The door is /api/mcp (app/core/kb_http.py); these routes are its face on
    # the Settings page: the identity list, issuance, revocation. The cleartext
    # token exists only in the issue response - the page shows it once, by
    # design, and the store keeps only its hash (app/core/agents.py).
    @app.get("/api/settings/agents")
    def api_settings_agents(_=Depends(_require_auth)):
        return {"door": "/api/mcp", "agents": agents.list_agents()}

    @app.post("/api/settings/agents/issue")
    def api_settings_agents_issue(body: AgentIssueBody, _=Depends(_require_auth)):
        """Issue an identity. Token shown once; `confirm` is the page's gate,
        and the scope rules (write implies read, slugs only) are the module's."""
        if not body.confirm:
            raise HTTPException(status_code=409,
                                detail="issuing an identity needs confirm=true: "
                                       "a token is a credential")
        scopes = tuple(s.strip() for s in (body.scopes or "read").split(",") if s.strip())
        try:
            row, token = agents.issue(body.name, body.machine or "", scopes)
        except agents.AgentsError as e:
            raise HTTPException(status_code=409, detail=str(e)) from None
        return {"agent": row, "token": token,
                "snippet": json.dumps({
                    "type": "remote", "url": "http://192.168.1.228:8090/api/mcp",
                    "headers": {"Authorization": f"Bearer {token}"}}, indent=2),
                **({"delivery": meshsvc.deliver(row["name"], token, body.deliver_to)}
                   if body.deliver_to.strip() else {})}

    @app.post("/api/settings/agents/revoke")
    def api_settings_agents_revoke(body: AgentRevokeBody, _=Depends(_require_auth)):
        if not body.confirm:
            raise HTTPException(status_code=409,
                                detail="revoking an identity needs confirm=true")
        if not agents.revoke(body.name):
            raise HTTPException(status_code=404,
                                detail=f"no active identity named {body.name!r}")
        return {"ok": True, "name": body.name, "hub_record": meshsvc.undeliver(body.name)}

    # --------------------------------------- mesh quarantine (mesh P1, owner ruling)
    # Remote-agent memory writes land `pending` (kb_mcp.call_tool is the law);
    # the Workroom page's Agent-facts card shows them here (the card
    # moved from Health, owner 2026-12-12). Promote publishes an
    # accepted fact (additive, audited); reject deletes it (confirm, as every
    # delete). The feed is the mesh's own event trail: who knocked, what they
    # asked for, what the owner decided.

    def _mesh_state(evlimit: int = 20) -> dict:
        pend = memory.pending(50)
        for r in pend:
            r["age_s"] = round(time.time() - (r.get("created_at") or 0), 1)
            r["ago"] = _ago(r["age_s"] / 3600)
        ev = db.query("SELECT ts, actor, kind, detail FROM events "
                      "WHERE actor LIKE 'agent:%' OR kind LIKE 'mcp.%' "
                      "OR kind IN ('memory-promote', 'memory-reject') "
                      "ORDER BY ts DESC LIMIT ?", (evlimit,))
        events = []
        for e in ev:
            d = dict(e)
            d["ago"] = _ago(max(0.0, (time.time() - (d.get("ts") or 0)) / 3600))
            events.append(d)
        return {"pending": pend, "count_pending": memory.count_pending(),
                "events": events}

    @app.get("/api/mesh")
    def api_mesh(_=Depends(_require_auth)):
        return _mesh_state()

    @app.post("/api/mesh/promote")
    def api_mesh_promote(body: MeshPromoteBody, _=Depends(_require_auth)):
        row = memory.promote(body.id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"no memory {body.id}")
        return {"ok": True, "id": body.id, "status": row["status"]}

    @app.post("/api/mesh/reject")
    def api_mesh_reject(body: MeshRejectBody, _=Depends(_require_auth)):
        if not body.confirm:
            raise HTTPException(status_code=409,
                                detail="rejecting a quarantined memory needs confirm=true")
        if not memory.reject(body.id):
            raise HTTPException(status_code=404, detail=f"no memory {body.id}")
        return {"ok": True, "id": body.id}

    # --------------------------------------- mesh secrets store (owner lane)
    # The hub is a zero-knowledge vault: meshctl encrypts client-side and
    # the Pi pair stores age ciphertext only (meshhub.py, MESH_HUB_DESIGN).
    # The store was hand-run meshctl only (finding #85: no portal lane to
    # add a secret). These routes are that lane: the browser dialog plus
    # the body's confirm are the approval (mesh mutation law, re-checked
    # server-side); the audit names records, recipients and sizes, NEVER
    # values; the value rides one request and is never echoed.

    _SECRET_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
    _SECRET_MAX = 65536

    def _secrets_bundle() -> dict:
        try:
            rows = meshhub.listing()
            for s in rows:
                s["ago"] = _ago(max(0.0, (time.time() - (s.get("updated") or 0)) / 3600))
            return {"ok": True, "secrets": rows,
                    "nodes": sorted(n.get("name", "") for n in meshhub.nodes())}
        except Exception as exc:  # noqa: BLE001 - total: the card renders the reason
            return {"ok": False, "secrets": [], "nodes": [], "error": str(exc)[:200]}

    def _secret_rcpts(csv: str) -> list[str]:
        rcpt = [x.strip() for x in csv.split(",") if x.strip()]
        for r in rcpt:
            if not _SECRET_NAME.match(r):
                raise HTTPException(status_code=422,
                                    detail=f"recipient {r!r} is not a node name (lowercase, digits, dashes)")
        return rcpt

    @app.get("/api/mesh/secrets")
    def api_mesh_secrets(_=Depends(_require_auth)):
        """Names, kinds, sizes, recipients - metadata only; values never leave the vault here."""
        return _secrets_bundle()

    @app.post("/api/mesh/secrets/put")
    def api_mesh_secret_put(body: MeshSecretPutBody, _=Depends(_require_auth)):
        if not body.confirm:
            raise HTTPException(status_code=409,
                                detail="storing a secret needs confirm=true: the owner's word, checked server-side")
        name = body.name.strip()
        if not _SECRET_NAME.match(name):
            raise HTTPException(status_code=422,
                                detail="name: lowercase letters, digits, dashes; 1-64 chars")
        data = (body.value or "").encode("utf-8")
        if not data:
            raise HTTPException(status_code=422,
                                detail="empty value: an empty secret is a mistake, not a store")
        if len(data) > _SECRET_MAX:
            raise HTTPException(status_code=422,
                                detail=f"value is {len(data)} B; this store keeps secrets, max {_SECRET_MAX} B")
        kind = body.kind if body.kind in ("secret", "blob") else "secret"
        rcpt = _secret_rcpts(body.recipients)
        try:
            meshhub.put(name, data, recipients=rcpt or None, kind=kind)
        except meshhub.MeshHubError as exc:
            # meshctl redacts its own errors; no payloads land in the audit.
            db.event("portal", "mesh-secret-put", f"name={name} bytes={len(data)} ok=False")
            raise HTTPException(status_code=502, detail=str(exc)[:200])
        db.event("portal", "mesh-secret-put",
                 f"name={name} kind={kind} bytes={len(data)} "
                 f"recipients={','.join(rcpt) if rcpt else 'self'} ok=True")
        return {"ok": True, "name": name, "bytes": len(data), "kind": kind,
                "recipients": rcpt or ["self"]}

    @app.post("/api/mesh/secrets/rm")
    def api_mesh_secret_rm(body: MeshSecretRmBody, _=Depends(_require_auth)):
        if not body.confirm:
            raise HTTPException(status_code=409,
                                detail="deleting a stored secret needs confirm=true")
        name = body.name.strip()
        if not _SECRET_NAME.match(name):
            raise HTTPException(status_code=422, detail="name: lowercase letters, digits, dashes; 1-64 chars")
        try:
            meshhub.rm(name)
        except meshhub.MeshHubError as exc:
            db.event("portal", "mesh-secret-rm", f"name={name} ok=False")
            raise HTTPException(status_code=502, detail=str(exc)[:200])
        db.event("portal", "mesh-secret-rm", f"name={name} ok=True")
        return {"ok": True, "name": name}

    @app.post("/api/mesh/secrets/share")
    def api_mesh_secret_share(body: MeshSecretShareBody, _=Depends(_require_auth)):
        if not body.confirm:
            raise HTTPException(status_code=409,
                                detail="re-sharing a secret needs confirm=true: recipients ARE the grant")
        name = body.name.strip()
        if not _SECRET_NAME.match(name):
            raise HTTPException(status_code=422, detail="name: lowercase letters, digits, dashes; 1-64 chars")
        rcpt = _secret_rcpts(body.recipients)
        if not rcpt:
            raise HTTPException(status_code=422, detail="share needs at least one recipient node")
        try:
            meshhub.share(name, rcpt)
        except meshhub.MeshHubError as exc:
            db.event("portal", "mesh-secret-share", f"name={name} recipients={','.join(rcpt)} ok=False")
            raise HTTPException(status_code=502, detail=str(exc)[:200])
        db.event("portal", "mesh-secret-share", f"name={name} recipients={','.join(rcpt)} ok=True")
        return {"ok": True, "name": name, "recipients": rcpt}

    # --------------------------------------- workroom (W0-lite, COLLAB_PROPOSAL)
    # Benches are project workspaces, posts are the work (note/report/finding/
    # question/answer/patch/log). Remote agents post through the door
    # (kb_mcp: bench_ls/bench_read/thread_post) and their writes land PENDING
    # (mesh P1 law); this page shows the shared record and the triage in the
    # same place the work lives. Portal posts self-promote — the owner's own
    # session is the trust root.

    @app.get("/workroom")
    def workroom_page(request: Request, _=Depends(_require_auth)):
        workroom.ensure_seed()
        benches = workroom.list_benches()
        for b in benches:
            b["last_ago"] = (_ago(max(0.0, (time.time() - b["last_post"]) / 3600))
                             if b.get("last_post") else "")
        q = request.query_params
        slug = q.get("bench") or (benches[0]["slug"] if benches else None)
        b = workroom.bench(slug) if slug else None
        # Newest-first window (owner ask): the newest n posts render in
        # full; older ones collapse to one-line rows (age, kind, source,
        # first line) that expand IN PLACE via ?open=id -- nothing is
        # lost, the page just stops rendering every transcript per visit
        # (the cost that made tile clicks feel slow as benches grew).
        allp = workroom.posts(b["slug"], limit=200) if b else []
        try:
            n = max(5, min(int(q.get("n") or 15), 200))
        except ValueError:
            n = 15
        opens = [int(x) for x in re.findall(r"\d+", q.get("open") or "")]
        newest_first = list(reversed(allp))
        expanded = {p["id"] for p in newest_first[:n]} | set(opens)
        for p in allp:
            p["ago"] = _ago(max(0.0, (time.time() - (p.get("created_at") or 0)) / 3600))
            p["preview"] = (p.get("text") or "").strip().split("\n")[0][:90]
        rows = [p for p in newest_first if p["id"] in expanded]
        older = [p for p in newest_first if p["id"] not in expanded]
        return templates.TemplateResponse(request, "workroom.html", {
            "benches": benches, "bench": b, "posts": rows, "older": older,
            "shown": len(rows), "total": len(allp), "n": n, "opens": opens,
            "count_pending": workroom.count_pending(), "kinds": workroom.KINDS,
            # Mesh P1 (owner, 2026-12-12): the agent-facts review card rides
            # the page that already triages quarantined posts — the owner's
            # calls about remote work all read from one top-of-page place.
            # The verbs stay confirm-gated endpoints (/api/mesh/*).
            "mesh": _mesh_state(evlimit=12),
            "iconinbox": _iconinbox_state(),
            "prefixwatch": health.prefixwatch()})

    @app.get("/api/workroom")
    def api_workroom(_=Depends(_require_auth)):
        workroom.ensure_seed()
        return {"benches": workroom.list_benches(), "count_pending": workroom.count_pending()}

    # ------------------------------------------------- push gate (owner law)
    # "pushes owner-only" made mechanical: the operator presses the button,
    # the browser confirm AND the body's confirm are the approval, and no
    # agent-facing route reaches pushgate. Status is server-rendered; the
    # page's one verb is the POST.

    @app.get("/push")
    def push_page(request: Request, _=Depends(_require_auth)):
        """What would go (ahead list, remote truth), and the gate's verb."""
        return templates.TemplateResponse(request, "push.html",
                                          {"st": pushgate.status()})

    @app.post("/api/push")
    def api_push(body: PushBody, _=Depends(_require_auth)):
        if not body.confirm:
            raise HTTPException(400, {"ok": False,
                                      "why": "confirm required: the push gate moves code only on the operator's word"})
        res = pushgate.push(message=body.message)
        db.event("portal", "push",
                 f"ok={res.get('ok')} head={res.get('head', '')} why={res.get('why', '')}")
        if not res.get("ok"):
            raise HTTPException(422, res)
        return res

    # ------------------------------------------------ mesh.status (P2, read-only)
    # MESH_HARNESS_PLAN P2: mesh.status = read-only aggregation of the
    # mesh's cards. Server-rendered; every lane degrades honestly. The
    # forge-router row also shows WHERE the ONE-token came from (hub vs
    # file) -- the cutover made visible.

    @app.get("/mesh")
    def mesh_page(request: Request, refresh: bool = False,
                  _=Depends(_require_auth)):
        b = meshstatus.bundle(force=refresh)
        b["at_str"] = time.strftime("%H:%M:%S", time.localtime(b.get("at") or 0))
        b["keyaudit"] = llamakey.bundle(force=refresh)
        b["secrets"] = _secrets_bundle()
        return templates.TemplateResponse(request, "mesh.html", {"b": b})

    # ------------------------------------------------ mesh.place (P3, read-only)
    # Service cards (NODE_CONTRACT v0) from every known meshd door, with the
    # owner's placement policy rendered as a named marker, never hidden.

    @app.get("/place")
    def place_page(request: Request, refresh: bool = False,
                   gate: str = "", res: str = "", _=Depends(_require_auth)):
        b = meshplace.bundle(force=refresh)
        b["at_str"] = time.strftime("%H:%M:%S", time.localtime(b.get("at") or 0))
        b["tracked"] = meshllama.tracked()
        g = None
        if gate and "|" in gate:
            try:
                parts = gate.split("|", 5)
                n, op, node, model = parts[:4]
                vram = int(parts[4]) if len(parts) > 4 and parts[4].isdigit() else 2048
                ctx = int(parts[5]) if len(parts) > 5 and parts[5].isdigit() else meshllama.DEFAULT_CTX
                if op in ("offload", "release") and node and model:
                    g = {"nonce": n, "op": op, "node": node, "model": model,
                         "vram_mib": max(0, min(262144, vram)),
                         "ctx": max(512, min(262144, ctx))}
            except ValueError:
                g = None
        # P6: the price of a door, on the page. The view reads the cached
        # snapshot and asks for a fill in the background -- a view never
        # waits on the mesh, and the owner sees the token cost of each
        # announced door (the edge-model budget, visible).
        meshsvc.prices(refresh=True, background=True, nodes=b.get("nodes"))
        return templates.TemplateResponse(
            request, "place.html",
            {"b": b, "gate": g, "res": res,
             "prices": meshsvc.price_map(b.get("nodes"))})

    # mesh.place ACTOR lane (owner GO 2026-11-17): lease-backed VRAM
    # offload of remote router models. Two-phase confirm-gate: this route
    # with phase=gate registers the intended effect and renders it; ONLY
    # the nonce's apply runs a verb. halo is never a target (loopback
    # doors refused in meshllama); admission is the node's ledger.

    @app.post("/place")
    def place_action(request: Request,
                     node: str = Form(...), model: str = Form(...),
                     op: str = Form("offload"), phase: str = Form("gate"),
                     vram_mib: int = Form(0), ctx: int = Form(meshllama.DEFAULT_CTX),
                     nonce: str = Form(""), _=Depends(_require_auth)):
        node, model = node.strip(), model.strip()
        if op not in ("offload", "release") or not node or not model:
            return RedirectResponse("/place", status_code=302)
        if phase == "apply" and nonce:
            v = meshllama.take(nonce)
            if not v or v["node"] != node or v["model"] != model or v["op"] != op:
                return RedirectResponse(
                    "/place?res=gate+expired%3A+re-gate+on+the+page+before+applying",
                    status_code=302)
            try:
                if op == "offload":
                    r = meshllama.offload(node, model, v["vram_mib"], v["ctx"])
                else:
                    r = meshllama.release(node, model)
            except Exception as e:  # noqa: BLE001 -- the flash names the lane's truth
                r = {"ok": False, "state": "error", "reason": f"{type(e).__name__}: {e}"}
            bits = [r.get("state", "?"), r.get("reason", "")[:140],
                    f"lease {r.get('lease_id')}" if r.get("lease_id") else "",
                    f"warm {r['warm_ms']} ms" if r.get("warm_ms") else "",
                    f"{r.get('vram_mib', 0)} MiB" if r.get("vram_mib") else ""]
            return RedirectResponse(
                "/place?res=" + urllib.parse.quote(" | ".join(x for x in bits if x)),
                status_code=302)
        n = meshllama.gate(node, model, op, vram_mib, ctx)
        return RedirectResponse(
            "/place?gate=" + urllib.parse.quote(
                f"{n}|{op}|{node}|{model}|{vram_mib}|{ctx}"),
            status_code=302)

    # ---------------------------------------------------------- /llm gateway (P2)
    # READ-PATH placement proxy: opencode-style clients post here; the
    # portal resolves and ranks across the mesh (meshmatch over the live
    # bundle), forwards to the best router, and fails over ONLY before
    # the first response byte. The gateway never loads, unloads, or
    # reconfigures a router -- mutation stays the owner's lane and the
    # confirm-gated meshd verbs. X-AIPP-Place / X-AIPP-Attempts make the
    # decision visible per request: the policy is data, never hidden.

    def _llm_authorized(request: Request) -> bool:
        auth = request.headers.get("authorization") or ""
        t = meshllm.gateway_token()
        if auth.lower().startswith("bearer ") and hmac.compare_digest(
                auth[7:].strip(), t):
            return True
        cookie = request.cookies.get(cfg.COOKIE_NAME)
        return bool(cookie and cfg.token_valid(_settings(), cookie))

    def _llm_headers(r: dict) -> dict:
        h = {"X-AIPP-Attempts": urllib.parse.quote(
            json.dumps(r.get("attempts") or [], ensure_ascii=True)[:900])}
        if r.get("placed"):
            h["X-AIPP-Place"] = urllib.parse.quote(
                f"{r['placed'].get('node')}/{r['placed'].get('service')}")
        return h

    @app.get("/llm/v1/models")
    def llm_models(request: Request):
        if not _llm_authorized(request):
            raise HTTPException(status_code=401,
                                detail="gateway token or portal session required")
        return {"object": "list", "data": meshllm.models(meshplace.bundle())}

    @app.post("/llm/v1/chat/completions")
    async def llm_chat(request: Request):
        if not _llm_authorized(request):
            raise HTTPException(status_code=401,
                                detail="gateway token or portal session required")
        try:
            body = await request.json()
        except Exception:  # noqa: BLE001 -- a bad body is the client's
            raise HTTPException(status_code=400, detail="json body required")
        bundle = meshplace.bundle()
        tok, _src = meshstatus._token()
        if body.get("stream"):
            status, gen, placed, attempts = meshllm.stream_chat(body, bundle, tok)
            headers = {"X-AIPP-Attempts": urllib.parse.quote(
                json.dumps(attempts, ensure_ascii=True)[:900])}
            if placed:
                headers["X-AIPP-Place"] = urllib.parse.quote(
                    f"{placed['node']}/{placed['service']}")
            if gen is None:
                raise HTTPException(
                    status_code=status or 503,
                    detail={"error": "no mesh candidate answered",
                            "attempts": attempts})
            return StreamingResponse(gen, media_type="text/event-stream",
                                     headers=headers)
        r = meshllm.chat(body, bundle, tok)
        if not r["ok"]:
            raise HTTPException(status_code=r["status"] or 503,
                                detail={"error": "no mesh candidate answered",
                                        "attempts": r["attempts"]})
        return JSONResponse(r["body"], headers=_llm_headers(r))

    @app.get("/api/workroom/bench")
    def api_workroom_bench(request: Request, _=Depends(_require_auth)):
        b = workroom.bench(request.query_params.get("bench") or "")
        if b is None:
            raise HTTPException(status_code=404, detail="no such bench")
        b["posts"] = workroom.posts(b["slug"])
        return b

    @app.post("/api/workroom/post")
    def api_workroom_post(body: WorkroomPostBody, _=Depends(_require_auth)):
        try:
            row = workroom.post(body.bench, body.kind, body.text,
                                author="portal", thread=body.thread)
        except workroom.WorkroomError as e:
            raise HTTPException(status_code=409, detail=str(e))
        return {"ok": True, **row}

    @app.post("/api/workroom/bench")
    def api_workroom_bench_new(body: WorkroomBenchBody, _=Depends(_require_auth)):
        try:
            return {"ok": True, **workroom.seed(body.slug, body.title, body.goal)}
        except workroom.WorkroomError as e:
            raise HTTPException(status_code=409, detail=str(e))

    @app.post("/api/workroom/promote")
    def api_workroom_promote(body: MeshPromoteBody, _=Depends(_require_auth)):
        row = workroom.promote(body.id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"no post {body.id}")
        return {"ok": True, "id": body.id, "status": row["status"]}

    @app.post("/api/workroom/reject")
    def api_workroom_reject(body: WorkroomRejectBody, _=Depends(_require_auth)):
        if not body.confirm:
            raise HTTPException(status_code=409,
                                detail="rejecting a quarantined post needs confirm=true")
        if not workroom.reject(body.id):
            raise HTTPException(status_code=404, detail=f"no post {body.id}")
        return {"ok": True, "id": body.id}

    # --------------------------------------- remote image forge (Settings page)
    # The Windows box's ComfyUI is not a local unit: it has no systemd row and
    # no bind to manage here, so it is a portal setting (remote_forge_url) with
    # a live probe - the same /system_stats call the ComfyUI hero uses, aimed
    # at a peer. Test is POST + confirm because it sends a request from this
    # box to a machine the owner named.
    def _forge_probe(url: str, use_cache: bool = True) -> dict:
        base = portalsettings.validate_remote_forge_url(url)
        if not base.get("ok"):
            return {"ok": False, "url": url, "error": base["error"]}
        url = base["value"]
        global _forge_cache
        if use_cache and _forge_cache[0] == url and time.time() - _forge_cache[1] < _FORGE_TTL:
            return _forge_cache[2]
        try:
            r = httpx.get(f"{url.rstrip('/')}/system_stats", timeout=3.0)
            if r.status_code != 200:
                out = {"ok": False, "url": url,
                       "error": f"HTTP {r.status_code} from /system_stats"}
            else:
                ver = (r.json().get("system") or {}).get("comfyui_version")
                out = {"ok": True, "url": url, "version": ver}
        except Exception as e:  # noqa: BLE001 - the answer is "unreachable", with the reason
            out = {"ok": False, "url": url, "error": f"{type(e).__name__}: {e}"}
        _forge_cache = (url, time.time(), out)
        return out

    @app.get("/api/settings/forge")
    def api_settings_forge(_=Depends(_require_auth)):
        url = portalsettings.get_value("remote_forge_url")
        return {"url": url, "probe": _forge_probe(url)}

    @app.post("/api/settings/forge/test")
    def api_settings_forge_test(body: ForgeTestBody, _=Depends(_require_auth)):
        if not body.confirm:
            raise HTTPException(status_code=409,
                                detail="testing the forge link needs confirm=true")
        out = _forge_probe(body.url, use_cache=False)
        db.event("portal", "forge.test", f"ok={out.get('ok')} url={out.get('url')}")
        return out

    # ------------------------------------------------------ projects (§6.14.1n)
    def _projects_payload(request: Request) -> dict:
        """The inactive-state payload: the registry, the folders the registry does not know, the
        toolchains the init shortlist depends on, and the projects root's own health.

        One function for the page and the endpoint, so the page cannot show a toolchain census that
        differs from the one the plan endpoint answers with.
        """
        facts = projects.serve_facts()
        return {"projects": facts["projects"],
                "served": facts["served"],
                "scan": projects.scan(),
                "toolchains": projects.toolchains(),
                # The host serves opencode's own web app at its root (`opencode serve`
                # ships the browser client). The page hands the operator to the REAL
                # harness — full agentic loop, tool activity, permission prompts, session
                # list — instead of the portal re-implementing it. The password lives in
                # the key file; the page names the file, never the secret.
                "harness_web": _link(request,
                                    serviceconf.port_of("harness",
                                                        harnessctl.DEFAULT_PORT)),
                "harness_key": str(harnessctl.key_path()),
                "steps": {k: {"label": v["label"], "does": v["does"], "needs": v["needs"]}
                          for k, v in projects.INIT_STEPS.items()},
                "order": list(projects.INIT_ORDER),
                # The page's Launch verb, stated by the portal. A page that invented it would keep
                # the row button inert while the endpoint existed, or post to a verb that does not
                # exist while the endpoint was down.
                "launch": projects.launch_facts(),
                "summary": projects.summary()}

    @app.get("/projects")
    def projects_page(request: Request, _=Depends(_require_auth)):
        """Projects (§6.14.1n): the projects root, the registry, the folders the registry has not
        been told about, and the fixed init shortlist.

        This is the page's *inactive* state (the operator's word): projects are chosen, created,
        adopted and forgotten here. The session view is the harness page (§6.14.1m) — that is why
        the row's Launch button is labelled inert rather than shown as a button that does nothing.
        Rendering reads; it creates and writes nothing.
        """
        return templates.TemplateResponse(request, "projects.html", _projects_payload(request))

    @app.get("/api/projects")
    def api_projects(request: Request, _=Depends(_require_auth)):
        """The projects page's data, as an endpoint (D1: every read is also an endpoint)."""
        return _projects_payload(request)

    @app.post("/api/projects/launch")
    def api_projects_launch(body: ProjectLaunchBody, _=Depends(_require_auth)):
        """Launch a session **inside** a project and record the session with the personality it runs
        with (§6.14.1n / queue 33).

        The launch is the call site that knows all three facts at once — the session id the host
        returned, the project folder, and the operator's personality choice. Recorded here, the
        projects page can answer "is this project being served, with what" from the payload on its
        next refresh instead of from the browser's memory of what it clicked (D1).

        Refuses a host that is not answering, and a project outside the registry: a session the
        page cannot list is a fact the answer has to name, not one to drop.
        """
        if not body.confirm:
            raise HTTPException(status_code=409,
                                detail="launching a session starts work on the harness host; confirm first")
        model_ref = None
        if body.model.strip():
            provider, _, mid = body.model.strip().partition("::")
            if not provider or not mid:
                raise HTTPException(status_code=400,
                                    detail="the model is encoded providerID::modelID")
            model_ref = {"providerID": provider, "id": mid}
        try:
            out = harnessctl.launch_project(body.name, personality=body.personality or None,
                                            port=body.port or harnessctl.DEFAULT_PORT,
                                            model=model_ref, agent=body.agent.strip() or None)
        except (harnessctl.HarnessError, projects.ProjectError) as exc:
            db.event("project", "launch-refused", f"name={body.name} {exc}")
            raise HTTPException(status_code=409, detail=str(exc)) from None
        db.event("project", "launch",
                 f"name={out['path']} session={out['session']} "
                 f"personality={out.get('personality') or '-'} recorded={out['recorded']} "
                 f"model={(out.get('model') or {}).get('id') or '-'} agent={out.get('agent') or '-'}")
        return out

    @app.get("/api/projects/session")
    def api_projects_session(name: str, _=Depends(_require_auth)):
        """The **operational state** of one project: the session the portal launched for it, as the
        host is answering right now (§6.14.1v / queue 32).

        Queue 32's shape is 'operational = the session and nothing else', so this is the payload the
        Projects page polls while a session is serving: title, model, busy, turns, the context meter,
        and the transcript. The context meter's denominator is the portal's own fact — the ctx the
        personality's models are served at — read here so the page never invents one.

        A project the registry does not know is a 404 that names it. A project the registry knows and
        that has no session is a 200 that says so: the page's Launch button may have just failed, and
        'this project has no session' is the answer the page has to print. An empty name is a 400 — a
        read of the page's own polling loop with its state not set yet is a caller bug, and answering
        it with one project's facts would let it be answered with *some* project's facts.
        """
        if not str(name).strip():
            raise HTTPException(status_code=400, detail="the session read names a project")
        try:
            limit = projects.serving_context_limit(projects.served_personality_of(name))
        except projects.ProjectError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        return projects.session_view(name, context_limit=limit)

    @app.post("/api/projects/quit")
    def api_projects_quit(body: ProjectQuitBody, _=Depends(_require_auth)):
        """Quit serving a project: drop the portal's claim, leave the session on the host.

        The session, its transcript and its context are the host's — queue 32 is explicit that
        quitting takes the operator *back to the harness page, where the session can be resumed*.
        Deleting the session here would destroy the thing the operator is going there to find. The
        answer names the session id for exactly that reason.
        """
        try:
            out = projects.quit_project(body.name)
        except projects.ProjectError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        db.event("project", "quit", f"name={out['path']} session={out['session'] or '-'}")
        return out

    @app.post("/api/harness/session/prompt")
    def api_harness_session_prompt(body: HarnessPromptBody, _=Depends(_require_auth)):
        """Send the send box's text into the session that serves this project (§6.14.1v).

        The answer is the **host's** answer, at 200, even when the host refused: opencode answers 400
        while a session is compacting, and that sentence is what the operator needs to see in the
        prompt box. Turning it into a 500 would tell the operator the portal broke when the host said
        'not yet'. Only the portal's own refusals — a project it does not know — are statuses.
        """
        try:
            session, path = projects.served_session(body.name)
        except projects.ProjectError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        out = harnessctl.send_prompt(session, body.text, path)
        db.event("project", "prompt",
                 f"name={path} session={session} accepted={out['accepted']} "
                 f"ok={out['ok']} {out['reason']}")
        return out

    def _served_question(name: str) -> tuple[str, str]:
        """The (session, form id) of the question this project's session is holding.

        The page names the *project*; V2 addresses a form by session **and** form id.
        Resolving both halves here keeps the addressing in the portal, which knows them,
        instead of in the browser, which knows only what the last poll showed it.
        """
        try:
            session, path = projects.served_session(name)
        except projects.ProjectError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from None
        try:
            held = harnessctl.pending_questions(session)
        except harnessctl.HarnessError as exc:
            raise HTTPException(status_code=503,
                                detail=f"the host did not answer the question read ({exc})") from None
        for item in held:
            if isinstance(item, dict) and item.get("sessionID") == session and item.get("id"):
                return session, str(item["id"])
        raise HTTPException(status_code=409,
                            detail=f"session {session} is not holding a question to answer")

    @app.post("/api/harness/session/question/reply")
    def api_harness_question_reply(body: HarnessQuestionReplyBody, _=Depends(_require_auth)):
        """Answer the question the project's session is holding (§6.14.1v: 'the question tool as a
        form'). The labels travel in the order the host asked the questions — a reordered answer
        answers a different question than the operator answered."""
        session, form_id = _served_question(body.name)
        try:
            out = harnessctl.answer_question(session, form_id, body.answers)
        except harnessctl.HarnessError as exc:
            raise HTTPException(status_code=503, detail=f"the host refused the answer ({exc})") from None
        db.event("project", "question-answered", f"name={body.name} form={form_id}")
        return out

    @app.post("/api/harness/session/question/reject")
    def api_harness_question_reject(body: HarnessQuestionRejectBody, _=Depends(_require_auth)):
        """Decline the question the project's session is holding — the form's *None of these*."""
        session, form_id = _served_question(body.name)
        try:
            out = harnessctl.reject_question(session, form_id)
        except harnessctl.HarnessError as exc:
            raise HTTPException(status_code=503,
                                detail=f"the host refused the refusal ({exc})") from None
        db.event("project", "question-declined", f"name={body.name} form={form_id}")
        return out

    @app.post("/api/projects/plan")
    def api_projects_plan(body: ProjectPlanBody, _=Depends(_require_auth)):
        """What the ticked boxes would do on **this** box: the steps that will run, and the ones
        refused with the install command. Creates nothing."""
        try:
            return projects.plan_init(body.steps)
        except projects.ProjectError as exc:
            raise HTTPException(409, str(exc)) from None

    def _remote_word(state: dict | None) -> str:
        """One word for the event log: what the remote ended up as."""
        if not state:
            return "none"
        return "pulled" if state.get("pulled") else ("added" if state.get("added") else "failed")

    @app.post("/api/projects")
    def api_projects_create(body: ProjectCreateBody, _=Depends(_require_auth)):
        """Create a project folder under the projects root and run the init shortlist."""
        try:
            out = projects.create(
                body.name, body.steps,
                texts={"readme": body.readme_text, "agents": body.agents_text},
                remote=body.remote, pull_first=body.pull_first,
            )
        except projects.ProjectError as exc:
            db.event("project", "create-refused", str(exc)[:200])
            raise HTTPException(409, str(exc)) from None
        db.event("project", "create",
                 f"name={out['name']} ran={','.join(out['ran']) or '-'} "
                 f"refused={len(out['refused'])} ok={out['ok']} "
                 f"remote={_remote_word(out.get('remote'))}")
        if not out["ok"]:
            # Half a project with the failing step named, and nothing deleted (§6.14.1n).
            raise HTTPException(409, out["warning"])
        return out

    @app.post("/api/projects/adopt")
    def api_projects_adopt(body: ProjectAdoptBody, _=Depends(_require_auth)):
        """Add an existing folder inside the projects root to the registry."""
        try:
            out = projects.adopt(body.path, body.name)
        except projects.ProjectError as exc:
            raise HTTPException(409, str(exc)) from None
        db.event("project", "adopt", f"path={out['path']}")
        return out

    @app.post("/api/projects/forget")
    def api_projects_forget(body: ProjectForgetBody, _=Depends(_require_auth)):
        """Forget a project. The folder on disk is untouched; `confirm` is required."""
        if not body.confirm:
            raise HTTPException(409, "forgetting a project needs confirm: true")
        out = projects.remove(body.path)
        db.event("project", "forget", f"path={out['path']}")
        return out

    # ------------------------------------------------- service controls (B)
    @app.get("/api/services")
    def api_services(_=Depends(_require_auth)):
        """Managed user units and their live state."""
        out = {}
        for key, meta in systemd.MANAGED_UNITS.items():
            st = systemd.unit_state(meta["unit"])
            out[key] = {
                "unit": meta["unit"], "name": meta["name"],
                "state": st.get("ActiveState", "unknown"),
                "sub": st.get("SubState"),
                "controllable": st.get("LoadState", "not-found") != "not-found",
                "confirm": meta.get("confirm"),
            }
        return out

    # ------------------------------------------------- comfyui live hero
    @app.get("/api/comfyui")
    def api_comfyui_live(_=Depends(_require_auth)):
        """Live ComfyUI snapshot for the dashboard hero (mirrors /api/router)."""
        return comfy_snapshot()

    # ------------------------------------------- comfyui (E: service + models)
    @app.post("/api/services/comfyui/ensure")
    def api_comfy_ensure(_=Depends(_require_auth)):
        """Generate the ComfyUI unit + env file + wrapper (idempotent)."""
        res = providers.get_comfyui().ensure_service(
            log=lambda m: print("[ai-portal]", m))
        db.event("portal", "service", "comfyui service files generated")
        return res

    # NOTE on route order: /api/services/{key}/{action} (further down) matches
    # ANY two-segment path under /api/services/, so every specific route here
    # must be registered before it — FastAPI takes the first match, and the
    # generic route's required body turns a shadowed endpoint into a confusing
    # 422. tests/test_routing.py asserts this holds.
    @app.post("/api/services/llamacpp/ensure")
    def api_llama_ensure(_=Depends(_require_auth)):
        """Generate the router's env file + wrapper + unit (idempotent, no
        restart) and verify the wrapper argv without loading a model.

        This is how a hand-written unit is migrated onto the generated pattern:
        install (previous unit file kept in state/rollback/units), then restart
        the router when convenient — the running process keeps its current
        config until then, so this call is always safe.
        """
        res = providers.get_llamacpp().ensure_service(
            log=lambda m: print("[ai-portal]", m))
        db.event("portal", "service",
                 f"llamacpp service files generated (argv ok: {res['verify']['ok']})")
        if not res["verify"]["ok"]:
            raise HTTPException(500, res)
        return res

    @app.get("/api/services/comfyui/config")
    def api_comfy_config(_=Depends(_require_auth)):
        return providers.get_comfyui().config()

    @app.post("/api/services/comfyui/config")
    def api_comfy_set_config(body: ComfyConfigBody, _=Depends(_require_auth)):
        """Validate + persist config, regenerate the env file; restart if the
        service is running so the new args take effect."""
        p = providers.get_comfyui()
        merged = {**p.config(), **body.model_dump(exclude_none=True)}
        try:
            cfg = p.validate_config(merged)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        p.set_config(cfg)
        st = systemd.unit_state(paths.COMFY_UNIT)
        restarted = False
        if st.get("ActiveState") == "active":
            systemd.service_action("comfyui", "restart")
            restarted = True
        db.event("portal", "service", f"comfyui config updated: {cfg}")
        return {"config": cfg, "restarted": restarted}

    @app.get("/api/models/comfyui")
    def api_comfy_models(_=Depends(_require_auth)):
        p = providers.get_comfyui()
        return {"root": str(paths.COMFY_MODELS),
                "categories": p.inventory()}

    @app.post("/api/models/comfyui/download")
    def api_comfy_download(body: ComfyDownloadBody, _=Depends(_require_auth)):
        """Portal-side download into the right models/<category>/ folder —
        the file never touches the browser."""
        p = providers.get_comfyui()
        try:
            dest_dir, dest = p.download_target(body.url, body.category,
                                               body.filename)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        jid = updater.start_job(
            "comfyui-download", body.url,
            lambda log: p.download_file(body.url, dest_dir, dest, log))
        if jid is None:
            raise _busy()
        db.event("portal", "download", f"comfyui {body.url} -> {dest}")
        return {"job": jid, "dest": str(dest)}

    @app.post("/api/models/upload")
    async def api_upload_model(file: UploadFile = File(...),
                               _=Depends(_require_auth)):
        """Upload a model file to staging, then run it through the same
        sniff → place → index pipeline as any other source."""
        # One staging directory per request: the pid keeps two portal processes
        # from sharing a name and the timestamp keeps two requests apart.
        # time_ns() rather than int(time.time() * 1000) — same uniqueness, and no
        # float-to-int conversion that a reader has to reason about.
        dest = (paths.STATE / "downloads" /
                f"upload-{os.getpid()}-{time.time_ns()}")
        # A multipart body carries a client-supplied filename, and writing an
        # arbitrarily large model can fail on a full disk. Neither is the app's
        # fault, and neither should surface as an unhandled 500 — nor leave a
        # partial multi-GB upload behind in state/downloads, which is why the
        # staging directory is removed on every failure path.
        # basename() so a client cannot aim the write outside staging with a
        # path in its filename field (verified: '../../etc/passwd' -> 'passwd').
        name = Path(file.filename or "upload.bin").name
        try:
            dest.mkdir(parents=True, exist_ok=True)
            p = dest / name
            with open(p, "wb") as f:
                shutil.copyfileobj(file.file, f)
        except OSError as e:
            _discard_upload(dest)
            # A full disk is a machine condition and deserves its own status;
            # anything else about the request is the client's to fix.
            code = 507 if e.errno == errno.ENOSPC else 400
            raise HTTPException(status_code=code,
                                detail=f"could not store upload: {e}") from e
        except ValueError as e:
            _discard_upload(dest)
            raise HTTPException(status_code=400,
                                detail=f"invalid upload: {e}") from e
        job_id = updater.start_job(
            "model-add", p.name,
            lambda log: modeladd.add_model(
                modeladd.parse_source(path=str(p)), log=log))
        if job_id is None:
            _discard_upload(dest)
            raise _busy()
        db.event("portal", "model-add", f"upload {p.name}")
        return {"job": job_id, "path": str(p)}

    def _migratable_flags() -> dict:
        """Cache rows the Migrate button may offer (library law in
        modelmigrate). Best-effort: an unreachable router hides the buttons,
        it never breaks the page."""
        try:
            return modelmigrate.migratable()
        except Exception:  # noqa: BLE001
            return {}

    @app.post("/api/models/rescan")
    def api_models_rescan(_=Depends(_require_auth)):
        """Rebuild the model index now, as a job (the indexer's second door;
        the first is tools/modelindex.py). Exclusive: one scan at a time,
        and it queues behind a running migration — a rescan mid-move would
        index a half-stated library."""
        def work(log):
            r = modelindex.rescan()
            log(f"scanned {r['models']} model(s) — {r['library']} library, "
                f"{r['cache']} cache")
            for p in r.get("problems", [])[:20]:
                log(f"! {p.get('kind')}: {p.get('path', '')} {p.get('note', '')}")
            return {"count": r["models"], "problems": len(r.get("problems", []))}

        jid = updater.start_job("model-index", "library+cache", work,
                                exclusive=True)
        if jid is None:
            raise _busy()
        db.event("portal", "model-index", "manual rescan started")
        return {"job": jid}

    @app.post("/api/models/migrate")
    def api_migrate_model(body: MigrateModelBody, _=Depends(_require_auth)):
        """Move one cached quant into the portal library (PORTAL_PLAN
        §6.14.1zk): verified copy first, references rewritten, cache names
        released last. Progress via /api/jobs/{id}. The page only shows the
        button for rows the preflight clears; the route re-checks, because
        the page's view can be minutes old and the router's live list is
        seconds old."""
        mid = str(body.id or "")
        repo, _, tag = mid.rpartition(":")
        if not repo or not tag:
            raise HTTPException(400, "model id should look like org/repo:TAG")
        flags = _migratable_flags()
        f = flags.get(mid)
        if not f or not f.get("ok"):
            raise HTTPException(
                400, f"{mid} is not migratable: "
                     f"{(f or {}).get('reason', 'not in the model index')}")

        def work(log):
            plan = modelmigrate.plan_for(repo, tag)
            r = modelmigrate.apply(plan, log=log)
            return {"dest": r["dest_name"],
                    "refs": r.get("refs", {}).get("rewrote", [])}

        jid = updater.start_job("model-migrate", mid, work)
        if jid is None:
            raise _busy()
        db.event("portal", "model-migrate", f"started {mid} -> {f.get('dir')}")
        return {"job": jid, "dest": f.get("dir")}

    @app.post("/api/models/add")
    def api_add_model(body: AddModelBody, _=Depends(_require_auth)):
        """Portal-side model acquisition: parse the pasted source (HF CLI
        command, repo name, direct URL, local path), fetch it, sniff the
        format and file it in the right store — the file never touches the
        browser. Progress via /api/jobs/{id}."""
        try:
            src = modeladd.parse_source(url=body.url, path=body.path,
                                        hf_cli=body.hf_cli,
                                        hf_repo=body.hf_repo)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        jid = updater.start_job("model-add", src["label"],
                                lambda log: modeladd.add_model(
                                    src, filename=body.filename,
                                    category=body.category,
                                    model_dir=body.model_dir, log=log))
        if jid is None:
            raise _busy()
        db.event("portal", "model-add", src["label"])
        return {"job": jid, "source": src}

    @app.post("/api/models/grab")
    def api_models_grab(body: ModelGrabBody, _=Depends(_require_auth)):
        """The -hf law: one spec (org/model:QUANT) fetches every file the
        model needs — all split parts, the mmproj — then places by type:
        the migration ladder for GGUF, the tensor-key classifier for Comfy
        (repo folder as prior, chain law: one file per category). Progress
        via /api/jobs/{id}; pause/resume/cancel via /api/models/grab/control."""
        try:
            spec = hfgrab.parse_spec(body.spec)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        jid = updater.start_job(hfgrab.GRAB_KIND, spec["label"],
                                lambda log: hfgrab.grab(spec, log))
        if jid is None:
            raise _busy()
        db.event("portal", "model-grab", spec["label"])
        return {"job": jid, "spec": spec}

    @app.post("/api/models/grab/control")
    def api_models_grab_control(body: ModelGrabControlBody,
                                _=Depends(_require_auth)):
        """File-granular controls for the running download: pause stops
        new files, resume continues, cancel abandons — cached parts stay
        and a re-run resumes (the hub cache is the resume machinery)."""
        try:
            cmd = hfgrab.set_command(body.command)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        db.event("portal", "model-grab", f"control: {cmd}")
        return {"command": cmd}

    @app.get("/api/models/quants")
    def api_models_quants(repo: str, _=Depends(_require_auth)):
        """The quant menu of one HF repo (what llama.cpp -hf needs to be
        picked from): tags with sizes and part counts, sidecars/junk gone.
        One hub call per click — the search list itself stays cheap."""
        try:
            siblings = hfgrab._siblings(repo)
        except Exception as e:
            raise HTTPException(404, f"{repo}: {type(e).__name__}: {e}") from None
        return {"repo": repo, "quants": hfgrab.quants_of(siblings)}

    @app.post("/api/models/search")
    def api_search_models(body: SearchModelsBody, _=Depends(_require_auth)):
        """Search Hugging Face models by query, service type, and model type.
        Returns a list of ModelInfo summaries (id, tags, pipeline_tag, downloads, likes)."""
        try:
            import huggingface_hub

            # Build filter parameters based on service type
            filters = []
            if body.service == "llamacpp":
                # GGUF models for llama.cpp
                filters.extend(["gguf", "llama.cpp"])
            elif body.service == "comfyui":
                # safetensors models for ComfyUI
                if body.model_type in ["text-to-image", "image-to-image", "text-to-video"]:
                    filters.extend(["diffusers", "safetensors"])
                else:
                    filters.extend(["transformers", "safetensors"])
            else:
                # Default: both GGUF and safetensors
                pass

            # Search models
            models = huggingface_hub.list_models(
                search=body.query,
                pipeline_tag=body.model_type if body.model_type in [
                    "text-generation", "feature-extraction", "image-to-text",
                    "text-to-image", "image-to-image", "audio-to-text"
                ] else None,
                filter=filters if filters else None,
                limit=body.limit,
                full=True,
            )

            results = []
            for m in models:
                # Check if model has GGUF or safetensors files
                has_gguf = getattr(m, 'gguf', None) is not None
                has_safetensors = getattr(m, 'safetensors', None) is not None

                results.append({
                    "id": m.id,
                    "tags": getattr(m, 'tags', []),
                    "pipeline_tag": getattr(m, 'pipeline_tag', None),
                    "downloads": getattr(m, 'downloads', 0),
                    "likes": getattr(m, 'likes', 0),
                    "has_gguf": has_gguf,
                    "has_safetensors": has_safetensors,
                })

            return {"results": results, "count": len(results)}
        except Exception as e:
            raise HTTPException(500, f"search failed: {str(e)}") from None

    @app.post("/api/services/{key}/{action}")
    def api_service_action(key: str, action: str, body: ServiceActionBody,
                           _=Depends(_require_auth)):
        if action not in ("start", "stop", "restart"):
            raise HTTPException(status_code=404, detail="unknown action")
        if key not in systemd.MANAGED_UNITS:
            raise HTTPException(status_code=404, detail="unknown service")
        if action in ("stop", "restart") and not body.confirm:
            raise HTTPException(status_code=400, detail="confirm required")
        # Stopping a service that an update is mid-way through swapping, or
        # restarting the portal and killing the thread that is building it, are
        # both ways to end up with half-applied state. Wait for the job.
        if action in ("stop", "restart"):
            _refuse_if_busy(updater.DISRUPTIVE)
        res = systemd.service_action(key, action)
        if not res.get("ok"):
            raise HTTPException(status_code=500,
                                detail=res.get("error") or "action failed")
        db.event("portal", "service",
                 f"{action} {key} ({systemd.MANAGED_UNITS[key]['unit']})")
        return res

    # ------------------------------------------------ updates (C: llama.cpp)
    @app.get("/api/updates/llamacpp")
    def api_updates(_=Depends(_require_auth)):
        """Current release, repo head, known releases, and the last job."""
        p = providers.get_llamacpp()
        return p.update_status()

    @app.post("/api/updates/llamacpp/check")
    def api_update_check(_=Depends(_require_auth)):
        """Force a fresh upstream probe: one git fetch, then local counts of
        how far the deployed release is behind master and the latest tag."""
        p = providers.get_llamacpp()
        st = p.remote_state(force=True)
        db.event("portal", "update",
                 f"llamacpp: manual upstream check "
                 f"(behind master {st.get('behind_master')}, "
                 f"release {st.get('latest_release')})")
        return st

    @app.post("/api/updates/llamacpp")
    def api_update(body: UpdateBody, _=Depends(_require_auth)):
        """Start the build→stage→verify→swap→restart pipeline in the
        background; poll /api/jobs/{id} for progress. The click IS the
        confirmation (PORTAL_PLAN §6)."""
        p = providers.get_llamacpp()
        # busy first, validate second: whether the machine can take this at all
        # is the more useful answer, and preflight costs a git probe
        _refuse_if_busy()
        try:
            plan = p.preflight()
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from None
        job_id = updater.start_job("llamacpp", body.target,
                                   lambda log: p.update(
                                       body.target, restart=body.restart,
                                       smoke=body.smoke, dry=body.dry, log=log))
        if job_id is None:
            raise _busy()
        db.event("portal", "update",
                 f"llamacpp: job {job_id} started (target={body.target}, "
                 f"restart={body.restart}, dry={body.dry})")
        return {"job": job_id, "head": plan["head"]}

    @app.post("/api/updates/llamacpp/rollback")
    def api_rollback(body: RollbackBody, _=Depends(_require_auth)):
        if not body.confirm:
            raise HTTPException(status_code=400, detail="confirm required")
        _refuse_if_busy(updater.DISRUPTIVE)
        p = providers.get_llamacpp()
        try:
            res = p.rollback(body.release, log=lambda m: print("[ai-portal]", m))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from None
        except RuntimeError as e:
            raise HTTPException(status_code=500, detail=str(e)) from None
        db.event("portal", "update", f"llamacpp: rollback -> {body.release}")
        return res

    @app.post("/api/updates/llamacpp/delete")
    def api_delete_release(body: RollbackBody, _=Depends(_require_auth)):
        """Delete a stored build that is not the current one. Irreversible: the
        UI confirms with the build's details first, and confirm must be true
        here too (defence in depth, not a formality — see PORTAL_PLAN §6).

        Gated like a rollback: deleting a tree while a job is swapping services
        around is the same class of accident."""
        if not body.confirm:
            raise HTTPException(status_code=400, detail="confirm required")
        _refuse_if_busy(updater.DISRUPTIVE)
        p = providers.get_llamacpp()
        if not hasattr(p, "delete_release"):
            raise HTTPException(status_code=501, detail="not supported for this service")
        try:
            res = p.delete_release(body.release, log=lambda m: print("[ai-portal]", m))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from None
        except RuntimeError as e:
            raise HTTPException(status_code=500, detail=str(e)) from None
        db.event("portal", "update",
                 f"llamacpp: deleted build {body.release} "
                 f"({res.get('freed_bytes', 0) / 1048576:.1f} MiB freed, "
                 f"{res.get('remaining')} remain)")
        return res

    @app.post("/api/updates/llamacpp/purge")
    def api_purge_build(body: RollbackBody, _=Depends(_require_auth)):
        """Delete an **unregistered** build directory: one left on disk by an
        update that died before it recorded anything, so it is in no list and
        `delete build` refuses it by design.

        Separate endpoint rather than a relaxation of `delete`, because its
        authority is different — the registry cannot vouch for these, so the
        provider re-derives safety from disk (name shape, containment, the bin
        farm, running processes) and refuses if any of it is unverifiable.
        """
        if not body.confirm:
            raise HTTPException(status_code=400, detail="confirm required")
        _refuse_if_busy(updater.DISRUPTIVE)
        p = providers.get_llamacpp()
        try:
            res = p.purge_stray(body.release, log=lambda m: print("[ai-portal]", m))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e)) from None
        db.event("portal", "update",
                 f"llamacpp: purged UNREGISTERED build {body.release} "
                 f"({res.get('freed_bytes', 0) / 1048576:.1f} MiB, "
                 f"{res.get('files')} files; record: {res.get('note_dir')})")
        return res

    # ------------------------------------- updates (GPU stack, polkit gate)
    # The GUI App Center model: applying apt runs `pkexec <helper>` and the
    # desktop's polkit agent asks for the admin password. The portal never
    # sees, transports, or stores it. Two validation layers: the route only
    # accepts names the health probe currently reports as GPU-stack pending;
    # deploy/gpu_update/gpu-update-apply (root-owned, installed by
    # tools/gpu_update_gate_install.sh) re-validates the whitelist itself.
    def _gpu_apply_bin() -> str:
        return os.environ.get(
            "AI_PORTAL_GPU_APPLY_BIN", "/usr/local/lib/aiportal/gpu-update-apply")

    @app.get("/api/updates/gpu")
    def api_updates_gpu(_=Depends(_require_auth)):
        a = health.apt()
        return {"available": a.get("available"),
                "gpu_pending": a.get("gpu_pending") or [],
                "kernel_pending": a.get("kernel_pending") or [],
                "lists_age_h": a.get("lists_age_h"),
                "gate_installed": Path(_gpu_apply_bin()).is_file(),
                "job": updater.latest_job("gpuupdate")}

    @app.post("/api/updates/gpu")
    def api_update_gpu(body: GpuUpdateBody, _=Depends(_require_auth)):
        pkgs = body.packages
        allowed = set(health.apt().get("gpu_pending") or [])
        bad = [p for p in pkgs if p not in allowed]
        if not pkgs or bad:
            raise HTTPException(status_code=400,
                                detail=f"not GPU-stack pending: {bad or '(empty)'}")
        if not Path(_gpu_apply_bin()).is_file():
            raise HTTPException(
                status_code=409,
                detail="gate not installed: sudo bash tools/gpu_update_gate_install.sh")
        _refuse_if_busy()

        def run(log):
            log(f"$ pkexec {_gpu_apply_bin()} {' '.join(pkgs)}")
            log("(admin password prompt on the desktop — polkit is the gate)")
            p = subprocess.run(["pkexec", _gpu_apply_bin(), *pkgs],
                               capture_output=True, text=True, timeout=3600)
            for line in ((p.stdout or "") + (p.stderr or "")).splitlines():
                log(line)
            if p.returncode != 0:
                raise RuntimeError(f"gpu-update-apply failed (rc={p.returncode})")
            health.reset_cache()  # re-probe: HIP probe, reboot-pending, rebuild offer
            return {"status": "applied", "packages": pkgs}

        job_id = updater.start_job("gpuupdate", " ".join(pkgs), run)
        if job_id is None:
            raise _busy()
        db.event("portal", "update", f"gpu-stack: apt apply via polkit gate: {', '.join(pkgs)}")
        return {"job": job_id}

    # --------------------------------------------- updates (E: ComfyUI)
    @app.get("/api/updates/comfyui")
    def api_comfy_updates(_=Depends(_require_auth)):
        """Installed commit, upstream distance, recent commits, last job."""
        p = providers.get_comfyui()
        return p.update_status()

    @app.post("/api/updates/comfyui/check")
    def api_comfy_update_check(_=Depends(_require_auth)):
        """Force a fresh ``git fetch`` and re-count commits behind master."""
        p = providers.get_comfyui()
        st = p.remote_state(force=True)
        db.event("portal", "update",
                 f"comfyui: manual upstream check "
                 f"(behind master {st.get('behind')})")
        return st

    @app.post("/api/updates/comfyui")
    def api_comfy_update(body: ComfyUpdateBody, _=Depends(_require_auth)):
        """git pull --ff-only + venv requirements sync + restart, in the
        background; poll /api/jobs/{id} for progress."""
        p = providers.get_comfyui()
        if not (paths.COMFY_REPO / ".git").exists():
            raise HTTPException(status_code=400,
                                detail="ComfyUI repo not found")
        job_id = updater.start_job(
            "comfyui", "master" + (" (+upgrade)" if body.upgrade else ""),
            lambda log: p.update(restart=body.restart, upgrade=body.upgrade,
                                 log=log))
        if job_id is None:
            raise _busy()
        db.event("portal", "update",
                 f"comfyui: job {job_id} started (restart={body.restart}, "
                 f"upgrade={body.upgrade})")
        return {"job": job_id}

    @app.post("/api/updates/comfyui/rollback")
    def api_comfy_rollback(body: ComfyRollbackBody, _=Depends(_require_auth)):
        if not body.confirm:
            raise HTTPException(status_code=400, detail="confirm required")
        _refuse_if_busy(updater.DISRUPTIVE)
        p = providers.get_comfyui()
        try:
            res = p.rollback(body.commit,
                             log=lambda m: print("[ai-portal]", m))
        except RuntimeError as e:
            raise HTTPException(status_code=500, detail=str(e)) from None
        db.event("portal", "update", f"comfyui: rollback -> {body.commit[:12]}")
        return res

    # declared before /api/jobs/{job_id}: "active" is not an int
    @app.get("/api/jobs/active")
    def api_jobs_active(_=Depends(_require_auth)):
        """What is running right now, for the status bar on every page.

        One SQL query, no provider probes: the bar polls this continuously, and a
        job that finished while you were on another page still has to reach you.
        """
        return updater.payload()

    @app.get("/api/jobs/{job_id}")
    def api_job(job_id: int, _=Depends(_require_auth)):
        """Live progress for a background update job (status + log tail)."""
        j = updater.job(job_id)
        if j is None:
            raise HTTPException(status_code=404, detail="no such job")
        return j

    # ---------------------------------------- shared service environment
    @app.get("/api/service-env")
    def api_service_env(_=Depends(_require_auth)):
        """Read the shared runtime env file (~/ai/config/ai-env.env)."""
        return {"env": serviceenv.read_env(), "path": str(paths.AI_ENV_FILE)}

    @app.put("/api/service-env")
    def api_service_env_set(body: dict, _=Depends(_require_auth)):
        """Update one or more variables in the shared env file.

        Body: {"LD_LIBRARY_PATH": "/opt/rocm/core-10.0/lib", ...}
        Does NOT auto-restart services — caller must restart each unit.
        """
        if not body:
            raise HTTPException(status_code=400, detail="empty body")
        env = serviceenv.read_env()
        for k, v in body.items():
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", k):
                raise HTTPException(status_code=400, detail=f"invalid key: {k}")
            env[k] = str(v)
        serviceenv.write_env(env)
        db.event("portal", "config", f"service-env updated: {list(body.keys())}")
        return {"ok": True, "env": env}

    @app.get("/api/settings/services")
    def api_settings_services(request: Request, _=Depends(_require_auth)):
        """Per-service host/port (current values from the env files) plus the
        shared runtime environment — data for the Settings page."""
        svcs = serviceconf.service_ports()
        for v in svcs.values():
            # The address THIS browser can reach for this service (the portal's
            # own jump-off link rule; ports of 0 mean "not listening").
            v["this_host_url"] = (_link(request, v["port"])
                                  if v.get("port") else None)
        return {"services": svcs,
                "shared_env": serviceenv.read_env()}

    @app.get("/api/settings/services/{service}/validate")
    def api_settings_validate(service: str, port: int, _=Depends(_require_auth)):
        """Validate a candidate port for ``service`` without persisting it."""
        if service not in serviceconf.SERVICE_CONF:
            raise HTTPException(404, f"unknown service {service!r}")
        return serviceconf.validate_port(port, service)

    @app.post("/api/settings/services/{service}")
    def api_settings_set_service(service: str, body: dict,
                                 _=Depends(_require_auth)):
        """Validate + persist a host/port change for one service.

        Body: ``{"port": 8081, "external": true}`` (either field optional).
        Does NOT restart the unit — the Settings page shows a restart button
        so the new values take effect when the user is ready.
        """
        if service not in serviceconf.SERVICE_CONF:
            raise HTTPException(404, f"unknown service {service!r}")
        res = serviceconf.set_service_port(service, port=body.get("port"),
                                           external=body.get("external"))
        if not res.get("ok"):
            raise HTTPException(422, {"ok": False, "errors": res["errors"],
                                      "warnings": res["warnings"]})
        db.event("portal", "config",
                 f"service {service}: host={res['host']} port={res['port']} "
                 f"external={res['external']}")
        return res

    # ------------------------------------------- opencode harness updates
    # The Projects page runs sessions on `opencode serve`; this tab is how the
    # operator keeps that host current. Three versions, three facts (measured
    # Oct-25): the RUNNING host (the service keeps the binary it started with),
    # the DISK binary (the CLI self-updates under it), and the LATEST v2 tag
    # (GitHub releases/latest is the v1 line — tags are the v2 channel).
    @app.get("/api/updates/opencode")
    def api_updates_opencode(refresh: bool = False, _=Depends(_require_auth)):
        """The read-only update state: versions, plugins, and what each verb
        would do. Cached an hour; ?refresh=1 re-reads GitHub + npm."""
        return harnessupd.check(refresh=refresh)

    @app.post("/api/updates/opencode/upgrade")
    def api_update_opencode(body: OpencodeUpdateBody, _=Depends(_require_auth)):
        """Run opencode's own updater (`opencode upgrade`) on the harness binary.

        Official channel, user-level (no root), and it does NOT touch the running
        service: the host keeps its version until restarted — which is the next
        verb, and the tab says so. The harness is not the router: no model work
        is interrupted mid-download, and sessions live in the store.
        """
        if not body.confirm:
            raise HTTPException(409, {"ok": False,
                                      "errors": ["the upgrade replaces the binary the "
                                                 "harness starts next — send confirm=true"]})
        binp = harnessctl.harness_bin()
        if not binp.exists():
            raise HTTPException(409, {"ok": False,
                                      "errors": [f"no harness binary at {binp}"]})
        try:
            p = subprocess.run([str(binp), "upgrade"], capture_output=True,
                               text=True, timeout=600)
        except subprocess.TimeoutExpired:
            db.event("harness", "upgrade", "timeout after 600s")
            raise HTTPException(504, {"ok": False,
                                      "errors": ["the upgrade did not finish in 600s; "
                                                 "the binary on disk is unchanged"]}) from None
        tail = ((p.stdout or "") + (p.stderr or "")).strip().splitlines()[-8:]
        ok = p.returncode == 0
        db.event("harness", "upgrade", f"rc={p.returncode} {'ok' if ok else (tail[-1] if tail else '')}")
        if not ok:
            raise HTTPException(502, {"ok": False, "errors": tail or [f"rc={p.returncode}"]})
        harnessupd._CACHE.update(at=0.0, data=None)   # the disk moved: re-read next look
        return {"ok": True, "tail": tail, "restart_needed": True}

    @app.post("/api/updates/opencode/restart")
    def api_restart_opencode(body: OpencodeUpdateBody, _=Depends(_require_auth)):
        """Restart the harness host: it picks up the on-disk binary and the
        seeded config. Running turns end; sessions, transcripts and context are
        the store's and resume (the unit being a service is what this is for)."""
        if not body.confirm:
            raise HTTPException(409, {"ok": False,
                                      "errors": ["a restart ends the turn running right now — "
                                                 "send confirm=true"]})
        act = systemd.service_action("harness", "restart")
        harnessupd._CACHE.update(at=0.0, data=None)
        db.event("harness", "restart",
                 f"{'ok' if act.get('ok') else act.get('error')}")
        if not act.get("ok"):
            raise HTTPException(502, act)
        return act

    @app.post("/api/updates/opencode/plugins")
    def api_update_opencode_plugins(body: OpencodeUpdateBody,
                                    _=Depends(_require_auth)):
        """Pin every plugin that has an update to its npm latest, then re-seed
        and restart the host so the new pins load. Pinned-by-construction: the
        seed refuses unpinned specs, so 'update' is a pin move, never a
        floating 'latest'.
        """
        if not body.confirm:
            raise HTTPException(409, {"ok": False,
                                      "errors": ["updating plugins re-seeds and restarts "
                                                 "the host — send confirm=true"]})
        state = harnessupd.check(refresh=True)
        specs = harnessctl.plugin_specs()
        moved, refused = [], []
        for row in state["plugins"]:
            if not row["update_available"] or not row["latest"]:
                continue
            spec = f"{row['name']}@{row['latest']}"
            moved.append(spec)
            specs = [spec if s.split("@")[0] == row["name"] else s for s in specs]
        if not moved:
            return {"ok": True, "changed": False, "specs": specs,
                    "note": "every plugin is at its latest"}
        port = serviceconf.port_of("harness", harnessctl.DEFAULT_PORT)
        db.set_setting("harness_plugins", specs)
        try:
            # seed reads the same setting, so sync writes the moved pins into
            # the config home and restarts the host that will load them.
            out = harnessctl.sync(port=port, log=lambda *_: None)
        except harnessctl.HarnessError as e:
            # The pins are written and the seed reads them: the next host start
            # applies them. Say exactly that, rather than claiming they loaded.
            db.event("harness", "plugins", f"pins written, restart refused: {e}")
            raise HTTPException(503, {"ok": False, "specs": specs,
                                      "errors": [f"pins updated to {', '.join(moved)}; "
                                                 f"the host restart failed: {e}"]}) from None
        harnessupd._CACHE.update(at=0.0, data=None)
        db.event("harness", "plugins", f"pins -> {', '.join(moved)}; restarted ok")
        return {"ok": True, "changed": True, "specs": specs, "moved": moved,
                "status": out}

    # ------------------------------------------- network exposure (LAN access)
    @app.get("/api/network")
    def api_network(_=Depends(_require_auth)):
        """Everything the Settings page needs to answer "can other machines
        reach this service?": interfaces, firewall state, per-service bind +
        live reachability probes, and the router's auth status."""
        return {
            "interfaces": network.interfaces(),
            "primary_lan": network.primary_lan(),
            "lan_network": network.lan_network(),
            "firewall": network.firewall_status(),
            "services": _exposure(),
            "router_auth": llamakey.status(),
            "modes": list(network.MODES),
        }

    def _exposure(service: str | None = None) -> dict:
        """The bind report, joined with the authentication report.

        These two facts live in different places and drift apart: the env file says `0.0.0.0`, the
        router key file may have been revoked since. Reported separately, an open port reads as
        "reachable" and the missing key reads as a pill somewhere else on the page.
        """
        report = serviceconf.exposure(service)
        for key in ([service] if service else list(report)):
            entry = report.get(key)
            if entry is not None:
                entry["auth"] = serviceconf.auth_state(
                    key, key_configured=(llamakey.configured()
                                         if key == "llamacpp"
                                         else harnessctl.key_present()
                                         if key == "harness" else None))
        return report

    @app.get("/api/exposure")
    def api_exposure(service: str | None = None, _=Depends(_require_auth)):
        """Bind + reachability + auth report (one service or all three)."""
        if service and service not in serviceconf.SERVICE_CONF:
            raise HTTPException(404, f"unknown service {service!r}")
        return _exposure(service)

    @app.post("/api/settings/services/{service}/bind")
    def api_settings_bind(service: str, body: BindBody,
                          _=Depends(_require_auth)):
        """Persist how a service binds to the network — loopback, one LAN
        interface, or all interfaces — and optionally restart the unit.

        Restarting is opt-in and, for the router, needs ``confirm``: restarting
        it drops every agent session riding it (PORTAL_PLAN §4.3).
        """
        if service not in serviceconf.SERVICE_CONF:
            raise HTTPException(404, f"unknown service {service!r}")
        mode = body.bind
        if mode is None and body.external is not None:
            mode = "all" if body.external else "loopback"
        if mode is None:
            raise HTTPException(400, {"ok": False,
                                      "errors": ["bind is required "
                                                 f"({'|'.join(network.MODES)})"]})
        try:
            res = serviceconf.set_bind(service, mode, body.address)
        except ValueError as e:
            raise HTTPException(400, {"ok": False, "errors": [str(e)]}) from None
        if not res.get("ok"):
            raise HTTPException(422, res)
        db.event("portal", "network",
                 f"service {service}: bind {res['previous']} -> {res['host']} "
                 f"({res['mode']})")
        if body.restart:
            _gates = {
                "llamacpp": ("restarting the llama.cpp router drops every agent "
                             "session riding it — send confirm=true"),
                "harness": ("restarting the harness host ends the turn a session is "
                            "running right now (sessions/transcripts persist in the "
                            "store) — send confirm=true"),
            }
            if service in _gates and not body.confirm:
                raise HTTPException(400, {"ok": False, "errors": [_gates[service]]})
            act = systemd.service_action(service, "restart")
            res["restart"] = act
            db.event("portal", "network",
                     f"restart {service} to apply bind {res['host']}: "
                     f"{'ok' if act.get('ok') else act.get('error')}")
        return res

    # ------------------------------------------- llama.cpp router API key
    @app.get("/api/settings/llamacpp/apikey")
    def api_router_key_status(request: Request, _=Depends(_require_auth)):
        """Router auth state: configured (launch env), enforced (live probe),
        and the key itself — this console is single-operator, so the value is
        returned rather than masked; the endpoint is behind the app password."""
        st = llamakey.status()
        st["key"] = llamakey.reveal() if st["configured"] else None
        if st["configured"]:
            base = serviceconf.base_url("llamacpp", 8080)
            st["web_ui_url"] = llamakey.web_ui_url(base)
            # ...and the same URL spelled the way THIS client can reach it.
            st["web_ui_url"] = st["web_ui_url"].replace(
                "//127.0.0.1:", f"//{request.url.hostname or '127.0.0.1'}:")
        return st

    @app.post("/api/settings/llamacpp/apikey")
    def api_router_key(body: ApiKeyBody, _=Depends(_require_auth)):
        """generate | rotate | revoke the shared router key (launch env only —
        applying it means restarting the router, which needs a confirm)."""
        action = (body.action or "generate").lower()
        if action == "generate":
            res = llamakey.generate(force=False)
        elif action == "rotate":
            res = llamakey.generate(force=True)
        elif action == "revoke":
            res = llamakey.revoke()
        else:
            raise HTTPException(400, f"unknown action {action!r} "
                                     "(generate|rotate|revoke)")
        db.event("portal", "config",
                 f"llamacpp api-key: {action} "
                 f"({'created' if res.get('created') else 'unchanged'})")
        return res

    # ---------------------------------------- huggingface CLI + library
    def _hf_cli_venv() -> Path | None:
        """The dedicated venv the ``hf`` CLI lives in (shebang of ~/.local/bin/hf)."""
        hf_bin = paths.HOME / ".local" / "bin" / "hf"
        if not hf_bin.exists():
            return None
        try:
            shebang = hf_bin.read_text().splitlines()[0].lstrip("#!")
            vpy = Path(shebang.strip())
            return vpy.parent.parent  # <venv>/bin/python -> <venv>
        except Exception:  # noqa: BLE001
            return None

    def _pypi_latest(name: str) -> tuple[str | None, bool]:
        """(latest_version, stale). Offline -> (None, True)."""
        try:
            r = httpx.get(f"https://pypi.org/pypi/{name}/json", timeout=8)
            r.raise_for_status()
            return r.json().get("info", {}).get("version"), False
        except Exception:  # noqa: BLE001
            return None, True

    def _ver_tuple(v: str | None) -> tuple:
        """Version string as a comparable tuple; non-numeric segments sort as 0.

        `int()` is guarded by `isdigit()`, which admits only pure-digit strings —
        so this cannot raise, and the guard is what makes that true rather than
        an accident of the inputs seen so far.
        """
        if not v:
            return ()
        out = []
        for part in re.split(r"[.+-]", v):
            # pi-lens-ignore: unchecked-throwing-call-python
            out.append(int(part) if part.isdigit() else 0)
        return tuple(out)

    @app.get("/api/hf/status")
    def api_hf_status(force: bool = False, _=Depends(_require_auth)):
        """Versions of the hf CLI, the hub library (portal venv + OS python),
        cache stats, and whether PyPI has a newer huggingface-cli."""
        p = providers.get_huggingface()
        st = p.status()
        detail = st.detail or {}

        cli_version: str | None = None
        venv = _hf_cli_venv()
        if venv and (venv / "bin" / "python").exists():
            try:
                out = subprocess.run(
                    [str(venv / "bin" / "python"), "-c",
                     "import importlib.metadata as m; "
                     "print(m.version('huggingface_hub'))"],
                    capture_output=True, text=True, timeout=20)
                cli_version = out.stdout.strip() or None
            except Exception:
                cli_version = None  # no hf CLI, or it will not answer: that is the finding

        os_hub: str | None = None
        try:
            out = subprocess.run(
                ["/usr/bin/python3", "-c",
                 "import huggingface_hub; print(huggingface_hub.__version__)"],
                capture_output=True, text=True, timeout=20)
            os_hub = out.stdout.strip() or None
        except Exception:
            os_hub = None  # system python has no huggingface_hub: that is the finding

        # the `hf` CLI ships inside huggingface_hub; that's what we compare
        latest, stale = _pypi_latest("huggingface_hub")
        update_available = bool(
            cli_version and latest and _ver_tuple(latest) > _ver_tuple(cli_version))

        return {
            "cli_path": str(paths.HOME / ".local" / "bin" / "hf"),
            "cli_venv": str(venv) if venv else None,
            "cli_version": cli_version,
            "hub_portal": getattr(sys.modules.get("huggingface_hub", None), "__version__", None),
            "hub_os": os_hub,
            "python_portal": sys.version.split()[0],
            "cache": detail.get("cache"),
            "cache_size": detail.get("cache_size"),
            "repos": detail.get("repos", []),
            "pypi_latest": latest,
            "stale": stale,
            "update_available": update_available,
        }

    @app.post("/api/updates/hf")
    def api_hf_update(_=Depends(_require_auth)):
        """Upgrade huggingface-cli in its dedicated venv (background job)."""
        venv = _hf_cli_venv()
        if not venv or not (venv / "bin" / "python").exists():
            raise HTTPException(status_code=400,
                                detail="hf CLI venv not found (~/.hf-cli/venv)")

        def run(log):
            log(f"upgrading huggingface_hub (hf CLI) in {venv}")
            out = subprocess.run(
                [str(venv / "bin" / "python"), "-m", "pip", "install",
                 "--upgrade", "huggingface_hub"],
                capture_output=True, text=True, timeout=600)
            for ln in (out.stdout or "").splitlines()[-25:]:
                log(ln)
            if out.returncode != 0:
                raise RuntimeError("pip upgrade failed:\n" +
                                   (out.stderr or "")[-800:])
            v = subprocess.run(
                [str(venv / "bin" / "python"), "-c",
                 "import importlib.metadata as m; "
                 "print(m.version('huggingface_hub'))"],
                capture_output=True, text=True, timeout=20)
            log("done: huggingface_hub " + (v.stdout.strip() or "upgraded"))
            return "huggingface_hub upgraded"

        job_id = updater.start_job("huggingface", "upgrade-hf-cli", run)
        if job_id is None:
            raise _busy()
        db.event("portal", "update", f"huggingface: job {job_id} started")
        return {"job": job_id}

    # ---------------------------------------- GPU / ROCm / SDK probes
    @app.get("/api/gpu")
    def api_gpu(_=Depends(_require_auth)):
        """Read-only probe of the AMD stack: ROCm core version under
        /opt/rocm, amdgpu/amdrocm package counts, Vulkan build SDK.
        OS-managed (amdgpu-install) — reported, not updated here."""
        rocm = Path("/opt/rocm")
        cores = []
        if rocm.is_dir():
            for d in sorted(rocm.glob("core-*")):
                cores.append(d.name.replace("core-", ""))
        pkg_counts = {}
        for pat in ("amdgpu*", "amdrocm*"):
            try:
                out = subprocess.run(["dpkg-query", "-W", pat],
                                     capture_output=True, text=True, timeout=15)
                pkg_counts[pat] = len([line for line in out.stdout.splitlines() if line.strip()])
            except Exception:  # noqa: BLE001
                pkg_counts[pat] = None
        return {
            "rocm_version": cores[-1] if cores else None,
            "rocm_cores": cores,
            "rocm_packages": pkg_counts,
            "vulkan_sdk": str(paths.VULKAN_SDK).replace(str(paths.HOME), "~"),
            "radv_driver": "system (mesa amdgpu/radv via Ubuntu + ROCm)",
        }

    return app


app = create_app()


def run() -> None:
    """Console entrypoint (pyproject [project.scripts] ai-portal)."""
    import uvicorn
    s = _settings()
    uvicorn.run("app.main:app", host=s.host, port=s.port, log_level="info")


if __name__ == "__main__":
    # Run from the repo root:  python -m app.main
    # (Not `python app/main.py` — that has no package context for relative imports.)
    run()
