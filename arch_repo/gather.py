# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""What the watch reads: state(now, first_promote) is the WatchState decide.decide takes (Task 11).

It only reads: GitHub through gh, Arch through bin/resolve.sh and bin/arch-versions.sh, and the
owner's tags through tags.verify_tag. A set is read with the functions bin/promote.sh reads it
with (A6), so the two cannot read one differently.

- live: the newest published live-<P>, GitHub's latest, verified against the pinned repository key
  (promote.read_live). live_previous, the newest live release below it that is no Qt rebuild,
  is read only when live is a rebuild: decide reads it for nothing else (rule 4's report). Each
  release it walks back over, rebuilds included, is verified the same way (R79).
- Every set-<R>.json on candidates, from the complete asset listing. A throwaway trial set is
  skipped. Any other is kept only with its verified binding (promote.candidate_files, record_of,
  check_binding, check_pf_tag), else its number and why go to binding_errors. Then its artifact
  by the signed ID and its run attempt by the signed attempt (promote.check_upload): artifact_ok
  is false only when the artifact is confirmed expired or gone, and metadata that is not the
  signed upload is a binding error.
- abandoned-sets.json (below): each set it names for this repository stays a binding error,
  whatever its assets, and is acknowledged while the four it records match the listing exactly.
- For live and each set whose artifact is there: records.tsv at its recipes commit (left out when
  GitHub has no such file there or it is no valid table), its resolution against [extra] (live
  from its signed database, a set from its own set-<R>.db saved as c<R>.db), and the newest
  full-profile/arch and full-profile/fedora status of each of its three commits.
- [extra]'s versions of plasma-workspace, which every build needs (decide builds only in its Plasma
  series), of what is asked for those sets (promote.names) and of live's held conflicts (A2);
  testing's versions of live's exact and ignore packages.
