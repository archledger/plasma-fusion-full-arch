#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# bin/resolve.sh against tiny real repositories (tests/pacman-fixture.sh): the real pacman syncs
# and resolves them from file:// URLs, offline, in throwaway roots. A fake pacman, first on PATH,
# stands in only where pacman itself cannot produce the output under test (conflict-shaped or
# unexpected lines). Run as root in archlinux:base (tests/run-shell-tests.sh), since pacman -Sy
# needs root; DIR is an empty scratch directory.
#
#   bash tests/resolve-unit.sh [DIR]
set -euo pipefail
TOP=$(cd "$(dirname "$0")/.." && pwd)
W=${1:-$(mktemp -d)}
mkdir -p "$W"
RESOLVE=$TOP/bin/resolve.sh
# shellcheck source=tests/pacman-fixture.sh
source "$TOP/tests/pacman-fixture.sh"

FAILED=()
CURRENT='' # the check running
fail() { echo "  FAIL $CURRENT: $*" >&2; FAILED+=("$CURRENT"); }

# The fixtures. Arch's mirror (file://$W/arch) at Qt 6.12.1, with 6.12.2 in extra-testing; a
# second mirror (file://$W/arch69) whose extra has moved to Plasma 6.9.
A=$W/arch
fixture_pkg "$(fixture_dir "$A" core)" glibc 2.42-1
E=$(fixture_dir "$A" extra)
fixture_pkg "$E" qt6-base 6.12.1-1 depend=glibc
fixture_pkg "$E" qt6-declarative 6.12.1-1 depend=qt6-base
fixture_pkg "$E" kwin 6.8.4-1 depend=qt6-base group=plasma
fixture_pkg "$E" plasma-workspace 1:6.8.4-1 depend=kwin depend=qt6-declarative group=plasma
fixture_pkg "$E" bluedevil 1:6.9.0-1 group=plasma
# A provider whose own dependency is gone.
fixture_pkg "$E" bar 2-1 provides=libbar.so=2-64 depend=libgone.so=1-64
# Names that [NAME] also has, with other dependencies: extra's twin cannot install, its twin2 can.
fixture_pkg "$E" twin 1-1 depend=arch-only-missing
fixture_pkg "$E" twin2 2-1 depend=glibc
fixture_pkg "$(fixture_dir "$A" extra-testing)" qt6-base 6.12.2-1 depend=glibc
fixture_pkg "$(fixture_dir "$A" extra-testing)" qt6-declarative 6.12.2-1 depend=qt6-base
fixture_mirror "$A"
# A third mirror (file://$W/arch612) whose extra has moved to Qt 6.12.2.
A612=$W/arch612
fixture_pkg "$(fixture_dir "$A612" core)" glibc 2.42-1
E612=$(fixture_dir "$A612" extra)
fixture_pkg "$E612" qt6-base 6.12.2-1 depend=glibc
fixture_pkg "$E612" qt6-declarative 6.12.2-1 depend=qt6-base
fixture_pkg "$E612" kwin 6.8.4-1 depend=qt6-base group=plasma
fixture_pkg "$E612" plasma-workspace 1:6.8.4-1 depend=kwin depend=qt6-declarative group=plasma
fixture_mirror "$A612"
A69=$W/arch69
fixture_pkg "$(fixture_dir "$A69" core)" glibc 2.42-1
fixture_pkg "$(fixture_dir "$A69" extra)" qt6-base 6.12.1-1 depend=glibc
fixture_pkg "$(fixture_dir "$A69" extra)" plasma-workspace 1:6.9.0-1 depend=qt6-base
fixture_mirror "$A69"

