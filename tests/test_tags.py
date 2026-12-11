# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The owner's signed tag on the tested commit: arch_repo.tags.verify_tag and bin/verify-tag.py.

Run from the top directory: python -m unittest discover -s tests -v (needs git and gpg).

Every gpg call here uses a new temporary GNUPGHOME holding throwaway keys made for the run:
"owner", "other", and "subkey owner", whose primary key only certifies and whose subkey signs.
Never the user's keyring, and never the real release key's secret part. The real key file's
public half is read only by the command-line tests, into temporary homes. The local repository is
reached through file:// URLs, which verify_tag takes only with allow_file=True.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from arch_repo import tags
from arch_repo.tags import RELEASE_FPR, primary_fingerprints, verify_tag

ROOT = Path(__file__).resolve().parents[1]
RELEASE_KEY = ROOT / "keys" / "release-signing-key.asc"
# Nothing listens on the discard port: a fetch from it fails at once, without the network.
UNREACHABLE = "https://127.0.0.1:9/archledger/kwin.git"


def clean_env(**extra: str) -> dict[str, str]:
    """os.environ without git's or gpg's overrides, the user's configuration shut out."""
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_") and k != "GNUPGHOME"}
    env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1", **extra)
    return env


def run(args: list[str], env: dict[str, str], **kwargs) -> str:
    r = subprocess.run(args, env=env, capture_output=True, text=True, **kwargs)
    if r.returncode != 0:
        raise AssertionError(f"{args} exited {r.returncode}: {r.stderr}")
    return r.stdout


def fingerprints(email: str, env: dict[str, str]) -> tuple[str, list[str]]:
    """The primary key's fingerprint and its subkeys' for the key with this email."""
    out = run(["gpg", "--batch", "--with-colons", "--list-keys", f"<{email}>"], env)
    primary, subkeys, record = None, [], ""
    for line in out.splitlines():
        fields = line.split(":")
        if fields[0] in ("pub", "sub"):
            record = fields[0]
        elif fields[0] == "fpr" and record == "pub":
            primary, record = fields[9], ""
        elif fields[0] == "fpr" and record == "sub":
            subkeys.append(fields[9])
            record = ""
    return primary, subkeys


