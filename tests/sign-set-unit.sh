#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail

work=$1
setdir=$work/set
out=$work/signed
db=plasma-fusion-full-candidates
bash tests/make-fixture-set.sh "$setdir" 157 throwaway

sign() {
  local status=0 expected=$1 reason=$2
  shift 2
  bash bin/sign-set.sh "$@" >"$work/log" 2>&1 || status=$?
  if [ "$status" != "$expected" ] ||
    { [ -n "$reason" ] && ! grep -Fq -- "$reason" "$work/log"; }; then
    cat "$work/log" >&2
    echo "expected exit $expected and '$reason'; got exit $status" >&2
    exit 1
  fi
}

sign 2 throwaway --db plasma-fusion-full --throwaway --keys-dir keys "$setdir" "$out"
test ! -e "$out"
echo "  OK throwaway refuses the live database"

repo_set=$work/repo-set
bash tests/make-fixture-set.sh "$repo_set"
mkdir "$work/live-stage"
status=0
python -m arch_repo.publish prepare-sign plasma-fusion-full repo "$repo_set" "$work/live-stage" \
  >"$work/log" 2>&1 || status=$?
if [ "$status" != 2 ] || ! grep -Fq 'live database signing is disabled' "$work/log"; then
  cat "$work/log" >&2
  echo "expected live database refusal before staging, got exit $status" >&2
  exit 1
fi
test -z "$(ls -A "$work/live-stage")"
unset UNSET_REPO_TEST_KEY
sign 2 'live database signing is disabled' --db plasma-fusion-full \
  --key-env UNSET_REPO_TEST_KEY --keys-dir keys "$repo_set" "$work/live"
test ! -e "$work/live"
echo "  OK repository mode refuses the live database before staging or looking up the key"

sign 0 'trial key fingerprint:' --db "$db" --throwaway --keys-dir keys "$setdir" "$out"
test "$(sha256sum <"$setdir/set.json")" = "$(sha256sum <"$out/set.json")"
GNUPGHOME=$(mktemp -d "$work/keyring.XXXXXX")
export GNUPGHOME
trap 'gpgconf --kill all; rm -rf -- "$GNUPGHOME"' EXIT
gpg --batch --import "$out/trial-key-157.asc" >"$work/gpg" 2>&1
fpr=$(gpg --batch --with-colons --fingerprint | awk -F: '$1 == "fpr" {print $10}')
grep -Fxq "trial key fingerprint: $fpr" "$work/log"
test "$(cat "$out/trial-key-157.fpr")" = "$fpr"
shopt -s nullglob
packages=("$out"/*.pkg.tar.zst)
test "${#packages[@]}" = 9
for path in "${packages[@]}" "$out/$db.db" "$out/$db.files"; do
  test -f "$path" && test ! -L "$path"
  test -f "$path.sig" && test ! -L "$path.sig"
  gpg --batch --verify "$path.sig" "$path" >"$work/gpg" 2>&1
done
desc=kwin-fusion-6.8.4.pf1-157/desc
bsdtar -tf "$out/$db.db" | grep -Fx "$desc" >/dev/null
bsdtar -xOf "$out/$db.db" "$desc" | grep -Fx '%PGPSIG%' >/dev/null
echo "  OK trial key, every package and database signature, embedded signature and regular files"

printf x >>"$setdir/kwin-fusion-6.8.4.pf1-157-x86_64.pkg.tar.zst"
sign 2 sha256 --db "$db" --throwaway --keys-dir keys "$setdir" "$work/changed"
test ! -e "$work/changed"
echo "  OK signer independently rechecks digests"

setdir=$repo_set
gpg --batch --pinentry-mode loopback --passphrase '' \
  --quick-generate-key 'Forbidden Fixture <forbidden@example.test>' ed25519 sign 1d \
  >"$work/gpg" 2>&1
forbidden=$(gpg --batch --with-colons --list-secret-keys |
  awk -F: '$1 == "fpr" {print $10}')
mkdir "$work/keys"
cat keys/never-sign.fpr >"$work/keys/never-sign.fpr"
printf '%s\n' "$forbidden" >>"$work/keys/never-sign.fpr"
PRIVATE_FIXTURE=$(gpg --batch --armor --export-secret-keys "$forbidden")
export PRIVATE_FIXTURE
sign 2 never-sign --db "$db" --key-env PRIVATE_FIXTURE --keys-dir "$work/keys" \
  "$setdir" "$work/forbidden"
test ! -e "$work/forbidden"
echo "  OK a fingerprint in never-sign.fpr cannot sign"

sign 0 '' --db "$db" --key-env PRIVATE_FIXTURE --keys-dir keys "$setdir" "$work/repo"
test ! -e "$work/repo/trial-key-157.asc"
gpg --batch --verify "$work/repo/$db.db.sig" "$work/repo/$db.db" >"$work/gpg" 2>&1
unset PRIVATE_FIXTURE
echo "  OK key-env signs with isolated fixture key and exports no trial key"
