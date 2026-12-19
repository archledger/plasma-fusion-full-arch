# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""What sign-set.sh verifies itself before the repository key signs the live database (R24).

Two kinds of set reach live: a Qt rebuild of the live set's own signed sources, and a candidate
whose promotion has recorded its approval. sign-set.sh runs prepare-sign here with the key's
variable already out of the environment, and imports the key only if it passes. From local bytes
alone it checks:

- the live baseline (--baseline DIR), or --first: DIR holds exactly baseline_files(set.json):
  set.json, plasma-fusion-full.db and plasma-fusion-full.db.sig, and the anchor packages
  kwin-fusion, plasma-fusion and plasma-fusion-full as set.json names them. The signature is one
  good binary signature by the key FINGERPRINT pins (live.Verifier, which also refuses a
  FINGERPRINT naming the owner's release key). The database lists exactly set.json's package
  files, digests, names and versions. set.json itself is not signed, so its sources, tags and set
  number must agree with the anchor packages the database signs (anchored_sources, R41). The
  packages pin each Qt module exactly at set.json's built_against version, any versioned Qt
  dependency being that pin (qt_pins; Baseline);
- a rebuild (check_rebuild): this run's request binds the set (BUILD_INPUTS, SET,
  GITHUB_REPOSITORY and GITHUB_RUN_ID through publish.check_request). live_set names the
  baseline's set, and the set number is higher. Live's three sources and two tags are equal, and
  so are the fork's and Plasma Fusion's pkgver and the Plasma series. expect names exactly live's
  Qt modules, the rebuilt packages pin exactly expect, and at least one pin moved;
- a promotion (check_promotion): a repository-key candidate, not built against kde-unstable, with
  both tags and a recorded approval that fits the set. Each status is on one of its commits, each
  Arch lane status describes this set, one is on the fork commit, and none is listed twice. Its
  set is newer than the baseline's, or --first says there is no live set.

The rest is the caller's, under arch-repo-publish and immediately before signing, because it needs
GitHub, the network or root. The caller confirms that the baseline is the current live release or,
for --first, that none exists. It also checks the owner's signed tags. For a rebuild it checks
Arch's [extra] (bin/check-rebuild.sh, arch_repo/livecheck.py). For a promotion it checks the signed
artifact binding, provenance and freshly read approval statuses (bin/promote.sh). Any failure
exits 2 before the key is read.
"""

import argparse
import json
import os
import subprocess
import sys
import tarfile
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

from .live import Verifier
from .manifest import DB_LIVE, SOURCES, Manifest, load, no_repeated_keys, parse_expect
from .publish import (
    DECIMAL, REPO, check_packages, check_request, check_xdata, digest, files, package_source,
    pkginfo, regular, rule,
)
from .versions import parse_dep

# The files of a live baseline before its anchor packages (baseline_files).
BASELINE_FILES = ("set.json", f"{DB_LIVE}.db", f"{DB_LIVE}.db.sig")
# One package per source: its signed .PKGINFO records that source (R41).
ANCHORS = ("kwin-fusion", "plasma-fusion", "plasma-fusion-full")
ARCH_LANE, FEDORA_LANE = "full-profile/arch", "full-profile/fedora"


@dataclass(frozen=True)
class Baseline:
    """The live set, verified: its manifest, the bytes of baseline_files(manifest) and its exact
    Qt pins (module to version) from the signed database."""

    manifest: Manifest
    files: dict[str, bytes]
    qt: dict[str, str]


def database_entries(path: Path) -> dict[str, dict[str, list[str]]]:
    """Each package entry's desc fields in a repo-add database, keyed by its %FILENAME%."""
    entries: dict[str, dict[str, list[str]]] = {}
    with tarfile.open(path, "r:*") as tar:
        for member in tar:
            parts = member.name.split("/")
            if member.isdir() and len(parts) == 1:
                continue
            if not member.isfile() or len(parts) != 2 or parts[1] not in ("desc", "files"):
                raise ValueError(f"{path.name}: unexpected entry in the database")
            if parts[1] == "files":
                continue
            fields: dict[str, list[str]] = {}
            for block in tar.extractfile(member).read().decode().split("\n\n"):
                lines = block.strip("\n").split("\n")
                if lines[0].startswith("%"):
                    if lines[0] in fields:
                        raise ValueError(f"{path.name}: {lines[0]} twice in one entry")
                    fields[lines[0]] = lines[1:]
            names = fields.get("%FILENAME%")
            if not names or len(names) != 1 or names[0] in entries:
                raise ValueError(f"{path.name}: unexpected package entry in the database")
            entries[names[0]] = fields
    return entries


