#!/bin/bash
# SPDX-FileCopyrightText: 2026 Wisbendji Fimerlus <archledger236@gmail.com>
# SPDX-License-Identifier: GPL-2.0-or-later
#
# Builds one full-profile set in fork CI's Arch image, as root in its container (build.yml):
# kwin-fusion, the seven Plasma Fusion packages and the plasma-fusion-full metapackage, all at
# pkgrel R, then the set's manifest OUT/set.json and pacman's check of its pins.
#
#   bin/build-set.sh --kind candidate|rebuild --target extra|testing|kde-unstable
#                    --signing repo|throwaway --pkgrel R --kwin-tag TAG --kwin-commit SHA
#                    --pf-commit SHA [--pf-tag TAG] --recipes-commit SHA --pf-repo DIR
#                    [--expect TEXT] --run-url URL --out DIR
#
# DIR (--pf-repo) is a clone of archledger/plasma-fusion that holds both of its commits. The
# recipes come from --recipes-commit: pins.sh, stamp.sh, records.tsv, the kwin-fusion and
# metapackage PKGBUILDs and arch-full-pins.sh. Plasma Fusion's own PKGBUILD and its login check
# come from --pf-commit. TEXT is arch_repo.manifest's expect form (qt6-base=6.12.2
# qt6-declarative=6.12.2; empty means none). URL is the build run's, for the manifest. OUT must be
# empty; it receives the nine packages, set.json and pins-check.log, and the debug packages in
# OUT/debug/.
#
# The source form follows from --kind alone. A candidate builds kwin and Plasma Fusion from their
# commits (stamp.sh --from commit). Repository signing needs the intended --pf-tag; neither
# candidate tag needs to exist yet. Its --kwin-tag only names the
# version kwin-fusion gets. A rebuild, the only build that goes straight to live, builds both from
# the owner's signed tags (--from tag): the fork's TAG and Plasma Fusion's v<pkgver>, which
# makepkg's ?signed check verifies against the release key (keys/release-signing-key.asc).
#
# Steps, with the exit code of each refusal (1 for any other failure):
#   1. The arguments [2]: a rebuild against another target than extra, without both tags or with
#      --signing throwaway; R below 101; a commit that is not 40 hex; a malformed tag, URL or
#      TEXT. The --pf-tag check against Plasma Fusion's pkgver [2] needs git, so it follows 2.
#   2. bin/repos.sh enables the target's repositories, pacman -Syu updates the build root, and
#      useradd -m builder runs unless id -u builder succeeds: makepkg refuses root, so every
#      makepkg runs as builder (pins.sh and stamp.sh drop to it themselves).
#   3. Each TEXT version against the build root's upstream version [3]: the mirror is behind.
#   4. pins.sh, with the login check of the Plasma Fusion commit (read as text, never run), reads
#      the pins from the target's repositories.
#   5. kwin-fusion stamped and built as builder. Its .SRCINFO must name the fork at --kwin-commit,
#      or for a rebuild at TAG with ?signed and the release key as validpgpkeys [5]. Root
#      installs the depends and makedepends the build root lacks; makepkg --nobuild --noprepare
#      downloads, verifies (?signed check of a tag [5]) and extracts the source, running no
#      prepare(); its HEAD must be --kwin-commit [5]; then makepkg --noextract builds that
#      checked tree. No makepkg call skips a source check.
#   6. pacman -Rdd kwin and pacman -U kwin-fusion, in the container only.
#   7. Plasma Fusion's PKGBUILD stamped and built the same way, HEAD against --pf-commit [5].
#      Every pinned name installed in the build root must still be at its pinned version [3].
#   8. The link check [6]: every NEEDED of every ELF file in the set resolves through the linker
#      cache to a file some package owns, or else names an ELF file of the set (or the set's
#      symlink to one); a libQt6* must come from a Qt module the package pins; every owner
#      outside the set goes to the manifest's linked.
#   9. The navigation part's record has kwin= kwin-fusion's upstream version [4].
#  10. Every key of every part's built-against record has a records.tsv row [4]; the values go to
#      the manifest's records.
#  11. The metapackage stamped and built as builder; bin/write-manifest.py writes OUT/set.json;
#      then arch-full-pins.sh OUT, which reads the pins from set.json, checks pacman's behaviour
#      with them and logs to OUT/pins-check.log. The manifest and upload packages must not change.
#
# Sourced with BUILD_SET_LIB=1, it only defines its functions and settings
# (tests/build-set-unit.sh).
set -euo pipefail

