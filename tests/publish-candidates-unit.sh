#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail
work=$1
unset GH_TOKEN GITHUB_TOKEN GH_ENTERPRISE_TOKEN GITHUB_ENTERPRISE_TOKEN
export GH_CONFIG_DIR=$work/gh-config
export FAKE_RELEASE=$work/remote FAKE_STARTERS=$work/starters GH_LOG=$work/log
mkdir "$FAKE_RELEASE" "$FAKE_STARTERS" "$work/fake"
export PATH="$work/fake:$PATH"
db=plasma-fusion-full-candidates
other=plasma-fusion-full-beta
: >"$FAKE_RELEASE/$other.db"
cat >"$work/fake/gh" <<'FAKE'
#!/usr/bin/env python3
import hashlib
import json
import os
import shutil
import sys
from pathlib import Path

args = sys.argv[1:]
root = Path(os.environ["FAKE_RELEASE"])
starters = Path(os.environ["FAKE_STARTERS"])
with open(os.environ["GH_LOG"], "a") as log:
    print(" ".join(args), file=log)
tag = root.parent / "created"
assets = [(p.name, p) for p in sorted(root.iterdir())]
alternate = root.parent / "alternate-157.json"
if alternate.exists():
    assets.append(("set-157.json", alternate))

def asset_id(path):
    return int.from_bytes(hashlib.sha256(path.name.encode()).digest()[:6], "big") + 1

by_id = {asset_id(p): (name, p) for name, p in assets}
assert len(by_id) == len(assets)

def metadata(name, p):
    starter = (starters / name).exists()
    digest = f"sha256:{hashlib.sha256(p.read_bytes()).hexdigest()}"
    if name == os.getenv("BAD_DIGEST"):
        digest = "sha256:" + "0" * 64
    id_value = "unknown" if name == os.getenv("BAD_ID") else asset_id(p)
    return dict(id=id_value, name=name, digest=None if starter else digest,
                size=p.stat().st_size, state="starter" if starter else "uploaded")

if args[:2] == ["api", "repos/example/arch/releases/tags/candidates"]:
    if not tag.exists():
        print('gh: Not Found (HTTP 404)', file=sys.stderr)
        sys.exit(1)
    print(json.dumps(dict(id=1, prerelease=True, draft=False, tag_name="candidates")))
elif args[:2] == ["api", "repos/example/arch/releases/1/assets?per_page=100"]:
    assert "--paginate" in args and "--slurp" in args
    page = [metadata(name, p) for name, p in assets]
    if duplicate := os.getenv("DUPLICATE_ARCHIVE"):
        other = dict(next(a for a in page if a["name"] == duplicate))
        other.update(state="starter", digest=None, size=0)
        page.insert(0, other)
    print(json.dumps([page]))
elif args[0] == "api" and "repos/example/arch/releases/assets/" in args[1]:
    name, p = by_id[int(args[1].rsplit("/", 1)[1])]
    if args[2:] == ["--method", "DELETE"]:
        assert not (starters / name).exists(), f"deletion of incomplete {name}"
        if name == os.getenv("FAIL_DELETE"):
            sys.exit("simulated delete interruption")
        p.unlink()
    else:
        assert args[2:] == ["-H", "Accept: application/octet-stream"]
        assert not (starters / name).exists(), f"read of incomplete {name}"
        sys.stdout.buffer.write(p.read_bytes())
elif args[:3] == ["release", "create", "candidates"]:
    assert "--latest=false" in args and "--prerelease" in args
    tag.touch()
elif args[:3] == ["release", "upload", "candidates"]:
    assert args[3:5] == ["--repo", "example/arch"]
    for f in [arg for arg in args[5:] if arg != "--clobber"]:
        out = root / Path(f).name
        if out.exists():
            assert "--clobber" in args
            out.unlink()
        if out.name == os.getenv("FAIL_UPLOAD"):
            sys.exit("simulated upload interruption")
        shutil.copyfile(f, out)
        if out.name == os.getenv("INCOMPLETE_UPLOAD"):
            out.write_bytes(b"")
            (starters / out.name).touch()
else:
    sys.exit(f"unexpected fake gh arguments: {args!r}")
