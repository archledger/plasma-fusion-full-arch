#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# bin/arch-versions.sh against a tiny real Arch mirror (tests/pacman-fixture.sh) that the real
# pacman syncs from a file:// URL, offline, in throwaway roots. A fake pacman, first on PATH,
# stands in for -Sl only where the output under test is one pacman does not write (malformed or
# duplicate lines). Run as root in archlinux:base (tests/run-shell-tests.sh), since pacman -Sy
# needs root; DIR is an empty scratch directory.
#
#   bash tests/arch-versions-unit.sh [DIR]
set -euo pipefail
TOP=$(cd "$(dirname "$0")/.." && pwd)
W=${1:-$(mktemp -d)}
mkdir -p "$W"
VERSIONS=$TOP/bin/arch-versions.sh
# shellcheck source=tests/pacman-fixture.sh
source "$TOP/tests/pacman-fixture.sh"

FAILED=()
CURRENT='' # the check running
fail() { echo "  FAIL $CURRENT: $*" >&2; FAILED+=("$CURRENT"); }

# The mirror: a name in more than one repository, epochs, a pkgrel with a dot, a provide and a
# group.
A=$W/arch
fixture_pkg "$(fixture_dir "$A" core)" glibc 2.42-1
fixture_pkg "$(fixture_dir "$A" core-testing)" glibc 2.43-1
E=$(fixture_dir "$A" extra)
fixture_pkg "$E" qt6-base 6.12.1-1
fixture_pkg "$E" bluedevil 1:6.8.4-1 group=plasma
fixture_pkg "$E" kdecoration 6.8.4-1.1 group=plasma
fixture_pkg "$E" plasma-workspace 1:6.8.4-2 group=plasma
fixture_pkg "$E" bash 5.3.20-1 provides=sh
fixture_pkg "$(fixture_dir "$A" extra-testing)" qt6-base 6.12.2-1
# Only in testing, as Frameworks are before they reach [extra].
fixture_pkg "$(fixture_dir "$A" extra-testing)" kconfig 6.33.0-1
fixture_pkg "$(fixture_dir "$A" kde-unstable)" plasma-workspace 1:6.8.90-1 group=plasma
fixture_mirror "$A"
ROOT=(--server-root "file://$A")

