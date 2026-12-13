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
if [ "$status" != 2 ] || ! grep -Fq 'only through the live gate' "$work/log"; then
  cat "$work/log" >&2
  echo "expected the candidate path to refuse the live database before staging, got $status" >&2
  exit 1
fi
test -z "$(ls -A "$work/live-stage")"
unset UNSET_REPO_TEST_KEY
sign 2 'needs --live-baseline' --db plasma-fusion-full \
  --key-env UNSET_REPO_TEST_KEY --keys-dir "$work/keys" "$repo_set" "$work/live"
test ! -e "$work/live"
sign 2 'choose one live baseline' --db plasma-fusion-full --key-env UNSET_REPO_TEST_KEY \
  --keys-dir "$work/keys" --first --live-baseline "$work" "$repo_set" "$work/live"
sign 2 'only for the live database' --db "$db" --key-env UNSET_REPO_TEST_KEY \
  --keys-dir "$work/keys" --live-baseline "$work" "$repo_set" "$work/live"
sign 2 'only for the live database' --db "$db" --key-env UNSET_REPO_TEST_KEY \
  --keys-dir "$work/keys" --first "$repo_set" "$work/live"
test ! -e "$work/live"
echo "  OK the live database needs the live gate's baseline, before staging or the key"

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

# --- The live database (R24) ---
# Only the repository key signs it: for a checked Qt rebuild of live's own signed sources, or for
# a promoted candidate whose approval is recorded. bin/check-rebuild.sh, publish-repo's step before
# the signing step, makes the checks sign-set.sh cannot: the current live release on GitHub (a fake
# gh here), the owner's tags (a fake bin/verify-tag.py in a copy of the tree) and Arch's [extra]
# (tiny real mirrors that the real pacman reads from file:// URLs, as root, like resolve-unit.sh).
# sign-set.sh then verifies the baseline that check wrote with the pinned key, and the set's
# relation to it, before it touches the key. Sentinels first on PATH: gpg records each key import
# or generation, python each process that saw the signing key's variable.
if [ "$EUID" != 0 ]; then
  echo "the live gate's probes run pacman -Sy, which needs root: run in a container" >&2
  exit 1
fi
unset BUILD_INPUTS SET GITHUB_RUN_ID GITHUB_SHA ARTIFACT_ID UPLOAD_ATTEMPT ARTIFACT_DIGEST
live_db=plasma-fusion-full
repo=archledger/plasma-fusion-full-arch
keys=$work/keys
L=$work/live-gate
tree=$L/tree
mkdir "$L" "$L/fake" "$L/state" "$L/mirrors" "$tree"
gpg --batch --armor --export "$forbidden" >"$keys/plasma-fusion-full-arch.asc"
private=$(gpg --batch --armor --export-secret-keys "$forbidden")
gpg --batch --pinentry-mode loopback --passphrase '' \
  --quick-generate-key 'Other Fixture <other@example.test>' ed25519 sign 1d >"$work/gpg" 2>&1
other=$(gpg --batch --with-colons --list-secret-keys other@example.test 2>/dev/null |
  awk -F: '$1 == "fpr" {print $10; exit}')
export IMPORTS=$L/imports LEAKS=$L/leaks GH_LOG=$L/gh.log TAG_LOG=$L/tags.log
cp -a bin lib arch_repo keys image.ref recipes.ref "$tree/"

cat >"$L/fake/gpg" <<SH
#!/bin/bash
for arg; do
  case \$arg in
    --import | --quick-generate-key | --quick-gen-key | --gen-key | --full-generate-key)
      printf 'gpg %s\n' "\$*" >>"\$IMPORTS"
      break
      ;;
  esac
done
exec $(command -v gpg) "\$@"
SH
cat >"$L/fake/python" <<SH
#!/bin/bash
for name in PRIVATE_FIXTURE ARCH_REPO_SIGNING_KEY; do
  if [ -n "\${!name+x}" ]; then printf 'python saw %s: %s\n' "\$name" "\$*" >>"\$LEAKS"; fi
done
exec $(command -v python) "\$@"
SH
cat >"$L/fake/gh" <<'PY'
#!/usr/bin/env python3
"""A fake gh serving releases from $GH_STATE: releases.json, latest (an ID) and assets/<ID>/.
With GH_STATE_LATER, every call from the second release listing on reads that state instead, as
when live changes while it is being checked."""
import hashlib
import json
import os
import re
import sys
from pathlib import Path

args = sys.argv[1:]
with open(os.environ["GH_LOG"], "a") as log:
    print(" ".join(args), file=log)
leaked = [n for n in os.environ if n not in ("GH_TOKEN", "GITHUB_TOKEN") and re.search(
    r"TOKEN|SECRET|PASSWORD|PASSPHRASE|CREDENTIAL|KEY", n, re.IGNORECASE)]
if leaked:
    with open(os.environ["LEAKS"], "a") as out:
        print(f"gh saw {leaked}", file=out)
    sys.exit("fake gh: credentials in the environment")
state = Path(os.environ["GH_STATE"])
listings = Path(os.environ["GH_LOG"]).read_text().count("/releases?per_page=100 ")
if os.environ.get("GH_STATE_LATER") and listings > 1:
    state = Path(os.environ["GH_STATE_LATER"])
api = "repos/archledger/plasma-fusion-full-arch/releases"
releases = json.loads((state / "releases.json").read_text())


def fail(message):
    print(message, file=sys.stderr)
    sys.exit(1)


def assets(release_id):
    folder = state / "assets" / str(release_id)
    out = []
    for path in sorted(folder.iterdir()) if folder.is_dir() else []:
        data = path.read_bytes()
        number = int(hashlib.sha256(f"{release_id}/{path.name}".encode()).hexdigest()[:10], 16)
        out.append(dict(id=number + 1, name=path.name, size=len(data), state="uploaded",
                        digest="sha256:" + hashlib.sha256(data).hexdigest()))
    return out


