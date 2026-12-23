# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""bin/watch.py, the steps of watch.yml's jobs, without GitHub or Arch.

Run from the top directory: python -m unittest discover -s tests -v

gather.state is replaced by a test state (tests/state_fixture.py), gh by a fake first on PATH
that logs its arguments, and bin/report.sh by a fake that logs each call and its body file.
"""

import importlib.util
import json
import os
import tempfile
import unittest
from dataclasses import asdict, replace
from datetime import timezone
from pathlib import Path
from unittest import mock

from arch_repo.decide import Build, BuildRequest, Promote, Report, Resolve, decide
from arch_repo.manifest import Source
from test_decide import FORK_UPDATE, NO_LIVE, base, linking, with_extra
from test_workflows import run_name

ROOT = Path(__file__).resolve().parents[1]
_spec = importlib.util.spec_from_file_location("watch", ROOT / "bin/watch.py")
watch = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(watch)

REPO = "archledger/plasma-fusion-full-arch"
KWIN, PF, RECIPES = "ab" * 20, "cd" * 20, "ef" * 20
CANDIDATE = BuildRequest("candidate", "testing", "repo",
                         Source("archledger/kwin", KWIN, "v6.8.5-pf1"),
                         Source("archledger/plasma-fusion", PF, "v0.9.1"), RECIPES, {}, None)
REBUILD = BuildRequest("rebuild", "extra", "repo",
                       Source("archledger/kwin", KWIN, "v6.8.4-pf1"),
                       Source("archledger/plasma-fusion", PF, "v0.9.1"), RECIPES,
                       {"qt6-base": "6.12.2"}, 157)
# A fake gh: logs its arguments as one JSON line, and exits $GH_STATUS (0 by default).
FAKE_GH = """\
#!/usr/bin/env python3
import json, os, sys
with open(os.environ["GH_LOG"], "a") as log:
    print(json.dumps(sys.argv[1:]), file=log)
sys.exit(int(os.environ.get("GH_STATUS", "0")))
"""
# A fake bin/report.sh: logs its arguments, with the body file's text in place of its name, and
# exits 2 for the key in $REFUSE_KEY.
FAKE_REPORT = """\
#!/usr/bin/env python3
import json, os, sys
args = sys.argv[1:]
if args[0] == "open":
    args[3] = open(args[3]).read()
with open(os.environ["REPORT_LOG"], "a") as log:
    print(json.dumps(args), file=log)
sys.exit(2 if args[1] == os.environ.get("REFUSE_KEY") else 0)
"""
RUN = {"GITHUB_SERVER_URL": "https://github.com", "GITHUB_REPOSITORY": REPO,
       "GITHUB_RUN_ID": "20000000070", "GITHUB_RUN_ATTEMPT": "1"}


def outputs(path: Path) -> dict[str, str]:
    """GITHUB_OUTPUT's name=value lines, each name once."""
    found = {}
    for line in path.read_text().splitlines():
        name, _, value = line.partition("=")
        assert name not in found, name
        found[name] = value
    return found


def waiting(state):
    """FORK_UPDATE's approved 160, linking kconfig 6.33.0 while [extra] has 6.32.0."""
    return linking(state, 160, "6.33.0")


