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

# Recipes whose column-0 pkgname= or pkgver= bash never runs as a top-level assignment, because
# an earlier line put it inside something else. bash 5.3 leaves the variable unset after
# sourcing each one, which the fix-round-3 notes record.
NOT_TOP_LEVEL = (
    # Round 2: a function, a compound command, a continuation, a heredoc, a multi-line string.
    "package() {\npkgname=(evil)\npkgver=9\n}\n",
    "pkgname=(a)\nif false; then\npkgver=9\nfi\n",
    "pkgname=(a)\necho \\\npkgver=9\n",
    "pkgname=(a)\ncat <<EOF\npkgver=9\nEOF\n",
    'pkgname=(a)\npkgdesc="a\npkgver=9\n"\n',
    "pkgname=(a)\nx='\npkgver=9\n'\n",
    "pkgname=(a)\nfoo=(\npkgver=9\n)\n",
    "pkgname=(a)\nfalse &&\npkgver=9\n",
    "pkgname=(a)\ntrue && while false; do\npkgver=9\ndone\n",
    "pkgname=(a)\nx=`\npkgver=9\n`\n",
    "pkgver=1\nfunction f {\npkgname=(evil)\n}\n",
    "pkgver=1\ncase x in\ny)\npkgname=(evil)\n;;\nesac\n",
    # Round 3, what counting characters missed: time or ! before a compound command, an escaped
    # quote, a ) inside quotes or a comment, an operator before a comment, and |&.
    "pkgname=(a)\ntime if false; then\npkgver=9\nfi\n",
    "pkgname=(a)\n! time if false; then\npkgver=9\nfi\n",
    "pkgname=(a)\ntime -p while false; do\npkgver=9\ndone\n",
    "pkgname=(a)\ntime case x in\ny)\npkgver=9\n;;\nesac\n",
    'pkgname=(a)\ntime ( echo ")"\npkgver=9\n)\n',
    'pkgname=(a)\nx="a\\"b\npkgver=9\n"\n',
    "pkgname=(a)\nx=$'a\\'b\npkgver=9\n'\n",
    "pkgname=(a)\nx=\\''\npkgver=9\n'\n",
    "pkgname=(a)\nx=\\``\npkgver=9\n`\n",
    'pkgname=(a)\nx=(")"\npkgver=9\n)\n',
    "pkgname=(a)\nx=( # )\npkgver=9\n)\n",
    'pkgname=(a)\nx=$(echo ")"\npkgver=9\n)\n',
    "pkgname=(a)\nx=$( # )\npkgver=9\n)\n",
    "pkgname=(a)\nfalse && # c\npkgver=9\n",
    "pkgname=(a)\ntrue || # c\npkgver=9\n",
    "pkgname=(a)\ntrue | # c\npkgver=9\n",
    "pkgname=(a)\ntrue |&\npkgver=9\n",
)

# Characters Python's str.strip() takes for whitespace and bash does not: to bash only a space
# and a tab are blanks, so a line starting with one of these is a command, not a comment.
NOT_BLANKS = ("\x0b", "\x0c", "\r", "\x1c", "\x1d", "\x1e", "\x1f", "\x85", "\xa0", "　")
# For each: bash runs `<char>#` as a command, then the if block that holds pkgver=9, which it
# never sets; and, after the assignments, bash runs `<char>#` and then sets pkgver=2.
BEFORE_LOOKALIKE = tuple(f"pkgname=(a)\n{c}# ; if false; then\npkgver=9\nfi\n"
                         for c in NOT_BLANKS)
