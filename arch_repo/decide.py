# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The watch's decision: what it read (WatchState), what it does (Action), and build requests.

gather.state() reads Arch, GitHub and the candidate sets into a WatchState. decide() turns that
into actions and reads nothing else. A Build carries a BuildRequest. Its title() is the name
build.yml's run-name gives a run dispatched with its inputs():

    <kind> <target> <signing> kwin <kwin_tag> <kwin_commit> pf <pf_tag> <pf_commit>
    recipes <recipes_commit> live <live_set> expect <expect>

The words are separated by single spaces. An empty tag, live_set or expect is `-`, and expect is
in manifest.expect_text's form. GitHub omits an unsent input whose default is "" (R26), and the
run-name renders it exactly as a blank one. A run dispatched without recipes_commit builds
recipes.ref and is titled `recipes default`; parse_title() reads that as the recipes_ref it is
given (R18). The title holds every input, so a run matches a request only when it is the same
request: other tags at the same commits, or a rebuild of another live set, never match. A blank
or omitted pf_tag reads as no tag and never matches a request that names one. kind and target
are always the first two words; Task 6's titles, which lack the tags and live_set, do not parse.

decide() applies Task 11's rules in order. Rules 1 to 6 are here so far:
1. Approval: both owner tags verified on the set's commits, kwin-fusion at the version its fork
   tag gives, and the statuses promote.required() asks for, each checked by promote.verified(),
   the functions promote.sh uses, so the proposal and promote.sh's check cannot differ. A set
   that could otherwise be promoted, but has a needed status 90 days old or older, is reported
   (approval-expired-<set>).
2. Promotion: one approved set that passes what promote.sh checks again (eligibility), and
   without live only the owner's first selection. Live unsatisfied is a reason only as
   resolve.sh reports it (R60). A set promote.sh refused is not proposed again while its report
   promote-refused-<set> is open (R65; the promote job opens it, rule 10 resolves it).
2a. A set that can still be promoted and links what [extra] has moved past is rebuilt against
   [extra] (relink-<set>), unless a set of the same request covers it, needing no reason to
   promote (R64).
3. to 6. Live resolving does nothing, and neither does a move while a set is promoted in the
   same decision (R61). Else, with A2's held conflicts derived from [extra]'s versions: a Qt move
   rebuilds live's tags without a lane (rebuild-tag when a tag does not verify,
   record-refreshed-by-qt-rebuild for records it refreshes), a series move is held
   (held-series-<a.b>), and any other move builds live's sources for the lane (other-move).
