#!/usr/bin/env python3
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The watch's steps in .github/workflows/watch.yml, one command per job.

    bin/watch.py check      the check job: gather.state, then decide.decide
    bin/watch.py dispatch   the dispatch job: gh workflow run build.yml for each Build
    bin/watch.py outcome    the promote job's summary: what promote.sh's and publish-live.sh's
                            exit statuses mean
    bin/watch.py report     the report job: report.sh for each Report and Resolve, and for the
                            promote job's outcome

check reads FIRST_PROMOTE, the owner's promote_set (empty for none). It writes to GITHUB_OUTPUT
  decision       the decision, a JSON list of actions, [] for none
  builds         how many of them are Builds
  promote        the set number of its Promote, or empty
  first-promote  that number again when it is the owner's first selection: promote_set, and no
                 live set (promote.sh refuses --first-promote with live, R45)
  approval       the Promote's evidence, the JSON list promote.sh --approval compares
and to GITHUB_STEP_SUMMARY the decision and rule 2a's waits: each set that can still be promoted
while [extra] is behind what it links, with each package and both versions. An action is one of

  {"promote": N, "approval": [STATUS, ...]}        STATUS as set.json's approval entries
  {"build": TITLE, "inputs": {INPUT: VALUE, ...}}  build.yml's run-name and inputs
  {"report": KEY, "title": TITLE, "body": BODY}
  {"resolve": KEY}

dispatch and report read DECISION, check's decision. report and outcome also read SET (check's
promote), PROMOTE_STATUS, LIVE_STATUS and PREVIOUS: the promote job's outputs, promote.sh's and
publish-live.sh's exit statuses (empty when one did not run) and the live set publish-live.sh
replaced (empty for the first). When promote.sh refuses (2, 7, 8, 9, 11 or a status it does not
document) or publish-live.sh does (2, 5), report opens promote-refused-<set>, and the watch skips
the set while that is open (decide, R65). After publish-live.sh's 6, 13 or another status it
opens publish-live-<set>, which a maintainer closes. After promote.sh's 10 rule 7 reports.