FAKE
chmod 700 "$work/fake/gh"

GNUPGHOME=$(mktemp -d "$work/gpg.XXXXXX")
export GNUPGHOME
trap 'gpgconf --kill all; rm -rf -- "$GNUPGHOME"' EXIT
for user in publisher other; do
  gpg --batch --pinentry-mode loopback --passphrase '' --quick-gen-key \
    "Fixture <$user@example.test>" ed25519 sign 1d >"$work/gpg" 2>&1
done
mkdir "$work/keys"
cp keys/never-sign.fpr "$work/keys/"
gpg --batch --with-colons --list-secret-keys publisher@example.test 2>"$work/gpg" |
  awk -F: '$1 == "fpr" {print $10}' >"$work/keys/FINGERPRINT"
pin=$(cat "$work/keys/FINGERPRINT")
gpg --batch --armor --export "$pin" >"$work/keys/plasma-fusion-full-arch.asc"
export GITHUB_REPOSITORY=example/arch GITHUB_RUN_ID=20000000057 GITHUB_RUN_ATTEMPT=3
export GITHUB_SHA=aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa
export ARTIFACT_ID=16613560283 UPLOAD_ATTEMPT=1
ARTIFACT_DIGEST=$(printf 'b%.0s' {1..64})
export ARTIFACT_DIGEST
declare -A numbers=()

make_signed() {
  local out=$1 n=$2
  numbers[$out]=$n
  bash tests/make-fixture-set.sh "$work/set-$n" "$n" repo
  sed -i 's|archledger/plasma-fusion-full-arch/actions|example/arch/actions|' \
    "$work/set-$n/set.json"
  BUILD_INPUTS=$(cat "$work/inputs.json")
  export BUILD_INPUTS
  local fixture
  fixture=$(gpg --batch --armor --export-secret-keys "$pin")
  PRIVATE_FIXTURE=$fixture SET=$n bash bin/sign-set.sh --db "$db" --key-env PRIVATE_FIXTURE \
    --keys-dir "$work/keys" "$work/set-$n" "$out"
}

make_output() {
  local out=$1 n=$2 mode=$3 pkg file
  bash tests/make-fixture-set.sh "$out" "$n" "$mode"
  for pkg in "$out"/*.pkg.tar.zst; do printf fixture >"$pkg.sig"; done
  for file in "$db.db" "$db.db.sig" "$db.files" "$db.files.sig"; do
    printf '%s:%s\n' "$n" "$file" >"$out/$file"
  done
  if [ "$mode" = throwaway ]; then printf fixture >"$out/trial-key-$n.asc"; fi
}

run_publish() {
  [[ $(command -v gh) == "$work/fake/gh" && -x $work/fake/gh ]] || exit 1
  local expected=$1 out=$2 why=${3-} status=0
  local -a options=()
  local number=${numbers[$out]-}
  if [ -n "$number" ]; then options=(--keys-dir "$work/keys"); fi
  SET=$number bash bin/publish-candidates.sh --repo example/arch --db "$db" "${options[@]}" "$out" \
    >"$work/output" 2>&1 || status=$?
  if [ "$status" != "$expected" ] ||
    { [ -n "$why" ] && ! grep -Fq -- "$why" "$work/output"; }; then
    cat "$work/output" >&2
    echo "expected exit $expected${why:+ with $why}; got exit $status" >&2
    exit 1
  fi
}

no_mutations() {
  if grep -Eq '^release (create|upload|delete-asset)|^api .* --method DELETE$' "$GH_LOG"; then
    cat "$GH_LOG" >&2
    exit 1
  fi
}

remote_id() {
  "$work/fake/gh" api 'repos/example/arch/releases/1/assets?per_page=100' --paginate --slurp |
    python -c 'import json, sys
print(next(asset["id"] for page in json.load(sys.stdin) for asset in page
           if asset["name"] == sys.argv[1]))' "$1"
}

deleted_ids() {
  sed -nE 's|^api repos/example/arch/releases/assets/([0-9]+) --method DELETE$|\1|p' "$GH_LOG"
}

one=$work/previous
two=$work/next
bash tests/make-fixture-set.sh "$work/trial-input" 157 throwaway
bash bin/sign-set.sh --db "$db" --throwaway --keys-dir "$work/keys" "$work/trial-input" "$one"
run_publish 0 "$one"
test -s "$FAKE_RELEASE/set-157.db"
test -s "$FAKE_RELEASE/set-157.json"
test -s "$FAKE_RELEASE/trial-key-157.asc"
python - "$GH_LOG" "$db" <<'PY'
import sys
from pathlib import Path
log, db = sys.argv[1:]
rows = Path(log).read_text().splitlines()
uploads = [r for r in rows if r.startswith("release upload ")]
assert len([r for r in rows if r.startswith("release create ")]) == 1
order = [next(i for i, r in enumerate(uploads) if "/" + name in r)
         for name in ("kwin-fusion-6.8.4.pf1-157-x86_64.pkg.tar.zst",
                      "set-157.json", "set-157.db", "trial-key-157.asc", f"{db}.db")]
assert order == sorted(set(order)), order
assert all("--clobber" not in uploads[i] for i in order[:-1])
PY
echo "  OK candidate release, ordered uploads, archived DB and trial key"

first=$FAKE_RELEASE/kwin-fusion-6.8.4.pf1-157-x86_64.pkg.tar.zst
printf mismatch >>"$first"
: >"$GH_LOG"
run_publish 4 "$one"
no_mutations
cp "$one/${first##*/}" "$first"
echo "  OK same asset name with different digest is refused without mutation"

