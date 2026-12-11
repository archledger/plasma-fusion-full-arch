# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The owner's signed tag on the tested commit.

verify_tag fetches one tag (its tag object and commit, no tree) into a new bare repository and
checks it with git and gpg alone: it never checks out or runs anything from the repository, and
git may fetch nothing more on its own (GIT_NO_LAZY_FETCH). The tag must be annotated, carry its
own name, point at the tested commit, and `git verify-tag --raw` must report VALIDSIG with the
given primary fingerprint. gpg uses only the keyring given, imported into a new temporary
GNUPGHOME; the caller's GNUPGHOME, ~/.gnupg and git configuration are never read.

Every git and gpg call has a time limit. Whatever goes wrong (a missing program, a failed call, a
time limit) is a TagCheck that is not ok, with the reason, never an exception.
"""

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass
from pathlib import Path

# The owner's release key (keys/release-signing-key.asc, keys/never-sign.fpr).
RELEASE_FPR = "F35053398E3C80FE20891B82C10B8492BD7F30C6"
# The seconds any one git or gpg call may take.
TIMEOUT = 300

_TAG = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*")
_COMMIT = re.compile(r"[0-9a-f]{40}")
_FPR = re.compile(r"[0-9A-F]{40}")
_URL = re.compile(r"(https|file)://\S+")
_HEADERS = ("object", "type", "tag")


@dataclass(frozen=True)
class TagCheck:
    ok: bool
    reason: str


def is_tag_name(text: str) -> bool:
    """A tag name that git takes as one and that cannot be read as an option."""
    return bool(_TAG.fullmatch(text)) and ".." not in text and not text.endswith((".lock", "."))


def tag_header(text: str) -> dict[str, str]:
    """The object, type and tag headers of a tag object as `git cat-file tag` prints it.

    Each must appear exactly once: a repeated one is refused rather than read first or last.
    The message after the first blank line is not read.
    """
    found: dict[str, str] = {}
    for line in text.split("\n\n", 1)[0].split("\n"):
        key, _, value = line.partition(" ")
        if key in _HEADERS:
            if key in found:
                raise ValueError(f"the {key} header more than once")
            found[key] = value
    for key in _HEADERS:
        if key not in found:
            raise ValueError(f"no {key} header")
    return found


def _env(tmp: Path, gnupg: Path) -> dict[str, str]:
    """os.environ with git's and gpg's overrides removed, and their homes in tmp.

    No password helper can run: git asks GIT_ASKPASS first and, only when it is unset,
    core.askPass and then SSH_ASKPASS, and runs a helper only when the value is not empty
    (git 2.56.1 prompt.c, git_prompt; gitcredentials(7), "Requesting credentials"). So
    GIT_ASKPASS is set empty, and SSH_ASKPASS is dropped as well.
    """
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("GIT_") and k not in ("GNUPGHOME", "SSH_ASKPASS")}
    env.update(HOME=str(tmp), GNUPGHOME=str(gnupg), GIT_CONFIG_GLOBAL=os.devnull,
               GIT_CONFIG_NOSYSTEM="1", GIT_TERMINAL_PROMPT="0", GIT_ASKPASS="",
               GIT_NO_LAZY_FETCH="1", LC_ALL="C")
    return env


def _run(args: list[str], env: dict[str, str], timeout: float) -> subprocess.CompletedProcess:
    return subprocess.run(args, env=env, capture_output=True, encoding="utf-8",
                          errors="replace", timeout=timeout)


def _kill_daemons(env: dict[str, str]) -> None:
    """Stop the gpg-agent or keyboxd a temporary GNUPGHOME may have started."""
    try:
        _run(["gpgconf", "--kill", "all"], env, 30)
    except (OSError, subprocess.SubprocessError):
        pass  # nothing to stop them with: the directory is removed all the same


def primary_fingerprints(keyring: Path, *, timeout: float = TIMEOUT) -> list[str]:
    """The primary key fingerprints in a key file, read into a temporary GNUPGHOME.

    ValueError when gpg cannot read it, cannot run, or does not finish in time.
    """
    try:
        with tempfile.TemporaryDirectory(prefix="keyring-") as tmp:
            gnupg = Path(tmp, "gnupg")
            gnupg.mkdir(mode=0o700)
            env = _env(Path(tmp), gnupg)
            try:
                r = _run(["gpg", "--batch", "--with-colons", "--import-options", "show-only",
                          "--import", str(keyring)], env, timeout)
            finally:
                _kill_daemons(env)
    except subprocess.TimeoutExpired:
        raise ValueError(f"{keyring}: gpg did not finish within {timeout:g} s") from None
    except (OSError, subprocess.SubprocessError) as e:
        raise ValueError(f"{keyring}: cannot run gpg ({e})") from None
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


def verify_tag(repo_url: str, tag: str, commit: str, keyring: Path, fpr: str, *,
               allow_file: bool = False, timeout: float = TIMEOUT) -> TagCheck:
    """Whether tag, fetched from repo_url, is annotated, on commit, and signed by fpr.

    repo_url is an https:// URL, or with allow_file (the tests' local repositories) also a
    file:// one. timeout bounds each git and gpg call, in seconds.
    """
    schemes = ("https", "file") if allow_file else ("https",)
    m = _URL.fullmatch(repo_url)
    if not m or m.group(1) not in schemes:
        names = " or ".join(f"{s}://" for s in schemes)
        return TagCheck(False, f"{repo_url!r} is not an {names} repository URL")
    if not is_tag_name(tag):
        return TagCheck(False, f"{tag!r} is not a tag name")
    if not _COMMIT.fullmatch(commit):
        return TagCheck(False, f"{commit!r} is not a full commit (40 lowercase hex)")
    if not _FPR.fullmatch(fpr):
        return TagCheck(False, f"{fpr!r} is not a fingerprint (40 uppercase hex)")
    try:
        with tempfile.TemporaryDirectory(prefix="verify-tag-") as tmp:
            gnupg = Path(tmp, "gnupg")
            gnupg.mkdir(mode=0o700)
            env = _env(Path(tmp), gnupg)
            try:
                return _verify(Path(tmp, "repo.git"), repo_url, tag, commit, keyring, fpr, env,
                               allow_file, timeout)
            finally:
                _kill_daemons(env)
    except subprocess.TimeoutExpired as e:
        return TagCheck(False, f"checking tag {tag}: {e.cmd[0]} did not finish within "
                        f"{timeout:g} s")
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        return TagCheck(False, f"cannot check tag {tag}: {e}")


def _verify(repo: Path, url: str, tag: str, commit: str, keyring: Path, fpr: str,
            env: dict[str, str], allow_file: bool, timeout: float) -> TagCheck:
    ref = f"refs/tags/{tag}"
    file_allow = "always" if allow_file else "never"

    def git(*args: str) -> subprocess.CompletedProcess:
        return _run(["git", "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",
                     "-c", f"protocol.file.allow={file_allow}", "-c", "core.hooksPath=/dev/null",
                     "-c", "gpg.format=openpgp", "-c", "gpg.program=gpg", "-C", str(repo),
                     *args], env, timeout)

    r = _run(["gpg", "--batch", "--quiet", "--import", str(keyring)], env, timeout)
    if r.returncode != 0:
        return TagCheck(False, f"cannot import the keyring {keyring}: {r.stderr.strip()}")
    r = _run(["git", "init", "-q", "--bare", "--template=", str(repo)], env, timeout)
    if r.returncode != 0:
        return TagCheck(False, f"git init failed (exit {r.returncode}): {r.stderr.strip()}")
    # The tag object and its commit, without the commit's tree (a server that cannot filter
    # sends the tree too), each object checked as it arrives.
    r = git("-c", "fetch.fsckObjects=true", "fetch", "-q", "--no-tags", "--depth=1",
            "--filter=tree:0", url, f"+{ref}:{ref}")
    if r.returncode != 0:
        if "couldn't find remote ref" in r.stderr:
            return TagCheck(False, f"tag {tag} not found at {url}")
        return TagCheck(False, f"cannot fetch tag {tag} from {url}: {r.stderr.strip()}")

    if git("cat-file", "-t", ref).stdout.strip() != "tag":
        return TagCheck(False, f"tag {tag} is not annotated: a lightweight tag has no signature")
    try:
        fields = tag_header(git("cat-file", "tag", ref).stdout)
    except ValueError as e:
        return TagCheck(False, f"tag {tag} is malformed: {e}")
    if fields["tag"] != tag:
        return TagCheck(False, f"tag {tag} is the tag object of {fields['tag']!r}")
    if fields["type"] != "commit" or fields["object"] != commit:
        return TagCheck(False, f"tag {tag} points at {fields['object']}, not the tested "
                        f"commit {commit}")

    r = git("verify-tag", "--raw", ref)
    # VALIDSIG <signing key> … <primary key>: the last field is the primary key's fingerprint.
    signers = [line.split()[-1] for line in r.stderr.splitlines()
               if line.startswith("[GNUPG:] VALIDSIG ")]
    if r.returncode != 0 or not signers or any(s != fpr for s in signers):
        signed = f" (signed by {', '.join(signers)})" if signers else ""
        return TagCheck(False, f"tag {tag} is not signed by {fpr}{signed}")
    return TagCheck(True, f"tag {tag} is on {commit} and signed by {fpr}")
