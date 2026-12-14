# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Every check before a tested, approved candidate set N is signed for live (Task 10; R43, R44).

bin/promote.sh runs check() under arch-repo-publish (its caller, Task 11's promote job, holds that
group through publish-live.sh), as root (the probes run pacman -Sy), with gh's token and without
the signing key: promote.sh has taken the key's variable out of the environment before anything
starts. Only if every check passes does promote.sh hand the key to sign-set.sh. The watch's
earlier decision and probe results authorize nothing; everything is read again here.

1. A trial set never reaches live. set-N.json from the candidates release must describe a
   repository-key candidate N, or it exits 2.
2. The verified upload (R7, R26, R27; exit 7, or 10 for an artifact confirmed expired or gone):
   - artifact-N.json, signed by the pinned repository key, with exactly the fields, types and
     canonical form Task 9 writes. It must bind this repository, set N, the hashes of
     set-N.json and set-N.db, and a run whose URL is set.json's run_url.
   - Its signed request agrees with set.json, and it names pf_tag, which is never backfilled: v
     followed by the static PKGBUILD's version at the Plasma Fusion commit.
   - The artifact by its signed ID alone, never by name: expired is false, and the ID, name,
     digest, run, branch, workflow commit and repository agree. The run attempt by its signed run
     and attempt, never the latest: build.yml on main, workflow_dispatch, run_number + 100 = N,
     the workflow commit.
   - Only artifacts/<ID>/zip is downloaded. Its SHA-256 is checked before unpacking regular files
     with safe basenames into a fresh directory, and its set.json must be set-N.json, byte for
     byte.
   - Task 11's watch (arch_repo/gather.py) reads every set with the same functions
     (candidate_files, record_of, check_binding, check_pf_tag, check_upload; A6), all but the
     download, so the two cannot read a binding differently.
3. Both owner tags, the fork's and Plasma Fusion's, on the commits N was built from (exit 8).
4. bin/verify-provenance.sh --exact-attempt for the signed run, attempt and workflow commit, then
   bin/check-set.sh on the unmodified artifact (run URL, the image pin at the workflow commit,
   the request with the recipes commit from the verified set.json, the static PKGBUILD, the
   package metadata and an empty approval). Either failing exits 7.
5. Eligibility (Task 11 rule 2), from a fresh read of live:
   - A kde-unstable set never reaches live.
   - Live is the newest published live-<P>, GitHub's latest, read by asset ID and verified against
     the pinned key (livecheck.current_live, download_baseline). Without live, the complete
     listing must hold no published live release and no release may be GitHub's latest; when
     that cannot be read, it exits 2. With live, --first-promote is refused; without live, it
     must name N. Both are approval evidence and exit 11 (R45).
   - N's own set-N.db, matching set.json, resolves against [extra] (bin/resolve.sh).
   - records.tsv at each set's own recipes commit, and one [extra] version per name
     (bin/arch-versions.sh --allow-missing): plasma-workspace, the Qt modules, what the set
     links, and its exact and ignore rows. Only a name live alone needs may be absent.
   - link_gaps(N) has neither behind nor past (exit 9). plasma-workspace is at least pins.plasma,
     and stale_records(N) is empty.
   - With live: live resolves or fails on confirmed unsatisfied dependencies (a probe error
     refuses). Neither kwin-fusion version may go down by vercmp, and an equal version needs
     live's exact fork tag. N > live.set. And one reason: a fork update, other source commits,
     live unsatisfied in [extra], or stale live records.
6. Approval (R17, R43; exit 11). The required statuses are derived here, never read from the
   proposal.
   - Always full-profile/arch set=<N> on the fork commit (R43): plan D's Arch lane posts it on
     each of the set's three source commits.
   - For each source commit that differs from live's (all three without live): full-profile/arch
     set=<N>, and full-profile/fedora for the fork and Plasma Fusion. On a fork update, Fedora on
     the fork commit too.
   - Each (repo, commit, context) counts once. The newest status of each, from the commit's
     status list (newest first), must be success, describe set=<N> for Arch, and be
     0 <= age < 90 days.
   - --approval must hold exactly these entries, field for field. Only they are written to the
     published set.json's approval; the artifact stays untouched.
   - The watch's proposal (Task 11 rule 1, arch_repo/decide.py) comes from required() and
     verified() as well.
