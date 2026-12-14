# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The workflows' security rules and this repository's pins, read with PyYAML.

Run from the top directory: python -m unittest discover -s tests -v

Each job test prints the jobs it examined. A job test fails when EXPECTED_JOBS names a job of
its kind (KINDS) that it did not examine, so it cannot pass vacuously once that job exists.
CheckSelfTest feeds the checks synthetic workflows to show that each one catches what it is for.
"""

import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import NamedTuple
from unittest import mock

import yaml

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW_DIR = ROOT / ".github" / "workflows"

# The jobs that must exist, by workflow file.
EXPECTED_JOBS: dict[str, tuple[str, ...]] = {
    "build.yml": ("build", "attest", "verify-set", "publish-throwaway", "publish-repo", "report"),
    "watch.yml": ("check", "dispatch", "promote", "report"),
}

# The kind of each job named above, by job name, for the job tests' non-vacuity rule.
KINDS: dict[str, frozenset[str]] = {
    # Builds source: no secret, no environment, and only contents: read.
    "source-building": frozenset({"build"}),
    # Attests a build's packages: no secret, no environment, nothing built or checked out
    # (pre-flight ruling R21).
    "attesting": frozenset({"attest"}),
    # Runs in the environment repo-signing.
    "signing": frozenset({"publish-throwaway", "publish-repo", "promote"}),
    # Names the repository key's secret.
    "secret": frozenset({"publish-repo", "promote"}),
    # Holds contents: write.
    "publishing": frozenset({"publish-throwaway", "publish-repo", "promote"}),
}

ENVIRONMENT = "repo-signing"
SIGNING_SECRET = "ARCH_REPO_SIGNING_KEY"
PUBLISH_CONCURRENCY = {"group": "arch-repo-publish", "cancel-in-progress": False}
# GitHub grants permissions per job. The build job runs recipes and podman build, so it holds no
# id-token; the attest job holds the two the attestation needs, and builds nothing (R21).
BUILD_PERMISSIONS = {"contents": "read"}
ATTEST_PERMISSIONS = {"contents": "read", "id-token": "write", "attestations": "write"}
# The check names the main branch's ruleset requires (tests, DCO and attribution) and lint.
CHECK_NAMES = {"checks.yml": {"tests", "lint"}, "commits.yml": {"DCO and attribution"}}

# The only actions a job in the environment repo-signing may use: whatever runs there can reach
# the signing key. Add one only with a review of what it runs.
SIGNING_ACTIONS = frozenset({"actions/checkout", "actions/download-artifact"})
# The only actions the attest job may use: it holds id-token: write.
ATTEST_ACTIONS = frozenset({"actions/download-artifact", "actions/attest-build-provenance"})
# The only scripts its run: steps may hold, compared with whitespace normalised: the check that
# the upload identity is valid, and the check that the download holds only runner-owned files
# and directories. Anything else, however spelled, could run what it downloaded.
ATTEST_SCRIPTS = (
    """\
set -euo pipefail
if ! [[ $SET =~ ^[1-9][0-9]*$ && $ARTIFACT_ID =~ ^[1-9][0-9]*$ &&
        $UPLOAD_ATTEMPT =~ ^[1-9][0-9]*$ && $ARTIFACT_DIGEST =~ ^[0-9a-f]{64}$ ]]; then
  echo 'Invalid or missing set upload identity; dispatch a fresh build' >&2
  exit 2
fi
if [[ $REPO_CANDIDATE = true && $GITHUB_RUN_ATTEMPT != "$UPLOAD_ATTEMPT" ]]; then
  echo 'A repository candidate must be attested in its upload attempt' >&2
  exit 2
fi
""",
    """\
set -euo pipefail
if [ ! -d set ] || [ -L set ]; then
  echo "set is not a directory" >&2
  exit 1
fi
bad=$(find set -mindepth 1 ! -type f ! -type d)
others=$(find set -mindepth 1 ! -user "$(id -u)")
if [ -n "$bad" ] || [ -n "$others" ]; then
  echo "the downloaded set holds what a set may not hold:" >&2
  printf '%s\\n' "$bad" "$others" | sed '/^$/d' >&2
  exit 1
fi
""",
)

PINNED = re.compile(r"[^@\s]+@[0-9a-f]{40}")
USES_LINE = re.compile(r"^\s*(?:-\s+)?uses:\s*(\S+)[ \t]*(#.*)?$", re.MULTILINE)
VERSION_COMMENT = re.compile(r"#\s*v\d+(\.\d+)*\s*$")
# ${{ … }}, whose end is the first }} outside a single-quoted string.
EXPRESSION = re.compile(r"\$\{\{((?:'[^']*'|[^'])*?)\}\}")
# Inside an expression: a string literal, skipped, or the secrets context (ctx), with the secret
# it names when the next token is a property (prop) or a quoted index (sq, dq).
SECRETS_USE = re.compile(
    r"""'(?:[^']|'')*'|"[^"]*"|(?<![\w.-])(?P<ctx>secrets)(?![\w-])"""
    r"""(?:\s*\.\s*(?P<prop>[A-Za-z_][\w-]*)|\s*\[\s*(?:'(?P<sq>[^']*)'|"(?P<dq>[^"]*)")\s*\])?""",
    re.IGNORECASE)
WHOLE_CONTEXT = "the whole secrets context"
INHERIT = "secrets: inherit"
RECIPE_RUN = re.compile(r"\b(makepkg|podman)\b|\b(build-set|stamp|pins)\.sh\b")
CLONE_RUN = re.compile(r"\bgit\s+clone\b|\bgh\s+repo\s+clone\b")
THIS_REPOSITORY = "${{ github.repository }}"

# build.yml: the build job (the image, the container's environment and mounts, the guard on its
# output and the set artifact a promotion publishes) and the attest job.
BUILD_WORKFLOW, BUILD_JOB, ATTEST_JOB = "build.yml", "build", "attest"
ATTEST = "actions/attest-build-provenance@4d101475d8b20a2381f78447822ac1eab6504dd8"
DOWNLOAD = "actions/download-artifact@"
UPLOAD = "actions/upload-artifact@"
PUBLISHERS = ("publish-throwaway", "publish-repo")
VERIFY = "verify-set"
DOWNLOAD_PIN = DOWNLOAD + "9000827ccba6bdab643e8b6fd33ac0654aef8333"
UPLOAD_PIN = UPLOAD + "cf430e030ddbb5b0abf93d22962f4752f3646cd9"
SET_OUTPUT = "${{ needs.build.outputs.set }}"
JOB_TOKEN = "${{ github.token }}"
SET_DIR = "/tmp/arch-repo-set"
OUT = "out"  # build-set.sh's output directory on the runner
SET_RETENTION_DAYS = 90  # the most a public repository allows (pre-flight R7)
# The guard on a directory the container wrote or an artifact brought: anything but a regular
# file or a directory (a symlink upload-artifact would follow, a FIFO) fails the job ...
GUARD_TYPES = re.compile(r"\bfind\s+(\S+)\s+-mindepth\s+1\s+!\s+-type\s+f\s+!\s+-type\s+d\b")
# ... and so does an entry the runner's user does not own (rootless podman maps the container's
# other users to subordinate ids).
GUARD_OWNER = re.compile(r"""\bfind\s+(\S+)\s+-mindepth\s+1\s+!\s+-user\s+"?\$\(id -u\)"?""")
# The workspace, as a podman run step names it.
WORKSPACE = ("$PWD", "${PWD}", "$GITHUB_WORKSPACE", "${GITHUB_WORKSPACE}")
DIGITS_CHECK = re.compile(r"=~\s*\^\[0-9\]\+\$")
# podman build's --from naming image.ref's digest-pinned base.
PINNED_BASE = re.compile(r"""--from[ =]+"\$\((?:cat |< ?)image\.ref\)\"""")
# The options that hand the runner's environment to a container: all of it, a file of it, or
# one variable (-e NAME, -e NAME=VALUE, --env NAME, --env=NAME=VALUE, any quoting).
ENV_HOST = re.compile(r"--env-host\b|--env-file\b")
ENV_OPTION = re.compile(r"""(?:^|\s)(?:-e|--env)(?:=|\s+)(['"]?)([^\s'"=]+)""")
# Variables that carry the runner's tokens; a wildcard (-e 'ACTIONS*') passes many at once.
RUNNER_TOKEN = re.compile(r"ACTIONS_|GITHUB_TOKEN|\*")
# A name read from a variable cannot be checked, so it is refused too.
COMPUTED_NAME = re.compile(r"[$`]")
RUN_NAME_PARTS = ("inputs.recipes_commit || 'default'", "inputs.expect || '-'",
                  "inputs.signing", "inputs.kwin_tag || '-'", "inputs.pf_tag || '-'",
                  "inputs.live_set || '-'")
# An expression of build.yml's run-name: an input, or an input with the text used when it is empty.
RUN_NAME_VALUE = re.compile(r"inputs\.([a-z_]+)(?: \|\| '([^']*)')?")
# What a job runs through this repository's programs, for the permission test: a script's
# bin/NAME and python -m arch_repo.MODULE, and a module's ROOT / "bin/NAME". Comment lines are
# skipped, and a docstring that only names a program runs nothing.
SCRIPT_CALL = re.compile(r"(?<![\w.-])bin/([\w.-]+\.(?:sh|py))\b")
MODULE_RUN = re.compile(r"-m\s+arch_repo\.(\w+)")
PYTHON_CALL = re.compile(r"""\bROOT\s*/\s*["']bin/([\w.-]+)["']""")
# Reading a run, its attempts or an artifact needs actions: read: gh in a script, gh or api() in a
# module.
ACTIONS_READ = re.compile(r"\bgh\s+(?:run\s+download|api\b[^\n]*actions/runs/)"
                          r"""|\b(?:gh\("api",\s*|api\()f?["']repos/[^"'\n]*/actions/"""
                          r"(?:runs|artifacts)/")


def run_through(scripts: str) -> tuple[set[str], str]:
    """The programs of this repository that SCRIPTS run, directly or through each other, and the
    code of SCRIPTS and of each of them (bin/promote.sh's checks are arch_repo/promote.py)."""
    found, code, todo = set(), [], [("sh", scripts)]
    while todo:
        kind, text = todo.pop()
        lines = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("#"))
        code.append(lines)
        if kind == "sh":
            names = [f"bin/{name}" for name in SCRIPT_CALL.findall(lines)]
            names += [f"arch_repo/{module}.py" for module in MODULE_RUN.findall(lines)]
        else:
            names = [f"bin/{name}" for name in PYTHON_CALL.findall(lines)]
        for name in names:
            if name not in found and (ROOT / name).is_file():
                found.add(name)
                todo.append(("py" if name.endswith(".py") else "sh", (ROOT / name).read_text()))
    return found, "\n".join(code)


class Workflow(NamedTuple):
    name: str
    doc: dict
    text: str


def parse(name: str, text: str) -> Workflow:
    return Workflow(name, yaml.safe_load(text) or {}, text)


def load_workflows(directory: Path = WORKFLOW_DIR) -> list[Workflow]:
    paths = sorted(p for p in directory.glob("*") if p.suffix in (".yml", ".yaml"))
    return [parse(p.name, p.read_text(encoding="utf-8")) for p in paths]


def jobs(workflows):
    for wf in workflows:
        for job_id, job in (wf.doc.get("jobs") or {}).items():
            yield wf, job_id, job or {}


def strings(node):
    if isinstance(node, str):
        yield node
    elif isinstance(node, dict):
        for key, value in node.items():
            yield from strings(key)
            yield from strings(value)
    elif isinstance(node, list):
        for value in node:
            yield from strings(value)


def if_values(node):
    """The value of every if: key in NODE, which is an expression even without ${{ }}."""
    if isinstance(node, dict):
        for key, value in node.items():
            if key == "if" and isinstance(value, str):
                yield value
            yield from if_values(value)
    elif isinstance(node, list):
        for value in node:
            yield from if_values(value)


def expressions(node):
    for s in strings(node):
        yield from (m.group(1) for m in EXPRESSION.finditer(s))
    yield from if_values(node)


def secret_names(node) -> set[str]:
    """The secrets NODE's expressions name, upper-case (GitHub ignores their case).

    Any use of the context other than secrets.NAME or secrets['NAME'] gives WHOLE_CONTEXT, and
    a reusable workflow call's `secrets: inherit` gives INHERIT. Text outside expressions, such
    as a run: script's prose, is not read.
    """
    names = set()
    for expr in expressions(node):
        for m in SECRETS_USE.finditer(expr):
            if m.group("ctx"):
                name = m.group("prop") or m.group("sq") or m.group("dq")
                names.add(name.upper() if name else WHOLE_CONTEXT)
    if isinstance(node, dict) and node.get("secrets") == "inherit":
        names.add(INHERIT)
    return names


def described(names) -> str:
    return ", ".join(n if n in (WHOLE_CONTEXT, INHERIT) else f"secrets.{n}" for n in sorted(names))


def environment_name(job: dict):
    env = job.get("environment")
    return env.get("name") if isinstance(env, dict) else env


def contents_write(wf: Workflow, job: dict) -> bool:
    perms = job.get("permissions", wf.doc.get("permissions"))
    return perms == "write-all" or (isinstance(perms, dict) and perms.get("contents") == "write")


def unexamined(kind, examined, expected) -> list[str]:
    """The jobs EXPECTED_JOBS names of KIND (every job for None) that a check did not examine."""
    names = KINDS[kind] if kind else None
    want = {(wf, j) for wf, js in expected.items() for j in js if names is None or j in names}
    what = f"a {kind} job" if kind else "a job"
    return [f"{wf}: {j} is expected as {what} but was not examined"
            for wf, j in sorted(want - examined)]


def check_expected_jobs(workflows, expected):
    found = {(wf.name, job_id) for wf, job_id, _ in jobs(workflows)}
    want = {(wf, j) for wf, js in expected.items() for j in js}
    return found & want, [f"{wf}: job {j} is missing" for wf, j in sorted(want - found)]


def check_pinned(workflows, expected):
    examined, problems = set(), []
    for wf, job_id, job in jobs(workflows):
        examined.add((wf.name, job_id))
        refs = [job["uses"]] if "uses" in job else []
        refs += [step["uses"] for step in job.get("steps") or [] if "uses" in step]
        for ref in refs:
            if not PINNED.fullmatch(ref):
                problems.append(f"{wf.name}: {job_id}: {ref} is not pinned by a full commit SHA")
    for wf in workflows:
        for m in USES_LINE.finditer(wf.text):
            if not VERSION_COMMENT.search(m.group(2) or ""):
                problems.append(f"{wf.name}: {m.group(1)} has no version comment (# vX.Y.Z)")
    return examined, problems + unexamined(None, examined, expected)


def check_top_level_permissions(workflows, expected):
    examined, problems = set(), []
    for wf in workflows:
        examined.add((wf.name, "*"))
        perms = wf.doc.get("permissions")
        read_only = perms == "read-all" or (
            isinstance(perms, dict) and all(v in ("read", "none") for v in perms.values()))
        if not read_only:
            problems.append(f"{wf.name}: top-level permissions {perms!r} are not read-only")
    names = {wf for wf, _ in examined}
    problems += [f"{wf} is expected but was not examined" for wf in sorted(set(expected) - names)]
    return examined, problems


def check_signing_secret(workflows, expected):
    examined, problems = set(), []
    for wf in workflows:
        outside = {k: v for k, v in wf.doc.items() if k != "jobs"}
        other = secret_names(outside) - {"GITHUB_TOKEN"}
        if other:
            problems.append(f"{wf.name}: uses {described(other)} outside a job")
    for wf, job_id, job in jobs(workflows):
        names = secret_names(job)
        other = names - {SIGNING_SECRET, "GITHUB_TOKEN"}
        if other:
            problems.append(f"{wf.name}: {job_id}: uses {described(other)}")
        if SIGNING_SECRET in names:
            examined.add((wf.name, job_id))
            if environment_name(job) != ENVIRONMENT:
                problems.append(f"{wf.name}: {job_id}: names {SIGNING_SECRET} "
                                f"outside {ENVIRONMENT}")
    return examined, problems + unexamined("secret", examined, expected)


def check_source_building(workflows, expected):
    examined, problems = set(), []
    for wf, job_id, job in jobs(workflows):
        if job_id not in KINDS["source-building"]:
            continue
        examined.add((wf.name, job_id))
        if secret_names(job):
            problems.append(f"{wf.name}: {job_id}: uses {described(secret_names(job))}")
        if "environment" in job:
            problems.append(f"{wf.name}: {job_id}: has an environment")
        if job.get("permissions") != BUILD_PERMISSIONS:
            problems.append(f"{wf.name}: {job_id}: permissions {job.get('permissions')!r}")
    return examined, problems + unexamined("source-building", examined, expected)


