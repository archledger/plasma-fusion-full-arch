#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail

work=$1
unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN
mkdir "$work/keys"
cp keys/never-sign.fpr "$work/keys/"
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

sign 2 throwaway --db plasma-fusion-full --throwaway --keys-dir "$work/keys" "$setdir" "$out"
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
  --key-env UNSET_REPO_TEST_KEY --keys-dir "$work/keys" "$repo_set" "$work/live"
test ! -e "$work/live"
echo "  OK repository mode refuses the live database before staging or looking up the key"

sign 0 'trial key fingerprint:' --db "$db" --throwaway --keys-dir "$work/keys" "$setdir" "$out"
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
sign 2 sha256 --db "$db" --throwaway --keys-dir "$work/keys" "$setdir" "$work/changed"
test ! -e "$work/changed"
echo "  OK signer independently rechecks digests"

setdir=$repo_set
gpg --batch --pinentry-mode loopback --passphrase '' \
  --quick-generate-key 'Forbidden Fixture <forbidden@example.test>' ed25519 sign 1d \
  >"$work/gpg" 2>&1
forbidden=$(gpg --batch --with-colons --list-secret-keys |
  awk -F: '$1 == "fpr" {print $10}')
export GITHUB_REPOSITORY=archledger/plasma-fusion-full-arch GITHUB_RUN_ID=20000000057
export GITHUB_SHA=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa SET=157
export ARTIFACT_ID=16613560283 UPLOAD_ATTEMPT=1 GITHUB_RUN_ATTEMPT=3
ARTIFACT_DIGEST=$(printf 'b%.0s' {1..64})
BUILD_INPUTS=$(cat "$work/inputs.json")
export ARTIFACT_DIGEST BUILD_INPUTS
printf '%s\n' "$forbidden" >"$work/keys/FINGERPRINT"
printf '%s\n' "$forbidden" >>"$work/keys/never-sign.fpr"
PRIVATE_FIXTURE=$(gpg --batch --armor --export-secret-keys "$forbidden")
export PRIVATE_FIXTURE
sign 2 never-sign --db "$db" --key-env PRIVATE_FIXTURE --keys-dir "$work/keys" \
  "$setdir" "$work/forbidden"
test ! -e "$work/forbidden"
echo "  OK a fingerprint in never-sign.fpr cannot sign"

repo_args=(--db "$db" --key-env PRIVATE_FIXTURE --keys-dir "$work/keys" "$setdir")
cp keys/never-sign.fpr "$work/keys/"
check_refuses_other_repo_key() {
  printf '%s\n' "$fpr" >"$work/keys/FINGERPRINT"
  sign 2 FINGERPRINT "${repo_args[@]}" "$work/wrong"
  test ! -e "$work/wrong"
  printf '%s\n' "$forbidden" "$fpr" >"$work/keys/FINGERPRINT"
  sign 2 FINGERPRINT "${repo_args[@]}" "$work/wrong"
  rm "$work/keys/FINGERPRINT"
  sign 2 FINGERPRINT "${repo_args[@]}" "$work/wrong"
  printf '%s\n' "$forbidden" >"$work/keys/FINGERPRINT"
  echo "  OK check_refuses_other_repo_key: wrong, ambiguous and missing pins"
}
check_refuses_other_repo_key
for invalid in ARTIFACT_ID=0 ARTIFACT_ID=1,2 UPLOAD_ATTEMPT= ARTIFACT_DIGEST=aa \
  GITHUB_RUN_ID=222 SET=158 GITHUB_SHA=aa BUILD_INPUTS='{}'; do
  (export "${invalid?}"; sign 2 '' "${repo_args[@]}" "$work/bad-input")
  test ! -e "$work/bad-input"
done
# R28: live_set is a rebuild's input. A candidate's is absent or blank (GitHub omits an unsent
# input whose default is ""), never a number.
for live_set in '"157"' '"0"' '157'; do
  BUILD_INPUTS="${BUILD_INPUTS%\}}, \"live_set\": $live_set}" \
    sign 2 'live_set' "${repo_args[@]}" "$work/bad-input"
  test ! -e "$work/bad-input"
done
BUILD_INPUTS="${BUILD_INPUTS%\}}, \"live_set\": \"\"}" \
  sign 0 '' "${repo_args[@]}" "$work/blank-live-set"
rm -rf -- "$work/blank-live-set"
sign 0 '' "${repo_args[@]}" "$work/repo"
test ! -e "$work/repo/trial-key-157.asc"
gpg --batch --verify "$work/repo/$db.db.sig" "$work/repo/$db.db" >"$work/gpg" 2>&1
record=$work/repo/artifact-157.json
gpg --batch --assert-signer "$forbidden" --verify "$record.sig" "$record" >"$work/gpg" 2>&1
unset PRIVATE_FIXTURE
echo "  OK key-env signs with isolated fixture key and exports no trial key"
