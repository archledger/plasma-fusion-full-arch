#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# check-rebuild.sh --repo OWNER/NAME --keys-dir DIR --inputs FILE --set N --run-url URL
#   [--server-root URL] SETDIR BASELINE
#
# Checks a Qt rebuild against the current live release and Arch's [extra] before any key is
# read, and writes the verified live baseline to BASELINE for sign-set.sh --live-baseline
# (arch_repo/livecheck.py says what it checks). Run as root, without ARCH_REPO_SIGNING_KEY, under
# the arch-repo-publish concurrency group. Exits 0 when the rebuild may be signed, 2 otherwise.
set -euo pipefail

root=$(cd "$(dirname "$0")/.." && pwd)
PYTHONPATH="$root" exec python -P -m arch_repo.livecheck "$@"
