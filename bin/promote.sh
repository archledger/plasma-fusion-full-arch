#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# promote.sh --repo OWNER/NAME --set N --keys-dir DIR --approval AFILE [--first-promote N]
#   [--key-env VAR] [--server-root URL] [--publish-args FILE] OUTDIR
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
# sees it. Only sign-set.sh gets VAR back, once every check has passed, and without GH_TOKEN or
# any other token variable; it imports the key only after its own checks. --first-promote N is
# the owner's explicit choice of the first live set; with it, sign-set.sh signs with --first,
# otherwise against the live baseline just verified.
#
# --publish-args FILE (R46), a new file outside OUTDIR, in a directory that exists and is
# writable: on exit 0 only, promote.sh writes one line there, the arguments for
# bin/publish-live.sh that match this signing: --first, or --previous P, P being the live set
# verified and read again under the lock. Task 11's promote job passes that line to
# publish-live.sh. Nothing is written on any refusal, and a failed write leaves no FILE.
set -euo pipefail
set +x

# Builtins only until the key's variable is out of the environment.
die() {
  printf 'promote: %s\n' "$*" >&2
  exit 2
}

repo='' number='' keys='' approval='' first='' server='' key_var=ARCH_REPO_SIGNING_KEY help=''
publish_args=''
declare -A given=()
while [ $# -gt 0 ]; do
  case $1 in
    -h | --help)
      help=1
      shift
      ;;
    --repo | --set | --keys-dir | --approval | --first-promote | --server-root | --key-env | \
      --publish-args)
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
        --publish-args) publish_args=$2 ;;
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
usage+=' [--first-promote N] [--key-env VAR] [--server-root URL] [--publish-args FILE] OUTDIR'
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
if [ -n "$publish_args" ]; then
  [[ ! -e $publish_args && ! -L $publish_args ]] || die 'the publish-args file already exists'
  # Checked now, before any key use, rather than found out after signing.
  args_dir=$(dirname -- "$publish_args")
  [[ -d $args_dir && -w $args_dir ]] ||
    die "the publish-args file's directory must exist and be writable"
  resolved=$(realpath -m -- "$publish_args") outdir=$(realpath -m -- "$out")
  case $resolved in
    "$outdir" | "$outdir"/*) die 'the publish-args file must be outside OUTDIR' ;;
  esac
fi
stage=$(mktemp -d -- "$(dirname -- "$out")/.promote.XXXXXXXX")
args_tmp=''
trap 'rm -rf -- "$stage" ${args_tmp:+"$args_tmp"}' EXIT
trap 'exit 2' HUP INT TERM
args=(--repo "$repo" --set "$number" --keys-dir "$keys" --approval "$approval" --stage "$stage")
if [ -n "$first" ]; then args+=(--first-promote "$first"); fi
if [ -n "$server" ]; then args+=(--server-root "$server"); fi
status=0
PYTHONPATH="$root" python -P -m arch_repo.promote "${args[@]}" || status=$?
[ "$status" = 0 ] || exit "$status"
# The checks wrote the baseline or the first-set mark, and the publish arguments that match it.
line=$(cat -- "$stage/publish-args")
if [ -d "$stage/live" ] && [ ! -e "$stage/first" ] && [[ $line =~ ^--previous\ [1-9][0-9]*$ ]]
then
  live=(--live-baseline "$stage/live")
elif [ -f "$stage/first" ] && [ ! -e "$stage/live" ] && [ "$line" = --first ]; then
  live=(--first)
else
  die 'the checks wrote neither one live baseline nor the first-set mark with its arguments'
fi

# Every check has passed: only sign-set.sh gets the key's variable, and no token goes with it, as
# build.yml keeps the token and the key in separate steps. That is every exported name with TOKEN
# in it, in any case, as the credential filters match (the key's variable is not exported here).
# Both apply in a subshell, so nothing else promote.sh starts ever sees the key.
tokens=()
for name in $(compgen -e); do
  if [[ ${name^^} == *TOKEN* ]]; then tokens+=("$name"); fi
done
(
  unset -v "${tokens[@]}"
  export "${key_var?}"
  exec bash "$root/bin/sign-set.sh" --db plasma-fusion-full --key-env "$key_var" \
    --keys-dir "$keys" "${live[@]}" "$stage/set" "$out"
) || exit 2
if [ -n "$publish_args" ]; then
  # The whole line or no file: it goes to a temporary file beside FILE (with the mode a new file
  # gets), which is then linked into place. ln never replaces a file that appeared meanwhile; mv
  # would. On any failure the temporary file goes, and FILE never exists empty or truncated.
  written=''
  if args_tmp=$(mktemp -- "$args_dir/.publish-args.XXXXXXXX"); then
    if chmod -- "$(printf '%o' $((0666 & ~$(umask))))" "$args_tmp" &&
      (printf '%s\n' "$line" >"$args_tmp") && ln -T -- "$args_tmp" "$publish_args"; then
      written=1
    fi
    rm -f -- "$args_tmp" || :
  fi
  [ -n "$written" ] ||
    die "set $number is signed in $out, but writing $publish_args failed: do not publish it"
fi
echo "Set $number is signed for live in $out; publish it with publish-live.sh $line."
