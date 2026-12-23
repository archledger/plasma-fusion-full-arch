# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
"""Only an absent draft on an otherwise valid listing warrants another read."""

import unittest
from unittest.mock import call, patch

from arch_repo import live
from arch_repo.github import GhError


class DraftVisibility(unittest.TestCase):
    tag = "live-158"
    title = "Plasma Fusion full profile, set 158"
    draft = dict(id=42, tag_name=tag, name=title, draft=True, prerelease=False,
                 target_commitish="main")

    def test_sleep_only_between_misses(self):
        with patch.object(live, "release_list", side_effect=[[], [], [self.draft]]), \
                patch.object(live.time, "sleep") as sleep:
            result = live.wait_for_draft("releases", self.tag, self.title, {}, 10)
        self.assertEqual(result, self.draft)
        self.assertEqual(sleep.call_args_list, [call(10), call(10)])

    def test_errors_and_conflicts_after_a_miss_stop_immediately(self):
        for problem, error in [
            (GhError("unavailable"), GhError),
            ([self.draft, dict(self.draft, id=43)], ValueError),
            ([dict(self.draft, target_commitish="other")], live.DraftMismatch),
            ([dict(self.draft, draft=False)], live.Refused),
        ]:
            with self.subTest(problem=problem), \
                    patch.object(live, "release_list", side_effect=[[], problem, [self.draft]]), \
                    patch.object(live.time, "sleep") as sleep:
                with self.assertRaises(error):
                    live.wait_for_draft("releases", self.tag, self.title, {}, 10)
                sleep.assert_called_once_with(10)
