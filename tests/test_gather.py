# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""What the watch reads (arch_repo/gather.py), against a fake GitHub and fake probes, offline.

Run from the top directory: python -m unittest discover -s tests -v (needs gpg, and bsdtar and
repo-add for the live sets tests/promote_world.py makes; vercmp comes with pacman).

- gh: a fake first on PATH answers each call from the World's table of exact arguments, with two
  defaults (no status on a commit, no file at a commit), logs every call and fails any other:
  an unexpected read fails the test.
- bin/resolve.sh, bin/arch-versions.sh and recipes.ref: fakes in a tree that livecheck.ROOT and
  gather.ROOT point at during a test. Each probe logs its arguments (resolve.sh also the SHA-256
  of the database it was given) and answers from the World.
- tags.verify_tag: a fake that logs what it checks and answers from the World's tags.
- curl, git and pacman: sentinels first on PATH that log any call and fail. gather runs none.
- The repository key is disposable, in a temporary GNUPGHOME. It signs the live sets that
  tests/promote_world.py makes and the candidates' artifact records.
"""

import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock
from urllib.parse import quote

import promote_world
from arch_repo import gather, livecheck
from arch_repo.decide import Branch, Build, BuildRequest, Promote, Resolution, decide
from arch_repo.github import GhError
from arch_repo.livegate import ARCH_LANE, FEDORA_LANE
from arch_repo.manifest import DB_CANDIDATES, Approval, Manifest, Source, candidate_db, dump, load
from arch_repo.tags import RELEASE_FPR, TagCheck
from state_fixture import changed_manifest

TOP = Path(__file__).resolve().parents[1]
FIXTURES = TOP / "tests/fixtures"
REPO = gather.REPO
KW, PFR = "archledger/kwin", "archledger/plasma-fusion"
ARCH, FED = ARCH_LANE, FEDORA_LANE
# set-157.json's sources: the fork's v6.8.4-pf1, Plasma Fusion's v0.9.1 and recipes.ref.
KWIN = "abee39ca6aa15408b5ba1de1924c5cfd2e457e11"
PF = "abace0c4493b52a0f9fd4667d9b4058dccc7fe23"
RECIPES = "9ab68237adc08a2e845ab874a3b7aa580deada5c"
K2, K3, R2 = "b2" * 20, "e5" * 20, "d4" * 20
QT = promote_world.QT
NOW = datetime(2026, 12, 13, 12, 0, tzinfo=timezone.utc)
DAY = timedelta(days=1)
RAW = "Accept: application/vnd.github.raw+json"
OCTET = "Accept: application/octet-stream"
RECORDS = "packaging/arch/full-repo/records.tsv"
RECORDS_TSV = (FIXTURES / "records.tsv").read_text()
PKGBUILD = (FIXTURES / "PKGBUILD-0.9.1-full").read_bytes()
CANDIDATES = 900  # the candidates release's ID
TAG_OBJECT = "7a" * 20  # Plasma Fusion's v0.9.1 tag object
RUN_BASE = promote_world.RUN_BASE
SET157 = load((FIXTURES / "set-157.json").read_text())
HELD = tuple(SET157.pins["plasma_held_conflicts"])
# [extra] and testing as both answer unless a test says otherwise: what set 157 links, its Qt and
# Plasma. A name not here is "NAME -".
VERSIONS = {**SET157.linked, **dict.fromkeys(QT, "6.12.1"), "plasma-workspace": "6.8.4"}
# The statuses rule 1 asks of set 157 as the first live set: every commit is new.
FIRST = ((KW, KWIN, ARCH), (KW, KWIN, FED), (PFR, PF, ARCH), (PFR, PF, FED), (PFR, RECIPES, ARCH))

FAKE_GH = r'''#!/usr/bin/env python3
"""test_gather.py's fake gh: each call's answer from $GH_WORLD/table.json, every call logged."""
import json
import os
import re
import sys
from pathlib import Path

world = Path(os.environ["GH_WORLD"])
args = sys.argv[1:]
with open(world / "gh.log", "a") as log:
    print(json.dumps(args), file=log)
table = json.loads((world / "table.json").read_text())
answer = table["exact"].get(json.dumps(args))
if answer is None:
    answer = next((a for pattern, a in table["defaults"] if re.fullmatch(pattern, " ".join(args))),
                  None)
if answer is None:
    with open(world / "unexpected.log", "a") as log:
        print(json.dumps(args), file=log)
    sys.exit("fake gh: an unexpected call")
if "status" in answer:
    sys.exit(f"gh: a fake error (HTTP {answer['status']})")
sys.stdout.buffer.write((world / answer["file"]).read_bytes())
'''
SENTINEL = '''#!/bin/bash
# test_gather.py: gather runs no curl, git or pacman. A call is logged and fails.
printf '%s %s\\n' "${0##*/}" "$*" >>"$GH_WORLD/sentinel.log"
exit 1
'''
FAKE_VERSIONS = r'''#!/bin/bash
# test_gather.py's fake bin/arch-versions.sh: logs its arguments, then answers each name from
# $PROBE_WORLD/TARGET.versions ("NAME -" for one not there), leaving out $PROBE_WORLD/drop's.
set -euo pipefail
{ printf 'arch-versions.sh'; printf '\t%s' "$@"; printf '\n'; } >>"$PROBE_WORLD/probes.log"
target='' names=()
while [ $# -gt 0 ]; do
  case $1 in
    --target) target=$2; shift 2 ;;
    --server-root) shift 2 ;;
    --allow-missing) shift ;;
    *) names+=("$1"); shift ;;
  esac
done
drop=$(cat "$PROBE_WORLD/drop")
for n in "${names[@]}"; do
  [ "$n" != "$drop" ] || continue
  v=$(awk -v n="$n" '$1 == n {print $2}' "$PROBE_WORLD/$target.versions")
  printf '%s %s\n' "$n" "${v:--}"
done
'''
FAKE_RESOLVE = r'''#!/bin/bash
# test_gather.py's fake bin/resolve.sh: logs its arguments and the SHA-256 of the database
# --repo NAME=file://DIR gives it (DIR/NAME.db), then prints $PROBE_WORLD/resolve-NAME, else ok.
set -euo pipefail
args=("$@") repo=''
while [ $# -gt 0 ]; do
  case $1 in
    --repo) repo=$2; shift 2 ;;
    --target | --server-root) shift 2 ;;
    *) shift ;;
  esac
done
name=${repo%%=*} dir=${repo#*=file://}
sum=$(sha256sum <"$dir/$name.db" | cut -d ' ' -f 1)
{ printf 'resolve.sh'; printf '\t%s' "${args[@]}" "db=$sum"; printf '\n'; } \
  >>"$PROBE_WORLD/probes.log"
if [ -e "$PROBE_WORLD/resolve-$name" ]; then cat "$PROBE_WORLD/resolve-$name"; else echo ok; fi
'''


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def stamp(when: datetime) -> str:
    return when.strftime("%Y-%m-%dT%H:%M:%SZ")


def manifest(n: int, *, kwin: str = KWIN, tag: str = "v6.8.4-pf1", pf: str = PF,
             recipes: str = RECIPES, linked: dict | None = None) -> Manifest:
    """Set N, a repository-key candidate built against testing from set-157.json, from these
    sources, kwin-fusion at the version its fork TAG gives, its run that of promote_world's."""
    change = {"set": n, "sources.kwin.commit": kwin, "sources.kwin.tag": tag,
              "sources.plasma_fusion.commit": pf, "sources.recipes.commit": recipes,
              "run_url": f"https://github.com/{REPO}/actions/runs/{RUN_BASE + n}"}
    if linked is not None:
        change["linked"] = linked
    return changed_manifest(SET157, change, {"kwin-fusion": promote_world.pkgver_of_tag(tag)})


