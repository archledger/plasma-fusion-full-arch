# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The owner's signed tag on the tested commit.

verify_tag fetches one tag (its tag object and commit, no tree) into a new bare repository and
checks it with git and gpg alone: it never checks out or runs anything from the repository, and
git may fetch nothing more on its own (GIT_NO_LAZY_FETCH). The tag must be annotated, carry its
own name, point at the tested commit, and `git verify-tag --raw` must report VALIDSIG with the
given primary fingerprint. gpg uses only the keyring given, imported into a new temporary
GNUPGHOME; the caller's GNUPGHOME, ~/.gnupg and git configuration are never read.
"""

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

# The owner's release key (keys/release-signing-key.asc, keys/never-sign.fpr).
RELEASE_FPR = "F35053398E3C80FE20891B82C10B8492BD7F30C6"

_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_FPR = re.compile(r"[0-9A-F]{40}")
# Only these transports, and git's own protocol policy allows nothing else (no ext::, no ssh).
_URL = re.compile(r"(?:https|file)://[^\s]+")
FETCH_TIMEOUT = 600


@dataclass(frozen=True)
class TagCheck:
    ok: bool
    reason: str


def is_tag_name(text: str) -> bool:
    """A tag name that git takes as one and that cannot be read as an option."""
    return bool(_TAG.fullmatch(text)) and ".." not in text and not text.endswith((".lock", "."))


def _env(tmp: Path, gnupg: Path) -> dict[str, str]:
    """os.environ with git's and gpg's overrides removed, and their homes in tmp."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "GNUPGHOME"}
    env.update(HOME=str(tmp), GNUPGHOME=str(gnupg), GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
               LC_ALL="C")
    return env


def _kill_daemons(env: dict[str, str]) -> None:
    """Stop the gpg-agent or keyboxd a temporary GNUPGHOME may have started."""
    subprocess.run(["gpgconf", "--kill", "all"], env=env, capture_output=True)


def primary_fingerprints(keyring: Path) -> list[str]:
    """The primary key fingerprints in a key file, read into a temporary GNUPGHOME."""
    with tempfile.TemporaryDirectory(prefix="keyring-") as tmp:
        gnupg = Path(tmp, "gnupg")
        gnupg.mkdir(mode=0o700)
        env = _env(Path(tmp), gnupg)
        try:
            r = subprocess.run(["gpg", "--batch", "--with-colons", "--import-options",
                                "show-only", "--import", str(keyring)],
                               env=env, capture_output=True, text=True)
        finally:
            _kill_daemons(env)
    if r.returncode != 0:
        raise ValueError(f"{keyring}: not a key file ({r.stderr.strip()})")
    fprs, primary = [], False
    for line in r.stdout.splitlines():
        record = line.split(":")
        if record[0] in ("pub", "sec"):
            primary = True
        elif record[0] == "fpr" and primary:
            fprs.append(record[9])
            primary = False
        elif record[0] in ("sub", "ssb"):
            primary = False
    return fprs


def verify_tag(repo_url: str, tag: str, commit: str, keyring: Path, fpr: str) -> TagCheck:
    """Whether tag, fetched from repo_url, is annotated, on commit, and signed by fpr."""
    if not _URL.fullmatch(repo_url):
        return TagCheck(False, f"{repo_url!r} is not an https:// or file:// repository URL")
    if not is_tag_name(tag):
        return TagCheck(False, f"{tag!r} is not a tag name")
    if not _COMMIT.fullmatch(commit):
        return TagCheck(False, f"{commit!r} is not a full commit (40 lowercase hex)")
    if not _FPR.fullmatch(fpr):
        return TagCheck(False, f"{fpr!r} is not a fingerprint (40 uppercase hex)")
    with tempfile.TemporaryDirectory(prefix="verify-tag-") as tmp:
        gnupg = Path(tmp, "gnupg")
        gnupg.mkdir(mode=0o700)
        env = _env(Path(tmp), gnupg)
        try:
            return _verify(Path(tmp, "repo.git"), repo_url, tag, commit, keyring, fpr, env)
        finally:
            _kill_daemons(env)


def _verify(repo: Path, url: str, tag: str, commit: str, keyring: Path, fpr: str,
            env: dict[str, str]) -> TagCheck:
    ref = f"refs/tags/{tag}"

    def git(*args: str, timeout: int | None = None) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
             "-c", "protocol.file.allow=always", "-c", "core.hooksPath=/dev/null",
             "-c", "gpg.format=openpgp", "-c", "gpg.program=gpg", "-C", str(repo), *args],
            env=env, capture_output=True, text=True, timeout=timeout)

    r = subprocess.run(["gpg", "--batch", "--quiet", "--import", str(keyring)],
                       env=env, capture_output=True, text=True)
    if r.returncode != 0:
        return TagCheck(False, f"cannot import the keyring {keyring}: {r.stderr.strip()}")
    subprocess.run(["git", "init", "-q", "--bare", "--template=", str(repo)], env=env,
                   capture_output=True, text=True, check=True)
    try:
        # The tag object and its commit, without the commit's tree (a server that cannot
        # filter sends the tree too).
        r = git("fetch", "-q", "--no-tags", "--depth=1", "--filter=tree:0", url, f"+{ref}:{ref}",
                timeout=FETCH_TIMEOUT)
    except subprocess.TimeoutExpired:
        return TagCheck(False, f"fetching tag {tag} from {url} took over {FETCH_TIMEOUT} s")
    if r.returncode != 0:
        if "couldn't find remote ref" in r.stderr:
            return TagCheck(False, f"tag {tag} not found at {url}")
        return TagCheck(False, f"cannot fetch tag {tag} from {url}: {r.stderr.strip()}")

    if git("cat-file", "-t", ref).stdout.strip() != "tag":
        return TagCheck(False, f"tag {tag} is not annotated: a lightweight tag has no signature")
    header = git("cat-file", "tag", ref).stdout.split("\n\n", 1)[0]
    fields = dict(line.split(" ", 1) for line in header.splitlines() if " " in line)
    if fields.get("tag") != tag:
        return TagCheck(False, f"tag {tag} is the tag object of {fields.get('tag')!r}")
    if fields.get("type") != "commit" or fields.get("object") != commit:
        return TagCheck(False, f"tag {tag} points at {fields.get('object')}, not the tested "
                        f"commit {commit}")

    r = git("verify-tag", "--raw", ref)
    signers = [line.split()[-1] for line in r.stderr.splitlines()
               if line.startswith("[GNUPG:] VALIDSIG ")]
    if r.returncode != 0 or not signers or any(s != fpr for s in signers):
        signed = f" (signed by {', '.join(signers)})" if signers else ""
        return TagCheck(False, f"tag {tag} is not signed by {fpr}{signed}")
    return TagCheck(True, f"tag {tag} is on {commit} and signed by {fpr}")