: >"$GH_LOG"
run_publish 0 "$one"
no_mutations
echo "  OK byte-identical mutable aliases are not clobbered"
restored=plasma-fusion-navigation-0.9.1-157-x86_64.pkg.tar.zst
printf 'restored with different bytes\n' >"$FAKE_RELEASE/$restored"
printf fixture >"$FAKE_RELEASE/$restored.sig"
conflict=plasma-fusion-copytext-0.9.1-157-x86_64.pkg.tar.zst
python - "$FAKE_RELEASE/set-157.json" "$work/alternate-157.json" "$conflict" <<'PY'
import json
import sys
from pathlib import Path

original, alternate, name = sys.argv[1:]
manifest = json.loads(Path(original).read_text())
# In the fake listing, the second verified snapshot matches the uploaded package.
Path(alternate).write_text(json.dumps(manifest))
package = next(p for p in manifest["packages"] if p["file"] == name)
package["sha256"] = "0" * 64
Path(original).write_text(json.dumps(manifest))
PY
bad_id=plasma-fusion-decoration-0.9.1-157-x86_64.pkg.tar.zst
first_sig_id=$(remote_id "${first##*/}.sig")
first_pkg_id=$(remote_id "${first##*/}")
make_signed "$two" 158
record=artifact-158.json
check_signed_artifact_record() {
  if [[ ! -s $two/$record || ! -s $two/$record.sig ]]; then
    echo "missing signed $record" >&2
    exit 1
  fi
  gpg --batch --assert-signer "$pin" --verify "$two/$record.sig" "$two/$record" \
    >"$work/gpg" 2>&1
  python - "$work" "$two" "$db" <<'PY'
import hashlib
import json
import sys
from pathlib import Path

work, out, db = sys.argv[1:]
source = (Path(work) / "set-158/set.json").read_bytes()
assert (Path(out) / "set.json").read_bytes() == source
assert json.loads(source)["schema"] == 1
record = json.loads((Path(out) / "artifact-158.json").read_bytes())
signed_files = [Path(out) / f"{db}.{ext}" for ext in ("db.sig", "files", "files.sig")]
signed_files.extend(Path(out).glob("*.pkg.tar.zst.sig"))
assert len(signed_files) == 12
assert record == dict(
    repository="example/arch", set=158, run_id=20000000057, run_attempt=1,
    head_sha="a" * 40, artifact_id=16613560283, artifact_sha256="b" * 64,
    inputs=json.loads((Path(work) / "inputs.json").read_bytes()),
    manifest_sha256=hashlib.sha256(source).hexdigest(),
    database_sha256=hashlib.sha256((Path(out) / f"{db}.db").read_bytes()).hexdigest(),
    signed_files_sha256={p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in signed_files},
)
PY
  : >"$GH_LOG"
  mv "$two/$record.sig" "$work/good.sig"
  run_publish 2 "$two"
  gpg --batch --local-user other@example.test --detach-sign "$two/$record"
  run_publish 2 "$two" signature
  mv "$work/good.sig" "$two/$record.sig"
  gpg --batch --with-colons --list-secret-keys other@example.test 2>"$work/gpg" |
    awk -F: '$1 == "fpr" {print $10}' >"$work/keys/FINGERPRINT"
  run_publish 2 "$two" signature
  printf '%s\n' "$pin" >"$work/keys/FINGERPRINT"
  for path in "$two/$db.db" "$two/set.json" "$two/$record"; do
    cp "$path" "$work/original"
    printf ' ' >>"$path"
    run_publish 2 "$two"
    mv "$work/original" "$path"
  done
  ARTIFACT_ID=222 run_publish 2 "$two"
  UPLOAD_ATTEMPT=2 run_publish 2 "$two"
  ARTIFACT_DIGEST=${ARTIFACT_DIGEST/b/a} run_publish 2 "$two"
  test ! -s "$GH_LOG"
  echo "  OK check_signed_artifact_record: pinned signature and all bindings before gh"
}
check_signed_artifact_record
for alias in "current-$db.json" "$db.db" "$db.files.sig" "$other.db"; do
  : >"$GH_LOG"
  DUPLICATE_ARCHIVE=$alias run_publish 4 "$two" "$alias"
  no_mutations
