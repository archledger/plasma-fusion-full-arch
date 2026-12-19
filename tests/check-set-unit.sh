#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail
work=$1
pkgbuild=$work/PKGBUILD
run_url=https://github.com/archledger/plasma-fusion-full-arch/actions/runs/20000000057
cat >"$pkgbuild" <<'RECIPE'
pkgbase=plasma-fusion
pkgname=(plasma-fusion plasma-fusion-decoration plasma-fusion-settings
         plasma-fusion-navigation plasma-fusion-quicklook plasma-fusion-copytext
         plasma-fusion-style)
pkgver=0.9.1
RECIPE

# run_check EXPECTED WHY [OPTION...]: check-set.sh on $setdir with the extra OPTIONs.
run_check() {
  local expected=$1 why=$2 status=0
  shift 2
  bash bin/check-set.sh --inputs "$work/inputs.json" --pf-pkgbuild-text "$pkgbuild" \
    --set 157 --run-url "$run_url" "$@" "$setdir" >"$work/output" 2>&1 || status=$?
  if [ "$status" != "$expected" ] ||
    { [ -n "$why" ] && ! grep -Fq -- "$why" "$work/output"; }; then
    cat "$work/output" >&2
    echo "expected exit $expected and '$why'; got exit $status" >&2
    exit 1
  fi
}

for entry in 'wrong-name:pkgname' 'wrong-fork-version:pkgver' 'wrong-rel:pkgver' \
  'wrong-source:source=' 'wrong-recipes:recipes=' 'missing-conflict:conflict' \
  'missing-epoch:conflict' 'missing-exact:depend' 'unknown-field:.PKGINFO'; do
  setdir=$work/${entry%:*}
  bash tests/make-fixture-set.sh "$setdir" 157 repo "${entry%:*}"
  run_check 2 "${entry#*:}"
  echo "  OK ${entry%:*}"
done

setdir=$work/valid
bash tests/make-fixture-set.sh "$setdir"
run_check 0 ''
echo "  OK requested set"

# R28: live_set belongs to a rebuild. A candidate's is absent (GitHub omits an unsent input whose
# default is "") or blank.
cp "$work/inputs.json" "$work/request.json"
for live_set in '"157"' '"x"' '157'; do
  sed "s/}\$/, \"live_set\": $live_set}/" "$work/request.json" >"$work/inputs.json"
  run_check 2 'live_set'
done
sed 's/}$/, "live_set": ""}/' "$work/request.json" >"$work/inputs.json"
run_check 0 ''
mv "$work/request.json" "$work/inputs.json"
echo "  OK a candidate's live_set is absent or blank"

# A rebuild's live_set is required: the number of the live set it rebuilds.
python - "$work/rebuild.json" <<'PY'
import json
import sys
from pathlib import Path

manifest = json.loads(Path("tests/fixtures/set-157.json").read_text())
manifest.update(kind="rebuild", target="extra", built_from="tag")
Path(sys.argv[1]).write_text(json.dumps(manifest))
PY
mkdir "$work/rebuild"
FIXTURE_JSON=$work/rebuild.json bash tests/make-fixture-set.sh "$work/rebuild/set"
candidate=$setdir
setdir=$work/rebuild/set
cp "$work/inputs.json" "$work/request.json"
for live_set in omitted '""' '"0"' '"0157"' '"x"' '157'; do
  if [ "$live_set" = omitted ]; then
    cp "$work/rebuild/inputs.json" "$work/inputs.json"
  else
    sed "s/}\$/, \"live_set\": $live_set}/" "$work/rebuild/inputs.json" >"$work/inputs.json"
  fi
  run_check 2 'live_set'
done
sed 's/}$/, "live_set": "157"}/' "$work/rebuild/inputs.json" >"$work/inputs.json"
run_check 0 ''
mv "$work/request.json" "$work/inputs.json"
setdir=$candidate
echo "  OK a rebuild requires a positive decimal live_set"

cp "$setdir/set.json" "$work/requested-set.json"
cp "$work/inputs.json" "$work/request.json"
sed 's/"v0.9.1"/null/' "$work/requested-set.json" >"$setdir/set.json"
run_check 2 'tags'
for tag in omitted '""' null; do
  if [ "$tag" = omitted ]; then
    sed 's/"pf_tag": "v0.9.1", //' "$work/request.json" >"$work/inputs.json"
  else
    sed "s/\"v0.9.1\"/$tag/" "$work/request.json" >"$work/inputs.json"
  fi
  run_check 2 'pf_tag'
done
sed -i 's/"signing": "repo"/"signing": "throwaway"/' "$work/inputs.json" "$setdir/set.json"
run_check 0 ''
sed 's/v0.9.1/v0.9.2/' "$work/request.json" >"$work/inputs.json"
sed 's/v0.9.1/v0.9.2/' "$work/requested-set.json" >"$setdir/set.json"
run_check 2 'pf_tag'
mv "$work/request.json" "$work/inputs.json"
echo "  OK only a trial can omit the intended Plasma Fusion tag"

for field in run_url image approval; do
  python - "$work/requested-set.json" "$setdir/set.json" "$field" <<'PY'
import json
import sys
from pathlib import Path

source, output, field = sys.argv[1:]
manifest = json.loads(Path(source).read_text())
values = {
    "run_url": "https://github.com/archledger/plasma-fusion-full-arch/actions/runs/20000000058",
    "image": "docker.io/library/archlinux@sha256:" + "0" * 64,
    "approval": [{
        "repo": "archledger/kwin", "commit": "a" * 40, "context": "full-profile/arch",
        "state": "success", "description": "set=157", "target_url": None,
        "created_at": "2026-12-11T06:00:00Z",
    }],
}
manifest[field] = values[field]
Path(output).write_text(json.dumps(manifest) + "\n")
PY
  run_check 2 "set.json $field"
  echo "  OK otherwise-valid $field cannot override the trusted build context"
