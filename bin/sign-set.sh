#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# sign-set.sh --db DB (--throwaway | --key-env VAR) --keys-dir DIR [--live-baseline LIVE | --first]
#   SETDIR OUTDIR
#
# Signs a verified set's packages and its database DB into the new directory OUTDIR, in a
# temporary keyring. Every check runs before the key is read: the key's variable leaves the
# environment first, and only then is it imported, once all of them have passed.
#
# - A candidate for its candidates database, with a trial key (--throwaway) or the repository key
#   (--key-env VAR, the armored private key in VAR): arch_repo/publish.py prepare-sign. The
#   repository key also writes the signed artifact record artifact-<R>.json.
# - The live database, plasma-fusion-full (R24), with the repository key only, for a checked Qt
#   rebuild of live's own signed sources or a promoted candidate: arch_repo/livegate.py
#   prepare-sign, with --live-baseline LIVE (the current live set, as bin/check-rebuild.sh or
#   promote.sh verified and wrote it) or --first (no live set exists; a promotion only).
#   livegate.py says what this script verifies again and what its caller must have verified.
#   OUTDIR then holds exactly what bin/publish-live.sh publishes, and no artifact record.
#
# The signing key must be the one keys-dir's FINGERPRINT pins, and no key in never-sign.fpr.
set -euo pipefail
set +x

die() {
  printf 'sign-set: %s\n' "$*" >&2
  exit 2
}

db='' mode='' key_var='' keys='' baseline='' first=''
while [ $# -gt 0 ]; do
  case $1 in
    --db | --key-env | --keys-dir | --live-baseline)
      [ $# -ge 2 ] || die "missing argument for $1"
      case $1 in
        --db) db=$2 ;;
        --keys-dir) keys=$2 ;;
        --live-baseline)
          [ -z "$baseline$first" ] || die "choose one live baseline"
          baseline=$2
          [ -n "$baseline" ] || die "--live-baseline needs a directory"
          ;;
        --key-env)
          [ -z "$mode" ] || die "choose one signing mode"
          mode=repo key_var=$2
          ;;
      esac
      shift 2
      ;;
    --first)
      [ -z "$baseline$first" ] || die "choose one live baseline"
      first=1
      shift
      ;;
    --throwaway)
      [ -z "$mode" ] || die "choose one signing mode"
      mode=throwaway
      shift
      ;;
    *) break ;;
  esac