def check_signing_jobs(workflows, expected):
    examined, problems = set(), []
    for wf, job_id, job in jobs(workflows):
        if environment_name(job) != ENVIRONMENT:
            continue
        examined.add((wf.name, job_id))
        if "uses" in job:
            problems.append(f"{wf.name}: {job_id}: calls the reusable workflow {job['uses']}")
        for step in job.get("steps") or []:
            run = step.get("run") or ""
            if RECIPE_RUN.search(run):
                problems.append(f"{wf.name}: {job_id}: runs {RECIPE_RUN.search(run).group(0)}")
            if CLONE_RUN.search(run):
                problems.append(f"{wf.name}: {job_id}: clones a repository")
            ref = str(step.get("uses", ""))
            if ref and ref.split("@", 1)[0] not in SIGNING_ACTIONS:
                problems.append(f"{wf.name}: {job_id}: uses {ref}, not in SIGNING_ACTIONS")
            if ref.startswith("actions/checkout@"):
                repo = (step.get("with") or {}).get("repository", THIS_REPOSITORY)
                if repo != THIS_REPOSITORY:
                    problems.append(f"{wf.name}: {job_id}: checks out {repo}")
    return examined, problems + unexamined("signing", examined, expected)


def check_publishing_concurrency(workflows, expected):
    examined, problems = set(), []
    for wf, job_id, job in jobs(workflows):
        if not contents_write(wf, job):
            continue
        examined.add((wf.name, job_id))
        if job.get("concurrency") != PUBLISH_CONCURRENCY:
            problems.append(f"{wf.name}: {job_id}: concurrency {job.get('concurrency')!r}")
    return examined, problems + unexamined("publishing", examined, expected)


def check_publishing_environment(workflows, expected):
    examined, problems = set(), []
    for wf, job_id, job in jobs(workflows):
        if not contents_write(wf, job):
            continue
        examined.add((wf.name, job_id))
        if environment_name(job) != ENVIRONMENT:
            problems.append(f"{wf.name}: {job_id}: environment {environment_name(job)!r}")
    return examined, problems + unexamined("publishing", examined, expected)


def script(step: dict) -> str:
    """A step's run: script without its comment lines, its backslash continuations joined."""
    lines = str(step.get("run") or "").replace("\\\n", " ").splitlines()
    return "\n".join(line for line in lines if not line.lstrip().startswith("#"))


def needs(job: dict) -> list[str]:
    value = job.get("needs") or []
    return [value] if isinstance(value, str) else list(value)


def normalised(text: str) -> str:
    """TEXT with every run of whitespace one space, and none at either end."""
    return " ".join(text.split())


def check_attesting(workflows, expected):
    examined, problems = set(), []
    for wf, job_id, job in jobs(workflows):
        if job_id not in KINDS["attesting"]:
            continue
        examined.add((wf.name, job_id))
        where = f"{wf.name}: {job_id}"
        if secret_names(job):
            problems.append(f"{where}: uses {described(secret_names(job))}")
        if "environment" in job:
            problems.append(f"{where}: has an environment")
        if job.get("permissions") != ATTEST_PERMISSIONS:
            problems.append(f"{where}: permissions {job.get('permissions')!r}")
        if BUILD_JOB not in needs(job):
            problems.append(f"{where}: does not need {BUILD_JOB}")
        if "uses" in job:
            problems.append(f"{where}: calls the reusable workflow {job['uses']}")
        if "defaults" in job:
            problems.append(f"{where}: sets defaults (a shell for its scripts)")
        allowed = {normalised(text) for text in ATTEST_SCRIPTS}
        for step in job.get("steps") or []:
            ref = str(step.get("uses", ""))
            if ref and ref.split("@", 1)[0] not in ATTEST_ACTIONS:
                problems.append(f"{where}: uses {ref}, not in ATTEST_ACTIONS")
            if "run" in step and normalised(str(step["run"])) not in allowed:
                problems.append(f"{where}: runs a script that is not in ATTEST_SCRIPTS: "
                                f"{normalised(str(step['run']))[:80]!r}")
            if "shell" in step:
                problems.append(f"{where}: runs a script with shell {step['shell']!r}")
    return examined, problems + unexamined("attesting", examined, expected)


def find_job(workflows, name):
    """build.yml's job NAME, or None."""
    for wf, job_id, job in jobs(workflows):
        if (wf.name, job_id) == (BUILD_WORKFLOW, name):
            return job
    return None


def job_steps(workflows, name=BUILD_JOB):
    """The examined set and build.yml's job NAME's steps; a missing job is one problem."""
    job = find_job(workflows, name)
    if job is None:
        return set(), None, [f"{BUILD_WORKFLOW}: no job {name}"]
    return {(BUILD_WORKFLOW, name)}, job.get("steps") or [], []


def uses(step: dict, ref: str) -> bool:
    return str(step.get("uses", "")).startswith(ref)


def guards(step: dict, directory: str) -> bool:
    """Whether STEP fails on anything in DIRECTORY that is not a runner-owned regular file or
    directory."""
    text = script(step)
    return any(m.group(1).rstrip("/") == directory for m in GUARD_TYPES.finditer(text))


def check_build_image(workflows, expected=None):
    examined, steps, problems = job_steps(workflows)
    if steps is None:
        return examined, problems
    builds = [s for s in steps if re.search(r"\bpodman\s+build\b", script(s))]
    if not builds:
        problems.append(f"{BUILD_WORKFLOW}: {BUILD_JOB}: no step runs podman build")
    for step in builds:
        for line in script(step).splitlines():
            if re.search(r"\bpodman\s+build\b", line) and not PINNED_BASE.search(line):
                problems.append(f"{BUILD_WORKFLOW}: {BUILD_JOB}: podman build without "
                                f'--from "$(cat image.ref)": {" ".join(line.split())}')
    return examined, problems


def podman_runs(steps):
    return [(i, s) for i, s in enumerate(steps) if re.search(r"\bpodman\s+run\b", script(s))]


def check_build_container_env(workflows, expected=None):
    examined, steps, problems = job_steps(workflows)
    if steps is None:
        return examined, problems
    runs = podman_runs(steps)
    if not runs:
        problems.append(f"{BUILD_WORKFLOW}: {BUILD_JOB}: no step runs podman run")
    for _, step in runs:
        text = script(step)
        for m in ENV_HOST.finditer(text):
            problems.append(f"{BUILD_WORKFLOW}: {BUILD_JOB}: podman run with {m.group(0)}")
        for m in ENV_OPTION.finditer(text):
            name = m.group(2)
            if RUNNER_TOKEN.search(name) or COMPUTED_NAME.search(name):
                problems.append(f"{BUILD_WORKFLOW}: {BUILD_JOB}: podman run passes {name}")
    return examined, problems


# podman run options that give the container more than podman's defaults: privileges,
# capabilities, devices, a relaxed security profile, or one of the host's namespaces. The
# container's own network (podman's default) is what makepkg fetches the sources through.
PRIVILEGE_OPTIONS = ("--privileged", "--cap-add", "--security-opt", "--device")
HOST_NAMESPACE_OPTIONS = ("--userns", "--pid", "--network", "--net", "--ipc", "--uts",
                          "--cgroupns")
# Values that join the host's namespace, directly, by path or through another container.
HOST_NAMESPACE = re.compile(r"host$|ns:|container:")


def privileges(line: str) -> list[str]:
    """The options of podman run on LINE that widen the container (see PRIVILEGE_OPTIONS)."""
    words = shlex.split(line)
    found = []
    for i, word in enumerate(words):
        name, _, value = word.partition("=")
        if not value and i + 1 < len(words):
            value = words[i + 1]
        if name in PRIVILEGE_OPTIONS:
            found.append(word if "=" in word or name == "--privileged" else f"{word} {value}")
        elif name in HOST_NAMESPACE_OPTIONS and HOST_NAMESPACE.match(value):
            found.append(f"{name}={value}")
    return found


def mounts(line: str):
    """podman run's mounts on LINE as (source, options), and the options it cannot read."""
    words = shlex.split(line)
    found, unread = [], []
    i = words.index("run") + 1 if "run" in words else len(words)
    while i < len(words):
        word = words[i]
        spec = None
        if word in ("-v", "--volume") and i + 1 < len(words):
            spec, i = words[i + 1], i + 1
        elif word.startswith("--volume="):
            spec = word.split("=", 1)[1]
        elif word.startswith("-v") and len(word) > 2 and not word.startswith("--"):
            spec = word[2:]
        elif word.split("=", 1)[0] in ("--mount", "--volumes-from", "--rootfs"):
            unread.append(word)
        if spec is not None:
            parts = spec.split(":")
            options = set(parts[2].split(",")) if len(parts) > 2 else set()
            found.append((parts[0].rstrip("/"), options))
        i += 1
    return found, unread


def check_build_mounts(workflows, expected=None):
    examined, steps, problems = job_steps(workflows)
    if steps is None:
        return examined, problems
    where = f"{BUILD_WORKFLOW}: {BUILD_JOB}"
    for _, step in podman_runs(steps):
        for line in script(step).splitlines():
            if not re.search(r"\bpodman\s+run\b", line):
                continue
            found, unread = mounts(line)
            problems += [f"{where}: podman run with {word}" for word in unread]
            problems += [f"{where}: podman run with {word}, beyond podman's defaults"
                         for word in privileges(line)]
            workspace = [o for src, o in found if src in WORKSPACE]
            out = [o for src, o in found if src in {f"{w}/{OUT}" for w in WORKSPACE}]
            others = [src for src, _ in found if src not in WORKSPACE
                      and src not in {f"{w}/{OUT}" for w in WORKSPACE}]
            if not workspace or any("ro" not in o for o in workspace):
                problems.append(f"{where}: the workspace is not mounted, or not read-only")
            if not out:
                problems.append(f"{where}: {OUT}/ is not mounted")
            problems += [f"{where}: mounts {src}, which is neither the workspace nor {OUT}/"
                         for src in others]
    return examined, problems


# A condition that runs a step or job after a failure (or a cancellation).
AFTER_FAILURE = re.compile(r"\b(?:always|failure|cancelled)\s*\(")


def continues_on_error(node: dict) -> bool:
    return node.get("continue-on-error", False) not in (False, "false")


def condition_problems(workflows) -> list[str]:
    """No upload or attestation in build.yml runs after a failure, and no guard is skipped or
    let fail. The summary step, which reads only safe files, may run after a failure."""
    problems = []
    for wf, job_id, job in jobs(workflows):
        if wf.name != BUILD_WORKFLOW:
            continue
        where = f"{wf.name}: {job_id}"
        if job_id == ATTEST_JOB and AFTER_FAILURE.search(str(job.get("if", ""))):
            problems.append(f"{where}: runs after a failure (if: {job['if']})")
        downloads = {str((step.get("with") or {}).get("path", "")).rstrip("/")
                     for step in job.get("steps") or [] if uses(step, DOWNLOAD)}
        for i, step in enumerate(job.get("steps") or []):
            what = f"{where}: step {i + 1}"
            if (uses(step, UPLOAD) or uses(step, ATTEST)) and \
                    AFTER_FAILURE.search(str(step.get("if", ""))):
                problems.append(f"{what} ({step['uses']}) runs after a failure "
                                f"(if: {step['if']})")
            if guards(step, OUT) or any(guards(step, d) for d in downloads if d):
                if continues_on_error(step):
                    problems.append(f"{what}, a guard, has continue-on-error")
                if "if" in step:
                    problems.append(f"{what}, a guard, can be skipped (if: {step['if']})")
    return problems


def check_out_guard(workflows, expected=None):
    examined, steps, problems = job_steps(workflows)
    if steps is None:
        return examined, problems
    where = f"{BUILD_WORKFLOW}: {BUILD_JOB}"
    runs = [i for i, _ in podman_runs(steps)]
    after = [i for i, s in enumerate(steps) if guards(s, OUT) and runs and i > runs[-1]]
    if not after:
        problems.append(f"{where}: no step after podman run fails on what {OUT}/ may not hold")
    else:
        if not any(GUARD_OWNER.search(script(steps[i])) for i in after):
            problems.append(f"{where}: the guard does not refuse entries other users own")
        for i, step in enumerate(steps):
            if (uses(step, UPLOAD) or uses(step, ATTEST)) and i < after[0]:
                problems.append(f"{where}: step {i + 1} ({step.get('uses')}) comes before "
                                "the guard")
    # The attest job checks what it downloaded again before it attests.
    attest_examined, attest_steps, missing = job_steps(workflows, ATTEST_JOB)
    examined |= attest_examined
    problems += missing
    for i, step in enumerate(attest_steps or []):
        if uses(step, ATTEST):
            downloads = [s for s in attest_steps[:i] if uses(s, DOWNLOAD)]
            path = str((downloads[-1].get("with") or {}).get("path", "")) if downloads else ""
            ok = [s for s in attest_steps[:i] if guards(s, path.rstrip("/"))]
            if not path or not ok:
                problems.append(f"{BUILD_WORKFLOW}: {ATTEST_JOB}: no guard on the download "
                                f"{path!r} before the attestation")
    return examined, problems + condition_problems(workflows)


def check_build_attestation(workflows, expected=None):
    examined, steps, problems = job_steps(workflows, ATTEST_JOB)
    where = f"{BUILD_WORKFLOW}: {ATTEST_JOB}"
    everywhere = [(wf.name, job_id) for wf, job_id, job in jobs(workflows)
                  for step in job.get("steps") or [] if uses(step, ATTEST)]
    if everywhere != [(BUILD_WORKFLOW, ATTEST_JOB)]:
        problems.append(f"{BUILD_WORKFLOW}: steps using {ATTEST}: {everywhere}, "
                        f"not one in {ATTEST_JOB}")
    if steps is None:
        return examined, problems
    build = find_job(workflows, BUILD_JOB) or {}
    output = str((build.get("outputs") or {}).get("set", ""))
    m = re.fullmatch(r"\$\{\{\s*steps\.([\w-]+)\.outputs\.[\w-]+\s*\}\}", output)
    setter = [s for s in build.get("steps") or [] if m and s.get("id") == m.group(1)]
    if not setter or not DIGITS_CHECK.search(script(setter[0])):
        problems.append(f"{BUILD_WORKFLOW}: {BUILD_JOB}: outputs.set {output!r} is not set by a "
                        "step that checks it is digits")
    for i, step in enumerate(steps):
        if not uses(step, ATTEST):
            continue
        downloads = [s.get("with") or {} for s in steps[:i] if uses(s, DOWNLOAD)]
        if len(downloads) != 1 or downloads[0] != {
            "artifact-ids": "${{ needs.build.outputs.artifact-id }}",
            "path": "set", "digest-mismatch": "error",
        }:
            problems.append(f"{where}: expected only this run's exact set artifact ID")
            continue
        subject = (step.get("with") or {}).get("subject-path")
        want = "set/*.pkg.tar.zst"
        if subject != want:
            problems.append(f"{where}: subject-path {subject!r}, not {want!r}")
    return examined, problems


def check_set_artifact(workflows, expected=None):
    examined, steps, problems = job_steps(workflows)
    if steps is None:
        return examined, problems
    all_steps = [s for workflow, _, job in jobs(workflows) if workflow.name == BUILD_WORKFLOW
                 for s in job.get("steps", [])]
    uploads = [s.get("with") or {} for s in all_steps if uses(s, UPLOAD)]
    if any(w.get("overwrite", False) is not False for w in uploads):
        problems.append(f"{BUILD_WORKFLOW}: an upload can overwrite the original")
    if any("delete-artifact" in s.get("uses", "").lower()
           or re.search(r"\bDELETE\b", script(s), re.IGNORECASE) for s in all_steps):
        problems.append(f"{BUILD_WORKFLOW}: the original upload must not be deleted")
    sets = [w for w in uploads if str(w.get("name", "")).startswith("set-")]
    if len(sets) != 1:
        problems.append(f"{BUILD_WORKFLOW}: {BUILD_JOB}: {len(sets)} set-<R> uploads, not 1")
    for w in sets:
        if str(w.get("retention-days")) != str(SET_RETENTION_DAYS):
            problems.append(f"{BUILD_WORKFLOW}: {BUILD_JOB}: set-<R> is kept "
                            f"{w.get('retention-days')!r} days, not {SET_RETENTION_DAYS}")
    return examined, problems


def check_checkout_credentials(workflows, expected=None):
    examined, problems = set(), []
    for wf, job_id, job in jobs(workflows):
        if wf.name != BUILD_WORKFLOW:
            continue
        examined.add((wf.name, job_id))
        for step in job.get("steps") or []:
            if uses(step, "actions/checkout@"):
                keep = (step.get("with") or {}).get("persist-credentials", True)
                if keep not in (False, "false"):
                    problems.append(f"{wf.name}: {job_id}: a checkout keeps its credentials")
    if not examined:
        problems.append(f"{BUILD_WORKFLOW} is missing")
    return examined, problems


