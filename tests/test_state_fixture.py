# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The decide tests' states: tests/state_fixture.py and the base states in tests/fixtures/state.

Run from the top directory: python -m unittest discover -s tests -v (vercmp comes with pacman).
"""

import json
import tempfile
import unittest
from dataclasses import asdict, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from arch_repo.decide import Resolution, WatchState
from arch_repo.livegate import ARCH_LANE, FEDORA_LANE
from arch_repo.manifest import (
    DB_BETA, DB_CANDIDATES, DB_LIVE, Approval, LinkGaps, Source, link_gaps, load, load_records,
    same_sources, stale_records,
)
from arch_repo.promote import WINDOW, required
from arch_repo.versions import vercmp
from state_fixture import FIXTURES, changed_manifest, load_state, state_of

NOW = datetime(2026, 12, 13, 12, tzinfo=timezone.utc)
SET_157 = load((FIXTURES / "set-157.json").read_text())


def names_asked_of_extra(state: WatchState, *sets) -> set[str]:
    """What gather asks [extra] for, for these sets: plasma-workspace, the Qt modules, what each
    set links and the packages of its exact and ignore rows."""
    names = {"plasma-workspace"}
    for s in sets:
        rows = state.records_table[s.sources.recipes.commit]
        names |= {*s.pins["qt_modules"], *s.linked,
                  *(row.package for row in rows if row.mode in ("exact", "ignore"))}
    return names


def minimal() -> dict:
    """The JSON of a state with nothing in it but a live set."""
    return dict(now="2026-12-13T12:00:00Z", live="set-157.json", live_previous=None,
                candidates=[], current={}, binding_errors={}, acknowledged=[], artifact_ok={},
                live_resolution={"ok": True, "unsatisfied": []}, candidate_resolution={},
                first_promote=None, records_table={}, extra_versions={}, testing_versions={},
                statuses=[], tags=[], branches=[], discovery_floor=None,
                pf_release={"repo": "archledger/plasma-fusion", "commit": "a" * 40,
                            "tag": "v0.9.1"},
                runs=[], recipes_ref="9ab68237adc08a2e845ab874a3b7aa580deada5c",
                open_reports=[])


def everything() -> dict:
    """The JSON of a state with a value in every field."""
    return minimal() | {
        "live_previous": "set-103.json",
        "candidates": ["set-157.json"],
        "current": {DB_CANDIDATES: 157, DB_BETA: 158},
        "binding_errors": {"158": "no artifact-158.json"},
        "acknowledged": [158],
        "artifact_ok": {"157": False},
        "live_resolution": {"ok": False, "unsatisfied": ["qt6-base=6.12.1"]},
        "candidate_resolution": {"157": {"ok": True, "unsatisfied": []}},
        "first_promote": 157,
        "records_table": {"9ab68237adc08a2e845ab874a3b7aa580deada5c": "records.tsv"},
        "extra_versions": {"kdecoration": "6.8.4", "kconfig": "6.33.0-2", "old-lib": None},
        "testing_versions": {"kdecoration": "1:6.8.5", "old-lib": None},
        "statuses": [{"repo": "archledger/kwin", "commit": "a" * 40,
                      "context": "full-profile/fedora", "state": "failure",
                      "description": None, "target_url": "https://example.org/1",
                      "created_at": "2026-12-12T12:00:00Z"}],
        "tags": [{"repo": "archledger/kwin", "tag": "v6.8.5-pf1", "commit": "a" * 40,
                  "ok": False, "reason": "tag v6.8.5-pf1 not found"}],
        "branches": [{"name": "candidate/6.8.5-pf1", "commit": "a" * 40,
                      "fork_ci_ok": True}],
        "discovery_floor": "6.8.4.pf1",
        "runs": [{"title": "t", "status": "completed", "conclusion": "failure",
                  "created_at": "2026-12-13T10:00:00Z", "updated_at": "2026-12-13T10:40:00Z",
                  "number": 61, "attempt": 2},
                 {"title": "u", "status": "queued", "conclusion": None,
                  "created_at": "2026-12-13T11:00:00Z", "updated_at": "2026-12-13T11:00:00Z",
                  "number": 62, "attempt": 1}],
        "open_reports": ["binding-158"],
    }


def changed(field: str, value) -> tuple[str, dict]:
    """everything() with FIELD's value replaced."""
    return field, everything() | {field: value}