# set DIR QT [SKIP]: a set built against Qt QT in DIR, all but package SKIP: kwin-fusion and two
# Plasma Fusion packages pinning their Qt modules, and the metapackage pinning them and holding
# plasma-workspace in the 6.8 series.
set_repo() {
  local dir=$1 qt=$2 skip=${3-} k=6.8.4.pf1-157 p=0.9.1-157
  [ "$skip" = kwin-fusion ] ||
    fixture_pkg "$dir" kwin-fusion "$k" "depend=qt6-base=$qt" depend=glibc \
      provides=kwin=6.8.4 conflict=kwin
  [ "$skip" = plasma-fusion ] ||
    fixture_pkg "$dir" plasma-fusion "$p" "depend=qt6-declarative=$qt" "depend=kwin-fusion=$k"
  [ "$skip" = plasma-fusion-style ] ||
    fixture_pkg "$dir" plasma-fusion-style "$p" "depend=qt6-base=$qt" "depend=plasma-fusion=$p"
  fixture_pkg "$dir" plasma-fusion-full "$k" "depend=kwin-fusion=$k" "depend=plasma-fusion=$p" \
    "depend=plasma-fusion-style=$p" 'depend=plasma-workspace>=1:6.8.0' \
    'depend=plasma-workspace<1:6.8.80' 'conflict=bluedevil>=1:6.8.80'
}
# live: built against Qt 6.12.0, which Arch has left.
set_repo "$W/live" 6.12.0
fixture_db "$W/live" plasma-fusion-full
# c160: rebuilt against 6.12.1, plus packages for single cases.
set_repo "$W/fresh" 6.12.1
fixture_pkg "$W/fresh" conflicted 1-1 depend=bluedevil 'conflict=bluedevil>=1:6.8.80'
fixture_pkg "$W/fresh" uses-bar 1-1 depend=libbar.so=2-64
fixture_pkg "$W/fresh" ahead 1-1 depend=qt6-base=6.12.2
fixture_pkg "$W/fresh" held 1-1 'depend=plasma-workspace>=1:6.8.0' \
  'depend=plasma-workspace<1:6.8.80'
fixture_db "$W/fresh" c160
# ahead: a set built against testing's Qt 6.12.2.
set_repo "$W/ahead" 6.12.2
fixture_db "$W/ahead" c161
# The watch resolves a candidate set from its own set-<R>.db, saved as c<R>.db alone in a new
# directory (arch_repo/gather.py): here sets 160 and 161 as the candidates release holds them.
mkdir "$W/watch160" "$W/watch161"
cp "$W/fresh/c160.db.tar.gz" "$W/watch160/c160.db"
cp "$W/ahead/c161.db.tar.gz" "$W/watch161/c161.db"
# broken: live without plasma-fusion-style; pinned: live's kwin-fusion at another pkgrel.
set_repo "$W/broken" 6.12.0 plasma-fusion-style
fixture_db "$W/broken" broken
set_repo "$W/pinned" 6.12.1 kwin-fusion
fixture_pkg "$W/pinned" kwin-fusion 6.8.4.pf1-158 depend=qt6-base=6.12.1
fixture_db "$W/pinned" pinned
# A repository-signed set has NAME.db.sig, by a key the throwaway keyring does not hold.
# SigLevel = Never on [NAME] reads past it; Arch's DatabaseOptional default would refuse it.
for sig in live/plasma-fusion-full fresh/c160; do
  echo 'a signature nobody here can check' >"$W/$sig.db.sig"
done

# full: [NAME]'s own twin (installs) and twin2 (cannot), and a package depending on each.
fixture_pkg "$W/full" twin 1-1 depend=glibc
fixture_pkg "$W/full" twin2 2-1 depend=set-only-missing
fixture_pkg "$W/full" uses-twin 1-1 depend=twin
fixture_pkg "$W/full" uses-twin2 1-1 depend=twin2
fixture_db "$W/full" full
# crafted: dependencies that are not dependency strings but would read as pacman arguments, an
# option and a repository-qualified target.
fixture_pkg "$W/crafted" dash-dep 1-1 depend=--dbpath=/x
fixture_pkg "$W/crafted" slash-dep 1-1 depend=core/glibc
fixture_db "$W/crafted" crafted

LIVE=(--repo "plasma-fusion-full=file://$W/live" --server-root "file://$A")
FRESH=(--repo "c160=file://$W/fresh" --server-root "file://$A")

