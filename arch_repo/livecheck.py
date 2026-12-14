# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The checks of a Qt rebuild that sign-set.sh cannot make itself (R24; Task 11 rule 4).

bin/check-rebuild.sh runs check() in publish-repo, which holds arch-repo-publish from this check
through publish-live.sh. It runs in the step right before the signing step, with gh's token, as
root (the probes run pacman -Sy), and without the signing key: it refuses to start if
ARCH_REPO_SIGNING_KEY is set, and no program it starts, but gh, inherits a credential in its
environment. (Root processes could still read one another's from /proc: the trust is the same
as for the tools the job installs as root, ruling R38.)
Neither the dispatcher nor verify-set decides eligibility: everything is read again here.

1. The verified artifact: a rebuild set this run's request (--inputs, --set, --run-url) binds,
   whose packages pin Qt exactly.
2. The current live release: the newest published live-<P>, GitHub's latest, read from the
   releases. Live set P must be the request's live_set. Its set.json, signed database and anchor
   packages (kwin-fusion, plasma-fusion, plasma-fusion-full), each by asset ID, must pass
   livegate.verify_baseline with the pinned key, which binds set.json's sources, tags and set
   number to the signed packages (R41). No live release, or an unreadable or inconsistent one,
   refuses.
3. livegate.check_rebuild: the same sources and tags, pkgver and Plasma series as live, a higher
   set number, expect for exactly live's Qt modules, and the rebuilt pins equal to expect.