def entry(field: str, **changes) -> tuple[str, dict]:
    """everything() with the first entry of the list FIELD changed."""
    data = everything()
    return field, data | {field: [data[field][0] | changes, *data[field][1:]]}


class BaseStateTest(unittest.TestCase):
    def assert_approved(self, state: WatchState, c, live):
        """Both owner tags verified on C's commits, and exactly the fresh successes rule 1 and
        promote.sh require of C against LIVE (Task 10's required(), A4)."""
        for source in (c.sources.kwin, c.sources.plasma_fusion):
            self.assertTrue(state.tags[source.repo, source.tag, source.commit].ok)
        needed = required(c, live, fork_update=False)
        self.assertLessEqual(needed.keys(), state.statuses.keys())
        for key, description in needed.items():
            status = state.statuses[key]
            self.assertEqual(status.state, "success", key)
            if description is not None:
                self.assertEqual(status.description, description, key)
            created = datetime.strptime(status.created_at, "%Y-%m-%dT%H:%M:%SZ")
            age = state.now - created.replace(tzinfo=timezone.utc)
            self.assertTrue(timedelta(0) <= age < WINDOW, key)

    def test_no_live_with_an_approved_candidate_at_157(self):
        s = load_state("no-live-approved-157")
        self.assertEqual(s.now, NOW)
        self.assertIsNone(s.live)
        self.assertIsNone(s.live_previous)
        self.assertIsNone(s.live_resolution)
        self.assertIsNone(s.first_promote)  # the owner has not selected it
        self.assertEqual(s.candidates, {157: SET_157})
        c = s.candidates[157]
        self.assertEqual((c.signing, c.kind), ("repo", "candidate"))
        self.assertEqual(s.current, {DB_CANDIDATES: 157})
        self.assertEqual(s.artifact_ok, {157: True})
        self.assertEqual(s.candidate_resolution, {157: Resolution(True, [])})
        self.assertEqual((s.binding_errors, s.acknowledged), ({}, set()))
        # Otherwise ready: [extra] has every name gather asks for, at what C links, with
        # plasma-workspace at C's Plasma and no stale record; no testing probe without live.
        table = s.records_table[c.sources.recipes.commit]
        self.assertEqual(table, load_records((FIXTURES / "records.tsv").read_text()))
        self.assertEqual(set(s.extra_versions), names_asked_of_extra(s, c))
        self.assertEqual(link_gaps(c, s.extra_versions), LinkGaps([], []))
        self.assertEqual(vercmp(c.pins["plasma"], s.extra_versions["plasma-workspace"]), 0)
        self.assertEqual(stale_records(c, table, s.extra_versions), [])
        self.assertEqual(s.testing_versions, {})
        # Approved as a first set: all three Arch results for 157 and both Fedora results.
        self.assertEqual(len(s.statuses), 5)
        self.assert_approved(s, c, None)
        self.assertEqual(s.discovery_floor, "6.8.4.pf1")
        self.assertEqual(s.pf_release, c.sources.plasma_fusion)
        self.assertEqual(s.recipes_ref, c.sources.recipes.commit)
        self.assertEqual((s.branches, s.runs, s.open_reports), ([], [], set()))

    def test_live_with_a_candidate_above_it(self):
        s = load_state("live-157-candidate-160")
        live, c = s.live, s.candidates[160]
        self.assertEqual(live.set, 157)
        self.assertEqual(list(s.candidates), [160])
        self.assertIsNone(s.live_previous)
        self.assertIsNone(s.first_promote)
        # Live: set-157.json as promoted, with the approval it was published with.
        self.assertEqual(set(live.approval), {Approval(*key, v.state, v.description, v.target_url,
                                                       v.created_at)
                                              for key, v in s.statuses.items()})
        self.assertEqual(asdict(live) | {"approval": []}, asdict(SET_157))
        self.assert_approved(s, live, None)
        # C: live's three commits and both tags, built after it, current and available, and
        # without a status of its own: no lane has run on 160.
        self.assertTrue(same_sources(live, c))
        self.assertEqual(c.sources, live.sources)
        self.assertEqual([p.version.rsplit("-", 1)[1] for p in c.packages], ["160"] * 9)
        self.assertEqual(s.current, {DB_CANDIDATES: 160})
        self.assertEqual(s.artifact_ok, {160: True})
        self.assertEqual(s.candidate_resolution, {160: Resolution(True, [])})
        self.assertNotIn("set=160", {v.description for v in s.statuses.values()})
        # Live resolves, and no exact record is stale in testing or [extra]. [extra] was also
        # asked for every held conflict of live (A2), and has each below the series' bound.
        self.assertEqual(s.live_resolution, Resolution(True, []))
        table = s.records_table[live.sources.recipes.commit]
        held = live.pins["plasma_held_conflicts"]
        self.assertEqual(set(s.extra_versions), names_asked_of_extra(s, live, c) | set(held))
        self.assertEqual({name: s.extra_versions[name] for name in held},
                         {name: live.pins["plasma_group"][name] for name in held})
        self.assertTrue(all(vercmp(s.extra_versions[name], live.pins["bounds"][1]) < 0
                            for name in held if name not in live.pins["epoch"]))
        self.assertEqual(link_gaps(c, s.extra_versions), LinkGaps([], []))
        self.assertEqual(set(s.testing_versions),
                         {row.package for row in table if row.mode in ("exact", "ignore")})
        for versions in (s.extra_versions, s.testing_versions):
            self.assertEqual(stale_records(live, table, versions), [])
        self.assertEqual(s.discovery_floor, "6.8.4.pf1")
        self.assertEqual(s.pf_release, live.sources.plasma_fusion)
        self.assertEqual((s.branches, s.runs, s.open_reports), ([], [], set()))
        self.assertTrue(all(key[2] != ARCH_LANE or v.description == "set=157"
                            for key, v in s.statuses.items()))

    def test_live_with_an_approved_fork_update(self):
        s = load_state("live-157-fork-update-160")
        base = load_state("live-157-candidate-160")
        live, c = s.live, s.candidates[160]
        self.assertEqual(live, base.live)
        # Only the fork changed: a new commit and tag, and kwin-fusion's pkgver from that tag.
        k2 = Source("archledger/kwin", "b2" * 20, "v6.8.4-pf2")
        self.assertEqual(c.sources, replace(live.sources, kwin=k2))
        self.assertEqual({p.name: p.version for p in c.packages},
                         {p.name: p.version.replace("6.8.4.pf1", "6.8.4.pf2")
                          for p in base.candidates[160].packages})
        self.assertEqual(vercmp("6.8.4.pf2", "6.8.4.pf1"), 1)
        # Approved over live as rule 1 and promote.sh derive it, and otherwise ready.
        self.assertEqual(required(c, live, fork_update=True).keys(),
                         {(k2.repo, k2.commit, ARCH_LANE), (k2.repo, k2.commit, FEDORA_LANE)})
        self.assert_approved(s, c, live)
        for key in required(c, live, fork_update=True):
            self.assertIn(key, s.statuses)
        self.assertEqual(link_gaps(c, s.extra_versions), LinkGaps([], []))
        self.assertEqual(stale_records(c, s.records_table[c.sources.recipes.commit],
                                       s.extra_versions), [])
        same = ("live_resolution", "candidate_resolution", "artifact_ok", "current",
                "extra_versions", "testing_versions", "records_table")
        self.assertEqual([getattr(s, f) for f in same], [getattr(base, f) for f in same])
        self.assertEqual(set(s.statuses) - set(base.statuses),
                         set(required(c, live, fork_update=True)))