No rule builds from a fork of another series than [extra]'s Plasma (R62, _in_extra_series).
"""

import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime

from .livegate import ARCH_LANE, pkgver
from .manifest import (
    KINDS, SIGNINGS, TARGETS, Approval, Manifest, RecordRow, Source, Sources, candidate_db,
    expect_text, link_gaps, parse_expect, same_sources, stale_records,
)
from .promote import Aged, names, required, verified
from .publish import DECIMAL, KWIN_REPO, PF_REPO, SHA, rule
from .tags import TagCheck, is_tag_name
from .versions import classify, upstream, vercmp

# The words of a title that name the value after them, by position.
_LABELS = {3: "kwin", 6: "pf", 9: "recipes", 11: "live", 13: "expect"}
_RECIPES = 10  # the position of the recipes commit


@dataclass(frozen=True)
class Resolution:
    """What resolve.sh printed for a set: ok, or its unsatisfied dependencies."""

    ok: bool
    unsatisfied: list[str]

    def __post_init__(self):
        if self.ok != (not self.unsatisfied):
            raise ValueError("a resolution is ok exactly when nothing is unsatisfied")


@dataclass(frozen=True)
class Status:
    """The newest commit status of one (repo, commit, context), as GitHub lists it."""

    state: str
    description: str | None
    target_url: str | None
    created_at: str  # 2026-12-11T06:00:00Z


@dataclass(frozen=True)
class Branch:
    """A candidate/<X.Y.Z>-pf<N> branch of the fork: its head and whether fork CI passed on it."""

    name: str
    commit: str
    fork_ci_ok: bool


@dataclass(frozen=True)
class Run:
    """One attempt of a build.yml run."""

    title: str
    status: str
    conclusion: str | None
    created_at: str  # 2026-12-11T06:00:00Z
    number: int
    attempt: int


@dataclass(frozen=True)
class WatchState:
    """Everything decide() reads (Task 11, gather.state)."""

    now: datetime
    live: Manifest | None
    live_previous: Manifest | None  # the newest live-<P> release older than live
    current: dict[str, int]  # candidates database to the set it holds
    candidates: dict[int, Manifest]  # verified repository-key candidates only
    binding_errors: dict[int, str]
    acknowledged: set[int]
    artifact_ok: dict[int, bool]
    live_resolution: Resolution | None
    first_promote: int | None
    candidate_resolution: dict[int, Resolution]
    records_table: dict[str, list[RecordRow]]  # by recipes commit
    extra_versions: dict[str, str | None]
    testing_versions: dict[str, str | None]
    statuses: dict[tuple[str, str, str], Status]  # (repo, commit, context)
    tags: dict[tuple[str, str, str], TagCheck]  # (repo, tag, commit)
    branches: list[Branch]
    discovery_floor: str | None
    pf_release: Source
    runs: list[Run]
    recipes_ref: str
    open_reports: set[str]


@dataclass(frozen=True)
class BuildRequest:
    """A dispatch of build.yml. Construction refuses a kind, target or signing build.yml does
    not offer, a short commit, a tag that is no tag name, live_set on anything but a rebuild or
    missing on one, and what the title cannot carry: another repository, expect not in upstream
    form."""

    kind: str
    target: str
    signing: str
    kwin: Source  # archledger/kwin; the tag is kwin_tag
    pf: Source  # archledger/plasma-fusion; the tag is pf_tag, None when blank or omitted
    recipes: str  # a commit
    expect: dict[str, str]
    live_set: int | None  # a rebuild's live set; None for a candidate

    def __post_init__(self):
        for value, allowed in ((self.kind, KINDS), (self.target, TARGETS),
                               (self.signing, SIGNINGS)):
            if value not in allowed:
                raise ValueError(f"{value!r} is not one of {list(allowed)}")
        for source, repo in ((self.kwin, KWIN_REPO), (self.pf, PF_REPO)):
            if not isinstance(source, Source) or source.repo != repo:
                raise ValueError(f"build.yml builds {repo}, not {source!r}")
            if source.tag is not None and not (isinstance(source.tag, str)
                                               and is_tag_name(source.tag)):
                raise ValueError(f"{source.tag!r} is not a tag name")
        for commit in (self.kwin.commit, self.pf.commit, self.recipes):
            if not (isinstance(commit, str) and SHA.fullmatch(commit)):
                raise ValueError(f"{commit!r} is not a full commit (40 lowercase hex)")
        live_set = self.live_set
        if live_set is not None and not (type(live_set) is int and live_set > 0):
            raise ValueError(f"live_set {live_set!r} is not a positive set number")
        if (self.kind == "rebuild") != (live_set is not None):
            raise ValueError("a rebuild names the live set it rebuilds, and only a rebuild does")
        if not isinstance(self.expect, dict) or parse_expect(expect_text(self.expect)) != (
                self.expect):
            raise ValueError(f"expect {self.expect!r} is not package names to upstream versions")

    def inputs(self) -> dict[str, str]:
        """build.yml's inputs for this request. An empty one is left out, as GitHub leaves out
        an unsent one."""
        values = {"kind": self.kind, "target": self.target, "signing": self.signing,
                  "kwin_tag": self.kwin.tag or "", "kwin_commit": self.kwin.commit,
                  "pf_tag": self.pf.tag or "", "pf_commit": self.pf.commit,
                  "recipes_commit": self.recipes, "expect": expect_text(self.expect),
                  "live_set": "" if self.live_set is None else str(self.live_set)}
        return {key: value for key, value in values.items() if value}

    def title(self) -> str:
        """build.yml's run-name for inputs()."""
        live = "-" if self.live_set is None else str(self.live_set)
        return " ".join((self.kind, self.target, self.signing,
                         "kwin", self.kwin.tag or "-", self.kwin.commit,
                         "pf", self.pf.tag or "-", self.pf.commit,
                         "recipes", self.recipes, "live", live,
                         "expect", expect_text(self.expect) or "-"))


