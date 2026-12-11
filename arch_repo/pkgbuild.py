# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""A PKGBUILD's package names and version, read as text with regular expressions only.

The publish job holds the signing key, so it never runs a recipe (makepkg sources a PKGBUILD as
bash). It reads only the plain forms: one top-level pkgname=(…) of plain words, possibly over
several lines, and one top-level pkgver=VERSION. A $, a backquote, a quote or a subshell in
either value is refused. So is any other line that names pkgname or pkgver other than as a plain
$name or ${name} reference: a second or indented assignment, +=, declare, printf -v, eval, a
pkgver() function, or an expansion such as ${pkgname[9]:=x}. A whole-line comment is exempt
only before the later of the two assignments, where the allowlist below keeps it a real comment.
After it, any plainly written mention is refused, comments included, since a "#" line there can
close a string or continue a command; and the text is also read with every backslash-newline
removed, so a name split over a continuation (pkg\\<newline>ver=2) is found too.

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

The limit is after the assignments. bash can still set either name through a spelling it builds
at run time, which no reading of the text finds: quote removal in a name (`declare
pkg''ver=2`, `unset pkg\\ver`), eval, or an expanded name. The publish job's check-set.sh is the
backstop: it compares this answer with the name and version in every built package's .PKGINFO,
so a PKGBUILD read wrongly refuses the set.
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


def _reference(m: re.Match) -> bool:
    """Whether a mention is a plain $name or ${name} reference, which changes nothing."""
    before, _, after = m.groups()
    return before == "$" or (before == "${" and after == "}")


def _assignments(lines: list[str]) -> dict[str, int]:
    """The line index of the one top-level assignment of pkgname and of pkgver."""
    found: dict[str, int] = {}
    for i, line in enumerate(lines):
        if _COMMENT.match(line):
            continue  # _check_joined reads comments after the assignments
        for m in _MENTION.finditer(line):
            if _reference(m):
                continue
            word = m.group(2)
            if m.start() != 0 or not line.startswith(word + "="):
                raise PkgbuildError(f"line {i + 1}: {word} outside a plain top-level {word}=")
            if word in found:
                raise PkgbuildError(f"line {i + 1}: a second {word}=")
            found[word] = i
    for word in ("pkgname", "pkgver"):
        if word not in found:
            raise PkgbuildError(f"no top-level {word}=")
    _check_joined(lines, found)
    return found


def _joined(lines: list[str]) -> list[tuple[int, str]]:
    """The lines with every backslash-newline removed, each with the index of its first line."""
    joined, start, parts = [], 0, []
    for i, line in enumerate(lines):
        if not parts:
            start = i
        if line.endswith("\\") and i + 1 < len(lines):
            parts.append(line[:-1])
            continue
        joined.append((start, "".join(parts) + line))
        parts = []
    return joined


def _check_joined(lines: list[str], found: dict[str, int]) -> None:
    """Refuse a mention hidden by a comment after the assignments or split by a continuation.

    A comment is exempt only before the later assignment, where the allowlist keeps it a real
    comment. After it, a "#" line can close a string or continue a command, so any mention but a
    reference is refused there, comments included. The text is read with every backslash-newline
    removed, which can only add mentions (pkg\\<newline>ver=2 is pkgver=2 to bash), and a mention
    is reported against the line where its continuation starts.
    """
    last = max(found.values())
    for start, line in _joined(lines):
        if start < last and _COMMENT.match(line):
            continue
        for m in _MENTION.finditer(line):
            if _reference(m):
                continue
            word = m.group(2)
            if m.start() == 0 and line.startswith(word + "=") and found[word] == start:
                continue  # the top-level assignment itself
            raise PkgbuildError(f"line {start + 1}: {word} named outside its top-level {word}=, "
                                "reading a comment after the assignments as code and joining "
                                "backslash-newlines")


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
