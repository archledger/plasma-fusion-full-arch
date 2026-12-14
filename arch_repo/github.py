# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Mutations for the candidates release and keyed issues."""

import argparse
import base64
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from .manifest import (
    DB_BETA, DB_CANDIDATES, Manifest, Package, candidate_db, load, no_repeated_keys,
)
from .publish import REPO, artifact_record, digest, files, regular, text


class Collision(ValueError):
    """An immutable release asset has different bytes."""


class GhError(ValueError):
    """gh failed: an API error, say. It proves nothing about what was asked for, neither that it
    is absent nor that it is invalid, so the watch (arch_repo/gather.py) decides nothing on it."""


def gh(*args: str, body: dict | None = None, allow: int = 0) -> bytes | None:
    inp = json.dumps(body).encode() if body is not None else None
    result = subprocess.run(["gh", *args], input=inp, capture_output=True)
    if result.returncode == 0:
        return result.stdout
    if allow and result.stderr.rstrip().endswith(f"(HTTP {allow})".encode()):
        return None
    # Do not relay GitHub's response into the workflow log.
    raise GhError(f"gh {args[0]} failed (exit {result.returncode})")


def decode(data: bytes):
    return json.loads(data, object_pairs_hook=no_repeated_keys)


def pages(endpoint: str):
    result = decode(gh("api", endpoint, "--paginate", "--slurp"))
    if not isinstance(result, list) or not all(isinstance(page, list) for page in result):
        raise ValueError("expected paginated GitHub API arrays")
    for page in result:
        yield from page


def positive_int(value: object) -> int:
    if type(value) is not int or value <= 0:
        raise ValueError("GitHub response has an invalid numeric id")
    return value


def release_bytes(releases: str, asset: dict) -> bytes:
    if asset["state"] != "uploaded":
        raise ValueError("expected an uploaded asset")
    asset_id = positive_int(asset["id"])
    data = gh("api", f"{releases}/assets/{asset_id}", "-H", "Accept: application/octet-stream")
    if f"sha256:{hashlib.sha256(data).hexdigest()}" != asset["digest"]:
        raise ValueError("downloaded bytes do not match asset digest")
    return data


def release_manifest(releases: str, asset: dict) -> Manifest | None:
    """Read a complete manifest, or ignore a zero-byte starter left by a failed upload."""
    if asset["state"] == "starter" and asset.get("size") == 0:
        return None
    try:
        return load(release_bytes(releases, asset).decode())
    except ValueError as error:
        raise ValueError(f"{asset['name']}: {error}") from None


def asset_matches(path: Path, asset: dict) -> bool:
    return asset["state"] == "uploaded" and asset["digest"] == f"sha256:{digest(path)}"


def check_immutable(paths: list[Path], inventory: list[dict], *, required: bool) -> None:
    expected = {p.name: p for p in paths}
    seen = set()
    for asset in inventory:
        name = asset["name"]
        if name not in expected:
            continue
        if name in seen or not asset_matches(expected[name], asset):
            raise Collision(f"{name}: duplicate, incomplete or different immutable asset")
        seen.add(name)
    if required and seen != expected.keys():
        raise Collision(f"missing immutable assets: {sorted(expected.keys() - seen)}")


def verify_record(keys: Path, record: Path, signature: Path) -> None:
    pin = regular(keys / "FINGERPRINT").read_bytes()
    if not re.fullmatch(rb"[0-9A-F]{40}\n", pin):
        raise ValueError("expected a single repository key in FINGERPRINT")
    key = regular(keys / "plasma-fusion-full-arch.asc")
    with TemporaryDirectory(prefix="verify-record-") as home:
        # Neither the release token nor the user's keyring belongs in this verification.
        gpg = ["gpg", "--no-options", "--batch", "--no-autostart", "--no-auto-key-retrieve"]
        for args in (["--import", str(key.absolute())],
                     ["--assert-signer", pin.decode().strip(), "--verify",
                      str(signature.absolute()), str(record.absolute())]):
            result = subprocess.run([*gpg, *args], env={"GNUPGHOME": home}, capture_output=True)
            if result.returncode:
                raise ValueError(f"{record.name}: invalid repository key or signature")