# run TAG ARGS...: bin/arch-versions.sh ARGS, stdout in $W/TAG.out and stderr in $W/TAG.err;
# RC is its exit status.
RC=0
run() {
  local tag=$1
  shift
  RC=0
  bash "$VERSIONS" "$@" >"$W/$tag.out" 2>"$W/$tag.err" || RC=$?
}
# expect TAG STATUS [LINE...]: the run TAG exited STATUS and printed exactly the LINEs (nothing
# at all without any).
expect() {
  local tag=$1 status=$2 want got
  shift 2
  want=$(if [ $# -gt 0 ]; then printf '%s\n' "$@"; fi; echo .)
  got=$(cat "$W/$tag.out"; echo .)
  [ "$RC" = "$status" ] || {
    fail "$tag: exit $RC, expected $status; stderr: $(cat "$W/$tag.err")"
    return 1
  }
  [ "$got" = "$want" ] || { fail "$tag: printed '${got%.}', expected '${want%.}'"; return 1; }
}

# One line per name, in the order asked, the upstream version: epoch kept, pkgrel dropped.
check_prints_upstream_versions() {
  run extra --target extra "${ROOT[@]}" kdecoration glibc bluedevil qt6-base plasma-workspace
  expect extra 0 'kdecoration 6.8.4' 'glibc 2.42' 'bluedevil 1:6.8.4' 'qt6-base 6.12.1' \
    'plasma-workspace 1:6.8.4' || return 0
  [ ! -s "$W/extra.err" ] || fail "an answer with a message: $(cat "$W/extra.err")"
  run one --target extra "${ROOT[@]}" qt6-base
  expect one 0 'qt6-base 6.12.1'
}

# The first of the target's repositories (bin/repos.sh's order) that has the name.
check_takes_the_targets_first_repository() {
  run testing --target testing "${ROOT[@]}" glibc qt6-base plasma-workspace
  expect testing 0 'glibc 2.43' 'qt6-base 6.12.2' 'plasma-workspace 1:6.8.4' || return 0
  run unstable --target kde-unstable "${ROOT[@]}" plasma-workspace qt6-base glibc
  expect unstable 0 'plasma-workspace 1:6.8.90' 'qt6-base 6.12.2' 'glibc 2.43'
}

# A name no repository of the target has exits 3 with nothing on stdout, also when another
# package provides it or a group has that name.
check_missing_name_exits_3() {
  local name
  for name in nosuch sh plasma kwin-fusion; do
    run "missing-$name" --target extra "${ROOT[@]}" qt6-base "$name"
    expect "missing-$name" 3 || continue
    grep -qw -- "$name" "$W/missing-$name.err" ||
      fail "the message does not name $name: $(cat "$W/missing-$name.err")"
  done
  # core-testing is not one of extra's repositories.
  run missing-testing --target extra "${ROOT[@]}" glibc
  expect missing-testing 0 'glibc 2.42'
}

check_allow_missing_prints_a_dash() {
  run allow --target extra --allow-missing "${ROOT[@]}" qt6-base nosuch sh plasma bluedevil
  expect allow 0 'qt6-base 6.12.1' 'nosuch -' 'sh -' 'plasma -' 'bluedevil 1:6.8.4' || return 0
  run allow-none --allow-missing --target extra "${ROOT[@]}" nosuch
  expect allow-none 0 'nosuch -'
}

# The watch's testing probe (arch_repo/gather.py, testing_versions): a name only in [extra] is
# answered from [extra] with --target testing, since testing falls through to the stable
# repository as pacman does.
check_testing_falls_through_to_extra() {
  run fallthrough --target testing --allow-missing "${ROOT[@]}" kdecoration qt6-base
  expect fallthrough 0 'kdecoration 6.8.4' 'qt6-base 6.12.2'
}

# The watch's [extra] probe: a package a testing-built candidate links that is only in testing
# is "NAME -" with --target extra and --allow-missing, exit 0, and testing has it.
check_allow_missing_names_a_testing_only_package() {
  run testing-only --target extra --allow-missing "${ROOT[@]}" kconfig qt6-base
  expect testing-only 0 'kconfig -' 'qt6-base 6.12.1' || return 0
  run testing-only-testing --target testing --allow-missing "${ROOT[@]}" kconfig
  expect testing-only-testing 0 'kconfig 6.33.0' || return 0
  run testing-only-strict --target extra "${ROOT[@]}" kconfig
  expect testing-only-strict 3
}

check_refuses_a_name_asked_twice() {
  run twice --target extra "${ROOT[@]}" qt6-base glibc qt6-base
  expect twice 3 || return 0
  run twice-missing --target extra --allow-missing "${ROOT[@]}" nosuch nosuch
  expect twice-missing 3
}

# Bad arguments are refused before pacman runs.
check_bad_arguments_exit_3() {
  local i=0 args
  local -a cases=(
    ''
    "--target extra"
    "--target extra ${ROOT[*]}"
    "--target extra --allow-missing"
    "qt6-base"
    "--target multilib qt6-base"
    "--target extra --target extra qt6-base"
    "--target"
    "--target extra -x"
    "--target extra a/b"
    "--target extra --frobnicate qt6-base"
    "--target extra --server-root http://example.invalid qt6-base"
    "--target extra --server-root file://$A --server-root file://$A qt6-base"
    "--target extra --server-root not-a-url qt6-base"
  )
  for args in "${cases[@]}"; do
    i=$((i + 1))
    # shellcheck disable=SC2086 # each case is its words
    run "args$i" $args
    expect "args$i" 3 || fail "arguments: '$args'"
    ! grep -q 'pacman -S' "$W/args$i.err" || fail "pacman ran for '$args': $(cat "$W/args$i.err")"
  done
  run args-space --target extra --server-root "file://$W/a b" qt6-base
  expect args-space 3 || return 0
  run args-empty --target extra "${ROOT[@]}" ''
  expect args-empty 3 || return 0
  run args-newline --target extra --server-root "file://$A"$'\n' qt6-base
  expect args-newline 3 || return 0
  grep -q 'pacman -S' "$W/args-space.err" "$W/args-empty.err" "$W/args-newline.err" &&
    fail "pacman ran for a bad server root or name"
}

check_unreachable_server_exits_3() {
  run noserver --target extra --server-root "file://$W/nowhere" qt6-base
  expect noserver 3 || return 0
  run noserver-allow --target extra --allow-missing --server-root "file://$W/nowhere" qt6-base
  expect noserver-allow 3 || return 0
  grep -q 'pacman -Sy failed' "$W/noserver.err" || fail "noserver: not refused at pacman -Sy"
  grep -q 'pacman -Sy failed' "$W/noserver-allow.err" ||
    fail "noserver-allow: not refused at pacman -Sy"
}

# pacman -Sy needs root; anyone else gets exit 3.
check_needs_root() {
  local rc=0
  setpriv --reuid=65534 --regid=65534 --clear-groups env TMPDIR=/tmp \
    bash "$VERSIONS" --target extra "${ROOT[@]}" qt6-base >"$W/user.out" 2>"$W/user.err" ||
    rc=$?
  [ "$rc" = 3 ] || fail "as nobody: exit $rc, expected 3"
  [ ! -s "$W/user.out" ] || fail "as nobody it printed: $(cat "$W/user.out")"
  grep -q 'needs root' "$W/user.err" || fail "message: $(cat "$W/user.err")"
}

check_leaves_no_files() {
  local t=$W/tmpdir left
  mkdir "$t"
  TMPDIR=$t bash "$VERSIONS" --target extra "${ROOT[@]}" qt6-base >/dev/null ||
    fail "ok run failed"
  TMPDIR=$t bash "$VERSIONS" --target extra "${ROOT[@]}" nosuch >/dev/null 2>&1 || true
  left=$(find "$t" -mindepth 1 -maxdepth 1 | paste -sd ' ')
  [ -z "$left" ] || fail "left $left"
}

# A fake pacman, first on PATH: -Sl prints what $FAKE scripts, everything else (-Sy) runs the
# real pacman against the fixture mirror.
FAKEBIN=$W/fakebin
FAKE=$W/fake
mkdir -p "$FAKEBIN" "$FAKE"
cat >"$FAKEBIN/pacman" <<'SH'
#!/bin/bash
# The tests' stand-in for pacman: a scripted -Sl, the real pacman otherwise.
set -euo pipefail
for a in "$@"; do
  if [ "$a" = -Sl ]; then
    cat "$FAKE/sl.out"
    cat "$FAKE/sl.err" >&2
    exit "$(cat "$FAKE/sl.rc")"
  fi
done
exec /usr/bin/pacman "$@"
SH
chmod 755 "$FAKEBIN/pacman"
# fake RC OUT [ERR]: what the fake -Sl prints and exits with.
fake() {
  printf '%s' "$2" >"$FAKE/sl.out"
  printf '%s' "${3-}" >"$FAKE/sl.err"
  echo "$1" >"$FAKE/sl.rc"
}
# run_fake TAG TARGET NAME...: arch-versions.sh with the fake pacman.
run_fake() {
  local tag=$1 target=$2
  shift 2
  RC=0
  FAKE=$FAKE PATH=$FAKEBIN:$PATH bash "$VERSIONS" --target "$target" "${ROOT[@]}" "$@" \
    >"$W/$tag.out" 2>"$W/$tag.err" || RC=$?
}

# Duplicate or malformed lines from pacman -Sl are never accepted: exit 3, nothing on stdout.
# A name in two of the target's repositories is not a duplicate: the earlier repository wins,
# whatever order the lines come in.
check_refuses_malformed_or_duplicate_output() {
  local core=$'core glibc 2.42-1\n' good=$'core glibc 2.42-1\nextra qt6-base 6.12.1-1\n' lines
  local i=0 q=$'extra qt6-base 6.12.1-1\n'
  [ "$(FAKE=$FAKE PATH=$FAKEBIN:$PATH command -v pacman)" = "$FAKEBIN/pacman" ] &&
    [ -x "$FAKEBIN/pacman" ] || { fail "the fake pacman is not the one on PATH"; return 0; }
  # The controls: the fake's answers come through, and a package nobody asked for may carry any
  # pkgver pacman accepts.
  fake 0 $'core glibc 2.42-1\nextra qt6-base 9.9-1\nextra odd 1.0@x-1\n'
  run_fake control extra qt6-base glibc
  expect control 0 'qt6-base 9.9' 'glibc 2.42' || return 0
  fake 0 $'core glibc 2.42-1\ncore-testing glibc 2.43-1\n'
  run_fake order testing glibc
  expect order 0 'glibc 2.43' || return 0
  # Each case is the rest of the listing after core's line.
  local -a cases=(
    'extra qt6-base 6.12.1'
    'extra qt6-base 6.12.1-1 [installed]'
    'extra qt6-base 6.12.1-1 '
    'extra qt6-base'
    'extra  qt6-base 6.12.1-1'
    'extra qt6-base 1:2:3-1'
    'extra qt6-base 6.12.1-x'
    'multilib qt6-base 6.12.1-1'
    "${q}extra qt6-base 6.12.1-1"
    "${q}extra qt6-base 6.12.2-1"
    "${q}extra foo 1-1"$'\nextra foo 1-1'
    "${q}extra bad/name 1-1"
    "$q"
  )
  for lines in "${cases[@]}"; do
    i=$((i + 1))
    fake 0 "$core$lines"$'\n'
    run_fake "bad$i" extra qt6-base glibc
    expect "bad$i" 3 || fail "lines: '$lines'"
  done
  fake 0 "$good" $'warning: x\n'
  run_fake stderr extra qt6-base
  expect stderr 3 || return 0
  fake 1 "$good" $'error: x\n'
  run_fake status extra qt6-base
  expect status 3
}

# Nothing here may touch the system's own pacman configuration or databases.
SYSTEM_BEFORE=$(find /etc/pacman.conf /var/lib/pacman -printf '%p %s %T@\n' 2>/dev/null | sort)
check_leaves_the_system_pacman_alone() {
  local after
  after=$(find /etc/pacman.conf /var/lib/pacman -printf '%p %s %T@\n' 2>/dev/null | sort)
  [ "$after" = "$SYSTEM_BEFORE" ] || fail "the system's pacman files changed"
}

CHECKS=(check_prints_upstream_versions check_takes_the_targets_first_repository
  check_missing_name_exits_3 check_allow_missing_prints_a_dash
  check_testing_falls_through_to_extra check_allow_missing_names_a_testing_only_package
  check_refuses_a_name_asked_twice
  check_bad_arguments_exit_3 check_unreachable_server_exits_3 check_needs_root
  check_leaves_no_files check_refuses_malformed_or_duplicate_output
  check_leaves_the_system_pacman_alone)
for c in "${CHECKS[@]}"; do
  CURRENT=$c before=${#FAILED[@]}
  "$c" || true # a check reports through fail; its status is not the verdict
  if [ "${#FAILED[@]}" = "$before" ]; then echo "  PASS $c"; fi
done
mapfile -t FAILED < <(printf '%s\n' "${FAILED[@]}" | sed '/^$/d' | sort -u)
if [ "${#FAILED[@]}" -gt 0 ]; then
  echo "arch-versions-unit: ${#FAILED[@]} failed: ${FAILED[*]}" >&2
  exit 1
fi
echo "arch-versions-unit: ok (${#CHECKS[@]} checks)"
