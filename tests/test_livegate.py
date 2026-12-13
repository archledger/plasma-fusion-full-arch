# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The live gate's Qt pins, on a real repository-key set.

tests/fixtures/set-103.json is set 103's schema-1 manifest, and set-103-depends.json each of its
packages' .PKGINFO depend lines, both from the public candidates artifact of that set (Task 9).
Its plasma-fusion package depends on plain qt6-declarative; every other Qt dependency is an exact
pin. livegate.qt_pins must accept that set and return its six pins (ruling R39).

Run from the top directory: python -m unittest discover -s tests -v
"""

import json
import unittest
from pathlib import Path

from arch_repo.livegate import qt_pins
from arch_repo.manifest import load

FIXTURES = Path(__file__).resolve().parent / "fixtures"
MODULES = ("qt6-5compat", "qt6-base", "qt6-declarative", "qt6-multimedia", "qt6-svg", "qt6-tools")


class QtPinsTest(unittest.TestCase):
    def setUp(self):
        self.manifest = load((FIXTURES / "set-103.json").read_text())
        self.depends = json.loads((FIXTURES / "set-103-depends.json").read_text())

    def edited(self, package: str, old: str, new: str | None) -> dict[str, list[str]]:
        """The depends with OLD in PACKAGE's list replaced by NEW (dropped for None)."""
        depends = {name: list(deps) for name, deps in self.depends.items()}
        self.assertIn(old, depends[package])
        depends[package] = [new if d == old else d for d in depends[package] if d != old or new]
        return depends

    def test_set_103_pins_its_six_qt_modules_exactly(self):
        self.assertEqual(set(self.depends), {p.name for p in self.manifest.packages})
        self.assertIn("qt6-declarative", self.depends["plasma-fusion"])
        self.assertEqual(qt_pins(self.manifest, self.depends), dict.fromkeys(MODULES, "6.12.1"))

    def test_an_unversioned_qt_dependency_pins_nothing(self):
        # qt6-multimedia is pinned only by quicklook; a plain dependency leaves it unpinned.
        depends = self.edited("plasma-fusion-quicklook", "qt6-multimedia=6.12.1",
                              "qt6-multimedia")
        with self.assertRaisesRegex(ValueError, r"no package pins the Qt modules \['qt6-mult"):
            qt_pins(self.manifest, depends)
        depends = self.edited("plasma-fusion-quicklook", "qt6-multimedia=6.12.1", None)
        with self.assertRaisesRegex(ValueError, "no package pins"):
            qt_pins(self.manifest, depends)

    def test_a_versioned_qt_dependency_must_be_the_exact_pin(self):
        for text in ("qt6-declarative>=6.12.1", "qt6-declarative<6.12.80",
                     "qt6-declarative>6.12.0", "qt6-declarative<=6.12.1",
                     "qt6-declarative=6.12.0", "qt6-declarative=6.12.1-1",
                     "qt6-declarative=1:6.12.1"):
            with self.subTest(text=text):
                depends = self.edited("plasma-fusion", "qt6-declarative", text)
                with self.assertRaisesRegex(ValueError, f"plasma-fusion: {text} is not the exact "
                                                        "Qt pin qt6-declarative=6.12.1"):
                    qt_pins(self.manifest, depends)


if __name__ == "__main__":
    unittest.main()
