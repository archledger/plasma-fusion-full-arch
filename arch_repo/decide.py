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

decide() applies Task 11's rules in order:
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
   (held-series-<a.b>), and any other move builds live's sources for the lane (other-move),
   unless a set covers that request as rules 7 and 8 cover (R63), but able to go live now: not
   one only waiting for [extra] (R69).
7. Recovery: binding-<R> for each binding error not acknowledged; a fresh candidate against
   [extra] for a verified set that needs one (its artifact expired, or approved and failing to
   resolve or not above live, or a newer fork at live's commits the lane cannot retest), the
   highest set of each request, unless a set covers it (relane-<set>).
7a. Record moves: a stale exact record of live builds live's sources against [extra], or
   ahead against testing, unless a holder covers it (record-move-<part>).
8. Discovery: a green candidate/<X.Y.Z>-pf<N> branch above live's fork (or the floor without
   live) builds its head with the tag its name gives.
8a. One candidate at a time per candidates database: the proposals of rules 6, 7a, 2a, 7 and
   8, in that priority, then the newest fork; the winner is chosen before rule 9 and before
   coverage by a set awaiting its lane, and nothing falls through behind it (deferred-<db>); a
   request an approved set covers is passed over (R68). A request several rules propose takes
   the target and the cover of the highest-priority one (R70).
9. A Build already in flight is dropped, and one that failed less than 6 hours ago is reported
   instead (build-failed-<hash>).
10. Resolve each open report the watch owns once its condition is read as cleared.
No rule builds from a fork of another series than [extra]'s Plasma (R62, _in_extra_series).
"""

import hashlib
import re
import subprocess
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta
from functools import cache, cmp_to_key

from .livegate import ARCH_LANE, pkgver
from .manifest import (
    DB_BETA, DB_CANDIDATES, KINDS, PARTS, SIGNINGS, TARGETS, Approval, Manifest, RecordRow,
    Source, Sources, candidate_db, expect_text, link_gaps, parse_expect, same_sources,
    stale_records,
)
from .promote import Aged, created, names, required, verified
from .publish import DECIMAL, KWIN_REPO, PF_REPO, SHA, rule
from .tags import TagCheck, is_tag_name
from .versions import classify, parse_dep, upstream, vercmp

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
    """One attempt of a build.yml run. Any status but completed is in flight, and any conclusion
    but success is no success (R59). updated_at is when it completed, once it has (R56)."""

    title: str
    status: str
    conclusion: str | None
    created_at: str  # 2026-12-11T06:00:00Z
    updated_at: str
    number: int
    attempt: int


@dataclass(frozen=True)
class WatchState:
    """Everything decide() reads (Task 11, gather.state)."""

    now: datetime
    live: Manifest | None
    # The newest live-<P> release older than live that is no Qt rebuild (R79), read when live is
    # a rebuild; rule 4's report compares live's records with it.
    live_previous: Manifest | None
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
    Promote, rule 2a's relinks, rules 4 to 6 for live, rule 7's binding reports and recoveries,
    rule 7a's record moves, rule 8's discoveries, rule 8a's deferrals, then rule 10's Resolves.
    Candidate builds are proposals until rule 8a schedules them and rule 9 filters them; a
    Build or rule 9's report stands where its request was first proposed. It reads nothing else
    and changes nothing in STATE (vercmp and lib/rules.sh only compute)."""
    sets = _usable(state)
    verdicts = {c.set: _approval(state, c) for c in sets}
    items: list = _expired(state, sets, verdicts)
    promote = _promotion(state, sets, verdicts)
    promoted = None
    if promote is not None:
        items.append(promote)
        promoted = state.candidates[promote.set]
    items += _relinks(state, sets, verdicts, promoted)
    moves = _live_moves(state, sets, verdicts, promoted)
    items += moves.items
    record = _record_moves(state, sets, verdicts, moves.rebuilding, promoted)
    items += _recoveries(state, sets, verdicts, record.pending, items, promoted)
    items += record.items
    items += _discoveries(state, sets, verdicts, record.pending, promoted)
    actions = _schedule(state, items)
    unknown = moves.unknown | record.unknown
    return actions + _resolutions(state, actions, sets, unknown)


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


@cache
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


def _candidate_request(sources: Sources, target: str = "extra") -> BuildRequest:
    """A candidate of these three commits and both tags, built against TARGET."""
    return BuildRequest("candidate", target, "repo", sources.kwin, sources.plasma_fusion,
                        sources.recipes.commit, {}, None)


def _approved(verdicts: dict, s: Manifest) -> bool:
    return verdicts[s.set].approval is not None


@dataclass(frozen=True)
class _Proposal:
    """A candidate Build a rule asks for (rule 8a): RULE (6, 7a, 2a, 7 or 8), the request, the
    kwin-fusion pkgver of its fork, why it needs no Build (a set covers it under its own rule)
    or None, why it must wait whatever else is built (rule 7's record-move deferral) or None,
    and whether its cover reserves the database: only sets current in it and unapproved,
    awaiting their lane, cover it (R68). An approved set is promoted from its artifact (R7)."""

    rule: str
    request: BuildRequest
    fork: str
    covered: str | None
    deferred: str | None = None
    reserves: bool = False

    @property
    def inputs(self) -> tuple:
        """The three commits and both tag inputs: the same inputs are one request (rule 8a)."""
        r = self.request
        return r.kwin.commit, r.kwin.tag, r.pf.commit, r.pf.tag, r.recipes