def qt_pins(manifest: Manifest, depends: dict[str, list[str]]) -> dict[str, str]:
    """The exact Qt pins of a set's packages, module to version, from DEPENDS (package name to its
    dependencies). A versioned dependency on one of pins.qt_modules must be MODULE=V, V the
    module's built_against version (any Arch pkgrel matches it); any other operator or version
    refuses. A plain MODULE dependency is accepted and pins nothing: no Qt move can break it (set
    103's plasma-fusion depends on plain qt6-declarative; ruling R39). Each module must be pinned
    exactly by at least one package."""
    modules = manifest.pins["qt_modules"]
    pins = {}
    for package, deps in sorted(depends.items()):
        for text in deps:
            dep = parse_dep(text)
            if dep.name not in modules or not dep.op:
                continue
            want = manifest.built_against[dep.name]
            if dep.op != "=" or dep.version != want:
                raise ValueError(f"{package}: {text} is not the exact Qt pin {dep.name}={want}")
            pins[dep.name] = want
    unpinned = sorted(set(modules) - pins.keys())
    if unpinned:
        raise ValueError(f"set {manifest.set}: no package pins the Qt modules {unpinned}")
    return pins


def package_qt_pins(manifest: Manifest, info: dict[str, dict[str, list[str]]]) -> dict[str, str]:
    """qt_pins from the packages' own .PKGINFO (publish.check_packages' result)."""
    return qt_pins(manifest, {name: fields["depend"] for name, fields in info.items()})


def baseline_files(manifest: Manifest) -> tuple[str, ...]:
    """A live baseline's files: BASELINE_FILES, then the ANCHORS packages' files."""
    by_name = {p.name: p.file for p in manifest.packages}
    return (*BASELINE_FILES, *(by_name[name] for name in ANCHORS))


def anchored_sources(manifest: Manifest, paths: dict[str, Path], digests: dict[str, str]) -> None:
    """Bind a set.json's sources, tags and set number to signed package metadata (R41).

    PATHS gives the file of each ANCHORS package. DIGESTS maps package files to SHA-256 digests
    the caller verified against the pinned key: for the live set its signed database's
    %SHA256SUM%; for a candidate, the digests its signed artifact record binds. Each anchor
    package's bytes must have that digest and set.json's. Its .PKGINFO (publish.pkginfo: name,
    pkgver and arch as set.json says, known fields only) must carry exactly one xdata
    source=<repo>@<commit> for its source as check-set.sh defines it (the fork for kwin-fusion,
    Plasma Fusion for plasma-fusion, the recipes for plasma-fusion-full), one recipes=<recipes
    commit> and one set=<N>. kwin-fusion's pkgver must be what the fork tag gives
    (pf_pkgver_of_tag) and plasma-fusion's the Plasma Fusion tag v<pkgver>, at pkgrel N. So no
    source, tag or set number of set.json goes unchecked against signed bytes.
    """
    packages = {p.name: p for p in manifest.packages}
    sources = manifest.sources
    for name in ANCHORS:
        package = packages[name]
        sha = digest(paths[name])
        if sha != package.sha256 or sha != digests.get(package.file):
            raise ValueError(f"{package.file} is not the signed package: its SHA-256 differs "
                             "from the signed metadata")
        check_xdata(package.file, pkginfo(paths[name], package), package_source(sources, name),
                    sources.recipes.commit, manifest.set)
    for name, tag in (("kwin-fusion", sources.kwin.tag),
                      ("plasma-fusion", sources.plasma_fusion.tag)):
        if tag is None:
            raise ValueError(f"set {manifest.set} names no tag for {name}")
        if name == "kwin-fusion":
            try:
                version = rule("pf_pkgver_of_tag", tag)
            except subprocess.CalledProcessError:
                raise ValueError(f"{tag!r} is not a fork release tag") from None
        elif tag.startswith("v"):
            version = tag[1:]
        else:
            raise ValueError(f"{tag!r} is not a Plasma Fusion tag v<pkgver>")
        want = f"{version}-{manifest.set}"
        if packages[name].version != want:
            raise ValueError(f"tag {tag} gives {name} {want}, but the signed package is "
                             f"{packages[name].version}")


