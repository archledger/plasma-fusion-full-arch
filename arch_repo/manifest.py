# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""A set's manifest, set.json (schema 1), and what it links and records.

load() checks every field and the rules between them, and names the field it refuses in a
ManifestError ("sources.kwin.commit: ..."). A set is kwin-fusion, the Plasma Fusion packages
(seven before 0.12.0, eight from 0.12.0 with plasma-fusion-launcherentry) and plasma-fusion-full,
all at pkgrel R, the set number. pins and built_against are pins.sh's output
(archledger/plasma-fusion, packaging/arch/full-repo/).
"""

import json
import re
from dataclasses import asdict, dataclass, fields
from datetime import datetime
from typing import Literal

from .tags import is_tag_name
from .versions import FULL, NAME, PKGVER, UPSTREAM, upstream, vercmp, within

# The pacman databases: live, and the candidates of extra or testing, and of kde-unstable.
DB_LIVE = "plasma-fusion-full"
DB_CANDIDATES = "plasma-fusion-full-candidates"
DB_BETA = "plasma-fusion-full-beta"

KINDS = ("candidate", "rebuild")
TARGETS = ("extra", "testing", "kde-unstable")
SIGNINGS = ("repo", "throwaway")
SOURCES = ("kwin", "plasma_fusion", "recipes")
# The compiled parts, each packaged as plasma-fusion-<part> and recording what it was built
# against in /usr/share/plasma-fusion/built-against/<part>. Sets before Plasma Fusion 0.12.0
# (#361) omit launcherentry; existing live and archived manifests keep those six parts, while
# new sets include all seven.
CORE_PARTS = ("decoration", "settings", "navigation", "quicklook", "copytext", "style")
OPTIONAL_PARTS = ("launcherentry",)
PARTS = (*CORE_PARTS, *OPTIONAL_PARTS)
SEVEN = ("plasma-fusion", *(f"plasma-fusion-{part}" for part in CORE_PARTS))
EIGHT = ("plasma-fusion", *(f"plasma-fusion-{part}" for part in PARTS))
SET_NAMES = ("kwin-fusion", *EIGHT, "plasma-fusion-full")
# pins.sh's "pins" keys; its "built_against" is a manifest field of its own.
PINS_KEYS = ("qt", "qt_modules", "plasma", "bounds", "plasma_deps", "plasma_watched",
             "plasma_group", "plasma_held_depends", "plasma_held_conflicts", "epoch", "so")
RECORD_MODES = ("exact", "pinned", "set", "ignore")

_NAME = re.compile(NAME)
_UPSTREAM = re.compile(UPSTREAM)
_FULL = re.compile(FULL)
_COMMIT = re.compile(r"[0-9a-f]{40}")
_REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9._-]+")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_IMAGE = re.compile(r"[a-z0-9][a-z0-9._/:-]*@sha256:[0-9a-f]{64}")
_RUN_URL = re.compile(
    r"https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+/actions/runs/[1-9][0-9]*")
_TIME = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_KEY = re.compile(r"[a-z][a-z0-9_]*")
# A record value: a version as the part's CMake found it, which never has an epoch (R20).
_RECORDED = re.compile(PKGVER)
_EXPECT_PAIR = re.compile(rf"({NAME})=({UPSTREAM})")


class ManifestError(ValueError):
    """A set.json or records.tsv that is not what schema 1 says; the message names the field."""


@dataclass(frozen=True)
class Source:
    repo: str  # owner/name
    commit: str  # 40 hex
    tag: str | None


@dataclass(frozen=True)
class Sources:
    kwin: Source
    plasma_fusion: Source
    recipes: Source


@dataclass(frozen=True)
class Package:
    name: str
    version: str  # pkgver-R
    arch: str
    file: str
    sha256: str


@dataclass(frozen=True)
class Approval:
    """A commit status a promotion relied on, copied into the published set.json."""

    repo: str
    commit: str
    context: str
    state: str
    description: str | None
    target_url: str | None
    created_at: str


@dataclass(frozen=True)
class Manifest:
    schema: int
    set: int
    kind: Literal["candidate", "rebuild"]
    target: Literal["extra", "testing", "kde-unstable"]
    built_from: Literal["commit", "tag"]
    signing: Literal["repo", "throwaway"]
    sources: Sources
    pins: dict
    built_against: dict[str, str]
    records: dict[str, dict[str, str]]  # part, then key, then value
    linked: dict[str, str]  # Arch package, then its upstream version
    image: str
    packages: list[Package]
    run_url: str
    built_at: str
    approval: list[Approval]  # empty when built; filled by a promotion


@dataclass(frozen=True)
class LinkGaps:
    """What the set links that a repository has older or lacks (behind) or has newer (past),
    as (package, built, available)."""

    behind: list[tuple[str, str, str | None]]
    past: list[tuple[str, str, str | None]]


@dataclass(frozen=True)
class RecordRow:
    """A row of plasma-fusion's records.tsv: part (or * for every part), key, package, mode."""

    part: str
    key: str
    package: str
    mode: Literal["exact", "pinned", "set", "ignore"]