ROOT=$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)
PACMAN_CONF=/etc/pacman.conf
RELEASE_KEY_FILE=$ROOT/keys/release-signing-key.asc
RELEASE_FPR=F35053398E3C80FE20891B82C10B8492BD7F30C6 # the owner's release key
KWIN_GIT=https://github.com/archledger/kwin.git # the sources, as stamp.sh writes them
PF_GIT=https://github.com/archledger/plasma-fusion.git
BUILDER=builder
SHA_RE='^[0-9a-f]{40}$'
KWIN_TAG_RE='^v[0-9]+\.[0-9]+\.[0-9]+(\.[0-9]+)?-pf[1-9][0-9]*$' # rules.sh's pf_pkgver_of_tag
PF_TAG_RE='^v[A-Za-z0-9._+~]+$'
RUN_URL_RE='^https://github\.com/[A-Za-z0-9-]+/[A-Za-z0-9._-]+/actions/runs/[1-9][0-9]*$'
USAGE='usage: build-set.sh --kind candidate|rebuild --target extra|testing|kde-unstable
  --signing repo|throwaway --pkgrel R --kwin-tag TAG --kwin-commit SHA --pf-commit SHA
  [--pf-tag TAG] --recipes-commit SHA --pf-repo DIR [--expect TEXT] --run-url URL --out DIR'

die() { local code=$1; shift; echo "build-set.sh: $*" >&2; exit "$code"; }
step() { echo "== build-set: $*"; }

# The Python this script needs, from arch_repo (Task 5's rules, not a second copy of them).
read -r -d '' PY <<'EOF' || true
import json
import os
import sys

root, cmd, *args = sys.argv[1:]
sys.path.insert(0, root)
from arch_repo.manifest import load_records, parse_expect  # noqa: E402
from arch_repo.pkgbuild import static_names_and_version  # noqa: E402
from arch_repo.versions import upstream  # noqa: E402


def rows(path):
    with open(path) as f:
        return [line.split() for line in f if line.strip()]


def write(path, value):
    with open(path, "w") as f:
        json.dump(value, f, indent=2, sort_keys=True)
        f.write("\n")


try:
    if cmd == "expect":  # TEXT: NAME VERSION lines
        for name, version in parse_expect(args[0]).items():
            print(name, version)
    elif cmd == "upstream":  # VERSION: without its pkgrel, the epoch kept
        print(upstream(args[0]))
    elif cmd == "pkgbuild":  # FILE: "PKGVER NAME...", read as text, never run
        with open(args[0]) as f:
            names, version = static_names_and_version(f.read())
        print(version, *names)
    elif cmd == "built-against":  # PINS: pins.sh's built_against, NAME VERSION lines
        with open(args[0]) as f:
            for name, version in sorted(json.load(f)["built_against"].items()):
                print(name, version)
    elif cmd == "record-rows":  # TSV: records.tsv's rows, PART KEY lines
        with open(args[0]) as f:
            for row in load_records(f.read()):
                print(row.part, row.key)
    elif cmd == "elf-files":  # DIR: its regular files that start with ELF's magic, relative
        for here, dirs, files in os.walk(args[0]):
            dirs.sort()
            for name in sorted(files):
                path = os.path.join(here, name)
                if os.path.isfile(path) and not os.path.islink(path):
                    with open(path, "rb") as f:
                        if f.read(4) == b"\x7fELF":
                            print(os.path.relpath(path, args[0]))
    elif cmd == "elf-names":  # DIR: names a NEEDED entry can find there: its ELF files', and
        # its symlinks' that resolve, inside DIR (a package's root), to one of them
        top = os.path.realpath(args[0])

        def is_elf(path):
            with open(path, "rb") as f:
                return f.read(4) == b"\x7fELF"

        def inside(path):
            for _ in range(40):
                if not os.path.islink(path):
                    return path
                target = os.readlink(path)
                base = top if target.startswith("/") else os.path.dirname(path)
                path = os.path.normpath(os.path.join(base, target.lstrip("/")))
                if os.path.commonpath([top, path]) != top:
                    return None
            return None

        names = set()
        for here, dirs, files in os.walk(top):
            for name in files:
                path = inside(os.path.join(here, name))
                if path and os.path.isfile(path) and not os.path.islink(path) and is_elf(path):
                    names.add(name)
        print("\n".join(sorted(names)))
    elif cmd == "sources":  # OUT KWIN TAG PF TAG RECIPES: write-manifest.py's --sources
        out, kwin, kwin_tag, pf, pf_tag, recipes = args
        write(out, {
            "kwin": {"repo": "archledger/kwin", "commit": kwin, "tag": kwin_tag},
            "plasma_fusion": {"repo": "archledger/plasma-fusion", "commit": pf,
                              "tag": pf_tag or None},
            "recipes": {"repo": "archledger/plasma-fusion", "commit": recipes, "tag": None}})
    elif cmd == "records":  # IN OUT: PART KEY VALUE lines to --records, {part: {key: value}}
        records = {}
        for part, key, value in rows(args[0]):
            records.setdefault(part, {})[key] = value
        write(args[1], records)
    elif cmd == "linked":  # IN OUT: NAME VERSION lines to --linked, {name: upstream version}
        write(args[1], {name: upstream(version) for name, version in rows(args[0])})
    else:
        sys.exit(f"unknown command {cmd}")
except (OSError, ValueError, KeyError) as e:
    sys.exit(f"{cmd}: {e}")
