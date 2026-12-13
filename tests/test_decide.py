# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The watch's decisions and build requests (arch_repo/decide.py).

Run from the top directory: python -m unittest discover -s tests -v (vercmp comes with pacman).
States come from tests/fixtures/state through tests/state_fixture.py.

DecideTest covers rules 1 to 6 (Task 11 part 11b). Each test asserts decide's exact action list,
summarized by summary(), on a state the rules 7 to 10 leave alone (no branches, runs, binding
errors, expired artifacts or open reports, and no stale live record). A test whose state rules 7
to 10 may also act on asserts only the actions of its own rule, and says so. Every test that
expects nothing, or no action of a kind, also shows a state that differs only in what is tested
and gets that action.
"""

import re
import unittest
from copy import deepcopy
from dataclasses import asdict, replace
from datetime import timedelta
from functools import cache

from arch_repo.decide import (
    Build, BuildRequest, Promote, Report, Resolution, Resolve, Status, WatchState, _approval,
    decide, parse_title,
)
from arch_repo.livegate import ARCH_LANE, FEDORA_LANE
from arch_repo.manifest import PARTS, SET_NAMES, Approval, Manifest, Source, candidate_db
from arch_repo.promote import required, verified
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
KW, PFR = "archledger/kwin", "archledger/plasma-fusion"
ARCH, FED = ARCH_LANE, FEDORA_LANE
TIME = "%Y-%m-%dT%H:%M:%SZ"
DAY = timedelta(days=1)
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
        # Only that set's key counts.
        for other in ("promote-refused-161", "promote-refused-16", "promote-refused160"):
            with self.subTest(other):
                self.assertEqual(self.decided(replace(s, open_reports={other})),
                                 [promoted(s, 160, (KW, KWIN, ARCH))])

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


class ResolutionTest(unittest.TestCase):
    def test_ok_means_nothing_unsatisfied(self):
        self.assertTrue(Resolution(True, []).ok)
        self.assertEqual(Resolution(False, ["qt6-base=6.12.1"]).unsatisfied, ["qt6-base=6.12.1"])
        for ok, unsatisfied in ((True, ["qt6-base=6.12.1"]), (False, [])):
            with self.subTest(ok=ok), self.assertRaises(ValueError):
                Resolution(ok, unsatisfied)


if __name__ == "__main__":
    unittest.main()
