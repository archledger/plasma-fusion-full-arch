# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Plasma Fusion's package names and version, read from its PKGBUILD as text and never run.

Run from the top directory: python -m unittest discover -s tests -v
fixtures/PKGBUILD-0.9.0 is archledger/plasma-fusion's packaging/arch/PKGBUILD at v0.9.0.
"""

import tempfile
import unittest
from pathlib import Path

from arch_repo.pkgbuild import PkgbuildError, static_names_and_version

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "PKGBUILD-0.9.0"
# plasma-fusion's stamp.sh plasma-fusion (recipes 9ab68237) on its v0.9.1 PKGBUILD: --from commit,
# --pkgrel 157, with tools/tests/packages/fixtures/pins-6.8.4.json.
FULL = FIXTURE.with_name("PKGBUILD-0.9.1-full")
SEVEN = [
    "plasma-fusion", "plasma-fusion-decoration", "plasma-fusion-settings",
    "plasma-fusion-navigation", "plasma-fusion-quicklook", "plasma-fusion-copytext",
    "plasma-fusion-style",
]
PLAIN = "pkgname=(a b\n  c)\npkgver=1.2.3\n"


class StaticPkgbuildTest(unittest.TestCase):
    def assertRefused(self, text: str):
        with self.subTest(text=text), self.assertRaises(PkgbuildError):
            static_names_and_version(text)

    def test_static_pkgbuild(self):
        self.assertEqual(static_names_and_version(FIXTURE.read_text()), (SEVEN, "0.9.0"))
        self.assertEqual(static_names_and_version(PLAIN), (["a", "b", "c"], "1.2.3"))
        self.assertRefused("pkgname=($(echo x))\npkgver=1\n")
        self.assertRefused("pkgname=(a)\npkgver=$v\n")

    def test_refuses_quotes_backquotes_and_subshells(self):
        for names in ("('a' b)", '("a" b)', "(a `b`)", "(a (b))", "(a ${b})", "(a b\\\n c)",
                      "(a b # c\n)", "(a b) extra", "(a b)#c", "(a b", "()", "(a a)", "(-a)",
                      "a"):
            self.assertRefused(f"pkgname={names}\npkgver=1\n")
        for version in ("'1'", '"1"', "`echo 1`", "$(echo 1)", "1-2", "1:2", "", "1 2", "1#x"):
            self.assertRefused(f"pkgname=(a)\npkgver={version}\n")
        # A comment after the values, as bash reads one.
        self.assertEqual(static_names_and_version("pkgname=(a b) # parts\npkgver=1  # release\n"),
                         (["a", "b"], "1"))

    def test_refuses_any_other_assignment_or_definition(self):
        for text in (
            "pkgver=1\n",
            "pkgname=(a)\n",
            PLAIN + "pkgname+=(d)\n",
            PLAIN + "pkgver=2\n",
            PLAIN + "pkgver() { echo 2; }\n",
            PLAIN + "package() {\n  pkgname=(d)\n}\n",
            PLAIN + "declare -a pkgname=(d)\n",
            PLAIN + "pkgname[3]=d\n",
            "  pkgname=(a)\npkgver=1\n",
            # bash never assigns these: only a trailing comment names the variable.
            ":;:;:;:;(a b) # pkgname=(c)\npkgver=1\n",
            "pkgname=(a)\n:;:;:;:3 # pkgver=2\n",
            # Expansions that assign: bash adds pkgname[9]=evil, or sets an unset pkgver.
            PLAIN + ": ${pkgname[9]:=evil}\n",
            PLAIN + ": ${pkgver:=2}\n",
            PLAIN + ": ${pkgver=2}\n",
        ):
            self.assertRefused(text)

    def test_reads_the_full_profile_recipe(self):
        self.assertEqual(static_names_and_version(FULL.read_text()), (SEVEN, "0.9.1"))

    def test_reads_either_order(self):
        self.assertEqual(static_names_and_version("pkgver=1\npkgname=(a\n  b)\n"),
                         (["a", "b"], "1"))

    def test_refuses_an_assignment_inside_a_block_or_a_continuation(self):
        # Column-0 lines that bash never runs as top-level assignments, because an earlier line
        # opened a function, a compound command, a continuation, a heredoc or a string.
        for text in (
            "package() {\npkgname=(evil)\npkgver=9\n}\n",  # the review's case
            "pkgname=(a)\nif false; then\npkgver=9\nfi\n",
            "pkgname=(a)\necho \\\npkgver=9\n",
            "pkgname=(a)\ncat <<EOF\npkgver=9\nEOF\n",
            'pkgname=(a)\npkgdesc="a\npkgver=9\n"\n',
            "pkgname=(a)\nx='\npkgver=9\n'\n",
            # The same family, beyond the ruling's list: an open array or command substitution,
            # a list continued after &&, a compound command after an operator, a backquote.
            "pkgname=(a)\nfoo=(\npkgver=9\n)\n",
            "pkgname=(a)\nfalse &&\npkgver=9\n",
            "pkgname=(a)\ntrue && while false; do\npkgver=9\ndone\n",
            "pkgname=(a)\nx=`\npkgver=9\n`\n",
            "pkgver=1\nfunction f {\npkgname=(evil)\n}\n",
            "pkgver=1\ncase x in\ny)\npkgname=(evil)\n;;\nesac\n",
        ):
            self.assertRefused(text)

    def test_words_split_as_bash_splits_them(self):
        # A no-break space is not in bash's IFS: a\xa0b is one word, and not a package name.
        self.assertRefused("pkgname=(a\xa0b)\npkgver=1\n")
        self.assertRefused("pkgname=(a\rb)\npkgver=1\n")
        self.assertEqual(static_names_and_version("pkgname=(\ta\n\n b )\npkgver=1\n"),
                         (["a", "b"], "1"))

    def test_reads_past_references_and_comments(self):
        text = (
            "# pkgver=9 in a comment is not read\n" + PLAIN
            + 'source=("x::git+https://example.invalid/x.git#tag=v${pkgver}?signed")\n'
            + 'package_a() {\n  depends=("b=$pkgver")\n  install -d "$pkgdir/$pkgname"\n}\n'
        )
        self.assertEqual(static_names_and_version(text), (["a", "b", "c"], "1.2.3"))

    def test_never_executes_the_pkgbuild(self):
        with tempfile.TemporaryDirectory() as tmp:
            ran = Path(tmp) / "ran"
            self.assertRefused(f"pkgname=($(touch {ran}))\npkgver=1\n")
            self.assertRefused(f"pkgname=(a)\npkgver=`touch {ran}`\n")
            self.assertFalse(ran.exists())


if __name__ == "__main__":
    unittest.main()