def verify_baseline(directory: Path, verifier: Verifier) -> Baseline:
    """The live set in DIRECTORY, verified against the pinned key (see the module's docstring)."""
    entries = files(directory)
    if "set.json" not in entries:
        raise ValueError("the live baseline: missing ['set.json']")
    data = {"set.json": entries["set.json"].read_bytes()}
    manifest = load(data["set.json"].decode())
    names = baseline_files(manifest)
    if entries.keys() != set(names):
        raise ValueError(f"the live baseline: missing {sorted(set(names) - entries.keys())}, "
                         f"unexpected {sorted(entries.keys() - set(names))}")
    data.update((name, entries[name].read_bytes()) for name in names[1:])
    if manifest.signing != "repo":
        raise ValueError(f"the live set {manifest.set} is not a repository-key set")
    if manifest.kind == "candidate" and not manifest.approval:
        raise ValueError(f"the live set {manifest.set} is a candidate without its approval")
    for name in ("kwin", "plasma_fusion"):
        if getattr(manifest.sources, name).tag is None:
            raise ValueError(f"the live set {manifest.set} names no sources.{name}.tag")
    # Verify and parse private copies of the bytes read, so they are the bytes checked.
    with TemporaryDirectory(prefix="live-baseline-") as tmp:
        for name, content in data.items():
            (Path(tmp) / name).write_bytes(content)
        database = Path(tmp) / f"{DB_LIVE}.db"
        verifier.check(Path(tmp) / f"{DB_LIVE}.db.sig", database)
        listed = database_entries(database)
        packages = {p.file: p for p in manifest.packages}
        if listed.keys() != packages.keys() or any(
                (listed[f].get("%SHA256SUM%"), listed[f].get("%NAME%"), listed[f].get("%VERSION%"))
                != ([p.sha256], [p.name], [p.version]) for f, p in packages.items()):
            raise ValueError(f"{DB_LIVE}.db does not list exactly the packages of the live "
                             "set.json")
        anchored_sources(manifest, {p.name: Path(tmp) / p.file for p in manifest.packages},
                         {f: listed[f]["%SHA256SUM%"][0] for f in listed})
    qt = qt_pins(manifest, {p.name: listed[f].get("%DEPENDS%", []) for f, p in packages.items()})
    return Baseline(manifest, data, qt)


def pkgver(manifest: Manifest, name: str) -> str:
    return next(p.version for p in manifest.packages if p.name == name).rsplit("-", 1)[0]