def trial_package_matches(releases: str, remote: dict, number: int, pkg: Package) -> bool:
    # The database alias has moved, and an interrupted cleanup may already
    # have removed the detached signature. repo-add embeds it in the snapshot.
    try:
        key = release_bytes(releases, remote[f"trial-key-{number}.asc"])
        database = release_bytes(releases, remote[f"set-{number}.db"])
        desc = subprocess.run(
            ["bsdtar", "-xOf", "-", f"{pkg.name}-{pkg.version}/desc"],
            input=database, capture_output=True, check=True, env={},
        ).stdout
        if (re.findall(rb"^%FILENAME%\n([^\n]+)$", desc, re.MULTILINE) != [pkg.file.encode()]
                or re.findall(rb"^%SHA256SUM%\n([^\n]+)$", desc, re.MULTILINE)
                != [pkg.sha256.encode()]):
            return False
        encoded, = re.findall(rb"^%PGPSIG%\n([^\n]+)$", desc, re.MULTILINE)
        signature = base64.b64decode(encoded, validate=True)
        if f"{pkg.file}.sig" in remote:
            if signature != release_bytes(releases, remote[f"{pkg.file}.sig"]):
                return False
        with TemporaryDirectory(prefix="verify-trial-") as home:
            def gpg(*options, data):
                return subprocess.run(
                    ["gpg", "--no-options", "--batch", "--no-autostart", "--no-auto-key-retrieve",
                     *options], input=data, capture_output=True, check=True,
                    env={"GNUPGHOME": home},
                ).stdout

            listing = gpg("--with-colons", "--show-keys", data=key)
            if re.findall(rb"^(pub|sec|sub|ssb):", listing, re.MULTILINE) != [b"pub"]:
                return False
            gpg("--import", data=key)
            detached = Path(home) / "package.sig"
            detached.write_bytes(signature)
            gpg("--verify", str(detached), "-", data=release_bytes(releases, remote[pkg.file]))
            return True
    except (KeyError, ValueError, subprocess.CalledProcessError):
        return False


def may_prune(args, releases: str, remote: dict, asset: dict, old: Manifest) -> bool:
    """A replaced snapshot must not redirect cleanup to another database's packages."""
    name = f"artifact-{old.set}.json"
    if old.signing == "throwaway":
        key = remote.get(f"trial-key-{old.set}.asc")
        return (key is not None and key["state"] == "uploaded" and key["size"] > 0
                and name not in remote
                and f"{name}.sig" not in remote)
    if not args.keys_dir:
        return False
    try:
        with TemporaryDirectory(prefix="archive-") as tmp:
            record, signature = Path(tmp) / name, Path(tmp) / f"{name}.sig"
            for path in (record, signature):
                path.write_bytes(release_bytes(releases, remote[path.name]))
            verify_record(args.keys_dir, record, signature)
            signed = decode(record.read_bytes())
        database = remote[f"set-{old.set}.db"]
        # Database aliases move to the next set. Package signatures stay bound
        # to this set until cleanup deletes them, before their packages.
        for pkg in old.packages:
            signature_name = f"{pkg.file}.sig"
            expected = signed["signed_files_sha256"][signature_name]
            uploaded = remote.get(signature_name)
            if uploaded is not None and (uploaded["state"] != "uploaded"
                                         or uploaded["digest"] != f"sha256:{expected}"):
                return False
        return (signed["repository"] == args.repo and signed["set"] == old.set
                and asset["digest"] == f"sha256:{signed['manifest_sha256']}"
                and database["state"] == "uploaded"
                and database["digest"] == f"sha256:{signed['database_sha256']}")
    except (KeyError, TypeError, ValueError):
        return False


