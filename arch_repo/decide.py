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
"""

from dataclasses import dataclass
from datetime import datetime

from .manifest import (
    KINDS, SIGNINGS, TARGETS, Approval, Manifest, RecordRow, Source, expect_text, parse_expect,
)
from .publish import DECIMAL, KWIN_REPO, PF_REPO, SHA
from .tags import TagCheck, is_tag_name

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
    """The actions for STATE, from STATE alone."""
    return []  # Task 11 parts 11b and 11c add the rules.
