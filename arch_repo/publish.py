# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Read the build artifact as data at the publication boundary."""

import argparse
import hashlib
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from collections import Counter, defaultdict
from pathlib import Path

from .manifest import (
    DB_LIVE,
    Manifest,
    Package,
    Source,
    Sources,
    candidate_db,
    load,
    no_repeated_keys,
    parse_expect,
)
from .pkgbuild import static_names_and_version

ROOT = Path(__file__).resolve().parents[1]
# The repositories build.yml builds a set from: the fork, and Plasma Fusion with the recipes.
KWIN_REPO, PF_REPO = "archledger/kwin", "archledger/plasma-fusion"
SHA = re.compile(r"[0-9a-f]{40}")
SHA256 = re.compile(r"[0-9a-f]{64}")
DECIMAL = re.compile(r"[1-9][0-9]*")
REPO = re.compile(r"[A-Za-z0-9-]+/[A-Za-z0-9_.-]+")
PACKAGE_FILE = re.compile(r"[A-Za-z0-9@_+][A-Za-z0-9@._+:~+-]*\.pkg\.tar\.zst")
# makepkg's write_pkginfo fields. repo-add uses these keys as shell variable names.
PKGINFO_FIELDS = frozenset(
    "pkgname pkgbase pkgver pkgdesc url builddate packager size arch license replaces group "
    "conflict provides backup depend optdepend makedepend checkdepend xdata".split()
)


def regular(path: Path) -> Path:
    if not stat.S_ISREG(path.lstat().st_mode):
        raise ValueError(f"{path.name!r} must be a regular file")
    return path


def files(directory: Path) -> dict[str, Path]:
    if not stat.S_ISDIR(directory.lstat().st_mode):
        raise ValueError("the set path must be a real directory")
    return {path.name: regular(path) for path in sorted(directory.iterdir())}


def digest(path: Path) -> str:
    with path.open("rb") as inp:
        return hashlib.file_digest(inp, "sha256").hexdigest()


def text(path: Path) -> str:
    return regular(path).read_text(encoding="utf-8")


def run_output(args: list[str]) -> bytes:
    return subprocess.run(args, check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL).stdout


def attestation_reason(result: object, name: str, sha: str, repo: str, run_id: str,
                       attempt: int, commit: str, exact: bool) -> str | None:
    missing = f"no attestation for {name}"
    if not isinstance(result, list):
        return missing
    invocation = re.compile(
        rf"https://github\.com/{re.escape(repo)}/actions/runs/([1-9][0-9]*)"
        r"/attempts/([1-9][0-9]*)")
    reason, priority = missing, 0
    for entry in result:
        try:
            verification = entry["verificationResult"]
            cert = verification["signature"]["certificate"]
            run = invocation.fullmatch(cert["runInvocationURI"])
            if run is None:
                continue
            if cert["sourceRepositoryDigest"] != commit:
                why, rank = f"{name}'s attestation is for another commit", 1
            elif run[1] != run_id:
                why, rank = f"{name} was attested by run {run[1]}, this is run {run_id}", 2
            elif int(run[2]) > attempt:
                why, rank = f"{name} was attested by a later attempt ({run[2]})", 3
            elif exact and int(run[2]) != attempt:
                why, rank = f"{name} was attested by attempt {run[2]}, expected {attempt}", 3
            else:
                subjects = verification["statement"]["subject"]
                hashes = [s["digest"]["sha256"] for s in subjects if s["name"] == name]
                if sha in hashes:
                    return None
                other = next((h for h in hashes if isinstance(h, str) and SHA256.fullmatch(h)),
                             None)
                why = (f"{name}'s digest {sha} differs from its attestation's {other}"
                       if other else f"{name} is not a named subject of its attestation")
                rank = 4
            if rank > priority:
                reason, priority = why, rank
        except (KeyError, TypeError, ValueError):
            continue
    return reason


def verify(args) -> int:
    if not (REPO.fullmatch(args.repo) and SHA.fullmatch(args.commit)
            and DECIMAL.fullmatch(args.run_id) and DECIMAL.fullmatch(args.run_attempt)):
        raise ValueError("expected OWNER/NAME, positive run id and attempt, and a full commit")
    entries = files(args.setdir)
    packages = [path for name, path in entries.items() if PACKAGE_FILE.fullmatch(name)]
    if not packages or set(entries) - {"set.json", *(path.name for path in packages)}:
        raise ValueError("expected only package archives and the manifest")
    bad = False
    for path in packages:
        sha = digest(path)
        command = ["gh", "attestation", "verify", str(path.absolute()), "--repo", args.repo,
                   "--signer-workflow", f"{args.repo}/.github/workflows/build.yml",
                   "--source-ref", "refs/heads/main", "--source-digest", args.commit,
                   "--deny-self-hosted-runners", "--format", "json"]
        try:
            result = json.loads(run_output(command), object_pairs_hook=no_repeated_keys)
        except (subprocess.CalledProcessError, ValueError):
            result = None
        reason = attestation_reason(result, path.name, sha, args.repo, args.run_id,
                                    int(args.run_attempt), args.commit, args.exact_attempt)
        if reason:
            print(reason, file=sys.stderr)
            bad = True
    return 7 if bad else 0


