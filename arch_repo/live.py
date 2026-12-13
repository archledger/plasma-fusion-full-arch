# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Publish a signed set as the newest live release, live-<R>, which becomes GitHub's latest.

Users' Server is releases/latest/download, so publishing the release switches the database, its
signatures and the packages at once. Before any change the publisher verifies what it publishes
and the previous live set it carries. It builds the release as a draft, reads every asset back by
its ID, and only then publishes it as latest. Exit codes: 2 refused or failed before publishing,
5 the draft differs from the expected assets (it stays a draft), 6 published but
releases/latest/download/set.json did not serve this set.
"""

import argparse
import hashlib
import os
import re
import subprocess
import sys
import tarfile
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from .github import decode, gh, pages, positive_int
from .manifest import DB_LIVE, Manifest, load
from .publish import REPO, digest, files, regular
from .tags import RELEASE_FPR

TAG = re.compile(r"live-([1-9][0-9]*)")
# Names GitHub keeps as uploaded (it renames others); gh also reads "#" as a label separator.
ASSET = re.compile(r"[A-Za-z0-9@_+][A-Za-z0-9@._+-]*")
KEY = "plasma-fusion-full-arch.asc"
DB_FILES = tuple(f"{DB_LIVE}.{ext}" for ext in ("db", "db.sig", "files", "files.sig"))
TITLE = "Plasma Fusion full profile, set {}"
KEEP = 10  # live releases kept, by set number
TRIES = 5  # reads of releases/latest/download/set.json after publishing
INTERVAL = 10  # seconds between them; PUBLISH_LIVE_INTERVAL overrides it for tests
# gpgv status codes that make a signature unacceptable even when GOODSIG or VALIDSIG appears.
REFUSED = frozenset("BADSIG ERRSIG EXPSIG EXPKEYSIG REVKEYSIG KEYEXPIRED KEYREVOKED "
                    "NO_PUBKEY SIGEXPIRED".split())


class DraftMismatch(ValueError):
    """The draft's assets differ from the expected list: exit 5, and it stays a draft."""


class LatestUnverified(ValueError):
    """The release is published, but latest does not serve this set: exit 6."""


class Verifier:
    """Detached signatures by the pinned repository key alone, checked with gpgv."""

    def __init__(self, keys: Path, home: Path):
        pin = regular(keys / "FINGERPRINT").read_bytes()
        if not re.fullmatch(rb"[0-9A-F]{40}\n", pin):
            raise ValueError("expected a single repository key in FINGERPRINT")
        self.pin = pin.decode().strip()
        if self.pin == RELEASE_FPR:
            raise ValueError("FINGERPRINT names the owner's release key, which never signs here")
        self.key = regular(keys / KEY)
        armored = self.key.read_bytes()
        gpg = ["gpg", "--no-options", "--batch", "--no-autostart", "--homedir", str(home)]
        env = {"GNUPGHOME": str(home)}
        listing = subprocess.run([*gpg, "--with-colons", "--show-keys"], input=armored,
                                 capture_output=True, env=env, check=True).stdout.decode()
        rows = [row.split(":") for row in listing.splitlines()]
        keys_listed = [row for row in rows if row[0] in ("pub", "sub", "sec", "ssb")]
        # Validity r, e, d or i: revoked, expired, disabled or invalid.
        if ([row[0] for row in keys_listed] != ["pub"] or keys_listed[0][1] in ("r", "e", "d", "i")
                or [row[9] for row in rows if row[0] == "fpr"] != [self.pin]):
            raise ValueError(f"{KEY} is not exactly the valid public key {self.pin}")
        self.home = home
        self.keyring = home / "repository.gpg"
        self.keyring.write_bytes(subprocess.run([*gpg, "--dearmor"], input=armored,
                                                capture_output=True, env=env,
                                                check=True).stdout)

    def check(self, signature: Path, data: Path, name: str | None = None) -> None:
        result = subprocess.run(
            ["gpgv", "--homedir", str(self.home), "--keyring", str(self.keyring),
             "--status-fd", "1", str(signature), str(data)],
            capture_output=True, env={"GNUPGHOME": str(self.home)})
        lines = [line.split() for line in result.stdout.decode(errors="replace").splitlines()
                 if line.startswith("[GNUPG:] ")]
        codes = [line[1] for line in lines if len(line) > 1]
        good = [line for line in lines if line[1:2] == ["GOODSIG"] and len(line) > 2]
        valid = [line for line in lines if line[1:2] == ["VALIDSIG"] and len(line) == 12]
        # VALIDSIG <signing key> ... <class> <primary key>: one binary (00) signature by the pin.
        if (result.returncode or codes.count("NEWSIG") != 1 or codes.count("GOODSIG") != 1
                or codes.count("VALIDSIG") != 1 or len(good) != 1 or len(valid) != 1
                or REFUSED & set(codes) or valid[0][2] != self.pin or valid[0][11] != self.pin
                or valid[0][10] != "00" or not self.pin.endswith(good[0][2])):
            raise ValueError(f"{name or data.name}: not one good signature by {self.pin}")


