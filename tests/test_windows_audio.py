"""The audio forge project (mesh/nodes/windows-audio) ships to a box we do not
control, next to the image kit, and its door is what the portal drives over
HTTP. The laws pinned here are the ones this node paid for in renders (the
law record is AUDIO_FORGE.md, which ships in the kit):

  * the image kit's shell law applies verbatim (PS 5.1, pure ASCII, the
    Language.Parser preflight) - the folder's .ps1 files ride the same law;
  * the unit of work is a WAV contract (48 kHz / PCM_16 / mono, stereo loops,
    -0.9 dBFS ceiling) plus a per-kind LUFS ladder, and a row's spec - not a
    workflow JSON - is the contract unit, because the graph is built in code;
  * an op prints measured before/after through kit.compare, and an op that
    cannot show its own improvement does not ship;
  * an op that measures its own work must hand the report to the CALLER:
    a refusal that never leaves the process cannot be acted on by the model
    that chooses next;
  * caps are honesty caps (a length ask that the asset cannot gain lands
    SHORT and reports the gap), and a join must never add (equal GAIN, not
    equal power: measured +0.85 dBFS on a file whose ceiling is -0.90);
  * the door has no auth, so the firewall rule is the gate, and an op param
    that names a path is sandboxed like `path`;
  * the mesh registry row (C:/forge/etc/services.json) is the node's
    advertisement surface - meshd publishes it, cards are the open half.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

KIT = Path(__file__).resolve().parents[1] / "mesh" / "nodes" / "windows-audio"

# PS7-only syntax that Windows PowerShell 5.1 cannot parse - the same three
# run-failure lessons as the image kit (see test_windows_forge.py).
PS7_ONLY = [
    re.compile(r"\)\s*\?|\]\s*\?|\w\s*\?\s*[^:\s]", re.MULTILINE),  # 'a ? b : c'
    re.compile(r"\?\?"),                                             # null-coalescing
    re.compile(r"-\?|\$\{[^}]*\?\}"),                                # ternary in interpolation
]

SECRET = re.compile(r"Bearer\s+(?!PASTE-TOKEN)[A-Za-z0-9_\-\.]{20,}"
                    r"|password[\"']?\s*[:=]\s*[\"']?[A-Za-z0-9][^\s\"']{11,}")

REQUIRED = [
    "README.md", "AUDIO_FORGE.md", "parse_check.ps1",
    "audio_files.json", "audio_mcp.json", "requirements-audio.txt",
    "install_audio_forge.ps1",
    "start_audio_mcp.ps1", "restart_audio_mcp.ps1", "register_audio_mcp_autostart.ps1",
    "firewall_audio_mcp.ps1", "verify_audio.ps1",
    "tools/audio_mcp.py", "tools/audio_smoke.ps1", "tools/fetch_models.ps1",
    "audio/kit.py", "audio/gm_set.py", "audio/gm_ab.py", "audio/gm_ab.json",
    "audio/gm_sfx.json", "audio/gm_replay.py", "audio/characterize.py",
    "audio/accepted_corpus.json", "audio/ops_character.json",
    "audio/verify_dsp.py", "audio/verify_door.py", "audio/verify_edit.py",
    "audio/README.md",
    # P1 voice lanes (the audition-gated factory): the manifest and the three
    # lane drivers ship with the kit - a box that installs the SFX forge
    # receives the voice lanes as part of the same project space.
    "voice_files.json",
    "audio/voice_synth.py", "audio/voice_audition.py", "audio/voice_fetch.py",
]


def scripts():
    return sorted(KIT.rglob("*.ps1"))


def test_the_kit_ships_every_part_of_the_forge():
    """A folder copy must be enough to bring the forge up: door, op kit,
    spec, inventories, the three python suites, the PS glue, the law record.
    A file that exists only on the node is a kit that cannot be re-deployed."""
    missing = [rel for rel in REQUIRED if not (KIT / rel).is_file()]
    assert not missing, f"the audio kit is missing: {missing}"


def test_the_kit_is_pure_ascii_and_5_1_safe():
    """Same law as the image kit: 5.1 reads scripts as ANSI, so a UTF-8
    em-dash arrives as mojibake, breaks quoting and cascades into parse
    errors; and the target shell has no ternary and no '??'. Applies to every
    .ps1 in the project folder, same law as the image kit's scripts."""
    assert scripts(), "the kit has no .ps1 files"
    for ps1 in scripts():
        data = ps1.read_bytes()
        assert not data.startswith(b"\xef\xbb\xbf"), f"{ps1.name}: BOM is not plain bytes"
        bad = [i for i, b in enumerate(data) if b > 127]
        assert not bad, f"{ps1.name}: {len(bad)} non-ASCII byte(s) at {bad[:5]}"
        text = ps1.read_text()
        for pat in PS7_ONLY:
            m = pat.search(text)
            assert not m, f"{ps1.name}: PS7-only construct {m.group(0)!r}"


