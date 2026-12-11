#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail

work=$1
ref=$(cat recipes.ref)
[[ $ref =~ ^[0-9a-f]{40}$ ]]
if [ "${2-}" != --vectors-only ]; then
  gh api -H 'Accept: application/vnd.github.raw+json' \
    "repos/archledger/plasma-fusion/contents/packaging/arch/full-repo/rules.sh?ref=$ref" \
    >"$work/rules.sh"
  python -c 'import pathlib, sys; sys.exit(
      pathlib.Path(sys.argv[1]).read_bytes() != pathlib.Path(sys.argv[2]).read_bytes()
  )' lib/rules.sh "$work/rules.sh"
  echo "  OK lib/rules.sh matches recipes.ref"
fi

# shellcheck source=lib/rules.sh
source lib/rules.sh
test "$(pf_pkgver_of_tag v6.8.4-pf2)" = 6.8.4.pf2
test "$(pf_pkgver_of_tag v6.8.4.1-pf1)" = 6.8.4.1.pf1
if pf_pkgver_of_tag v6.8.4-pf0 >/dev/null 2>&1; then exit 1; fi
test "$(pf_bound_words bluedevil 1 6.8.0 6.8.80)" = 'bluedevil>=1:6.8.0 bluedevil<1:6.8.80'
test "$(pf_bound_words plasma-nm 0 6.8.0 6.8.80)" = 'plasma-nm>=6.8.0 plasma-nm<6.8.80'
test "$(pf_conflict_word spectacle 1 6.8.80)" = 'spectacle>=1:6.8.80'
echo "  OK shared fork version and epoch vectors"
