#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Run once on the owner's machine. The private key only leaves tmpfs through gh's stdin.
set -euo pipefail
set +ax
umask 077
ulimit -c 0
unset GH_DEBUG DEBUG private_export
export GH_HOST=github.com GH_PROMPT_DISABLED=1

die() {
  printf 'make-repo-key: %s\n' "$1" >&2
  exit 2
}

repo=archledger/plasma-fusion-full-arch
[[ $# == 4 && $1 == --repo && $2 == "$repo" && $3 == --revocation-out && -n $4 ]] ||
  die "usage: --repo $repo --revocation-out PRIVATE_PATH"
root=$(cd "$(dirname "$0")/.." && pwd -P)
keys=$root/keys
public=$keys/plasma-fusion-full-arch.asc
pin=$keys/FINGERPRINT
[[ -d $keys && ! -L $keys ]] || die 'expected a local keys directory'
[[ ! -e $pin && ! -L $pin && ! -e $public && ! -L $public ]] ||
  die 'public key or pin already present'

[[ $4 != *$'\n'* && $4 != */ && ! -e $4 && ! -L $4 ]] ||
  die 'choose a new private revocation file'
parent=$(realpath -e -- "$(dirname -- "$4")" 2>/dev/null) || die 'missing private directory'
[[ -d $parent && -O $parent && $(stat -c %a -- "$parent") == 700 ]] ||
  die 'the private directory must be owned by you and mode 0700'
case $parent/ in
  "$root/"* | /mnt/archledger-gp/* | /srv/archledger-gp/*)
    die 'keep revocation material outside the checkout and shared ledger' ;;
esac
command -v git >/dev/null || die 'git is required to check the private directory'
if git -C "$parent" rev-parse --git-dir >/dev/null 2>&1; then
  die 'keep revocation material outside git'
fi
rev=$parent/${4##*/}
[[ $(stat -f -c %T /dev/shm) == tmpfs ]] || die '/dev/shm must be tmpfs'

environment=repos/$repo/environments/repo-signing
protected=$(gh api "repos/$repo/branches/main" --jq '.protected') || die 'cannot check main'
[[ $protected == true ]] || die 'main must be protected'
custom=$(gh api "$environment" --jq '.deployment_branch_policy.custom_branch_policies') ||
  die 'cannot check the signing environment'
[[ $custom == true ]] || die 'repo-signing must restrict deployment branches'
policy=$(gh api "$environment/deployment-branch-policies" \
  --jq 'if .total_count==1 then .branch_policies[0] | .type+":"+.name else "invalid" end') ||
  die 'cannot check deployment policy'
[[ $policy == branch:main ]] || die 'repo-signing must allow only the main branch'
count=$(gh api "$environment/secrets" --jq '.total_count') || die 'cannot check secret names'
[[ $count == 0 ]] || die 'repo-signing must be empty for initial provisioning'

home=$(mktemp -d /dev/shm/pf-repo-key.XXXXXXXX)
export GNUPGHOME=$home
cleanup() {
  gpgconf --kill all >/dev/null 2>&1 || :
  rm -rf -- "$home"
}
trap cleanup EXIT
trap 'exit 2' HUP INT TERM
gpg --batch --pinentry-mode loopback --passphrase '' --quick-gen-key \
  'Plasma Fusion full profile, Arch repository' ed25519 sign never >/dev/null 2>&1 ||
  die 'key generation failed'
fpr=$(gpg --batch --with-colons --list-secret-keys 2>/dev/null |
  awk -F: '$1 == "fpr" {print $10}') || die 'cannot identify the new key'
[[ $fpr =~ ^[A-F0-9]{40}$ ]] || die 'expected one fingerprint'
[[ -s $home/openpgp-revocs.d/$fpr.rev ]] || die 'no revocation certificate'

# Save recovery and public identity before the remote write. Even a failed request
# may have reached GitHub, so never remove these files or retry with a different key.
set -C
cat "$home/openpgp-revocs.d/$fpr.rev" >"$rev" || die 'cannot save the revocation certificate'
original=$(sha256sum <"$home/openpgp-revocs.d/$fpr.rev")
copy=$(sha256sum <"$rev")
[[ $original == "$copy" ]] || die 'certificate copy failed'
gpg --batch --armor --export "$fpr" >"$public" 2>/dev/null || die 'public export failed'
[[ -s $public ]] || die 'empty public export'
printf '%s\n' "$fpr" >"$pin" || die 'cannot write the public fingerprint'
# A direct pipeline lets gh store an empty value even when gpg fails. Check the
# export in memory before starting gh; never use a file, environment or argument.
private_export=$(gpg --batch --armor --export-secret-keys "$fpr" 2>/dev/null) ||
  die 'private export failed; no upload attempted'
[[ $private_export == '-----BEGIN PGP PRIVATE KEY BLOCK-----'$'\n'*$'\n'\
'-----END PGP PRIVATE KEY BLOCK-----' ]] || die 'incomplete export; no upload attempted'
if ! builtin printf '%s\n' "$private_export" |
  gh secret set ARCH_REPO_SIGNING_KEY --env repo-signing -R "$repo" >/dev/null 2>&1; then
  die 'secret upload could not be confirmed; check the environment before taking any action'
fi
unset private_export
printf '%s\n' "$fpr"