def candidates(args) -> None:
    db = args.db
    if db not in (DB_CANDIDATES, DB_BETA):
        raise ValueError("expected a candidates database")
    entries = files(args.outdir)
    data = entries["set.json"].read_bytes()
    manifest = load(data.decode())
    if manifest.kind != "candidate" or candidate_db(manifest.target) != db:
        raise ValueError("manifest does not describe a candidate for this database")
    packages = []
    for pkg in manifest.packages:
        if not re.fullmatch(r"[A-Za-z0-9@_+][A-Za-z0-9@._+-]*", pkg.file) or ".." in pkg.file:
            raise ValueError(f"GitHub would rename {pkg.file!r}")
        archive = entries[pkg.file]
        if digest(archive) != pkg.sha256:
            raise ValueError(f"{pkg.file}: sha256 differs from set.json")
        packages.extend((archive, entries[f"{pkg.file}.sig"]))
    db_files = [entries[f"{db}.{ext}"] for ext in ("db.sig", "files.sig", "files", "db")]
    trial_name = f"trial-key-{manifest.set}.asc"
    trial = [entries[trial_name]] if manifest.signing == "throwaway" else []
    name = f"artifact-{manifest.set}.json"
    record_names = (name, f"{name}.sig")
    binding = []
    if manifest.signing == "repo":
        if trial_name in entries or not args.keys_dir:
            raise ValueError("a repository candidate requires --keys-dir and no trial key")
        binding = [entries[n] for n in record_names]
        verify_record(args.keys_dir, *binding)
        actual = binding[0].read_bytes()
        expected = artifact_record(manifest, data, db_files[-1])
        if actual != expected:
            signed_files = decode(actual)["signed_files_sha256"]
            for filename, sha in decode(expected)["signed_files_sha256"].items():
                if signed_files[filename] != sha:
                    raise Collision(f"{filename}: bytes differ from the signed record")
            raise ValueError(f"{name}: does not bind the verified upload and both snapshots")
        if os.environ["GITHUB_REPOSITORY"] != args.repo:
            raise ValueError(f"{name}: wrong repository")
    elif args.keys_dir or any(n in entries for n in record_names):
        raise ValueError("a trial cannot publish a repository artifact record")

    releases = f"repos/{args.repo}/releases"
    endpoint = f"{releases}/tags/candidates"
    release = gh("api", endpoint, allow=404)
    if release is None:
        gh("release", "create", "candidates", "--repo", args.repo, "--target", "main",
           "--title", "Plasma Fusion Arch candidates", "--prerelease", "--latest=false",
           "--notes", "Packages for the Plasma Fusion full-profile test lanes.")
        release = gh("api", endpoint)
    record = decode(release)
    if (record["tag_name"] != "candidates" or record["prerelease"] is not True
            or record["draft"] is not False):
        raise ValueError("candidates must be a published prerelease")
    release_id = positive_int(record["id"])
    assets = f"{releases}/{release_id}/assets?per_page=100"
    inventory = list(pages(assets))
    name_counts = Counter(asset["name"] for asset in inventory)
    for lane in (DB_CANDIDATES, DB_BETA):
        for alias in (f"current-{lane}.json", f"{lane}.db", f"{lane}.db.sig",
                      f"{lane}.files", f"{lane}.files.sig"):
            if name_counts[alias] > 1:
                raise Collision(f"{alias}: duplicate control asset")
    remote = {asset["name"]: asset for asset in inventory}

    current_name = f"current-{db}.json"
    current_set = 0
    old_packages: dict[str, set[str]] = {}
    trial_packages: dict[str, tuple[Manifest, Package]] = {}
    claims = Counter()
    if current_name in remote:
        old = release_manifest(releases, remote[current_name])
        if old is not None:
            if old.kind != "candidate" or candidate_db(old.target) != db:
                raise ValueError(f"{current_name} belongs to another database")
            current_set = old.set
    latest = current_set
    # Trial snapshots have no signed binding. Never let one claim another
    # database's active set, even if the archived target was changed.
    other = DB_BETA if db == DB_CANDIDATES else DB_CANDIDATES
    other_alias = remote.get(f"current-{other}.json")
    other_db = remote.get(f"{other}.db")
    # Clobber can remove current while the database still serves a trial.
    unknown_trial = (other_alias is None and other_db is not None
                     and (other_db.get("size") != 0 or other_db["state"] != "uploaded"))
    protected_set = 0
    if other_alias is not None:
        active = release_manifest(releases, other_alias)
        if not active or active.kind != "candidate" or candidate_db(active.target) != other:
            raise ValueError(f"cannot identify the current set of {other}")
        protected_set = active.set
    # The alias can disappear during clobber or advance before pruning finishes. Retained
    # manifests still identify what was published and which files are safe to retire.
    for asset in sorted(inventory, key=lambda asset: asset["name"]):
        name = asset["name"]
        if not re.fullmatch(r"set-[0-9]+\.json", name):
            continue
        old = release_manifest(releases, asset)
        if old is None:
            continue
        if name != f"set-{old.set}.json":
            raise ValueError(f"{name}: filename does not match manifest set {old.set}")
        if old.kind == "candidate" and candidate_db(old.target) == db:
            latest = max(latest, old.set)
            if old.set >= manifest.set or old.set == protected_set:
                continue
            if unknown_trial and old.signing == "throwaway":
                continue
            if any(p.file in remote or f"{p.file}.sig" in remote for p in old.packages):
                if old.signing == "repo":
                    record_name = f"artifact-{old.set}.json"
                    archive = (name, f"set-{old.set}.db", record_name, f"{record_name}.sig")
                else:
                    archive = (f"set-{old.set}.db", f"trial-key-{old.set}.asc")
                if any(name_counts[item] != 1 for item in archive):
                    print(f"Keeping set {old.set}: ambiguous archive", file=sys.stderr)
                    continue
                if not may_prune(args, releases, remote, asset, old):
                    print(f"Keeping set {old.set}: unverified archive", file=sys.stderr)
                    continue
                for package in old.packages:
                    old_packages.setdefault(package.file, set()).add(package.sha256)
                    if old.signing == "throwaway":
                        trial_packages[package.file] = (old, package)
                        claims[package.file, old.target] += 1
    if manifest.set < latest:
        raise ValueError(f"cannot publish set {manifest.set}: {db} has newer set {latest}")

    def upload(paths: list[Path], clobber: bool = False) -> None:
        new = [str(p.absolute()) for p in paths
               if p.name not in remote or (clobber and not asset_matches(p, remote[p.name]))]
        if new:
            gh("release", "upload", "candidates", "--repo", args.repo,
               *new, *(["--clobber"] if clobber else []))

    with TemporaryDirectory(prefix="candidates-") as scratch:
        scratch = Path(scratch)
        snapshot = scratch / f"set-{manifest.set}.json"
        snapshot.write_bytes(data)
        archive_db = scratch / f"set-{manifest.set}.db"
        shutil.copyfile(db_files[-1], archive_db)
        current = scratch / current_name
        current.write_bytes(data)
        # Reserve R before publishing either snapshot. Never infer an original upload
        # from existing packages, an earlier snapshot or half of a record.
        bound = any(n in remote for n in record_names)
        if binding:
            used = (manifest.set == latest or bound
                    or any(p.name in remote for p in (*packages, snapshot, archive_db)))
            if trial_name in remote or (used and not all(n in remote for n in record_names)):
                raise Collision(f"set {manifest.set}: cannot backfill an artifact binding")
        elif bound:
            raise Collision(f"set {manifest.set} already has a repository artifact binding")
        groups = [packages, binding, [snapshot], [archive_db], trial]
        immutable = [p for group in groups for p in group]
        check_immutable(immutable, inventory, required=False)
        for path in (*db_files, current):
            if path.name in remote and remote[path.name]["state"] != "uploaded":
                raise ValueError(f"{path.name}: incomplete upload requires maintainer review")
        if binding and current_set == manifest.set:
            # The last alias already advanced. A cleanup retry cannot re-sign this set.
            check_immutable([*db_files, current], inventory, required=False)
        for group in groups:
            upload(group)
        # The client can return success while an asset is still a zero-byte starter.
        check_immutable(immutable, list(pages(assets)), required=True)
        upload(db_files, clobber=True)
        check_immutable(db_files, list(pages(assets)), required=True)
        upload([current], clobber=True)
        check_immutable([*immutable, *db_files, current], list(pages(assets)), required=True)

    superseded = old_packages.keys() - {p.file for p in manifest.packages}
    for name in sorted(superseded):
        sig_name = f"{name}.sig"
        package, signature = remote.get(name), remote.get(sig_name)
        if package is None:
            if signature is not None:
                print(f"Keeping {sig_name}: the archived package is absent", file=sys.stderr)
            continue
        digests = old_packages[name]
        if len(digests) != 1 or name_counts[name] > 1 or name_counts[sig_name] > 1:
            print(f"Keeping {name} and any signature: conflicting inventory", file=sys.stderr)
            continue
        expected = f"sha256:{next(iter(digests))}"
        if package.get("state") != "uploaded" or package.get("digest") != expected:
            print(f"Keeping {name} and any signature: no uploaded package matches "
                  "the archived digest", file=sys.stderr)
            continue
        try:
            package_id = positive_int(package.get("id"))
            signature_id = (positive_int(signature.get("id"))
                            if signature is not None and signature.get("state") == "uploaded"
                            else None)
        except ValueError:
            print(f"Keeping {name} and any signature: invalid release asset ID", file=sys.stderr)
            continue
        if name in trial_packages:
            # One matching duplicate is not authority. Every listed trial
            # manifest for R must agree on the target, filename and hash.
            source, pkg = trial_packages[name]
            if claims[name, source.target] != name_counts[f"set-{source.set}.json"]:
                print(f"Keeping {name}: ambiguous trial snapshot", file=sys.stderr)
                continue
            if not trial_package_matches(releases, remote, source.set, pkg):
                print(f"Keeping {name}: unverified trial signature", file=sys.stderr)
                continue
        # Keep the matching package as authority for a retry if deleting its signature fails.
        if signature_id is not None:
            gh("api", f"{releases}/assets/{signature_id}", "--method", "DELETE")
        gh("api", f"{releases}/assets/{package_id}", "--method", "DELETE")