def database_packages(path: Path) -> dict[str, str]:
    """The package files and SHA-256 digests a repo-add database or file list names."""
    out = {}
    with tarfile.open(path, "r:*") as tar:
        for member in tar:
            parts = member.name.split("/")
            if member.isdir() and len(parts) == 1:
                continue
            if not member.isfile() or len(parts) != 2 or parts[1] not in ("desc", "files"):
                raise ValueError(f"{path.name}: unexpected entry in the database")
            if parts[1] == "files":
                continue
            fields = {}
            for block in tar.extractfile(member).read().decode().split("\n\n"):
                lines = block.strip("\n").split("\n")
                if lines[0].startswith("%"):
                    fields[lines[0]] = lines[1:]
            names, sums = fields.get("%FILENAME%"), fields.get("%SHA256SUM%")
            if not names or not sums or len(names) != 1 or len(sums) != 1 or names[0] in out:
                raise ValueError(f"{path.name}: unexpected package entry in the database")
            out[names[0]] = sums[0]
    return out


def packages_of(manifest: Manifest) -> dict[str, str]:
    return {p.file: p.sha256 for p in manifest.packages}


def verify_output(outdir: Path, verifier: Verifier) -> tuple[Manifest, bytes, list[Path]]:
    """The signed set: exactly what sign-set.sh writes, consistent and signed by the pin."""
    entries = files(outdir)
    if "set.json" not in entries:
        raise ValueError("set.json is missing")
    data = entries["set.json"].read_bytes()
    manifest = load(data.decode())
    if manifest.signing != "repo":
        raise ValueError(f"set {manifest.set} is signed for a throwaway trial; "
                         "only the repository key publishes live")
    if manifest.kind == "candidate" and not manifest.approval:
        raise ValueError("a candidate reaches live only by promotion, with its approval recorded")
    expected = {"set.json", *DB_FILES}
    for pkg in manifest.packages:
        expected.update((pkg.file, f"{pkg.file}.sig"))
    if set(entries) != expected:
        raise ValueError(f"the signed set: missing {sorted(expected - entries.keys())}, "
                         f"unexpected {sorted(entries.keys() - expected)}")
    for pkg in manifest.packages:
        if digest(entries[pkg.file]) != pkg.sha256:
            raise ValueError(f"{pkg.file}: sha256 differs from set.json")
        verifier.check(entries[f"{pkg.file}.sig"], entries[pkg.file])
    for name in (f"{DB_LIVE}.db", f"{DB_LIVE}.files"):
        verifier.check(entries[f"{name}.sig"], entries[name])
        if database_packages(entries[name]) != packages_of(manifest):
            raise ValueError(f"{name} does not list exactly the packages of set.json")
    return manifest, data, list(entries.values())


def release_list(releases: str) -> list[dict]:
    listing = list(pages(f"{releases}?per_page=100"))
    for release in listing:
        if not (isinstance(release, dict) and isinstance(release.get("tag_name"), str)
                and type(release.get("draft")) is bool
                and type(release.get("prerelease")) is bool):
            raise ValueError("unexpected release listing")
        positive_int(release.get("id"))
    return listing


def asset_list(releases: str, release_id: object) -> list[dict]:
    inventory = list(pages(f"{releases}/{positive_int(release_id)}/assets?per_page=100"))
    if not all(isinstance(asset, dict) for asset in inventory):
        raise ValueError("unexpected asset listing")
    return inventory


