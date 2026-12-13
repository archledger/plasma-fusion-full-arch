# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Versions as pacman compares them, dependency strings, and the class of an Arch move.

A version is [epoch:]pkgver[-pkgrel]; its upstream version keeps the epoch and drops the pkgrel.
pacman's vercmp(8) compares the pkgrel only when both versions have one, so 6.12.1 equals
6.12.1-2.
"""

import re
import subprocess
from dataclasses import dataclass
from typing import Literal

NAME = r"[A-Za-z0-9@_+][A-Za-z0-9@._+-]*"
# A version with neither epoch nor pkgrel: a pkgver, or a version as CMake records it.
PKGVER = r"[A-Za-z0-9._+~]+"
# An upstream version: [epoch:]pkgver (pins.sh's VERSION_RE).
UPSTREAM = rf"(?:[0-9]+:)?{PKGVER}"
# A full version: an upstream version and a pkgrel, integer[.integer].
FULL = UPSTREAM + r"-[0-9]+(?:\.[0-9]+)?"
_VERSION = re.compile(rf"({UPSTREAM})(?:-[0-9]+(?:\.[0-9]+)?)?")
# A dependency as pacman prints it: a name, then an operator and a version, or neither. The
# version may be a soname's (libinput.so=10-64).
_DEP = re.compile(rf"({NAME})(?:(<=|>=|=|<|>)([A-Za-z0-9._+~][A-Za-z0-9._+~:-]*))?")
_BOUNDS = frozenset({"<", "<=", ">", ">="})


def vercmp(a: str, b: str) -> int:
    """pacman's vercmp: -1, 0 or 1."""
    r = subprocess.run(["vercmp", a, b], capture_output=True, text=True, check=True)
    return int(r.stdout)


def upstream(version: str) -> str:
    """The version without its pkgrel, the epoch kept: 1:6.12.1-2 gives 1:6.12.1."""
    m = _VERSION.fullmatch(version)
    if not m:
        raise ValueError(f"not a version: {version!r}")
    return m.group(1)


def within(version: str, bounds: tuple[str, str]) -> bool:
    """min <= version < max, by vercmp."""
    low, high = bounds
    return vercmp(version, low) >= 0 and vercmp(version, high) < 0


@dataclass(frozen=True)
class Dep:
    name: str
    op: str  # "", "=", "<", "<=", ">" or ">="
    version: str | None


def parse_dep(text: str) -> Dep:
    """NAME, or NAME OP VERSION with no spaces, as pacman prints a dependency or conflict."""
    m = _DEP.fullmatch(text)
    if not m:
        raise ValueError(f"not a dependency: {text!r}")
    return Dep(m.group(1), m.group(2) or "", m.group(3))


def classify(unsatisfied: list[str], pins: dict) -> Literal["qt", "series", "other"]:
    """The class of a move in Arch, from the unsatisfied dependencies resolve.sh reports for a set.

    "series" when any entry bounds (<, <=, > or >=) a held Plasma package: plasma_deps,
    plasma_held_depends or plasma_held_conflicts. resolve.sh reports dependencies only (pacman's
    print mode skips conflict checks); a held conflict, passed in, is its NAME>=E:MAX string.
    Else "qt" when every entry is an = pin on a Qt module (qt_modules). Else "other", which also
    covers an entry that is not a dependency string.
    """
    if not unsatisfied:
        raise ValueError("nothing unsatisfied to classify")
    held = {*pins["plasma_deps"], *pins["plasma_held_depends"], *pins["plasma_held_conflicts"]}
    deps = []
    for text in unsatisfied:
        try:
            deps.append(parse_dep(text))
        except ValueError:
            deps.append(None)
    if any(d and d.op in _BOUNDS and d.name in held for d in deps):
        return "series"
    if all(d and d.op == "=" and d.name in pins["qt_modules"] for d in deps):
        return "qt"
    return "other"