done
[ $# = 2 ] && [ -n "$db" ] && [ -n "$mode" ] && [ -n "$keys" ] ||
  die 'usage: --db DB (--throwaway | --key-env VAR) --keys-dir DIR' \
    '[--live-baseline LIVE | --first] SETDIR OUTDIR'
[[ $db =~ ^[a-z0-9][a-z0-9-]*$ ]] || die 'invalid database name'
live_db=plasma-fusion-full
if [ "$db" = "$live_db" ]; then
  [ "$mode" = repo ] || die 'a throwaway key cannot sign the live database'
  [ -n "$baseline$first" ] ||
    die 'the live database needs --live-baseline (the verified current live set) or --first'
elif [ -n "$baseline$first" ]; then
  die '--live-baseline and --first are only for the live database'
fi
if [ "$mode" = repo ]; then
  [[ $key_var =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] || die 'invalid key environment variable'
  # Keep the key out of the environment of the tools inspecting the set.
  export -n "${key_var?}"
fi
denylist=$keys/never-sign.fpr
release_fpr=F35053398E3C80FE20891B82C10B8492BD7F30C6
if [[ ! -f $denylist || -L $denylist ]] || ! grep -Fxq "$release_fpr" "$denylist"; then
  die 'never-sign.fpr must contain the release key'
fi

root=$(cd "$(dirname "$0")/.." && pwd)
out=$2
[[ ! -e $out && ! -L $out ]] || die 'output path already exists'
stage=$(mktemp -d -- "$(dirname -- "$out")/.sign-set.XXXXXXXX")
gnupg=
cleanup() {
  if [ -n "$gnupg" ]; then
    GNUPGHOME="$gnupg" gpgconf --kill all >/dev/null 2>&1 || :
    rm -rf -- "$gnupg"
  fi
  rm -rf -- "$stage"
}
trap cleanup EXIT
trap 'exit 2' HUP INT TERM
if [ "$db" = "$live_db" ]; then
  live=(--keys-dir "$keys")
  if [ -n "$first" ]; then live+=(--first); else live+=(--baseline "$baseline"); fi
  set_number=$(PYTHONPATH="$root" python -P -m arch_repo.livegate \
    prepare-sign "${live[@]}" "$1" "$stage") || exit 2
else
  set_number=$(PYTHONPATH="$root" python -P -m arch_repo.publish \
    prepare-sign "$db" "$mode" "$1" "$stage") || exit 2
fi

# Every check has passed: only now is the key generated or read.
gnupg=$(mktemp -d)
export GNUPGHOME=$gnupg
if [ "$mode" = throwaway ]; then
  gpg --batch --pinentry-mode loopback --passphrase '' --quick-generate-key \
    "Plasma Fusion Arch trial set $set_number <trial@example.invalid>" ed25519 sign 7d \
    >/dev/null 2>&1 || die 'could not generate the trial signing key'
else
  [ -n "${!key_var-}" ] || die 'repository signing key is missing'
  if ! printf '%s\n' "${!key_var}" | gpg --batch --import >/dev/null 2>&1; then
    die 'could not import the repository signing key'
  fi
  unset "$key_var"
fi

key_info=$(gpg --batch --with-colons --list-secret-keys 2>/dev/null) ||
  die 'could not read the signing key'
fingerprints=$(awk -F: '$1 == "fpr" {print $10}' <<<"$key_info")
while IFS= read -r fpr; do
  if grep -Fxq "$fpr" "$denylist"; then die 'key fingerprint is in never-sign.fpr'; fi
done <<<"$fingerprints"
primary=$(awk -F: '$1 == "sec" {primary=1} $1 == "fpr" && primary {print $10; primary=0}' \
  <<<"$key_info")
[[ $primary =~ ^[0-9A-F]{40}$ ]] || die 'expected exactly one signing key'
if [ "$mode" = repo ]; then
  pin=$keys/FINGERPRINT
  if [[ ! -f $pin || -L $pin ]] || [ "$(wc -c <"$pin")" != 41 ] ||
    ! grep -Fxq "$primary" "$pin"; then
    die 'repository signing key does not match FINGERPRINT'
  fi
fi

stage=$(realpath -- "$stage")
for package in "$stage"/*.pkg.tar.zst; do
  gpg --batch --no-armor --local-user "$primary" --detach-sign -- "$package" \
    >/dev/null 2>&1 || die "could not sign ${package##*/}"
done
repo-add --sign --key "$primary" --include-sigs "$stage/$db.db.tar.gz" \
  "$stage"/*.pkg.tar.zst >/dev/null 2>&1 || die 'repo-add failed'
for ext in db files; do
  archive=$stage/$db.$ext.tar.gz
  gpg --batch --verify "$archive.sig" "$archive" >/dev/null 2>&1 ||
    die "repo-add did not sign .$ext"
  rm -- "$stage/$db.$ext" "$stage/$db.$ext.sig"
  mv -- "$archive" "$stage/$db.$ext"
  mv -- "$archive.sig" "$stage/$db.$ext.sig"
done
if [ "$mode" = throwaway ]; then
  gpg --batch --armor --export "$primary" >"$stage/trial-key-$set_number.asc"
  printf '%s\n' "$primary" >"$stage/trial-key-$set_number.fpr"
elif [ "$db" != "$live_db" ]; then
  # The record binds a candidate's upload; a live set is published by publish-live.sh instead.
  record=$stage/artifact-$set_number.json
  PYTHONPATH="$root" python -P -m arch_repo.publish artifact-record "$stage" >"$record"
  gpg --batch --no-armor --local-user "$primary!" --detach-sign -- "$record" \
    >/dev/null 2>&1 || die 'could not sign the artifact record'
fi
mv -T -- "$stage" "$out"
if [ "$mode" = throwaway ]; then printf 'trial key fingerprint: %s\n' "$primary"; fi