def parse_title(title: str, recipes_ref: str) -> BuildRequest:
    """The request a build.yml run's TITLE names, `recipes default` read as RECIPES_REF.
    ValueError for any text title() would not write."""
    words = title.split(" ")
    if len(words) < 15 or any(words[i] != label for i, label in _LABELS.items()):
        raise ValueError(f"not a build request title: {title!r}")
    kind, target, signing, _, kwin_tag, kwin, _, pf_tag, pf, _, recipes, _, live, _ = words[:14]
    expect = " ".join(words[14:])
    if not (live == "-" or DECIMAL.fullmatch(live)):
        raise ValueError(f"live {live!r} is not a set number or -")
    request = BuildRequest(
        kind, target, signing,
        Source(KWIN_REPO, kwin, None if kwin_tag == "-" else kwin_tag),
        Source(PF_REPO, pf, None if pf_tag == "-" else pf_tag),
        recipes_ref if recipes == "default" else recipes,
        {} if expect == "-" else parse_expect(expect),
        None if live == "-" else int(live))
    words[_RECIPES] = request.recipes
    if request.title() != " ".join(words):
        raise ValueError(f"not a build request title in its one form: {title!r}")
    return request


@dataclass(frozen=True)
class Promote:
    """Promote set N, with the complete rule 1 evidence promote.sh checks again (R17)."""

    set: int
    approval: list[Approval]


@dataclass(frozen=True)
class Build:
    request: BuildRequest


@dataclass(frozen=True)
class Report:
    """Open or update the watch's issue KEY."""

    key: str
    title: str
    body: str


@dataclass(frozen=True)
class Resolve:
    """Close the watch's issue KEY: its condition has cleared."""

    key: str


Action = Promote | Build | Report | Resolve


def decide(state: WatchState) -> list[Action]:
    """The actions for STATE, from STATE alone, in rule order: rule 1's reports, rule 2's
    Promote, rule 2a's relinks, then rules 4 to 6 for live. It reads nothing else and changes
    nothing in STATE (vercmp and lib/rules.sh only compute)."""
    sets = _usable(state)
    verdicts = {c.set: _approval(state, c) for c in sets}
    actions: list[Action] = _expired(state, sets, verdicts)
    promote = _promotion(state, sets, verdicts)
    if promote is not None:
        actions.append(promote)
    actions += _relinks(state, sets, verdicts)
    actions += _live_moves(state, promoted=promote is not None)
    return actions


# --- What every rule reads ---

_SERIES_MAX = re.compile(r"([0-9]+)\.([0-9]+)\.80")
_SERIES = re.compile(r"([0-9]+)\.([0-9]+)(?:\.|$)")


def _series(version: str) -> tuple[int, int] | None:
    """X.Y of a version, its epoch and pkgrel dropped: 6.8.4.pf2 and 1:6.8.4-2 give (6, 8)."""
    m = _SERIES.match(upstream(version).split(":")[-1])
    return (int(m[1]), int(m[2])) if m else None


def _in_extra_series(state: WatchState, fork: str) -> bool:
    """R62: whether a Build from a fork at kwin-fusion pkgver FORK may be requested: its series,
    X.Y of FORK, is [extra]'s Plasma series, X.Y of plasma-workspace. Not when [extra] has no
    plasma-workspace or either is no X.Y version. Every rule that builds asks this."""
    workspace = state.extra_versions.get("plasma-workspace")
    return (workspace is not None and _series(fork) is not None
            and _series(fork) == _series(workspace))


@dataclass(frozen=True)
class _Verdict:
    """Rule 1 for one set: its evidence when approved, else None, and the required statuses that
    would approve but are 90 days old or older."""

    approval: list[Approval] | None
    aged: list[tuple[str, str, str]]


