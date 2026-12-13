# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Versions as pacman compares them, dependency strings, and the class of an Arch move.

Run from the top directory: python -m unittest discover -s tests -v (vercmp comes with pacman).
"""

import json
import unittest
from pathlib import Path

from arch_repo.versions import Dep, classify, parse_dep, upstream, vercmp, within

FIXTURES = Path(__file__).resolve().parent / "fixtures"


class VersionTest(unittest.TestCase):
    def test_upstream(self):
        self.assertEqual(upstream("1:6.12.1-2"), "1:6.12.1")
        self.assertEqual(upstream("6.12.1-1"), "6.12.1")
        self.assertEqual(upstream("6.12.1"), "6.12.1")
        self.assertEqual(upstream("0.9.0-157.1"), "0.9.0")

    def test_upstream_refuses_what_is_not_a_version(self):
        for text in ("", "6.12.1-", "6.12.1-1-2", "1:2:3", "6.12 1", "-1"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                upstream(text)

    def test_vercmp_is_pacmans(self):
        self.assertEqual(vercmp("6.8.4.pf1", "6.8.4"), 1)
        self.assertEqual(vercmp("6.8.90", "6.8.80"), 1)
        self.assertEqual(vercmp("6.12.1", "6.12.1-2"), 0)
        self.assertEqual(vercmp("0.9.0-99", "0.9.0-101"), -1)

    def test_within(self):
        self.assertTrue(within("6.8.5", ("6.8.0", "6.8.80")))
        self.assertTrue(within("6.8.0", ("6.8.0", "6.8.80")))
        self.assertFalse(within("6.8.80", ("6.8.0", "6.8.80")))
        self.assertFalse(within("6.8.90", ("6.8.0", "6.8.80")))
        self.assertFalse(within("6.9.0", ("6.8.0", "6.8.80")))
        self.assertTrue(within("6.8.90", ("6.8.80", "6.9.80")))

    def test_parse_dep(self):
        self.assertEqual(parse_dep("qt6-base=6.12.1"), Dep("qt6-base", "=", "6.12.1"))
        self.assertEqual(parse_dep("bluedevil>=1:6.8.80"), Dep("bluedevil", ">=", "1:6.8.80"))
        self.assertEqual(parse_dep("libplasma<6.8.80"), Dep("libplasma", "<", "6.8.80"))
        self.assertEqual(parse_dep("libinput.so=10-64"), Dep("libinput.so", "=", "10-64"))
        self.assertEqual(parse_dep("kwin"), Dep("kwin", "", None))
        for text in ("", ">=6.8", "kwin>=", "kwin =6.8", "kwin>=6.8 x", "kwin=<6.8"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_dep(text)


class ClassifyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.pins = json.loads((FIXTURES / "set-157.json").read_text())["pins"]

    def check(self, unsatisfied, expected):
        with self.subTest(unsatisfied=unsatisfied):
            self.assertEqual(classify(unsatisfied, self.pins), expected)

    def test_classify(self):
        self.check(["qt6-base=6.12.1", "qt6-svg=6.12.1"], "qt")
        self.check(["libplasma<6.8.80"], "series")
        self.check(["plasma-workspace<6.8.80", "qt6-base=6.12.1"], "series")
        # Held depends that are not plasma_deps.
        self.check(["plasma-desktop<6.8.80"], "series")
        self.check(["systemsettings<6.8.80"], "series")
        self.check(["layer-shell-qt>=6.8.0"], "series")
        # Held conflicts, as NAME>=E:MAX strings (resolve.sh reports dependencies only).
        self.check(["plasma-nm>=6.8.80"], "series")
        self.check(["bluedevil>=1:6.8.80"], "series")
        # Not a group member, a soname, and a soname beside a Qt pin.
        self.check(["kconfig>=6.33.0"], "other")
        self.check(["libinput.so=10-64"], "other")
        self.check(["qt6-base=6.12.1", "libinput.so=10-64"], "other")

    def test_a_held_name_pinned_exactly_is_not_a_series_move(self):
        self.check(["libplasma=6.8.4"], "other")

    def test_what_is_not_a_dependency_is_another_move(self):
        self.check(["qt6-base=6.12.1", "not a dependency"], "other")

    def test_nothing_unsatisfied_has_no_class(self):
        with self.assertRaises(ValueError):
            classify([], self.pins)


if __name__ == "__main__":
    unittest.main()
