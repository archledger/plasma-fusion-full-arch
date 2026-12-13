# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later

import os
from pathlib import Path
import subprocess
import tempfile
import unittest


KEYS = Path(__file__).resolve().parents[1] / "keys"


class RepositoryKey(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pin = (KEYS / "FINGERPRINT").read_bytes()
        cls.key = (KEYS / "plasma-fusion-full-arch.asc").read_bytes()
        with tempfile.TemporaryDirectory() as home:
            def gpg(*args, data=None):
                return subprocess.run(
                    ["gpg", "--batch", "--no-autostart", *args], input=data,
                    env={**os.environ, "GNUPGHOME": home}, check=True, timeout=15,
                    capture_output=True,
                ).stdout

            listing = gpg("--with-colons", "--show-keys", data=cls.key)
            cls.records = [line.split(":") for line in listing.decode().splitlines()]
            cls.primary, = [row for row in cls.records if row[0] == "pub"]
            cls.fpr, = [row[9] for row in cls.records if row[0] == "fpr"]
            # Compare the decoded bytes too: a second attached packet must not go unnoticed.
            cls.binary = gpg("--dearmor", data=cls.key)
            gpg("--import", data=cls.key)
            cls.exported = gpg("--export", cls.fpr)

    def test_fingerprint_matches_public_key(self):
        self.assertRegex(self.fpr, r"^[0-9A-F]{40}$")
        self.assertEqual(self.pin, (self.fpr + "\n").encode())

    def test_public_key_has_no_secret_material(self):
        self.assertTrue(self.key.startswith(b"-----BEGIN PGP PUBLIC KEY BLOCK-----\n"))
        self.assertTrue(self.key.endswith(b"-----END PGP PUBLIC KEY BLOCK-----\n"))
        self.assertEqual(self.key.count(b"-----BEGIN PGP"), 1)
        self.assertFalse(any(row[0] in ("sec", "ssb") for row in self.records))
        self.assertTrue(self.exported and self.binary == self.exported)

    def test_repo_key_is_not_the_release_key(self):
        blocked = (KEYS / "never-sign.fpr").read_text().splitlines()
        self.assertIn("F35053398E3C80FE20891B82C10B8492BD7F30C6", blocked)
        self.assertNotIn(self.fpr, blocked)

    def test_repo_key_is_ed25519_signing_only(self):
        self.assertEqual(self.primary[3], "22")
        self.assertEqual(self.primary[16], "ed25519")
        # A primary OpenPGP key must also be able to certify its own identity.
        self.assertEqual(set(self.primary[11]), set("scSC"))
        self.assertNotIn(self.primary[1], ("r", "e", "d", "i"))
        self.assertFalse(any(row[0] == "sub" for row in self.records))

    def test_repo_key_does_not_expire(self):
        self.assertEqual(self.primary[6], "")
