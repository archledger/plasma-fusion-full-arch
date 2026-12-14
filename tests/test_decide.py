# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The watch's decisions and build requests (arch_repo/decide.py).

Run from the top directory: python -m unittest discover -s tests -v (vercmp comes with pacman).
States come from tests/fixtures/state through tests/state_fixture.py.

DecideTest covers every rule (Task 11 parts 11b and 11c). Each test asserts decide's exact action
list, summarized by summary(), except where it says it asserts only its own rule's actions.
Every test that expects nothing, or no action of a kind, also shows a state that differs only in
what is tested and gets that action. BuildRequestTest also runs its titles through decide.
"""

import hashlib
import re
import unittest
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import timedelta
from functools import cache

from arch_repo.decide import (
    Branch, Build, BuildRequest, Promote, Report, Resolution, Resolve, Run, Status, WatchState,
    _approval, decide, parse_title,
)
from arch_repo.livegate import ARCH_LANE, FEDORA_LANE
from arch_repo.manifest import (
    DB_BETA, DB_CANDIDATES, PARTS, SET_NAMES, Approval, Manifest, Source, candidate_db,
    same_sources,
)
from arch_repo.promote import required, verified
from arch_repo.publish import SHA
from arch_repo.tags import TagCheck
from state_fixture import changed_manifest, load_state, manifest_of
from test_workflows import run_name

# set-157.json's sources: the fork's v6.8.4-pf1, Plasma Fusion's v0.9.1 and recipes.ref.
KWIN = "abee39ca6aa15408b5ba1de1924c5cfd2e457e11"
PF = "abace0c4493b52a0f9fd4667d9b4058dccc7fe23"
RECIPES = "9ab68237adc08a2e845ab874a3b7aa580deada5c"
OTHER = "0123456789abcdef0123456789abcdef01234567"
QT = ("qt6-5compat", "qt6-base", "qt6-declarative", "qt6-multimedia", "qt6-svg", "qt6-tools")
# Other commits: the fork's v6.8.4-pf2 (live-157-fork-update-160) and pf3, Plasma Fusion's v0.9.2
# and other recipes.
K2, K3, PF2, R2 = "b2" * 20, "e5" * 20, "c3" * 20, "d4" * 20
# Heads of other candidate branches of the fork (rules 7 and 8).
K4, K5, K6 = "f6" * 20, "a7" * 20, "98" * 20
KW, PFR = "archledger/kwin", "archledger/plasma-fusion"
ARCH, FED = ARCH_LANE, FEDORA_LANE
TIME = "%Y-%m-%dT%H:%M:%SZ"
DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
# The statuses rule 1 requires of 157 as the first set, and of the fork update 160 over live 157.
FIRST = ((KW, KWIN, ARCH), (KW, KWIN, FED), (PFR, PF, ARCH), (PFR, PF, FED), (PFR, RECIPES, ARCH))
FORK = ((KW, K2, ARCH), (KW, K2, FED))
OK = Resolution(True, [])


def request(kind="candidate", target="testing", signing="repo", kwin_tag="v6.8.5-pf1",
            kwin=KWIN, pf_tag="v0.9.1", pf=PF, recipes=RECIPES, expect=None,
            live_set=None) -> BuildRequest:
    return BuildRequest(kind, target, signing, Source("archledger/kwin", kwin, kwin_tag),
                        Source("archledger/plasma-fusion", pf, pf_tag), recipes, expect or {},
                        live_set)


CANDIDATE = request()
REBUILD = request("rebuild", "extra", kwin_tag="v6.8.4-pf1", live_set=157,
                  expect={name: "6.12.2" for name in QT})


def with_tags(r: BuildRequest, kwin_tag: str | None, pf_tag: str | None) -> BuildRequest:
    return replace(r, kwin=replace(r.kwin, tag=kwin_tag), pf=replace(r.pf, tag=pf_tag))


class BuildRequestTest(unittest.TestCase):
    def test_build_request_title(self):
        # title() is build.yml's run-name for the inputs the request is dispatched with, and
        # reads back as the same request: signing, both tags, the commits, a rebuild's live_set
        # and expect in Task 5's form, or - (R18).
        self.assertEqual(CANDIDATE.title(),
                         f"candidate testing repo kwin v6.8.5-pf1 {KWIN} pf v0.9.1 {PF} "
                         f"recipes {RECIPES} live - expect -")
        self.assertEqual(REBUILD.title(),
                         f"rebuild extra repo kwin v6.8.4-pf1 {KWIN} pf v0.9.1 {PF} "
                         f"recipes {RECIPES} live 157 expect "
                         + " ".join(f"{name}=6.12.2" for name in QT))
        legacy = request(signing="throwaway", pf_tag=None)  # a trial without pf_tag (Task 8)
        beta = request(target="kde-unstable", kwin_tag="v6.8.90-pf1", expect={"qt6-base": "1:6.13"})
        for r in (CANDIDATE, REBUILD, legacy, beta):
            with self.subTest(r.title()):
                title = run_name(r.inputs())
                self.assertEqual(title, r.title())
                self.assertEqual(parse_title(title, OTHER), r)
                # GitHub omits an unsent input whose default is "" (R26): blank renders the same.
                blank = {k: "" for k in ("pf_tag", "expect", "live_set") if k not in r.inputs()}
                self.assertEqual(run_name({**r.inputs(), **blank}), title)
        self.assertEqual(legacy.inputs().get("pf_tag"), None)
        self.assertEqual(REBUILD.inputs()["expect"],
                         " ".join(f"{name}=6.12.2" for name in QT))

        # Requests that differ in any input never read as each other's, even at the same commits:
        # a queued or recently failed run cannot stand in for another request.
        different = {
            "a rebuild of an older live set": (REBUILD, replace(REBUILD, live_set=156)),
            "another fork tag": (CANDIDATE, with_tags(CANDIDATE, "v6.8.5-pf2", "v0.9.1")),
            "a blank pf_tag": (CANDIDATE, with_tags(CANDIDATE, "v6.8.5-pf1", None)),
            "another pf_tag": (CANDIDATE, with_tags(CANDIDATE, "v6.8.5-pf1", "v0.9.2")),
            "both tags another": (CANDIDATE, with_tags(CANDIDATE, "v6.8.5-pf2", "v0.9.2")),
            "a throwaway": (CANDIDATE, replace(CANDIDATE, signing="throwaway")),
            "another target": (CANDIDATE, replace(CANDIDATE, target="extra")),
            "another recipes commit": (CANDIDATE, replace(CANDIDATE, recipes=OTHER)),
            "another kwin commit": (CANDIDATE, replace(CANDIDATE, kwin=replace(CANDIDATE.kwin,
                                                                              commit=OTHER))),
            "an expect": (CANDIDATE, replace(CANDIDATE, expect={"qt6-base": "6.12.2"})),
            "another expect": (REBUILD, replace(REBUILD, expect={**REBUILD.expect,
                                                                 "qt6-svg": "6.12.3"})),
        }
        for what, (wanted, run) in different.items():
            with self.subTest(what):
                self.assertNotEqual(run.title(), wanted.title())
                self.assertNotEqual(parse_title(run_name(run.inputs()), RECIPES), wanted)

        # Through decide (rule 9). Branch candidate/6.8.5-pf1 at KWIN is discovered as CANDIDATE.
        # Without a run it is built; a queued run of it stops it.
        s = with_branch(base(LIVE), "candidate/6.8.5-pf1", KWIN)
        self.assertEqual(builds(decide(s)), [CANDIDATE])
        self.assertEqual(builds(decide(with_run(s, CANDIDATE.title()))), [])
        # A run with other tags at the same commits is another request: failed an hour ago, or
        # queued without pf_tag, it does not stop CANDIDATE. Queued with both tags it holds the
        # database (rule 8a): CANDIDATE waits, reported, without being taken for that run.
        for tags in (("v6.8.5-pf2", "v0.9.1"), ("v6.8.5-pf1", None), ("v6.8.5-pf1", "v0.9.2")):
            other = with_tags(CANDIDATE, *tags).title()
            with self.subTest(tags=tags):
                failed = with_run(s, other, "completed", "failure", ended=HOUR)
                self.assertEqual(builds(decide(failed)), [CANDIDATE])
                queued = decide(with_run(s, other))
                if tags[1] is None:
                    self.assertEqual(builds(queued), [CANDIDATE])
                else:
                    self.assertEqual([summary(a) for a in queued], [DEFERRED])
        # The same request failed: reported within 6 hours of its end, built after.
        self.assertEqual([summary(a) for a in decide(with_run(s, CANDIDATE.title(), "completed",
                                                              "failure", ended=2 * HOUR))],
                         [reported(failed_key(CANDIDATE))])
        self.assertEqual(builds(decide(with_run(s, CANDIDATE.title(), "completed", "failure",
                                                age=8 * HOUR, ended=7 * HOUR))), [CANDIDATE])
        # A rebuild of live 157 is stopped by its own queued run, not by one for set 156.
        qt = qt_move(no_candidates(base(LIVE)))
        self.assertEqual(builds(decide(qt)), [REBUILD])
        self.assertEqual(builds(decide(with_run(qt, REBUILD.title()))), [])
        self.assertEqual(builds(decide(with_run(qt, replace(REBUILD, live_set=156).title()))),
                         [REBUILD])

    def test_run_with_default_recipes_matches_the_watchs_request(self):
        # A run dispatched without recipes_commit is titled `recipes default` and builds the
        # recipes at recipes.ref; it is compared as `recipes <recipes_ref>` (R18, rule 9).
        inputs = {k: v for k, v in CANDIDATE.inputs().items() if k != "recipes_commit"}
        title = run_name(inputs)
        self.assertEqual(title, CANDIDATE.title().replace(f"recipes {RECIPES}", "recipes default"))
        self.assertEqual(parse_title(title, RECIPES), CANDIDATE)
        self.assertEqual(parse_title(run_name({**inputs, "recipes_commit": ""}), RECIPES),
                         CANDIDATE)
        # recipes.ref has moved on since: the run built other recipes.
        self.assertNotEqual(parse_title(title, OTHER), CANDIDATE)
        # Only the recipes word is read that way; other tags still tell the run apart.
        self.assertNotEqual(parse_title(title.replace("v6.8.5-pf1", "v6.8.5-pf2"), RECIPES),
                            CANDIDATE)

        # Through decide: the watch discovers CANDIDATE (recipes_ref is RECIPES) and requests it
        # with its recipes commit; a run titled `recipes default` is the same request.
        s = with_branch(base(LIVE), "candidate/6.8.5-pf1", KWIN)
        self.assertEqual(s.recipes_ref, RECIPES)
        self.assertEqual(builds(decide(s)), [CANDIDATE])
        self.assertEqual(builds(decide(with_run(s, title))), [])
        self.assertEqual([summary(a) for a in decide(with_run(s, title, "completed", "failure",
                                                              ended=2 * HOUR))],
                         [reported(failed_key(CANDIDATE))])
        # A default run that failed long ago, and one with other tags, stop nothing.
        self.assertEqual(builds(decide(with_run(s, title, "completed", "failure", age=8 * HOUR,
                                                ended=7 * HOUR))), [CANDIDATE])
        pf2 = title.replace("v6.8.5-pf1", "v6.8.5-pf2")
        self.assertEqual(builds(decide(with_run(s, pf2, "completed", "failure", ended=HOUR))),
                         [CANDIDATE])

    def test_parse_title_reads_only_request_titles(self):
        good = REBUILD.title()
        bad = {
            "Task 6's title, without tags or live_set":
                f"candidate testing repo kwin {KWIN} pf {PF} recipes {RECIPES} expect -",
            "two spaces": good.replace(" pf ", "  pf "),
            "a trailing space": good + " ",
            "a label missing": good.replace(" live 157 ", " 157 "),
            "a label renamed": good.replace(" live ", " set "),
            "another kind": good.replace("rebuild", "release", 1),
            "a short commit": good.replace(KWIN, KWIN[:12]),
            "a branch for the recipes": good.replace(f"recipes {RECIPES}", "recipes main"),
            "a tag that is no tag name": good.replace("v6.8.4-pf1", "-v6.8.4-pf1"),
            "live_set 0": good.replace("live 157", "live 0"),
            "live_set 0157": good.replace("live 157", "live 0157"),
            "a rebuild without live_set": good.replace("live 157", "live -"),
            "a candidate with live_set": CANDIDATE.title().replace("live -", "live 157"),
            "expect unsorted": good.replace("qt6-5compat=6.12.2 qt6-base=6.12.2",
                                            "qt6-base=6.12.2 qt6-5compat=6.12.2"),
            "expect with a pkgrel": good.replace("qt6-svg=6.12.2", "qt6-svg=6.12.2-1"),
            "expect empty": good.split(" expect ")[0] + " expect ",
            "- and more after expect": CANDIDATE.title() + " qt6-base=6.12.2",
            "a word after expect -": CANDIDATE.title() + " -",
        }
        self.assertEqual(parse_title(good, OTHER), REBUILD)
        for what, title in bad.items():
            with self.subTest(what):
                self.assertNotEqual(title, good)
                with self.assertRaises(ValueError):
                    parse_title(title, RECIPES)

    def test_build_request_is_what_build_yml_accepts(self):
        bad = {
            "a rebuild without live_set": lambda: replace(REBUILD, live_set=None),
            "a candidate with live_set": lambda: replace(CANDIDATE, live_set=157),
            "live_set 0": lambda: replace(REBUILD, live_set=0),
            "live_set as text": lambda: replace(REBUILD, live_set="157"),
            "another kind": lambda: replace(CANDIDATE, kind="release"),
            "another target": lambda: replace(CANDIDATE, target="core"),
            "another signing": lambda: replace(CANDIDATE, signing="owner"),
            "another fork repository": lambda: replace(
                CANDIDATE, kwin=replace(CANDIDATE.kwin, repo="someone/kwin")),
            "another Plasma Fusion repository": lambda: replace(
                CANDIDATE, pf=replace(CANDIDATE.pf, repo="someone/plasma-fusion")),
            "a short commit": lambda: replace(CANDIDATE, recipes=RECIPES[:12]),
            "recipes default": lambda: replace(CANDIDATE, recipes="default"),
            "an empty tag": lambda: with_tags(CANDIDATE, "", "v0.9.1"),
            "a tag with a space": lambda: with_tags(CANDIDATE, "v6.8.5-pf1", "v0.9 .1"),
            "expect with a pkgrel": lambda: replace(CANDIDATE, expect={"qt6-base": "6.12.2-1"}),
            "expect with no version": lambda: replace(CANDIDATE, expect={"qt6-base": ""}),
            "expect with a bad name": lambda: replace(CANDIDATE, expect={"qt6 base": "6.12.2"}),
        }
        for what, make in bad.items():
            with self.subTest(what):
                with self.assertRaises(ValueError):
                    make()


@cache
def _loaded(name: str) -> WatchState:
    return load_state(name)


def base(name: str) -> WatchState:
    """A fresh copy of a base state, so no test can change another's."""
    return deepcopy(_loaded(name))


LIVE = "live-157-candidate-160"
NO_LIVE = "no-live-approved-157"
FORK_UPDATE = "live-157-fork-update-160"


def fork_pkgver(tag: str) -> str:
    """kwin-fusion's pkgver for a fork tag, written out here: v6.8.4-pf2 is 6.8.4.pf2."""
    m = re.fullmatch(r"v([0-9.]+)-pf([0-9]+)", tag)
    return f"{m[1]}.pf{m[2]}"


def run_url(number: int) -> str:
    """Set NUMBER's build run, as in the base states (run 20000000060 built set 160)."""
    return ("https://github.com/archledger/plasma-fusion-full-arch/actions/runs/"
            f"{19999999900 + number}")


def renumbered(m: Manifest, number: int, change: dict | None = None) -> Manifest:
    """M as set NUMBER, built from the same request."""
    return changed_manifest(m, {"set": number, "run_url": run_url(number), **(change or {})})


def retagged(m: Manifest, kwin: str, tag: str, change: dict | None = None) -> Manifest:
    """M built from the fork's TAG on commit KWIN: kwin-fusion at that tag's pkgver."""
    return changed_manifest(m, {"sources.kwin.commit": kwin, "sources.kwin.tag": tag,
                                **(change or {})}, {"kwin-fusion": fork_pkgver(tag)})


def pf_release(m: Manifest, commit: str, tag: str) -> Manifest:
    """M built from another Plasma Fusion release: the eight packages at its version."""
    return changed_manifest(m, {"sources.plasma_fusion.commit": commit,
                                "sources.plasma_fusion.tag": tag},
                            {name: tag[1:] for name in SET_NAMES if name != "kwin-fusion"})


def against_qt(m: Manifest, version: str) -> Manifest:
    """M built against Qt VERSION: its pins, what it was built against and links, its records."""
    change = {"pins.qt": version, **{f"built_against.{q}": version for q in QT},
              **{f"linked.{q}": version for q in QT if q in m.linked},
              **{f"records.{part}.qt": version for part in PARTS}}
    return changed_manifest(m, change)


def with_candidate(s: WatchState, m: Manifest, *, current: bool = False, available: bool = True,
                   resolves: bool = True) -> WatchState:
    """S with candidate M added or replaced: current in its database or not, its artifact there
    or not, resolving from its own database or not."""
    db = candidate_db(m.target)
    current_sets = {**s.current, db: m.set} if current else (
        {k: v for k, v in s.current.items() if v != m.set})
    resolution = OK if resolves else Resolution(False, ["libinput.so=10-64"])
    return replace(s, candidates={**s.candidates, m.set: m}, current=current_sets,
                   artifact_ok={**s.artifact_ok, m.set: available},
                   candidate_resolution={**s.candidate_resolution, m.set: resolution})


def no_candidates(s: WatchState) -> WatchState:
    return replace(s, candidates={}, current={}, artifact_ok={}, candidate_resolution={})


def with_status(s: WatchState, repo: str, commit: str, context: str, state: str = "success",
                description: str | None = None, age: timedelta = DAY) -> WatchState:
    """S with the newest (REPO, COMMIT, CONTEXT) status created AGE before now."""
    status = Status(state, description, None, (s.now - age).strftime(TIME))
    return replace(s, statuses={**s.statuses, (repo, commit, context): status})


def with_tag(s: WatchState, repo: str, tag: str, commit: str, ok: bool = True,
             reason: str = "checked") -> WatchState:
    return replace(s, tags={**s.tags, (repo, tag, commit): TagCheck(ok, reason)})


def with_extra(s: WatchState, versions: dict) -> WatchState:
    return replace(s, extra_versions={**s.extra_versions, **versions})


def without(mapping: dict, *keys) -> dict:
    return {k: v for k, v in mapping.items() if k not in keys}


def linking(s: WatchState, number: int, kconfig: str) -> WatchState:
    """S with candidate NUMBER linking kconfig KCONFIG, as one built in testing would."""
    return replace(s, candidates={**s.candidates, number: changed_manifest(
        s.candidates[number], {"linked.kconfig": kconfig})})


def qt_move(s: WatchState, version: str = "6.12.2") -> WatchState:
    """[extra] has Qt VERSION, and live's exact Qt pins (6.12.1) are unsatisfied."""
    return replace(with_extra(s, {q: version for q in QT}),
                   live_resolution=Resolution(False, [f"{q}=6.12.1" for q in QT]))