7. Last, live is read again: the same release and bytes, or still none. The staged set (STAGE/set:
   the artifact's packages and the new set.json) and either the verified baseline (STAGE/live) or
   STAGE/first are written for sign-set.sh, and STAGE/publish-args, the matching publish-live.sh
   arguments (--previous P or --first; R46).

Live's owner tags are not checked again (R44). Its kwin-fusion version comes from its signed
package, and its tag text is bound to that package by anchored_sources (R41).
"""

import argparse
import hashlib
import io
import json
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from contextlib import contextmanager
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from .github import GhError, decode, gh, pages
from .live import Verifier, asset_list, download, scrub_environment
from .livecheck import (
    check_tags, child_env, current_live, download_baseline, extra_versions, resolve,
)
from .livegate import ARCH_LANE, FEDORA_LANE, Baseline, database_entries, pkgver
from .manifest import (
    DB_LIVE, SOURCES, Approval, Manifest, RecordRow, candidate_db, dump, link_gaps, load,
    load_records, no_repeated_keys, parse_expect, same_sources, stale_records,
)
from .pkgbuild import static_names_and_version
from .publish import DECIMAL, PACKAGE_FILE, REPO, ROOT, SHA, SHA256, request_sources
from .versions import vercmp

REFUSED, BINDING, TAG, LINKS, LOST, APPROVAL = 2, 7, 8, 9, 10, 11
EXIT_CODES = """\
exit status:
  0   every check passed; sign-set.sh signed set N for live into OUTDIR (bin/promote.sh)
  2   refused: a throwaway or kde-unstable set, not eligible against live and [extra], live
      unreadable, inconsistent or changed meanwhile, a probe error, or a usage error
  7   the signed artifact record, the artifact, its run attempt, provenance or check-set.sh
      is not verified (including an API error there, which proves no expiry)
  8   an owner tag of the set, the fork's or Plasma Fusion's, is not verified
  9   [extra] lacks or has moved past a version the set links
  10  the set's artifact is confirmed expired or gone: rebuild and rerun the lanes (rule 7)
  11  the approval evidence is not verified or does not match --approval, or the owner's
      --first-promote is missing without live, given with live, or names another set (R45)
"""
RAW = "Accept: application/vnd.github.raw+json"
RECORD_FIELDS = ("artifact_id", "artifact_sha256", "database_sha256", "head_sha", "inputs",
                 "manifest_sha256", "repository", "run_attempt", "run_id", "set",
                 "signed_files_sha256")
# R26: GitHub omits unsent inputs whose default is "", so these may be absent or "".
REQUIRED_INPUTS = ("kind", "target", "signing", "kwin_tag", "kwin_commit", "pf_commit")
BLANKABLE_INPUTS = ("pf_tag", "recipes_commit", "expect", "live_set")
WORKFLOW = ".github/workflows/build.yml"
WINDOW = timedelta(days=90)  # R17: statuses and the set's artifact both last 90 days
TIME = "%Y-%m-%dT%H:%M:%SZ"
# The scratch directories resolve.sh reads N's and live's databases from (tests name them).
CANDIDATE_DB, LIVE_DB = "candidate-db", "live-db"


class Refusal(Exception):
    """A refusal with its exit status."""

    def __init__(self, status: int, reason: str):
        super().__init__(reason)
        self.status = status


@contextmanager
def failing(status: int):
    """Any error inside is a Refusal with STATUS; a Refusal keeps its own."""
    try:
        yield
    except Refusal:
        raise
    except subprocess.CalledProcessError as error:
        raise Refusal(status, f"{Path(error.cmd[0]).name} failed (exit {error.returncode})"
                      ) from None
    except KeyError as error:
        raise Refusal(status, f"missing {error}") from None
    except (OSError, ValueError, TypeError, tarfile.TarError, zipfile.BadZipFile,
            subprocess.SubprocessError) as error:
        raise Refusal(status, str(error)) from None


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def api(endpoint: str) -> tuple[bytes | None, int | None]:
    """gh api ENDPOINT: (body, None), or (None, status) when gh reports an HTTP status."""
    result = subprocess.run(["gh", "api", endpoint], capture_output=True)
    if result.returncode == 0:
        return result.stdout, None
    words = result.stderr.rstrip().rsplit(b"(HTTP ", 1)
    if len(words) == 2 and words[1].endswith(b")") and words[1][:-1].isdigit():
        return None, int(words[1][:-1])
    raise GhError(f"gh api failed (exit {result.returncode})")


def raw(repo: str, path: str, ref: str) -> bytes:
    """A file at a commit, as GitHub serves it."""
    if not (REPO.fullmatch(repo) and SHA.fullmatch(ref)):
        raise ValueError("expected OWNER/NAME and a full commit")
    return gh("api", "-H", RAW, f"repos/{repo}/contents/{path}?ref={ref}")


def child_tail(result: subprocess.CompletedProcess) -> str:
    """The last line our own scripts wrote on stderr, short."""
    lines = result.stderr.decode(errors="replace").strip().splitlines()
    return lines[-1][:300] if lines else ""


# --- 1 and 2: the candidates release and the signed record ---

def candidates(repo: str, number: int) -> tuple[Manifest, dict[str, bytes]]:
    """set-N.json (refusing a trial set, exit 2), then set-N.db, artifact-N.json and its .sig,
    each listed exactly once and read by asset ID."""
    releases = f"repos/{repo}/releases"
    with failing(BINDING):
        return candidate_files(releases, candidates_inventory(releases), number)


def candidates_inventory(releases: str) -> list[dict]:
    """The complete asset listing of the candidates release, which must be a published
    prerelease."""
    release = decode(gh("api", f"{releases}/tags/candidates"))
    if not (isinstance(release, dict) and release.get("tag_name") == "candidates"
            and release.get("prerelease") is True and release.get("draft") is False):
        raise ValueError("candidates is not a published prerelease")
    return asset_list(releases, release.get("id"))


def candidate_files(releases: str, inventory: list[dict],
                    number: int) -> tuple[Manifest, dict[str, bytes]]:
    """candidates() from the candidates release's complete INVENTORY. The watch reads every set
    with it too (arch_repo/gather.py), so it raises what it meets as it is: GhError when gh
    fails, ValueError for a file that is not what it must be, and Refusal for a trial set or a
    file missing or listed twice."""
    listed: dict[str, list[dict]] = {}
    for asset in inventory:
        listed.setdefault(asset.get("name"), []).append(asset)

    def fetch(name: str) -> bytes:
        found = listed.get(name, [])
        if not found:
            raise Refusal(BINDING, f"candidates has no {name}: a set without its signed binding "
                          "needs a fresh verified build and lane, never a reconstructed one")
        if len(found) > 1:
            raise Refusal(BINDING, f"candidates lists {name} twice")
        data = download(releases, found[0])
        if found[0].get("digest") not in (None, f"sha256:{sha256(data)}"):
            raise ValueError(f"{name} differs from its listed digest")
        return data

    files = {"set": fetch(f"set-{number}.json")}
    manifest = load(files["set"].decode())
    if manifest.set != number:
        raise ValueError(f"set-{number}.json describes set {manifest.set}")
    if manifest.signing != "repo":
        raise Refusal(REFUSED, f"set {number} was built for a throwaway trial; only a "
                      "repository-key candidate reaches live")
    if manifest.kind != "candidate":
        raise Refusal(BINDING, f"set-{number}.json describes a {manifest.kind}, not a candidate")
    for key, name in (("db", f"set-{number}.db"), ("record", f"artifact-{number}.json"),
                      ("signature", f"artifact-{number}.json.sig")):
        files[key] = fetch(name)
    return manifest, files


def record_of(data: bytes, signature: bytes, verifier: Verifier, repo: str, number: int,
              scratch: Path) -> dict:
    """artifact-N.json, verified against the pinned key and read strictly (R27)."""
    name = f"artifact-{number}.json"
    (scratch / name).write_bytes(data)
    (scratch / f"{name}.sig").write_bytes(signature)
    verifier.check(scratch / f"{name}.sig", scratch / name, name)
    record = json.loads(data.decode(), object_pairs_hook=no_repeated_keys)
    if not isinstance(record, dict) or sorted(record) != list(RECORD_FIELDS):
        raise ValueError(f"{name} does not hold exactly the signed record's fields")
    if (json.dumps(record, indent=2, sort_keys=True) + "\n").encode() != data:
        raise ValueError(f"{name} is not in its canonical form")
    for key in ("set", "run_id", "run_attempt", "artifact_id"):
        if type(record[key]) is not int or record[key] <= 0:
            raise ValueError(f"{name}: {key} is not a positive integer")
    for key, pattern in (("repository", REPO), ("head_sha", SHA), ("artifact_sha256", SHA256),
                         ("manifest_sha256", SHA256), ("database_sha256", SHA256)):
        if not (isinstance(record[key], str) and pattern.fullmatch(record[key])):
            raise ValueError(f"{name}: {key} is malformed")
    signed = record["signed_files_sha256"]
    if not (isinstance(signed, dict) and all(isinstance(v, str) and SHA256.fullmatch(v)
                                             for v in signed.values())):
        raise ValueError(f"{name}: signed_files_sha256 is malformed")
    inputs = record["inputs"]
    if not (isinstance(inputs, dict) and all(isinstance(v, str) for v in inputs.values())):
        raise ValueError(f"{name}: the signed request is not string inputs")
    unknown = sorted(set(inputs) - {*REQUIRED_INPUTS, *BLANKABLE_INPUTS})
    missing = [key for key in REQUIRED_INPUTS if key not in inputs]
    if unknown or missing:
        raise ValueError(f"{name}: the signed request has unknown inputs {unknown} or lacks "
                         f"{missing}")
    if record["repository"] != repo or record["set"] != number:
        raise ValueError(f"{name} binds {record['repository']} set {record['set']}, not {repo} "
                         f"set {number}")
    return record


def check_binding(manifest: Manifest, files: dict[str, bytes], record: dict, repo: str) -> dict:
    """The snapshots, the run URL and the signed request against set.json. Returns the request
    for check-set.sh, the recipes commit taken from the verified set.json (R26)."""
    n = manifest.set
    for key, name, field in (("set", f"set-{n}.json", "manifest_sha256"),
                             ("db", f"set-{n}.db", "database_sha256")):
        if sha256(files[key]) != record[field]:
            raise ValueError(f"{name} is not the snapshot the signed record binds")
    if manifest.run_url != f"https://github.com/{repo}/actions/runs/{record['run_id']}":
        raise ValueError(f"set-{n}.json's run_url is not the signed record's run")
    inputs = dict(record["inputs"])
    if not inputs.get("pf_tag"):
        raise ValueError("the signed request names no pf_tag: a set bound without it is never "
                         "promoted, and the name is never backfilled")
    request = dict(inputs, recipes_commit=inputs.get("recipes_commit")
                   or manifest.sources.recipes.commit)
    why = None
    if (inputs["kind"], inputs["target"], inputs["signing"]) != (
            manifest.kind, manifest.target, manifest.signing):
        why = "kind, target or signing"
    elif inputs.get("live_set", ""):
        why = "live_set, which only a rebuild has"
    elif request_sources(request) != manifest.sources:
        why = "sources"
    if why:
        raise ValueError(f"the signed request is not set {n}: {why}")
    parse_expect(inputs.get("expect", ""))
    db = candidate_db(manifest.target)
    expected = {f"{db}.db.sig", f"{db}.files", f"{db}.files.sig",
                *(f"{p.file}.sig" for p in manifest.packages)}
    if set(record["signed_files_sha256"]) != expected:
        raise ValueError(f"artifact-{n}.json does not bind exactly set {n}'s signed files")
    return request


def check_pf_tag(manifest: Manifest) -> bytes:
    """pf_tag is v<pkgver> of the static PKGBUILD at the Plasma Fusion commit. Returns its text."""
    pf = manifest.sources.plasma_fusion
    text = raw(pf.repo, "packaging/arch/PKGBUILD", pf.commit)
    _, version = static_names_and_version(text.decode())
    if pf.tag != f"v{version}":
        raise ValueError(f"pf_tag {pf.tag} is not v{version}, v<pkgver> of the static PKGBUILD at "
                         f"{pf.repo}@{pf.commit}")
    return text


def recover_upload(repo: str, manifest: Manifest, snapshot: bytes, record: dict,
                   setdir: Path) -> int:
    """The artifact and run attempt by their signed values (check_upload), then the archive by
    ID alone, into SETDIR. Returns the repository's ID."""
    repo_id = check_upload(repo, manifest, record)
    n, aid = manifest.set, record["artifact_id"]
    body, status = api(f"repos/{repo}/actions/artifacts/{aid}/zip")
    if status == 410:
        raise Refusal(LOST, f"artifact {aid} of set {n} is gone: rebuild it and rerun its lanes "
                      "(rule 7)")
    if body is None:
        raise ValueError(f"downloading artifact {aid} failed (HTTP {status})")
    if sha256(body) != record["artifact_sha256"]:
        raise ValueError(f"the archive of artifact {aid} differs from the SHA-256 the signed "
                         "record binds")
    unpack(body, setdir)
    if (setdir / "set.json").read_bytes() != snapshot:
        raise ValueError(f"the artifact's set.json is not set-{n}.json, byte for byte")
    return repo_id


def check_upload(repo: str, manifest: Manifest, record: dict) -> int:
    """The artifact by its signed ID alone and its run attempt by the signed attempt, never by
    name or the latest attempt. Returns the repository's ID. Refusal(LOST) when the artifact is
    confirmed expired or gone; GhError when a read fails, which proves neither; ValueError when
    either is not what the record binds. The watch reads each set's upload with it."""
    n, aid = manifest.set, record["artifact_id"]
    run_id, attempt = record["run_id"], record["run_attempt"]
    body, status = api(f"repos/{repo}/actions/artifacts/{aid}")
    if status in (404, 410):
        raise Refusal(LOST, f"artifact {aid} of set {n} is gone: rebuild it and rerun its lanes "
                      "(rule 7)")
    if body is None:
        raise GhError(f"reading artifact {aid} failed (HTTP {status}); that proves neither "
                      "expiry nor loss")
    meta = decode(body)
    if not isinstance(meta, dict):
        raise ValueError(f"artifact {aid}: unexpected metadata")
    if meta.get("expired") is True:
        # Expiry counts only for the signed artifact itself: metadata about another ID or name
        # proves nothing, and is refused as unverifiable (exit 7), not as expiry.
        if meta.get("id") != aid or meta.get("name") != f"set-{n}":
            raise ValueError(f"artifact {aid} is not the upload the signed record binds")
        raise Refusal(LOST, f"artifact {aid} of set {n} has expired: rebuild it and rerun its "
                      "lanes (rule 7)")
    run = meta.get("workflow_run")
    if not isinstance(run, dict):
        run = {}
    repo_id = run.get("repository_id")
    if (meta.get("expired") is not False or meta.get("id") != aid
            or meta.get("name") != f"set-{n}"
            or meta.get("digest") != f"sha256:{record['artifact_sha256']}"
            or run.get("id") != run_id or run.get("head_sha") != record["head_sha"]
            or run.get("head_branch") != "main" or type(repo_id) is not int
            or run.get("head_repository_id") != repo_id):
        raise ValueError(f"artifact {aid} is not the upload the signed record binds")
    body, status = api(f"repos/{repo}/actions/runs/{run_id}/attempts/{attempt}")
    if body is None:
        raise GhError(f"reading attempt {attempt} of run {run_id} failed (HTTP {status})")
    build = decode(body)
    repository = build.get("repository") if isinstance(build, dict) else None
    number = build.get("run_number") if isinstance(build, dict) else None
    if not (isinstance(repository, dict) and build.get("id") == run_id
            and build.get("run_attempt") == attempt and type(number) is int
            and number + 100 == n and build.get("path") == WORKFLOW
            and build.get("head_branch") == "main" and build.get("head_sha") == record["head_sha"]
            and build.get("event") == "workflow_dispatch"
            and repository.get("full_name") == repo and repository.get("id") == repo_id):
        raise ValueError(f"attempt {attempt} of run {run_id} is not the build of set {n}")
    return repo_id


def unpack(data: bytes, directory: Path) -> None:
    """Only unique regular files named set.json or like a package, into the new DIRECTORY."""
    directory.mkdir()
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        members = archive.infolist()
        names = [m.filename for m in members]
        if len(set(names)) != len(names) or "set.json" not in names:
            raise ValueError("the artifact lists a file twice or has no set.json")
        for m in members:
            if (m.is_dir() or m.flag_bits & 0x1
                    or stat.S_IFMT(m.external_attr >> 16) not in (0, stat.S_IFREG)
                    or not (m.filename == "set.json" or PACKAGE_FILE.fullmatch(m.filename))):
                raise ValueError(f"the artifact holds {m.filename!r}: only regular files with "
                                 "safe basenames are unpacked")
        for m in members:
            with archive.open(m) as source, (directory / m.filename).open("xb") as out:
                shutil.copyfileobj(source, out)


# --- 3 and 4: tags, provenance, check-set ---

def check_provenance(repo: str, record: dict, setdir: Path) -> None:
    """Each package attested by exactly the signed run and attempt, from the workflow commit."""
    result = subprocess.run(
        ["bash", str(ROOT / "bin/verify-provenance.sh"), "--repo", repo, "--run-id",
         str(record["run_id"]), "--exact-attempt", "--run-attempt", str(record["run_attempt"]),
         "--commit", record["head_sha"], str(setdir)], capture_output=True)
    if result.returncode:
        raise Refusal(BINDING, f"provenance is not verified: {child_tail(result)}")


def check_set(manifest: Manifest, request: dict, repo: str, record: dict, pkgbuild: bytes,
              setdir: Path, scratch: Path) -> None:
    """bin/check-set.sh on the unmodified artifact, with the image pin at the workflow commit."""
    (scratch / "request.json").write_text(json.dumps(request))
    (scratch / "PKGBUILD").write_bytes(pkgbuild)
    (scratch / "image.ref").write_bytes(raw(repo, "image.ref", record["head_sha"]))
    result = subprocess.run(
        ["bash", str(ROOT / "bin/check-set.sh"), "--inputs", str(scratch / "request.json"),
         "--pf-pkgbuild-text", str(scratch / "PKGBUILD"), "--set", str(manifest.set),
         "--run-url", f"https://github.com/{repo}/actions/runs/{record['run_id']}",
         "--image-ref", str(scratch / "image.ref"), str(setdir)],
        capture_output=True, env=child_env())
    if result.returncode:
        raise Refusal(BINDING, f"check-set.sh refused set {manifest.set}: {child_tail(result)}")


# --- 5: eligibility ---

def read_live(repo: str, verifier: Verifier, directory: Path) -> tuple[Baseline, dict] | None:
    """Live's verified baseline and release, or None after confirmed absence: no published live
    release in the complete listing and no release GitHub's latest."""
    found = current_live(repo)
    if found is None:
        if gh("api", f"repos/{repo}/releases/latest", allow=404) is not None:
            raise ValueError("no live release exists, but another release is GitHub's latest")
        return None
    number, release = found
    return download_baseline(repo, number, release, verifier, directory), release


def table(manifest: Manifest) -> list[RecordRow]:
    """records.tsv at the set's own recipes commit."""
    recipes = manifest.sources.recipes
    return load_records(raw(recipes.repo, "packaging/arch/full-repo/records.tsv",
                            recipes.commit).decode())


def names(manifest: Manifest, rows: list[RecordRow]) -> set[str]:
    """What [extra] is asked for a set: plasma-workspace, its Qt modules, what it links, and the
    packages of its exact and ignore rows (R5: set rows are its own, pinned rows Qt's)."""
    return {"plasma-workspace", *manifest.pins["qt_modules"], *manifest.linked,
            *(row.package for row in rows if row.mode in ("exact", "ignore"))}


def resolution(database: bytes, folder: Path, server: list[str], name: str = DB_LIVE) -> list[str]:
    """resolve.sh's lines for plasma-fusion-full from DATABASE, as the repository NAME: ok, or
    unsatisfied DEP lines. The watch names a candidate set's database c<R>."""
    folder.mkdir()
    (folder / f"{name}.db").write_bytes(database)
    lines = resolve(folder, server, name)
    if lines != ["ok"] and not (lines and all(
            line.startswith("unsatisfied ") and line[12:] for line in lines)):
        raise ValueError("resolve.sh printed a line that is neither ok nor unsatisfied")
    return lines


def eligibility(c: Manifest, database: bytes, live: Baseline | None, server: list[str],
                scratch: Path) -> tuple[bool, list[str]]:
    """Task 11 rule 2 against fresh [extra]. Returns whether N is a fork update, and its reasons
    over live."""
    n = c.set
    if c.target == "kde-unstable":
        raise ValueError(f"set {n} is built against kde-unstable, a Plasma beta: only a set "
                         "built against extra or testing reaches live")
    listed = database_entries_of(database, scratch / "set.db")
    packages = {p.file: p for p in c.packages}
    if listed.keys() != packages.keys() or any(
            (listed[f].get("%SHA256SUM%"), listed[f].get("%NAME%"), listed[f].get("%VERSION%"))
            != ([p.sha256], [p.name], [p.version]) for f, p in packages.items()):
        raise Refusal(BINDING, f"set-{n}.db does not list exactly set {n}'s packages")
    lines = resolution(database, scratch / CANDIDATE_DB, server)
    if lines != ["ok"]:
        raise ValueError(f"set {n} does not resolve against [extra] from set-{n}.db: "
                         f"{', '.join(lines)}")
    c_rows = table(c)
    l_rows = table(live.manifest) if live else []
    c_names = names(c, c_rows)
    versions = extra_versions(sorted(c_names | (names(live.manifest, l_rows) if live else set())),
                              server)
    gaps = link_gaps(c, versions)
    if gaps.behind or gaps.past:
        raise Refusal(LINKS, "[extra] does not have what set {} links: {}".format(n, "; ".join(
            f"{name}: set {n} links {built}, [extra] has {have or 'none'}"
            for name, built, have in (*gaps.behind, *gaps.past))))
    absent = sorted(name for name in c_names if versions[name] is None)
    if absent:
        raise ValueError(f"[extra] lacks {', '.join(absent)}, which set {n} needs")
    workspace = versions["plasma-workspace"]
    if vercmp(c.pins["plasma"], workspace) > 0:
        raise ValueError(f"[extra]'s plasma-workspace {workspace} is older than set {n}'s Plasma "
                         f"{c.pins['plasma']}")
    stale = stale_records(c, c_rows, versions)
    if stale:
        raise ValueError(f"set {n}'s records are stale against [extra]: " + "; ".join(
            f"{part} {key} {recorded}, [extra] has {have}" for part, key, recorded, have in stale))
    if live is None:
        return False, ["the first live set"]
    old = live.manifest
    unsatisfied = [line[12:] for line in resolution(live.files[f"{DB_LIVE}.db"],
                                                    scratch / LIVE_DB, server) if line != "ok"]
    ours, theirs = pkgver(c, "kwin-fusion"), pkgver(old, "kwin-fusion")
    order = vercmp(ours, theirs)
    if order < 0:
        raise ValueError(f"set {n}'s kwin-fusion {ours} is older than live set {old.set}'s "
                         f"{theirs}: a fork downgrade")
    if order == 0 and c.sources.kwin.tag != old.sources.kwin.tag:
        raise ValueError(f"set {n}'s kwin-fusion {ours} equals live's, but its fork tag "
                         f"{c.sources.kwin.tag} is not live's {old.sources.kwin.tag}")
    if n <= old.set:
        raise ValueError(f"set {n} is not newer than live set {old.set}")
    reasons = []
    if order > 0:
        reasons.append(f"a fork update from {theirs} to {ours}")
    if not same_sources(c, old):
        reasons.append("other source commits")
    if unsatisfied:
        reasons.append(f"live set {old.set} is unsatisfied in [extra]: {', '.join(unsatisfied)}")
    live_stale = stale_records(old, l_rows, versions)
    if live_stale:
        reasons.append(f"live set {old.set}'s records are stale: " + ", ".join(
            f"{part} {key}" for part, key, _, _ in live_stale))
    if not reasons:
        raise ValueError(f"nothing to promote set {n} for: the same fork release and source "
                         f"commits as live set {old.set}, which resolves with current records")
    return order > 0, reasons


def database_entries_of(database: bytes, path: Path) -> dict:
    path.write_bytes(database)
    return database_entries(path)


# --- 6: approval ---

def required(c: Manifest, live: Manifest | None, fork_update: bool) -> dict[tuple, str | None]:
    """The statuses rule 1 requires, (repo, commit, context) to the description an Arch status
    must have, each once: Arch set=<N> on the fork commit always (R43); for each source commit
    that is not live's (all without live), Arch set=<N>, and Fedora for the fork and Plasma
    Fusion; Fedora on the fork commit for a fork update."""
    out: dict[tuple, str | None] = {}

    def need(source, context):
        out.setdefault((source.repo, source.commit, context),
                       f"set={c.set}" if context == ARCH_LANE else None)

    s = c.sources
    new = {name: live is None or (getattr(s, name).repo, getattr(s, name).commit)
           != (getattr(live.sources, name).repo, getattr(live.sources, name).commit)
           for name in SOURCES}
    need(s.kwin, ARCH_LANE)
    if new["kwin"] or fork_update:
        need(s.kwin, FEDORA_LANE)
    if new["plasma_fusion"]:
        need(s.plasma_fusion, ARCH_LANE)
        need(s.plasma_fusion, FEDORA_LANE)
    if new["recipes"]:
        need(s.recipes, ARCH_LANE)
    return out


def created(value: object) -> datetime:
    if not isinstance(value, str):
        raise ValueError("a status without a creation time")
    return datetime.strptime(value, TIME).replace(tzinfo=timezone.utc)


class Aged(ValueError):
    """A required status that would approve, but is 90 days old or older."""


def verified(key: tuple[str, str, str], description: str | None, newest: dict,
             now: datetime) -> Approval:
    """NEWEST, the newest status of the required KEY (repo, commit, context), as approval
    evidence: success, describing DESCRIPTION when that is not None, and 0 <= age < 90 days at
    NOW. ValueError otherwise; Aged when its age alone fails. statuses() reads it from GitHub;
    Task 11's decide (rule 1) from the watch's state, so the two cannot differ."""
    repo, commit, context = key
    where = f"{context} on {repo}@{commit}"
    when = created(newest.get("created_at"))
    state, text, url = (newest.get(k) for k in ("state", "description", "target_url"))
    if state != "success":
        raise ValueError(f"the newest {where} is {state!r}, not success")
    if not (text is None or isinstance(text, str)) or not (
            url is None or isinstance(url, str)):
        raise ValueError(f"the newest {where} is malformed")
    if description is not None and text != description:
        raise ValueError(f"the newest {where} describes {text!r}, not {description}")
    age = now - when
    if age < timedelta(0):
        raise ValueError(f"the newest {where} is in the future")
    if age >= WINDOW:
        raise Aged(f"the newest {where} is 90 days old or older: rerun that lane")
    return Approval(repo, commit, context, "success", text, url, newest["created_at"])


def statuses(needed: dict[tuple, str | None], now: datetime) -> list[Approval]:
    """The newest status of each required (repo, commit, context), verified."""
    listings: dict[tuple[str, str], list] = {}
    out = []
    for (repo, commit, context), description in needed.items():
        where = f"{context} on {repo}@{commit}"
        if (repo, commit) not in listings:
            if not (REPO.fullmatch(repo) and SHA.fullmatch(commit)):
                raise ValueError(f"{where}: not a repository and commit")
            listings[repo, commit] = list(pages(f"repos/{repo}/commits/{commit}/statuses"
                                                "?per_page=100"))
        found = [s for s in listings[repo, commit]
                 if isinstance(s, dict) and s.get("context") == context]
        if not found:
            raise ValueError(f"no {context} status on {repo}@{commit}")
        # GitHub lists statuses newest first; never look past the newest.
        newest = found[0]
        when = created(newest.get("created_at"))
        if any(created(s.get("created_at")) > when for s in found[1:]):
            raise ValueError(f"the {where} statuses are not listed newest first")
        out.append(verified((repo, commit, context), description, newest, now))
    return out


def check_proposal(path: Path, verified: list[Approval]) -> None:
    """--approval must hold exactly the verified entries, field for field."""
    try:
        proposal = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=no_repeated_keys)
    except (OSError, ValueError) as error:
        raise ValueError(f"the proposed approval (--approval) cannot be read: {error}") from None
    if not isinstance(proposal, list) or not proposal:
        raise ValueError("the proposed approval (--approval) is empty or not a JSON list")
    fields = sorted(f for f in asdict(verified[0]))
    expected = {(a.repo, a.commit, a.context): asdict(a) for a in verified}
    seen = set()
    for entry in proposal:
        if not isinstance(entry, dict) or sorted(entry) != fields:
            raise ValueError("the proposed approval holds an entry that is not a status")
        key = (entry["repo"], entry["commit"], entry["context"])
        if not all(isinstance(part, str) for part in key):
            raise ValueError("the proposed approval holds an entry that is not a status")
        where = f"{key[2]} on {key[0]}@{key[1]}"
        if key in seen:
            raise ValueError(f"the proposed approval lists {where} twice")
        seen.add(key)
        if key not in expected:
            raise ValueError(f"the proposed approval names {where}, which is not required")
        if entry != expected[key]:
            raise ValueError(f"the proposed {where} differs from the newest status (state, "
                             "description, target URL or creation time)")
    for key in expected:
        if key not in seen:
            raise ValueError(f"the proposed approval lacks {key[2]} on {key[0]}@{key[1]}")