def summary(actions: list) -> list[tuple]:
    out = []
    for a in actions:
        if isinstance(a, Build):
            out.append(("Build", a.request.title()))
        elif isinstance(a, Promote):
            out.append(("Promote", a.set))
        else:
            out.append((type(a).__name__, a.key))
    return out


def candidate_request(kwin: str, tag: str, target: str, recipes: str = RECIPES) -> BuildRequest:
    return BuildRequest("candidate", target, "repo", Source(KW, kwin, tag),
                        Source(PFR, PF, "v0.9.1"), recipes, {}, None)


def issue(number: int, key: str) -> dict:
    return dict(number=number, title=key, state="open", labels=[{"name": "arch-repo"}],
                body=f"<!-- arch-repo:{key} -->\n\nWhat the watch reported.")


class World:
    """What the fake gh and probes answer; write() puts it where they read it."""

    def __init__(self, folder: Path):
        self.folder = folder
        folder.mkdir()
        self.releases = [dict(id=CANDIDATES, tag_name="candidates", draft=False, prerelease=True,
                              name="Plasma Fusion Arch candidates", target_commitish="main")]
        self.latest = None  # the release ID GitHub calls latest
        self.assets = {CANDIDATES: []}  # release ID to [asset ID, name, bytes]
        self.artifacts = {}  # Actions artifact ID to its metadata, or an HTTP status
        self.attempts = {}  # (run ID, attempt) to the attempt, or an HTTP status
        self.contents = {}  # (repo, path, commit) to the file
        self.statuses = {}  # (repo, commit) to its statuses, newest first
        self.refs = []  # the fork's candidate branches: (name, head)
        self.fork_ci = {}  # a branch to its fork CI runs
        self.runs = []  # build.yml's runs as GitHub lists them, each at its latest attempt
        self.issues = []  # the open arch-repo issues
        self.pf_latest = ("v0.9.1", PF)  # Plasma Fusion's latest release: tag and commit
        self.tags = {(KW, "v6.8.4-pf1"): KWIN, (PFR, "v0.9.1"): PF}  # the owner's tags
        self.versions = {"extra": dict(VERSIONS), "testing": dict(VERSIONS)}  # None: absent
        self.resolve = {}  # repository name to resolve.sh's lines
        self.drop = ""  # a name arch-versions.sh leaves out
        self.failing = {}  # an endpoint to the HTTP status gh fails it with
        self.next_id = 100

    def add_asset(self, release: int, name: str, data: bytes) -> int:
        self.next_id += 1
        self.assets.setdefault(release, []).append([self.next_id, name, data])
        return self.next_id

    def status(self, repo: str, commit: str, context: str, description: str | None = None,
               state: str = "success", age: timedelta = timedelta(days=1)) -> None:
        listing = self.statuses.setdefault((repo, commit), [])
        created = stamp(NOW - age)
        listing.insert(0, dict(context=context, state=state, description=description,
                               target_url=f"https://example.test/lane/{context}/{len(listing)}",
                               created_at=created, updated_at=created))

    def write(self) -> None:
        bodies = self.folder / "bodies"
        shutil.rmtree(bodies, ignore_errors=True)
        bodies.mkdir()
        exact = {}

        def answer(args: list[str], obj=None, data: bytes | None = None, status=None) -> None:
            endpoint = next(a for a in args if a.startswith("repos/"))
            status = self.failing.get(endpoint, status)
            if status is not None:
                exact[json.dumps(args)] = {"status": status}
                return
            path = bodies / str(len(exact))
            path.write_bytes(json.dumps(obj).encode() if data is None else data)
            exact[json.dumps(args)] = {"file": f"bodies/{path.name}"}

        def api(endpoint: str, obj) -> None:
            if isinstance(obj, int):
                answer(["api", endpoint], status=obj)
            else:
                answer(["api", endpoint], obj)

        def paged(endpoint: str, page) -> None:
            answer(["api", endpoint, "--paginate", "--slurp"], [page])

        r = f"repos/{REPO}"
        paged(f"{r}/releases?per_page=100", self.releases)
        found = {x["id"]: x for x in self.releases}
        api(f"{r}/releases/latest", found.get(self.latest, 404))
        api(f"{r}/releases/tags/candidates",
            next((x for x in self.releases if x["tag_name"] == "candidates"), 404))
        for release, assets in self.assets.items():
            paged(f"{r}/releases/{release}/assets?per_page=100",
                  [dict(id=i, name=name, size=len(data), state="uploaded",
                        digest=f"sha256:{sha256(data)}") for i, name, data in assets])
            for i, name, data in assets:
                answer(["api", f"{r}/releases/assets/{i}", "-H", OCTET], data=data)
        for artifact, meta in self.artifacts.items():
            api(f"{r}/actions/artifacts/{artifact}", meta)
        for (run, attempt), obj in self.attempts.items():
            api(f"{r}/actions/runs/{run}/attempts/{attempt}", obj)
        for (repo, path, commit), data in self.contents.items():
            answer(["api", "-H", RAW, f"repos/{repo}/contents/{path}?ref={commit}"], data=data)
        for (repo, commit), listing in self.statuses.items():
            paged(f"repos/{repo}/commits/{commit}/statuses?per_page=100", listing)
        paged(f"repos/{KW}/git/matching-refs/heads/candidate/",
              [{"ref": f"refs/heads/{name}", "object": {"sha": head, "type": "commit"}}
               for name, head in self.refs])
        for name, head in self.refs:
            runs = self.fork_ci.get(name, [])
            answer(["api", f"repos/{KW}/actions/workflows/fork-ci.yml/runs?branch="
                    f"{quote(name, safe='')}&event=push&head_sha={head}&per_page=100",
                    "--paginate", "--slurp"], [{"total_count": len(runs), "workflow_runs": runs}])
        answer(["api", f"{r}/actions/workflows/build.yml/runs?per_page=100", "--paginate",
                "--slurp"], [{"total_count": len(self.runs), "workflow_runs": self.runs}])
        paged(f"{r}/issues?state=open&labels=arch-repo&per_page=100", self.issues)
        if self.pf_latest is not None:
            tag, commit = self.pf_latest
            api(f"repos/{PFR}/releases/latest", {"tag_name": tag, "draft": False})
            api(f"repos/{PFR}/git/ref/tags/{tag}",
                {"ref": f"refs/tags/{tag}", "object": {"type": "tag", "sha": TAG_OBJECT}})
            api(f"repos/{PFR}/git/tags/{TAG_OBJECT}",
                {"tag": tag, "object": {"type": "commit", "sha": commit}})
        (bodies / "none").write_text("[[]]")
        defaults = [[r"api repos/[^ ]+/commits/[0-9a-f]{40}/statuses\?per_page=100 --paginate "
                     r"--slurp", {"file": "bodies/none"}],
                    [r"api -H Accept: application/vnd\.github\.raw\+json repos/\S+",
                     {"status": 404}]]
        (self.folder / "table.json").write_text(json.dumps({"exact": exact, "defaults": defaults}))
        for target, versions in self.versions.items():
            (self.folder / f"{target}.versions").write_text(
                "".join(f"{name} {v}\n" for name, v in versions.items() if v is not None))
        for old in self.folder.glob("resolve-*"):
            old.unlink()
        for name, lines in self.resolve.items():
            (self.folder / f"resolve-{name}").write_text("".join(f"{line}\n" for line in lines))
        (self.folder / "drop").write_text(self.drop)