def test_the_parse_preflight_ships_and_the_readme_runs_it_first():
    """The owner runs parse_check.ps1 before anything touches the disk.
    Parser type pinned by name: Language.Parser::ParseInput (the legacy
    PSParser class has only Tokenize)."""
    pc = KIT / "parse_check.ps1"
    assert pc.is_file()
    text = pc.read_text()
    assert "Language.Parser]::ParseInput" in text
    assert "PSParser]::ParseInput" not in text
    assert "Get-ChildItem" in text and "*.ps1" in text
    assert re.search(r"exit\s+1", text), "parse failures must reach a nonzero exit"
    readme = (KIT / "README.md").read_text()
    assert "parse_check.ps1" in readme, "the steps must run the preflight first"


def test_the_wav_contract_and_the_loudness_ladder_are_pinned():
    """The contract is the forge's own definition of a shippable asset:
    48 kHz PCM_16, mono one-shots / stereo loops, a -0.9 dBFS ceiling and a
    per-kind LUFS ladder with a 1.5 dB tolerance. A kind with no rung is a
    kind the mixer cannot deliver, so the nine kinds are pinned by name."""
    spec = json.loads((KIT / "audio" / "gm_sfx.json").read_text(encoding="utf-8"))
    c = spec["contract"]
    assert int(c["samplerate"]) == 48000
    assert c["subtype"] == "PCM_16", "16-bit PCM is what Godot imports directly"
    assert int(c["channels_one_shot"]) == 1 and int(c["channels_loop"]) == 2
    d = spec["defaults"]
    assert float(d["peak_max_dbfs"]) == -0.9
    assert float(d["lufs_tol_db"]) == 1.5
    ladder = d["lufs_by_kind"]
    kinds = ("step", "rustle", "combat", "spell", "loot", "die", "shout", "stairs", "ambient")
    assert set(kinds) <= set(ladder), f"the ladder lost kinds: {set(kinds) - set(ladder)}"
    assert ladder["combat"] == -15.0 and ladder["shout"] == -15.0
    assert ladder["spell"] == -16.0 and ladder["die"] == -16.0
    assert ladder["step"] == -17.0 and ladder["loot"] == -18.0
    assert ladder["stairs"] == -19.0 and ladder["rustle"] == -21.0
    assert ladder["ambient"] == -22.0, "the bed is the quietest rung by law"


def test_the_model_inventory_follows_the_forge_schema():
    """One inventory law covers every forge: public repos, a typed folder (or
    a dest), sizes read from the HF tree API, and nothing deleted. The P1
    voice rows are isolated-venv engines, so they must NOT be in a fetched
    section (MOSS pins numpy 1.26; the forge venv is numpy 2.5 / py3.13)."""
    inv = json.loads((KIT / "audio_files.json").read_text(encoding="utf-8"))
    assert "audio_hf" in inv and "audio_hf_extra" in inv
    assert "audio_p1_isolated" in inv, "the isolated-venv lane is declared, not implied"
    for section in ("audio_hf", "audio_hf_extra"):
        for row in inv[section]:
            assert row.get("repo") and row.get("file"), f"{section}: row lost repo/file"
            assert row.get("size_gb"), f"{section}: {row.get('file')} lost its measured size"
            typed = ("checkpoints/", "text_encoders/", "vae/", "loras/",
                     "diffusion_models/", "audio_encoders/", "clip/")
            assert any(t in row["file"] for t in typed) or row.get("dest"), (
                f"{section}: {row['file']} is not in a typed folder and has no dest "
                "- ComfyUI lists models only inside typed folders")
    fetched = {r["file"] for s in ("audio_hf", "audio_hf_extra") for r in inv[s]}
    isolated = {r.get("file", "?") for r in inv["audio_p1_isolated"]}
    assert not (fetched & isolated), f"an isolated-venv engine is in a fetched section: {isolated}"