EOF
py() { python3 -I -c "$PY" "$ROOT" "$@"; }

# ---------------------------------------------------------------------------------------------
# Step 1: the arguments.

parse_args() {
  local seen=' '
  KIND='' TARGET='' SIGNING='' R='' KWIN_TAG='' KWIN_COMMIT='' PF_COMMIT='' PF_TAG=''
  RECIPES_COMMIT='' PF_DIR='' EXPECT='' RUN_URL='' OUT=''
  while [ $# -gt 0 ]; do
    [ $# -ge 2 ] || die 2 "$1 needs a value"$'\n'"$USAGE"
    [[ $seen != *" $1 "* ]] || die 2 "$1 is given twice"
    seen+="$1 "
    case $1 in
      --kind) KIND=$2 ;;
      --target) TARGET=$2 ;;
      --signing) SIGNING=$2 ;;
      --pkgrel) R=$2 ;;
      --kwin-tag) KWIN_TAG=$2 ;;
      --kwin-commit) KWIN_COMMIT=$2 ;;
      --pf-commit) PF_COMMIT=$2 ;;
      --pf-tag) PF_TAG=$2 ;;
      --recipes-commit) RECIPES_COMMIT=$2 ;;
      --pf-repo) PF_DIR=$2 ;;
      --expect) EXPECT=$2 ;;
      --run-url) RUN_URL=$2 ;;
      --out) OUT=$2 ;;
      *) die 2 "unknown argument '$1'"$'\n'"$USAGE" ;;
    esac
    shift 2
  done
}

validate_args() {
  local o v
  for o in --kind:KIND --target:TARGET --signing:SIGNING --pkgrel:R --kwin-tag:KWIN_TAG \
    --kwin-commit:KWIN_COMMIT --pf-commit:PF_COMMIT --recipes-commit:RECIPES_COMMIT \
    --pf-repo:PF_DIR --run-url:RUN_URL --out:OUT; do
    v=${o#*:}
    [ -n "${!v}" ] || die 2 "${o%%:*} is missing"$'\n'"$USAGE"
  done
  case $KIND in
    candidate) FROM=commit ;;
    rebuild) FROM=tag ;;
    *) die 2 "--kind is candidate or rebuild, not '$KIND'" ;;
  esac
  case $TARGET in extra | testing | kde-unstable) ;; *)
    die 2 "--target is extra, testing or kde-unstable, not '$TARGET'" ;;
  esac
  case $SIGNING in repo | throwaway) ;; *) die 2 "--signing is repo or throwaway, not '$SIGNING'" ;;
  esac
  if ! [[ $R =~ ^[1-9][0-9]*$ ]] || ((R < 101)); then
    die 2 "--pkgrel $R: a set's pkgrel is a whole number of 101 or more (build.yml's run" \
      "number + 100); the AUR's stays at or below 99"
  fi
  for o in --kwin-commit:KWIN_COMMIT --pf-commit:PF_COMMIT --recipes-commit:RECIPES_COMMIT; do
    v=${o#*:}
    [[ ${!v} =~ $SHA_RE ]] || die 2 "${o%%:*} '${!v}' is not a full commit (40 lowercase hex)"
  done
  [[ $KWIN_TAG =~ $KWIN_TAG_RE ]] ||
    die 2 "--kwin-tag '$KWIN_TAG' is not a fork release tag (vX.Y.Z[.W]-pfN)"
  if [ -n "$PF_TAG" ] && ! [[ $PF_TAG =~ $PF_TAG_RE ]]; then
    die 2 "--pf-tag '$PF_TAG' is not a Plasma Fusion release tag (v<pkgver>)"
  fi
  if [ "$KIND" = rebuild ]; then
    [ "$TARGET" = extra ] ||
      die 2 "a rebuild is built against extra, not $TARGET: it goes straight to live"
    [ -n "$PF_TAG" ] || die 2 "a rebuild needs both of the owner's signed tags: --pf-tag is missing"
    [ "$SIGNING" = repo ] || die 2 "a rebuild goes straight to live, which only the repository" \
      "key signs: --signing $SIGNING is refused"
  elif [ "$SIGNING" = repo ] && [ -z "$PF_TAG" ]; then
    die 2 "a repository candidate needs --pf-tag v<pkgver>"
  fi
  [[ $RUN_URL =~ $RUN_URL_RE ]] || die 2 "--run-url '$RUN_URL' is not a workflow run's URL"
  [ -d "$PF_DIR" ] || die 2 "--pf-repo $PF_DIR is not a directory"
  EXPECT_LINES=$(py expect "$EXPECT") ||
    die 2 "--expect '$EXPECT' is not NAME=VERSION pairs, sorted, single-spaced, upstream versions"
  mkdir -p -- "$OUT"
  [ -z "$(ls -A -- "$OUT")" ] || die 2 "--out $OUT is not empty"
  OUT=$(cd "$OUT" && pwd)
}