done
echo "  OK duplicate control aliases fail before mutation"

for asset in set-157.json set-157.db trial-key-157.asc bad-key other-key other-target; do
  copy=$work/uncertain
  cp -R "$FAKE_RELEASE" "$copy"
  case $asset in
    bad-key)
      printf 'partial' >"$copy/trial-key-157.asc"
      FAKE_RELEASE=$copy run_publish 0 "$two" ;;
    other-key)
      cp "$work/keys/plasma-fusion-full-arch.asc" "$copy/trial-key-157.asc"
      FAKE_RELEASE=$copy run_publish 0 "$two" ;;
    other-target)
      sed -i 's/"target": "testing"/"target": "extra"/' "$copy/set-157.json"
      FAKE_RELEASE=$copy run_publish 0 "$two" ;;
    *) FAKE_RELEASE=$copy DUPLICATE_ARCHIVE=$asset run_publish 0 "$two" ;;
  esac
  test -s "$copy/${first##*/}"
  test -s "$copy/${first##*/}.sig"
  rm -rf "$copy"
done
echo "  OK incomplete, ambiguous and unrelated trial evidence preserves packages"

: >"$GH_LOG"
BAD_ID=$bad_id run_publish 0 "$two"
python - "$GH_LOG" "$FAKE_RELEASE" "$two" "$db" <<'PY'
import sys
from pathlib import Path

log, remote, out, db = sys.argv[1:]
uploads = [s for s in Path(log).read_text().splitlines() if s.startswith("release upload ")]
aliases = next(i for i, s in enumerate(uploads) if "--clobber" in s)
for name in ["artifact-158.json", "artifact-158.json.sig", "set-158.json", "set-158.db"]:
    assert any(Path(arg).name == name for s in uploads[:aliases] for arg in s.split())
    source = {"set-158.json": "set.json", "set-158.db": db + ".db"}.get(name, name)
    assert (Path(remote) / name).read_bytes() == (Path(out) / source).read_bytes()
PY
if [ ! -f "$FAKE_RELEASE/$restored" ] || [ ! -f "$FAKE_RELEASE/$restored.sig" ]; then
  echo "pruning removed a same-name replacement or its signature" >&2
  exit 1
fi
test "$(cat "$FAKE_RELEASE/$restored")" = 'restored with different bytes'
test "$(cat "$FAKE_RELEASE/$restored.sig")" = fixture
for keep in "$restored" "$conflict" "$bad_id"; do
  test -s "$FAKE_RELEASE/$keep"
  test -s "$FAKE_RELEASE/$keep.sig"
  grep -F "Keeping $keep" "$work/output" >/dev/null