def _covering(state: WatchState, sets: list[Manifest], verdicts: dict, sources: Sources,
              waiting: bool = True) -> tuple[str | None, bool]:
    """Rules 7 and 8's coverage, also rule 6's (R63): why a set covers a candidate request of
    SOURCES (its three commits and both tags), or None, and whether that cover reserves the
    database: no approved set covers it, only one current and awaiting its lane (R68). Without
    WAITING (rule 6, R69) no set may cover while it only waits for [extra]."""
    cover = [s for s in sets if _covers(state, s, verdicts, sources, waiting)]
    approved = [s for s in cover if _approved(verdicts, s)]
    if approved:
        return f"set {approved[0].set} (approved) covers it", False
    if cover:
        return f"set {cover[0].set} (current, awaiting its lane) covers it", True
    return None, False


def _covers(state: WatchState, s: Manifest, verdicts: dict, sources: Sources,
            waiting: bool) -> bool:
    """Whether set S covers a request of SOURCES: S has a verified binding (the caller's sets are
    those), its artifact, and with live no fork downgrade and S.set > live.set; it is current in
    its database or approved, and no promote-refused-<S> report is open (R67). Otherwise
    eligible under rule 2, without its reason or the owner's selection: resolving from its own
    database, its records table, an [extra] result for every name asked for it, no link gap and
    no stale record. With WAITING (rules 7 and 8 alone; not rule 6, R69) a testing or beta set
    may instead only wait for [extra]: a resolution failing only on what [extra] has not reached
    (_waits_to_resolve, R78), links behind with none past, its Plasma ahead of plasma-workspace,
    and records ahead of [extra] (built against what testing has); a record behind [extra] is
    stale."""
    live, versions = state.live, state.extra_versions
    if (s.sources != sources or state.artifact_ok.get(s.set) is not True
            or promote_refused(s.set) in state.open_reports
            or (live is not None and (s.set <= live.set or not _not_older_fork(s, live)))):
        return False
    if not (_current(state, s) or _approved(verdicts, s)):
        return False
    waits = waiting and s.target in ("testing", "kde-unstable")
    rows = state.records_table.get(s.sources.recipes.commit)
    if rows is None or not _resolving(state, s, waits):
        return False
    asked = names(s, rows)
    if any(name not in versions for name in asked) or any(
            versions[name] is None for name in asked if name not in s.linked):
        return False
    gaps = link_gaps(s, versions)
    if gaps.past or (gaps.behind and not waits) or (
            vercmp(s.pins["plasma"], versions["plasma-workspace"]) > 0 and not waits):
        return False
    return not any(not (waits and vercmp(recorded, available) > 0)
                   for _, _, recorded, available in stale_records(s, rows, versions))


def _resolving(state: WatchState, s: Manifest, waits: bool) -> bool:
    """Whether S resolves against [extra], or with WAITS only waits for it (R78); no resolution
    is no ok."""
    resolution = state.candidate_resolution.get(s.set)
    return resolution is not None and (resolution.ok or (waits and _waits_to_resolve(state, s)))


def _waits_to_resolve(state: WatchState, s: Manifest) -> bool:
    """R78: whether S's failed resolution against [extra] (gather resolves every set there) is
    only a wait for [extra]: each unsatisfied entry is NAME OP VER (versions.parse_dep), NAME a
    package S links or one of its Qt modules, and [extra]'s upstream version of NAME exists and is
    older than VER. Any other entry, or one that does not parse, is a failure."""
    resolution = state.candidate_resolution.get(s.set)
    if resolution is None or resolution.ok:
        return False
    for text in resolution.unsatisfied:
        try:
            dep = parse_dep(text)
        except ValueError:
            return False
        available = state.extra_versions.get(dep.name)
        if (dep.version is None or available is None
                or (dep.name not in s.linked and dep.name not in s.pins["qt_modules"])
                or vercmp(upstream(available), dep.version) >= 0):
            return False
    return True


def _kept(promoted: Manifest | None, fork: str, tag: str | None) -> bool:
    """Rule 8a: whether a candidate Build of fork FORK under TAG is still wanted when PROMOTED
    is promoted in the same decision: not older than its fork, and equal only under its tag.
    Without a promotion, every Build is."""
    if promoted is None:
        return True
    order = vercmp(fork, pkgver(promoted, "kwin-fusion"))
    return order > 0 or (order == 0 and tag == promoted.sources.kwin.tag)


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

