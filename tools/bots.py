#!/usr/bin/env python3
"""Fetch, inspect and lock bot packages – without ever running their code on the host.

  tools/bots.py add SOURCE [--ref COMMIT]  SOURCE = git URL, .zip file/URL or directory; lands in bots/<name>/
  tools/bots.py list                       installed packages, and whether they match the lock file
  tools/bots.py show NAME                  manifest, files and sizes – read the code before you run it
  tools/bots.py verify [NAME]              compare the contents with bots.lock (changed since you reviewed it?)
  tools/bots.py remove NAME

`add` only downloads and unpacks: no install scripts, no dependencies, no git hooks or submodules.
The package is checked (manifest, no links out of the directory, reasonable size) and gets a SHA-256 over all its
contents in bots.lock. The code is first run by tools/arena.py – in the sandbox. Give --ref a commit hash for git
sources: a branch or a tag can be moved by whoever owns the repo.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import shutil
import subprocess
import sys
import tempfile
import tomllib
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BOTS, LOCK = ROOT / "bots", ROOT / "bots.lock"
MAX_FILES, MAX_BYTES = 200, 2_000_000
sys.path.insert(0, str(ROOT / "python/civ2bot"))


def manifest(package: Path) -> dict[str, str]:
    from civ2bot.botkit import BotError, read_manifest          # reads only bot.toml, imports no bot code
    try:
        m = read_manifest(package)
    except BotError as e:
        sys.exit(f"rejected: {e}")
    return {"name": m.name, "version": m.version, "entry": m.entry, "description": m.description, "author": m.author}


def files(package: Path) -> list[Path]:
    out = []
    for path in sorted(package.rglob("*")):
        if path.is_symlink():
            sys.exit(f"rejected: {path.relative_to(package)} is a link (may point out of the package)")
        if path.is_file():
            out.append(path)
    if len(out) > MAX_FILES or sum(p.stat().st_size for p in out) > MAX_BYTES:
        sys.exit(f"rejected: the package is larger than {MAX_FILES} files / {MAX_BYTES // 1_000_000} MB")
    return out


def digest(package: Path) -> str:
    h = hashlib.sha256()
    for path in files(package):
        h.update(str(path.relative_to(package)).encode() + b"\0" + path.read_bytes() + b"\0")
    return h.hexdigest()


def lock() -> dict[str, dict[str, str]]:
    return json.loads(LOCK.read_text()) if LOCK.exists() else {}


def fetch(source: str, ref: str | None, into: Path) -> str:
    """Puts the source's contents in `into`. Returns a description of where it came from."""
    if Path(source).is_dir():
        shutil.copytree(source, into, symlinks=True, ignore=shutil.ignore_patterns(".git", "__pycache__"))
        return f"directory {Path(source).resolve()}"
    if source.endswith(".zip"):
        archive = into.parent / "package.zip"
        if source.startswith(("http://", "https://")):
            with urllib.request.urlopen(source, timeout=30) as r:          # noqa: S310 – download only
                archive.write_bytes(r.read(MAX_BYTES * 5))
        else:
            shutil.copy(source, archive)
        with zipfile.ZipFile(archive) as z:
            infos = z.infolist()                     # check BEFORE unpacking: a zip bomb unpacks to gigabytes
            if len(infos) > MAX_FILES * 2 or sum(i.file_size for i in infos) > MAX_BYTES:
                sys.exit(f"rejected: the archive unpacks to {sum(i.file_size for i in infos)} bytes in {len(infos)} files")
            for info in infos:
                target = (into / info.filename).resolve()
                if not str(target).startswith(str(into.resolve())):
                    sys.exit(f"rejected: {info.filename} points out of the archive")
            z.extractall(into)
        inner = [p for p in into.iterdir()]
        if len(inner) == 1 and inner[0].is_dir() and not (into / "bot.toml").exists():    # archive with one top-level directory
            for p in inner[0].iterdir():
                shutil.move(str(p), into / p.name)
            inner[0].rmdir()
        return f"zip {source} sha256={hashlib.sha256(archive.read_bytes()).hexdigest()}"
    safe = ["git", "-c", "core.hooksPath=/dev/null", "-c", "protocol.file.allow=never"]
    subprocess.check_call(safe + ["clone", "--quiet", "--no-recurse-submodules", source, str(into)])
    if ref:
        subprocess.check_call(safe + ["-C", str(into), "checkout", "--quiet", "--detach", ref])
    commit = subprocess.check_output(["git", "-C", str(into), "rev-parse", "HEAD"], text=True).strip()
    shutil.rmtree(into / ".git")
    if not ref:
        print(f"NOTE: no --ref given; locking the commit that was fetched ({commit[:12]}).")
    return f"git {source} @ {commit}"


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add"); a.add_argument("source"); a.add_argument("--ref"); a.add_argument("--force", action="store_true")
    sub.add_parser("list")
    sub.add_parser("show").add_argument("name")
    sub.add_parser("verify").add_argument("name", nargs="?")
    sub.add_parser("remove").add_argument("name")
    args = ap.parse_args()
    locked = lock()

    if args.cmd == "add":
        with tempfile.TemporaryDirectory() as tmp:
            staging = Path(tmp) / "bot"
            origin = fetch(args.source, args.ref, staging)
            info = manifest(staging)
            target = BOTS / info["name"]
            if target.exists() and not args.force:
                sys.exit(f"{target} already exists (--force replaces it)")
            entry = {**info, "source": origin, "sha256": digest(staging)}
            shutil.rmtree(target, ignore_errors=True)
            shutil.copytree(staging, target)
        locked[info["name"]] = entry
        LOCK.write_text(json.dumps(locked, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
        print(f"installed: bots/{info['name']}  {info['version']}  ({origin})\nsha256 {entry['sha256']}")
        print(f"Review the code:    tools/bots.py show {info['name']}\nRun in the sandbox: tools/arena.py start bots/{info['name']}")
    elif args.cmd == "list":
        for package in sorted(p for p in BOTS.iterdir() if (p / "bot.toml").is_file()):
            info, entry = manifest(package), locked.get(package.name)
            state = "not locked" if entry is None else ("unchanged" if entry["sha256"] == digest(package) else "CHANGED since locking")
            print(f"{info['name']:16s} {info['version']:8s} {state:22s} {info['description'][:70]}")
    elif args.cmd == "show":
        package = BOTS / args.name
        print(json.dumps({**manifest(package), **{k: v for k, v in locked.get(args.name, {}).items() if k in ("source", "sha256")}},
                         indent=2, ensure_ascii=False))
        for path in files(package):
            print(f"  {path.stat().st_size:8d}  {path.relative_to(package)}")
    elif args.cmd == "verify":
        bad = 0
        for name in ([args.name] if args.name else sorted(locked)):
            ok = (BOTS / name).is_dir() and locked.get(name, {}).get("sha256") == digest(BOTS / name)
            print(f"{name}: {'ok' if ok else 'does NOT match bots.lock'}")
            bad += not ok
        return 1 if bad else 0
    elif args.cmd == "remove":
        shutil.rmtree(BOTS / args.name)
        locked.pop(args.name, None)
        LOCK.write_text(json.dumps(locked, indent=2, ensure_ascii=False, sort_keys=True) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