done
grep -Fx "Keeping $conflict and any signature: conflicting inventory" "$work/output" >/dev/null
test "$(deleted_ids | sed -n '1,2p')" = "$first_sig_id"$'\n'"$first_pkg_id"
echo "  OK pruning binds package bytes, preserves ambiguous or invalid IDs, and deletes by ID"
[[ ! -e $first && ! -e $first.sig ]]
test -f "$FAKE_RELEASE/$other.db"
test -f "$FAKE_RELEASE/set-157.json"
test -f "$FAKE_RELEASE/set-157.db"
test -f "$FAKE_RELEASE/trial-key-157.asc"
test ! -e "$FAKE_RELEASE/trial-key-158.asc"
test "$(cat "$FAKE_RELEASE/current-$db.json")" = "$(cat "$two/set.json")"
echo "  OK replacement retires only previous package assets and retains snapshots"

: >"$GH_LOG"
for name in "$record" "$record.sig"; do
  touch "$FAKE_STARTERS/$name"
  run_publish 4 "$two"
  rm "$FAKE_STARTERS/$name"
  BAD_DIGEST=$name run_publish 4 "$two"
  mv "$FAKE_RELEASE/$name" "$work/"
  run_publish 4 "$two"
done
mv "$work/$record" "$work/$record.sig" "$FAKE_RELEASE/"
for field in artifact_id run_attempt; do
  python - "$two/$record" "$field" <<'PY'
import json
import sys
from pathlib import Path

path = Path(sys.argv[1])
record = json.loads(path.read_bytes())
record[sys.argv[2]] += 1
path.write_text(json.dumps(record, indent=2, sort_keys=True) + "\n")
PY
  gpg --batch --yes --local-user "$pin" --detach-sign "$two/$record"
  if [ "$field" = artifact_id ]; then
    ARTIFACT_ID=16613560284 run_publish 4 "$two" "$record"
  else
    UPLOAD_ATTEMPT=2 run_publish 4 "$two" "$record"
  fi
  cp "$FAKE_RELEASE/$record" "$FAKE_RELEASE/$record.sig" "$two/"
done
no_mutations
echo "  OK incomplete, absent and differently bound signed records cannot replace a snapshot"

: >"$GH_LOG"
cp "$two/$db.db.sig" "$work/database.sig"
printf changed >>"$two/$db.db.sig"
run_publish 4 "$two" "$db.db.sig"
mv "$work/database.sig" "$two/$db.db.sig"
no_mutations
echo "  OK a retry cannot re-sign aliases for the same current set"

current=current-$db.json
kwin_158=kwin-fusion-6.8.4.pf1-158-x86_64.pkg.tar.zst
mv "$FAKE_RELEASE/set-158.json" "$work/archived-158"
: >"$GH_LOG"
run_publish 2 "$one" 'newer set 158'
no_mutations
mv "$work/archived-158" "$FAKE_RELEASE/set-158.json"
echo "  OK older set cannot replace the verified current set"

# The other database's retained set has a higher number, independent of this database.
beta=$work/beta
make_output "$beta" 800 repo
sed 's/"target": "testing"/"target": "kde-unstable"/' "$beta/set.json" \
  >"$FAKE_RELEASE/set-800.json"
beta_pkg=kwin-fusion-6.8.4.pf1-800-x86_64.pkg.tar.zst
cp "$beta/$beta_pkg" "$beta/$beta_pkg.sig" "$FAKE_RELEASE/"
cp "$FAKE_RELEASE/set-800.json" "$FAKE_RELEASE/current-$other.json"
# An older beta set must also survive a newer publication to the other database.
old_beta=$work/old-beta
make_output "$old_beta" 156 repo
sed 's/"target": "testing"/"target": "kde-unstable"/' "$old_beta/set.json" \
  >"$FAKE_RELEASE/set-156.json"
old_beta_pkg=kwin-fusion-6.8.4.pf1-156-x86_64.pkg.tar.zst
cp "$old_beta/$old_beta_pkg" "$old_beta/$old_beta_pkg.sig" "$FAKE_RELEASE/"
rebuild=$work/rebuild
make_output "$rebuild" 801 repo
sed 's/"candidate"/"rebuild"/;s/"testing"/"extra"/;s/"built_from": "commit"/"built_from": "tag"/' \
  "$rebuild/set.json" >"$FAKE_RELEASE/set-801.json"