def candidate_db(target: str) -> str:
    """The candidates database of a target."""
    if target in ("extra", "testing"):
        return DB_CANDIDATES
    if target == "kde-unstable":
        return DB_BETA
    raise ValueError(f"no candidates database for target {target!r}")


def _fail(where: str, problem: str):
    raise ManifestError(f"{where}: {problem}")


def no_repeated_keys(pairs: list[tuple[str, object]]) -> dict:
    """json.loads' object_pairs_hook: a JSON object that gives a key twice is a ManifestError.

    json.loads alone keeps the last value, which a reader with another rule could read apart.
    """
    d = {}
    for key, value in pairs:
        if key in d:
            _fail(key, "given twice")
        d[key] = value
    return d


def _keys(d: object, expected: tuple[str, ...], where: str) -> dict:
    if not isinstance(d, dict):
        _fail(where or "set.json", "not a JSON object")
    prefix = f"{where}." if where else ""
    for key in expected:
        if key not in d:
            _fail(prefix + key, "missing")
    for key in d:
        if key not in expected:
            _fail(prefix + key, "not a field of schema 1")
    return d


def _match(value: object, pattern: re.Pattern, where: str, what: str) -> str:
    if not isinstance(value, str) or not pattern.fullmatch(value):
        _fail(where, f"{value!r} is not {what}")
    return value


def _time(value: object, where: str) -> str:
    """A UTC time as GitHub writes it, 2026-12-11T06:00:00Z, that is a real date and time."""
    try:
        if not (isinstance(value, str) and _TIME.fullmatch(value)):
            raise ValueError
        datetime.strptime(value, "%Y-%m-%dT%H:%M:%SZ")
    except ValueError:
        _fail(where, f"{value!r} is not a UTC time like 2026-12-11T06:00:00Z")
    return value


def _names(value: object, where: str, nonempty: bool = False) -> list[str]:
    if not isinstance(value, list) or (nonempty and not value):
        _fail(where, "not a list of package names" + (" with at least one" if nonempty else ""))
    for i, name in enumerate(value):
        _match(name, _NAME, f"{where}[{i}]", "a package name")
    if len(set(value)) != len(value):
        _fail(where, "a name more than once")
    return value


def _versions(value: object, where: str) -> dict[str, str]:
    """A non-empty map of package names to upstream versions."""
    if not isinstance(value, dict) or not value:
        _fail(where, "empty or not a map of package names to upstream versions")
    for name, version in value.items():
        _match(name, _NAME, where, "a package name")
        _match(version, _UPSTREAM, f"{where}.{name}", "an upstream version ([epoch:]pkgver)")
    return value


def _sources(value: object) -> Sources:
    _keys(value, SOURCES, "sources")
    out = {}
    for name in SOURCES:
        where = f"sources.{name}"
        s = _keys(value[name], ("repo", "commit", "tag"), where)
        _match(s["repo"], _REPO, f"{where}.repo", "owner/name")
        _match(s["commit"], _COMMIT, f"{where}.commit", "a full commit (40 lowercase hex)")
        if s["tag"] is not None and not (isinstance(s["tag"], str) and is_tag_name(s["tag"])):
            _fail(f"{where}.tag", f"{s['tag']!r} is not a tag name")
        out[name] = Source(**s)
    return Sources(**out)