class CheckTest(unittest.TestCase):
    """watch.py check: gather, decide, the job's outputs and its summary."""

    def check(self, state, first: str = ""):
        with tempfile.TemporaryDirectory() as tmp:
            out, summary = Path(tmp) / "output", Path(tmp) / "summary"
            env = {"GITHUB_OUTPUT": str(out), "GITHUB_STEP_SUMMARY": str(summary),
                   "FIRST_PROMOTE": first}
            calls = []

            def read(now, first_promote):
                calls.append((now, first_promote))
                return replace(state, first_promote=first_promote)

            with mock.patch("arch_repo.gather.state", read):
                status = watch.check(env)
            return (status, calls, outputs(out) if out.exists() else None,
                    summary.read_text() if summary.exists() else "")

    def test_first_promote_is_the_owners_selection_without_live(self):
        s = base(NO_LIVE)
        status, calls, found, summary = self.check(s, "157")
        self.assertEqual(status, 0)
        [(now, first)] = calls
        self.assertEqual((now.tzinfo, first), (timezone.utc, 157))
        [promote] = decide(replace(s, first_promote=157))
        self.assertIsInstance(promote, Promote)
        approval = [asdict(a) for a in promote.approval]
        self.assertEqual(json.loads(found["decision"]), [{"promote": 157, "approval": approval}])
        # The promote job writes approval to AFILE as it is: promote.sh compares it field for
        # field with the statuses it reads again.
        self.assertEqual(json.loads(found["approval"]), approval)
        self.assertEqual({k: found[k] for k in ("builds", "promote", "first-promote")},
                         {"builds": "0", "promote": "157", "first-promote": "157"})
        self.assertIn('"promote": 157', summary)
        self.assertIn("Live: none", summary)

    def test_scheduled_check_without_live_promotes_nothing(self):
        status, calls, found, _ = self.check(base(NO_LIVE))
        self.assertEqual(status, 0)
        self.assertEqual([first for _, first in calls], [None])
        self.assertEqual(found, {"decision": "[]", "builds": "0", "promote": "",
                                 "first-promote": "", "approval": ""})

    def test_promote_set_with_live_is_no_first_promotion(self):
        # With live, rule 2 promotes without the owner's selection, and promote.sh refuses
        # --first-promote (R45): the job must not pass it.
        s = with_extra(waiting(base(FORK_UPDATE)), {"kconfig": "6.33.0"})
        status, _, found, summary = self.check(s, "160")
        self.assertEqual(status, 0)
        self.assertEqual((found["promote"], found["first-promote"]), ("160", ""))
        self.assertIn("Live: set 157", summary)

    def test_promote_set_must_be_a_set_number(self):
        for value in ("0", "x", " 157", "157 ", "0157", "157\n", "-157"):
            with self.subTest(value=value):
                status, calls, found, _ = self.check(base(NO_LIVE), value)
                self.assertEqual(status, 2)
                self.assertEqual((calls, found), ([], None))

    def test_builds_are_counted_and_summarized(self):
        # A set linking past [extra] is relinked: one Build, and its report.
        s = with_extra(waiting(base(FORK_UPDATE)), {"kconfig": "6.34.0"})
        actions = decide(s)
        builds = [a for a in actions if isinstance(a, Build)]
        self.assertEqual(len(builds), 1)
        _, _, found, summary = self.check(s)
        self.assertEqual(found["builds"], "1")
        decision = json.loads(found["decision"])
        self.assertIn({"build": builds[0].request.title(), "inputs": builds[0].request.inputs()},
                      decision)
        self.assertIn(builds[0].request.title(), summary)

    def test_summary_names_what_waits_for_extra(self):
        # Rule 2a: a set that can still be promoted waits while [extra] is behind what it links.
        # That is no action; the summary names each package and both versions (11b).
        s = waiting(base(FORK_UPDATE))
        line = "- set 160 links kconfig 6.33.0, [extra] has 6.32.0"
        _, _, found, summary = self.check(s)
        self.assertEqual(found["decision"], "[]")
        self.assertIn(line, summary)
        for what, changed in (
            ("[extra] caught up", with_extra(s, {"kconfig": "6.33.0"})),
            ("[extra] moved past: a relink", with_extra(s, {"kconfig": "6.34.0"})),
            ("its artifact gone", replace(s, artifact_ok={**s.artifact_ok, 160: False})),
        ):
            with self.subTest(what):
                self.assertNotIn("- set 160 links", self.check(changed)[3])
        _, _, _, summary = self.check(with_extra(s, {"kconfig": None}))
        self.assertIn("- set 160 links kconfig 6.33.0, [extra] has none", summary)


class EncodeTest(unittest.TestCase):
    def test_each_action_as_json(self):
        self.assertEqual(watch.encode(Build(REBUILD)),
                         {"build": REBUILD.title(), "inputs": REBUILD.inputs()})
        self.assertEqual(watch.encode(Report("other-move", "T", "B")),
                         {"report": "other-move", "title": "T", "body": "B"})
        self.assertEqual(watch.encode(Resolve("other-move")), {"resolve": "other-move"})