done
mv "$work/requested-set.json" "$setdir/set.json"

# --image-ref FILE (R44): a promotion passes the image pin at the build workflow commit, which
# decides even after this checkout's image.ref has moved on.
python -c 'import json, sys; print(json.load(open(sys.argv[1]))["image"])' "$setdir/set.json" \
  >"$work/image-at-build.ref"
printf 'docker.io/library/archlinux@sha256:%s\n' "$(printf 'e%.0s' {1..64})" \
  >"$work/image-moved.ref"
run_check 0 '' --image-ref "$work/image-at-build.ref"
run_check 2 'set.json image differs' --image-ref "$work/image-moved.ref"
echo "  OK --image-ref names the image pin at the build workflow commit"

status=0
bash bin/check-set.sh --inputs "$work/inputs.json" --pf-pkgbuild-text "$pkgbuild" \
  --set 157 "$setdir" >"$work/output" 2>&1 || status=$?
test "$status" = 2
grep -Fq -- '--run-url' "$work/output"
echo "  OK check-set requires the trusted run URL"

kwin=$setdir/kwin-fusion-6.8.4.pf1-157-x86_64.pkg.tar.zst
mv "$kwin" "$work/original"
run_check 2 'missing'
cp "$work/original" "$setdir/plasma-fusion-extra-0.9.1-157-any.pkg.tar.zst"
run_check 2 'plasma-fusion-extra'
mv "$setdir/plasma-fusion-extra-0.9.1-157-any.pkg.tar.zst" "$setdir/renamed.pkg.tar.zst"
run_check 2 'renamed.pkg.tar.zst'
mv "$setdir/renamed.pkg.tar.zst" "$setdir/kwin-fusion-debug-6.8.4.pf1-157-x86_64.pkg.tar.zst"
run_check 2 'kwin-fusion-debug'
rm -- "$setdir/kwin-fusion-debug-6.8.4.pf1-157-x86_64.pkg.tar.zst"
ln -s "$work/original" "$kwin"
run_check 2 'regular'
rm -- "$kwin"
cp "$work/original" "$kwin"
printf x >>"$kwin"
run_check 2 'sha256'
mv "$work/original" "$kwin"
echo "  OK package inventory, file types and digests"

# The parser must reject an expression without running the recipe. The sentinel is inert data.
cp "$pkgbuild" "$work/literal"
# shellcheck disable=SC2016
printf 'pkgname=("$(touch %s/ran)")\npkgver=0.9.1\n' "$work" >"$pkgbuild"
run_check 2 'pkgname'
test ! -e "$work/ran"
mv "$work/literal" "$pkgbuild"
echo "  OK PKGBUILD is only text"

cp "$setdir/set.json" "$work/manifest"
sed -i 's/"built_from": "commit"/"built_from": "tag"/' "$setdir/set.json"
run_check 2 'built_from'
sed 's/"candidate"/"rebuild"/;s/"testing"/"extra"/' "$work/manifest" >"$setdir/set.json"
run_check 2 'built_from'
sed -i 's/"built_from": "commit"/"built_from": "tag"/;s/"v0.9.1"/null/' "$setdir/set.json"
run_check 2 'plasma_fusion.tag'
cp "$work/manifest" "$setdir/set.json"
echo "  OK source form and rebuild tags"

sed -i 's/"signing": "repo"/"signing": "throwaway"/' "$setdir/set.json"
run_check 2 'signing'
cp "$work/manifest" "$setdir/set.json"
sed -i 's/"signing": "repo"/"signing": "throwaway"/' "$work/inputs.json"
run_check 2 'signing'
echo "  OK signing input in both directions"

# 10-package set (Plasma Fusion 0.12.0+ with plasma-fusion-launcherentry).
python - "$work/ten.json" <<'PY'
import json
import sys
from pathlib import Path

manifest = json.loads(Path("tests/fixtures/set-157.json").read_text())
manifest["records"]["launcherentry"] = {"qt": "6.12.1"}
style = next(p for p in manifest["packages"] if p["name"] == "plasma-fusion-style")
manifest["packages"].append(dict(
    style,
    name="plasma-fusion-launcherentry",
    file="plasma-fusion-launcherentry-0.9.1-157-x86_64.pkg.tar.zst",
))
Path(sys.argv[1]).write_text(json.dumps(manifest))
PY
mkdir "$work/ten"
FIXTURE_JSON=$work/ten.json bash tests/make-fixture-set.sh "$work/ten/set"
cp "$work/ten/inputs.json" "$work/inputs.json"
pkgbuild_eight=$work/PKGBUILD-eight
cat >"$pkgbuild_eight" <<'RECIPE'
pkgbase=plasma-fusion
pkgname=(plasma-fusion plasma-fusion-decoration plasma-fusion-settings
         plasma-fusion-navigation plasma-fusion-quicklook plasma-fusion-copytext
         plasma-fusion-style plasma-fusion-launcherentry)
pkgver=0.9.1
RECIPE
setdir=$work/ten/set
run_check 2 'pkgname'
pkgbuild=$pkgbuild_eight
run_check 0 ''
setdir=$work/valid
run_check 2 'pkgname'
echo "  OK ten-package set with plasma-fusion-launcherentry"