# --- The whole check ---

def check(args) -> int:
    scrub_environment()
    repo = args.repo
    if not REPO.fullmatch(repo):
        raise Refusal(REFUSED, "expected a repository as OWNER/NAME")
    if not DECIMAL.fullmatch(args.set) or (args.first_promote is not None
                                           and not DECIMAL.fullmatch(args.first_promote)):
        raise Refusal(REFUSED, "expected set numbers as positive decimals")
    number = int(args.set)
    first = None if args.first_promote is None else int(args.first_promote)
    stage = args.stage
    if not stat.S_ISDIR(stage.lstat().st_mode) or any(stage.iterdir()):
        raise Refusal(REFUSED, "the stage must be an empty directory")
    server = ["--server-root", args.server_root] if args.server_root else []
    with tempfile.TemporaryDirectory(prefix="promote-") as scratch:
        scratch = Path(scratch)
        home = scratch / "gnupg"
        home.mkdir(mode=0o700)
        # 1 and 2.
        c, files = candidates(repo, number)
        with failing(BINDING):
            verifier = Verifier(args.keys_dir, home)
            record = record_of(files["record"], files["signature"], verifier, repo, number,
                               scratch)
            request = check_binding(c, files, record, repo)
            pkgbuild = check_pf_tag(c)
            setdir = scratch / "artifact"
            recover_upload(repo, c, files["set"], record, setdir)
        # 3 and 4. Both owner tags on the commits the set was built from (bin/verify-tag.py).
        with failing(TAG):
            check_tags(c)
        with failing(BINDING):
            check_provenance(repo, record, setdir)
            # check-set.sh covers what livegate.anchored_sources would check for N, for all nine
            # packages, not just the three anchors: each package's digest against set.json, which
            # the signed record binds; its .PKGINFO name, version and arch; kwin-fusion's version
            # from the fork tag and the seven's from v<pkgver>; and exactly one xdata source=,
            # recipes= and set= line each. So anchored_sources is not called separately.
            check_set(c, request, repo, record, pkgbuild, setdir, scratch)
        # 5.
        with failing(REFUSED):
            found = read_live(repo, verifier, scratch / "live")
            live, release = found if found else (None, None)
            # R45: the owner's explicit selection is approval evidence (exit 11); a listing
            # that cannot be read stays exit 2 above, since it proves nothing.
            if live is not None and first is not None:
                raise Refusal(APPROVAL, f"live set {live.manifest.set} exists: --first-promote "
                              "is only for the first live set")
            if live is None and first != number:
                raise Refusal(APPROVAL, f"no live release: the first promotion needs the owner's "
                              f"explicit --first-promote {number}")
            fork_update, reasons = eligibility(c, files["db"], live, server, scratch)
        # 6.
        with failing(APPROVAL):
            # The statuses' age is taken now, right before they are read, not at the start.
            now = datetime.now(timezone.utc)
            verified = statuses(required(c, live.manifest if live else None, fork_update), now)
            check_proposal(args.approval, verified)
        # 7.
        with failing(REFUSED):
            again = read_live(repo, verifier, scratch / "again")
            if (again is None) != (live is None) or (live is not None and (
                    again[1]["id"] != release["id"] or again[0].files != live.files)):
                raise ValueError(f"live changed while set {number} was checked; nothing was "
                                 "signed")
            published = replace(c, approval=verified)
            text = dump(published)
            if load(text) != published:
                raise ValueError("the published set.json does not read back")
            (stage / "set").mkdir()
            for p in c.packages:
                shutil.copyfile(setdir / p.file, stage / "set" / p.file)
            (stage / "set" / "set.json").write_text(text)
            # The publish-live.sh arguments that match this signing (R46): the live set just
            # verified and read again, or the first.
            previous = f"--previous {live.manifest.set}" if live else "--first"
            (stage / "publish-args").write_text(previous + "\n")
            if live is None:
                (stage / "first").write_text("")
            else:
                (stage / "live").mkdir()
                for name, data in live.files.items():
                    (stage / "live" / name).write_bytes(data)
    print(f"Set {number} may be signed for live: {'; '.join(reasons)}.")
    print(f"Approval: {', '.join(f'{a.context} on {a.repo}@{a.commit}' for a in verified)}.")
    print(f"Publish the signed output with bin/publish-live.sh {previous}, still under "
          "arch-repo-publish.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="promote", description=__doc__.split("\n")[0],
                                     epilog=EXIT_CODES,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--repo", required=True, help="OWNER/NAME, whose releases hold the sets")
    parser.add_argument("--set", required=True, help="the candidate set N to promote")
    parser.add_argument("--keys-dir", type=Path, required=True,
                        help="FINGERPRINT and plasma-fusion-full-arch.asc")
    parser.add_argument("--approval", type=Path, required=True,
                        help="the watch's proposed evidence, a JSON list of statuses")
    parser.add_argument("--first-promote", metavar="N",
                        help="the owner's explicit choice of the first live set")
    parser.add_argument("--server-root", help="the probes' Arch mirror (default theirs)")
    parser.add_argument("--stage", type=Path, required=True,
                        help="an empty directory for what sign-set.sh signs")
    args = parser.parse_args()
    try:
        return check(args)
    except Refusal as error:
        reason, status = str(error), error.status
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError,
            subprocess.SubprocessError) as error:
        reason, status = str(error), REFUSED
    # Our own text on one line: nothing read can start a GitHub workflow command.
    print(f"{parser.prog}: {' '.join(reason.splitlines())}", file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main())