def published_live(listing: list[dict]) -> dict[int, dict]:
    live = {}
    for release in listing:
        match = TAG.fullmatch(release["tag_name"])
        if match is None or release["draft"]:
            continue
        number = int(match[1])
        if release["prerelease"]:
            raise ValueError(f"live-{number} is a prerelease; a maintainer must review it")
        if number in live:
            raise ValueError(f"live-{number} is listed twice")
        live[number] = release
    return live


def previous_set(args, releases: str, live: dict[int, dict], number: int) -> int | None:
    """P, the newest live set, after checking that it is GitHub's latest; None only with --first."""
    latest = gh("api", f"{releases}/latest", allow=404)
    latest = decode(latest) if latest is not None else None
    if not live:
        if not args.first:
            raise ValueError("no live release exists; the first publication needs --first")
        if latest is not None:
            raise ValueError("another release is marked latest; "
                             "refusing to replace it with the first live set")
        return None
    previous = max(live)
    if args.first:
        raise ValueError(f"live set {previous} exists; --first is only for the first publication")
    if number == previous:
        raise ValueError(f"live-{number} is already published")
    if number < previous:
        raise ValueError(f"set {number} is not newer than live set {previous}")
    if not (isinstance(latest, dict) and latest.get("id") == live[previous]["id"]
            and latest.get("tag_name") == f"live-{previous}"):
        raise ValueError(f"the latest release is not live-{previous}, the newest live set")
    return previous


def download(releases: str, asset: dict) -> bytes:
    if asset.get("state") != "uploaded":
        raise ValueError(f"{asset.get('name')} is not a complete upload")
    return gh("api", f"{releases}/assets/{positive_int(asset.get('id'))}",
              "-H", "Accept: application/octet-stream")


def previous_files(releases: str, release: dict, number: int, verifier: Verifier,
                   scratch: Path) -> list[Path]:
    """Set P's packages and signatures from live-P, as P's manifest and signed database name
    them and the pinned key signed them."""
    try:
        inventory = asset_list(releases, release["id"])
        names = Counter(asset.get("name") for asset in inventory)
        remote = {asset.get("name"): asset for asset in inventory}

        def fetch(name: str, path: Path, sha: str | None = None) -> Path:
            if names[name] != 1:
                raise ValueError(f"{name} is missing or listed twice")
            data = download(releases, remote[name])
            actual = hashlib.sha256(data).hexdigest()
            if remote[name].get("digest") not in (None, f"sha256:{actual}") or sha not in (
                    None, actual):
                raise ValueError(f"{name}: bytes differ from set {number}'s manifest")
            path.write_bytes(data)
            return path

        (scratch / "database").mkdir()
        manifest = load(fetch("set.json", scratch / "database/set.json").read_text())
        if manifest.set != number or manifest.signing != "repo":
            raise ValueError(f"set.json describes set {manifest.set}, {manifest.signing}")
        database = fetch(f"{DB_LIVE}.db", scratch / "database" / f"{DB_LIVE}.db")
        verifier.check(fetch(f"{DB_LIVE}.db.sig", Path(f"{database}.sig")), database)
        if database_packages(database) != packages_of(manifest):
            raise ValueError("the signed database does not list set.json's packages")
        carried = []
        for pkg in manifest.packages:
            path = fetch(pkg.file, scratch / pkg.file, pkg.sha256)
            signature = fetch(f"{pkg.file}.sig", scratch / f"{pkg.file}.sig")
            verifier.check(signature, path)
            carried.extend((path, signature))
        return carried
    except (KeyError, TypeError, ValueError, tarfile.TarError) as error:
        raise ValueError(f"live-{number}: {error}") from None


def find_draft(listing: list[dict], tag: str, title: str) -> dict | None:
    found = [r for r in listing
             if r["draft"] and (r["tag_name"] == tag or r.get("name") == title)]
    if len(found) > 1:
        raise ValueError(f"more than one draft could be {tag}; a maintainer must remove them")
    if not found:
        return None
    draft = found[0]
    if draft["tag_name"] != tag:
        raise ValueError(f"a draft titled {title!r} has another tag")
    if draft.get("name") != title or draft["prerelease"] or draft.get(
            "target_commitish") != "main":
        raise DraftMismatch(f"draft {tag} has another title, target or prerelease state")
    return draft