# ---------------------------------------------------------------------------------------------
# Helpers.

# in_set NAME: NAME is a package of this set (SET_NAMES, known after read_sources).
in_set() { [[ " ${SET_NAMES[*]} " == *" $1 "* ]]; }

# installed_version NAME: NAME's version in the build root when NAME itself is installed. pacman -Q
# also answers through another package's provides (pacman -Q sh gives bash), which is not NAME.
installed_version() {
  local line
  line=$(pacman -Q "$1" 2>/dev/null) || return 1
  [ "${line%% *}" = "$1" ] || return 1
  echo "${line#* }"
}

# sync_version NAME: the version pacman would install NAME at, from the first repository with it.
sync_version() {
  local versions
  versions=$(LC_ALL=C pacman -Si "$1" 2>/dev/null | sed -n 's/^Version *: //p') || return 1
  [ -n "$versions" ] || return 1
  echo "${versions%%$'\n'*}"
}

upstream_of() { py upstream "$1" || die 1 "'$1' is not a version"; }

# as_builder DIR COMMAND...: COMMAND as builder in DIR.
as_builder() {
  local dir=$1
  shift
  (cd "$dir" && runuser -u "$BUILDER" -- "$@")
}

# recipe NAME: where the recipes commit's NAME was extracted.
recipe() { echo "$W/recipes/$1"; }
stamp() { bash "$(recipe packaging/arch/full-repo/stamp.sh)" "$@" || die 1 "stamp.sh $1 failed"; }

# builder_dir NAME RECIPE: a new directory that builder owns, holding RECIPE as its PKGBUILD.
# stamp.sh writes its output as root with mode 0600, so builder gets its own copy.
builder_dir() {
  local dir=$W/build/$1
  mkdir -p -- "$dir"
  cp -- "$2" "$dir/PKGBUILD"
  chmod 0644 -- "$dir/PKGBUILD"
  chown -R -- "$BUILDER:" "$dir"
  echo "$dir"
}

