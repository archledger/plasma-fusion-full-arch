#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Runs every shell test, tests/*-unit.sh, with bash from the top directory, each given a new empty
# scratch directory as its argument (removed afterwards), and exits 1 when any of them fails. The
# tests job of .github/workflows/checks.yml runs this in archlinux:base.
#
#   bash tests/run-shell-tests.sh
set -euo pipefail
cd "$(dirname "$0")/.."

scratch=$(mktemp -d)
trap 'rm -rf "$scratch"' EXIT

shopt -s nullglob
tests=(tests/*-unit.sh)
if [ "${#tests[@]}" -eq 0 ]; then
  echo "no shell tests (tests/*-unit.sh) yet"
  exit 0
fi

failed=()
for t in "${tests[@]}"; do
  name=$(basename "$t" .sh)
  echo "== $t"
  mkdir "$scratch/$name"
  bash "$t" "$scratch/$name" || failed+=("$t")
done

echo "shell tests: ${#tests[@]}, failed: ${#failed[@]}${failed[*]:+ (${failed[*]})}"
[ "${#failed[@]}" -eq 0 ]