# run TAG ARGS...: bin/resolve.sh ARGS, stdout in $W/TAG.out and stderr in $W/TAG.err; RC is
# its exit status.
RC=0
run() {
  local tag=$1
  shift
  RC=0
  bash "$RESOLVE" "$@" >"$W/$tag.out" 2>"$W/$tag.err" || RC=$?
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
# classify TAG: arch_repo.versions.classify of the run's unsatisfied entries, with the fixtures'
# pins.
classify() {
  sed 's/^unsatisfied //' "$W/$1.out" | PYTHONPATH=$TOP python -P -c '
import sys
from arch_repo.versions import classify
pins = {"qt_modules": ["qt6-base", "qt6-declarative"], "plasma_deps": ["plasma-workspace"],
        "plasma_held_depends": ["plasma-workspace"], "plasma_held_conflicts": ["bluedevil"]}
print(classify(sys.stdin.read().splitlines(), pins))'
}

check_resolves_ok() {
  run ok --target extra "${FRESH[@]}" plasma-fusion-full
  expect ok 0 ok || return 0
  # A package of Arch's own, with [NAME] present.
  run ok-arch --target extra "${FRESH[@]}" plasma-workspace
  expect ok-arch 0 ok
}

# A pure Qt move: pacman also reports every dependency on a package whose own Qt pin failed
# (kwin-fusion=…, plasma-fusion=…). Only the root causes remain, each once, and they classify as
# a Qt move.
check_qt_move_reports_only_the_qt_pins() {
  run qt --target extra "${LIVE[@]}" plasma-fusion-full
  expect qt 0 'unsatisfied qt6-base=6.12.0' 'unsatisfied qt6-declarative=6.12.0' || return 0
  [ ! -s "$W/qt.err" ] || fail "an answer with a message: $(cat "$W/qt.err")"
  [ "$(classify qt)" = qt ] || fail "classify gives '$(classify qt)', not qt"
}

# A set package missing from the database, or there at another pkgrel, has no satisfier: it is
# reported, beside the Qt pins, and the failure is not a Qt move.
check_keeps_a_dependency_nothing_satisfies() {
  run missing --target extra --repo "broken=file://$W/broken" --server-root "file://$A" \
    plasma-fusion-full
  expect missing 0 'unsatisfied qt6-base=6.12.0' 'unsatisfied qt6-declarative=6.12.0' \
    'unsatisfied plasma-fusion-style=0.9.1-157' || return 0
  [ "$(classify missing)" = other ] || fail "classify gives '$(classify missing)', not other"
  run pinned --target extra --repo "pinned=file://$W/pinned" --server-root "file://$A" \
    plasma-fusion-full
  expect pinned 0 'unsatisfied kwin-fusion=6.8.4.pf1-157'
}

# The satisfier is pacman's own, provides included: libbar.so=2-64 is bar's, and bar fails only
# on libgone.so.
check_drops_a_failed_provider() {
  run provider --target extra "${FRESH[@]}" uses-bar
  expect provider 0 'unsatisfied libgone.so=1-64'
}

# Plasma 6.9 in extra: the held bound is unsatisfied, a series move.
check_reports_a_series_move() {
  run series --target extra --repo "c160=file://$W/fresh" --server-root "file://$A69" held
  expect series 0 'unsatisfied plasma-workspace<1:6.8.80' || return 0
  [ "$(classify series)" = series ] || fail "classify gives '$(classify series)', not series"
}

# The target's repositories, in repos.sh's order: extra-testing's Qt satisfies a testing build.
check_uses_the_targets_repositories() {
  run ahead-extra --target extra "${FRESH[@]}" ahead
  expect ahead-extra 0 'unsatisfied qt6-base=6.12.2' || return 0
  run ahead-testing --target testing "${FRESH[@]}" ahead
  expect ahead-testing 0 ok
}

# The watch's candidate input: set-<R>.db as c<R>.db in a file:// directory. A set pinned to Qt
# 6.12.1 resolves against an [extra] at 6.12.1, and is unsatisfied on its pins against an [extra]
# that has moved to 6.12.2.
check_resolves_a_candidate_from_its_set_db() {
  local repo=(--repo "c160=file://$W/watch160")
  [ -f "$W/watch160/c160.db" ] && [ ! -L "$W/watch160/c160.db" ] ||
    { fail "c160.db is not a regular file"; return 0; }
  run set-db --target extra "${repo[@]}" --server-root "file://$A" plasma-fusion-full
  expect set-db 0 ok || return 0
  run set-db-moved --target extra "${repo[@]}" --server-root "file://$A612" plasma-fusion-full
  expect set-db-moved 0 'unsatisfied qt6-base=6.12.1' 'unsatisfied qt6-declarative=6.12.1'
}

# The watch's testing input: a set built against testing's Qt is unsatisfied in [extra] until
# [extra] has that Qt, and resolves against testing meanwhile.
check_resolves_a_testing_built_candidate() {
  local repo=(--repo "c161=file://$W/watch161")
  run ahead-set-extra --target extra "${repo[@]}" --server-root "file://$A" plasma-fusion-full
  expect ahead-set-extra 0 'unsatisfied qt6-base=6.12.2' 'unsatisfied qt6-declarative=6.12.2' ||
    return 0
  run ahead-set-testing --target testing "${repo[@]}" --server-root "file://$A" \
    plasma-fusion-full
  expect ahead-set-testing 0 ok || return 0
  run ahead-set-moved --target extra "${repo[@]}" --server-root "file://$A612" plasma-fusion-full
  expect ahead-set-moved 0 ok
}

# pacman 7.1's print mode skips its conflict checks (pacman.c sets ALPM_TRANS_FLAG_NOCONFLICTS
# for --print): a package that depends on bluedevil 1:6.9.0 and conflicts with
# bluedevil>=1:6.8.80 resolves. This pins pacman's behaviour: if it ever reported the conflict,
# resolve.sh would refuse the unexpected line (exit 3) and this check would fail.
check_print_mode_skips_conflicts() {
  run conflicted --target extra "${FRESH[@]}" conflicted
  expect conflicted 0 ok
}

check_missing_package_exits_3() {
  run nosuch --target extra "${FRESH[@]}" nosuch
  expect nosuch 3
}

check_unreachable_server_exits_3() {
  local tag
  run noserver --target extra --repo "c160=file://$W/fresh" --server-root "file://$W/nowhere" \
    plasma-fusion-full
  expect noserver 3 || return 0
  run norepo --target extra --repo "c160=file://$W/nowhere" --server-root "file://$A" \
    plasma-fusion-full
  expect norepo 3 || return 0
  # A repository whose database is not NAME.db.
  run wrongname --target extra --repo "other=file://$W/fresh" --server-root "file://$A" \
    plasma-fusion-full
  expect wrongname 3 || return 0
  for tag in noserver norepo wrongname; do
    grep -q 'pacman -Sy failed' "$W/$tag.err" || fail "$tag: not refused at pacman -Sy"
  done
}

# Bad arguments are refused before pacman runs, each with a package and repositories that would
# otherwise resolve.
check_bad_arguments_exit_3() {
  local i=0 args u=c160=file://$W/fresh p=plasma-fusion-full s=--server-root=file://$A
  local -a cases=(
    ''
    "--repo $u $p"
    "--target multilib --repo $u $p"
    "--target extra --repo $u"
    "--target extra --repo $u $p $p"
    "--target extra --target extra --repo $u $p"
    "--target extra --repo $u --repo c161=file://$W/fresh $p"
    "--target extra $p"
    "--target extra --repo c160 $p"
    "--target extra --repo =file://$W/fresh $p"
    "--target extra --repo core=file://$W/fresh $p"
    "--target extra --repo extra-testing=file://$W/fresh $p"
    "--target extra --repo local=file://$W/fresh $p"
    "--target extra --repo options=file://$W/fresh $p"
    "--target extra --repo -x=file://$W/fresh $p"
    "--target extra --repo c160=http://example.invalid/x $p"
    "--target extra --repo c160=ftp://example.invalid/x $p"
    "--target extra --repo c160=file://$W/fresh#x $p"
    "--target extra --repo c160= $p"
    "--target extra --repo $u --server-root http://example.invalid $p"
    "--target extra --repo $u --server-root not-a-url $p"
    "--target extra --repo $u --server-root file://$A --server-root file://$A $p"
    "--target extra --repo $u -x"
    "--target extra --repo $u a/b"
    "--target extra --repo $u --frobnicate $p"
    "--target extra --repo $u $s $p"
  )
  for args in "${cases[@]}"; do
    i=$((i + 1))
    # shellcheck disable=SC2086 # each case is its words
    run "args$i" $args
    expect "args$i" 3 || fail "arguments: '$args'"
    ! grep -q 'pacman -S' "$W/args$i.err" || fail "pacman ran for '$args': $(cat "$W/args$i.err")"
  done
  # Whitespace or a newline in a URL would reach pacman.conf.
  run args-space --target extra --repo "c160=file://$W/fr esh" --server-root "file://$A" "$p"
  expect args-space 3 || return 0
  run args-newline --target extra --repo "$u"$'\nUsage = All' --server-root "file://$A" "$p"
  expect args-newline 3 || return 0
  run args-root --target extra --repo "$u" --server-root "file://$A"$'\n' "$p"
  expect args-root 3 || return 0
  grep -q 'pacman -S' "$W/args-space.err" "$W/args-newline.err" "$W/args-root.err" &&
    fail "pacman ran for a URL with whitespace"
  # The control: these repositories and package resolve.
  run args-control --target extra --repo "$u" --server-root "file://$A" "$p"
  expect args-control 0 ok
}

# pacman -Sy needs root; anyone else gets exit 3.
check_needs_root() {
  local rc=0
  setpriv --reuid=65534 --regid=65534 --clear-groups env TMPDIR=/tmp \
    bash "$RESOLVE" --target extra "${FRESH[@]}" plasma-fusion-full >"$W/user.out" \
    2>"$W/user.err" || rc=$?
  [ "$rc" = 3 ] || fail "as nobody: exit $rc, expected 3"
  [ ! -s "$W/user.out" ] || fail "as nobody it printed: $(cat "$W/user.out")"
  grep -q 'needs root' "$W/user.err" || fail "message: $(cat "$W/user.err")"
}

# The throwaway root goes, whether the probe answers or fails.
check_leaves_no_files() {
  local t=$W/tmpdir left
  mkdir "$t"
  TMPDIR=$t bash "$RESOLVE" --target extra "${FRESH[@]}" plasma-fusion-full >/dev/null ||
    fail "ok run failed"
  TMPDIR=$t bash "$RESOLVE" --target extra "${FRESH[@]}" nosuch >/dev/null 2>&1 || true
  left=$(find "$t" -mindepth 1 -maxdepth 1 | paste -sd ' ')
  [ -z "$left" ] || fail "left $left"
}

# [NAME] comes before the target's repositories, as users and the candidate trials configure
# it: pacman takes a dependency's exact name from the first repository that has it, so [NAME]'s
# twin is the one resolved, whether it installs (twin) or not (twin2).
check_puts_the_extra_repository_first() {
  run first --target extra --repo "full=file://$W/full" --server-root "file://$A" uses-twin
  expect first 0 ok || return 0
  run first2 --target extra --repo "full=file://$W/full" --server-root "file://$A" uses-twin2
  expect first2 0 'unsatisfied set-only-missing'
}

# A logging pacman, first on PATH: it writes each call's arguments, one per line, to a new file
# in $LOG and runs the real pacman.
LOGBIN=$W/logbin
mkdir -p "$LOGBIN"
cat >"$LOGBIN/pacman" <<'SH'
#!/bin/bash
# The tests' logging pacman: records the arguments, then runs the real one.
set -euo pipefail
printf '%s\n' "$@" >"$(mktemp "$LOG/call.XXXXXX")"
exec /usr/bin/pacman "$@"
SH
chmod 755 "$LOGBIN/pacman"
# run_logged TAG ARGS...: run TAG ARGS with the logging pacman, its calls in $W/log-TAG.
run_logged() {
  local tag=$1
  shift
  mkdir "$W/log-$tag"
  RC=0
  LOG=$W/log-$tag PATH=$LOGBIN:$PATH bash "$RESOLVE" "$@" >"$W/$tag.out" 2>"$W/$tag.err" ||
    RC=$?
}

# Every target reaches pacman after "--", so none can read as an option.
check_passes_targets_after_double_dash() {
  local f n=0 sp=0 sat=0
  local -a args
  [ "$(LOG=x PATH=$LOGBIN:$PATH command -v pacman)" = "$LOGBIN/pacman" ] &&
    [ -x "$LOGBIN/pacman" ] || { fail "the logging pacman is not the one on PATH"; return 0; }
  run_logged dashes --target extra "${LIVE[@]}" plasma-fusion-full
  expect dashes 0 'unsatisfied qt6-base=6.12.0' 'unsatisfied qt6-declarative=6.12.0' || return 0
  for f in "$W"/log-dashes/call.*; do
    n=$((n + 1))
    mapfile -t args <"$f"
    case " ${args[*]} " in
      *" -Sp "*) sp=$((sp + 1)) ;;
      *" -Sddp "*) sat=$((sat + 1)) ;;
      *) continue ;;
    esac
    [ "${args[-2]}" = -- ] || fail "a call without -- before its target: ${args[*]}"
  done
  [ "$sp" = 1 ] && [ "$sat" -ge 2 ] || fail "logged $n calls, $sp -Sp and $sat -Sddp"
}