def _pins(value: object) -> dict:
    p = _keys(value, PINS_KEYS, "pins")
    _match(p["qt"], _UPSTREAM, "pins.qt", "an upstream version")
    if "qt6-base" not in _names(p["qt_modules"], "pins.qt_modules", nonempty=True):
        _fail("pins.qt_modules", "no qt6-base")
    _match(p["plasma"], _UPSTREAM, "pins.plasma", "an upstream version")
    bounds = p["bounds"]
    if not isinstance(bounds, list) or len(bounds) != 2:
        _fail("pins.bounds", "not [min, max]")
    for i, bound in enumerate(bounds):
        _match(bound, _UPSTREAM, f"pins.bounds[{i}]", "an upstream version")
    # In pacman's order, or every within() of the series is false. pins.plasma is the version
    # pins.sh derives the bounds from (plasma-workspace's), so it lies inside them.
    low, high = bounds
    if vercmp(low, high) >= 0:
        _fail("pins.bounds", f"{bounds!r}: min is not below max (vercmp)")
    if not within(p["plasma"], (low, high)):
        _fail("pins.plasma", f"{p['plasma']} is outside pins.bounds [{low}, {high})")
    group = _versions(p["plasma_group"], "pins.plasma_group")
    held = set(_names(p["plasma_held_depends"], "pins.plasma_held_depends"))
    conflicts = set(_names(p["plasma_held_conflicts"], "pins.plasma_held_conflicts"))
    if held & conflicts:
        _fail("pins.plasma_held_depends", f"{sorted(held & conflicts)} also in "
              "pins.plasma_held_conflicts: a member is held one way")
    members, listed = set(group) - {"kwin"}, held | conflicts
    if listed != members:
        _fail("pins.plasma_held_depends, pins.plasma_held_conflicts",
              f"together not the plasma group without kwin (unheld: {sorted(members - listed)}, "
              f"not members: {sorted(listed - members)})")
    for key in ("plasma_deps", "plasma_watched"):
        outside = set(_names(p[key], f"pins.{key}")) - held
        if outside:
            _fail(f"pins.{key}", f"{sorted(outside)} not in pins.plasma_held_depends")
    epochs = {name: v.split(":", 1)[0] for name, v in group.items() if ":" in v}
    if p["epoch"] != epochs:
        _fail("pins.epoch", f"{p['epoch']!r} is not the group members' own epochs {epochs!r}")
    so = p["so"]
    if not isinstance(so, dict):
        _fail("pins.so", "not a map of packages to sonames")
    for name, sonames in so.items():
        _match(name, _NAME, "pins.so", "a package name")
        _names(sonames, f"pins.so.{name}")
    return p


def _records(value: object) -> dict[str, dict[str, str]]:
    if not isinstance(value, dict):
        _fail("records", "not a map of parts to their records")
    missing = [part for part in CORE_PARTS if part not in value]
    others = [part for part in value if part not in PARTS]
    if missing or others:
        _fail("records", f"the core parts are {list(CORE_PARTS)} (optional: "
              f"{list(OPTIONAL_PARTS)}): missing {missing}, not parts {others}")
    for part, record in value.items():
        if not isinstance(record, dict) or not record:
            _fail(f"records.{part}", "empty or not a map of keys to versions")
        for key, version in record.items():
            _match(key, _KEY, f"records.{part}", "a record key")
            _match(version, _RECORDED, f"records.{part}.{key}",
                   "a version without an epoch (a record never carries one: ruling R20)")
    return value


def _expected_packages(records: dict[str, dict[str, str]]) -> tuple[str, ...]:
    """The package names expected for a set whose compiled parts are RECORDS' keys."""
    return ("kwin-fusion", "plasma-fusion",
            *(f"plasma-fusion-{part}" for part in PARTS if part in records),
            "plasma-fusion-full")


def _packages(value: object, r: int, expected: tuple[str, ...]) -> list[Package]:
    if not isinstance(value, list):
        _fail("packages", "not a list")
    out = []
    for i, p in enumerate(value):
        where = f"packages[{i}]"
        _keys(p, tuple(f.name for f in fields(Package)), where)
        name = _match(p["name"], _NAME, f"{where}.name", "a package name")
        version = _match(p["version"], _FULL, f"{where}.version", "a version with a pkgrel")
        if version.rsplit("-", 1)[1] != str(r):
            _fail(f"{where}.version", f"{version} is not at the set's pkgrel {r}")
        if p["arch"] not in ("x86_64", "any"):
            _fail(f"{where}.arch", f"{p['arch']!r} is not x86_64 or any")
        file = f"{name}-{version}-{p['arch']}.pkg.tar.zst"
        if p["file"] != file:
            _fail(f"{where}.file", f"{p['file']!r} is not {file}")
        _match(p["sha256"], _SHA256, f"{where}.sha256", "a sha256 (64 lowercase hex)")
        out.append(Package(**p))
    names = [p.name for p in out]
    twice = sorted({n for n in names if names.count(n) > 1})
    missing = [n for n in expected if n not in names]
    others = [n for n in names if n not in expected]
    if twice or missing or others:
        _fail("packages", "not exactly kwin-fusion, the Plasma Fusion packages and "
              f"plasma-fusion-full: missing {missing}, more than once {twice}, "
              f"not of a set {others}")
    return out


