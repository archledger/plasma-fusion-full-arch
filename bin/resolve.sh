#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Asks pacman whether PKG installs on an empty root from a build target's Arch repositories and
# one more repository, and prints what stands in the way.
#
#   bin/resolve.sh --target extra|testing|kde-unstable --repo NAME=URL [--server-root URL] PKG
#
# In a throwaway root and dbpath (lib/arch-probe.sh), with [NAME] at URL first, with
# SigLevel = Never (this only resolves: nothing is downloaded or installed), then the target's
# Arch repositories from bin/repos.sh at SERVER_ROOT/$repo/os/$arch (default
# https://fastly.mirror.pkgbuild.com), it runs pacman -Sy, then
# pacman -Sp --print-format '%n %v' -- PKG, and prints either
#
#   ok                PKG resolves, and pacman's list names it; or
#   unsatisfied DEP   one line per dependency pacman cannot satisfy, DEP as pacman writes it
#
# and exits 0 in both cases. Anything else exits 3, with nothing on stdout: bad arguments, an
# unreachable server or repository, PKG not found, not running as root, or any pacman output
# that is neither of the above.
#
# NAME is a section name ([A-Za-z0-9][A-Za-z0-9._-]*), not local, options or a repository
# repos.sh writes, and pacman reads its database at URL/NAME.db. URL and SERVER_ROOT are https://
# or file:// URLs, without whitespace or "#".
#
# [NAME] comes first, as users and the candidate trials configure the full profile's repository
# (a one-transaction KWin replacement needs it there): pacman takes a dependency's exact name from
# the first repository that has it, so where [NAME] and Arch both have a package of one name,
# [NAME]'s is the one resolved.
#
# Dependencies only. pacman's print operations skip its conflict checks: pacman 7.1.0 sets
# ALPM_TRANS_FLAG_NOCONFLICTS for every --print operation (src/pacman/pacman.c:1292-1298, "set up
# the print operations"), and _alpm_sync_prepare checks conflicts only without that flag
# (lib/libalpm/sync.c:509). An empty root has no installed package to conflict with either. So
# no conflict is ever reported, and a conflict-shaped line, like any line this script does not
# expect, exits 3.
#
# Root causes only. When a package's own dependencies fail, pacman also reports every dependency
# on that package as unsatisfied (lib/libalpm/deps.c, _alpm_resolvedeps): a Qt move would read
# "kwin-fusion=…" beside the Qt pins. A message "unable to satisfy dependency 'D' required by P"
# is dropped when pacman's own satisfier for D, pacman -Sddp --print-format '%n' D on the same
# root (the satisfier search the resolution used), is a package that has a message of its own. A
# dependency nothing satisfies is kept. A repeated DEP is printed once, in pacman's order; when
# nothing would be left, the script exits 3. Each DEP must be a dependency string
# (arch_repo/versions.py parse_dep: NAME, or NAME OP VERSION) before it reaches pacman, after
# "--"; anything else, such as an option-like "--dbpath=/x" or a repository-qualified
# "core/glibc", exits 3.
#
# For an unversioned D that no package satisfies, pacman -Sddp falls back to a group of that name
# (src/pacman/sync.c, process_target), which dependency resolution never does. A group of several
# members prints several names and exits 3; a group of one member whose own dependencies failed
# would drop D as if it were a consequence of that member's failure.
set -Eeuo pipefail
top=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck source=lib/arch-probe.sh
source "$top/lib/arch-probe.sh"
trap 'probe_fail "failed at line $LINENO"' ERR

usage='usage: resolve.sh --target TARGET --repo NAME=URL [--server-root URL] PKG'
unset target repo root pkg
while [ $# -gt 0 ]; do
  case $1 in
    --target | --repo | --server-root)
      [ $# -ge 2 ] || probe_fail "$1 needs a value; $usage"
      case $1 in
        --target) [ -z "${target+x}" ] || probe_fail "--target given twice"; target=$2 ;;
        --repo) [ -z "${repo+x}" ] || probe_fail "--repo given twice"; repo=$2 ;;
        --server-root) [ -z "${root+x}" ] || probe_fail "--server-root given twice"; root=$2 ;;
      esac
      shift 2
      ;;
    -*) probe_fail "unknown option '$1'; $usage" ;;
    *)
      [ -z "${pkg+x}" ] || probe_fail "one package only; $usage"
      pkg=$1
      shift
      ;;
  esac