class FormatTest(unittest.TestCase):
    def test_a_changed_manifest_is_restamped_and_checked(self):
        data = minimal() | {"candidates": [{
            "from": "set-157.json",
            "change": {"set": 161, "target": "extra", "sources.kwin.tag": "v6.8.5-pf1",
                       "sources.kwin.commit": "b" * 40, "linked.kconfig": "6.33.0",
                       "linked.libfoo": "1.0"},
            "pkgver": {"kwin-fusion": "6.8.5.pf1"},
        }]}
        c = state_of(data).candidates[161]
        self.assertEqual((c.set, c.target), (161, "extra"))
        self.assertEqual(c.sources.kwin, Source("archledger/kwin", "b" * 40, "v6.8.5-pf1"))
        self.assertEqual((c.linked["kconfig"], c.linked["libfoo"]), ("6.33.0", "1.0"))
        versions = {p.name: p.version for p in c.packages}
        self.assertEqual(versions["kwin-fusion"], "6.8.5.pf1-161")
        self.assertEqual(versions["plasma-fusion-full"], "0.9.1-161")
        self.assertEqual(c.packages[0].file, "kwin-fusion-6.8.5.pf1-161-x86_64.pkg.tar.zst")
        # changed_manifest does the same to a loaded manifest, and the original stays as it was.
        before = asdict(c)
        d = changed_manifest(c, {"set": 162, "linked.kconfig": "6.34.0"},
                             {"plasma-fusion": "0.9.2"})
        self.assertEqual(asdict(c), before)
        self.assertEqual((d.set, d.target, d.sources, d.linked["kconfig"]),
                         (162, "extra", c.sources, "6.34.0"))
        versions = {p.name: p.version for p in d.packages}
        self.assertEqual((versions["kwin-fusion"], versions["plasma-fusion"]),
                         ("6.8.5.pf1-162", "0.9.2-162"))
        self.assertEqual(changed_manifest(c), c)
        for change, pkgver in (({"source.kwin.tag": "v6.8.5-pf2"}, {}), ({"set": 100}, {}),
                               ({}, {"kwin": "6.8.5"})):
            with self.subTest(change=change, pkgver=pkgver), self.assertRaises(ValueError):
                changed_manifest(c, change, pkgver)

    def test_a_base_gives_every_field_the_file_does_not(self):
        base = load_state("live-157-candidate-160")
        for name, data in (("base", {"base": "live-157-candidate-160"}),
                           ("about", {"base": "live-157-candidate-160", "about": ["x"]})):
            with self.subTest(name):
                self.assertEqual(state_of(data), base)
        changed = state_of({"base": "live-157-candidate-160", "open_reports": ["other-move"],
                            "extra_versions": {"kdecoration": "6.8.5"}})
        self.assertEqual(changed.open_reports, {"other-move"})
        # A field is replaced as a whole, never merged.
        self.assertEqual(changed.extra_versions, {"kdecoration": "6.8.5"})
        self.assertEqual(changed.candidates, base.candidates)

    def test_every_field_is_read_into_its_type(self):
        s = state_of(everything())
        self.assertEqual(s.live_previous.set, 103)
        self.assertEqual(s.current, {DB_CANDIDATES: 157, DB_BETA: 158})
        self.assertEqual(s.binding_errors, {158: "no artifact-158.json"})
        self.assertEqual(s.acknowledged, {158})
        self.assertEqual(s.artifact_ok, {157: False})
        self.assertEqual(s.live_resolution, Resolution(False, ["qt6-base=6.12.1"]))
        self.assertEqual(s.candidate_resolution, {157: Resolution(True, [])})
        self.assertEqual(s.first_promote, 157)
        self.assertEqual(s.extra_versions,
                         {"kdecoration": "6.8.4", "kconfig": "6.33.0-2", "old-lib": None})
        self.assertEqual(s.testing_versions, {"kdecoration": "1:6.8.5", "old-lib": None})
        key = ("archledger/kwin", "a" * 40, "full-profile/fedora")
        self.assertEqual(list(s.statuses), [key])
        self.assertEqual((s.statuses[key].state, s.statuses[key].target_url),
                         ("failure", "https://example.org/1"))
        tag = s.tags["archledger/kwin", "v6.8.5-pf1", "a" * 40]
        self.assertEqual((tag.ok, tag.reason), (False, "tag v6.8.5-pf1 not found"))
        self.assertEqual((s.branches[0].name, s.branches[0].fork_ci_ok),
                         ("candidate/6.8.5-pf1", True))
        self.assertEqual([(r.number, r.attempt, r.status, r.conclusion, r.updated_at)
                          for r in s.runs],
                         [(61, 2, "completed", "failure", "2026-12-13T10:40:00Z"),
                          (62, 1, "queued", None, "2026-12-13T11:00:00Z")])
        self.assertEqual(s.open_reports, {"binding-158"})

    def test_mistakes_are_refused(self):
        status = {"repo": "archledger/kwin", "commit": "a" * 40, "context": "full-profile/arch",
                  "state": "success", "description": "set=157", "target_url": None,
                  "created_at": "2026-12-12T12:00:00Z"}
        bad = {
            "an unknown field": minimal() | {"live_resolutoin": None},
            "a missing field": {k: v for k, v in minimal().items() if k != "runs"},
            "a set number that is not one": minimal() | {"artifact_ok": {"x": True}},
            "a set number with a leading zero": minimal() | {"artifact_ok": {"0157": True}},
            "a set twice": minimal() | {"candidates": ["set-157.json", "set-157.json"]},
            "a status twice": minimal() | {"statuses": [status, status]},
            "a status without its target_url": minimal() | {"statuses": [
                {k: v for k, v in status.items() if k != "target_url"}]},
            "a status with another field": minimal() | {"statuses": [status | {"id": 1}]},
            "a time without its zone": minimal() | {"now": "2026-12-13T12:00:00"},
            "ok with something unsatisfied": minimal() | {
                "live_resolution": {"ok": True, "unsatisfied": ["x"]}},
            "a change through a missing field": minimal() | {"candidates": [
                {"from": "set-157.json", "change": {"source.kwin.tag": "v6.8.5-pf1"}}]},
            "a change load() refuses": minimal() | {"candidates": [
                {"from": "set-157.json", "change": {"sources.kwin.tagg": "v6.8.5-pf1"}}]},
            "a manifest spec with another key": minimal() | {"candidates": [
                {"from": "set-157.json", "set": 160}]},
            "a pkgver for no package": minimal() | {"candidates": [
                {"from": "set-157.json", "pkgver": {"kwin": "6.8.5"}}]},
            "a base and a field it lacks": {"base": "live-157-candidate-160", "other": 1},
            "about as one string": minimal() | {"about": "x"},
        }
        for what, data in bad.items():
            with self.subTest(what), self.assertRaises(ValueError):
                state_of(data)

    def test_each_field_refuses_a_value_of_another_type(self):
        # A wrong type would make a test that expects nothing to happen pass for the wrong
        # reason: "false" is truthy, "157" is no set number. Each refusal names its field.
        cases = [
            changed("now", 1),
            changed("live", 157),
            changed("live_previous", ["set-157.json"]),
            changed("candidates", {"157": "set-157.json"}),
            changed("candidates", [157]),
            changed("candidates", [{"from": 157}]),
            changed("candidates", [{"from": "set-157.json", "change": [["set", 160]]}]),
            changed("candidates", [{"from": "set-157.json", "pkgver": ["kwin-fusion"]}]),
            changed("candidates", [{"from": "set-157.json", "pkgver": {"kwin-fusion": 6.8}}]),
            changed("current", [157]),
            changed("current", {"plasma-fusion-full-candidate": 157}),
            changed("current", {DB_LIVE: 157}),
            changed("current", {DB_CANDIDATES: "157"}),
            changed("current", {DB_CANDIDATES: True}),
            changed("current", {DB_CANDIDATES: 157.0}),
            changed("current", {DB_CANDIDATES: 100}),
            changed("binding_errors", ["158"]),
            changed("binding_errors", {"158": 1}),
            changed("binding_errors", {"158": ""}),
            changed("binding_errors", {"100": "below the first set number"}),
            changed("acknowledged", {"158": True}),
            changed("acknowledged", ["158"]),
            changed("acknowledged", [True]),
            changed("artifact_ok", {"157": "false"}),
            changed("artifact_ok", {"157": 0}),
            changed("artifact_ok", {"157": None}),
            changed("live_resolution", "ok"),
            changed("live_resolution", {"ok": "true", "unsatisfied": []}),
            changed("live_resolution", {"ok": False, "unsatisfied": "qt6-base=6.12.1"}),
            changed("live_resolution", {"ok": False, "unsatisfied": [1]}),
            changed("live_resolution", {"ok": False, "unsatisfied": [""]}),
            changed("candidate_resolution", {"157": {"ok": 1, "unsatisfied": []}}),
            changed("first_promote", "157"),
            changed("first_promote", True),
            changed("first_promote", 0),
            changed("records_table", ["records.tsv"]),
            changed("records_table", {"main": "records.tsv"}),
            changed("records_table", {"9ab68237adc08a2e845ab874a3b7aa580deada5c": 1}),
            changed("extra_versions", ["kdecoration"]),
            changed("extra_versions", {"kdecoration": 6.8}),
            changed("extra_versions", {"kdecoration": ""}),
            changed("extra_versions", {"kdecoration": "6.8 .4"}),
            changed("extra_versions", {"k decoration": "6.8.4"}),
            changed("testing_versions", {"kdecoration": False}),
            changed("statuses", {"x": 1}),
            entry("statuses", repo="kwin"),
            entry("statuses", commit="a" * 12),
            entry("statuses", context=""),
            entry("statuses", context=None),
            entry("statuses", state="sucess"),
            entry("statuses", state="neutral"),
            entry("statuses", description=1),
            entry("statuses", target_url=False),
            entry("statuses", created_at="yesterday"),
            entry("statuses", created_at=1),
            entry("tags", repo="kwin"),
            entry("tags", tag="-v6.8.5-pf1"),
            entry("tags", tag=None),
            entry("tags", commit="A" * 40),
            entry("tags", ok="false"),
            entry("tags", ok=0),
            entry("tags", reason=None),
            entry("tags", reason=""),
            entry("branches", name=""),
            entry("branches", name=1),
            entry("branches", commit="abc"),
            entry("branches", fork_ci_ok="true"),
            entry("branches", fork_ci_ok=1),
            changed("discovery_floor", 6.84),
            changed("discovery_floor", ""),
            changed("discovery_floor", "6.8 .4"),
            changed("pf_release", "v0.9.1"),
            changed("pf_release", {"repo": "plasma-fusion", "commit": "a" * 40, "tag": "v0.9.1"}),
            changed("pf_release", {"repo": "archledger/plasma-fusion", "commit": "a" * 39,
                                   "tag": "v0.9.1"}),
            changed("pf_release", {"repo": "archledger/plasma-fusion", "commit": "a" * 40,
                                   "tag": ""}),
            entry("runs", title=1),
            entry("runs", title=""),
            entry("runs", status="done"),
            entry("runs", status="finished", conclusion=None),
            entry("runs", status=None),
            entry("runs", conclusion="failed"),
            entry("runs", conclusion=None),  # completed without a conclusion
            entry("runs", status="queued"),  # queued with a conclusion
            entry("runs", created_at="2026-12-13"),
            entry("runs", updated_at="2026-12-13"),
            entry("runs", updated_at=None),
            entry("runs", updated_at="2026-12-13T09:59:59Z"),  # before it was created
            entry("runs", number="61"),
            entry("runs", number=True),
            entry("runs", number=0),
            entry("runs", attempt="2"),
            entry("runs", attempt=0),
            entry("runs", attempt=1.5),
            changed("recipes_ref", "main"),
            changed("recipes_ref", "9ab6823"),
            changed("recipes_ref", None),
            changed("open_reports", "binding-158"),
            changed("open_reports", [1]),
            changed("open_reports", [""]),
        ]
        state_of(everything())
        for field, data in cases:
            with self.subTest(field=field, value=data[field]):
                with self.assertRaises(ValueError) as caught:
                    state_of(data)
                self.assertTrue(str(caught.exception).startswith(f"{field}: "),
                                caught.exception)

    def test_runs_are_attempts_with_github_conclusions(self):
        # Each entry is one attempt of a run: the same number and attempt twice is refused, and
        # another attempt of the same run is not. startup_failure is a conclusion GitHub gives a
        # run whose workflow could not start (the check suite's conclusion enum, REST API
        # description 1.1.4).
        first = everything()["runs"][0]
        with self.assertRaises(ValueError) as caught:
            state_of(changed("runs", [first, first | {"title": "t2"}])[1])
        self.assertTrue(str(caught.exception).startswith("runs: "), caught.exception)
        self.assertIn("run 61 attempt 2 twice", str(caught.exception))
        s = state_of(changed("runs", [first, first | {"attempt": 3}])[1])
        self.assertEqual([(r.number, r.attempt) for r in s.runs], [(61, 2), (61, 3)])
        s = state_of(entry("runs", conclusion="startup_failure")[1])
        self.assertEqual(s.runs[0].conclusion, "startup_failure")

    def test_refusals_say_what_is_wrong(self):
        def refusal(data) -> str:
            with self.assertRaises(ValueError) as caught:
                state_of(data)
            return str(caught.exception)

        run = everything()["runs"][1]
        for data in (entry("runs", status="queued")[1],
                     changed("runs", [run | {"conclusion": "success"}])[1]):
            self.assertIn("a run has a conclusion exactly when it is completed", refusal(data))
        self.assertIn("updated_at: ", refusal(entry("runs", updated_at="2026-12-13")[1]))
        # A record names the key it lacks and the one it does not know.
        message = refusal(changed("runs", [{k: v for k, v in run.items() if k != "number"}
                                           | {"numbre": 62}])[1])
        self.assertIn("missing ['number']", message)
        self.assertIn("not fields ['numbre']", message)
        # A tag check has no age: the same tag twice is refused without "newest".
        tag, status = everything()["tags"][0], everything()["statuses"][0]
        tags = refusal(changed("tags", [tag, tag])[1])
        self.assertTrue(tags.startswith("tags: "), tags)
        self.assertIn("twice", tags)
        self.assertNotIn("newest", tags)
        self.assertIn("give only the newest", refusal(changed("statuses", [status, status])[1]))

    def test_files_are_read_strictly(self):
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp)
            (directory / "minimal.json").write_text(json.dumps(minimal()))
            (directory / "derived.json").write_text('{"base": "minimal", "runs": []}')
            (directory / "twice.json").write_text(json.dumps(minimal())[:-1] + ', "runs": []}')
            (directory / "loop.json").write_text('{"base": "loop"}')
            self.assertEqual(load_state("derived", directory), state_of(minimal()))
            for name in ("twice", "loop", "missing"):
                with self.subTest(name), self.assertRaises(ValueError):
                    load_state(name, directory)


if __name__ == "__main__":
    unittest.main()