def _approval(value: object) -> list[Approval]:
    if not isinstance(value, list):
        _fail("approval", "not a list")
    out = []
    for i, a in enumerate(value):
        where = f"approval[{i}]"
        _keys(a, tuple(f.name for f in fields(Approval)), where)
        _match(a["repo"], _REPO, f"{where}.repo", "owner/name")
        _match(a["commit"], _COMMIT, f"{where}.commit", "a full commit (40 lowercase hex)")
        if not isinstance(a["context"], str) or not a["context"]:
            _fail(f"{where}.context", "empty or not a string")
        if a["state"] != "success":
            _fail(f"{where}.state", f"{a['state']!r}: only a success approves")
        for key in ("description", "target_url"):
            if a[key] is not None and not isinstance(a[key], str):
                _fail(f"{where}.{key}", "not a string or null")
        _time(a["created_at"], f"{where}.created_at")
        out.append(Approval(**a))
    return out


def load(text: str) -> Manifest:
    """Read and check a set.json; raises ManifestError naming the field it refuses."""
    try:
        d = json.loads(text, object_pairs_hook=no_repeated_keys)
    except json.JSONDecodeError as e:
        raise ManifestError(f"set.json: not JSON ({e})") from None
    _keys(d, tuple(f.name for f in fields(Manifest)), "")
    if type(d["schema"]) is not int or d["schema"] != 1:
        _fail("schema", f"{d['schema']!r}: this reader knows schema 1")
    r = d["set"]
    if type(r) is not int or r < 101:
        _fail("set", f"{r!r} is not a set number (build.yml's run number + 100, from 101)")
    kind, target, built_from, signing = d["kind"], d["target"], d["built_from"], d["signing"]
    for key, allowed in (("kind", KINDS), ("target", TARGETS), ("built_from", ("commit", "tag")),
                         ("signing", SIGNINGS)):
        if d[key] not in allowed:
            _fail(key, f"{d[key]!r} is not one of {list(allowed)}")
    sources = _sources(d["sources"])
    if kind == "candidate" and built_from != "commit":
        _fail("built_from", "a candidate is built from its commits")
    if kind == "rebuild":
        # The only build that goes straight to live.
        if target != "extra":
            _fail("target", f"a rebuild is built against extra, not {target}")
        if built_from != "tag":
            _fail("built_from", "a rebuild is built from the owner's signed tags")
        for name in ("kwin", "plasma_fusion"):
            if getattr(sources, name).tag is None:
                _fail(f"sources.{name}.tag", "a rebuild is built from the owner's signed tag")
        if signing != "repo":
            _fail("signing", "a rebuild goes to live, which only the repository key signs")
    if sources.kwin.tag is None:
        _fail("sources.kwin.tag", "every set names the fork's tag: kwin-fusion's version")
    pins = _pins(d["pins"])
    built_against = _versions(d["built_against"], "built_against")
    pinned = set(pins["qt_modules"]) | set(pins["plasma_held_depends"])
    if set(built_against) != pinned:
        _fail("built_against", "not every pins.qt_modules and pins.plasma_held_depends name, "
              f"and only those: missing {sorted(pinned - set(built_against))}, "
              f"others {sorted(set(built_against) - pinned)}")
    records = _records(d["records"])
    linked = _versions(d["linked"], "linked")
    image = _match(d["image"], _IMAGE, "image", "an image by digest (…@sha256:<64 hex>)")
    packages = _packages(d["packages"], r, _expected_packages(records))
    run_url = _match(d["run_url"], _RUN_URL, "run_url",
                     "https://github.com/OWNER/NAME/actions/runs/<id>")
    built_at = _time(d["built_at"], "built_at")
    approval = _approval(d["approval"])
    return Manifest(schema=1, set=r, kind=kind, target=target, built_from=built_from,
                    signing=signing, sources=sources, pins=pins, built_against=built_against,
                    records=records, linked=linked, image=image, packages=packages,
                    run_url=run_url, built_at=built_at, approval=approval)


def dump(m: Manifest) -> str:
    """set.json's text: the fields in schema order, two-space indented, ending in a newline."""
    return json.dumps(asdict(m), indent=2) + "\n"