def _usable(state: WatchState) -> list[Manifest]:
    """The sets any rule may use, by number: repository-key candidates with no binding error.
    gather keeps only these; a rejected set or a throwaway never counts (rules 2 to 8)."""
    return [c for _, c in sorted(state.candidates.items())
            if c.signing == "repo" and c.kind == "candidate"
            and c.set not in state.binding_errors]


def _fork_pkgver(tag: str) -> str | None:
    """kwin-fusion's pkgver for the fork tag TAG (lib/rules.sh pf_pkgver_of_tag, as Task 7
    builds it), or None for a tag that is no fork release tag."""
    try:
        return rule("pf_pkgver_of_tag", tag)
    except subprocess.CalledProcessError:
        return None


def _fork_order(c: Manifest, live: Manifest) -> int:
    """vercmp of C's kwin-fusion pkgver with live's."""
    return vercmp(pkgver(c, "kwin-fusion"), pkgver(live, "kwin-fusion"))


def _not_older_fork(c: Manifest, live: Manifest | None) -> bool:
    """No fork downgrade: C's kwin-fusion is newer than live's, or the same version under live's
    exact fork tag (neither a higher pkgrel nor other tag text makes a fork update)."""
    if live is None:
        return True
    order = _fork_order(c, live)
    return order > 0 or (order == 0 and c.sources.kwin.tag == live.sources.kwin.tag)


def _current(state: WatchState, c: Manifest) -> bool:
    return state.current.get(candidate_db(c.target)) == c.set


def _candidate_request(sources: Sources) -> BuildRequest:
    """A candidate of these three commits and both tags, built against [extra]."""
    return BuildRequest("candidate", "extra", "repo", sources.kwin, sources.plasma_fusion,
                        sources.recipes.commit, {}, None)


def _live_unsatisfied(state: WatchState) -> list[str] | None:
    """What live lacks in [extra], for classifying its move (rules 3 to 6; A1, A2): resolve.sh's
    unsatisfied dependencies, then NAME>=E:MAX for each of live's held conflicts whose [extra]
    version reaches it (MAX is pins.bounds[1], E: only for a member in pins.epoch; pacman's print
    mode cannot see conflicts). Rule 2 reads resolve.sh's list alone (R60). None without live or
    its resolution, or when [extra] was not asked for a held member: then live's move is
    unknown."""
    live, resolution = state.live, state.live_resolution
    if live is None or resolution is None:
        return None
    out = list(resolution.unsatisfied)
    high, epochs = live.pins["bounds"][1], live.pins["epoch"]
    for name in live.pins["plasma_held_conflicts"]:
        if name not in state.extra_versions:
            return None
        available = state.extra_versions[name]
        bound = f"{epochs[name]}:{high}" if name in epochs else high
        if available is not None and vercmp(available, bound) >= 0:
            out.append(f"{name}>={bound}")
    return out


# --- Rule 1: approved ---

def _approval(state: WatchState, c: Manifest) -> _Verdict:
    """Rule 1 for C: both owner tags ok on its commits, kwin-fusion at its fork tag's version, an
    equal fork version only under live's exact tag, and each status promote.required() asks for
    verified as promote.sh verifies it (newest only, success, Arch set=<C>, 0 <= age < 90 days).
    """
    none = _Verdict(None, [])
    sources, live = c.sources, state.live
    for source in (sources.kwin, sources.plasma_fusion):
        # A set without a tag has no TagCheck: gather checks (repo, tag, commit) of named tags.
        check = state.tags.get((source.repo, source.tag, source.commit))
        if check is None or not check.ok:
            return none
    if _fork_pkgver(sources.kwin.tag) != pkgver(c, "kwin-fusion"):
        return none
    fork_update = False
    if live is not None:
        order = _fork_order(c, live)
        if order == 0 and sources.kwin.tag != live.sources.kwin.tag:
            return none
        fork_update = order > 0
    evidence, aged, approved = [], [], True
    for key, description in required(c, live, fork_update).items():
        newest = state.statuses.get(key)
        try:
            if newest is None:
                raise ValueError(f"no {key[2]} status on {key[0]}@{key[1]}")
            evidence.append(verified(key, description, asdict(newest), state.now))
        except Aged:
            aged.append(key)
            approved = False
        except ValueError:
            approved = False
    return _Verdict(evidence if approved else None, aged)