def check_run_name(workflows, expected=None):
    for wf in workflows:
        if wf.name == BUILD_WORKFLOW:
            run_name = str(wf.doc.get("run-name", ""))
            return {(wf.name, "*")}, [f"{wf.name}: run-name {run_name!r} lacks {part!r}"
                                      for part in RUN_NAME_PARTS if part not in run_name]
    return set(), [f"{BUILD_WORKFLOW} is missing"]


def dispatch_inputs(doc: dict) -> dict:
    return doc.get("on", doc.get(True))["workflow_dispatch"]["inputs"]


def run_name(inputs: dict[str, str]) -> str:
    """build.yml's run-name as GitHub writes it for a dispatch with INPUTS (test_decide reads
    it back). An input not sent has its default, and `X || 'text'` is text when X is empty. The
    test fails on an expression of another form, an unknown input or a missing required one,
    which GitHub refuses."""
    doc = next(wf.doc for wf in load_workflows() if wf.name == BUILD_WORKFLOW)
    declared = dispatch_inputs(doc)
    if set(inputs) - set(declared):
        raise AssertionError(f"build.yml has no input {sorted(set(inputs) - set(declared))}")
    missing = [k for k, v in declared.items() if v.get("required") and k not in inputs]
    if missing:
        raise AssertionError(f"GitHub refuses a dispatch without {missing}")

    def value(m: re.Match) -> str:
        found = RUN_NAME_VALUE.fullmatch(normalised(m.group(1)))
        if found is None or found[1] not in declared:
            raise AssertionError(f"the test cannot evaluate ${{{{ {m.group(1)} }}}}")
        text = inputs.get(found[1], declared[found[1]].get("default", ""))
        return text or found[2] or ""

    return EXPRESSION.sub(value, str(doc["run-name"]))


# A program started as python rather than python3 (python3, python-yaml and PYTHONPATH do not
# match).
BARE_PYTHON = re.compile(r"(?<![\w.-])python(?![\w.-])")


def check_runner_python(workflows, expected=None):
    """Steps on the ubuntu runner (a job without a container) start python3, never python,
    directly or through this repository's shell programs they run (R73). A podman run line runs
    its program in the container, which is not followed."""
    examined, problems = set(), []
    for wf, job_id, job in jobs(workflows):
        if "container" in job or "uses" in job:
            continue
        examined.add((wf.name, job_id))
        scripts = "\n".join(script(s) for s in job.get("steps") or [])
        scripts = "\n".join(line for line in scripts.splitlines() if "podman run" not in line)
        programs, _ = run_through(scripts)
        texts = {"a step": scripts}
        texts |= {name: (ROOT / name).read_text() for name in sorted(programs)
                  if name.endswith(".sh")}
        for where, text in texts.items():
            code = "\n".join(line for line in text.splitlines()
                             if not line.lstrip().startswith("#"))
            if BARE_PYTHON.search(code):
                problems.append(f"{wf.name}: {job_id}: {where} runs python, not python3")
    return examined, problems


def show(test: str, examined) -> None:
    names = ", ".join(wf if job == "*" else f"{wf}:{job}" for wf, job in sorted(examined))
    names = names or "none"
    print(f"\n  {test} examined: {names}", file=sys.stderr, flush=True)


class WorkflowTest(unittest.TestCase):
    def run_check(self, check):
        examined, problems = check(load_workflows(), EXPECTED_JOBS)
        show(self._testMethodName, examined)
        self.assertEqual(problems, [])

    def test_expected_jobs_exist(self):
        self.run_check(check_expected_jobs)

    def test_actions_pinned_by_full_sha(self):
        self.run_check(check_pinned)

    def test_top_level_permissions_read_only(self):
        self.run_check(check_top_level_permissions)

    def test_signing_secret_only_in_signing_environment(self):
        self.run_check(check_signing_secret)

    def test_source_building_jobs_have_no_secret_or_environment(self):
        self.run_check(check_source_building)

    def test_attesting_jobs_build_nothing(self):
        # The attest job holds id-token: write, so it checks out nothing and runs no recipe,
        # build or podman: the code that ran podman build is not in the job with the token (R21).
        self.run_check(check_attesting)

    def test_signing_jobs_do_not_check_out_or_run_recipes(self):
        self.run_check(check_signing_jobs)

    def test_publishing_jobs_share_concurrency(self):
        self.run_check(check_publishing_concurrency)

    def test_publishing_jobs_run_in_the_main_only_environment(self):
        # The environment's branch policy (main only) is a repository setting the workflow
        # cannot show; it was read back when the environment was made.
        self.run_check(check_publishing_environment)

    def test_build_uses_the_pinned_image(self):
        self.run_check(check_build_image)

    def test_build_container_gets_no_runner_tokens(self):
        # The sources' build code runs in a container that gets the arguments only.
        self.run_check(check_build_container_env)

    def test_build_container_mounts_only_out_writable(self):
        self.run_check(check_build_mounts)

    def test_build_guards_out_before_upload_and_attestation(self):
        # Root in the container could leave a symlink in out/, which upload-artifact follows
        # (followSymbolicLinks: true at the pinned commit) into a public artifact.
        self.run_check(check_out_guard)

    def test_build_attests_every_package(self):
        self.run_check(check_build_attestation)

    def test_checkouts_keep_no_credentials(self):
        self.run_check(check_checkout_credentials)

    def test_set_artifact_kept_for_promotion(self):
        self.run_check(check_set_artifact)

    def test_run_name_has_defaults(self):
        # The watch reads a request back from the run's name (Task 11, rule 9).
        self.run_check(check_run_name)

    def test_steps_on_the_runner_call_python3(self):
        # R73: python on the ubuntu runner is only an optional alias; python3 is always there.
        # The report jobs reach bin/report.sh through their steps.
        examined, problems = check_runner_python(load_workflows())
        show(self._testMethodName, examined)
        self.assertEqual(problems, [])
        self.assertLessEqual({("build.yml", "report"), ("watch.yml", "dispatch"),
                              ("watch.yml", "report")}, examined)
        self.assertIn("bin/report.sh", run_through("python3 -P bin/watch.py report")[0])
        for text, found in (("python x.py", 1), ("python3 x.py", 0), ("bin/report.sh open k", 0),
                            ("podman run img python x.py", 0)):
            with self.subTest(text):
                step = f"jobs:\n  j:\n    runs-on: ubuntu-24.04\n    steps:\n      - run: {text}\n"
                self.assertEqual(len(check_runner_python([parse("x.yml", step)])[1]), found)
        inside = "jobs:\n  j:\n    container: img\n    steps:\n      - run: python x.py\n"
        self.assertEqual(check_runner_python([parse("x.yml", inside)]), (set(), []))

    def test_check_names_run_on_every_pull_request(self):
        found = {wf.name: wf.doc for wf in load_workflows()}
        for file, names in CHECK_NAMES.items():
            self.assertIn(file, found)
            doc = found[file]
            checks = {job.get("name", job_id) for job_id, job in doc.get("jobs", {}).items()}
            self.assertLessEqual(names, checks, file)
            on = doc.get("on", doc.get(True)) or {}
            on = {on: None} if isinstance(on, str) else on
            on = dict.fromkeys(on) if isinstance(on, list) else on
            self.assertIn("pull_request", on, file)
            filters = set(on["pull_request"] or {})
            self.assertEqual(filters & {"paths", "paths-ignore", "branches", "branches-ignore",
                                        "types"}, set(), file)


class RunNameTest(unittest.TestCase):
    """The run's name is the whole request, which the watch reads back (Task 11, R18, rule 9)."""

    def setUp(self):
        self.doc = next(wf.doc for wf in load_workflows() if wf.name == BUILD_WORKFLOW)
        self.declared = dispatch_inputs(self.doc)

    def test_run_name_names_every_input_once(self):
        names = [m[1] for m in (RUN_NAME_VALUE.fullmatch(normalised(e))
                                for e in EXPRESSION.findall(str(self.doc["run-name"]))) if m]
        self.assertEqual(len(names), len(EXPRESSION.findall(str(self.doc["run-name"]))))
        self.assertEqual(sorted(names), sorted(self.declared))

    def test_unsent_and_blank_inputs_read_alike(self):
        # GitHub omits an unsent input whose default is "" (R26). Each optional input renders as
        # its placeholder either way, so the title's words stay single-spaced and in place.
        sha = "0123456789abcdef0123456789abcdef01234567"
        required = dict(kind="candidate", target="testing", signing="repo",
                        kwin_tag="v6.8.5-pf1", kwin_commit=sha, pf_commit=sha)
        self.assertEqual(set(required), {k for k, v in self.declared.items()
                                         if v.get("required")})
        title = run_name(required)
        self.assertEqual(title, f"candidate testing repo kwin v6.8.5-pf1 {sha} pf - {sha} "
                                "recipes default live - expect -")
        optional = sorted(set(self.declared) - set(required))
        self.assertEqual(optional, ["expect", "live_set", "pf_tag", "recipes_commit"])
        for name in optional:
            with self.subTest(name):
                self.assertEqual(self.declared[name].get("default"), "")
                self.assertEqual(run_name(required | {name: ""}), title)


# Running a job's steps as GitHub runs them, for the rebuild path's ordering test.
KIND_CONDITION = re.compile(r"\$\{\{ inputs\.kind == '(candidate|rebuild)' \}\}")
REPOSITORY = "archledger/plasma-fusion-full-arch"
RUNS = f"https://github.com/{REPOSITORY}/actions/runs"
# The live database's name for a rebuild, a candidates database's for a candidate.
DB_EXPRESSION = ("${{ (inputs.kind == 'rebuild' && 'plasma-fusion-full') || "
                 "(inputs.target == 'kde-unstable' && 'plasma-fusion-full-beta') || "
                 "'plasma-fusion-full-candidates' }}")


def substitute(text: str, values: dict[str, str]) -> str:
    """TEXT with each ${{ … }} replaced by its value in VALUES, keyed by its normalised text."""
    def value(m: re.Match) -> str:
        expression = normalised(m.group(1))
        if expression not in values:
            raise AssertionError(f"the test has no value for ${{{{ {expression} }}}}")
        return values[expression]
    return EXPRESSION.sub(value, text)


def run_job(job: dict, kind: str, root: Path, values: dict[str, str], env: dict[str, str],
            actions: dict) -> tuple[list[str], subprocess.CompletedProcess | None]:
    """JOB's steps for a dispatch of KIND, in order, until one fails, as GitHub runs them.

    A step's if: is absent or selects a kind; any other condition fails the test. A uses: step
    runs ACTIONS[action](step); the step installing the Arch tools is taken as done. A run: step
    runs in ROOT with bash -eo pipefail, its environment the job's, then ENV (the test's paths
    and tools), then the step's. Returns the ids of the steps that ran and the failed run's
    result, or None.
    """
    ran = []
    job_env = {k: substitute(str(v), values) for k, v in (job.get("env") or {}).items()}
    for step in job["steps"]:
        if "if" in step:
            m = KIND_CONDITION.fullmatch(normalised(str(step["if"])))
            if m is None:
                raise AssertionError(f"the test cannot evaluate if: {step['if']!r}")
            if m[1] != kind:
                continue
        ran.append(step.get("id") or step.get("name") or step.get("uses"))
        if "uses" in step:
            actions[str(step["uses"]).split("@", 1)[0]](step)
            continue
        if script(step).lstrip().startswith("pacman -Syu "):
            continue
        step_env = {k: substitute(str(v), values) for k, v in (step.get("env") or {}).items()}
        result = subprocess.run(
            ["bash", "--noprofile", "--norc", "-eo", "pipefail", "-c",
             substitute(str(step["run"]), values)],
            cwd=root, env={**job_env, **env, **step_env}, capture_output=True, text=True)
        if result.returncode:
            return ran, result
    return ran, None


def rebuild_fixture(tmp: Path) -> tuple[Path, dict]:
    """Set 160, a rebuild of live set 157's sources against Qt 6.12.2, and its request."""
    manifest = json.loads((ROOT / "tests/fixtures/set-157.json").read_text())
    manifest.update(kind="rebuild", target="extra", built_from="tag", run_url=f"{RUNS}/20000000060")
    modules = sorted(manifest["pins"]["qt_modules"])
    for name in modules:
        manifest["built_against"][name] = "6.12.2"
    (tmp / "manifest.json").write_text(json.dumps(manifest))
    subprocess.run(["bash", "tests/make-fixture-set.sh", str(tmp / "set"), "160", "repo"],
                   cwd=ROOT, env={**os.environ, "FIXTURE_JSON": str(tmp / "manifest.json")},
                   check=True, capture_output=True)
    sources = manifest["sources"]
    inputs = dict(kind="rebuild", target="extra", signing="repo",
                  kwin_tag=sources["kwin"]["tag"], kwin_commit=sources["kwin"]["commit"],
                  pf_tag=sources["plasma_fusion"]["tag"],
                  pf_commit=sources["plasma_fusion"]["commit"],
                  recipes_commit=sources["recipes"]["commit"],
                  expect=" ".join(f"{name}=6.12.2" for name in modules), live_set="157")
    return tmp / "set", inputs


# A fake gh with GitHub's live releases: live-157 and live-158, the latest, or (LIVE=157) only
# live-157 without assets. It logs each call and refuses to run beside any credential but its
# token, the signing key among them.
FAKE_GH = """\
#!/usr/bin/env python3
import json, os, re, sys
args = sys.argv[1:]
with open(os.environ["GH_LOG"], "a") as log:
    print(" ".join(args), file=log)
if [n for n in os.environ if n != "GH_TOKEN" and re.search("TOKEN|SECRET|KEY", n)]:
    sys.exit("fake gh: credentials in the environment")
api = "repos/archledger/plasma-fusion-full-arch/releases"
numbers = [157] if os.environ.get("LIVE") == "157" else [157, 158]
releases = [dict(id=1000 + n, tag_name=f"live-{n}", draft=False, prerelease=False)
            for n in numbers]
if args == ["api", api + "?per_page=100", "--paginate", "--slurp"]:
    print(json.dumps([releases]))
elif args == ["api", api + "/latest"]:
    print(json.dumps(releases[-1]))
elif args == ["api", f"{api}/{releases[-1]['id']}/assets?per_page=100", "--paginate", "--slurp"]:
    print(json.dumps([[]]))
else:
    sys.exit(f"unexpected fake gh arguments: {args!r}")
"""
# A gpg first on PATH that records every key import before running the real one.
FAKE_GPG = """\
#!/bin/bash
for arg; do [[ $arg != --import ]] || echo "gpg $*" >>"$IMPORTS"; done
exec /usr/bin/gpg "$@"
"""
# Stand-ins for the scripts the publish job runs, recording their arguments and which of the
# signing key and the token they saw; check-rebuild.sh writes a baseline of live set 157.
STUB = """\
#!/bin/bash
{ printf '%s' "${0##*/}"
  printf ' %s' "$@"
  printf ' key=%s token=%s\\n' "${ARCH_REPO_SIGNING_KEY:+yes}" "${GH_TOKEN:+yes}"; } >>"$CALLS"
if [ "${0##*/}" = check-rebuild.sh ]; then
  mkdir "${*: -1}"
  echo '{"set": 157}' >"${*: -1}/set.json"
fi
"""


