# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Mutations for the candidates release and keyed issues."""

import argparse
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

from .manifest import DB_BETA, DB_CANDIDATES, Manifest, candidate_db, load, no_repeated_keys
from .publish import REPO, digest, files, text


class Collision(ValueError):
    """An immutable release asset has different bytes."""


def gh(*args: str, body: dict | None = None, allow: int = 0) -> bytes | None:
    inp = json.dumps(body).encode() if body is not None else None
    result = subprocess.run(["gh", *args], input=inp, capture_output=True)
    if result.returncode == 0:
        return result.stdout
    if allow and result.stderr.rstrip().endswith(f"(HTTP {allow})".encode()):
        return None
    # Do not relay GitHub's response into the workflow log.
    raise ValueError(f"gh {args[0]} failed (exit {result.returncode})")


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


def release_manifest(releases: str, asset: dict) -> Manifest | None:
    """Read a complete manifest, or ignore a zero-byte starter left by a failed upload."""
    name = asset["name"]
    if asset["state"] == "starter" and asset.get("size") == 0:
        return None
    if asset["state"] != "uploaded":
        raise ValueError(f"{name}: expected an uploaded manifest")
    try:
        asset_id = positive_int(asset["id"])
        data = gh("api", f"{releases}/assets/{asset_id}", "-H", "Accept: application/octet-stream")
        if f"sha256:{hashlib.sha256(data).hexdigest()}" != asset["digest"]:
            raise ValueError("downloaded bytes do not match asset digest")
        return load(data.decode())
    except ValueError as error:
        raise ValueError(f"{name}: {error}") from None


def asset_matches(path: Path, asset: dict) -> bool:
    return asset["state"] == "uploaded" and asset["digest"] == f"sha256:{digest(path)}"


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
    if manifest.signing == "repo" and trial_name in entries:
        raise ValueError("a repository-signed set cannot publish a trial key")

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
    inventory = list(pages(f"{releases}/{release_id}/assets?per_page=100"))
    remote = {asset["name"]: asset for asset in inventory}

    current_name = f"current-{db}.json"
    latest = 0
    old_packages: dict[str, set[str]] = {}
    if current_name in remote:
        old = release_manifest(releases, remote[current_name])
        if old is not None:
            if old.kind != "candidate" or candidate_db(old.target) != db:
                raise ValueError(f"{current_name} belongs to another database")
            latest = old.set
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
            if old.set < manifest.set:
                for package in old.packages:
                    old_packages.setdefault(package.file, set()).add(package.sha256)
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
        groups = [packages, [snapshot], [archive_db], trial]
        for group in groups:
            for path in group:
                if path.name in remote and not asset_matches(path, remote[path.name]):
                    raise Collision(f"{path.name}: existing asset is incomplete or has "
                                    "a different digest")
        for path in (*db_files, current):
            if path.name in remote and remote[path.name]["state"] != "uploaded":
                raise ValueError(f"{path.name}: incomplete upload requires maintainer review")
        for group in groups:
            upload(group)
        upload(db_files, clobber=True)
        upload([current], clobber=True)

    superseded = old_packages.keys() - {p.file for p in manifest.packages}
    name_counts = Counter(asset["name"] for asset in inventory)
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
        # Keep the matching package as authority for a retry if deleting its signature fails.
        if signature_id is not None:
            gh("api", f"{releases}/assets/{signature_id}", "--method", "DELETE")
        gh("api", f"{releases}/assets/{package_id}", "--method", "DELETE")


def report(args) -> None:
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]*", args.key):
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