def _promotable(state: WatchState, c: Manifest) -> bool:
    """Whether C could still reach live by rule 2, apart from approval and what it needs of
    [extra]: not a Plasma beta, its artifact there, and with live above it without a fork
    downgrade."""
    live = state.live
    return (c.target != "kde-unstable" and state.artifact_ok.get(c.set) is True
            and (live is None or (c.set > live.set and _not_older_fork(c, live))))


def _expired(state: WatchState, sets: list[Manifest],
             verdicts: dict[int, _Verdict]) -> list[Report]:
    """Rule 1's report for a set whose tags are ok and artifact is there, but which a status 90
    days old or older keeps from promotion (pre-flight R17)."""
    out = []
    for c in sets:
        aged = verdicts[c.set].aged
        if not aged or not _promotable(state, c):
            continue
        lines = [f"- {context} on {repo}@{commit}, created "
                 f"{state.statuses[repo, commit, context].created_at}"
                 for repo, commit, context in aged]
        out.append(Report(
            f"approval-expired-{c.set}", f"Set {c.set} waits for a lane rerun",
            f"Set {c.set} has both owner tags and its artifact, but these results are 90 days "
            "old or older, and a promotion uses only results younger than that (R17):\n"
            + "\n".join(lines)
            + f"\n\nRerun each lane on that commit. Set {c.set} is not promoted until then."))
    return out


# --- Rule 2: promote ---

def promote_refused(number: int) -> str:
    """The key of the report the promote job opens when promote.sh refuses set NUMBER, and rule
    10 resolves: promote-refused-<set>. While it is open, rule 2 leaves the set out (R65)."""
    return f"promote-refused-{number}"


def _eligible(state: WatchState, c: Manifest, reason: bool = True) -> bool:
    """Rule 2 for C, apart from approval and the owner's first selection, as promote.sh checks
    it again: not a Plasma beta, its artifact there, resolving from its own database, its
    records table, an [extra] version for every name asked for it, no link gap, plasma-workspace
    at least its Plasma, no stale record, and with live no fork downgrade and above live. With
    REASON and live also: live's resolution, live's table and a result for each of live's names
    (None is data), and a reason: a fork update, other source commits, live unsatisfied as
    resolve.sh reports it, or stale live records. A2's derived held conflicts are no reason
    (R60), as in promote.eligibility. Rule 2a's suppression asks without REASON (R64)."""
    live, versions = state.live, state.extra_versions
    if c.target == "kde-unstable" or state.artifact_ok.get(c.set) is not True:
        return False
    resolution = state.candidate_resolution.get(c.set)
    rows = state.records_table.get(c.sources.recipes.commit)
    if resolution is None or not resolution.ok or rows is None:
        return False
    if any(versions.get(name) is None for name in names(c, rows)):
        return False
    gaps = link_gaps(c, versions)
    if gaps.behind or gaps.past or vercmp(c.pins["plasma"], versions["plasma-workspace"]) > 0:
        return False
    if stale_records(c, rows, versions):
        return False
    if live is None:
        return True
    if not _not_older_fork(c, live) or c.set <= live.set:
        return False
    if not reason:
        return True
    live_rows = state.records_table.get(live.sources.recipes.commit)
    resolution = state.live_resolution
    if (resolution is None or live_rows is None
            or any(name not in versions for name in names(live, live_rows))):
        return False
    return (_fork_order(c, live) > 0 or not same_sources(c, live)
            or bool(resolution.unsatisfied) or bool(stale_records(live, live_rows, versions)))


def _promotion(state: WatchState, sets: list[Manifest],
               verdicts: dict[int, _Verdict]) -> Promote | None:
    """Rule 2: one approved, eligible set, and without live only the owner's first selection.
    A set whose promote-refused-<set> report is open is left out (R65). Of several, the newest
    fork (vercmp), then the highest set number."""
    best = None
    for c in sets:
        evidence = verdicts[c.set].approval
        if evidence is None or (state.live is None and state.first_promote != c.set):
            continue
        if promote_refused(c.set) in state.open_reports or not _eligible(state, c):
            continue
        if best is None or vercmp(pkgver(c, "kwin-fusion"), pkgver(best[0], "kwin-fusion")) >= 0:
            best = (c, evidence)
    return None if best is None else Promote(best[0].set, best[1])