def test_the_door_is_one_process_three_routes_no_auth():
    """The door is stdlib http.server (the app_not_script law: a real app, not
    a loop in PowerShell), answers GET /health (the status page), POST /mcp
    (JSON-RPC) and GET /files/<name>, holds a RENDER_LOCK for GPU work, yields
    to a mesh lease, and carries NO authentication: the firewall rule scopes
    the port to the portal IP, and that rule is the whole gate. An op param
    that names a path (inpaint mode 'take' reads a sibling) goes through the
    same sandbox as `path`."""
    text = (KIT / "tools" / "audio_mcp.py").read_text(encoding="utf-8")
    assert "http.server" in text, "the door is a real app on the stdlib server"
    assert "/health" in text and "/mcp" in text and "/files" in text
    assert "RENDER_LOCK" in text, "one GPU: renders serialize"
    assert "mesh_leases.json" in text, "a committed lease must stop GPU work at once"
    assert "_resolve_op_params" in text, "an op path param must be sandboxed like path"
    assert re.search(r"def tool_\w+", text), "tools are functions in a table"
    assert "len(kit.OPS)" in text, "the op count in a description is printed, not hardcoded"
    for stale in ("all 48 ops", "48 ops x 4", "all 50 ops"):
        assert stale not in text, f"a hardcoded op count ({stale!r}) rots the day the kit grows"
    fw = (KIT / "firewall_audio_mcp.ps1").read_text()
    assert "8097" in fw, "the rule gates the door's port"
    m = re.search(r'\$PortalIp\s*=\s*"([\d.]+)"', fw)
    assert m and m.group(1) == "192.168.1.228", (
        "the gate pins the portal's static-lease IP by number: netsh resolves a "
        "name once at rule-add time and never re-resolves")
    assert "-RemoteAddress $PortalIp" in fw, "the rule binds that IP variable"


def test_the_suites_ship_and_print_measured_values():
    """The gate law, enforced on the kit: the suites print measured numbers
    (never a bare OK), the door suite exits with its FAIL count over HTTP, and
    the editing suite injects each named defect into ACCEPTED audio and gates
    the repair the door answers. Two probes are honesty gates on purpose (a
    dropout under declick/declip, a tonal hum bed): the door must keep
    reporting the defect, never claim it away."""
    dsp = (KIT / "audio" / "verify_dsp.py").read_text(encoding="utf-8")
    assert "gates," in dsp, "the gate suite prints its measured count"
    assert "ALL PASS" in dsp
    door = (KIT / "audio" / "verify_door.py").read_text(encoding="utf-8")
    assert "/mcp" in door and '"tools/list"' in door, "the door is tested as a service"
    assert "op_reports" in door, "a refusal has to reach the caller over the wire"
    assert "SystemExit(main())" in door, "exit = FAIL count, so CI can gate on it"
    edit = (KIT / "audio" / "verify_edit.py").read_text(encoding="utf-8")
    for needle in ("clipping", "click", "dropout", "hum", "extend_tail", "inpaint"):
        assert needle in edit, f"the editing lane lost the {needle!r} probe"
    assert "max_add_s" in edit and "short_s" in edit, "the cap's shortfall is gated"
    smoke = (KIT / "tools" / "audio_smoke.ps1").read_text()
    assert "NOTE" in smoke, "the smoke prints material NOTE rows, not only PASS"


def test_the_op_surface_reports_its_own_work():
    """The report-travel law: ops that measure their own work return
    (y, report); their OPS entry is a lambda that drops it, so REPORT_OPS
    names them, apply_op(report_out=) and chain(reports=) collect them, and
    the door answers audio_edit with op_reports. The honesty cap and the
    refusal are report keys: that is how a caller acts on them."""
    kit_text = (KIT / "audio" / "kit.py").read_text(encoding="utf-8")
    block = kit_text.split("REPORT_OPS = {", 1)[1].split("}", 1)[0]
    for op in ("mix_level", "declick", "declip", "extend_tail", "inpaint",
               "loudness_match", "level_flatten", "loop_close_best"):
        assert f'"{op}"' in block, f"{op} measures its own work and left REPORT_OPS"
    assert "def apply_op(name, x, sr, params=None, report_out=None)" in kit_text
    assert "def chain(spec, x, sr, reports=None)" in kit_text
    for key in ("max_add_s", "short_s", "refused", "reason"):
        assert key in kit_text.split("def extend_tail", 1)[1][:6000], f"the cap lost {key}"
    ext = kit_text.split("def extend_tail", 1)[1][:6000]
    inp = kit_text.split("def inpaint", 1)[1][:6000]
    assert "equal GAIN" in ext and "equal GAIN" in inp, (
        "the join law is equal GAIN: an equal-POWER crossfade of in-phase decays "
        "lands +6 dB, measured +0.85 dBFS on a file whose ceiling is -0.90")
    assert "min_tail_s" in ext, "the no-decay refusal (re-render) is the cap's other half"


