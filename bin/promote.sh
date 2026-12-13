#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# promote.sh --repo OWNER/NAME --set N --keys-dir DIR --approval AFILE [--first-promote N]
#   [--key-env VAR] [--server-root URL] OUTDIR
#
# Promotes the tested, approved candidate set N to live without rebuilding it: it recovers N's
# verified upload through Task 9's signed artifact record and checks it, the owner's tags,
# provenance, the set, its eligibility against fresh [extra] and live, and the approving
# statuses (arch_repo/promote.py says what, and the exit codes). Only then does
# bin/sign-set.sh --db plasma-fusion-full sign the tested packages, with the verified statuses in
# set.json's approval, into the new directory OUTDIR, which bin/publish-live.sh publishes.
#
# Run as root (the probes run pacman -Sy) under the arch-repo-publish concurrency group, held
# through publish-live.sh. The repository key is the armored private key in VAR
# (ARCH_REPO_SIGNING_KEY by default). Before anything else starts, VAR and ARCH_REPO_SIGNING_KEY
# leave the environment, and the key is never read here: no check, probe, gh, git, gpg or curl
# sees it. Only sign-set.sh gets VAR back, once every check has passed, and it imports the key
# only after its own checks. --first-promote N is the owner's explicit choice of the first live
# set; with it, sign-set.sh signs with --first, otherwise against the live baseline just verified.
set -euo pipefail
set +x

# Builtins only until the key's variable is out of the environment.
die() {
  printf 'promote: %s\n' "$*" >&2
  exit 2
}

repo='' number='' keys='' approval='' first='' server='' key_var=ARCH_REPO_SIGNING_KEY help=''
declare -A given=()
while [ $# -gt 0 ]; do
  case $1 in
    -h | --help)
      help=1
      shift
      ;;
    --repo | --set | --keys-dir | --approval | --first-promote | --server-root | --key-env)
      [ $# -ge 2 ] || die "missing argument for $1"
      [ -z "${given[$1]+x}" ] || die "$1 given twice"
      given[$1]=1
      case $1 in
        --repo) repo=$2 ;;
        --set) number=$2 ;;
        --keys-dir) keys=$2 ;;
        --approval) approval=$2 ;;
        --first-promote) first=$2 ;;
        --server-root) server=$2 ;;
        --key-env) key_var=$2 ;;
      esac
      shift 2
      ;;
    --)
      shift
      break
      ;;
    -*) die "unknown option $1" ;;
    *) break ;;
  esac
done
[[ $key_var =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || die 'invalid key environment variable'
export -n "${key_var?}" ARCH_REPO_SIGNING_KEY
usage='usage: promote.sh --repo OWNER/NAME --set N --keys-dir DIR --approval AFILE'
usage+=' [--first-promote N] [--key-env VAR] [--server-root URL] OUTDIR'
if [ -n "$help" ]; then
  printf '%s\n\n' "$usage"
  PYTHONPATH="$(cd "$(dirname "$0")/.." && pwd)" python -P -c \
    'from arch_repo.promote import EXIT_CODES; print(EXIT_CODES, end="")'
  exit 0
fi
[ $# = 1 ] && [ -n "$repo" ] && [ -n "$number" ] && [ -n "$keys" ] && [ -n "$approval" ] ||
  die "$usage"
out=$1

root=$(cd "$(dirname "$0")/.." && pwd)
[[ ! -e $out && ! -L $out ]] || die 'output path already exists'
stage=$(mktemp -d -- "$(dirname -- "$out")/.promote.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
trap 'exit 2' HUP INT TERM
args=(--repo "$repo" --set "$number" --keys-dir "$keys" --approval "$approval" --stage "$stage")
if [ -n "$first" ]; then args+=(--first-promote "$first"); fi
if [ -n "$server" ]; then args+=(--server-root "$server"); fi
status=0
PYTHONPATH="$root" python -P -m arch_repo.promote "${args[@]}" || status=$?
[ "$status" = 0 ] || exit "$status"
if [ -d "$stage/live" ] && [ ! -e "$stage/first" ]; then
  live=(--live-baseline "$stage/live")
elif [ -f "$stage/first" ] && [ ! -e "$stage/live" ]; then
  live=(--first)
else
  die 'the checks wrote neither one live baseline nor the first-set mark'
fi

# Every check has passed: only sign-set.sh gets the key's variable.
export "${key_var?}"
bash "$root/bin/sign-set.sh" --db plasma-fusion-full --key-env "$key_var" --keys-dir "$keys" \
  "${live[@]}" "$stage/set" "$out" || exit 2
echo "Set $number is signed for live in $out."