if args[:1] != ["api"] or len(args) < 2:
    fail(f"unexpected fake gh arguments: {args!r}")
endpoint, rest = args[1], args[2:]
listing = re.fullmatch(re.escape(api) + r"/([0-9]+)/assets\?per_page=100", endpoint)
asset = re.fullmatch(re.escape(api) + r"/assets/([0-9]+)", endpoint)
if endpoint == f"{api}?per_page=100" and rest == ["--paginate", "--slurp"]:
    print(json.dumps([releases]))
elif endpoint == f"{api}/latest" and not rest:
    latest = state / "latest"
    if not latest.exists():
        fail("gh: Not Found (HTTP 404)")
    print(json.dumps(next(r for r in releases if r["id"] == int(latest.read_text()))))
elif listing and rest == ["--paginate", "--slurp"]:
    print(json.dumps([assets(int(listing[1]))]))
elif asset and rest == ["-H", "Accept: application/octet-stream"]:
    for release in releases:
        for found in assets(release["id"]):
            if found["id"] == int(asset[1]):
                folder = state / "assets" / str(release["id"])
                sys.stdout.buffer.write((folder / found["name"]).read_bytes())
                sys.exit(0)
    fail("gh: Not Found (HTTP 404)")
else:
    fail(f"unexpected fake gh arguments: {args!r}")
PY
cat >"$tree/bin/verify-tag.py" <<'PY'
#!/usr/bin/env python3
"""A fake verify-tag.py: logs its arguments, fails (8) for each tag in FAIL_TAGS."""
import os
import re
import sys

with open(os.environ["TAG_LOG"], "a") as log:
    print(*sys.argv[1:], file=log)
leaked = [n for n in os.environ if re.search(r"TOKEN|SECRET|PASSWORD|PASSPHRASE|CREDENTIAL|KEY",
                                              n, re.IGNORECASE)]
if leaked:
    with open(os.environ["LEAKS"], "a") as out:
        print(f"verify-tag.py saw {leaked}", file=out)
    sys.exit(8)
sys.exit(8 if sys.argv[2] in os.environ.get("FAIL_TAGS", "").split() else 0)
PY
chmod 755 "$L/fake/gpg" "$L/fake/python" "$L/fake/gh" "$tree/bin/verify-tag.py"
fakes_resolved() {
  local name
  for name in gh gpg python; do
    if [ "$(PATH="$L/fake:$PATH" command -v "$name")" != "$L/fake/$name" ]; then
      echo "the fake $name is not the resolved executable" >&2
      exit 1
    fi
  done
}

# Arch mirrors, each at $L/mirrors/NAME: [core]'s glibc, and in [extra] the Qt modules at QT and
# the Plasma packages the metapackage holds at 6.8.4. An edit NAME=VERSION sets one package's
# version (- leaves it out), NAME+DEP adds a dependency to it.
# shellcheck source=tests/pacman-fixture.sh
source tests/pacman-fixture.sh
qt_modules=(qt6-5compat qt6-base qt6-declarative qt6-multimedia qt6-svg qt6-tools)
held=(aurorae breeze kdecoration kglobalacceld knighttime kscreenlocker kwayland layer-shell-qt
  libplasma milou plasma-activities plasma-desktop plasma-workspace plasma5support systemsettings)
mirror() {
  local root=$L/mirrors/$1 qt=$2 edit name
  local -A version=() depend=()
  shift 2
  for name in "${qt_modules[@]}"; do version[$name]=$qt-1; done
  for name in "${held[@]}"; do version[$name]=6.8.4-1; done
  for edit; do
    case $edit in
      *+*) depend[${edit%%+*}]=${edit#*+} ;;
      *=*) version[${edit%%=*}]=${edit#*=} ;;
    esac
  done
  fixture_pkg "$(fixture_dir "$root" core)" glibc 2.42-1
  for name in "${!version[@]}"; do
    [ "${version[$name]}" = - ] && continue
    fixture_pkg "$(fixture_dir "$root" extra)" "$name" "${version[$name]}" \
      ${depend[$name]:+"depend=${depend[$name]}"}
  done
  fixture_mirror "$root"
}
mirror qt2 6.12.2
mirror qt1 6.12.1
mirror qt3 6.12.3
mirror series 6.12.2 plasma-workspace=6.9.0-1
mirror archqt 6.12.2 plasma-workspace+qt6-base=6.12.3
mirror notools 6.12.2 qt6-tools=-