def test_the_kit_carries_no_secrets_no_weights_no_box_state():
    """Same law as the image kit: a folder copy once brought the node's live
    agent password and a pasted mesh token into the repo. A deploy kit carries
    placeholders and code. Model weights never enter the repo (they are
    inventory rows fetched from public repos, and deleting them is the owner's
    call - so they are also never shipped)."""
    files = [p for p in sorted(KIT.rglob("*"))
             if p.is_file() and "__pycache__" not in p.parts]
    assert files, "the kit is empty"
    for p in files:
        if p.name == ".gitignore":
            continue                                    # the ignore file is the law's own list
        if p.name == "law_teeth_drone.wav" and p.parent.name == "fixtures":
            # THE GATE-FIXTURE LAW (2026-12-15): a gate fixture must NEVER live
            # in the door's render output tree - the fixed-seed re-render at
            # 90210 clobbered the drone that lived under the door's out path.
            # So the material tooth's drone (era render s90215: 85.7 Hz, mid
            # 0.0000) is pinned in the kit and ships with the deploy. It is
            # audited here by HASH and size, not banned by extension: a law
            # that bans the fixture bans the tooth that measures the law.
            assert p.stat().st_size < 2_000_000, "the gate fixture grew past 2 MB"
            digest = hashlib.sha256(p.read_bytes()).hexdigest()
            assert digest == ("e0a02c886f2ef60c1f05c5945daa312948db5b15"
                              "b04bbed64213424538d8dcce"), (
                              "the gate fixture changed: re-pin the hash in this "
                              "test and re-measure the material tooth first")
            continue
        assert p.name != "agent_server.json", "box-local agent state entered the repo"
        assert p.suffix not in {".safetensors", ".ckpt", ".bin", ".pt", ".wav", ".pyc"}, (
            f"{p.name}: a binary payload does not ship in a deploy kit")
        text = p.read_text(errors="replace")
        hits = SECRET.findall(text)
        assert not hits, f"{p.name} carries credential material: {[h[:10] for h in hits]}"


def test_the_mesh_registration_ships_with_the_kit():
    """The node's mesh door (meshd) publishes C:/forge/etc/services.json:
    node_services = registry rows vs reality (TCP probe + drift), mesh_service
    = start/stop by the row's launcher, node_caps = cards. So announcing a
    service is a registry row - data, read per request, no rebuild. The card
    half is honestly declared open: node_caps builds cards from the image
    forge's forge_caps and the router's ids, so an audio forge has no cards
    until meshd grows the lane (AUDIO_FORGE_PROPOSAL sec 5, P3)."""
    readme = (KIT / "README.md").read_text()
    for needle in ("services.json", '"id": "audio-mcp"', "8097",
                   "ai-forge-audio-mcp", "node_services", "node_caps", "mesh_service"):
        assert needle in readme, f"the mesh registration section lost {needle!r}"
    assert "192.168.1.228" in readme
    assert "0 cards" in readme, "the open card half is stated, not hidden"
    assert "http://rainbowblock.home.lan:8097/mcp" in readme, (
        "the portal's MCP row is the answer to 'where do I add the door'")


def test_the_name_law_holds_in_the_kit():
    """Measured 2026-12-11 on this node: the router's DNS answers `*.home.lan`
    with ONE clean A record (halo.home.lan -> 192.168.1.228,
    rainbowblock.home.lan -> 192.168.1.25), while `*.local` answers with a
    GLOBAL IPv6 first (halo.local -> 2601:602:... then 192.168.1.228) and
    Windows prefers IPv6 - the stalls the owner reported. So human-facing
    references (docs, printed guidance, the SFTP source) name `.home.lan`,
    while machine settings keep pinning the static-lease IP: a firewall rule
    that names a host freezes the IP it resolved at add time."""
    texts = {}
    for rel in ("README.md", "AUDIO_FORGE.md", "firewall_audio_mcp.ps1",
                "verify_audio.ps1", "tools/audio_mcp.py"):
        texts[rel] = (KIT / rel).read_text(encoding="utf-8")
    # A .local in a HOST position is the stall (URL, ssh target, host:port). A
    # .local in PROSE is the law explaining itself, which is what a future
    # reader needs, so the gate is the reference, not the word.
    hostref = re.compile(r"://[^\s\"'`)]*\.local\b|@\S*\.local\b|\b[\w.-]+\.local:\d")
    for rel, text in texts.items():
        hits = hostref.findall(text)
        assert not hits, f"{rel} points at an IPv6-first .local host: {hits}"
    assert "halo.home.lan" in texts["firewall_audio_mcp.ps1"], (
        "the comment should name the portal the way the network resolves it")
    assert "192.168.1.228" in texts["firewall_audio_mcp.ps1"], "the rule binds the IP"
    assert "rainbowblock.home.lan" in texts["README.md"], "the node names itself resolvable"