def _relinks(state: WatchState, sets: list[Manifest], verdicts: dict[int, _Verdict],
             promoted: Manifest | None) -> list:
    """For each set that can still be promoted (rule 2's limits, and current in its database or
    approved) and links what [extra] has moved past: a candidate of its three commits and both
    tags against [extra], and its report. Only a set S of the same request suppresses both: S
    current or approved, and passing rule 2's checks (not first selection) with no link gap, but
    needing no reason to promote (R64): a relink of live's own sources has none, and must still
    cover its request; and without an open promote-refused-<S> report (R76, as R67). A
    suppressed relink stays a proposal, covered, for rule 8a. A set only behind [extra] waits,
    and so does one whose fork is of another series than [extra]'s Plasma (R62) or older than a
    fork promoted in the same decision (rule 8a)."""
    out: list = []
    for c in sets:
        if not (_promotable(state, c)
                and (_current(state, c) or verdicts[c.set].approval is not None)):
            continue
        past = link_gaps(c, state.extra_versions).past
        fork = pkgver(c, "kwin-fusion")
        if (not past or not _in_extra_series(state, fork)
                or not _kept(promoted, fork, c.sources.kwin.tag)):
            continue
        request = _candidate_request(c.sources)
        cover = [s for s in sets if s.sources == c.sources
                 and (_current(state, s) or verdicts[s.set].approval is not None)
                 and promote_refused(s.set) not in state.open_reports
                 and _eligible(state, s, reason=False)]
        if cover:
            out.append(_Proposal("2a", request, fork, f"set {cover[0].set} is that relink",
                                 reserves=not any(_approved(verdicts, s) for s in cover)))
            continue
        lines = [f"- {name}: set {c.set} links {built}, [extra] has {available}"
                 for name, built, available in past]
        out += [_Proposal("2a", request, fork, None), Report(
            f"relink-{c.set}", f"Set {c.set} is rebuilt against [extra]",
            f"[extra] has moved past what set {c.set} links, and will not come back:\n"
            + "\n".join(lines)
            + f"\n\nRequested: {request.title()}\nThe new set reaches live only through rule 1: "
            "its Arch lane and the owner's tags.")]
    return out


# --- Rules 3 to 6: live in [extra] ---

@dataclass(frozen=True)
class _Moves:
    """Rules 3 to 6: their actions and proposals; whether rule 4 requests a rebuild; the reports
    whose condition could not be read (rule 10 leaves them open)."""

    items: list
    rebuilding: bool
    unknown: frozenset[str]


_LIVE_MOVE_REPORTS = frozenset({"held-series", "other-move", "rebuild-tag"})
_REFRESHED = "record-refreshed-by-qt-rebuild"


def _live_moves(state: WatchState, sets: list[Manifest], verdicts: dict,
                promoted: Manifest | None) -> _Moves:
    """Rules 3 to 6. Live resolving (no unsatisfied dependency and no held conflict reached), an
    unknown move, or a promotion in the same decision (rule 4, R61) leaves live's move alone.
    Else by versions.classify: a series move is held and reported (rule 5). A Qt move rebuilds
    live's tags (rule 4; rule 9 applies) and any other move proposes live's sources as a
    candidate for the lane (rule 6), covered as rules 7 and 8 cover (R63), when live's fork is of
    [extra]'s Plasma series (R62). Rule 4's report on a rebuild's refreshed records is checked on
    every run."""
    live = state.live
    if live is None:
        return _Moves([], False, frozenset())
    out: list = []
    rebuilding = False
    unsatisfied = _live_unsatisfied(state)
    unknown = set()
    if unsatisfied is None:
        unknown |= _LIVE_MOVE_REPORTS | {_REFRESHED}
    if state.records_table.get(live.sources.recipes.commit) is None:
        unknown.add(_REFRESHED)
    if unsatisfied and promoted is None:
        move = classify(unsatisfied, live.pins)
        fork = pkgver(live, "kwin-fusion")
        builds = _in_extra_series(state, fork)
        if move == "series":
            out.append(_held_series(live, unsatisfied))
        elif move == "qt" and builds:
            rebuild = _qt_rebuild(state)
            rebuilding = bool(rebuild) and isinstance(rebuild[0], Build)
            if rebuilding:
                rebuild[0] = _dispatch(state, rebuild[0].request)
            out += [a for a in rebuild if a is not None]
        elif move == "other" and builds:
            request = _candidate_request(live.sources)
            # R69: the cover must be able to go live now, so it may not wait for [extra].
            covered, reserves = _covering(state, sets, verdicts, live.sources, waiting=False)
            out += [_Proposal("6", request, fork, covered, reserves=reserves), Report(
                "other-move", f"Arch moved what live set {live.set} depends on",
                f"Live set {live.set} is unsatisfied in [extra], outside its Qt and Plasma "
                "series pins:\n" + "\n".join(f"- {dep}" for dep in unsatisfied)
                + f"\n\nRequested: {request.title()}\nIt keeps live's tags and reaches live only "
                "through its Arch lane (rule 1).")]
    refreshed = _refreshed(state)
    if refreshed is not None and all(getattr(a, "key", None) != refreshed.key for a in out):
        out.append(refreshed)
    return _Moves(out, rebuilding, frozenset(unknown))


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


