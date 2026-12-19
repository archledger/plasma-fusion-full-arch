# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The set manifest (set.json, schema 1), what a set links, its records, and write-manifest.py.

Run from the top directory: python -m unittest discover -s tests -v (vercmp comes with pacman).
fixtures/set-157.json holds a real pins.sh answer: Arch's plasma group of 2026-12-11.
"""

import hashlib
import json
import re
import subprocess
import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path

from arch_repo.manifest import (
    CORE_PARTS,
    DB_BETA,
    DB_CANDIDATES,
    DB_LIVE,
    Approval,
    LinkGaps,
    ManifestError,
    RecordRow,
    candidate_db,
    dump,
    expect_text,
    link_gaps,
    load,
    load_records,
    parse_expect,
    same_sources,
    stale_records,
)

ROOT = Path(__file__).resolve().parents[1]
TEXT = (ROOT / "tests" / "fixtures" / "set-157.json").read_text()
SET_NAMES = {
    "kwin-fusion", "plasma-fusion", "plasma-fusion-decoration", "plasma-fusion-settings",
    "plasma-fusion-navigation", "plasma-fusion-quicklook", "plasma-fusion-copytext",
    "plasma-fusion-style", "plasma-fusion-full",
}
# archledger/plasma-fusion's packaging/arch/full-repo/records.tsv at recipes.ref (9ab68237).
RECORDS_TSV = (ROOT / "tests" / "fixtures" / "records.tsv").read_text()
APPROVAL = {
    "repo": "archledger/kwin", "commit": "abee39ca6aa15408b5ba1de1924c5cfd2e457e11",
    "context": "full-profile/arch", "state": "success", "description": "set=157",
    "target_url": "https://github.com/archledger/kwin/actions/runs/20000000001",
    "created_at": "2026-12-12T09:00:00Z",
}


def fixture() -> dict:
    return json.loads(TEXT)


def with_pkgrel(d: dict, r: int) -> dict:
    """Move the set and every package to pkgrel r."""
    d["set"] = r
    for p in d["packages"]:
        p["version"] = f"{p['version'].rsplit('-', 1)[0]}-{r}"
        p["file"] = f"{p['name']}-{p['version']}-{p['arch']}.pkg.tar.zst"
    return d


def as_rebuild(d: dict) -> dict:
    d.update(kind="rebuild", target="extra", built_from="tag")
    return d


def package(d: dict, name: str) -> dict:
    return next(p for p in d["packages"] if p["name"] == name)


class LoadTest(unittest.TestCase):
    def assertRefused(self, d: dict, field: str):
        """load() refuses d with a message that starts by naming field."""
        with self.subTest(field=field):
            with self.assertRaises(ManifestError) as cm:
                load(json.dumps(d))
            self.assertTrue(str(cm.exception).startswith(field + ":"), str(cm.exception))

    def test_load_fixture_roundtrip(self):
        m = load(TEXT)
        self.assertEqual(dump(m), TEXT)
        self.assertEqual(load(dump(m)), m)
        self.assertEqual((m.schema, m.set, m.kind, m.target), (1, 157, "candidate", "testing"))
        self.assertEqual((m.built_from, m.signing), ("commit", "repo"))
        self.assertEqual(m.sources.kwin.tag, "v6.8.4-pf1")
        self.assertEqual(m.sources.plasma_fusion.commit, "abace0c4493b52a0f9fd4667d9b4058dccc7fe23")
        self.assertIsNone(m.sources.recipes.tag)
        # Arch's three epoch members of 2026-12-11, in a real pins.sh answer.
        self.assertEqual(m.pins["epoch"],
                         {"bluedevil": "1", "print-manager": "1", "spectacle": "1"})
        self.assertEqual(len(m.pins["plasma_group"]), 68)
        self.assertEqual(m.built_against["qt6-base"], "6.12.1")
        self.assertEqual(m.records["decoration"]["kdecoration"], "6.8.4")
        self.assertEqual(m.linked["kconfig"], "6.32.0")
        self.assertEqual({p.name for p in m.packages}, SET_NAMES)
        self.assertEqual(package(fixture(), "kwin-fusion")["version"], "6.8.4.pf1-157")
        self.assertEqual(m.approval, [])

    def test_a_rebuild_and_a_promoted_set_load(self):
        self.assertEqual(load(json.dumps(as_rebuild(fixture()))).built_from, "tag")
        d = fixture()
        d["approval"] = [APPROVAL, dict(APPROVAL, target_url=None, description=None)]
        m = load(json.dumps(d))
        self.assertEqual(m.approval[0], Approval(**APPROVAL))
        self.assertIsNone(m.approval[1].target_url)
        self.assertEqual(load(dump(m)), m)

    def test_load_rejects(self):
        d = fixture()
        d["sources"]["kwin"]["commit"] = "abee39ca"
        self.assertRefused(d, "sources.kwin.commit")
        self.assertRefused(with_pkgrel(fixture(), 100), "set")
        d = fixture()
        p = d["packages"][1]
        p["version"] = "0.9.1-156"
        p["file"] = "plasma-fusion-0.9.1-156-any.pkg.tar.zst"
        self.assertRefused(d, "packages[1].version")
        d = fixture()
        d["packages"][0]["file"] = "kwin-fusion-6.8.4.pf1-157-x86_64.pkg.tar.xz"
        self.assertRefused(d, "packages[0].file")
        self.assertRefused(dict(fixture(), target="core"), "target")
        self.assertRefused(dict(as_rebuild(fixture()), target="testing"), "target")
        self.assertRefused(dict(fixture(), built_from="tag"), "built_from")
        self.assertRefused(dict(as_rebuild(fixture()), built_from="commit"), "built_from")
        d = as_rebuild(fixture())
        d["sources"]["kwin"]["tag"] = None
        self.assertRefused(d, "sources.kwin.tag")
        d = as_rebuild(fixture())
        d["sources"]["plasma_fusion"]["tag"] = None
        self.assertRefused(d, "sources.plasma_fusion.tag")
        d = fixture()
        del d["signing"]
        self.assertRefused(d, "signing")
        self.assertRefused(dict(fixture(), signing="none"), "signing")
        self.assertRefused(dict(as_rebuild(fixture()), signing="throwaway"), "signing")

    def test_load_rejects_what_is_not_schema_1(self):
        self.assertRefused(dict(fixture(), schema=2), "schema")
        self.assertRefused(dict(fixture(), set=True), "set")
        self.assertRefused(dict(fixture(), kind="update"), "kind")
        self.assertRefused(dict(fixture(), extra_field=1), "extra_field")
        d = fixture()
        d["sources"]["kwin"]["tag"] = "--upload-pack=x"
        self.assertRefused(d, "sources.kwin.tag")
        self.assertRefused(dict(fixture(), run_url="https://example.com/run/1"), "run_url")
        self.assertRefused(dict(fixture(), built_at="2026-12-11 06:00"), "built_at")
        for text in ("[]", "{", '{"schema": 1, "schema": 1}'):
            with self.subTest(text=text), self.assertRaises(ManifestError):
                load(text)

    def test_a_repeated_key_is_refused(self):
        # json.loads would keep the last one, which a reader with another rule could read apart.
        text = TEXT.replace('"signing": "repo",', '"signing": "throwaway",\n  "signing": "repo",')
        self.assertNotEqual(text, TEXT)
        with self.assertRaises(ManifestError) as cm:
            load(text)
        self.assertIn("signing", str(cm.exception))

    def test_load_rejects_incomplete_set(self):
        for name in sorted(SET_NAMES):
            d = fixture()
            d["packages"] = [p for p in d["packages"] if p["name"] != name]
            self.assertRefused(d, "packages")
        d = fixture()
        d["packages"].append(dict(package(d, "plasma-fusion-style"), name="plasma-fusion-extra",
                                  file="plasma-fusion-extra-0.9.1-157-x86_64.pkg.tar.zst"))
        self.assertRefused(d, "packages")
        d = fixture()
        d["packages"].append(dict(package(d, "kwin-fusion"), name="kwin-fusion-debug",
                                  file="kwin-fusion-debug-6.8.4.pf1-157-x86_64.pkg.tar.zst"))
        self.assertRefused(d, "packages")
        d = fixture()
        d["packages"].append(package(d, "kwin-fusion"))
        self.assertRefused(d, "packages")

    def test_load_accepts_ten_package_set_with_launcherentry(self):
        d = fixture()
        d["records"]["launcherentry"] = {"qt": "6.12.1"}
        d["packages"].append(dict(
            package(d, "plasma-fusion-style"),
            name="plasma-fusion-launcherentry",
            file="plasma-fusion-launcherentry-0.9.1-157-x86_64.pkg.tar.zst",
        ))
        m = load(json.dumps(d))
        self.assertEqual(load(dump(m)), m)
        self.assertEqual(len(m.packages), 10)
        self.assertIn("launcherentry", m.records)
        # Missing package when launcherentry record is present is refused.
        no_pkg = json.loads(dump(m))
        no_pkg["packages"] = [p for p in no_pkg["packages"]
                              if p["name"] != "plasma-fusion-launcherentry"]
        self.assertRefused(no_pkg, "packages")
        # Extra launcherentry package without its record is refused.
        no_rec = json.loads(dump(m))
        del no_rec["records"]["launcherentry"]
        self.assertRefused(no_rec, "packages")

    def test_load_rejects_missing_records_or_image(self):
        d = fixture()
        del d["records"]["decoration"]
        self.assertRefused(d, "records")
        self.assertRefused(dict(fixture(), linked={}), "linked")
        d = fixture()
        del d["linked"]
        self.assertRefused(d, "linked")
        self.assertRefused(dict(fixture(), image="docker.io/library/archlinux:latest"), "image")
        self.assertRefused(dict(fixture(), image=fixture()["image"][:-1]), "image")
        # Ruling R20: a record is CMake's version, which never carries an epoch.
        d = fixture()
        d["records"]["decoration"]["kdecoration"] = "1:6.8.4"
        self.assertRefused(d, "records.decoration.kdecoration")
        d = fixture()
        d["pins"]["plasma_group"] = {}
        self.assertRefused(d, "pins.plasma_group")
        d = fixture()
        d["pins"]["plasma_held_depends"].append("plasma-nm")
        self.assertRefused(d, "pins.plasma_held_depends")
        # Held lists that together are not the group without kwin.
        both = "pins.plasma_held_depends, pins.plasma_held_conflicts"
        d = fixture()
        d["pins"]["plasma_held_conflicts"].remove("plasma-nm")
        self.assertRefused(d, both)
        d = fixture()
        d["pins"]["plasma_held_conflicts"].append("kwin")
        self.assertRefused(d, both)
        d = fixture()
        d["pins"]["plasma_group"]["plasma-new"] = "6.8.4"
        self.assertRefused(d, both)
        d = fixture()
        d["approval"] = [{k: v for k, v in APPROVAL.items() if k != "created_at"}]
        self.assertRefused(d, "approval[0].created_at")
        d = fixture()
        d["approval"] = [dict(APPROVAL, state="failure")]
        self.assertRefused(d, "approval[0].state")

    def test_bounds_hold_the_series(self):
        # min < max by vercmp, and the series' own Plasma version (pins.plasma, which pins.sh
        # derives bounds from) is in [min, max): otherwise every within() is false.
        for bounds in (["6.8.80", "6.8.0"], ["6.8.0", "6.8.0"]):
            d = fixture()
            d["pins"]["bounds"] = bounds
            self.assertRefused(d, "pins.bounds")
        for plasma in ("6.8.80", "6.7.5", "6.8.90"):
            d = fixture()
            d["pins"]["plasma"] = plasma
            self.assertRefused(d, "pins.plasma")
        # Order is pacman's, not the strings': 6.9.80 is below 6.10.80.
        d = fixture()
        d["pins"].update(plasma="6.9.90", bounds=["6.9.80", "6.10.80"])
        self.assertEqual(load(json.dumps(d)).pins["bounds"], ["6.9.80", "6.10.80"])

    def test_pins_keep_pins_sh_shape(self):
        d = fixture()
        d["pins"]["built_against"] = d["built_against"]
        self.assertRefused(d, "pins.built_against")
        d = fixture()
        d["pins"]["epoch"] = {"bluedevil": "1"}
        self.assertRefused(d, "pins.epoch")
        d = fixture()
        d["pins"]["plasma_deps"].append("plasma-nm")
        self.assertRefused(d, "pins.plasma_deps")
        d = fixture()
        del d["built_against"]["qt6-svg"]
        self.assertRefused(d, "built_against")


class ExpectTest(unittest.TestCase):
    def test_expect_text_roundtrip(self):
        d = {"qt6-svg": "6.12.2", "qt6-base": "1:6.12.2"}
        self.assertEqual(expect_text(d), "qt6-base=1:6.12.2 qt6-svg=6.12.2")
        self.assertEqual(parse_expect("qt6-base=1:6.12.2 qt6-svg=6.12.2"), d)
        self.assertEqual(expect_text({}), "")
        self.assertEqual(parse_expect(""), {})
        self.assertEqual(expect_text({"qt6-base": "6.12.2-1"}), "qt6-base=6.12.2")
        for text in ("qt6-base", "a=1  b=2", "b=1 a=1", "a=1 a=1", " a=1", "a=1 ", "-", "a=",
                     "a=1-2", "a=1\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                parse_expect(text)


class LinkGapsTest(unittest.TestCase):
    def setUp(self):
        self.m = replace(load(TEXT), linked={"kconfig": "6.33.0"})

    def test_link_gaps(self):
        self.assertEqual(link_gaps(self.m, {"kconfig": "6.32.0"}),
                         LinkGaps(behind=[("kconfig", "6.33.0", "6.32.0")], past=[]))
        # The gaps carry upstream versions, as the set records them.
        self.assertEqual(link_gaps(self.m, {"kconfig": "6.32.0-1"}),
                         LinkGaps(behind=[("kconfig", "6.33.0", "6.32.0")], past=[]))
        self.assertEqual(link_gaps(self.m, {"kconfig": "6.33.0-2"}), LinkGaps([], []))
        self.assertEqual(link_gaps(self.m, {"kconfig": "6.34.0"}),
                         LinkGaps(behind=[], past=[("kconfig", "6.33.0", "6.34.0")]))
        self.assertEqual(link_gaps(self.m, {"kconfig": None}),
                         LinkGaps(behind=[("kconfig", "6.33.0", None)], past=[]))
        m = replace(self.m, linked={"foo": "1:2.0"})
        self.assertEqual(link_gaps(m, {"foo": "1:2.0-3"}), LinkGaps([], []))

    def test_a_package_the_versions_lack_is_behind(self):
        self.assertEqual(link_gaps(self.m, {}),
                         LinkGaps(behind=[("kconfig", "6.33.0", None)], past=[]))

    def test_the_fixture_matches_the_extra_it_was_built_against(self):
        m = load(TEXT)
        extra = {name: f"{version}-1" for name, version in m.linked.items()}
        self.assertEqual(link_gaps(m, extra), LinkGaps([], []))


class RecordsTest(unittest.TestCase):
    def setUp(self):
        self.m = load(TEXT)
        self.table = load_records(RECORDS_TSV)
        self.extra = {"kdecoration": "6.8.4-1", "kconfig": "6.32.0-1", "kio": "6.32.0-1",
                      "ki18n": "6.32.0-1"}

    def stale(self, **versions):
        return stale_records(self.m, self.table, dict(self.extra, **versions))

    def test_the_real_records_table_loads(self):
        # The six explicit parts and the * row for Qt (which covers launcherentry too).
        self.assertEqual({row.part for row in self.table}, {*CORE_PARTS, "*"})
        self.assertEqual(len(self.table), 7)
        with_le = load_records(RECORDS_TSV + "launcherentry\tkf\tkconfig\tignore\n")
        self.assertEqual(with_le[-1], RecordRow("launcherentry", "kf", "kconfig", "ignore"))
        with self.assertRaises(ValueError):
            load_records(RECORDS_TSV + "launcherentry\tqt\tqt6-base\tpinned\n")

    def test_a_row_for_no_part_is_refused(self):
        lines = len(RECORDS_TSV.splitlines())
        with self.assertRaises(ValueError) as cm:
            load_records(RECORDS_TSV + "bogus\tqt\tqt6-base\texact\n")
        self.assertTrue(str(cm.exception).startswith(f"records.tsv:{lines + 1}:"),
                        str(cm.exception))
        self.assertIn("bogus", str(cm.exception))

    def test_a_star_row_overlapping_a_part_row_is_refused(self):
        # A * row covers its key in every part, so stale_records would read decoration's qt twice.
        star, part = "*\tqt\tqt6-base\texact\n", "decoration\tqt\tqt6-base\texact\n"
        for text in (star + part, part + star):
            with self.subTest(text=text):
                with self.assertRaises(ValueError) as cm:
                    load_records(text)
                self.assertIn("records.tsv:2", str(cm.exception))
                self.assertIn("records.tsv:1", str(cm.exception))
        with self.assertRaises(ValueError):
            load_records(star + star)

    def test_load_records(self):
        self.assertEqual(len(self.table), 7)
        self.assertEqual(self.table[0], RecordRow("decoration", "kdecoration", "kdecoration",
                                                  "exact"))
        self.assertEqual(self.table[-1], RecordRow("*", "qt", "qt6-base", "pinned"))
        for text in ("decoration\tkdecoration\tkdecoration\n",
                     "decoration\tkdecoration\tkdecoration\tsometimes\n",
                     "decoration kdecoration kdecoration exact\n",
                     "style\tkf\tkconfig\tignore\nstyle\tkf\tkio\tignore\n"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                load_records(text)

    def test_stale_records(self):
        self.assertEqual(self.stale(kdecoration="6.8.5-1"),
                         [("decoration", "kdecoration", "6.8.4", "6.8.5")])
        self.assertEqual(self.stale(kdecoration="6.8.4-3"), [])
        # ignore rows (settings kf, style kf), then pinned and set rows, whose packages moved.
        self.assertEqual(self.stale(kconfig="6.33.0-1", kio="6.33.0-1", ki18n="6.33.0-1"), [])
        self.assertEqual(self.stale(**{"qt6-base": "6.12.2-1", "kwin-fusion": "6.8.5.pf1-158"}),
                         [])
        self.assertEqual(self.stale(kdecoration=None), [])
        versions = dict(self.extra)
        del versions["kdecoration"]
        with self.assertRaises(KeyError):
            stale_records(self.m, self.table, versions)

    def test_a_record_never_carries_the_epoch(self):
        # Ruling R20: CMake writes no epoch, so an Arch epoch alone is no move, and the reported
        # available version is the one a rebuild would record.
        self.assertEqual(self.stale(kdecoration="1:6.8.4-1"), [])
        self.assertEqual(self.stale(kdecoration="1:6.8.3-1"),
                         [("decoration", "kdecoration", "6.8.4", "6.8.3")])

    def test_an_exact_row_for_every_part(self):
        table = load_records("*\tqt\tqt6-base\texact\n")
        self.assertEqual(stale_records(self.m, table, {"qt6-base": "6.12.2-1"}),
                         [(part, "qt", "6.12.1", "6.12.2") for part in self.m.records])


class SourcesAndDatabasesTest(unittest.TestCase):
    def test_same_sources(self):
        m = load(TEXT)
        tagged = replace(m.sources, kwin=replace(m.sources.kwin, tag="v6.8.4-pf2"))
        self.assertTrue(same_sources(m, replace(m, set=158, sources=tagged)))
        for field in ("kwin", "plasma_fusion", "recipes"):
            moved = replace(getattr(m.sources, field), commit="0" * 40)
            with self.subTest(field=field):
                self.assertFalse(same_sources(m, replace(m, sources=replace(m.sources,
                                                                            **{field: moved}))))

    def test_databases(self):
        self.assertEqual((DB_LIVE, DB_CANDIDATES, DB_BETA),
                         ("plasma-fusion-full", "plasma-fusion-full-candidates",
                          "plasma-fusion-full-beta"))
        self.assertEqual(candidate_db("extra"), DB_CANDIDATES)
        self.assertEqual(candidate_db("testing"), DB_CANDIDATES)
        self.assertEqual(candidate_db("kde-unstable"), DB_BETA)
        with self.assertRaises(ValueError):
            candidate_db("core")


class WriteManifestTest(unittest.TestCase):
    """bin/write-manifest.py, run as build-set.sh runs it (Task 6, step 11)."""

    def setUp(self):
        self.tmp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.d = fixture()
        self.pkgdir = self.tmp / "out"
        self.pkgdir.mkdir()
        self.digests = {}
        for p in self.d["packages"]:
            content = f"package {p['name']}".encode()
            (self.pkgdir / p["file"]).write_bytes(content)
            self.digests[p["name"]] = hashlib.sha256(content).hexdigest()
        # Not hashed: a debug package, a signature and another set's package.
        for name in ("kwin-fusion-debug-6.8.4.pf1-157-x86_64.pkg.tar.zst",
                     "kwin-fusion-6.8.4.pf1-157-x86_64.pkg.tar.zst.sig",
                     "kwin-fusion-6.8.4.pf1-156-x86_64.pkg.tar.zst"):
            (self.pkgdir / name).write_bytes(b"not hashed")
        self.inputs = {
            "sources": self.d["sources"],
            "pins": {"pins": self.d["pins"], "built_against": self.d["built_against"]},
            "records": self.d["records"],
            "linked": self.d["linked"],
        }

    def run_script(self, kind="candidate", target="testing", signing="repo"):
        args = [sys.executable, str(ROOT / "bin" / "write-manifest.py"), "--kind", kind,
                "--target", target, "--signing", signing, "--set", "157"]
        for name, value in self.inputs.items():
            path = self.tmp / f"{name}.json"
            path.write_text(value if isinstance(value, str) else json.dumps(value))
            args += [f"--{name}", str(path)]
        args += ["--image", self.d["image"], "--run-url", self.d["run_url"], str(self.pkgdir)]
        return subprocess.run(args, capture_output=True, text=True)

    def test_writes_the_set(self):
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        m = load((self.pkgdir / "set.json").read_text())
        self.assertEqual((m.kind, m.target, m.built_from, m.signing),
                         ("candidate", "testing", "commit", "repo"))
        self.assertEqual(m.pins, self.d["pins"])
        self.assertEqual(m.built_against, self.d["built_against"])
        self.assertEqual((m.records, m.linked), (self.d["records"], self.d["linked"]))
        self.assertEqual((m.image, m.run_url, m.approval), (self.d["image"], self.d["run_url"], []))
        self.assertEqual({p.name: p.sha256 for p in m.packages}, self.digests)
        self.assertEqual({p.file for p in m.packages}, {p["file"] for p in self.d["packages"]})
        self.assertRegex(m.built_at, re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$"))

    def test_built_from_follows_the_kind(self):
        r = self.run_script(kind="rebuild", target="extra")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(load((self.pkgdir / "set.json").read_text()).built_from, "tag")

    def assertRefusedWith(self, r: subprocess.CompletedProcess, text: str):
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn(text, r.stderr)
        self.assertFalse((self.pkgdir / "set.json").exists())

    def test_refuses_pins_not_in_pins_sh_shape(self):
        # pins.sh prints {"pins": {...}, "built_against": {...}}; a bare pins object is refused.
        self.inputs["pins"] = self.d["pins"]
        self.assertRefusedWith(self.run_script(), "--pins")

    def test_refuses_a_repeated_key_in_an_input(self):
        # The same refusal as load(): json.loads alone would keep the last recipes silently.
        text = json.dumps(self.d["sources"])
        self.inputs["sources"] = (text[:-1] + ', "recipes": '
                                  + json.dumps(self.d["sources"]["recipes"]) + "}")
        self.assertRefusedWith(self.run_script(), "--sources: recipes: given twice")

    def test_refuses_an_incomplete_set(self):
        (self.pkgdir / "plasma-fusion-style-0.9.1-157-x86_64.pkg.tar.zst").unlink()
        self.assertRefusedWith(self.run_script(), "missing ['plasma-fusion-style']")

    def test_refuses_a_rebuild_against_testing(self):
        self.assertRefusedWith(self.run_script(kind="rebuild", target="testing"), "target")

    def test_writes_ten_package_set_with_launcherentry(self):
        name = "plasma-fusion-launcherentry"
        file = f"{name}-0.9.1-157-x86_64.pkg.tar.zst"
        content = f"package {name}".encode()
        (self.pkgdir / file).write_bytes(content)
        self.digests[name] = hashlib.sha256(content).hexdigest()
        self.inputs["records"] = {**self.d["records"], "launcherentry": {"qt": "6.12.1"}}
        r = self.run_script()
        self.assertEqual(r.returncode, 0, r.stderr)
        m = load((self.pkgdir / "set.json").read_text())
        self.assertEqual(len(m.packages), 10)
        self.assertEqual({p.name: p.sha256 for p in m.packages}, self.digests)


if __name__ == "__main__":
    unittest.main()
