#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
set -euo pipefail
work=$1
export FAKE_RELEASE=$work/remote GH_LOG=$work/log
mkdir "$FAKE_RELEASE" "$work/fake"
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
with open(os.environ["GH_LOG"], "a") as log:
    print(" ".join(args), file=log)
tag = root.parent / "created"
assets = sorted(root.iterdir())
if args[:2] == ["api", "repos/example/arch/releases/tags/candidates"]:
    if not tag.exists():
        print('gh: Not Found (HTTP 404)', file=sys.stderr)
        sys.exit(1)
    print(json.dumps(dict(id=1, prerelease=True, draft=False, tag_name="candidates")))
elif args[:2] == ["api", "repos/example/arch/releases/1/assets?per_page=100"]:
    assert "--paginate" in args and "--slurp" in args
    print(json.dumps([[dict(id=i, name=p.name,
                            digest=f"sha256:{hashlib.sha256(p.read_bytes()).hexdigest()}",
                            state="uploaded")
                       for i, p in enumerate(assets, 100)]]))
elif args[0] == "api" and "repos/example/arch/releases/assets/" in args[1]:
    p = assets[int(args[1].rsplit("/", 1)[1]) - 100]
    assert "Accept: application/octet-stream" in args
    sys.stdout.buffer.write(p.read_bytes())
elif args[:3] == ["release", "create", "candidates"]:
    assert "--latest=false" in args and "--prerelease" in args
    tag.touch()
elif args[:3] == ["release", "upload", "candidates"]:
    assert args[3:5] == ["--repo", "example/arch"]
    for f in [arg for arg in args[5:] if arg != "--clobber"]:
        out = root / Path(f).name
        assert not out.exists() or "--clobber" in args
        shutil.copyfile(f, out)
elif args[:3] == ["release", "delete-asset", "candidates"]:
    assert args[4:] == ["--repo", "example/arch", "--yes"]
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
  local expected=$1 out=$2 status=0
  bash bin/publish-candidates.sh --repo example/arch --db "$db" "$out" \
    >"$work/output" 2>&1 || status=$?
  if [ "$status" != "$expected" ]; then
    cat "$work/output" >&2
    echo "expected exit $expected; got exit $status" >&2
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
if grep -Eq '^release (upload|delete-asset)' "$GH_LOG"; then exit 1; fi
cp "$one/${first##*/}" "$first"
echo "  OK same asset name with different digest is refused without mutation"

run_publish 0 "$one"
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