class PublishWorkflowTest(unittest.TestCase):
    def setUp(self):
        self.workflows = load_workflows()
        self.examined = set()
        self.addCleanup(lambda: show(self._testMethodName, self.examined))

    def job(self, name):
        job = find_job(self.workflows, name)
        self.assertIsNotNone(job, f"{BUILD_WORKFLOW}:{name} is missing")
        self.examined.add((BUILD_WORKFLOW, name))
        return job

    def step(self, job, step_id):
        matches = [step for step in job["steps"] if step.get("id") == step_id]
        self.assertEqual(len(matches), 1, step_id)
        return matches[0]

    def assert_order(self, job, *steps):
        positions = [job["steps"].index(step) for step in steps]
        self.assertEqual(positions, sorted(set(positions)))

    def assert_required(self, step):
        self.assertNotIn("if", step, step)
        self.assertFalse(continues_on_error(step), step)

    def test_publish_gates_require_success_and_a_pinned_main_checkout(self):
        main = "github.ref == 'refs/heads/main'"
        conditions = {
            VERIFY: main,
            "publish-throwaway": f"{main} && inputs.kind == 'candidate'"
                                 " && inputs.signing == 'throwaway'",
            "publish-repo": f"{main} && inputs.signing == 'repo'",
        }
        for name in (VERIFY, *PUBLISHERS):
            with self.subTest(job=name):
                job = self.job(name)
                expected = ["build", "attest"] if name == VERIFY else ["build", "attest", VERIFY]
                self.assertEqual(needs(job), expected)
                self.assertFalse(continues_on_error(job), job)
                self.assertEqual(normalised(job.get("if", "")), conditions[name])
                self.assertEqual(job["container"], (ROOT / "image.ref").read_text().strip())
                self.assertEqual(job["defaults"]["run"]["shell"], "bash")
                checkouts = [s for s in job["steps"] if uses(s, "actions/checkout@")]
                self.assertEqual(len(checkouts), 1)
                checkout = checkouts[0]
                self.assertEqual(checkout.get("with"), {
                    "ref": "${{ github.sha }}", "persist-credentials": False,
                })
                self.assert_required(checkout)
                self.assert_order(job, checkout, self.step(job, "download-set"))

    def test_publish_downloads_only_from_this_run(self):
        build = self.job("build")
        upload = self.step(build, "upload-set")
        self.assertEqual(upload["uses"], UPLOAD_PIN)
        self.assertEqual(build["outputs"]["artifact-id"],
                         "${{ steps.upload-set.outputs.artifact-id }}")
        self.assertEqual(upload["with"]["name"], "set-${{ steps.set.outputs.r }}")
        self.assertFalse(upload["with"].get("overwrite", False))
        self.assert_required(upload)
        for name, upstream in ((VERIFY, "build"), *((p, VERIFY) for p in PUBLISHERS)):
            with self.subTest(job=name):
                job = self.job(name)
                artifact_id = "${{ needs." + upstream + ".outputs.artifact-id }}"
                self.assertEqual(job["env"]["SET"], SET_OUTPUT)
                self.assertEqual(job["env"]["ARTIFACT_ID"], artifact_id)
                self.assertEqual(job["env"]["SET_DIR"], SET_DIR)
                validate = self.step(job, "validate-set")
                download = self.step(job, "download-set")
                self.assertEqual([s for s in job["steps"] if uses(s, DOWNLOAD)], [download])
                self.assertEqual(download["uses"], DOWNLOAD_PIN)
                self.assertEqual(download["with"], {
                    "artifact-ids": artifact_id, "path": SET_DIR, "digest-mismatch": "error",
                })
                for step in (validate, download):
                    self.assert_required(step)
                self.assert_order(job, validate, download)

    def test_repo_candidate_requires_intended_pf_tag(self):
        build = self.job("build")
        check = self.step(build, "candidate-tag")
        self.assertEqual(check["if"],
                         "${{ inputs.kind == 'candidate' && inputs.signing == 'repo' }}")
        self.assertFalse(continues_on_error(check))
        self.assertEqual(check["env"], {"PF_TAG": "${{ inputs.pf_tag }}",
                                        "PF_COMMIT": "${{ inputs.pf_commit }}"})
        self.assert_order(build, self.step(build, "commits"), check,
                          next(s for s in build["steps"] if "podman build " in script(s)))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "arch_repo").symlink_to(ROOT / "arch_repo")
            (root / "plasma-fusion").mkdir()
            git = root / "git"
            git.write_text(f"""#!/bin/bash
[[ "$*" = "-C plasma-fusion show {SHA}:packaging/arch/PKGBUILD" ]] || exit 1
cat "{ROOT}/tests/fixtures/PKGBUILD-0.9.1-full"
""")
            git.chmod(0o755)
            for tag in (None, "", " ", "v0.9.2", "v0.9.1"):
                with self.subTest(tag=tag):
                    env = {"PF_COMMIT": SHA, "PATH": f"{tmp}:/usr/bin:/bin"}
                    if tag is not None:
                        env["PF_TAG"] = tag
                    result = subprocess.run(["bash", "-c", check["run"]], env=env, cwd=root,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode == 0, tag == "v0.9.1", result.stderr)

    def test_candidate_preserves_upload_identity(self):
        build = self.job("build")
        self.assertEqual(build["outputs"]["artifact-digest"],
                         "${{ steps.upload-set.outputs.artifact-digest }}")
        self.assertEqual(build["outputs"]["upload-attempt"], "${{ github.run_attempt }}")
        self.assertIs(self.step(build, "upload-set")["with"]["overwrite"], False)
        self.assertFalse(continues_on_error(build))
        first = self.step(build, "set")
        self.assert_required(first)
        self.assertEqual(first, build["steps"][0])
        attest = self.job(ATTEST_JOB)
        validate = self.step(attest, "validate-set")
        self.assert_required(validate)
        download = self.step(attest, "download-set")
        self.assert_required(download)
        self.assertEqual(download["uses"], DOWNLOAD_PIN)
        self.assertEqual([s for s in attest["steps"] if uses(s, DOWNLOAD)], [download])
        self.assert_order(attest, validate, download)
        condition = "${{ inputs.kind == 'candidate' && inputs.signing == 'repo' }}"
        self.assertEqual(validate["env"]["REPO_CANDIDATE"], condition)
        self.assertEqual(validate["env"]["SET"], SET_OUTPUT)
        verify, publish = self.job(VERIFY), self.job("publish-repo")
        provenance = self.step(verify, "provenance")
        self.assertEqual(provenance["env"]["REPO_CANDIDATE"], condition)
        self.assertEqual(publish["env"]["BUILD_INPUTS"], "${{ toJSON(inputs) }}")
        self.assertIn("--keys-dir keys", self.step(publish, "publish")["run"])
        for env, upstream in ((validate["env"], "build"), (verify["env"], "build"),
                              (publish["env"], VERIFY)):
            for field in ("artifact-id", "artifact-digest", "upload-attempt"):
                self.assertEqual(env[field.upper().replace("-", "_")],
                                 "${{ needs." + upstream + ".outputs." + field + " }}")
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            output = root / "outputs"
            env = {"GITHUB_OUTPUT": str(output), "GITHUB_STEP_SUMMARY": "/dev/null",
                   "GITHUB_RUN_NUMBER": "57", "PKGREL_BASE": "100", "GITHUB_RUN_ATTEMPT": "2"}
            result = subprocess.run(["bash", "-c", first["run"]], env=env, capture_output=True)
            self.assertNotEqual(result.returncode, 0)
            self.assertFalse(output.exists())
            (root / "bin").mkdir()
            stub = root / "bin/verify-provenance.sh"
            stub.write_text('#!/bin/bash\nprintf "%s\\n" "$*"\n')
            stub.chmod(0o755)
            env.update(SET="157", ARTIFACT_ID="456", UPLOAD_ATTEMPT="1", ARTIFACT_DIGEST="a" * 64,
                       SET_DIR=SET_DIR, GITHUB_REPOSITORY="example/arch", GITHUB_RUN_ID="222",
                       GITHUB_SHA=SHA, REPO_CANDIDATE="true")
            for repo, attempt in (("true", "1"), ("false", "2")):
                result = subprocess.run(["bash", "-ec", provenance["run"]], cwd=root,
                                        env={**env, "REPO_CANDIDATE": repo},
                                        capture_output=True, text=True, check=True)
                self.assertIn("--run-attempt " + attempt, result.stdout)
                self.assertEqual("--exact-attempt" in result.stdout, repo == "true")
            subprocess.run(["bash", "-ec", self.step(verify, "verified")["run"]],
                           env=env, check=True)
            self.assertEqual(output.read_text().splitlines(),
                             ["artifact-id=456", "artifact-digest=" + "a" * 64, "upload-attempt=1"])
            for step, status in ((validate, 2), (self.step(verify, "validate-set"), 0),
                                 (self.step(publish, "validate-set"), 0)):
                result = subprocess.run(["bash", "-c", step["run"]], env=env, capture_output=True)
                self.assertEqual(result.returncode, status, result.stderr)

    def test_set_and_artifact_id_are_rejected_before_download(self):
        for name in (ATTEST_JOB, VERIFY, *PUBLISHERS):
            validate = self.step(self.job(name), "validate-set")
            env = {"SET": "157", "ARTIFACT_ID": "456", "ARTIFACT_DIGEST": "a" * 64,
                   "UPLOAD_ATTEMPT": "1", "GITHUB_RUN_ATTEMPT": "1", "REPO_CANDIDATE": "true"}
            for number, artifact_id, status in (
                ("157", "456", 0), ("", "456", 2), ("15a", "456", 2),
                ("157", "", 2), ("157", "0", 2), ("157", "456,457", 2),
                ("157", "456x", 2), ("157", " 456", 2), ("157", "-456", 2),
            ):
                with self.subTest(job=name, number=number, artifact_id=artifact_id):
                    result = subprocess.run(["bash", "-c", validate["run"]],
                                            env={**env, "SET": number, "ARTIFACT_ID": artifact_id},
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, status, result.stderr)
            if name != "publish-throwaway":
                for field, bad in (("UPLOAD_ATTEMPT", ""), ("UPLOAD_ATTEMPT", "0"),
                                   ("UPLOAD_ATTEMPT", "01"), ("UPLOAD_ATTEMPT", "2x"),
                                   ("ARTIFACT_DIGEST", ""), ("ARTIFACT_DIGEST", "a" * 63),
                                   ("ARTIFACT_DIGEST", "g" * 64)):
                    with self.subTest(job=name, field=field, value=bad):
                        result = subprocess.run(["bash", "-c", validate["run"]],
                                                env={**env, field: bad}, capture_output=True)
                        self.assertEqual(result.returncode, 2, result.stderr)

    def test_publish_gates_run_before_key_import(self):
        verify = self.job(VERIFY)
        steps = [self.step(verify, s) for s in (
            "download-set", "provenance", "recipe", "check-set", "rebuild-tags", "verified",
        )]
        self.assert_order(verify, *steps)
        _, provenance, recipe, check_set, tags, verified = steps
        self.assertIn("bin/verify-provenance.sh", provenance["run"])
        for var, value in (
            ("--repo", '"$GITHUB_REPOSITORY"'), ("--run-id", '"$GITHUB_RUN_ID"'),
            ("--run-attempt", '"$GITHUB_RUN_ATTEMPT"'), ("--commit", '"$GITHUB_SHA"'),
        ):
            self.assertIn(f"{var} {value}", provenance["run"])
        self.assertIn("gh api", recipe["run"])
        self.assertIn("bin/check-set.sh", check_set["run"])
        self.assertIn('run_url=$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID',
                      check_set["run"])
        self.assertIn('--run-url "$run_url"', check_set["run"])
        self.assertEqual(check_set["env"]["BUILD_INPUTS"], "${{ toJSON(inputs) }}")
        self.assertEqual(normalised(tags["if"]), "${{ inputs.kind == 'rebuild' }}")
        self.assertFalse(continues_on_error(tags), tags)
        self.assertEqual(verify["outputs"], {
            "artifact-id": "${{ steps.verified.outputs.artifact-id }}",
            "artifact-digest": "${{ steps.verified.outputs.artifact-digest }}",
            "upload-attempt": "${{ steps.verified.outputs.upload-attempt }}",
        })
        self.assertIn('printf \'artifact-id=%s\\n\' "$ARTIFACT_ID"', verified["run"])
        self.assertIn('>>"$GITHUB_OUTPUT"', verified["run"])
        self.assertEqual(verify["steps"][-1], verified)
        for step in (provenance, recipe, check_set, verified):
            self.assert_required(step)

        for name in PUBLISHERS:
            job = self.job(name)
            sign, publish = self.step(job, "sign"), self.step(job, "publish")
            self.assert_order(job, self.step(job, "download-set"), sign, publish)
            self.assertIn("bin/sign-set.sh", sign["run"])
            self.assertIn("bin/publish-candidates.sh", publish["run"])
            self.assert_required(sign)
            if name == "publish-repo":
                # A rebuild is checked against live under the lock, signed for the live database
                # and published as the latest live release; a candidate as before.
                check, live = self.step(job, "rebuild-check"), self.step(job, "publish-live")
                self.assertNotIn("refuse-rebuild", [s.get("id") for s in job["steps"]])
                self.assert_order(job, self.step(job, "download-set"), check, sign, publish, live)
                for step, kind in ((check, "rebuild"), (publish, "candidate"), (live, "rebuild")):
                    self.assertEqual(normalised(step["if"]), "${{ inputs.kind == '" + kind + "' }}")
                    self.assertFalse(continues_on_error(step), step)
                self.assertIn("bin/check-rebuild.sh", check["run"])
                self.assertIn("bin/publish-live.sh", live["run"])
            else:
                self.assert_required(publish)

    def test_rebuild_tag_commands_validate_both_and_keep_failure_output_out_of_the_log(self):
        tags = self.step(self.job(VERIFY), "rebuild-tags")
        self.assertEqual(tags["env"], {
            "KWIN_TAG": "${{ inputs.kwin_tag }}", "KWIN_COMMIT": "${{ inputs.kwin_commit }}",
            "PF_TAG": "${{ inputs.pf_tag }}", "PF_COMMIT": "${{ inputs.pf_commit }}",
        })
        stub = """\
import os
import sys
with open(os.environ["TAG_CALLS"], "a") as f:
    print(*sys.argv[1:], file=f)
if os.environ["FAIL_TAG"] == sys.argv[2]:
    print("benign remote detail", file=sys.stderr)
    sys.exit(8)
"""
        env = {"KWIN_TAG": "v6.8.4-pf1", "KWIN_COMMIT": "a" * 40,
               "PF_TAG": "v0.9.1", "PF_COMMIT": "b" * 40}
        kwin = f"https://github.com/archledger/kwin.git v6.8.4-pf1 {'a' * 40}"
        pf = f"https://github.com/archledger/plasma-fusion.git v0.9.1 {'b' * 40}"
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bin").mkdir()
            (root / "bin/verify-tag.py").write_text(stub)
            calls = root / "tag-calls"
            for fail_tag, status, expected in (
                ("", 0, [kwin, pf]), ("v6.8.4-pf1", 8, [kwin]),
                ("v0.9.1", 8, [kwin, pf]),
            ):
                with self.subTest(fail=fail_tag):
                    calls.write_text("")
                    result = subprocess.run(["bash", "-c", tags["run"]], cwd=root,
                                            env={**env, "TAG_CALLS": str(calls),
                                                 "FAIL_TAG": fail_tag},
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, status, result.stderr)
                    self.assertEqual(calls.read_text().splitlines(), expected)
                    self.assertNotIn("benign remote detail", result.stdout + result.stderr)

    def test_verifier_and_publishers_get_only_their_permissions_and_step_credentials(self):
        verify = self.job(VERIFY)
        self.assertEqual(verify["permissions"], {"contents": "read", "attestations": "read"})
        self.assertNotIn("environment", verify)
        self.assertFalse(secret_names(verify))
        self.assertNotIn("bin/sign-set.sh", str(verify["steps"]))
        for name in (VERIFY, *PUBLISHERS, "report"):
            job = self.job(name)
            self.assertNotIn("github.token", str(job.get("env", {})))
            writer = name in PUBLISHERS
            token_steps = {"provenance", "recipe"} if name == VERIFY else {
                "publish" if writer else "report-failure",
            }
            if name == "publish-repo":
                # The live check reads the releases; publish-live.sh writes one.
                token_steps |= {"rebuild-check", "publish-live"}
            token_used = [s for s in job["steps"] if "github.token" in str(s)]
            self.assertEqual({s.get("id") for s in token_used}, token_steps)
            self.assertTrue(all(s["env"].get("GH_TOKEN") == JOB_TOKEN for s in token_used))
            if writer:
                self.assertEqual(job["permissions"], {"contents": "write"})
                self.assertNotIn("verify-provenance.sh", str(job["steps"]))
                self.assertNotIn("verify-tag.py", str(job["steps"]))
                self.assertNotIn("check-set.sh", str(job["steps"]))
                sign = self.step(job, "sign")
                if name == "publish-throwaway":
                    self.assertFalse(secret_names(job))
                    self.assertIn("--throwaway", sign["run"])
                    self.assertIn("$GITHUB_STEP_SUMMARY", sign["run"])
                else:
                    self.assertEqual(secret_names(sign), {SIGNING_SECRET})
                    self.assertEqual(secret_names({
                        k: v for k, v in job.items() if k != "steps"
                    }), set())
                    self.assertFalse(any(secret_names(s) for s in job["steps"] if s != sign))
                    self.assertIn("--key-env ARCH_REPO_SIGNING_KEY", sign["run"])

    def test_signing_jobs_can_read_what_they_verify(self):
        # Followed through the programs a job runs: watch.yml's promote job runs promote.sh,
        # whose checks read the set's artifact by ID and its run attempt and run
        # verify-provenance.sh (R8).
        self.job(VERIFY)
        through_promote = None
        for wf, name, job in jobs(self.workflows):
            if environment_name(job) != ENVIRONMENT and (wf.name, name) != (BUILD_WORKFLOW, VERIFY):
                continue
            self.examined.add((wf.name, name))
            programs, code = run_through("\n".join(script(step) for step in job["steps"]))
            perms = job.get("permissions") or {}
            if "bin/verify-provenance.sh" in programs:
                self.assertEqual(perms.get("attestations"), "read", name)
            if ACTIONS_READ.search(code):
                self.assertEqual(perms.get("actions"), "read", name)
            if (wf.name, name) == ("watch.yml", "promote"):
                through_promote = programs, code
        self.assertIsNotNone(through_promote, "watch.yml: promote was not examined")
        programs, code = through_promote
        self.assertLessEqual({"bin/promote.sh", "arch_repo/promote.py", "bin/verify-provenance.sh",
                              "bin/sign-set.sh", "bin/publish-live.sh"}, programs)
        self.assertRegex(code, ACTIONS_READ)

    def test_run_through_follows_only_what_runs(self):
        programs, _ = run_through("bin/sign-set.sh --db x")
        # livegate.py names bin/promote.sh in its docstring; sign-set.sh runs neither it nor
        # anything that reads runs or artifacts.
        self.assertIn("arch_repo/livegate.py", programs)
        self.assertNotIn("bin/promote.sh", programs)
        programs, code = run_through("# bin/promote.sh\necho done")
        self.assertEqual(programs, set())
        self.assertIsNone(ACTIONS_READ.search(code))

    def test_live_set_is_an_input_of_rebuilds_only(self):
        # R28: a string input, default "", so GitHub omits it when unsent (R26); the build job
        # refuses a rebuild without a positive decimal and a candidate with any value, early.
        doc = next(wf.doc for wf in self.workflows if wf.name == BUILD_WORKFLOW)
        inputs = doc.get("on", doc.get(True))["workflow_dispatch"]["inputs"]
        self.assertEqual({k: v for k, v in inputs["live_set"].items() if k != "description"},
                         {"type": "string", "default": ""})
        commits = self.step(self.job("build"), "commits")
        self.assertEqual({k: commits["env"][k] for k in ("KIND", "LIVE_SET")},
                         {"KIND": "${{ inputs.kind }}", "LIVE_SET": "${{ inputs.live_set }}"})
        self.assert_required(commits)
        with tempfile.TemporaryDirectory() as tmp:
            for kind, live_set, status in (
                ("rebuild", "157", 0), ("rebuild", "", 2), ("rebuild", "0", 2),
                ("rebuild", "0157", 2), ("rebuild", "157 ", 2), ("rebuild", "x", 2),
                ("candidate", "", 0), ("candidate", "157", 2), ("candidate", " ", 2),
            ):
                with self.subTest(kind=kind, live_set=live_set):
                    env = {"KIND": kind, "LIVE_SET": live_set, "KWIN_COMMIT": SHA,
                           "PF_COMMIT": SHA, "RECIPES_COMMIT": "", "PATH": os.environ["PATH"],
                           "GITHUB_OUTPUT": str(Path(tmp) / "output")}
                    result = subprocess.run(["bash", "-c", commits["run"]], cwd=ROOT, env=env,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, status, result.stderr)

    def test_rebuild_rechecks_live_before_signing(self):
        publish = self.job("publish-repo")
        # Serialization: one job holds arch-repo-publish from the live check through
        # publish-live.sh. No other job checks live, signs it or publishes it, so verify-set's
        # earlier, unserialized view decides nothing.
        self.assertEqual(publish.get("concurrency"), PUBLISH_CONCURRENCY)
        self.assertEqual(normalised(publish["env"]["DB"]), DB_EXPRESSION)
        check, sign, live = (self.step(publish, s) for s in ("rebuild-check", "sign",
                                                             "publish-live"))
        for wf, name, job in jobs(self.workflows):
            if (wf.name, name) != (BUILD_WORKFLOW, "publish-repo"):
                text = "\n".join(script(s) for s in job.get("steps") or [])
                for word in ("check-rebuild.sh", "--live-baseline", "publish-live.sh"):
                    if (wf.name, name, word) == ("watch.yml", "promote", "publish-live.sh"):
                        # A promotion's publication (A5), under the same lock from promote.sh's
                        # live check on (WatchWorkflowTest).
                        self.assertEqual(job.get("concurrency"), PUBLISH_CONCURRENCY)
                        continue
                    self.assertNotIn(word, text, f"{wf.name}: {name}")
        # Ordering: the check is the step right before signing; only the signing step sees
        # the key, and the check reads GitHub with the token.
        steps = publish["steps"]
        self.assertEqual(steps.index(sign), steps.index(check) + 1)
        self.assert_order(publish, self.step(publish, "download-set"), check, sign, live)
        self.assertEqual(secret_names(check), set())
        self.assertEqual(secret_names(sign), {SIGNING_SECRET})
        self.assertEqual(check["env"], {"GH_TOKEN": JOB_TOKEN})
        self.assertIn('"$LIVE_BASELINE"', check["run"])
        self.assertEqual(publish["env"]["LIVE_BASELINE"], "/tmp/arch-repo-live-baseline")

        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            fixture, inputs = rebuild_fixture(tmp)
            values = {
                "needs.build.outputs.set": "160",
                "needs.verify-set.outputs.artifact-id": "456",
                "needs.verify-set.outputs.artifact-digest": "a" * 64,
                "needs.verify-set.outputs.upload-attempt": "1",
                "toJSON(inputs)": json.dumps(inputs),
                "secrets.ARCH_REPO_SIGNING_KEY": "not a real key",
                "github.token": "test-token",
            }
            fake = tmp / "fake"
            fake.mkdir()
            for name, text in (("gh", FAKE_GH), ("gpg", FAKE_GPG)):
                (fake / name).write_text(text)
                (fake / name).chmod(0o755)
            path = f"{fake}:{os.environ['PATH']}"
            self.assertEqual(shutil.which("gh", path=path), str(fake / "gh"))
            env = {"PATH": path, "PYTHONDONTWRITEBYTECODE": "1", "GITHUB_REPOSITORY": REPOSITORY,
                   "GITHUB_RUN_ID": "20000000060", "GITHUB_SERVER_URL": "https://github.com",
                   "GITHUB_STEP_SUMMARY": str(tmp / "summary"), "GH_LOG": str(tmp / "gh.log"),
                   "IMPORTS": str(tmp / "imports"), "CALLS": str(tmp / "calls"),
                   "SET_DIR": str(tmp / "set-dir"), "SIGNED_DIR": str(tmp / "signed"),
                   "LIVE_BASELINE": str(tmp / "baseline"), "GITHUB_OUTPUT": str(tmp / "output")}

            def download(step):
                self.assertEqual(step["with"]["artifact-ids"],
                                 "${{ needs.verify-set.outputs.artifact-id }}")
                shutil.copytree(fixture, env["SET_DIR"])

            actions = {"actions/checkout": lambda step: None,
                       "actions/download-artifact": download}

            def run(kind, root, live=None):
                for name in ("set-dir", "signed", "baseline", "gh.log", "imports", "calls"):
                    target = tmp / name
                    shutil.rmtree(target) if target.is_dir() else target.unlink(missing_ok=True)
                values["inputs.kind"] = kind
                values[DB_EXPRESSION[4:-3]] = ("plasma-fusion-full" if kind == "rebuild"
                                               else "plasma-fusion-full-candidates")
                extra = {"LIVE": live} if live else {}
                return run_job(publish, kind, root, values, {**env, **extra}, actions)

            # The order, with stand-ins: the check (token, no key), then signing (key, no
            # token) with the check's baseline, then publish-live (token, no key).
            stubs = tmp / "stubs"
            (stubs / "bin").mkdir(parents=True)
            for name in ("check-rebuild.sh", "sign-set.sh", "publish-live.sh",
                         "publish-candidates.sh"):
                (stubs / "bin" / name).write_text(STUB)
                (stubs / "bin" / name).chmod(0o755)
            ran, failed = run("rebuild", stubs)
            self.assertIsNone(failed, failed and failed.stderr)
            self.assertEqual(ran[-3:], ["rebuild-check", "sign", "publish-live"])
            self.assertEqual([line.split(" ", 1)[0] for line in
                              (tmp / "calls").read_text().splitlines()],
                             ["check-rebuild.sh", "sign-set.sh", "publish-live.sh"])
            check_call, sign_call, live_call = (tmp / "calls").read_text().splitlines()
            self.assertTrue(check_call.endswith(f" {tmp / 'set-dir'} {tmp / 'baseline'} "
                                                "key= token=yes"), check_call)
            self.assertEqual(sign_call, "sign-set.sh --db plasma-fusion-full --key-env "
                             "ARCH_REPO_SIGNING_KEY --keys-dir keys --live-baseline "
                             f"{tmp / 'baseline'} {tmp / 'set-dir'} {tmp / 'signed'} "
                             "key=yes token=")
            # R40: publish-live.sh gets the live set the gate verified, from its baseline.
            self.assertIn('"$LIVE_BASELINE/set.json"', live["run"])
            self.assertEqual(live_call, f"publish-live.sh --repo {REPOSITORY} --keys-dir keys "
                             f"--previous 157 {tmp / 'signed'} key= token=yes")

            # Live changed after verify-set passed: live-158 is now the latest release, and the
            # request rebuilds 157. The real check refuses it under the lock, so the signing
            # step never runs and no key is imported. So does an unreadable live baseline.
            for live, why in ((None, "live is set 158"), ("157", "set.json is missing")):
                with self.subTest(live=live):
                    ran, failed = run("rebuild", ROOT, live)
                    self.assertIsNotNone(failed)
                    self.assertEqual(ran[-1], "rebuild-check")
                    self.assertEqual(failed.returncode, 2, failed.stderr)
                    self.assertIn(why, failed.stderr)
                    self.assertNotIn("sign", ran)
                    self.assertFalse((tmp / "imports").exists())
                    self.assertFalse((tmp / "baseline").exists())
                    self.assertIn("releases?per_page=100", (tmp / "gh.log").read_text())
                    self.assertNotIn("assets/", (tmp / "gh.log").read_text())

            # A candidate skips the live check and publish-live, and signs its own database.
            ran, failed = run("candidate", stubs)
            self.assertIsNone(failed, failed and failed.stderr)
            self.assertEqual(ran[-2:], ["sign", "publish"])
            self.assertEqual([line.split(" ", 3)[:3] for line in
                              (tmp / "calls").read_text().splitlines()],
                             [["sign-set.sh", "--db", "plasma-fusion-full-candidates"],
                              ["publish-candidates.sh", "--repo", REPOSITORY]])
            self.assertNotIn("--live-baseline", (tmp / "calls").read_text())

    def test_publish_live_summary_says_what_to_do_next(self):
        # The signed output lives only in this job, and a rerun signs again. After exit 2 or 5 a
        # maintainer deletes the draft and dispatches a fresh rebuild; 6 and 13 are never called
        # refusals, and 6 says how to check and roll back instead of rerunning.
        live = self.step(self.job("publish-repo"), "publish-live")
        expected = {
            0: ["Published set 160 as the latest live release"],
            2: ["no published release changed", "Remove any draft live-160",
                "Recovering a rebuild's publication", "dispatch a fresh rebuild", "signs again"],
            5: ["stays a draft", "Remove it", "Recovering a rebuild's publication",
                "dispatch a fresh rebuild"],
            6: ["may be published but is not verified", "releases/latest",
                "gh release edit live-157 --latest", "Do not rerun this job"],
            13: ["published and verified", "next live publication prunes"],
            7: ["exited 7", "releases/latest"],
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bin").mkdir()
            (root / "bin/publish-live.sh").write_text('#!/bin/bash\nexit "$STATUS"\n')
            (root / "bin/publish-live.sh").chmod(0o755)
            (root / "baseline").mkdir()
            (root / "baseline/set.json").write_text('{"set": 157}\n')
            for status, words in expected.items():
                with self.subTest(status=status):
                    summary, output = root / "summary", root / "output"
                    summary.write_text("")
                    output.write_text("")
                    env = {"PATH": os.environ["PATH"], "STATUS": str(status), "SET": "160",
                           "GITHUB_REPOSITORY": REPOSITORY, "SIGNED_DIR": str(root / "signed"),
                           "LIVE_BASELINE": str(root / "baseline"),
                           "GITHUB_STEP_SUMMARY": str(summary), "GITHUB_OUTPUT": str(output)}
                    result = subprocess.run(["bash", "-c", live["run"]], cwd=root, env=env,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, status, result.stderr)
                    text = summary.read_text()
                    for word in words:
                        self.assertIn(word, text)
                    if status in (6, 13):
                        self.assertNotIn("refused", text)
                    # The report job words its issue by this status, failed step or not.
                    self.assertEqual(output.read_text(), f"status={status}\n")

    def test_report_uses_issues_write_only_after_a_build_workflow_failure(self):
        report = self.job("report")
        self.assertEqual(report["permissions"], {"contents": "read", "issues": "write"})
        self.assertEqual(needs(report), ["build", "attest", VERIFY, *PUBLISHERS])
        self.assertEqual(normalised(report["if"]),
                         "${{ failure() && github.ref == 'refs/heads/main' }}")
        self.assertNotIn("environment", report)
        step = self.step(report, "report-failure")
        self.assertIn('bin/report.sh open "build-$KIND-$TARGET"', step["run"])

    def test_report_says_how_far_live_publication_got(self):
        # publish-live.sh's exit status reaches the report through publish-repo's outputs. The
        # runner records a failed step's outputs and evaluates a failed job's outputs too
        # (actions/runner: ActionRunner processes file commands in a finally block; FinalizeJob
        # evaluates job outputs whatever the result). After exit 6 or 13 the build passed and
        # live may have changed: neither is called a failed build or a refusal.
        publish, report = self.job("publish-repo"), self.job("report")
        self.assertEqual(publish["outputs"],
                         {"live-status": "${{ steps.publish-live.outputs.status }}"})
        step = self.step(report, "report-failure")
        self.assertEqual({k: step["env"][k] for k in ("SET", "LIVE_STATUS")},
                         {"SET": SET_OUTPUT,
                          "LIVE_STATUS": "${{ needs.publish-repo.outputs.live-status }}"})
        expected = {
            "": ("Arch rebuild build failed for extra",
                 ["The Arch rebuild build for extra failed."]),
            "2": ("Arch rebuild for extra: live publication of set 160 refused",
                  ["Live publication of set 160 was refused (publish-live exit 2)",
                   "no published release changed",
                   "A draft live-160 may remain", "Recovering a rebuild's publication"]),
            "5": ("Arch rebuild for extra: live publication of set 160 refused",
                  ["Live publication of set 160 was refused (publish-live exit 5)",
                   "the draft live-160 differs from the signed set and stays a draft",
                   "Recovering a rebuild's publication"]),
            "6": ("Arch rebuild for extra: set 160 may be published, not verified",
                  ["Set 160 may be published as live-160 and is not verified",
                   "(publish-live exit 6)", "releases/latest",
                   "Recovering a rebuild's publication", "Do not rerun the job"]),
            "13": ("Arch rebuild for extra: set 160 published and verified, pruning incomplete",
                   ["Set 160 is published as live-160 and verified (publish-live exit 13)",
                    "the follow-up, pruning old live releases, is incomplete",
                    "The next live publication prunes again"]),
            "7": ("Arch rebuild for extra: publish-live exited 7",
                  ["The publish-live step exited 7 for set 160",
                   "check live-160 and releases/latest"]),
        }
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "bin").mkdir()
            (root / "bin/report.sh").write_text(
                '#!/bin/bash\nprintf "%s\\n" "$1" "$2" "$3" >"$CALL"\ncat "$4" >>"$CALL"\n')
            (root / "bin/report.sh").chmod(0o755)
            for status, (title, words) in expected.items():
                with self.subTest(status=status):
                    call = root / "call"
                    env = {"PATH": os.environ["PATH"], "CALL": str(call), "KIND": "rebuild",
                           "TARGET": "extra", "SET": "160", "LIVE_STATUS": status,
                           "GITHUB_SERVER_URL": "https://github.com",
                           "GITHUB_REPOSITORY": REPOSITORY, "GITHUB_RUN_ID": "20000000060",
                           "GITHUB_RUN_ATTEMPT": "1", "GH_TOKEN": "test-token"}
                    result = subprocess.run(["bash", "-c", step["run"]], cwd=root, env=env,
                                            capture_output=True, text=True)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    operation, key, got, *body = call.read_text().splitlines()
                    text = "\n".join(body)
                    self.assertEqual((operation, key, got), ("open", "build-rebuild-extra", title))
                    for word in words:
                        self.assertIn(word, text)
                    self.assertIn(f"[Run 20000000060, attempt 1]({RUNS}/20000000060/attempts/1)",
                                  text)
                    if status != "":
                        self.assertNotIn("build failed", got + text)
                        self.assertNotIn("failed.", text)
                    if status not in ("2", "5"):
                        self.assertNotIn("refused", got + text)