# --- Rule 7: qualify a fresh candidate ---

def _binding_reports(state: WatchState) -> list[Report]:
    """Report(binding-<R>) for each binding error not acknowledged by an exact match of its
    reviewed abandonment (gather's acknowledged). It never replays the set's manifest, recipes
    or run title, and says how to request a still-needed set by hand."""
    out = []
    for number in sorted(state.binding_errors):
        if number in state.acknowledged:
            continue
        out.append(Report(
            f"binding-{number}", f"Set {number} has no verified binding",
            f"Set {number} is used by no rule: {state.binding_errors[number]}.\n\n"
            "The watch never replays its manifest, recipes or run title. It goes on from what "
            "is verified: live's sources for a move, another verified set (rules 2a and 7) or a "
            "green candidate branch above live (rule 8). When none of these supplies a request "
            "that is still needed (a first set, or a branch deleted or replaced), check its "
            "commits, recipes, tags and target independently, then dispatch build.yml on main "
            "with kind=candidate and signing=repo (Plan A's explicit request). The new set gets "
            "a higher set number, needs a verified binding and is qualified through the lanes "
            "again; a first publication still needs the owner's explicit promote_set for it.\n\n"
            f"To abandon set {number}, record it in abandoned-sets.json on main by a reviewed "
            "change: the reason; the asset ID and SHA-256, or confirmed absence, of "
            f"set-{number}.json, set-{number}.db, artifact-{number}.json and its .sig; and the "
            "verified replacement's number, binding digest and evidence. Only an exact match "
            "silences this report."))
    return out


def _tags_ok(state: WatchState, c: Manifest) -> bool:
    """Both owner tags verified on C's commits."""
    for source in (c.sources.kwin, c.sources.plasma_fusion):
        check = state.tags.get((source.repo, source.tag, source.commit))
        if check is None or not check.ok:
            return False
    return True


def _qualifies(state: WatchState, c: Manifest) -> bool:
    """Rule 7's comparison of verified snapshots: not a Plasma beta, and with live no fork
    downgrade and either a fork update (even at live's commits) or other source commits with a
    newer Plasma Fusion. Without live every verified set qualifies."""
    live = state.live
    if c.target == "kde-unstable":
        return False
    if live is None:
        return True
    if not _not_older_fork(c, live):
        return False
    return _fork_order(c, live) > 0 or (
        not same_sources(c, live)
        and vercmp(pkgver(c, "plasma-fusion"), pkgver(live, "plasma-fusion")) > 0)


def _recovery(state: WatchState, c: Manifest, verdicts: dict) -> str | None:
    """Why qualifying set C needs a fresh set (rule 7), or None. Its artifact expired: both owner
    tags suffice (no status, resolution, record or link is read). Its artifact there: approved
    and failing to resolve from its own database, other than a wait for [extra] (R78), or at or
    below live; or a strictly newer fork at live's three commits, both tags verified, below live,
    not current and no longer approved by the newest fork Arch status, which the lane cannot
    retest."""
    live, available = state.live, state.artifact_ok.get(c.set)
    if available is False:
        return "its artifact has expired" if _tags_ok(state, c) else None
    if available is not True:
        return None
    if _approved(verdicts, c):
        resolution = state.candidate_resolution.get(c.set)
        # R78: a wait for [extra] is no failure ("such a wait does not itself trigger recovery").
        if (resolution is not None and not resolution.ok
                and not _waits_to_resolve(state, c)):
            return "it no longer resolves from its own database"
        if live is not None and c.set <= live.set:
            return f"it is not above live set {live.set}, so rule 2 cannot promote it"
    # At live's three commits a qualifying set is a fork update (_qualifies).
    if (live is None or c.set >= live.set or _current(state, c) or not same_sources(c, live)
            or not _tags_ok(state, c)):
        return None
    kwin = c.sources.kwin
    key = (kwin.repo, kwin.commit, ARCH_LANE)
    newest = state.statuses.get(key)
    try:
        if newest is not None:
            verified(key, f"set={c.set}", asdict(newest), state.now)
            return None
    except ValueError:
        pass
    return (f"it is below live set {live.set} at live's commits, out of its database, and the "
            f"fork's newest {ARCH_LANE} no longer approves it")


def _deferral(live: Manifest) -> str:
    return (f"live set {live.set}'s record move is pending in this database; a fork update at "
            "live's three commits waits for it and is rechecked against the refreshed live")