def report(args) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9.-]*", args.key):
        raise ValueError("invalid report key")
    marker = f"<!-- arch-repo:{args.key} -->"
    base = f"repos/{args.repo}"
    issues = f"{base}/issues"
    found = [issue for issue in pages(f"{issues}?state=all&labels=arch-repo&per_page=100")
             if "pull_request" not in issue
             and (issue["body"] or "").split("\n", 1)[0] == marker]
    if len(found) > 1:
        raise ValueError("more than one issue matches the report key")
    issue = found[0] if found else None
    if issue:
        number = positive_int(issue["number"])
        endpoint = f"{issues}/{number}"
    if args.operation == "resolve":
        if issue and issue["state"] == "open":
            gh("api", f"{endpoint}/comments", "--method", "POST", "--input", "-",
               body={"body": "Resolved."})
            gh("api", endpoint, "--method", "PATCH", "--input", "-", body={"state": "closed"})
        return
    body = f"{marker}\n\n{text(args.body_file).rstrip()}"
    update = {"title": args.title, "body": body}
    if issue is None:
        label = f"{base}/labels/arch-repo"
        if gh("api", label, allow=404) is None:
            created = gh("api", f"{base}/labels", "--method", "POST", "--input", "-", allow=422,
                         body={"name": "arch-repo", "description": "Arch full-profile automation",
                               "color": "006b75"})
            if created is None:
                gh("api", label)  # Another condition may have created it at the same time.
        update["labels"] = ["arch-repo"]
        gh("api", issues, "--method", "POST", "--input", "-", body=update)
    elif (issue["title"], issue["body"], issue["state"]) != (args.title, body, "open"):
        update["state"] = "open"
        gh("api", endpoint, "--method", "PATCH", "--input", "-", body=update)
        gh("api", f"{endpoint}/comments", "--method", "POST", "--input", "-",
           body={"body": "The condition changed. See the updated issue description."})


def main() -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(required=True)
    publish = commands.add_parser("publish-candidates")
    publish.add_argument("--repo", required=True)
    publish.add_argument("--db", required=True)
    publish.add_argument("--keys-dir", type=Path)
    publish.add_argument("outdir", type=Path)
    publish.set_defaults(action=candidates)
    for operation in ("open", "resolve"):
        command = commands.add_parser(operation)
        command.add_argument("key")
        if operation == "open":
            command.add_argument("title")
            command.add_argument("body_file", type=Path)
        command.set_defaults(action=report, operation=operation, repo=os.environ.get(
            "GITHUB_REPOSITORY", "archledger/plasma-fusion-full-arch"))

    args = parser.parse_args()
    try:
        if not REPO.fullmatch(args.repo):
            raise ValueError("expected a repository as OWNER/NAME")
        args.action(args)
        return 0
    except Collision as error:
        reason, status = str(error), 4
    except (OSError, ValueError, KeyError, TypeError) as error:
        reason, status = str(error), 2
    print(f"{parser.prog}: {' '.join(reason.splitlines())}", file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main())