# --- Rule 2a: what a candidate links and [extra] ---

def _relinks(state: WatchState, sets: list[Manifest],
             verdicts: dict[int, _Verdict]) -> list[Action]:
    """For each set that can still be promoted (rule 2's limits, and current in its database or
    approved) and links what [extra] has moved past: a candidate of its three commits and both
    tags against [extra], and its report. Only a set S of the same request suppresses both: S
    current or approved, and passing rule 2's checks (not first selection) with no link gap, but
    needing no reason to promote (R64): a relink of live's own sources has none, and must still
    cover its request. A set only behind [extra] waits, and so does one whose fork is of another
    series than [extra]'s Plasma (R62)."""
    out: list[Action] = []
    for c in sets:
        if not (_promotable(state, c)
                and (_current(state, c) or verdicts[c.set].approval is not None)):
            continue
        past = link_gaps(c, state.extra_versions).past
        if not past or not _in_extra_series(state, pkgver(c, "kwin-fusion")) or any(
                s.sources == c.sources
                and (_current(state, s) or verdicts[s.set].approval is not None)
                and _eligible(state, s, reason=False) for s in sets):
            continue
        request = _candidate_request(c.sources)
        lines = [f"- {name}: set {c.set} links {built}, [extra] has {available}"
                 for name, built, available in past]
        out += [Build(request), Report(
            f"relink-{c.set}", f"Set {c.set} is rebuilt against [extra]",
            f"[extra] has moved past what set {c.set} links, and will not come back:\n"
            + "\n".join(lines)
            + f"\n\nRequested: {request.title()}\nThe new set reaches live only through rule 1: "
            "its Arch lane and the owner's tags.")]
    return out


# --- Rules 3 to 6: live in [extra] ---

def _live_moves(state: WatchState, promoted: bool) -> list[Action]:
    """Rules 3 to 6. Live resolving (no unsatisfied dependency and no held conflict reached), an
    unknown move, or a promotion in the same decision (rule 4, R61) leaves live's move alone.
    Else by versions.classify: a series move is held and reported (rule 5). A Qt move rebuilds
    live's tags (rule 4) and any other move builds live's sources as a candidate for the lane
    (rule 6), when live's fork is of [extra]'s Plasma series (R62). Rule 4's report on a
    rebuild's refreshed records is checked on every run."""
    live = state.live
    if live is None:
        return []
    out: list[Action] = []
    unsatisfied = _live_unsatisfied(state)
    if unsatisfied and not promoted:
        move = classify(unsatisfied, live.pins)
        builds = _in_extra_series(state, pkgver(live, "kwin-fusion"))
        if move == "series":
            out.append(_held_series(live, unsatisfied))
        elif move == "qt" and builds:
            out += _qt_rebuild(state)
        elif move == "other" and builds:
            request = _candidate_request(live.sources)
            out += [Build(request), Report(
                "other-move", f"Arch moved what live set {live.set} depends on",
                f"Live set {live.set} is unsatisfied in [extra], outside its Qt and Plasma "
                "series pins:\n" + "\n".join(f"- {dep}" for dep in unsatisfied)
                + f"\n\nRequested: {request.title()}\nIt keeps live's tags and reaches live only "
                "through its Arch lane (rule 1).")]
    refreshed = _refreshed(state)
    if refreshed is not None and all(getattr(a, "key", None) != refreshed.key for a in out):
        out.append(refreshed)
    return out