# manifest FILE N KIND QT [EDIT...]: tests/fixtures/set-157.json as set N of KIND (promoted, a
# candidate with its approval recorded, or rebuild), built against Qt QT, for make-fixture-set.sh.
# EDIT: kwin_commit=, recipes_commit=, kwin_tag= (the fork version follows it), kwin_pkgver=
# (the fork version alone), pf_tag= (a tag, or null), bounds=LOW,HIGH, add_qt_module=NAME (at QT),
# target= (a candidate's), approval=none|first|other-set|foreign|fedora-only, or MODULE=VERSION
# for one Qt module.
manifest() {
  python - "$@" <<'PY'
import json
import sys
from pathlib import Path

path, n, kind, qt, *edits = sys.argv[1:]
n = int(n)
m = json.loads(Path("tests/fixtures/set-157.json").read_text())
edit = dict(e.split("=", 1) for e in edits)
sources = m["sources"]
runs = "https://github.com/archledger/plasma-fusion-full-arch/actions/runs"
m["run_url"] = f"{runs}/{19999999900 + n}"
for name in m["pins"]["qt_modules"]:
    version = edit.pop(name, qt)
    m["built_against"][name] = version
    if name in m["linked"]:
        m["linked"][name] = version
m["pins"]["qt"] = qt
for record in m["records"].values():
    record["qt"] = qt
if "kwin_commit" in edit:
    sources["kwin"]["commit"] = edit.pop("kwin_commit")
if "recipes_commit" in edit:
    sources["recipes"]["commit"] = edit.pop("recipes_commit")
if "kwin_tag" in edit or "kwin_pkgver" in edit:
    if "kwin_tag" in edit:
        sources["kwin"]["tag"] = edit.pop("kwin_tag")
    pkgver = edit.pop("kwin_pkgver", sources["kwin"]["tag"][1:].replace("-pf", ".pf"))
    kwin = next(p for p in m["packages"] if p["name"] == "kwin-fusion")
    kwin["version"] = f"{pkgver}-157"
    kwin["file"] = f"kwin-fusion-{pkgver}-157-x86_64.pkg.tar.zst"
pf_tag = edit.pop("pf_tag", None)
if pf_tag is not None:
    sources["plasma_fusion"]["tag"] = None if pf_tag == "null" else pf_tag
if "bounds" in edit:
    m["pins"]["bounds"] = edit.pop("bounds").split(",")
if "add_qt_module" in edit:
    module = edit.pop("add_qt_module")
    m["pins"]["qt_modules"] = sorted([*m["pins"]["qt_modules"], module])
    m["built_against"][module] = qt


def status(source, context, description):
    return dict(repo=sources[source]["repo"], commit=sources[source]["commit"], context=context,
                state="success", description=description, target_url="https://example.test/lane",
                created_at="2026-12-12T06:00:00Z")


arch, fedora = "full-profile/arch", "full-profile/fedora"
approvals = {
    "one": [status("kwin", arch, f"set={n}")],
    "first": [status("kwin", arch, f"set={n}"), status("kwin", fedora, "passed"),
              status("plasma_fusion", arch, f"set={n}"), status("plasma_fusion", fedora, "passed"),
              status("recipes", arch, f"set={n}")],
    "none": [],
    "other-set": [status("kwin", arch, f"set={n - 1}")],
    "foreign": [status("kwin", arch, f"set={n}"), dict(status("kwin", arch, f"set={n}"),
                                                       commit="e" * 40)],
    "fedora-only": [status("kwin", fedora, "passed"), status("plasma_fusion", arch, f"set={n}")],
    "twice": [status("kwin", arch, f"set={n}"), status("kwin", arch, f"set={n}")],
}
if kind == "rebuild":
    m.update(kind="rebuild", target="extra", built_from="tag", approval=[])
else:
    m.update(kind="candidate", target=edit.pop("target", "testing"), built_from="commit",
             approval=approvals[edit.pop("approval", "one")])
if edit:
    sys.exit(f"unknown edits {edit}")
Path(path).write_text(json.dumps(m, indent=2) + "\n")
PY
}

# fixture NAME N SIGNING KIND QT [mutation=M] [EDIT...]: $L/NAME/set, a set as the build writes
# it, and $L/NAME/inputs.json, its request (manifest's EDITs; M for make-fixture-set.sh).
fixture() {
  local name=$1 n=$2 signing=$3 kind=$4 qt=$5 mutation='' edits=()
  shift 5
  for edit; do
    case $edit in
      mutation=*) mutation=${edit#mutation=} ;;
      *) edits+=("$edit") ;;
    esac
  done
  mkdir "$L/$name"
  manifest "$L/$name/manifest.json" "$n" "$kind" "$qt" "${edits[@]}"
  FIXTURE_JSON=$L/$name/manifest.json bash tests/make-fixture-set.sh "$L/$name/set" "$n" \
    "$signing" "$mutation"
}

