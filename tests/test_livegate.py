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

from arch_repo.livegate import Baseline, check_rebuild, qt_pins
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


class CheckRebuildTest(unittest.TestCase):
    @staticmethod
    def _manifest(set_num: int, *, kind: str = "candidate", launcherentry: bool = True,
                  le_ver: str = "0.9.1", qt: str = "6.12.1"):
        d = json.loads((FIXTURES / "set-157.json").read_text())
        d["set"] = set_num
        d["kind"] = kind
        d["target"] = "extra"
        d["built_from"] = "tag" if kind == "rebuild" else "commit"
        d["pins"]["qt"] = qt
        for m in d["pins"]["qt_modules"]:
            d["built_against"][m] = qt
        for p in d["packages"]:
            ver = p["version"].rsplit("-", 1)[0]
            p["version"] = f"{ver}-{set_num}"
            p["file"] = f"{p['name']}-{p['version']}-{p['arch']}.pkg.tar.zst"
        if launcherentry:
            d["records"]["launcherentry"] = {"qt": qt}
            style = next(p for p in d["packages"] if p["name"] == "plasma-fusion-style")
            d["packages"].append(dict(
                style,
                name="plasma-fusion-launcherentry",
                version=f"{le_ver}-{set_num}",
                file=f"plasma-fusion-launcherentry-{le_ver}-{set_num}-x86_64.pkg.tar.zst",
            ))
        return load(json.dumps(d))

    def test_ten_package_rebuild_and_package_set_mismatch(self):
        old = self._manifest(157, launcherentry=True, qt="6.12.1")
        live_qt = dict.fromkeys(old.pins["qt_modules"], "6.12.1")
        new_qt = dict.fromkeys(old.pins["qt_modules"], "6.12.2")
        live = Baseline(old, {}, live_qt)
        inputs = {
            "live_set": "157",
            "expect": " ".join(f"{m}=6.12.2" for m in sorted(old.pins["qt_modules"])),
        }
        rebuilt = self._manifest(158, kind="rebuild", launcherentry=True, qt="6.12.2")
        self.assertEqual(check_rebuild(live, rebuilt, new_qt, inputs), new_qt)

        nine = self._manifest(158, kind="rebuild", launcherentry=False, qt="6.12.2")
        with self.assertRaisesRegex(ValueError, "same packages as live"):
            check_rebuild(live, nine, new_qt, inputs)

        wrong_le = self._manifest(158, kind="rebuild", launcherentry=True, le_ver="0.9.2",
                                  qt="6.12.2")
        with self.assertRaisesRegex(ValueError, "plasma-fusion-launcherentry: pkgver 0.9.2"):
            check_rebuild(live, wrong_le, new_qt, inputs)


if __name__ == "__main__":
    unittest.main()