def check_rebuild(live: Baseline, rebuilt: Manifest, rebuilt_qt: dict[str, str],
                  inputs: dict) -> dict[str, str]:
    """A Qt rebuild of the live set, against the baseline and its request INPUTS (the run's
    workflow inputs). Returns expect, module to version."""
    old = live.manifest
    if ((rebuilt.kind, rebuilt.signing, rebuilt.target, rebuilt.built_from)
            != ("rebuild", "repo", "extra", "tag") or rebuilt.approval):
        raise ValueError("expected a repository-key rebuild from the tags against extra")
    if not (isinstance(inputs, dict) and all(isinstance(v, str) for v in inputs.values())):
        raise ValueError("expected the rebuild's request as string workflow inputs")
    requested = inputs.get("live_set", "")
    if not DECIMAL.fullmatch(requested):
        raise ValueError("a rebuild requires live_set, the number of the live set it rebuilds")
    if int(requested) != old.set:
        raise ValueError(f"live is set {old.set}, but this rebuild was requested for set "
                         f"{requested}: another live set is not the one it rebuilds")
    if rebuilt.set <= old.set:
        raise ValueError(f"set {rebuilt.set} is not newer than live set {old.set}")
    for name in SOURCES:
        a, b = getattr(old.sources, name), getattr(rebuilt.sources, name)
        if a != b:
            raise ValueError(f"sources.{name}: the rebuild's {b.repo}@{b.commit} ({b.tag}) is not "
                             f"live set {old.set}'s {a.repo}@{a.commit} ({a.tag})")
    old_names = {p.name for p in old.packages}
    if {p.name for p in rebuilt.packages} != old_names:
        raise ValueError("the rebuild does not hold the same packages as live")
    for name in sorted(old_names - {"plasma-fusion-full"}):
        if pkgver(rebuilt, name) != pkgver(old, name):
            raise ValueError(f"{name}: pkgver {pkgver(rebuilt, name)} is not live's "
                             f"{pkgver(old, name)}")
    if rebuilt.pins["bounds"] != old.pins["bounds"]:
        raise ValueError(f"the rebuild's Plasma series {rebuilt.pins['bounds']} is not live's "
                         f"{old.pins['bounds']}")
    modules = sorted(old.pins["qt_modules"])
    if sorted(rebuilt.pins["qt_modules"]) != modules:
        raise ValueError("the rebuild pins other Qt modules than live")
    expect = parse_expect(inputs.get("expect", ""))
    if sorted(expect) != modules:
        raise ValueError(f"expect must give a version for every live Qt module and nothing else: "
                         f"{', '.join(modules)}")
    stale = [f"{m}={rebuilt_qt[m]}" for m in modules if rebuilt_qt[m] != expect[m]]
    if stale:
        raise ValueError(f"the rebuilt set's Qt pins differ from expect: {', '.join(stale)}")
    if all(expect[m] == live.qt[m] for m in modules):
        raise ValueError(f"Qt is unchanged: the rebuild pins live set {old.set}'s Qt versions")
    return expect


def check_promotion(live: Baseline | None, candidate: Manifest) -> None:
    """A promoted candidate: what its recorded approval must at least hold. The caller derives
    and verifies the complete approval (Task 11 rule 1); this is a necessary condition only."""
    if candidate.kind != "candidate":
        raise ValueError(f"set {candidate.set} is a {candidate.kind}, not a candidate")
    if candidate.target == "kde-unstable":
        raise ValueError(f"set {candidate.set} is built against kde-unstable, a Plasma beta: only "
                         "a set built against extra or testing reaches live")
    for name in ("kwin", "plasma_fusion"):
        if getattr(candidate.sources, name).tag is None:
            raise ValueError(f"sources.{name}.tag is missing: only code under the owner's signed "
                             "tags reaches live")
    if not candidate.approval:
        raise ValueError(f"set {candidate.set} is an unchecked candidate: a candidate reaches live "
                         "only by promotion, with its approval recorded")
    sources = candidate.sources
    commits = {(s.repo, s.commit) for s in (sources.kwin, sources.plasma_fusion, sources.recipes)}
    seen = set()
    for status in candidate.approval:
        where = f"approval: {status.context} on {status.repo}@{status.commit}"
        key = (status.repo, status.commit, status.context)
        if key in seen:
            raise ValueError(f"{where} twice")
        seen.add(key)
        if (status.repo, status.commit) not in commits:
            raise ValueError(f"{where}: set {candidate.set} was not built from that commit")
        if status.context not in (ARCH_LANE, FEDORA_LANE):
            raise ValueError(f"{where}: not a lane")
        if status.context == ARCH_LANE and status.description != f"set={candidate.set}":
            raise ValueError(f"{where} is for {status.description!r}, not set={candidate.set}")
    if (sources.kwin.repo, sources.kwin.commit, ARCH_LANE) not in seen:
        raise ValueError(f"approval: no {ARCH_LANE} success for set {candidate.set} on the fork "
                         "commit")
    if live is not None and candidate.set <= live.manifest.set:
        raise ValueError(f"set {candidate.set} is not newer than live set {live.manifest.set}")