def as_first(s: WatchState, number: int) -> WatchState:
    """S without live: no live resolution or testing probe, and the Arch lane's set=NUMBER on the
    Plasma Fusion and recipes commits, which rule 1 needs of a first set."""
    c = s.candidates[number].sources
    for source in (c.plasma_fusion, c.recipes):
        s = with_status(s, source.repo, source.commit, ARCH, description=f"set={number}")
    return replace(s, live=None, live_resolution=None, testing_versions={})


def summary(action) -> tuple:
    """An action as the tests compare it: a Build by its request's title (the whole request), a
    Report or Resolve by its key, a Promote with its evidence."""
    if isinstance(action, Promote):
        return ("promote", action.set, tuple(action.approval))
    if isinstance(action, Build):
        return ("build", action.request.title())
    if isinstance(action, Report):
        return ("report", action.key)
    if isinstance(action, Resolve):
        return ("resolve", action.key)
    raise AssertionError(f"not an action: {action!r}")


def approval_of(s: WatchState, *keys) -> tuple[Approval, ...]:
    """The newest statuses of KEYS, as promote.sh writes them into set.json."""
    return tuple(Approval(*key, s.statuses[key].state, s.statuses[key].description,
                          s.statuses[key].target_url, s.statuses[key].created_at) for key in keys)


def promoted(s: WatchState, number: int, *keys) -> tuple:
    return ("promote", number, approval_of(s, *keys))


def candidate_request(m: Manifest, target: str = "extra") -> BuildRequest:
    sources = m.sources
    return BuildRequest("candidate", target, "repo", sources.kwin, sources.plasma_fusion,
                        sources.recipes.commit, {}, None)


def rebuild_request(live: Manifest, version: str = "6.12.2") -> BuildRequest:
    sources = live.sources
    return BuildRequest("rebuild", "extra", "repo", sources.kwin, sources.plasma_fusion,
                        sources.recipes.commit, {q: version for q in QT}, live.set)


def built(request: BuildRequest) -> tuple:
    return ("build", request.title())


def reported(key: str) -> tuple:
    return ("report", key)


def resolved(key: str) -> tuple:
    return ("resolve", key)


# The record move of the decoration (rule 7a) and the regular database's deferral (rule 8a).
MOVE = reported("record-move-decoration")
DEFERRED = reported(f"deferred-{DB_CANDIDATES}")


def failed_key(request: BuildRequest) -> str:
    """Rule 9's report key for a request whose build failed: the hash of its whole title."""
    return "build-failed-" + hashlib.sha256(request.title().encode()).hexdigest()[:16]


def snapshot() -> Manifest:
    """Set 157 as built, before promotion: live's three commits and both tags."""
    return manifest_of("set-157.json")


def holder(number: int, kdecoration: str = "6.8.5", target: str = "testing",
           change: dict | None = None) -> Manifest:
    """Set NUMBER of live's three commits and both tags, built against TARGET with kdecoration
    KDECORATION: it records and links that version (rule 7a)."""
    return renumbered(snapshot(), number, {
        "target": target, "records.decoration.kdecoration": kdecoration,
        "linked.kdecoration": kdecoration, **(change or {})})


def move_in_extra(s: WatchState, version: str = "6.8.5") -> WatchState:
    """S with kdecoration VERSION in [extra], and so in testing, which falls through to it."""
    return replace(with_extra(s, {"kdecoration": version}),
                   testing_versions={**s.testing_versions, "kdecoration": version})


def move_in_testing(s: WatchState, version: str = "6.8.5") -> WatchState:
    """S with kdecoration VERSION in testing only."""
    return replace(s, testing_versions={**s.testing_versions, "kdecoration": version})


def with_branch(s: WatchState, name: str, commit: str, green: bool = True) -> WatchState:
    return replace(s, branches=[*s.branches, Branch(name, commit, green)])


def with_run(s: WatchState, title: str, status: str = "queued", conclusion: str | None = None,
             age: timedelta = HOUR, ended: timedelta | None = None, number: int | None = None,
             attempt: int = 1) -> WatchState:
    """S with an attempt of a build.yml run titled TITLE, created AGE before now and last updated
    (completed, when it is) ENDED before now (AGE when None)."""
    number = number or max((r.number for r in s.runs), default=900) + 1
    run = Run(title, status, conclusion, (s.now - age).strftime(TIME),
              (s.now - (age if ended is None else ended)).strftime(TIME), number, attempt)
    return replace(s, runs=[*s.runs, run])


def discovered(tag: str, head: str, target: str = "testing",
               pf: Source = Source(PFR, PF, "v0.9.1")) -> BuildRequest:
    """Rule 8's request for a green candidate branch: its head, the fork tag its name gives,
    Plasma Fusion's commit and tag (live's, or pf_release without live) and recipes_ref."""
    return BuildRequest("candidate", target, "repo", Source(KW, head, tag), pf, RECIPES, {}, None)


def builds(actions) -> list[BuildRequest]:
    return [a.request for a in actions if isinstance(a, Build)]


