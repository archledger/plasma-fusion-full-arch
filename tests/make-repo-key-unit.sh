#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail
umask 077
work=$(realpath "$1")
root=$work/repo
mkdir -p "$root"/{bin,keys,tests} "$work"/{fake,private,verify}
cp bin/make-repo-key.sh "$root/bin/"
cp keys/never-sign.fpr "$root/keys/"
cp tests/test_keys.py "$root/tests/"
export PATH="$work/fake:$PATH" FIXTURE="$work" GNUPGHOME="$work/verify"
unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN
export GH_CONFIG_DIR=$work/gh-config
trap 'gpgconf --kill all >/dev/null 2>&1 || :' EXIT
cat >"$work/fake/gh" <<'EOF'
#!/bin/bash
set -euo pipefail
repo=archledger/plasma-fusion-full-arch
case $1 in
  api)
    case $2 in
      "repos/$repo/branches/main") echo "${PROTECTED:-true}" ;;
      "repos/$repo/environments/repo-signing") echo "${CUSTOM:-true}" ;;
      "repos/$repo/environments/repo-signing/deployment-branch-policies")
        echo "${POLICY:-branch:main}" ;;
      "repos/$repo/environments/repo-signing/secrets") echo "${COUNT:-0}" ;;
      *) exit 1 ;;
    esac ;;
  secret)
    touch "$FIXTURE/upload"
    test "$*" = "secret set ARCH_REPO_SIGNING_KEY --env repo-signing -R $repo"
    test -p /dev/stdin
    if grep -aq 'BEGIN PGP PRIVATE KEY BLOCK' /proc/self/environ; then exit 1; fi
    test -s "$FIXTURE/private/revoke"
    test -s "$FIXTURE/repo/keys/FINGERPRINT"
    test -s "$FIXTURE/repo/keys/plasma-fusion-full-arch.asc"
    printf '%s\n' "$GNUPGHOME" >"$FIXTURE/keyring"
    # Inspect the stream in a different keyring; never store a private export.
    GNUPGHOME="$FIXTURE/verify" gpg --batch --with-colons --show-keys 2>/dev/null |
      awk -F: '$1=="sec"{n++} $1=="fpr"{print $10} END{exit n!=1}' >"$FIXTURE/received"
    echo '-----BEGIN PGP PRIVATE KEY BLOCK-----' >&2
    echo 'unexpected client output'
    test "${REJECT:-no}" = no ;;
  *) exit 1 ;;
esac
EOF
chmod 700 "$work/fake/gh"
[[ $(command -v gh) == "$work/fake/gh" && -x $work/fake/gh ]] || exit 1
cd "$root"
repo=archledger/plasma-fusion-full-arch
rev=$work/private/revoke
generate() {
  local want=$1 rc=0
  shift
  bash bin/make-repo-key.sh "$@" >"$work/out" 2>"$work/err" || rc=$?
  ! grep -qE 'PRIVATE KEY|unexpected client output' "$work/out" "$work/err" || exit 1
  test "$rc" = "$want"
}
ln -s "$root" "$work/from-outside"
for target in "$root/unsafe" "$work/from-outside/unsafe" /mnt/archledger-gp/unsafe; do
  generate 2 --repo "$repo" --revocation-out "$target"
done
generate 2 --repo archledger/kwin --revocation-out "$rev"
printf 'keep\n' >"$rev"
generate 2 --repo "$repo" --revocation-out "$rev"
grep -Fxq keep "$rev"
rm "$rev"
COUNT=1 generate 2 --repo "$repo" --revocation-out "$rev"
CUSTOM=false generate 2 --repo "$repo" --revocation-out "$rev"
POLICY=tag:main generate 2 --repo "$repo" --revocation-out "$rev"
PROTECTED=false generate 2 --repo "$repo" --revocation-out "$rev"
test ! -e "$work/upload"
test ! -e "$rev"
test ! -e keys/FINGERPRINT
echo '  OK unsafe paths, wrong destination, existing state and branch policy rejected'

generate 0 --repo "$repo" --revocation-out "$rev"
test "$(sha256sum <keys/FINGERPRINT)" = "$(sha256sum <"$work/out")"
test "$(sha256sum <keys/FINGERPRINT)" = "$(sha256sum <"$work/received")"
test ! -s "$work/err"
test "$(stat -c %a "$rev")" = 600
test ! -e "$(cat "$work/keyring")"
python -B -m unittest discover -s tests -p test_keys.py
gpg --batch --import keys/plasma-fusion-full-arch.asc >/dev/null 2>&1
sed 's/^://' "$rev" | gpg --batch --import >/dev/null 2>&1
gpg --batch --with-colons --list-keys 2>/dev/null | grep '^pub:r:' >/dev/null
echo '  OK private stdin only, public pin, working revocation and keyring cleanup'

rm "$rev" "$work/received"
generate 2 --repo "$repo" --revocation-out "$rev"
test ! -e "$work/received"
rm keys/FINGERPRINT keys/plasma-fusion-full-arch.asc
REJECT=yes generate 2 --repo "$repo" --revocation-out "$rev"
test ! -e "$(cat "$work/keyring")"
test "$(sha256sum <keys/FINGERPRINT)" = "$(sha256sum <"$work/received")"
test -s "$rev"
echo '  OK no key overwrite; failed upload preserves public identity and recovery'

# GnuPG can exit successfully with no matching key, and a pipe can deliver a
# partial export before failing. Neither may start a secret write.
export REAL_GPG
REAL_GPG=$(command -v gpg)
cat >"$work/fake/gpg" <<'EOF'
#!/bin/bash
if [[ " $* " == *" --export-secret-keys "* ]]; then
  if [[ $FAIL_EXPORT == empty ]]; then exit 0; fi
  echo '-----BEGIN PGP PRIVATE KEY BLOCK-----'
  exit 1
fi
exec "$REAL_GPG" "$@"
EOF
chmod 700 "$work/fake/gpg"
rm "$work/upload"
for failure in empty partial; do
  rm "$rev" keys/FINGERPRINT keys/plasma-fusion-full-arch.asc
  FAIL_EXPORT=$failure generate 2 --repo "$repo" --revocation-out "$rev"
  test -s "$rev"
  test ! -e "$work/upload"
done
echo '  OK no upload after an empty or failed private export'
