# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""A PKGBUILD's package names and version, read as text with regular expressions only.

The publish job holds the signing key, so it never runs a recipe (makepkg sources a PKGBUILD as
bash). It reads only the plain forms: one top-level pkgname=(…) of plain words, possibly over
several lines, and one top-level pkgver=VERSION. A $, a backquote, a quote or a subshell in
either value is refused. So is any other line that names pkgname or pkgver, other than a plain
$name or ${name} reference or a whole-line comment: a second or indented assignment, +=,
declare, printf -v, eval, a pkgver() function, or an expansion such as ${pkgname[9]:=x}.

A column-0 assignment is read only when every line before it, comments and blank lines aside, is
plain top-level text. Otherwise bash might run it inside a function, a compound command, a
backslash or list continuation, a heredoc or a multi-line string, where it sets nothing at the
top level. So the reader refuses when an earlier line:
- opens a function or a compound command;
- ends in a backslash, &&, || or |;
- opens a heredoc;
- leaves a quote, a ( or a { open.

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
# A line that opens a function (NAME() or the function keyword) or a compound command, at the
# start of the line or after an operator: if, case, for, select, while, until, coproc, {, ( or [[.
_OPENS = re.compile(r"^\s*[A-Za-z_][\w.:-]*\s*\(\s*\)|(?:^|[;&|(){}!])\s*(?:(?:if|case|for|"
                    r"select|while|until|function|coproc)\b|\{|\(|\[\[)")
# A list that goes on to the next line: a line ending in &&, || or |.
_LIST_GOES_ON = re.compile(r"(?:&&|\|\|?)[ \t]*$")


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


def _not_plain(line: str) -> str | None:
    """Why a column-0 line after this one might not be a top-level command, if it might not."""
    if _OPENS.search(line):
        return "opens a function or a compound command"
    if line.endswith("\\"):
        return "goes on to the next line with a backslash"
    if "<<" in line:
        return "opens a heredoc"
    if any(line.count(quote) % 2 for quote in "'\"`"):
        return "leaves a quote open"
    if line.count("(") > line.count(")") or line.count("{") > line.count("}"):
        return "leaves a ( or { open"
    if _LIST_GOES_ON.search(line):
        return "goes on to the next line with &&, || or |"
    return None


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
    # A column-0 assignment is top-level only if no line before it could have put it inside
    # something else. So every earlier line, apart from comments, blank lines and the two
    # assignments themselves (read by their own rules), must be plain top-level text. This
    # refuses rather than models bash, and a recipe that puts pkgname and pkgver first passes.
    names_end = at["pkgname"] + rest[:close].count("\n")
    own = {*range(at["pkgname"], names_end + 1), at["pkgver"]}
    for i in range(max(at["pkgname"], at["pkgver"])):
        line = lines[i]
        if i in own or not line.strip() or line.lstrip().startswith("#"):
            continue
        why = _not_plain(line)
        if why:
            raise PkgbuildError(f"line {i + 1} {why} before pkgname=(…) or pkgver=: only "
                                "plain top-level lines may come before them")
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