def pkginfo(path: Path, package: Package) -> dict[str, list[str]]:
    archive = str(path.absolute())
    listing = run_output(["bsdtar", "-tvf", archive, ".PKGINFO"]).splitlines()
    if len(listing) != 1 or not listing[0].startswith(b"-"):
        raise ValueError(f"{path.name}: expected one regular .PKGINFO entry")
    raw = run_output(["bsdtar", "-xOf", archive, ".PKGINFO"])
    if any(byte < 32 and byte not in (9, 10) or byte == 127 for byte in raw):
        raise ValueError(f"{path.name}: control character in .PKGINFO")
    fields = defaultdict(list)
    for line in raw.decode("utf-8").split("\n"):
        if not line or line.startswith("#"):
            continue
        key, sep, value = line.partition(" = ")
        if not sep or key not in PKGINFO_FIELDS:
            raise ValueError(f"{path.name}: unexpected .PKGINFO field")
        fields[key].append(value)
    for key, expected in (("pkgname", package.name), ("pkgver", package.version),
                          ("arch", package.arch)):
        if fields[key] != [expected]:
            raise ValueError(f"{path.name}: .PKGINFO {key} must be {expected}")
    # These scalar fields are written exactly once when defined.
    if any(len(fields[k]) > 1 for k in
           ("pkgbase", "pkgdesc", "url", "builddate", "packager", "size")):
        raise ValueError(f"{path.name}: duplicate scalar field in .PKGINFO")
    return fields


def check_packages(directory: Path, manifest: Manifest, entries: dict[str, Path],
                   copy_to: Path | None = None) -> dict[str, dict[str, list[str]]]:
    expected = {p.file for p in manifest.packages} | {"set.json"}
    if set(entries) != expected:
        raise ValueError(f"package files: missing {sorted(expected - entries.keys())!r}; "
                         f"unexpected {sorted(entries.keys() - expected)!r}")
    info = {}
    for p in manifest.packages:
        path = directory / p.file
        if copy_to is not None:
            path = Path(shutil.copyfile(path, copy_to / p.file))
        if digest(path) != p.sha256:
            raise ValueError(f"{p.file}: sha256 differs from set.json")
        info[p.name] = pkginfo(path, p)
    return info


def package_source(sources: Sources, name: str) -> Source:
    """The source a set's package NAME is built from: the fork for kwin-fusion, the recipes for
    plasma-fusion-full, Plasma Fusion for its split packages."""
    return (sources.kwin if name == "kwin-fusion"
            else sources.recipes if name == "plasma-fusion-full" else sources.plasma_fusion)


def check_xdata(file: str, fields: dict[str, list[str]], source: Source, recipes: str,
                number: object) -> None:
    """The package FILE's .PKGINFO FIELDS record its SOURCE, the RECIPES commit and the set
    NUMBER, each in exactly one xdata line: source=<repo>@<commit>, recipes=<commit>, set=<N>."""
    for key, expected in (("source", f"{source.repo}@{source.commit}"), ("recipes", recipes),
                          ("set", str(number))):
        prefix = f"{key}="
        values = [v for v in fields["xdata"] if v.startswith(prefix)]
        if values != [prefix + expected]:
            raise ValueError(f"{file}: .PKGINFO xdata must record {prefix}{expected}")


def rule(function: str, *args: str) -> str:
    return run_output(["bash", "-c", 'source "$1"; shift; "$@"', "rules",
                       str(ROOT / "lib/rules.sh"), function, *args]).decode().strip()


def request_sources(inputs: dict) -> Sources:
    recipes = inputs.get("recipes_commit") or text(ROOT / "recipes.ref").strip()
    src = Sources(Source(KWIN_REPO, inputs["kwin_commit"], inputs["kwin_tag"]),
                  Source(PF_REPO, inputs["pf_commit"], inputs.get("pf_tag") or None),
                  Source(PF_REPO, recipes, None))
    for source in (src.kwin, src.plasma_fusion, src.recipes):
        if not SHA.fullmatch(source.commit):
            raise ValueError("source commits must be full lowercase SHA-1s")
    return src