def _recoveries(state: WatchState, sets: list[Manifest], verdicts: dict, pending: bool,
                items: list, promoted: Manifest | None) -> list:
    """Rule 7: binding reports, then for each combination of three commits and both tags, the
    highest set needing recovery: a candidate of those inputs against [extra] and
    Report(relane-<set>), unless a set covers the request (then the proposal stays, covered, for
    rule 8a) or rule 2a already requests that relink. A fork update at live's three commits
    waits while rule 7a's record move is pending (deferred). R62's series guard and rule 8a's
    downgrade check apply."""
    out: list = _binding_reports(state)
    groups: dict[Sources, list[tuple[Manifest, str]]] = {}
    for c in sets:
        why = _recovery(state, c, verdicts) if _qualifies(state, c) else None
        if why is not None:
            groups.setdefault(c.sources, []).append((c, why))
    relinked = {p.inputs for p in items
                if isinstance(p, _Proposal) and p.rule == "2a" and p.covered is None}
    live = state.live
    for c, why in sorted((max(group, key=lambda entry: entry[0].set)
                          for group in groups.values()), key=lambda entry: entry[0].set):
        sources, fork = c.sources, pkgver(c, "kwin-fusion")
        if not _in_extra_series(state, fork) or not _kept(promoted, fork, sources.kwin.tag):
            continue
        deferred = None
        if pending and live is not None and same_sources(c, live) and _fork_order(c, live) > 0:
            deferred = _deferral(live)
        request = _candidate_request(sources)
        covered, reserves = _covering(state, sets, verdicts, sources)
        proposal = _Proposal("7", request, fork, covered, deferred, reserves)
        out.append(proposal)
        if proposal.covered is None and proposal.inputs not in relinked:
            out.append(Report(
                f"relane-{c.set}", f"Set {c.set} is built again for its lanes",
                f"Set {c.set} (fork {sources.kwin.tag} on {sources.kwin.commit}, Plasma Fusion "
                f"{sources.plasma_fusion.tag} on {sources.plasma_fusion.commit}, recipes "
                f"{sources.recipes.commit}) needs a fresh set: {why}.\n\nRequested: "
                f"{request.title()}\nThe new set is qualified through the lanes again (rule 1) "
                "before rule 2 can promote it."))
    return out


# --- Rule 7a: record moves ---

_RECORD_MOVE = "record-move"
_MEANWHILE = {
    "decoration": "the login check keeps the decoration off only while the new versions are "
                  "not yet recorded as tested, because it does not read this record (#305)",
}


@dataclass(frozen=True)
class _Record:
    """Rule 7a: its proposal and reports; whether a record move is pending (stale live records
    in [extra] or testing, or unknown); the reports whose condition could not be read."""

    items: list
    pending: bool
    unknown: frozenset[str]


def _record_moves(state: WatchState, sets: list[Manifest], verdicts: dict, rebuilding: bool,
                  promoted: Manifest | None) -> _Record:
    """Rule 7a, with live: an exact record of live stale against [extra] proposes live's three
    commits and both tags against [extra]; else one stale only against testing proposes them
    against testing (built ahead). A holder covers the proposal: a verified set of live's sources
    and tags, its artifact there, above live, current or approved, without an open
    promote-refused report (it could not reach live), recording what that repository has, and
    with no link gap in [extra]; in testing it may be behind [extra], never past it (R75). It
    resolves against [extra]; in testing it may instead only wait for [extra] (R80, R78).
    Report(record-move-<part>) while a Build is proposed or a holder waits for its lane. Nothing
    when rule 4's rebuild refreshes the [extra] move (R15), across a Plasma series (R62), or when
    a newer fork is promoted (rule 8a)."""
    live = state.live
    if live is None:
        return _Record([], False, frozenset())
    rows = state.records_table.get(live.sources.recipes.commit)
    exact = None if rows is None else [row.package for row in rows if row.mode == "exact"]
    if exact is None or any(name not in state.extra_versions for name in exact):
        return _Record([], True, frozenset({_RECORD_MOVE}))
    fork = pkgver(live, "kwin-fusion")
    if not _in_extra_series(state, fork):
        return _Record([], False, frozenset())
    target, versions = "extra", state.extra_versions
    stale = stale_records(live, rows, versions)
    if stale and rebuilding:
        return _Record([], True, frozenset())
    if not stale:
        if any(name not in state.testing_versions for name in exact):
            return _Record([], True, frozenset({_RECORD_MOVE}))
        target, versions = "testing", state.testing_versions
        stale = stale_records(live, rows, versions)
        if not stale:
            return _Record([], False, frozenset())
    if not _kept(promoted, fork, live.sources.kwin.tag):
        return _Record([], True, frozenset())
    holders = [h for h in sets
               if h.sources == live.sources and _promotable(state, h)
               and promote_refused(h.set) not in state.open_reports
               and (_current(state, h) or _approved(verdicts, h))
               and not stale_records(h, rows, versions)
               and not (_gapped(h, state.extra_versions) if target == "extra"
                        else link_gaps(h, state.extra_versions).past)
               and _resolving(state, h, waits=target == "testing")]
    request = _candidate_request(live.sources, target)
    holder = max(holders, key=lambda h: h.set) if holders else None
    waiting = [h for h in holders if not _approved(verdicts, h)]
    # R68: only holders awaiting their lane keep the database; an approved one is promoted from
    # its artifact.
    out: list = [_Proposal("7a", request, fork,
                           None if holder is None else f"set {holder.set} holds the move",
                           reserves=holder is not None and len(waiting) == len(holders))]
    if holder is not None and not waiting:
        return _Record(out, True, frozenset())
    kwin = live.sources.kwin
    if holder is None:
        status = f"Requested: {request.title()}"
    else:
        h = max(waiting, key=lambda h: h.set)
        status = (f"Set {h.set} holds it and waits for {ARCH_LANE} set={h.set} on "
                  f"{kwin.repo}@{kwin.commit}.")
    where = "[extra]" if target == "extra" else "Arch's testing repositories"
    parts: dict[str, list[str]] = {}
    for part, key, recorded, available in stale:
        parts.setdefault(part, []).append(
            f"{part} was built against {key} {recorded}; Arch has {available}; the rebuild is "
            "held until its Arch lane passes.")
    for part, lines in parts.items():
        meanwhile = _MEANWHILE.get(part, "the login check treats it as docs/parts/gate.md "
                                         "describes")
        out.append(Report(
            f"{_RECORD_MOVE}-{part}", f"The {part} of live set {live.set} waits for its rebuild",
            "\n".join(lines) + f"\n\nThe move is in {where}. {status}\nMeanwhile {meanwhile}."))
    return _Record(out, True, frozenset())


