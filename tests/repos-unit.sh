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
# conf_with_core NAME LINE...: a copy of the container's pacman.conf, $W/NAME.conf, with each LINE
# added at the top of its [core] section.
conf_with_core() {
  local name=$1
  shift
  ADD=$(printf '%s\n' "$@") awk '{ print } /^\[core\][ \t]*$/ { print ENVIRON["ADD"] }' \
    /etc/pacman.conf >"$W/$name.conf"
  echo "$W/$name.conf"
}
# repo_lines CONF: the lines of CONF's repository sections, without headers, comments or blanks.
repo_lines() {
  awk '/^[ \t]*\[[^]]*\][ \t]*$/ { sec = $0; next }
    sec != "" && sec !~ /^[ \t]*\[options\]/ && !/^[ \t]*(#|$)/' "$1"
}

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

# Only [core]'s mirror lines (Include, Server) are copied into the target's repositories. A
# directive that belongs to one repository, such as Usage or a stricter SigLevel, is not, and the
# repositories read back with pacman's defaults and [options]' SigLevel.
check_copies_only_mirror_directives() {
  local c other r
  c=$(conf_with_core perrepo 'Usage = Search' 'SigLevel = PackageRequired DatabaseRequired')
  bash "$REPOS" testing "$c" || { fail "repos.sh testing exited $?"; return 0; }
  [ "$(repo_list "$c")" = "core-testing core extra-testing extra" ] ||
    fail "order: $(repo_list "$c")"
  other=$(repo_lines "$c" | grep -vE '^[ \t]*(Include|Server)[ \t]*=' || true)
  [ -z "$other" ] || fail "copied into the repositories: $(sort -u <<<"$other" | paste -sd ';')"
  for r in core-testing core extra-testing extra; do
    [ "$(pacman-conf -c "$c" --repo="$r" Usage)" = "$(pacman-conf --repo=extra Usage)" ] ||
      fail "$r's Usage is $(pacman-conf -c "$c" --repo="$r" Usage | paste -sd ' ')"
    [ "$(pacman-conf -c "$c" --repo="$r" SigLevel)" = "$(pacman-conf --repo=extra SigLevel)" ] ||
      fail "$r's SigLevel is $(pacman-conf -c "$c" --repo="$r" SigLevel | paste -sd ' ')"
  done
  [ "$(pacman-conf -c "$c" SigLevel)" = "$(pacman-conf SigLevel)" ] ||
    fail "[options]' SigLevel changed: $(pacman-conf -c "$c" SigLevel | paste -sd ' ')"
  [ "$(first_server "$c" extra-testing)" = "$(first_server /etc/pacman.conf extra |
    sed 's|/extra/os/|/extra-testing/os/|')" ] || fail "extra-testing's mirror is not core's"
}

# The mirror lines are kept as written (spacing included) and in their order.
check_keeps_mirror_lines_as_written() {
  local c=$W/written.conf server include='Include = /etc/pacman.d/mirrorlist'
  # shellcheck disable=SC2016 # $repo and $arch are pacman's, written literally
  server='  Server  =  https://mirror.example/$repo/os/$arch'
  printf '%s\n' '[options]' 'Architecture = x86_64' 'SigLevel = Required DatabaseOptional' '' \
    '[core]' "$server" 'Usage = Sync' "$include" >"$c"
  bash "$REPOS" extra "$c" || { fail "repos.sh extra exited $?"; return 0; }
  [ "$(repo_lines "$c")" = "$(printf '%s\n' "$server" "$include" "$server" "$include")" ] ||
    fail "repository lines: $(repo_lines "$c")"
  [ "$(first_server "$c" extra)" = "https://mirror.example/extra/os/x86_64" ] ||
    fail "extra's first server is $(first_server "$c" extra)"
}

# A [core] section without an Include or Server line gives no mirrors: refused, CONF unchanged.
check_refuses_core_without_mirrors() {
  local c=$W/nomirror.conf rc=0
  printf '%s\n' '[options]' 'Architecture = auto' '' '[core]' 'SigLevel = Never' 'Usage = All' \
    '' '[extra]' 'Include = /etc/pacman.d/mirrorlist' >"$c"
  cp "$c" "$W/nomirror.before"
  bash "$REPOS" testing "$c" 2>"$W/nomirror.err" || rc=$?
  [ "$rc" = 2 ] || fail "a [core] without mirrors exited $rc, not 2"
  grep -q 'no Include or Server line' "$W/nomirror.err" ||
    fail "message: $(cat "$W/nomirror.err")"
  same "$W/nomirror.before" "$c" || fail "the refusal changed $c"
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
  check_runs_again_with_another_target check_refuses_unknown_target_or_conf
  check_copies_only_mirror_directives check_keeps_mirror_lines_as_written
  check_refuses_core_without_mirrors)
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
