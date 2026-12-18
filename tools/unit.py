#!/usr/bin/env python3
"""The unit tests of the three projects under python/, their types, and the checks that keep them apart (~2 min).

  tools/unit.py                       every suite, mypy in each project, the boundary, smoke, leftover and version checks
  tools/unit.py civ2bot strategist    only these projects' suites and mypy (the checks always run)
  tools/unit.py -k TEXT               only the tests whose names contain TEXT (unittest's -k)
  tools/unit.py --no-mypy             without mypy

The projects - civ2bot (the API), civ2arena (the match harness), strategist (the reference bot) - each have a suite
named `tests`, so each runs in a process of its own with only the projects it depends on on its path:

  python3 -m unittest discover -s python/civ2bot/tests -t python/civ2bot
  PYTHONPATH=python/civ2bot python3 -m unittest discover -s python/civ2arena/tests -t python/civ2arena
  PYTHONPATH=python/civ2bot:python/civ2arena python3 -m unittest discover -s python/strategist/tests -t python/strategist

mypy (strict) runs in each project's directory (`cd python/<project> && mypy`) where it can be imported - from this
Python or from the repository's .venv (`python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt`) -
and is said to be skipped otherwise. The checks:

  - boundaries: civ2bot imports neither civ2arena nor strategist; civ2arena does not import strategist; the
    Strategist imports neither civ2arena nor civ2bot.dev (it runs in the sandbox with civ2bot alone); every relative
    import stays inside its own package;
  - smoke: every module of each package imports in a clean interpreter with only the package and its dependencies
    on the path (the scoreboard's picture and entry only where Pillow is installed);
  - leftovers: nothing is left at the paths the code had before the projects were split, and bots/strategist is the
    link to python/strategist;
  - versions: civ2bot, civ2arena and strategist have one version, and the Strategist's bot.toml says it too.

Standard library only.
"""
from __future__ import annotations

import argparse
import ast
import os
import re
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PYTHON = ROOT / "python"


@dataclass(frozen=True)
class Project:
    name: str                       # the directory under python/ and the package's import name
    needs: tuple[str, ...]          # the projects it imports
    forbidden: tuple[str, ...]      # module prefixes its package must never import

    @property
    def root(self) -> Path:
        return PYTHON / self.name

    @property
    def package(self) -> Path:
        return self.root / self.name


PROJECTS = (
    Project("civ2bot", (), ("civ2arena", "strategist")),
    Project("civ2arena", ("civ2bot",), ("strategist",)),
    Project("strategist", ("civ2bot",), ("civ2arena", "civ2bot.dev")),
)
#: modules a smoke test imports only where the third-party package they need is there
OPTIONAL = {"civ2arena.scoreboard.picture": "PIL", "civ2arena.scoreboard.__main__": "PIL"}
#: what the code had before the split: must not be there (a directory holding only __pycache__ would still import as a
#: namespace package)
OLD_PATHS = ("python/tests", "python/README.md", "pyproject.toml", "python/civ2bot/civ2bot/bots/strategist",
             "python/civ2bot/civ2bot/dev/scoreboard", "python/civ2bot/bots", "python/civ2bot/dev",
             *(f"python/civ2bot/civ2bot/dev/{m}.py" for m in ("arena", "capacity", "logserver", "logstore", "results",
                                                             "standing")))


def suite_command(p: Project, pattern: str | None) -> tuple[list[str], dict[str, str]]:
    env = dict(os.environ)
    env.pop("PYTHONPATH", None)
    if p.needs:
        env["PYTHONPATH"] = os.pathsep.join(str(PYTHON / n) for n in p.needs)
    cmd = [sys.executable, "-m", "unittest", "discover", "-s", str(p.root / "tests"), "-t", str(p.root)]
    return cmd + (["-k", pattern] if pattern else []), env


def run_suite(p: Project, pattern: str | None) -> tuple[bool, int, str]:
    cmd, env = suite_command(p, pattern)
    out = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True)
    ran = re.findall(r"^Ran (\d+) tests?", out.stderr, re.M)
    return out.returncode == 0, int(ran[-1]) if ran else 0, out.stderr


def mypy_python() -> str | None:
    """A Python that has mypy: this one, else the repository's .venv."""
    for python in (sys.executable, str(ROOT / ".venv" / "bin" / "python")):
        if Path(python).exists() and subprocess.run([python, "-c", "import mypy"], capture_output=True).returncode == 0:
            return python
    return None


def run_mypy(python: str, p: Project) -> tuple[bool, str]:
    out = subprocess.run([python, "-m", "mypy"], cwd=p.root, capture_output=True, text=True)
    return out.returncode == 0, (out.stdout + out.stderr).strip()


# --- the checks -------------------------------------------------------------------------------------------------------
def module_name(p: Project, path: Path) -> str:
    parts = list(path.relative_to(p.root).with_suffix("").parts)
    return ".".join(parts[:-1] if parts[-1] == "__init__" else parts)