# watch.yml: the hourly watch (bin/watch.py) and the owner's promote_set.
WATCH_WORKFLOW = "watch.yml"
CHECKOUT_PIN = "actions/checkout@3d3c42e5aac5ba805825da76410c181273ba90b1"
CHECK_OUTPUTS = ("decision", "builds", "promote", "first-promote", "approval")
# Each job: what it needs, its permissions, its environment and whether it runs in image.ref's
# container (pacman for the probes and repo-add).
WATCH_JOBS = {
    # issues: read for gather's open reports: every scope not listed is none (R73).
    "check": ([], {"contents": "read", "actions": "read", "issues": "read"}, None, True),
    "dispatch": (["check"], {"contents": "read", "actions": "write"}, None, False),
    "promote": (["check"], {"contents": "write", "attestations": "read", "actions": "read"},
                ENVIRONMENT, True),
    "report": (["check", "promote"], {"contents": "read", "issues": "write"}, None, False),
}
WATCH_CONDITIONS = {
    "check": "github.ref == 'refs/heads/main'",
    "dispatch": "needs.check.outputs.builds != '0'",
    "promote": "needs.check.outputs.promote != ''",
    "report": "${{ !cancelled() && needs.check.result == 'success' }}",
}
APPROVAL = json.dumps([{"repo": "archledger/kwin", "commit": "ab" * 20,
                        "context": "full-profile/arch", "state": "success",
                        "description": "set=160", "target_url": None,
                        "created_at": "2026-12-12T12:00:00Z"}])