class TagFixture(unittest.TestCase):
    """Throwaway keys and a local repository with its tags; no tests of its own."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = Path(tempfile.mkdtemp(prefix="test-tags-"))
        home = cls.tmp / "home"
        home.mkdir()
        cls.gnupg = cls.tmp / "gnupg"
        cls.gnupg.mkdir(mode=0o700)
        cls.env = clean_env(
            HOME=str(home), GNUPGHOME=str(cls.gnupg), GIT_AUTHOR_NAME="Test",
            GIT_AUTHOR_EMAIL="test@example.invalid", GIT_COMMITTER_NAME="Test",
            GIT_COMMITTER_EMAIL="test@example.invalid")

        def make_key(email: str, usage: str) -> str:
            uid = f"{email.split('@')[0]} (throwaway test key) <{email}>"
            run(["gpg", "--batch", "--passphrase", "", "--quick-gen-key", uid, "ed25519", usage,
                 "never"], cls.env)
            return fingerprints(email, cls.env)[0]

        def export(name: str, *fprs: str) -> Path:
            path = cls.tmp / name
            path.write_text(run(["gpg", "--batch", "--armor", "--export", *fprs], cls.env))
            return path

        cls.owner_fpr = make_key("owner@example.invalid", "sign")
        cls.other_fpr = make_key("other@example.invalid", "sign")
        # A primary key that only certifies, with a subkey that signs.
        cls.sub_owner_fpr = make_key("subkey-owner@example.invalid", "cert")
        run(["gpg", "--batch", "--passphrase", "", "--quick-add-key", cls.sub_owner_fpr,
             "ed25519", "sign", "never"], cls.env)
        [cls.subkey_fpr] = fingerprints("subkey-owner@example.invalid", cls.env)[1]
        cls.owner_asc = export("owner.asc", cls.owner_fpr)
        cls.both_asc = export("both.asc", cls.owner_fpr, cls.other_fpr)
        cls.sub_owner_asc = export("subkey-owner.asc", cls.sub_owner_fpr)

        repo = cls.tmp / "repo"
        git = ["git", "-c", "gpg.format=openpgp", "-c", "gpg.program=gpg", "-C", str(repo)]
        run(["git", "init", "-q", "-b", "main", str(repo)], cls.env)
        # Serve partial fetches as GitHub does, so verify_tag's tree-less fetch is the one tested.
        run(git + ["config", "uploadpack.allowFilter", "true"], cls.env)
        (repo / "README").write_text("a tree verify_tag does not fetch\n")
        run(git + ["add", "README"], cls.env)
        run(git + ["commit", "-q", "-m", "tested"], cls.env)
        cls.tested = run(git + ["rev-parse", "HEAD"], cls.env).strip()
        run(git + ["commit", "-q", "--allow-empty", "-m", "later"], cls.env)
        cls.later = run(git + ["rev-parse", "HEAD"], cls.env).strip()

        def tag(name: str, commit: str, key: str | None = None, annotated: bool = True):
            how = ["-s", "-m", name] if key else ["-a", "-m", name] if annotated else []
            signer = ["-c", f"user.signingkey={key}"] if key else []
            run(git[:-2] + signer + ["-C", str(repo), "tag"] + how + [name, commit], cls.env)

        tag("v6.8.4-pf1", cls.tested, cls.owner_fpr)
        tag("other-key", cls.tested, cls.other_fpr)
        tag("other-commit", cls.later, cls.owner_fpr)
        tag("lightweight", cls.tested, annotated=False)
        tag("unsigned", cls.tested)
        tag("subkey-signed", cls.tested, cls.subkey_fpr + "!")  # ! makes gpg use that subkey
        # The owner's tag object, also under another tag name.
        target = run(git + ["rev-parse", "refs/tags/v6.8.4-pf1"], cls.env).strip()
        run(git + ["update-ref", "refs/tags/renamed", target], cls.env)
        cls.url = repo.as_uri()

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["gpgconf", "--kill", "all"], env=cls.env, capture_output=True)
        shutil.rmtree(cls.tmp)

    def stub_path(self, **scripts: str) -> str:
        """PATH with a first directory holding the given /bin/sh stubs, by program name."""
        stubs = Path(tempfile.mkdtemp(dir=self.tmp))
        for name, body in scripts.items():
            (stubs / name).write_text(f"#!/bin/sh\n{body}\n")
            (stubs / name).chmod(0o755)
        return f"{stubs}{os.pathsep}{os.environ['PATH']}"


class TagTest(TagFixture):
    def check(self, tag: str, commit: str | None = None, keyring: Path | None = None,
              fpr: str | None = None, **kwargs):
        return verify_tag(self.url, tag, commit or self.tested, keyring or self.owner_asc,
                          fpr or self.owner_fpr, allow_file=True, **kwargs)

    def test_good_owner_tag(self):
        c = self.check("v6.8.4-pf1")
        self.assertTrue(c.ok, c.reason)
        self.assertIn(self.owner_fpr, c.reason)

    def test_tag_signed_by_other_key_fails(self):
        # With only the owner's key, and with the other key known too.
        for keyring in (self.owner_asc, self.both_asc):
            with self.subTest(keyring=keyring.name):
                c = self.check("other-key", keyring=keyring)
                self.assertFalse(c.ok)
                self.assertIn(f"not signed by {self.owner_fpr}", c.reason)

    def test_tag_signed_by_a_signing_subkey(self):
        # VALIDSIG names the subkey first and the primary key last; the primary key is the one.
        c = self.check("subkey-signed", keyring=self.sub_owner_asc, fpr=self.sub_owner_fpr)
        self.assertTrue(c.ok, c.reason)
        c = self.check("subkey-signed", keyring=self.sub_owner_asc, fpr=self.subkey_fpr)
        self.assertFalse(c.ok)
        self.assertIn(f"not signed by {self.subkey_fpr}", c.reason)

    def test_tag_on_other_commit_fails(self):
        c = self.check("other-commit")
        self.assertFalse(c.ok)
        self.assertIn(f"points at {self.later}, not the tested commit {self.tested}", c.reason)
        self.assertTrue(self.check("other-commit", commit=self.later).ok)

    def test_lightweight_tag_fails(self):
        c = self.check("lightweight")
        self.assertFalse(c.ok)
        self.assertIn("not annotated", c.reason)

    def test_unsigned_tag_fails(self):
        c = self.check("unsigned")
        self.assertFalse(c.ok)
        self.assertIn(f"not signed by {self.owner_fpr}", c.reason)

    def test_missing_tag_fails(self):
        c = self.check("v6.8.5-pf1")
        self.assertFalse(c.ok)
        self.assertIn("not found", c.reason)

    def test_signed_tag_under_another_name_fails(self):
        c = self.check("renamed")
        self.assertFalse(c.ok)
        self.assertIn("v6.8.4-pf1", c.reason)

    def test_file_urls_need_allow_file(self):
        c = verify_tag(self.url, "v6.8.4-pf1", self.tested, self.owner_asc, self.owner_fpr)
        self.assertFalse(c.ok)
        self.assertIn("not an https:// repository URL", c.reason)
        self.assertTrue(self.check("v6.8.4-pf1").ok)

    def test_only_the_given_keyring_is_used(self):
        # A caller whose own GNUPGHOME knows the other key: its tag must still fail, and the
        # caller's keyring must be left as it was.
        caller = self.tmp / "caller-gnupg"
        caller.mkdir(mode=0o700)
        env = dict(self.env, GNUPGHOME=str(caller))
        other_asc = run(["gpg", "--batch", "--armor", "--export", self.other_fpr], self.env)
        run(["gpg", "--batch", "--import"], env, input=other_asc)
        try:
            with mock.patch.dict(os.environ, {"GNUPGHOME": str(caller)}):
                c = self.check("other-key", fpr=self.other_fpr)
            self.assertFalse(c.ok)
            keys = run(["gpg", "--batch", "--with-colons", "--list-keys"], env)
            self.assertIn(self.other_fpr, keys)
            self.assertNotIn(self.owner_fpr, keys)
        finally:
            subprocess.run(["gpgconf", "--kill", "all"], env=env, capture_output=True)

    def test_git_gets_no_askpass_helper(self):
        # A stub git records the environment verify_tag gives it, then fails at git init.
        dump = Path(tempfile.mkdtemp(dir=self.tmp)) / "env"
        path = self.stub_path(git=f'env > "{dump}"\nexit 1')
        caller = {"PATH": path, "SSH_ASKPASS": "/usr/lib/ssh/askpass", "GIT_ASKPASS": "x"}
        with mock.patch.dict(os.environ, caller):
            c = self.check("v6.8.4-pf1")
        self.assertFalse(c.ok)
        self.assertIn("git init", c.reason)
        env = dict(line.split("=", 1) for line in dump.read_text().splitlines() if "=" in line)
        self.assertNotIn("SSH_ASKPASS", env)
        self.assertEqual(env.get("GIT_ASKPASS"), "")

    def test_missing_gpg_is_a_failed_check(self):
        with mock.patch.dict(os.environ, {"PATH": tempfile.mkdtemp(dir=self.tmp)}):
            c = self.check("v6.8.4-pf1")
        self.assertFalse(c.ok)
        self.assertIn("gpg", c.reason)

    def test_a_hanging_gpg_times_out(self):
        start = time.monotonic()
        with mock.patch.dict(os.environ, {"PATH": self.stub_path(gpg="exec sleep 60")}):
            c = self.check("v6.8.4-pf1", timeout=1)
        self.assertFalse(c.ok)
        self.assertIn("gpg did not finish within 1 s", c.reason)
        self.assertLess(time.monotonic() - start, 30)

    def test_refuses_arguments_it_cannot_pass_safely(self):
        for url in ("-uhttps://example.invalid/x", "ext::sh -c id", "ssh://example.invalid/x",
                    "/a/local/path", "http://example.invalid/x"):
            c = verify_tag(url, "v6.8.4-pf1", self.tested, self.owner_asc, self.owner_fpr,
                           allow_file=True)
            self.assertFalse(c.ok, url)
            self.assertIn("repository URL", c.reason)
        for tag in ("--upload-pack=id", "-v", "a..b", "refs/tags/v1", "v1.lock", ""):
            c = self.check(tag)
            self.assertFalse(c.ok, tag)
            self.assertIn("not a tag name", c.reason)
        c = self.check("v6.8.4-pf1", commit=self.tested[:12])
        self.assertIn("not a full commit", c.reason)
        for fpr in (self.owner_fpr.lower(), self.owner_fpr[:16]):
            c = self.check("v6.8.4-pf1", fpr=fpr)
            self.assertFalse(c.ok, fpr)
            self.assertIn("not a fingerprint", c.reason)

    def test_primary_fingerprints(self):
        self.assertEqual(primary_fingerprints(self.owner_asc), [self.owner_fpr])
        self.assertEqual(sorted(primary_fingerprints(self.both_asc)),
                         sorted([self.owner_fpr, self.other_fpr]))
        self.assertEqual(primary_fingerprints(self.sub_owner_asc), [self.sub_owner_fpr])


class TagHeaderTest(unittest.TestCase):
    """The headers of a tag object, as git cat-file tag prints it."""

    BODY = (f"object {'a' * 40}\ntype commit\ntag v6.8.4-pf1\n"
            "tagger Test <test@example.invalid> 1765000000 +0000\n\n"
            f"v6.8.4-pf1\nobject {'b' * 40}\n")

    def test_reads_the_three_headers(self):
        # A header-like line in the message is not a header.
        self.assertEqual(tags.tag_header(self.BODY),
                         {"object": "a" * 40, "type": "commit", "tag": "v6.8.4-pf1"})

    def test_refuses_a_repeated_header(self):
        for key, line in (("object", f"object {'b' * 40}"), ("type", "type tree"),
                          ("tag", "tag v6.8.5-pf1")):
            with self.subTest(key=key):
                with self.assertRaises(ValueError) as cm:
                    tags.tag_header(self.BODY.replace("tagger", f"{line}\ntagger", 1))
                self.assertIn(f"{key} header more than once", str(cm.exception))

    def test_refuses_a_missing_header(self):
        with self.assertRaises(ValueError) as cm:
            tags.tag_header(self.BODY.replace("type commit\n", ""))
        self.assertIn("no type header", str(cm.exception))


class VerifyTagCommandTest(TagFixture):
    """bin/verify-tag.py REPO_URL TAG COMMIT, with the committed release key."""

    def run_cli(self, *args: str, root: Path = ROOT, **env: str) -> subprocess.CompletedProcess:
        home = Path(tempfile.mkdtemp(dir=self.tmp))
        return subprocess.run([sys.executable, str(root / "bin" / "verify-tag.py"), *args],
                              env=clean_env(HOME=str(home), **env), capture_output=True,
                              text=True)

    def assertExit8(self, r: subprocess.CompletedProcess, reason: str):
        self.assertEqual(r.returncode, 8, r.stderr)
        self.assertIn(reason, r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_release_key_file_is_the_owners_public_key(self):
        self.assertEqual(RELEASE_FPR, "F35053398E3C80FE20891B82C10B8492BD7F30C6")
        self.assertEqual(primary_fingerprints(RELEASE_KEY), [RELEASE_FPR])
        self.assertNotIn("PRIVATE KEY", RELEASE_KEY.read_text())

    def test_refuses_a_file_url(self):
        r = self.run_cli(self.url, "v6.8.4-pf1", self.tested)
        self.assertExit8(r, "not an https:// repository URL")

    def test_exits_8_when_the_tag_cannot_be_fetched(self):
        self.assertExit8(self.run_cli(UNREACHABLE, "v6.8.4-pf1", self.tested), "cannot fetch")

    def test_exits_8_without_gpg(self):
        r = self.run_cli(UNREACHABLE, "v6.8.4-pf1", self.tested,
                         PATH=tempfile.mkdtemp(dir=self.tmp))
        self.assertExit8(r, "gpg")

    def test_checks_the_key_files_fingerprint(self):
        # A copy of the command whose key file holds another key exits 8 before it fetches.
        copy = Path(tempfile.mkdtemp(dir=self.tmp))
        shutil.copytree(ROOT / "arch_repo", copy / "arch_repo",
                        ignore=shutil.ignore_patterns("__pycache__"))
        (copy / "bin").mkdir()
        shutil.copy(ROOT / "bin" / "verify-tag.py", copy / "bin")
        (copy / "keys").mkdir()
        shutil.copy(self.owner_asc, copy / "keys" / "release-signing-key.asc")
        r = self.run_cli(UNREACHABLE, "v6.8.4-pf1", self.tested, root=copy)
        self.assertExit8(r, f"{self.owner_fpr}, not the release key {RELEASE_FPR}")

    def test_usage(self):
        self.assertEqual(self.run_cli(UNREACHABLE, "v6.8.4-pf1").returncode, 2)


if __name__ == "__main__":
    unittest.main()