class DecideTest(unittest.TestCase):
    def decided(self, s: WatchState) -> list[tuple]:
        """decide(S), summarized. decide must leave S as it was."""
        before = deepcopy(s)
        actions = decide(s)
        self.assertEqual(s, before, "decide changed its input")
        return [summary(action) for action in actions]

    def report(self, s: WatchState, key: str) -> Report:
        [found] = [a for a in decide(s) if isinstance(a, Report) and a.key == key]
        return found

    # --- Rules 1 and 2 without live ---

    def test_no_live_and_no_first_promote_does_nothing(self):
        s = base(NO_LIVE)
        self.assertEqual(self.decided(s), [])
        # The owner's selection alone makes the same state promote 157.
        self.assertEqual(self.decided(replace(s, first_promote=157)), [promoted(s, 157, *FIRST)])

    def test_first_promote_publishes_the_named_approved_set(self):
        s = replace(base(NO_LIVE), first_promote=157)
        self.assertEqual(self.decided(s), [promoted(s, 157, *FIRST)])
        # Exactly that evidence: Arch set=157 on all three commits and Fedora on the fork's and
        # Plasma Fusion's, as GitHub lists them.
        [promote] = decide(s)
        self.assertEqual(promote, Promote(157, [
            Approval(repo, commit, context, "success", "set=157" if context == ARCH else None,
                     None, "2026-12-12T12:00:00Z") for repo, commit, context in FIRST]))
        for other in (156, 158, 160):
            with self.subTest(first_promote=other):
                self.assertEqual(self.decided(replace(s, first_promote=other)), [])

    # --- Rule 3 ---

    def test_live_resolving_ok_does_nothing(self):
        s = base(LIVE)
        self.assertEqual(self.decided(s), [])
        held = replace(s, live_resolution=Resolution(False, ["plasma-desktop<6.8.80"]))
        self.assertEqual(self.decided(held), [reported("held-series-6.9")])

    # --- Rule 1: approval ---

    def test_approved_fork_update_promoted(self):
        s = base(FORK_UPDATE)
        self.assertEqual(self.decided(s), [promoted(s, 160, *FORK)])
        [promote] = decide(s)
        self.assertEqual(promote.approval, [
            Approval(KW, K2, ARCH, "success", "set=160", None, "2026-12-12T18:00:00Z"),
            Approval(KW, K2, FED, "success", None, None, "2026-12-12T12:00:00Z")])

    def test_promote_carries_its_approving_statuses(self):
        live = base(LIVE)
        c = live.candidates[160]
        k2, pf2 = Source(KW, K2, "v6.8.4-pf2"), Source(PFR, PF2, "v0.9.2")
        cases = {
            # A fork update with a new Plasma Fusion release: Fedora on both new commits and Arch
            # set=160 on each, the fork's included (A4). Live's recipes need nothing.
            "fork and Plasma Fusion": (pf_release(retagged(c, K2, "v6.8.4-pf2"), PF2, "v0.9.2"),
                                       (k2, pf2), ((KW, K2, ARCH), (KW, K2, FED),
                                                   (PFR, PF2, ARCH), (PFR, PF2, FED))),
            # Plasma Fusion only: Arch and Fedora on it, and Arch on the fork commit.
            "Plasma Fusion only": (pf_release(c, PF2, "v0.9.2"), (pf2,),
                                   ((KW, KWIN, ARCH), (PFR, PF2, ARCH), (PFR, PF2, FED))),
            # Recipes only: Arch on the recipes and on the fork commit.
            "recipes only": (changed_manifest(c, {"sources.recipes.commit": R2}), (),
                             ((KW, KWIN, ARCH), (PFR, R2, ARCH))),
        }
        for what, (m, tags, keys) in cases.items():
            with self.subTest(what):
                s = with_candidate(live, m, current=True)
                s = replace(s, records_table={**s.records_table,
                                              R2: s.records_table[RECIPES]})
                for tag in tags:
                    s = with_tag(s, tag.repo, tag.tag, tag.commit)
                for key in keys:
                    s = with_status(s, *key, description="set=160" if key[2] == ARCH else None)
                # Results rule 1 does not ask for stay out: the Arch lane's on a commit that is
                # live's or not the set's, and another context on the fork commit.
                s = with_status(s, PFR, RECIPES, ARCH, description="set=160", age=DAY / 2)
                s = with_status(s, KW, m.sources.kwin.commit, "ci/other", age=DAY / 2)
                self.assertEqual(self.decided(s), [promoted(s, 160, *keys)])

    def test_unchanged_pf_needs_no_new_pf_lane(self):
        s = base(FORK_UPDATE)
        # Plasma Fusion's and the recipes' commits are live's, whose tags are in place: neither
        # needs a result of its own, and live's (set=157) stay out of the evidence.
        only_the_fork = replace(s, statuses={k: v for k, v in s.statuses.items() if k[1] == K2})
        for state in (s, only_the_fork):
            self.assertEqual(self.decided(state), [promoted(state, 160, *FORK)])

    def test_missing_fedora_lane_blocks_new_kwin_source(self):
        s = base(FORK_UPDATE)
        self.assertEqual(self.decided(s), [promoted(s, 160, *FORK)])
        for what, state in {
            "no Fedora result": replace(s, statuses=without(s.statuses, (KW, K2, FED))),
            "a failed Fedora result": with_status(s, KW, K2, FED, "failure"),
            "a pending Fedora result": with_status(s, KW, K2, FED, "pending"),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), [])
        # A fork update at live's own commit counts the fork commit as new for both lanes.
        c = retagged(s.candidates[160], KWIN, "v6.8.4-pf2")
        same = with_tag(with_candidate(s, c, current=True), KW, "v6.8.4-pf2", KWIN)
        same = with_status(same, KW, KWIN, ARCH, description="set=160")
        self.assertEqual(self.decided(same), [promoted(same, 160, (KW, KWIN, ARCH),
                                                       (KW, KWIN, FED))])
        self.assertEqual(self.decided(replace(same, statuses=without(same.statuses,
                                                                     (KW, KWIN, FED)))), [])

    def test_arch_lane_for_another_set_does_not_approve(self):
        s = base(FORK_UPDATE)
        self.assertEqual(self.decided(s), [promoted(s, 160, *FORK)])
        for description in ("set=161", "set=157", "set=1600", None):
            with self.subTest(description=description):
                state = with_status(s, KW, K2, ARCH, description=description, age=DAY / 2)
                self.assertEqual(self.decided(state), [])
        # A newer failure for the same set invalidates the earlier success.
        failed = with_status(s, KW, K2, ARCH, "failure", "set=160", age=DAY / 2)
        self.assertEqual(self.decided(failed), [])

    def test_status_older_than_ninety_days_does_not_approve(self):
        s = base(FORK_UPDATE)
        for age, promotes in ((89 * DAY, True), (90 * DAY - timedelta(seconds=1), True),
                              (90 * DAY, False), (91 * DAY, False)):
            with self.subTest(age=age):
                state = with_status(s, KW, K2, ARCH, description="set=160", age=age)
                self.assertEqual(self.decided(state),
                                 [promoted(state, 160, *FORK)] if promotes
                                 else [reported("approval-expired-160")])
        # A status from the future approves nothing, and has not aged out either.
        future = with_status(s, KW, K2, ARCH, description="set=160", age=-DAY / 24)
        self.assertEqual(self.decided(future), [])

    def test_aged_out_status_is_reported(self):
        s = with_status(base(FORK_UPDATE), KW, K2, FED, age=95 * DAY)
        self.assertEqual(self.decided(s), [reported("approval-expired-160")])
        body = self.report(s, "approval-expired-160").body
        self.assertIn(f"{FED} on {KW}@{K2}", body)
        self.assertNotIn(ARCH, body)  # a day old: only Fedora needs rerunning
        # Only a result that would approve but for its age is reported, and only for a set that
        # could otherwise be promoted, with both owner tags and its artifact.
        for what, state in {
            "an old failure": with_status(s, KW, K2, FED, "failure", age=95 * DAY),
            "an unverified fork tag": with_tag(s, KW, "v6.8.4-pf2", K2, False, "not found"),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), [])
        # Rule 7 rebuilds a set whose artifact is gone; that is no approval report.
        gone = with_candidate(s, s.candidates[160], current=True, available=False)
        self.assertNotIn(reported("approval-expired-160"), self.decided(gone))
        # Live's own snapshot cannot be promoted again: its old result is not reported. The same
        # set above live is.
        snapshot = manifest_of("set-157.json")
        old = with_status(with_candidate(s, snapshot), KW, KWIN, ARCH, description="set=157",
                          age=95 * DAY)
        self.assertEqual(self.decided(old), [reported("approval-expired-160")])
        again = with_status(with_candidate(s, renumbered(snapshot, 161)), KW, KWIN, ARCH,
                            description="set=161", age=95 * DAY)
        self.assertEqual(self.decided(again),
                         [reported("approval-expired-160"), reported("approval-expired-161")])

    def test_tag_on_other_commit_or_other_key_blocks(self):
        s = base(FORK_UPDATE)
        self.assertEqual(self.decided(s), [promoted(s, 160, *FORK)])
        elsewhere = {(KW, "v6.8.4-pf2", OTHER): TagCheck(True, "on another commit")}
        for what, state in {
            "the fork's tag on another commit": with_tag(
                s, KW, "v6.8.4-pf2", K2, False,
                f"tag v6.8.4-pf2 points at {OTHER}, not the tested commit {K2}"),
            "the fork's tag verified only on another commit": replace(
                s, tags=without(s.tags, (KW, "v6.8.4-pf2", K2)) | elsewhere),
            "Plasma Fusion's tag signed by another key": with_tag(
                s, PFR, "v0.9.1", PF, False, "tag v0.9.1 is not signed by F35053398E3C"),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), [])

    def test_lane_passed_candidate_without_owner_tag_is_not_promoted(self):
        s = base(FORK_UPDATE)
        self.assertEqual(self.decided(s), [promoted(s, 160, *FORK)])
        c = s.candidates[160]
        legacy = changed_manifest(c, {"sources.plasma_fusion.tag": None})
        for what, state in {
            "the fork's tag not made yet": replace(s, tags=without(s.tags,
                                                                   (KW, "v6.8.4-pf2", K2))),
            "the fork's tag not found": with_tag(s, KW, "v6.8.4-pf2", K2, False,
                                                 "tag v6.8.4-pf2 not found"),
            "no Plasma Fusion tag": with_candidate(s, legacy, current=True),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), [])

    def test_equal_fork_version_is_approved_only_under_live_tag(self):
        # Rules 2 and 2a refuse another tag at live's fork version again, so rule 1's own refusal
        # shows only where rule 7 asks for approval: its verdict is checked directly.
        s = base(FORK_UPDATE)
        for tag, approved in (("v6.8.04-pf1", False), ("v6.8.4-pf1", True)):
            with self.subTest(tag):
                c = retagged(s.candidates[160], K2, tag)
                state = with_tag(with_candidate(s, c, current=True), KW, tag, K2)
                verdict = _approval(state, c)
                self.assertEqual(verdict.approval is not None, approved)
                if approved:
                    self.assertEqual(tuple(verdict.approval), approval_of(state, *FORK))

    # --- Rule 2: promotion ---

    def test_approved_set_no_longer_current_is_promoted_from_its_artifact(self):
        s = base(FORK_UPDATE)
        # A newer set of the same request replaced 160 in the database, and is not approved:
        # the fork's Arch result names 160.
        newer = with_candidate(s, renumbered(s.candidates[160], 161), current=True)
        self.assertEqual(newer.current, {"plasma-fusion-full-candidates": 161})
        self.assertEqual(self.decided(newer), [promoted(newer, 160, *FORK)])

    def test_candidate_linking_newer_kf_waits_while_extra_is_behind(self):
        s = linking(base(FORK_UPDATE), 160, "6.33.0")
        self.assertEqual(self.decided(s), [])
        self.assertEqual(self.decided(with_extra(s, {"kconfig": "6.33.0"})),
                         [promoted(s, 160, *FORK)])

    def test_candidate_promoted_once_extra_has_what_it_links(self):
        s = linking(base(FORK_UPDATE), 160, "6.33.0")
        for version in ("6.33.0", "6.33.0-2"):
            with self.subTest(version):
                self.assertEqual(self.decided(with_extra(s, {"kconfig": version})),
                                 [promoted(s, 160, *FORK)])

    def test_fork_update_waits_until_extra_reaches_its_plasma(self):
        f = base(FORK_UPDATE)
        c = retagged(f.candidates[160], K2, "v6.8.5-pf1",
                     {"pins.plasma": "6.8.5", "built_against.plasma-workspace": "6.8.5"})
        s = with_tag(with_candidate(f, c, current=True), KW, "v6.8.5-pf1", K2)
        self.assertEqual(self.decided(s), [])
        self.assertEqual(self.decided(with_extra(s, {"plasma-workspace": None})), [])
        for version in ("6.8.5", "6.8.5-2", "6.8.6"):
            with self.subTest(version):
                self.assertEqual(self.decided(with_extra(s, {"plasma-workspace": version})),
                                 [promoted(s, 160, *FORK)])

    def test_same_source_set_promoted_after_its_arch_lane(self):
        # Live's three commits and both tags, built against the Qt [extra] moved to: only the
        # fork commit's Arch result for this set is needed (A4), whatever else the lanes posted.
        s = qt_move(base(LIVE))
        c = against_qt(s.candidates[160], "6.12.2")
        s = with_status(with_candidate(s, c, current=True), KW, KWIN, ARCH, description="set=160")
        for key in ((PFR, PF, ARCH), (PFR, RECIPES, ARCH)):
            s = with_status(s, *key, description="set=160")
        s = with_status(s, KW, KWIN, FED, age=DAY / 2)
        self.assertEqual(self.decided(s), [promoted(s, 160, (KW, KWIN, ARCH))])
        # Before that result, the lane has not passed: the Qt move rebuilds live instead.
        waiting = with_status(s, KW, KWIN, ARCH, description="set=157", age=DAY * 7 / 4)
        self.assertEqual(self.decided(waiting), [built(rebuild_request(s.live))])

    def test_one_promotion_for_the_newest_fork(self):
        s = base(FORK_UPDATE)
        pf3 = retagged(renumbered(s.candidates[160], 158), K3, "v6.8.4-pf3")
        s = with_tag(with_candidate(s, pf3), KW, "v6.8.4-pf3", K3)
        s = with_status(with_status(s, KW, K3, ARCH, description="set=158"), KW, K3, FED)
        k3 = ((KW, K3, ARCH), (KW, K3, FED))
        # Two approved fork updates: the newer fork, whatever its set number, and only one.
        self.assertEqual(self.decided(s), [promoted(s, 158, *k3)])
        # At the same fork version, the higher set number.
        tie = with_tag(with_candidate(s, retagged(pf3, K3, "v6.8.4-pf2")), KW, "v6.8.4-pf2", K3)
        self.assertEqual(self.decided(tie), [promoted(tie, 160, *FORK)])

    def test_refused_promotion_is_not_proposed_again(self):
        # R65: an open promote-refused-<set> report, which the promote job opens when promote.sh
        # refuses that set, keeps rule 2 from proposing it again. Nothing is promoted then, so
        # rules 4 to 6 act (R61), and another eligible set may be promoted.
        s = qt_move(base(LIVE))
        c = against_qt(s.candidates[160], "6.12.2")
        s = with_status(with_candidate(s, c, current=True), KW, KWIN, ARCH, description="set=160")
        self.assertEqual(self.decided(s), [promoted(s, 160, (KW, KWIN, ARCH))])
        refused = replace(s, open_reports={"promote-refused-160"})
        self.assertEqual(self.decided(refused), [built(rebuild_request(s.live))])
        # Only that set's key counts. Rule 10 resolves the report of a set that is not there to
        # promote (R66); a key that is not the watch's is left alone.
        for other, resolves in (("promote-refused-161", True), ("promote-refused-16", True),
                                ("promote-refused160", False)):
            with self.subTest(other):
                self.assertEqual(self.decided(replace(s, open_reports={other})),
                                 [promoted(s, 160, (KW, KWIN, ARCH))]
                                 + ([resolved(other)] if resolves else []))

    def test_refused_promotion_leaves_another_set_to_promote(self):
        # R65: of two approved fork updates rule 2 takes the newer fork (158, pf3); with its
        # promotion refused, the other (160, pf2) is promoted.
        s = base(FORK_UPDATE)
        pf3 = retagged(renumbered(s.candidates[160], 158), K3, "v6.8.4-pf3")
        s = with_tag(with_candidate(s, pf3), KW, "v6.8.4-pf3", K3)
        s = with_status(with_status(s, KW, K3, ARCH, description="set=158"), KW, K3, FED)
        self.assertEqual(self.decided(s), [promoted(s, 158, (KW, K3, ARCH), (KW, K3, FED))])
        refused = replace(s, open_reports={"promote-refused-158"})
        self.assertEqual(self.decided(refused), [promoted(s, 160, *FORK)])

    def test_promotion_needs_every_rule_2_check(self):
        # Each state breaks one condition of rule 2 for the approved fork update 160. Rules 7 to
        # 10 may act on some of them, so only the Promote is asserted.
        s = base(FORK_UPDATE)
        self.assertEqual(self.decided(s), [promoted(s, 160, *FORK)])
        c = s.candidates[160]

        def candidate(change=None, pkgver=None, tag=None):
            m = changed_manifest(c, change, pkgver)
            state = with_candidate(s, m, current=True)
            return with_tag(state, KW, m.sources.kwin.tag, K2) if tag else state

        no_tesseract = without(c.linked, "tesseract")
        unshared = candidate({"linked": no_tesseract})
        cases = {
            "its artifact gone": with_candidate(s, c, current=True, available=False),
            "not resolving from its own database": with_candidate(s, c, current=True,
                                                                  resolves=False),
            "no resolution of its own": replace(s, candidate_resolution={}),
            "no records table": replace(s, records_table={}),
            "no records table at its own recipes commit": with_status(
                candidate({"sources.recipes.commit": R2}), PFR, R2, ARCH, description="set=160"),
            "a Qt module absent from [extra]": with_extra(s, {"qt6-tools": None}),
            "an exact row's package not asked of [extra]": replace(
                s, extra_versions=without(s.extra_versions, "kdecoration")),
            "an ignore row's package absent from [extra]": with_extra(s, {"ki18n": None}),
            "plasma-workspace absent from [extra]": with_extra(s, {"plasma-workspace": None}),
            "a stale exact record": candidate({"records.decoration.kdecoration": "6.8.5"}),
            "a linked package [extra] lacks": with_extra(s, {"wayland": None}),
            "a linked package [extra] has moved past": with_extra(s, {"wayland": "1.27.0"}),
            "live not resolved": replace(s, live_resolution=None),
            "a name live alone needs not asked of [extra]": replace(
                unshared, extra_versions=without(s.extra_versions, "tesseract")),
            "live's records table missing": replace(
                with_status(candidate({"sources.recipes.commit": R2}), PFR, R2, ARCH,
                            description="set=160"),
                records_table={R2: s.records_table[RECIPES]}),
            "built against kde-unstable": candidate({"target": "kde-unstable"}),
            "a throwaway": candidate({"signing": "throwaway"}),
            "a binding error": replace(s, binding_errors={160: "artifact-160.json is not signed"}),
            "a fork downgrade": candidate({"sources.kwin.tag": "v6.8.3-pf1"},
                                          {"kwin-fusion": "6.8.3.pf1"}, tag=True),
            "live's fork version under another tag": candidate(
                {"sources.kwin.tag": "v6.8.04-pf1"}, {"kwin-fusion": "6.8.04.pf1"}, tag=True),
            "kwin-fusion not at its tag's version": candidate(pkgver={"kwin-fusion": "6.8.4.pf3"}),
            "not above live": with_status(with_candidate(
                replace(s, candidates={}), renumbered(c, 157), current=True),
                KW, K2, ARCH, description="set=157"),
        }
        for what, state in cases.items():
            with self.subTest(what):
                self.assertNotIn("promote", {a[0] for a in self.decided(state)})
        # A held conflict [extra] was not asked for leaves only live's move unknown, which rule 2
        # does not read (R60): incomplete data blocks only its own rule.
        unknown = replace(s, extra_versions=without(s.extra_versions, "plasma-nm"))
        self.assertEqual(self.decided(unknown), [promoted(s, 160, *FORK)])
        # Nothing to promote it for: live's sources and fork, live resolving, no stale record.
        # With live unsatisfied there is a reason, and rule 6 waits for the promotion (R61).
        same = with_status(base(LIVE), KW, KWIN, ARCH, description="set=160")
        self.assertEqual(self.decided(same), [])
        moved = replace(same, live_resolution=Resolution(False, ["libinput.so=10-64"]))
        self.assertEqual(self.decided(moved), [promoted(same, 160, (KW, KWIN, ARCH))])
        # So are live records stale in [extra] that 160 records afresh (rule 7a acts as well).
        record = changed_manifest(same.candidates[160], {
            "records.decoration.kdecoration": "6.8.5", "linked.kdecoration": "6.8.5"})
        refreshed = with_extra(with_candidate(same, record, current=True), {"kdecoration": "6.8.5"})
        self.assertIn(promoted(same, 160, (KW, KWIN, ARCH)), self.decided(refreshed))
        # Confirmed absence of a package only live needs is data, not a veto; so is its presence.
        for state in (with_extra(unshared, {"tesseract": None}), unshared):
            self.assertEqual(self.decided(state), [promoted(s, 160, *FORK)])

    def test_derived_held_conflict_is_no_reason_to_promote(self):
        # R60: A2's derived conflicts only classify live's move (rule 5). 160 has live's commits,
        # fork and tags, and is approved; live resolves as resolve.sh sees it and its records are
        # current. [extra]'s plasma-nm reaching the bound is then no reason, as in
        # promote.eligibility, which would refuse the promotion.
        s = with_extra(with_status(base(LIVE), KW, KWIN, ARCH, description="set=160"),
                       {"plasma-nm": "6.8.80"})
        self.assertEqual(self.decided(s), [reported("held-series-6.9")])
        # resolve.sh reporting live unsatisfied is a reason: 160 is promoted, and rule 5 waits
        # for it (R61).
        bound = replace(s, live_resolution=Resolution(False, ["plasma-desktop<6.8.80"]))
        self.assertEqual(self.decided(bound), [promoted(bound, 160, (KW, KWIN, ARCH))])

    def test_decide_and_promote_derive_one_approval(self):
        # Rule 1's evidence comes from Task 10's own functions (promote.required, verified), so
        # the watch's proposal and promote.sh's check cannot differ.
        s = base(FORK_UPDATE)
        c, live = s.candidates[160], s.live
        expected = [verified(key, description, asdict(s.statuses[key]), s.now)
                    for key, description in required(c, live, fork_update=True).items()]
        [promote] = decide(s)
        self.assertEqual(promote.approval, expected)

    # --- Rule 2a ---

    def test_extra_moved_past_the_candidate_builds_against_extra(self):
        s = with_extra(linking(base(FORK_UPDATE), 160, "6.33.0"), {"kconfig": "6.34.0"})
        c = s.candidates[160]
        relink = [built(candidate_request(c)), reported("relink-160")]
        self.assertEqual(self.decided(s), relink)
        [build, report] = decide(s)
        r = build.request
        self.assertEqual((r.kind, r.target, r.signing, r.live_set, r.expect, r.recipes),
                         ("candidate", "extra", "repo", None, {}, RECIPES))
        self.assertEqual((r.kwin, r.pf), (c.sources.kwin, c.sources.plasma_fusion))
        self.assertIn("kconfig", report.body)
        self.assertIn("6.33.0", report.body)
        self.assertIn("6.34.0", report.body)
        # The relinked set, current and awaiting its lane, is the same request: no second Build.
        n = renumbered(c, 161, {"target": "extra", "linked.kconfig": "6.34.0"})
        self.assertEqual(self.decided(with_candidate(s, n, current=True)), [])
        self.assertEqual(self.decided(with_candidate(s, n)), relink)

    def test_only_a_qualifying_set_suppresses_relink(self):
        live = base(LIVE)
        c160 = changed_manifest(live.candidates[160], {"linked.kconfig": "6.33.0"})
        s = with_extra(with_candidate(live, c160, current=True), {"kconfig": "6.34.0"})
        relink = [built(candidate_request(c160)), reported("relink-160")]
        self.assertEqual(self.decided(s), relink)
        m150 = renumbered(c160, 150, {"linked.kconfig": "6.34.0"})
        m158 = renumbered(c160, 158, {"linked.kconfig": "6.34.0"})
        snapshot = manifest_of("set-157.json")  # live's own, linking 6.32.0
        for what, state in {
            "replaced testing set 150": with_candidate(s, m150),
            "150 approved": with_status(with_candidate(s, m150), KW, KWIN, ARCH,
                                        description="set=150"),
            "live's own matching snapshot at 157": with_candidate(s, snapshot),
            "replaced, unapproved 158": with_candidate(s, m158),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), relink)

        # For a fork update, approved noncurrent 158 passes rule 2: it suppresses both, and
        # rule 2 promotes it. Unapproved, it suppresses nothing.
        f = base(FORK_UPDATE)
        f160 = changed_manifest(f.candidates[160], {"linked.kconfig": "6.33.0"})
        f158 = renumbered(f160, 158, {"linked.kconfig": "6.34.0"})
        fs = with_extra(with_candidate(with_candidate(f, f160, current=True), f158),
                        {"kconfig": "6.34.0"})
        approved = with_status(fs, KW, K2, ARCH, description="set=158")
        self.assertEqual(self.decided(approved), [promoted(approved, 158, *FORK)])
        relink160 = [built(candidate_request(f160)), reported("relink-160")]
        self.assertEqual(self.decided(fs), relink160)

        # Approved 160 is not relinked while matching 161 is current, pending approval, with or
        # without live and the owner's selection, and nothing is promoted.
        f161 = renumbered(f160, 161, {"linked.kconfig": "6.34.0"})
        g = with_extra(with_candidate(with_candidate(f, f160), f161, current=True),
                       {"kconfig": "6.34.0"})
        self.assertEqual(self.decided(g), [])
        first = as_first(g, 160)
        for selected in (None, 160, 161):
            with self.subTest(first_promote=selected):
                self.assertEqual(self.decided(replace(first, first_promote=selected)), [])
        # 161 failing to resolve, or with a stale exact record, brings both relink actions back.
        broken = with_candidate(g, f161, current=True, resolves=False)
        stale = with_candidate(g, changed_manifest(f161, {"records.decoration.kdecoration":
                                                          "6.8.5"}), current=True)
        for what, state in {"broken": broken, "stale": stale,
                            "broken, without live": as_first(broken, 160)}.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), relink160)

    def test_relinked_set_without_a_reason_suppresses_the_relink(self):
        # Important 1, R64: approved 160 has live's three commits and tags, live resolves and its
        # records are current, and [extra] has moved past the kconfig 160 links. 160 is relinked
        # (rule 2a). The relinked 161, current and awaiting its lane, has no reason to promote
        # either, and still suppresses the relink: rule 2a's check needs no reason.
        live = base(LIVE)
        c = changed_manifest(live.candidates[160], {"linked.kconfig": "6.33.0"})
        s = with_status(with_extra(with_candidate(live, c, current=True), {"kconfig": "6.34.0"}),
                        KW, KWIN, ARCH, description="set=160")
        self.assertEqual(self.decided(s), [built(candidate_request(c)), reported("relink-160")])
        relinked = renumbered(c, 161, {"target": "extra", "linked.kconfig": "6.34.0"})
        covered = with_candidate(s, relinked, current=True)
        self.assertEqual(self.decided(covered), [])
        # Without a reason the relink waits for nothing of live's: an unknown live resolution
        # does not keep 161 from covering it.
        self.assertEqual(self.decided(replace(covered, live_resolution=None)), [])

    def test_relink_only_for_a_set_that_can_still_be_promoted(self):
        s = with_extra(linking(base(FORK_UPDATE), 160, "6.33.0"), {"kconfig": "6.34.0"})
        c = s.candidates[160]
        relink = [built(candidate_request(c)), reported("relink-160")]
        unapproved = with_status(s, KW, K2, ARCH, description="set=161")
        # Current or approved is enough.
        for what, state in {"approved and current": s,
                            "approved, not current": replace(s, current={}),
                            "current, not approved": unapproved}.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), relink)
        downgrade = retagged(c, K2, "v6.8.3-pf1")
        for what, state in {
            "neither": replace(unapproved, current={}),
            "its artifact gone": with_candidate(s, c, current=True, available=False),
            "a fork downgrade": with_tag(with_candidate(s, downgrade, current=True), KW,
                                         "v6.8.3-pf1", K2),
            "built against kde-unstable": with_candidate(
                s, changed_manifest(c, {"target": "kde-unstable"}), current=True),
            "a binding error": replace(s, binding_errors={160: "no artifact-160.json"}),
        }.items():
            with self.subTest(what):
                # Rule 7 may rebuild some of these: only the relink report is asserted.
                self.assertNotIn(reported("relink-160"), self.decided(state))

    def test_relink_suppressed_only_by_the_same_request(self):
        s = with_extra(linking(base(FORK_UPDATE), 160, "6.33.0"), {"kconfig": "6.34.0"})
        c = s.candidates[160]
        n = renumbered(c, 161, {"target": "extra", "linked.kconfig": "6.34.0"})
        self.assertEqual(self.decided(with_candidate(s, n, current=True)), [])
        relink = [built(candidate_request(c)), reported("relink-160")]
        tagged = with_tag(s, KW, "v6.8.4-pf3", K2)
        for what, (state, m) in {
            "other recipes": (replace(s, records_table={**s.records_table,
                                                        R2: s.records_table[RECIPES]}),
                              changed_manifest(n, {"sources.recipes.commit": R2})),
            "another fork commit": (with_tag(s, KW, "v6.8.4-pf2", K3), retagged(n, K3,
                                                                                "v6.8.4-pf2")),
            "another fork tag": (tagged, retagged(n, K2, "v6.8.4-pf3")),
            "another Plasma Fusion tag": (with_tag(s, PFR, "v0.9.2", PF),
                                          pf_release(n, PF, "v0.9.2")),
            "below what it links": (s, changed_manifest(n, {"linked.kconfig": "6.35.0"})),
            "not above live": (s, renumbered(n, 156)),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(with_candidate(state, m, current=True)), relink)
        for what, state in {
            "its artifact gone": with_candidate(s, n, current=True, available=False),
            "not resolving": with_candidate(s, n, current=True, resolves=False),
            # R76: a set whose promotion promote.sh refused covers nothing (as R67).
            "its promotion refused": replace(with_candidate(s, n, current=True),
                                             open_reports={"promote-refused-161"}),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), relink)

    def test_no_relink_across_a_plasma_series(self):
        # R62: no Build from a fork of another series than [extra]'s Plasma (X.Y of kwin-fusion's
        # pkgver against X.Y of plasma-workspace). [extra] has moved to Plasma 6.9, past the
        # libplasma 6.8.4 that 160 (fork 6.8.4.pf2) links: rule 5's report only.
        f = base(FORK_UPDATE)
        series = replace(with_extra(f, {"plasma-workspace": "6.9.0", "libplasma": "6.9.0"}),
                         live_resolution=Resolution(False, ["libplasma<6.8.80"]))
        held = reported("held-series-6.9")
        self.assertEqual(self.decided(series), [held])
        relink = [built(candidate_request(f.candidates[160])), reported("relink-160"), held]
        for version in ("6.8.5", "6.8.5-2", "1:6.8.5"):
            with self.subTest(version):
                self.assertEqual(self.decided(with_extra(series, {"plasma-workspace": version})),
                                 relink)
        self.assertEqual(self.decided(with_extra(series, {"plasma-workspace": None})), [held])
        # A fork of the new series relinks against it, and not against the old.
        c = retagged(f.candidates[160], K2, "v6.9.0-pf1")
        new = with_tag(with_candidate(series, c, current=True), KW, "v6.9.0-pf1", K2)
        self.assertEqual(self.decided(new),
                         [built(candidate_request(c)), reported("relink-160"), held])
        self.assertEqual(self.decided(with_extra(new, {"plasma-workspace": "6.8.5"})), [held])

    # --- Rules 4 to 6 ---

    def test_promotion_holds_back_the_series_report(self):
        # R61: rule 5 acts only when nothing is promoted in the same decision.
        s = replace(base(FORK_UPDATE),
                    live_resolution=Resolution(False, ["plasma-desktop<6.8.80"]))
        self.assertEqual(self.decided(s), [promoted(s, 160, *FORK)])
        unapproved = with_status(s, KW, K2, ARCH, description="set=161")
        self.assertEqual(self.decided(unapproved), [reported("held-series-6.9")])

    def test_promotion_holds_back_an_other_move_build(self):
        # R61: rule 6 acts only when nothing is promoted in the same decision.
        s = replace(base(FORK_UPDATE), live_resolution=Resolution(False, ["libinput.so=10-64"]))
        self.assertEqual(self.decided(s), [promoted(s, 160, *FORK)])
        unapproved = with_status(s, KW, K2, ARCH, description="set=161")
        self.assertEqual(self.decided(unapproved),
                         [built(candidate_request(s.live)), reported("other-move")])

    def test_no_live_build_across_a_plasma_series(self):
        # R62 for rules 4 and 6: probes read apart can show a Qt or other move while [extra]'s
        # Plasma is already another series than live's fork. Neither builds then.
        s = no_candidates(base(LIVE))
        other = replace(s, live_resolution=Resolution(False, ["libinput.so=10-64"]))
        for what, state, acted in (
                ("qt", qt_move(s), [built(rebuild_request(s.live))]),
                ("other", other, [built(candidate_request(s.live)), reported("other-move")])):
            with self.subTest(what):
                self.assertEqual(self.decided(state), acted)
                for version in ("6.9.0", "6.7.5", None):
                    self.assertEqual(
                        self.decided(with_extra(state, {"plasma-workspace": version})), [])

    def test_qt_move_rebuilds_live_without_lane(self):
        s = qt_move(no_candidates(base(LIVE)))
        live = s.live
        self.assertEqual(self.decided(s), [built(rebuild_request(live))])
        [build] = decide(s)
        r = build.request
        self.assertEqual((r.kind, r.target, r.signing, r.live_set, r.recipes),
                         ("rebuild", "extra", "repo", 157, RECIPES))
        # Live's signed tags with live's commits, and exactly live's Qt modules at [extra]'s
        # upstream versions (A3).
        self.assertEqual((r.kwin, r.pf), (Source(KW, KWIN, "v6.8.4-pf1"),
                                          Source(PFR, PF, "v0.9.1")))
        self.assertEqual(r.expect, {q: "6.12.2" for q in live.pins["qt_modules"]})
        self.assertEqual(self.decided(qt_move(no_candidates(base(LIVE)), "6.12.2-3")),
                         [built(rebuild_request(live))])

    def test_qt_rebuild_needs_live_tags_on_live_commits(self):
        s = qt_move(no_candidates(base(LIVE)))
        self.assertEqual(self.decided(s), [built(rebuild_request(s.live))])
        moved = f"tag v6.8.4-pf1 points at {OTHER}, not the tested commit {KWIN}"
        signer = "tag v0.9.1 is not signed by F35053398E3C80FE20891B82C10B8492BD7F30C6"
        for what, (state, reason) in {
            "the fork's tag moved": (with_tag(s, KW, "v6.8.4-pf1", KWIN, False, moved), moved),
            "Plasma Fusion's tag signed by another key": (
                with_tag(s, PFR, "v0.9.1", PF, False, signer), signer),
            "the fork's tag not checked on live's commit": (replace(
                s, tags=without(s.tags, (KW, "v6.8.4-pf1", KWIN))), "v6.8.4-pf1"),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), [reported("rebuild-tag")])
                self.assertIn(reason, self.report(state, "rebuild-tag").body)

    def test_qt_move_promotes_matching_lane_passed_candidate(self):
        s = qt_move(base(LIVE))
        c = against_qt(s.candidates[160], "6.12.2")
        s = with_status(with_candidate(s, c, current=True), KW, KWIN, ARCH, description="set=160")
        self.assertEqual(self.decided(s), [promoted(s, 160, (KW, KWIN, ARCH))])
        # Without the lane's result, rule 4 rebuilds live instead.
        waiting = with_status(s, KW, KWIN, ARCH, description="set=157", age=DAY * 7 / 4)
        self.assertEqual(self.decided(waiting), [built(rebuild_request(s.live))])

    def test_qt_move_promotion_needs_extra_to_have_what_it_links(self):
        s = qt_move(base(LIVE))
        c = against_qt(changed_manifest(s.candidates[160], {"linked.kconfig": "6.33.0"}),
                       "6.12.2")
        s = with_status(with_candidate(s, c, current=True), KW, KWIN, ARCH, description="set=160")
        self.assertEqual(self.decided(s), [built(rebuild_request(s.live))])
        self.assertEqual(self.decided(with_extra(s, {"kconfig": "6.33.0"})),
                         [promoted(s, 160, (KW, KWIN, ARCH))])

    def test_qt_rebuild_needs_complete_data_and_a_moved_pin(self):
        s = qt_move(no_candidates(base(LIVE)))
        self.assertEqual(self.decided(s), [built(rebuild_request(s.live))])
        for what, state in {
            "a Qt module absent from [extra]": with_extra(s, {"qt6-svg": None}),
            "a Qt module not asked of [extra]": replace(
                s, extra_versions=without(s.extra_versions, "qt6-svg")),
            "live's records table missing": replace(s, records_table={}),
            "an exact row's package not asked of [extra]": replace(
                s, extra_versions=without(s.extra_versions, "kdecoration")),
            # check-rebuild.sh refuses a rebuild that moves no Qt pin.
            "[extra] at live's own Qt": replace(s, extra_versions=base(LIVE).extra_versions),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), [])

    def test_qt_rebuild_reports_a_record_it_refreshes(self):
        # Rule 7a may also act on a stale live record: only rule 4's actions are asserted.
        s = qt_move(no_candidates(base(LIVE)))
        stale = with_extra(s, {"kdecoration": "6.8.5"})
        actions = self.decided(stale)
        self.assertIn(built(rebuild_request(s.live)), actions)
        self.assertIn(reported("record-refreshed-by-qt-rebuild"), actions)
        body = self.report(stale, "record-refreshed-by-qt-rebuild").body
        for word in ("decoration", "kdecoration", "6.8.4", "6.8.5"):
            self.assertIn(word, body)
        self.assertNotIn(reported("record-refreshed-by-qt-rebuild"), self.decided(s))
        # No rebuild, no refresh: a tag that fails reports that instead.
        bad = with_tag(stale, KW, "v6.8.4-pf1", KWIN, False, "not signed")
        self.assertIn(reported("rebuild-tag"), self.decided(bad))
        self.assertNotIn(reported("record-refreshed-by-qt-rebuild"), self.decided(bad))

    def test_record_refreshed_by_a_rebuild_is_reported_until_its_lane(self):
        # Live is a Qt rebuild (158) of 157 whose decoration record moved; the Arch lane has not
        # passed on it. Rule 10 resolves the report: only its presence is asserted here.
        old = base(LIVE)
        rebuilt = renumbered(old.live, 158, {
            "kind": "rebuild", "built_from": "tag", "target": "extra", "approval": [],
            "records.decoration.kdecoration": "6.8.5", "linked.kdecoration": "6.8.5"})
        s = replace(no_candidates(old), live=rebuilt, live_previous=old.live,
                    extra_versions={**old.extra_versions, "kdecoration": "6.8.5"},
                    testing_versions={**old.testing_versions, "kdecoration": "6.8.5"})
        key = reported("record-refreshed-by-qt-rebuild")
        self.assertEqual(self.decided(s), [key])
        self.assertIn("decoration", self.report(s, key[1]).body)
        failed = with_status(s, KW, KWIN, ARCH, "failure", "set=158", age=DAY / 2)
        self.assertEqual(self.decided(failed), [key])
        for what, state in {
            "the lane passed on it": with_status(s, KW, KWIN, ARCH, description="set=158"),
            "live a promoted candidate": replace(s, live=replace(rebuilt, kind="candidate",
                                                                 built_from="commit")),
            "the record unchanged": replace(s, live_previous=replace(
                old.live, records=rebuilt.records)),
            "no older live set": replace(s, live_previous=None),
        }.items():
            with self.subTest(what):
                self.assertNotIn(key, self.decided(state))

    def test_series_move_is_held_until_an_approved_release(self):
        s = no_candidates(base(LIVE))
        held = replace(s, live_resolution=Resolution(
            False, ["kdecoration<6.8.80", "plasma-workspace<6.8.80"]))
        self.assertEqual(self.decided(held), [reported("held-series-6.9")])
        body = self.report(held, "held-series-6.9").body
        self.assertIn("kdecoration<6.8.80", body)
        self.assertIn("plasma-workspace<6.8.80", body)
        # The same state with a move of another kind builds.
        other = replace(s, live_resolution=Resolution(False, ["libinput.so=10-64"]))
        self.assertEqual(self.decided(other), [built(candidate_request(s.live)),
                                               reported("other-move")])

    def test_held_package_bound_or_conflict_is_a_series_move(self):
        s = no_candidates(base(LIVE))
        series = [reported("held-series-6.9")]
        bound = replace(s, live_resolution=Resolution(False, ["plasma-desktop<6.8.80"]))
        self.assertEqual(self.decided(bound), series)
        # pacman's print mode skips conflict checks, so live still resolves (A1). decide derives
        # the conflict from [extra]'s version, with the member's own epoch (A2).
        for name, version, conflict in (("plasma-nm", "6.8.80", "plasma-nm>=6.8.80"),
                                        ("plasma-nm", "6.9.0", "plasma-nm>=6.8.80"),
                                        ("bluedevil", "1:6.8.80", "bluedevil>=1:6.8.80"),
                                        ("bluedevil", "1:6.9.0-1", "bluedevil>=1:6.8.80")):
            with self.subTest(name=name, version=version):
                state = with_extra(s, {name: version})
                self.assertEqual(self.decided(state), series)
                self.assertIn(conflict, self.report(state, "held-series-6.9").body)
        # Below the bound, absent from [extra] (NAME -), or past it only without its epoch.
        for name, version in (("plasma-nm", "6.8.79"), ("plasma-nm", None),
                              ("bluedevil", "6.9.0"), ("bluedevil", "1:6.8.5")):
            with self.subTest(name=name, version=version):
                self.assertEqual(self.decided(with_extra(s, {name: version})), [])
        # A held conflict [extra] was not asked for leaves live's move unknown: nothing is done.
        unknown = replace(bound, extra_versions=without(bound.extra_versions, "plasma-nm"))
        self.assertEqual(self.decided(unknown), [])

    def test_soname_move_goes_through_the_lane(self):
        s = replace(no_candidates(base(LIVE)),
                    live_resolution=Resolution(False, ["libinput.so=10-64"]))
        live = s.live
        moved = [built(candidate_request(live)), reported("other-move")]
        self.assertEqual(self.decided(s), moved)
        build, report = decide(s)
        r = build.request
        self.assertEqual((r.kind, r.target, r.signing, r.live_set, r.expect),
                         ("candidate", "extra", "repo", None, {}))
        self.assertEqual((r.kwin, r.pf, r.recipes),
                         (live.sources.kwin, live.sources.plasma_fusion, RECIPES))
        self.assertIn("libinput.so=10-64", report.body)
        # With a Qt pin among them it is still no Qt move; alone, the Qt pins rebuild.
        mixed = replace(qt_move(s), live_resolution=Resolution(
            False, ["libinput.so=10-64", "qt6-base=6.12.1"]))
        self.assertEqual(self.decided(mixed), moved)
        self.assertEqual(self.decided(qt_move(s)), [built(rebuild_request(live))])

    def test_other_move_build_is_covered_by_its_set(self):
        # R63: rule 6's request is covered like rule 7's and 8's: a verified repository-key set
        # of live's three commits and both tags, its artifact there, above live, current or
        # approved and resolving. The other move stays reported; the Build is not repeated.
        s = replace(no_candidates(base(LIVE)),
                    live_resolution=Resolution(False, ["libinput.so=10-64"]))
        moved = [built(candidate_request(s.live)), reported("other-move")]
        self.assertEqual(self.decided(s), moved)
        n = renumbered(snapshot(), 161, {"target": "extra"})
        covered = with_candidate(s, n, current=True)
        self.assertEqual(self.decided(covered), [reported("other-move")])
        approved = with_status(with_candidate(s, n), KW, KWIN, ARCH, description="set=161")
        self.assertEqual(self.decided(approved), [promoted(approved, 161, (KW, KWIN, ARCH))])
        for what, (state, more) in {
            "its artifact gone": (with_candidate(s, n, current=True, available=False), []),
            "not resolving": (with_candidate(s, n, current=True, resolves=False), []),
            "not above live": (with_candidate(s, renumbered(n, 156), current=True), []),
            "neither current nor approved": (with_candidate(s, n), []),
            "other fork tags": (with_candidate(s, retagged(n, KWIN, "v6.8.4-pf2"),
                                               current=True), []),
            "a binding error": (replace(covered, binding_errors={161: "no artifact-161.json"}),
                                [reported("binding-161")]),
            "its promotion refused (R67)": (replace(covered,
                                                    open_reports={"promote-refused-161"}), []),
            "no records table": (replace(covered, records_table={}), []),
            "a linked package not asked of [extra]": (replace(covered, extra_versions=without(
                covered.extra_versions, "wayland")), []),
            "a Qt module absent from [extra]": (with_extra(covered, {"qt6-tools": None}), []),
            # Built against [extra] itself, it may not wait for [extra] (rules 7 and 8 let only
            # a testing or beta set wait).
            "behind [extra]": (with_candidate(s, changed_manifest(
                n, {"linked.kconfig": "6.33.0"}), current=True), []),
            "its Plasma ahead of [extra]": (with_candidate(s, changed_manifest(
                n, {"pins.plasma": "6.8.5"}), current=True), []),
            # Built in testing and only waiting for [extra], it cannot go live now: rule 6 takes
            # no waiting exception (R69).
            "a testing set behind [extra]": (with_candidate(s, changed_manifest(
                n, {"target": "testing", "linked.kconfig": "6.33.0"}), current=True), []),
            "a record ahead of [extra]": (with_candidate(s, changed_manifest(
                n, {"records.decoration.kdecoration": "6.8.5"}), current=True), []),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), moved + more)

    # --- Rule 7a: record moves ---

    def test_plasma_bugfix_needs_no_new_kwin(self):
        # Plasma 6.8.5 reaches [extra] within the series: live still resolves, and testing falls
        # through to [extra]. One Build of live's three commits and both tags against [extra]
        # (R6), no rebuild and no Build of another fork commit.
        s = no_candidates(base(LIVE))
        self.assertEqual(self.decided(s), [])
        bugfix = move_in_extra(with_extra(s, {name: "6.8.5" for name in (
            "plasma-workspace", "libplasma", "plasma-activities")}))
        self.assertEqual(self.decided(bugfix), [built(candidate_request(s.live)), MOVE])
        [build] = [a for a in decide(bugfix) if isinstance(a, Build)]
        r = build.request
        self.assertEqual((r.kind, r.target, r.signing, r.live_set, r.expect),
                         ("candidate", "extra", "repo", None, {}))
        self.assertEqual((r.kwin, r.pf, r.recipes),
                         (s.live.sources.kwin, s.live.sources.plasma_fusion, RECIPES))
        body = self.report(bugfix, "record-move-decoration").body
        self.assertIn("decoration was built against kdecoration 6.8.4; Arch has 6.8.5; the "
                      "rebuild is held until its Arch lane passes", body)
        self.assertIn("#305", body)

    def test_record_move_in_testing_builds_candidate_ahead(self):
        s = move_in_testing(no_candidates(base(LIVE)))
        ahead = [built(candidate_request(s.live, "testing")), MOVE]
        self.assertEqual(self.decided(s), ahead)
        # Built: current, above live, its artifact there. It holds the move while it waits for
        # its lane (rule 2a keeps it from live until [extra] has kdecoration 6.8.5).
        h = holder(161)
        self.assertEqual(self.decided(with_candidate(s, h, current=True)), [MOVE])
        self.assertEqual(self.decided(with_candidate(s, h, current=True, available=False)), ahead)
        # A current set of live's sources built before the move records 6.8.4: it holds nothing.
        before = with_candidate(s, holder(161, "6.8.4"), current=True)
        self.assertEqual(self.decided(before), ahead)

    def test_expired_record_move_candidate_does_not_suppress_its_rebuild(self):
        s = move_in_extra(no_candidates(base(LIVE)))
        rebuild = [built(candidate_request(s.live)), MOVE]
        self.assertEqual(self.decided(s), rebuild)
        h = holder(161, target="extra")
        self.assertEqual(self.decided(with_candidate(s, h, current=True)), [MOVE])
        self.assertEqual(self.decided(with_candidate(s, h, current=True, available=False)),
                         rebuild)

    def test_replaced_unapproved_record_move_candidate_does_not_suppress_its_rebuild(self):
        live = no_candidates(base(LIVE))
        for target, s in (("extra", move_in_extra(live)), ("testing", move_in_testing(live))):
            with self.subTest(target):
                h = holder(161, target=target)
                # A newer set (165, not among these) replaced 161 in the database.
                replaced = replace(with_candidate(s, h), current={DB_CANDIDATES: 165})
                self.assertEqual(self.decided(replaced),
                                 [built(candidate_request(s.live, target)), MOVE])
                self.assertEqual(self.decided(with_candidate(s, h, current=True)), [MOVE])
                # Approved, it holds noncurrent: in [extra] rule 2 promotes it; in testing it
                # waits for [extra] (no report: its lane has passed).
                approved = with_status(replaced, KW, KWIN, ARCH, description="set=161")
                self.assertEqual(self.decided(approved),
                                 [promoted(approved, 161, (KW, KWIN, ARCH))]
                                 if target == "extra" else [])

    def test_record_move_candidate_below_live_does_not_hold(self):
        # 1. Live 157 (kdecoration 6.8.4, Qt 6.12.1). 160, live's three commits, was built in
        # testing (kdecoration 6.8.5, Qt 6.12.2) and passed its lane. [extra] gets Qt 6.12.2
        # first: a Qt move. 160 is not promoted (kdecoration behind in [extra]); rule 4 rebuilds
        # live, and 160, above live, holds the testing-only record move.
        old = base(LIVE)
        c = against_qt(holder(160), "6.12.2")
        s = with_status(with_candidate(qt_move(no_candidates(old)), c, current=True),
                        KW, KWIN, ARCH, description="set=160")
        s = move_in_testing(s)
        self.assertEqual(self.decided(s), [built(rebuild_request(old.live))])
        # 2. Live is that rebuild, 161 (kdecoration 6.8.4, Qt 6.12.2), and kdecoration 6.8.5
        # reaches [extra]. 160 still records it, but is below 161: it holds nothing.
        rebuilt = against_qt(renumbered(snapshot(), 161, {
            "kind": "rebuild", "built_from": "tag", "target": "extra"}), "6.12.2")
        later = move_in_extra(replace(s, live=rebuilt, live_previous=old.live,
                                      live_resolution=OK))
        self.assertEqual(self.decided(later), [built(candidate_request(rebuilt)), MOVE])
        # 3. The same set numbered 162, above live, holds it: no Build, the move waits for its
        # lane (set=160 does not approve 162).
        above = with_candidate(no_candidates(later), renumbered(c, 162), current=True)
        self.assertEqual(self.decided(above), [MOVE])

    def test_record_move_candidate_with_link_gaps_does_not_hold_in_extra(self):
        # 160, live's three commits, current and above live, was built in testing: it records
        # kdecoration 6.8.5 and links kconfig 6.33.0.
        c = holder(160, change={"linked.kconfig": "6.33.0"})
        s = with_candidate(no_candidates(base(LIVE)), c, current=True)
        # Testing only: it holds the move, whatever it links.
        self.assertEqual(self.decided(move_in_testing(s)), [MOVE])
        # In [extra], with kconfig 6.32.0 there: it does not hold; rule 2a lets it wait.
        moved = move_in_extra(s)
        self.assertEqual(self.decided(moved), [built(candidate_request(s.live)), MOVE])
        # [extra] at kconfig 6.33.0: it holds.
        self.assertEqual(self.decided(with_extra(moved, {"kconfig": "6.33.0"})), [MOVE])
        # [extra] past it (6.34.0): rule 2a's relink and rule 7a's record move are one request.
        past = with_extra(moved, {"kconfig": "6.34.0"})
        self.assertEqual(self.decided(past),
                         [built(candidate_request(s.live)), reported("relink-160"), MOVE])

    def test_record_move_candidate_held_until_its_arch_lane(self):
        s = move_in_extra(no_candidates(base(LIVE)))
        s = replace(with_candidate(s, holder(161, target="extra"), current=True),
                    open_reports={"record-move-decoration"})
        # No full-profile/arch result for 161: no Promote, and the report stays (not resolved).
        self.assertEqual(self.decided(s), [MOVE])
        for description in ("set=157", "set=162"):
            with self.subTest(description):
                state = with_status(s, KW, KWIN, ARCH, description=description, age=HOUR)
                self.assertEqual(self.decided(state), [MOVE])
        failed = with_status(s, KW, KWIN, ARCH, "failure", "set=161", age=HOUR)
        self.assertEqual(self.decided(failed), [MOVE])

    def test_record_move_candidate_not_promoted_before_extra_moves(self):
        s = move_in_testing(no_candidates(base(LIVE)))
        s = with_status(with_candidate(s, holder(161), current=True), KW, KWIN, ARCH,
                        description="set=161")
        self.assertEqual(self.decided(s), [])
        moved = move_in_extra(s)
        self.assertEqual(self.decided(moved), [promoted(moved, 161, (KW, KWIN, ARCH))])

    def test_record_move_candidate_promoted_after_lane_once_extra_matches(self):
        # Built ahead in testing; [extra] now has kdecoration 6.8.5 and the lane passed with
        # set=161 on the fork commit.
        s = move_in_extra(no_candidates(base(LIVE)))
        s = replace(with_candidate(s, holder(161), current=True),
                    open_reports={"record-move-decoration"})
        approved = with_status(s, KW, KWIN, ARCH, description="set=161")
        self.assertEqual(self.decided(approved), [promoted(approved, 161, (KW, KWIN, ARCH)),
                                                  resolved("record-move-decoration")])
        self.assertEqual(self.decided(s), [MOVE])

    def test_ignored_and_pinned_records_trigger_nothing(self):
        # kio and ki18n are recorded by quicklook and copytext as ignore rows; qt is pinned.
        s = no_candidates(base(LIVE))
        kf = {"kio": "6.33.0", "ki18n": "6.33.0"}
        moved = replace(with_extra(s, kf), testing_versions={**s.testing_versions, **kf})
        self.assertEqual(self.decided(moved), [])
        # A Qt move is rule 4's rebuild, and no record move.
        self.assertEqual(self.decided(qt_move(moved)), [built(rebuild_request(s.live))])
        # The exact row's package moving is one.
        self.assertEqual(self.decided(move_in_extra(moved)),
                         [built(candidate_request(s.live)), MOVE])

    def test_kf_move_needs_no_style_rebuild(self):
        s = no_candidates(base(LIVE))
        moved = replace(with_extra(s, {"kconfig": "6.33.0"}),
                        testing_versions={**s.testing_versions, "kconfig": "6.33.0"})
        self.assertEqual(self.decided(moved), [])
        # Were the style's kf row exact, as before #301, the same move would rebuild it.
        rows = [replace(row, mode="exact") if (row.part, row.key) == ("style", "kf") else row
                for row in s.records_table[RECIPES]]
        exact = replace(moved, records_table={RECIPES: rows})
        self.assertEqual(self.decided(exact), [built(candidate_request(s.live)),
                                               reported("record-move-style")])
        # The style has had no exact row since #301, so its report has only the general text.
        body = self.report(exact, "record-move-style").body
        self.assertIn("docs/parts/gate.md", body)
        self.assertNotIn("#301", body)

    def test_unbound_record_move_does_not_hold(self):
        s = move_in_testing(no_candidates(base(LIVE)))
        bound = with_candidate(s, holder(161), current=True)
        self.assertEqual(self.decided(bound), [MOVE])
        unbound = replace(bound, binding_errors={161: "artifact-161.json is not signed"})
        self.assertEqual(self.decided(unbound), [reported("binding-161"),
                                                 built(candidate_request(s.live, "testing")),
                                                 MOVE])
        # A verified replacement holds it.
        replaced = with_candidate(unbound, holder(162), current=True)
        self.assertEqual(self.decided(replaced), [reported("binding-161"), MOVE])

    def test_record_move_waits_for_a_series_move_and_a_refused_holder(self):
        # R62: no record move is built across a Plasma series (rule 5 holds it instead).
        s = no_candidates(base(LIVE))
        series = replace(move_in_extra(with_extra(s, {"plasma-workspace": "6.9.0"}), "6.9.0"),
                         live_resolution=Resolution(False, ["kdecoration<6.8.80"]))
        self.assertEqual(self.decided(series), [reported("held-series-6.9")])
        self.assertEqual(self.decided(with_extra(series, {"plasma-workspace": "6.8.5"})),
                         [reported("held-series-6.9"), built(candidate_request(s.live)), MOVE])
        # A holder whose promotion promote.sh refused (R65) can reach live by no rule while
        # the report is open, so it holds nothing.
        held = with_candidate(move_in_testing(s), holder(161), current=True)
        self.assertEqual(self.decided(held), [MOVE])
        self.assertEqual(self.decided(replace(held, open_reports={"promote-refused-161"})),
                         [built(candidate_request(s.live, "testing")), MOVE])

    def test_record_move_holder_must_resolve(self):
        # R80: a holder must resolve against [extra]: ok in the [extra] branch; ok or only
        # waiting for [extra] (R78) in the testing branch. A missing resolution is not ok. 161,
        # live's three commits, current and approved, records the move.
        def resolving(s: WatchState, *unsatisfied: str) -> WatchState:
            return replace(s, candidate_resolution={161: Resolution(not unsatisfied,
                                                                    list(unsatisfied))})

        def held(s: WatchState, m: Manifest) -> WatchState:
            return with_status(with_candidate(s, m, current=True), KW, KWIN, ARCH,
                               description="set=161")

        live = no_candidates(base(LIVE))
        extra = held(move_in_extra(live), holder(161, target="extra"))
        self.assertEqual(self.decided(extra), [promoted(extra, 161, (KW, KWIN, ARCH))])
        testing = held(move_in_testing(live), holder(161))
        self.assertEqual(self.decided(testing), [])
        for target, s in (("extra", extra), ("testing", testing)):
            rebuild = [built(candidate_request(live.live, target)), MOVE]
            for what, state in {
                "a genuine failure": resolving(s, "libinput.so=10-64"),
                "no resolution": replace(s, candidate_resolution={}),
            }.items():
                with self.subTest(target=target, what=what):
                    self.assertEqual(self.decided(state), rebuild)
        # Only in testing may a holder fail to resolve while it waits for [extra]'s Qt.
        waits = [f"{q}=6.12.2" for q in QT]
        ahead = held(move_in_testing(live), against_qt(holder(161), "6.12.2"))
        self.assertEqual(self.decided(resolving(ahead, *waits)), [])
        # In [extra] such a wait does not hold, even where no link gap shows it (qt6-tools is a
        # Qt module it pins but does not link).
        tools = resolving(extra, "qt6-tools=6.12.2")
        self.assertEqual(self.decided(tools), [built(candidate_request(live.live)), MOVE])

    def test_qt_rebuild_that_also_refreshes_a_record_is_reported(self):
        # The rebuild, built against [extra], refreshes the stale record without its lane (R15):
        # rule 7a builds nothing more for it.
        s = qt_move(no_candidates(base(LIVE)))
        self.assertEqual(self.decided(s), [built(rebuild_request(s.live))])
        stale = move_in_extra(s)
        self.assertEqual(self.decided(stale), [built(rebuild_request(s.live)),
                                               reported("record-refreshed-by-qt-rebuild")])
        # Without the rebuild (a tag fails), rule 7a builds the record move through the lane.
        bad = with_tag(stale, KW, "v6.8.4-pf1", KWIN, False, "not signed by the owner")
        self.assertEqual(self.decided(bad), [reported("rebuild-tag"),
                                             built(candidate_request(s.live)), MOVE])

    def test_record_refreshed_report_stays_until_the_lane_passes(self):
        # Live is a Qt rebuild (158) whose decoration record differs from 157's; live resolves.
        old = base(LIVE)
        rebuilt = renumbered(old.live, 158, {
            "kind": "rebuild", "built_from": "tag", "target": "extra", "approval": [],
            "records.decoration.kdecoration": "6.8.5", "linked.kdecoration": "6.8.5"})
        s = replace(move_in_extra(no_candidates(old)), live=rebuilt, live_previous=old.live,
                    open_reports={"record-refreshed-by-qt-rebuild"})
        key = "record-refreshed-by-qt-rebuild"
        self.assertEqual(self.decided(s), [reported(key)])
        failed = with_status(s, KW, KWIN, ARCH, "failure", "set=158", age=HOUR)
        self.assertEqual(self.decided(failed), [reported(key)])
        passed = with_status(s, KW, KWIN, ARCH, description="set=158", age=HOUR)
        self.assertEqual(self.decided(passed), [resolved(key)])
        # Without live's records table the report can be neither confirmed nor cleared.
        self.assertEqual(self.decided(replace(passed, records_table={})), [])

    def test_new_series_release_promoted_when_approved_and_installable(self):
        # [extra] moved to Plasma 6.9: live 157 is held (rule 5). 160, the fork's v6.9.0-pf1 on a
        # new commit, was built against 6.9 and passed both lanes; the owner tagged it.
        old = base(LIVE)
        plasma = ("plasma-workspace", "kdecoration", "libplasma", "plasma-activities")
        s = replace(with_extra(no_candidates(old), {name: "6.9.0" for name in plasma}),
                    live_resolution=Resolution(False, ["kdecoration<6.8.80",
                                                       "plasma-workspace<6.8.80"]),
                    testing_versions={**old.testing_versions, "kdecoration": "6.9.0"})
        self.assertEqual(self.decided(s), [reported("held-series-6.9")])
        change = {"target": "extra", "pins.plasma": "6.9.0", "pins.bounds": ["6.9.0", "6.9.80"],
                  "records.decoration.kdecoration": "6.9.0",
                  **{f"built_against.{name}": "6.9.0" for name in plasma},
                  **{f"linked.{name}": "6.9.0" for name in plasma if name in old.live.linked}}
        c = retagged(renumbered(snapshot(), 160), K2, "v6.9.0-pf1", change)
        new = with_tag(with_candidate(s, c, current=True), KW, "v6.9.0-pf1", K2)
        approved = with_status(with_status(new, KW, K2, ARCH, description="set=160"), KW, K2, FED)
        approved = replace(approved, open_reports={"held-series-6.9"})
        self.assertEqual(self.decided(approved),
                         [promoted(approved, 160, (KW, K2, ARCH), (KW, K2, FED)),
                          resolved("held-series-6.9")])
        # Not approved, or not installable: users stay held. An approved set that does not
        # resolve from its own database is rebuilt for its lane again (rule 7).
        unapproved = replace(approved, statuses=without(approved.statuses, (KW, K2, FED)))
        self.assertEqual(self.decided(unapproved), [reported("held-series-6.9")])
        broken = with_candidate(approved, c, current=True, resolves=False)
        self.assertEqual(self.decided(broken), [reported("held-series-6.9"),
                                                built(candidate_request(c)),
                                                reported("relane-160")])

    # --- Rule 7: qualification, recovery and bindings ---

    def test_candidates_are_requested_from_commits(self):
        live = no_candidates(base(LIVE))
        f = base(FORK_UPDATE)
        cases = {
            "discovery": (with_branch(live, "candidate/6.8.5-pf1", K3),
                          Source(KW, K3, "v6.8.5-pf1")),
            "record move": (move_in_extra(live), live.live.sources.kwin),
            "other move": (replace(live, live_resolution=Resolution(False, ["libinput.so=1-64"])),
                           live.live.sources.kwin),
            "relane": (with_candidate(f, f.candidates[160], current=True, available=False),
                       Source(KW, K2, "v6.8.4-pf2")),
        }
        for what, (state, kwin) in cases.items():
            with self.subTest(what):
                [r] = builds(decide(state))
                self.assertEqual((r.kind, r.signing, r.kwin, r.pf, r.recipes),
                                 ("candidate", "repo", kwin, Source(PFR, PF, "v0.9.1"), RECIPES))
                for commit in (r.kwin.commit, r.pf.commit, r.recipes):
                    self.assertIsNotNone(SHA.fullmatch(commit))
        # The discovered branch's tag is derived from its name: no such tag was checked.
        self.assertNotIn((KW, "v6.8.5-pf1", K3), cases["discovery"][0].tags)

    def test_approved_set_older_than_live_is_rebuilt_as_candidate(self):
        f = base(FORK_UPDATE)
        self.assertEqual(self.decided(f), [promoted(f, 160, *FORK)])
        # The same approved fork update, numbered at or below live (a Qt rebuild of live was
        # published after it was built): rule 2 cannot promote it, so a fresh set is requested.
        for number in (156, 157):
            with self.subTest(number):
                c = renumbered(f.candidates[160], number)
                s = with_status(with_candidate(no_candidates(f), c, current=True), KW, K2, ARCH,
                                description=f"set={number}")
                self.assertEqual(self.decided(s), [built(candidate_request(c)),
                                                   reported(f"relane-{number}")])
                self.assertIn(candidate_request(c).title(),
                              self.report(s, f"relane-{number}").body)
                # Not approved, it is not rebuilt; nor while its artifact is not known to be
                # there (an inconclusive read proves nothing).
                unapproved = with_status(s, KW, K2, ARCH, description="set=160")
                self.assertEqual(self.decided(unapproved), [])
                self.assertEqual(self.decided(replace(s, artifact_ok={})), [])
        # Above live, an approved set that fails to resolve from its database is rebuilt too.
        broken = with_candidate(f, f.candidates[160], current=True, resolves=False)
        self.assertEqual(self.decided(broken), [built(candidate_request(f.candidates[160])),
                                                reported("relane-160")])

    def test_approved_set_with_an_expired_artifact_is_rebuilt(self):
        f = base(FORK_UPDATE)
        c = f.candidates[160]
        gone = with_candidate(f, c, current=True, available=False)
        self.assertEqual(self.decided(gone), [built(candidate_request(c)), reported("relane-160")])
        # The new set of that request, current and awaiting its lane, covers it.
        n = renumbered(c, 161, {"target": "extra"})
        self.assertEqual(self.decided(with_candidate(gone, n, current=True)), [])
        # Unapproved, replaced or failing, it covers nothing.
        for what, state in {
            "replaced": with_candidate(gone, n),
            "not resolving": with_candidate(gone, n, current=True, resolves=False),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), [built(candidate_request(c)),
                                                       reported("relane-160")])
        # No fork of another series than [extra]'s Plasma is rebuilt (R62): Plasma 6.9 in
        # [extra] holds live instead.
        series = replace(with_extra(gone, {"plasma-workspace": "6.9.0"}),
                         live_resolution=Resolution(False, ["plasma-workspace<6.8.80"]))
        self.assertEqual(self.decided(series), [reported("held-series-6.9")])

    def test_expired_set_is_rebuilt_after_its_statuses_aged_out(self):
        f = base(FORK_UPDATE)
        c = f.candidates[160]
        old = with_status(with_status(f, KW, K2, ARCH, description="set=160", age=91 * DAY),
                          KW, K2, FED, age=91 * DAY)
        gone = with_candidate(old, c, current=True, available=False)
        relane = [built(candidate_request(c)), reported("relane-160")]
        self.assertEqual(self.decided(gone), relane)
        self.assertEqual(self.decided(replace(gone, statuses={})), relane)
        # Both owner tags are needed on C's commits.
        for what, state in {
            "the fork's tag fails": with_tag(gone, KW, "v6.8.4-pf2", K2, False, "not found"),
            "Plasma Fusion's tag unchecked": replace(gone, tags=without(gone.tags,
                                                                        (PFR, "v0.9.1", PF))),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), [])

    def test_live_and_older_sources_are_never_relaned(self):
        s = no_candidates(base(LIVE))
        for available in (True, False):
            with self.subTest(available=available):
                state = with_candidate(s, snapshot(), available=available)
                self.assertEqual(self.decided(state), [])
        # An approved set of an older fork than live's, expired or below live.
        older = retagged(renumbered(snapshot(), 160), K3, "v6.8.3-pf1")
        approved = with_status(with_status(with_tag(s, KW, "v6.8.3-pf1", K3), KW, K3, ARCH,
                                           description="set=160"), KW, K3, FED)
        for what, state in {"expired": with_candidate(approved, older, available=False),
                            "below live": with_candidate(approved, renumbered(older, 156))}.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), [])
        # Other recipes alone are no reason; other commits need a newer Plasma Fusion.
        recipes = changed_manifest(renumbered(snapshot(), 160), {"sources.recipes.commit": R2})
        self.assertEqual(self.decided(with_candidate(s, recipes, available=False)), [])
        pf = pf_release(renumbered(snapshot(), 160), PF2, "v0.9.2")
        pf_state = with_tag(with_candidate(s, pf, available=False), PFR, "v0.9.2", PF2)
        self.assertEqual(self.decided(pf_state), [built(candidate_request(pf)),
                                                  reported("relane-160")])
        # A newer fork in the older one's place is rebuilt.
        newer = retagged(renumbered(snapshot(), 160), K3, "v6.8.4-pf3")
        state = with_tag(with_candidate(s, newer, available=False), KW, "v6.8.4-pf3", K3)
        self.assertEqual(self.decided(state), [built(candidate_request(newer)),
                                               reported("relane-160")])
        # A newer Plasma Fusion does not make an older fork, or live's fork under another tag,
        # worth a build: neither can be promoted.
        for tag in ("v6.8.3-pf1", "v6.8.04-pf1"):
            with self.subTest(tag):
                m = pf_release(retagged(renumbered(snapshot(), 160), K3, tag), PF2, "v0.9.2")
                state = with_tag(with_tag(with_candidate(s, m, available=False), KW, tag, K3),
                                 PFR, "v0.9.2", PF2)
                self.assertEqual(self.decided(state), [])
        # Nor a Plasma beta set: rule 2 never promotes one (kde-unstable).
        beta = changed_manifest(newer, {"target": "kde-unstable"})
        state = with_tag(with_candidate(s, beta, available=False), KW, "v6.8.4-pf3", K3)
        self.assertEqual(self.decided(state), [])

    def test_newer_fork_below_live_at_live_commits_is_rebuilt(self):
        # Rule 7's last case: live is pf1-161; pf2-160 is at live's three commits with both
        # owner tags, below live and out of its database, and the fork commit's newest Arch
        # result (set=161) no longer approves it. The lane cannot retest it: a Build, never a
        # promotion.
        live = renumbered(snapshot(), 161, {"target": "extra"})
        pf2 = retagged(renumbered(snapshot(), 160), KWIN, "v6.8.4-pf2")
        s = with_tag(replace(no_candidates(base(LIVE)), live=live), KW, "v6.8.4-pf2", KWIN)
        s = with_status(replace(with_candidate(s, pf2), current={DB_CANDIDATES: 161}),
                        KW, KWIN, ARCH, description="set=161")
        relane = [built(candidate_request(pf2)), reported("relane-160")]
        self.assertEqual(self.decided(s), relane)
        # It needs no approval: without the Fedora result it is still rebuilt.
        no_fedora = replace(s, statuses=without(s.statuses, (KW, KWIN, FED)))
        self.assertEqual(self.decided(no_fedora), relane)
        for what, state in {
            "current in its database": with_candidate(s, pf2, current=True),
            "its fork tag failing": with_tag(s, KW, "v6.8.4-pf2", KWIN, False, "not found"),
            "the newest Arch result still its own": with_status(no_fedora, KW, KWIN, ARCH,
                                                                description="set=160"),
            "at other commits": with_tag(with_candidate(no_candidates(s), retagged(
                pf2, K2, "v6.8.4-pf2")), KW, "v6.8.4-pf2", K2),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), [])

    def test_fork_update_at_live_commits_waits_for_a_record_move(self):
        # Rule 4's Qt rebuild refreshes live's stale record, so rule 7a proposes nothing; a fork
        # update at live's three commits still waits for the refreshed live (rule 7), reported
        # as deferred. One at other commits does not wait.
        s = qt_move(no_candidates(base(LIVE)))
        rebuild = built(rebuild_request(s.live))
        pf2 = retagged(renumbered(snapshot(), 160), KWIN, "v6.8.4-pf2")
        here = with_tag(with_candidate(s, pf2, available=False), KW, "v6.8.4-pf2", KWIN)
        self.assertEqual(self.decided(here), [rebuild, built(candidate_request(pf2)),
                                              reported("relane-160")])
        moving = move_in_extra(here)
        refreshed = reported("record-refreshed-by-qt-rebuild")
        self.assertEqual(self.decided(moving), [rebuild, refreshed, reported("relane-160"),
                                                DEFERRED])
        self.assertIn("record move is pending",
                      self.report(moving, f"deferred-{DB_CANDIDATES}").body)
        elsewhere = with_tag(with_candidate(move_in_extra(s), retagged(pf2, K2, "v6.8.4-pf2"),
                                            available=False), KW, "v6.8.4-pf2", K2)
        self.assertEqual(self.decided(elsewhere), [
            rebuild, refreshed, built(candidate_request(retagged(pf2, K2, "v6.8.4-pf2"))),
            reported("relane-160")])
        # Discovery alike.
        for head, waits in ((KWIN, True), (K3, False)):
            with self.subTest(head=head):
                state = with_branch(move_in_extra(s), "candidate/6.8.4-pf3", head)
                self.assertEqual(self.decided(state), [rebuild, refreshed] + (
                    [DEFERRED] if waits else [built(discovered("v6.8.4-pf3", head))]))

    def test_no_build_that_a_promotion_makes_a_downgrade(self):
        # Rule 8a: with pf3 (158) promoted, no candidate of an older fork, or of its version
        # under another tag, is built in the same decision. Without the promotion each is.
        f = base(FORK_UPDATE)
        pf3 = retagged(renumbered(f.candidates[160], 158), K3, "v6.8.4-pf3")
        s = with_tag(with_candidate(f, pf3), KW, "v6.8.4-pf3", K3)
        s = with_status(with_status(s, KW, K3, ARCH, description="set=158"), KW, K3, FED)
        promote = promoted(s, 158, (KW, K3, ARCH), (KW, K3, FED))
        self.assertEqual(self.decided(s), [promote])
        older = retagged(renumbered(f.candidates[160], 159), K4, "v6.8.4-pf2")
        for what, (change, built_without) in {
            "a green branch of pf2": (lambda x: with_branch(x, "candidate/6.8.4-pf2", K4),
                                      [built(discovered("v6.8.4-pf2", K4))]),
            "pf3's version under another tag": (
                lambda x: with_branch(x, "candidate/6.8.04-pf3", K4),
                [built(discovered("v6.8.04-pf3", K4))]),
            "a relink of pf2": (lambda x: linking(x, 160, "6.31.0"),
                                [built(candidate_request(f.candidates[160])),
                                 reported("relink-160")]),
            "a recovery of pf2": (
                lambda x: with_tag(with_candidate(x, older, available=False), KW,
                                   "v6.8.4-pf2", K4),
                [built(candidate_request(older)), reported("relane-159")]),
            "live's record move": (move_in_testing,
                                   [built(candidate_request(f.live, "testing")), MOVE]),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(change(s)), [promote])
                none = with_status(with_status(change(s), KW, K3, ARCH, description="set=161"),
                                   KW, K2, ARCH, description="set=161")
                self.assertEqual(self.decided(none), built_without)

    def test_relane_ignores_an_unbound_successor(self):
        f = base(FORK_UPDATE)
        c = f.candidates[160]
        newer = renumbered(c, 161, {"target": "extra"})
        s = replace(with_candidate(with_candidate(f, c, available=False), newer, current=True),
                    binding_errors={161: "artifact-161.json does not match set-161.json"})
        expected = [reported("binding-161"), built(candidate_request(c)), reported("relane-160")]
        self.assertEqual(self.decided(s), expected)
        # A green matching branch is the same request: still one Build, against [extra].
        green = with_branch(s, "candidate/6.8.4-pf2", K2)
        self.assertEqual(self.decided(green), expected)
        # A queued request stops redispatch; so does a verified replacement covering it.
        queued = with_run(green, candidate_request(c).title())
        self.assertEqual(self.decided(queued), [reported("binding-161"), reported("relane-160")])
        covered = with_candidate(green, renumbered(c, 162, {"target": "extra"}), current=True)
        self.assertEqual(self.decided(covered), [reported("binding-161")])

    def test_untestable_replacement_does_not_suppress_relane(self):
        f = base(FORK_UPDATE)
        for commit in (K2, KWIN):
            with self.subTest(commit=commit):
                self.untestable_replacement(f, commit)

    def untestable_replacement(self, f: WatchState, commit: str):
        # Live 157. Newer fork set 158 (v6.8.4-pf2 on COMMIT) is verified with both owner tags,
        # its upload expired; so has an older match, 150. Matching 160 has its upload but is
        # replaced (set 165 is current) and unapproved: the fork's lane last ran on 158.
        m = retagged(f.candidates[160], commit, "v6.8.4-pf2")
        m158, m150 = renumbered(m, 158), renumbered(m, 150)
        s = with_tag(no_candidates(f), KW, "v6.8.4-pf2", commit)
        s = with_candidate(with_candidate(s, m158, available=False), m150, available=False)
        s = replace(with_candidate(s, m), current={DB_CANDIDATES: 165})
        s = with_status(with_status(s, KW, commit, ARCH, description="set=158"), KW, commit, FED)
        s = with_branch(s, "candidate/6.8.4-pf2", commit)
        relane = [built(candidate_request(m158)), reported("relane-158")]
        self.assertEqual(self.decided(s), relane)
        # Without the expired sets, discovery alone requests one build.
        alone = replace(s, candidates={160: m}, artifact_ok={160: True})
        self.assertEqual(self.decided(alone), [built(discovered("v6.8.4-pf2", commit))])
        # 160 current awaiting approval, or approved and noncurrent, covers it if otherwise
        # eligible, also while it is only behind [extra] (built in testing).
        current = with_candidate(s, m, current=True)
        lane = with_status(s, KW, commit, ARCH, description="set=160")
        behind = linking(current, 160, "6.33.0")
        approved_behind = linking(lane, 160, "6.33.0")
        for what, state in {"current": current, "current, behind": behind,
                            "approved, behind": approved_behind}.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), [])
        # Once [extra] has what it links, approved 160 is promoted.
        self.assertEqual(self.decided(lane), [promoted(lane, 160, (KW, commit, ARCH),
                                                       (KW, commit, FED))])
        # A record ahead of [extra], as a testing set has while it waits, does not stop it
        # covering; an unrelated failure does.
        ahead = with_candidate(current, changed_manifest(m, {
            "records.decoration.kdecoration": "6.8.5", "linked.kdecoration": "6.8.5"}),
            current=True)
        self.assertEqual(self.decided(ahead), [])
        for what, state in {
            "not resolving": with_candidate(s, m, current=True, resolves=False),
            "a stale record": with_candidate(s, changed_manifest(
                m, {"records.decoration.kdecoration": "6.8.3"}), current=True),
            "its promotion refused (R67)": replace(current,
                                                   open_reports={"promote-refused-160"}),
            # A testing set may wait for [extra], but not on a probe that was never made.
            "a linked package not asked of [extra]": replace(
                current, extra_versions=without(current.extra_versions, "wayland")),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), relane)
        # With past links instead, rule 2a's relink is the one request.
        past = linking(current, 160, "6.31.0")
        self.assertEqual(self.decided(past), [built(candidate_request(m)),
                                              reported("relink-160")])
        # A queued recovery prevents redispatch.
        queued = with_run(s, candidate_request(m158).title(), "in_progress")
        self.assertEqual(self.decided(queued), [reported("relane-158")])
        # Without live, nothing is promoted without the owner's selection.
        first = as_first(lane, 160)
        self.assertEqual(self.decided(first), [])
        five = ((KW, commit, ARCH), (KW, commit, FED), (PFR, PF, ARCH), (PFR, PF, FED),
                (PFR, RECIPES, ARCH))
        selected = replace(first, first_promote=160)
        self.assertEqual(self.decided(selected), [promoted(selected, 160, *five)])

    def test_bad_binding_needs_trusted_reentry(self):
        # No live and no trusted floor: only the binding report, saying how to request a set.
        first = with_branch(replace(base(NO_LIVE), discovery_floor=None, binding_errors={
            157: "pf_tag is blank in artifact-157.json"}), "candidate/6.8.5-pf1", K3)
        self.assertEqual(self.decided(first), [reported("binding-157")])
        body = self.report(first, "binding-157").body
        for words in ("pf_tag is blank in artifact-157.json", "build.yml", "main",
                      "kind=candidate", "signing=repo", "higher set", "promote_set"):
            self.assertIn(words, body)
        # A floor verified independently (of another set) lets the green head be built.
        self.assertEqual(self.decided(replace(first, discovery_floor="6.8.4.pf1")),
                         [reported("binding-157"), built(discovered("v6.8.5-pf1", K3))])
        # With live: the rejected set's branch deleted, only the report; a changed green head
        # above live builds its own request, never the rejected set's.
        f = replace(base(FORK_UPDATE), binding_errors={160: "no artifact-160.json"})
        self.assertEqual(self.decided(f), [reported("binding-160")])
        changed = with_branch(f, "candidate/6.8.4-pf2", K3)
        self.assertEqual(self.decided(changed), [reported("binding-160"),
                                                 built(discovered("v6.8.4-pf2", K3))])
        # Selecting the rejected first set cannot promote its replacement.
        n = base(NO_LIVE)
        replacement = renumbered(n.candidates[157], 158)
        r = with_candidate(replace(n, binding_errors={157: "no artifact-157.json"}),
                           replacement, current=True)
        for repo, commit, context in FIRST:
            r = with_status(r, repo, commit, context,
                            description="set=158" if context == ARCH else None)
        self.assertEqual(self.decided(replace(r, first_promote=157)), [reported("binding-157")])
        chosen = replace(r, first_promote=158)
        self.assertEqual(self.decided(chosen), [promoted(chosen, 158, *FIRST),
                                                reported("binding-157")])

    def test_abandoned_binding_is_acknowledged_once(self):
        # gather puts R in acknowledged only for an exact match of the reviewed record. Then the
        # report is not emitted, and resolved if open; otherwise it stays.
        s = replace(base(LIVE), binding_errors={158: "stopped after set-158.json"},
                    open_reports={"binding-158"})
        self.assertEqual(self.decided(s), [reported("binding-158")])
        done = replace(s, acknowledged={158})
        self.assertEqual(self.decided(done), [resolved("binding-158")])
        self.assertEqual(self.decided(replace(done, open_reports=set())), [])
        # An acknowledgement of another set, or a binding report without its error, clears
        # nothing.
        self.assertEqual(self.decided(replace(s, acknowledged={159})), [reported("binding-158")])
        self.assertEqual(self.decided(replace(s, binding_errors={})), [])

    def test_waiting_set_that_fails_to_resolve_covers_its_request(self):
        # R78: gather resolves every set against [extra], so a testing set built against a newer
        # Qt than [extra] has fails to resolve. When each unsatisfied entry is a package it links
        # or a Qt module it pins, at a version [extra] has not reached, that is a wait for
        # [extra]: rules 7 and 8 still let it cover (testing and beta sets only).
        s = with_branch(no_candidates(base(LIVE)), "candidate/6.8.5-pf1", K3)
        request = discovered("v6.8.5-pf1", K3)
        self.assertEqual(self.decided(s), [built(request)])
        made = against_qt(retagged(renumbered(snapshot(), 161), K3, "v6.8.5-pf1"), "6.12.2")
        waits = [f"{q}=6.12.2" for q in QT]
        done = with_candidate(with_run(s, request.title(), "completed", "success", age=2 * HOUR),
                              made, current=True)
        waiting = replace(done, candidate_resolution={161: Resolution(False, waits)})
        self.assertEqual(self.decided(waiting), [])
        self.assertEqual(self.decided(replace(waiting, candidate_resolution={
            161: Resolution(False, ["qt6-base=6.12.2"])})), [])
        # Positive controls: any other entry is a failure, and the request is built again.
        for what, unsatisfied in {
            "a soname [extra] does not lag on": [*waits, "libinput.so=10-64"],
            "a version [extra] is past": ["qt6-base=6.12.0"],
            "a package it neither links nor pins": ["plasma-nm>=6.8.80"],
            "an entry that does not parse": ["qt6-base 6.12.2"],
        }.items():
            with self.subTest(what):
                state = replace(done, candidate_resolution={161: Resolution(False,
                                                                            unsatisfied)})
                self.assertEqual(self.decided(state), [built(request)])
        # A set built against [extra] may not wait (rules 7 and 8 let testing and beta sets
        # alone).
        extra = with_candidate(waiting, changed_manifest(made, {"target": "extra"}),
                               current=True)
        extra = replace(extra, candidate_resolution={161: Resolution(False, waits)})
        self.assertEqual(self.decided(extra), [built(request)])

    def test_waiting_set_is_not_recovered_for_its_resolution(self):
        # R78: approved 160, built in testing against Qt 6.12.2, fails to resolve against [extra]
        # (6.12.1) only for its Qt pins. Such a wait triggers no recovery; rule 2 still needs it
        # to resolve before promoting it.
        f = base(FORK_UPDATE)
        c = against_qt(f.candidates[160], "6.12.2")
        s = with_candidate(f, c, current=True)
        waiting = replace(s, candidate_resolution={160: Resolution(
            False, [f"{q}=6.12.2" for q in QT])})
        self.assertEqual(self.decided(waiting), [])
        # Positive control: a genuine failure is recovered.
        failed = replace(s, candidate_resolution={160: Resolution(
            False, ["libinput.so=10-64"])})
        self.assertEqual(self.decided(failed), [built(candidate_request(c)),
                                                reported("relane-160")])
        # Once [extra] has Qt 6.12.2 and the set resolves, it is promoted.
        moved = with_extra(s, {q: "6.12.2" for q in QT})
        self.assertEqual(self.decided(moved), [promoted(moved, 160, *FORK)])

    def test_record_refreshed_report_after_two_rebuilds(self):
        # R79: after two Qt rebuilds, live_previous is the newest older live set that is no
        # rebuild (gather walks past rebuilds). Live 159, the second rebuild, records what 158
        # did; against 157 its decoration record changed, so the report stays until the lane
        # passes with set=159.
        old = base(LIVE)
        change = {"kind": "rebuild", "built_from": "tag", "target": "extra", "approval": [],
                  "records.decoration.kdecoration": "6.8.5", "linked.kdecoration": "6.8.5"}
        r159 = renumbered(old.live, 159, change)
        s = replace(move_in_extra(no_candidates(old)), live=r159, live_previous=old.live,
                    open_reports={"record-refreshed-by-qt-rebuild"})
        key = "record-refreshed-by-qt-rebuild"
        self.assertEqual(self.decided(s), [reported(key)])
        for description in ("set=158", "set=157"):
            with self.subTest(description):
                earlier = with_status(s, KW, KWIN, ARCH, description=description, age=HOUR)
                self.assertEqual(self.decided(earlier), [reported(key)])
        passed = with_status(s, KW, KWIN, ARCH, description="set=159", age=HOUR)
        self.assertEqual(self.decided(passed), [resolved(key)])

    def test_binding_report_resolves_once_the_set_verifies(self):
        # R74: gather records a binding error for a set caught mid-upload. Once its binding
        # verifies, the set is usable again and binding-<R> is resolved, with no
        # acknowledgement.
        s = replace(base(LIVE), open_reports={"binding-160"})
        self.assertEqual(self.decided(s), [resolved("binding-160")])
        # Positive control: while 160 is still a binding error, it stays open and reported.
        caught = replace(s, binding_errors={160: "set-160.db is not listed yet"})
        self.assertEqual(self.decided(caught), [reported("binding-160")])

    def test_same_commit_fork_update_relanes(self):
        live = no_candidates(base(LIVE))
        pf2 = retagged(renumbered(snapshot(), 160), KWIN, "v6.8.4-pf2")
        tagged = with_tag(live, KW, "v6.8.4-pf2", KWIN)
        # Its upload and statuses are gone; both owner tags verify.
        lost = replace(with_candidate(tagged, pf2, available=False),
                       statuses=without(tagged.statuses, (KW, KWIN, ARCH), (KW, KWIN, FED)))
        relane = [built(candidate_request(pf2)), reported("relane-160")]
        self.assertEqual(self.decided(lost), relane)
        # A higher-numbered pf1 at the same commits is another request.
        pf1 = renumbered(snapshot(), 161, {"target": "extra"})
        self.assertEqual(self.decided(with_candidate(lost, pf1, current=True)), relane)
        # A verified available pf2 replacement covers it; it needs both lanes on the fork commit.
        n = renumbered(pf2, 162, {"target": "extra"})
        covered = with_candidate(lost, n, current=True)
        self.assertEqual(self.decided(covered), [])
        arch = with_status(covered, KW, KWIN, ARCH, description="set=162")
        self.assertEqual(self.decided(arch), [])
        both = with_status(arch, KW, KWIN, FED)
        self.assertEqual(self.decided(both), [promoted(both, 162, (KW, KWIN, ARCH),
                                                       (KW, KWIN, FED))])
        # It cannot hold a pf1 record move: live's own sources are built for it.
        ahead = with_candidate(move_in_testing(lost), changed_manifest(n, {
            "target": "testing", "records.decoration.kdecoration": "6.8.5",
            "linked.kdecoration": "6.8.5"}), current=True)
        self.assertEqual(self.decided(ahead), [built(candidate_request(live.live, "testing")),
                                               MOVE])

        # 1. Approved pf2-160 is still available, built in testing against kdecoration 6.8.5,
        # with a matching green branch. While [extra] is behind, rule 7a builds pf1 in testing.
        a = changed_manifest(pf2, {"records.decoration.kdecoration": "6.8.5",
                                   "linked.kdecoration": "6.8.5"})
        s = with_branch(move_in_testing(with_candidate(tagged, a, current=True)),
                        "candidate/6.8.4-pf2", KWIN)
        s = with_status(s, KW, KWIN, ARCH, description="set=160", age=2 * HOUR)
        self.assertEqual(self.decided(s), [built(candidate_request(live.live, "testing")), MOVE])
        # pf1-161 is built and current; it displaced 160, which stays approved.
        s161 = with_candidate(s, holder(161), current=True)
        self.assertEqual(self.decided(s161), [MOVE])
        # Its lane's set=161 on the fork commit supersedes set=160: no pf2 Build while the
        # record move is pending, nor in the run that promotes 161.
        lane = with_status(s161, KW, KWIN, ARCH, description="set=161", age=HOUR)
        self.assertEqual(self.decided(lane), [DEFERRED])
        caught_up = move_in_extra(lane)
        self.assertEqual(self.decided(caught_up), [promoted(caught_up, 161, (KW, KWIN, ARCH)),
                                                   DEFERRED])
        # Control: [extra] catching up before set=160 is superseded promotes 160 from its
        # noncurrent artifact.
        early = move_in_extra(s161)
        self.assertEqual(self.decided(early), [promoted(early, 160, (KW, KWIN, ARCH),
                                                        (KW, KWIN, FED))])

        # 2. 161 is live. 160 is below it and set=161 no longer approves it: one pf2 Build
        # against [extra] and its relane report, with an older expired pf2 snapshot too.
        old = renumbered(a, 158)
        later = replace(caught_up, live=holder(161), live_previous=live.live)
        later = with_candidate(later, old, available=False)
        self.assertEqual(self.decided(later), [built(candidate_request(a)),
                                               reported("relane-160")])
        for status in ("queued", "in_progress"):
            with self.subTest(status):
                running = with_run(later, candidate_request(a).title(), status)
                self.assertEqual(self.decided(running), [reported("relane-160")])
        n162 = renumbered(a, 162, {"target": "extra"})
        current = with_candidate(later, n162, current=True)
        self.assertEqual(self.decided(current), [])

        # 3. Neither set=160 nor set=161 approves 162; its own fresh results do.
        for description in ("set=160", "set=161"):
            with self.subTest(description):
                state = with_status(current, KW, KWIN, ARCH, description=description)
                self.assertEqual(self.decided(state), [])
        fresh = with_status(with_status(current, KW, KWIN, ARCH, description="set=162"),
                            KW, KWIN, FED)
        self.assertEqual(self.decided(fresh), [promoted(fresh, 162, (KW, KWIN, ARCH),
                                                        (KW, KWIN, FED))])
        no_fedora = replace(fresh, statuses=without(fresh.statuses, (KW, KWIN, FED)))
        self.assertEqual(self.decided(no_fedora), [])
        # With 162 live: nothing further.
        self.assertEqual(self.decided(replace(fresh, live=n162, live_previous=holder(161))), [])

    # --- Rule 8: discovery ---

    def test_discovery_ignores_branches_not_newer_than_live(self):
        s = base(LIVE)
        for name in ("candidate/6.8.3-pf1", "candidate/6.8.4-pf1"):
            with self.subTest(name):
                self.assertEqual(self.decided(with_branch(s, name, K3)), [])
        newer = with_branch(s, "candidate/6.8.5-pf1", K3)
        self.assertEqual(self.decided(newer), [built(discovered("v6.8.5-pf1", K3))])
        every = with_branch(with_branch(newer, "candidate/6.8.3-pf1", K4),
                            "candidate/6.8.4-pf1", K5)
        self.assertEqual(self.decided(every), [built(discovered("v6.8.5-pf1", K3))])
        # Names that are no candidate release branch are not read.
        for name in ("candidate/main", "candidate/6.8.5", "candidates/6.8.5-pf1",
                     "candidate/6.8.5-pf1-rc"):
            with self.subTest(name):
                self.assertEqual(self.decided(with_branch(s, name, K3)), [])
        # A branch of the next series waits until [extra]'s Plasma is of it (R62).
        series = with_branch(s, "candidate/6.9.0-pf1", K3)
        self.assertEqual(self.decided(series), [])
        self.assertEqual(self.decided(with_extra(series, {"plasma-workspace": "6.9.0"})),
                         [built(discovered("v6.9.0-pf1", K3))])

    def test_discovery_without_live_uses_the_newest_set(self):
        s = base(NO_LIVE)
        self.assertEqual(s.discovery_floor, "6.8.4.pf1")
        both = with_branch(with_branch(s, "candidate/6.8.3-pf1", K3), "candidate/6.8.4-pf1", K4)
        self.assertEqual(self.decided(both), [])
        newer = with_branch(both, "candidate/6.8.5-pf1", K5)
        self.assertEqual(self.decided(newer), [built(discovered("v6.8.5-pf1", K5))])

    def test_discovery_with_no_set_builds_nothing(self):
        s = with_branch(replace(no_candidates(base(NO_LIVE)), discovery_floor=None),
                        "candidate/6.8.5-pf1", K3)
        self.assertEqual(self.decided(s), [])
        self.assertEqual(self.decided(replace(s, discovery_floor="6.8.4.pf1")),
                         [built(discovered("v6.8.5-pf1", K3))])

    def test_candidate_branch_with_green_fork_ci_is_built_once(self):
        s = base(LIVE)
        request = discovered("v6.8.5-pf1", K3)
        green = with_branch(s, "candidate/6.8.5-pf1", K3)
        self.assertEqual(self.decided(green), [built(request)])
        self.assertEqual(self.decided(with_branch(s, "candidate/6.8.5-pf1", K3, green=False)), [])
        for status in ("queued", "in_progress"):
            with self.subTest(status):
                self.assertEqual(self.decided(with_run(green, request.title(), status)), [])
        # Built: its set is current, awaiting its lane.
        done = with_run(green, request.title(), "completed", "success", age=2 * HOUR)
        self.assertEqual(self.decided(done), [built(request)])
        made = retagged(renumbered(s.candidates[160], 161), K3, "v6.8.5-pf1")
        self.assertEqual(self.decided(with_candidate(done, made, current=True)), [])

    def test_beta_branch_targets_kde_unstable(self):
        s = base(LIVE)
        for version, target in (("6.8.90", "kde-unstable"), ("6.8.80", "kde-unstable"),
                                ("6.8.79", "testing")):
            with self.subTest(version):
                state = with_branch(s, f"candidate/{version}-pf1", K3)
                self.assertEqual(self.decided(state),
                                 [built(discovered(f"v{version}-pf1", K3, target))])
        # The beta set built from it covers it while current, also while it waits for [extra]
        # (behind); one that links what [extra] has moved past does not.
        beta = with_branch(s, "candidate/6.8.90-pf1", K3)
        made = retagged(renumbered(snapshot(), 161, {"target": "kde-unstable"}), K3,
                        "v6.8.90-pf1")
        self.assertEqual(made.target, "kde-unstable")
        current = with_candidate(beta, made, current=True)
        self.assertEqual(current.current[DB_BETA], 161)
        for kconfig, covers in (("6.32.0", True), ("6.33.0", True), ("6.31.0", False)):
            with self.subTest(kconfig=kconfig):
                state = linking(current, 161, kconfig)
                self.assertEqual(self.decided(state), [] if covers else [
                    built(discovered("v6.8.90-pf1", K3, "kde-unstable"))])
        # The beta database is its own: a regular build goes alongside.
        both = with_branch(with_branch(s, "candidate/6.8.90-pf1", K3), "candidate/6.8.5-pf1", K4)
        self.assertEqual(self.decided(both), [built(discovered("v6.8.5-pf1", K4)),
                                              built(discovered("v6.8.90-pf1", K3,
                                                               "kde-unstable"))])

    def test_discovery_requires_intended_pf_tag(self):
        # A legacy set with a null Plasma Fusion tag (its binding rejected), and a queued run
        # with a blank pf_tag, at the branch's commits: neither suppresses discovery.
        live = no_candidates(base(LIVE))
        legacy = changed_manifest(retagged(renumbered(snapshot(), 160), K3, "v6.8.5-pf1"),
                                  {"sources.plasma_fusion.tag": None})
        s = replace(with_candidate(live, legacy, current=True),
                    binding_errors={160: "sources.plasma_fusion.tag is null"})
        blank = discovered("v6.8.5-pf1", K3, pf=Source(PFR, PF, None))
        s = with_run(with_branch(s, "candidate/6.8.5-pf1", K3), blank.title())
        self.assertEqual(self.decided(s), [reported("binding-160"),
                                           built(discovered("v6.8.5-pf1", K3))])
        # With live, its Plasma Fusion tag, whatever pf_release names.
        other = replace(s, pf_release=Source(PFR, PF2, "v0.9.2"))
        self.assertEqual(self.decided(other), [reported("binding-160"),
                                               built(discovered("v6.8.5-pf1", K3))])
        # The same legacy set, bound and approved, still promotes nothing and covers nothing.
        approved = with_status(replace(s, binding_errors={}), KW, K3, ARCH,
                               description="set=160")
        approved = with_tag(with_status(approved, KW, K3, FED), KW, "v6.8.5-pf1", K3)
        self.assertEqual(self.decided(approved), [built(discovered("v6.8.5-pf1", K3))])
        # Without live: pf_release's tag, above a verified floor; none without that tag.
        first = replace(s, live=None, live_resolution=None, testing_versions={},
                        pf_release=Source(PFR, PF2, "v0.9.2"))
        pf = Source(PFR, PF2, "v0.9.2")
        self.assertEqual(self.decided(first), [reported("binding-160"),
                                               built(discovered("v6.8.5-pf1", K3, pf=pf))])
        self.assertEqual(self.decided(replace(first, pf_release=Source(PFR, PF2, None))),
                         [reported("binding-160")])

    def test_discovery_distinguishes_tags_at_identical_commits(self):
        live = no_candidates(base(LIVE))
        pf1 = retagged(renumbered(snapshot(), 160), K3, "v6.8.5-pf1")
        s = with_branch(with_candidate(live, pf1, current=True), "candidate/6.8.5-pf2", K3)
        pf2_request = discovered("v6.8.5-pf2", K3)
        self.assertTrue(same_sources(pf1, retagged(pf1, K3, "v6.8.5-pf2")))
        self.assertEqual(self.decided(s), [built(pf2_request)])
        pf2 = retagged(renumbered(snapshot(), 161), K3, "v6.8.5-pf2")
        self.assertEqual(self.decided(with_candidate(s, pf2, current=True)), [])
        # A pf2 set without a Plasma Fusion tag is another request.
        blank = changed_manifest(pf2, {"sources.plasma_fusion.tag": None})
        self.assertEqual(self.decided(with_candidate(s, blank, current=True)), [built(pf2_request)])

        # Healthy live 6.8.5.pf1-157 with current records; the pf2 branch at all three of its
        # commits.
        healthy = changed_manifest(retagged(live.live, KWIN, "v6.8.5-pf1"), {"approval": []})
        h = with_tag(replace(live, live=healthy), KW, "v6.8.5-pf1", KWIN)
        h = with_branch(h, "candidate/6.8.5-pf2", KWIN)
        request = discovered("v6.8.5-pf2", KWIN)
        self.assertEqual(self.decided(h), [built(request)])
        n = retagged(renumbered(snapshot(), 160), KWIN, "v6.8.5-pf2")
        h = with_candidate(h, n, current=True)
        self.assertEqual(self.decided(h), [])
        ready = with_status(with_status(with_tag(h, KW, "v6.8.5-pf2", KWIN), KW, KWIN, ARCH,
                                        description="set=160"), KW, KWIN, FED)
        self.assertEqual(self.decided(ready), [promoted(ready, 160, (KW, KWIN, ARCH),
                                                        (KW, KWIN, FED))])
        self.assertEqual(self.decided(replace(ready, live=n)), [])
        for what, state in {
            "no tag": replace(ready, tags=without(ready.tags, (KW, "v6.8.5-pf2", KWIN))),
            "a tag that fails": with_tag(ready, KW, "v6.8.5-pf2", KWIN, False, "not signed"),
            "the tag on another commit": replace(ready, tags=without(
                ready.tags, (KW, "v6.8.5-pf2", KWIN)) | {(KW, "v6.8.5-pf2", OTHER):
                                                          TagCheck(True, "ok")}),
            "kwin-fusion not at the tag's version": with_candidate(ready, changed_manifest(
                n, pkgver={"kwin-fusion": "6.8.5.pf3"}), current=True),
            "an invalid binding": replace(ready, binding_errors={160: "no artifact-160.json"}),
            "no Fedora result": replace(ready, statuses=without(ready.statuses,
                                                                (KW, KWIN, FED))),
            "a failed Fedora result": with_status(ready, KW, KWIN, FED, "failure", age=HOUR),
            "a failed Arch lane": with_status(ready, KW, KWIN, ARCH, "failure", "set=160",
                                              age=HOUR),
            "Arch success for 157": with_status(ready, KW, KWIN, ARCH, description="set=157",
                                                age=HOUR),
        }.items():
            with self.subTest(what):
                self.assertNotIn("promote", {a[0] for a in self.decided(state)})
        # Nothing but a newer fork advances healthy pf1: a higher set alone, the equal
        # 6.8.05.pf1, or the older 6.8.4.pf2, even with other recipes or stale live records.
        lanes = with_status(with_status(no_candidates(h), KW, KWIN, ARCH, description="set=161"),
                            KW, KWIN, FED)
        lanes = replace(lanes, records_table={**lanes.records_table,
                                              R2: lanes.records_table[RECIPES]})
        for what, (tag, change, state) in {
            "a higher set": ("v6.8.5-pf1", {}, lanes),
            "6.8.05.pf1": ("v6.8.05-pf1", {}, lanes),
            "6.8.4.pf2": ("v6.8.4-pf2", {}, lanes),
            "6.8.4.pf2, other recipes": ("v6.8.4-pf2", {"sources.recipes.commit": R2},
                                         with_status(lanes, PFR, R2, ARCH,
                                                     description="set=161")),
            "6.8.4.pf2, live's record stale": (
                "v6.8.4-pf2", {"records.decoration.kdecoration": "6.8.5",
                               "linked.kdecoration": "6.8.5"}, move_in_extra(lanes)),
        }.items():
            with self.subTest(what):
                m = retagged(renumbered(snapshot(), 161), KWIN, tag, change)
                state = with_tag(with_candidate(state, m, current=True), KW, tag, KWIN)
                self.assertNotIn("promote", {a[0] for a in self.decided(state)})

    # --- Rule 8a: one candidate at a time per database ---

    def test_fork_intents_do_not_alternate(self):
        live = no_candidates(base(LIVE))
        # A (6.8.6.pf1) needs rule 7's recovery: its set 158 has expired. B (6.8.5.pf1) is
        # only a green branch.
        a = retagged(renumbered(snapshot(), 158), K4, "v6.8.6-pf1")
        s = with_tag(with_candidate(live, a, available=False), KW, "v6.8.6-pf1", K4)
        branches = [Branch("candidate/6.8.6-pf1", K4, True),
                    Branch("candidate/6.8.5-pf1", K5, True)]
        recover, b = candidate_request(a), discovered("v6.8.5-pf1", K5)
        expected = [built(recover), reported("relane-158"), DEFERRED]
        for order in (branches, branches[::-1]):
            with self.subTest(order=[x.name for x in order]):
                self.assertEqual(self.decided(replace(s, branches=order)), expected)
        s = replace(s, branches=branches)
        body = self.report(s, f"deferred-{DB_CANDIDATES}").body
        for words in ("v6.8.5-pf1", K5, "testing", recover.title(), "rule 7", "build.yml",
                      "main"):
            self.assertIn(words, body)
        # A queued, then running: no more regular Builds. A green beta still builds.
        for status in ("queued", "in_progress"):
            with self.subTest(status):
                running = with_run(s, recover.title(), status)
                self.assertEqual(self.decided(running), [reported("relane-158"), DEFERRED])
        running = with_run(s, recover.title(), "in_progress")
        beta = with_branch(running, "candidate/6.8.90-pf1", K6)
        self.assertEqual(self.decided(beta), [reported("relane-158"),
                                              built(discovered("v6.8.90-pf1", K6,
                                                               "kde-unstable")), DEFERRED])
        # A built and current, awaiting its lane; B displaced and unapproved: still nothing.
        done = with_run(s, recover.title(), "completed", "success", age=2 * HOUR)
        a162 = renumbered(a, 162, {"target": "extra"})
        b161 = retagged(renumbered(snapshot(), 161), K5, "v6.8.5-pf1")
        waiting = with_candidate(with_candidate(done, b161), a162, current=True)
        self.assertEqual(self.decided(waiting), [DEFERRED])
        # In rule 9's failure window for A, its failure is reported and B is not built.
        failed = with_run(s, recover.title(), "completed", "failure", age=3 * HOUR,
                          ended=2 * HOUR)
        self.assertEqual(self.decided(failed), [reported(failed_key(recover)),
                                                reported("relane-158"), DEFERRED])
        # A promoted: B is obsolete, and the open reports are resolved.
        after = replace(waiting, live=a162, open_reports={f"deferred-{DB_CANDIDATES}",
                                                          "relane-158"})
        self.assertEqual(self.decided(after), [resolved(f"deferred-{DB_CANDIDATES}"),
                                               resolved("relane-158")])
        # B newer (6.8.7.pf1) and current: A is not recovered.
        b7 = retagged(renumbered(snapshot(), 161), K5, "v6.8.7-pf1")
        newer_b = with_candidate(replace(s, branches=[branches[0], Branch(
            "candidate/6.8.7-pf1", K5, True)]), b7, current=True)
        self.assertEqual(self.decided(newer_b), [reported("relane-158"), DEFERRED])
        # Discovery alone: A first. A's branch removed before dispatch: only a still-green B.
        alone = replace(live, branches=branches)
        self.assertEqual(self.decided(alone), [built(discovered("v6.8.6-pf1", K4)), DEFERRED])
        gone = replace(alone, branches=[branches[1]],
                       open_reports={f"deferred-{DB_CANDIDATES}"})
        self.assertEqual(self.decided(gone), [built(b), resolved(f"deferred-{DB_CANDIDATES}")])
        red = replace(gone, branches=[replace(branches[1], fork_ci_ok=False)])
        self.assertEqual(self.decided(red), [resolved(f"deferred-{DB_CANDIDATES}")])
        # A competing relink (rule 2a) is the one build in that database.
        c160 = renumbered(snapshot(), 160, {"linked.kconfig": "6.31.0"})
        relinked = with_candidate(s, c160, current=True)
        self.assertEqual(self.decided(relinked), [built(candidate_request(live.live)),
                                                  reported("relink-160"),
                                                  reported("relane-158"), DEFERRED])
        # Once its relinked set is current, awaiting its lane, the relink is covered and still
        # goes first: nothing falls through to displace that set.
        c161 = renumbered(snapshot(), 161, {"target": "extra"})
        held = with_status(with_candidate(with_candidate(s, c160), c161, current=True),
                           KW, KWIN, ARCH, description="set=160")
        self.assertEqual(self.decided(held), [reported("relane-158"), DEFERRED])

    def test_approved_cover_does_not_reserve_its_database(self):
        # R68: a covered winner holds its database only while the set covering it is current and
        # unapproved, awaiting its lane. An approved set can be promoted from its artifact (R7),
        # so the next request for that database is built.
        live = no_candidates(base(LIVE))
        branch = built(discovered("v6.8.5-pf1", K3))

        def with_lane(s: WatchState, number: int, commit: str = KWIN) -> WatchState:
            return with_status(s, KW, commit, ARCH, description=f"set={number}")

        # Rule 7a: 161 holds live's testing-only record move, built ahead in testing.
        moving = with_branch(move_in_testing(live), "candidate/6.8.5-pf1", K3)
        for current in (True, False):
            with self.subTest("approved holder", current=current):
                state = with_lane(with_candidate(moving, holder(161), current=current), 161)
                self.assertEqual(self.decided(state), [branch])
        waiting = with_candidate(moving, holder(161), current=True)
        self.assertEqual(self.decided(waiting), [MOVE, DEFERRED])
        body = self.report(waiting, f"deferred-{DB_CANDIDATES}").body
        self.assertIn("v6.8.5-pf1", body)
        self.assertIn("set 161", body)
        # An approved holder beside a current one still awaiting its lane: the approved one
        # covers the move, and the branch is built.
        both = with_candidate(with_candidate(moving, holder(161), current=True), holder(162))
        self.assertEqual(self.decided(with_lane(both, 162)), [MOVE, branch])

        # Rule 2a: current 160 links what [extra] has moved past; 161, its relink, covers it.
        relinked = with_branch(live, "candidate/6.8.5-pf1", K3)
        c160 = renumbered(snapshot(), 160, {"linked.kconfig": "6.31.0"})
        c161 = renumbered(snapshot(), 161, {"target": "extra"})
        approved = with_lane(with_candidate(with_candidate(relinked, c160, current=True), c161),
                             161)
        self.assertEqual(self.decided(approved), [branch])
        lane_waits = with_lane(with_candidate(with_candidate(relinked, c160), c161, current=True),
                               160)
        self.assertEqual(self.decided(lane_waits), [DEFERRED])

        # Rules 7 and 8: A's expired set 158 is covered by 162, built in testing and waiting for
        # [extra] (it links kconfig 6.33.0). B is a green branch of an older fork.
        a = retagged(renumbered(snapshot(), 158), K4, "v6.8.6-pf1")
        a162 = renumbered(a, 162, {"linked.kconfig": "6.33.0"})
        s = with_tag(with_candidate(live, a, available=False), KW, "v6.8.6-pf1", K4)
        s = with_status(with_branch(s, "candidate/6.8.5-pf1", K3), KW, K4, FED)
        self.assertEqual(self.decided(with_lane(with_candidate(s, a162), 162, K4)), [branch])
        self.assertEqual(self.decided(with_candidate(s, a162, current=True)), [DEFERRED])
        # Covered both by an approved set and, earlier in number, by a current one awaiting its
        # lane: the approved one decides.
        a161 = renumbered(a, 161, {"linked.kconfig": "6.33.0"})
        two = with_candidate(with_candidate(s, a161, current=True), a162)
        self.assertEqual(self.decided(two), [DEFERRED])
        self.assertEqual(self.decided(with_lane(two, 162, K4)), [branch])
        # Current and approved does not reserve either.
        self.assertEqual(self.decided(with_lane(two, 161, K4)), [branch])

        # Rule 6: live's other move, covered by 161 built against [extra] and awaiting its lane,
        # keeps the database (approved, 161 would be promoted instead: R61).
        other = replace(with_branch(live, "candidate/6.8.5-pf1", K3),
                        live_resolution=Resolution(False, ["libinput.so=10-64"]))
        lane_runs = with_candidate(other, renumbered(snapshot(), 161, {"target": "extra"}),
                                   current=True)
        self.assertEqual(self.decided(lane_runs), [reported("other-move"), DEFERRED])
        self.assertEqual(self.decided(other), [built(candidate_request(live.live)),
                                               reported("other-move"), DEFERRED])

    def test_merged_request_is_covered_as_its_lead_rule(self):
        # R70: one request proposed by several rules is covered exactly when its lead (the
        # highest-priority rule, whose target it takes) is covered. The others act again once
        # they are no longer merged with a covered lead.
        live = no_candidates(base(LIVE))
        other = replace(move_in_testing(live),
                        live_resolution=Resolution(False, ["libinput.so=10-64"]))
        extra, testing = candidate_request(live.live), candidate_request(live.live, "testing")
        # Trigger A: live's other move (rule 6, extra) and its testing-only record move (rule
        # 7a, testing) are one request at rule 6's target, uncovered: it is built.
        self.assertEqual(self.decided(other), [built(extra), reported("other-move"), MOVE])
        # Built against [extra], set 161 records kdecoration 6.8.4: it covers rule 6 and holds
        # no testing move. No Build again; both moves stay reported.
        s161 = renumbered(snapshot(), 161, {"target": "extra"})
        made = with_candidate(other, s161, current=True)
        self.assertEqual(self.decided(made), [reported("other-move"), MOVE])
        # Once 161 is live, rule 7a builds the testing move.
        after = replace(made, live=s161, live_resolution=OK)
        self.assertEqual(self.decided(after), [built(candidate_request(s161, "testing")), MOVE])

        # Trigger B: approved 160, live's three commits, built in testing, records the
        # testing-only move but links kconfig 6.33.0, which [extra] has moved past (rule 2a).
        # Rule 2 can never promote it, so it holds nothing (R75): rule 7a's testing request, the
        # lead of the one request it makes with 160's relink, is built once.
        c = holder(160, change={"linked.kconfig": "6.33.0"})
        b = with_status(with_extra(with_candidate(move_in_testing(live), c, current=True),
                                   {"kconfig": "6.34.0"}), KW, KWIN, ARCH, description="set=160")
        self.assertEqual(self.decided(b), [built(testing), reported("relink-160"), MOVE])
        # With that testing set present (161: kdecoration 6.8.5 and kconfig 6.34.0, current, only
        # behind [extra]), it holds the move and awaits its lane: no Build again.
        t161 = holder(161, change={"linked.kconfig": "6.34.0"})
        self.assertEqual(self.decided(with_candidate(b, t161, current=True)),
                         [reported("relink-160"), MOVE])
        # Positive control: a holder only behind [extra] still holds the testing move. With
        # [extra] at kconfig 6.32.0, approved 160 is behind for kconfig too, and nothing is due.
        self.assertEqual(self.decided(with_extra(b, {"kconfig": "6.32.0"})), [])
        # 160's relink, built against [extra] and awaiting its lane, holds no testing move: the
        # testing request goes first, and a green branch waits.
        relink = with_candidate(with_branch(b, "candidate/6.8.5-pf1", K3), renumbered(
            snapshot(), 161, {"target": "extra", "linked.kconfig": "6.34.0"}), current=True)
        self.assertEqual(self.decided(relink), [built(testing), MOVE, DEFERRED])
        # Positive control: 160 built before the testing move (it records kdecoration 6.8.4)
        # holds nothing, so the lead is uncovered and the request is built at its target.
        old = holder(160, "6.8.4", change={"linked.kconfig": "6.33.0"})
        lead = with_candidate(b, old, current=True)
        self.assertEqual(self.decided(lead), [built(testing), reported("relink-160"), MOVE])
        # When [extra] gets the move, 160's links keep it from holding there: the relink and the
        # record move are one [extra] request again, and it is built.
        self.assertEqual(self.decided(move_in_extra(b)),
                         [built(extra), reported("relink-160"), MOVE])

    def test_other_move_cover_must_go_live_now(self):
        # R69: a soname bump and kdecoration 6.8.5 were in testing; rule 7a built holder 161
        # there. The soname bump then reached [extra] alone. 161 resolves, but is behind [extra]
        # for kdecoration: rule 2 cannot promote it, so rule 6 builds live's sources.
        s = replace(move_in_testing(no_candidates(base(LIVE))),
                    live_resolution=Resolution(False, ["libinput.so=10-64"]))
        held = with_candidate(s, holder(161), current=True)
        build = built(candidate_request(s.live))
        self.assertEqual(self.decided(held), [build, reported("other-move"), MOVE])
        # Positive control: a set built against [extra], with no link gap, covers it.
        made = with_candidate(s, renumbered(snapshot(), 162, {"target": "extra"}), current=True)
        self.assertEqual(self.decided(made), [reported("other-move"), MOVE])

    def test_a_set_whose_promotion_was_refused_covers_nothing(self):
        # R67: while promote-refused-<set> is open the set covers no request of rules 6, 7 and 8.
        s = with_branch(base(LIVE), "candidate/6.8.5-pf1", K3)
        made = retagged(renumbered(snapshot(), 161), K3, "v6.8.5-pf1")
        covered = with_candidate(s, made, current=True)
        self.assertEqual(self.decided(covered), [])
        refused = replace(covered, open_reports={"promote-refused-161"})
        self.assertEqual(self.decided(refused), [built(discovered("v6.8.5-pf1", K3))])

    def test_refused_promotion_report_resolves_once_the_set_cannot_be_promoted(self):
        # R65, R66: rule 10 resolves promote-refused-<set> when the set can no longer be
        # promoted, never by waiting for its promotion, which rule 2 skips while it is open.
        s = replace(base(FORK_UPDATE), open_reports={"promote-refused-160"})
        self.assertEqual(self.decided(s), [])
        f = base(FORK_UPDATE)
        for what, state in {
            "live at the set": replace(s, live=renumbered(f.candidates[160], 160)),
            "live above it": replace(s, live=renumbered(f.candidates[160], 163)),
            "its binding gone": replace(s, binding_errors={160: "no artifact-160.json"}),
            "its artifact expired": with_candidate(s, f.candidates[160], current=True,
                                                   available=False),
        }.items():
            with self.subTest(what):
                self.assertIn(resolved("promote-refused-160"), self.decided(state))
        self.assertNotIn(resolved("promote-refused-160"),
                         self.decided(replace(s, artifact_ok={})))

    # --- Rule 9: deduplication and backoff ---

    def test_inflight_build_is_not_dispatched_again(self):
        s = with_branch(base(LIVE), "candidate/6.8.5-pf1", K3)
        request = discovered("v6.8.5-pf1", K3)
        self.assertEqual(self.decided(s), [built(request)])
        for status in ("queued", "in_progress", "requested", "waiting", "pending"):
            with self.subTest(status):
                self.assertEqual(self.decided(with_run(s, request.title(), status)), [])
        # Rule 4's rebuild and rule 6's candidate alike.
        qt = qt_move(no_candidates(base(LIVE)))
        self.assertEqual(self.decided(with_run(qt, rebuild_request(qt.live).title())), [])
        other = replace(no_candidates(base(LIVE)),
                        live_resolution=Resolution(False, ["libinput.so=10-64"]))
        moved = [built(candidate_request(other.live)), reported("other-move")]
        self.assertEqual(self.decided(other), moved)
        inflight = with_run(other, candidate_request(other.live).title(), "in_progress")
        self.assertEqual(self.decided(inflight), [reported("other-move")])
        # A run whose title does not parse (Task 6's) matches nothing, but while in flight it
        # holds its kind and target, and that target's database (R54, R57): rule 6's request
        # waits, listed as deferred.
        task6 = f"candidate extra repo kwin {KWIN} pf {PF} recipes {RECIPES} expect -"
        for title in (task6, task6.replace(" extra ", " testing ")):
            with self.subTest(title):
                self.assertEqual(self.decided(with_run(other, title)),
                                 [reported("other-move"), DEFERRED])
        self.assertEqual(self.decided(with_run(other, task6, "completed", "failure",
                                               ended=HOUR)), moved)
        # A rebuild in flight holds no candidates database; nor does a title of other words.
        for title in (rebuild_request(other.live).title(), "Build set 161"):
            with self.subTest(title):
                self.assertEqual(self.decided(with_run(other, title)), moved)
        # A Task 6 candidate run in flight does not stop a rebuild (another kind).
        self.assertEqual(self.decided(with_run(qt, task6)), [built(rebuild_request(qt.live))])
        self.assertEqual(self.decided(with_run(other, task6.replace(" extra ",
                                                                    " kde-unstable "))), moved)
        rebuild6 = task6.replace("candidate", "rebuild", 1) + " " + " ".join(
            f"{q}=6.12.2" for q in QT)
        self.assertEqual(self.decided(with_run(qt, rebuild6)), [])
        self.assertEqual(self.decided(with_run(qt, rebuild6, "completed", "failure",
                                               ended=HOUR)),
                         [built(rebuild_request(qt.live))])

    def test_failed_build_not_redispatched_within_six_hours(self):
        s = with_branch(base(LIVE), "candidate/6.8.5-pf1", K3)
        request = discovered("v6.8.5-pf1", K3)
        title, key = request.title(), failed_key(request)
        self.assertEqual(self.decided(with_run(s, title, "completed", "failure", age=3 * HOUR,
                                               ended=2 * HOUR)), [reported(key)])
        self.assertEqual(self.decided(with_run(s, title, "completed", "failure", age=8 * HOUR,
                                               ended=7 * HOUR)), [built(request)])
        body = self.report(with_run(s, title, "completed", "failure", ended=2 * HOUR,
                                    number=77), key).body
        for words in (title, "run 77", "failure"):
            self.assertIn(words, body)
        # Measured from its completion (R56): started 10 h ago and ended 2 h ago, it waits.
        for ended, waits in ((2 * HOUR, True), (6 * HOUR - timedelta(seconds=1), True),
                             (6 * HOUR, False)):
            with self.subTest(ended=ended):
                state = with_run(s, title, "completed", "failure", age=10 * HOUR, ended=ended)
                self.assertEqual(self.decided(state),
                                 [reported(key)] if waits else [built(request)])
        # Any conclusion but success is a failure (R59).
        for conclusion in ("cancelled", "timed_out", "startup_failure", "action_required",
                           "neutral", "skipped", "stale"):
            with self.subTest(conclusion):
                state = with_run(s, title, "completed", conclusion, ended=HOUR)
                self.assertEqual(self.decided(state), [reported(key)])
        # The latest attempt counts, by run number and attempt.
        retried = with_run(with_run(s, title, "completed", "failure", ended=2 * HOUR, number=80),
                           title, "completed", "success", ended=3 * HOUR, number=80, attempt=2)
        self.assertEqual(self.decided(retried), [built(request)])
        worse = with_run(with_run(s, title, "completed", "success", ended=3 * HOUR, number=80),
                         title, "completed", "failure", ended=4 * HOUR, number=80, attempt=2)
        self.assertEqual(self.decided(worse), [reported(key)])
        # Another request's failure holds nothing back.
        other = discovered("v6.8.5-pf2", K3).title()
        self.assertEqual(self.decided(with_run(s, other, "completed", "failure", ended=HOUR)),
                         [built(request)])

    # --- Rule 10: resolving ---

    def test_cleared_condition_resolves_its_issue(self):
        s = no_candidates(base(LIVE))
        x = candidate_request(s.live).title()  # a candidate extra request
        y = candidate_request(s.live, "testing").title()
        z = discovered("v6.8.5-pf2", K3, "extra").title()
        key = "build-candidate-extra"
        opened = replace(s, open_reports={key})

        def runs(*entries) -> WatchState:
            state = opened
            for title, conclusion, number, attempt, ended in entries:
                state = with_run(state, title, "completed", conclusion, age=12 * HOUR,
                                 ended=ended * HOUR, number=number, attempt=attempt)
            return state

        for what, (state, closes) in {
            "a failure, then a newer success": (runs((x, "failure", 10, 1, 9),
                                                     (z, "success", 11, 1, 8)), True),
            "a late success of an older run": (runs((x, "success", 10, 1, 1),
                                                    (z, "failure", 11, 1, 8)), False),
            "a successful second attempt": (runs((x, "failure", 12, 1, 9),
                                                 (x, "success", 12, 2, 8)), True),
            "a failed second attempt": (runs((x, "success", 12, 1, 9),
                                             (x, "failure", 12, 2, 8)), False),
            "a newer success for another target": (runs((x, "failure", 10, 1, 9),
                                                         (y, "success", 11, 1, 8)), False),
            "a newer success not yet complete": (with_run(runs((x, "failure", 10, 1, 9)), z,
                                                          "in_progress", number=11), False),
            "a success, then a newer run in flight": (with_run(runs((x, "success", 10, 1, 9)),
                                                               z, "in_progress", number=11),
                                                      True),
            "a title that does not parse, by its kind and target": (runs(
                (x, "failure", 10, 1, 9),
                (f"candidate extra repo kwin {KWIN} pf {PF} recipes default expect -",
                 "success", 11, 1, 8)), True),
            "no run": (opened, False),
        }.items():
            with self.subTest(what):
                self.assertEqual(self.decided(state), [resolved(key)] if closes else [])
        # A build-failed-<hash> report is rule 9's: it closes when its own request succeeds,
        # not when the kind and target recover. Unrelated issues are left alone.
        hashed = failed_key(candidate_request(s.live))
        mixed = replace(runs((x, "failure", 10, 1, 9), (z, "success", 11, 1, 8)),
                        open_reports={key, hashed, "someone-elses-issue"})
        self.assertEqual(self.decided(mixed), [resolved(key)])
        fixed = with_run(mixed, x, "completed", "success", age=HOUR, number=12)
        self.assertEqual(self.decided(fixed), [resolved(key), resolved(hashed)])
        # The watch's own reports close once their condition is evaluated and clear.
        watch = {"other-move", "held-series-6.9", "rebuild-tag", "relink-160", "relane-160",
                 "approval-expired-160", "record-move-decoration", f"deferred-{DB_CANDIDATES}",
                 f"deferred-{DB_BETA}", "record-refreshed-by-qt-rebuild"}
        quiet = replace(s, open_reports=watch | {"someone-elses-issue", "held-series",
                                                 "record-move-kwin", "relink-x"})
        self.assertEqual(self.decided(quiet), [resolved(k) for k in sorted(watch)])
        # Not while the condition cannot be read: live's move unknown, or live's table missing.
        unknown = replace(quiet, live_resolution=None)
        self.assertEqual(self.decided(unknown), [resolved(k) for k in sorted(
            watch - {"other-move", "held-series-6.9", "rebuild-tag",
                     "record-refreshed-by-qt-rebuild"})])
        tableless = replace(quiet, records_table={})
        self.assertEqual(self.decided(tableless), [resolved(k) for k in sorted(
            watch - {"record-move-decoration", "record-refreshed-by-qt-rebuild"})])
        testingless = replace(quiet, testing_versions={})
        self.assertEqual(self.decided(testingless), [resolved(k) for k in sorted(
            watch - {"record-move-decoration"})])
        # Nor while the condition holds.
        held = replace(quiet, live_resolution=Resolution(False, ["plasma-desktop<6.8.80"]))
        self.assertEqual(self.decided(held),
                         [reported("held-series-6.9")]
                         + [resolved(k) for k in sorted(watch - {"held-series-6.9"})])


class ResolutionTest(unittest.TestCase):
    def test_ok_means_nothing_unsatisfied(self):
        self.assertTrue(Resolution(True, []).ok)
        self.assertEqual(Resolution(False, ["qt6-base=6.12.1"]).unsatisfied, ["qt6-base=6.12.1"])
        for ok, unsatisfied in ((True, ["qt6-base=6.12.1"]), (False, [])):
            with self.subTest(ok=ok), self.assertRaises(ValueError):
                Resolution(ok, unsatisfied)


if __name__ == "__main__":
    unittest.main()