def _gapped(m: Manifest, versions: dict[str, str | None]) -> bool:
    gaps = link_gaps(m, versions)
    return bool(gaps.behind or gaps.past)


# --- Rule 8: discovery ---

_BRANCH = re.compile(r"candidate/([0-9]+)\.([0-9]+)\.([0-9]+)-pf([0-9]+)")


def _discoveries(state: WatchState, sets: list[Manifest], verdicts: dict, pending: bool,
                 promoted: Manifest | None) -> list:
    """Rule 8: for each green candidate/<X.Y.Z>-pf<N> branch, by name, whose fork version is
    newer (vercmp) than live's kwin-fusion, or without live than discovery_floor (nothing when
    that is None): a candidate of the branch head with the tag its name gives (it need not
    exist), Plasma Fusion's commit and tag from live (pf_release without live; nothing without a
    tag) and recipes_ref, against kde-unstable for Z >= 80, else testing. Covered as rule 7
    covers; deferred like rule 7's recovery at live's commits; R62's series guard and rule 8a's
    downgrade check apply. Same inputs as a relink or recovery merge with it (rule 8a)."""
    live = state.live
    floor = pkgver(live, "kwin-fusion") if live is not None else state.discovery_floor
    pf = live.sources.plasma_fusion if live is not None else state.pf_release
    if floor is None or pf.tag is None:
        return []
    out = []
    for branch in sorted(state.branches, key=lambda b: b.name):
        m = _BRANCH.fullmatch(branch.name)
        if m is None or not branch.fork_ci_ok:
            continue
        tag = f"v{m[1]}.{m[2]}.{m[3]}-pf{m[4]}"
        fork = _fork_pkgver(tag)
        if (fork is None or vercmp(fork, floor) <= 0 or not _in_extra_series(state, fork)
                or not _kept(promoted, fork, tag)):
            continue
        target = "kde-unstable" if int(m[3]) >= 80 else "testing"
        sources = Sources(Source(KWIN_REPO, branch.commit, tag), pf,
                          Source(PF_REPO, state.recipes_ref, None))
        deferred = None
        if (pending and live is not None and candidate_db(target) == DB_CANDIDATES
                and (branch.commit, pf.commit, state.recipes_ref)
                == tuple(getattr(live.sources, n).commit
                         for n in ("kwin", "plasma_fusion", "recipes"))):
            deferred = _deferral(live)
        covered, reserves = _covering(state, sets, verdicts, sources)
        out.append(_Proposal("8", _candidate_request(sources, target), fork, covered, deferred,
                             reserves))
    return out


# --- Rule 8a: one candidate at a time per database; rule 9: deduplication and backoff ---

_PRIORITY = {"6": 0, "7a": 1, "2a": 2, "7": 3, "8": 3}
_RULE = {"6": "live's other move (rule 6)", "7a": "live's record move (rule 7a)",
         "2a": "a relink (rule 2a)", "7": "a recovery (rule 7)", "8": "a green branch (rule 8)"}
BACKOFF = timedelta(hours=6)


def build_failed(request: BuildRequest) -> str:
    """Rule 9's report key for REQUEST, whose latest build failed: build-failed-<hash of its
    whole title>, distinct from Task 7's build-<kind>-<target>."""
    return "build-failed-" + hashlib.sha256(request.title().encode()).hexdigest()[:16]


def _parsed_runs(state: WatchState) -> list[tuple[Run, BuildRequest | None]]:
    """Each run with the request its title names, or None for a title that does not parse
    (Task 6's, say): such a run never matches a request (R54)."""
    out = []
    for run in state.runs:
        try:
            out.append((run, parse_title(run.title, state.recipes_ref)))
        except ValueError:
            out.append((run, None))
    return out


def _kind_target(run: Run) -> list[str]:
    """The first two words of a run's title: build.yml's kind and target in every format."""
    return run.title.split(" ")[:2]


def _newest_terminal(runs) -> Run | None:
    """The completed attempt with the highest run number, then attempt (not the last to end)."""
    done = [run for run in runs if run.status == "completed"]
    return max(done, key=lambda run: (run.number, run.attempt)) if done else None


