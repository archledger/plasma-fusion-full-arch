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
                                        "updated_at", "number", "attempt"}, ...], one per
                                        attempt of a run
    recipes_ref                       "<commit>"
    open_reports                      ["<key>", ...]

A MANIFEST is a set.json under tests/fixtures ("set-157.json"), or one changed:
{"from": "set-157.json", "change": {"set": 160, "sources.kwin.tag": "v6.8.5-pf1"},
"pkgver": {"kwin-fusion": "6.8.5.pf1"}}. Each change sets the value at a dotted path whose
parents exist. Then every package is restamped at the set number (version and file name), with
its pkgver from "pkgver" or kept. manifest.load reads the result, so it is a valid set.json.
changed_manifest(M, change, pkgver) does the same to a loaded manifest M.
A RESOLUTION is {"ok": true, "unsatisfied": []} or {"ok": false, "unsatisfied": ["DEP", ...]}.

Every value has its type, never another that reads alike:
- R, a set number, is an integer from 101 (a JSON key "157" where a map is keyed by set);
  a run's number and attempt are integers from 1. true and false are booleans, never 0 or "false".
- <database> is a candidates database: plasma-fusion-full-candidates or plasma-fusion-full-beta.
- Commits are 40 lowercase hex, repositories owner/name, tags tag names (tags.is_tag_name).
- VERSION and discovery_floor are versions ([epoch:]pkgver[-pkgrel]), NAME a package name.
- A status's state is error, failure, pending or success, the states GitHub's API documents.
  Its description and target_url are text or null.
- A run's status and conclusion are among those the REST API's runs filter lists, and its
  conclusion may also be startup_failure. A run has a conclusion exactly when it is completed.
  It is updated (completed, when it is) no earlier than it was created, and each run number and
  attempt is given once.
- Times are like now. Text (a reason, context, title, report key) is never empty.