class GatherCase(unittest.TestCase):
    """A disposable repository key and live sets signed with it; each test's World and fakes."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="test-gather-"))
        cls.gnupg = cls.tmp / "gnupg"
        cls.gnupg.mkdir(mode=0o700)
        cls.env = dict(os.environ, GNUPGHOME=str(cls.gnupg))
        subprocess.run(["gpg", "--batch", "--pinentry-mode", "loopback", "--passphrase", "",
                        "--quick-generate-key", "Gather Fixture <gather@example.test>", "ed25519",
                        "sign", "1d"], env=cls.env, capture_output=True, check=True)
        listing = subprocess.run(["gpg", "--batch", "--with-colons", "--list-secret-keys"],
                                 env=cls.env, capture_output=True, text=True, check=True).stdout
        cls.fpr = next(line.split(":")[9] for line in listing.splitlines()
                       if line.startswith("fpr:"))
        cls.keys = cls.tmp / "keys"
        cls.keys.mkdir()
        (cls.keys / "FINGERPRINT").write_text(cls.fpr + "\n")
        (cls.keys / "plasma-fusion-full-arch.asc").write_bytes(subprocess.run(
            ["gpg", "--batch", "--armor", "--export", cls.fpr], env=cls.env, capture_output=True,
            check=True).stdout)
        with mock.patch.dict(os.environ, GNUPGHOME=str(cls.gnupg)):
            # Live set 157 from set-157.json's sources; the same linking old-lib, which only
            # it needs (Task 10's fixture); 158, a Qt rebuild of 157; and 159, another.
            cls.l157 = cls.make_live("l157", 157, "approval=one")
            cls.l157_old = cls.make_live("l157-old", 157, "approval=one",
                                         "depends=plasma-fusion-style:old-lib",
                                         "linked.old-lib=1.0")
            cls.l158 = cls.make_live("l158", 158, rebuild=True)
            cls.l159 = cls.make_live("l159", 159, rebuild=True)

    @classmethod
    def make_live(cls, name: str, number: int, *edits: str, rebuild: bool = False) -> Path:
        folder = cls.tmp / name
        if rebuild:
            m = json.loads((FIXTURES / "set-157.json").read_text())
            m.update(kind="rebuild", built_from="tag", target="extra", approval=[],
                     run_url=f"https://github.com/{REPO}/actions/runs/{RUN_BASE + number}")
            folder.mkdir()
            (folder / "manifest.json").write_text(json.dumps(m))
            subprocess.run(["bash", str(TOP / "tests/make-fixture-set.sh"), str(folder / "set"),
                            str(number), "repo"], cwd=TOP, check=True,
                           env=dict(os.environ, FIXTURE_JSON=str(folder / "manifest.json")))
        else:
            promote_world.cmd_set(str(folder), str(number), *edits)
        promote_world.cmd_sign_live(str(folder), cls.fpr)
        return folder / "live"

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["gpgconf", "--kill", "all"], env=cls.env, capture_output=True)
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def setUp(self):
        self.dir = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="gather-case-")))
        fakebin = self.dir / "fakebin"
        fakebin.mkdir()
        (fakebin / "gh").write_text(FAKE_GH)
        for name in ("curl", "git", "pacman"):
            (fakebin / name).write_text(SENTINEL)
        tree = self.dir / "tree"
        (tree / "bin").mkdir(parents=True)
        (tree / "bin/arch-versions.sh").write_text(FAKE_VERSIONS)
        (tree / "bin/resolve.sh").write_text(FAKE_RESOLVE)
        (tree / "recipes.ref").write_text(f"{RECIPES}\n")
        for path in (*fakebin.iterdir(), *(tree / "bin").iterdir()):
            path.chmod(0o755)
        self.world = World(self.dir / "world")
        self.abandoned = self.dir / "abandoned-sets.json"
        self.enterContext(mock.patch.dict(os.environ, PATH=f"{fakebin}:{os.environ['PATH']}",
                                          GH_WORLD=str(self.world.folder),
                                          PROBE_WORLD=str(self.world.folder)))
        self.enterContext(mock.patch.object(livecheck, "ROOT", tree))
        self.enterContext(mock.patch.object(gather, "ROOT", tree))
        self.enterContext(mock.patch.object(gather, "KEYS", self.keys))
        self.enterContext(mock.patch.object(gather, "ABANDONED", self.abandoned))
        self.enterContext(mock.patch.object(gather, "verify_tag", self.verify_tag))
        self.tag_calls = []
        # Each fake is what runs: the resolved executable, or the script livecheck.probe runs.
        for name in ("gh", "curl", "git", "pacman"):
            self.assertEqual(shutil.which(name), str(fakebin / name))
        for name in ("resolve.sh", "arch-versions.sh"):
            self.assertTrue((livecheck.ROOT / "bin" / name).is_file())

    def verify_tag(self, url: str, tag: str, commit: str, keyring: Path, fpr: str) -> TagCheck:
        self.assertEqual((keyring, fpr), (gather.RELEASE_KEY, RELEASE_FPR))
        repo = url.removeprefix("https://github.com/").removesuffix(".git")
        self.tag_calls.append((repo, tag, commit))
        ok = self.world.tags.get((repo, tag)) == commit
        return TagCheck(ok, f"the fake tag {tag} is {'' if ok else 'not '}on {commit}")

    def gather(self, first: int | None = None):
        """gather.state at NOW after the World is written. No unexpected gh call and no
        sentinel may be seen, even when gather raises."""
        self.world.write()
        for log in ("gh.log", "probes.log", "unexpected.log", "sentinel.log"):
            (self.world.folder / log).unlink(missing_ok=True)
        self.tag_calls = []
        try:
            return gather.state(NOW, first)
        finally:
            for log in ("unexpected.log", "sentinel.log"):
                path = self.world.folder / log
                self.assertFalse(path.exists(), path.read_text() if path.exists() else "")

    def gh_calls(self) -> list[list[str]]:
        path = self.world.folder / "gh.log"
        return [json.loads(line) for line in path.read_text().splitlines()] if path.exists() \
            else []

    def endpoints(self) -> list[str]:
        return [next(a for a in call if a.startswith("repos/")) for call in self.gh_calls()]

    def probes(self, script: str) -> list[list[str]]:
        path = self.world.folder / "probes.log"
        lines = path.read_text().splitlines() if path.exists() else []
        return [line.split("\t")[1:] for line in lines if line.split("\t")[0] == script]

    def asked(self, target: str) -> list[str] | None:
        """The names arch-versions.sh was asked for in TARGET, in one call, or None."""
        calls = [c for c in self.probes("arch-versions.sh") if c[:2] == ["--target", target]]
        if not calls:
            return None
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][2], "--allow-missing")
        return calls[0][3:]

    def resolved(self) -> list[str]:
        """The repository name of each resolve.sh run, in order, each against [extra]."""
        out = []
        for call in self.probes("resolve.sh"):
            self.assertEqual(call[:2], ["--target", "extra"])
            self.assertEqual(call[-2], "plasma-fusion-full")
            out.append(call[call.index("--repo") + 1].split("=", 1)[0])
        return out

    def approvals(self, *keys: tuple[str, str, str]) -> list[Approval]:
        """The newest status of each (repo, commit, context), as Promote carries it."""
        out = []
        for repo, commit, context in keys:
            s = next(s for s in self.world.statuses[repo, commit] if s["context"] == context)
            out.append(Approval(repo, commit, context, s["state"], s["description"],
                                s["target_url"], s["created_at"]))
        return out

    def sign(self, data: bytes) -> bytes:
        return subprocess.run(["gpg", "--batch", "--local-user", f"{self.fpr}!", "--detach-sign",
                               "--output", "-"], input=data, env=self.env, capture_output=True,
                              check=True).stdout

    def put_live(self, folder: Path, number: int, latest: bool = True) -> Manifest:
        """The published release live-NUMBER of FOLDER's signed set, records.tsv at its recipes
        commit unless the World has one there."""
        w, release = self.world, 1000 + number
        w.releases.append(dict(id=release, tag_name=f"live-{number}", draft=False,
                               prerelease=False, name=f"Plasma Fusion full profile, set {number}",
                               target_commitish="main"))
        for path in sorted(folder.iterdir()):
            w.add_asset(release, path.name, path.read_bytes())
        if latest:
            w.latest = release
        m = load((folder / "set.json").read_text())
        w.contents.setdefault((PFR, RECORDS, m.sources.recipes.commit), RECORDS_TSV.encode())
        return m

    def drop_live(self) -> None:
        w = self.world
        for r in w.releases:
            if r["tag_name"].startswith("live-"):
                del w.assets[r["id"]]
        w.releases = [r for r in w.releases if not r["tag_name"].startswith("live-")]
        w.latest = None

    def put_candidate(self, m: Manifest, *, record: bool = True, snapshot: bytes | None = None,
                      db: bytes | None = None, sign_other: bool = False) -> bytes | None:
        """Set M on candidates as Task 9 leaves a repository-key candidate: set-R.json (or
        SNAPSHOT instead), set-R.db and, with RECORD, artifact-R.json signed by the key (or
        another signature with SIGN_OTHER), its artifact and run attempt 1. Also the PKGBUILD at
        its Plasma Fusion commit and, unless the World has one, records.tsv at its recipes commit.
        Returns artifact-R.json's bytes."""
        w, n, s = self.world, m.set, m.sources
        data = dump(m).encode()
        database = db if db is not None else f"set-{n}.db".encode()
        w.add_asset(CANDIDATES, f"set-{n}.json", data if snapshot is None else snapshot)
        w.add_asset(CANDIDATES, f"set-{n}.db", database)
        w.contents[(PFR, "packaging/arch/PKGBUILD", s.plasma_fusion.commit)] = PKGBUILD
        w.contents.setdefault((PFR, RECORDS, s.recipes.commit), RECORDS_TSV.encode())
        if not record:
            return None
        artifact, run = 4000 + n, RUN_BASE + n
        archive = f"the archive of set {n}".encode()
        inputs = dict(kind=m.kind, target=m.target, signing=m.signing, kwin_tag=s.kwin.tag,
                      kwin_commit=s.kwin.commit, pf_commit=s.plasma_fusion.commit,
                      pf_tag=s.plasma_fusion.tag)
        if s.recipes.commit != RECIPES:
            inputs["recipes_commit"] = s.recipes.commit
        db_name = candidate_db(m.target)
        signed = [f"{db_name}.db.sig", f"{db_name}.files", f"{db_name}.files.sig",
                  *(f"{p.file}.sig" for p in m.packages)]
        text = (json.dumps(dict(
            repository=REPO, set=n, run_id=run, run_attempt=1, head_sha=promote_world.HEAD,
            inputs=inputs, artifact_id=artifact, artifact_sha256=sha256(archive),
            manifest_sha256=sha256(data), database_sha256=sha256(database),
            signed_files_sha256={name: sha256(name.encode()) for name in signed}),
            indent=2, sort_keys=True) + "\n").encode()
        w.add_asset(CANDIDATES, f"artifact-{n}.json", text)
        w.add_asset(CANDIDATES, f"artifact-{n}.json.sig",
                    self.sign(b"other bytes" if sign_other else text))
        w.artifacts[artifact] = promote_world.artifact_meta(n, artifact, run, archive)
        w.attempts[run, 1] = promote_world.run_attempt(n, run, 1)
        return text

    def put_current(self, m: Manifest) -> None:
        self.world.add_asset(CANDIDATES, f"current-{candidate_db(m.target)}.json",
                             dump(m).encode())

    def clear_candidates(self) -> None:
        self.world.assets[CANDIDATES] = []
        self.world.artifacts = {}