def _qt_rebuild(state: WatchState) -> list[Action]:
    """Rule 4: a rebuild of live's signed tags on live's commits, with live_set, live's recipes
    and expect naming exactly live's Qt modules at [extra]'s upstream versions (A3). A tag that
    does not verify is reported instead. Incomplete data, or [extra] at live's own Qt (which
    check-rebuild.sh refuses), does nothing. A stale live record the rebuild refreshes without
    its lane is reported (R15)."""
    live, versions = state.live, state.extra_versions
    sources = live.sources
    failed = []
    for source in (sources.kwin, sources.plasma_fusion):
        check = state.tags.get((source.repo, source.tag, source.commit))
        if check is None or not check.ok:
            why = check.reason if check else "not checked"
            failed.append(f"- {source.repo} {source.tag} on {source.commit}: {why}")
    if failed:
        return [Report(
            "rebuild-tag", f"Live set {live.set}'s Qt rebuild waits for its tags",
            "Qt moved in [extra], and a Qt rebuild is built from live's own signed tags, each on "
            "the commit live was built from. These do not verify:\n" + "\n".join(failed)
            + "\n\nNo rebuild is requested until they do.")]
    modules = live.pins["qt_modules"]
    rows = state.records_table.get(sources.recipes.commit)
    if (rows is None or any(versions.get(m) is None for m in modules)
            or any(row.package not in versions for row in rows if row.mode == "exact")):
        return []
    expect = {m: upstream(versions[m]) for m in modules}
    if all(expect[m] == live.built_against[m] for m in modules):
        return []
    request = BuildRequest("rebuild", "extra", "repo", sources.kwin, sources.plasma_fusion,
                           sources.recipes.commit, expect, live.set)
    out: list[Action] = [Build(request)]
    stale = stale_records(live, rows, versions)
    if stale:
        out.append(Report(
            "record-refreshed-by-qt-rebuild",
            f"The Qt rebuild of live set {live.set} refreshes records without their lane",
            "Built against [extra], the Qt rebuild also refreshes these records, published "
            "without their Arch lane (R15):\n"
            + "\n".join(f"- {part} {key}: live records {recorded}, [extra] has {available}"
                        for part, key, recorded, available in stale)
            + f"\n\nRequested: {request.title()}\nThe Arch lane runs on the published set; this "
            "report stays open until it passes there."))
    return out


def _refreshed(state: WatchState) -> Report | None:
    """Rule 4 after publication: live is a rebuild, an exact record of it differs from
    live_previous's, and the newest full-profile/arch on live's fork commit is not success
    set=<live.set>."""
    live, previous = state.live, state.live_previous
    if live is None or previous is None or live.kind != "rebuild":
        return None
    rows = state.records_table.get(live.sources.recipes.commit)
    if rows is None:
        return None
    changed = []
    for row in rows:
        if row.mode != "exact":
            continue
        for part in (live.records if row.part == "*" else [row.part]):
            ours, before = (m.records.get(part, {}).get(row.key) for m in (live, previous))
            if ours is not None and ours != before:
                changed.append(f"- {part} {row.key}: {before or 'none'} in live set "
                               f"{previous.set}, {ours} in rebuild {live.set}")
    kwin = live.sources.kwin
    lane = state.statuses.get((kwin.repo, kwin.commit, ARCH_LANE))
    if not changed or (lane is not None and lane.state == "success"
                       and lane.description == f"set={live.set}"):
        return None
    return Report(
        "record-refreshed-by-qt-rebuild",
        f"Live set {live.set}'s refreshed records wait for their Arch lane",
        f"Live set {live.set}, a Qt rebuild, changed these records without their Arch lane (R15):"
        "\n" + "\n".join(changed)
        + f"\n\nThis stays open until {ARCH_LANE} passes with set={live.set} on "
        f"{kwin.repo}@{kwin.commit}.")


def _held_series(live: Manifest, unsatisfied: list[str]) -> Report:
    """Rule 5: Report(held-series-<a.b>), a.b the series after live's bound X.Y.80."""
    low, high = live.pins["bounds"]
    m = _SERIES_MAX.fullmatch(high)
    series = f"{m[1]}.{int(m[2]) + 1}" if m else high
    return Report(
        f"held-series-{series}", f"Plasma {series} is held until an approved release",
        f"Live set {live.set} holds Plasma at {low} or later, below {high}, and Arch has moved "
        "on:\n" + "\n".join(f"- {dep}" for dep in unsatisfied)
        + "\n\nUsers stay on the series until a release that passed the lanes, with the owner's "
        "tags, is promoted (rule 2).")