# A dependency pacman reports that is not a dependency string (arch_repo/versions.py parse_dep)
# exits 3 before it reaches pacman: no call receives it.
check_refuses_a_crafted_dependency() {
  local pkg dep
  for pkg in dash-dep slash-dep; do
    [ "$pkg" = dash-dep ] && dep=--dbpath=/x || dep=core/glibc
    run_logged "$pkg" --target extra --repo "crafted=file://$W/crafted" \
      --server-root "file://$A" "$pkg"
    expect "$pkg" 3 || continue
    grep -qF -- "$dep" "$W/$pkg.err" || fail "$pkg: the message does not name $dep"
    ! grep -rqxF -- "$dep" "$W/log-$pkg" || fail "$pkg: pacman was given $dep"
    ls "$W/log-$pkg"/call.* >/dev/null 2>&1 || fail "$pkg: no pacman call logged"
  done
}

# A fake pacman, first on PATH: -Sp and -Sddp print what $FAKE scripts, everything else (-Sy)
# runs the real pacman. Each FAKE run uses the c160 fixtures, so only the scripted output varies.
FAKEBIN=$W/fakebin
FAKE=$W/fake
mkdir -p "$FAKEBIN" "$FAKE"
cat >"$FAKEBIN/pacman" <<'SH'
#!/bin/bash
# The tests' stand-in for pacman: scripted -Sp and -Sddp, the real pacman otherwise.
set -euo pipefail
for a in "$@"; do
  case $a in
    -Sp)
      cat "$FAKE/sp.out"
      cat "$FAKE/sp.err" >&2
      exit "$(cat "$FAKE/sp.rc")"
      ;;
    -Sddp)
      dep=${*: -1}
      while IFS='|' read -r d rc out err; do
        if [ "$d" = "$dep" ]; then printf '%b' "$out"; printf '%b' "$err" >&2; exit "$rc"; fi
      done <"$FAKE/sat"
      echo "error: target not found: $dep" >&2
      exit 1
      ;;
  esac