def _dispatch(state: WatchState, request: BuildRequest) -> Action | None:
    """Rule 9 for a Build of REQUEST: None while a run of it, or a run whose title does not parse
    with its kind and target (R57), is in flight. Report(build-failed-<hash>) instead while its
    newest completed attempt is no success and ended less than 6 hours ago (R56, R59). Else the
    Build. Runs match by the whole request, recipes default read as recipes_ref (R18)."""
    title = request.title()
    runs = _parsed_runs(state)
    if any(run.status != "completed" and parsed is None
           and _kind_target(run) == [request.kind, request.target] for run, parsed in runs):
        return None
    matching = [run for run, parsed in runs if parsed is not None and parsed.title() == title]
    if any(run.status != "completed" for run in matching):
        return None
    last = _newest_terminal(matching)
    if (last is not None and last.conclusion != "success"
            and state.now - created(last.updated_at) < BACKOFF):
        return Report(
            build_failed(request), f"A {request.kind} build for {request.target} failed",
            f"The build of this request failed:\n{title}\n\nIts newest attempt, run "
            f"{last.number} attempt {last.attempt}, ended {last.conclusion} at "
            f"{last.updated_at}. The watch requests it again 6 hours after that (rule 9), "
            "and resolves this report once a run of it succeeds.")
    return Build(request)


def _reserved(state: WatchState) -> dict[str, list[tuple[Run, BuildRequest | None]]]:
    """Each candidates database's runs in flight that hold it (rule 8a): a candidate run naming
    both tags, or a run whose title does not parse, by the target its second word names (R57)."""
    out: dict[str, list] = {}
    for run, request in _parsed_runs(state):
        if run.status == "completed":
            continue
        if request is None:
            words = _kind_target(run)
            if len(words) < 2 or words[0] not in KINDS or words[1] not in TARGETS:
                continue
            db = candidate_db(words[1])
        elif request.kind == "candidate" and request.kwin.tag and request.pf.tag:
            db = candidate_db(request.target)
        else:
            continue
        out.setdefault(db, []).append((run, request))
    return out


def _before(a: _Proposal, b: _Proposal) -> int:
    """Rule 8a's order: priority (6, 7a, 2a, then 7 and 8 together), the newest fork (vercmp),
    then the first whole request title."""
    if _PRIORITY[a.rule] != _PRIORITY[b.rule]:
        return _PRIORITY[a.rule] - _PRIORITY[b.rule]
    order = vercmp(b.fork, a.fork)
    if order:
        return order
    ta, tb = a.request.title(), b.request.title()
    return (ta > tb) - (ta < tb)


def _schedule(state: WatchState, items: list) -> list[Action]:
    """Rule 8a, then rule 9. Proposals of the same three commits and both tags are one request,
    at the highest-priority rule's target (recovery before discovery), covered as that lead rule
    finds it (R70). Per candidates database the winner is chosen before rule 9 among
    proposals not deferred, skipping only those covered by an approved set, which needs no place
    in the database (R68). Nothing is built there while a run holds it, or when the winner is
    covered by a set awaiting its lane or is backing off: the rest never falls through. Rule 9
    filters the winner.
    The Build, or rule 9's report, stands where its request was first proposed. Each request
    delayed that is not covered is listed in Report(deferred-<db>)."""
    groups: dict[tuple, list[_Proposal]] = {}
    for item in items:
        if isinstance(item, _Proposal):
            groups.setdefault(item.inputs, []).append(item)
    leads = []
    for proposals in groups.values():
        lead = min(proposals, key=lambda p: (_PRIORITY[p.rule], p.rule != "7"))
        # R70: covered, and reserving, exactly as the lead rule, whose target it takes. The
        # other rules act again once they are no longer merged with a covered lead.
        deferred = lead.deferred if all(p.deferred for p in proposals) else None
        leads.append(_Proposal(lead.rule, lead.request, lead.fork, lead.covered, deferred,
                               lead.reserves))
    outcome: dict[tuple, Action | None] = {}
    deferrals: list[Action] = []
    reserved = _reserved(state)
    for db in (DB_CANDIDATES, DB_BETA):
        mine = sorted((p for p in leads if candidate_db(p.request.target) == db),
                      key=cmp_to_key(_before))
        # R68: a request covered without reserving needs nothing: fall through past it.
        winner = next((p for p in mine if p.deferred is None
                       and (p.covered is None or p.reserves)), None)
        runs = reserved.get(db, [])
        if runs:
            title = winner.request.title() if winner is not None else None
            own = any(r is not None and r.title() == title for _, r in runs)
            run = runs[0][0]
            first = f"run {run.number} attempt {run.attempt} ({run.status}): {run.title}"
            delayed = [(p, p.deferred or "a build in flight holds the database")
                       for p in mine if p.covered is None and not (own and p is winner)]
        elif winner is None:
            first = "nothing else: every request here waits"
            delayed = [(p, p.deferred) for p in mine if p.covered is None]
        else:
            first = f"{_RULE[winner.rule]}, fork {winner.fork}: {winner.request.title()}"
            if winner.covered is not None:
                why = f"the first request needs no build now ({winner.covered})"
            else:
                outcome[winner.inputs] = _dispatch(state, winner.request)
                why = (f"the first request is built first ({_RULE[winner.rule]})"
                       if isinstance(outcome[winner.inputs], Build)
                       else "the first request waits for its own run (rule 9)")
            delayed = [(p, p.deferred or why) for p in mine
                       if p is not winner and p.covered is None]
        if delayed:
            deferrals.append(_deferred(db, delayed, first))
    out: list[Action] = []
    placed = set()
    for item in items:
        if not isinstance(item, _Proposal):
            out.append(item)
        elif item.inputs not in placed:
            placed.add(item.inputs)
            if outcome.get(item.inputs) is not None:
                out.append(outcome[item.inputs])
    return out + deferrals