def check_request(manifest: Manifest, inputs: dict, number: str, run_url: str,
                  image_ref: Path = ROOT / "image.ref") -> None:
    """The set against its request INPUTS, set NUMBER and build RUN_URL. IMAGE_REF holds the
    image pin at the build workflow commit: this checkout's image.ref in the build run itself, the
    pin at the run's head SHA for a later promotion (bin/promote.sh), whose checkout may have
    moved on."""
    if not isinstance(inputs, dict):
        raise ValueError("inputs must be a JSON object")
    if str(manifest.set) != number:
        raise ValueError("set number differs from the request")
    if manifest.run_url != run_url:
        raise ValueError("set.json run_url differs from the trusted build run URL")
    if manifest.image != text(image_ref).strip():
        raise ValueError("set.json image differs from image.ref at the workflow commit")
    if manifest.approval:
        raise ValueError("set.json approval must be empty for a new build")
    for key in ("kind", "target", "signing"):
        if getattr(manifest, key) != inputs[key]:
            raise ValueError(f"{key} differs from the request")
    if manifest.kind == "candidate" and manifest.signing == "repo" and not inputs.get("pf_tag"):
        raise ValueError("a repository candidate requires pf_tag")
    # R28: a rebuild names the live set it rebuilds. GitHub omits an unsent input whose default
    # is "" (R26), so a candidate's live_set is absent or blank.
    live_set = inputs.get("live_set", "")
    if manifest.kind == "rebuild":
        if not (isinstance(live_set, str) and DECIMAL.fullmatch(live_set)):
            raise ValueError("a rebuild requires live_set, the number of the live set it rebuilds")
    elif live_set != "":
        raise ValueError("live_set is only for a rebuild")
    if manifest.sources != request_sources(inputs):
        raise ValueError("source commits, repositories or tags differ from the request")


def check(args) -> int:
    entries = files(args.setdir)
    manifest = load(text(args.setdir / "set.json"))
    inputs = json.loads(text(args.inputs), object_pairs_hook=no_repeated_keys)
    check_request(manifest, inputs, args.set, args.run_url, args.image_ref)
    expected_sources = manifest.sources
    names, pf = static_names_and_version(text(args.pf_pkgbuild_text))
    pf_names = {p.name for p in manifest.packages} - {"kwin-fusion", "plasma-fusion-full"}
    if set(names) != pf_names:
        raise ValueError("pkgname in the PKGBUILD differs from the Plasma Fusion packages in "
                         "set.json")
    if expected_sources.plasma_fusion.tag not in (None, f"v{pf}"):
        raise ValueError("pf_tag differs from the static PKGBUILD version")
    kwin_tag = expected_sources.kwin.tag
    if not isinstance(kwin_tag, str):
        raise ValueError("kwin_tag is required")
    kwin = rule("pf_pkgver_of_tag", kwin_tag)
    info = check_packages(args.setdir, manifest, entries)
    for p in manifest.packages:
        want_version = f"{kwin if p.name == 'kwin-fusion' else pf}-{manifest.set}"
        if p.version != want_version:
            raise ValueError(f"{p.file}: pkgver differs from expected {want_version}")
        check_xdata(p.file, info[p.name], package_source(expected_sources, p.name),
                    expected_sources.recipes.commit, args.set)

    pins = manifest.pins
    low, high = pins["bounds"]
    if rule("pf_bounds", pins["plasma"]).split() != [low, high]:
        raise ValueError("pins.bounds differ from the Plasma series rules")
    deps = [f"{p.name}={p.version}" for p in manifest.packages if p.name != "plasma-fusion-full"]
    for name in pins["plasma_held_depends"]:
        deps.extend(rule("pf_bound_words", name, pins["epoch"].get(name, ""), low, high).split())
    conflicts = [rule("pf_conflict_word", name, pins["epoch"].get(name, ""), high)
                 for name in pins["plasma_held_conflicts"]]
    for field, expected in (("depend", deps), ("conflict", conflicts)):
        if Counter(info["plasma-fusion-full"][field]) != Counter(expected):
            raise ValueError(f"plasma-fusion-full: .PKGINFO {field} pins differ from the set")
    return 0


