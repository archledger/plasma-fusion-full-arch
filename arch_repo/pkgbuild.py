# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""A PKGBUILD's package names and version, read as text with regular expressions only.

The publish job holds the signing key, so it never runs a recipe (makepkg sources a PKGBUILD as
bash). It reads only the plain forms: one top-level pkgname=(…) of plain words, possibly over
several lines, and one top-level pkgver=VERSION. A $, a backquote, a quote or a subshell in
either value is refused. So is any other line that names pkgname or pkgver, other than a plain
$name or ${name} reference or a whole-line comment: a second or indented assignment, +=,
declare, printf -v, eval, a pkgver() function, or an expansion such as ${pkgname[9]:=x}.

That is not proof that bash would agree. bash can also set a variable through a name it builds
at run time (eval or declare with an expanded name, say), which no static reading can see. The
publish job's check-set.sh is the check that holds: it compares this answer with the name and
version in every built package's .PKGINFO, so a PKGBUILD read wrongly here refuses the set.
"""

import re

from .versions import NAME

# pkgname or pkgver as a word, with the $ or ${ before it and the } after it, if any.
_MENTION = re.compile(r"(\$\{|\$)?\b(pkgname|pkgver)\b(\})?")
_NAME = re.compile(NAME)
# A plain pkgver (makepkg refuses -, : and /), then at most a comment. bash starts a comment
# only at the start of a word: pkgver=1#x is 1#x.
_PKGVER = re.compile(r"([A-Za-z0-9._+~]+)(?:[ \t]+(?:#.*)?)?")
_AFTER_ARRAY = re.compile(r"(?:[ \t]+(?:#.*)?)?")
# bash's default IFS, which splits the words of pkgname=(…).
_IFS = re.compile(r"[ \t\n]+")


class PkgbuildError(ValueError):
    """A PKGBUILD whose names or version cannot be read without running it."""


def _assignments(lines: list[str]) -> dict[str, int]:
    """The line index of the one top-level assignment of pkgname and of pkgver."""
    found: dict[str, int] = {}
    for i, line in enumerate(lines):
        if line.lstrip().startswith("#"):
            continue
        for m in _MENTION.finditer(line):
            before, word, after = m.groups()
            if before == "$" or (before == "${" and after):
                continue  # $pkgver or ${pkgver}: a reference, which changes nothing
            if m.start() != 0 or not line.startswith(word + "="):
                raise PkgbuildError(f"line {i + 1}: {word} outside a plain top-level {word}=")
            if word in found:
                raise PkgbuildError(f"line {i + 1}: a second {word}=")
            found[word] = i
    for word in ("pkgname", "pkgver"):
        if word not in found:
            raise PkgbuildError(f"no top-level {word}=")
    return found


def static_names_and_version(text: str) -> tuple[list[str], str]:
    """pkgname's words and pkgver, read without executing anything; PkgbuildError otherwise."""
    lines = text.split("\n")
    at = _assignments(lines)

    rest = "\n".join(lines[at["pkgname"]:])[len("pkgname="):]
    close = rest.find(")")
    if not rest.startswith("(") or close < 0:
        raise PkgbuildError("pkgname is not a plain array, pkgname=(…)")
    if not _AFTER_ARRAY.fullmatch(rest[close + 1:].split("\n", 1)[0]):
        raise PkgbuildError("more than pkgname=(…) on its closing line")
    # A $, backquote, quote, parenthesis, backslash or # makes a word that is not a name.
    names = [word for word in _IFS.split(rest[1:close]) if word]
    for name in names:
        if not _NAME.fullmatch(name):
            raise PkgbuildError(f"pkgname=(…) holds {name!r}: only plain package names are read")
    if not names or len(set(names)) != len(names):
        raise PkgbuildError("pkgname=(…) is empty or names a package twice")

    value = lines[at["pkgver"]][len("pkgver="):]
    m = _PKGVER.fullmatch(value)
    if not m:
        raise PkgbuildError(f"pkgver={value} is not a plain version")
    return names, m.group(1)