# Stand-ins for promote.sh and publish-live.sh: each records its arguments and whether it saw the
# key and the token. promote.sh writes STUB_LINE to its --publish-args file and exits
# STUB_STATUS; publish-live.sh exits LIVE_STUB_STATUS.
PROMOTE_STUB = """\
#!/bin/bash
printf '%s' "${0##*/}" >>"$CALLS"
printf ' %s' "$@" >>"$CALLS"
printf ' key=%s token=%s\\n' "${ARCH_REPO_SIGNING_KEY:+yes}" "${GH_TOKEN:+yes}" >>"$CALLS"
if [ "${0##*/}" = promote.sh ]; then
  if [ "$STUB_STATUS" = 0 ]; then
    while [ $# -gt 0 ]; do
      if [ "$1" = --publish-args ]; then printf '%s\\n' "$STUB_LINE" >"$2"; fi
      shift
    done
  fi
  exit "$STUB_STATUS"
fi
exit "$LIVE_STUB_STATUS"
"""
# First on PATH: records any program that starts with the key in its environment.
SENTINEL = """\
#!/bin/bash
if [ -n "${ARCH_REPO_SIGNING_KEY+x}" ]; then echo "${0##*/}" >>"$LEAKS"; fi
PATH=${PATH#*:} exec "${0##*/}" "$@"
"""
SENTINELS = ("python", "python3", "gh", "git", "gpg", "curl", "pacman", "cat", "sed", "grep",
             "awk", "tr", "head", "tail", "env", "printf", "echo", "mktemp", "rm", "cp", "mv",
             "ln", "chmod", "realpath", "dirname", "tee", "sh", "jq")
OUTPUT_REF = re.compile(r"steps\.[\w-]+\.outputs\.[\w-]+")


def run_steps(job: dict, root: Path, values: dict[str, str], env: dict[str, str],
              actions: dict) -> tuple[list[str], subprocess.CompletedProcess | None, dict]:
    """JOB's steps as GitHub runs them, with bash -eo pipefail in ROOT: after a failure only a
    step with if: ${{ !cancelled() }} runs (any other if: fails the test). Each step's
    GITHUB_OUTPUT becomes steps.<id>.outputs.<name>, empty until written. Returns the ids of the
    steps that ran, the first failed run's result or None, and the job's outputs."""
    values = {**values, **{ref: "" for ref in OUTPUT_REF.findall(json.dumps(job))}}
    bash = shutil.which("bash")
    job_env = {k: substitute(str(v), values) for k, v in (job.get("env") or {}).items()}
    ran, failed = [], None
    for i, step in enumerate(job["steps"]):
        condition = normalised(str(step.get("if", "")))
        if condition not in ("", "${{ !cancelled() }}"):
            raise AssertionError(f"the test cannot evaluate if: {condition!r}")
        if failed is not None and not condition:
            continue
        name = step.get("id") or step.get("name") or step.get("uses")
        ran.append(name)
        if "uses" in step:
            actions[str(step["uses"]).split("@", 1)[0]](step)
            continue
        if script(step).lstrip().startswith("pacman -Syu "):
            continue
        output = Path(env["SCRATCH"]) / f"output-{i}"
        step_env = {k: substitute(str(v), values) for k, v in (step.get("env") or {}).items()}
        result = subprocess.run(
            [bash, "--noprofile", "--norc", "-eo", "pipefail", "-c",
             substitute(str(step["run"]), values)],
            cwd=root, env={**job_env, **env, **step_env, "GITHUB_OUTPUT": str(output)},
            capture_output=True, text=True)
        if output.exists():
            for line in output.read_text().splitlines():
                key, _, value = line.partition("=")
                values[f"steps.{step.get('id')}.outputs.{key}"] = value
        if result.returncode and failed is None:
            failed = result
    outputs = {k: substitute(str(v), values) for k, v in (job.get("outputs") or {}).items()}
    return ran, failed, outputs


class WatchWorkflowTest(unittest.TestCase):
    """watch.yml: hourly, its four jobs, and the promote job's key and steps (A5)."""

    def setUp(self):
        found = [wf for wf in load_workflows() if wf.name == WATCH_WORKFLOW]
        self.assertEqual(len(found), 1, f"{WATCH_WORKFLOW} is missing")
        self.doc = found[0].doc
        self.jobs = self.doc["jobs"]

    def step(self, job: str, step_id: str) -> dict:
        matches = [s for s in self.jobs[job]["steps"] if s.get("id") == step_id]
        self.assertEqual(len(matches), 1, f"{job}: {step_id}")
        return matches[0]

    def test_watch_runs_hourly_and_on_the_owners_dispatch(self):
        on = self.doc.get("on", self.doc.get(True))
        self.assertEqual(set(on), {"schedule", "workflow_dispatch"})
        self.assertEqual(on["schedule"], [{"cron": "17 * * * *"}])
        inputs = on["workflow_dispatch"]["inputs"]
        self.assertEqual(list(inputs), ["promote_set"])
        self.assertEqual({k: v for k, v in inputs["promote_set"].items() if k != "description"},
                         {"type": "string", "default": ""})
        self.assertEqual(self.doc["permissions"], {"contents": "read"})
        # One watch at a time: two would dispatch the same build or open the same issue twice.
        self.assertEqual(self.doc["concurrency"],
                         {"group": "arch-repo-watch", "cancel-in-progress": False})

    def test_watch_jobs_have_their_permissions_environments_and_runners(self):
        image = (ROOT / "image.ref").read_text().strip()
        self.assertEqual(list(self.jobs), list(WATCH_JOBS))
        for name, (need, permissions, environment, container) in WATCH_JOBS.items():
            with self.subTest(job=name):
                job = self.jobs[name]
                self.assertEqual(needs(job), need)
                self.assertEqual(job["permissions"], permissions)
                self.assertEqual(environment_name(job), environment)
                self.assertEqual(normalised(str(job.get("if", ""))), WATCH_CONDITIONS[name])
                self.assertEqual(job["runs-on"], "ubuntu-24.04")
                self.assertEqual(job.get("container"), image if container else None)
                if container:
                    self.assertEqual(job["defaults"]["run"]["shell"], "bash")
                self.assertFalse(continues_on_error(job))
                if name != "promote":
                    self.assertEqual(secret_names(job), set())
                    self.assertNotIn("concurrency", job)
        self.assertEqual(self.jobs["promote"]["concurrency"], PUBLISH_CONCURRENCY)

    def test_watch_scripts_take_values_only_through_env(self):
        for name, job in self.jobs.items():
            for step in job["steps"]:
                with self.subTest(job=name, step=step.get("id") or step.get("name")):
                    self.assertNotIn("${{", str(step.get("run", "")))
                    self.assertFalse(continues_on_error(step))

    def test_watch_checks_out_this_commit_without_credentials(self):
        for name, job in self.jobs.items():
            with self.subTest(job=name):
                checkouts = [s for s in job["steps"] if uses(s, "actions/checkout@")]
                self.assertEqual(len(checkouts), 1)
                self.assertEqual(checkouts[0]["uses"], CHECKOUT_PIN)
                self.assertEqual(checkouts[0].get("with"),
                                 {"ref": "${{ github.sha }}", "persist-credentials": False})
                self.assertNotIn("if", checkouts[0])

    def test_jobs_pass_the_decision_on(self):
        check = self.jobs["check"]
        self.assertEqual(check["outputs"],
                         {n: "${{ steps.decide.outputs." + n + " }}" for n in CHECK_OUTPUTS})
        decide = self.step("check", "decide")
        self.assertEqual(decide["env"], {"FIRST_PROMOTE": "${{ inputs.promote_set }}",
                                         "GH_TOKEN": JOB_TOKEN})
        self.assertEqual(normalised(decide["run"]), "python -P bin/watch.py check")
        decision = "${{ needs.check.outputs.decision }}"
        dispatch = self.step("dispatch", "dispatch")
        self.assertEqual(dispatch["env"], {"GH_TOKEN": JOB_TOKEN, "DECISION": decision})
        self.assertEqual(normalised(dispatch["run"]), "python3 -P bin/watch.py dispatch")
        report = self.step("report", "report")
        self.assertEqual(report["env"], {
            "GH_TOKEN": JOB_TOKEN, "DECISION": decision,
            "SET": "${{ needs.check.outputs.promote }}",
            "PROMOTE_STATUS": "${{ needs.promote.outputs.promote-status }}",
            "LIVE_STATUS": "${{ needs.promote.outputs.live-status }}",
            "PREVIOUS": "${{ needs.promote.outputs.previous }}"})
        self.assertEqual(normalised(report["run"]), "python3 -P bin/watch.py report")
        promote = self.jobs["promote"]
        self.assertEqual(promote["outputs"], {
            "promote-status": "${{ steps.promote.outputs.status }}",
            "live-status": "${{ steps.publish-live.outputs.status }}",
            "previous": "${{ steps.publish-live.outputs.previous }}"})
        self.assertEqual({k: promote["env"][k] for k in ("SET", "FIRST_PROMOTE")},
                         {"SET": "${{ needs.check.outputs.promote }}",
                          "FIRST_PROMOTE": "${{ needs.check.outputs.first-promote }}"})
        self.assertEqual(self.step("promote", "approval")["env"],
                         {"APPROVAL": "${{ needs.check.outputs.approval }}"})

    def test_only_promote_sh_gets_the_key(self):
        # ARCH_REPO_SIGNING_KEY is in the promote.sh step's environment alone, which runs only
        # builtins besides promote.sh; promote.sh hands it to sign-set.sh alone (Task 10).
        promote = self.jobs["promote"]
        keyed = [s for s in promote["steps"] if secret_names(s)]
        self.assertEqual([s.get("id") for s in keyed], ["promote"])
        self.assertEqual(keyed[0]["env"], {
            "ARCH_REPO_SIGNING_KEY": "${{ secrets.ARCH_REPO_SIGNING_KEY }}",
            "GH_TOKEN": JOB_TOKEN})
        self.assertEqual(secret_names({k: v for k, v in promote.items() if k != "steps"}), set())
        self.assertEqual({s.get("id") for s in promote["steps"] if "github.token" in str(s)},
                         {"promote", "publish-live"})
        for name, job in self.jobs.items():
            if name != "promote":
                self.assertNotIn("promote.sh", "\n".join(script(s) for s in job["steps"]))
            self.assertNotIn("github.token", str(job.get("env", {})))
        steps = [s.get("id") for s in promote["steps"]]
        self.assertEqual(steps[-3:], ["promote", "publish-live", "summary"])
        for step_id in ("validate", "approval", "promote", "publish-live"):
            self.assertNotIn("if", self.step("promote", step_id))
        self.assertEqual(normalised(self.step("promote", "summary")["if"]),
                         "${{ !cancelled() }}")

    def run_promote(self, set_number="160", first="", status=0, line="--previous 157",
                    live=0):
        job = self.jobs["promote"]
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "root/bin").mkdir(parents=True)
            for name in ("promote.sh", "publish-live.sh"):
                (tmp / "root/bin" / name).write_text(PROMOTE_STUB)
                (tmp / "root/bin" / name).chmod(0o755)
            (tmp / "root/bin/watch.py").symlink_to(ROOT / "bin/watch.py")
            (tmp / "sentinels").mkdir()
            for name in SENTINELS:
                if shutil.which(name):
                    (tmp / "sentinels" / name).write_text(SENTINEL)
                    (tmp / "sentinels" / name).chmod(0o755)
            # The sentinels' control: a program started with the key is recorded.
            subprocess.run(["cat", "/dev/null"], check=True, env={
                "PATH": f"{tmp / 'sentinels'}:{os.environ['PATH']}", "LEAKS": str(tmp / "leaks"),
                "ARCH_REPO_SIGNING_KEY": "not a real key"})
            self.assertEqual((tmp / "leaks").read_text(), "cat\n")
            (tmp / "leaks").unlink()
            values = {"needs.check.outputs.promote": set_number,
                      "needs.check.outputs.first-promote": first,
                      "needs.check.outputs.approval": APPROVAL,
                      "secrets.ARCH_REPO_SIGNING_KEY": "not a real key",
                      "github.token": "test-token"}
            paths = {"AFILE": tmp / "approval.json", "PUBLISH_ARGS": tmp / "publish-args",
                     "SIGNED_DIR": tmp / "signed"}
            env = {"PATH": f"{tmp / 'sentinels'}:{os.environ['PATH']}", "SCRATCH": str(tmp),
                   "CALLS": str(tmp / "calls"), "LEAKS": str(tmp / "leaks"),
                   "GITHUB_REPOSITORY": REPOSITORY, "GITHUB_SERVER_URL": "https://github.com",
                   "GITHUB_RUN_ID": "20000000070", "GITHUB_RUN_ATTEMPT": "1",
                   "GITHUB_STEP_SUMMARY": str(tmp / "summary"), "STUB_STATUS": str(status),
                   "STUB_LINE": line, "LIVE_STUB_STATUS": str(live),
                   "PYTHONDONTWRITEBYTECODE": "1", **{k: str(v) for k, v in paths.items()}}
            actions = {"actions/checkout": lambda step: None}
            ran, failed, outputs = run_steps(job, tmp / "root", values, env, actions)
            read = {name: (tmp / name).read_text() if (tmp / name).exists() else None
                    for name in ("calls", "leaks", "summary", "approval.json")}
            calls = (read["calls"] or "").splitlines()
            # Paths as the calls name them.
            calls = [c.replace(str(tmp), "TMP") for c in calls]
            return ran, failed, outputs, calls, read

    def test_promote_job_promotes_then_publishes_with_promote_shs_arguments(self):
        ran, failed, outputs, calls, read = self.run_promote()
        self.assertIsNone(failed, failed and failed.stderr)
        self.assertEqual(ran[-3:], ["promote", "publish-live", "summary"])
        self.assertEqual(read["approval.json"], APPROVAL + "\n")
        self.assertEqual(calls, [
            f"promote.sh --repo {REPOSITORY} --set 160 --keys-dir keys --approval "
            "TMP/approval.json --publish-args TMP/publish-args TMP/signed key=yes token=yes",
            f"publish-live.sh --repo {REPOSITORY} --keys-dir keys --previous 157 TMP/signed "
            "key= token=yes"])
        self.assertIsNone(read["leaks"])
        self.assertEqual(outputs, {"promote-status": "0", "live-status": "0", "previous": "157"})
        self.assertIn("published as the latest live release", read["summary"])

        # The owner's first selection: --first-promote N to promote.sh, and promote.sh's --first
        # to publish-live.sh.
        ran, failed, outputs, calls, read = self.run_promote(first="160", line="--first")
        self.assertIsNone(failed, failed and failed.stderr)
        self.assertEqual(calls, [
            f"promote.sh --repo {REPOSITORY} --set 160 --keys-dir keys --approval "
            "TMP/approval.json --first-promote 160 --publish-args TMP/publish-args TMP/signed "
            "key=yes token=yes",
            f"publish-live.sh --repo {REPOSITORY} --keys-dir keys --first TMP/signed "
            "key= token=yes"])
        self.assertIsNone(read["leaks"])
        self.assertEqual(outputs, {"promote-status": "0", "live-status": "0", "previous": ""})

    def test_promote_job_publishes_nothing_after_a_refusal(self):
        for status, meaning in ((2, "not eligible"), (7, "binding or provenance"),
                                (8, "owner tag"), (9, "link gaps"), (10, "rule 7"),
                                (11, "approval")):
            with self.subTest(status=status):
                ran, failed, outputs, calls, read = self.run_promote(status=status)
                self.assertEqual(failed.returncode, status)
                self.assertNotIn("publish-live", ran)
                self.assertEqual(ran[-1], "summary")
                self.assertEqual([c.split(" ", 1)[0] for c in calls], ["promote.sh"])
                self.assertEqual(outputs, {"promote-status": str(status), "live-status": "",
                                           "previous": ""})
                self.assertIn(meaning, read["summary"])

    def test_promote_job_requires_one_set_and_the_same_selection_throughout(self):
        for set_number, first in (("", ""), ("x", ""), ("0160", ""), ("160", "161"),
                                  ("160 ", "")):
            with self.subTest(set=set_number, first=first):
                ran, failed, outputs, calls, read = self.run_promote(set_number, first)
                self.assertIsNotNone(failed)
                self.assertEqual(ran[0], "validate")
                self.assertEqual(calls, [])
                self.assertIsNone(read["approval.json"])
        # promote.sh's arguments for publish-live.sh must match the owner's selection.
        for first, line in (("", "--first"), ("160", "--previous 157"), ("", ""),
                            ("", "--previous 157 --first"), ("", "--previous 0157"),
                            ("", "--previous x")):
            with self.subTest(first=first, line=line):
                ran, failed, outputs, calls, read = self.run_promote(first=first, line=line)
                self.assertEqual(failed.returncode, 2, failed.stderr)
                self.assertEqual([c.split(" ", 1)[0] for c in calls], ["promote.sh"])
                self.assertEqual(outputs["live-status"], "2")

    def test_promote_job_summary_after_publish_live(self):
        for live, words in ((2, "no published release changed"), (5, "differs"),
                            (6, "treat it as exit 2"), (13, "published and verified")):
            with self.subTest(live=live):
                ran, failed, outputs, calls, read = self.run_promote(live=live)
                self.assertEqual(failed.returncode, live)
                self.assertEqual(outputs, {"promote-status": "0", "live-status": str(live),
                                           "previous": "157"})
                self.assertIn(words, read["summary"])
                if live in (6, 13):
                    # Never called refused; exit 6 only names the issue a later refusal opens.
                    self.assertNotIn("refused",
                                     read["summary"].replace("promote-refused-160", ""))


