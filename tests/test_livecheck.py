# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The Qt-move check's answers from the probes that the real pacman cannot give.

tests/sign-set-unit.sh runs the whole live gate against tiny real mirrors. These tests feed
livecheck.qt_move made-up probe output instead: a pin pacman calls unsatisfied although [extra]
has that version, lines that are neither ok nor unsatisfied, and malformed version answers. Each
must refuse.

Run from the top directory: python -m unittest discover -s tests -v
"""

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from arch_repo import livecheck
from arch_repo.livegate import Baseline
from arch_repo.manifest import DB_LIVE, load

ROOT = Path(__file__).resolve().parents[1]
MODULES = ("qt6-5compat", "qt6-base", "qt6-declarative", "qt6-multimedia", "qt6-svg", "qt6-tools")
LIVE = {module: "6.12.1" for module in MODULES}
FRESH = {module: "6.12.2" for module in MODULES}


def answers(resolve: list[str], versions: list[str]):
    """A stand-in for livecheck.probe that gives RESOLVE and VERSIONS as the probes' lines."""
    def probe(script: str, *argv: str) -> list[str]:
        return {"resolve.sh": resolve, "arch-versions.sh": versions}[script]
    return probe


class QtMoveTest(unittest.TestCase):
    def setUp(self):
        manifest = load((ROOT / "tests/fixtures/set-157.json").read_text())
        self.live = Baseline(manifest, {f"{DB_LIVE}.db": b"database"}, dict(LIVE))
        self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))

    def qt_move(self, resolve, versions, expect=FRESH):
        with mock.patch.object(livecheck, "probe", answers(resolve, versions)):
            return livecheck.qt_move(self.live, dict(expect), [], self.scratch)

    def test_a_qt_move_passes(self):
        resolve = [f"unsatisfied {m}=6.12.1" for m in MODULES]
        versions = [f"{m} 6.12.2" for m in MODULES]
        self.assertEqual(self.qt_move(resolve, versions), [f"{m}=6.12.1" for m in MODULES])
        self.assertEqual((self.scratch / "live-repo" / f"{DB_LIVE}.db").read_bytes(), b"database")

    def test_a_pin_still_in_extra_is_no_upstream_move(self):
        versions = [f"{m} {'6.12.1' if m == 'qt6-base' else '6.12.2'}" for m in MODULES]
        with self.assertRaisesRegex(ValueError, "still has qt6-base 6.12.1"):
            self.qt_move(["unsatisfied qt6-base=6.12.1"], versions)

    def test_lines_that_are_neither_ok_nor_unsatisfied_refuse(self):
        versions = [f"{m} 6.12.2" for m in MODULES]
        for lines in (["conflict qt6-base"], ["unsatisfied"], ["ok", "unsatisfied qt6-base=6.12.1"],
                      []):
            with self.subTest(lines=lines), self.assertRaises(ValueError):
                self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
                self.qt_move(lines, versions)

    def test_malformed_version_answers_refuse(self):
        resolve = ["unsatisfied qt6-base=6.12.1"]
        good = [f"{m} 6.12.2" for m in MODULES]
        for versions in (good[:-1], good + ["qt6-extra 1"], [good[1], good[0], *good[2:]],
                         [*good[:-1], "qt6-tools  6.12.2"], [*good[:-1], "qt6-tools 6.12.2-1 x"],
                         [*good[:-1], "qt6-tools =6.12.2"]):
            with self.subTest(versions=versions), self.assertRaises(ValueError):
                self.scratch = Path(self.enterContext(tempfile.TemporaryDirectory()))
                self.qt_move(resolve, versions)


if __name__ == "__main__":
    unittest.main()