def check_draft(tag: str, inventory: list[dict], expected: dict[str, tuple[Path, str]],
                releases: str | None = None) -> set[str]:
    """The draft's assets that match; with releases, require all of them and read each back."""
    seen = set()
    for asset in inventory:
        name = asset.get("name")
        if not (isinstance(name, str) and ASSET.fullmatch(name) and name in expected):
            raise DraftMismatch(f"draft {tag} holds an unexpected asset")
        if name in seen:
            raise DraftMismatch(f"draft {tag} holds {name} twice")
        path, sha = expected[name]
        if asset.get("state") != "uploaded":
            raise DraftMismatch(f"draft {tag}: {name} is an incomplete upload")
        if (asset.get("size") != path.stat().st_size
                or asset.get("digest") not in (None, f"sha256:{sha}")):
            raise DraftMismatch(f"draft {tag}: {name} differs from the set")
        seen.add(name)
    if releases is not None:
        if seen != expected.keys():
            raise DraftMismatch(f"draft {tag} lacks {sorted(expected.keys() - seen)}")
        # The digest field can be null; the bytes read back by asset ID decide.
        for asset in inventory:
            if hashlib.sha256(download(releases, asset)).hexdigest() != expected[asset["name"]][1]:
                raise DraftMismatch(f"draft {tag}: {asset['name']} differs from the set")
    return seen


def notes(manifest: Manifest, previous: int | None) -> str:
    sources, pins = manifest.sources, manifest.pins
    low, high = pins["bounds"]
    lines = [
        f"Set {manifest.set} of the Plasma Fusion full profile for Arch Linux "
        f"({manifest.kind}, built against `[{manifest.target}]`).",
        "",
        f"- KWin fork: {sources.kwin.repo} `{sources.kwin.tag}` at `{sources.kwin.commit}`",
        f"- Plasma Fusion: {sources.plasma_fusion.repo} "
        f"`{sources.plasma_fusion.tag or 'untagged'}` at `{sources.plasma_fusion.commit}`",
        f"- Recipes: {sources.recipes.repo} at `{sources.recipes.commit}`",
        f"- Qt {pins['qt']}: {', '.join(pins['qt_modules'])}",
        f"- Plasma {pins['plasma']}, held at `>= {low}` and `< {high}`",
    ]
    if previous is not None:
        lines += ["", f"Set {previous}'s packages and signatures are attached too, for clients "
                  "that still have its database."]
    return "\n".join(lines) + "\n"


def retry_interval() -> int:
    value = os.environ.get("PUBLISH_LIVE_INTERVAL", str(INTERVAL))
    if not re.fullmatch(r"0|[1-9][0-9]{0,2}", value):
        raise ValueError("PUBLISH_LIVE_INTERVAL must be whole seconds")
    return int(value)


def verify_latest(repo: str, number: int, data: bytes, interval: int) -> None:
    """What users download: releases/latest/download/set.json must be set NUMBER's bytes."""
    url = f"https://github.com/{repo}/releases/latest/download/set.json"
    # The download is public; no token goes to curl.
    env = {name: value for name, value in os.environ.items() if not name.endswith("TOKEN")}
    for attempt in range(TRIES):
        if attempt:
            time.sleep(interval)
        result = subprocess.run(["curl", "-q", "-fsSL", "--proto", "=https", "--max-time", "60",
                                 "--", url], capture_output=True, env=env)
        if result.returncode == 0 and result.stdout == data:
            return
    raise LatestUnverified(f"live-{number} is published, but {url} did not serve set {number} "
                           f"in {TRIES} tries; no automatic rollback, nothing was pruned")


def publish_draft(repo: str, releases: str, tag: str, draft_id: int) -> None:
    try:
        gh("release", "edit", tag, "--repo", repo, "--draft=false", "--latest")
    except ValueError:
        try:
            state = decode(gh("api", f"{releases}/{draft_id}"))
        except ValueError:
            state = None
        if not (isinstance(state, dict) and state.get("draft") is False):
            raise ValueError(f"gh release edit failed; {tag} is still a draft or its state is "
                             "unknown. Check it, then rerun to resume") from None
        print(f"gh release edit failed, but {tag} is published; checking latest",
              file=sys.stderr)


