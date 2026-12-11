#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# bin/repos.sh against copies of the container's own /etc/pacman.conf, read back with pacman-conf:
# each target's repositories in the Arch wiki's order, each with the mirrors of the [core] section.
# Run in archlinux:base (tests/run-shell-tests.sh), which has pacman-conf and the default
# pacman.conf; DIR is an empty scratch directory.
#
#   bash tests/repos-unit.sh [DIR]
set -euo pipefail
TOP=$(cd "$(dirname "$0")/.." && pwd)
W=${1:-$(mktemp -d)}
mkdir -p "$W"
REPOS=$TOP/bin/repos.sh

FAILED=()
CURRENT='' # the check running
fail() { echo "  FAIL $CURRENT: $*" >&2; FAILED+=("$CURRENT"); }

# same FILE FILE: the two files hold the same bytes (archlinux:base has no cmp).
same() { [ "$(cat -- "$1"; echo .)" = "$(cat -- "$2"; echo .)" ]; }
# conf NAME: a fresh copy of the container's pacman.conf, $W/NAME.conf.
conf() { cp /etc/pacman.conf "$W/$1.conf"; echo "$W/$1.conf"; }
# repo_list CONF: its repositories, as pacman reads them, on one line.
repo_list() { pacman-conf -c "$1" --repo-list | paste -sd ' '; }
# order TARGET EXPECTED: repos.sh TARGET on a fresh copy gives EXPECTED.
order() {
  local c got
  c=$(conf "$1")
  bash "$REPOS" "$1" "$c" || { fail "repos.sh $1 exited $?"; return 1; }
  got=$(repo_list "$c")
  [ "$got" = "$2" ] || { fail "$1: '$got', expected '$2'"; return 1; }
}
# first_server CONF REPO: the first mirror pacman would use for REPO.
first_server() { pacman-conf -c "$1" --repo="$2" Server | sed -n 1p; }

check_order_extra() {
  order extra "core extra"
}

check_order_testing() {
  local core testing
  order testing "core-testing core extra-testing extra" || return 0
  # A testing repository gets [core]'s mirrors, where $repo expands to its own name.
  core=$(first_server "$W/testing.conf" core)
  testing=$(first_server "$W/testing.conf" extra-testing)
  [[ $core == */core/os/* ]] || { fail "core's first server is '$core'"; return 0; }
  [ "$testing" = "${core%/core/os/*}/extra-testing/os/${core##*/core/os/}" ] ||
    fail "extra-testing's first server is '$testing', not core's mirror ($core)"
}

check_order_kde_unstable() {
  order kde-unstable "kde-unstable core-testing core extra-testing extra"
}

# Another target on a stamped file replaces the list, so the script can run again.
check_runs_again_with_another_target() {
  local c got
  c=$(conf again)
  if ! bash "$REPOS" kde-unstable "$c" || ! bash "$REPOS" extra "$c"; then
    fail "repos.sh failed"
    return 0
  fi
  got=$(repo_list "$c")
  [ "$got" = "core extra" ] || fail "kde-unstable then extra gives '$got'"
  grep -q '^\[options\]' "$c" || fail "[options] is gone"
  [ "$(pacman-conf -c "$c" Architecture)" = "$(pacman-conf Architecture)" ] ||
    fail "[options] changed: Architecture $(pacman-conf -c "$c" Architecture)"
}

check_refuses_unknown_target_or_conf() {
  local c rc=0
  c=$(conf refuse)
  bash "$REPOS" multilib "$c" 2>"$W/refuse.err" || rc=$?
  [ "$rc" = 2 ] || fail "target multilib exited $rc, not 2"
  same /etc/pacman.conf "$c" || fail "a refused target changed the file"
  printf '[options]\nArchitecture = auto\n' >"$W/nocore.conf"
  rc=0
  bash "$REPOS" extra "$W/nocore.conf" 2>"$W/nocore.err" || rc=$?
  [ "$rc" = 2 ] || fail "a pacman.conf without [core] exited $rc, not 2"
  grep -q 'no \[core\] section' "$W/nocore.err" || fail "message: $(cat "$W/nocore.err")"
}

CHECKS=(check_order_extra check_order_testing check_order_kde_unstable
  check_runs_again_with_another_target check_refuses_unknown_target_or_conf)
for c in "${CHECKS[@]}"; do
  CURRENT=$c before=${#FAILED[@]}
  "$c" || true # a check reports through fail; its status is not the verdict
  if [ "${#FAILED[@]}" = "$before" ]; then echo "  PASS $c"; fi
done
mapfile -t FAILED < <(printf '%s\n' "${FAILED[@]}" | sed '/^$/d' | sort -u)
if [ "${#FAILED[@]}" -gt 0 ]; then
  echo "repos-unit: ${#FAILED[@]} failed: ${FAILED[*]}" >&2
  exit 1
fi
echo "repos-unit: ok (${#CHECKS[@]} checks)"