# collect_packages DIR: the packages makepkg left in DIR, each at pkgrel R and of the set, into
# $W/pkgs, and debug packages into $W/debug.
collect_packages() {
  local f info name version
  for f in "$1"/*.pkg.tar.zst; do
    [ -f "$f" ] || die 1 "makepkg left no package in $1"
    info=$(bsdtar -xOf "$f" .PKGINFO) || die 1 "$f has no .PKGINFO"
    name=$(sed -n 's/^pkgname = //p' <<<"$info")
    version=$(sed -n 's/^pkgver = //p' <<<"$info")
    [ "${version##*-}" = "$R" ] || die 1 "makepkg built $name $version, not at pkgrel $R"
    case $name in
      *-debug) cp -- "$f" "$W/debug/" ;;
      *) in_set "$name" || die 1 "makepkg built $name, which is not a package of the set"
        cp -- "$f" "$W/pkgs/" ;;
    esac
  done
}

# install_depends SRCINFO: root installs what the recipe's depends and makedepends need and the
# build root lacks. pacman -T lists the unsatisfied ones, versions and provides counted (makepkg's
# own test). The set's own packages are left out: the split packages depend on
# plasma-fusion=<pkgver>, which only this build makes.
install_depends() {
  local -a deps missing=()
  local out d rc=0
  mapfile -t deps < <(sed -n -E 's/^\t(depends|makedepends|checkdepends) = //p' <<<"$1" |
    LC_ALL=C sort -u)
  [ "${#deps[@]}" -gt 0 ] || return 0
  out=$(pacman -T "${deps[@]}") || rc=$?
  [ "$rc" = 0 ] || [ "$rc" = 127 ] || die 1 "pacman -T failed (exit $rc)"
  while IFS= read -r d; do
    if [ -n "$d" ] && ! in_set "${d%%[<>=]*}"; then missing+=("$d"); fi
  done <<<"$out"
  if [ "${#missing[@]}" -gt 0 ]; then
    pacman -S --needed --noconfirm "${missing[@]}" || die 1 "pacman could not install the depends"
  fi
}

# check_stamped_source NAME SRCINFO URL COMMIT TAG: before makepkg fetches anything, the stamped
# recipe's one source must be URL at the requested COMMIT (a candidate), or at the owner's TAG with
# ?signed and the release key alone as validpgpkeys (a rebuild): otherwise exit 5. stamp.sh writes
# exactly that; this is the second check of it. It prints the source's directory name.
check_stamped_source() {
  local name=$1 srcinfo=$2 url=$3 commit=$4 tag=$5 want keys
  local -a lines
  mapfile -t lines < <(sed -n 's/^\tsource = //p' <<<"$srcinfo")
  [ "${#lines[@]}" = 1 ] || die 5 "$name: the stamped recipe has ${#lines[@]} sources, not one"
  want="git+$url#commit=$commit"
  if [ "$FROM" = tag ]; then want="git+$url#tag=$tag?signed"; fi
  [[ ${lines[0]} == *::* && ${lines[0]#*::} == "$want" ]] ||
    die 5 "$name: the stamped source is '${lines[0]}', not NAME::$want"
  if [ "$FROM" = tag ]; then
    keys=$(sed -n 's/^\tvalidpgpkeys = //p' <<<"$srcinfo" | paste -sd ' ')
    [ "$keys" = "$RELEASE_FPR" ] ||
      die 5 "$name: the stamped recipe's validpgpkeys are '$keys', not $RELEASE_FPR alone"
  fi
  echo "${lines[0]%%::*}"
}

# build_recipe NAME RECIPE URL COMMIT TAG: RECIPE, stamped, built as builder from COMMIT of URL
# (TAG for a rebuild); its packages collected.
build_recipe() {
  local name=$1 url=$3 commit=$4 tag=$5 dir srcinfo src head log rc=0
  dir=$(builder_dir "$name" "$2")
  srcinfo=$(as_builder "$dir" makepkg --printsrcinfo) ||
    die 1 "$name: makepkg cannot read the stamped recipe"
  src=$(check_stamped_source "$name" "$srcinfo" "$url" "$commit" "$tag") || exit $?
  install_depends "$srcinfo"
  # The sources: downloaded, verified (the ?signed check of a tag) and extracted, with
  # --noprepare so that no prepare() runs before the HEAD check below; makepkg --noextract then
  # builds from that checked tree. This does not stop makepkg from sourcing the PKGBUILD, whose
  # top level is the stamped recipe, and --nobuild would still run a pkgver() or verify() before
  # the HEAD check. The order fits today's fixed-version recipes, which define none of prepare(),
  # pkgver() or verify(); it must be revisited if a recipe ever needs one. The C locale makes
  # makepkg's messages readable.
  log=$W/$name-sources.log
  as_builder "$dir" env LC_ALL=C makepkg --nobuild --noprepare --noconfirm --nocolor >"$log" 2>&1 ||
    rc=$?
  if [ "$rc" != 0 ]; then
    cat -- "$log" >&2
    if grep -q 'One or more PGP signatures could not be verified' "$log"; then
      die 5 "$name: makepkg's ?signed check failed: ${tag:-the source} did not verify against" \
        "the release key $RELEASE_FPR"
    fi
    die 1 "$name: makepkg --nobuild failed (exit $rc; its output is above)"
  fi
  cat -- "$log"
  head=$(as_builder "$dir" git -C "$dir/src/$src" rev-parse HEAD) ||
    die 1 "$name: no checkout in src/$src"
  if [ "$head" != "$commit" ]; then
    [ "$FROM" != tag ] || die 5 "tag $tag points at $head, not the tested commit $commit"
    die 5 "$name: the checkout is at $head, not the requested commit $commit"
  fi
  as_builder "$dir" makepkg --noextract --noconfirm || die 1 "$name: makepkg failed"
  collect_packages "$dir"
}

# ---------------------------------------------------------------------------------------------
# Steps 2 to 11.

prepare_root() {
  step "2. the $TARGET repositories, an up-to-date build root and the user $BUILDER"
  bash "$ROOT/bin/repos.sh" "$TARGET" "$PACMAN_CONF" || die 1 "repos.sh failed"
  echo "repositories: $(pacman-conf -c "$PACMAN_CONF" --repo-list | paste -sd ' ')"
  # git reads the recipes, the login check and Plasma Fusion's PKGBUILD from --pf-repo: it is not
  # in the fork image's packages-arch.txt. The image has the rest: python (listed), readelf
  # (binutils, in base-devel), makepkg, vercmp, pacman-conf and repo-add (pacman), gpg (gnupg,
  # for pacman's gpgme), bsdtar (libarchive), ldconfig (glibc), runuser (util-linux) and useradd
  # (shadow).
  pacman -Syu --noconfirm --needed git || die 1 "pacman -Syu failed"
  if ! id -u "$BUILDER" >/dev/null 2>&1; then
    useradd -m "$BUILDER" || die 1 "useradd -m $BUILDER failed"
  fi
}

read_sources() {
  local f
  local -a pf
  step "the recipes at $RECIPES_COMMIT; Plasma Fusion's PKGBUILD and login check at $PF_COMMIT"
  mkdir -p "$W/recipes"
  git -C "$PF_DIR" archive --format=tar "$RECIPES_COMMIT" packaging/arch tools/tests/packages |
    bsdtar -xf - -C "$W/recipes" || die 1 "cannot read the recipes commit $RECIPES_COMMIT"
  for f in packaging/arch/full-repo/pins.sh packaging/arch/full-repo/stamp.sh \
    packaging/arch/full-repo/records.tsv packaging/arch/kwin-fusion.PKGBUILD \
    packaging/arch/plasma-fusion-full.PKGBUILD tools/tests/packages/arch-full-pins.sh; do
    [ -f "$(recipe "$f")" ] || die 1 "the recipes commit $RECIPES_COMMIT has no $f"
  done
  git -C "$PF_DIR" show "$PF_COMMIT:packaging/arch/PKGBUILD" >"$W/pf.PKGBUILD" ||
    die 1 "cannot read packaging/arch/PKGBUILD at $PF_COMMIT"
  git -C "$PF_DIR" show "$PF_COMMIT:tools/device/gate/plasma-fusion-gate.sh" >"$W/gate.sh" ||
    die 1 "cannot read the login check at $PF_COMMIT"
  read -ra pf <<<"$(py pkgbuild "$W/pf.PKGBUILD")"
  [ "${#pf[@]}" -gt 1 ] || die 1 "cannot read pkgver and pkgname of the PKGBUILD at $PF_COMMIT"
  PFV=${pf[0]}
  SET_NAMES=(kwin-fusion "${pf[@]:1}" plasma-fusion-full)
  # Step 1's last check: Plasma Fusion's tag names the version its recipe builds.
  if [ -n "$PF_TAG" ] && [ "$PF_TAG" != "v$PFV" ]; then
    die 2 "pf tag $PF_TAG does not name pkgver $PFV (packaging/arch/PKGBUILD at $PF_COMMIT)"
  fi
  KWIN_PKGVER=$(stamp pkgver-of-tag "$KWIN_TAG")
  KWIN_UPSTREAM=${KWIN_PKGVER%.pf*}
}

check_expect() {
  local name want have up
  [ -n "$EXPECT_LINES" ] || return 0
  step "3. the expected versions: $EXPECT"
  while read -r name want; do
    have=$(installed_version "$name") || have=$(sync_version "$name") ||
      die 3 "$name is not in the build root's repositories (expected $want): the mirror is" \
        "behind; the next watch retries"
    up=$(upstream_of "$have")
    [ "$up" != "$want" ] || continue
    if [ "$(vercmp "$up" "$want")" -lt 0 ]; then
      die 3 "$name is $up in the build root, not the expected $want: the mirror is behind;" \
        "the next watch retries"
    fi
    die 3 "$name is $up in the build root, newer than the expected $want: the mirror moved past" \
      "what the watch read; the next watch retries"
  done <<<"$EXPECT_LINES"
}

# The release key, for makepkg's ?signed check in builder's keyring, and nothing else there.
import_release_key() {
  local fprs
  step "the release key for makepkg's ?signed check"
  as_builder "$W" gpg --batch --quiet --import <"$RELEASE_KEY_FILE" ||
    die 5 "gpg could not import $RELEASE_KEY_FILE"
  fprs=$(as_builder "$W" gpg --batch --with-colons --list-keys |
    awk -F: '$1 == "pub" { p = 1; next } p && $1 == "fpr" { print $10; p = 0 }' | paste -sd ' ')
  [ "$fprs" = "$RELEASE_FPR" ] ||
    die 5 "builder's keyring holds '$fprs', not the release key $RELEASE_FPR alone"
}

read_pins() {
  step "4. the pins, from the $TARGET repositories"
  bash "$(recipe packaging/arch/full-repo/pins.sh)" \
    --kwin-pkgbuild "$(recipe packaging/arch/kwin-fusion.PKGBUILD)" \
    --pf-pkgbuild "$W/pf.PKGBUILD" --gate "$W/gate.sh" >"$W/pins.json" ||
    die 1 "pins.sh could not read the pins"
}

build_kwin_fusion() {
  local -a pkg
  step "5. kwin-fusion from ${KWIN_COMMIT} (--from $FROM)"
  stamp kwin-fusion --pins "$W/pins.json" --tag "$KWIN_TAG" --commit "$KWIN_COMMIT" \
    --from "$FROM" --recipes "$RECIPES_COMMIT" --pkgrel "$R" \
    "$(recipe packaging/arch/kwin-fusion.PKGBUILD)" "$W/kwin-fusion.PKGBUILD"
  build_recipe kwin-fusion "$W/kwin-fusion.PKGBUILD" "$KWIN_GIT" "$KWIN_COMMIT" "$KWIN_TAG"
  step "6. kwin-fusion in place of kwin, in this container"
  pkg=("$W/pkgs/kwin-fusion-$KWIN_PKGVER-$R-"*.pkg.tar.zst)
  [ -f "${pkg[0]}" ] || die 1 "no kwin-fusion package"
  if [ "$(pacman -Qq kwin 2>/dev/null)" = kwin ]; then
    pacman -Rdd --noconfirm kwin || die 1 "pacman -Rdd kwin failed"
  fi
  pacman -U --noconfirm "${pkg[0]}" || die 1 "pacman -U kwin-fusion failed"
}

build_plasma_fusion() {
  local name want have up pinned
  step "7. Plasma Fusion $PFV from $PF_COMMIT (--from $FROM)"
  stamp plasma-fusion --pins "$W/pins.json" --commit "$PF_COMMIT" --from "$FROM" \
    --recipes "$RECIPES_COMMIT" --pkgrel "$R" "$W/pf.PKGBUILD" "$W/plasma-fusion.PKGBUILD"
  build_recipe plasma-fusion "$W/plasma-fusion.PKGBUILD" "$PF_GIT" "$PF_COMMIT" "v$PFV"
  # A pinned name not installed by now is linked by no package of the set.
  pinned=$(py built-against "$W/pins.json") || die 1 "cannot read built_against from the pins"
  while read -r name want; do
    have=$(installed_version "$name") || continue
    up=$(upstream_of "$have")
    [ "$up" = "$want" ] || die 3 "$name is $up in the build root, but the set's pins read" \
      "$want: the mirror moved during the build; the next watch retries"
  done <<<"$pinned"
}

# Steps 8 to 10 read the set's packages, unpacked into $W/x/<name>/.
inspect_set() {
  local p name rel so path owner have needed kwin part line key value rows elves
  local -a qt navs
  local -A soname_path=() soname_owner=() set_libs=() owners=() row=() recorded=()
  step "8. the link check"
  for p in "$W"/pkgs/*.pkg.tar.zst; do
    name=$(bsdtar -xOf "$p" .PKGINFO | sed -n 's/^pkgname = //p')
    mkdir -p "$W/x/$name"
    bsdtar -xf "$p" -C "$W/x/$name" || die 1 "cannot unpack $p"
  done
  # The libraries the set provides itself: the names of its ELF files, and of its symlinks to
  # them. Any other file of the set (a text file named like a soname) provides nothing.
  for p in "$W"/x/*/; do
    rows=$(py elf-names "$p") || die 1 "cannot list $(basename "$p")'s libraries"
    while IFS= read -r so; do if [ -n "$so" ]; then set_libs[$so]=1; fi; done <<<"$rows"
  done
  ldconfig || die 1 "ldconfig failed"
  while read -r so path; do
    if [ -z "${soname_path[$so]-}" ]; then soname_path[$so]=$path; fi
  done < <(ldconfig -p | awk '/=>/ && /x86-64/ { print $1, $NF }')
  for p in "$W"/x/*/; do
    name=$(basename "$p")
    mapfile -t qt < <(sed -n 's/^depend = \(qt6-[^<>=]*\)=.*/\1/p' "$p/.PKGINFO")
    elves=$(py elf-files "$p") || die 1 "cannot list $name's ELF files"
    while IFS= read -r rel; do
      [ -n "$rel" ] || continue
      needed=$(readelf -dW "$p/$rel") || die 6 "$name: readelf cannot read /$rel"
      while IFS= read -r so; do
        [ -n "$so" ] || continue
        path=${soname_path[$so]-}
        if [ -z "$path" ]; then
          [ -n "${set_libs[$so]-}" ] && continue
          die 6 "$name: /$rel needs $so, which neither the linker cache nor the set has"
        fi
        owner=${soname_owner[$so]-}
        if [ -z "$owner" ]; then
          owner=$(pacman -Qqo "$path" 2>/dev/null) ||
            die 6 "$name: /$rel needs $so, at $path, which no package owns"
          soname_owner[$so]=$owner
        fi
        in_set "$owner" && continue
        if [[ $so == libQt6* ]] && [[ " ${qt[*]} " != *" $owner "* ]]; then
          die 6 "$name: /$rel links $so, from $owner, which $name does not pin" \
            "(it has no depends $owner=<Qt>)"
        fi
        owners[$owner]=1
      done < <(sed -n 's/^.*(NEEDED)[^[]*\[\(.*\)\]$/\1/p' <<<"$needed")
    done <<<"$elves"
  done
  : >"$W/linked.txt"
  for owner in "${!owners[@]}"; do
    have=$(installed_version "$owner") || die 6 "$owner owns a linked library but is not installed"
    echo "$owner $have" >>"$W/linked.txt"
  done

  step "9. the navigation part was built against kwin-fusion"
  mapfile -t navs < <(find "$W/x" -path '*/usr/share/plasma-fusion/built-against/navigation' \
    -type f)
  [ "${#navs[@]}" = 1 ] || die 4 "${#navs[@]} packages of the set record navigation, not 1"
  kwin=$(sed -n 's/^kwin=//p' "${navs[0]}")
  [ "$kwin" = "$KWIN_UPSTREAM" ] || die 4 "the navigation part was built against kwin" \
    "${kwin:-(none)}, not kwin-fusion's $KWIN_UPSTREAM"

  step "10. the parts' built-against records"
  rows=$(py record-rows "$(recipe packaging/arch/full-repo/records.tsv)") ||
    die 1 "cannot read records.tsv"
  while read -r part key; do row["$part $key"]=1; done <<<"$rows"
  : >"$W/records.txt"
  while IFS= read -r p; do
    part=${p##*/}
    [ -z "${recorded[$part]-}" ] || die 4 "two packages of the set record $part"
    recorded[$part]=1
    while IFS= read -r line || [ -n "$line" ]; do
      [ -n "$line" ] || continue
      [[ $line =~ ^([a-z][a-z0-9_]*)=([^[:space:]=]+)$ ]] ||
        die 4 "the $part part's record has '$line', not KEY=VALUE"
      key=${BASH_REMATCH[1]} value=${BASH_REMATCH[2]}
      [ -n "${row["$part $key"]-}${row["* $key"]-}" ] || die 4 "the $part part records" \
        "$key=$value, which records.tsv at $RECIPES_COMMIT has no row for"
      echo "$part $key $value" >>"$W/records.txt"
    done <"$p"
  done < <(find "$W/x" -path '*/usr/share/plasma-fusion/built-against/*' -type f | LC_ALL=C sort)
}

build_metapackage() {
  local dir
  step "11. the metapackage, the manifest and pacman's check of the pins"
  stamp full --pins "$W/pins.json" --pf-pkgbuild "$W/plasma-fusion.PKGBUILD" \
    --gate "$W/gate.sh" --kwin "$KWIN_PKGVER-$R" --kwin-tag "$KWIN_TAG" \
    --recipes "$RECIPES_COMMIT" --pkgrel "$R" \
    "$(recipe packaging/arch/plasma-fusion-full.PKGBUILD)" "$W/plasma-fusion-full.PKGBUILD"
  dir=$(builder_dir plasma-fusion-full "$W/plasma-fusion-full.PKGBUILD")
  # --nodeps: its depends are the set itself and the series bounds, which nothing installs here;
  # it builds nothing, and arch-full-pins.sh below checks those depends with pacman.
  as_builder "$dir" makepkg --nodeps --noconfirm || die 1 "plasma-fusion-full: makepkg failed"
  collect_packages "$dir"
}

write_manifest() {
  local image
  cp -- "$W"/pkgs/*.pkg.tar.zst "$OUT/"
  mkdir -p "$OUT/debug"
  if compgen -G "$W/debug/*.pkg.tar.zst" >/dev/null; then cp -- "$W"/debug/* "$OUT/debug/"; fi
  image=$(<"$ROOT/image.ref")
  py sources "$W/sources.json" "$KWIN_COMMIT" "$KWIN_TAG" "$PF_COMMIT" "$PF_TAG" \
    "$RECIPES_COMMIT" || die 1 "cannot write the sources"
  py records "$W/records.txt" "$W/records.json" || die 1 "cannot write the records"
  py linked "$W/linked.txt" "$W/linked.json" || die 1 "cannot write the linked versions"
  python3 "$ROOT/bin/write-manifest.py" --kind "$KIND" --target "$TARGET" \
    --signing "$SIGNING" --set "$R" --sources "$W/sources.json" --pins "$W/pins.json" \
    --records "$W/records.json" --linked "$W/linked.json" --image "$image" \
    --run-url "$RUN_URL" "$OUT" || die 1 "write-manifest.py refused the set"
}

set_output_sha256() (
  export LC_ALL=C GLOBSORT=name
  local file
  local -a files
  [ ! -L "$OUT" ] && [ -d "$OUT" ] || die 1 "$OUT is not a directory or is a symlink"
  shopt -s nullglob
  files=("$OUT/set.json" "$OUT"/*.pkg.tar.zst)
  for file in "${files[@]}"; do
    [ ! -L "$file" ] && [ -f "$file" ] || die 1 "$file is not a regular file or is a symlink"
  done
  sha256sum -- "${files[@]}"
)

check_pins() {
  local before after rc=0
  before=$(set_output_sha256) || die 1 "cannot hash the set before arch-full-pins.sh"
  bash "$(recipe tools/tests/packages/arch-full-pins.sh)" "$OUT" 2>&1 |
    tee "$OUT/pins-check.log" || rc=$?
  [ "$rc" = 0 ] || die 1 "pacman does not hold the set as its pins say (arch-full-pins.sh" \
    "exit $rc; $OUT/pins-check.log)"
  after=$(set_output_sha256) || die 1 "cannot hash the set after arch-full-pins.sh"
  [ "$before" = "$after" ] || die 1 "arch-full-pins.sh changed the set's packages or set.json"
}

main() {
  parse_args "$@"
  validate_args
  [ "$(id -u)" = 0 ] || die 2 "run as root in the build container (makepkg runs as $BUILDER)"
  W=$(mktemp -d)
  # shellcheck disable=SC2064 # W is fixed from here on
  trap "rm -rf -- '$W'" EXIT
  chmod 0755 "$W"
  mkdir -p "$W/pkgs" "$W/debug" "$W/build"
  prepare_root
  read_sources
  check_expect
  import_release_key
  read_pins
  build_kwin_fusion
  build_plasma_fusion
  inspect_set
  build_metapackage
  write_manifest
  check_pins
  step "set $R: $(cd "$OUT" && compgen -G '*.pkg.tar.zst' | wc -l) packages and set.json in $OUT"
}

if [ "${BUILD_SET_LIB:-}" != 1 ]; then main "$@"; fi
