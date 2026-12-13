#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# publish-live.sh --repo OWNER/NAME --keys-dir DIR (--first | --previous N) OUTDIR: publish a
# signed set as the release live-<R>, GitHub's latest, over live-N, the live set the caller's gate
# verified under arch-repo-publish, or as the first. Exit status (--help explains each): 0
# published and verified; 2 refused or stopped before any published release changed; 5 the draft
# differs and stays a draft; 6 live-<R> may be published, but latest is not verified; 13
# published and verified, but a later step such as pruning failed.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
PYTHONPATH="$root" exec python -P -m arch_repo.live "$@"
