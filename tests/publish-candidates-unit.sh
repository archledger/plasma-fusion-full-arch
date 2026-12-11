#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail
work=$1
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
assets = sorted(root.iterdir())

def metadata(i, p):
    starter = (starters / p.name).exists()
    digest = f"sha256:{hashlib.sha256(p.read_bytes()).hexdigest()}"
    if p.name == os.getenv("BAD_DIGEST"):
        digest = "sha256:" + "0" * 64
    return dict(id=i, name=p.name, digest=None if starter else digest,
                size=p.stat().st_size, state="starter" if starter else "uploaded")

if args[:2] == ["api", "repos/example/arch/releases/tags/candidates"]:
    if not tag.exists():
        print('gh: Not Found (HTTP 404)', file=sys.stderr)
        sys.exit(1)
    print(json.dumps(dict(id=1, prerelease=True, draft=False, tag_name="candidates")))
elif args[:2] == ["api", "repos/example/arch/releases/1/assets?per_page=100"]:
    assert "--paginate" in args and "--slurp" in args
    print(json.dumps([[metadata(i, p) for i, p in enumerate(assets, 100)]]))
elif args[0] == "api" and "repos/example/arch/releases/assets/" in args[1]:
    p = assets[int(args[1].rsplit("/", 1)[1]) - 100]
    assert "Accept: application/octet-stream" in args
    assert not (starters / p.name).exists(), f"read of incomplete {p.name}"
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
elif args[:3] == ["release", "delete-asset", "candidates"]:
    assert args[4:] == ["--repo", "example/arch", "--yes"]
    if args[3] == os.getenv("FAIL_DELETE"):
        sys.exit("simulated delete interruption")
    (root / args[3]).unlink()
else:
    sys.exit(f"unexpected fake gh arguments: {args!r}")
FAKE
chmod +x "$work/fake/gh"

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
  local expected=$1 out=$2 why=${3-} status=0
  bash bin/publish-candidates.sh --repo example/arch --db "$db" "$out" \
    >"$work/output" 2>&1 || status=$?
  if [ "$status" != "$expected" ] ||
    { [ -n "$why" ] && ! grep -Fq -- "$why" "$work/output"; }; then
    cat "$work/output" >&2
    echo "expected exit $expected${why:+ with $why}; got exit $status" >&2
    exit 1
  fi
}

no_mutations() {
  if grep -Eq '^release (create|upload|delete-asset)' "$GH_LOG"; then
    cat "$GH_LOG" >&2
    exit 1
  fi
}

one=$work/previous
two=$work/next
make_output "$one" 157 throwaway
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
make_output "$two" 158 repo
run_publish 0 "$two"
[[ ! -e $first && ! -e $first.sig ]]
test -f "$FAKE_RELEASE/$other.db"
test -f "$FAKE_RELEASE/set-157.json"
test -f "$FAKE_RELEASE/set-157.db"
test -f "$FAKE_RELEASE/trial-key-157.asc"
test ! -e "$FAKE_RELEASE/trial-key-158.asc"
test "$(cat "$FAKE_RELEASE/current-$db.json")" = "$(cat "$two/set.json")"
echo "  OK replacement retires only previous package assets and retains snapshots"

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
rebuild=$work/rebuild
make_output "$rebuild" 801 repo
sed 's/"candidate"/"rebuild"/;s/"testing"/"extra"/;s/"built_from": "commit"/"built_from": "tag"/' \
  "$rebuild/set.json" >"$FAKE_RELEASE/set-801.json"
unknown=kwin-fusion-6.8.4.pf1-115-x86_64.pkg.tar.zst
printf orphan >"$FAKE_RELEASE/$unknown"
touch "$FAKE_RELEASE/set-900.json" "$FAKE_STARTERS/set-900.json"
starter_old=plasma-fusion-style-0.9.1-157-x86_64.pkg.tar.zst.sig
touch "$FAKE_RELEASE/$starter_old" "$FAKE_STARTERS/$starter_old"

three=$work/third
make_output "$three" 159 repo
FAIL_UPLOAD=$current run_publish 2 "$three"
test ! -e "$FAKE_RELEASE/$current"
test -s "$FAKE_RELEASE/set-159.json"
test -s "$FAKE_RELEASE/$kwin_158"
: >"$GH_LOG"
run_publish 2 "$two" 'newer set 159'
no_mutations
echo "  OK archived manifest prevents rollback after delete-then-fail of current"

: >"$GH_LOG"
FAIL_DELETE=$kwin_158 run_publish 2 "$three"
test "$(cat "$FAKE_RELEASE/$current")" = "$(cat "$three/set.json")"
test -s "$FAKE_RELEASE/$kwin_158"
test "$(grep -c '^release upload ' "$GH_LOG")" = 1
grep -E '^release upload ' "$GH_LOG" | grep -F "/$current" >/dev/null
: >"$GH_LOG"
run_publish 0 "$three"
if grep -Eq '^release (create|upload)' "$GH_LOG"; then exit 1; fi
[[ ! -e $FAKE_RELEASE/$kwin_158 && ! -e $FAKE_RELEASE/$kwin_158.sig ]]
test -f "$FAKE_RELEASE/$starter_old"
echo "  OK same signed bytes resume current and pruning without clobbering equal aliases"

four=$work/fourth
five=$work/fifth
make_output "$four" 160 repo
FAIL_UPLOAD=$db.db run_publish 2 "$four"
test ! -e "$FAKE_RELEASE/$db.db"
test "$(cat "$FAKE_RELEASE/$current")" = "$(cat "$three/set.json")"
test -s "$FAKE_RELEASE/set-160.json"
kwin_160=kwin-fusion-6.8.4.pf1-160-x86_64.pkg.tar.zst
printf resigned >"$four/$kwin_160.sig"
: >"$GH_LOG"
run_publish 4 "$four" "$kwin_160.sig"
no_mutations
make_output "$five" 161 repo
run_publish 0 "$five"
test "$(cat "$FAKE_RELEASE/$current")" = "$(cat "$five/set.json")"
for n in 159 160; do
  name=kwin-fusion-6.8.4.pf1-$n-x86_64.pkg.tar.zst
  [[ ! -e $FAKE_RELEASE/$name && ! -e $FAKE_RELEASE/$name.sig ]]
  test -f "$FAKE_RELEASE/set-$n.json"
  test -f "$FAKE_RELEASE/set-$n.db"
done
for keep in "$other.db" "current-$other.json" "$beta_pkg" "$beta_pkg.sig" "$unknown" \
  set-157.json set-157.db trial-key-157.asc set-800.json set-801.json set-900.json \
  "$starter_old"; do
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