def prune(repo: str, releases: str, number: int) -> None:
    """Delete the live releases older than the newest KEEP, by set number, and their tags."""
    live, drafts = {}, Counter()
    for release in release_list(releases):
        match = TAG.fullmatch(release["tag_name"])
        if match is None:
            continue
        if release["draft"]:
            drafts[release["tag_name"]] += 1
        elif not release["prerelease"]:
            live.setdefault(int(match[1]), []).append(release)
    newest = sorted(live, reverse=True)
    if newest[:1] != [number]:
        raise ValueError(f"live-{number} is published and verified, but it is not the newest "
                         "live release; nothing was pruned")
    failed = []
    for old in newest[KEEP:]:
        tag = f"live-{old}"
        # gh finds a release by tag among published releases and drafts alike.
        if len(live[old]) != 1 or drafts[tag]:
            print(f"Keeping {tag}: another release or draft has the same tag", file=sys.stderr)
            continue
        try:
            gh("release", "delete", tag, "--repo", repo, "--cleanup-tag", "--yes")
            print(f"Deleted {tag} and its tag")
        except ValueError:
            failed.append(tag)
    if failed:
        raise ValueError(f"live-{number} is published and verified, but deleting "
                         f"{', '.join(failed)} failed; the next publication prunes again")


def publish(args) -> None:
    with TemporaryDirectory(prefix="publish-live-") as scratch:
        scratch = Path(scratch)
        home = scratch / "gnupg"
        home.mkdir(mode=0o700)
        verifier = Verifier(args.keys_dir, home)
        manifest, data, local = verify_output(args.outdir, verifier)
        interval = retry_interval()
        number = manifest.set
        tag, title = f"live-{number}", TITLE.format(number)
        releases = f"repos/{args.repo}/releases"

        listing = release_list(releases)
        live = published_live(listing)
        previous = previous_set(args, releases, live, number)
        draft = find_draft(listing, tag, title)
        carried = []
        if previous is not None:
            (scratch / "previous").mkdir()
            carried = previous_files(releases, live[previous], previous, verifier,
                                     scratch / "previous")
        expected = {}
        for path in (*local, verifier.key, *carried):
            if (not ASSET.fullmatch(path.name) or ".." in path.name or path.name in expected
                    or "#" in str(path.absolute())):
                raise ValueError(f"{path.name!r} cannot be uploaded under its own name")
            expected[path.name] = (path, digest(path))

        if draft is None:
            text = scratch / "notes.md"
            text.write_text(notes(manifest, previous))
            gh("release", "create", tag, "--repo", args.repo, "--draft", "--target", "main",
               "--title", title, "--notes-file", str(text))
            draft = find_draft(release_list(releases), tag, title)
            if draft is None:
                raise ValueError(f"the new draft {tag} is not listed")
        draft_id = positive_int(draft["id"])
        # An interrupted run resumes only if every asset already there is exactly expected.
        present = check_draft(tag, asset_list(releases, draft_id), expected)
        missing = [str(path.absolute()) for name, (path, _) in sorted(expected.items())
                   if name not in present]
        if missing:
            gh("release", "upload", tag, "--repo", args.repo, *missing)
        check_draft(tag, asset_list(releases, draft_id), expected, releases)

        publish_draft(args.repo, releases, tag, draft_id)
        verify_latest(args.repo, number, data, interval)
    print(f"Published {tag}; releases/latest/download serves set {number}")
    prune(args.repo, releases, number)


def main() -> int:
    parser = argparse.ArgumentParser(prog="publish-live", description=__doc__.split("\n")[0])
    parser.add_argument("--repo", required=True, help="OWNER/NAME")
    parser.add_argument("--keys-dir", type=Path, required=True,
                        help="FINGERPRINT and plasma-fusion-full-arch.asc")
    parser.add_argument("--first", action="store_true",
                        help="the first live publication; refused once any live set exists")
    parser.add_argument("outdir", type=Path, help="sign-set.sh --db plasma-fusion-full output")
    args = parser.parse_args()
    try:
        if not REPO.fullmatch(args.repo):
            raise ValueError("expected a repository as OWNER/NAME")
        publish(args)
        return 0
    except DraftMismatch as error:
        reason, status = str(error), 5
    except LatestUnverified as error:
        reason, status = str(error), 6
    except (OSError, ValueError, KeyError, TypeError, tarfile.TarError,
            subprocess.SubprocessError) as error:
        reason, status = str(error), 2
    # Our own text only: no GitHub response reaches the log.
    print(f"{parser.prog}: {' '.join(reason.splitlines())}", file=sys.stderr)
    return status


if __name__ == "__main__":
    sys.exit(main())