done
[ -n "${target+x}" ] && [ -n "${repo+x}" ] && [ -n "${pkg+x}" ] || probe_fail "$usage"
root=${root-https://fastly.mirror.pkgbuild.com}
probe_target_ok "$target" || probe_fail "unknown target '$target' (extra, testing or kde-unstable)"
probe_url_ok "$root" || probe_fail "the server root '$root' is not an https:// or file:// URL"
[[ $repo == *=* ]] || probe_fail "--repo takes NAME=URL, not '$repo'"
name=${repo%%=*} url=${repo#*=}
[[ $name =~ ^[A-Za-z0-9][A-Za-z0-9._-]*$ ]] || probe_fail "'$name' is not a repository name"
case $name in
  local | options | core | extra | core-testing | extra-testing | kde-unstable)
    probe_fail "the repository name '$name' is pacman's or Arch's"
    ;;
esac
probe_url_ok "$url" || probe_fail "the URL of [$name] is not an https:// or file:// URL"
probe_name_ok "$pkg" || probe_fail "'$pkg' is not a package name"
probe_require_root

dir=$(mktemp -d) || probe_fail "cannot create a temporary directory"
trap 'rm -rf -- "$dir"' EXIT
probe_setup "$dir" "$target" "$root"
conf=$dir/pacman.conf
# [NAME] before the first repository section repos.sh wrote.
SECTION=$(printf '[%s]\nSigLevel = Never\nServer = %s\n' "$name" "$url") awk '
  !done && /^[ \t]*\[[^]]*\][ \t]*$/ && !/^[ \t]*\[options\][ \t]*$/ {
    print ENVIRON["SECTION"]; print ""; done = 1
  }
  { print }
  END { exit !done }' "$conf" >"$conf.new" || probe_fail "no repository section in $conf"
mv "$conf.new" "$conf"
[ "$(pacman-conf -c "$conf" --repo-list | sed -n 1p)" = "$name" ] ||
  probe_fail "[$name] is not the first repository of $conf"
probe_sync "$conf"

rc=0
probe_pacman "$conf" -Sp --print-format '%n %v' -- "$pkg" >"$dir/sp.out" 2>"$dir/sp.err" ||
  rc=$?
deps_error='error: failed to prepare transaction (could not satisfy dependencies)'
deps=() requirers=()
case $rc in
  0)
    [ ! -s "$dir/sp.err" ] || probe_fail "pacman -Sp $pkg: $(cat "$dir/sp.err")"
    listed=0
    while IFS= read -r line || [ -n "$line" ]; do
      [[ $line =~ ^([^ ]+)\ ([^ ]+)$ ]] || probe_fail "unexpected line from pacman -Sp: '$line'"
      [ "${BASH_REMATCH[1]}" != "$pkg" ] || listed=1
    done <"$dir/sp.out"
    [ "$listed" = 1 ] || probe_fail "pacman -Sp $pkg did not list $pkg"
    echo ok
    exit 0
    ;;
  1)
    [ "$(cat "$dir/sp.err"; echo .)" = "$deps_error"$'\n.' ] ||
      probe_fail "pacman -Sp $pkg: $(cat "$dir/sp.err")"
    re="^:: unable to satisfy dependency '([^']+)' required by ([^ ]+)\$"
    while IFS= read -r line || [ -n "$line" ]; do
      [[ $line =~ $re ]] || probe_fail "unexpected line from pacman -Sp: '$line'"
      deps+=("${BASH_REMATCH[1]}")
      requirers+=("${BASH_REMATCH[2]}")
      probe_name_ok "${requirers[-1]}" || probe_fail "unexpected line from pacman -Sp: '$line'"
    done <"$dir/sp.out"
    [ "${#deps[@]}" -gt 0 ] || probe_fail "pacman -Sp $pkg failed without naming a dependency"
    ;;
  *) probe_fail "pacman -Sp $pkg exited $rc: $(cat "$dir/sp.err")" ;;
esac

# Each DEP is a dependency string before any reaches pacman.
PYTHONPATH=$top python -P -c '
import sys

from arch_repo.versions import parse_dep

for d in sys.argv[1:]:
    try:
        parse_dep(d)
    except ValueError:
        sys.exit(f"pacman -Sp names {d!r}, which is not a dependency")
' "${deps[@]}" 2>"$dir/deps.err" || probe_fail "$(cat "$dir/deps.err")"

# The packages that failed on their own dependencies, and pacman's satisfier of each DEP ("" for
# none).
declare -A failed=() satisfier=()
for p in "${requirers[@]}"; do failed[$p]=1; done
for d in "${deps[@]}"; do
  [ -z "${satisfier[$d]+x}" ] || continue
  rc=0
  probe_pacman "$conf" -Sddp --print-format '%n' -- "$d" >"$dir/sat.out" 2>"$dir/sat.err" ||
    rc=$?
  if [ "$rc" = 0 ] && [ ! -s "$dir/sat.err" ] && [ "$(wc -l <"$dir/sat.out")" = 1 ] &&
    probe_name_ok "$(cat "$dir/sat.out")"; then
    satisfier[$d]=$(cat "$dir/sat.out")
  elif [ "$rc" = 1 ] && [ ! -s "$dir/sat.out" ] &&
    [ "$(cat "$dir/sat.err"; echo .)" = "error: target not found: $d"$'\n.' ]; then
    satisfier[$d]=''
  else
    probe_fail "pacman -Sddp '$d' (exit $rc): $(cat "$dir/sat.out" "$dir/sat.err")"
  fi
done

declare -A printed=()
out=()
for d in "${deps[@]}"; do
  s=${satisfier[$d]}
  if [ -n "$s" ] && [ -n "${failed[$s]+x}" ]; then continue; fi
  [ -z "${printed[$d]+x}" ] || continue
  printed[$d]=1
  out+=("unsatisfied $d")
done
[ "${#out[@]}" -gt 0 ] || probe_fail "pacman -Sp $pkg failed, but every dependency it names is" \
  "on a package that failed itself"
printf '%s\n' "${out[@]}"