Any other key, a missing one, a key given twice or a value of another type is a ValueError.
Its message starts with the field's name.
"""

import json
import re
from dataclasses import fields
from datetime import datetime, timezone
from pathlib import Path

from arch_repo.decide import Branch, Resolution, Run, Status, WatchState
from arch_repo.manifest import (
    DB_BETA, DB_CANDIDATES, Manifest, Source, dump, load, load_records, no_repeated_keys,
)
from arch_repo.publish import DECIMAL, REPO, SHA
from arch_repo.tags import TagCheck, is_tag_name
from arch_repo.versions import NAME, upstream

FIXTURES = Path(__file__).resolve().parent / "fixtures"
STATE_DIR = FIXTURES / "state"
FIELDS = tuple(f.name for f in fields(WatchState))
TIME = "%Y-%m-%dT%H:%M:%SZ"
_NAME = re.compile(NAME)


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
    """The WatchState DATA describes (a state file's JSON). A value that is not of its field's
    type is a ValueError whose message starts with the field's name."""
    if not isinstance(data, dict):
        raise ValueError("a state is a JSON object")
    if "base" in data:
        data = _based(data, lambda base: _read(base, directory, ()))
    keys = set(data) - {"about"}
    if keys != set(FIELDS):
        raise ValueError(f"a state has exactly WatchState's fields: missing "
                         f"{sorted(set(FIELDS) - keys)}, not fields {sorted(keys - set(FIELDS))}")
    _named("about", _list_of(_str), data.get("about", []))
    return WatchState(**{name: _named(name, READERS[name], data[name]) for name in FIELDS})


# --- Values: each reader returns its value as WatchState holds it, or raises ValueError ---

def _named(name: str, read, value):
    try:
        return read(value)
    except ValueError as error:
        raise ValueError(f"{name}: {error}") from None


def _check(ok: bool, value, what: str):
    if not ok:
        raise ValueError(f"{value!r} is not {what}")
    return value


def _flag(value) -> bool:
    return _check(type(value) is bool, value, "true or false")


def _set_number(value) -> int:
    return _check(type(value) is int and value >= 101, value, "a set number (an integer, 101 up)")


def _count(value) -> int:
    return _check(type(value) is int and value >= 1, value, "a positive integer")


def _str(value) -> str:
    return _check(isinstance(value, str), value, "a string")


def _text(value) -> str:
    return _check(isinstance(value, str) and value != "", value, "a non-empty string")


def _commit(value) -> str:
    return _check(isinstance(value, str) and SHA.fullmatch(value) is not None, value,
                  "a full commit (40 lowercase hex)")


def _repo(value) -> str:
    return _check(isinstance(value, str) and REPO.fullmatch(value) is not None, value,
                  "a repository (owner/name)")


def _tag(value) -> str:
    return _check(isinstance(value, str) and is_tag_name(value), value, "a tag name")


def _version(value) -> str:
    _check(isinstance(value, str), value, "a version")
    upstream(value)  # ValueError for anything but [epoch:]pkgver[-pkgrel]
    return value


def _time_text(value) -> str:
    _time(value)
    return value


def _time(value) -> datetime:
    _check(isinstance(value, str), value, "a time like 2026-12-13T12:00:00Z")
    return datetime.strptime(value, TIME).replace(tzinfo=timezone.utc)


def _optional(read):
    return lambda value: None if value is None else read(value)


def _one_of(allowed: tuple[str, ...]):
    return lambda value: _check(value in allowed, value, f"one of {list(allowed)}")


def _list_of(read):
    def reader(values) -> list:
        _check(isinstance(values, list), values, "a list")
        return [_named(f"[{i}]", read, value) for i, value in enumerate(values)]
    return reader


def _map(read_key, read_value):
    def reader(d) -> dict:
        _check(isinstance(d, dict), d, "an object")
        return {read_key(key): _named(key, read_value, value) for key, value in d.items()}
    return reader


def _set_key(key: str) -> int:
    """A set number as a JSON object's key: "157"."""
    _check(DECIMAL.fullmatch(key) is not None and int(key) >= 101, key, "a set number (101 up)")
    return int(key)


def _record(fields: dict, make):
    """An object with exactly FIELDS, each read by its reader, made into MAKE(**values)."""
    def reader(entry):
        _check(isinstance(entry, dict), entry, f"an object of exactly {list(fields)}")
        missing, others = sorted(set(fields) - set(entry)), sorted(set(entry) - set(fields))
        if missing or others:
            raise ValueError(f"{entry!r} is not an object of exactly {list(fields)}: missing "
                             f"{missing}, not fields {others}")
        return make(**{key: _named(key, read, entry[key]) for key, read in fields.items()})
    return reader


def _resolution(value) -> Resolution:
    return _record({"ok": _flag, "unsatisfied": _list_of(_text)}, Resolution)(value)


def _run(**values) -> Run:
    if (values["status"] == "completed") != (values["conclusion"] is not None):
        raise ValueError(f"a run has a conclusion exactly when it is completed: this one is "
                         f"{values['status']} with conclusion {values['conclusion']!r}")
    if _time(values["updated_at"]) < _time(values["created_at"]):
        raise ValueError(f"updated at {values['updated_at']}, before it was created at "
                         f"{values['created_at']}")
    return Run(**values)


def _runs(entries) -> list:
    """Attempts of build.yml runs, each run number and attempt once."""
    runs = _list_of(_record(_RUN, _run))(entries)
    seen = set()
    for i, run in enumerate(runs):
        if (run.number, run.attempt) in seen:
            raise ValueError(f"[{i}]: run {run.number} attempt {run.attempt} twice")
        seen.add((run.number, run.attempt))
    return runs


def _keyed(read, key: tuple[str, ...], value: str, twice: str):
    """A list of objects into a map by the fields KEY, the rest of each read as VALUE; a key
    given twice is refused, TWICE saying why."""
    def reader(entries) -> dict:
        out = {}
        for i, entry in enumerate(_list_of(read)(entries)):
            k = tuple(entry.pop(name) for name in key)
            if k in out:
                raise ValueError(f"[{i}]: {k} twice: {twice}")
            out[k] = value(**entry)
        return out
    return reader


def _candidates(specs) -> dict:
    out = {}
    for m in _list_of(manifest_of)(specs):
        if m.set in out:
            raise ValueError(f"set {m.set} twice")
        out[m.set] = m
    return out


def _records_file(name) -> list:
    return load_records(_fixture_text(_text(name)))


GITHUB_STATUS_STATES = ("error", "failure", "pending", "success")
# A workflow run's status and conclusion, as the REST API's runs filter lists them
# (components.parameters.workflow-run-status), and startup_failure, which the run's check suite
# also gives (components.schemas.check-suite conclusion; REST API description 1.1.4).
RUN_STATUSES = ("queued", "in_progress", "completed", "requested", "waiting", "pending")
RUN_CONCLUSIONS = ("success", "failure", "neutral", "cancelled", "skipped", "timed_out",
                   "action_required", "stale", "startup_failure")
_STATUS = {"repo": _repo, "commit": _commit, "context": _text,
           "state": _one_of(GITHUB_STATUS_STATES), "description": _optional(_str),
           "target_url": _optional(_str), "created_at": _time_text}
_TAG = {"repo": _repo, "tag": _tag, "commit": _commit, "ok": _flag, "reason": _text}
_RUN = {"title": _text, "status": _one_of(RUN_STATUSES),
        "conclusion": _optional(_one_of(RUN_CONCLUSIONS)), "created_at": _time_text,
        "updated_at": _time_text, "number": _count, "attempt": _count}
_VERSIONS = _map(lambda name: _check(_NAME.fullmatch(name) is not None, name, "a package name"),
                 _optional(_version))
_MANIFEST = _optional(lambda spec: manifest_of(spec))

READERS = {
    "now": _time,
    "live": _MANIFEST,
    "live_previous": _MANIFEST,
    "current": _map(_one_of((DB_CANDIDATES, DB_BETA)), _set_number),
    "candidates": _candidates,
    "binding_errors": _map(_set_key, _text),
    "acknowledged": lambda values: set(_list_of(_set_number)(values)),
    "artifact_ok": _map(_set_key, _flag),
    "live_resolution": _optional(_resolution),
    "first_promote": _optional(_set_number),
    "candidate_resolution": _map(_set_key, _resolution),
    "records_table": _map(_commit, _records_file),
    "extra_versions": _VERSIONS,
    "testing_versions": _VERSIONS,
    "statuses": _keyed(_record(_STATUS, dict), ("repo", "commit", "context"), Status,
                       "give only the newest"),
    "tags": _keyed(_record(_TAG, dict), ("repo", "tag", "commit"), TagCheck,
                   "a tag is checked on its commit once"),
    "branches": _list_of(_record({"name": _text, "commit": _commit, "fork_ci_ok": _flag},
                                 Branch)),
    "discovery_floor": _optional(_version),
    "pf_release": _record({"repo": _repo, "commit": _commit, "tag": _optional(_tag)}, Source),
    "runs": _runs,
    "recipes_ref": _commit,
    "open_reports": lambda values: set(_list_of(_text)(values)),
}


def manifest_of(spec):
    """A MANIFEST: a fixture's set.json, or one changed."""
    if isinstance(spec, str):
        return load(_fixture_text(spec))
    if not (isinstance(spec, dict) and "from" in spec
            and set(spec) <= {"from", "change", "pkgver"}):
        raise ValueError(f"a manifest is a file name, or from with change and pkgver: {spec!r}")
    _named("from", _text, spec["from"])
    return _changed(json.loads(_fixture_text(spec["from"])), spec.get("change", {}),
                    spec.get("pkgver", {}))


def changed_manifest(m: Manifest, change: dict | None = None,
                     pkgver: dict | None = None) -> Manifest:
    """M changed and restamped as a MANIFEST's change and pkgver say: the decide tests'
    variants."""
    return _changed(json.loads(dump(m)), change or {}, pkgver or {})


def _changed(d: dict, change, pkgver) -> Manifest:
    _named("change", _map(_text, lambda value: value), change)
    _named("pkgver", _map(_text, _text), pkgver)
    for path, value in change.items():
        *parents, last = path.split(".")
        node = d
        for key in parents:
            if not isinstance(node, dict) or key not in node:
                raise ValueError(f"change {path}: no {key}")
            node = node[key]
        if not isinstance(node, dict):
            raise ValueError(f"change {path}: not a field of an object")
        node[last] = value
    pkgver = dict(pkgver)
    for p in d["packages"]:
        version = pkgver.pop(p["name"], p["version"].rsplit("-", 1)[0])
        p["version"] = f"{version}-{d['set']}"
        p["file"] = f"{p['name']}-{p['version']}-{p['arch']}.pkg.tar.zst"
    if pkgver:
        raise ValueError(f"pkgver: no package {sorted(pkgver)}")
    return load(json.dumps(d))


def _fixture_text(name: str) -> str:
    try:
        return (FIXTURES / name).read_text(encoding="utf-8")
    except OSError as error:
        raise ValueError(f"cannot read the fixture {name}: {error}") from None