def test_the_vram_truth_law_ships_with_the_door():
    """Measured 2026-12-12 on this 2080 Ti / Windows 11: every PER-PROCESS CUDA
    view of free VRAM lies. nvidia-smi and meshd (nvml) reported 342 MiB free
    while ComfyUI's /system_stats reported 9063 MiB and a fresh
    `torch.cuda.mem_get_info()` reported 7868 MiB - WDDM shows a process its own
    pool, not the device. A door advertising the pool number invites the portal
    to commit work the node's own lease authority refuses (measured the same
    minute: `mesh_lease` 2048 MiB -> denied, "free 347 MiB"). So the deploy door
    must ask meshd for DEVICE vram, name its source, label the pool number as
    not-headroom, and never convert bytes->MiB twice: the double division made
    the idle test vacuous (201 frees in two days, and a yield loop fighting the
    very lease it is supposed to respect)."""
    door = (KIT / "tools/audio_mcp.py").read_text(encoding="utf-8")
    suite = (KIT / "audio/verify_door.py").read_text(encoding="utf-8")
    assert "MESH_HEALTHZ" in door and "/healthz" in door, (
        "the door must ask the node's lease authority (meshd, nvml) for device VRAM")
    assert "vram_free_engine_pool_mib" in door, (
        "the engine's pool reading ships, labelled - it is not a commit budget")
    assert "vram_source" in door, "the door names where its VRAM number came from"
    sup = door.split("def supervisor_loop")[1].split("def ")[0]
    # Check CODE, not prose: the comment that explains the old bug names the
    # divisor, and a gate that fails on an explanation teaches nothing.
    sup_code = "\n".join(ln for ln in sup.splitlines() if not ln.strip().startswith("#"))
    assert "1048576" not in sup_code, (
        "engine_status already converts BYTES -> MiB; dividing by 1048576 again "
        "made the idle threshold impossible to fail")
    assert "vram_free_engine_pool_mib" in sup, (
        "the FREE decision reads the pool; the ADVERTISED headroom is the device")
    assert "def vram_truth_law" in suite, (
        "the door's VRAM claim is gated against meshd's number, not trusted")
    assert "vram_free_engine_pool_mib" in suite, (
        "the GPU-lane idle gate measures the engine's pool, not the WDDM number")


def test_the_lanes_are_declared_with_their_measured_state():
    """The kit states which lane is live and which is planned, with the
    measured number each claim rests on (P0.2's VRAM table, the 11 GiB card).
    A plan that reads like a shipping feature is how a node lies to the mesh."""
    doc = (KIT / "AUDIO_FORGE.md").read_text(encoding="utf-8")
    assert "P0.1" in doc and "P0.6" in doc, "the phase record is the honest status page"
    assert "P1" in doc and ("voice" in doc.lower()), "the voice lane is declared as P1"
    readme = (KIT / "README.md").read_text()
    assert "2080 Ti" in readme and "11 GiB" in readme, "the card is named by its real size"
    assert "MINOR ASSISTANT" in readme, "the node's rank is stated where the portal reads it"