- The owner's tags of live and every verified set; current-<database>.json; the fork's candidate/*
  branches, each with whether the newest fork CI push run on its head succeeded; every attempt of
  every build.yml run; the watch's open reports; recipes.ref; and, without live, the latest
  Plasma Fusion release, its tag kept only when it verifies on its commit.

Every read that fails raises, and so does a probe that fails or answers incompletely: an API error
proves nothing, not absence, expiry or an invalid binding, so nothing is decided on it.

abandoned-sets.json, on protected main and changed only by review, is a JSON list of

    {"repository": "OWNER/NAME", "set": R, "reason": "...",
     "assets": {"set-R.json": ASSET, "set-R.db": ASSET, "artifact-R.json": ASSET,
                "artifact-R.json.sig": ASSET},
     "replacement": {"set": N, "binding_sha256": "<64 hex>", "evidence": "..."}}

where ASSET is {"id": ID, "sha256": "<64 hex>"}, or null for an asset confirmed absent. N > R is
the replacement and binding_sha256 the SHA-256 of its artifact-N.json, both verified at review;
the watch compares only the four assets.
"""

import json
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

from .decide import Branch, Resolution, Run, Status, WatchState
from .github import GhError, decode, gh, pages, positive_int, release_bytes
from .live import Verifier, published_live, release_list
from .livecheck import download_baseline, extra_versions
from .livegate import ARCH_LANE, FEDORA_LANE, pkgver
from .manifest import (
    DB_BETA, DB_CANDIDATES, DB_LIVE, Manifest, RecordRow, Source, candidate_db, load,
    load_records, no_repeated_keys,
)
from .promote import (
    LOST, RAW, REFUSED, Refusal, candidate_files, candidates_inventory, check_binding,
    check_pf_tag, check_upload, created, names, read_live, record_of, resolution,
)
from .publish import KWIN_REPO, PF_REPO, ROOT, SHA, SHA256, text
from .publish import REPO as OWNER_NAME
from .tags import RELEASE_FPR, is_tag_name, verify_tag

REPO = "archledger/plasma-fusion-full-arch"
KEYS = ROOT / "keys"  # FINGERPRINT and plasma-fusion-full-arch.asc, the repository key
RELEASE_KEY = ROOT / "keys/release-signing-key.asc"  # the owner's, for the tags
ABANDONED = ROOT / "abandoned-sets.json"
RECORDS = "packaging/arch/full-repo/records.tsv"
FORK_CI = "fork-ci.yml"  # archledger/kwin's workflow "fork CI"
LANES = (ARCH_LANE, FEDORA_LANE)
_SET_FILE = re.compile(r"set-([1-9][0-9]*)\.json")
_MARKER = re.compile(r"<!-- arch-repo:([a-z0-9][a-z0-9.-]*) -->")  # github.report's first line


def state(now: datetime, first_promote: int | None) -> WatchState:
    """Everything decide reads, at NOW, with the owner's FIRST_PROMOTE or None."""
    releases = f"repos/{REPO}/releases"
    with tempfile.TemporaryDirectory(prefix="gather-") as tmp:
        scratch = Path(tmp)
        home = scratch / "gnupg"
        home.mkdir(mode=0o700)
        verifier = Verifier(KEYS, home)
        found = read_live(REPO, verifier, scratch / "live")
        baseline = found[0] if found else None
        live = baseline.manifest if baseline else None
        previous = None
        if live is not None and live.kind == "rebuild":
            previous = _previous(releases, live.set, verifier, scratch / "previous")
        inventory = candidates_inventory(releases)
        abandoned = _abandoned()
        sets = _sets(releases, inventory, abandoned, verifier, scratch)
        ready = [m for n, m in sorted(sets.candidates.items()) if sets.artifact_ok[n]]
        read = ([live] if live else []) + ready
        tables: dict[str, list[RecordRow] | None] = {}
        for m in read:
            recipes = m.sources.recipes
            if recipes.commit not in tables:
                tables[recipes.commit] = _table(recipes)
        asked = {"plasma-workspace"}
        for m in read:
            asked |= names(m, tables[m.sources.recipes.commit] or [])
        if live is not None:
            asked |= set(live.pins["plasma_held_conflicts"])
        extra = extra_versions(sorted(asked), [])
        testing = {}
        live_rows = tables[live.sources.recipes.commit] if live else None
        packages = sorted({r.package for r in live_rows or [] if r.mode in ("exact", "ignore")})
        if packages:
            testing = extra_versions(packages, [], "testing")
        live_resolution = None
        if baseline is not None:
            live_resolution = _resolution(baseline.files[f"{DB_LIVE}.db"], scratch / "live-db",
                                          DB_LIVE)
        candidate_resolution = {m.set: _resolution(sets.databases[m.set], scratch / f"c{m.set}",
                                                   f"c{m.set}") for m in ready}
        if live is not None:
            floor = pkgver(live, "kwin-fusion")
        elif sets.newest in sets.candidates:
            floor = pkgver(sets.candidates[sets.newest], "kwin-fusion")
        else:
            floor = None
        recipes_ref = text(ROOT / "recipes.ref").strip()
        if not SHA.fullmatch(recipes_ref):
            raise ValueError("recipes.ref is not a full commit")
        return WatchState(
            now=now, live=live, live_previous=previous,
            current=_current(releases, inventory), candidates=sets.candidates,
            binding_errors=sets.errors,
            acknowledged={n for n, entry in abandoned.items() if _matches(entry, inventory)},
            artifact_ok=sets.artifact_ok, live_resolution=live_resolution,
            first_promote=first_promote, candidate_resolution=candidate_resolution,
            records_table={c: rows for c, rows in tables.items() if rows is not None},
            extra_versions=extra, testing_versions=testing, statuses=_statuses(read),
            tags=_tags(([live] if live else []) + list(sets.candidates.values())),
            branches=_branches(), discovery_floor=floor,
            pf_release=live.sources.plasma_fusion if live else _pf_release(), runs=_runs(),
            recipes_ref=recipes_ref, open_reports=_open_reports())


def _previous(releases: str, number: int, verifier: Verifier, directory: Path) -> Manifest | None:
    """The newest published live release below live set NUMBER that is no Qt rebuild, or None
    (R79): after two rebuilds, the second's refreshed records are still compared with the set
    the lane approved. Each release walked back over is verified."""
    listed = published_live(release_list(releases))
    directory.mkdir()
    for p in sorted((n for n in listed if n < number), reverse=True):
        manifest = download_baseline(REPO, p, listed[p], verifier, directory / str(p)).manifest
        if manifest.kind != "rebuild":
            return manifest
    return None


# --- The candidates release ---

@dataclass
class _Sets:
    """The sets on candidates: verified ones, binding errors, artifact_ok, the verified sets'
    set-<R>.db whose artifact is there, and the highest set number listed."""

    candidates: dict[int, Manifest] = field(default_factory=dict)
    errors: dict[int, str] = field(default_factory=dict)
    artifact_ok: dict[int, bool] = field(default_factory=dict)
    databases: dict[int, bytes] = field(default_factory=dict)
    newest: int | None = None


def _sets(releases: str, inventory: list[dict], abandoned: dict[int, dict],
          verifier: Verifier, scratch: Path) -> _Sets:
    out = _Sets()
    numbers = sorted({int(m[1]) for asset in inventory
                      if (m := _SET_FILE.fullmatch(str(asset.get("name"))))})
    out.newest = max(numbers, default=None)
    for n, entry in abandoned.items():
        out.errors[n] = f"abandoned: {entry['reason']}"
    for n in numbers:
        if n in abandoned:
            continue
        try:
            manifest, files = candidate_files(releases, inventory, n)
            record = record_of(files["record"], files["signature"], verifier, REPO, n, scratch)
            check_binding(manifest, files, record, REPO)
            check_pf_tag(manifest)
        except GhError:
            raise
        except Refusal as error:
            if error.status != REFUSED:  # REFUSED: a throwaway trial set, which is skipped
                out.errors[n] = str(error)
            continue
        except ValueError as error:
            out.errors[n] = str(error)
            continue
        try:
            check_upload(REPO, manifest, record)
            available = True
        except GhError:
            raise
        except Refusal as error:
            if error.status != LOST:
                raise
            available = False
        except ValueError as error:
            out.errors[n] = str(error)
            continue
        out.candidates[n] = manifest
        out.artifact_ok[n] = available
        if available:
            out.databases[n] = files["db"]
    return out


def _current(releases: str, inventory: list[dict]) -> dict[str, int]:
    """Each candidates database's current set, from current-<database>.json."""
    out = {}
    for db in (DB_CANDIDATES, DB_BETA):
        listed = [asset for asset in inventory if asset.get("name") == f"current-{db}.json"]
        if not listed:
            continue
        if len(listed) > 1:
            raise ValueError(f"candidates lists current-{db}.json twice")
        m = load(release_bytes(releases, listed[0]).decode())
        if m.kind != "candidate" or candidate_db(m.target) != db:
            raise ValueError(f"current-{db}.json describes no candidate of {db}")
        out[db] = m.set
    return out


def _abandoned() -> dict[int, dict]:
    """abandoned-sets.json's entries for this repository, by set number; none without it."""
    try:
        entries = json.loads(ABANDONED.read_text(encoding="utf-8"),
                             object_pairs_hook=no_repeated_keys)
    except FileNotFoundError:
        return {}
    if not isinstance(entries, list):
        raise ValueError(f"{ABANDONED.name} is not a JSON list")
    out = {}
    for i, entry in enumerate(entries):
        where = f"{ABANDONED.name}[{i}]"
        if not (isinstance(entry, dict) and sorted(entry) == [
                "assets", "reason", "replacement", "repository", "set"]):
            raise ValueError(f"{where}: not exactly repository, set, reason, assets, replacement")
        n, assets, replacement = entry["set"], entry["assets"], entry["replacement"]
        if not (isinstance(entry["repository"], str) and OWNER_NAME.fullmatch(entry["repository"])
                and type(n) is int and n > 100 and isinstance(entry["reason"], str)
                and entry["reason"].strip()):
            raise ValueError(f"{where}: no repository, set number or reason")
        if not (isinstance(assets, dict) and sorted(assets) == sorted(_assets(n)) and all(
                a is None or (isinstance(a, dict) and sorted(a) == ["id", "sha256"]
                              and type(a["id"]) is int and a["id"] > 0
                              and isinstance(a["sha256"], str) and SHA256.fullmatch(a["sha256"]))
                for a in assets.values())):
            raise ValueError(f"{where}: assets are not {list(_assets(n))}, each an ID and "
                             "SHA-256 or null")
        if not (isinstance(replacement, dict)
                and sorted(replacement) == ["binding_sha256", "evidence", "set"]
                and type(replacement["set"]) is int and replacement["set"] > n
                and isinstance(replacement["binding_sha256"], str)
                and SHA256.fullmatch(replacement["binding_sha256"])
                and isinstance(replacement["evidence"], str) and replacement["evidence"].strip()):
            raise ValueError(f"{where}: the replacement is not a higher set, its binding's "
                             "SHA-256 and the evidence")
        if entry["repository"] != REPO:
            continue
        if n in out:
            raise ValueError(f"{where}: set {n} is abandoned twice")
        out[n] = entry
    return out


def _assets(n: int) -> tuple[str, ...]:
    return f"set-{n}.json", f"set-{n}.db", f"artifact-{n}.json", f"artifact-{n}.json.sig"


def _matches(entry: dict, inventory: list[dict]) -> bool:
    """Whether the complete listing has exactly the assets ENTRY records: each listed once with
    its ID and SHA-256, or not at all where it records null."""
    for name, expected in entry["assets"].items():
        listed = [asset for asset in inventory if asset.get("name") == name]
        if expected is None:
            if listed:
                return False
        elif not (len(listed) == 1 and listed[0].get("state") == "uploaded"
                  and listed[0].get("id") == expected["id"]
                  and listed[0].get("digest") == f"sha256:{expected['sha256']}"):
            return False
    return True


# --- What a set needs read ---

def _table(recipes: Source) -> list[RecordRow] | None:
    """records.tsv at the recipes commit, or None when GitHub has none there or it is no valid
    table."""
    data = gh("api", "-H", RAW, f"repos/{recipes.repo}/contents/{RECORDS}?ref={recipes.commit}",
              allow=404)
    if data is None:
        return None
    try:
        return load_records(data.decode())
    except ValueError:
        return None


def _resolution(database: bytes, folder: Path, name: str) -> Resolution:
    lines = resolution(database, folder, [], name)
    return Resolution(lines == ["ok"], [line[12:] for line in lines if line != "ok"])


def _statuses(sets: list[Manifest]) -> dict[tuple[str, str, str], Status]:
    """The newest lane status of each of the SETS' commits, as GitHub lists them, newest first."""
    out: dict[tuple[str, str, str], Status] = {}
    commits = {(s.repo, s.commit) for m in sets
               for s in (m.sources.kwin, m.sources.plasma_fusion, m.sources.recipes)}
    for repo, commit in sorted(commits):
        for status in pages(f"repos/{repo}/commits/{commit}/statuses?per_page=100"):
            if not isinstance(status, dict):
                raise ValueError("unexpected commit status listing")
            context = status.get("context")
            if context not in LANES:
                continue
            key = (repo, commit, context)
            when = created(status.get("created_at"))
            if key not in out:
                out[key] = Status(status.get("state"), status.get("description"),
                                  status.get("target_url"), status["created_at"])
            elif when > created(out[key].created_at):
                raise ValueError(f"the {context} statuses on {repo}@{commit} are not listed "
                                 "newest first")
    return out


def _tags(sets: list[Manifest]) -> dict:
    keys = {(s.repo, s.tag, s.commit) for m in sets
            for s in (m.sources.kwin, m.sources.plasma_fusion) if s.tag is not None}
    return {(repo, tag, commit): verify_tag(f"https://github.com/{repo}.git", tag, commit,
                                            RELEASE_KEY, RELEASE_FPR)
            for repo, tag, commit in sorted(keys)}


# --- The fork, runs, reports and Plasma Fusion ---

def _branches() -> list[Branch]:
    """The fork's candidate/* branches: each head, and whether the newest fork CI push run on it
    succeeded."""
    out = []
    for ref in pages(f"repos/{KWIN_REPO}/git/matching-refs/heads/candidate/"):
        name = ref.get("ref") if isinstance(ref, dict) else None
        obj = ref.get("object") if isinstance(ref, dict) else None
        if not (isinstance(name, str) and name.startswith("refs/heads/candidate/")
                and isinstance(obj, dict) and isinstance(obj.get("sha"), str)
                and SHA.fullmatch(obj["sha"])):
            raise ValueError("unexpected candidate branch listing")
        branch, head = name.removeprefix("refs/heads/"), obj["sha"]
        runs = [r for r in _workflow_runs(
            f"repos/{KWIN_REPO}/actions/workflows/{FORK_CI}/runs?branch={quote(branch, safe='')}"
            f"&event=push&head_sha={head}&per_page=100")
            if (r.get("head_branch"), r.get("head_sha"), r.get("event")) == (branch, head, "push")]
        newest = max(runs, key=lambda r: positive_int(r.get("run_number")), default=None)
        out.append(Branch(branch, head, newest is not None and (
            newest.get("status"), newest.get("conclusion")) == ("completed", "success")))
    return out


def _workflow_runs(endpoint: str) -> list[dict]:
    result = decode(gh("api", endpoint, "--paginate", "--slurp"))
    if not (isinstance(result, list) and all(
            isinstance(page, dict) and isinstance(page.get("workflow_runs"), list)
            for page in result)):
        raise ValueError("expected paginated workflow runs")
    runs = [run for page in result for run in page["workflow_runs"]]
    if not all(isinstance(run, dict) for run in runs):
        raise ValueError("unexpected workflow run listing")
    return runs


def _runs() -> list[Run]:
    """Every attempt of every build.yml run: each run as listed (its latest attempt) and its
    earlier attempts, each read by its number."""
    out = []
    for listed in _workflow_runs(f"repos/{REPO}/actions/workflows/build.yml/runs?per_page=100"):
        latest = _run(listed)
        out.append(latest)
        run_id = positive_int(listed.get("id"))
        for attempt in range(1, latest.attempt):
            earlier = decode(gh("api", f"repos/{REPO}/actions/runs/{run_id}/attempts/{attempt}"))
            run = _run(earlier)
            if earlier.get("id") != run_id or (run.number, run.attempt) != (latest.number,
                                                                            attempt):
                raise ValueError(f"attempt {attempt} of run {run_id} is another run's")
            out.append(run)
    return out


def _run(obj: object) -> Run:
    """A run attempt as Run; any status and conclusion GitHub gives (R59), updated_at its
    completion once completed (R56)."""
    if not isinstance(obj, dict):
        raise ValueError("unexpected workflow run")
    title, status, conclusion = obj.get("display_title"), obj.get("status"), obj.get("conclusion")
    number, attempt = obj.get("run_number"), obj.get("run_attempt")
    created(obj.get("created_at"))
    created(obj.get("updated_at"))
    if not (isinstance(title, str) and title and isinstance(status, str)
            and (conclusion is None or isinstance(conclusion, str))
            and type(number) is int and number > 0 and type(attempt) is int and attempt > 0):
        raise ValueError("unexpected workflow run")
    return Run(title, status, conclusion, obj["created_at"], obj["updated_at"], number, attempt)


def _open_reports() -> set[str]:
    """The keys of the open arch-repo issues the watch's reports opened."""
    out = set()
    for issue in pages(f"repos/{REPO}/issues?state=open&labels=arch-repo&per_page=100"):
        if not isinstance(issue, dict) or not isinstance(issue.get("body") or "", str):
            raise ValueError("unexpected issue listing")
        if "pull_request" in issue:
            continue
        m = _MARKER.fullmatch((issue.get("body") or "").split("\n", 1)[0])
        if m:
            out.add(m[1])
    return out


def _pf_release() -> Source:
    """Plasma Fusion's latest release: its tag's commit, and the tag when it verifies there."""
    release = decode(gh("api", f"repos/{PF_REPO}/releases/latest"))
    tag = release.get("tag_name") if isinstance(release, dict) else None
    if not (isinstance(tag, str) and is_tag_name(tag)):
        raise ValueError("Plasma Fusion's latest release names no tag")
    obj = _object(decode(gh("api", f"repos/{PF_REPO}/git/ref/tags/{tag}")))
    if obj.get("type") == "tag":
        obj = _object(decode(gh("api", f"repos/{PF_REPO}/git/tags/{obj['sha']}")))
    if obj.get("type") != "commit":
        raise ValueError(f"Plasma Fusion's tag {tag} is on no commit")
    check = verify_tag(f"https://github.com/{PF_REPO}.git", tag, obj["sha"], RELEASE_KEY,
                       RELEASE_FPR)
    return Source(PF_REPO, obj["sha"], tag if check.ok else None)


def _object(ref: object) -> dict:
    obj = ref.get("object") if isinstance(ref, dict) else None
    if not (isinstance(obj, dict) and isinstance(obj.get("sha"), str)
            and SHA.fullmatch(obj["sha"])):
        raise ValueError("unexpected git object")
    return obj