class GatherTest(GatherCase):
    def test_versions_asked_only_for_arch_rows(self):
        # R5: [extra] and testing are asked for the packages of live's exact and ignore rows
        # (kdecoration, kconfig, kio, ki18n), never for its set row's kwin-fusion; its pinned
        # row's qt6-base is asked as a Qt module. [extra] is also asked for live's held conflicts
        # (A2), its Qt modules, what it links and plasma-workspace.
        live = self.put_live(self.l157, 157)
        s = self.gather()
        extra, testing = self.asked("extra"), self.asked("testing")
        self.assertEqual(extra, sorted({"plasma-workspace", *QT, *live.linked, "kdecoration",
                                        "kconfig", "kio", "ki18n", *HELD}))
        self.assertEqual(testing, ["kconfig", "kdecoration", "ki18n", "kio"])
        for names in (extra, testing):
            self.assertNotIn("kwin-fusion", names)
        self.assertEqual(s.extra_versions["bluedevil"], None)
        self.assertEqual(s.testing_versions["kdecoration"], "6.8.4")
        self.assertEqual(self.resolved(), ["plasma-fusion-full"])
        self.assertEqual(s.live_resolution, Resolution(True, []))

    def test_gather_first_promotion_without_live(self):
        w = self.world
        # Set 157 links no kdecoration, and its recipes ignore kirigami: [extra] is asked for
        # both all the same.
        linked = {k: v for k, v in SET157.linked.items() if k != "kdecoration"}
        c = manifest(157, linked=linked)
        w.contents[PFR, RECORDS, RECIPES] = (RECORDS_TSV + "quicklook\tkirigami\tkirigami\t"
                                             "ignore\n").encode()
        w.versions["extra"]["kirigami"] = "6.32.0"
        self.put_candidate(c)
        self.put_current(c)
        for repo, commit, context in FIRST:
            w.status(repo, commit, context, "set=157" if context == ARCH else None)
        # An older failure listed after the newest success: only the newest counts.
        w.statuses[KW, KWIN].append(dict(context=ARCH, state="failure", description="set=157",
                                         target_url=None, created_at=stamp(NOW - 3 * DAY)))
        s = self.gather(157)
        self.assertIn(f"repos/{PFR}/contents/{RECORDS}?ref={RECIPES}", self.endpoints())
        self.assertEqual(self.asked("extra"), sorted({"plasma-workspace", *QT, *linked,
                                                      "kdecoration", "kconfig", "kio", "ki18n",
                                                      "kirigami"}))
        self.assertIsNone(self.asked("testing"))
        self.assertEqual(self.resolved(), ["c157"])
        self.assertEqual((s.live, s.live_resolution, s.testing_versions), (None, None, {}))
        self.assertEqual((s.first_promote, s.current), (157, {DB_CANDIDATES: 157}))
        self.assertEqual((s.pf_release, s.discovery_floor), (Source(PFR, PF, "v0.9.1"),
                                                             "6.8.4.pf1"))
        self.assertEqual(decide(s), [Promote(157, self.approvals(*FIRST))])
        self.assertEqual(decide(self.gather(None)), [])
        # Missing or lagging plasma-workspace, or a stale exact record, blocks the promotion.
        for what, change in (("no plasma-workspace", {"plasma-workspace": None}),
                             ("an older plasma-workspace", {"plasma-workspace": "6.8.3"}),
                             ("a stale exact record", {"kdecoration": "6.8.5"})):
            with self.subTest(what):
                saved = dict(w.versions["extra"])
                w.versions["extra"].update(change)
                self.assertEqual(decide(self.gather(157)), [])
                w.versions["extra"] = saved
        # So does a missing table: never another table in its place.
        table = w.contents.pop((PFR, RECORDS, RECIPES))
        s = self.gather(157)
        self.assertEqual(s.records_table, {})
        self.assertEqual(decide(s), [])
        w.contents[PFR, RECORDS, RECIPES] = table
        # Statuses not listed newest first are refused, never read from the top.
        w.statuses[KW, KWIN].reverse()
        with self.assertRaisesRegex(ValueError, "newest first"):
            self.gather(157)

    def test_gather_candidate_uses_its_recipes(self):
        w = self.world
        live = self.put_live(self.l157, 157)
        c = manifest(160, recipes=R2)
        # C's recipes record its quicklook kf from kio-extras exactly; live's ignore kio there.
        w.contents[PFR, RECORDS, R2] = RECORDS_TSV.replace(
            "quicklook\tkf\tkio\tignore", "quicklook\tkf\tkio-extras\texact").encode()
        self.put_candidate(c)
        self.put_current(c)
        approving = ((KW, KWIN, ARCH), (PFR, R2, ARCH))
        for key in approving:
            w.status(*key, "set=160")
        w.versions["extra"]["kio-extras"] = "6.33.0"
        s = self.gather()
        for commit in (RECIPES, R2):
            self.assertIn(f"repos/{PFR}/contents/{RECORDS}?ref={commit}", self.endpoints())
        self.assertEqual(self.asked("extra"), sorted({
            "plasma-workspace", *QT, *live.linked, *c.linked, "kdecoration", "kconfig", "kio",
            "ki18n", "kio-extras", *HELD}))
        self.assertEqual([r.package for r in s.records_table[R2] if r.mode == "exact"],
                         ["kdecoration", "kio-extras"])
        self.assertEqual([r.package for r in s.records_table[RECIPES] if r.mode == "exact"],
                         ["kdecoration"])
        # C's own exact record is stale, though live's table would pass.
        self.assertEqual(decide(s), [])
        w.versions["extra"]["kio-extras"] = "6.32.0"
        self.assertEqual(decide(self.gather()), [Promote(160, self.approvals(*approving))])

    def test_gather_missing_live_only_dependency(self):
        w = self.world
        # Live links old-lib, and its exact row names it; Arch has dropped it. Set 160, from
        # other recipes, links new-lib instead.
        self.put_live(self.l157_old, 157)
        w.contents[PFR, RECORDS, RECIPES] = (RECORDS_TSV + "quicklook\toldlib\told-lib\t"
                                             "exact\n").encode()
        c = manifest(160, recipes=R2, linked={**SET157.linked, "new-lib": "1.0"})
        self.put_candidate(c)
        self.put_current(c)
        approving = ((KW, KWIN, ARCH), (PFR, R2, ARCH))
        for key in approving:
            w.status(*key, "set=160")
        w.versions["extra"]["new-lib"] = "1.0"
        w.resolve["plasma-fusion-full"] = ["unsatisfied old-lib"]
        s = self.gather()
        self.assertIn("old-lib", self.asked("extra"))
        self.assertIn("old-lib", self.asked("testing"))
        self.assertEqual((s.extra_versions["old-lib"], s.testing_versions["old-lib"]), (None, None))
        self.assertIn("old-lib", s.extra_versions)
        self.assertIn("old-lib", s.testing_versions)
        self.assertEqual(self.resolved(), ["plasma-fusion-full", "c160"])
        self.assertEqual(s.live_resolution, Resolution(False, ["old-lib"]))
        self.assertEqual(s.candidate_resolution, {160: Resolution(True, [])})
        self.assertEqual(decide(s), [Promote(160, self.approvals(*approving))])
        # A missing candidate version prevents it, and an incomplete probe stops gathering.
        w.versions["extra"]["new-lib"] = None
        self.assertNotIn("Promote", [kind for kind, _ in summary(decide(self.gather()))])
        w.versions["extra"]["new-lib"] = "1.0"
        w.drop = "old-lib"
        with self.assertRaisesRegex(ValueError, "did not answer once for each name"):
            self.gather()

    def test_candidate_resolved_from_its_own_db(self):
        w = self.world
        self.put_live(self.l157, 157)
        c = manifest(160, kwin=K2, tag="v6.8.4-pf2")
        database = b"set-160.db, kept on candidates after its database moved on"
        self.put_candidate(c, db=database)
        self.put_current(manifest(161, kwin=K2, tag="v6.8.4-pf2"))  # 161 displaced 160
        w.resolve["c160"] = ["unsatisfied qt6-base=6.12.1"]
        s = self.gather()
        self.assertEqual(s.current, {DB_CANDIDATES: 161})
        self.assertEqual(self.resolved(), ["plasma-fusion-full", "c160"])
        call = self.probes("resolve.sh")[1]
        self.assertTrue(call[call.index("--repo") + 1].startswith("c160=file:///"))
        self.assertEqual(call[-1], f"db={sha256(database)}")
        self.assertEqual(s.candidate_resolution, {160: Resolution(False, ["qt6-base=6.12.1"])})

    def test_expired_artifact_is_read_from_the_api(self):
        w = self.world
        self.put_live(self.l157, 157)
        c = manifest(160, kwin=K2, tag="v6.8.5-pf1", recipes=R2)
        w.tags[KW, "v6.8.5-pf1"] = K2
        self.put_candidate(c)
        run, meta = RUN_BASE + 160, w.artifacts[4160]
        # A later attempt's upload of the same name, which must never stand in for it.
        w.attempts[run, 2] = promote_world.run_attempt(160, run, 2)
        rebuild = candidate_request(K2, "v6.8.5-pf1", "extra", R2)
        expected = [("Build", rebuild.title()), ("Report", "relane-160")]
        for what, answer in (("expired", dict(meta, expired=True)), ("gone", 404)):
            with self.subTest(what):
                w.artifacts = {4160: answer, 4161: dict(meta, id=4161)}
                s = self.gather()
                self.assertEqual((s.artifact_ok, list(s.candidates)), ({160: False}, [160]))
                self.assertEqual(s.candidate_resolution, {})
                self.assertNotIn(R2, s.records_table)
                self.assertNotIn(f"repos/{PFR}/contents/{RECORDS}?ref={R2}", self.endpoints())
                self.assertEqual([e for e in self.endpoints() if "/actions/" in e],
                                 [f"repos/{REPO}/actions/artifacts/4160",
                                  f"repos/{REPO}/actions/workflows/build.yml/runs?per_page=100"])
                self.assertEqual(self.resolved(), ["plasma-fusion-full"])
                # Both owner tags and no status left: rule 7 rebuilds, nothing is promoted.
                self.assertEqual(summary(decide(s)), expected)
        self.drop_live()
        s = self.gather()
        self.assertEqual(self.asked("extra"), ["plasma-workspace"])
        self.assertEqual(summary(decide(s)), expected)
        w.tags[KW, "v6.8.5-pf1"] = KWIN
        self.assertEqual(decide(self.gather()), [])

    def test_bad_binding_does_not_block_discovery(self):
        w = self.world
        self.put_live(self.l157, 157)
        w.refs = [("candidate/6.8.5-pf1", K2), ("candidate/6.8.6-pf1", K3)]
        w.fork_ci = {
            "candidate/6.8.5-pf1": [fork_ci(1, "candidate/6.8.5-pf1", K2, "success")],
            # The newest run on 6.8.6-pf1's head failed after an older one passed.
            "candidate/6.8.6-pf1": [fork_ci(3, "candidate/6.8.6-pf1", K3, "failure"),
                                    fork_ci(2, "candidate/6.8.6-pf1", K3, "success")]}
        c = manifest(160, kwin=K2, tag="v6.8.5-pf1")  # the branch's request, but no binding
        discovered = candidate_request(K2, "v6.8.5-pf1", "testing")
        expected = [("Report", "binding-160"), ("Build", discovered.title())]
        changed = dump(c).encode() + b"\n"
        for what, options in (("no binding", dict(record=False)),
                              ("another signature", dict(sign_other=True)),
                              ("another snapshot", dict(snapshot=changed))):
            with self.subTest(what):
                self.clear_candidates()
                self.put_candidate(c, **options)
                s = self.gather()
                self.assertIn(160, s.binding_errors)
                self.assertNotIn(160, s.candidates)
                self.assertNotIn(160, s.artifact_ok)
                self.assertEqual(s.branches, [Branch("candidate/6.8.5-pf1", K2, True),
                                              Branch("candidate/6.8.6-pf1", K3, False)])
                self.assertEqual(summary(decide(s)), expected)
        # Bogus commits in a set without a binding: nothing is looked up from them.
        bogus = ("e1" * 20, "e2" * 20, "e3" * 20)
        self.clear_candidates()
        self.put_candidate(manifest(160, kwin=bogus[0], tag="v6.8.5-pf1", pf=bogus[1],
                                    recipes=bogus[2]), record=False)
        s = self.gather()
        self.assertEqual(summary(decide(s)), expected)
        for commit in bogus:
            self.assertFalse([c for c in self.gh_calls() if commit in " ".join(c)])
            self.assertFalse([t for t in self.tag_calls if commit in t])
            self.assertFalse([p for p in self.probes("arch-versions.sh") if commit in p])
        # A verified set of the same request covers it.
        good = manifest(161, kwin=K2, tag="v6.8.5-pf1")
        self.put_candidate(good)
        self.put_current(good)
        self.assertEqual(summary(decide(self.gather())), [("Report", "binding-160")])
        # An API error blocks every action.
        w.failing[f"repos/{REPO}/releases/{CANDIDATES}/assets?per_page=100"] = 502
        with self.assertRaises(GhError):
            self.gather()

    def test_abandoned_binding_report(self):
        w = self.world
        # The upload of set 158 stopped after set-158.json; 160 replaced it, qualified.
        stopped = manifest(158)
        data = dump(stopped).encode()
        asset = w.add_asset(CANDIDATES, "set-158.json", data)
        replacement = manifest(160)
        record = self.put_candidate(replacement)
        self.put_current(replacement)
        for repo, commit, context in FIRST:
            w.status(repo, commit, context, "set=160" if context == ARCH else None)
        w.issues = [issue(5, "binding-158"),
                    dict(issue(6, "binding-999"), pull_request={"url": "a pull request"}),
                    dict(issue(7, "x"), body="An issue someone opened by hand.")]
        s = self.gather()
        self.assertEqual(s.open_reports, {"binding-158"})
        self.assertEqual((sorted(s.binding_errors), s.acknowledged), ([158], set()))
        self.assertEqual(summary(decide(s)), [("Report", "binding-158")])
        ack = {"repository": REPO, "set": 158, "reason": "the upload stopped after set-158.json",
               "assets": {"set-158.json": {"id": asset, "sha256": sha256(data)},
                          "set-158.db": None, "artifact-158.json": None,
                          "artifact-158.json.sig": None},
               "replacement": {"set": 160, "binding_sha256": sha256(record),
                               "evidence": "set 160's binding and lanes, checked at review"}}
        # Another repository's set 159, which the watch leaves alone.
        other = dict(ack, repository="archledger/another", set=159, assets={
            "set-159.json": None, "set-159.db": None, "artifact-159.json": None,
            "artifact-159.json.sig": None})

        def acknowledge(entry: dict) -> None:
            self.abandoned.write_text(json.dumps([other, entry], indent=2))

        acknowledge(ack)
        s = self.gather()
        self.assertEqual((sorted(s.binding_errors), s.acknowledged), ([158], {158}))
        self.assertEqual(summary(decide(s)), [("Resolve", "binding-158")])
        # It stays quiet after 160's statuses have aged out.
        w.statuses = {}
        self.assertEqual(summary(decide(self.gather())), [("Resolve", "binding-158")])
        # Changed evidence reopens it.
        assets = ack["assets"]
        for what, entry in (
                ("another asset ID", dict(ack, assets=dict(assets, **{
                    "set-158.json": {"id": asset + 1, "sha256": sha256(data)}}))),
                ("another digest", dict(ack, assets=dict(assets, **{
                    "set-158.json": {"id": asset, "sha256": "0" * 64}}))),
                ("an asset recorded as there", dict(ack, assets=dict(assets, **{
                    "set-158.db": {"id": asset, "sha256": sha256(data)}})))):
            with self.subTest(what):
                acknowledge(entry)
                s = self.gather()
                self.assertEqual((sorted(s.binding_errors), s.acknowledged), ([158], set()))
                self.assertEqual(summary(decide(s)), [("Report", "binding-158")])
        acknowledge(ack)
        w.add_asset(CANDIDATES, "set-158.db", b"uploaded later")
        s = self.gather()
        self.assertEqual(summary(decide(s)), [("Report", "binding-158")])
        # 158 stays excluded even with a complete, verified binding.
        self.clear_candidates()
        self.put_candidate(stopped)
        self.put_candidate(replacement)
        s = self.gather()
        self.assertEqual((sorted(s.binding_errors), sorted(s.candidates)), ([158], [160]))
        self.assertTrue(s.binding_errors[158].startswith("abandoned: "))
        # An API error cannot resolve it.
        w.failing[f"repos/{REPO}/issues?state=open&labels=arch-repo&per_page=100"] = 500
        with self.assertRaises(GhError):
            self.gather()

    def test_gather_uses_bound_artifact_id(self):
        w = self.world
        self.put_live(self.l157, 157)
        c = manifest(160, kwin=K2, tag="v6.8.4-pf2")
        w.tags[KW, "v6.8.4-pf2"] = K2
        run = RUN_BASE + 160
        approving = ((KW, K2, ARCH), (KW, K2, FED))
        for key in approving:
            w.status(*key, "set=160" if key[2] == ARCH else None)
        bound = [f"repos/{REPO}/actions/artifacts/4160",
                 f"repos/{REPO}/actions/runs/{run}/attempts/1"]

        def put(**options) -> None:
            self.clear_candidates()
            self.put_candidate(c, **options)
            self.put_current(c)
            # A rerun: attempt 2 of the same run, with an upload of its own named set-160.
            w.attempts[run, 2] = promote_world.run_attempt(160, run, 2)
            w.artifacts[4999] = promote_world.artifact_meta(160, 4999, run, b"the rerun's")

        def read() -> list[str]:
            return [e for e in self.endpoints() if "/actions/" in e and "build.yml" not in e]

        put()
        s = self.gather()
        self.assertEqual(s.artifact_ok, {160: True})
        self.assertEqual(read(), bound)
        self.assertEqual(decide(s), [Promote(160, self.approvals(*approving))])
        cases = (("no binding", dict(record=False), None, []),
                 ("a stale binding", dict(snapshot=dump(c).encode() + b" "), None, []),
                 ("metadata of another upload", {}, ("artifact", "digest", "sha256:" + "6" * 64),
                  bound[:1]),
                 ("another run's attempt", {}, ("attempt", "run_number", 61), bound))
        for what, options, edit, queried in cases:
            with self.subTest(what):
                put(**options)
                if edit is not None:
                    where, field, value = edit
                    if where == "artifact":
                        w.artifacts[4160] = dict(w.artifacts[4160], **{field: value})
                    else:
                        w.attempts[run, 1] = dict(w.attempts[run, 1], **{field: value})
                s = self.gather()
                self.assertEqual((list(s.binding_errors), s.artifact_ok, s.candidates),
                                 ([160], {}, {}))
                self.assertEqual(read(), queried)
                self.assertNotIn("Promote", [kind for kind, _ in summary(decide(s))])
        # API errors prove neither expiry nor an invalid binding: gathering stops.
        for what, where in (("artifact", "artifacts/4160"),
                            ("attempt", f"runs/{run}/attempts/1")):
            with self.subTest(what):
                put()
                w.failing = {f"repos/{REPO}/actions/{where}": 500}
                with self.assertRaises(GhError):
                    self.gather()
                self.assertEqual(read(), bound[:len(bound) if what == "attempt" else 1])
                w.failing = {}

    def test_gather_keeps_each_attempt_of_each_run(self):
        # Rule 10 takes the newest terminal result by run and attempt, not the order GitHub
        # lists runs in or the order attempts ended in.
        w = self.world
        self.put_live(self.l157, 157)
        title = candidate_request(K2, "v6.8.5-pf1", "extra").title()

        def run(id: int, number: int, attempt: int, status: str, conclusion: str | None,
                ended: int) -> dict:
            return dict(id=id, run_number=number, run_attempt=attempt, display_title=title,
                        status=status, conclusion=conclusion, event="workflow_dispatch",
                        path=".github/workflows/build.yml",
                        created_at=stamp(NOW - timedelta(hours=ended + 1)),
                        updated_at=stamp(NOW - timedelta(hours=ended)))

        older = run(7011, 11, 1, "completed", "success", 1)  # ended after run 12's attempt 1
        newer = run(7012, 12, 2, "in_progress", None, 0)
        w.runs = [older, newer]
        w.attempts[7012, 1] = run(7012, 12, 1, "completed", "failure", 3)
        w.issues = [issue(8, "build-candidate-extra")]
        s = self.gather()
        self.assertEqual(sorted((r.number, r.attempt, r.status, r.conclusion) for r in s.runs),
                         [(11, 1, "completed", "success"), (12, 1, "completed", "failure"),
                          (12, 2, "in_progress", None)])
        self.assertEqual([e for e in self.endpoints() if "/attempts/" in e],
                         [f"repos/{REPO}/actions/runs/7012/attempts/1"])
        self.assertEqual(summary(decide(s)), [])
        w.runs = [dict(newer, status="completed", conclusion="success"), older]
        self.assertEqual(summary(decide(self.gather())), [("Resolve", "build-candidate-extra")])
        w.attempts[7012, 1] = dict(w.attempts[7012, 1], conclusion="success")
        w.runs = [dict(newer, status="completed", conclusion="failure"), older]
        self.assertEqual(summary(decide(self.gather())), [])

    def test_open_reports_read_back_a_series_key(self):
        # R72: decide's held-series-<a.b> carries a dot; its issue's marker is read back.
        self.put_live(self.l157, 157)
        self.world.issues = [issue(9, "held-series-6.9")]
        self.assertEqual(self.gather().open_reports, {"held-series-6.9"})

    def test_live_previous_is_read_for_a_rebuild(self):
        # live_previous is the newest live release below live, read only when live is a Qt
        # rebuild: decide reads it for rule 4's report alone.
        self.put_live(self.l157, 157, latest=False)
        self.put_live(self.l158, 158)
        s = self.gather()
        self.assertEqual((s.live.set, s.live.kind), (158, "rebuild"))
        self.assertEqual(s.live_previous, load((self.l157 / "set.json").read_text()))
        self.assertEqual(self.endpoints().count(f"repos/{REPO}/releases?per_page=100"), 2)
        self.drop_live()
        self.put_live(self.l157, 157)
        s = self.gather()
        self.assertEqual((s.live.set, s.live_previous), (157, None))
        self.assertEqual(self.endpoints().count(f"repos/{REPO}/releases?per_page=100"), 1)

    def test_live_previous_walks_back_past_rebuilds(self):
        # R79: after two Qt rebuilds (158, 159) of promoted 157, live_previous is 157, the newest
        # older live set that is no rebuild. 158, walked past, is verified as well.
        self.put_live(self.l157, 157, latest=False)
        self.put_live(self.l158, 158, latest=False)
        self.put_live(self.l159, 159)
        s = self.gather()
        self.assertEqual((s.live.set, s.live.kind), (159, "rebuild"))
        self.assertEqual(s.live_previous, load((self.l157 / "set.json").read_text()))
        listed = self.endpoints()
        for release in (1158, 1157):
            self.assertIn(f"repos/{REPO}/releases/{release}/assets?per_page=100", listed)
        # A walked-past rebuild that does not verify stops the read: live-158 serving 159's
        # set.json.
        other = (self.l159 / "set.json").read_bytes()
        self.world.assets[1158] = [[i, name, other if name == "set.json" else data]
                                   for i, name, data in self.world.assets[1158]]
        with self.assertRaises(ValueError):
            self.gather()


def fork_ci(number: int, branch: str, head: str, conclusion: str) -> dict:
    """A fork CI push run on BRANCH's HEAD, completed."""
    return dict(id=8000 + number, run_number=number, run_attempt=1, head_branch=branch,
                head_sha=head, event="push", status="completed", conclusion=conclusion)


if __name__ == "__main__":
    unittest.main()
