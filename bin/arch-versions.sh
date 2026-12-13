#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Prints the upstream version of each named package in a build target's Arch repositories.
#
#   bin/arch-versions.sh --target extra|testing|kde-unstable [--allow-missing]
#     [--server-root URL] NAME...
#
# In a throwaway root and dbpath (lib/arch-probe.sh), with the target's Arch repositories from
# bin/repos.sh at SERVER_ROOT/$repo/os/$arch (default https://fastly.mirror.pkgbuild.com), it
# runs pacman -Sy, then pacman -Sl, and prints "NAME VERSION" for each NAME, in the order given.
# VERSION is that of the package named exactly NAME in the first of the target's repositories, in
# repos.sh's order, that has one (testing above stable, as pacman installs it). It is printed as
# its upstream version, the epoch kept and the pkgrel dropped (arch_repo/versions.py upstream):
# 1:6.8.4-2 prints 1:6.8.4. Another package that provides NAME, or a group called NAME, does
# not count.
#
# A NAME no repository of the target has exits 3. With --allow-missing it prints "NAME -"
# instead and exits 0: a package a candidate links may still be only in testing.
#
# Anything else exits 3, with nothing on stdout:
# - bad arguments, a NAME given twice among them;
# - an unreachable server, not running as root, or pacman failing;
# - a listing it cannot trust: a line other than "REPOSITORY NAME VERSION" with one of the
#   target's repositories and a package name, a name twice in one repository, or a requested
#   package whose version is not [epoch:]pkgver-pkgrel (arch_repo/versions.py FULL).
#   Packages nobody asked for may carry any version pacman accepts.
set -Eeuo pipefail
top=$(cd "$(dirname "$0")/.." && pwd)
# shellcheck source=lib/arch-probe.sh
source "$top/lib/arch-probe.sh"
trap 'probe_fail "failed at line $LINENO"' ERR

usage='usage: arch-versions.sh --target TARGET [--allow-missing] [--server-root URL] NAME...'
unset target root
allow=0 names=()
while [ $# -gt 0 ]; do
  case $1 in
    --target | --server-root)
      [ $# -ge 2 ] || probe_fail "$1 needs a value; $usage"
      if [ "$1" = --target ]; then
        [ -z "${target+x}" ] || probe_fail "--target given twice"
        target=$2
      else
        [ -z "${root+x}" ] || probe_fail "--server-root given twice"
        root=$2
      fi
      shift 2
      ;;
    --allow-missing)
      allow=1
      shift
      ;;
    -*) probe_fail "unknown option '$1'; $usage" ;;
    *)
      names+=("$1")
      shift
      ;;
  esac
done
[ -n "${target+x}" ] && [ "${#names[@]}" -gt 0 ] || probe_fail "$usage"
root=${root-https://fastly.mirror.pkgbuild.com}
probe_target_ok "$target" || probe_fail "unknown target '$target' (extra, testing or kde-unstable)"
probe_url_ok "$root" || probe_fail "the server root '$root' is not an https:// or file:// URL"
declare -A asked=()
for n in "${names[@]}"; do
  probe_name_ok "$n" || probe_fail "'$n' is not a package name"
  [ -z "${asked[$n]+x}" ] || probe_fail "'$n' is asked for twice"
  asked[$n]=1
done
probe_require_root

dir=$(mktemp -d) || probe_fail "cannot create a temporary directory"
trap 'rm -rf -- "$dir"' EXIT
probe_setup "$dir" "$target" "$root"
conf=$dir/pacman.conf
probe_sync "$conf"

# Each of the target's repositories by its place in pacman's order.
pacman-conf -c "$conf" --repo-list >"$dir/repos" || probe_fail "pacman-conf failed"
declare -A rank=()
while IFS= read -r r; do rank[$r]=${#rank[@]}; done <"$dir/repos"

rc=0
probe_pacman "$conf" -Sl >"$dir/sl.out" 2>"$dir/sl.err" || rc=$?
[ "$rc" = 0 ] && [ ! -s "$dir/sl.err" ] ||
  probe_fail "pacman -Sl (exit $rc): $(cat "$dir/sl.err")"
declare -A seen=() version=() at=()
while IFS= read -r line || [ -n "$line" ]; do
  [[ $line =~ ^([^ ]+)\ ([^ ]+)\ ([^ ]+)$ ]] ||
    probe_fail "unexpected line from pacman -Sl: '$line'"
  r=${BASH_REMATCH[1]} n=${BASH_REMATCH[2]} v=${BASH_REMATCH[3]}
  [ -n "${rank[$r]+x}" ] || probe_fail "pacman -Sl lists '$r', not a repository of $target"
  probe_name_ok "$n" || probe_fail "pacman -Sl lists '$n', not a package name"
  [ -z "${seen[$r/$n]+x}" ] || probe_fail "pacman -Sl lists $n twice in $r"
  seen[$r/$n]=1
  [ -n "${asked[$n]+x}" ] || continue
  if [ -z "${at[$n]+x}" ] || [ "${rank[$r]}" -lt "${at[$n]}" ]; then
    version[$n]=$v at[$n]=${rank[$r]}
  fi
done <"$dir/sl.out"

missing=() found=()
for n in "${names[@]}"; do
  if [ -n "${version[$n]+x}" ]; then found+=("${version[$n]}"); else missing+=("$n"); fi
done
[ "${#missing[@]}" = 0 ] || [ "$allow" = 1 ] ||
  probe_fail "not in $(paste -sd ' ' "$dir/repos"): ${missing[*]}"
upstream=()
if [ "${#found[@]}" -gt 0 ]; then
  PYTHONPATH=$top python -P -c '
import re
import sys

from arch_repo.versions import FULL, upstream

for v in sys.argv[1:]:
    if not re.fullmatch(FULL, v):
        sys.exit(f"pacman -Sl gives the version {v!r}, not [epoch:]pkgver-pkgrel")
    print(upstream(v))
' "${found[@]}" >"$dir/upstream" 2>"$dir/upstream.err" ||
    probe_fail "$(cat "$dir/upstream.err")"
  mapfile -t upstream <"$dir/upstream"
  [ "${#upstream[@]}" = "${#found[@]}" ] || probe_fail "lost a version on the way"
fi
i=0
for n in "${names[@]}"; do
  if [ -n "${version[$n]+x}" ]; then
    echo "$n ${upstream[i]}"
    i=$((i + 1))
  else
    echo "$n -"
  fi
done