def _deferred(db: str, delayed: list[tuple[_Proposal, str]], first: str) -> Report:
    lines = []
    for p, why in delayed:
        r = p.request
        lines.append(f"- {r.target}: fork {r.kwin.tag} on {r.kwin.commit}, Plasma Fusion "
                     f"{r.pf.tag} on {r.pf.commit}, recipes {r.recipes}; {_RULE[p.rule]}, fork "
                     f"{p.fork}: {why}")
    return Report(
        f"deferred-{db}", f"Candidate builds wait for {db}",
        f"{db} holds one candidate set at a time, so these requests wait (rule 8a):\n"
        + "\n".join(lines) + f"\n\nFirst: {first}\n\nThe watch reconsiders them on fresh "
        "inputs each run, and drops a discovery whose branch is gone or no longer green. To "
        "request one explicitly once the database is free, check its inputs again and dispatch "
        "build.yml on main with kind=candidate, signing=repo and that target, those commits, "
        "tags and recipes (Plan A's explicit request). Scheduling grants no approval.")


# --- Rule 10: resolve ---

_BUILD_REPORT = re.compile(r"build-(candidate|rebuild)-(extra|testing|kde-unstable)")
_FAILED_REPORT = re.compile(r"build-failed-[0-9a-f]{16}")
_SET_REPORT = re.compile(
    r"(approval-expired|relink|relane|binding|promote-refused)-([1-9][0-9]*)")
_SERIES_REPORT = re.compile(r"held-series-[0-9]+\.[0-9]+")
_PART_REPORT = re.compile(rf"{_RECORD_MOVE}-({'|'.join(PARTS)})")
_DEFERRED_REPORT = re.compile(rf"deferred-({re.escape(DB_CANDIDATES)}|{re.escape(DB_BETA)})")


def _resolutions(state: WatchState, actions: list[Action], sets: list[Manifest],
                 unknown: frozenset[str]) -> list[Resolve]:
    """Rule 10: Resolve, by key, each open report the watch owns that this decision does not
    emit and whose condition is read as cleared. Unrelated issues are left alone."""
    emitted = {a.key for a in actions if isinstance(a, Report)}
    usable = {c.set for c in sets}
    return [Resolve(key) for key in sorted(state.open_reports)
            if key not in emitted and _cleared(state, key, usable, unknown)]


def _cleared(state: WatchState, key: str, usable: set[int], unknown: frozenset[str]) -> bool:
    """Whether the owned report KEY's condition has cleared. Task 7's build-<kind>-<target>: the
    newest completed run and attempt of that kind and target (every title has them first)
    succeeded; a late success of an older run does not count. build-failed-<hash>: the newest
    completed attempt of that request succeeded. binding-<R>: R's binding now verifies, or its
    abandonment is acknowledged (R74). promote-refused-<set>: the set can no longer be promoted
    (live at or above it, its binding gone, its artifact expired), never its own promotion (R66).
    Any other: its condition was read, and this decision does not report it."""
    if m := _BUILD_REPORT.fullmatch(key):
        last = _newest_terminal(run for run in state.runs if _kind_target(run) == [m[1], m[2]])
        return last is not None and last.conclusion == "success"
    if _FAILED_REPORT.fullmatch(key):
        last = _newest_terminal(run for run, parsed in _parsed_runs(state)
                                if parsed is not None and build_failed(parsed) == key)
        return last is not None and last.conclusion == "success"
    if m := _SET_REPORT.fullmatch(key):
        family, number = m[1], int(m[2])
        if family == "binding":
            # R74: a set caught mid-upload is usable once its binding verifies.
            return number in state.acknowledged or number in usable
        if family == "promote-refused":
            live = state.live
            return ((live is not None and live.set >= number) or number not in usable
                    or state.artifact_ok.get(number) is False)
        return True
    if _SERIES_REPORT.fullmatch(key):
        return "held-series" not in unknown
    if key in ("other-move", "rebuild-tag", _REFRESHED):
        return key not in unknown
    if _PART_REPORT.fullmatch(key):
        return _RECORD_MOVE not in unknown
    return _DEFERRED_REPORT.fullmatch(key) is not None