unknown=kwin-fusion-6.8.4.pf1-115-x86_64.pkg.tar.zst
printf orphan >"$FAKE_RELEASE/$unknown"
bare_old=plasma-fusion-settings-0.9.1-157-x86_64.pkg.tar.zst.sig
test ! -e "$FAKE_RELEASE/${bare_old%.sig}"
printf 'orphan signature\n' >"$FAKE_RELEASE/$bare_old"
touch "$FAKE_RELEASE/set-900.json" "$FAKE_STARTERS/set-900.json"
starter_old=plasma-fusion-style-0.9.1-157-x86_64.pkg.tar.zst.sig
touch "$FAKE_RELEASE/$starter_old" "$FAKE_STARTERS/$starter_old"

three=$work/third
make_signed "$three" 159
FAIL_UPLOAD=$current run_publish 2 "$three"
test ! -e "$FAKE_RELEASE/$current"
test -s "$FAKE_RELEASE/set-159.json"
test -s "$FAKE_RELEASE/$kwin_158"
: >"$GH_LOG"
run_publish 2 "$two" 'newer set 159'
no_mutations
echo "  OK archived manifest prevents rollback after delete-then-fail of current"

for alias in "$db.db.sig" "$db.files.sig" "$db.files"; do
  cp "$three/$alias" "$work/saved-alias"
  printf changed >>"$three/$alias"
  : >"$GH_LOG"
  run_publish 4 "$three" "$alias"
  no_mutations
  mv "$work/saved-alias" "$three/$alias"
done
echo "  OK losing current does not permit different signed output on retry"

sig_158_id=$(remote_id "$kwin_158.sig")
pkg_158_id=$(remote_id "$kwin_158")
: >"$GH_LOG"
FAIL_DELETE=$kwin_158.sig run_publish 2 "$three"
test "$(cat "$FAKE_RELEASE/$current")" = "$(cat "$three/set.json")"
test -s "$FAKE_RELEASE/$kwin_158"
test -s "$FAKE_RELEASE/$kwin_158.sig"
test "$(deleted_ids)" = "$sig_158_id"
test "$(grep -c '^release upload ' "$GH_LOG")" = 1
grep -E '^release upload ' "$GH_LOG" | grep -F "/$current" >/dev/null
: >"$GH_LOG"
FAIL_DELETE=$kwin_158 run_publish 2 "$three"
test -s "$FAKE_RELEASE/$kwin_158"
test ! -e "$FAKE_RELEASE/$kwin_158.sig"
test "$(deleted_ids)" = "$sig_158_id"$'\n'"$pkg_158_id"
# The next attempt must use a fresh inventory, including a replacement made amid pruning.
newly_restored=plasma-fusion-navigation-0.9.1-158-x86_64.pkg.tar.zst
printf 'restored between attempts\n' >"$FAKE_RELEASE/$newly_restored"
: >"$GH_LOG"
run_publish 0 "$three"
if grep -Eq '^release (create|upload)' "$GH_LOG"; then exit 1; fi
test "$(deleted_ids | sed -n '1p')" = "$pkg_158_id"
[[ ! -e $FAKE_RELEASE/$kwin_158 && ! -e $FAKE_RELEASE/$kwin_158.sig ]]
test -f "$FAKE_RELEASE/$starter_old"
test "$(cat "$FAKE_RELEASE/$newly_restored")" = 'restored between attempts'
test "$(sha256sum <"$FAKE_RELEASE/$newly_restored.sig")" = \
  "$(sha256sum <"$two/$newly_restored.sig")"
grep -F "Keeping $bare_old" "$work/output" >/dev/null
echo "  OK same signed bytes resume current and pruning without clobbering equal aliases"

