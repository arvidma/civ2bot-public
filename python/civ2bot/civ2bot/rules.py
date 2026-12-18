"""Names and numbers from RULES.TXT (unit types, improvements, @COSMIC) – optional support for printouts and checks."""
from __future__ import annotations

from pathlib import Path


def _section(path: Path, name: str) -> list[str]:
    out, inside = [], False
    for line in path.read_text("cp1252").splitlines():
        if line.startswith("@"):
            if inside:
                break
            inside = line.strip() == name
        elif inside and line.strip() and not line.startswith(";"):
            out.append(line.split(",", 1)[0].strip())
    return out


def unit_names(rules: Path) -> list[str]:
    return _section(rules, "@UNITS")


def improvement_names(rules: Path) -> list[str]:
    return _section(rules, "@IMPROVE")


def cosmic(rules: Path) -> list[int]:
    """The @COSMIC section's numbers in the file's order (the first is the road movement multiplier)."""
    return [int(line.split(";", 1)[0].split()[0]) for line in _section(rules, "@COSMIC") if line.split(";", 1)[0].strip()]