class DispatchTest(unittest.TestCase):
    def dispatch(self, decision, gh_status: int = 0):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "gh").write_text(FAKE_GH)
            (tmp / "gh").chmod(0o755)
            log, summary = tmp / "gh.log", tmp / "summary"
            env = {"PATH": f"{tmp}:{os.environ['PATH']}", "GH_LOG": str(log),
                   "GH_STATUS": str(gh_status), "GH_TOKEN": "test-token",
                   "GITHUB_REPOSITORY": REPO, "GITHUB_STEP_SUMMARY": str(summary),
                   "DECISION": json.dumps(decision)}
            status = watch.dispatch(env)
            calls = [json.loads(line) for line in log.read_text().splitlines()] \
                if log.exists() else []
            return status, calls, summary.read_text() if summary.exists() else ""

    def test_one_dispatch_per_build_with_its_inputs(self):
        decision = [watch.encode(a) for a in (
            Build(CANDIDATE), Report("relink-160", "T", "B"), Build(REBUILD),
            Resolve("other-move"), Promote(160, []))]
        status, calls, summary = self.dispatch(decision)
        self.assertEqual(status, 0)
        self.assertEqual(len(calls), 2)
        for call, request in zip(calls, (CANDIDATE, REBUILD)):
            with self.subTest(request.kind):
                self.assertEqual(call[:7], ["workflow", "run", "build.yml", "--repo", REPO,
                                            "--ref", "main"])
                fields = call[7:]
                self.assertEqual(fields[::2], ["-f"] * (len(fields) // 2))
                inputs = dict(f.split("=", 1) for f in fields[1::2])
                self.assertEqual(inputs, request.inputs())
                # build.yml names the run it starts with exactly the title rule 9 compares.
                self.assertEqual(run_name(inputs), request.title())
                self.assertIn(request.title(), summary)
        self.assertIn("live_set=157", calls[1])

    def test_nothing_to_dispatch(self):
        self.assertEqual(self.dispatch([])[:2], (0, []))

    def test_a_failed_dispatch_fails_the_job(self):
        status, calls, _ = self.dispatch([watch.encode(Build(CANDIDATE)),
                                          watch.encode(Build(REBUILD))], gh_status=1)
        self.assertNotEqual(status, 0)
        self.assertEqual(len(calls), 1)


class ReportTest(unittest.TestCase):
    def report(self, decision=(), expected_status=0, **outcome):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            fake = tmp / "report.sh"
            fake.write_text(FAKE_REPORT)
            fake.chmod(0o755)
            log = tmp / "report.log"
            env = {"PATH": os.environ["PATH"], "REPORT_LOG": str(log), **RUN,
                   "DECISION": json.dumps(list(decision)), "SET": "", "PROMOTE_STATUS": "",
                   "LIVE_STATUS": "", "PREVIOUS": "", **outcome}
            with mock.patch.object(watch, "REPORT", fake):
                status = watch.report(env)
            self.assertEqual(status, expected_status)
            return [json.loads(line) for line in log.read_text().splitlines()] \
                if log.exists() else []

    def test_decision_reports_and_resolves(self):
        decision = [watch.encode(a) for a in (
            Promote(160, []), Report("relink-160", "Set 160 is rebuilt", "Body\nlines"),
            Build(CANDIDATE), Resolve("other-move"))]
        self.assertEqual(self.report(decision), [
            ["open", "relink-160", "Set 160 is rebuilt", "Body\nlines"],
            ["resolve", "other-move"]])

    def test_one_failed_report_stops_no_other(self):
        decision = [watch.encode(a) for a in (
            Report("relink-160", "T", "B"), Report("other-move", "T", "B"),
            Resolve("relane-158"))]
        calls = self.report(decision, expected_status=2, REFUSE_KEY="relink-160", SET="161",
                            PROMOTE_STATUS="9")
        self.assertEqual([call[:2] for call in calls], [
            ["open", "relink-160"], ["open", "other-move"], ["resolve", "relane-158"],
            ["open", "promote-refused-161"]])

    def test_promote_sh_refusal_holds_the_set(self):
        # R65: the watch skips the set while promote-refused-<set> is open; closing it retries.
        meanings = {2: "not eligible", 7: "binding or provenance", 8: "owner tag",
                    9: "link gaps", 11: "approval", 1: "exited 1"}
        decision = [watch.encode(Report("relink-158", "T", "B"))]
        for status, meaning in meanings.items():
            with self.subTest(status=status):
                calls = self.report(decision, SET="160", PROMOTE_STATUS=str(status))
                self.assertEqual(calls[0][:2], ["open", "relink-158"])
                [(operation, key, title, body)] = calls[1:]
                self.assertEqual((operation, key), ("open", "promote-refused-160"))
                self.assertIn(f"exit {status}", title + body)
                self.assertIn(meaning, body)
                self.assertIn("skips set 160 while this issue is open", body)
                self.assertIn("Close this issue to retry", body)
                self.assertIn("[Run 20000000070, attempt 1](https://github.com/"
                              f"{REPO}/actions/runs/20000000070/attempts/1)", body)

    def test_expired_artifact_is_left_to_rule_7(self):
        self.assertEqual(self.report(SET="160", PROMOTE_STATUS="10"), [])

    def test_nothing_after_a_publication_or_without_a_promotion(self):
        self.assertEqual(self.report(SET="160", PROMOTE_STATUS="0", LIVE_STATUS="0",
                                     PREVIOUS="157"), [])
        self.assertEqual(self.report(), [])

    def test_publish_live_outcome(self):
        recover = "Recovering a promotion's publication"
        expected = {
            "2": ("promote-refused-160", ["publish-live.sh exit 2",
                                          "no published release changed as a result "
                                          "of this attempt",
                                          "draft live-160", recover,
                                          "wait for the listing", "empty draft",
                                          "skips set 160 while this issue is open"]),
            "5": ("promote-refused-160", ["publish-live.sh exit 5", "differs",
                                          "draft live-160", recover]),
            # While the draft stays, the next watch proposes 160 again and publish-live.sh stops
            # at the draft, which opens promote-refused-160: the maintainer deletes the draft.
            "6": ("publish-live-160", ["publish-live.sh exit 6", "may be published",
                                       "not verified", "releases/latest",
                                       "If live-160 is still a draft and live-157 is still "
                                       "latest, treat it as exit 2", "delete the draft live-160",
                                       "the next watch proposes set 160 again",
                                       "stops at the draft (exit 5 or 2)",
                                       "which opens promote-refused-160", recover,
                                       "gh release edit live-157 --latest"]),
            "13": ("publish-live-160", ["publish-live.sh exit 13", "published and verified",
                                        "pruning", "Nothing needs undoing"]),
            "3": ("publish-live-160", ["publish-live.sh exited 3", "releases/latest"]),
        }
        for status, (key, words) in expected.items():
            with self.subTest(status=status):
                [(operation, got, title, body)] = self.report(
                    SET="160", PROMOTE_STATUS="0", LIVE_STATUS=status, PREVIOUS="157")
                self.assertEqual((operation, got), ("open", key))
                for word in words:
                    self.assertIn(word, title + "\n" + body)
                if status not in ("2", "5"):
                    # Exit 6 and 13 are never called refused; exit 6 only names the issue a
                    # later refusal opens.
                    self.assertNotIn("refused", (title + body).replace("promote-refused-160", ""))
                self.assertNotIn("promotes set 160 afresh", body)
        # The first promotion replaces no live set.
        [(_, _, _, body)] = self.report(SET="157", PROMOTE_STATUS="0", LIVE_STATUS="6",
                                        PREVIOUS="")
        self.assertIn("If live-157 is still a draft and no live release is latest, treat it as "
                      "exit 2", body)
        self.assertNotIn("live- ", body)


class OutcomeTest(unittest.TestCase):
    """watch.py outcome: the promote job's summary of what each exit status means."""

    def test_every_status_is_explained(self):
        cases = {
            ("0", "0"): "published as the latest live release",
            ("2", ""): "refused",
            ("7", ""): "binding or provenance",
            ("8", ""): "owner tag",
            ("9", ""): "link gaps",
            ("10", ""): "rule 7",
            ("11", ""): "approval",
            ("0", "2"): "no published release changed",
            ("0", "5"): "differs from the signed set",
            ("0", "6"): "treat it as exit 2",
            ("0", "13"): "published and verified",
        }
        for (promote, live), words in cases.items():
            with self.subTest(promote=promote, live=live):
                text = watch.summary_of_outcome({"SET": "160", "PROMOTE_STATUS": promote,
                                                 "LIVE_STATUS": live, "PREVIOUS": "157", **RUN})
                self.assertIn(words, text)
                if live in ("6", "13"):
                    self.assertNotIn("refused", text.replace("promote-refused-160", ""))
        self.assertEqual(watch.summary_of_outcome({"SET": "160", "PROMOTE_STATUS": "",
                                                   "LIVE_STATUS": "", "PREVIOUS": "", **RUN}),
                         "")


if __name__ == "__main__":
    unittest.main()