4. Both owner tags, live's, on live's commits, with bin/verify-tag.py.
5. Arch's [extra] (bin/resolve.sh, bin/arch-versions.sh): live set P fails, and only on its own
   exact Qt pins (classify is "qt", and each unsatisfied dependency is one of the pins the signed
   database carries, never a Qt pin of Arch's own packages). [extra] has every live Qt module, each
   unsatisfied pin moved upstream, and expect is exactly [extra]'s Qt. The complete rebuilt set
   resolves there. A probe error refuses.
6. Last, right before the signing step: live is read again and must be the same release with the
   same bytes. Then the baseline (livegate.baseline_files: set.json, plasma-fusion-full.db and
   .db.sig, and the anchor packages) is written to BASELINE for sign-set.sh --live-baseline, which
   verifies it again before it reads the key.

A stale record that the rebuild refreshes on the way is allowed (pre-flight R15) but never a
reason: only the Qt failure is. Any failure exits 2 and writes no baseline.
"""

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
from collections import Counter
from pathlib import Path

from .github import decode, gh
from .live import CREDENTIAL, Verifier, asset_list, download, published_live, release_list
from .live import scrub_environment
from .livegate import (
    Baseline, baseline_files, check_rebuild, package_qt_pins, verify_baseline,
)
from .manifest import DB_LIVE, Manifest, expect_text, load, no_repeated_keys
from .publish import REPO, ROOT, check_packages, check_request, files, text
from .versions import UPSTREAM, classify

SIGNING_KEY = "ARCH_REPO_SIGNING_KEY"
_UPSTREAM = re.compile(UPSTREAM)


def child_env() -> dict[str, str]:
    """The environment of every program the checks start but gh: no credential at all."""
    return {name: value for name, value in os.environ.items() if not CREDENTIAL.search(name)}


def current_live(repo: str) -> tuple[int, dict] | None:
    """The newest published live-<P> and its release, which must be GitHub's latest release, or
    None when the complete release listing has no published live release."""
    releases = f"repos/{repo}/releases"
    live = published_live(release_list(releases))
    if not live:
        return None
    number = max(live)
    release = live[number]
    latest = gh("api", f"{releases}/latest", allow=404)
    latest = decode(latest) if latest is not None else None
    if not (isinstance(latest, dict) and latest.get("id") == release["id"]
            and latest.get("tag_name") == release["tag_name"]):
        raise ValueError(f"GitHub's latest release is not live-{number}, the newest live set: "
                         "the live baseline is inconsistent")
    return number, release


def download_baseline(repo: str, number: int, release: dict, verifier: Verifier,
                      directory: Path) -> Baseline:
    """Live set NUMBER's baseline files (livegate.baseline_files), each by asset ID, verified
    (livegate.verify_baseline)."""
    releases = f"repos/{repo}/releases"
    inventory = asset_list(releases, release["id"])
    names = Counter(asset.get("name") for asset in inventory)
    by_name = {asset.get("name"): asset for asset in inventory}
    directory.mkdir()

    def fetch(name: str) -> bytes:
        if names[name] != 1:
            raise ValueError(f"live-{number}: {name} is missing or listed twice")
        data = download(releases, by_name[name])
        if by_name[name].get("digest") not in (None, f"sha256:{hashlib.sha256(data).hexdigest()}"):
            raise ValueError(f"live-{number}: {name} differs from its listed digest")
        (directory / name).write_bytes(data)
        return data

    # set.json names the anchor packages; verify_baseline then checks it against them.
    for name in baseline_files(load(fetch("set.json").decode()))[1:]:
        fetch(name)
    baseline = verify_baseline(directory, verifier)
    if baseline.manifest.set != number:
        raise ValueError(f"live-{number}'s set.json describes set {baseline.manifest.set}")
    return baseline


def check_tags(manifest: Manifest) -> None:
    """Both of the owner's signed tags on the live set's commits (bin/verify-tag.py)."""
    for project, source in (("KWin", manifest.sources.kwin),
                            ("Plasma Fusion", manifest.sources.plasma_fusion)):
        result = subprocess.run(
            [sys.executable, "-P", str(ROOT / "bin/verify-tag.py"),
             f"https://github.com/{source.repo}.git", source.tag, source.commit],
            capture_output=True, env=child_env())
        # Its output can carry remote text: only our own reaches the log.
        if result.returncode:
            raise ValueError(f"{project}: tag {source.tag} is not verified as the owner's signed "
                             f"tag on {source.commit}")


def probe(script: str, *argv: str) -> list[str]:
    """bin/SCRIPT's stdout lines; any failure, which proves nothing, refuses."""
    result = subprocess.run(["bash", str(ROOT / "bin" / script), *argv], capture_output=True,
                            env=child_env())
    if result.returncode:
        why = result.stderr.decode(errors="replace").strip().splitlines()[-1:] or [""]
        raise ValueError(f"{script} failed (exit {result.returncode}): {why[0][:300]}")
    return result.stdout.decode().splitlines()


def extra_versions(names: list[str], server: list[str],
                   target: str = "extra") -> dict[str, str | None]:
    """[extra]'s upstream version of each name, or TARGET's (testing for the watch's record
    moves), None where an explicit NAME - confirms it absent."""
    lines = probe("arch-versions.sh", "--target", target, "--allow-missing", *server, *names)
    if len(lines) != len(names):
        raise ValueError("arch-versions.sh did not answer once for each name")
    found = {}
    for name, line in zip(names, lines):
        words = line.split(" ")
        if len(words) != 2 or words[0] != name or not (
                words[1] == "-" or _UPSTREAM.fullmatch(words[1])):
            raise ValueError(f"arch-versions.sh: an unexpected answer for {name}")
        found[name] = None if words[1] == "-" else words[1]
    return found


def resolve(repo: Path, server: list[str], name: str = DB_LIVE) -> list[str]:
    """resolve.sh's answer for plasma-fusion-full from the database NAME.db in REPO, by default
    named as users name it, and [extra]."""
    return probe("resolve.sh", "--target", "extra", "--repo", f"{name}=file://{repo}",
                 *server, DB_LIVE)


def qt_move(live: Baseline, expect: dict[str, str], server: list[str], scratch: Path) -> list[str]:
    """Step 5's live part. Returns live's unsatisfied pins."""
    number = live.manifest.set
    repo = scratch / "live-repo"
    repo.mkdir()
    (repo / f"{DB_LIVE}.db").write_bytes(live.files[f"{DB_LIVE}.db"])
    lines = resolve(repo, server)
    if lines == ["ok"]:
        raise ValueError(f"live set {number} resolves against [extra]: there is no Qt move to "
                         "rebuild for")
    unsatisfied = []
    for line in lines:
        word, _, dep = line.partition(" ")
        if word != "unsatisfied" or not dep:
            raise ValueError("resolve.sh printed a line that is neither ok nor unsatisfied")
        unsatisfied.append(dep)
    if not unsatisfied:
        raise ValueError("resolve.sh printed nothing")
    pins = {f"{module}={version}" for module, version in live.qt.items()}
    kind = classify(unsatisfied, live.manifest.pins)
    others = [dep for dep in unsatisfied if dep not in pins]
    if kind != "qt" or others:
        raise ValueError(f"live set {number} fails in [extra] not only on its exact Qt pins "
                         f"({kind}): {', '.join(others or unsatisfied)}")
    modules = sorted(live.manifest.pins["qt_modules"])
    fresh = extra_versions(modules, server)
    missing = [module for module in modules if fresh[module] is None]
    if missing:
        raise ValueError(f"[extra] lacks live's Qt modules {', '.join(missing)}")
    for dep in unsatisfied:
        module, version = dep.split("=", 1)
        if fresh[module] == version:
            raise ValueError(f"[extra] still has {module} {version}: not an upstream Qt move")
    stale = [f"{module}={expect[module]} ([extra] has {fresh[module]})" for module in modules
             if expect[module] != fresh[module]]
    if stale:
        raise ValueError(f"expect is stale or missing a move: {', '.join(stale)}")
    return unsatisfied


def rebuilt_resolves(setdir: Path, manifest: Manifest, server: list[str], scratch: Path) -> None:
    """The complete rebuilt set installs from [extra] in the series it holds."""
    repo = scratch / "rebuilt-repo"
    repo.mkdir()
    packages = [str((setdir / p.file).absolute()) for p in manifest.packages]
    subprocess.run(["repo-add", "-q", str(repo / f"{DB_LIVE}.db.tar.gz"), *packages],
                   check=True, capture_output=True, env=child_env())
    lines = resolve(repo, server)
    if lines != ["ok"]:
        raise ValueError(f"the rebuilt set {manifest.set} does not resolve against [extra]: "
                         f"{', '.join(lines)}")


def check(args) -> int:
    if SIGNING_KEY in os.environ:
        raise ValueError(f"{SIGNING_KEY} is in the check's environment; only the signing step "
                         "may hold the key")
    scrub_environment()
    if not REPO.fullmatch(args.repo):
        raise ValueError("expected a repository as OWNER/NAME")
    if os.path.lexists(args.baseline):
        raise ValueError("the baseline path already exists")
    server = ["--server-root", args.server_root] if args.server_root else []
    # 1. The verified artifact and this run's request.
    inputs = json.loads(text(args.inputs), object_pairs_hook=no_repeated_keys)
    entries = files(args.setdir)
    manifest = load(text(args.setdir / "set.json"))
    if manifest.kind != "rebuild":
        raise ValueError(f"set {manifest.set} is a {manifest.kind}; only a rebuild is checked here")
    check_request(manifest, inputs, args.set, args.run_url)
    rebuilt_qt = package_qt_pins(manifest, check_packages(args.setdir, manifest, entries))
    requested = int(inputs["live_set"])  # check_request: a positive decimal for a rebuild
    with tempfile.TemporaryDirectory(prefix="check-rebuild-") as scratch:
        scratch = Path(scratch)
        home = scratch / "gnupg"
        home.mkdir(mode=0o700)
        verifier = Verifier(args.keys_dir, home)
        # 2. The current live release.
        found = current_live(args.repo)
        if found is None:
            raise ValueError("no live release: a Qt rebuild rebuilds the current live set")
        number, release = found
        if number != requested:
            raise ValueError(f"live is set {number}, but this rebuild was requested for set "
                             f"{requested}")
        live = download_baseline(args.repo, number, release, verifier, scratch / "live")
        # 3, 4 and 5.
        expect = check_rebuild(live, manifest, rebuilt_qt, inputs)
        check_tags(live.manifest)
        moved = qt_move(live, expect, server, scratch)
        rebuilt_resolves(args.setdir, manifest, server, scratch)
        # 6. Live is still exactly the baseline checked.
        again = current_live(args.repo)
        if again is None or again[0] != number or again[1]["id"] != release["id"]:
            raise ValueError(f"live changed while it was checked: live-{number} is no longer the "
                             "newest live release")
        if download_baseline(args.repo, number, again[1], verifier,
                             scratch / "again").files != live.files:
            raise ValueError(f"live changed while it was checked: live-{number}'s files differ")
        staging = Path(tempfile.mkdtemp(prefix=".live-baseline-", dir=args.baseline.parent))
        for name, data in live.files.items():
            (staging / name).write_bytes(data)
        staging.rename(args.baseline)
    print(f"Live set {number} fails in [extra] only on its exact Qt pins: {', '.join(moved)}.")
    print(f"Set {manifest.set} rebuilds live's own signed sources against [extra]'s Qt "
          f"({expect_text(expect)}) and resolves there.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="check-rebuild", description=__doc__.split("\n")[0])
    parser.add_argument("--repo", required=True, help="OWNER/NAME, whose releases hold live")
    parser.add_argument("--keys-dir", type=Path, required=True,
                        help="FINGERPRINT and plasma-fusion-full-arch.asc")
    parser.add_argument("--inputs", type=Path, required=True, help="the run's workflow inputs")
    parser.add_argument("--set", required=True, help="this run's set number")
    parser.add_argument("--run-url", required=True, help="the trusted build workflow run URL")
    parser.add_argument("--server-root", help="the probes' Arch mirror (default theirs)")
    parser.add_argument("setdir", type=Path, help="the verified rebuild artifact")
    parser.add_argument("baseline", type=Path, help="where to write the verified live baseline")
    args = parser.parse_args()
    try:
        return check(args)
    except subprocess.CalledProcessError as error:
        reason = f"{Path(error.cmd[0]).name} failed (exit {error.returncode})"
    except KeyError as error:
        reason = f"missing {error}"
    except (OSError, ValueError, TypeError, tarfile.TarError, subprocess.SubprocessError) as error:
        reason = str(error)
    # Our own text on one line: nothing read can start a GitHub workflow command.
    print(f"{parser.prog}: {' '.join(reason.splitlines())}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