AFTER_LOOKALIKE = tuple(f"{PLAIN}{c}# ; pkgver=2\n" for c in NOT_BLANKS)
# bash's source drops a NUL byte, so pkg<NUL>ver=2 sets pkgver=2.
NUL_AFTER = PLAIN + "pkg\x00ver=2\n"
# After the assignments, bash sets pkgver=2 in each of these: a "#" line that closes a string or
# continues a command is not a comment, and a backslash-newline can split the name. (text, the
# line the refusal names: the line where the comment or the continuation starts)
SET_AFTER = (
    (PLAIN + 'x="\n#"; pkgver=2\n', 5),
    (PLAIN + "x='\n#'; pkgver=2\n", 5),
    (PLAIN + "echo x\\\n#; pkgver=2\n", 4),
    (PLAIN + "pkg\\\nver=2\n", 4),
    (PLAIN + "p\\\nkgver=2\n", 4),
)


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
        for text in NOT_TOP_LEVEL:
            self.assertRefused(text)

    def test_only_space_and_tab_are_blanks(self):
        for char, before, after in zip(NOT_BLANKS, BEFORE_LOOKALIKE, AFTER_LOOKALIKE):
            with self.subTest(char=repr(char)):
                # Before the assignments: not a comment, so not on the allowlist.
                with self.assertRaises(PkgbuildError) as cm:
                    static_names_and_version(before)
                self.assertIn("line 2 ", str(cm.exception))
                # A line of only that character is not blank either.
                with self.assertRaises(PkgbuildError) as cm:
                    static_names_and_version(f"{char}\n{PLAIN}")
                self.assertIn("line 1 ", str(cm.exception))
                # After them: not a comment, so its pkgver is a mention outside an assignment.
                with self.assertRaises(PkgbuildError) as cm:
                    static_names_and_version(after)
                self.assertIn("line 4: pkgver outside", str(cm.exception))
        # Spaces and tabs are blanks, before a comment and on a line of their own.
        self.assertEqual(static_names_and_version(" \t\n \t# c\n" + PLAIN + "\t# c\n"),
                         (["a", "b", "c"], "1.2.3"))
        # After the assignments, even a real comment may not name pkgver (fix round 5).
        with self.assertRaises(PkgbuildError):
            static_names_and_version(PLAIN + "\t# pkgver=2\n")

    def test_after_the_assignments_comments_and_continuations_do_not_hide_a_mention(self):
        for text, line in SET_AFTER:
            with self.subTest(text=text):
                with self.assertRaises(PkgbuildError) as cm:
                    static_names_and_version(text)
                self.assertIn(f"line {line}: pkgver ", str(cm.exception))
        # A comment after them may still use a reference, and one before them (which the
        # allowlist keeps a real comment) may name either: bash does not continue a comment that
        # ends in a backslash, so the pkgver= after it is the assignment.
        text = "pkgname=(a)\n# names pkgver, \\\npkgver=1\n# uses $pkgver and ${pkgname}\n"
        self.assertEqual(static_names_and_version(text), (["a"], "1"))
        # A continuation that does not form a name changes nothing.
        self.assertEqual(static_names_and_version(PLAIN + "echo a \\\n  b\n"),
                         (["a", "b", "c"], "1.2.3"))

    def test_refuses_a_nul_byte(self):
        for text, line in ((NUL_AFTER, 4), ("x=a\x00b\n" + PLAIN, 1), ("# a\x00b\n" + PLAIN, 1),
                           ("pkgname=(a b\x00)\npkgver=1\n", 1)):
            with self.subTest(text=text):
                with self.assertRaises(PkgbuildError) as cm:
                    static_names_and_version(text)
                self.assertIn(f"line {line} holds a NUL byte", str(cm.exception))

    def test_only_plain_lines_come_before_the_assignments(self):
        # The allowlist: comments, blank lines, NAME=word and the pkgname array itself.
        text = ("# a comment's \"quote\n\n  # (indented\npkgbase=x_1.2+y\n"
                "pkgname=(a\n b) # c\npkgver=1\n")
        self.assertEqual(static_names_and_version(text), (["a", "b"], "1"))
        for line in ("x='a'", "x=a b", "x=$y", "x=a;y", "x=a&", "x=a|b", "x=a>b", "x=a\\",
                     "x=a{b", "x=a)", "x-y=a", "true", "export x=a"):
            with self.subTest(line=line):
                with self.assertRaises(PkgbuildError) as cm:
                    static_names_and_version(f"{line}\npkgname=(a)\npkgver=1\n")
                self.assertIn("line 1 ", str(cm.exception))
        # pkgver before pkgname is a NAME=word line like any other: a trailing comment is not.
        self.assertEqual(static_names_and_version("pkgver=1\npkgname=(a)\n"), (["a"], "1"))
        with self.assertRaises(PkgbuildError) as cm:
            static_names_and_version("pkgver=1 # c\npkgname=(a)\n")
        self.assertIn("line 1 ", str(cm.exception))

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