done
exec /usr/bin/pacman "$@"
SH
chmod 755 "$FAKEBIN/pacman"
DEPS_ERROR='error: failed to prepare transaction (could not satisfy dependencies)'
# fake RC OUT ERR [SAT...]: what the fake pacman's -Sp prints and exits with, and what its
# -Sddp DEP does, each SAT "DEP|STATUS|STDOUT|STDERR" with printf %b escapes (a DEP without one
# is "target not found").
fake() {
  printf '%s' "$2" >"$FAKE/sp.out"
  printf '%s' "$3" >"$FAKE/sp.err"
  echo "$1" >"$FAKE/sp.rc"
  shift 3
  if [ $# -gt 0 ]; then printf '%s\n' "$@"; fi >"$FAKE/sat"
}
# run_fake TAG: resolve.sh c160's plasma-fusion-full with the fake pacman.
run_fake() {
  RC=0
  FAKE=$FAKE PATH=$FAKEBIN:$PATH bash "$RESOLVE" --target extra "${FRESH[@]}" \
    plasma-fusion-full >"$W/$1.out" 2>"$W/$1.err" || RC=$?
}
u() { printf ":: unable to satisfy dependency '%s' required by %s\n" "$1" "$2"; }

# Anything pacman prints that is neither its list nor an unsatisfied dependency exits 3: a
# conflict (which print mode does not check today), an unknown or extra line, a list without
# PKG, no messages, a cascade with no root cause, an ambiguous satisfier, another status.
check_refuses_unexpected_output() {
  [ "$(FAKE=$FAKE PATH=$FAKEBIN:$PATH command -v pacman)" = "$FAKEBIN/pacman" ] &&
    [ -x "$FAKEBIN/pacman" ] || { fail "the fake pacman is not the one on PATH"; return 0; }
  # The control: the fake's scripted cascade is filtered like the real one.
  fake 1 "$(u qt6-base=6.12.0 kwin-fusion)"$'\n'"$(u kwin-fusion=1-1 p)"$'\n' "$DEPS_ERROR"$'\n' \
    'kwin-fusion=1-1|0|kwin-fusion\n|'
  run_fake control
  expect control 0 'unsatisfied qt6-base=6.12.0' || return 0
  # pacman 7.1's conflict output (src/pacman/sync.c, sync_prepare_execute), had it run.
  local conflict_err=$'error: unresolvable package conflicts detected\n'
  conflict_err+=$'error: failed to prepare transaction (conflicting dependencies)\n'
  fake 1 $':: a-1 and b-1 are in conflict (b>=1)\n' "$conflict_err"
  run_fake conflict
  expect conflict 3 || return 0
  fake 1 "$(u x p)"$'\n:: p-1 and q-1 are in conflict\n' "$DEPS_ERROR"$'\n'
  run_fake mixed
  expect mixed 3 || return 0
  fake 1 "$(u x p)"$'\n' $'warning: something\n'"$DEPS_ERROR"$'\n'
  run_fake extra-err
  expect extra-err 3 || return 0
  fake 1 "$(u x p)"$'\n'":: installing a (1-1) breaks dependency 'x' required by p"$'\n' \
    "$DEPS_ERROR"$'\n'
  run_fake breaks
  expect breaks 3 || return 0
  fake 1 '' "$DEPS_ERROR"$'\n'
  run_fake no-messages
  expect no-messages 3 || return 0
  fake 0 $'glibc 2.42-1\n' ''
  run_fake not-listed
  expect not-listed 3 || return 0
  fake 0 $'plasma-fusion-full 6.8.4.pf1-157\n' $'warning: x\n'
  run_fake ok-with-stderr
  expect ok-with-stderr 3 || return 0
  fake 0 $'plasma-fusion-full  6.8.4.pf1-157\n' ''
  run_fake ok-malformed
  expect ok-malformed 3 || return 0
  fake 1 "$(u a b)"$'\n'"$(u b a)"$'\n' "$DEPS_ERROR"$'\n' 'a|0|a\n|' 'b|0|b\n|'
  run_fake all-cascade
  expect all-cascade 3 || return 0
  # -Sddp: two satisfiers, a satisfier beside "not found", a warning, another error or status.
  local sat i=0
  for sat in 'x|0|y\nz\n|' 'x|1|y\n|error: target not found: x\n' 'x|0|y\n|warning: w\n' \
    'x|1||error: something else\n' 'x|2||'; do
    i=$((i + 1))
    fake 1 "$(u x p)"$'\n' "$DEPS_ERROR"$'\n' "$sat"
    run_fake "sat$i"
    expect "sat$i" 3 || fail "-Sddp: '$sat'"
  done
  fake 2 '' ''
  run_fake status-2
  expect status-2 3
}

# Nothing here may touch the system's own pacman configuration or databases.
SYSTEM_BEFORE=$(find /etc/pacman.conf /var/lib/pacman -printf '%p %s %T@\n' 2>/dev/null | sort)
check_leaves_the_system_pacman_alone() {
  local after
  after=$(find /etc/pacman.conf /var/lib/pacman -printf '%p %s %T@\n' 2>/dev/null | sort)
  [ "$after" = "$SYSTEM_BEFORE" ] || fail "the system's pacman files changed"
}

CHECKS=(check_resolves_ok check_qt_move_reports_only_the_qt_pins
  check_keeps_a_dependency_nothing_satisfies check_drops_a_failed_provider
  check_reports_a_series_move check_uses_the_targets_repositories
  check_resolves_a_candidate_from_its_set_db check_resolves_a_testing_built_candidate
  check_print_mode_skips_conflicts check_missing_package_exits_3
  check_unreachable_server_exits_3 check_bad_arguments_exit_3 check_needs_root
  check_leaves_no_files check_refuses_unexpected_output check_puts_the_extra_repository_first
  check_passes_targets_after_double_dash check_refuses_a_crafted_dependency
  check_leaves_the_system_pacman_alone)
for c in "${CHECKS[@]}"; do
  CURRENT=$c before=${#FAILED[@]}
  "$c" || true # a check reports through fail; its status is not the verdict
  if [ "${#FAILED[@]}" = "$before" ]; then echo "  PASS $c"; fi
done
mapfile -t FAILED < <(printf '%s\n' "${FAILED[@]}" | sed '/^$/d' | sort -u)
if [ "${#FAILED[@]}" -gt 0 ]; then
  echo "resolve-unit: ${#FAILED[@]} failed: ${FAILED[*]}" >&2
  exit 1
fi
echo "resolve-unit: ok (${#CHECKS[@]} checks)"
