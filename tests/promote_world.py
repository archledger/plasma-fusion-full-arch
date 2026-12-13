# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The GitHub and Arch fixtures of tests/promote-unit.sh, all offline.

A world is a directory that promote-unit.sh's fake gh and fake bin/verify-tag.py serve:

    releases.json, latest                 the releases (candidates, live-*), GitHub's latest by ID
    assets/<release id>/<name>            their assets; a file NAME#2 is listed as NAME again
    artifacts/<id>/meta.json, archive.zip an Actions artifact by ID: without meta.json the API
                                          answers HTTP 404, without archive.zip 410
    runs/<run id>/<attempt>.json          a workflow run attempt
    contents/<owner>/<name>/<ref>/<path>  a file at a commit, served raw
    statuses/<owner>/<name>/<commit>.json commit statuses, newest first
    tags.json                             the owner's tags: repo, then tag, then its commit
    attest.json                           what gh attestation verify reports: run, attempt, commit,
                                          and the digest the build attested for each package
    fail                                  lines "REGEX STATUS": an endpoint that fails with STATUS

Commands (python tests/promote_world.py COMMAND ...), each named below in its function.
"""

import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
import warnings
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

REPO = "archledger/plasma-fusion-full-arch"
RUN_BASE = 49000000000  # set N's build run is RUN_BASE + N; its run number N - 100
HEAD = "37aa7efac481a56c98d1fd75046a69b910cd910a"  # the build workflow commit
REPO_ID = 1492898012
CANDIDATES_ID = 900
TOP = Path(__file__).resolve().parents[1]
FIXTURES = TOP / "tests/fixtures"
QT = ("qt6-5compat", "qt6-base", "qt6-declarative", "qt6-multimedia", "qt6-svg", "qt6-tools")
HELD = ("aurorae", "breeze", "kdecoration", "kglobalacceld", "knighttime", "kscreenlocker",
        "kwayland", "layer-shell-qt", "libplasma", "milou", "plasma-activities", "plasma-desktop",
        "plasma-workspace", "plasma5support", "systemsettings")
APPROVAL_FIELDS = ("repo", "commit", "context", "state", "description", "target_url",
                   "created_at")


def stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def now() -> datetime:
    return datetime.now(timezone.utc).replace(microsecond=0)


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(obj, indent=2, sort_keys=True) + "\n")


def pkgver_of_tag(tag: str) -> str:
    m = re.fullmatch(r"v([0-9]+\.[0-9]+\.[0-9]+(?:\.[0-9]+)?)-pf([1-9][0-9]*)", tag)
    if not m:
        sys.exit(f"not a fork tag: {tag}")
    return f"{m[1]}.pf{m[2]}"


def cmd_set(out: str, number: str, *edits: str) -> None:
    """set OUT N [EDIT...]: OUT/set, set N as the build writes it (tests/make-fixture-set.sh), from
    tests/fixtures/set-157.json. EDIT: kwin_tag= (kwin-fusion's version follows it), kwin_commit=,
    pf_commit=, pf_tag= (null for none), recipes_commit=, target=, signing=, qt= (every Qt module),
    plasma= (pins.plasma), linked.NAME=VERSION (- drops it), record.PART.KEY=VERSION,
    approval=one (a promoted set's kwin Arch status), depends=PACKAGE:DEP (one more dependency),
    mutation= (make-fixture-set.sh's)."""
    out, n = Path(out), int(number)
    m = json.loads((FIXTURES / "set-157.json").read_text())
    sources = m["sources"]
    signing, mutation, depends = "repo", "", []
    for edit in edits:
        key, value = edit.split("=", 1)
        if key in ("kwin_commit", "pf_commit", "recipes_commit"):
            name = {"kwin_commit": "kwin", "pf_commit": "plasma_fusion"}.get(key, "recipes")
            sources[name]["commit"] = value
        elif key == "kwin_tag":
            sources["kwin"]["tag"] = value
            kwin = next(p for p in m["packages"] if p["name"] == "kwin-fusion")
            version = pkgver_of_tag(value)
            kwin["version"] = f"{version}-157"
            kwin["file"] = f"kwin-fusion-{version}-157-x86_64.pkg.tar.zst"
        elif key == "pf_tag":
            sources["plasma_fusion"]["tag"] = None if value == "null" else value
        elif key == "target":
            m["target"] = value
        elif key == "signing":
            signing = value
        elif key == "qt":
            for name in m["pins"]["qt_modules"]:
                m["built_against"][name] = value
                if name in m["linked"]:
                    m["linked"][name] = value
            m["pins"]["qt"] = value
            for record in m["records"].values():
                record["qt"] = value
        elif key == "plasma":
            m["pins"]["plasma"] = value
        elif key.startswith("linked."):
            name = key.split(".", 1)[1]
            if value == "-":
                m["linked"].pop(name)
            else:
                m["linked"][name] = value
        elif key.startswith("record."):
            _, part, name = key.split(".")
            m["records"][part][name] = value
        elif key == "approval":
            m["approval"] = [dict(repo=sources["kwin"]["repo"], commit=sources["kwin"]["commit"],
                                  context="full-profile/arch", state="success",
                                  description=f"set={n}", target_url="https://example.test/lane",
                                  created_at="2026-12-01T06:00:00Z")] if value == "one" else []
        elif key == "depends":
            depends.append(value)
        elif key == "mutation":
            mutation = value
        else:
            sys.exit(f"set: unknown edit {edit}")
    m["run_url"] = f"https://github.com/{REPO}/actions/runs/{RUN_BASE + n}"
    out.mkdir(parents=True)
    (out / "manifest.json").write_text(json.dumps(m, indent=2) + "\n")
    env = dict(os.environ, FIXTURE_JSON=str(out / "manifest.json"),
               FIXTURE_DEPENDS=" ".join(depends))
    subprocess.run(["bash", str(TOP / "tests/make-fixture-set.sh"), str(out / "set"), str(n),
                    signing, mutation], check=True, env=env, cwd=TOP)


def detach_sign(path: Path, fpr: str, signature: Path | None = None) -> None:
    subprocess.run(["gpg", "--batch", "--yes", "--local-user", f"{fpr}!", "--output",
                    str(signature or Path(f"{path}.sig")), "--detach-sign", str(path)],
                   check=True, capture_output=True)


def cmd_sign_live(folder: str, fpr: str) -> None:
    """sign-live DIR FPR: DIR/live, DIR/set signed for the live database by the key FPR, as
    sign-set.sh writes it."""
    folder = Path(folder)
    live = folder / "live"
    shutil.copytree(folder / "set", live)
    packages = sorted(live.glob("*.pkg.tar.zst"))
    for package in packages:
        detach_sign(package, fpr)
    db = "plasma-fusion-full"
    subprocess.run(["repo-add", "-q", "--sign", "--key", fpr, "--include-sigs",
                    str(live / f"{db}.db.tar.gz"), *map(str, packages)],
                   check=True, capture_output=True)
    for ext in ("db", "files"):
        (live / f"{db}.{ext}").unlink()
        (live / f"{db}.{ext}.sig").unlink()
        (live / f"{db}.{ext}.tar.gz").rename(live / f"{db}.{ext}")
        (live / f"{db}.{ext}.tar.gz.sig").rename(live / f"{db}.{ext}.sig")


def releases(world: Path) -> list:
    return json.loads((world / "releases.json").read_text())


def cmd_init(world: str) -> None:
    """init WORLD: no releases, no artifacts, no statuses, no tags."""
    world = Path(world)
    world.mkdir(parents=True)
    write_json(world / "releases.json", [])
    write_json(world / "tags.json", {})


def cmd_live(world: str, number: str, folder: str, *options: str) -> None:
    """live WORLD N DIR [not-latest]: the published release live-N holding DIR/live's files,
    GitHub's latest unless not-latest, and the fixture records.tsv at its recipes commit unless
    the world has one there."""
    world, n = Path(world), int(number)
    recipes = json.loads((Path(folder) / "live/set.json").read_text())["sources"]["recipes"]
    path = "packaging/arch/full-repo/records.tsv"
    if not (world / "contents" / recipes["repo"] / recipes["commit"] / path).exists():
        put_content(world, recipes["repo"], recipes["commit"], path,
                    (FIXTURES / "records.tsv").read_bytes())
    listing = releases(world)
    release = dict(id=1000 + n, tag_name=f"live-{n}", draft=False, prerelease=False,
                   name=f"Plasma Fusion full profile, set {n}", target_commitish="main")
    listing.append(release)
    write_json(world / "releases.json", listing)
    shutil.copytree(Path(folder) / "live", world / "assets" / str(release["id"]))
    if "not-latest" not in options:
        (world / "latest").write_text(str(release["id"]))


def candidates_release(world: Path) -> Path:
    listing = releases(world)
    if not any(r["tag_name"] == "candidates" for r in listing):
        listing.append(dict(id=CANDIDATES_ID, tag_name="candidates", draft=False, prerelease=True,
                            name="Plasma Fusion Arch candidates", target_commitish="main"))
        write_json(world / "releases.json", listing)
    folder = world / "assets" / str(CANDIDATES_ID)
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def zip_set(folder: Path, override: dict[str, Path] | None = None,
            extra: list[tuple[str, int]] | None = None) -> bytes:
    """An Actions artifact archive of FOLDER's files, by basename (as upload-artifact zips out/),
    then each EXTRA member (name, mode)."""
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "a.zip"
        with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as archive:
            members = [(s.name, 0o100644, ((override or {}).get(s.name) or s).read_bytes())
                       for s in sorted(folder.iterdir())]
            members += [(name, mode, b"set.json") for name, mode in extra or []]
            for name, mode, data in members:
                info = zipfile.ZipInfo(name, (2026, 12, 13, 3, 0, 0))
                info.external_attr = mode << 16
                info.compress_type = zipfile.ZIP_DEFLATED
                with warnings.catch_warnings():  # a member twice is the point of some fixtures
                    warnings.simplefilter("ignore")
                    archive.writestr(info, data)
        return path.read_bytes()


def candidate_db(folder: Path) -> bytes:
    with tempfile.TemporaryDirectory() as tmp:
        db = Path(tmp) / "plasma-fusion-full-candidates.db.tar.gz"
        subprocess.run(["repo-add", "-q", str(db), *map(str, sorted(folder.glob("*.zst")))],
                       check=True, capture_output=True)
        return db.read_bytes()


def artifact_meta(n: int, artifact_id: int, run_id: int, archive: bytes) -> dict:
    return dict(id=artifact_id, node_id=f"MDg6QXJ0aWZhY3Q{artifact_id}", name=f"set-{n}",
                size_in_bytes=len(archive),
                url=f"https://api.github.com/repos/{REPO}/actions/artifacts/{artifact_id}",
                archive_download_url=f"https://api.github.com/repos/{REPO}/actions/artifacts/"
                f"{artifact_id}/zip", expired=False, created_at="2026-12-13T03:00:00Z",
                expires_at="2027-03-13T03:00:00Z", updated_at="2026-12-13T03:00:00Z",
                digest="sha256:" + hashlib.sha256(archive).hexdigest(),
                workflow_run=dict(id=run_id, repository_id=REPO_ID, head_repository_id=REPO_ID,
                                  head_branch="main", head_sha=HEAD))


def run_attempt(n: int, run_id: int, attempt: int) -> dict:
    repository = dict(id=REPO_ID, full_name=REPO, name=REPO.split("/")[1])
    return dict(id=run_id, name="build", node_id="WFR_x", head_branch="main", head_sha=HEAD,
                path=".github/workflows/build.yml", run_number=n - 100, run_attempt=attempt,
                event="workflow_dispatch", status="completed", conclusion="success",
                workflow_id=1, url=f"https://api.github.com/repos/{REPO}/actions/runs/{run_id}",
                html_url=f"https://github.com/{REPO}/actions/runs/{run_id}",
                repository=repository, head_repository=repository, head_repository_id=REPO_ID)


def put_content(world: Path, repo: str, ref: str, path: str, data: bytes) -> None:
    target = world / "contents" / repo / ref / path
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)


def cmd_candidate(world: str, folder: str, fpr: str, *options: str) -> None:
    """candidate WORLD DIR FPR [OPTION...]: set N of DIR/set on the candidates release, as Task 9
    leaves a repository-key candidate: set-N.json, set-N.db and artifact-N.json signed by FPR. Its
    build run's attempt, its artifact (meta.json and archive.zip) and what verify-set read: the
    PKGBUILD at the Plasma Fusion commit, records.tsv at the recipes commit, image.ref at the
    workflow commit. OPTION: artifact=ID (41), attempt=N (1), record=no (a throwaway set),
    inputs.KEY=VALUE or inputs.KEY=- (the signed request), records=FILE, zip-set.json=FILE (the
    archive's set.json), zip-file=NAME or zip-link=NAME (one more member, a regular file or a
    symlink), db-from=DIR (set-N.db of DIR/set's packages), attest-from=DIR (the digests the
    build attested, of DIR/set's packages), image=TEXT, pkgbuild=FILE."""
    world, folder = Path(world), Path(folder)
    opts = dict(o.split("=", 1) for o in options)
    setdir = folder / "set"
    data = (setdir / "set.json").read_bytes()
    m = json.loads(data)
    n, sources = m["set"], m["sources"]
    artifact_id, attempt = int(opts.pop("artifact", "41")), int(opts.pop("attempt", "1"))
    run_id = RUN_BASE + n
    assets = candidates_release(world)
    (assets / f"set-{n}.json").write_bytes(data)
    database = candidate_db(Path(opts.pop("db-from", folder)) / "set")
    (assets / f"set-{n}.db").write_bytes(database)
    override = {}
    if "zip-set.json" in opts:
        override["set.json"] = Path(opts.pop("zip-set.json"))
    extra = []
    if "zip-file" in opts:
        extra.append((opts.pop("zip-file"), 0o100644))
    if "zip-link" in opts:
        extra.append((opts.pop("zip-link"), 0o120777))
    archive = zip_set(setdir, override, extra)
    art = world / "artifacts" / str(artifact_id)
    art.mkdir(parents=True, exist_ok=True)  # a copied world's candidate is replaced
    (art / "archive.zip").write_bytes(archive)
    write_json(art / "meta.json", artifact_meta(n, artifact_id, run_id, archive))
    write_json(world / "runs" / str(run_id) / f"{attempt}.json", run_attempt(n, run_id, attempt))
    attested = Path(opts.pop("attest-from", folder)) / "set"
    write_json(world / "attest.json", dict(
        run=run_id, attempt=attempt, commit=HEAD,
        digests={p.name: hashlib.sha256(p.read_bytes()).hexdigest()
                 for p in sorted(attested.glob("*.pkg.tar.zst"))}))
    pf, recipes = sources["plasma_fusion"], sources["recipes"]
    put_content(world, pf["repo"], pf["commit"], "packaging/arch/PKGBUILD",
                Path(opts.pop("pkgbuild", FIXTURES / "PKGBUILD-0.9.1-full")).read_bytes())
    records = world / "contents" / recipes["repo"] / recipes["commit"] / \
        "packaging/arch/full-repo/records.tsv"
    if "records" in opts or not records.exists():
        put_content(world, recipes["repo"], recipes["commit"],
                    "packaging/arch/full-repo/records.tsv",
                    Path(opts.pop("records", FIXTURES / "records.tsv")).read_bytes())
    put_content(world, REPO, HEAD, "image.ref", (opts.pop("image", m["image"]) + "\n").encode())
    if opts.pop("record", "yes") == "no":
        if opts:
            sys.exit(f"candidate: unknown options {opts}")
        return
    inputs = dict(kind=m["kind"], target=m["target"], signing=m["signing"],
                  kwin_tag=sources["kwin"]["tag"], kwin_commit=sources["kwin"]["commit"],
                  pf_commit=pf["commit"])
    if pf["tag"] is not None:
        inputs["pf_tag"] = pf["tag"]
    if recipes["commit"] != (TOP / "recipes.ref").read_text().strip():
        inputs["recipes_commit"] = recipes["commit"]
    for key in [k for k in opts if k.startswith("inputs.")]:
        value = opts.pop(key)
        if value == "-":
            inputs.pop(key[7:], None)
        else:
            inputs[key[7:]] = value
    if opts:
        sys.exit(f"candidate: unknown options {opts}")
    db = "plasma-fusion-full-beta" if m["target"] == "kde-unstable" else \
        "plasma-fusion-full-candidates"
    signed = [f"{db}.db.sig", f"{db}.files", f"{db}.files.sig",
              *(f"{p['file']}.sig" for p in m["packages"])]
    record = dict(repository=REPO, set=n, run_id=run_id, run_attempt=attempt, head_sha=HEAD,
                  inputs=inputs, artifact_id=artifact_id,
                  artifact_sha256=hashlib.sha256(archive).hexdigest(),
                  manifest_sha256=hashlib.sha256(data).hexdigest(),
                  database_sha256=hashlib.sha256(database).hexdigest(),
                  signed_files_sha256={name: hashlib.sha256(name.encode()).hexdigest()
                                       for name in signed})
    write_json(assets / f"artifact-{n}.json", record)
    detach_sign(assets / f"artifact-{n}.json", fpr)
    write_json(folder / "candidate.json", dict(set=n, artifact_id=artifact_id, run_id=run_id,
                                               attempt=attempt))


def cmd_artifact(world: str, folder: str, artifact_id: str) -> None:
    """artifact WORLD DIR ID: another artifact named set-N from the same run, of DIR/set."""
    world, folder = Path(world), Path(folder)
    n = json.loads((folder / "set/set.json").read_text())["set"]
    archive = zip_set(folder / "set")
    art = world / "artifacts" / artifact_id
    art.mkdir(parents=True)
    (art / "archive.zip").write_bytes(archive)
    write_json(art / "meta.json", artifact_meta(n, int(artifact_id), RUN_BASE + n, archive))


def cmd_attempt(world: str, number: str, attempt: str) -> None:
    """attempt WORLD N ATTEMPT: set N's build run also has attempt ATTEMPT."""
    n = int(number)
    write_json(Path(world) / "runs" / str(RUN_BASE + n) / f"{attempt}.json",
               run_attempt(n, RUN_BASE + n, int(attempt)))


def cmd_tag(world: str, repo: str, tag: str, commit: str) -> None:
    """tag WORLD REPO TAG COMMIT: the owner's signed TAG on COMMIT (- removes it)."""
    path = Path(world) / "tags.json"
    tags = json.loads(path.read_text())
    if commit == "-":
        tags.get(repo, {}).pop(tag, None)
    else:
        tags.setdefault(repo, {})[tag] = commit
    write_json(path, tags)


def cmd_status(world: str, repo: str, commit: str, context: str, state: str, description: str,
               *options: str) -> None:
    """status WORLD REPO COMMIT CONTEXT STATE DESCRIPTION [age=DAYS] [url=URL] [at=TIME]: a new
    commit status, the newest of that commit; DESCRIPTION null for none, age 1 day by default."""
    opts = dict(o.split("=", 1) for o in options)
    path = Path(world) / "statuses" / repo / f"{commit}.json"
    listing = json.loads(path.read_text()) if path.exists() else []
    created = opts.get("at") or stamp(now() - timedelta(days=float(opts.get("age", "1"))))
    number = sum(1 for _ in (Path(world) / "statuses").rglob("*.json")) * 100 + len(listing) + 1
    listing.insert(0, dict(url=f"https://api.github.com/repos/{repo}/statuses/{commit}",
                           avatar_url=None, id=number, node_id=f"SC_{number}", state=state,
                           description=None if description == "null" else description,
                           target_url=opts.get("url", f"https://example.test/lane/{number}"),
                           context=context, created_at=created, updated_at=created,
                           creator=None))
    write_json(path, listing)


def cmd_unstatus(world: str, repo: str, commit: str, context: str) -> None:
    """unstatus WORLD REPO COMMIT CONTEXT: no status of CONTEXT on that commit any more."""
    path = Path(world) / "statuses" / repo / f"{commit}.json"
    write_json(path, [s for s in json.loads(path.read_text()) if s["context"] != context])


def cmd_restatus(world: str, repo: str, commit: str, context: str, *edits: str) -> None:
    """restatus WORLD REPO COMMIT CONTEXT FIELD=JSON...: change the newest status of CONTEXT."""
    path = Path(world) / "statuses" / repo / f"{commit}.json"
    listing = json.loads(path.read_text())
    status = next(s for s in listing if s["context"] == context)
    for edit in edits:
        field, raw = edit.split("=", 1)
        status[field] = json.loads(raw)
    write_json(path, listing)


def cmd_release(world: str, release_id: str, tag: str, *options: str) -> None:
    """release WORLD ID TAG [latest]: another published release, GitHub's latest if asked."""
    world = Path(world)
    listing = releases(world)
    listing.append(dict(id=int(release_id), tag_name=tag, draft=False, prerelease=False,
                        name=tag, target_commitish="main"))
    write_json(world / "releases.json", listing)
    if "latest" in options:
        (world / "latest").write_text(release_id)


def cmd_afile(world: str, out: str, *keys: str) -> None:
    """afile WORLD OUT KEY...: the watch's proposed evidence, the newest status of each
    REPO@COMMIT@CONTEXT; dup:KEY lists it twice."""
    entries = []
    for key in keys:
        times = 2 if key.startswith("dup:") else 1
        repo, commit, context = key.removeprefix("dup:").split("@", 2)
        path = Path(world) / "statuses" / repo / f"{commit}.json"
        status = next(s for s in json.loads(path.read_text()) if s["context"] == context)
        entry = dict(repo=repo, commit=commit, context=context, state=status["state"],
                     description=status["description"], target_url=status["target_url"],
                     created_at=status["created_at"])
        entries.extend([entry] * times)
    Path(out).write_text(json.dumps(entries, indent=2) + "\n")


def cmd_edit(file: str, *edits: str) -> None:
    """edit FILE PATH=JSON|PATH-...: set or delete a JSON value, PATH dot-separated (list
    indices as numbers); FILE is written back in canonical form."""
    path = Path(file)
    obj = json.loads(path.read_text())
    for edit in edits:
        if edit.endswith("-") and "=" not in edit:
            keys, value, delete = edit[:-1].split("."), None, True
        else:
            where, raw = edit.split("=", 1)
            keys, value, delete = where.split("."), json.loads(raw), False
        node = obj
        for key in keys[:-1]:
            node = node[int(key)] if isinstance(node, list) else node[key]
        last = int(keys[-1]) if isinstance(node, list) else keys[-1]
        if delete:
            del node[last]
        else:
            node[last] = value
    write_json(path, obj)


def cmd_sign(file: str, fpr: str) -> None:
    """sign FILE FPR: FILE.sig, a detached signature by FPR."""
    detach_sign(Path(file), fpr)


def mirror_defaults() -> dict[str, str]:
    m = json.loads((FIXTURES / "set-157.json").read_text())
    versions = {name: f"{version}-1" for name, version in m["linked"].items()}
    versions.update({name: "6.12.1-1" for name in QT})
    versions.update({name: "6.8.4-1" for name in HELD})
    versions.update({"kirigami": "6.32.0-1", "new-lib": "1.0-1", "old-lib": "1.0-1"})
    return versions


def package(pool: Path, name: str, version: str, depends: list[str]) -> Path:
    key = hashlib.sha256(json.dumps([name, version, depends]).encode()).hexdigest()[:16]
    path = pool / key / f"{name}-{version}-any.pkg.tar.zst"
    if not path.exists():
        path.parent.mkdir(parents=True)
        info = path.parent / ".PKGINFO"
        info.write_text("".join(f"{k} = {v}\n" for k, v in (
            ("pkgname", name), ("pkgbase", name), ("pkgver", version), ("pkgdesc", "fixture"),
            ("builddate", "1"), ("packager", "fixture"), ("size", "0"), ("arch", "any"),
            *(("depend", d) for d in depends))))
        subprocess.run(["bsdtar", "-C", str(path.parent), "--zstd", "-cf", str(path),
                        ".PKGINFO"], check=True)
        info.unlink()
    return path


def cmd_mirror(out: str, *edits: str) -> None:
    """mirror OUT [NAME=VERSION|NAME=-|NAME+DEP]...: an Arch mirror at OUT, its repositories at
    REPO/os/<machine>, with everything the fixture sets need: glibc in [core], and in [extra] Qt at
    6.12.1, the held Plasma packages at 6.8.4, every package set 157 links at its version,
    kirigami 6.32.0, new-lib and old-lib. Packages are built once, in WORLD_POOL."""
    out = Path(out)
    pool = Path(os.environ.get("WORLD_POOL") or out.parent / "pool")
    versions, depends = mirror_defaults(), {}
    for edit in edits:
        if "+" in edit and "=" not in edit.split("+", 1)[0]:
            name, dep = edit.split("+", 1)
            depends.setdefault(name, []).append(dep)
        else:
            name, version = edit.split("=", 1)
            versions[name] = version
    machine = platform.machine()
    for repo in ("core", "extra", "core-testing", "extra-testing", "kde-unstable"):
        folder = out / repo / "os" / machine
        folder.mkdir(parents=True)
        names = [n for n, v in sorted(versions.items()) if v != "-"
                 and (n == "glibc") == (repo == "core") and repo in ("core", "extra")]
        files = [str(package(pool, n, versions[n], depends.get(n, []))) for n in names]
        subprocess.run(["repo-add", "-q", str(folder / f"{repo}.db.tar.gz"), *files],
                       check=True, capture_output=True)


COMMANDS = {"set": cmd_set, "sign-live": cmd_sign_live, "init": cmd_init, "live": cmd_live,
            "candidate": cmd_candidate, "artifact": cmd_artifact, "attempt": cmd_attempt,
            "tag": cmd_tag, "status": cmd_status, "unstatus": cmd_unstatus,
            "restatus": cmd_restatus, "release": cmd_release, "afile": cmd_afile,
            "edit": cmd_edit, "sign": cmd_sign, "mirror": cmd_mirror}

if __name__ == "__main__":
    COMMANDS[sys.argv[1]](*sys.argv[2:])
