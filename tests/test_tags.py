# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The owner's signed tag on the tested commit: arch_repo.tags.verify_tag and bin/verify-tag.py.

Run from the top directory: python -m unittest discover -s tests -v (needs git and gpg).

Every gpg call here uses a new temporary GNUPGHOME holding two throwaway keys made for the run,
"owner" and "other", never the user's keyring and never the real release key's secret part. The
real key file's public half is read only by the command-line tests, into temporary homes.
"""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from arch_repo.tags import RELEASE_FPR, primary_fingerprints, verify_tag

ROOT = Path(__file__).resolve().parents[1]
RELEASE_KEY = ROOT / "keys" / "release-signing-key.asc"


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


def fingerprint(uid: str, env: dict[str, str]) -> str:
    out = run(["gpg", "--batch", "--with-colons", "--list-keys", uid], env)
    return next(line.split(":")[9] for line in out.splitlines() if line.startswith("fpr:"))


class TagFixture(unittest.TestCase):
    """Two throwaway keys and a local repository with its tags; no tests of its own."""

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
        fprs = {}
        for who in ("owner", "other"):
            uid = f"{who} (throwaway test key) <{who}@example.invalid>"
            run(["gpg", "--batch", "--passphrase", "", "--quick-gen-key", uid, "ed25519", "sign",
                 "never"], cls.env)
            fprs[who] = fingerprint(f"<{who}@example.invalid>", cls.env)
        cls.owner_fpr, cls.other_fpr = fprs["owner"], fprs["other"]
        cls.owner_asc = cls.tmp / "owner.asc"
        cls.owner_asc.write_text(run(["gpg", "--batch", "--armor", "--export", cls.owner_fpr],
                                     cls.env))
        cls.both_asc = cls.tmp / "both.asc"
        cls.both_asc.write_text(run(["gpg", "--batch", "--armor", "--export", cls.owner_fpr,
                                     cls.other_fpr], cls.env))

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
        # The owner's tag object, also under another tag name.
        target = run(git + ["rev-parse", "refs/tags/v6.8.4-pf1"], cls.env).strip()
        run(git + ["update-ref", "refs/tags/renamed", target], cls.env)
        cls.url = repo.as_uri()

    @classmethod
    def tearDownClass(cls):
        subprocess.run(["gpgconf", "--kill", "all"], env=cls.env, capture_output=True)
        shutil.rmtree(cls.tmp)


class TagTest(TagFixture):
    def check(self, tag: str, commit: str | None = None, keyring: Path | None = None):
        return verify_tag(self.url, tag, commit or self.tested, keyring or self.owner_asc,
                          self.owner_fpr)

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
                c = verify_tag(self.url, "other-key", self.tested, self.owner_asc, self.other_fpr)
            self.assertFalse(c.ok)
            keys = run(["gpg", "--batch", "--with-colons", "--list-keys"], env)
            self.assertIn(self.other_fpr, keys)
            self.assertNotIn(self.owner_fpr, keys)
        finally:
            subprocess.run(["gpgconf", "--kill", "all"], env=env, capture_output=True)

    def test_refuses_arguments_it_cannot_pass_safely(self):
        for url in ("-uhttps://example.invalid/x", "ext::sh -c id", "ssh://example.invalid/x",
                    "/a/local/path"):
            c = verify_tag(url, "v6.8.4-pf1", self.tested, self.owner_asc, self.owner_fpr)
            self.assertFalse(c.ok, url)
        for tag in ("--upload-pack=id", "-v", "a..b", "refs/tags/v1", "v1.lock", ""):
            self.assertFalse(self.check(tag).ok, tag)
        self.assertFalse(self.check("v6.8.4-pf1", commit=self.tested[:12]).ok)
        for fpr in (self.owner_fpr.lower(), self.owner_fpr[:16]):
            c = verify_tag(self.url, "v6.8.4-pf1", self.tested, self.owner_asc, fpr)
            self.assertFalse(c.ok, fpr)

    def test_primary_fingerprints(self):
        self.assertEqual(primary_fingerprints(self.owner_asc), [self.owner_fpr])
        self.assertEqual(sorted(primary_fingerprints(self.both_asc)),
                         sorted([self.owner_fpr, self.other_fpr]))


class VerifyTagCommandTest(TagFixture):
    """bin/verify-tag.py REPO_URL TAG COMMIT, with the committed release key."""

    def run_cli(self, *args: str, root: Path = ROOT) -> subprocess.CompletedProcess:
        home = Path(tempfile.mkdtemp(dir=self.tmp))
        env = clean_env(HOME=str(home))
        return subprocess.run([sys.executable, str(root / "bin" / "verify-tag.py"), *args],
                              env=env, capture_output=True, text=True)

    def test_release_key_file_is_the_owners_public_key(self):
        self.assertEqual(RELEASE_FPR, "F35053398E3C80FE20891B82C10B8492BD7F30C6")
        self.assertEqual(primary_fingerprints(RELEASE_KEY), [RELEASE_FPR])
        self.assertNotIn("PRIVATE KEY", RELEASE_KEY.read_text())

    def test_exits_8_on_a_tag_the_release_key_did_not_sign(self):
        r = self.run_cli(self.url, "v6.8.4-pf1", self.tested)
        self.assertEqual(r.returncode, 8, r.stderr)
        self.assertIn(f"not signed by {RELEASE_FPR}", r.stderr)

    def test_exits_8_on_a_missing_tag(self):
        r = self.run_cli(self.url, "v6.8.5-pf1", self.tested)
        self.assertEqual(r.returncode, 8, r.stderr)
        self.assertIn("not found", r.stderr)

    def test_checks_the_key_files_fingerprint(self):
        # A copy of the command whose key file holds another key exits 8 before it fetches.
        copy = Path(tempfile.mkdtemp(dir=self.tmp))
        shutil.copytree(ROOT / "arch_repo", copy / "arch_repo",
                        ignore=shutil.ignore_patterns("__pycache__"))
        (copy / "bin").mkdir()
        shutil.copy(ROOT / "bin" / "verify-tag.py", copy / "bin")
        (copy / "keys").mkdir()
        shutil.copy(self.owner_asc, copy / "keys" / "release-signing-key.asc")
        r = self.run_cli(self.url, "v6.8.4-pf1", self.tested, root=copy)
        self.assertEqual(r.returncode, 8, r.stderr)
        self.assertIn(f"{self.owner_fpr}, not the release key {RELEASE_FPR}", r.stderr)

    def test_usage(self):
        self.assertEqual(self.run_cli(self.url, "v6.8.4-pf1").returncode, 2)


if __name__ == "__main__":
    unittest.main()