def prepare_sign(args) -> int:
    """Stage SETDIR for the live database, or refuse (see the module's docstring)."""
    with TemporaryDirectory(prefix="livegate-") as scratch:
        home = Path(scratch) / "gnupg"
        home.mkdir(mode=0o700)
        verifier = Verifier(args.keys_dir, home)
        live = None if args.first else verify_baseline(args.baseline, verifier)
    entries = files(args.setdir)
    data = regular(args.setdir / "set.json").read_bytes()
    manifest = load(data.decode())
    if manifest.signing != "repo":
        raise ValueError(f"set {manifest.set} was built for a throwaway trial; only the "
                         "repository key signs the live database")
    if manifest.kind == "rebuild":
        if live is None:
            raise ValueError("a rebuild needs the live set it rebuilds: --first is only for the "
                             "first promotion")
        env = os.environ
        repo, run_id = env["GITHUB_REPOSITORY"], env["GITHUB_RUN_ID"]
        if not (REPO.fullmatch(repo) and DECIMAL.fullmatch(run_id)):
            raise ValueError("expected GITHUB_REPOSITORY as OWNER/NAME and a GITHUB_RUN_ID")
        inputs = json.loads(env["BUILD_INPUTS"], object_pairs_hook=no_repeated_keys)
        check_request(manifest, inputs, env["SET"],
                      f"https://github.com/{repo}/actions/runs/{run_id}")
        info = check_packages(args.setdir, manifest, entries, copy_to=args.stage)
        check_rebuild(live, manifest, package_qt_pins(manifest, info), inputs)
    else:
        check_promotion(live, manifest)
        check_packages(args.setdir, manifest, entries, copy_to=args.stage)
    (args.stage / "set.json").write_bytes(data)
    print(manifest.set)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(prog="livegate", description=__doc__.split("\n")[0])
    commands = parser.add_subparsers(required=True)
    sign = commands.add_parser("prepare-sign", help="stage a set for the live database")
    sign.add_argument("--keys-dir", type=Path, required=True,
                      help="FINGERPRINT and plasma-fusion-full-arch.asc")
    baseline = sign.add_mutually_exclusive_group(required=True)
    baseline.add_argument("--baseline", type=Path, help="the verified current live set")
    baseline.add_argument("--first", action="store_true",
                          help="no live set exists: the first promotion")
    sign.add_argument("setdir", type=Path)
    sign.add_argument("stage", type=Path)
    sign.set_defaults(action=prepare_sign)
    args = parser.parse_args()
    try:
        return args.action(args)
    except subprocess.CalledProcessError as error:
        reason = f"{error.cmd[0]} could not read a package, the key or the database"
    except KeyError as error:
        reason = f"missing {error}"
    except (OSError, ValueError, TypeError, tarfile.TarError) as error:
        reason = str(error)
    # Our own text on one line: nothing read can start a GitHub workflow command.
    print(f"{parser.prog}: {' '.join(reason.splitlines())}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main())
