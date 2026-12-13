#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail
work=$1
unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN
export GH_CONFIG_DIR=$work/gh-config
setdir=$work/set
bash tests/make-fixture-set.sh "$setdir"
mkdir "$work/fake"
export PATH="$work/fake:$PATH" GH_LOG="$work/log" MODE=good
export TEMPLATES=$PWD/tests/fixtures
cat >"$work/fake/gh" <<'FAKE'
#!/usr/bin/env python3
import hashlib
import json
import os
import sys
from pathlib import Path

args = sys.argv[1:]
file = Path(args[2])
assert args[:2] == ["attestation", "verify"]
with open(os.environ["GH_LOG"], "a") as log:
    print(" ".join(args[:2] + ["FILE"] + args[3:]), file=log)
digest = hashlib.sha256(file.read_bytes()).hexdigest()
mode = os.environ["MODE"] if file.name.startswith("kwin-fusion-") else "good"
if mode == "missing" or file.read_bytes().endswith(b"changed"):
    sys.exit(1)
template = "other-run" if mode == "other-run" else "current-run"
data = json.loads((Path(os.environ["TEMPLATES"]) / f"attestation-{template}.json").read_text())
result = data[0]["verificationResult"]
cert = result["signature"]["certificate"]
if mode in {"2", "3"}:
    cert["runInvocationURI"] = cert["runInvocationURI"][:-1] + mode
if os.environ.get("ALL_SECOND") and mode == "good":
    cert["runInvocationURI"] = cert["runInvocationURI"][:-1] + "2"
if mode == "other-commit":
    cert["sourceRepositoryDigest"] = "b" * 40
subject = result["statement"]["subject"][0]
subject["name"] = file.name
if mode != "other-digest":
    subject["digest"]["sha256"] = digest
print(json.dumps(data))
FAKE
chmod 700 "$work/fake/gh"

verify() {
  [[ $(command -v gh) == "$work/fake/gh" && -x $work/fake/gh ]] || exit 1
  local status=0 expected=$1 why=$2
  shift 2
  bash bin/verify-provenance.sh "$@" --repo example/arch --run-id 222 --run-attempt 2 \
    --commit aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa "$setdir" >"$work/output" 2>&1 \
    || status=$?
  if [ "$status" != "$expected" ] ||
    { [ -n "$why" ] && ! grep -Eq -- "$why" "$work/output"; }; then
    cat "$work/output" >&2
    echo "expected exit $expected and '$why'; got exit $status" >&2
    exit 1
  fi
}

MODE=missing verify 7 'no attestation for kwin-fusion-'
MODE=other-run verify 7 'was attested by run 111, this is run 222'
MODE=other-digest verify 7 'digest .* differs from its attestation'
kwin=$setdir/kwin-fusion-6.8.4.pf1-157-x86_64.pkg.tar.zst
cp "$kwin" "$work/original"
printf changed >>"$kwin"
verify 7 'no attestation for kwin-fusion-'
mv "$work/original" "$kwin"
MODE=other-commit verify 7 'commit'
MODE=2 verify 0 ''
MODE=3 verify 7 'attempt'
echo "  OK missing attestations, run, digest, commit and attempt gates"

MODE=2 verify 7 'attempt' --exact-attempt
ALL_SECOND=1 verify 0 '' --exact-attempt
echo "  OK exact attempt requires a matching certificate for every package"

: >"$GH_LOG"
verify 0 ''
options='--repo example/arch --signer-workflow example/arch/.github/workflows/build.yml'
options+=" --source-ref refs/heads/main --source-digest $(printf 'a%.0s' {1..40})"
options+=' --deny-self-hosted-runners --format json'
test "$(grep -Fxc "attestation verify FILE $options" "$GH_LOG")" = 9
test "$(wc -l <"$GH_LOG")" = 9
echo "  OK attested set and identity flags for every package"

mv "$kwin" "$work/original"
ln -s "$work/original" "$kwin"
: >"$GH_LOG"
verify 7 'regular'
test ! -s "$GH_LOG"
echo "  OK symlink rejected before calling gh"