def upload_identity(manifest: Manifest) -> dict:
    """Only the dispatch and verified job outputs can identify the original upload."""
    env = os.environ
    repo, run_id = env["GITHUB_REPOSITORY"], env["GITHUB_RUN_ID"]
    attempt, artifact_id = env["UPLOAD_ATTEMPT"], env["ARTIFACT_ID"]
    sha, archive = env["GITHUB_SHA"], env["ARTIFACT_DIGEST"]
    if not (REPO.fullmatch(repo) and SHA.fullmatch(sha) and SHA256.fullmatch(archive)
            and all(DECIMAL.fullmatch(n) for n in (run_id, attempt, artifact_id))):
        raise ValueError("invalid upload identity; dispatch a fresh build")
    inputs = json.loads(env["BUILD_INPUTS"], object_pairs_hook=no_repeated_keys)
    check_request(manifest, inputs, env["SET"], f"https://github.com/{repo}/actions/runs/{run_id}")
    if manifest.kind != "candidate" or manifest.signing != "repo":
        raise ValueError("only repository candidates have an artifact record")
    if not all(isinstance(value, str) for value in inputs.values()):
        raise ValueError("expected string dispatch inputs")
    parse_expect(inputs.get("expect", ""))
    if any("v" + pkg.version.rsplit("-", 1)[0] != inputs["pf_tag"]
           for pkg in manifest.packages if pkg.name != "kwin-fusion"):
        raise ValueError("pf_tag differs from the candidate package version")
    return dict(repository=repo, set=int(env["SET"]), run_id=int(run_id), run_attempt=int(attempt),
                head_sha=sha, inputs=inputs, artifact_id=int(artifact_id), artifact_sha256=archive)


def artifact_record(manifest: Manifest, data: bytes, database: Path) -> bytes:
    record = upload_identity(manifest)
    # A missing asset cannot tell us which signature bytes a retry may restore.
    outputs = [database.with_suffix(ext) for ext in (".db.sig", ".files", ".files.sig")]
    outputs.extend(database.parent / f"{pkg.file}.sig" for pkg in manifest.packages)
    record.update(manifest_sha256=hashlib.sha256(data).hexdigest(),
                  database_sha256=digest(database),
                  signed_files_sha256={path.name: digest(regular(path)) for path in outputs})
    return (json.dumps(record, indent=2, sort_keys=True) + "\n").encode()


def write_record(args) -> int:
    data = regular(args.stage / "set.json").read_bytes()
    manifest = load(data.decode())
    database = regular(args.stage / f"{candidate_db(manifest.target)}.db")
    sys.stdout.buffer.write(artifact_record(manifest, data, database))
    return 0


def prepare_sign(args) -> int:
    """A candidate for its candidates database. The live database is prepared only by
    arch_repo.livegate, which sign-set.sh runs with the live baseline (R24)."""
    if args.db == DB_LIVE:
        raise ValueError("the live database is signed only through the live gate "
                         "(sign-set.sh --live-baseline or --first)")
    entries = files(args.setdir)
    data = regular(args.setdir / "set.json").read_bytes()
    manifest = load(data.decode())
    if manifest.signing != args.signing:
        raise ValueError("signing mode differs from set.json")
    if manifest.kind != "candidate" or args.db != candidate_db(manifest.target):
        raise ValueError("database does not match the candidate target")
    if args.signing == "repo":
        upload_identity(manifest)
    check_packages(args.setdir, manifest, entries, copy_to=args.stage)
    (args.stage / "set.json").write_bytes(data)
    print(manifest.set)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser()
    commands = parser.add_subparsers(required=True)

    provenance = commands.add_parser("verify-provenance")
    for name in ("repo", "run-id", "run-attempt", "commit"):
        provenance.add_argument(f"--{name}", required=True)
    provenance.add_argument("--exact-attempt", action="store_true")
    provenance.add_argument("setdir", type=Path)
    provenance.set_defaults(action=verify, error_code=7)

    check_set = commands.add_parser("check-set")
    check_set.add_argument("--inputs", type=Path, required=True)
    check_set.add_argument("--pf-pkgbuild-text", type=Path, required=True)
    check_set.add_argument("--set", required=True)
    check_set.add_argument("--run-url", required=True, help="the trusted build workflow run URL")
    check_set.add_argument("--image-ref", type=Path, default=ROOT / "image.ref",
                           help="the image pin at the build workflow commit (default: image.ref)")
    check_set.add_argument("setdir", type=Path)
    check_set.set_defaults(action=check, error_code=2)

    sign = commands.add_parser("prepare-sign")
    sign.add_argument("db")
    sign.add_argument("signing")
    sign.add_argument("setdir", type=Path)
    sign.add_argument("stage", type=Path)
    sign.set_defaults(action=prepare_sign, error_code=2)

    record = commands.add_parser("artifact-record")
    record.add_argument("stage", type=Path)
    record.set_defaults(action=write_record, error_code=2)

    args = parser.parse_args()
    try:
        return args.action(args)
    except subprocess.CalledProcessError as error:
        reason = f"{error.cmd[0]} could not read the package or apply the rules"
    except (OSError, ValueError, TypeError, KeyError) as error:
        reason = str(error)
    # Metadata and remote error text cannot start a GitHub workflow command.
    print(f"{parser.prog}: {' '.join(reason.splitlines())}", file=sys.stderr)
    return args.error_code


if __name__ == "__main__":
    sys.exit(main())