# make_live NAME N SIGNING KIND QT [EDIT...]: a signed live output of set N, as sign-set.sh
# writes it, and $L/b-NAME, its live baseline: set.json, the signed database and the packages
# that anchor its sources (kwin-fusion, plasma-fusion and plasma-fusion-full; R41).
make_live() {
  local name=$1 dir=$L/$1/set pkg ext
  fixture "$@"
  for pkg in "$dir"/*.pkg.tar.zst; do
    gpg --batch --local-user "$forbidden!" --detach-sign "$pkg" 2>>"$work/gpg"
  done
  repo-add --sign --key "$forbidden" --include-sigs "$dir/$live_db.db.tar.gz" \
    "$dir"/*.pkg.tar.zst >>"$work/gpg" 2>&1
  for ext in db files; do
    rm "$dir/$live_db.$ext" "$dir/$live_db.$ext.sig"
    mv "$dir/$live_db.$ext.tar.gz" "$dir/$live_db.$ext"
    mv "$dir/$live_db.$ext.tar.gz.sig" "$dir/$live_db.$ext.sig"
  done
  mkdir "$L/b-$name"
  cp "$dir/set.json" "$dir/$live_db.db" "$dir/$live_db.db.sig" "$dir"/kwin-fusion-*.pkg.tar.zst \
    "$dir"/plasma-fusion-[0-9]*.pkg.tar.zst "$dir"/plasma-fusion-full-*.pkg.tar.zst "$L/b-$name/"
}

# make_rebuild NAME N QT [live_set=N] [expect=TEXT] [EDIT...]: the verified artifact of a rebuild
# as set N built against Qt QT, and its request: live_set 157, expect QT for every Qt module.
make_rebuild() {
  local name=$1 n=$2 qt=$3 live_set=157 expect='' edits=() edit module
  shift 3
  for module in "${qt_modules[@]}"; do expect+=" $module=$qt"; done
  expect=${expect# }
  for edit; do
    case $edit in
      live_set=*) live_set=${edit#live_set=} ;;
      expect=*) expect=${edit#expect=} ;;
      *) edits+=("$edit") ;;
    esac
  done
  fixture "$name" "$n" repo rebuild "$qt" "${edits[@]}"
  python - "$L/$name/inputs.json" "$live_set" "$expect" <<'PY'
import json
import sys
from pathlib import Path

path, live_set, expect = sys.argv[1:]
inputs = json.loads(Path(path).read_text())
inputs.update(live_set=live_set, expect=expect)
Path(path).write_text(json.dumps(inputs))
PY
}

# seed STATE [N:DIR]... [latest=N|none]: releases on the fake GitHub in $L/state/STATE, live-N
# holding DIR's files; GitHub's latest is the last one unless latest= says.
seed() {
  python - "$L/state/$1" "${@:2}" <<'PY'
import json
import shutil
import sys
from pathlib import Path

state, *entries = sys.argv[1:]
state = Path(state)
state.mkdir()
releases, latest = [], None
for entry in entries:
    if entry.startswith("latest="):
        latest = entry.split("=", 1)[1]
        continue
    n, folder = entry.split(":", 1)
    release = dict(id=1000 + int(n), tag_name=f"live-{n}", draft=False, prerelease=False,
                   name=f"Plasma Fusion full profile, set {n}", target_commitish="main")
    releases.append(release)
    assets = state / "assets" / str(release["id"])
    assets.mkdir(parents=True)
    for source in sorted(Path(folder).iterdir()):
        if source.is_file():
            shutil.copyfile(source, assets / source.name)
(state / "releases.json").write_text(json.dumps(releases))
if releases and latest != "none":
    number = int(latest) if latest else releases[-1]["id"] - 1000
    (state / "latest").write_text(str(1000 + number))
PY
}

CHECK=setup
leak_ok=''
# verdict EXPECTED REASON STATUS: the run ended as expected, no checking process saw the key, and
# a refusal imported no key and wrote no output.
verdict() {
  local expected=$1 reason=$2 status=$3
  if [ "$status" != "$expected" ] || { [ -n "$reason" ] && ! grep -Fq -- "$reason" "$L/log"; }; then
    cat "$L/log" >&2
    echo "$CHECK: expected exit $expected and '$reason'; got exit $status" >&2
    exit 1
  fi
  if [ -s "$LEAKS" ] && [ -z "$leak_ok" ]; then
    cat "$LEAKS" >&2
    echo "$CHECK: a checking process saw the signing key's variable" >&2
    exit 1
  fi
  if [ "$expected" != 0 ]; then
    if [ -s "$IMPORTS" ] && [ -z "${import_ok-}" ]; then
      cat "$IMPORTS" >&2
      echo "$CHECK: a key was imported although the gate refused" >&2
      exit 1
    fi
    if [ -e "$L/out" ]; then
      echo "$CHECK: refused, but $L/out exists" >&2
      exit 1
    fi
  elif [ "$(grep -c -- '--import' "$IMPORTS")" != 1 ]; then
    cat "$IMPORTS" >&2
    echo "$CHECK: expected exactly one key import" >&2
    exit 1
  fi
}

run_of() { echo $((19999999900 + $1)); }

# gate EXPECTED REASON STATE MIRROR NAME [ENV=VALUE...]: what publish-repo runs for a rebuild:
# bin/check-rebuild.sh for the rebuild NAME, with live on the fake GitHub in STATE and [extra] at
# MIRROR, then only if it passed bin/sign-set.sh with the baseline it wrote and the key.
gate() {
  local expected=$1 reason=$2 state=$3 mirror=$4 name=$5 status=0 n
  shift 5
  n=$(python -c 'import json, sys; print(json.load(open(sys.argv[1]))["set"])' \
    "$L/$name/set/set.json")
  rm -rf -- "$L/baseline" "$L/out"
  : >"$IMPORTS"
  : >"$LEAKS"
  : >"$GH_LOG"
  : >"$TAG_LOG"
  fakes_resolved
  env -u PRIVATE_FIXTURE GH_STATE="$L/state/$state" GH_TOKEN=test-token "$@" \
    PATH="$L/fake:$PATH" bash "$tree/bin/check-rebuild.sh" --repo "$repo" --keys-dir "$keys" \
    --inputs "$L/$name/inputs.json" --set "$n" \
    --run-url "https://github.com/$repo/actions/runs/$(run_of "$n")" \
    --server-root "file://$L/mirrors/$mirror" "$L/$name/set" "$L/baseline" >"$L/log" 2>&1 ||
    status=$?
  if [ "$status" = 0 ]; then
    env PRIVATE_FIXTURE="$private" BUILD_INPUTS="$(cat "$L/$name/inputs.json")" SET="$n" \
      GITHUB_RUN_ID="$(run_of "$n")" PATH="$L/fake:$PATH" bash bin/sign-set.sh \
      --db "$live_db" --key-env PRIVATE_FIXTURE --keys-dir "$keys" --live-baseline "$L/baseline" \
      "$L/$name/set" "$L/out" >>"$L/log" 2>&1 || status=$?
  fi
  verdict "$expected" "$reason" "$status"
}

# direct EXPECTED REASON NAME (--live-baseline DIR | --first) [ENV=VALUE...]: bin/sign-set.sh alone
# for the set NAME, as a caller that skipped the checks would run it; a rebuild gets its request.
direct() {
  local expected=$1 reason=$2 name=$3 status=0 n live=() envs=()
  shift 3
  while [ $# -gt 0 ]; do
    case $1 in
      --first) live+=(--first) ;;
      --live-baseline) live+=(--live-baseline "$2"); shift ;;
      *) envs+=("$1") ;;
    esac
    shift
  done
  n=$(python -c 'import json, sys; print(json.load(open(sys.argv[1]))["set"])' \
    "$L/$name/set/set.json")
  if grep -Fq '"kind": "rebuild"' "$L/$name/manifest.json"; then
    envs=(BUILD_INPUTS="$(cat "$L/$name/inputs.json")" SET="$n" GITHUB_RUN_ID="$(run_of "$n")"
      "${envs[@]}")
  fi
  rm -rf -- "$L/out"
  : >"$IMPORTS"
  : >"$LEAKS"
  fakes_resolved
  env PRIVATE_FIXTURE="$private" "${envs[@]}" PATH="$L/fake:$PATH" bash bin/sign-set.sh \
    --db "$live_db" --key-env PRIVATE_FIXTURE --keys-dir "$keys" "${live[@]}" "$L/$name/set" \
    "$L/out" >"$L/log" 2>&1 || status=$?
  verdict "$expected" "$reason" "$status"
}

# publishable: $L/out is exactly what bin/publish-live.sh publishes, signed by the pinned key,
# with the set's own set.json and no candidate artifact record.
publishable() {
  python - "$keys" "$L/out" "$1" <<'PY' || { echo "$CHECK: output not publishable" >&2; exit 1; }
import sys
import tempfile
from pathlib import Path

from arch_repo.live import Verifier, verify_output

keys, out, source = map(Path, sys.argv[1:])
with tempfile.TemporaryDirectory() as home:
    verify_output(out, Verifier(keys, Path(home)))
assert (out / "set.json").read_bytes() == (source / "set.json").read_bytes()
PY
}

# Live is set 157, a promoted candidate built against Qt 6.12.1; [extra] has moved to 6.12.2.
read -r kwin_commit pf_commit recipes_commit < <(python -c 'import json
s = json.load(open("tests/fixtures/set-157.json"))["sources"]
print(s["kwin"]["commit"], s["plasma_fusion"]["commit"], s["recipes"]["commit"])')
make_live live157 157 repo promoted 6.12.1
make_live live158 158 repo rebuild 6.12.1
seed live157 "157:$L/live157/set"
seed live158 "157:$L/live157/set" "158:$L/live158/set"
seed none
seed live157-not-latest "157:$L/live157/set" latest=none
make_rebuild r160 160 6.12.2

check_rebuild_publishes_a_checked_qt_move() {
  CHECK=${FUNCNAME[0]}
  gate 0 '' live157 qt2 r160
  publishable "$L/r160/set"
  [ "$(grep -c '/releases?per_page=100 ' "$GH_LOG")" = 2 ] ||
    { echo "$CHECK: live was not read again at the end" >&2; exit 1; }
  if [ "$(cat "$TAG_LOG")" != "$(printf '%s\n' \
    "https://github.com/archledger/kwin.git v6.8.4-pf1 $kwin_commit" \
    "https://github.com/archledger/plasma-fusion.git v0.9.1 $pf_commit")" ]; then
    cat "$TAG_LOG" >&2
    echo "$CHECK: both owner tags were not rechecked on live's commits" >&2
    exit 1
  fi
  echo "  OK $CHECK: Qt-only failure, fresh expect, both tags, resolves; publish-live's form"
}

# forge NAME FROM EDIT...: $L/b-NAME, live set FROM's baseline with only set.json changed, and
# otherwise consistent: recipes=, kwin= (a commit), kwin_tag=, pf_tag= or set= (the set number,
# with the package versions and file names that follow from it; their bytes unchanged).
forge() {
  local name=$1 from=$2
  shift 2
  mkdir "$L/b-$name"
  cp "$L/b-$from/"* "$L/b-$name/"
  python - "$L/b-$name" "$@" <<'PY'
import json
import sys
from pathlib import Path

folder, *edits = sys.argv[1:]
folder = Path(folder)
manifest = json.loads((folder / "set.json").read_text())
sources = manifest["sources"]
for edit in edits:
    key, value = edit.split("=", 1)
    if key in ("recipes", "kwin"):
        sources[key]["commit"] = value
    elif key == "kwin_tag":
        sources["kwin"]["tag"] = value
    elif key == "pf_tag":
        sources["plasma_fusion"]["tag"] = value
    elif key == "set":
        old, manifest["set"] = manifest["set"], int(value)
        for p in manifest["packages"]:
            new = p["file"].replace(f"-{old}-", f"-{value}-")
            if (folder / p["file"]).exists():
                (folder / p["file"]).rename(folder / new)
            p["version"], p["file"] = p["version"].rsplit("-", 1)[0] + f"-{value}", new
    else:
        sys.exit(f"unknown edit {key}")
(folder / "set.json").write_text(json.dumps(manifest) + "\n")
PY
}

# R41: live's set.json is not signed; its sources, tags and set number must agree with the
# signed packages. Each forgery below is otherwise consistent, with a rebuild that matches it,
# and must be refused before any key is read.
check_live_sources_are_anchored_in_signed_packages() {
  CHECK=${FUNCNAME[0]}
  local forged=ffffffffffffffffffffffffffffffffffffffff c40
  c40=$(printf 'c%.0s' {1..40})
  forge forged-recipes live157 "recipes=$forged"
  seed forged-recipes "157:$L/b-forged-recipes"
  make_rebuild r160-forged-recipes 160 6.12.2 "recipes_commit=$forged"
  gate 2 ".PKGINFO xdata must record recipes=$forged" forged-recipes qt2 r160-forged-recipes
  direct 2 ".PKGINFO xdata must record recipes=$forged" r160-forged-recipes \
    --live-baseline "$L/b-forged-recipes"
  forge forged-kwin live157 "kwin=$c40"
  seed forged-kwin "157:$L/b-forged-kwin"
  make_rebuild r160-forged-kwin 160 6.12.2 "kwin_commit=$c40"
  gate 2 "xdata must record source=archledger/kwin@$c40" forged-kwin qt2 r160-forged-kwin
  direct 2 "xdata must record source=archledger/kwin@$c40" r160-forged-kwin \
    --live-baseline "$L/b-forged-kwin"
  forge forged-kwin-tag live157 kwin_tag=v6.8.4-pf2
  seed forged-kwin-tag "157:$L/b-forged-kwin-tag"
  make_rebuild r160-forged-kwin-tag 160 6.12.2 kwin_tag=v6.8.4-pf2 kwin_pkgver=6.8.4.pf1
  gate 2 'tag v6.8.4-pf2 gives kwin-fusion 6.8.4.pf2-157' forged-kwin-tag qt2 r160-forged-kwin-tag
  direct 2 'tag v6.8.4-pf2 gives kwin-fusion 6.8.4.pf2-157' r160-forged-kwin-tag \
    --live-baseline "$L/b-forged-kwin-tag"
  forge forged-pf-tag live157 pf_tag=v0.9.2
  seed forged-pf-tag "157:$L/b-forged-pf-tag"
  make_rebuild r160-forged-pf-tag 160 6.12.2 pf_tag=v0.9.2
  gate 2 'tag v0.9.2 gives plasma-fusion 0.9.2-157' forged-pf-tag qt2 r160-forged-pf-tag
  direct 2 'tag v0.9.2 gives plasma-fusion 0.9.2-157' r160-forged-pf-tag \
    --live-baseline "$L/b-forged-pf-tag"
  # Another set number: the signed database's versions already carry it.
  forge forged-set live157 set=158
  seed forged-set "158:$L/b-forged-set"
  make_rebuild r160-on-158 160 6.12.2 live_set=158
  gate 2 'does not list exactly' forged-set qt2 r160-on-158
  direct 2 'does not list exactly' r160-on-158 --live-baseline "$L/b-forged-set"
  # Signed packages that disagree with set.json: another recipes commit or set, a missing or
  # repeated line.
  local mutation why
  for mutation in wrong-recipes wrong-set-xdata no-set-xdata two-recipes-xdata; do
    case $mutation in
      wrong-recipes | two-recipes-xdata) why="xdata must record recipes=$recipes_commit" ;;
      *) why='xdata must record set=157' ;;
    esac
    make_live "live157-$mutation" 157 repo promoted 6.12.1 "mutation=$mutation"
    seed "live157-$mutation" "157:$L/live157-$mutation/set"
    gate 2 "plasma-fusion-full-0.9.1-157-any.pkg.tar.zst: .PKGINFO $why" "live157-$mutation" \
      qt2 r160
    direct 2 "plasma-fusion-full-0.9.1-157-any.pkg.tar.zst: .PKGINFO $why" r160 \
      --live-baseline "$L/b-live157-$mutation"
  done
  # An anchor package whose bytes are not the ones the signed database names.
  mkdir "$L/b-tampered"
  cp "$L/b-live157/"* "$L/b-tampered/"
  printf x >>"$L/b-tampered/kwin-fusion-6.8.4.pf1-157-x86_64.pkg.tar.zst"
  seed live157-tampered "157:$L/b-tampered"
  gate 2 'is not the signed package' live157-tampered qt2 r160
  direct 2 'is not the signed package' r160 --live-baseline "$L/b-tampered"
  echo "  OK $CHECK: recipes, fork, tags and set number against the signed packages"
}

check_rebuild_requires_current_live() {
  CHECK=${FUNCNAME[0]}
  gate 2 'no live release' none qt2 r160
  direct 2 'needs the live set it rebuilds' r160 --first
  make_rebuild r160-kwin 160 6.12.2 kwin_commit="$(printf 'c%.0s' {1..40})"
  gate 2 'sources.kwin' live157 qt2 r160-kwin
  direct 2 'sources.kwin' r160-kwin --live-baseline "$L/b-live157"
  make_rebuild r160-recipes 160 6.12.2 recipes_commit="$(printf 'd%.0s' {1..40})"
  gate 2 'sources.recipes' live157 qt2 r160-recipes
  direct 2 'sources.recipes' r160-recipes --live-baseline "$L/b-live157"
  make_rebuild r160-tag 160 6.12.2 kwin_tag=v6.8.4-pf2
  gate 2 'sources.kwin' live157 qt2 r160-tag
  direct 2 'sources.kwin' r160-tag --live-baseline "$L/b-live157"
  # The same tag, but a kwin-fusion version it does not give (verify-set's check-set.sh refuses
  # that too).
  make_rebuild r160-pkgver 160 6.12.2 kwin_pkgver=6.8.4.pf9
  gate 2 'kwin-fusion: pkgver 6.8.4.pf9' live157 qt2 r160-pkgver
  direct 2 'kwin-fusion: pkgver 6.8.4.pf9' r160-pkgver --live-baseline "$L/b-live157"
  # Live has moved on to 158, from the same commits and tags: the request names 157.
  gate 2 'live is set 158' live158 qt2 r160
  direct 2 'live is set 158' r160 --live-baseline "$L/b-live158"
  make_rebuild r158 158 6.12.2 live_set=158
  gate 2 'not newer than live set 158' live158 qt2 r158
  direct 2 'not newer than live set 158' r158 --live-baseline "$L/b-live158"
  # Live changes while it is being checked: another release, or other bytes in the same one.
  gate 2 'live changed' live157 qt2 r160 GH_STATE_LATER="$L/state/live158"
  mkdir "$L/b-reformatted"
  cp "$L/b-live157/"* "$L/b-reformatted/"
  python -c 'import json, sys; print(json.dumps(json.load(open(sys.argv[1])), indent=1))' \
    "$L/b-live157/set.json" >"$L/b-reformatted/set.json"
  seed live157-reformatted "157:$L/b-reformatted"
  gate 2 "live-157's files differ" live157 qt2 r160 GH_STATE_LATER="$L/state/live157-reformatted"
  echo "  OK $CHECK: no live, another source, recipes or tag, a superseded request, live moving"
}

check_rebuild_refuses_an_unverified_baseline() {
  CHECK=${FUNCNAME[0]}
  gate 2 'latest' live157-not-latest qt2 r160
  mkdir "$L/b-other-key" "$L/live157-other"
  cp "$L/b-live157/"* "$L/b-other-key/"
  gpg --batch --yes --local-user "$other!" --output "$L/b-other-key/$live_db.db.sig" \
    --detach-sign "$L/b-other-key/$live_db.db" 2>>"$work/gpg"
  seed live157-other-key "157:$L/b-other-key"
  gate 2 'not one good signature' live157-other-key qt2 r160
  direct 2 'not one good signature' r160 --live-baseline "$L/b-other-key"
  mkdir "$L/b-swapped" "$L/b-extra" "$L/b-missing"
  cp "$L/b-live157/"* "$L/b-swapped/"
  cp "$L/b-live158/set.json" "$L/b-swapped/"
  seed live157-swapped "157:$L/b-swapped"
  gate 2 'is missing or listed twice' live157-swapped qt2 r160
  direct 2 'the live baseline: missing' r160 --live-baseline "$L/b-swapped"
  mkdir "$L/b-listing"
  cp "$L/b-live157/"* "$L/b-listing/"
  python - "$L/b-listing/set.json" <<'PY'
import json
import sys

path = sys.argv[1]
manifest = json.load(open(path))
next(p for p in manifest["packages"] if p["name"] == "plasma-fusion-style")["sha256"] = "0" * 64
open(path, "w").write(json.dumps(manifest) + "\n")
PY
  seed live157-listing "157:$L/b-listing"
  gate 2 'does not list exactly' live157-listing qt2 r160
  direct 2 'does not list exactly' r160 --live-baseline "$L/b-listing"
  seed live157-holds-158 "157:$L/b-live158"
  gate 2 "live-157's set.json describes set 158" live157-holds-158 qt2 r160
  cp "$L/b-live157/"* "$L/b-extra/"
  echo extra >"$L/b-extra/notes"
  direct 2 'the live baseline' r160 --live-baseline "$L/b-extra"
  cp "$L/b-live157/set.json" "$L/b-live157/$live_db.db" "$L/b-missing/"
  seed live157-missing "157:$L/b-missing"
  gate 2 'missing' live157-missing qt2 r160
  direct 2 'the live baseline' r160 --live-baseline "$L/b-missing"
  # A signed database whose Qt pins are not set.json's.
  make_live live157-stale-pin 157 repo promoted 6.12.1 mutation=stale-qt-pin
  seed live157-stale-pin "157:$L/live157-stale-pin/set"
  gate 2 'is not the exact Qt pin qt6-base=6.12.1' live157-stale-pin qt2 r160
  direct 2 'is not the exact Qt pin qt6-base=6.12.1' r160 --live-baseline "$L/b-live157-stale-pin"
  # Live must be a repository-key set; a live candidate carries its approval; both tags.
  make_live live157-trial 157 throwaway promoted 6.12.1
  direct 2 'is not a repository-key set' r160 --live-baseline "$L/b-live157-trial"
  make_live live157-unapproved 157 repo promoted 6.12.1 approval=none
  direct 2 'a candidate without its approval' r160 --live-baseline "$L/b-live157-unapproved"
  make_live live157-untagged 157 repo promoted 6.12.1 pf_tag=null
  direct 2 'names no sources.plasma_fusion.tag' r160 --live-baseline "$L/b-live157-untagged"
  seed live157-untagged "157:$L/live157-untagged/set"
  gate 2 'names no sources.plasma_fusion.tag' live157-untagged qt2 r160
  gate 2 'tag v6.8.4-pf1' live157 qt2 r160 FAIL_TAGS=v6.8.4-pf1
  gate 2 'tag v0.9.1' live157 qt2 r160 FAIL_TAGS=v0.9.1
  leak_ok=1
  gate 2 'ARCH_REPO_SIGNING_KEY' live157 qt2 r160 ARCH_REPO_SIGNING_KEY=x
  leak_ok=''
  echo "  OK $CHECK: latest, signature, set.json, files, owner tags, key in the check's env"
}

check_rebuild_requires_current_qt_move() {
  CHECK=${FUNCNAME[0]}
  # Unchanged Qt: [extra] still has live's Qt, and a rebuild pinning it changes nothing.
  gate 2 'resolves against [extra]' live157 qt1 r160
  make_rebuild r160-same 160 6.12.1
  gate 2 'Qt is unchanged' live157 qt1 r160-same
  direct 2 'Qt is unchanged' r160-same --live-baseline "$L/b-live157"
  # Mixed failures: a series bound beside the Qt pins, and a Qt pin of Arch's own packages
  # (classify says qt, but it is not one of live's exact pins).
  gate 2 'not only on its exact Qt pins' live157 series r160
  gate 2 'not only on its exact Qt pins' live157 archqt r160
  # A soname live needs that no repository has, alone (Qt unchanged) and beside the Qt move.
  make_live live157-soname 157 repo promoted 6.12.1 mutation=unresolvable
  seed live157-soname "157:$L/live157-soname/set"
  gate 2 'not only on its exact Qt pins (other): libgone.so=1-64' live157-soname qt1 r160
  gate 2 'not only on its exact Qt pins (other): libgone.so=1-64' live157-soname qt2 r160
  gate 2 'lacks live' live157 notools r160
  # Stale expect: [extra] has gone on to 6.12.3; stale rebuilt pins: one module at 6.12.1.
  gate 2 'expect' live157 qt3 r160
  make_rebuild r160-svg 160 6.12.2 qt6-svg=6.12.1
  gate 2 'differ from expect' live157 qt2 r160-svg
  direct 2 'differ from expect' r160-svg --live-baseline "$L/b-live157"
  make_rebuild r160-bounds 160 6.12.2 bounds=6.8.0,6.9.0
  gate 2 "Plasma series ['6.8.0', '6.9.0'] is not live's" live157 qt2 r160-bounds
  direct 2 "Plasma series ['6.8.0', '6.9.0'] is not live's" r160-bounds \
    --live-baseline "$L/b-live157"
  make_rebuild r160-qt-modules 160 6.12.2 add_qt_module=qt6-wayland
  gate 2 'other Qt modules than live' live157 qt2 r160-qt-modules
  direct 2 'other Qt modules than live' r160-qt-modules --live-baseline "$L/b-live157"
  make_rebuild r160-partial 160 6.12.2 expect=qt6-base=6.12.2
  gate 2 'every live Qt module' live157 qt2 r160-partial
  direct 2 'every live Qt module' r160-partial --live-baseline "$L/b-live157"
  # Rebuilt packages whose Qt pins are not their set.json's, or leave a module unpinned.
  make_rebuild r160-stale-pin 160 6.12.2 mutation=stale-qt-pin
  gate 2 'is not the exact Qt pin qt6-base=6.12.2' live157 qt2 r160-stale-pin
  direct 2 'is not the exact Qt pin qt6-base=6.12.2' r160-stale-pin --live-baseline "$L/b-live157"
  make_rebuild r160-unpinned 160 6.12.2 mutation=unpinned-qt
  gate 2 'no package pins' live157 qt2 r160-unpinned
  direct 2 'no package pins' r160-unpinned --live-baseline "$L/b-live157"
  make_rebuild r160-unresolvable 160 6.12.2 mutation=unresolvable
  gate 2 'does not resolve' live157 qt2 r160-unresolvable
  gate 2 'resolve.sh failed' live157 absent r160
  echo "  OK $CHECK: unchanged Qt, mixed failures, missing, stale expect or pins, unresolvable"
}

check_rebuild_signs_only_with_the_repository_key() {
  CHECK=${FUNCNAME[0]}
  mkdir -p "$L/other-pin"
  cp "$keys/never-sign.fpr" "$keys/plasma-fusion-full-arch.asc" "$L/other-pin/"
  printf '%s\n' "$other" >"$L/other-pin/FINGERPRINT"
  rm -rf -- "$L/out"
  status=0
  env PRIVATE_FIXTURE="$private" BUILD_INPUTS="$(cat "$L/r160/inputs.json")" SET=160 \
    GITHUB_RUN_ID="$(run_of 160)" PATH="$L/fake:$PATH" bash bin/sign-set.sh --db "$live_db" \
    --key-env PRIVATE_FIXTURE --keys-dir "$L/other-pin" --live-baseline "$L/b-live157" \
    "$L/r160/set" "$L/out" >"$L/log" 2>&1 || status=$?
  verdict 2 'plasma-fusion-full-arch.asc is not exactly' "$status"
  status=0
  env PRIVATE_FIXTURE="$(gpg --batch --armor --export-secret-keys "$other")" \
    BUILD_INPUTS="$(cat "$L/r160/inputs.json")" SET=160 GITHUB_RUN_ID="$(run_of 160)" \
    PATH="$L/fake:$PATH" bash bin/sign-set.sh --db "$live_db" --key-env PRIVATE_FIXTURE \
    --keys-dir "$keys" --live-baseline "$L/b-live157" "$L/r160/set" "$L/out" >"$L/log" 2>&1 ||
    status=$?
  import_ok=1 verdict 2 'does not match FINGERPRINT' "$status"
  direct 0 '' r160 --live-baseline "$L/b-live157"
  publishable "$L/r160/set"
  direct 2 'live_set' r160 --live-baseline "$L/b-live157" \
    BUILD_INPUTS="$(sed 's/"live_set": "157"/"live_set": ""/' "$L/r160/inputs.json")"
  direct 2 'run_url' r160 --live-baseline "$L/b-live157" GITHUB_RUN_ID=20000000099
  echo "  OK $CHECK: the pinned key only, after the gate; the request binds this run"
}

check_promoted_candidate_signs_for_live() {
  CHECK=${FUNCNAME[0]}
  fixture promoted158 158 repo promoted 6.12.2
  direct 0 '' promoted158 --live-baseline "$L/b-live157"
  publishable "$L/promoted158/set"
  fixture first157 157 repo promoted 6.12.1 approval=first
  direct 0 '' first157 --first
  publishable "$L/first157/set"
  fixture unchecked158 158 repo promoted 6.12.2 approval=none
  direct 2 'unchecked candidate' unchecked158 --live-baseline "$L/b-live157"
  direct 2 'unchecked candidate' unchecked158 --first
  fixture other158 158 repo promoted 6.12.2 approval=other-set
  direct 2 'set=158' other158 --live-baseline "$L/b-live157"
  fixture foreign158 158 repo promoted 6.12.2 approval=foreign
  direct 2 'was not built from' foreign158 --live-baseline "$L/b-live157"
  fixture fedora158 158 repo promoted 6.12.2 approval=fedora-only
  direct 2 'full-profile/arch success for set 158 on the fork commit' fedora158 \
    --live-baseline "$L/b-live157"
  fixture twice158 158 repo promoted 6.12.2 approval=twice
  direct 2 'twice' twice158 --live-baseline "$L/b-live157"
  direct 2 'not newer than live set 157' first157 --live-baseline "$L/b-live157"
  fixture trial158 158 throwaway promoted 6.12.2
  direct 2 'throwaway' trial158 --live-baseline "$L/b-live157"
  fixture untagged158 158 repo promoted 6.12.2 pf_tag=null
  direct 2 'tag' untagged158 --live-baseline "$L/b-live157"
  fixture beta158 158 repo promoted 6.12.2 target=kde-unstable
  direct 2 'built against kde-unstable' beta158 --live-baseline "$L/b-live157"
  direct 2 'built against kde-unstable' beta158 --first
  echo "  OK $CHECK: a recorded approval, newer than live or the first; else refused"
}

check_rebuild_publishes_a_checked_qt_move
check_live_sources_are_anchored_in_signed_packages
check_rebuild_requires_current_live
check_rebuild_refuses_an_unverified_baseline
check_rebuild_requires_current_qt_move
check_rebuild_signs_only_with_the_repository_key
check_promoted_candidate_signs_for_live