def same_sources(a: Manifest, b: Manifest) -> bool:
    """Whether two sets were built from the same three commits (kwin, Plasma Fusion, recipes)."""
    return all(getattr(a.sources, n).commit == getattr(b.sources, n).commit for n in SOURCES)


def expect_text(d: dict[str, str]) -> str:
    """The one text form of expect: NAME=VERSION sorted by name, single spaces, each version
    upstream (epoch kept, pkgrel dropped); no expectation is the empty string."""
    for name in d:
        if not _NAME.fullmatch(name):
            raise ValueError(f"expect: {name!r} is not a package name")
    return " ".join(f"{name}={upstream(d[name])}" for name in sorted(d))


def parse_expect(text: str) -> dict[str, str]:
    """The map expect_text() wrote; ValueError on any other text."""
    if text == "":
        return {}
    out = {}
    for pair in text.split(" "):
        m = _EXPECT_PAIR.fullmatch(pair)
        if not m:
            raise ValueError(f"expect: {pair!r} is not NAME=VERSION (an upstream version)")
        out[m.group(1)] = m.group(2)
    if expect_text(out) != text:
        raise ValueError(f"expect: {text!r} is not NAME=VERSION pairs, each name once, sorted by "
                         "name and joined by single spaces")
    return out


def link_gaps(m: Manifest, versions: dict[str, str | None]) -> LinkGaps:
    """Each package the set links against what a repository has (versions; None, or no entry,
    when it lacks the package), compared as upstream versions, so a pkgrel bump is no gap."""
    behind, past = [], []
    for name in sorted(m.linked):
        built, available = m.linked[name], versions.get(name)
        if available is None:
            behind.append((name, built, None))
            continue
        available = upstream(available)
        order = vercmp(available, built)
        if order < 0:
            behind.append((name, built, available))
        elif order > 0:
            past.append((name, built, available))
    return LinkGaps(behind=behind, past=past)


def load_records(text: str) -> list[RecordRow]:
    """plasma-fusion's records.tsv: tab-separated part, key, package and mode per line."""
    rows: list[RecordRow] = []
    seen: dict[tuple[str, str], tuple[int, str]] = {}  # (part, key) -> (line, its row's part)
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.startswith("#"):
            continue
        columns = line.split("\t")
        where = f"records.tsv:{number}"
        if len(columns) != 4:
            _fail(where, "not four tab-separated columns (part, key, package, mode)")
        part, key, package, mode = columns
        if part != "*" and part not in PARTS:
            _fail(where, f"{part!r} is not one of the parts {list(PARTS)} or *")
        if not _KEY.fullmatch(key) or not _NAME.fullmatch(package):
            _fail(where, f"{key!r} {package!r} is not a record key and a package name")
        if mode not in RECORD_MODES:
            _fail(where, f"{mode!r} is not one of {list(RECORD_MODES)}")
        # A * row covers its key in every part, so it overlaps any other row for that key.
        for covered in (PARTS if part == "*" else (part,)):
            if (covered, key) in seen:
                line, other = seen[covered, key]
                star = " (a * row covers its key in every part)" if "*" in (part, other) else ""
                _fail(where, f"the {part} {key} row overlaps records.tsv:{line} on "
                      f"{covered} {key}{star}")
            seen[covered, key] = (number, part)
        rows.append(RecordRow(part, key, package, mode))
    return rows


def stale_records(m: Manifest, table: list[RecordRow],
                  versions: dict[str, str | None]) -> list[tuple[str, str, str, str]]:
    """(part, key, recorded, available) for each exact row whose recorded value differs from the
    upstream version of its package in versions, without its epoch. A None version (the package
    is gone from that repository) is skipped; a package missing from versions is a KeyError."""
    out = []
    for row in table:
        if row.mode != "exact":
            continue
        available = versions[row.package]
        if available is None:
            continue
        # Ruling R20: a record is the library's own version as the part's CMake found it
        # (KDecoration3's, say), which never carries Arch's epoch. So the epoch is dropped
        # before comparing, or an epoch alone would read as a move forever, and the version
        # reported is the one a rebuild would record.
        available = upstream(available).split(":")[-1]
        for part in (m.records if row.part == "*" else [row.part]):
            recorded = m.records.get(part, {}).get(row.key)
            if recorded is not None and recorded != available:
                out.append((part, row.key, recorded, available))
    return out
