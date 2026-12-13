# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Watch states for the decide tests: load_state(NAME) reads tests/fixtures/state/NAME.json.

A state file is one JSON object with every field of arch_repo.decide.WatchState, written as
below, and "about", a list of lines saying what the state is for. With "base": NAME it starts
from state NAME instead, and each field it gives replaces the base's as a whole. Tests change a
loaded state with dataclasses.replace.

    now                               "2026-12-13T12:00:00Z", UTC as GitHub writes times
    live, live_previous               null or a MANIFEST
    candidates                        [MANIFEST, ...], keyed by their set numbers
    current                           {"<database>": R}
    binding_errors                    {"R": "reason"}
    acknowledged                      [R, ...]
    artifact_ok                       {"R": true or false}
    live_resolution                   null or a RESOLUTION
    candidate_resolution              {"R": RESOLUTION}
    first_promote                     null or R
    records_table                     {"<recipes commit>": "<a records.tsv under tests/fixtures>"}
    extra_versions, testing_versions  {"NAME": "VERSION" or null}
    statuses                          [{"repo", "commit", "context", "state", "description",
                                        "target_url", "created_at"}, ...]
    tags                              [{"repo", "tag", "commit", "ok", "reason"}, ...]
    branches                          [{"name", "commit", "fork_ci_ok"}, ...]
    discovery_floor                   null or "X.Y.Z.pfN"
    pf_release                        {"repo", "commit", "tag"}
    runs                              [{"title", "status", "conclusion", "created_at",
                                        "number", "attempt"}, ...]
    recipes_ref                       "<commit>"
    open_reports                      ["<key>", ...]

A MANIFEST is a set.json under tests/fixtures ("set-157.json"), or one changed:
{"from": "set-157.json", "change": {"set": 160, "sources.kwin.tag": "v6.8.5-pf1"},
"pkgver": {"kwin-fusion": "6.8.5.pf1"}}. Each change sets the value at a dotted path whose
parents exist. Then every package is restamped at the set number (version and file name), with
its pkgver from "pkgver" or kept. manifest.load reads the result, so it is a valid set.json.
A RESOLUTION is {"ok": true, "unsatisfied": []} or {"ok": false, "unsatisfied": ["DEP", ...]}.

