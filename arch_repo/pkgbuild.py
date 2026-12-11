# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""A PKGBUILD's package names and version, read as text with regular expressions only.

The publish job holds the signing key, so it never runs a recipe (makepkg sources a PKGBUILD as
bash). It reads only the plain forms: one top-level pkgname=(…) of plain words, possibly over
several lines, and one top-level pkgver=VERSION. A $, a backquote, a quote or a subshell in
either value is refused. So is any other line that names pkgname or pkgver, other than a plain
$name or ${name} reference or a whole-line comment: a second or indented assignment, +=,
declare, printf -v, eval, a pkgver() function, or an expansion such as ${pkgname[9]:=x}.

To bash, only a space and a tab are blanks. A line that starts with any other character Python
calls whitespace (\\x0c, \\r, \\xa0, …) is a command to bash, not a comment, and is read as one
here. A NUL byte anywhere is refused: bash's source drops it, so pkg<NUL>ver=2 sets pkgver.

A column-0 assignment is read only when every line before the later of the two is on an
allowlist of plain top-level text:
- a comment: # at the start of the line, after optional spaces or tabs;
- a blank line: nothing, or only spaces or tabs;
- NAME=word, where NAME is a shell identifier and word holds no quote, $, \\, (, ), {, }, ;, &,
  |, <, >, backquote or whitespace;
- the lines of the pkgname=(…) array itself, which have their own rule.
Anything else before that point is refused, naming the line. On such a line bash could have
opened a function, a compound command, a continuation, a heredoc or a multi-line string, where
the assignment sets nothing at the top level. The reader refuses rather than models bash, and
a recipe that puts pkgname and pkgver first, as Plasma Fusion's do, passes.

The limit is after the assignments. bash can still set either name at run time, for example
with `declare pkg''ver=2` or `unset pkg\\ver`, which spell the name in a way no reading of the
text finds. The publish job's check-set.sh is the backstop: it compares this answer with the
name and version in every built package's .PKGINFO, so a PKGBUILD read wrongly refuses the set.
"""

import re

from .versions import NAME, PKGVER

# pkgname or pkgver as a word, with the $ or ${ before it and the } after it, if any.
_MENTION = re.compile(r"(\$\{|\$)?\b(pkgname|pkgver)\b(\})?")
_NAME = re.compile(NAME)
# A plain pkgver (makepkg refuses -, : and /), then at most a comment. bash starts a comment
# only at the start of a word: pkgver=1#x is 1#x.
_PKGVER = re.compile(rf"({PKGVER})(?:[ \t]+(?:#.*)?)?")
_AFTER_ARRAY = re.compile(r"(?:[ \t]+(?:#.*)?)?")
# bash's default IFS, which splits the words of pkgname=(…).
_IFS = re.compile(r"[ \t\n]+")
# A comment and a blank line as bash reads them: its only blanks are a space and a tab.
_COMMENT = re.compile(r"[ \t]*#")
_BLANK = re.compile(r"[ \t]*")
# The allowlist's NAME=word line.
_PLAIN_ASSIGNMENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*=[^'\"$\\(){};&|<>`\s]*")


class PkgbuildError(ValueError):
    """A PKGBUILD whose names or version cannot be read without running it."""


def _assignments(lines: list[str]) -> dict[str, int]:
    """The line index of the one top-level assignment of pkgname and of pkgver."""
    found: dict[str, int] = {}
    for i, line in enumerate(lines):
        if _COMMENT.match(line):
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


def _plain(line: str) -> bool:
    """Whether a line is on the allowlist: a comment, a blank line or NAME=word."""
    return bool(_BLANK.fullmatch(line) or _COMMENT.match(line)
                or _PLAIN_ASSIGNMENT.fullmatch(line))


def static_names_and_version(text: str) -> tuple[list[str], str]:
    """pkgname's words and pkgver, read without executing anything; PkgbuildError otherwise."""
    lines = text.split("\n")
    for i, line in enumerate(lines):
        if "\x00" in line:
            raise PkgbuildError(f"line {i + 1} holds a NUL byte, which bash's source drops")
    at = _assignments(lines)

    rest = "\n".join(lines[at["pkgname"]:])[len("pkgname="):]
    close = rest.find(")")
    if not rest.startswith("(") or close < 0:
        raise PkgbuildError("pkgname is not a plain array, pkgname=(…)")
    if not _AFTER_ARRAY.fullmatch(rest[close + 1:].split("\n", 1)[0]):
        raise PkgbuildError("more than pkgname=(…) on its closing line")
    # A column-0 assignment is top-level only if no line before it could have put it inside
    # something else: every line before the later of the two must be on the allowlist, or be
    # one of the pkgname=(…) array's own lines.
    array_lines = range(at["pkgname"], at["pkgname"] + rest[:close].count("\n") + 1)
    for i in range(max(at["pkgname"], at["pkgver"])):
        if i not in array_lines and not _plain(lines[i]):
            raise PkgbuildError(f"line {i + 1} is not plain top-level text (a comment, a blank "
                                "line or NAME=word), and comes before pkgname=(…) or pkgver=")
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