four=$work/fourth
five=$work/fifth
make_signed "$four" 160
FAIL_UPLOAD=$db.db run_publish 2 "$four"
test ! -e "$FAKE_RELEASE/$db.db"
test "$(cat "$FAKE_RELEASE/$current")" = "$(cat "$three/set.json")"
test -s "$FAKE_RELEASE/set-160.json"
kwin_160=kwin-fusion-6.8.4.pf1-160-x86_64.pkg.tar.zst
printf resigned >"$four/$kwin_160.sig"
: >"$GH_LOG"
run_publish 4 "$four" "$kwin_160.sig"
no_mutations
mv "$FAKE_RELEASE/$kwin_160.sig" "$work/detached"
run_publish 4 "$four" "$kwin_160.sig"
no_mutations
mv "$work/detached" "$FAKE_RELEASE/$kwin_160.sig"
echo "  OK a missing remote package signature cannot be replaced with new bytes"
make_signed "$five" 161
run_publish 0 "$five"
test "$(cat "$FAKE_RELEASE/$current")" = "$(cat "$five/set.json")"
for n in 158 159 160; do
  name=kwin-fusion-6.8.4.pf1-$n-x86_64.pkg.tar.zst
  [[ ! -e $FAKE_RELEASE/$name && ! -e $FAKE_RELEASE/$name.sig ]]
  test -f "$FAKE_RELEASE/set-$n.json"
  test -f "$FAKE_RELEASE/set-$n.db"
  test -s "$FAKE_RELEASE/artifact-$n.json"
  test -s "$FAKE_RELEASE/artifact-$n.json.sig"
done
for keep in "$other.db" "current-$other.json" "$beta_pkg" "$beta_pkg.sig" "$unknown" \
  set-156.json "$old_beta_pkg" "$old_beta_pkg.sig" set-157.json set-157.db trial-key-157.asc \
  set-800.json set-801.json set-900.json "$starter_old" "$bare_old" \
  "$restored" "$restored.sig" "$conflict" "$conflict.sig" \
  "$newly_restored" "$newly_restored.sig"; do
  test -f "$FAKE_RELEASE/$keep"
done
echo "  OK changed immutable asset is refused; a fresh set recovers and prunes only known names"

: >"$GH_LOG"
printf 'not a manifest\n' >"$FAKE_RELEASE/set-162.json"
run_publish 2 "$five" 'set-162.json'
no_mutations
cp "$five/set.json" "$FAKE_RELEASE/set-162.json"
run_publish 2 "$five" 'set-162.json'
no_mutations
rm -- "$FAKE_RELEASE/set-162.json"
BAD_DIGEST=set-159.json run_publish 2 "$five" 'set-159.json'
no_mutations
echo "  OK uploaded snapshots fail closed on malformed data, wrong names and digest mismatch"

# A failed GitHub upload can leave a zero-byte starter occupying a mutable alias.
: >"$FAKE_RELEASE/$current"
touch "$FAKE_STARTERS/$current"
: >"$GH_LOG"
run_publish 2 "$five" 'incomplete'
no_mutations
test ! -s "$FAKE_RELEASE/$current"
echo "  OK an unfinished alias is neither used nor automatically replaced"

rm "$FAKE_STARTERS/$current"
cp "$five/set.json" "$FAKE_RELEASE/$current"
six=$work/sixth
make_signed "$six" 162
kwin_161=kwin-fusion-6.8.4.pf1-161-x86_64.pkg.tar.zst
kwin_162=kwin-fusion-6.8.4.pf1-162-x86_64.pkg.tar.zst
for incomplete in "$kwin_162" "$kwin_162.sig" "$db.db.sig" "$db.files" "$current"; do
  (
    export FAKE_RELEASE=$work/partial FAKE_STARTERS=$work/incomplete
    cp -R "$work/remote" "$FAKE_RELEASE"
    cp -R "$work/starters" "$FAKE_STARTERS"
    : >"$GH_LOG"
    INCOMPLETE_UPLOAD=$incomplete run_publish 4 "$six" "$incomplete"
    test -s "$FAKE_RELEASE/$kwin_161"
    test -s "$FAKE_RELEASE/$kwin_161.sig"
    test -z "$(deleted_ids)"
    if [[ $incomplete != "$current" ]]; then
      test "$(cat "$FAKE_RELEASE/$current")" = "$(cat "$five/set.json")"
    fi
    rm -rf "$FAKE_RELEASE" "$FAKE_STARTERS"
  )