def imports_of(p: Project, path: Path) -> list[tuple[int, str, bool]]:
    """(line, the module imported - relative ones resolved -, whether it resolves inside the package) of each import."""
    out: list[tuple[int, str, bool]] = []
    here = module_name(p, path).split(".")
    package = here if path.name == "__init__.py" else here[:-1]
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            out += [(node.lineno, a.name, True) for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level == 0:
                base = node.module or ""
                out += [(node.lineno, base, True)] + [(node.lineno, f"{base}.{a.name}", True) for a in node.names]
                continue
            inside = node.level <= len(package)
            stem = package[:len(package) - node.level + 1] if inside else []
            base = ".".join(stem + ([node.module] if node.module else []))
            out += [(node.lineno, base, inside)] + [(node.lineno, f"{base}.{a.name}", inside) for a in node.names]
    return out


def boundary_problems() -> list[str]:
    problems = []
    for p in PROJECTS:
        sources = sorted(p.package.rglob("*.py")) + ([p.root / "bot.py"] if (p.root / "bot.py").is_file() else [])
        for path in sources:
            rel = path.relative_to(ROOT)
            for line, module, inside in imports_of(p, path):
                if not inside:
                    problems.append(f"{rel}:{line}: a relative import beyond the package {p.name}")
                elif any(module == f or module.startswith(f + ".") for f in p.forbidden):
                    problems.append(f"{rel}:{line}: {p.name} imports {module}")
    return problems


SMOKE = """
import importlib, importlib.util, pkgutil, sys
package, optional = sys.argv[1], dict(a.split("=") for a in sys.argv[2].split(",") if a)
sys.path[:0] = sys.argv[3:]
top = importlib.import_module(package)
names = [package] + [m.name for m in pkgutil.walk_packages(top.__path__, package + ".")]
skipped = [n for n in names if n in optional and importlib.util.find_spec(optional[n]) is None]
for name in names:
    if name not in skipped:
        importlib.import_module(name)
print(len(names) - len(skipped), "modules", "skipped: " + ", ".join(skipped) if skipped else "")
"""


def smoke(p: Project) -> tuple[bool, str]:
    roots = [str(p.root)] + [str(PYTHON / n) for n in p.needs]
    optional = ",".join(f"{m}={dep}" for m, dep in OPTIONAL.items())
    out = subprocess.run([sys.executable, "-I", "-c", SMOKE, p.name, optional, *roots], cwd="/",
                         capture_output=True, text=True)
    return out.returncode == 0, (out.stdout + out.stderr).strip()


def leftover_problems() -> list[str]:
    problems = [f"{old} is still there" for old in OLD_PATHS if (ROOT / old).exists() or (ROOT / old).is_symlink()]
    link = ROOT / "bots" / "strategist"
    if not link.is_symlink() or os.readlink(link) != "../python/strategist":
        problems.append("bots/strategist is not the link ../python/strategist")
    for directory in sorted(d for d in PYTHON.rglob("*") if d.is_dir() and d.name != "__pycache__"
                            and "__pycache__" not in d.parts):
        if not any(c.name != "__pycache__" for c in directory.iterdir()):
            problems.append(f"{directory.relative_to(ROOT)} holds nothing but a __pycache__ (delete it)")
    return problems


_VERSION = re.compile(r'^__version__ = "([^"]+)"', re.M)


def versions() -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for p in PROJECTS:
        found = _VERSION.search((p.package / "__init__.py").read_text(encoding="utf-8"))
        out[f"{p.name}.__version__"] = found[1] if found else None
    toml = tomllib.loads((PYTHON / "strategist" / "bot.toml").read_text(encoding="utf-8"))
    out["python/strategist/bot.toml"] = toml.get("bot", {}).get("version")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("projects", nargs="*", metavar="PROJECT", help="civ2bot, civ2arena, strategist (default: all)")
    ap.add_argument("-k", dest="pattern", help="only the tests whose names contain this (unittest -k)")
    ap.add_argument("--no-mypy", action="store_true", help="skip mypy")
    args = ap.parse_args()
    unknown = set(args.projects) - {p.name for p in PROJECTS}
    if unknown:
        ap.error(f"no such project: {', '.join(sorted(unknown))}")
    chosen = [p for p in PROJECTS if not args.projects or p.name in args.projects]
    failed: list[str] = []

    with ThreadPoolExecutor(len(chosen)) as pool:
        suites = {p.name: pool.submit(run_suite, p, args.pattern) for p in chosen}
        python = None if args.no_mypy else mypy_python()
        typed = {p.name: pool.submit(run_mypy, python, p) for p in chosen} if python else {}
        for p in chosen:
            ok, ran, text = suites[p.name].result()
            last = text.strip().splitlines()[-1] if text.strip() else "no output"
            print(f"{'ok  ' if ok else 'FAIL'} tests {p.name}: {ran} tests - {last}")
            if not ok:
                print(text)
                failed.append(f"tests {p.name}")
        total = sum(suites[p.name].result()[1] for p in chosen)
        print(f"     tests in all: {total}")
        if python is None:
            print("skip mypy: not installed here or in .venv (pip install -r requirements-dev.txt)" if not args.no_mypy
                  else "skip mypy (--no-mypy)")
        for p in chosen:
            if p.name in typed:
                ok, text = typed[p.name].result()
                print(f"{'ok  ' if ok else 'FAIL'} mypy {p.name}: {text.splitlines()[-1] if text else ''}")
                if not ok:
                    print(text)
                    failed.append(f"mypy {p.name}")

    problems = boundary_problems()
    print(f"{'ok  ' if not problems else 'FAIL'} boundaries" + "".join(f"\n       {x}" for x in problems))
    failed += ["boundaries"] if problems else []
    for p in PROJECTS:
        ok, text = smoke(p)
        print(f"{'ok  ' if ok else 'FAIL'} smoke {p.name}: {text if ok else ''}")
        if not ok:
            print(text)
            failed.append(f"smoke {p.name}")
    problems = leftover_problems()
    print(f"{'ok  ' if not problems else 'FAIL'} leftovers" + "".join(f"\n       {x}" for x in problems))
    failed += ["leftovers"] if problems else []
    found = versions()
    same = len(set(found.values())) == 1 and None not in found.values()
    print(f"{'ok  ' if same else 'FAIL'} versions: " + ", ".join(f"{k} {v}" for k, v in found.items()))
    failed += [] if same else ["versions"]

    print(f"FAILED: {', '.join(failed)}" if failed else "all passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