def test_the_length_and_fill_lanes_behave_on_the_repo_copy():
    """The laws that cost the P0.4b round, executed on this repo copy with no
    GPU: the length edit keeps the attack bit-identical and lands on the ask;
    the cap is honesty (a past-cap ask reports its shortfall); the stretched
    tail ships no dropout (the WSOLA unplaced-window law); inpaint closes a
    hole and never raises the peak (equal GAIN); mix_level puts the rung back."""
    import importlib
    import sys

    try:                                            # the ops need the audio stack
        import numpy                                # noqa: F401
        import scipy                                # noqa: F401
        import soundfile                            # noqa: F401
    except ImportError:
        return                                      # pins above still gate
    sys.path.insert(0, str(KIT / "audio"))
    try:
        kit = importlib.import_module("kit")
        sr = 48000
        n = int(1.0 * sr)
        t = numpy_arange(n) / sr
        rng = numpy_rng(1234)
        # A decay with a fast rise and a noise floor: the probe signal must have
        # no exact zeros, so any zero run in the OUTPUT is the op's, not the input's.
        env = (1.0 - numpy_exp(-t / 0.004)) * numpy_expdecay(t, tau=0.14, onset=0.0) + 1e-4
        x = (rng.uniform(-1.0, 1.0, n) * env) + 0.4 * numpy_sin(t, 120.0) * env
        x = kit.normalize_peak(x, target_dbfs=-3.0)
        zeros_in = kit.zero_runs(x, sr)["longest_ms"]
        assert zeros_in < 3.0, f"the probe signal itself has zeros: {zeros_in} ms"

        y, rep = kit.extend_tail(x, sr, add_s=0.40)
        assert rep["refused"] is False, f"a asset with a 0.3 s decay must not be refused: {rep}"
        assert abs(rep["add_s"] - 0.40) < 0.01, f"the length must land on the ask: {rep}"
        keep = int((rep["split_s"] - rep["xf_ms"] / 1000.0) * sr)
        assert keep > 0
        delta = max(abs(a - b) for a, b in zip(y[:keep], x[:keep]))
        assert delta == 0.0, f"the attack moved ({delta}); a length edit is a DECAY edit"
        assert len(y) >= len(x) + int(0.39 * sr)
        assert kit.zero_runs(y, sr)["longest_ms"] < 3.0, (
            "the dropout law: a WSOLA output's last window is digital silence, and "
            "padding a length deficit with it ships dropout rows (measured 48-75 ms "
            "on the corpus). 3 ms is the law's own threshold")

        _, capped = kit.extend_tail(x, sr, add_s=2.0 * rep["max_add_s"])
        assert capped["capped"] is True and capped["short_s"] > 0.0, (
            f"an ask past the cap must land SHORT and report the gap: {capped}")
        assert capped["add_s"] <= rep["max_add_s"] + 1e-6, (
            "the cap is a bound, not a suggestion: nothing is fabricated to hit a length")

        hole = int(0.30 * sr)
        span = [0.30, 0.30 + 0.012]                      # spans are seconds (the door's JSON)
        z = y.copy()
        z[hole:hole + int(0.012 * sr)] = 0.0
        before = kit.zero_runs(z, sr)["longest_ms"]
        healed, hrep = kit.inpaint(z, sr, spans=[span])
        after = kit.zero_runs(healed, sr)["longest_ms"]
        assert after < before, f"the hole is still zeros: {before} -> {after}"
        pk_in = kit.peak_dbfs(z)
        pk_out = kit.peak_dbfs(healed)
        assert pk_out <= pk_in + 1e-6, (
            f"a repair raised the peak ({pk_in:.2f} -> {pk_out:.2f} dBFS): joins are "
            "equal GAIN, the ladder lives at the ceiling")
        assert hrep.get("n"), f"the fill report lost its source: {hrep}"

        mixed = kit.mix_level(y, sr, target=-17.0, ceiling_dbfs=-0.9)
        mixed = mixed[0] if isinstance(mixed, tuple) else mixed
        m = kit.measure(mixed, sr)
        assert abs(m["lufs"] - (-17.0)) <= 0.6, f"the rung did not land: {m['lufs']} LUFS vs -17.0"
        assert m["peak_dbfs"] <= -0.9 + 1e-6, "the ceiling is a law"
    finally:
        sys.path.remove(str(KIT / "audio"))
        for mod in ("kit", "gm_set"):
            sys.modules.pop(mod, None)


def numpy_arange(n):
    import numpy
    return numpy.arange(n)


def numpy_rng(seed):
    import numpy
    return numpy.random.default_rng(seed)


def numpy_exp(v):
    import numpy
    return numpy.exp(v)


def numpy_expdecay(t, tau, onset):
    import numpy
    return numpy.exp(-numpy.maximum(t - onset, 0.0) / tau) * (t >= onset)


def numpy_sin(t, f):
    import numpy
    return numpy.asarray([numpy.sin(2.0 * numpy.pi * f * ti) for ti in t])