done
echo "  OK packages and aliases must finish before advancing current or pruning"

for broken in set-161.json artifact-161.json.sig artifact-161.json "$kwin_161.sig"; do
  (
    export FAKE_RELEASE=$work/untrusted
    cp -R "$work/remote" "$FAKE_RELEASE"
    if [[ $broken == artifact-161.json ]]; then
      rm "$FAKE_RELEASE/$broken"
    elif [[ $broken == "$kwin_161.sig" ]]; then
      cp "$six/$kwin_162.sig" "$FAKE_RELEASE/$broken"
    elif [[ $broken == *.sig ]]; then
      cp "$FAKE_RELEASE/artifact-160.json.sig" "$FAKE_RELEASE/$broken"
    else
      printf ' ' >>"$FAKE_RELEASE/$broken"
    fi
    run_publish 0 "$six"
    test -s "$FAKE_RELEASE/$kwin_161"
    test -s "$FAKE_RELEASE/$kwin_161.sig"
    rm -rf "$FAKE_RELEASE"
  )
done
echo "  OK unauthenticated archives do not authorize deletion"

for name in artifact-161.json artifact-161.json.sig set-161.json set-161.db; do
  (
    export FAKE_RELEASE=$work/ambiguous
    cp -R "$work/remote" "$FAKE_RELEASE"
    DUPLICATE_ARCHIVE=$name run_publish 0 "$six"
    test -s "$FAKE_RELEASE/$kwin_161"
    test -s "$FAKE_RELEASE/$kwin_161.sig"
    rm -rf "$FAKE_RELEASE"
  )
done
echo "  OK duplicate signed archive names preserve the corresponding packages"

bash tests/make-fixture-set.sh "$work/input-156" 156 throwaway
bash bin/sign-set.sh --db "$db" --throwaway --keys-dir "$work/keys" \
  "$work/input-156" "$work/signed-156"
for fault in other-current missing-current incomplete-key eligible; do
  (
    export FAKE_RELEASE=$work/foreign FAKE_STARTERS=$work/foreign-starters
    cp -R "$work/remote" "$FAKE_RELEASE"
    cp -R "$work/starters" "$FAKE_STARTERS"
    cp "$work/signed-156/set.json" "$FAKE_RELEASE/set-156.json"
    cp "$work/signed-156/$db.db" "$FAKE_RELEASE/set-156.db"
    cp "$work/signed-156"/{trial-key-156.asc,"$old_beta_pkg","$old_beta_pkg.sig"} "$FAKE_RELEASE/"
    if [[ $fault == other-current ]]; then
      sed 's/"target": "testing"/"target": "kde-unstable"/' "$FAKE_RELEASE/set-156.json" \
        >"$FAKE_RELEASE/current-$other.json"
    elif [[ $fault == missing-current ]]; then
      cp "$work/signed-156/$db.db" "$FAKE_RELEASE/$other.db"
      rm "$FAKE_RELEASE/current-$other.json"
    elif [[ $fault == incomplete-key ]]; then
      touch "$FAKE_STARTERS/trial-key-156.asc"
    fi
    run_publish 0 "$six"
    if [[ $fault == eligible ]]; then
      test ! -e "$FAKE_RELEASE/$old_beta_pkg"
      test ! -e "$FAKE_RELEASE/$old_beta_pkg.sig"
    else
      test -s "$FAKE_RELEASE/$old_beta_pkg"
      test -s "$FAKE_RELEASE/$old_beta_pkg.sig"
    fi
    rm -rf "$FAKE_RELEASE" "$FAKE_STARTERS"
  )
done
echo "  OK foreign current sets and unconfirmed trial keys never authorize cleanup"

: >"$GH_LOG"
INCOMPLETE_UPLOAD=artifact-162.json.sig run_publish 4 "$six" 'artifact-162.json.sig'
if grep -Fq -- '--clobber' "$GH_LOG"; then exit 1; fi
test ! -s "$work/remote/artifact-162.json.sig"
echo "  OK aliases wait for both uploaded record digests"