Any other key, a missing one, a key given twice or a malformed value is a ValueError.
"""

import json
from dataclasses import fields
from datetime import datetime, timezone
from pathlib import Path

from arch_repo.decide import Branch, Resolution, Run, Status, WatchState
from arch_repo.manifest import Source, load, load_records, no_repeated_keys
from arch_repo.publish import DECIMAL
from arch_repo.tags import TagCheck

FIXTURES = Path(__file__).resolve().parent / "fixtures"
STATE_DIR = FIXTURES / "state"
FIELDS = tuple(f.name for f in fields(WatchState))
TIME = "%Y-%m-%dT%H:%M:%SZ"


def load_state(name: str, directory: Path = STATE_DIR) -> WatchState:
    return state_of(_read(name, directory, ()), directory)


def _read(name: str, directory: Path, seen: tuple[str, ...]) -> dict:
    """NAME's fields, its base's filled in."""
    if name in seen:
        raise ValueError(f"state {name}: its bases lead back to it")
    try:
        text = (directory / f"{name}.json").read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"state {name}: {error}") from None
    data = json.loads(text, object_pairs_hook=no_repeated_keys)
    if isinstance(data, dict) and "base" in data:
        data = _based(data, lambda base: _read(base, directory, (*seen, name)))
    return data


def _based(data: dict, read) -> dict:
    base = read(data["base"])
    unknown = set(data) - {"base", "about", *FIELDS}
    if unknown:
        raise ValueError(f"not a field of a state: {sorted(unknown)}")
    return base | {k: v for k, v in data.items() if k != "base"}


def state_of(data: dict, directory: Path = STATE_DIR) -> WatchState:
    """The WatchState DATA describes (a state file's JSON)."""
    if not isinstance(data, dict):
        raise ValueError("a state is a JSON object")
    if "base" in data:
        data = _based(data, lambda base: _read(base, directory, ()))
    keys = set(data) - {"about"}
    if keys != set(FIELDS):
        raise ValueError(f"a state has exactly WatchState's fields: missing "
                         f"{sorted(set(FIELDS) - keys)}, not fields {sorted(keys - set(FIELDS))}")
    about = data.get("about", [])
    if not (isinstance(about, list) and all(isinstance(line, str) for line in about)):
        raise ValueError("about is a list of lines")
    candidates = {}
    for spec in data["candidates"]:
        m = manifest_of(spec)
        if m.set in candidates:
            raise ValueError(f"candidates: set {m.set} twice")
        candidates[m.set] = m
    statuses = {}
    for entry in data["statuses"]:
        s = _exactly(entry, ("repo", "commit", "context", "state", "description", "target_url",
                             "created_at"), "a status")
        key = (s.pop("repo"), s.pop("commit"), s.pop("context"))
        if key in statuses:
            raise ValueError(f"statuses: {key} twice: give only the newest")
        _time(s["created_at"])
        statuses[key] = Status(**s)
    tags = {}
    for entry in data["tags"]:
        t = _exactly(entry, ("repo", "tag", "commit", "ok", "reason"), "a tag check")
        key = (t["repo"], t["tag"], t["commit"])
        if key in tags:
            raise ValueError(f"tags: {key} twice")
        tags[key] = TagCheck(t["ok"], t["reason"])
    runs = []
    for entry in data["runs"]:
        r = _exactly(entry, ("title", "status", "conclusion", "created_at", "number", "attempt"),
                     "a run")
        _time(r["created_at"])
        runs.append(Run(**r))
    return WatchState(
        now=_time(data["now"]),
        live=None if data["live"] is None else manifest_of(data["live"]),
        live_previous=None if data["live_previous"] is None else manifest_of(data["live_previous"]),
        current=dict(data["current"]),
        candidates=candidates,
        binding_errors=_by_set(data["binding_errors"]),
        acknowledged=set(data["acknowledged"]),
        artifact_ok=_by_set(data["artifact_ok"]),
        live_resolution=(None if data["live_resolution"] is None
                         else _resolution(data["live_resolution"])),
        first_promote=data["first_promote"],
        candidate_resolution={n: _resolution(r)
                              for n, r in _by_set(data["candidate_resolution"]).items()},
        records_table={commit: load_records((FIXTURES / name).read_text(encoding="utf-8"))
                       for commit, name in data["records_table"].items()},
        extra_versions=dict(data["extra_versions"]),
        testing_versions=dict(data["testing_versions"]),
        statuses=statuses,
        tags=tags,
        branches=[Branch(**_exactly(b, ("name", "commit", "fork_ci_ok"), "a branch"))
                  for b in data["branches"]],
        discovery_floor=data["discovery_floor"],
        pf_release=Source(**_exactly(data["pf_release"], ("repo", "commit", "tag"), "pf_release")),
        runs=runs,
        recipes_ref=data["recipes_ref"],
        open_reports=set(data["open_reports"]),
    )


def manifest_of(spec):
    """A MANIFEST: a fixture's set.json, or one changed."""
    if isinstance(spec, str):
        return load((FIXTURES / spec).read_text(encoding="utf-8"))
    if not (isinstance(spec, dict) and "from" in spec
            and set(spec) <= {"from", "change", "pkgver"}):
        raise ValueError(f"a manifest is a file name, or from with change and pkgver: {spec!r}")
    d = json.loads((FIXTURES / spec["from"]).read_text(encoding="utf-8"))
    for path, value in spec.get("change", {}).items():
        *parents, last = path.split(".")
        node = d
        for key in parents:
            if not isinstance(node, dict) or key not in node:
                raise ValueError(f"change {path}: no {key}")
            node = node[key]
        if not isinstance(node, dict):
            raise ValueError(f"change {path}: not a field of an object")
        node[last] = value
    pkgver = dict(spec.get("pkgver", {}))
    for p in d["packages"]:
        version = pkgver.pop(p["name"], p["version"].rsplit("-", 1)[0])
        p["version"] = f"{version}-{d['set']}"
        p["file"] = f"{p['name']}-{p['version']}-{p['arch']}.pkg.tar.zst"
    if pkgver:
        raise ValueError(f"pkgver: no package {sorted(pkgver)}")
    return load(json.dumps(d))


def _exactly(entry: object, keys: tuple[str, ...], what: str) -> dict:
    if not isinstance(entry, dict) or set(entry) != set(keys):
        raise ValueError(f"{what} has exactly {list(keys)}: {entry!r}")
    return dict(entry)


def _by_set(d: dict) -> dict:
    """A map keyed by set numbers, written as JSON's string keys."""
    for key in d:
        if not DECIMAL.fullmatch(key):
            raise ValueError(f"{key!r} is not a set number")
    return {int(key): value for key, value in d.items()}


def _resolution(r: object) -> Resolution:
    return Resolution(**_exactly(r, ("ok", "unsatisfied"), "a resolution"))


def _time(text: object) -> datetime:
    if not isinstance(text, str):
        raise ValueError(f"{text!r} is not a time like 2026-12-13T12:00:00Z")
    return datetime.strptime(text, TIME).replace(tzinfo=timezone.utc)
