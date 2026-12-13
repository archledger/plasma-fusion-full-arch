# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""The watch's decisions and build requests (arch_repo/decide.py).

Run from the top directory: python -m unittest discover -s tests -v (vercmp comes with pacman).
States come from tests/fixtures/state through tests/state_fixture.py.
"""

import unittest
from dataclasses import replace

from arch_repo.decide import BuildRequest, Resolution, parse_title
from arch_repo.manifest import Source
from test_workflows import run_name

# set-157.json's sources: the fork's v6.8.4-pf1, Plasma Fusion's v0.9.1 and recipes.ref.
KWIN = "abee39ca6aa15408b5ba1de1924c5cfd2e457e11"
PF = "abace0c4493b52a0f9fd4667d9b4058dccc7fe23"
RECIPES = "9ab68237adc08a2e845ab874a3b7aa580deada5c"
OTHER = "0123456789abcdef0123456789abcdef01234567"
QT = ("qt6-5compat", "qt6-base", "qt6-declarative", "qt6-multimedia", "qt6-svg", "qt6-tools")


def request(kind="candidate", target="testing", signing="repo", kwin_tag="v6.8.5-pf1",
            kwin=KWIN, pf_tag="v0.9.1", pf=PF, recipes=RECIPES, expect=None,
            live_set=None) -> BuildRequest:
    return BuildRequest(kind, target, signing, Source("archledger/kwin", kwin, kwin_tag),
                        Source("archledger/plasma-fusion", pf, pf_tag), recipes, expect or {},
                        live_set)


CANDIDATE = request()
REBUILD = request("rebuild", "extra", kwin_tag="v6.8.4-pf1", live_set=157,
                  expect={name: "6.12.2" for name in QT})


def with_tags(r: BuildRequest, kwin_tag: str | None, pf_tag: str | None) -> BuildRequest:
    return replace(r, kwin=replace(r.kwin, tag=kwin_tag), pf=replace(r.pf, tag=pf_tag))


class BuildRequestTest(unittest.TestCase):
    def test_build_request_title(self):
        # title() is build.yml's run-name for the inputs the request is dispatched with, and
        # reads back as the same request: signing, both tags, the commits, a rebuild's live_set
        # and expect in Task 5's form, or - (R18).
        self.assertEqual(CANDIDATE.title(),
                         f"candidate testing repo kwin v6.8.5-pf1 {KWIN} pf v0.9.1 {PF} "
                         f"recipes {RECIPES} live - expect -")
        self.assertEqual(REBUILD.title(),
                         f"rebuild extra repo kwin v6.8.4-pf1 {KWIN} pf v0.9.1 {PF} "
                         f"recipes {RECIPES} live 157 expect "
                         + " ".join(f"{name}=6.12.2" for name in QT))
        legacy = request(signing="throwaway", pf_tag=None)  # a trial without pf_tag (Task 8)
        beta = request(target="kde-unstable", kwin_tag="v6.8.90-pf1", expect={"qt6-base": "1:6.13"})
        for r in (CANDIDATE, REBUILD, legacy, beta):
            with self.subTest(r.title()):
                title = run_name(r.inputs())
                self.assertEqual(title, r.title())
                self.assertEqual(parse_title(title, OTHER), r)
                # GitHub omits an unsent input whose default is "" (R26): blank renders the same.
                blank = {k: "" for k in ("pf_tag", "expect", "live_set") if k not in r.inputs()}
                self.assertEqual(run_name({**r.inputs(), **blank}), title)
        self.assertEqual(legacy.inputs().get("pf_tag"), None)
        self.assertEqual(REBUILD.inputs()["expect"],
                         " ".join(f"{name}=6.12.2" for name in QT))

        # Requests that differ in any input never read as each other's, even at the same commits:
        # a queued or recently failed run cannot stand in for another request.
        different = {
            "a rebuild of an older live set": (REBUILD, replace(REBUILD, live_set=156)),
            "another fork tag": (CANDIDATE, with_tags(CANDIDATE, "v6.8.5-pf2", "v0.9.1")),
            "a blank pf_tag": (CANDIDATE, with_tags(CANDIDATE, "v6.8.5-pf1", None)),
            "another pf_tag": (CANDIDATE, with_tags(CANDIDATE, "v6.8.5-pf1", "v0.9.2")),
            "both tags another": (CANDIDATE, with_tags(CANDIDATE, "v6.8.5-pf2", "v0.9.2")),
            "a throwaway": (CANDIDATE, replace(CANDIDATE, signing="throwaway")),
            "another target": (CANDIDATE, replace(CANDIDATE, target="extra")),
            "another recipes commit": (CANDIDATE, replace(CANDIDATE, recipes=OTHER)),
            "another kwin commit": (CANDIDATE, replace(CANDIDATE, kwin=replace(CANDIDATE.kwin,
                                                                              commit=OTHER))),
            "an expect": (CANDIDATE, replace(CANDIDATE, expect={"qt6-base": "6.12.2"})),
            "another expect": (REBUILD, replace(REBUILD, expect={**REBUILD.expect,
                                                                 "qt6-svg": "6.12.3"})),
        }
        for what, (wanted, run) in different.items():
            with self.subTest(what):
                self.assertNotEqual(run.title(), wanted.title())
                self.assertNotEqual(parse_title(run_name(run.inputs()), RECIPES), wanted)

    def test_run_with_default_recipes_matches_the_watchs_request(self):
        # A run dispatched without recipes_commit is titled `recipes default` and builds the
        # recipes at recipes.ref; it is compared as `recipes <recipes_ref>` (R18, rule 9).
        inputs = {k: v for k, v in CANDIDATE.inputs().items() if k != "recipes_commit"}
        title = run_name(inputs)
        self.assertEqual(title, CANDIDATE.title().replace(f"recipes {RECIPES}", "recipes default"))
        self.assertEqual(parse_title(title, RECIPES), CANDIDATE)
        self.assertEqual(parse_title(run_name({**inputs, "recipes_commit": ""}), RECIPES),
                         CANDIDATE)
        # recipes.ref has moved on since: the run built other recipes.
        self.assertNotEqual(parse_title(title, OTHER), CANDIDATE)
        # Only the recipes word is read that way; other tags still tell the run apart.
        self.assertNotEqual(parse_title(title.replace("v6.8.5-pf1", "v6.8.5-pf2"), RECIPES),
                            CANDIDATE)

    def test_parse_title_reads_only_request_titles(self):
        good = REBUILD.title()
        bad = {
            "Task 6's title, without tags or live_set":
                f"candidate testing repo kwin {KWIN} pf {PF} recipes {RECIPES} expect -",
            "two spaces": good.replace(" pf ", "  pf "),
            "a trailing space": good + " ",
            "a label missing": good.replace(" live 157 ", " 157 "),
            "a label renamed": good.replace(" live ", " set "),
            "another kind": good.replace("rebuild", "release", 1),
            "a short commit": good.replace(KWIN, KWIN[:12]),
            "a branch for the recipes": good.replace(f"recipes {RECIPES}", "recipes main"),
            "a tag that is no tag name": good.replace("v6.8.4-pf1", "-v6.8.4-pf1"),
            "live_set 0": good.replace("live 157", "live 0"),
            "live_set 0157": good.replace("live 157", "live 0157"),
            "a rebuild without live_set": good.replace("live 157", "live -"),
            "a candidate with live_set": CANDIDATE.title().replace("live -", "live 157"),
            "expect unsorted": good.replace("qt6-5compat=6.12.2 qt6-base=6.12.2",
                                            "qt6-base=6.12.2 qt6-5compat=6.12.2"),
            "expect with a pkgrel": good.replace("qt6-svg=6.12.2", "qt6-svg=6.12.2-1"),
            "expect empty": good.split(" expect ")[0] + " expect ",
            "- and more after expect": CANDIDATE.title() + " qt6-base=6.12.2",
            "a word after expect -": CANDIDATE.title() + " -",
        }
        self.assertEqual(parse_title(good, OTHER), REBUILD)
        for what, title in bad.items():
            with self.subTest(what):
                self.assertNotEqual(title, good)
                with self.assertRaises(ValueError):
                    parse_title(title, RECIPES)

    def test_build_request_is_what_build_yml_accepts(self):
        bad = {
            "a rebuild without live_set": lambda: replace(REBUILD, live_set=None),
            "a candidate with live_set": lambda: replace(CANDIDATE, live_set=157),
            "live_set 0": lambda: replace(REBUILD, live_set=0),
            "live_set as text": lambda: replace(REBUILD, live_set="157"),
            "another kind": lambda: replace(CANDIDATE, kind="release"),
            "another target": lambda: replace(CANDIDATE, target="core"),
            "another signing": lambda: replace(CANDIDATE, signing="owner"),
            "another fork repository": lambda: replace(
                CANDIDATE, kwin=replace(CANDIDATE.kwin, repo="someone/kwin")),
            "another Plasma Fusion repository": lambda: replace(
                CANDIDATE, pf=replace(CANDIDATE.pf, repo="someone/plasma-fusion")),
            "a short commit": lambda: replace(CANDIDATE, recipes=RECIPES[:12]),
            "recipes default": lambda: replace(CANDIDATE, recipes="default"),
            "an empty tag": lambda: with_tags(CANDIDATE, "", "v0.9.1"),
            "a tag with a space": lambda: with_tags(CANDIDATE, "v6.8.5-pf1", "v0.9 .1"),
            "expect with a pkgrel": lambda: replace(CANDIDATE, expect={"qt6-base": "6.12.2-1"}),
            "expect with no version": lambda: replace(CANDIDATE, expect={"qt6-base": ""}),
            "expect with a bad name": lambda: replace(CANDIDATE, expect={"qt6 base": "6.12.2"}),
        }
        for what, make in bad.items():
            with self.subTest(what):
                with self.assertRaises(ValueError):
                    make()


class ResolutionTest(unittest.TestCase):
    def test_ok_means_nothing_unsatisfied(self):
        self.assertTrue(Resolution(True, []).ok)
        self.assertEqual(Resolution(False, ["qt6-base=6.12.1"]).unsatisfied, ["qt6-base=6.12.1"])
        for ok, unsatisfied in ((True, ["qt6-base=6.12.1"]), (False, [])):
            with self.subTest(ok=ok), self.assertRaises(ValueError):
                Resolution(ok, unsatisfied)


if __name__ == "__main__":
    unittest.main()