Exits 0, 2 with the reason on one line (our own text, so nothing read can start a workflow
command), or gh's or report.sh's status when one fails.
"""

import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Mapping
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = ROOT / "bin/report.sh"
SET = re.compile(r"[1-9][0-9]*")
RECOVER = "README.md, \"Recovering a promotion's publication\""
# bin/promote.sh --help, in brief.
PROMOTE = {
    2: "not eligible against live and [extra], live unreadable, inconsistent or changed "
       "meanwhile, a probe error, or a usage error",
    7: "binding or provenance: the signed artifact record, the artifact, its run attempt, "
       "provenance or check-set.sh is not verified (an API error included)",
    8: "owner tag: the fork's or Plasma Fusion's signed tag is not verified on the set's commit",
    9: "link gaps: [extra] lacks or has moved past a version the set links",
    10: "artifact gone: the set's artifact is confirmed expired or gone, so rule 7 rebuilds the "
        "set and its lanes run again",
    11: "approval: the approval evidence is not verified or does not match, or the owner's "
        "promote_set does not hold",
}


def encode(action) -> dict:
    """ACTION (decide's Promote, Build, Report or Resolve) as the decision's JSON."""
    from arch_repo.decide import Build, Promote, Report, Resolve

    if isinstance(action, Promote):
        return {"promote": action.set, "approval": [asdict(a) for a in action.approval]}
    if isinstance(action, Build):
        return {"build": action.request.title(), "inputs": action.request.inputs()}
    if isinstance(action, Report):
        return {"report": action.key, "title": action.title, "body": action.body}
    if isinstance(action, Resolve):
        return {"resolve": action.key}
    raise TypeError(f"not an action: {action!r}")


def waits(state) -> list[str]:
    """Rule 2a's waits, which are no action: each set that can still be promoted (no fork
    downgrade, its artifact there, current in its database or approved) while [extra] is behind
    what it links, and has moved past none of it (that is a relink). One line per package."""
    from arch_repo.decide import _approval, _current, _promotable, _usable
    from arch_repo.manifest import link_gaps

    lines = []
    for c in _usable(state):
        if not (_promotable(state, c)
                and (_current(state, c) or _approval(state, c).approval is not None)):
            continue
        gaps = link_gaps(c, state.extra_versions)
        if not gaps.past:
            lines += [f"- set {c.set} links {name} {built}, [extra] has {available or 'none'}"
                      for name, built, available in gaps.behind]
    return lines


def check(env: Mapping[str, str]) -> int:
    from arch_repo import decide, gather

    first = env.get("FIRST_PROMOTE", "")
    if first and not SET.fullmatch(first):
        print(f"watch: promote_set {first!r} is not a set number", file=sys.stderr)
        return 2
    state = gather.state(datetime.now(timezone.utc), int(first) if first else None)
    actions = decide.decide(state)
    decision = [encode(a) for a in actions]
    promote = [a for a in actions if isinstance(a, decide.Promote)]
    number = str(promote[0].set) if promote else ""
    outputs = {
        "decision": json.dumps(decision),
        "builds": str(sum(isinstance(a, decide.Build) for a in actions)),
        "promote": number,
        "first-promote": number if first and number == first and state.live is None else "",
        "approval": json.dumps([asdict(a) for a in promote[0].approval]) if promote else "",
    }
    # One line each: json.dumps escapes every newline.
    with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
        out.writelines(f"{name}={value}\n" for name, value in outputs.items())
    live = f"set {state.live.set}" if state.live else "none"
    summary = [f"Live: {live}. promote_set: {first or 'none'}.", "", "```json",
               json.dumps(decision, indent=2), "```"]
    waiting = waits(state)
    if waiting:
        summary += ["", "Waiting for [extra] to have what they link (rule 2a):", *waiting]
    with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
        out.write("\n".join(summary) + "\n")
    return 0


def decision_of(env: Mapping[str, str]) -> list[dict]:
    decision = json.loads(env["DECISION"])
    if not (isinstance(decision, list) and all(isinstance(a, dict) for a in decision)):
        raise ValueError("DECISION is not a JSON list of actions")
    return decision


def dispatch(env: Mapping[str, str]) -> int:
    """gh workflow run build.yml on main for each Build, in order, its inputs as -f fields. The
    first that fails stops the rest."""
    for action in decision_of(env):
        if "build" not in action:
            continue
        inputs = action["inputs"]
        if not (isinstance(inputs, dict)
                and all(isinstance(k, str) and isinstance(v, str) for k, v in inputs.items())):
            raise ValueError("a Build's inputs are not text")
        fields = [arg for name, value in inputs.items() for arg in ("-f", f"{name}={value}")]
        result = subprocess.run(["gh", "workflow", "run", "build.yml", "--repo",
                                 env["GITHUB_REPOSITORY"], "--ref", "main", *fields],
                                env=dict(env))
        if result.returncode:
            return result.returncode
        with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as out:
            out.write(f"Requested: {action['build']}\n")
    return 0


def outcome(env: Mapping[str, str]) -> tuple[str | None, str, str] | None:
    """The promote job's outcome: the key of the report it needs (None for none), a title and a
    text. None when promote.sh did not run."""
    n, promote = env.get("SET", ""), env.get("PROMOTE_STATUS", "")
    live, previous = env.get("LIVE_STATUS", ""), env.get("PREVIOUS", "")
    if not promote:
        return None
    held = (f"The watch skips set {n} while this issue is open. Close this issue to retry: the "
            f"watch then checks set {n} again and promotes it if it is still eligible. The watch "
            "resolves this issue itself once the set can no longer be promoted.")
    if promote != "0":
        code = int(promote) if promote.isdigit() else None
        title = f"Set {n} was not promoted: promote.sh exit {promote}"
        if code == 10:
            return None, title, f"promote.sh exit 10, {PROMOTE[10]} (relane-{n})."
        if code in PROMOTE:
            text = f"promote.sh refused set {n} (exit {promote}), {PROMOTE[code]}."
        else:
            text = (f"promote.sh exited {promote} for set {n}, which is not one of its statuses "
                    "(bin/promote.sh --help). Nothing was published.")
        return f"promote-refused-{n}", title, f"{text}\n\n{held}"
    if live == "":
        return None, f"Set {n} is signed, not published", (
            f"promote.sh signed set {n}, but publish-live.sh did not run: nothing was published.")
    if live == "0":
        return None, f"Set {n} is live", (
            f"live-{n} is published as the latest live release (publish-live.sh exit 0).")
    if live in ("2", "5"):
        if live == "2":
            what = (f"promote.sh signed set {n} but no published release changed as a result "
                    f"of this attempt (publish-live.sh exit 2). If GitHub has not listed "
                    f"draft live-{n} yet, wait for the listing to settle. "
                    "A fresh promotion can reuse a verified "
                    "matching empty draft. Inspect any uploaded assets before retrying.")
        else:
            what = (f"The draft live-{n} differs from the signed set and stays a draft "
                    "(publish-live.sh exit 5). A maintainer must resolve the mismatch first.")
        draft = f"See {RECOVER}. Do not rerun the promote job. A fresh promotion signs again."
        return (f"promote-refused-{n}", f"Set {n} was not published: publish-live.sh exit {live}",
                f"{what} {draft}\n\n{held}")
    if live == "6":
        if previous:
            earlier = f"live-{previous} is still latest"
            rollback = (f"the owner decides on a rollback, for example `gh release edit "
                        f"live-{previous} --latest`")
        else:
            earlier = "no live release is latest"
            rollback = "the owner decides what to do: this was the first live set"
        return f"publish-live-{n}", f"Set {n} may be live, not verified: publish-live.sh exit 6", (
            f"live-{n} may be published, but is not verified (publish-live.sh exit 6): GitHub's "
            "latest release or releases/latest/download/set.json was not confirmed to be set "
            f"{n}. Check `gh api repos/OWNER/NAME/releases/latest` and "
            f"releases/latest/download/set.json. If live-{n} is published, latest and serves its "
            f"own set.json, live is fine as it is. If live-{n} is still a draft and {earlier}, "
            f"treat it as exit 2: delete the draft live-{n} (`gh release delete live-{n}`). "
            f"Until it is gone, the next watch proposes set {n} again, signs it once more, and "
            f"publish-live.sh stops at the draft (exit 5 or 2), which opens promote-refused-{n}; "
            "once the draft is deleted, close that issue to promote it afresh. If "
            f"live-{n} is wrong, {rollback}. Do not rerun the promote job: it signs "
            f"again, and publish-live.sh stops at a published live-{n} whose signatures differ. "
            f"See {RECOVER}.")
    if live == "13":
        return f"publish-live-{n}", f"Set {n} is live; pruning is incomplete", (
            f"live-{n} is published and verified (publish-live.sh exit 13); the follow-up, "
            "pruning old live releases, is incomplete. Nothing needs undoing: the next live "
            "publication prunes again, or a maintainer deletes the old releases by hand.")
    return f"publish-live-{n}", f"Set {n}: publish-live.sh exited {live}", (
        f"publish-live.sh exited {live} for set {n}: check live-{n} and releases/latest. See "
        f"{RECOVER}.")


def summary_of_outcome(env: Mapping[str, str]) -> str:
    found = outcome(env)
    return "" if found is None else f"{found[1]}\n\n{found[2]}\n"


def run_link(env: Mapping[str, str]) -> str:
    number, attempt = env["GITHUB_RUN_ID"], env["GITHUB_RUN_ATTEMPT"]
    run = f"{env['GITHUB_SERVER_URL']}/{env['GITHUB_REPOSITORY']}/actions/runs/{number}"
    return f"[Run {number}, attempt {attempt}]({run}/attempts/{attempt})"


def report(env: Mapping[str, str]) -> int:
    """report.sh for each Report (open) and Resolve of the decision, in order, then for the
    promote job's outcome. A decision's report is as decide wrote it, so an unchanged condition
    leaves its issue unchanged; the outcome's names its run. Each call is made even when an
    earlier one failed; the first failure's status is returned."""
    calls = []
    for action in decision_of(env):
        if "report" in action:
            calls.append(["open", action["report"], action["title"], action["body"]])
        elif "resolve" in action:
            calls.append(["resolve", action["resolve"]])
    found = outcome(env)
    if found is not None and found[0] is not None:
        key, title, text = found
        calls.append(["open", key, title, f"{text}\n\n{run_link(env)}"])
    status = 0
    with tempfile.TemporaryDirectory(prefix="watch-report-") as tmp:
        body = Path(tmp) / "body"
        for call in calls:
            if call[0] == "open":
                body.write_text(call[3], encoding="utf-8")
                call[3] = str(body)
            result = subprocess.run([str(REPORT), *call], env=dict(env))
            status = status or result.returncode
    return status


def main(argv: list[str]) -> int:
    sys.path.insert(0, str(ROOT))
    commands = {"check": check, "dispatch": dispatch, "report": report}
    try:
        if argv == ["outcome"]:
            sys.stdout.write(summary_of_outcome(os.environ))
            return 0
        if len(argv) != 1 or argv[0] not in commands:
            raise ValueError("usage: watch.py check | dispatch | outcome | report")
        return commands[argv[0]](os.environ)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as error:
        reason = str(error)
    print(f"watch: {' '.join(reason.splitlines())}", file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