class PinTest(unittest.TestCase):
    def read(self, name: str) -> str:
        path = ROOT / name
        self.assertTrue(path.is_file(), f"{name} is missing")
        return path.read_text(encoding="utf-8")

    def test_recipes_ref_is_a_full_sha(self):
        self.assertRegex(self.read("recipes.ref"), r"\A[0-9a-f]{40}\n?\Z")

    def test_image_ref_is_a_digest(self):
        self.assertRegex(self.read("image.ref"),
                         r"\Adocker\.io/library/archlinux@sha256:[0-9a-f]{64}\n?\Z")

    def test_never_sign_names_the_release_key(self):
        # One fingerprint per line, the owner's release key first.
        lines = self.read("keys/never-sign.fpr").splitlines()
        for line in lines:
            self.assertRegex(line, r"\A[0-9A-F]{40}\Z")
        self.assertEqual(len(lines), len(set(lines)), "a fingerprint is listed twice")
        self.assertEqual(lines[:1], ["F35053398E3C80FE20891B82C10B8492BD7F30C6"])


class NeverSignSelfTest(unittest.TestCase):
    """PinTest's never-sign test, run against keys/never-sign.fpr files written here."""

    RELEASE = "F35053398E3C80FE20891B82C10B8492BD7F30C6"
    OTHER = "0123456789ABCDEF0123456789ABCDEF01234567"

    def passes(self, text: str) -> bool:
        with tempfile.TemporaryDirectory() as root:
            (Path(root) / "keys").mkdir()
            (Path(root) / "keys" / "never-sign.fpr").write_text(text, encoding="utf-8")
            with mock.patch.object(sys.modules[__name__], "ROOT", Path(root)):
                result = unittest.TestResult()
                PinTest("test_never_sign_names_the_release_key").run(result)
        return result.wasSuccessful()

    def test_accepted(self):
        for what, text in [("the release key alone", f"{self.RELEASE}\n"),
                           ("a second fingerprint", f"{self.RELEASE}\n{self.OTHER}\n")]:
            with self.subTest(what):
                self.assertTrue(self.passes(text))

    def test_refused(self):
        release, other = self.RELEASE, self.OTHER
        for what, text in [("no release key", f"{other}\n"),
                           ("the release key not first", f"{other}\n{release}\n"),
                           ("an empty file", ""),
                           ("lower-case hex", f"{release}\n{other.lower()}\n"),
                           ("a short line", f"{release}\n{other[:39]}\n"),
                           ("a blank line", f"{release}\n\n{other}\n"),
                           ("a fingerprint twice", f"{release}\n{other}\n{other}\n")]:
            with self.subTest(what):
                self.assertFalse(self.passes(text))


# A workflow that passes every check, and changes that each break one rule. SHA stands for a
# full commit SHA.
SHA = "0123456789abcdef0123456789abcdef01234567"


def run_step(script: str, env: str = "") -> str:
    """SCRIPT as a run: step of a job's steps, with ENV's lines (already indented) before it."""
    body = "".join(f"          {line}\n" for line in script.splitlines())
    return (f"      - env:\n{env}        run: |\n" if env else "      - run: |\n") + body


# The attest job's steps before its attestation, in GOOD and GOOD_BUILD: the set number's check,
# this run's download and the check of what it holds (ATTEST_SCRIPTS).
SET_NUMBER_STEP = run_step(ATTEST_SCRIPTS[0], "          SET: ${{ needs.build.outputs.set }}\n")
SET_DOWNLOAD = f"""\
      - uses: actions/download-artifact@{SHA} # v8.0.2
        with:
          artifact-ids: ${{{{ needs.build.outputs.artifact-id }}}}
          digest-mismatch: error
          path: set
"""
ATTEST_GUARD = run_step(ATTEST_SCRIPTS[1])
GOOD_ATTEST = f"""\
      - uses: actions/attest-build-provenance@{SHA} # v4.2.2
        with:
          subject-path: set/*.pkg.tar.zst
"""
GOOD = f"""\
name: build
on: workflow_dispatch
permissions:
  contents: read
jobs:
  build:
    runs-on: ubuntu-24.04
    permissions:
      contents: read
    steps:
      - uses: actions/checkout@{SHA} # v7.0.1
      - run: bin/build-set.sh
  attest:
    needs: build
    runs-on: ubuntu-24.04
    permissions:
      contents: read
      id-token: write
      attestations: write
    steps:
{SET_NUMBER_STEP}{SET_DOWNLOAD}{ATTEST_GUARD}{GOOD_ATTEST}  publish-repo:
    # The publish jobs need attest as well as build: they verify its attestation (R21).
    needs: [build, attest]
    runs-on: ubuntu-24.04
    environment: repo-signing
    concurrency:
      group: arch-repo-publish
      cancel-in-progress: false
    permissions:
      contents: write
      attestations: read
    steps:
      - uses: actions/checkout@{SHA} # v7.0.1
      - uses: actions/download-artifact@{SHA} # v8.0.2
        with:
          name: set-157
      - env:
          KEY: ${{{{ secrets.ARCH_REPO_SIGNING_KEY }}}}
          GH_TOKEN: ${{{{ secrets.GITHUB_TOKEN }}}}
        run: bin/sign-set.sh --key-env KEY
"""
EXPECTED = {"build.yml": ("build", "attest", "publish-repo")}
CHECKS = {
    "expected": check_expected_jobs,
    "pinned": check_pinned,
    "top-level": check_top_level_permissions,
    "secret": check_signing_secret,
    "source-building": check_source_building,
    "attesting": check_attesting,
    "signing": check_signing_jobs,
    "concurrency": check_publishing_concurrency,
    "environment": check_publishing_environment,
}
# (what changes, text replaced, replacement, the checks that must now fail)
BREAKS = [
    ("an action by tag", f"provenance@{SHA}", "provenance@v4", {"pinned"}),
    ("no version comment", f"provenance@{SHA} # v4.2.2", f"provenance@{SHA}", {"pinned"}),
    ("a writable top-level token", "  contents: read\njobs:", "  contents: write\njobs:",
     {"top-level"}),
    ("another secret", "secrets.GITHUB_TOKEN", "secrets.OTHER_TOKEN", {"secret"}),
    ("a secret in the build job", "      - run: bin/build-set.sh",
     "      - run: bin/build-set.sh\n        env:\n          T: ${{ secrets.GITHUB_TOKEN }}",
     {"source-building"}),
    ("an environment on the build job", "  build:\n    runs-on: ubuntu-24.04\n",
     "  build:\n    runs-on: ubuntu-24.04\n    environment: other\n", {"source-building"}),
    ("the build job holding id-token: write",
     "      contents: read\n    steps:\n      - uses: actions/checkout",
     "      contents: read\n      id-token: write\n    steps:\n      - uses: actions/checkout",
     {"source-building"}),
    ("wider attest permissions", "      attestations: write\n",
     "      attestations: write\n      packages: write\n", {"attesting"}),
    ("the attest job checking out", SET_DOWNLOAD,
     f"      - uses: actions/checkout@{SHA} # v7.0.1\n" + SET_DOWNLOAD, {"attesting"}),
    ("the attest job running podman", ATTEST_GUARD,
     "      - run: podman build -t x .\n" + ATTEST_GUARD, {"attesting"}),
    ("the attest job running a script", ATTEST_GUARD,
     "      - run: ./bin/anything\n" + ATTEST_GUARD, {"attesting"}),
    ("another action in the attest job", ATTEST_GUARD,
     f"      - uses: someone/helper@{SHA} # v1.0.0\n" + ATTEST_GUARD, {"attesting"}),
    ("a secret in the attest job", ATTEST_GUARD,
     ATTEST_GUARD.replace("      - run: |\n",
                          "      - env:\n          T: ${{ secrets.GITHUB_TOKEN }}\n"
                          "        run: |\n", 1), {"attesting"}),
    # The attest job's run: steps are exactly ATTEST_SCRIPTS: no extra step, no edited one.
    ("an extra run step in the attest job", ATTEST_GUARD,
     ATTEST_GUARD + "      - run: echo done\n", {"attesting"}),
    ("the tree check running set/x", ATTEST_GUARD, ATTEST_GUARD + "          set/x\n",
     {"attesting"}),
    ('the tree check running "$PWD"/set/run', ATTEST_GUARD,
     ATTEST_GUARD + '          "$PWD"/set/run\n', {"attesting"}),
    ("the set number check with eval", SET_NUMBER_STEP,
     SET_NUMBER_STEP + '          eval "$(cat set/x)"\n', {"attesting"}),
    ("the tree check running node", ATTEST_GUARD, ATTEST_GUARD + "          node set/x.js\n",
     {"attesting"}),
    ("the tree check running perl", ATTEST_GUARD, ATTEST_GUARD + "          perl set/x\n",
     {"attesting"}),
    ("the tree check running xargs env", ATTEST_GUARD,
     ATTEST_GUARD + "          find set -name x | xargs env\n", {"attesting"}),
    ("an allowed script under another shell", ATTEST_GUARD,
     ATTEST_GUARD.replace("      - run: |\n", "      - shell: perl {0}\n        run: |\n", 1),
     {"attesting"}),
    ("another default shell for the attest job", "    needs: build\n",
     "    needs: build\n    defaults:\n      run:\n        shell: python {0}\n",
     {"attesting"}),
    ("the allowed scripts, indented otherwise", ATTEST_GUARD,
     ATTEST_GUARD.replace("          exit 1\n", "            exit 1\n"), set()),
    ("an environment on the attest job", "    needs: build\n",
     "    needs: build\n    environment: other\n", {"attesting"}),
    ("the attest job not after the build", "    needs: build\n", "", {"attesting"}),
    ("the attest job renamed", "  attest:\n", "  verify:\n",
     {"expected", "pinned", "attesting"}),
    ("a recipe in the signing job", "run: bin/sign-set.sh", "run: makepkg; bin/sign-set.sh",
     {"signing"}),
    ("another repository checked out for signing",
     f"      - uses: actions/checkout@{SHA} # v7.0.1\n      - uses: actions/download",
     f"      - uses: actions/checkout@{SHA} # v7.0.1\n        with:\n"
     "          repository: archledger/plasma-fusion\n      - uses: actions/download",
     {"signing"}),
    ("a cancellable publication", "cancel-in-progress: false", "cancel-in-progress: true",
     {"concurrency"}),
    # The non-vacuity rule: each expected job that loses its kind is reported as not examined.
    ("the publish job outside the environment", "    environment: repo-signing\n", "",
     {"secret", "signing", "environment"}),
    ("the publish job no longer publishing", "      contents: write\n", "      contents: read\n",
     {"concurrency", "environment"}),
    ("the publish job without the secret", "secrets.ARCH_REPO_SIGNING_KEY", "github.run_id",
     {"secret"}),
    ("the build job renamed", "  build:\n", "  compile:\n",
     {"expected", "pinned", "source-building"}),
    # Secrets are read from expressions: every ${{ }}, and the whole of every if:. Any use of
    # the secrets context other than secrets.NAME or secrets['NAME'] counts as all of it.
    ("the whole context in the build job", "      - run: bin/build-set.sh\n",
     "      - run: bin/build-set.sh\n        env:\n          ALL: ${{ toJSON(secrets) }}\n",
     {"source-building", "secret"}),
    ("the whole context after a '}}' string", "      - run: bin/build-set.sh\n",
     "      - run: bin/build-set.sh\n        env:\n"
     "          ALL: ${{ format('}}{0}', toJSON(secrets)) }}\n", {"source-building", "secret"}),
    ("a computed secret name in the signing job", "          GH_TOKEN:",
     "          ONE: ${{ secrets[matrix.name] }}\n          GH_TOKEN:", {"secret"}),
    ("a formatted secret name in the signing job", "          GH_TOKEN:",
     "          ONE: ${{ secrets[format('{0}_KEY', 'X')] }}\n          GH_TOKEN:", {"secret"}),
    ("secrets['X'] in the build job", "      - run: bin/build-set.sh\n",
     "      - run: bin/build-set.sh\n        env:\n          X: ${{ secrets['X'] }}\n",
     {"source-building", "secret"}),
    ('the signing secret as secrets["…"]', "secrets.ARCH_REPO_SIGNING_KEY",
     'secrets["ARCH_REPO_SIGNING_KEY"]', set()),
    ("the signing secret as secrets['…']", "secrets.ARCH_REPO_SIGNING_KEY",
     "secrets['ARCH_REPO_SIGNING_KEY']", set()),
    ("a reusable workflow call with secrets: inherit", "run: bin/sign-set.sh --key-env KEY\n",
     f"run: bin/sign-set.sh --key-env KEY\n  call:\n"
     f"    uses: archledger/other/.github/workflows/x.yml@{SHA} # v1.0.0\n"
     "    secrets: inherit\n", {"secret"}),
    ("a bare if: naming a secret in the build job", "  build:\n    runs-on: ubuntu-24.04\n",
     "  build:\n    if: secrets.X != ''\n    runs-on: ubuntu-24.04\n",
     {"source-building", "secret"}),
    ("the whole context passed to an action in the signing job", "          name: set-157\n",
     "          name: set-157\n          github-token: ${{ secrets }}\n", {"secret"}),
    ("secrets.json and secrets.X outside expressions", "      - run: bin/build-set.sh\n",
     "      - name: Write secrets.json, never secrets.X\n"
     "        run: bin/build-set.sh > secrets.json\n", set()),
    ("a string and a property called secrets", "  build:\n    runs-on: ubuntu-24.04\n",
     "  build:\n    if: github.ref != 'refs/heads/secrets' && inputs.secrets != 'x'\n"
     "    runs-on: ubuntu-24.04\n", set()),
    # A signing job uses only the allowed actions (SIGNING_ACTIONS).
    ("another action in the signing job", "run: bin/sign-set.sh --key-env KEY\n",
     f"run: bin/sign-set.sh --key-env KEY\n      - uses: someone/upload@{SHA} # v1.0.0\n",
     {"signing"}),
    ("a local action in the signing job", "run: bin/sign-set.sh --key-env KEY\n",
     "run: bin/sign-set.sh --key-env KEY\n      - uses: ./.github/actions/upload\n",
     {"pinned", "signing"}),
    ("a docker:// step in the signing job", "run: bin/sign-set.sh --key-env KEY\n",
     f"run: bin/sign-set.sh --key-env KEY\n      - uses: docker://alpine@sha256:{SHA}{SHA[:24]}"
     " # v3.21\n", {"pinned", "signing"}),
    ("a reusable workflow in the signing environment", "run: bin/sign-set.sh --key-env KEY\n",
     "run: bin/sign-set.sh --key-env KEY\n  sign:\n    uses: ./.github/workflows/sign.yml\n"
     "    environment: repo-signing\n", {"pinned", "signing"}),
]


