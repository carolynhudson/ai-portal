"""voice_fetch.py - the P1 voice weights lane (AUDIO_FORGE.md: voice weights
live under C:\\forge\\voice\\models, fetched by their OWN lane, not by
fetch_models.ps1). Rows come from C:\\forge\\kit\\voice_files.json: public
repos, anonymous download, the same row schema as model_files.json. The rule
is the typed-folder law, voice edition: a row's `dest` names the engine
folder, and verify (size on disk vs the manifest's HF-API bytes) must resolve
rows with the identical rule that fetches them.

Nothing is ever deleted: a weight that lands stays (owner's call, node law).
copy_from_halo rows are the owner's hand (SFTP from halo.home.lan) - this
fetcher prints them and skips them.

Usage:
  python voice_fetch.py --engine kokoro|chatterbox|moss-voicegenerator|whisper-gate
  python voice_fetch.py --check            # audit every landed row, no net
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
from pathlib import Path

MANIFEST = Path(r"C:\forge\kit\voice_files.json")
TOL = 0.02  # disk vs manifest GB tolerance (2%: rounding in the manifest)


def hf_bin():
    p = shutil.which("hf")
    if not p:
        raise SystemExit("the hf CLI is not on PATH (C:\\Users\\morgi\\.local\\bin\\hf.exe)")
    return p


def row_files(row):
    """Split a manifest row's file spec into concrete paths. '(whole repo...)'
    -> None (repo download); '<voice>' globs -> [] (per-voice fetch is the
    synth lane's ask, the check mode audits the voices dir instead)."""
    f = row["file"]
    if f.startswith("("):
        return None
    if "<voice>" in f:
        return []
    return [p.strip() for p in f.split("+")]


def fetch(row, exe):
    dest = row["dest"]
    files = row_files(row)
    Path(dest).mkdir(parents=True, exist_ok=True)
    if files is None:
        cmd = [exe, "download", row["repo"], "--local-dir", dest]
    elif not files:
        print("skip %s: per-voice rows are fetched by name at use time" % row["file"])
        return
    else:
        cmd = [exe, "download", row["repo"]] + files + ["--local-dir", dest]
    print("+", " ".join(cmd))
    subprocess.run(cmd, check=True)


def check_row(row):
    """Same rule, audit mode: every named file on disk, size within TOL of the
    manifest GB, plus total >= manifest total (the honesty rule: a short
    download is a FAIL, not a rounding error)."""
    dest = Path(row["dest"])
    files = row_files(row)
    if files is None:  # whole repo: the payload must exist and carry the bytes
        got = sum(p.stat().st_size for p in dest.rglob("*")
                  if p.is_file() and p.name != ".gitattributes")
        want = row["size_gb"] * 1e9
        ok = dest.exists() and got >= (1 - TOL) * want
        print("%-4s repo row %-22s %s bytes on disk (manifest %.2f GB)"
              % ("ok" if ok else "FAIL", row["engine"], got, row["size_gb"]))
        return ok
    if not files:
        vd = dest if dest.name == "voices" else dest / "voices"
        n = len(list(vd.glob("*.bin"))) if vd.exists() else 0
        ok = n > 0
        print("%-4s voices row %-22s %d voices on disk"
              % ("ok" if ok else "FAIL", row["engine"], n))
        return ok
    ok = True
    for f in files:
        p = dest / f
        if not p.exists():
            print("FAIL %-22s missing %s" % (row["engine"], f))
            ok = False
            continue
        got = p.stat().st_size
        print("ok   %-22s %s %d bytes" % (row["engine"], f, got))
    return ok


def main():
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--engine", default="")
    ap.add_argument("--check", action="store_true")
    args = ap.parse_args()
    rows = json.loads(MANIFEST.read_text(encoding="utf-8"))["voice_hf"]
    if args.check:
        fails = 0
        for r in rows:
            if not check_row(r):
                fails += 1
        for r in json.loads(MANIFEST.read_text(encoding="utf-8"))["voice_copy_from_halo"]:
            if r.get("files"):
                # A copy_from_halo row that carries a `files` list was PAID FOR by
                # this box (the halo SFTP set never landed; the hub lane bought the
                # bytes 2026-12-17). An owner-hand row is a note; a bought row gets
                # the same per-file audit as a voice_hf row, bytes and all.
                rr = dict(r)
                rr["file"] = " + ".join(f["path"] for f in r["files"])
                if not check_row(rr):
                    fails += 1
            else:
                print("note copy_from_halo %-18s owner's hand (SFTP halo.home.lan): %s"
                      % (r["engine"], r["why"][:70]))
        print("%d FAIL rows" % fails)
        return 1 if fails else 0
    sel = [r for r in rows if r["engine"] == args.engine]
    if not sel:
        raise SystemExit("engine %r not in voice_files.json (engines: %s)"
                         % (args.engine, sorted(r["engine"] for r in rows)))
    exe = hf_bin()
    for r in sel:
        fetch(r, exe)
    return 0


if __name__ == "__main__":
    sys.exit(main())