class CheckSelfTest(unittest.TestCase):
    def problems(self, text: str, expected=EXPECTED) -> dict[str, list[str]]:
        workflows = [parse("build.yml", text)]
        return {name: check(workflows, expected)[1] for name, check in CHECKS.items()}

    def test_good_workflow_passes_every_check(self):
        self.assertEqual({k: v for k, v in self.problems(GOOD).items() if v}, {})

    def test_each_break_fails_its_checks(self):
        for what, old, new, failing in BREAKS:
            with self.subTest(what):
                self.assertEqual(GOOD.count(old), 1, old)
                self.assertNotEqual(GOOD.replace(old, new), GOOD)
                found = self.problems(GOOD.replace(old, new))
                self.assertEqual({k for k, v in found.items() if v}, failing, found)

    def test_signing_job_may_download_artifacts(self):
        self.assertIn("actions/download-artifact@", GOOD)
        self.assertEqual(self.problems(GOOD)["signing"], [])

    def test_unexamined_jobs_are_named(self):
        found = self.problems(GOOD.replace("      contents: write\n", "      contents: read\n"))
        self.assertEqual(found["environment"],
                         ["build.yml: publish-repo is expected as a publishing job "
                          "but was not examined"])

    def test_expected_workflow_that_is_missing_fails(self):
        found = self.problems(GOOD, {"watch.yml": ("check",)})
        self.assertEqual({k for k, v in found.items() if v}, {"expected", "pinned", "top-level"})

    def test_no_job_examined_passes_while_none_is_expected(self):
        found = self.problems("name: x\npermissions:\n  contents: read\n", {})
        self.assertEqual({k: v for k, v in found.items() if v}, {})


# A build.yml that passes the build checks, and changes that each break one rule.
GUARD_STEP = """\
      - run: |
          test -z "$(find out -mindepth 1 ! -type f ! -type d)"
          test -z "$(find out -mindepth 1 ! -user "$(id -u)")"
"""
SET_UPLOAD = f"""\
      - uses: actions/upload-artifact@{SHA} # v7.0.2
        with:
          name: set-157
          path: out/*.pkg.tar.zst
          retention-days: 90
"""
RUN_STEP = """\
      - env:
          KIND: ${{ inputs.kind }}
        run: |
          # Nothing of the runner's environment, such as GITHUB_TOKEN, crosses.
          podman run --rm -v "$PWD:/repo:ro" -v "$PWD/out:/out" img \\
            bash /repo/bin/build-set.sh --kind "$KIND" --out /out
"""
DEBUG_UPLOAD = f"""\
      - uses: actions/upload-artifact@{SHA} # v7.0.2
        with:
          name: debug-157
          path: out/debug/
          retention-days: 14
"""
# The summary step runs after a failure too; the guard's rules are for uploads and attestations.
SUMMARY_STEP = """\
      - if: ${{ !cancelled() }}
        run: echo summary
"""
ATTEST_STEP = f"""\
      - uses: {ATTEST} # v4.2.2
        with:
          subject-path: set/*.pkg.tar.zst
"""
GOOD_BUILD = f"""\
name: build
run-name: >-
  ${{{{ inputs.kind }}}} ${{{{ inputs.target }}}} ${{{{ inputs.signing }}}}
  kwin ${{{{ inputs.kwin_tag || '-' }}}} pf ${{{{ inputs.pf_tag || '-' }}}}
  recipes ${{{{ inputs.recipes_commit || 'default' }}}} live ${{{{ inputs.live_set || '-' }}}}
  expect ${{{{ inputs.expect || '-' }}}}
on: workflow_dispatch
permissions:
  contents: read
jobs:
  build:
    runs-on: ubuntu-24.04
    permissions:
      contents: read
    outputs:
      set: ${{{{ steps.set.outputs.r }}}}
    steps:
      - id: set
        run: |
          r=$((GITHUB_RUN_NUMBER + 100))
          [[ $r =~ ^[0-9]+$ ]]
          echo "r=$r" >>"$GITHUB_OUTPUT"
      - uses: actions/checkout@{SHA} # v7.0.1
        with:
          persist-credentials: false
      - uses: actions/checkout@{SHA} # v7.0.1
        with:
          repository: archledger/kwin
          path: kwin
          persist-credentials: false
      - run: |
          podman build --from "$(cat image.ref)" -t img \\
            -f kwin/.github/ci/Containerfile.arch kwin/.github/ci
{RUN_STEP}{GUARD_STEP}{SET_UPLOAD}{DEBUG_UPLOAD}{SUMMARY_STEP}  attest:
    needs: build
    runs-on: ubuntu-24.04
    permissions:
      contents: read
      id-token: write
      attestations: write
    steps:
{SET_NUMBER_STEP}{SET_DOWNLOAD}{ATTEST_GUARD}{ATTEST_STEP}"""
BUILD_CHECKS = {
    "image": check_build_image,
    "env": check_build_container_env,
    "mounts": check_build_mounts,
    "guard": check_out_guard,
    "attestation": check_build_attestation,
    "artifact": check_set_artifact,
    "credentials": check_checkout_credentials,
    "run-name": check_run_name,
}
RUN_LINE = '  podman run --rm -v "$PWD:/repo:ro"'
OUT_MOUNT = '-v "$PWD/out:/out" img'
OWNER_LINE = '          test -z "$(find out -mindepth 1 ! -user "$(id -u)")"\n'
# (what changes, text replaced, replacement, the build checks that must now fail)
BUILD_BREAKS = [
    ("an unpinned base", '--from "$(cat image.ref)" ', "", {"image"}),
    ("another base", '"$(cat image.ref)"', "docker.io/library/archlinux:latest", {"image"}),
    ("a second, unpinned podman build", RUN_STEP,
     "      - run: podman build -t other kwin/.github/ci\n" + RUN_STEP, {"image"}),
    ("no podman build", "podman build --from", "buildah bud --from", {"image"}),
    ("--env-host", RUN_LINE, "  podman run --env-host --rm -v \"$PWD:/repo:ro\"", {"env"}),
    ("--env-file", RUN_LINE, "  podman run --env-file=/tmp/e --rm -v \"$PWD:/repo:ro\"",
     {"env"}),
    ("-e ACTIONS_ID_TOKEN_REQUEST_TOKEN", RUN_LINE,
     "  podman run -e ACTIONS_ID_TOKEN_REQUEST_TOKEN --rm -v \"$PWD:/repo:ro\"", {"env"}),
    ("--env=GITHUB_TOKEN=…", RUN_LINE,
     "  podman run --env=GITHUB_TOKEN=\"$T\" --rm -v \"$PWD:/repo:ro\"", {"env"}),
    ("--env ACTIONS_RUNTIME_TOKEN on a continuation line", OUT_MOUNT,
     '-v "$PWD/out:/out" \\\n            --env \'ACTIONS_RUNTIME_TOKEN\' img', {"env"}),
    ("a wildcard", RUN_LINE, "  podman run -e 'ACT*' --rm -v \"$PWD:/repo:ro\"", {"env"}),
    ("a computed name", RUN_LINE, "  podman run -e \"$NAME\" --rm -v \"$PWD:/repo:ro\"", {"env"}),
    ("no podman run", "podman run --rm", "docker run --rm", {"env", "guard"}),
    # Mounts: the workspace read-only, out/ writable, nothing else.
    ("the workspace writable", '"$PWD:/repo:ro"', '"$PWD:/repo:rw"', {"mounts"}),
    ("the workspace without options", '"$PWD:/repo:ro"', '"$PWD:/repo"', {"mounts"}),
    ("another host directory, read-only", OUT_MOUNT,
     '-v "$PWD/out:/out" -v "$HOME:/home:ro" img', {"mounts"}),
    ("the runner's temporary directory", OUT_MOUNT,
     '-v "$PWD/out:/out" --volume="$RUNNER_TEMP:/tmp" img', {"mounts"}),
    ("a --mount", OUT_MOUNT, '-v "$PWD/out:/out" --mount type=bind,src=/,dst=/host img',
     {"mounts"}),
    ("no out/ mount", OUT_MOUNT, "img", {"mounts"}),
    # An upload or the attestation must not run after a failure, and the guards must not be
    # skipped or let fail (item 2 of fix round 2). The summary step's !cancelled() is fine.
    *[(f"the set upload with if: {cond}", SET_UPLOAD,
       SET_UPLOAD.replace("        with:\n", f"        if: {cond}\n        with:\n", 1), {"guard"})
      for cond in ("always()", "failure()", "${{ !cancelled() }}", "cancelled()",
                   "success() || failure()")],
    ("the debug upload with if: failure()", DEBUG_UPLOAD,
     DEBUG_UPLOAD.replace("        with:\n", "        if: failure()\n        with:\n", 1),
     {"guard"}),
    ("the attestation with if: always()", ATTEST_STEP,
     ATTEST_STEP.replace("        with:\n", "        if: ${{ always() }}\n        with:\n", 1),
     {"guard"}),
    ("the attest job with if: always()", "  attest:\n    needs: build\n",
     "  attest:\n    if: always()\n    needs: build\n", {"guard"}),
    ("continue-on-error on the guard", GUARD_STEP,
     GUARD_STEP.replace("      - run: |\n", "      - continue-on-error: true\n        run: |\n", 1),
     {"guard"}),
    ("continue-on-error from an expression on the guard", GUARD_STEP,
     GUARD_STEP.replace("      - run: |\n", "      - continue-on-error: ${{ inputs.kind == 'x' }}"
                        "\n        run: |\n", 1),
     {"guard"}),
    ("continue-on-error on the attest job's re-check", ATTEST_GUARD,
     ATTEST_GUARD.replace("      - run: |\n", "      - continue-on-error: true\n        run: |\n",
                          1), {"guard"}),
    ("an if: that can skip the guard", GUARD_STEP,
     GUARD_STEP.replace("      - run: |\n", "      - if: inputs.kind == 'x'\n        run: |\n", 1),
     {"guard"}),
    ("if: success() on the set upload", SET_UPLOAD,
     SET_UPLOAD.replace("        with:\n", "        if: success()\n        with:\n", 1), set()),
    ("continue-on-error: false on the guard", GUARD_STEP,
     GUARD_STEP.replace("      - run: |\n", "      - continue-on-error: false\n        run: |\n",
                        1), set()),
    # No privilege beyond podman's defaults for the container (item 3); its own network is fine.
    *[(f"podman run {option}", OUT_MOUNT, f'-v "$PWD/out:/out" {option} img', {"mounts"})
      for option in ("--privileged", "--privileged=true", "--cap-add=SYS_ADMIN",
                     "--cap-add SYS_ADMIN", "--security-opt label=disable",
                     "--security-opt=seccomp=unconfined", "--userns=host", "--userns host",
                     "--pid=host", "--network=host", "--net=host", "--network host",
                     "--ipc=host", "--device /dev/fuse", "--device=/dev/kvm", "--uts=host",
                     "--cgroupns=host", "--pid=ns:/proc/1/ns/pid",
                     "--network=container:other")],
    ("podman run with its own network named", OUT_MOUNT,
     '-v "$PWD/out:/out" --network=slirp4netns img', set()),
    ("podman run with keep-id, still its own user namespace", OUT_MOUNT,
     '-v "$PWD/out:/out" --userns=keep-id img', set()),
    # The guard on out/ (Critical 1) and on the download.
    ("no guard", GUARD_STEP, "", {"guard"}),
    ("the guard after an upload", GUARD_STEP + SET_UPLOAD, SET_UPLOAD + GUARD_STEP, {"guard"}),
    ("the guard before podman run", RUN_STEP + GUARD_STEP, GUARD_STEP + RUN_STEP, {"guard"}),
    ("the guard without its owner test", OWNER_LINE, "", {"guard"}),
    ("the guard on another directory", '"$(find out -mindepth 1 ! -type f ! -type d)"',
     '"$(find out/debug -mindepth 1 ! -type f ! -type d)"', {"guard"}),
    ("no guard on the download", ATTEST_GUARD, "", {"guard"}),
    ("the download's guard after the attestation", ATTEST_GUARD + ATTEST_STEP,
     ATTEST_STEP + ATTEST_GUARD, {"guard"}),
    # The attestation, in the attest job, of the set it downloaded from this run.
    ("no attestation", ATTEST_STEP, "", {"attestation"}),
    ("a second attestation, in the build job", "          retention-days: 14\n",
     "          retention-days: 14\n" + ATTEST_STEP, {"attestation"}),
    ("the debug packages attested", "subject-path: set/*.pkg.tar.zst",
     "subject-path: set/**/*.pkg.tar.zst", {"attestation"}),
    ("the attestation not of the download", "subject-path: set/*.pkg.tar.zst",
     "subject-path: out/*.pkg.tar.zst", {"attestation"}),
    ("a download from another run", "          path: set\n",
     "          path: set\n          run-id: 1\n", {"attestation"}),
    ("the set number unchecked", "          [[ $r =~ ^[0-9]+$ ]]\n", "", {"attestation"}),
    ("the set's artifact ID not the build's output", "${{ needs.build.outputs.artifact-id }}",
     "157", {"attestation"}),
    ("the download by name", "artifact-ids: ${{ needs.build.outputs.artifact-id }}",
     "name: set-${{ needs.build.outputs.set }}", {"attestation"}),
    ("the digest check only warns", "digest-mismatch: error", "digest-mismatch: warn",
     {"attestation"}),
    # The artifact, the checkouts and the run's name.
    ("the set kept 30 days", "retention-days: 90", "retention-days: 30", {"artifact"}),
    ("no set artifact", "name: set-157", "name: packages-157", {"artifact"}),
    ("a second set upload", SET_UPLOAD, SET_UPLOAD * 2, {"artifact"}),
    ("replace a previous upload", SET_UPLOAD, SET_UPLOAD + "          overwrite: true\n",
     {"artifact"}),
    ("delete the first upload to retry", SET_UPLOAD,
     "      - run: gh api -X DELETE repos/example/arch/actions/artifacts/123\n" + SET_UPLOAD,
     {"artifact"}),
    ("a checkout keeping its credentials",
     f"      - uses: actions/checkout@{SHA} # v7.0.1\n        with:\n"
     "          persist-credentials: false\n", f"      - uses: actions/checkout@{SHA} # v7.0.1\n",
     {"credentials"}),
    ("persist-credentials: true", "          path: kwin\n          persist-credentials: false\n",
     "          path: kwin\n          persist-credentials: true\n", {"credentials"}),
    ("recipes without its default", "inputs.recipes_commit || 'default'",
     "inputs.recipes_commit", {"run-name"}),
    ("expect without its default", "inputs.expect || '-'", "inputs.expect", {"run-name"}),
    ("no signing in the run's name", " ${{ inputs.signing }}", "", {"run-name"}),
    ("kwin_tag without its default", "inputs.kwin_tag || '-'", "inputs.kwin_tag", {"run-name"}),
    ("pf_tag without its default", "inputs.pf_tag || '-'", "inputs.pf_tag", {"run-name"}),
    ("no pf_tag in the run's name", " pf ${{ inputs.pf_tag || '-' }}", "", {"run-name"}),
    ("live_set without its default", "inputs.live_set || '-'", "inputs.live_set",
     {"run-name"}),
    ("the build job renamed", "  build:\n", "  compile:\n",
     {"image", "env", "mounts", "guard", "attestation", "artifact"}),
    ("the attest job renamed", "  attest:\n", "  verify:\n", {"guard", "attestation"}),
]


class BuildCheckSelfTest(unittest.TestCase):
    def problems(self, text: str) -> dict[str, list[str]]:
        workflows = [parse(BUILD_WORKFLOW, text)]
        return {name: check(workflows)[1] for name, check in BUILD_CHECKS.items()}

    def test_good_build_passes_every_check(self):
        self.assertEqual({k: v for k, v in self.problems(GOOD_BUILD).items() if v}, {})

    def test_each_break_fails_its_checks(self):
        for what, old, new, failing in BUILD_BREAKS:
            with self.subTest(what):
                self.assertEqual(GOOD_BUILD.count(old), 1, old)
                found = self.problems(GOOD_BUILD.replace(old, new))
                self.assertEqual({k for k, v in found.items() if v}, failing, found)

    def test_the_good_build_passes_the_job_checks_too(self):
        workflows = [parse(BUILD_WORKFLOW, GOOD_BUILD)]
        for name, check in CHECKS.items():
            with self.subTest(name):
                self.assertEqual(check(workflows, {"build.yml": ("build", "attest")})[1], [])


if __name__ == "__main__":
    unittest.main()
